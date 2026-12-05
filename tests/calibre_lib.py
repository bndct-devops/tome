"""Build a Calibre library on disk for tests, without Calibre.

The schema is the real one (tests/fixtures/calibre_schema_26.sql, dumped from
a library calibredb created); the rows are written here. Calibre's triggers
call functions SQLite does not have, so the connection registers stand-ins.
"""
from __future__ import annotations

import hashlib
import sqlite3
import struct
import uuid
import zipfile
from pathlib import Path
from functools import lru_cache
from typing import Optional, Sequence

SCHEMA = Path(__file__).parent / "fixtures" / "calibre_schema_26.sql"


def connect(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db_path)
    con.create_function("title_sort", 1, lambda s: s)
    con.create_function("uuid4", 0, lambda: str(uuid.uuid4()))
    con.create_function("books_list_filter", 1, lambda _id: 1)
    return con


def epub_bytes(title: str = "Book", *, drm: bool = False, fonts_only: bool = False) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", "<container/>")
        zf.writestr("content.opf", f"<package><metadata><title>{title}</title></metadata></package>")
        if drm:
            zf.writestr("META-INF/encryption.xml",
                        '<encryption><EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></encryption>')
        if fonts_only:
            zf.writestr("META-INF/encryption.xml",
                        '<encryption><EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/></encryption>')
    return buf.getvalue()


@lru_cache(maxsize=None)
def jpeg_bytes(color: tuple[int, int, int] = (40, 90, 160)) -> bytes:
    """A real (tiny) JPEG, so Tome's cover code can decode it."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (60, 90), color).save(buf, "JPEG")
    return buf.getvalue()


def cbz_bytes(note: str = "", *, manga: bool = False) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("001.jpg", jpeg_bytes())
        if note:
            zf.writestr("note.txt", note)
        if manga:
            zf.writestr("ComicInfo.xml", "<ComicInfo><Manga>Yes</Manga></ComicInfo>")
    return buf.getvalue()


def mobi_bytes(*, drm: bool = False) -> bytes:
    """A PalmDB file with one record: just enough header to be recognised."""
    header = bytearray(78)
    header[60:68] = b"BOOKMOBI"
    header[76:78] = struct.pack(">H", 1)
    record_offset = 78 + 8
    record_info = struct.pack(">LL", record_offset, 0)
    record0 = bytearray(32)
    record0[12:14] = struct.pack(">H", 2 if drm else 0)
    return bytes(header) + record_info + bytes(record0)


class CalibreLib:
    def __init__(self, root: Path, *, user_version: int = 26) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.db_path = root / "metadata.db"
        con = connect(self.db_path)
        con.executescript(SCHEMA.read_text())
        con.execute(f"PRAGMA user_version = {user_version}")
        self.library_uuid = str(uuid.uuid4())
        con.execute("INSERT INTO library_id (uuid) VALUES (?)", (self.library_uuid,))
        con.commit()
        con.close()

    def sql(self, statement: str, *params: object) -> None:
        con = connect(self.db_path)
        con.execute(statement, params)
        con.commit()
        con.close()

    def script(self, statements: str) -> None:
        con = connect(self.db_path)
        con.executescript(statements)
        con.commit()
        con.close()

    def add(
        self,
        title: str = "A Book",
        author: Optional[str] = "Ann Author",
        *,
        formats: tuple[str, ...] = ("EPUB",),
        content: Optional[dict[str, bytes]] = None,
        series: Optional[str] = None,
        series_index: float = 1.0,
        isbn: Optional[str] = None,
        pubdate: str = "2019-05-01 00:00:00+00:00",
        cover: bool = True,
        write_files: bool = True,
        path: Optional[str] = None,
        authors: Optional[Sequence[str]] = None,
        tags: Sequence[str] = (),
        comments: Optional[str] = None,
        publisher: Optional[str] = None,
        languages: Sequence[str] = (),
        cover_bytes: Optional[bytes] = None,
    ) -> int:
        con = connect(self.db_path)
        cur = con.execute(
            "INSERT INTO books (title, pubdate, series_index, path, has_cover) VALUES (?, ?, ?, '', ?)",
            (title, pubdate, series_index, 1 if cover else 0),
        )
        book_id = cur.lastrowid
        rel = path if path is not None else f"{author or 'Unknown'}/{title} ({book_id})"
        con.execute("UPDATE books SET path = ? WHERE id = ?", (rel, book_id))
        for name in (authors if authors is not None else ([author] if author is not None else [])):
            row = con.execute("SELECT id FROM authors WHERE name = ?", (name,)).fetchone()
            author_id = row[0] if row else con.execute(
                "INSERT INTO authors (name, sort) VALUES (?, ?)", (name, name)).lastrowid
            con.execute("INSERT INTO books_authors_link (book, author) VALUES (?, ?)", (book_id, author_id))
        for tag in tags:
            row = con.execute("SELECT id FROM tags WHERE name = ?", (tag,)).fetchone()
            tag_id = row[0] if row else con.execute("INSERT INTO tags (name) VALUES (?)", (tag,)).lastrowid
            con.execute("INSERT INTO books_tags_link (book, tag) VALUES (?, ?)", (book_id, tag_id))
        if comments is not None:
            con.execute("INSERT INTO comments (book, text) VALUES (?, ?)", (book_id, comments))
        if publisher:
            row = con.execute("SELECT id FROM publishers WHERE name = ?", (publisher,)).fetchone()
            pub_id = row[0] if row else con.execute(
                "INSERT INTO publishers (name, sort) VALUES (?, ?)", (publisher, publisher)).lastrowid
            con.execute("INSERT INTO books_publishers_link (book, publisher) VALUES (?, ?)", (book_id, pub_id))
        for order, code in enumerate(languages):
            row = con.execute("SELECT id FROM languages WHERE lang_code = ?", (code,)).fetchone()
            lang_id = row[0] if row else con.execute(
                "INSERT INTO languages (lang_code) VALUES (?)", (code,)).lastrowid
            con.execute("INSERT INTO books_languages_link (book, lang_code, item_order) VALUES (?, ?, ?)",
                        (book_id, lang_id, order))
        if series:
            row = con.execute("SELECT id FROM series WHERE name = ?", (series,)).fetchone()
            series_id = row[0] if row else con.execute(
                "INSERT INTO series (name, sort) VALUES (?, ?)", (series, series)).lastrowid
            con.execute("INSERT INTO books_series_link (book, series) VALUES (?, ?)", (book_id, series_id))
        if isbn:
            con.execute("INSERT INTO identifiers (book, type, val) VALUES (?, 'isbn', ?)", (book_id, isbn))
        name = f"{title} - {author or 'Unknown'}"
        for fmt in formats:
            con.execute("INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, ?, 0, ?)",
                        (book_id, fmt, name))
        con.commit()
        con.close()

        if write_files and ".." not in rel and not rel.startswith("/"):
            folder = self.root / rel
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "metadata.opf").write_text("<package/>")
            if cover:
                (folder / "cover.jpg").write_bytes(cover_bytes if cover_bytes is not None else jpeg_bytes())
            for fmt in formats:
                data = (content or {}).get(fmt)
                if data is None:
                    # Each book's files differ, so no two books share a hash.
                    tag = f"{title} #{book_id}".encode()
                    if fmt in ("EPUB", "KEPUB"):
                        data = epub_bytes(f"{title} #{book_id}")
                    elif fmt in ("MOBI", "AZW3", "AZW"):
                        data = mobi_bytes() + tag
                    elif fmt == "PDF":
                        data = b"%PDF-1.4\n% " + tag + b"\n%%EOF"
                    elif fmt == "CBZ":
                        data = cbz_bytes(tag.decode())
                    else:
                        data = b"some text " + tag
                (folder / f"{name}.{fmt.lower()}").write_bytes(data)
        return book_id

    def file_of(self, book_id: int, fmt: str = "EPUB") -> Path:
        con = connect(self.db_path)
        rel = con.execute("SELECT path FROM books WHERE id = ?", (book_id,)).fetchone()[0]
        name = con.execute("SELECT name FROM data WHERE book = ? AND format = ?", (book_id, fmt)).fetchone()[0]
        con.close()
        return self.root / rel / f"{name}.{fmt.lower()}"

    def uuid_of(self, book_id: int) -> str:
        con = connect(self.db_path)
        value = con.execute("SELECT uuid FROM books WHERE id = ?", (book_id,)).fetchone()[0]
        con.close()
        return value

    def fingerprint(self) -> dict[str, tuple[str, int, int]]:
        """Every file and folder under the library: content hash, mtime, mode."""
        out: dict[str, tuple[str, int, int]] = {}
        for p in sorted(self.root.rglob("*")):
            st = p.lstat()
            digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
            out[str(p.relative_to(self.root))] = (digest, st.st_mtime_ns, st.st_mode)
        out["."] = ("dir", self.root.lstat().st_mtime_ns, self.root.lstat().st_mode)
        return out
