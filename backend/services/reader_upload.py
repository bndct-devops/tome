"""A reader sends the file of a book Tome holds without one.

A sideloaded book on a plugin device has an entry in Tome without a file
(``BOOK_NO_FILE``, see ``kosync_books``). "Upload this book to Tome" in the
plugin sends that file, and the entry itself becomes a library book: same id,
so the reading on it stays where it is.

- ``check`` answers, before any byte is sent, whether the upload would be
  taken.
- ``receive`` streams the body to a temp file in the library folder, so the
  last step is a rename; nothing is ever held in memory whole.
- ``finish`` confirms that the bytes are the file the entry stands for (its
  content id is one of the entry's documents), then either lets a library
  book that already holds the file take the entry over, or puts the file in
  place and makes the entry a library book.

Until the last commit the entry is untouched; a failure on the way removes
what was written to disk.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Optional

from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.core.config import settings
from backend.core.permissions import book_visibility_filter, has_role, is_admin
from backend.models.book import BOOK_ACTIVE, BOOK_NO_FILE, Book, BookFile
from backend.models.ko_stats import KoHash
from backend.models.kosync import KOSyncDocumentMap
from backend.models.user import User
from backend.services import kosync_books
from backend.services.calibre_import import (
    COPY_CHUNK, SPACE_MARGIN_MIN, _Created, _make_dirs, free_bytes, library_writable, place_new, space_needed,
)
from backend.services.ko_hash import ko_partial_md5, lookup_visible_book_ids
from backend.services.metadata import SUPPORTED_FORMATS, extract_metadata

logger = logging.getLogger(__name__)

# Not a book's extension, so a library scan never picks up half a file.
_TMP_PREFIX = ".tome-upload-"
_TMP_SUFFIX = ".part"
_TMP_MAX_AGE = 24 * 3600
_FLUSH_AT = 1024 * 1024

# A reader that sends nothing for this long is gone. The plugin gives up
# after 120 seconds, so it is always the first to.
IDLE_TIMEOUT = 130.0
# The size of a body is not always known beforehand: look at the free space
# again each time this much has arrived.
_SPACE_CHECK_EVERY = 64 * 1024 * 1024

# Most filesystems allow 255 bytes for one name. The rest is room for the
# " (2)" of a name that is taken.
_NAME_MAX = 255
_NUMBER_ROOM = 8

# One upload is put in place at a time; two readers with the same entry do
# not both see it without a file.
_finish_lock = threading.Lock()


class UploadRefused(Exception):
    """The file is not taken. ``reason`` is a stable code, ``message`` is
    what the reader shows."""

    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message


@dataclass
class Received:
    path: Path
    size: int
    sha256: str

    def discard(self) -> None:
        _remove(self.path)


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("reader upload: could not remove %s: %s", path, exc)


# ── rules shared by the question and the upload ──────────────────────────────

def limit_bytes() -> int:
    """TOME_MAX_UPLOAD_MB in bytes, 0 = no limit."""
    return max(settings.max_upload_mb, 0) * 1024 * 1024


def _refuse_size() -> UploadRefused:
    return UploadRefused(413, "too_large", "This file is larger than the upload limit of this Tome server "
                                           f"({settings.max_upload_mb} MB).")


def _refuse_no_space() -> UploadRefused:
    return UploadRefused(507, "no_space", "The Tome server does not have enough free space for this file.")


def _refuse_other_file() -> UploadRefused:
    return UploadRefused(409, "other_file", "Tome knows this book from another copy of the file, so this one "
                                            "cannot be added to it. Upload it in the web app instead.")


def _refuse_name_only() -> UploadRefused:
    return UploadRefused(409, "name_only", "Tome knows this book only by its file name, so it cannot check that "
                                           "this is the same file. Upload it in the web app instead.")


def _refuse_has_file() -> UploadRefused:
    return UploadRefused(409, "has_file", "This book already has a file in Tome.")


def require_member(user: User) -> None:
    if not has_role(user, "member"):
        raise UploadRefused(403, "not_allowed", "Your Tome account is not allowed to upload books.")


def file_format(filename: str) -> str:
    """The format the file name states, one Tome can store. Only the
    extension of what the reader sent is ever used."""
    suffix = Path((filename or "").replace("\\", "/")).suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        names = ", ".join(sorted(s.lstrip(".").upper() for s in SUPPORTED_FORMATS))
        what = f"{suffix} files" if suffix else "a file without an extension"
        raise UploadRefused(415, "format", f"Tome cannot store {what}. It takes {names}.")
    return suffix.lstrip(".")


def require_room(size: int) -> None:
    """The library folder can take ``size`` bytes, and the limit allows them."""
    if not library_writable():
        raise UploadRefused(409, "read_only", "The library folder of this Tome server is read-only.")
    limit = limit_bytes()
    if limit and size > limit:
        raise _refuse_size()
    free = free_bytes()
    if free and space_needed(size) > free:
        raise _refuse_no_space()


def _is_format(path: Path, fmt: str) -> bool:
    """Do the bytes agree with the extension?"""
    with path.open("rb") as fh:
        head = fh.read(1024)
    if fmt == "pdf":
        return b"%PDF" in head
    if fmt == "mobi":
        return head[60:68] in (b"BOOKMOBI", b"TEXtREAd")
    # Comics often carry the other one's name; both are read by their bytes.
    if fmt in ("cbz", "cbr") and head[:4] == b"Rar!":
        return True
    try:
        with zipfile.ZipFile(path) as zf:
            return fmt != "epub" or "META-INF/container.xml" in zf.namelist()
    except (zipfile.BadZipFile, OSError, ValueError):
        return False


def _holds(db: Session, book: Book, md5: str, sha256: Optional[str] = None) -> bool:
    """Is this very file one ``book`` has?"""
    if db.query(KoHash.id).filter(KoHash.book_id == book.id, KoHash.ko_partial_md5 == md5).first():
        return True
    return sha256 is not None and db.query(BookFile.id).filter(
        BookFile.book_id == book.id, BookFile.content_hash == sha256).first() is not None


def _holder(db: Session, user: User, md5: str, sha256: Optional[str] = None) -> Optional[Book]:
    """The library book this user can see that already has this very file."""
    book_id = lookup_visible_book_ids(db, user, [md5]).get(md5)
    if book_id is None and sha256 is not None:
        row = (
            db.query(Book.id).join(BookFile, BookFile.book_id == Book.id)
            .filter(BookFile.content_hash == sha256, Book.status == BOOK_ACTIVE, book_visibility_filter(db, user))
            .order_by(Book.id).first()
        )
        book_id = row[0] if row else None
    return db.get(Book, book_id) if book_id is not None else None


def require_same_file(db: Session, book: Book, ko_md5: str) -> None:
    """``book`` has a file; an upload is only fine when it is that one."""
    if not _holds(db, book, ko_md5.strip().lower()):
        raise _refuse_has_file()


def _known_as(db: Session, user: User, book: Book, md5: str) -> bool:
    return md5 in {d.lower() for d in kosync_books.documents_of(db, user, book)}


def _require_known(db: Session, user: User, book: Book, md5: str, filename: str) -> None:
    """The file is the one the entry stands for."""
    if _known_as(db, user, book, md5):
        return
    if kosync_books.known_by_name_only(db, user, book, filename):
        raise _refuse_name_only()
    raise _refuse_other_file()


def _will_be_shared(db: Session, user: User, book: Book, fmt: str) -> bool:
    """May everyone here see the book right after the upload? The rules of
    ``book_visibility_filter`` for where the upload puts it: a public library
    shows it to all, and so does no library at all when an admin added it."""
    from backend.models.library import BookType, Library
    from backend.services.book_types import detect_book_type

    def shared_as(book_type: Optional[BookType]) -> bool:
        libraries = [bool(lib.is_public) for lib in book.libraries]
        if book_type is not None:
            library = db.get(Library, book_type.library_id) if book_type.library_id else None
            # A type without a library gets a public one with its first book.
            libraries.append(library is None or bool(library.is_public))
        return any(libraries) if libraries else is_admin(user)

    if book.book_type_id:
        return shared_as(db.get(BookType, book.book_type_id))
    # A comic file says itself whether it is manga, and it is not here yet:
    # better one word of warning too many than a book shared without one.
    return any(shared_as(detect_book_type(db, fmt=fmt, is_manga=manga))
               for manga in ((False, True) if fmt in ("cbz", "cbr") else (False,)))


def _give_to_holder(db: Session, user: User, book: Book, md5: str, sha256: Optional[str] = None) -> Optional[Book]:
    """The library book that already holds this very file takes the entry
    over. Returns it, or None when there is none. Commits when one did.

    The file is the entry's own when it is one of its documents, or was until
    a sync moved that document to the library book: with a second document on
    the entry (another reader's copy) such a sync leaves the entry behind."""
    holder = _holder(db, user, md5, sha256)
    if holder is None:
        return None
    linked = db.query(KOSyncDocumentMap.id).filter(
        KOSyncDocumentMap.tome_user_id == user.id, KOSyncDocumentMap.document == md5,
        KOSyncDocumentMap.book_id == holder.id).first()
    if linked is None and not _known_as(db, user, book, md5):
        return None
    return holder if kosync_books.take_over_all(db, user, book, holder) else None


# ── before any byte is sent ──────────────────────────────────────────────────

def check(db: Session, user: User, book: Book, *, filename: str, size: int, ko_md5: str) -> dict[str, Any]:
    """May this user upload the file for ``book``, and does Tome need it?

    When a library book already holds the very file, it takes the entry over
    right here (``in_library``) and nothing has to be sent. ``shared``:
    everyone on this server will see the book once it is uploaded."""
    md5 = (ko_md5 or "").strip().lower()
    out: dict[str, Any] = {
        "book_id": book.id, "can_upload": False, "in_library": False, "shared": False,
        "reason": None, "message": None, "limit_bytes": limit_bytes() or None,
    }
    try:
        require_member(user)
        if book.status != BOOK_NO_FILE:
            if md5 and _holds(db, book, md5):
                out["in_library"] = True
                return out
            raise _refuse_has_file()
        holder = _give_to_holder(db, user, book, md5)
        if holder is not None:
            out.update(book_id=holder.id, in_library=True)
            return out
        _require_known(db, user, book, md5, filename)
        fmt = file_format(filename)
        require_room(size)
    except UploadRefused as exc:
        out.update(reason=exc.reason, message=exc.message)
        return out
    out.update(can_upload=True, shared=_will_be_shared(db, user, book, fmt))
    return out


# ── the bytes ────────────────────────────────────────────────────────────────

def _new_temp(folder: Path) -> Path:
    return folder / f"{_TMP_PREFIX}{uuid.uuid4().hex}{_TMP_SUFFIX}"


def _sweep_stale_temps(folder: Path) -> None:
    """Remove what an upload left behind when the server stopped under it."""
    try:
        for entry in folder.glob(f"{_TMP_PREFIX}*{_TMP_SUFFIX}"):
            if time.time() - entry.stat().st_mtime > _TMP_MAX_AGE:
                entry.unlink(missing_ok=True)
    except OSError:
        pass


def storage_error(exc: OSError) -> UploadRefused:
    logger.error("reader upload: could not store the file: %s", exc)
    if exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return _refuse_no_space()
    return UploadRefused(500, "storage", "The Tome server could not store the file.")


async def receive(chunks: AsyncIterator[bytes]) -> Received:
    """Write the request body to a new temp file, hashing it as it passes.
    Stops at the upload limit, when the disk runs full and when nothing
    arrives for ``IDLE_TIMEOUT`` seconds. Leaves nothing behind on failure, a
    reader that went away in the middle included."""
    limit = limit_bytes()
    tmp = _new_temp(settings.library_dir)
    digest = hashlib.sha256()
    size = 0
    next_space_check = _SPACE_CHECK_EVERY
    try:
        await run_in_threadpool(_sweep_stale_temps, settings.library_dir)
        with open(tmp, "xb") as out:

            def flush(data: bytes) -> None:
                digest.update(data)
                out.write(data)

            pending = bytearray()
            arriving = aiter(chunks)
            while True:
                try:
                    async with asyncio.timeout(IDLE_TIMEOUT):
                        chunk = await anext(arriving)
                except StopAsyncIteration:
                    break
                except TimeoutError:
                    raise UploadRefused(408, "stalled", "The upload stopped: nothing more arrived from the reader.")
                size += len(chunk)
                if limit and size > limit:
                    raise _refuse_size()
                pending += chunk
                if len(pending) >= _FLUSH_AT:
                    await run_in_threadpool(flush, bytes(pending))
                    pending.clear()
                    if size >= next_space_check:
                        next_space_check = size + _SPACE_CHECK_EVERY
                        free = await run_in_threadpool(free_bytes)
                        if free and free < SPACE_MARGIN_MIN:
                            raise _refuse_no_space()
            await run_in_threadpool(flush, bytes(pending))
            if size == 0:
                raise UploadRefused(400, "empty", "The file arrived empty.")

            def to_disk() -> None:
                out.flush()
                os.fsync(out.fileno())

            # Before the book points at it: a power cut must not leave a
            # short file behind a book that says "uploaded".
            await run_in_threadpool(to_disk)
    except BaseException as exc:
        _remove(tmp)
        if isinstance(exc, OSError):
            raise storage_error(exc) from exc
        raise
    return Received(path=tmp, size=size, sha256=digest.hexdigest())


# ── the entry becomes a library book ─────────────────────────────────────────

def finish(db: Session, user: User, find_book: Callable[[], Book], received: Received, *,
           filename: str) -> dict[str, Any]:
    """Settle an upload. ``find_book`` looks the entry up again once it is
    this upload's turn: much can happen while a slow reader sends. Returns
    ``{"book_id", "result"}`` with result ``uploaded``, ``in_library``
    (another library book holds this file and took the entry over) or
    ``already`` (this book has this file). Commits. The caller discards
    ``received``."""
    with _finish_lock:
        book = find_book()
        md5 = ko_partial_md5(received.path)
        if md5 is None:
            raise UploadRefused(500, "storage", "The Tome server could not store the file.")
        if book.status != BOOK_NO_FILE:
            if _holds(db, book, md5, received.sha256):
                return {"book_id": book.id, "result": "already"}
            raise _refuse_has_file()
        fmt = file_format(filename)
        if not _is_format(received.path, fmt):
            raise UploadRefused(415, "format", f"This file is not a valid {fmt.upper()} file.")
        holder = _give_to_holder(db, user, book, md5, received.sha256)
        if holder is not None:
            return {"book_id": holder.id, "result": "in_library"}
        _require_known(db, user, book, md5, filename)
        book_id = book.id
        _attach(db, user, book, received, fmt, filename)
        # Nothing from here on may fail: the book is in the library.
        _after(db, book_id)
        return {"book_id": book_id, "result": "uploaded"}


def _fit(name: str, room: int = 0) -> str:
    """``name`` cut to what a filesystem takes (bytes, not characters),
    between two characters."""
    raw = name.encode("utf-8")
    if len(raw) + room <= _NAME_MAX:
        return name
    return raw[:_NAME_MAX - room].decode("utf-8", "ignore").rstrip(" .")


def _fitting(rel: Path) -> Path:
    """``rel`` with every folder and the file name short enough. The file
    keeps its extension."""
    room = len(rel.suffix.encode("utf-8")) + _NUMBER_ROOM
    return Path(*(_fit(p) for p in rel.parts[:-1]), _fit(rel.stem, room) + rel.suffix)


def _rows_for(db: Session, path: Path) -> set[int]:
    """The ``BookFile`` rows that name ``path``, a file being there or not."""
    return {i for (i,) in db.query(BookFile.id).filter(BookFile.file_path == str(path.resolve()))}


def _within_reach(tmp: Path, folder: Path) -> Path:
    """The received file where it can be renamed into ``folder``: ``tmp``
    itself, or a temp copy inside ``folder`` when that is a mount of its own
    or a link to another disk. Only trying tells (two mounts of one disk look
    alike), so this makes a link and takes it away again."""
    near = _new_temp(folder)
    try:
        os.link(tmp, near)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            return tmp  # no hard links here; place_new renames then
    else:
        _remove(near)
        return tmp
    _sweep_stale_temps(folder)
    try:
        with open(tmp, "rb") as src, open(near, "xb") as out:
            shutil.copyfileobj(src, out, COPY_CHUNK)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        _remove(near)
        raise
    return near


def _destination(db: Session, book: Any, name: str) -> Path:
    """Where the layout of the book's type puts the file."""
    from backend.services.book_types import layout_for_type_id
    from backend.services.organizer import get_library_path

    rel = get_library_path(
        {"title": book.title, "author": book.author, "series": book.series,
         "series_index": book.series_index, "year": book.year},
        name, layout_for_type_id(db, book.book_type_id))
    return settings.library_dir / _fitting(rel)


def _attach(db: Session, user: User, book: Book, received: Received, fmt: str, filename: str) -> None:
    from backend.services.audit import audit
    from backend.services.book_files import add_embedded_tags, add_library_file
    from backend.services.chapters import replace_book_chapters
    from backend.services.fts import index_book
    from backend.services.organizer import sanitize_name

    created = _Created()
    claims: set[int] = set()
    source = received.path

    def drop_copy() -> None:
        if source != received.path:
            _remove(source)

    try:
        with tempfile.TemporaryDirectory(prefix="tome-upload-") as work_name:
            # The extractors go by the extension; the temp file in the library
            # keeps its own name so that a scan leaves it alone. Its cover
            # stays in here too, until the book is known to need it.
            work = Path(work_name)
            stem = sanitize_name(Path(filename.replace("\\", "/")).stem)[:60]
            named = work / f"{stem}.{fmt}"
            named.symlink_to(received.path.resolve())
            meta = extract_metadata(named, work / "covers", content_hash=received.sha256)

            # A copy to another disk can take long: do it before the database
            # is locked. The folder is almost always the one worked out again
            # below; it differs when the entry was edited in between.
            preview = SimpleNamespace(**{name: getattr(book, name) for name in (*_GAPS, "title", "series",
                                                                               "series_index", "book_type_id")})
            _fill_gaps(db, preview, meta, fmt)
            folder = _destination(db, preview, named.name).parent
            _make_dirs(folder, created)
            source = _within_reach(received.path, folder)

            with db.begin_nested():
                claimed = db.query(Book).filter(Book.id == book.id, Book.status == BOOK_NO_FILE).update(
                    {Book.status: BOOK_ACTIVE}, synchronize_session=False)
                if claimed != 1:
                    raise _refuse_has_file()
                db.refresh(book)
                _fill_gaps(db, book, meta, fmt)
                # It enters the library now, whenever its reading began.
                book.added_at = datetime.utcnow()
                book.content_hash = received.sha256
                book.word_count = meta.get("word_count")
                book.page_count = meta.get("page_count")
                _take_cover(book, meta, work / "covers", received.sha256, created)

                dest = _destination(db, book, named.name)
                if dest.parent != folder:
                    _make_dirs(dest.parent, created)
                    drop_copy()
                    source = _within_reach(received.path, dest.parent)
                # The first name that no file has and no book claims: the file
                # of a claim may be missing only for now.
                dest = place_new(source, dest, lambda p: bool(_rows_for(db, p)))
                created.files.append(dest)
                claims = _rows_for(db, dest)

                db.flush()
                add_library_file(db, book.id, dest, fmt, received.sha256)
                replace_book_chapters(db, book.id, meta.get("_chapters"))
                if not book.tags:
                    add_embedded_tags(db, book.id, meta)
                audit(db, "books.uploaded", user_id=user.id, username=user.username,
                      resource_type="book", resource_id=book.id, resource_title=book.title,
                      details={"format": fmt, "source": "reader"}, commit=False)
                db.flush()
                db.expire(book, ["tags", "files"])
                index_book(db, book)
            try:
                db.commit()
            except BaseException:
                db.rollback()
                raise
    except BaseException as exc:
        # The rows are back as they were; now the disk. The placed file goes, unless
        # a library scan has made a book of it since it was placed.
        drop_copy()
        created.undo(keep=lambda p: bool(_rows_for(db, p) - claims))
        if isinstance(exc, OSError):
            raise storage_error(exc) from exc
        raise
    created.prune_dirs()


_GAPS = ("author", "isbn", "publisher", "description", "language", "year")


def _fill_gaps(db: Session, book: Any, meta: dict[str, Any], fmt: str) -> None:
    """What the file says, only where the entry says nothing: the user may
    have corrected the entry. The volume number comes with its series."""
    from backend.services.book_types import detect_book_type

    series = (meta.get("series") or "").strip()
    if series and not book.series:
        book.series = series
    if (book.series_index is None and series
            and series.casefold() == (book.series or "").strip().casefold()):
        book.series_index = meta.get("series_index")
    for name in _GAPS:
        if getattr(book, name) in (None, "") and meta.get(name):
            setattr(book, name, meta[name])
    if book.book_type_id is None:
        auto_type = detect_book_type(db, fmt=fmt, is_manga=bool(meta.get("_is_manga")))
        book.book_type_id = auto_type.id if auto_type is not None else None


def _take_cover(book: Book, meta: dict[str, Any], covers: Path, sha256: str, created: _Created) -> None:
    from backend.services.cover_color import refresh_cover_color

    name = meta.get("cover_path")
    if book.cover_path or not name:
        return
    dest = settings.covers_dir / name
    if dest.exists():
        # Another book's cover (one with the same file that this user cannot
        # see); deleting that book must not take this one's away.
        dest = settings.covers_dir / f"{sha256[:16]}-{book.id}.jpg"
    created.cover = dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(covers / name, dest)
    book.cover_path = dest.name
    refresh_cover_color(book)


def _after(db: Session, book_id: int) -> None:
    """The steps of a web upload that follow its commit. The book is in the
    library by now, so a failure here is logged and the upload stands."""
    try:
        book = db.get(Book, book_id)
        from backend.models.library import BookType
        from backend.services.book_types import assign_book_to_type_library
        from backend.services.wish_matcher import match_on_book_created

        book_type = db.get(BookType, book.book_type_id) if book.book_type_id else None
        if book_type is not None:
            assign_book_to_type_library(db, book, book_type)
        match_on_book_created(db, book)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("reader upload: after-steps for book %s", book_id)
