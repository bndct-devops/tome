"""Books for files a reader has and Tome does not.

A KOSync push names a file by a hash. A sideloaded file's hash means nothing
to Tome, so its progress and reading sessions had no book to belong to until
someone linked the document by hand.

Readers that send document metadata with the push (KOReader's optional
``metadata`` object; CrossInk calls the switch "Send Document Metadata") say
which book the hash is. With that, an unlinked document is resolved here:

1. exactly one library book the user can see is the same book  ->  the
   document is linked to it;
2. nothing matches  ->  the document gets a book record without a file
   (``BOOK_NO_FILE``), created from the metadata;
3. several library books match  ->  nothing is done; a guess could put the
   reading on the wrong book, and the manual link on the book page settles it.

"The same book" is exact, never similar: a wrong link moves someone's reading
history. It means the same title and the same author(s) after folding case,
width, whitespace and the order of authors, and no disagreement about the
volume: a reader that says "volume 2" only matches a book Tome has as volume
2, and a volume number in the file name vetoes a book with another one. A
shared ISBN counts only when the title or the author agrees too (libraries
carry wrong-edition ISBNs). A title alone, with no author on the reader's
side, is never matched: "Unknown" and "Volume 1" are not identities.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Callable, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.core.permissions import book_visibility_filter
from backend.models.book import BOOK_ACTIVE, BOOK_NO_FILE, Book
from backend.models.kosync import KOSyncDocumentMap, KOSyncDocumentMeta
from backend.models.user import User

logger = logging.getLogger(__name__)

MAX_TEXT = 500
MAX_ISBN = 32
_SPACE = re.compile(r"\s+")
_AUTHOR_SPLIT = re.compile(r"[;,&]|\band\b", re.IGNORECASE)
_FIELDS = ("filename", "title", "authors", "isbn", "series", "series_index")


# ── what the reader sent ─────────────────────────────────────────────────────

def _text(value: Any, limit: int = MAX_TEXT) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = _SPACE.sub(" ", value.replace("\x00", "")).strip()
    return value[:limit] or None


def clean_metadata(raw: Any) -> Optional[dict[str, Any]]:
    """The fields Tome keeps from a push's ``metadata`` object, or None when
    there is nothing usable in it. Never raises: a reader's odd metadata must
    not fail its progress sync."""
    if not isinstance(raw, dict):
        return None
    index = raw.get("series_index")
    if isinstance(index, bool) or not isinstance(index, (int, float)) or not math.isfinite(index):
        index = None
    authors = raw.get("authors")
    if isinstance(authors, str):
        # KOReader joins several authors with a newline.
        authors = ", ".join(part.strip() for part in authors.splitlines() if part.strip())
    out = {
        "filename": _text(raw.get("filename")),
        "title": _text(raw.get("title")),
        "authors": _text(authors),
        "isbn": _text(raw.get("isbn"), MAX_ISBN),
        "series": _text(raw.get("series")),
        "series_index": float(index) if index is not None else None,
    }
    if not (out["title"] or out["filename"]):
        return None
    return out


def store_metadata(db: Session, user_id: int, document: str, raw: Any) -> Optional[KOSyncDocumentMeta]:
    """Remember what the reader said about ``document``. Writes only when it
    differs from what is stored. Does not commit."""
    fields = clean_metadata(raw)
    if fields is None:
        return None
    row = (
        db.query(KOSyncDocumentMeta)
        .filter(KOSyncDocumentMeta.user_id == user_id, KOSyncDocumentMeta.document == document)
        .first()
    )
    if row is None:
        row = KOSyncDocumentMeta(user_id=user_id, document=document, ignored=False)
        db.add(row)
    elif all(getattr(row, key) == fields[key] for key in _FIELDS):
        return row
    for key in _FIELDS:
        setattr(row, key, fields[key])
    row.updated_at = datetime.utcnow()
    return row


def titles_for(db: Session, user_id: int, documents: list[str]) -> dict[str, str]:
    """Display title per document, for documents the reader described. Keys
    are the documents as given; the lookup ignores the case of the hash."""
    if not documents:
        return {}
    wanted = {d.lower(): d for d in documents}
    rows = (
        db.query(KOSyncDocumentMeta)
        .filter(KOSyncDocumentMeta.user_id == user_id, func.lower(KOSyncDocumentMeta.document).in_(list(wanted)))
        .all()
    )
    return {wanted[r.document.lower()]: t for r in rows if (t := display_title(r))}


def display_title(meta: KOSyncDocumentMeta) -> Optional[str]:
    """The book's title, or the file name without its extension."""
    if meta.title:
        return meta.title
    if meta.filename:
        return PurePosixPath(meta.filename).stem or meta.filename
    return None


# ── matching ─────────────────────────────────────────────────────────────────

def _fold(text: Optional[str]) -> str:
    if not text:
        return ""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", text)).strip().casefold()


def _author_key(text: Optional[str]) -> tuple[str, ...]:
    """The authors as a sorted tuple of folded names: "A & B" is "B, A"."""
    if not text:
        return ()
    return tuple(sorted({name for part in _AUTHOR_SPLIT.split(text) if (name := _fold(part))}))


def _isbn(text: Optional[str]) -> str:
    if not text:
        return ""
    digits = re.sub(r"[^0-9Xx]", "", text).upper()
    return digits if len(digits) in (10, 13) else ""


def volume_hint(meta: KOSyncDocumentMeta) -> Optional[float]:
    """Which volume the reader's file is: what it says, else a volume number
    in the file name ("Series v02.epub")."""
    if meta.series_index is not None:
        return float(meta.series_index)
    if not meta.filename:
        return None
    try:
        from backend.services.filename_parser import parse_filename
        index = parse_filename(meta.filename).series_index
        return float(index) if index is not None else None
    except Exception:  # noqa: BLE001  a file name must never fail a sync
        return None


def _volume_conflict(meta: KOSyncDocumentMeta, hint: Optional[float], book_index: Optional[float]) -> bool:
    """Both sides name a volume and it is not the same one."""
    return hint is not None and book_index is not None and float(book_index) != hint


def _volume_agrees(meta: KOSyncDocumentMeta, hint: Optional[float], book_index: Optional[float]) -> bool:
    """For a match by name. A reader that states the volume only matches a
    book Tome has as that volume; otherwise it is enough not to disagree."""
    if meta.series_index is not None:
        return book_index is not None and float(book_index) == float(meta.series_index)
    return not _volume_conflict(meta, hint, book_index)


@dataclass(frozen=True)
class Candidate:
    """A library book with the keys ``find_match`` compares, folded once."""
    id: int
    series_index: Optional[float]
    title_key: str
    author_key: tuple[str, ...]
    isbn_key: str


def library_candidates(db: Session, user: User) -> list[Candidate]:
    """The library books ``find_match`` compares against (active books the
    user can see), folded once. For a caller resolving many documents in one
    go; the live sync resolves one document and folds as it compares."""
    rows = (
        db.query(Book.id, Book.title, Book.author, Book.isbn, Book.series_index)
        .filter(Book.status == BOOK_ACTIVE, book_visibility_filter(db, user))
        .all()
    )
    return [Candidate(r.id, r.series_index, _fold(r.title), _author_key(r.author), _isbn(r.isbn)) for r in rows]


def find_match(
    db: Session, user: User, meta: KOSyncDocumentMeta, prefer_book_id: Optional[int] = None,
    candidates: Optional[list[Candidate]] = None,
) -> tuple[Optional[Book], bool]:
    """``(book, ambiguous)`` for the reader's description of a file.

    Library books the user can see come first; one of the user's own
    file-less books for the same title, author and volume is reused, so a
    renamed file does not get a second record. ``ambiguous`` is True when more
    than one library book fits and Tome will not choose, unless
    ``prefer_book_id`` (the book the user last downloaded over OPDS) is one
    of them.
    """
    title = _fold(display_title(meta))
    authors = _author_key(meta.authors)
    isbn = _isbn(meta.isbn)
    hint = volume_hint(meta)

    rows: list[Any]
    if candidates is None:
        rows = (
            db.query(Book.id, Book.title, Book.author, Book.isbn, Book.series_index)
            .filter(Book.status == BOOK_ACTIVE, book_visibility_filter(db, user))
            .all()
        )
        title_of: Callable[[Any], str] = lambda r: _fold(r.title)  # noqa: E731
        authors_of: Callable[[Any], tuple[str, ...]] = lambda r: _author_key(r.author)  # noqa: E731
        isbn_of: Callable[[Any], str] = lambda r: _isbn(r.isbn)  # noqa: E731
    else:
        rows = candidates
        title_of, authors_of, isbn_of = (lambda r: r.title_key), (lambda r: r.author_key), (lambda r: r.isbn_key)

    def pick(ids: list[int]) -> tuple[Optional[Book], bool]:
        if len(ids) == 1:
            return db.get(Book, ids[0]), False
        if prefer_book_id in ids:
            return db.get(Book, prefer_book_id), False
        return None, True

    if isbn:
        by_isbn = [
            r.id for r in rows
            if isbn_of(r) == isbn
            and (title_of(r) == title or (authors and authors_of(r) == authors))
            and not _volume_conflict(meta, hint, r.series_index)
        ]
        if by_isbn:
            return pick(by_isbn)
    if not title:
        return None, False
    if authors:
        by_name = [
            r.id for r in rows
            if title_of(r) == title and authors_of(r) == authors
            and _volume_agrees(meta, hint, r.series_index)
        ]
        if by_name:
            return pick(by_name)
    # The file the user just downloaded from Tome over OPDS, under the same
    # title: the download is the evidence the author spelling lacks.
    if prefer_book_id is not None:
        for r in rows:
            if r.id == prefer_book_id and title_of(r) == title and not _volume_conflict(meta, hint, r.series_index):
                return db.get(Book, r.id), False
    if not authors:
        return None, False

    own = (
        db.query(Book)
        .filter(Book.status == BOOK_NO_FILE, Book.added_by == user.id)
        .order_by(Book.id.asc())
        .all()
    )
    for book in own:
        if _fold(book.title) != title or _author_key(book.author) != authors:
            continue
        if (book.series_index is None) != (meta.series_index is None):
            continue
        if meta.series_index is not None and float(book.series_index) != float(meta.series_index):
            continue
        if meta.series_index is None and _document_hints(db, user.id, book.id) not in (set(), {hint}):
            continue
        return book, False
    return None, False


def _document_hints(db: Session, user_id: int, book_id: int) -> set[Optional[float]]:
    """The volume hints of the documents already linked to a book."""
    rows = (
        db.query(KOSyncDocumentMeta)
        .join(KOSyncDocumentMap, (KOSyncDocumentMap.document == KOSyncDocumentMeta.document)
              & (KOSyncDocumentMap.tome_user_id == KOSyncDocumentMeta.user_id))
        .filter(KOSyncDocumentMap.book_id == book_id, KOSyncDocumentMeta.user_id == user_id)
        .all()
    )
    return {volume_hint(r) for r in rows}


def resolve(
    db: Session, user: User, document: str, meta: KOSyncDocumentMeta,
    prefer_book_id: Optional[int] = None, commit: bool = True,
    candidates: Optional[list[Candidate]] = None,
) -> Optional[KOSyncDocumentMap]:
    """Give an unlinked ``document`` its book: a matching library book, or a
    new record without a file. Returns None when several books match, the
    metadata names nothing, or the user deleted this file's record before.
    Commits, unless ``commit`` is False: then it only flushes, and the audit
    entry joins the caller's transaction (the CrossPoint Sync import).
    ``candidates``: pre-loaded ``library_candidates`` (see there)."""
    title = display_title(meta)
    if not title or meta.ignored:
        return None
    book, ambiguous = find_match(db, user, meta, prefer_book_id, candidates=candidates)
    if ambiguous:
        logger.info("kosync: document %s matches several books for user %s, left unlinked", document, user.id)
        return None

    created = book is None
    if book is None:
        book = Book(
            title=title,
            author=meta.authors,
            series=meta.series,
            series_index=meta.series_index,
            isbn=meta.isbn,
            status=BOOK_NO_FILE,
            is_reviewed=True,
            added_by=user.id,
        )
        db.add(book)
        db.flush()

    doc_map = KOSyncDocumentMap(tome_user_id=user.id, document=document, book_id=book.id)
    db.add(doc_map)
    if commit:
        db.commit()
    else:
        db.flush()

    if created:
        from backend.services.audit import audit
        audit(db, "books.created_from_reader", user_id=user.id, username=user.username,
              resource_type="book", resource_id=book.id, resource_title=book.title,
              details={"document": document, "filename": meta.filename}, commit=commit)
        logger.info("kosync: created file-less book %s for document %s", book.id, document)
    else:
        logger.info("kosync: linked document %s to book %s by its metadata", document, book.id)
    return doc_map


# ── when a file-less book goes ───────────────────────────────────────────────

def forget_documents(db: Session, book: Book) -> None:
    """The user is deleting a file-less book: do not make it again from the
    same files on their next sync. A manual link still works and lifts this.
    Does not commit."""
    if book.status != BOOK_NO_FILE:
        return
    for doc_map in db.query(KOSyncDocumentMap).filter(KOSyncDocumentMap.book_id == book.id).all():
        db.query(KOSyncDocumentMeta).filter(
            KOSyncDocumentMeta.user_id == doc_map.tome_user_id,
            KOSyncDocumentMeta.document == doc_map.document,
        ).update({KOSyncDocumentMeta.ignored: True}, synchronize_session=False)


def remember_document(db: Session, user_id: int, document: str) -> None:
    """The user linked this document by hand: it is tracked again. Does not commit."""
    db.query(KOSyncDocumentMeta).filter(
        KOSyncDocumentMeta.user_id == user_id, KOSyncDocumentMeta.document == document,
    ).update({KOSyncDocumentMeta.ignored: False}, synchronize_session=False)


_STATUS_RANK = {"read": 3, "reading": 2}


def _both_reviews(kept: Optional[str], other: Optional[str]) -> Optional[str]:
    """Two reviews of what turned out to be one book: nothing the user wrote
    is lost, and the same text stays once."""
    if not (other or "").strip():
        return kept
    if not (kept or "").strip():
        return other
    if kept.strip() == other.strip():
        return kept
    return f"{kept.rstrip()}\n\n{other.lstrip()}"


def hand_over(db: Session, user: User, old_book_id: Optional[int], new_book_id: int) -> Optional[Book]:
    """A document moved from ``old_book_id`` to ``new_book_id``. When the old
    one is a file-less book of this user that no document or session points
    at any more, the real book takes over what the user recorded on it (read
    status, finish date, rating, review, the further progress) and the old
    book is returned for the caller to delete after its commit. Otherwise
    None. Does not commit."""
    from backend.models.kosync import ReadingHistory
    from backend.models.tome_sync import ReadingSession
    from backend.models.user_book_status import UserBookStatus

    if not old_book_id or old_book_id == new_book_id:
        return None
    old = db.get(Book, old_book_id)
    if old is None or old.status != BOOK_NO_FILE or old.added_by != user.id:
        return None
    db.flush()
    if db.query(KOSyncDocumentMap.id).filter(KOSyncDocumentMap.book_id == old_book_id).first():
        return None
    if db.query(ReadingSession.id).filter(ReadingSession.book_id == old_book_id).first():
        return None

    db.query(ReadingHistory).filter(
        ReadingHistory.user_id == user.id, ReadingHistory.book_id == old_book_id,
    ).update({ReadingHistory.book_id: new_book_id}, synchronize_session=False)

    row = (
        db.query(UserBookStatus)
        .filter(UserBookStatus.user_id == user.id, UserBookStatus.book_id == old_book_id)
        .first()
    )
    if row is not None:
        kept = (
            db.query(UserBookStatus)
            .filter(UserBookStatus.user_id == user.id, UserBookStatus.book_id == new_book_id)
            .first()
        )
        if kept is None:
            row.book_id = new_book_id
        else:
            if _STATUS_RANK.get(row.status, 1) > _STATUS_RANK.get(kept.status, 1):
                kept.status = row.status
            if kept.finished_at is None:
                kept.finished_at = row.finished_at
            if kept.rating is None and row.rating is not None:
                kept.rating, kept.rated_at = row.rating, row.rated_at
            kept.review = _both_reviews(kept.review, row.review)
            if (row.progress_pct or 0) > (kept.progress_pct or 0):
                kept.progress_pct = row.progress_pct
            db.delete(row)
        db.flush()
    return old


# ── when the real book arrives ───────────────────────────────────────────────

def _move_plugin_reading(db: Session, user_id: int, old_book_id: int, new_book_id: int) -> None:
    """What a plugin device recorded for this user on ``old_book_id`` (reading
    sessions, position and its history, highlights, the answers on the card at
    a chapter end) goes to ``new_book_id``. Where both books hold the same
    thing, the newer position and the real book's highlight stay. Does not
    commit."""
    from backend.models.chapter_stop import ChapterStop
    from backend.models.tome_sync import (
        Annotation, AnnotationTombstone, PositionHistory, ReadingSession, TomeSyncPosition,
    )

    db.flush()
    for model in (ReadingSession, PositionHistory, ChapterStop):
        db.query(model).filter(
            model.user_id == user_id, model.book_id == old_book_id,
        ).update({model.book_id: new_book_id}, synchronize_session=False)

    def position(book_id: int) -> Optional[TomeSyncPosition]:
        return (
            db.query(TomeSyncPosition)
            .filter(TomeSyncPosition.user_id == user_id, TomeSyncPosition.book_id == book_id)
            .first()
        )

    old_pos, new_pos = position(old_book_id), position(new_book_id)
    if old_pos is not None:
        if new_pos is None:
            old_pos.book_id = new_book_id
        else:
            if old_pos.updated_at and (not new_pos.updated_at or old_pos.updated_at > new_pos.updated_at):
                new_pos.progress, new_pos.percentage = old_pos.progress, old_pos.percentage
                new_pos.device, new_pos.updated_at = old_pos.device, old_pos.updated_at
            db.delete(old_pos)

    # The same highlight (anchor) on both books, alive or deleted: the newer
    # of the two states stays, as in a sync between two devices. Without a
    # clear winner the library book's state stays.
    def stamp(row) -> str:
        if isinstance(row, Annotation):
            return row.effective_mtime
        return row.client_deleted_at or ""

    def newer(mine: list, theirs: list) -> bool:
        """Did ``mine`` change after ``theirs``? By the time each change
        carries, the same key a sync compares. A change made in the web is
        stamped by the server's clock and a sync shifts it to the device's;
        here no device is asking, so the two are compared as they are. The
        time Tome stored a row is no substitute: a device may deliver an old
        highlight late."""
        return max(stamp(r) for r in mine) > max(stamp(r) for r in theirs)

    def rows(book_id: int) -> dict:
        found: dict = {}
        for model in (Annotation, AnnotationTombstone):
            for row in db.query(model).filter(model.user_id == user_id, model.book_id == book_id).all():
                found.setdefault(row.anchor, []).append(row)
        return found

    kept = rows(new_book_id)
    moving = []
    for anchor, mine in rows(old_book_id).items():
        theirs = kept.get(anchor, [])
        if theirs and not newer(mine, theirs):
            for row in mine:
                db.delete(row)
            continue
        for row in theirs:
            db.delete(row)
        moving.extend(mine)
    db.flush()  # the losing rows go first: one anchor is unique per book
    for row in moving:
        row.book_id = new_book_id
    db.flush()


def take_over(db: Session, user: User, old: Book, new: Book, document: str) -> bool:
    """``new`` (a library book) takes ``document`` over from ``old``, a book
    record without a file that this user's reader created. The document and
    what was synced for it go to ``new``. When that was the last document on
    ``old``, the rest follows: the reading a plugin device recorded on it,
    the user's status, and ``old`` is deleted, its id remembered so a device
    that still uses it lands on ``new`` (see ``moved_to``). While another
    document still uses ``old`` it stays as it is. False when ``old`` is not
    such a record. Does not commit."""
    if old.id == new.id or old.status != BOOK_NO_FILE or old.added_by != user.id:
        return False
    if new.status != BOOK_ACTIVE:
        return False
    old_id, old_title, new_id = old.id, old.title, new.id

    doc_map = db.query(KOSyncDocumentMap).filter(
        KOSyncDocumentMap.tome_user_id == user.id,
        KOSyncDocumentMap.document == document,
        KOSyncDocumentMap.book_id == old_id,
    ).first()
    if doc_map is None:
        return False
    _move_document(db, user.id, doc_map, new_id)
    db.flush()
    if db.query(KOSyncDocumentMap.id).filter(KOSyncDocumentMap.book_id == old_id).first():
        return True

    _replace(db, user, old_id, new_id)
    logger.info("kosync: book %s took over file-less book %s (%s) for user %s",
                new_id, old_id, old_title, user.id)
    return True


def _move_document(db: Session, user_id: int, doc_map: KOSyncDocumentMap, new_book_id: int) -> None:
    """Link a user's document to ``new_book_id``, with the sessions and
    progress pushes synced for it. Does not commit."""
    from backend.services.kosync_stats import attach_history, attach_sessions

    doc_map.book_id = new_book_id
    attach_sessions(db, user_id, doc_map.document, new_book_id, relink=True)
    attach_history(db, user_id, doc_map.document, new_book_id, relink=True)
    remember_document(db, user_id, doc_map.document)


def _replace(db: Session, user: User, old_id: int, new_id: int) -> bool:
    """The last step of a move, once no document points at the file-less book
    ``old_id`` any more: what is recorded on it by book (sessions, position,
    highlights, status) goes to ``new_id``, the book is deleted and its id
    remembered (see ``moved_to``). False when something still points at it,
    so it had to stay. Does not commit."""
    from backend.models.kosync import BookMove

    _move_plugin_reading(db, user.id, old_id, new_id)
    leftover = hand_over(db, user, old_id, new_id)
    if leftover is None:
        return False
    move = db.query(BookMove).filter(
        BookMove.user_id == user.id, BookMove.old_book_id == old_id,
    ).first()
    if move is None:
        db.add(BookMove(user_id=user.id, old_book_id=old_id, new_book_id=new_id))
    else:
        move.new_book_id = new_id
    _drop(db, user, leftover, merged_into=new_id)
    return True


def file_name_id(filename: str) -> str:
    """The id a reader derives from a file's name instead of its content:
    MD5 of the base name, extension included. "" without a name."""
    name = (filename or "").rsplit("/", 1)[-1]
    return hashlib.md5(name.encode("utf-8")).hexdigest() if name else ""


def known_by_name_only(db: Session, user: User, book: Book, filename: str) -> bool:
    """Is ``book`` linked by the name of this file, and by no document that
    could be a file's content id? Where a reader told the name behind a
    document, that settles which of the two it is."""
    documents = {d.lower() for d in documents_of(db, user, book)}
    if file_name_id(filename) not in documents:
        return False
    told = db.query(KOSyncDocumentMeta.document, KOSyncDocumentMeta.filename).filter(
        KOSyncDocumentMeta.user_id == user.id, KOSyncDocumentMeta.document.in_(documents))
    by_name = {file_name_id(filename)} | {d.lower() for d, name in told if file_name_id(name or "") == d.lower()}
    return documents <= by_name


def documents_of(db: Session, user: User, book: Book) -> list[str]:
    """The ids under which this user's readers know ``book``."""
    return [
        d for (d,) in db.query(KOSyncDocumentMap.document)
        .filter(KOSyncDocumentMap.tome_user_id == user.id, KOSyncDocumentMap.book_id == book.id)
        .order_by(KOSyncDocumentMap.id)
    ]


def take_over_all(db: Session, user: User, old: Book, new: Book) -> bool:
    """``take_over`` for every document on ``old``: the user said that this
    file-less book is ``new``, so nothing stays behind on it. True when
    ``old`` is gone. Commits."""
    old_id = old.id
    for document in documents_of(db, user, old):
        if not take_over(db, user, old, new, document):
            return False
    db.commit()
    return db.get(Book, old_id) is None


def _drop(db: Session, user: User, book: Book, merged_into: int) -> None:
    """Delete an emptied file-less book inside the running transaction. It has
    no file on disk. Does not commit."""
    from backend.services.audit import audit
    from backend.services.fts import unindex_book

    book_id, title = book.id, book.title
    cover = book.cover_path
    db.flush()
    # Rows moved above by bulk updates may still sit in the session with the
    # old book id; a fresh load keeps the delete cascade away from them.
    db.expire(book)
    unindex_book(db, book_id)
    db.delete(book)
    db.flush()
    audit(db, "books.deleted", user_id=user.id, username=user.username,
          resource_type="book", resource_id=book_id, resource_title=title,
          details={"merged_into": merged_into}, commit=False)
    if cover:
        _remove_cover_once_gone(db, book_id, cover)


def _remove_cover_once_gone(db: Session, book_id: int, cover: str) -> None:
    """Remove a deleted record's cover file when the outermost transaction
    ends, and only if the record is really gone by then: a savepoint released
    on the way is not the end, and a rollback brings the record back."""
    from sqlalchemy import event, select
    from sqlalchemy.engine import Connection

    from backend.core.config import settings

    done: list[bool] = []

    def _ended(session: Session, transaction) -> None:
        if done or transaction.parent is not None:
            return
        done.append(True)  # once; a listener cannot remove itself while it runs
        try:
            bind = session.get_bind()
            gone = select(Book.id).where(Book.id == book_id)
            if isinstance(bind, Connection):
                still_there = bind.execute(gone).first()
            else:
                with bind.connect() as conn:
                    still_there = conn.execute(gone).first()
            if still_there is None:
                (settings.covers_dir / cover).unlink(missing_ok=True)
        except Exception:
            logger.warning("kosync: could not remove cover %s", cover)

    event.listen(db, "after_transaction_end", _ended)


def moved_to(db: Session, user_id: int, old_book_id: int) -> Optional[int]:
    """The book that replaced this user's file-less book ``old_book_id``."""
    from backend.models.kosync import BookMove

    row = (
        db.query(BookMove.new_book_id)
        .filter(BookMove.user_id == user_id, BookMove.old_book_id == old_book_id)
        .first()
    )
    return row[0] if row else None


# ── moved by hand: "this is that book in my library" ─────────────────────────

LIKELY_MAX = 10
_BRACKETED = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\{[^{}]*\}|\u3010[^\u3010\u3011]*\u3011")

# Numbers as titles write them: digits, "three", "III". A single i, v or x is
# a word or an initial far more often, so it needs a volume word before it.
_NUMBER_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                 "fifteen sixteen seventeen eighteen nineteen twenty").split()
_ROMAN = "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split()
_SPELLED = {word: float(n) for words in (_NUMBER_WORDS, _ROMAN) for n, word in enumerate(words, 1)}
_START, _END, _GAP = r"(?<![^\W_])", r"(?![^\W_])", r"[\s._:#-]"
_DIGITS, _NUMERALS = r"\d+(?:\.\d+)?", "|".join(word for word in _SPELLED if len(word) > 1)

# What a number counts, by the word before it. "Part 2" is the volume in many
# series; it is only read so when no "Vol. 3" says otherwise.
_VOLUME = "volume"
_PART = ("book", "part", "band", "tome", "tomo", "episode")
_OTHER_UNITS = ("chapter", "season", "year", "arc", "act", "stage")
_SHORT_UNITS = {"vol": _VOLUME, "v": _VOLUME, "chap": "chapter", "ch": "chapter"}
_PAIR = re.compile(
    rf"{_START}(?P<unit>{'|'.join((_VOLUME, *_PART, *_OTHER_UNITS, *_SHORT_UNITS))})"
    rf"(?:{_GAP}*(?P<digits>{_DIGITS})|{_GAP}+(?P<word>{_NUMERALS}|[ivx](?!{_GAP}*\d))){_END}")
_ANY_NUMBER = re.compile(rf"{_START}(?:(?P<digits>{_DIGITS})|(?P<word>{_NUMERALS})){_END}")
_LAST_NUMBER = re.compile(rf"{_ANY_NUMBER.pattern}(?=[\W_]*$)")

_ARTICLES = frozenset("the a an der die das le la les el il".split())
# Extra words that make another book of a title, not a longer form of it.
_OTHER_BOOK = frozenset(
    "manga manhwa manhua comic comics novel novels ln wn webnovel web light omnibus box set collection "
    "collected complete anthology side gaiden spinoff ex extra season year arc act stage part book".split())
# What sets a subtitle off: a colon, or a dash with a space on each side.
_SEPARATOR = re.compile(r":|(?<=\s)[-\u2010-\u2015\u2212\u2e3a\u2e3b\u301c\u3030]+(?=\s)")
# Stand-ins for a place in a title; ``_fold`` leaves neither in a text.
_CUT, _PAIR_WAS_HERE = "\n", "\r"
_NO_STAND_IN = re.compile(f"[^{_CUT}{_PAIR_WAS_HERE}]+")
# Words two spellings of one word may differ in: "harbour", "harbor". Never a
# Roman numeral: "xxiii" is not "xxxiii".
_SPELLING = re.compile(r"(?![ivxlcdm]+$)[a-z]{5,}")


@dataclass(frozen=True)
class TitleParts:
    """What ``title_match`` compares of a title: see ``read_title``."""
    article: Optional[str]
    words: tuple[str, ...]
    volume: Optional[float]
    volume_from_title: bool
    mark: Optional[tuple[str, float]]
    pairs: frozenset[tuple[str, float]]
    numbers: frozenset[float]
    tail: Optional[float]
    tail_may_be_volume: bool
    brackets: frozenset[str]
    subtitle_cuts: tuple[int, ...]


def _number(match: re.Match) -> float:
    spelled = match["word"]
    return _SPELLED[spelled] if spelled else float(match["digits"])


def _number_word(n: float) -> str:
    return f"{n:.15g}"


def _words(folded: str) -> list[str]:
    """Runs of letters and digits; a combining mark belongs to its letter."""
    return "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in folded).split()


def _blank(text: str, start: int, end: int, leave: str = "") -> str:
    return text[:start] + leave.ljust(end - start) + text[end:]


def _words_and_cuts(text: str) -> tuple[list[str], tuple[int, ...]]:
    """The words, and before which of them a subtitle may begin: right after
    the volume or a separator, with no counted number behind it."""
    words: list[str] = []
    cuts: list[int] = []
    for part in re.split(f"([{_CUT}{_PAIR_WAS_HERE}])", _SEPARATOR.sub(_CUT, text)):
        if part == _CUT:
            cuts.append(len(words))
        elif part == _PAIR_WAS_HERE:
            cuts.clear()
        else:
            words += _words(part)
    return words, tuple(cuts)


def _pairs(folded: str) -> list[tuple[str, float, int, int]]:
    """``(what is counted, number, start, end)`` of every number that stands
    after a counting word: "vol. 3", "part two", "season 2"."""
    out = []
    for m in _PAIR.finditer(folded):
        unit = _SHORT_UNITS.get(m["unit"], m["unit"])
        if unit in _OTHER_UNITS and unit != "chapter" and m["word"] in ("i", "v", "x"):
            continue
        out.append((unit, _number(m), m.start(), m.end()))
    return out


def _volume_mark(pairs: list[tuple[str, float, int, int]], stated: Optional[float]):
    """The pair that names the volume: the one that agrees with ``stated``,
    or without it the first; "volume" goes before "part"."""
    marks = [p for p in pairs if p[0] == _VOLUME] + [p for p in pairs if p[0] in _PART]
    return next((p for p in marks if stated is None or p[1] == stated), None)


def read_title(folded: str, stated: Optional[float] = None) -> TitleParts:
    """A folded title taken apart. ``stated`` is the volume known from
    elsewhere; without it the volume is read from the title. ``mark`` is the
    pair that names it ("vol. 3"). Every other number keeps the word it counts
    (``pairs``) or stands alone (``numbers``). ``tail`` is a bare number at
    the very end ("harbour lights 3"): whether it is the volume depends on the
    other title (``_settle``). ``words`` are those outside brackets, without a
    leading ``article``; a title that is nothing but a bracket keeps its
    words. ``subtitle_cuts`` are the places in ``words`` where a subtitle may
    begin."""
    pairs = _pairs(folded)
    mark = _volume_mark(pairs, stated)
    rest = folded
    for pair in pairs:
        rest = _blank(rest, pair[2], pair[3], _PAIR_WAS_HERE + _CUT if pair is mark else _PAIR_WAS_HERE)

    # A number that only a pair stands behind is not at the very end.
    ending = folded if mark is None else _blank(folded, mark[2], mark[3])
    ending = _BRACKETED.sub(lambda m: " " * len(m.group()), ending)
    tail, spelled_out, last = None, False, _LAST_NUMBER.search(ending)
    if last is not None and not any(p[2] <= last.start() < p[3] for p in pairs):
        before = ending[:last.start()]
        if _words(before) and not _LAST_NUMBER.search(before):  # else it is the title, or one of several
            tail, spelled_out = _number(last), last["word"] in _NUMBER_WORDS
            rest = _blank(rest, last.start(), last.end())

    counted = _ANY_NUMBER.sub(lambda m: _number_word(_number(m)), rest)
    # A volume in brackets still has its place in the title.
    words, cuts = _words_and_cuts(
        _BRACKETED.sub(lambda m: " " + _NO_STAND_IN.sub("", m.group()) + " ", counted))
    if not words:
        words, cuts = _words(counted), ()
    article = words.pop(0) if len(words) > 1 and words[0] in _ARTICLES else None
    return TitleParts(
        article=article,
        words=tuple(words),
        volume=float(stated) if stated is not None else mark[1] if mark else None,
        volume_from_title=stated is None and mark is not None,
        mark=mark and mark[:2],
        pairs=frozenset(p[:2] for p in pairs if p is not mark),
        numbers=frozenset(_number(m) for m in _ANY_NUMBER.finditer(rest)),
        tail=tail,
        # "Harbour Lights 3", "Harbour Lights III"; "The Chosen One" is no volume.
        tail_may_be_volume=mark is None and stated in (None, tail) and not spelled_out,
        brackets=frozenset(w for part in _BRACKETED.findall(rest) if (w := " ".join(_words(part)))),
        # Nothing runs to the end when a tail stands there.
        subtitle_cuts=() if tail is not None else tuple(c - (article is not None) for c in cuts),
    )


def volume_in_title(title: str, volume: float) -> bool:
    """Whether a title says itself that it is ``volume``: "Vol. 3", "Volume
    Ten". A bare number does not say so: the 8 of "Unit No. 8"."""
    return read_title(_fold(title), volume).mark is not None


def _settle(title: TitleParts, other: TitleParts) -> TitleParts:
    """A bare number at the end is the volume ("Harbour Lights 3"), unless the
    other title ends in it too: then it belongs to the title they share
    ("Unit No. 8", every volume of it)."""
    tail = title.tail
    if tail is None:
        return title
    if title.tail_may_be_volume and tail != other.tail:
        return replace(title, tail=None, volume=tail, volume_from_title=title.volume is None)
    return replace(title, tail=None, words=(*title.words, _number_word(tail)), numbers=title.numbers | {tail})


def _same_word_respelled(a: str, b: str) -> bool:
    """One letter more, inside the word: "harbor", "harbour"."""
    short, long = sorted((a, b), key=len)
    return (
        len(long) == len(short) + 1 and short[0] == long[0] and short[-1] == long[-1]
        and bool(_SPELLING.fullmatch(short) and _SPELLING.fullmatch(long))
        and any(long[:i] + long[i + 1:] == short for i in range(len(long)))
    )


SAME_WORDS, RESPELLED, LONGER = range(3)


def _compare_words(a: tuple[str, ...], b: tuple[str, ...]) -> Optional[int]:
    """``SAME_WORDS`` or ``RESPELLED`` when two titles have the same words,
    else None."""
    if len(a) != len(b):
        return None
    in_a, in_b = Counter(a), Counter(b)
    only_a, only_b = (in_a - in_b).elements(), (in_b - in_a).elements()
    differ = list(zip(only_a, only_b))
    if not all(_same_word_respelled(x, y) for x, y in differ):
        return None
    return RESPELLED if differ else SAME_WORDS


def _has_subtitle(longer: TitleParts, shorter: TitleParts) -> bool:
    """``longer`` is ``shorter`` and then a subtitle: "Harbour Lights, Vol. 3:
    Tidewater". Where it begins must show, or "Keeper Chronicles" would be a
    longer "Keeper"."""
    if shorter.article not in (None, longer.article):
        return False    # "Old Harbour" has another word in the place of "The Harbour"'s article
    return any(
        cut < len(longer.words) and _OTHER_BOOK.isdisjoint(longer.words[cut:])
        and _compare_words(longer.words[:cut], shorter.words) is not None
        for cut in longer.subtitle_cuts
    )


def title_match(entry: TitleParts, book: TitleParts) -> Optional[int]:
    """How the titles of an entry and a library book name one book, best
    first: ``SAME_WORDS``, ``RESPELLED`` ("Harbor", "Harbour") or ``LONGER``
    (one has a subtitle on top, under the same volume). None when they are not
    likely one book.

    Strict, because a wrong suggestion could put a reading on another volume
    for good, and a missed one costs a search. A volume only one side knows is
    no objection, unless it is read from a title: "Harbour Lights 2" is not
    "Harbour Lights". "Keeper, Part 2" is volume 2 of "Keeper", since a part
    is the volume in many series. When the book's title says "Part 2" too and
    the library counts it as another volume, the part belongs to the title and
    the entry names no volume."""
    entry, book = _settle(entry, book), _settle(book, entry)
    if entry.volume_from_title and not book.volume_from_title and entry.mark in book.pairs:
        entry = replace(entry, volume=None, volume_from_title=False, mark=None, pairs=entry.pairs | {entry.mark})
    if entry.volume is None or book.volume is None:
        if entry.volume_from_title or book.volume_from_title:
            return None
    elif entry.volume != book.volume:
        return None
    if entry.pairs != book.pairs or entry.numbers != book.numbers:
        return None
    if entry.brackets and book.brackets and entry.brackets != book.brackets:
        return None
    if not entry.words or not book.words:
        return None
    if len(entry.words) == len(book.words):
        return _compare_words(entry.words, book.words)
    if entry.volume is None or book.volume is None:
        return None
    shorter, longer = sorted((entry, book), key=lambda title: len(title.words))
    return LONGER if _has_subtitle(longer, shorter) else None


def likely_books(db: Session, user: User, entry: Book) -> tuple[list[Book], bool]:
    """The library books the file-less ``entry`` probably is, best first and
    at most ``LIKELY_MAX``, and whether there are more. Only ever shown to the
    user as a suggestion; nothing is moved on it.

    A book is likely when its title says the same (``title_match``) and its
    authors are the same. A shared ISBN stands in for the authors only under
    the very same title: libraries carry wrong-edition ISBNs. The entry's
    volume is the one it states, or else the one its file names agree on."""
    isbn, authors, title = _isbn(entry.isbn), _author_key(entry.author), _fold(entry.title)
    volume = entry.series_index
    if volume is None:
        hints = _document_hints(db, user.id, entry.id) - {None}
        volume = hints.pop() if len(hints) == 1 else None
    mine = read_title(title, volume)

    found: list[tuple[bool, int, float, str, int]] = []
    for c in library_candidates(db, user):
        same_isbn = bool(isbn) and c.isbn_key == isbn
        same_authors = bool(authors) and c.author_key == authors
        if not (same_authors or (same_isbn and c.title_key == title)):
            continue
        match = title_match(mine, read_title(c.title_key, c.series_index))
        if match is not None:
            index = c.series_index if c.series_index is not None else math.inf
            found.append((not same_isbn, match, index, c.title_key, c.id))
    ids = [row[-1] for row in sorted(found)[:LIKELY_MAX]]
    books = {b.id: b for b in db.query(Book).filter(Book.id.in_(ids))} if ids else {}
    return [books[i] for i in ids if i in books], len(found) > LIKELY_MAX


class MoveBlocked(Exception):
    """Something still points at the entry, so its reading was not moved."""


class MoveGone(Exception):
    """One of the two books went away before the move got its turn."""


def move_reading(db: Session, user: User, entry: Book, new: Book) -> None:
    """The user says the file-less ``entry`` is ``new``, a book in their
    library: all of their reading on it moves there and the entry is deleted.
    Unlike ``take_over`` this starts from the entry, so it takes every
    document at once and needs none. All or nothing: raises ``MoveBlocked``
    with nothing changed when the entry could not be emptied, ``MoveGone``
    when the entry is not there any more (a second request for the same move)
    or the library book is not. The caller has checked that both books are the
    user's to use.

    Runs in a savepoint. On SQLite that is the whole transaction when nothing
    was written before it, so its end commits the move then; otherwise the
    move is saved with the caller's commit."""
    from backend.models.tome_sync import Annotation, ReadingSession
    from backend.services.audit import audit

    if (entry.id == new.id or entry.status != BOOK_NO_FILE or entry.added_by != user.id
            or new.status != BOOK_ACTIVE):
        raise MoveBlocked
    old_id, old_title, new_id, new_title = entry.id, entry.title, new.id, new.title

    with db.begin_nested():
        # A write comes first: it waits for its turn behind a device's sync
        # and only then sees the data. Reading first would fix the view of the
        # data, and a sync saved after that would make every write here fail.
        still_there = db.query(Book).filter(
            Book.id == old_id, Book.status == BOOK_NO_FILE, Book.added_by == user.id,
        ).update({Book.updated_at: Book.updated_at}, synchronize_session=False)
        if not still_there or not db.query(Book.id).filter(
                Book.id == new_id, Book.status == BOOK_ACTIVE).first():
            raise MoveGone

        def count(model) -> int:
            return db.query(model.id).filter(model.user_id == user.id, model.book_id == old_id).count()

        moved = {"sessions": count(ReadingSession), "highlights": count(Annotation)}
        documents = db.query(KOSyncDocumentMap).filter(
            KOSyncDocumentMap.tome_user_id == user.id, KOSyncDocumentMap.book_id == old_id,
        ).all()
        moved["documents"] = len(documents)
        for doc_map in documents:
            _move_document(db, user.id, doc_map, new_id)
        db.flush()
        _move_page_stats(db, user.id, old_id, new_id)
        _move_goals(db, user.id, old_id, new_id)
        if not _replace(db, user, old_id, new_id):
            raise MoveBlocked
        audit(db, "books.reading_moved", user_id=user.id, username=user.username,
              resource_type="book", resource_id=new_id, resource_title=new_title,
              details={"from_id": old_id, "from_title": old_title, "to_id": new_id, **moved}, commit=False)
    logger.info("kosync: user %s moved the reading on file-less book %s (%s) to book %s",
                user.id, old_id, old_title, new_id)


def _move_page_stats(db: Session, user_id: int, old_book_id: int, new_book_id: int) -> None:
    """Imported KOReader page statistics, and which KOReader book they came
    from. A row both books hold (the same page at the same moment on the same
    device) stays once. Does not commit."""
    from backend.models.ko_stats import KoStatsBookMatch, PageStat

    there = {
        tuple(row) for row in db.query(PageStat.page, PageStat.start_time, PageStat.device)
        .filter(PageStat.user_id == user_id, PageStat.book_id == new_book_id)
    }
    for row in db.query(PageStat).filter(PageStat.user_id == user_id, PageStat.book_id == old_book_id).all():
        if (row.page, row.start_time, row.device) in there:
            db.delete(row)
        else:
            row.book_id = new_book_id
    db.query(KoStatsBookMatch).filter(
        KoStatsBookMatch.user_id == user_id, KoStatsBookMatch.book_id == old_book_id,
    ).update({KoStatsBookMatch.book_id: new_book_id}, synchronize_session=False)
    db.flush()


def _move_goals(db: Session, user_id: int, old_book_id: int, new_book_id: int) -> None:
    """A goal to finish the entry by a date is about the library book now. A
    book has one such goal: the library book's own stays. Does not commit."""
    from backend.models.reading_goal import ReadingGoal

    goals = db.query(ReadingGoal).filter(ReadingGoal.user_id == user_id)
    has_one = goals.filter(
        ReadingGoal.target_book_id == new_book_id, ReadingGoal.deleted_at.is_(None),
    ).first() is not None
    for goal in goals.filter(ReadingGoal.target_book_id == old_book_id).all():
        if has_one:
            db.delete(goal)
        else:
            goal.target_book_id = new_book_id
    db.flush()


# ── the very same file ───────────────────────────────────────────────────────

def same_file_book(db: Session, user: User, book: Book) -> Optional[tuple[Book, str]]:
    """The library book that holds the very file this user's file-less
    ``book`` stands for, and the document that says so: one of the user's
    documents on it is the content id of a file Tome has, in a book the user
    can see. Exact, never a guess."""
    from backend.core.permissions import user_can_see_book
    from backend.models.ko_stats import KoHash

    if book.status != BOOK_NO_FILE or book.added_by != user.id:
        return None
    documents = documents_of(db, user, book)
    if not documents:
        return None
    hits = (
        db.query(KoHash.ko_partial_md5, Book)
        .join(Book, Book.id == KoHash.book_id)
        .filter(KoHash.ko_partial_md5.in_(documents), Book.status == BOOK_ACTIVE)
        .order_by(KoHash.id)
        .all()
    )
    found = {b.id: (b, md5) for md5, b in hits if user_can_see_book(db, user, b)}
    return next(iter(found.values())) if len(found) == 1 else None


def reunite(db: Session, user: User, book: Book) -> Optional[Book]:
    """A device is syncing to this user's file-less ``book``. When the file
    has reached the library since, the library book takes it over. Returns
    the library book once the record is gone, else None. Commits when
    something moved."""
    hit = same_file_book(db, user, book)
    if hit is None:
        return None
    new, document = hit
    old_id = book.id
    if not take_over(db, user, book, new, document):
        return None
    db.commit()
    return new if db.get(Book, old_id) is None else None


def on_file_recorded(db: Session, book_id: int, md5: str) -> None:
    """A library file's content id was just recorded (upload, scan, import).
    Whoever added the book and already read that very file from a reader gets
    their reading moved onto it at once. Other users' records wait for their
    next sync (``reunite``), where what they may see is settled. Never raises;
    does not commit."""
    try:
        # One indexed lookup per recorded file; a scan of a large library
        # pays nothing more unless a reader's record is waiting.
        if db.query(KOSyncDocumentMap.id).filter(KOSyncDocumentMap.document == md5).first() is None:
            return
        db.flush()
        new = db.get(Book, book_id)
        if new is None or new.status != BOOK_ACTIVE or not new.added_by:
            return
        rows = (
            db.query(KOSyncDocumentMap, Book)
            .join(Book, Book.id == KOSyncDocumentMap.book_id)
            .filter(
                KOSyncDocumentMap.document == md5,
                KOSyncDocumentMap.tome_user_id == new.added_by,
                Book.status == BOOK_NO_FILE,
                Book.added_by == new.added_by,
            )
            .all()
        )
        if not rows:
            return
        user = db.get(User, new.added_by)
        if user is None:
            return
        for _doc_map, old in rows:
            with db.begin_nested():
                take_over(db, user, old, new, md5)
    except Exception:
        logger.exception("kosync: could not hand a file-less book over to book %s", book_id)
