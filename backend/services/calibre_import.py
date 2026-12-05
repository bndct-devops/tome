"""Import by copy from a Calibre library.

Copies every book the check counts as importable (``calibre_check.inspect_book``)
into Tome's library and takes Calibre's metadata with it. No internet fetch.

The Calibre folder is never written to: metadata.db is opened read-only by the
check's own code and the book files are only ever opened for reading. Each file
is copied to a hidden temp sibling of its destination, hashed while it is
copied, fsynced and then linked into place under a name that does not exist
yet, so nothing in Tome's library is ever overwritten. Each book is its own
database transaction; when it fails, the files copied for it are removed
again and the run goes on with the next book.

What was imported is recorded in ``calibre_imports`` (one row per Calibre
library, book and format), so a second run skips it.
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.services import calibre_check
from backend.services.calibre_check import (
    ITEM_CAP, READABLE, SCHEMA_TESTED_MAX, SCHEMA_TESTED_MIN, BookInspection, CalibreLibrary,
    FormatFile,
)

logger = logging.getLogger(__name__)

COPY_CHUNK = 1024 * 1024
# Free space the import leaves on the library volume besides what it copies:
# 2 % of the bytes to copy, at least 100 MB (covers, the database, the WAL).
SPACE_MARGIN_MIN = 100 * 1024 * 1024
SPACE_MARGIN_FRACTION = 0.02
BOOK_IDS_CAP = 200

_TMP_PREFIX = ".tome-calibre-"
_TMP_SUFFIX = ".part"

# The order a book's formats are taken in: the first is the "main" file
# (book type, content hash of the Book row, cover fallback, word count).
_FORMAT_ORDER = {"EPUB": 0, "MOBI": 1, "PDF": 2, "CBZ": 3, "CBR": 4}

# needs_conversion and not_importable are whole books that stay behind;
# formats_left_out are single formats of books that did come over.
SKIP_CODES = ("already_in_tome", "imported_before", "removed_in_tome", "needs_conversion", "not_importable",
              "formats_left_out")

Progress = Callable[[dict[str, Any]], None]
ShouldStop = Callable[[], bool]


class ImportRefused(Exception):
    """The import must not start. ``reason`` is a stable code for the API."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class CopyError(Exception):
    pass


@dataclass
class ImportOptions:
    library_id: Optional[int] = None
    book_type_id: Optional[int] = None
    reviewed: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"library_id": self.library_id, "book_type_id": self.book_type_id, "reviewed": self.reviewed}


# ── Tome's side ──────────────────────────────────────────────────────────────

def library_writable() -> bool:
    """Can Tome write to its library folder? False on a read-only mount.
    (Same test the bake-to-file tool uses.)"""
    try:
        return os.access(settings.library_dir, os.W_OK)
    except OSError:
        return False


def free_bytes() -> int:
    """Free bytes on the volume of Tome's library folder (0 when unknown)."""
    probe = Path(settings.library_dir)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return 0


def space_needed(nbytes: int) -> int:
    return nbytes + max(SPACE_MARGIN_MIN, int(nbytes * SPACE_MARGIN_FRACTION))


def _records(db: Session, library_key: str) -> dict[tuple[str, str], Any]:
    from backend.models.calibre_import import CalibreImport

    rows = db.query(CalibreImport).filter(CalibreImport.calibre_library_uuid == library_key).all()
    return {(r.calibre_book_uuid, r.format): r for r in rows}


# ── Before it starts ─────────────────────────────────────────────────────────

def preflight(path: Path, db: Session, *, confirm_untested_schema: bool = False) -> dict[str, int]:
    """Refuse an import that must not start, else return the planned counts.

    Cheap on purpose (it runs inside the request): the database checks, a
    stat of each readable file not imported before (``books``/``files``/
    ``bytes`` are that upper bound, used for the space check), and the full
    per-book inspection only until one book with work left is found, so a
    library whose only remaining books are damaged or copy-protected is
    ``nothing_to_import``. Raises ``ImportRefused`` or
    ``calibre_check.CalibreLibraryError``.
    """
    lib = calibre_check.open_library(path)
    if lib.journals or lib.immutable:
        raise ImportRefused("library_busy", "Calibre may be writing to this library right now. Close Calibre and try again.")
    if lib.integrity != ["ok"]:
        raise ImportRefused("integrity_failed", "SQLite reports damage in metadata.db. In Calibre: Library maintenance > Restore database.")
    if not (SCHEMA_TESTED_MIN <= lib.schema <= SCHEMA_TESTED_MAX) and not confirm_untested_schema:
        raise ImportRefused("schema_untested", f"This library's schema (version {lib.schema}) is outside the versions Tome was tested with. Confirm to import anyway.")
    if not library_writable():
        raise ImportRefused("read_only", "Tome cannot write to its library folder.")

    records = _records(db, lib.library_key)
    removed = _removed_books(records)
    books = files = nbytes = 0
    candidates: list[dict[str, Any]] = []
    for book in lib.books:
        rel = book.get("path") or ""
        key = lib.book_key(book)
        if not calibre_check._safe_rel(rel) or key in removed:
            continue
        found = False
        for fmt, name in lib.formats.get(book["id"], []):
            if fmt not in READABLE or (key, fmt) in records:
                continue
            if not calibre_check._safe_rel(name) or "/" in name or "\\" in name:
                continue
            try:
                size = (lib.root / rel / f"{name}.{fmt.lower()}").stat().st_size
            except OSError:
                continue
            if size == 0:
                continue
            found = True
            files += 1
            nbytes += size
        if found:
            books += 1
            candidates.append(book)

    def has_work(book: dict[str, Any]) -> bool:
        insp = calibre_check.inspect_book(lib, book)
        key = lib.book_key(book)
        return insp.status == "importable" and any((key, f.fmt) not in records for f in insp.readable)

    if not any(has_work(book) for book in candidates):
        raise ImportRefused("nothing_to_import", "There is nothing in this library that Tome has not imported already.")
    if space_needed(nbytes) > free_bytes():
        raise ImportRefused("no_space", "There is not enough free space in Tome's library folder for these books.")
    return {"books": books, "files": files, "bytes": nbytes}


def _removed_books(records: dict[tuple[str, str], Any]) -> set[str]:
    """Calibre books whose Tome book was deleted since they were imported."""
    alive: set[str] = set()
    seen: set[str] = set()
    for (book_key, _fmt), row in records.items():
        seen.add(book_key)
        if row.book_id is not None:
            alive.add(book_key)
    return seen - alive


# ── Calibre's metadata, in Tome's shape ──────────────────────────────────────

_BLOCK_END = re.compile(r"(?i)</(p|div|h[1-6]|li|blockquote|tr|ul|ol)\s*>")
_BR = re.compile(r"(?i)<br\s*/?>")


def comments_to_text(raw: Optional[str]) -> Optional[str]:
    """Calibre keeps the description as HTML. Tome stores and shows plain
    text, like the EPUB reader and the metadata fetchers do; paragraphs stay
    apart by a blank line."""
    if not raw:
        return None
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    text = _BR.sub("\n", text)
    text = _BLOCK_END.sub("\n\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text or None


def _clean_isbn(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    val = re.sub(r"[^0-9Xx]", "", raw).upper()
    return val if len(val) in (10, 13) else None


def calibre_metadata(lib: CalibreLibrary, book: dict[str, Any]) -> dict[str, Any]:
    """Tome's Book fields from Calibre's record. Calibre wins over the file."""
    from backend.services.languages import normalize_language

    book_id = book["id"]
    title = (book.get("title") or "").strip()
    authors = [a.strip() for a in lib.authors.get(book_id, []) if a.strip() and a.strip().lower() != "unknown"]
    series = (lib.series.get(book_id) or "").strip() or None
    series_index = None
    if series:
        try:
            series_index = float(book.get("series_index"))
        except (TypeError, ValueError):
            series_index = None
    year, _ = calibre_check._parse_year(book.get("pubdate"))
    langs = lib.languages.get(book_id) or []
    tags: list[str] = []
    seen: set[str] = set()
    for tag in lib.tags.get(book_id, []):
        tag = tag.strip()
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return {
        "title": title if title and title.lower() != "unknown" else None,
        # Several authors are one string joined with ", ", as the EPUB reader
        # and the fetchers store them (layout.first_author splits it again).
        "author": ", ".join(authors) or None,
        "series": series,
        "series_index": series_index,
        "isbn": _clean_isbn(lib.isbn_of.get(book_id)),
        "publisher": (lib.publisher.get(book_id) or "").strip() or None,
        "description": comments_to_text(lib.comments.get(book_id)),
        "language": normalize_language(langs[0]) if langs else None,
        "year": year,
        "tags": tags,
    }


# ── Copying ──────────────────────────────────────────────────────────────────

@dataclass
class Placed:
    src: FormatFile
    path: Path          # the file in Tome's library
    sha256: str
    size: int
    adopted: bool       # the file was there already (left by an earlier crash)


@dataclass
class _Created:
    files: list[Path] = field(default_factory=list)
    dirs: list[Path] = field(default_factory=list)
    cover: Optional[Path] = None

    def undo(self, keep: Optional[Callable[[Path], bool]] = None) -> None:
        """Remove what this book put on disk. ``keep`` protects a file that
        something else (a library scan running at the same moment) registered
        in Tome meanwhile: deleting it would leave a book without its file."""
        for p in self.files:
            try:
                if keep is not None and keep(p):
                    continue
            except Exception:
                continue
            try:
                p.unlink(missing_ok=True)
            except OSError:
                logger.warning("calibre import: could not remove %s", p)
        if self.cover is not None:
            try:
                self.cover.unlink(missing_ok=True)
            except OSError:
                pass
        self.prune_dirs()

    def prune_dirs(self) -> None:
        """Remove the folders made for this book that stayed empty."""
        for d in sorted(self.dirs, key=lambda d: len(d.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass


def _make_dirs(folder: Path, created: _Created) -> None:
    missing: list[Path] = []
    probe = folder
    while not probe.exists():
        missing.append(probe)
        probe = probe.parent
    folder.mkdir(parents=True, exist_ok=True)
    created.dirs.extend(missing)


def _sweep_stale_temps(folder: Path) -> None:
    """Remove temp files a crashed earlier run left in this folder."""
    try:
        for entry in folder.iterdir():
            if entry.name.startswith(_TMP_PREFIX) and entry.name.endswith(_TMP_SUFFIX) and entry.is_file():
                entry.unlink(missing_ok=True)
    except OSError:
        pass


def copy_hashed(src: Path, folder: Path) -> tuple[Path, str, int]:
    """Copy ``src`` to a new temp file in ``folder``, hashing the bytes as
    they pass. fsyncs, confirms the size and that the source did not change
    meanwhile. Returns (temp path, sha256, size). Leaves nothing behind on
    failure. The source is opened read-only and read once."""
    tmp = folder / f"{_TMP_PREFIX}{uuid.uuid4().hex}{_TMP_SUFFIX}"
    digest = hashlib.sha256()
    copied = 0
    try:
        before = os.stat(src)
        with open(src, "rb") as fin, open(tmp, "xb") as fout:
            while chunk := fin.read(COPY_CHUNK):
                digest.update(chunk)
                fout.write(chunk)
                copied += len(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        after = os.stat(src)
        if (copied != before.st_size or after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns):
            raise CopyError("The file changed while it was copied.")
        if tmp.stat().st_size != copied:
            raise CopyError("The copy has a different size than the source.")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, digest.hexdigest(), copied


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def place_new(tmp: Path, dest: Path) -> Path:
    """Give the temp file its final name without ever replacing a file:
    ``dest``, else ``dest (2)``, ``dest (3)`` ... A hard link fails when the
    name exists, so no check-then-write race; on a filesystem without hard
    links the name is checked and the temp file renamed with os.replace."""
    stem, suffix, parent = dest.stem, dest.suffix, dest.parent
    candidate, n = dest, 2
    while True:
        try:
            os.link(tmp, candidate)
        except FileExistsError:
            candidate = parent / f"{stem} ({n}){suffix}"
            n += 1
            continue
        except OSError:
            if os.path.lexists(candidate):
                candidate = parent / f"{stem} ({n}){suffix}"
                n += 1
                continue
            os.replace(tmp, candidate)
            _fsync_dir(parent)
            return candidate
        tmp.unlink()
        _fsync_dir(parent)
        return candidate


def _registered(db: Session, path: Path) -> bool:
    """True when a BookFile row points at ``path``."""
    from backend.models.book import BookFile

    return db.query(BookFile.id).filter(BookFile.file_path == str(path.resolve())).first() is not None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(COPY_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _known_path(db: Session, path: Path) -> bool:
    from backend.models.book import BookFile

    return db.query(BookFile.id).filter(BookFile.file_path == str(path.resolve())).first() is not None


def _adoptable(db: Session, dest: Path, size: int, sha: str) -> bool:
    """An identical file no BookFile points at: what a crash after the copy
    but before the database write leaves behind."""
    try:
        if not dest.is_file() or dest.is_symlink() or dest.stat().st_size != size:
            return False
        if _known_path(db, dest):
            return False
        return _sha256(dest) == sha
    except OSError:
        return False


def _file_with_hash(db: Session, sha: str) -> Optional[Any]:
    """The BookFile that already holds these bytes, if any."""
    from backend.models.book import Book, BookFile

    bf = db.query(BookFile).filter(BookFile.content_hash == sha).order_by(BookFile.id).first()
    if bf is not None:
        return bf
    book = db.query(Book).filter(Book.content_hash == sha).order_by(Book.id).first()
    if book is not None and book.files:
        return sorted(book.files, key=lambda f: f.id)[0]
    return None


def _cbz_is_manga(path: Path) -> bool:
    """The ComicInfo manga flag, as the upload path reads it (zip directory
    and one small member; the source is only read)."""
    from backend.services.metadata import _parse_comic_info_xml

    try:
        with zipfile.ZipFile(path) as zf:
            name = next((n for n in zf.namelist() if n.lower() == "comicinfo.xml"), None)
            if name is None:
                return False
            return bool(_parse_comic_info_xml(zf.read(name)).get("_is_manga"))
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError):
        return False


# ── The run ──────────────────────────────────────────────────────────────────

class _Report:
    def __init__(self) -> None:
        self.books = 0
        self.files = 0
        self.bytes = 0
        self.added_formats = 0
        self.skipped: dict[str, dict[str, Any]] = {}
        self.failed: dict[str, Any] = {"count": 0, "items": []}
        self.book_ids: list[int] = []

    def skip(self, code: str, ref: dict[str, Any], *, formats: Optional[list[str]] = None,
             detail: Optional[str] = None) -> None:
        entry = self.skipped.setdefault(code, {"code": code, "count": 0, "items": []})
        entry["count"] += 1
        if len(entry["items"]) < ITEM_CAP:
            item = dict(ref)
            if formats is not None:
                item["formats"] = formats
            if detail:
                item["detail"] = detail
            entry["items"].append(item)

    def fail(self, ref: dict[str, Any], error: str) -> None:
        self.failed["count"] += 1
        if len(self.failed["items"]) < ITEM_CAP:
            self.failed["items"].append({**ref, "error": error})

    def as_dict(self) -> dict[str, Any]:
        skipped = []
        for code in SKIP_CODES:
            entry = self.skipped.get(code)
            if entry:
                skipped.append({**entry, "truncated": entry["count"] > len(entry["items"])})
        return {
            "imported": {"books": self.books, "files": self.files, "bytes": self.bytes},
            "added_formats": self.added_formats,
            "skipped": skipped,
            "failed": {**self.failed, "truncated": self.failed["count"] > len(self.failed["items"])},
            "book_ids": list(self.book_ids),
        }


class _Run:
    def __init__(self, db: Session, lib: CalibreLibrary, options: ImportOptions, user_id: Optional[int],
                 on_progress: Optional[Progress], should_stop: Optional[ShouldStop]) -> None:
        self.db = db
        self.lib = lib
        self.options = options
        self.user_id = user_id
        self.on_progress = on_progress
        self.should_stop = should_stop or (lambda: False)
        self.report = _Report()
        self.records = _records(db, lib.library_key)
        self.by_book: dict[str, list[Any]] = {}
        for (book_key, _fmt), row in self.records.items():
            self.by_book.setdefault(book_key, []).append(row)
        self.progress = {"books_done": 0, "books_total": 0, "bytes_done": 0, "bytes_total": 0, "current": None}
        self._types: dict[int, Any] = {}

    def _emit(self, **values: Any) -> None:
        self.progress.update(values)
        if self.on_progress:
            self.on_progress(dict(self.progress))

    # Book type and libraries are looked up (and a type's library created,
    # which commits) before a book's own transaction starts.
    def _book_type(self, primary: FormatFile) -> Any:
        from backend.models.library import BookType
        from backend.services.book_types import detect_book_type

        if self.options.book_type_id:
            return self.db.get(BookType, self.options.book_type_id)
        fmt = primary.fmt.lower()
        is_manga = fmt == "cbz" and _cbz_is_manga(primary.path)
        return detect_book_type(self.db, fmt=fmt, is_manga=is_manga)

    def _libraries_for(self, book_type: Any) -> list[Any]:
        from backend.models.library import Library
        from backend.services.book_types import get_or_create_type_library

        libs: list[Any] = []
        if book_type is not None:
            libs.append(get_or_create_type_library(self.db, book_type))
        if self.options.library_id:
            lib = self.db.get(Library, self.options.library_id)
            if lib is not None and lib not in libs:
                libs.append(lib)
        return libs

    def run(self) -> tuple[dict[str, Any], bool]:
        """Returns (result, cancelled)."""
        work: list[tuple[dict[str, Any], BookInspection]] = []
        for book in self.lib.books:
            insp = calibre_check.inspect_book(self.lib, book)
            ref = self.lib.ref(book)
            if insp.status == "importable":
                work.append((book, insp))
                self._report_left_out(ref, insp)
            elif insp.status == "needs_conversion":
                self.report.skip("needs_conversion", ref,
                                 formats=sorted({f.fmt for f in insp.usable}))
            else:
                codes = sorted({code for code, _ in insp.problems if not code.startswith("cover_")})
                self.report.skip("not_importable", ref,
                                 formats=sorted(set(insp.seen_formats)) or None,
                                 detail=", ".join(codes) or None)

        self._emit(books_total=len(work),
                   bytes_total=sum(f.size for _, insp in work for f in insp.readable))

        cancelled = False
        for book, insp in work:
            if self.should_stop():
                cancelled = True
                break
            ref = self.lib.ref(book)
            self._emit(current=ref["title"] or (insp.readable[0].name if insp.readable else None))
            before = self.progress["bytes_done"]
            try:
                self._import_book(book, insp, ref)
            except Exception as exc:  # one bad book never ends the run
                logger.exception("calibre import: book %s failed", book["id"])
                self.report.fail(ref, f"{type(exc).__name__}: {exc}"[:300])
            self._emit(books_done=self.progress["books_done"] + 1,
                       bytes_done=before + sum(f.size for f in insp.readable), current=None)
        return self.report.as_dict(), cancelled

    def _report_left_out(self, ref: dict[str, Any], insp: BookInspection) -> None:
        """Formats of an imported book that stay behind."""
        convertible = sorted({f.fmt for f in insp.usable if f.fmt not in READABLE})
        broken: dict[str, str] = {}
        for code, item in insp.problems:
            fmt = item.get("format")
            if fmt:
                broken.setdefault(fmt, code)
        if not convertible and not broken:
            return
        # Its own group: the book itself comes over, so it must not count
        # among the books that were not imported.
        reasons = sorted(set(broken.values()) | ({"needs_conversion"} if convertible else set()))
        self.report.skip("formats_left_out", ref, formats=sorted(set(convertible) | set(broken)),
                         detail=", ".join(reasons))

    def _import_book(self, book: dict[str, Any], insp: BookInspection, ref: dict[str, Any]) -> None:
        from backend.models.book import Book

        db = self.db
        key = self.lib.book_key(book)
        files = sorted(insp.readable, key=lambda f: (_FORMAT_ORDER.get(f.fmt, 9), f.fmt))

        mine = self.by_book.get(key, [])
        if mine and all(r.book_id is None for r in mine):
            self.report.skip("removed_in_tome", ref, formats=[f.fmt for f in files])
            return
        target: Optional[Book] = None
        for r in mine:
            if r.book_id is not None:
                target = db.get(Book, r.book_id)
                if target is not None:
                    break

        before = [f.fmt for f in files if (key, f.fmt) in self.records]
        if before:
            self.report.skip("imported_before", ref, formats=before)
        todo = [f for f in files if (key, f.fmt) not in self.records]
        if not todo:
            return

        meta = calibre_metadata(self.lib, book)
        book_type = target.book_type if target is not None else self._book_type(todo[0])
        libraries = self._libraries_for(book_type) if target is None else []

        from backend.services.book_types import type_layout
        from backend.services.organizer import get_library_path

        layout = type_layout(book_type)
        path_meta = {k: meta[k] for k in ("title", "author", "series", "series_index", "year")}
        if not path_meta["title"]:
            path_meta["title"] = todo[0].name

        created = _Created()
        placed: list[Placed] = []
        dups: list[tuple[FormatFile, Any]] = []
        try:
            for f in todo:
                rel = get_library_path(path_meta, f"{f.name}.{f.fmt.lower()}", layout)
                dest = Path(settings.library_dir) / rel
                _make_dirs(dest.parent, created)
                _sweep_stale_temps(dest.parent)
                tmp, sha, size = copy_hashed(f.path, dest.parent)
                try:
                    if size != f.size:
                        raise CopyError("The file changed after the check.")
                    existing = _file_with_hash(db, sha)
                    if existing is not None:
                        tmp.unlink()
                        dups.append((f, existing))
                        continue
                    if _adoptable(db, dest, size, sha):
                        tmp.unlink()
                        placed.append(Placed(f, dest, sha, size, adopted=True))
                        continue
                    final = place_new(tmp, dest)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                created.files.append(final)
                placed.append(Placed(f, final, sha, size, adopted=False))

            if target is None and dups:
                target = db.get(Book, dups[0][1].book_id)
            self._write(book, insp, meta, key, target, book_type, libraries, placed, dups, created)
        except BaseException:
            created.undo(keep=lambda p: _registered(db, p))
            raise
        created.prune_dirs()

        for f, existing in dups:
            self.report.skip("already_in_tome", {**ref, "tome_book_id": existing.book_id}, formats=[f.fmt])

    def _write(self, book: dict[str, Any], insp: BookInspection, meta: dict[str, Any], key: str,
               target: Any, book_type: Any, libraries: list[Any], placed: list[Placed],
               dups: list[tuple[FormatFile, Any]], created: _Created) -> None:
        """All database work of one book, in one transaction."""
        from backend.models.book import Book, BookFile, BookTag
        from backend.models.calibre_import import CalibreImport
        from backend.services.ko_hash import ko_partial_md5, record_ko_hash

        db = self.db
        savepoint = db.begin_nested()
        new_book: Optional[Book] = None
        try:
            if target is None and placed:
                new_book = self._create_book(meta, insp, book_type, libraries, placed, created)
                owner = new_book
            else:
                owner = target

            new_rows: list[CalibreImport] = []
            file_rows: list[tuple[Placed, BookFile]] = []
            for p in placed:
                bf = BookFile(
                    book_id=owner.id,
                    file_path=str(p.path.resolve()),
                    format=p.src.fmt.lower(),
                    file_size=p.size,
                    content_hash=p.sha256,
                )
                db.add(bf)
                file_rows.append((p, bf))
                record_ko_hash(db, owner.id, ko_partial_md5(p.path), "raw")
            db.flush()
            for p, bf in file_rows:
                new_rows.append(CalibreImport(
                    calibre_library_uuid=self.lib.library_key, calibre_book_id=book["id"],
                    calibre_book_uuid=key, format=p.src.fmt, source_size=p.size,
                    outcome="adopted" if p.adopted else "imported",
                    book_id=owner.id, book_file_id=bf.id,
                ))
            for f, existing in dups:
                new_rows.append(CalibreImport(
                    calibre_library_uuid=self.lib.library_key, calibre_book_id=book["id"],
                    calibre_book_uuid=key, format=f.fmt, source_size=f.size,
                    outcome="already_in_tome", book_id=existing.book_id, book_file_id=existing.id,
                ))
            for row in new_rows:
                db.add(row)

            if new_book is not None:
                from backend.services.fts import index_book
                from backend.services.wish_matcher import match_on_book_created

                for tag in meta["tags"]:
                    db.add(BookTag(book_id=new_book.id, tag=tag, source="calibre"))
                db.flush()
                index_book(db, new_book, tags=meta["tags"])
                match_on_book_created(db, new_book)
            db.flush()
            savepoint.commit()
        except BaseException:
            # A failed flush (a unique constraint, say) deactivates the
            # savepoint without rolling it back, and the session stays unusable
            # until that happens. So roll it back whatever its state; if that
            # is impossible, roll back the whole transaction (every book
            # commits on its own, so nothing of an earlier book is lost).
            try:
                savepoint.rollback()
            except Exception:
                db.rollback()
            raise
        try:
            db.commit()
        except BaseException:
            db.rollback()
            raise

        for row in new_rows:
            self.records[(row.calibre_book_uuid, row.format)] = row
            self.by_book.setdefault(row.calibre_book_uuid, []).append(row)
        nbytes = sum(p.size for p in placed)
        self.report.files += len(placed)
        self.report.bytes += nbytes
        if new_book is not None:
            self.report.books += 1
            if len(self.report.book_ids) < BOOK_IDS_CAP:
                self.report.book_ids.append(new_book.id)
        elif placed:
            self.report.added_formats += len(placed)

    def _create_book(self, meta: dict[str, Any], insp: BookInspection, book_type: Any,
                     libraries: list[Any], placed: list[Placed], created: _Created) -> Any:
        from backend.models.book import Book
        from backend.services.chapters import replace_book_chapters
        from backend.services.cover_color import refresh_cover_color
        from backend.services.metadata import (
            count_pages_fixed_layout, count_words_epub, extract_chapters_epub, extract_metadata, save_cover,
        )

        db = self.db
        main = placed[0]
        covers_dir = Path(settings.covers_dir)

        cover_path: Optional[str] = None
        if insp.cover is not None:
            target_cover = covers_dir / f"{main.sha256[:16]}.jpg"
            existed = target_cover.exists()
            try:
                data = insp.cover.read_bytes()
            except OSError:
                data = b""
            if data:
                cover_path = save_cover(data, covers_dir, main.sha256)
                if cover_path and not existed:
                    created.cover = covers_dir / cover_path

        file_meta: dict[str, Any] = {}
        if cover_path is None:
            # No usable cover.jpg: take it from the book file, as the check says.
            target_cover = covers_dir / f"{main.sha256[:16]}.jpg"
            existed = target_cover.exists()
            file_meta = extract_metadata(main.path, covers_dir, content_hash=main.sha256)
            cover_path = file_meta.get("cover_path")
            if cover_path and not existed:
                created.cover = covers_dir / cover_path

        title = meta["title"] or file_meta.get("title") or main.src.name
        reviewed = self.options.reviewed and bool(meta["title"]) and bool(meta["author"])
        new_book = Book(
            title=title,
            author=meta["author"],
            series=meta["series"],
            series_index=meta["series_index"],
            isbn=meta["isbn"],
            publisher=meta["publisher"],
            description=meta["description"],
            language=meta["language"],
            year=meta["year"],
            cover_path=cover_path,
            content_hash=main.sha256,
            status="active",
            is_reviewed=reviewed,
            added_by=self.user_id,
            book_type_id=book_type.id if book_type is not None else None,
        )
        refresh_cover_color(new_book)
        db.add(new_book)
        db.flush()

        # What only the file can give, derived as the ingest path does.
        epub = next((p for p in placed if p.src.fmt == "EPUB"), None)
        if epub is not None:
            new_book.word_count = count_words_epub(epub.path)
            replace_book_chapters(db, new_book.id, extract_chapters_epub(epub.path))
        fixed = next((p for p in placed if p.src.fmt in ("PDF", "CBZ", "CBR")), None)
        if fixed is not None:
            new_book.page_count = count_pages_fixed_layout(fixed.path)

        for library in libraries:
            if library not in new_book.libraries:
                new_book.libraries.append(library)
        return new_book


def run_import(
    path: Path,
    db: Session,
    options: ImportOptions,
    *,
    user_id: Optional[int] = None,
    on_progress: Optional[Progress] = None,
    should_stop: Optional[ShouldStop] = None,
) -> tuple[dict[str, Any], bool]:
    """Import the library at ``path``. Returns (result, cancelled).

    Raises ``calibre_check.CalibreLibraryError`` when the library cannot be
    read at all; anything that goes wrong with one book is in the result."""
    lib = calibre_check.open_library(path, integrity=False)
    return _Run(db, lib, options, user_id, on_progress, should_stop).run()
