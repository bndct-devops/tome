"""Read-only check of a Calibre library.

Tome never writes to a Calibre folder. This module opens ``metadata.db``
read-only, compares it with the files on disk and reports what it finds, so an
admin can see what an import would do before anything is copied.

Nothing here knows every odd library in advance. The check compares the
library with what Tome understands (the tables and schema versions it was
tested with, the formats it reads) and reports whatever falls outside that.

No file is hashed: the check has to stay cheap on a library of tens of
thousands of books on a slow disk. It reads directory listings, the first
bytes of a file and, for ZIP based formats, the ZIP directory.
"""
from __future__ import annotations

import re
import sqlite3
import struct
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote

from backend.services.metadata import SUPPORTED_FORMATS

# Calibre's ``PRAGMA user_version`` values this code was tested against.
# A newer one is reported and an import has to be confirmed by hand.
SCHEMA_TESTED_MIN = 20
SCHEMA_TESTED_MAX = 28

# How many example rows a finding carries. The count is always the full count.
ITEM_CAP = 200

# Formats Tome reads as they are (upper case, Calibre's spelling).
READABLE = {ext.lstrip(".").upper() for ext in SUPPORTED_FORMATS}

# Formats Calibre's converter can turn into EPUB (or CBZ). Tome cannot read
# them, a later conversion step can.
CONVERTIBLE = {
    "AZW", "AZW3", "AZW4", "KEPUB", "FB2", "FBZ", "LIT", "LRF", "PDB", "PRC",
    "RB", "SNB", "TCR", "TXT", "TXTZ", "RTF", "DOCX", "ODT", "HTMLZ", "HTML",
    "CHM", "DJVU", "CB7", "CBC", "ORIGINAL_EPUB", "ORIGINAL_MOBI",
    "ORIGINAL_AZW3",
}

# Tables every Calibre library of the tested versions can have.
_KNOWN_TABLES = {
    "annotations", "annotations_dirtied", "authors", "book_storage", "books",
    "books_authors_link", "books_languages_link", "books_pages_link",
    "books_plugin_data",
    "books_publishers_link", "books_ratings_link", "books_series_link",
    "books_tags_link", "comments", "conversion_options", "custom_columns",
    "data", "feeds", "identifiers", "languages", "last_read_positions",
    "library_id", "metadata_dirtied", "preferences", "publishers", "ratings",
    "series", "tags", "sqlite_sequence", "sqlite_stat1",
}
_KNOWN_TABLE_PATTERNS = (
    re.compile(r"^annotations_fts(_stemmed)?(_\w+)?$"),
    re.compile(r"^custom_column_\d+$"),
    re.compile(r"^books_custom_column_\d+_link$"),
)

# Files Calibre itself puts next to the books.
_CALIBRE_OWN = {"metadata.opf", "cover.jpg", "metadata.db", "metadata_db_prefs_backup.json",
                "full-text-search.db", "metadata_pre_restore.db"}
_SKIP_DIRS = {".calnotes", ".caltrash"}

_ZIP_FORMATS = {"EPUB", "KEPUB", "CBZ", "DOCX", "ODT", "HTMLZ", "TXTZ", "FBZ", "CBC"}
_PALM_FORMATS = {"MOBI", "AZW", "AZW3", "PRC"}

# EPUB encryption entries that only obfuscate embedded fonts, not the text.
_FONT_OBFUSCATION = (b"http://www.idpf.org/2008/embedding", b"http://ns.adobe.com/pdf/enc#RC")

Progress = Callable[[int, int], None]
ShouldStop = Callable[[], bool]


class CalibreLibraryError(Exception):
    """The folder cannot be checked at all. ``reason`` is a stable code."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class CheckCancelled(Exception):
    pass


@dataclass
class Finding:
    code: str
    severity: str  # "error" | "warning" | "info"
    summary: str   # plain English, for the downloaded report
    count: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)

    def add(self, **item: Any) -> None:
        self.count += 1
        if len(self.items) < ITEM_CAP:
            self.items.append(item)

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "summary": self.summary,
            "count": self.count,
            "items": self.items,
            "truncated": self.count > len(self.items),
        }


_FINDINGS: dict[str, tuple[str, str]] = {
    # code: (severity, summary)
    "journal_present": ("warning", "Calibre may be writing to this library right now, or stopped in the middle of a write. Close Calibre and run the check again."),
    "integrity_failed": ("error", "SQLite reports damage in metadata.db. In Calibre: Library maintenance > Restore database."),
    "schema_newer": ("warning", "This library was written by a newer Calibre than Tome was tested with. Read the report before importing."),
    "schema_older": ("warning", "This library was written by an old Calibre. Opening it once in a current Calibre upgrades it."),
    "unknown_tables": ("info", "Tables Tome does not know, usually added by a Calibre plugin. They are not imported."),
    "custom_columns": ("info", "Custom columns. They are not imported in this version."),
    "unsafe_path": ("error", "The book's folder points outside the library. These books are skipped."),
    "missing_folder": ("error", "The book's folder is not on disk. In Calibre: Library maintenance > Check library."),
    "missing_file": ("error", "The database lists a file that is not on disk. In Calibre: Library maintenance > Check library."),
    "orphan_file": ("info", "Book files on disk that no record points to. They are not imported. Add them in Calibre, or drop them into Tome's Bindery."),
    "no_formats": ("warning", "Records without any book file. They are skipped."),
    "no_title": ("warning", "Books without a title. They go to the review queue."),
    "no_author": ("warning", "Books without an author. They go to the review queue."),
    "bad_date": ("info", "The publication date cannot be read. The year is left empty."),
    "duplicate_series_index": ("warning", "Two or more books share one number in a series."),
    "duplicate_in_calibre": ("info", "The same title and author more than once in this library."),
    "cover_missing": ("info", "The record says there is a cover, but cover.jpg is not on disk. Tome takes the cover from the book file instead."),
    "cover_unreadable": ("info", "cover.jpg is not a picture Tome can read. Tome takes the cover from the book file instead."),
    "empty_file": ("error", "The file is empty. It is skipped."),
    "wrong_type": ("error", "The file's content does not match its extension. It is skipped."),
    "corrupt_file": ("error", "The file is damaged or cut off. It is skipped."),
    "drm": ("error", "The file is copy-protected (DRM). Tome cannot read or convert it."),
    "needs_conversion": ("info", "Books that exist only in a format Tome cannot read. They need the conversion add-on."),
    "unsupported_format": ("warning", "Books that exist only in a format Tome can neither read nor convert. They are skipped."),
    "already_in_tome": ("info", "Tome already has a book with this title and author, or this ISBN. The import compares the files before it adds anything."),
}


def _norm(text: Optional[str]) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _connect(db_path: Path) -> tuple[sqlite3.Connection, bool]:
    """Open metadata.db without ever writing. Returns (connection, immutable).

    ``mode=ro`` is the normal way. It fails on a hot journal (SQLite would have
    to write to roll it back) and on a read-only mount in WAL mode; then the
    file is opened ``immutable``, which reads the bytes as they are.
    """
    uri = "file:" + quote(str(db_path)) + "?mode=ro"
    last: Optional[Exception] = None
    for immutable in (False, True):
        try:
            con = sqlite3.connect(uri + ("&immutable=1" if immutable else ""), uri=True, timeout=5)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only = ON")
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return con, immutable
        except sqlite3.Error as exc:
            last = exc
    raise CalibreLibraryError("db_unreadable", f"metadata.db cannot be read: {last}")


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}


def _safe_rel(rel: str) -> bool:
    if not rel or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        return False
    return ".." not in PurePosixPath(rel.replace("\\", "/")).parts


def _read_head(path: Path, n: int = 96) -> bytes:
    with path.open("rb") as fh:
        return fh.read(n)


def _magic_ok(fmt: str, head: bytes) -> Optional[bool]:
    """True/False when the format has a signature Tome knows, None otherwise."""
    if fmt in _ZIP_FORMATS:
        return head[:2] == b"PK"
    if fmt == "PDF":
        return b"%PDF" in head[:16]
    if fmt in _PALM_FORMATS:
        return head[60:68] in (b"BOOKMOBI", b"TEXtREAd")
    if fmt == "CBR":
        # A .cbr is very often a ZIP under the wrong name; Tome's reader copes.
        return head[:4] == b"Rar!" or head[:2] == b"PK"
    if fmt == "CB7":
        return head[:6] == b"7z\xbc\xaf\x27\x1c"
    return None


def _palm_drm(path: Path) -> bool:
    """MOBI/AZW: the encryption field of the PalmDOC header (0 = none)."""
    with path.open("rb") as fh:
        head = fh.read(86)
        if len(head) < 86:
            return False
        (count,) = struct.unpack(">H", head[76:78])
        if count < 1:
            return False
        (rec0,) = struct.unpack(">L", head[78:82])
        fh.seek(rec0 + 12)
        enc = fh.read(2)
    return len(enc) == 2 and struct.unpack(">H", enc)[0] != 0


def _zip_state(path: Path, fmt: str) -> Optional[str]:
    """None when fine, else "corrupt_file" or "drm"."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if fmt in ("EPUB", "KEPUB"):
                if "META-INF/rights.xml" in names:
                    return "drm"
                if "META-INF/encryption.xml" in names:
                    raw = zf.read("META-INF/encryption.xml")
                    algos = re.findall(rb'Algorithm\s*=\s*["\']([^"\']+)["\']', raw)
                    if any(a not in _FONT_OBFUSCATION for a in algos):
                        return "drm"
                if "META-INF/container.xml" not in names:
                    return "corrupt_file"
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError):
        return "corrupt_file"
    return None


def _parse_year(value: Any) -> tuple[Optional[int], bool]:
    """(year, readable). Calibre stores "no date" as the year 101."""
    if value is None or value == "":
        return None, True
    text = str(value)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if not m:
        return None, False
    try:
        datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None, False
    year = int(m.group(1))
    return (None if year <= 101 else year), True


def _tome_index(db: Any) -> tuple[set[tuple[str, str]], set[str]]:
    """Normalised (title, author) pairs and ISBNs of the books Tome has."""
    if db is None:
        return set(), set()
    from backend.models.book import Book  # local: keeps the module importable without the app

    pairs: set[tuple[str, str]] = set()
    isbns: set[str] = set()
    for title, author, isbn in db.query(Book.title, Book.author, Book.isbn).all():
        pairs.add((_norm(title), _norm(author)))
        if isbn:
            isbns.add(re.sub(r"[^0-9Xx]", "", isbn).upper())
    return pairs, isbns


def _walk_files(root: Path) -> Iterable[Path]:
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in _SKIP_DIRS:
                    stack.append(entry)
            elif entry.is_file():
                yield entry


def check_library(
    path: Path,
    db: Any = None,
    *,
    on_progress: Optional[Progress] = None,
    should_stop: Optional[ShouldStop] = None,
) -> dict[str, Any]:
    """Check the Calibre library at ``path`` and return the report.

    ``db`` is Tome's own session, used only to say which books Tome seems to
    have already. Raises ``CalibreLibraryError`` when the folder is not a
    readable Calibre library.
    """
    root = Path(path)
    if not root.is_dir():
        raise CalibreLibraryError("not_found", "This folder does not exist on the server.")
    db_path = root / "metadata.db"
    if not db_path.is_file():
        raise CalibreLibraryError("no_metadata_db", "There is no metadata.db in this folder, so it is not a Calibre library.")

    findings: dict[str, Finding] = {}

    def finding(code: str) -> Finding:
        if code not in findings:
            severity, summary = _FINDINGS[code]
            findings[code] = Finding(code, severity, summary)
        return findings[code]

    con, immutable = _connect(db_path)
    try:
        tables = _tables(con)
        if "books" not in tables or "data" not in tables:
            raise CalibreLibraryError("not_calibre", "metadata.db has no books table, so it is not a Calibre library.")

        journals = [p.name for p in (root / "metadata.db-journal", root / "metadata.db-wal") if p.exists()]
        if journals or immutable:
            finding("journal_present").add(detail=", ".join(journals) or "opened as a snapshot")

        try:
            verdict = [r[0] for r in con.execute("PRAGMA quick_check(20)")]
        except sqlite3.Error as exc:
            verdict = [str(exc)]
        if verdict != ["ok"]:
            for line in verdict:
                finding("integrity_failed").add(detail=str(line)[:300])

        schema = int(con.execute("PRAGMA user_version").fetchone()[0])
        if schema > SCHEMA_TESTED_MAX:
            finding("schema_newer").add(detail=f"version {schema}, tested up to {SCHEMA_TESTED_MAX}")
        elif schema < SCHEMA_TESTED_MIN:
            finding("schema_older").add(detail=f"version {schema}, tested from {SCHEMA_TESTED_MIN}")

        for name in sorted(tables):
            if name in _KNOWN_TABLES or any(p.match(name) for p in _KNOWN_TABLE_PATTERNS):
                continue
            try:
                rows = con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            except sqlite3.Error:
                rows = None
            finding("unknown_tables").add(table=name, rows=rows)

        custom_columns: list[dict[str, Any]] = []
        if "custom_columns" in tables:
            for row in con.execute("SELECT id, label, name, datatype, is_multiple FROM custom_columns"):
                values = None
                if f"custom_column_{row['id']}" in tables:
                    try:
                        values = con.execute(f"SELECT count(*) FROM custom_column_{row['id']}").fetchone()[0]
                    except sqlite3.Error:
                        values = None
                entry = {"label": row["label"], "name": row["name"], "datatype": row["datatype"],
                         "is_multiple": bool(row["is_multiple"]), "values": values}
                custom_columns.append(entry)
                finding("custom_columns").add(**entry)

        book_cols = _columns(con, "books")
        books = [dict(r) for r in con.execute("SELECT * FROM books")]

        authors: dict[int, list[str]] = {}
        if {"authors", "books_authors_link"} <= tables:
            for book_id, name in con.execute(
                "SELECT l.book, a.name FROM books_authors_link l JOIN authors a ON a.id = l.author ORDER BY l.id"
            ):
                # Calibre stores a comma inside a name as "|".
                authors.setdefault(book_id, []).append((name or "").replace("|", ","))

        series: dict[int, str] = {}
        if {"series", "books_series_link"} <= tables:
            for book_id, name in con.execute(
                "SELECT l.book, s.name FROM books_series_link l JOIN series s ON s.id = l.series"
            ):
                series[book_id] = name

        isbn_of: dict[int, str] = {}
        if "identifiers" in tables:
            for book_id, val in con.execute("SELECT book, val FROM identifiers WHERE lower(type) = 'isbn'"):
                isbn_of[book_id] = val
        if "isbn" in book_cols:
            for b in books:
                if b.get("isbn") and b["id"] not in isbn_of:
                    isbn_of[b["id"]] = b["isbn"]

        formats: dict[int, list[tuple[str, str]]] = {}
        for book_id, fmt, name in con.execute("SELECT book, format, name FROM data"):
            formats.setdefault(book_id, []).append(((fmt or "").upper(), name or ""))
    except sqlite3.Error as exc:
        raise CalibreLibraryError("db_unreadable", f"metadata.db cannot be read: {exc}")
    finally:
        con.close()

    tome_pairs, tome_isbns = _tome_index(db)

    format_counts: dict[str, int] = {}
    referenced: set[Path] = set()
    size_bytes = 0
    importable = needs_conversion = skipped = 0
    seen_pairs: dict[tuple[str, str], list[dict[str, Any]]] = {}
    seen_series: dict[tuple[str, float], list[dict[str, Any]]] = {}

    total = len(books)
    for n, book in enumerate(books):
        if should_stop and should_stop():
            raise CheckCancelled()
        if on_progress and (n % 50 == 0 or n == total - 1):
            on_progress(n + 1, total)

        book_id = book["id"]
        title = (book.get("title") or "").strip()
        names = authors.get(book_id, [])
        author = " & ".join(names)
        ref = {"book_id": book_id, "title": title or None, "author": author or None}

        if not title or title.lower() == "unknown":
            finding("no_title").add(**ref)
        if not names or all(a.strip().lower() == "unknown" for a in names):
            finding("no_author").add(**ref)

        _, date_ok = _parse_year(book.get("pubdate"))
        if not date_ok:
            finding("bad_date").add(**ref, detail=str(book.get("pubdate"))[:40])

        pair = (_norm(title), _norm(names[0] if names else ""))
        if pair[0]:
            seen_pairs.setdefault(pair, []).append(ref)
        if book_id in series:
            try:
                idx = float(book.get("series_index") or 0)
            except (TypeError, ValueError):
                idx = 0.0
            seen_series.setdefault((series[book_id], idx), []).append(ref)

        isbn = re.sub(r"[^0-9Xx]", "", isbn_of.get(book_id, "")).upper()
        if (pair[0] and pair in tome_pairs) or (isbn and isbn in tome_isbns):
            finding("already_in_tome").add(**ref)

        rel = book.get("path") or ""
        if not _safe_rel(rel):
            finding("unsafe_path").add(**ref, path=rel)
            skipped += 1
            continue
        folder = root / rel
        book_formats = formats.get(book_id, [])
        if not book_formats:
            finding("no_formats").add(**ref, path=rel)
            skipped += 1
            continue
        if not folder.is_dir():
            finding("missing_folder").add(**ref, path=rel)
            skipped += 1
            continue

        if book.get("has_cover"):
            cover = folder / "cover.jpg"
            if not cover.is_file():
                finding("cover_missing").add(**ref, path=rel)
            else:
                try:
                    head = _read_head(cover, 12)
                    if not (head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n"):
                        finding("cover_unreadable").add(**ref, path=rel)
                except OSError:
                    finding("cover_unreadable").add(**ref, path=rel)

        usable: set[str] = set()
        for fmt, name in book_formats:
            format_counts[fmt] = format_counts.get(fmt, 0) + 1
            file_rel = f"{rel}/{name}.{fmt.lower()}"
            if not _safe_rel(name) or "/" in name or "\\" in name:
                finding("unsafe_path").add(**ref, path=file_rel)
                continue
            file_path = folder / f"{name}.{fmt.lower()}"
            item = {**ref, "path": file_rel, "format": fmt}
            referenced.add(file_path)
            try:
                if not file_path.is_file():
                    finding("missing_file").add(**item)
                    continue
                size = file_path.stat().st_size
                size_bytes += size
                if size == 0:
                    finding("empty_file").add(**item)
                    continue
                head = _read_head(file_path)
                if _magic_ok(fmt, head) is False:
                    finding("wrong_type").add(**item)
                    continue
                if fmt in _ZIP_FORMATS and head[:2] == b"PK":
                    state = _zip_state(file_path, fmt)
                    if state:
                        finding(state).add(**item)
                        continue
                if fmt in _PALM_FORMATS and _palm_drm(file_path):
                    finding("drm").add(**item)
                    continue
            except OSError as exc:
                finding("corrupt_file").add(**item, detail=str(exc)[:200])
                continue
            usable.add(fmt)

        if usable & READABLE:
            importable += 1
        elif usable & CONVERTIBLE:
            needs_conversion += 1
            finding("needs_conversion").add(**ref, formats=sorted(usable))
        elif usable:
            skipped += 1
            finding("unsupported_format").add(**ref, formats=sorted(usable))
        else:
            skipped += 1

    for pair_refs in seen_pairs.values():
        if len(pair_refs) > 1:
            for ref in pair_refs:
                finding("duplicate_in_calibre").add(**ref)
    for (series_name, idx), refs in seen_series.items():
        if len(refs) > 1:
            for ref in refs:
                finding("duplicate_series_index").add(**ref, series=series_name, series_index=idx)

    book_exts = {"." + f.lower() for f in READABLE | CONVERTIBLE} - {".txt", ".html"}
    for file_path in _walk_files(root):
        if should_stop and should_stop():
            raise CheckCancelled()
        if file_path.name in _CALIBRE_OWN or file_path.parent == root:
            continue
        if file_path.suffix.lower() in book_exts and file_path not in referenced:
            finding("orphan_file").add(path=str(file_path.relative_to(root)))

    order = {"error": 0, "warning": 1, "info": 2}
    ordered = sorted(findings.values(), key=lambda f: (order[f.severity], f.code))
    return {
        "library": {
            "path": str(root),
            "schema_version": schema,
            "schema_tested": SCHEMA_TESTED_MIN <= schema <= SCHEMA_TESTED_MAX,
            "books": total,
            "formats": dict(sorted(format_counts.items())),
            "size_bytes": size_bytes,
        },
        "outcome": {
            "importable": importable,
            "needs_conversion": needs_conversion,
            "skipped": skipped,
        },
        "findings": [f.as_dict() for f in ordered],
        "custom_columns": custom_columns,
    }
