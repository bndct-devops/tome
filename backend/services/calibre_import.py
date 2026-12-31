"""Import from a Calibre library, by copy or by reference.

Takes every book the check counts as importable (``calibre_check.inspect_book``)
with Calibre's metadata. No internet fetch. Two modes:

- ``copy`` copies the files into Tome's library.
- ``reference`` leaves them where they are: each file is hashed in place and
  its ``BookFile`` points into the Calibre folder with ``external`` set, so
  nothing in Tome ever moves, renames, rewrites or deletes it.

Every run, in both modes, re-links referenced files that Calibre has moved
(it renames a book's folder and files when its title or author changes), and
a copy run brings referenced files into Tome's library (the Calibre file stays
as it is).

The Calibre folder is never written to, in either mode: metadata.db is opened read-only by the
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
    FormatFile, Reference, same_file_path,
)

logger = logging.getLogger(__name__)

COPY_CHUNK = 1024 * 1024
# Free space the import leaves on the library volume besides what it copies:
# 2 % of the bytes to copy, at least 100 MB (covers, the database, the WAL).
SPACE_MARGIN_MIN = 100 * 1024 * 1024
SPACE_MARGIN_FRACTION = 0.02
BOOK_IDS_CAP = 200

MODE_COPY = "copy"
MODE_REFERENCE = "reference"
MODES = (MODE_COPY, MODE_REFERENCE)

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
    mode: str = MODE_COPY  # "copy" | "reference"

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"unknown import mode: {self.mode!r}")

    def as_dict(self) -> dict[str, Any]:
        return {"library_id": self.library_id, "book_type_id": self.book_type_id, "reviewed": self.reviewed,
                "mode": self.mode}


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

def preflight(path: Path, db: Session, *, mode: str = MODE_COPY,
              confirm_untested_schema: bool = False) -> dict[str, Any]:
    """Refuse an import that must not start, else return the planned counts.

    Cheap on purpose (it runs inside the request): the database checks, a
    stat of each readable file not imported before (``books``/``files``/
    ``bytes`` are that upper bound, used for the space check), and the full
    per-book inspection only until one book with work left is found, so a
    library whose only remaining books are damaged or copy-protected is
    ``nothing_to_import``. ``referenced`` are the files Tome uses from this
    library by reference (what a copy run brings in), ``moved`` those of them
    Calibre has moved since (a run of either mode re-links them). A reference
    run writes nothing to Tome's library folder, so ``read_only`` and
    ``no_space`` do not apply to it. Raises ``ImportRefused`` or
    ``calibre_check.CalibreLibraryError``.
    """
    if mode not in MODES:
        raise ValueError(f"unknown import mode: {mode!r}")
    lib = calibre_check.open_library(path)
    if lib.journals or lib.immutable:
        raise ImportRefused("library_busy", "Calibre may be writing to this library right now. Close Calibre and try again.")
    if lib.integrity != ["ok"]:
        raise ImportRefused("integrity_failed", "SQLite reports damage in metadata.db. In Calibre: Library maintenance > Restore database.")
    if not (SCHEMA_TESTED_MIN <= lib.schema <= SCHEMA_TESTED_MAX) and not confirm_untested_schema:
        raise ImportRefused("schema_untested", f"This library's schema (version {lib.schema}) is outside the versions Tome was tested with. Confirm to import anyway.")
    if mode == MODE_COPY and not library_writable():
        raise ImportRefused("read_only", "Tome cannot write to its library folder.")

    records = _records(db, lib.library_key)
    removed = _removed_books(records)
    refs = calibre_check.referenced_files(db, lib.library_key)
    books = files = nbytes = 0
    ref_books = ref_files = ref_bytes = moved = 0
    candidates: list[dict[str, Any]] = []
    for book in lib.books:
        rel = book.get("path") or ""
        key = lib.book_key(book)
        if not calibre_check._safe_rel(rel) or key in removed:
            continue
        found = False
        used = 0
        for fmt, name in lib.formats.get(book["id"], []):
            if fmt not in READABLE:
                continue
            if not calibre_check._safe_rel(name) or "/" in name or "\\" in name:
                continue
            if (key, fmt) in records and (key, fmt) not in refs:
                continue
            current = lib.root / rel / f"{name}.{fmt.lower()}"
            try:
                size = current.stat().st_size
            except OSError:
                continue
            if size == 0:
                continue
            held = refs.get((key, fmt))
            if held is not None:
                used += 1
                ref_files += 1
                ref_bytes += size
                if not same_file_path(current, held.file_path):
                    moved += 1
                continue
            found = True
            files += 1
            nbytes += size
        if used:
            ref_books += 1
        if found:
            books += 1
            candidates.append(book)

    def has_work(book: dict[str, Any]) -> bool:
        insp = calibre_check.inspect_book(lib, book)
        key = lib.book_key(book)
        return insp.status == "importable" and any((key, f.fmt) not in records for f in insp.readable)

    # A copy run also has work when it can bring referenced files in; a run
    # of either mode when it can re-link moved ones.
    other_work = moved > 0 or (mode == MODE_COPY and ref_files > 0)
    if not other_work and not any(has_work(book) for book in candidates):
        raise ImportRefused("nothing_to_import", "There is nothing in this library that Tome has not imported already.")
    if mode == MODE_COPY and space_needed(nbytes + ref_bytes) > free_bytes():
        raise ImportRefused("no_space", "There is not enough free space in Tome's library folder for these books.")
    return {"books": books, "files": files, "bytes": nbytes,
            "referenced": {"books": ref_books, "files": ref_files, "bytes": ref_bytes}, "moved": moved}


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
    path: Path          # the file in Tome's library (the Calibre file when external)
    sha256: str
    size: int
    adopted: bool       # the file was there already (left by an earlier crash)
    external: bool = False  # used where it is, in the Calibre folder


@dataclass
class _Relink:
    src: FormatFile     # where Calibre has the file now
    held: Reference     # what Tome holds
    sha256: Optional[str]  # new hash, only when the size changed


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


def place_new(tmp: Path, dest: Path, taken: Optional[Callable[[Path], bool]] = None) -> Path:
    """Give the temp file its final name without ever replacing a file:
    ``dest``, else ``dest (2)``, ``dest (3)`` ... A hard link fails when the
    name exists, so no check-then-write race; on a filesystem without hard
    links the name is checked and the temp file renamed with os.replace.
    ``taken`` names further names to pass over, although no file is there.

    Once the file has its name, a temp file that cannot be removed is only
    logged: some network shares let Tome create files but not delete them. A
    rename needs that right too, so there the file is copied to its name."""
    stem, suffix, parent = dest.stem, dest.suffix, dest.parent
    candidate, n = dest, 2
    while True:
        if taken is not None and taken(candidate):
            candidate = parent / f"{stem} ({n}){suffix}"
            n += 1
            continue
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
            try:
                os.replace(tmp, candidate)
            except PermissionError:
                try:
                    _copy_new(tmp, candidate)
                except FileExistsError:
                    continue
                _remove_temp(tmp)
            _fsync_dir(parent)
            return candidate
        _remove_temp(tmp)
        _fsync_dir(parent)
        return candidate


def _copy_new(src: Path, dest: Path) -> None:
    """Copy to a name that must be free, for a folder where nothing can be
    renamed. A failed copy is taken away again as far as the folder allows."""
    with open(src, "rb") as fin, open(dest, "xb") as fout:
        try:
            shutil.copyfileobj(fin, fout, COPY_CHUNK)
            fout.flush()
            os.fsync(fout.fileno())
        except BaseException:
            _remove_temp(dest)
            raise


def _remove_temp(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("could not remove %s: %s", path, exc)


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


def hash_in_place(src: Path) -> tuple[str, int]:
    """sha256 and size of a file read where it is, for an import by
    reference. Opened read-only and read once; fails when the file changed
    while it was read."""
    digest = hashlib.sha256()
    read = 0
    before = os.stat(src)
    with open(src, "rb") as fh:
        while chunk := fh.read(COPY_CHUNK):
            digest.update(chunk)
            read += len(chunk)
    after = os.stat(src)
    if (read != before.st_size or after.st_size != before.st_size
            or after.st_mtime_ns != before.st_mtime_ns):
        raise CopyError("The file changed while it was read.")
    return digest.hexdigest(), read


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
    def __init__(self, mode: str = MODE_COPY) -> None:
        self.mode = mode
        self.books = 0
        self.files = 0
        self.bytes = 0
        self.added_formats = 0
        self.relinked = 0
        self.copied_in = {"books": 0, "files": 0, "bytes": 0}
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
            "mode": self.mode,
            "imported": {"books": self.books, "files": self.files, "bytes": self.bytes},
            "added_formats": self.added_formats,
            "relinked": self.relinked,
            "copied_in": dict(self.copied_in),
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
        self.report = _Report(options.mode)
        self.reference = options.mode == MODE_REFERENCE
        self.records = _records(db, lib.library_key)
        # Files used by reference, by (book uuid, format): re-linked when
        # Calibre moved them, brought in by a copy run.
        self.refs: dict[tuple[str, str], Reference] = calibre_check.referenced_files(db, lib.library_key)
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

        # Files Tome uses where they are: re-link the ones Calibre moved (its
        # own small transaction, so a failure later in this book keeps it),
        # and in a copy run bring them into Tome's library.
        used = [(f, self.refs[(key, f.fmt)]) for f in files if (key, f.fmt) in self.refs]
        if used:
            self._relink(used)
            used = [(f, self.refs[(key, f.fmt)]) for f, _ in used if (key, f.fmt) in self.refs]
        bring = used if not self.reference else []
        bring_fmts = {f.fmt for f, _ in bring}

        target: Optional[Book] = None
        for r in mine:
            if r.book_id is not None:
                target = db.get(Book, r.book_id)
                if target is not None:
                    break

        before = [f.fmt for f in files if (key, f.fmt) in self.records and f.fmt not in bring_fmts]
        if before:
            self.report.skip("imported_before", ref, formats=before)
        todo = [f for f in files if (key, f.fmt) not in self.records]
        if not todo and not bring:
            return

        meta = calibre_metadata(self.lib, book)
        book_type = None
        libraries: list[Any] = []
        if todo:
            book_type = target.book_type if target is not None else self._book_type(todo[0])
            libraries = self._libraries_for(book_type) if target is None else []

        from backend.services.book_types import type_layout
        from backend.services.organizer import get_library_path

        layout = type_layout(book_type)
        path_meta = {k: meta[k] for k in ("title", "author", "series", "series_index", "year")}
        if not path_meta["title"]:
            path_meta["title"] = todo[0].name if todo else book.get("title") or ""

        created = _Created()
        placed: list[Placed] = []
        dups: list[tuple[FormatFile, Any]] = []
        brought: list[tuple[Reference, Placed]] = []
        try:
            for f in todo:
                if self.reference:
                    # Nothing is written anywhere: the file is hashed where it is.
                    sha, size = hash_in_place(f.path)
                    if size != f.size:
                        raise CopyError("The file changed after the check.")
                    existing = _file_with_hash(db, sha)
                    if existing is not None:
                        dups.append((f, existing))
                        continue
                    placed.append(Placed(f, f.path.resolve(), sha, size, adopted=False, external=True))
                    continue
                rel = get_library_path(path_meta, f"{f.name}.{f.fmt.lower()}", layout)
                dest = Path(settings.library_dir) / rel
                final, sha, size, adopted = self._copy_into_library(f, dest, created)
                if final is None:
                    dups.append((f, _file_with_hash(db, sha)))
                    continue
                placed.append(Placed(f, final, sha, size, adopted=adopted))

            for f, held in bring:
                owner = db.get(Book, held.book_id)
                if owner is None:
                    continue
                owner_meta = {"title": owner.title, "author": owner.author, "series": owner.series,
                              "series_index": owner.series_index, "year": owner.year}
                rel = get_library_path(owner_meta, f"{f.name}.{f.fmt.lower()}", type_layout(owner.book_type))
                dest = Path(settings.library_dir) / rel
                final, sha, size, adopted = self._copy_into_library(f, dest, created, dedupe=False)
                brought.append((held, Placed(f, final, sha, size, adopted=adopted)))

            if target is None and dups:
                target = db.get(Book, dups[0][1].book_id)
            self._write(book, insp, meta, key, target, book_type, libraries, placed, dups, created, brought)
        except BaseException:
            created.undo(keep=lambda p: _registered(db, p))
            raise
        created.prune_dirs()

        for f, existing in dups:
            self.report.skip("already_in_tome", {**ref, "tome_book_id": existing.book_id}, formats=[f.fmt])

    def _copy_into_library(self, f: FormatFile, dest: Path, created: _Created, *,
                           dedupe: bool = True) -> tuple[Optional[Path], str, int, bool]:
        """Copy one Calibre file to ``dest`` in Tome's library (never over an
        existing file). Returns (final path, sha256, size, adopted); the path
        is None when ``dedupe`` and Tome already has these bytes (nothing is
        left on disk then)."""
        db = self.db
        _make_dirs(dest.parent, created)
        _sweep_stale_temps(dest.parent)
        tmp, sha, size = copy_hashed(f.path, dest.parent)
        try:
            if size != f.size:
                raise CopyError("The file changed after the check.")
            if dedupe and _file_with_hash(db, sha) is not None:
                tmp.unlink()
                return None, sha, size, False
            if _adoptable(db, dest, size, sha):
                tmp.unlink()
                return dest, sha, size, True
            final = place_new(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        created.files.append(final)
        return final, sha, size, False

    def _relink(self, used: list[tuple[FormatFile, Reference]]) -> None:
        """Point referenced files Calibre has moved at their new place. The
        file is re-hashed only when its size changed. One transaction."""
        from backend.models.book import BookFile
        from backend.models.calibre_import import CalibreImport
        from backend.services.ko_hash import ko_partial_md5, record_ko_hash

        changes: list[_Relink] = []
        for f, held in used:
            if same_file_path(f.path, held.file_path):
                continue
            sha = None
            if held.file_size != f.size:
                sha, size = hash_in_place(f.path)
                if size != f.size:
                    raise CopyError("The file changed after the check.")
            changes.append(_Relink(f, held, sha))
        if not changes:
            return

        db = self.db
        savepoint = db.begin_nested()
        try:
            for c in changes:
                bf = db.get(BookFile, c.held.file_id)
                bf.file_path = str(c.src.path.resolve())
                bf.file_size = c.src.size
                if c.sha256 is not None:
                    bf.content_hash = c.sha256
                    record_ko_hash(db, bf.book_id, ko_partial_md5(c.src.path), "raw")
                row = db.get(CalibreImport, c.held.import_id)
                if row is not None:
                    row.source_size = c.src.size
            db.flush()
            savepoint.commit()
        except BaseException:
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

        for c in changes:
            key = (c.held.calibre_book_uuid, c.held.fmt)
            c.held.file_path = str(c.src.path.resolve())
            c.held.file_size = c.src.size
            self.refs[key] = c.held
        self.report.relinked += len(changes)

    def _write(self, book: dict[str, Any], insp: BookInspection, meta: dict[str, Any], key: str,
               target: Any, book_type: Any, libraries: list[Any], placed: list[Placed],
               dups: list[tuple[FormatFile, Any]], created: _Created,
               brought: Optional[list[tuple[Reference, Placed]]] = None) -> None:
        """All database work of one book, in one transaction."""
        from backend.models.book import Book, BookFile, BookTag
        from backend.models.calibre_import import CalibreImport
        from backend.services.ko_hash import ko_partial_md5, record_ko_hash

        db = self.db
        brought = brought or []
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
                    external=p.external,
                )
                db.add(bf)
                file_rows.append((p, bf))
                record_ko_hash(db, owner.id, ko_partial_md5(p.path), "raw")
            # Referenced files brought into Tome's library: the same rows, now
            # pointing at the copy. The Calibre file is left as it is.
            for held, p in brought:
                bf = db.get(BookFile, held.file_id)
                bf.file_path = str(p.path.resolve())
                bf.external = False
                bf.file_size = p.size
                if bf.content_hash != p.sha256:
                    bf.content_hash = p.sha256
                    record_ko_hash(db, bf.book_id, ko_partial_md5(p.path), "raw")
                row = db.get(CalibreImport, held.import_id)
                row.outcome = "imported"
                row.source_size = p.size
            db.flush()
            for p, bf in file_rows:
                outcome = "referenced" if p.external else ("adopted" if p.adopted else "imported")
                new_rows.append(CalibreImport(
                    calibre_library_uuid=self.lib.library_key, calibre_book_id=book["id"],
                    calibre_book_uuid=key, format=p.src.fmt, source_size=p.size,
                    outcome=outcome, book_id=owner.id, book_file_id=bf.id,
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
        for p, bf in file_rows:
            if p.external:
                self.refs[(key, p.src.fmt)] = Reference(
                    calibre_book_id=book["id"], calibre_book_uuid=key, fmt=p.src.fmt,
                    import_id=next(r.id for r in new_rows if r.book_file_id == bf.id),
                    book_id=owner.id, file_id=bf.id, file_path=bf.file_path, file_size=bf.file_size,
                    title=owner.title, author=owner.author,
                )
        if brought:
            for held, _p in brought:
                self.refs.pop((held.calibre_book_uuid, held.fmt), None)
            self.report.copied_in["books"] += len({held.book_id for held, _p in brought})
            self.report.copied_in["files"] += len(brought)
            self.report.copied_in["bytes"] += sum(p.size for _h, p in brought)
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
