"""TomeSync API — custom KOReader plugin endpoints.

Auth: Bearer API key (not JWT) for all /api/tome-sync/ endpoints.
Plugin download: Bearer JWT for /api/plugin/koreader.
"""
import calendar
import io
import json
import logging
import zipfile
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlsplit

from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel as PydanticBaseModel, field_validator
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from backend.core.config import settings
from backend.core.database import get_db
from backend.core.urls import public_base_url
from backend.core.permissions import book_visibility_filter, user_can_see_book
from backend.core.ratings import validate_rating
from backend.core.security import get_current_user, get_current_user_no_api_token
from backend.models.user import User
from backend.models.book import Book, BookFile, BookTag
from backend.models.library import Library, SavedFilter
from backend.models.user_book_status import UserBookStatus
from backend.models.tome_sync import Annotation, AnnotationTombstone, ApiKey, ReadingSession, TomeSyncPosition
from backend.models.ko_stats import StatsImport
from backend.models.send_queue import SendQueueItem
from backend.services.book_progress import (
    apply_progress_to_status, upsert_position, restart_reading, reset_hardcover_read_state,
)
from backend.services.hardcover_sync import nudge as hardcover_nudge
from backend.services.session_hygiene import is_suspect, notify_suspect_session
from backend.services.audit import audit

router = APIRouter(tags=["tome-sync"])
logger = logging.getLogger(__name__)

# Plugin versioning. BUILD is the ONLY value compared for self-update (monotonic
# integer — bump on every plugin code change). SEMVER is human-facing display.
# VERSION is kept as a back-compat alias (= str(BUILD)) for old plugins and the
# web UI, which read `version` from /plugin/version.
# BUILD 14: the HTTPS-sync fix also shipped as 1.2.1 (BUILD 13, cut from the
# v1.2.0 tag). main's impl carries more than 1.2.1's, so it must take a *higher*
# build than 13 — otherwise a device that updated to 1.2.1's build-13 impl and
# later points at a main/1.3.0 server (also 13) would not re-download main's
# richer impl. Hence 14.
# BUILD 31: half-star ratings — rating_baseline entries split into
# {remote, device} so a Tome half-star rounded onto the whole-star sidecar is
# never pushed back as a "local edit" (old {rating=...} entries migrate on read).
# BUILD 32: hygiene batch — clock-offset guard (device_time on annotation syncs;
# server-minted stamps shifted into the device frame; future-stamp clamps),
# pull-conflict strategy settings (forward/backward × prompt/silent/never), and
# a dedicated tomesync_state.lua for the data tables (migrated out of
# G_reader_settings, pruned for books no longer on disk).
# BUILD 36: shelves axis — the device browser gains a Shelves entry backed by
# GET /tome-sync/{shelves,shelf-books}; shelf params resolve server-side via
# the device-supported subset of the dashboard filters (drift-checked against
# /books in tests). Mixed lists download by each book's own identity.
# BUILD 33: catalog batch — device search (submit-based + recent searches),
# author browse axis, read-status write-back (hold a book row); the shared
# _bookListMenu drill-down shows per-book status markers. Server side: series
# list N+1 fixed, /tome-sync/{authors,author-books,search} + PUT status.
# BUILD 34: library sweep — "Sync closed books" walks the device for books
# TomeSync never synced, resolves them by partial-MD5 in batches
# (POST /tome-sync/match-hashes) and adopts each sidecar's status/rating/
# progress via the fill-gaps-only POST /tome-sync/sweep/{book_id}. Ack-gated
# ledger keyed by sidecar mtime → resumable, re-run-safe.
# BUILD 35: sync on suspend (issue #128) — opt-in catch-up of pending
# sessions/ratings + reading-history backfill when the device sleeps, with an
# aggressive variant that turns WiFi on first (turnOnWifiAndWaitForConnection,
# bypassing wifi_enable_action so "prompt" never dialogs onto the sleep
# screen). onNetworkConnected also runs the history backfill now (was
# launch-only) and no longer requires an open book to flush pending state.
# BUILD 39: "Sync now" pulls before it pushes (issue #175) — the server
# position runs through the same forward/backward pull-conflict strategy as
# book open, so a device that is behind no longer overwrites newer progress
# from another device; the push happens after the pull settles. Pairs with the
# server-side TOME_KOSYNC_POSITION_BRIDGE read bridge (experimental, off by
# default), which lets that pull also see third-party KOSync client pushes.
# BUILD 41: device-side connection settings (#181, #185) — baked server URL /
# API key / username become DEFAULT_* fallbacks overridable in Settings. The
# server URL is user-editable (a device whose baked URL went stale cannot
# self-update its way out, so the fix must live on the device); the API key is
# never typed — "Sign in with code" runs the existing Quick Connect flow
# (initiate → code entered in web UI → poll → JWT → mint plugin API key); the
# username is display-only, derived from /auth/me at pairing time. Plus an
# input_hint fix (ghost text never showed; the field was misnamed "hint") and
# a settings-menu reorder. Co-developed with @pabsan-0.
# BUILD 46: sync code — reading done offline handed to an online phone as a
# QR code (sessions, positions, ratings that could not be sent), scanned by
# the Tome app or the web UI and posted to /api/sync-code. Positions that
# fail to PUT are now remembered per book (tomesync_pending_positions) so
# the code has them; closing a book while offline now queues its session
# like the suspend path already did (it used to be dropped); the session
# queue cap rises 50 -> 200. "Scanned" moves a watermark
# (tomesync_scan_mark); the queues themselves still flush over WiFi and the
# server dedups. Gesture: "TomeSync: Show sync code".
# BUILD 47: sync code review fixes. "Show sync code" now ends the sitting
# in progress (as a lid close would) and starts a new one, so the book being
# read is in the code and not only its position; the menu count "(N)" counts
# unsent items only (the open book's live position no longer makes it read
# "(1)" after a full sync).
# BUILD 49 (48 is taken by an unmerged branch already on devices): network
# resilience (issue #249). Every request runs on KOReader's UI thread, so an
# online-but-unreachable server froze the screen for the connect timeout.
# The back-off now starts after the FIRST request with no answer (was three)
# and doubles 1, 2, 4, 8 min up to 15 (was a flat 60 s); interactive actions
# clear it. Opening a book no longer waits on the network (resolve and
# position pull run once the book is on screen). Optional fallback server
# URL (tomesync_fallback_url) tried when the main one does not answer; the
# address that answered last is tried first (tomesync_active_url).
# BUILD 50: device inventory. The plugin sends the Tome ids of the books on
# the device (book map, files that still exist) to PUT
# /tome-sync/device-books on launch, resume, WiFi up, Sync now and a few
# seconds after the book map changes; the server replaces the device's list,
# so deletes drop out on the next push. Powers "On <device>" in web and app.
# BUILD 54 (53 is taken by the unmerged feat/ai-provider branch): reading
# status from Tome (issue #296). The plugin asks POST
# /tome-sync/statuses for the status of the books on the device (same
# book id + partial-MD5 gate as the metadata sync) and writes it into
# KOReader's own book status (sidecar summary.status), so a book finished on
# one device shows as finished on the others. On by default
# (tomesync_status_sync); runs after launch, on wake, when WiFi connects and
# from "Sync now". A per-file baseline of the last Tome status means only a
# CHANGE in Tome is applied, so a mark set by hand on the device stays.
# BUILD 55: review fixes. A book Tome does not have is looked up again only
# after 5 minutes or a WiFi reconnect (was every page turn, each a blocking
# request); the self-update sends the main server address (server_url) so an
# update fetched over the fallback address does not bake that one in; the
# self-update checks its file writes (write, close, read-back) before the
# swap. Baked config values are escaped for Lua.
# BUILD 56 (#360): JSON null is kept out of KOReader's annotations and out of
# the timestamp comparisons (a highlight without a note crashed Bookmarks).
# BUILD 57: the annotation baseline moved from the plugin's state file into
# each book's sidecar, where KOReader keeps the annotations, and a sync that
# changed anything writes the sidecar at once. Before, a crash between the
# baseline write and KOReader's own sidecar write made the next sync report
# freshly imported highlights as deleted. The old baseline is not taken over.
# BUILD 58: a book that is on the device but not in Tome gets a book record
# without a file (POST /tome-sync/resolve: the lookup first, then the same
# exact title and author match and the same file-less record a KOSync reader's
# sideloaded file gets, backend/services/kosync_books.py). Before, such a book
# synced nothing from a plugin device unless a KOSync reader had pushed it
# first. Asked for after three page turns or by "Sync now"; setting
# tomesync_add_unknown_books (on unless switched off). A Tome without the
# route answers 405 and the plugin stops asking until KOReader restarts.
# BUILD 60 (#375): "Upload this book to Tome". For
# a book Tome holds no file for, the menu offers to send the file; the entry
# becomes a library book under the same id. By tap only. The plugin first asks
# GET /tome-sync/upload/{book_id} (role, format, size limit, same file already
# there), then streams the file as the raw body of the POST; when sending
# breaks off it still reads the answer, so a proxy's size limit is named.
# Which books have no file comes with the resolve and position answers
# (no_file) and is kept in tomesync_no_file. A Tome without the route answers
# 404; the item then stays hidden until KOReader restarts.
# BUILD 61: "One more chapter". With a bedtime set (TomeSync > Bedtime, or on
# the web), or with "Stop after this chapter" armed, turning past the last page
# of a chapter shows a card: "Good night" or "One more chapter". The answers
# wait in KOReader's settings (tomesync_chapter_stops) and go to POST
# /tome-sync/chapter-stops where the plugin talks to Tome anyway; the bedtime
# is mirrored through /tome-sync/bedtime. Off by default; a Tome without the
# routes is left alone. The card is one block of plain Lua (_BEDTIME_CARD_LUA)
# with its ties to the plugin listed at its top.
TOMESYNC_PLUGIN_BUILD = 61
TOMESYNC_PLUGIN_SEMVER = "1.24.0"
TOMESYNC_PLUGIN_VERSION = str(TOMESYNC_PLUGIN_BUILD)


# ── API key auth ──────────────────────────────────────────────────────────────

def _get_api_key_user(
    authorization: str = Header(..., description="Bearer <api_key>"),
    db: Session = Depends(get_db),
) -> User:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Bearer token required")
    plaintext = authorization.removeprefix("Bearer ").strip()
    # Hash the incoming plaintext and look up by hash. Plaintext is never stored.
    key_hash = ApiKey.hash_key(plaintext)
    api_key = db.query(ApiKey).filter(ApiKey.key_hash == key_hash).first()
    # A CrossPoint reader's key opens only the reader's own routes
    # (backend/api/crosspoint.py), never these.
    if not api_key or api_key.kind != ApiKey.KIND_PLUGIN:
        raise HTTPException(status_code=401, detail="Invalid API key")
    user = db.get(User, api_key.user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    from backend.core.security import refuse_if_password_change_pending
    refuse_if_password_change_pending(user)
    # Update last_used_at
    api_key.last_used_at = datetime.utcnow()
    db.commit()
    return user


def _get_position(db: Session, user_id: int, book_id: int) -> Optional[TomeSyncPosition]:
    return (
        db.query(TomeSyncPosition)
        .filter(TomeSyncPosition.user_id == user_id, TomeSyncPosition.book_id == book_id)
        .first()
    )


_CHAPTER_START = None


def _chapter_start_only(progress: Optional[str]) -> bool:
    """True for a locator that only names a chapter, not a place inside it
    ("/body/DocFragment[7]", "/body/DocFragment[7].0", ".../body.0").

    A reader that cannot map its page to a paragraph sends this next to an
    exact percentage. Passed on as-is, the plugin would jump to the start of
    the chapter; without a locator it jumps by the percentage, which is the
    better of the two.
    """
    import re
    global _CHAPTER_START
    if _CHAPTER_START is None:
        _CHAPTER_START = re.compile(r"^/body/DocFragment\[\d+\](?:/body)?(?:\.0+)?$")
    return bool(progress) and bool(_CHAPTER_START.match(progress.strip()))


def _newest_kosync_progress(db: Session, user_id: int, book_id: int):
    """Newest KOSync push for this (Tome user, book), or None.

    Read side of the #175 interop bridge (TOME_KOSYNC_POSITION_BRIDGE): joins
    the user's document maps to KOSyncProgress through their linked KOSync
    account(s). Both stores are server-stamped, so comparing timestamps is
    free of device clock skew.
    """
    from backend.models.kosync import KOSyncDocumentMap, KOSyncProgress, KOSyncUser

    return (
        db.query(KOSyncProgress)
        .join(KOSyncUser, KOSyncProgress.user_id == KOSyncUser.id)
        .join(
            KOSyncDocumentMap,
            (KOSyncDocumentMap.document == KOSyncProgress.document)
            & (KOSyncDocumentMap.tome_user_id == KOSyncUser.user_id),
        )
        .filter(KOSyncUser.user_id == user_id, KOSyncDocumentMap.book_id == book_id)
        .order_by(KOSyncProgress.timestamp.desc())
        .first()
    )


# ── Filename → book resolution helpers ────────────────────────────────────────
# These back the heuristic fallbacks in resolve_book, which only fire for files
# that never passed through Tome (no content-hash, no exact path). A wrong guess
# there silently writes one book's progress and annotations onto another, so the
# matching is deliberately strict: it would rather return 404 (device keeps
# local-only tracking) than clobber the wrong book.

# Titles/stems shorter than this may match only by exact equality — a bare
# "It"/"Us"/"Go" substring otherwise swallows unrelated sideloaded filenames.
_MIN_HEURISTIC_LEN = 4


def _phrase_index(haystack: str, needle: str) -> int:
    """Index of needle in haystack where it is not glued to an alphanumeric on
    either side (a whole-phrase occurrence), or -1. Tolerant of punctuation in
    needle, unlike a naive ``\\b`` regex."""
    start = 0
    n = len(needle)
    while True:
        pos = haystack.find(needle, start)
        if pos == -1:
            return -1
        before = haystack[pos - 1] if pos > 0 else ""
        after = haystack[pos + n] if pos + n < len(haystack) else ""
        if not before.isalnum() and not after.isalnum():
            return pos
        start = pos + 1


def _title_in_stem(title_l: str, stem_l: str) -> bool:
    """Book title occurs as a whole phrase inside the filename stem. Short
    titles must equal the stem exactly, so "It" can't match "The Italian Job"."""
    if len(title_l) < _MIN_HEURISTIC_LEN:
        return title_l == stem_l
    return _phrase_index(stem_l, title_l) != -1


def _stem_in_title(stem_l: str, title_l: str) -> bool:
    """Filename stem is a word-boundaried fragment of the title (handles
    truncated names). Minimum length guards against "1" matching "1984"."""
    if len(stem_l) < _MIN_HEURISTIC_LEN:
        return False
    pos = title_l.find(stem_l)
    while pos != -1:
        before = title_l[pos - 1] if pos > 0 else ""
        if not before.isalnum():  # stem begins at a word boundary
            return True
        pos = title_l.find(stem_l, pos + 1)
    return False


# ── Resolve endpoint ─────────────────────────────────────────────────────────

def _is_syncable(book: Optional[Book], user: User) -> bool:
    """A book a plugin device may sync reading for: a library book, or a book
    record without a file that this user's reader created (BOOK_NO_FILE). The
    second is what lets a plugin device and a KOSync reader share one book
    that Tome holds no file for. Browsing and download routes stay on
    library books only."""
    from backend.models.book import BOOK_ACTIVE, BOOK_NO_FILE
    if book is None:
        return False
    return book.status == BOOK_ACTIVE or (book.status == BOOK_NO_FILE and book.added_by == user.id)


def _resolved(book: Book, method: Optional[str] = None) -> dict:
    """A resolve answer. ``no_file`` is there only for a book Tome holds no
    file for; the plugin (build 60+) then offers to upload it."""
    from backend.models.book import BOOK_NO_FILE
    out: dict = {"book_id": book.id}
    if method:
        out["method"] = method
    if book.status == BOOK_NO_FILE:
        out["no_file"] = True
    return out


def _kosync_linked_book(db: Session, user: User, filename: str, ko_md5: str) -> Optional[int]:
    """The book this user's KOSync client linked the same file to, or None.

    Tried by content id first, then by the id a reader derives from the file
    name (MD5 of the base name, extension included). Only a book the user may
    sync (``_is_syncable``) and can see, and never through a link that was a
    guess.
    """
    from backend.models.kosync import KOSyncDocumentMap
    from backend.services.kosync_books import file_name_id

    ids = [d for d in ((ko_md5 or "").strip().lower(), file_name_id(filename)) if d]
    for document in ids:
        row = (
            db.query(KOSyncDocumentMap)
            .filter(KOSyncDocumentMap.tome_user_id == user.id,
                    KOSyncDocumentMap.document == document)
            .first()
        )
        if row is None or row.guessed:
            continue
        book = db.get(Book, row.book_id)
        if _is_syncable(book, user) and user_can_see_book(db, user, book):
            return book.id
    return None


@router.get("/tome-sync/resolve")
def resolve_book(
    filename: str,
    ko_md5: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Match a filename to a Tome book ID.

    Download paths name files differently — OPDS/single download use
    '{title}.ext', the series browser uses 'Vol. X — Title.ext', and a user
    naming template can produce e.g. '{series} - 02 - {title}.ext'. This is a
    best-effort fallback used only when the plugin has no cached id for the file,
    so it must never *guess* between two plausible books: a wrong guess silently
    writes one book's reading progress onto another (issue: vol-2 mapped to
    vol-1 because the series shared its name with its first book, so vol-1's
    title appeared inside vol-2's filename).
    """
    import re

    # 0. Deterministic identity: the device file's KOReader partial-MD5 against
    #    the hashes Tome recorded when it scanned or served the artifact. Exact
    #    however the file was renamed or moved on the device; everything below
    #    is heuristic fallback for files that never passed through Tome.
    if ko_md5:
        from backend.services.ko_hash import lookup_visible_book_ids
        # A book this user may not see is no answer: the device could not
        # sync to it, and its id would say that the library holds it.
        hit = lookup_visible_book_ids(db, user, [ko_md5]).get(ko_md5)
        if hit is not None:
            return {"book_id": hit, "method": "ko_hash"}

    # 0b. A KOSync client (CrossInk, Readest, stock KOReader sync) may already
    #     have this very file linked to a book for this user, including a book
    #     Tome holds no file for. Its document id is either KOReader's
    #     partial-MD5 of the content (what the plugin sends as ko_md5) or the
    #     MD5 of the file's name, so both are exact, not guesses. A guessed
    #     link is never followed.
    linked = _kosync_linked_book(db, user, filename, ko_md5)
    if linked is not None:
        return _resolved(db.get(Book, linked), "kosync_document")

    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    stem_l = stem.lower()

    # 1. Exact file path match in book_files — the only unambiguous signal.
    book_files = (
        db.query(BookFile)
        .filter(BookFile.file_path.endswith("/" + filename) | (BookFile.file_path == filename))
        .order_by(BookFile.id)
        .all()
    )
    for book_file in book_files:
        book = db.get(Book, book_file.book_id)
        if book and book.status == "active" and user_can_see_book(db, user, book):
            return {"book_id": book.id}

    # Volume number, in any of the shapes the download paths emit:
    #   "Vol. 12", "Vol. 2.5", "v01", or a separator-delimited token
    #   "Series - 02 - Title". The separator token is bounded to 1-3 digits so a
    #   4-digit year ("Foo - 1984 - Bar") is not misread as volume 1984, and the
    #   "Vol." form accepts a half-volume (2.5) instead of truncating to 2.
    vol_num = None
    vol_match = (
        re.search(r'[Vv]ol\.?\s*(\d+(?:\.\d+)?)', stem)
        or re.search(r'\bv(\d{1,3})\b', stem)
        or re.search(r'[-—]\s*(\d{1,3})\s*[-—]', stem)
    )
    if vol_match:
        vol_num = float(vol_match.group(1))

    # Library books, plus this user's own books without a file (a reader's
    # sideloaded book): the same file on a plugin device belongs to that one.
    from sqlalchemy import and_, or_
    from backend.models.book import BOOK_NO_FILE
    from backend.core.permissions import is_admin
    all_active_q = db.query(Book).filter(
        or_(Book.status == "active", and_(Book.status == BOOK_NO_FILE, Book.added_by == user.id))
    )
    if not is_admin(user):
        all_active_q = all_active_q.filter(book_visibility_filter(db, user))
    all_active = all_active_q.all()

    # 2. Forward match: the book's title appears as a whole phrase in the
    #    filename (short titles must match exactly — see _title_in_stem).
    candidates = [b for b in all_active if b.title and _title_in_stem(b.title.lower(), stem_l)]

    # When the filename carries a volume number it is authoritative: only a book
    # at that exact index may resolve. An index-less (standalone) candidate must
    # NOT win by substring — a numbered file does not belong to an unnumbered
    # book — and two books at the same index are genuinely ambiguous.
    if vol_num is not None:
        exact = [b for b in candidates if b.series_index == vol_num]
        if len(exact) == 1:
            return _resolved(exact[0])
        raise HTTPException(
            status_code=404, detail="Ambiguous filename; could not resolve uniquely"
        )

    if len(candidates) == 1:
        return _resolved(candidates[0])

    if candidates:
        # Most-specific title wins: the longest book title present in the filename
        # (e.g. "Dune Messiah" beats the "Dune" nested inside it). A tie is
        # genuinely ambiguous — refuse rather than clobber another book's progress.
        candidates.sort(key=lambda b: len(b.title or ""), reverse=True)
        if len(candidates[0].title) > len(candidates[1].title):
            return _resolved(candidates[0])
        raise HTTPException(
            status_code=404, detail="Ambiguous filename; could not resolve uniquely"
        )

    # 3. Reverse fallback: the stem is a word-boundaried fragment of exactly one
    #    title (truncated names). Min length guards against "1" → "1984"; a
    #    volume number, if present, still requires an exact index match.
    reverse = [b for b in all_active if b.title and _stem_in_title(stem_l, b.title.lower())]
    if vol_num is not None:
        reverse = [b for b in reverse if b.series_index == vol_num]
    if len(reverse) == 1:
        return _resolved(reverse[0])

    raise HTTPException(status_code=404, detail="No matching book found")


class ResolveOrAddRequest(PydanticBaseModel):
    filename: str
    ko_md5: str = ""
    # What KOReader read from the file: title, authors, series, series_index,
    # isbn. Free-form on purpose; odd metadata must never fail the request
    # (``kosync_books.clean_metadata`` keeps what is usable).
    metadata: Optional[object] = None


@router.post("/tome-sync/resolve")
def resolve_or_add_book(
    body: ResolveOrAddRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """The book for a file on a plugin device, added when Tome has none.

    First the lookup of ``GET /tome-sync/resolve``, unchanged. Only when that
    finds nothing does the file get what a KOSync reader's sideloaded file
    gets (``kosync_books.resolve``): a link to the one library book with the
    same title and author, else a book record without a file, made from the
    device's metadata. Several matching library books, or a record the user
    deleted before, stay a 404: nothing is guessed and nothing comes back.

    The link is stored under the file's content id (KOReader's partial MD5,
    the id a KOSync reader in "binary" mode uses too), so another device with
    the same file lands on the same book.
    """
    import hashlib
    import re
    from sqlalchemy.exc import IntegrityError
    from backend.models.kosync import KOSyncDocumentMap
    from backend.services import kosync_books

    try:
        return resolve_book(filename=body.filename, ko_md5=body.ko_md5, db=db, user=user)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise

    # Adding a book record is for members, like a KOSync reader's push; a
    # guest's device only gets the lookup.
    from backend.core.permissions import has_role
    if not has_role(user, "member"):
        raise HTTPException(status_code=404, detail="No matching book found")

    name = (body.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    document = (body.ko_md5 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", document):
        document = hashlib.md5(name.encode("utf-8")).hexdigest() if name else ""
    if not document:
        raise HTTPException(status_code=404, detail="No matching book found")

    # A link for this file that the lookup above did not follow (a guess, or
    # a book this user cannot sync) is settled by hand on the book page, never
    # replaced from here.
    taken = (
        db.query(KOSyncDocumentMap.id)
        .filter(KOSyncDocumentMap.tome_user_id == user.id, KOSyncDocumentMap.document == document)
        .first()
    )
    if taken is not None:
        raise HTTPException(status_code=404, detail="No matching book found")

    raw = dict(body.metadata) if isinstance(body.metadata, dict) else {}
    raw["filename"] = name or raw.get("filename")
    try:
        meta = kosync_books.store_metadata(db, user.id, document, raw)
        if meta is None:
            raise HTTPException(status_code=404, detail="No matching book found")
        db.commit()
        doc_map = kosync_books.resolve(db, user, document, meta)
    except IntegrityError:
        # The same file asked about twice at once: the other request made it.
        db.rollback()
        doc_map = (
            db.query(KOSyncDocumentMap)
            .filter(KOSyncDocumentMap.tome_user_id == user.id, KOSyncDocumentMap.document == document)
            .first()
        )
    if doc_map is None:
        raise HTTPException(status_code=404, detail="Could not add this book")
    book = db.get(Book, doc_map.book_id)
    if not _is_syncable(book, user) or not user_can_see_book(db, user, book):
        raise HTTPException(status_code=404, detail="No matching book found")
    from backend.models.book import BOOK_NO_FILE
    return _resolved(book, "device_book" if book.status == BOOK_NO_FILE else "device_metadata")


def _visible_book(db: Session, user: User, book_id: int) -> Book:
    """The active book, or 404 when it is missing, removed or hidden from this
    user. A device gets the same answer for a hidden book as for a deleted
    one, which it already handles."""
    book = db.get(Book, book_id)
    if book is None:
        # A record without a file that a library book replaced: see
        # ``_syncable_book``.
        from backend.services.kosync_books import moved_to
        moved = moved_to(db, user.id, book_id)
        book = db.get(Book, moved) if moved is not None else None
    if not book or book.status != "active" or not user_can_see_book(db, user, book):
        raise HTTPException(status_code=404, detail="Book not found")
    return book


def _syncable_book(db: Session, user: User, book_id: int) -> Book:
    """Like ``_visible_book``, for the routes that sync reading: those also
    take a book record without a file that this user's reader created (see
    ``_is_syncable``)."""
    from backend.models.book import BOOK_NO_FILE
    from backend.services import kosync_books

    book = db.get(Book, book_id)
    if book is None:
        # The device still uses the id of a record without a file that a
        # library book has replaced since: answer it on that book.
        moved = kosync_books.moved_to(db, user.id, book_id)
        book = db.get(Book, moved) if moved is not None else None
    elif book.status == BOOK_NO_FILE and book.added_by == user.id:
        # The file may have reached the library since the device first
        # synced it: the library book takes the reading over now.
        book = kosync_books.reunite(db, user, book) or book
    if not _is_syncable(book, user) or not user_can_see_book(db, user, book):
        raise HTTPException(status_code=404, detail="Book not found")
    return book


# ── Position endpoints ────────────────────────────────────────────────────────

@router.get("/tome-sync/position/{book_id}")
def get_position(
    book_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    book = _syncable_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id

    pos = _get_position(db, user.id, book_id)

    # Experimental interop bridge (issue #175, TOME_KOSYNC_POSITION_BRIDGE):
    # serve the newest KOSync push when it beats the stored plugin/web
    # position — the mirror of kosync.py's GET, which serves the Tome position
    # to KOSync clients when that side is newer. Read-only: TomeSyncPosition
    # is never written from KOSync data, so the #156 write-side rule holds.
    # The locator travels as-is (a stock-KOReader xpointer resolves exactly on
    # the device; anything else makes the plugin fall back to the percentage).
    # A book without a file only exists because the user's KOSync reader
    # reported it, so for that book the reader's position always counts; the
    # setting decides for library books.
    from backend.models.book import BOOK_NO_FILE
    if settings.kosync_position_bridge or book.status == BOOK_NO_FILE:
        ks = _newest_kosync_progress(db, user.id, book_id)
        if ks is not None:
            pos_ts = (
                calendar.timegm(pos.updated_at.utctimetuple())
                if pos is not None and pos.updated_at is not None
                else None
            )
            if pos_ts is None or ks.timestamp > pos_ts:
                return {
                    "book_id": book_id,
                    "progress": None if _chapter_start_only(ks.progress) else ks.progress,
                    "percentage": ks.percentage,
                    "device": ks.device or "kosync",
                    "updated_at": datetime.utcfromtimestamp(ks.timestamp).isoformat() + "Z",
                    "no_file": book.status == BOOK_NO_FILE,
                }

    if not pos:
        raise HTTPException(status_code=404, detail="No position stored")

    return {
        "book_id": book_id,
        "progress": pos.progress,
        "percentage": pos.percentage,
        "device": pos.device,
        "updated_at": pos.updated_at.isoformat() + "Z",
        "no_file": book.status == BOOK_NO_FILE,
    }


class PutPositionRequest(PydanticBaseModel):
    progress: Optional[str] = None
    percentage: float
    device: Optional[str] = None


@router.put("/tome-sync/position/{book_id}")
def put_position(
    book_id: int,
    body: PutPositionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    book = _syncable_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id

    # Clamp percentage to 0-1 range
    pct = max(0.0, min(1.0, body.percentage))

    upsert_position(
        db, user_id=user.id, book_id=book_id,
        percentage=pct, progress=body.progress, device=body.device,
    )

    # Keep UserBookStatus in sync via the shared sticky-completion rule.
    # Position sync tracks the device last-write-wins (monotonic=False) — a
    # re-opened book CAN report lower progress; only completion is sticky.
    apply_progress_to_status(
        db, user_id=user.id, book_id=book_id, pct=pct,
        monotonic=False, cfi=body.progress or None,
    )

    db.commit()
    # book_id: the book the position went to. It differs from the id in the
    # path when that one was a record without a file that a library book has
    # replaced; the plugin (build 58+) then keeps the new id for the file.
    # no_file: Tome holds no file for that book (build 60+ offers the upload).
    from backend.models.book import BOOK_NO_FILE
    return {"ok": True, "timestamp": datetime.utcnow().isoformat() + "Z", "book_id": book_id,
            "no_file": book.status == BOOK_NO_FILE}


# ── Rating endpoints ──────────────────────────────────────────────────────────
# The per-user star rating + review live on UserBookStatus, same as the web
# `/books/{id}/rating` and `/status` endpoints — but those authenticate via
# get_current_user (JWT / tome_ tokens) which does not accept the plugin's tk_
# API key. These mirror them under the api-key auth the plugin already uses for
# position/session, so KOReader's native rating can sync both ways.


@router.get("/tome-sync/rating/{book_id}")
def get_rating(
    book_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    book = _syncable_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id

    row = (
        db.query(UserBookStatus)
        .filter(UserBookStatus.user_id == user.id, UserBookStatus.book_id == book_id)
        .first()
    )
    return {
        "book_id": book_id,
        "rating": row.rating if row else None,
        "review": row.review if row else None,
    }


class PutRatingRequest(PydanticBaseModel):
    # The plugin only ever sends whole stars (KOReader's sidecar rating is an
    # int), but the field is float for symmetry with the web endpoint's
    # half-star steps.
    rating: Optional[float] = None  # 1–5 in half-star steps, or null to clear
    review: Optional[str] = None    # free-text, or null to clear


@router.put("/tome-sync/rating/{book_id}")
def put_rating(
    book_id: int,
    body: PutRatingRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    book = _syncable_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id
    validate_rating(body.rating)

    row = (
        db.query(UserBookStatus)
        .filter(UserBookStatus.user_id == user.id, UserBookStatus.book_id == book_id)
        .first()
    )
    if not row:
        row = UserBookStatus(user_id=user.id, book_id=book_id, status="unread")
        db.add(row)

    # The plugin always sends both fields (nil → JSON null), so set both. A null
    # clears, matching the web endpoint's semantics.
    rating_changed = body.rating != row.rating
    row.rating = body.rating
    row.rated_at = datetime.utcnow() if body.rating is not None else None
    row.review = body.review or None
    db.commit()
    if rating_changed:
        hardcover_nudge()
    return {"ok": True, "rating": row.rating, "review": row.review}


# ── Session endpoint ──────────────────────────────────────────────────────────

class PostSessionRequest(PydanticBaseModel):
    book_id: int
    started_at: str  # ISO 8601
    ended_at: Optional[str] = None
    duration_seconds: Optional[int] = None
    progress_start: Optional[float] = None
    progress_end: Optional[float] = None
    pages_turned: Optional[int] = None
    device: Optional[str] = None
    session_uuid: Optional[str] = None  # client dedup key


@router.post("/tome-sync/session", status_code=201)
def post_session(
    body: PostSessionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    book = _syncable_book(db, user, body.book_id)
    body.book_id = book.id  # the device may still use a replaced id

    # Dedup: if same session_uuid already stored, return it
    if body.session_uuid:
        existing = (
            db.query(ReadingSession)
            .filter(ReadingSession.session_uuid == body.session_uuid)
            .first()
        )
        if existing:
            return {"session_id": existing.id}

    try:
        started = datetime.fromisoformat(body.started_at.replace("Z", "+00:00"))
        ended = datetime.fromisoformat(body.ended_at.replace("Z", "+00:00")) if body.ended_at else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid datetime: {exc}")

    session = ReadingSession(
        user_id=user.id,
        book_id=body.book_id,
        started_at=started,
        ended_at=ended,
        duration_seconds=body.duration_seconds,
        progress_start=body.progress_start,
        progress_end=body.progress_end,
        pages_turned=body.pages_turned,
        device=body.device,
        session_uuid=body.session_uuid,
    )
    db.add(session)

    # Keep UserBookStatus in sync — catches up when position PUTs failed but
    # queued sessions flush later. Shared sticky-completion rule; monotonic:
    # a flushed session only ever advances progress, never lowers it.
    if body.progress_end is not None:
        apply_progress_to_status(
            db, user_id=user.id, book_id=body.book_id, pct=body.progress_end,
        )

    # Old plugin builds (< 37) book wall-clock time when a device sits awake
    # unread — flag implausible sessions so the user can trim them (#150).
    if is_suspect(body.duration_seconds, body.pages_turned):
        notify_suspect_session(db, user.id, book.title, body.duration_seconds or 0)

    db.commit()
    db.refresh(session)
    return {"session_id": session.id}


# ── KOReader statistics.sqlite3 import ────────────────────────────────────────
# Backfills the user's full KOReader reading history (page-level dwell data) into
# Tome. Books are matched to Tome books by filename (exact) or fuzzy title+series+
# volume. Idempotent: re-uploading the same rows is a no-op. See
# backend/services/ko_stats_import.py and docs/plans/stats-expansion-plan.md.

class KoStatBookItem(PydanticBaseModel):
    ko_id: int                       # KOReader's local book.id (joins page_stats below)
    md5: str = ""                    # KOReader partial md5 (stable per-device identity)
    title: str = ""
    authors: Optional[str] = None
    series: Optional[str] = None
    filename: Optional[str] = None   # device file path, when the book is still present
    pages: Optional[int] = None              # KOReader book.pages (total)
    total_read_pages: Optional[int] = None   # KOReader book.total_read_pages (distinct read)


class KoStatPageItem(PydanticBaseModel):
    ko_id: int
    page: int
    start_time: int                  # epoch seconds
    duration: int = 0
    total_pages: int = 0


class StatsImportRequest(PydanticBaseModel):
    device: str = ""
    books: list[KoStatBookItem]
    page_stats: list[KoStatPageItem]


@router.get("/tome-sync/stats/watermark")
def ko_stats_watermark(
    device: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Last synced page_stat start_time for this device, so the plugin uploads only newer rows."""
    wm = (
        db.query(StatsImport)
        .filter(StatsImport.user_id == user.id, StatsImport.device == device)
        .first()
    )
    return {"device": device, "last_start_time_synced": wm.last_start_time_synced if wm else 0}


@router.post("/tome-sync/stats/import", status_code=201)
def import_ko_stats(
    body: StatsImportRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    from backend.services.ko_stats_import import import_batch
    return import_batch(
        db, user,
        device=body.device,
        books=[b.model_dump() for b in body.books],
        page_stats=[p.model_dump() for p in body.page_stats],
    )


class RenameDeviceRequest(PydanticBaseModel):
    from_device: str
    to_device: str


@router.post("/tome-sync/stats/rename-device")
def rename_ko_stats_device(
    body: RenameDeviceRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Carry a device's imported history + sync watermark over to the name it
    now reports (plugin build 40 moved every device off the literal "KOReader";
    Settings > Device name renames later). See `ko_stats_import.rename_device`."""
    from backend.services import device_inventory
    from backend.services.ko_stats_import import rename_device
    # The inventory moves in the same transaction (rename_device commits).
    inventory_moved = device_inventory.rename(
        db, user, from_device=body.from_device, to_device=body.to_device)
    result = rename_device(db, user, from_device=body.from_device, to_device=body.to_device)
    result["inventory_moved"] = inventory_moved
    if result["rows_relabelled"] or result["watermark_moved"] or inventory_moved:
        audit(db, "ko_stats.device_renamed", user_id=user.id, username=user.username,
              resource_type="ko_page_stats", resource_id=user.id,
              details={"from": body.from_device, "to": body.to_device, **result})
    return result


class DeviceBooksRequest(PydanticBaseModel):
    device: str
    book_ids: list[int] = []
    plugin_build: Optional[int] = None

    # KOReader's Lua rapidjson encodes an empty table as a JSON object.
    @field_validator("book_ids", mode="before")
    @classmethod
    def _empty_obj_to_list(cls, v):
        return [] if v in (None, {}) else v


@router.put("/tome-sync/device-books")
def put_device_books(
    body: DeviceBooksRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """The complete list of Tome books on the calling device (plugin build 50+).
    Replaces what was stored for the device, so books deleted on the device
    drop out with the next sync. Powers the "On <device>" pills and filters."""
    from backend.services import device_inventory
    device = device_inventory.clean_device(body.device)
    if not device:
        raise HTTPException(422, "device is required")
    if len(body.book_ids) > device_inventory.MAX_BOOK_IDS:
        raise HTTPException(413, "too many book ids")
    return device_inventory.replace(
        db, user, device=device, book_ids=body.book_ids, plugin_build=body.plugin_build)


# ── Annotation endpoints ──────────────────────────────────────────────────────
# Bidirectional across KOReader devices. Identity is the anchor (xPointer). Edit
# conflicts resolve last-write-wins by the KOReader modification time; deletes are
# recorded as tombstones so a stale device can't resurrect a removed highlight.
# Timestamps are KOReader wall-clock strings ("YYYY-MM-DD HH:MM:SS") — they sort
# lexicographically = chronologically, so plain string compare gives LWW ordering.
# (Cross-device clock skew is a documented edge; acceptable for highlight notes.)

class AnnotationItem(PydanticBaseModel):
    anchor: str                          # KOReader pos0 (xPointer) or a stable fallback
    anchor_end: Optional[str] = None     # pos1 (xPointer) — lets another device render it
    highlighted_text: Optional[str] = None
    note: Optional[str] = None
    chapter: Optional[str] = None
    color: Optional[str] = None
    datetime: Optional[str] = None           # KOReader creation time
    datetime_updated: Optional[str] = None   # KOReader modification time (LWW key)
    # Set when this upsert is a device ADOPTING a web-created annotation: the
    # provisional "web:<uuid>" anchor this item replaces. The server drops the
    # provisional row (no tombstone — it's an identity move, not a delete).
    # Anchors are deterministic per book copy, so two devices adopting the same
    # web annotation produce the same real anchor and dedupe on upsert.
    adopted_from: Optional[str] = None

    @property
    def mtime(self) -> str:
        return self.datetime_updated or self.datetime or ""


class DeletedAnchor(PydanticBaseModel):
    anchor: str
    datetime: Optional[str] = None           # client deletion time (LWW key)


class SyncAnnotationsRequest(PydanticBaseModel):
    upserts: list[AnnotationItem] = []
    deletes: list[DeletedAnchor] = []
    # Device wall-clock at request time ("%Y-%m-%d %H:%M:%S"). Lets the server
    # compute this device's clock offset and shift server-minted LWW stamps into
    # the device's frame — see _clock_offset_seconds.
    device_time: Optional[str] = None

    # KOReader's Lua rapidjson encodes an empty table as a JSON object ({}), not an
    # array. Coerce that back to an empty list so an empty upserts/deletes is valid.
    @field_validator("upserts", "deletes", mode="before")
    @classmethod
    def _empty_obj_to_list(cls, v):
        return [] if v in (None, {}) else v


# ── Clock-offset guard ────────────────────────────────────────────────────────
# Annotation LWW stamps are plain wall-clock strings compared lexicographically.
# Stamps a DEVICE minted are in that device's frame (cross-device skew is a
# documented, accepted edge). Stamps the SERVER minted (web create/edit/delete)
# are in the server's frame — and a server clock ahead of a device makes those
# stamps land in the device's *future*, silently outranking every later local
# edit until the device clock catches up. Fix: the device stamps its wall-clock
# on sync requests; the server shifts every server-minted stamp into the
# device's frame, both in comparisons and in the response it returns.

_KO_DT_FMT = "%Y-%m-%d %H:%M:%S"
# Below this, treat the clocks as synchronized: request latency and second
# truncation produce small spurious offsets, and shifting by them would churn
# stamps for correctly-configured setups.
_CLOCK_OFFSET_TOLERANCE_S = 120


def _clock_offset_seconds(device_time: Optional[str]) -> int:
    """Seconds the server clock is AHEAD of the device clock (0 = in sync)."""
    if not device_time:
        return 0
    try:
        dev = datetime.strptime(device_time.strip()[:19], _KO_DT_FMT)
    except ValueError:
        return 0
    offset = round((datetime.now() - dev).total_seconds())
    return offset if abs(offset) >= _CLOCK_OFFSET_TOLERANCE_S else 0


def _shift_ko_dt(stamp: Optional[str], seconds: int) -> Optional[str]:
    """Shift a KOReader wall-clock string by N seconds; unparseable → unchanged."""
    if not stamp or not seconds:
        return stamp
    try:
        base = datetime.strptime(stamp.strip()[:19], _KO_DT_FMT)
    except ValueError:
        return stamp
    return (base + timedelta(seconds=seconds)).strftime(_KO_DT_FMT)


def _serialize_annotation(a: Annotation, offset: int = 0) -> dict:
    # Server-minted stamps travel to the device in the DEVICE's clock frame.
    shift = -offset if a.server_minted else 0
    item = {
        "id": a.id,
        "anchor": a.anchor,
        "anchor_end": a.anchor_end,
        "highlighted_text": a.highlighted_text,
        "note": a.note,
        "chapter": a.chapter,
        "color": a.color,
        "datetime": _shift_ko_dt(a.koreader_datetime, shift),
        "datetime_updated": _shift_ko_dt(a.koreader_datetime_updated, shift),
        "updated_at": a.updated_at.isoformat() + "Z",
    }
    # Older plugins copy these values straight into KOReader annotations.
    # rapidjson's null is truthy userdata, not nil: absent notes then crash the
    # bookmark list, and absent modification dates break LWW comparisons.
    return {k: v for k, v in item.items() if v is not None}


def _annotation_state(db: Session, user_id: int, book_id: int):
    """Current alive annotations + tombstones for a user+book, keyed by anchor."""
    alive = {
        a.anchor: a
        for a in db.query(Annotation)
        .filter(Annotation.user_id == user_id, Annotation.book_id == book_id)
        .all()
    }
    tombs = {
        t.anchor: t
        for t in db.query(AnnotationTombstone)
        .filter(AnnotationTombstone.user_id == user_id, AnnotationTombstone.book_id == book_id)
        .all()
    }
    return alive, tombs


def _annotation_response(db: Session, user_id: int, book_id: int, offset: int = 0, **extra) -> dict:
    alive, tombs = _annotation_state(db, user_id, book_id)
    rows = sorted(alive.values(), key=lambda a: (a.koreader_datetime or "", a.id))
    return {
        "book_id": book_id,
        "annotations": [_serialize_annotation(a, offset) for a in rows],
        "tombstones": [
            {
                "anchor": t.anchor,
                "deleted_at": _shift_ko_dt(t.client_deleted_at, -offset if t.server_minted else 0),
            }
            for t in tombs.values()
        ],
        "server_time": datetime.now().strftime(_KO_DT_FMT),
        **extra,
    }


@router.post("/tome-sync/annotations/{book_id}/sync")
def sync_annotations(
    book_id: int,
    body: SyncAnnotationsRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Merge a device's annotation changes and return the full reconciled state.

    Upserts win over an existing row / tombstone only when strictly newer (LWW).
    Deletes drop the row and write a tombstone, unless a newer live edit exists.
    The response (alive set + tombstones) is what the device applies locally.
    """
    book = _syncable_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id

    alive, tombs = _annotation_state(db, user.id, book_id)
    created = updated = deleted = skipped = 0

    # Server clock minus device clock; server-minted stamps are compared (and
    # returned) in the device's frame so a fast server clock can't make web
    # actions permanently outrank the device's next local edit.
    offset = _clock_offset_seconds(body.device_time)

    def in_device_frame(stamp: Optional[str], minted: bool) -> str:
        return _shift_ko_dt(stamp, -offset if minted else 0) or ""

    for item in body.upserts:
        if not item.anchor:
            continue
        tomb = tombs.get(item.anchor)
        # A re-add only wins over a delete if it's strictly newer than the delete.
        if tomb and item.mtime <= in_device_frame(tomb.client_deleted_at, tomb.server_minted):
            skipped += 1
            continue
        if tomb:
            db.delete(tomb); tombs.pop(item.anchor, None)
        row = alive.get(item.anchor)
        if row:
            if item.mtime >= in_device_frame(row.effective_mtime, row.server_minted):  # newer edit wins
                row.anchor_end = item.anchor_end or row.anchor_end
                row.highlighted_text = item.highlighted_text
                row.note = item.note
                row.chapter = item.chapter
                row.color = item.color
                row.koreader_datetime = item.datetime or row.koreader_datetime
                row.koreader_datetime_updated = item.mtime or row.koreader_datetime_updated
                row.server_minted = False   # stamp is now device-authored
                updated += 1
            else:
                skipped += 1
        else:
            row = Annotation(
                user_id=user.id, book_id=book_id, anchor=item.anchor,
                anchor_end=item.anchor_end,
                highlighted_text=item.highlighted_text, note=item.note,
                chapter=item.chapter, color=item.color,
                koreader_datetime=item.datetime, koreader_datetime_updated=item.mtime or None,
            )
            db.add(row); alive[item.anchor] = row
            created += 1
        # Adoption: the device located a web-created annotation in the book and
        # re-anchored it natively — retire the provisional row. Runs regardless
        # of the upsert outcome (another device may have adopted first; the
        # canonical row then already exists and only the cleanup matters).
        if item.adopted_from and item.adopted_from.startswith("web:"):
            provisional = alive.get(item.adopted_from)
            if provisional is not None:
                db.delete(provisional)
                alive.pop(item.adopted_from, None)

    for d in body.deletes:
        if not d.anchor:
            continue
        row = alive.get(d.anchor)
        # If a live edit is newer than this delete, the edit wins — keep it.
        if row and in_device_frame(row.effective_mtime, row.server_minted) > (d.datetime or ""):
            skipped += 1
            continue
        if row:
            db.delete(row); alive.pop(d.anchor, None)
            deleted += 1
        tomb = tombs.get(d.anchor)
        if tomb:
            if (d.datetime or "") > in_device_frame(tomb.client_deleted_at, tomb.server_minted):
                tomb.client_deleted_at = d.datetime
                tomb.server_minted = False   # stamp is now device-authored
        else:
            db.add(AnnotationTombstone(
                user_id=user.id, book_id=book_id, anchor=d.anchor,
                client_deleted_at=d.datetime,
            ))

    db.commit()
    return _annotation_response(
        db, user.id, book_id, offset=offset,
        applied={"created": created, "updated": updated, "deleted": deleted, "skipped": skipped},
    )


@router.get("/tome-sync/annotations/{book_id}")
def get_annotations_plugin(
    book_id: int,
    device_time: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Full annotation state (alive + tombstones) for this user+book — what the
    plugin pulls and merges on book open."""
    # Also a record without a file of this user: its highlights sync like
    # the rest of its reading.
    book_id = _syncable_book(db, user, book_id).id
    return _annotation_response(db, user.id, book_id, offset=_clock_offset_seconds(device_time))


# ── Series endpoints (API-key-authed, for the plugin) ────────────────────────

def _status_map(db: Session, user_id: int, book_ids: list[int]) -> dict[int, str]:
    """book_id -> reading status for this user, one query."""
    if not book_ids:
        return {}
    rows = (
        db.query(UserBookStatus.book_id, UserBookStatus.status)
        .filter(UserBookStatus.user_id == user_id, UserBookStatus.book_id.in_(book_ids))
        .all()
    )
    return {bid: status for bid, status in rows if status}


def _book_entry(b: Book, status_map: dict[int, str], default_type: str = "book") -> dict:
    """The book shape the plugin's volume-list menus consume. `series` and
    `status` are additive (build 33+); older plugins ignore them. A book with
    no type reports `default_type`, never null: plugins up to build 50 crash
    filing a single-book download on null (issue #259)."""
    entry = {
        "id": b.id,
        "title": b.title,
        "series_index": b.series_index,
        "author": b.author,
        "book_type": b.book_type.slug if b.book_type else default_type,
        "status": status_map.get(b.id, "unread"),
        "files": [
            {"id": f.id, "format": f.format, "file_size": f.file_size}
            for f in b.files
        ],
    }
    # Only include series when real — JSON null crashes the KOReader menus
    # (rapidjson decodes it to a truthy userdata sentinel).
    if b.series:
        entry["series"] = b.series
    return entry


@router.get("/tome-sync/series")
def list_series(
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """List all series for the series browser menu."""
    # Only count/expose books this user is allowed to see. book_visibility_filter
    # uses correlated EXISTS subqueries (no joins), so it doesn't duplicate rows
    # under the group_by, and returns True (no-op) for admins.
    #
    # One query for everything: ordered by (series, series_index, title), the
    # first row seen per series IS its first book — the old per-series
    # first_book query was an N+1 that scaled with the library.
    visibility = book_visibility_filter(db, user)
    rows = (
        db.query(Book.series, Book.id, Book.author)
        .filter(Book.status == "active", Book.series.isnot(None), visibility)
        .order_by(Book.series.asc(),
                  Book.series_index.asc().nullslast(), Book.title.asc())
        .all()
    )

    result = []
    by_name: dict[str, dict] = {}
    for series_name, book_id, author in rows:
        entry = by_name.get(series_name)
        if entry is None:
            entry = {"name": series_name, "book_count": 0, "first_book_id": book_id}
            # Only include author when it's a real string. Emitting JSON null here
            # crashes the KOReader series browser, because rapidjson decodes null to
            # a (truthy) userdata sentinel that the plugin then tries to concatenate.
            if author:
                entry["author"] = author
            by_name[series_name] = entry
            result.append(entry)
        entry["book_count"] += 1

    # Append the unserialized bucket last, mirroring backend/api/books.py, so the
    # plugin's series browser exposes a single "No Series" entry through which
    # standalone books can be browsed and downloaded.
    unserialized = (
        db.query(Book.id)
        .filter(Book.status == "active", Book.series.is_(None), visibility)
        .order_by(Book.id)
        .all()
    )
    if unserialized:
        result.append({
            "name": "__unserialized__",
            "book_count": len(unserialized),
            "first_book_id": unserialized[0][0],
        })

    return result


@router.get("/tome-sync/authors")
def list_authors(
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """List authors for the plugin's author browse axis — the natural way into
    standalone books, which the series browser lumps into one No Series bucket."""
    visibility = book_visibility_filter(db, user)
    rows = (
        db.query(Book.author, func.count(Book.id))
        .filter(Book.status == "active", Book.author.isnot(None), Book.author != "", visibility)
        .group_by(Book.author)
        .order_by(Book.author.asc())
        .all()
    )
    result = [{"name": name, "book_count": count} for name, count in rows]
    unknown = (
        db.query(func.count(Book.id))
        .filter(Book.status == "active",
                (Book.author.is_(None)) | (Book.author == ""), visibility)
        .scalar()
    )
    if unknown:
        result.append({"name": "__unknown__", "book_count": unknown})
    return result


@router.get("/tome-sync/author-books")
def get_author_books(
    author: str,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """All of one author's visible books, shaped like a series volume list so
    the plugin reuses the same drill-down menu. Query param (not a path
    segment): author names contain slashes, dots, and everything else."""
    visibility = book_visibility_filter(db, user)
    if author == "__unknown__":
        author_filter = (Book.author.is_(None)) | (Book.author == "")
    else:
        author_filter = Book.author == author
    books = (
        db.query(Book)
        .options(joinedload(Book.files), joinedload(Book.book_type))
        .filter(Book.status == "active", author_filter, visibility)
        .order_by(Book.series.asc().nullslast(),
                  Book.series_index.asc().nullslast(), Book.title.asc())
        .all()
    )
    smap = _status_map(db, user.id, [b.id for b in books])
    return {"author": author, "books": [_book_entry(b, smap) for b in books]}


# ── Shelves on the device (build 36) ─────────────────────────────────────────

# Shelf params resolve through the shared resolver (also used by public
# share links) — see backend/services/shelf_resolver.py.
from backend.services.shelf_resolver import shelf_query as _shelf_query  # noqa: E402


@router.get("/tome-sync/shelves")
def get_shelves(
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """The user's shelves with resolved book counts, for the device browser."""
    from sqlalchemy import distinct as sa_distinct

    rows = (
        db.query(SavedFilter)
        .filter(SavedFilter.owner_id == user.id)
        .order_by(SavedFilter.sort_order, SavedFilter.name)
        .all()
    )
    out = []
    for sf in rows:
        try:
            params = json.loads(sf.params or "{}")
        except ValueError:
            params = {}
        query, _unsup = _shelf_query(db, user, params)
        count = query.with_entities(func.count(sa_distinct(Book.id))).scalar() or 0
        out.append({"id": sf.id, "name": sf.name, "book_count": int(count)})
    return out


@router.get("/tome-sync/shelf-books")
def get_shelf_books(
    shelf_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """One shelf's visible books, shaped like the series drill-down list."""
    sf = db.get(SavedFilter, shelf_id)
    if not sf or sf.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Shelf not found")
    try:
        params = json.loads(sf.params or "{}")
    except ValueError:
        params = {}
    query, unsupported = _shelf_query(db, user, params)
    books = (
        query.order_by(Book.series.asc().nullslast(),
                       Book.series_index.asc().nullslast(), Book.title.asc())
        .all()
    )
    # Joins (tag/format/library) can fan rows out — dedupe preserving order.
    seen: set[int] = set()
    unique = [b for b in books if not (b.id in seen or seen.add(b.id))]
    smap = _status_map(db, user.id, [b.id for b in unique])
    return {
        "shelf": sf.name,
        "unsupported_filters": unsupported,
        "books": [_book_entry(b, smap) for b in unique],
    }


@router.get("/tome-sync/search")
def search_books(
    q: str,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Free-text search over title/author/series for the plugin (LIKE terms,
    all must match). Same book shape as the series drill-down."""
    terms = [t for t in q.strip().split() if t]
    if not terms:
        return {"query": q, "total": 0, "books": []}
    visibility = book_visibility_filter(db, user)
    query = (
        db.query(Book)
        .options(joinedload(Book.files), joinedload(Book.book_type))
        .filter(Book.status == "active", visibility)
    )
    for t in terms:
        like = f"%{t}%"
        query = query.filter(
            Book.title.ilike(like) | Book.author.ilike(like) | Book.series.ilike(like)
        )
    total = query.count()
    books = (
        query.order_by(Book.series.asc().nullslast(),
                       Book.series_index.asc().nullslast(), Book.title.asc())
        .limit(50)
        .all()
    )
    smap = _status_map(db, user.id, [b.id for b in books])
    return {"query": q, "total": total, "books": [_book_entry(b, smap) for b in books]}


class StatusUpdate(PydanticBaseModel):
    status: str


@router.put("/tome-sync/status/{book_id}")
def put_reading_status(
    book_id: int,
    body: StatusUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Set unread/reading/read from the device's volume list (write-back).

    A deliberate user action, so it writes status directly — unlike telemetry
    (position/stats), which only ever *suggests* status via the sticky rule."""
    if body.status not in ("unread", "reading", "read"):
        raise HTTPException(status_code=422, detail="status must be unread|reading|read")
    book = _syncable_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id
    row = (
        db.query(UserBookStatus)
        .filter(UserBookStatus.user_id == user.id, UserBookStatus.book_id == book_id)
        .first()
    )
    if row is None:
        row = UserBookStatus(user_id=user.id, book_id=book_id)
        db.add(row)
    # Same transition rules as the web status endpoint (users.py): stamp the
    # finish date on the way into "read" (stats and the Hardcover mirror both
    # read it), clear it on the way out, and a finished book set back to
    # "reading" starts over from page one.
    was_read = row.status == "read"
    if body.status == "read" and not was_read:
        row.finished_at = datetime.utcnow()
        hardcover_nudge()
    elif body.status != "read":
        row.finished_at = None
    if was_read and body.status != "read":
        reset_hardcover_read_state(row)
    if was_read and body.status == "reading":
        restart_reading(db, row)
    row.status = body.status
    db.commit()
    return {"ok": True, "book_id": book_id, "status": body.status}


# ── Library sweep — closed books (build 34) ──────────────────────────────────
# The plugin walks the device library for books it has NEVER synced (pre-Tome
# history, other launchers, sideloads), resolves them by partial-MD5 in
# batches, then adopts each sidecar's state. Adoption is FILL GAPS ONLY: a
# closed book's stale sidecar must never overwrite state the live sync (or the
# user, on the web) already owns.

class MatchHashesRequest(PydanticBaseModel):
    hashes: list[str] = []

    # KOReader's Lua rapidjson encodes an empty table as a JSON object.
    @field_validator("hashes", mode="before")
    @classmethod
    def _empty_obj_to_list(cls, v):
        return [] if v in (None, {}) else v


@router.post("/tome-sync/match-hashes")
def match_hashes(
    body: MatchHashesRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Batch partial-MD5 → book id resolution (max 500 per call). Only books
    this user can see are returned — an unmatched hash is indistinguishable
    from an invisible book, by design."""
    from backend.services.ko_hash import lookup_visible_book_ids

    hashes = [h for h in body.hashes if isinstance(h, str) and h][:500]
    return {"matches": lookup_visible_book_ids(db, user, hashes)}


class MetadataSyncItem(PydanticBaseModel):
    book_id: int
    ko_md5: str
    fingerprint: Optional[str] = None


class MetadataSyncRequest(PydanticBaseModel):
    items: list[MetadataSyncItem] = []

    # KOReader's Lua rapidjson encodes an empty table as a JSON object.
    @field_validator("items", mode="before")
    @classmethod
    def _coerce_empty_object(cls, v):
        return [] if isinstance(v, dict) and not v else v


METADATA_SYNC_MAX_ITEMS = 100


@router.post("/tome-sync/metadata")
def device_metadata_sync(
    body: MetadataSyncRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Metadata for books the plugin holds on the device (Tome -> KOReader).

    Each item names a book id the plugin believes a device file is, plus the
    file's KOReader partial-MD5. The pair is **only answered when Tome has
    that exact hash on record for that exact book** (recorded when the file
    was scanned or served) - a filename-heuristic resolve, a different
    edition, or a file that never passed through Tome is rejected, so the
    plugin can never write one book's metadata onto another. Books the user
    cannot see are rejected the same way (indistinguishable by design).

    ``fingerprint`` is what the plugin stored from the last answer; a match
    means "nothing changed" and the book is listed under ``unchanged``
    instead of being re-sent. See services/device_metadata.py.
    """
    from backend.models.ko_stats import KoHash
    from backend.services.device_metadata import device_metadata, metadata_fingerprint

    items = body.items[:METADATA_SYNC_MAX_ITEMS]
    ids = {i.book_id for i in items}
    if not ids:
        return {"books": [], "unchanged": [], "rejected": []}

    books = {
        b.id: b
        for b in db.query(Book)
        .options(joinedload(Book.tags))
        .filter(Book.id.in_(ids), Book.status == "active", book_visibility_filter(db, user))
        .all()
    }
    known = {
        (bid, md5)
        for bid, md5 in db.query(KoHash.book_id, KoHash.ko_partial_md5)
        .filter(KoHash.book_id.in_(ids))
        .all()
    }

    # Results are keyed by the (book_id, ko_md5) pair, not the bare id: two
    # device files can legitimately map to one book (a raw and a baked copy),
    # and the plugin must be able to tell which of them was answered.
    out: list[dict] = []
    unchanged: list[dict] = []
    rejected: list[dict] = []
    for item in items:
        pair = {"book_id": item.book_id, "ko_md5": item.ko_md5}
        book = books.get(item.book_id)
        if book is None or (item.book_id, item.ko_md5) not in known:
            rejected.append(pair)
            continue
        if item.fingerprint and item.fingerprint == metadata_fingerprint(book):
            unchanged.append(pair)
            continue
        out.append({**pair, **device_metadata(book)})
    return {"books": out, "unchanged": unchanged, "rejected": rejected}


class StatusSyncItem(PydanticBaseModel):
    book_id: int
    ko_md5: str


class StatusSyncRequest(PydanticBaseModel):
    items: list[StatusSyncItem] = []

    # KOReader's Lua rapidjson encodes an empty table as a JSON object.
    @field_validator("items", mode="before")
    @classmethod
    def _coerce_empty_object(cls, v):
        return [] if isinstance(v, dict) and not v else v


@router.post("/tome-sync/statuses")
def device_status_sync(
    body: StatusSyncRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """The user's reading status for books the plugin holds on the device
    (Tome -> KOReader, issue #296).

    Same gate as the metadata sync above: a (book id, partial-MD5) pair is
    only answered when Tome has that exact hash on record for that exact book
    and the user can see the book, so the plugin never marks the wrong file
    finished. Everything else is listed under ``rejected``.

    ``status`` is one of ``unread`` / ``reading`` / ``read``. A book with no
    status row, or one queued as ``want_to_read``, is ``unread``: the device
    has no equivalent of a queue.
    """
    from backend.models.ko_stats import KoHash

    items = body.items[:METADATA_SYNC_MAX_ITEMS]
    ids = {i.book_id for i in items}
    if not ids:
        return {"statuses": [], "rejected": []}

    visible = {
        r[0]
        for r in db.query(Book.id)
        .filter(Book.id.in_(ids), Book.status == "active", book_visibility_filter(db, user))
        .all()
    }
    known = {
        (bid, md5)
        for bid, md5 in db.query(KoHash.book_id, KoHash.ko_partial_md5)
        .filter(KoHash.book_id.in_(ids))
        .all()
    }
    smap = _status_map(db, user.id, list(visible))

    out: list[dict] = []
    rejected: list[dict] = []
    for item in items:
        pair = {"book_id": item.book_id, "ko_md5": item.ko_md5}
        if item.book_id not in visible or (item.book_id, item.ko_md5) not in known:
            rejected.append(pair)
            continue
        status = smap.get(item.book_id)
        out.append({**pair, "status": status if status in ("reading", "read") else "unread"})
    return {"statuses": out, "rejected": rejected}


class SweepBody(PydanticBaseModel):
    status: Optional[str] = None       # reading | read (sidecar summary.status)
    rating: Optional[float] = None     # 0.5–5.0 half-star steps
    review: Optional[str] = None
    percentage: Optional[float] = None  # 0..1 (sidecar percent_finished)
    progress: Optional[str] = None      # last xpointer
    device: Optional[str] = None


@router.post("/tome-sync/sweep/{book_id}")
def sweep_book(
    book_id: int,
    body: SweepBody,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Adopt a closed book's sidecar state, filling only what the server does
    not already have:

    - status: applied only over unread/absent — never downgrades curation
    - rating/review: applied only when no rating exists
    - position/progress: created only when NO position row exists — an actively
      synced book keeps its live position untouched

    Returns which fields were actually taken so the plugin can report honestly.
    """
    book = _visible_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id

    applied: dict = {}
    row = (
        db.query(UserBookStatus)
        .filter(UserBookStatus.user_id == user.id, UserBookStatus.book_id == book_id)
        .first()
    )

    def ensure_row() -> UserBookStatus:
        nonlocal row
        if row is None:
            row = UserBookStatus(user_id=user.id, book_id=book_id, status="unread")
            db.add(row)
        return row

    if body.status in ("reading", "read"):
        r = ensure_row()
        if r.status in (None, "", "unread"):
            r.status = body.status
            applied["status"] = body.status

    if body.rating is not None:
        validate_rating(body.rating)
        r = ensure_row()
        if r.rating is None:
            r.rating = body.rating
            r.rated_at = datetime.utcnow()
            applied["rating"] = body.rating
            if body.review and not r.review:
                r.review = body.review
                applied["review"] = True

    if body.percentage is not None:
        pct = min(max(float(body.percentage), 0.0), 1.0)
        r = ensure_row()
        if r.progress_pct is None:
            r.progress_pct = pct
            applied["progress_pct"] = pct
        existing_pos = (
            db.query(TomeSyncPosition)
            .filter(TomeSyncPosition.user_id == user.id, TomeSyncPosition.book_id == book_id)
            .first()
        )
        if existing_pos is None:
            db.add(TomeSyncPosition(
                user_id=user.id, book_id=book_id,
                progress=body.progress, percentage=pct,
                device=body.device or "sweep",
            ))
            applied["position"] = True

    db.commit()
    if "rating" in applied:
        hardcover_nudge()
    return {"ok": True, "book_id": book_id, "applied": applied}


@router.get("/tome-sync/series/{book_id}")
def get_series_books(
    book_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Given a book_id, return all books in the same series with file info."""
    book = _visible_book(db, user, book_id)
    book_id = book.id  # the device may still use a replaced id

    if book.series:
        series_filter = Book.series == book.series
        series_name = book.series
    else:
        # A book with no series resolves to the whole "No Series" bucket, so the
        # plugin can list and download standalone titles individually.
        series_filter = Book.series.is_(None)
        series_name = "__unserialized__"

    books = (
        db.query(Book)
        .options(joinedload(Book.files), joinedload(Book.book_type))
        .filter(Book.status == "active", series_filter, book_visibility_filter(db, user))
        .order_by(Book.series_index.asc().nullslast(), Book.title.asc())
        .all()
    )

    # Series-level type, kept for backwards compatibility with older plugin
    # builds. It's representative for a real series (all volumes share a type)
    # but NOT for the "__unserialized__" bucket, which aggregates standalone
    # books of mixed types — so each book also carries its own `book_type`
    # below, which newer plugins prefer when filing downloads.
    book_type_slug = books[0].book_type.slug if books and books[0].book_type else "book"
    # An untyped volume of a real series files with its siblings; an untyped
    # standalone in the bucket files under "book", not the first book's type.
    untyped = book_type_slug if book.series else "book"

    smap = _status_map(db, user.id, [b.id for b in books])
    return {
        "series_name": series_name,
        "book_type": book_type_slug,
        "books": [_book_entry(b, smap, untyped) for b in books],
    }


# ── Send-to-KOReader inbox (beta) ─────────────────────────────────────────────

@router.get("/tome-sync/inbox")
def get_inbox(
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Pending 'Send to KOReader' items for this user. The plugin shows the
    count as a badge, downloads each book (filing it by series/author like the
    series browser), then POSTs `.../delivered`. Returns 404 when the feature is
    off, so the plugin hides the inbox entirely."""
    if not settings.send_to_koreader:
        raise HTTPException(status_code=404, detail="Send to KOReader is not enabled")

    items = (
        db.query(SendQueueItem)
        .options(
            joinedload(SendQueueItem.book).joinedload(Book.files),
            joinedload(SendQueueItem.book).joinedload(Book.book_type),
        )
        .filter(SendQueueItem.user_id == user.id, SendQueueItem.delivered_at.is_(None))
        .order_by(SendQueueItem.created_at.asc())
        .all()
    )

    out = []
    for it in items:
        book = it.book
        if not book or book.status != "active":
            continue
        out.append({
            "id": it.id,
            "book_id": book.id,
            "title": book.title,
            "series": book.series,
            "series_index": book.series_index,
            "author": book.author,
            "book_type": book.book_type.slug if book.book_type else "book",
            "pinned_file_id": it.file_id,
            "files": [
                {"id": f.id, "format": f.format, "file_size": f.file_size}
                for f in book.files
            ],
        })
    return {"count": len(out), "items": out}


@router.post("/tome-sync/inbox/{item_id}/delivered")
def mark_inbox_delivered(
    item_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Mark a queued item delivered once the plugin has pulled it. Idempotent."""
    item = (
        db.query(SendQueueItem)
        .filter(SendQueueItem.id == item_id, SendQueueItem.user_id == user.id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Inbox item not found")
    if item.delivered_at is None:
        item.delivered_at = datetime.utcnow()
        db.commit()
    return {"ok": True}


@router.get("/tome-sync/download/{book_id}/{file_id}")
def download_book_via_api_key(
    book_id: int,
    file_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Stream a book file using API key auth (for the plugin)."""
    book_file = (
        db.query(BookFile)
        .filter(BookFile.id == file_id, BookFile.book_id == book_id)
        .first()
    )
    if not book_file:
        raise HTTPException(status_code=404, detail="File not found")

    if not user_can_see_book(db, user, book_file.book):
        raise HTTPException(status_code=404, detail="File not found")

    from backend.services.download_quota import enforce_download_limit, record_download
    enforce_download_limit(db, user)

    file_path = Path(book_file.file_path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File no longer on disk")

    from backend.services.metadata_embed import get_baked_path
    from backend.services.ko_hash import record_served_artifact
    serve_path = get_baked_path(book_file.book, book_file)
    record_served_artifact(db, book_file.book_id, book_file, serve_path)
    record_download(db, user, book_file.book_id)

    filename = f"{book_file.book.title}.{book_file.format}"
    return FileResponse(
        str(serve_path),
        media_type="application/octet-stream",
        filename=filename,
    )


# ── Upload from the reader ────────────────────────────────────────────────────
# "Upload this book to Tome" (plugin build 60): the file of a book Tome holds
# without one. The rules live in backend/services/reader_upload.py.

@router.get("/tome-sync/upload/{book_id}")
def check_upload(
    book_id: int,
    filename: str = "",
    size: int = 0,
    ko_md5: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """Asked before a byte is sent: would Tome take this file for this book?

    A 200 with ``can_upload``, or with ``reason`` and ``message``.
    ``in_library`` says that a library book already has the very file;
    ``book_id`` is that book. ``shared`` says that everyone on this server
    will see the book once it is uploaded. A book this user has no entry for is the usual
    404 "Book not found"; the plugin tells it by that text from the 404 of a
    server without this route."""
    from backend.services import reader_upload
    book = _syncable_book(db, user, book_id)
    return reader_upload.check(db, user, book, filename=filename, size=size, ko_md5=ko_md5)


@router.post("/tome-sync/upload/{book_id}")
async def upload_from_reader(
    book_id: int,
    request: Request,
    filename: str = "",
    ko_md5: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
):
    """The file itself, as the raw request body: the plugin streams it from
    disk with a Content-Length, Tome streams it to disk. Of ``filename`` only
    the extension is used to store the file. ``ko_md5`` (optional) is the
    file's content id, so that a book which has another file by now is refused
    before the bytes. Answers with the book's id, which differs from the one
    in the path when a library book took the entry over."""
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import ClientDisconnect
    from backend.models.book import BOOK_NO_FILE
    from backend.services import reader_upload

    def gate() -> None:
        # Whatever can be refused without the bytes is refused before them.
        reader_upload.require_member(user)
        book = _syncable_book(db, user, book_id)
        if book.status == BOOK_NO_FILE:
            reader_upload.file_format(filename)
        elif ko_md5:
            reader_upload.require_same_file(db, book, ko_md5)
        reader_upload.require_room(int(request.headers.get("content-length") or 0))
        db.commit()  # nothing stays open while a slow reader sends

    def finish(received: "reader_upload.Received") -> dict:
        try:
            return {"ok": True, **reader_upload.finish(
                db, user, lambda: _syncable_book(db, user, book_id), received, filename=filename)}
        finally:
            received.discard()

    try:
        await run_in_threadpool(gate)
        received = await reader_upload.receive(request.stream())
        return await run_in_threadpool(finish, received)
    except reader_upload.UploadRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    except ClientDisconnect:
        raise HTTPException(status_code=400, detail="The connection broke off during the upload.")


# ── API key management (JWT-authed, for the web UI) ───────────────────────────

@router.get("/plugin/api-keys")
def list_api_keys(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    keys = db.query(ApiKey).filter(ApiKey.user_id == current_user.id).all()
    return [
        {
            "id": k.id,
            "label": k.label,
            "key_preview": (k.key_prefix or "tk_") + "…",
            "created_at": k.created_at.isoformat(),
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
        }
        for k in keys
    ]


class CreateKeyRequest(PydanticBaseModel):
    label: str = "KOReader Plugin"


@router.post("/plugin/api-keys", status_code=201)
def create_api_key(
    body: CreateKeyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_no_api_token),
):
    key_value = ApiKey.generate()
    api_key = ApiKey(
        user_id=current_user.id,
        key_hash=ApiKey.hash_key(key_value),
        key_prefix=key_value[:11],
        label=body.label,
    )
    db.add(api_key)
    db.commit()
    db.refresh(api_key)
    audit(db, "plugin_key.created", user_id=current_user.id, username=current_user.username,
          resource_type="plugin_key", resource_id=api_key.id, resource_title=api_key.label,
          details={"prefix": api_key.key_prefix})
    # Return the full key only once — it cannot be retrieved again
    return {
        "id": api_key.id,
        "label": api_key.label,
        "key": key_value,
        "created_at": api_key.created_at.isoformat(),
    }


@router.delete("/plugin/api-keys/{key_id}", status_code=204)
def revoke_api_key(
    key_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    api_key = db.query(ApiKey).filter(
        ApiKey.id == key_id, ApiKey.user_id == current_user.id
    ).first()
    if not api_key:
        raise HTTPException(status_code=404, detail="API key not found")
    label = api_key.label
    db.delete(api_key)
    db.commit()
    audit(db, "plugin_key.revoked", user_id=current_user.id, username=current_user.username,
          resource_type="plugin_key", resource_id=key_id, resource_title=label)


# ── Plugin version ────────────────────────────────────────────────────────────

@router.get("/plugin/version")
def plugin_version() -> dict:
    # `version` stays a build-int-as-string for back-compat (existing plugins +
    # web UI read it). `build` (int) is what the self-updater compares; `semver`
    # is display-only.
    return {
        "version": TOMESYNC_PLUGIN_VERSION,
        "build": TOMESYNC_PLUGIN_BUILD,
        "semver": TOMESYNC_PLUGIN_SEMVER,
    }


# ── Plugin download ───────────────────────────────────────────────────────────

def _baked_server_url(request: Request, explicit: str | None) -> str:
    """Resolve the origin baked into the plugin's SERVER_URL.

    Priority:
      1. an explicit ``?server_url=`` (the web UI passes this to dodge the Vite
         dev proxy);
      2. ``TOME_PUBLIC_URL`` config — the authoritative public origin;
      3. the request origin, but with the scheme taken from ``X-Forwarded-Proto``
         when a proxy sent it.

    (3) is the fix for HTTPS-behind-a-proxy deployments: a TLS-terminating proxy
    makes the app server see ``http``, so ``request.base_url`` would bake an
    ``http://`` URL; if the proxy then redirects HTTP→HTTPS, KOReader can't
    follow the 307 on POST/PUT and every session/position sync fails. Honouring
    the forwarded scheme bakes ``https`` instead. When the header is absent
    (plain HTTP / LAN / localhost) the scheme is left untouched, so those
    deployments bake exactly what they did before.

    Shared with the OIDC redirect URI via ``backend.core.urls.public_base_url``.
    """
    return public_base_url(request, explicit)


# Label of a key minted by a plugin download ("Plugin download 2026-11-13").
# Before the date was added, download keys were labelled "KOReader Plugin".
PLUGIN_DOWNLOAD_LABEL = "Plugin download"
_LEGACY_DOWNLOAD_LABEL = "KOReader Plugin"
# A download key no device has used after this long counts as abandoned.
UNUSED_DOWNLOAD_KEY_TTL = timedelta(days=7)


def _prune_unused_download_keys(db: Session, user_id: int, now: datetime) -> int:
    """Delete this user's plugin-download keys that were never used and are
    older than ``UNUSED_DOWNLOAD_KEY_TTL``. A key that has been used is never
    touched, and neither are keys made another way (paired devices, "New key").
    Returns how many were deleted; the caller commits."""
    cutoff = now - UNUSED_DOWNLOAD_KEY_TTL
    stale = (
        db.query(ApiKey)
        .filter(
            ApiKey.user_id == user_id,
            ApiKey.last_used_at.is_(None),
            ApiKey.created_at < cutoff,
            or_(
                ApiKey.label == _LEGACY_DOWNLOAD_LABEL,
                ApiKey.label.like(f"{PLUGIN_DOWNLOAD_LABEL} %"),
            ),
        )
        .all()
    )
    for k in stale:
        db.delete(k)
    return len(stale)


@router.get("/plugin/koreader")
def download_plugin(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_no_api_token),
    server_url: str | None = None,
):
    """Generate and download a pre-configured tomesync.koplugin ZIP."""
    # Always mint a fresh key for this download. Plaintext is never stored
    # (only its sha256 hash), so we can't recover a previously-issued plaintext.
    # Existing installs keep working - they have their own plaintext that still
    # hashes to a row in api_keys. Earlier download keys that no device ever
    # used are pruned here, so repeated downloads do not pile up keys.
    now = datetime.utcnow()
    _prune_unused_download_keys(db, current_user.id, now)
    api_key_value = ApiKey.generate()
    db.add(ApiKey(
        user_id=current_user.id,
        key_hash=ApiKey.hash_key(api_key_value),
        key_prefix=api_key_value[:11],
        label=f"{PLUGIN_DOWNLOAD_LABEL} {now.date().isoformat()}",
    ))
    db.commit()

    server_url = _baked_server_url(request, server_url)

    # Build the ZIP in memory — shim + impl split for self-update:
    #   main.lua       frozen stable shim (no config; runs the rollback machine)
    #   main_impl.lua  the real plugin + baked config; the only file updates replace
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("tomesync.koplugin/_meta.lua", _meta_lua())
        zf.writestr("tomesync.koplugin/main.lua", _main_shim_lua())
        zf.writestr("tomesync.koplugin/main_impl.lua",
                    _main_impl_lua(server_url, api_key_value, current_user.username))
    buf.seek(0)

    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=tomesync.koplugin.zip"},
    )


# ── Plugin self-update (impl only) ────────────────────────────────────────────

def _plugin_sent_url(value: str | None) -> str | None:
    """The server address an updating plugin reports as its own, or None.

    Accepted only as a plain http(s) origin with an optional path: no
    credentials, query, fragment, whitespace, quotes or backslashes. Anything
    else is ignored, so a bad value can never end up as the device's server.
    """
    if not value or len(value) > 2048:
        return None
    if any(ord(c) <= 0x20 or ord(c) == 0x7F or c in '"\'\\<>' for c in value):
        return None
    try:
        parts = urlsplit(value)
        parts.port  # raises on a malformed port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username or parts.password or parts.query or parts.fragment:
        return None
    return value.rstrip("/")


def _update_server_url(request: Request, sent: str | None) -> str:
    """Origin baked into a self-updated impl.

    ``TOME_PUBLIC_URL`` still wins when set. Otherwise the address the plugin
    reports as its main server is kept, so an update fetched over a fallback
    (LAN) address does not make that address the device's new default. Old
    plugins send nothing and keep the request-origin behaviour.
    """
    if settings.public_url:
        return settings.public_url.rstrip("/")
    return _plugin_sent_url(sent) or public_base_url(request, None)


@router.get("/plugin/main-impl.lua")
def download_main_impl(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(_get_api_key_user),
    server_url: str | None = None,
):
    """Serve the current main_impl.lua for self-update, with the caller's config
    baked in. Authenticated by the plugin's own API key, so config (server URL,
    key, username) survives every update. The shim (main.lua) is frozen and never
    served here."""
    # Reuse the API key the plugin authenticated with, so the refreshed impl keeps
    # the same baked credentials. Recover the plaintext from the request header.
    auth = request.headers.get("authorization", "")
    api_key_value = auth.removeprefix("Bearer ").strip()

    server_url = _update_server_url(request, server_url)

    return StreamingResponse(
        io.BytesIO(_main_impl_lua(server_url, api_key_value, current_user.username).encode()),
        media_type="text/plain; charset=utf-8",
    )


# ── Lua plugin source ─────────────────────────────────────────────────────────

def _meta_lua() -> str:
    return '''\
local _ = require("gettext")

return {
    name = "tomesync",
    fullname = _("TomeSync"),
    description = _([[Sync reading progress with your Tome library server.
Tracks reading sessions and syncs position across devices.]]),
}
'''


def _main_shim_lua() -> str:
    # Frozen stable shim. Deployed once, never replaced by self-update. No config,
    # no network. Its only jobs: find its own dir, run the anti-brick rollback
    # state machine, dofile main_impl.lua, and return the plugin class (or a valid
    # inert stub if even the backup can't load). Keep this minimal so it never
    # needs to change — if it ever must, that's a manual redeploy.
    return r'''--[[
TomeSync KOReader Plugin — stable shim (frozen; do not edit on-device).
Loads main_impl.lua with same-boot + next-boot rollback so a bad self-update
can never leave TomeSync unloadable.
]]

local logger = require("logger")
logger.info("TomeSync: shim loading...")

local function selfDir()
    local source = debug.getinfo(1, "S").source
    return source:match("^@(.*)/[^/]+$") or "."
end

local DIR      = selfDir()
local IMPL     = DIR .. "/main_impl.lua"
local IMPL_BAK = DIR .. "/main_impl.lua.bak"

local function readFile(path)
    local f = io.open(path, "rb"); if not f then return nil end
    local d = f:read("*a"); f:close(); return d
end

local function writeFile(path, data)
    local f = io.open(path, "wb"); if not f then return false end
    f:write(data); f:close(); return true
end

local function restoreBackup()
    local bak = readFile(IMPL_BAK)
    if not bak then return false end
    return writeFile(IMPL, bak)
end

local function getState()
    local ok, s = pcall(function() return G_reader_settings:readSetting("tomesync_update") end)
    return ok and s or nil
end

local function setState(s)
    pcall(function()
        G_reader_settings:saveSetting("tomesync_update", s)
        G_reader_settings:flush()
    end)
end

local function notify(text)
    pcall(function()
        local InfoMessage = require("ui/widget/infomessage")
        local UIManager   = require("ui/uimanager")
        UIManager:show(InfoMessage:new{ text = text, timeout = 5 })
    end)
end

local function stubPlugin()
    local WidgetContainer = require("ui/widget/container/widgetcontainer")
    local Stub = WidgetContainer:extend{ name = "tomesync", is_doc_only = false }
    function Stub:init() pcall(function() self.ui.menu:registerToMainMenu(self) end) end
    function Stub:addToMainMenu(menu_items)
        menu_items.tomesync = {
            text = "TomeSync (failed to load)",
            callback = function() notify("TomeSync failed to load and could not roll back.\nPlease reinstall the plugin.") end,
        }
    end
    return Stub
end

-- ── Next-boot rollback: an unconfirmed build that never confirmed crashed at init ──
local state = getState()
if state and not state.confirmed then
    state.boots = (state.boots or 0) + 1
    if state.boots >= 2 then
        if restoreBackup() then
            logger.warn("TomeSync: build", state.build, "never confirmed — rolling back")
            setState({ build = state.prev_build, confirmed = true })
            notify("TomeSync update failed — rolled back to previous version.")
        else
            setState(state)  -- no backup to restore; keep the bumped count
        end
    else
        setState(state)
    end
end

-- ── Load impl; same-boot rollback on a load/syntax failure ────────────────────
local ok, plugin = pcall(dofile, IMPL)
if not ok then
    logger.warn("TomeSync: impl failed to load:", tostring(plugin))
    local cur = getState()
    if restoreBackup() then
        setState({ build = (cur and cur.prev_build) or 0, confirmed = true })
        notify("TomeSync update failed — rolled back to previous version.")
        ok, plugin = pcall(dofile, IMPL)
    end
end

if not ok or type(plugin) ~= "table" then
    logger.warn("TomeSync: returning inert stub plugin")
    local sok, stub = pcall(stubPlugin)
    return sok and stub or nil
end

logger.info("TomeSync: shim loaded impl successfully")
return plugin
'''


def _lua_string(value: str) -> str:
    """Render ``value`` as a quoted Lua string literal that always compiles.

    Baked config (server URL, API key, username) goes into the impl source, so
    a quote, backslash or newline in any of them would otherwise produce a
    plugin that does not load. Backslash and double quote are escaped, every
    other byte below 0x20 (and DEL) becomes a decimal ``\\ddd`` escape, which
    Lua 5.1 and LuaJIT both read. Other characters pass through unchanged.
    """
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append("\\%03d" % ord(ch))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


# Plain Lua (no doubled braces), so the same text can go into any plugin.
_BEDTIME_CARD_LUA = r'''-- BEDTIME_CARD_BEGIN
-- ── One more chapter: bedtime and the card at a chapter end ─────────────────
-- Past the bedtime (up to 04:00), or with "Stop after this chapter" armed,
-- turning past the last page of a chapter shows a card: "Good night" or "One
-- more chapter". With no bedtime set and nothing armed no card is ever shown
-- and a page turn does nothing but remember the page number.
--
-- Self-contained: plain Lua, one local table. Its ties to the plugin around it
-- are the four functions in BedtimeCard.host, set right after this block:
--   host.request(method, path, body)  one call to Tome; path without "/api";
--                                     returns the parsed answer (nil when there
--                                     was none) and the HTTP status. Must return
--                                     at once when offline and never turn WiFi on
--   host.bookId(plugin)               Tome's id of the open book, or nil
--   host.tracking(plugin)             false while the user paused tracking
--   host.deviceName()                 the name this device reports to Tome
-- plus the KOReader globals and modules it requires itself, G_reader_settings
-- (keys tomesync_bedtime*, tomesync_chapter_stops) and plugin.ui.
--
-- The plugin calls:
--   onTurn(plugin, pageno)    on PageUpdate and PosUpdate
--   onLeave(plugin, closing)  on Suspend (closing nil) and CloseDocument (true)
--   sync(plugin, force)       where it already talks to Tome: sends what is
--                             owed and fetches the bedtime (at most every ten
--                             minutes unless forced)
--   flush(plugin)             the same, but only sends; no request when
--                             nothing is owed
--   menuItem(plugin)          the "Bedtime" entry
--   registerAction()          the gesture; its event is TomeStopAfterChapter
--   toggleStop(plugin)        what that event calls
local BedtimeCard = {
    host = nil,
    SITTING_GAP  = 1800,      -- a longer pause starts a new sitting
    QUEUE_CAP    = 200,       -- answers kept while offline; also one request
    PULL_EVERY   = 600,       -- seconds between two looks at Tome's bedtime
    PACE_PAGES   = 10,        -- pages turned before the next chapter gets an estimate
    PACE_CAP     = 300,       -- the most one page counts for in that estimate
    RETRY_ROUTES = 24 * 3600, -- a Tome without these routes is left alone
}
do  -- keeps the names below out of the plugin's own (Lua allows 200 per file)
-- Shared by every plugin instance of this KOReader run (KOReader makes a new
-- one per opened book): the sitting, the chapter ends already asked about
-- tonight, the armed stop, the card on screen.
local run = { asked = {}, pulled_at = 0 }

local KEY = "tomesync_bedtime"           -- minutes after midnight; absent = off
local OWED = "tomesync_bedtime_owed"     -- changed here, Tome not told yet
local SLEEP = "tomesync_bedtime_sleep"   -- sleep after Good night, on unless false
local MORE = "tomesync_bedtime_more"     -- { night, count } of "One more chapter"
local NO_ROUTES = "tomesync_bedtime_no_routes"  -- when an older Tome was last asked
local QUEUE = "tomesync_chapter_stops"   -- answers Tome does not have yet

-- Minutes on the night's own clock, which runs from 04:00 to 04:00: half past
-- midnight is later than 23:30, not earlier.
function BedtimeCard.nightMinutes(minutes)
    if minutes < 240 then return minutes + 1440 end
    return minutes
end

function BedtimeCard.isLate(now)
    local bedtime = G_reader_settings:readSetting(KEY)
    if type(bedtime) ~= "number" then return false end
    local t = os.date("*t", now)
    return BedtimeCard.nightMinutes(t.hour * 60 + t.min) >= BedtimeCard.nightMinutes(bedtime)
end

-- The reading day an instant belongs to: the evening before until 04:00.
function BedtimeCard.night(now)
    return os.date("%Y-%m-%d", now - 4 * 3600)
end

function BedtimeCard.moreTonight(now)
    local more = G_reader_settings:readSetting(MORE)
    if type(more) == "table" and more.night == BedtimeCard.night(now) then
        return more.count or 0
    end
    return 0
end

function BedtimeCard.clock(now)
    return require("datetime").secondsToHour(now, G_reader_settings:isTrue("twelve_hour_clock"))
end

-- ── Bedtime card: when to ask ───────────────────────────────────────────────

function BedtimeCard.isArmed(plugin)
    local doc = plugin.ui and plugin.ui.document
    return doc ~= nil and run.armed == doc.file
end

-- True when nothing lies over the book: no menu, no dialog, no card.
function BedtimeCard.isBookOnTop(ui)
    local UIManager = require("ui/uimanager")
    for n = 1, 20 do
        local widget = UIManager:getNthTopWidget(n)
        if not widget then return false end
        if not widget.toast and not widget.invisible then return widget == ui end
    end
    return false
end

-- Was going from page `from` to page `to` one turn forward?
function BedtimeCard.isOneTurn(ui, from, to)
    if to <= from then return false end
    local doc, step = ui.document, 1
    if ui.view and ui.view.view_mode == "scroll" then
        -- A screenful can hold the end of one page and all of a short one.
        step = 3
    elseif doc.getVisiblePageNumberCount then
        -- Two pages side by side turn together.
        step = math.max(doc:getVisiblePageNumberCount() or 1, 1)
    end
    if to - from <= step then return true end
    -- Pages KOReader skips ("hide non-linear fragments") lie in between.
    if doc.hasHiddenFlows and doc:hasHiddenFlows() then
        local page = from
        for _ = 1, step do page = doc:getNextPage(page) end
        return page == to
    end
    return false
end

-- The chapter that ended when the reader left page `from` for page `to`:
-- { index, title, start } with `start` the page the next chapter begins on.
function BedtimeCard.endedChapter(ui, from, to)
    local toc = ui.toc
    local start
    for page = to - 1, from, -1 do
        if toc:isChapterEnd(page) then
            start = page + 1
            break
        end
    end
    if not start then return nil end
    toc:fillToc()
    local ended
    for index, entry in ipairs(toc.toc or {}) do
        if entry.page and entry.page < start then
            ended = { index = index, title = entry.title, start = start }
        end
    end
    return ended  -- nil: only a cover or title page came before
end

-- Never lets an error of its own reach the page turn.
function BedtimeCard.onTurn(plugin, pageno)
    local ok, err = pcall(BedtimeCard.checkTurn, plugin, pageno)
    if not ok then require("logger").warn("TomeSync: chapter end check failed:", err) end
end

function BedtimeCard.checkTurn(plugin, pageno)
    local ui = plugin.ui
    local doc = ui and ui.document
    if not doc or type(pageno) ~= "number" then return end
    local now = os.time()

    if run.file ~= doc.file or not run.last_turn or now - run.last_turn > BedtimeCard.SITTING_GAP then
        run.file = doc.file
        run.sitting_start = now
        run.armed = nil
        run.read_seconds, run.pages_turned = 0, 0
        run.last_turn = now
    end
    local gap = now - run.last_turn
    run.last_turn = now

    -- What the page number was before, and whether it still counts the same
    -- pages: another font size renumbers them, a jump (table of contents,
    -- search, link, go to) leaves a mark in KOReader's location history.
    local pages = doc:getPageCount()
    local jumps = ui.link and ui.link.location_stack and #ui.link.location_stack or 0
    local before = plugin._bedtime_page
    plugin._bedtime_page = { file = doc.file, page = pageno, pages = pages, jumps = jumps }
    if not before or before.file ~= doc.file or before.page == pageno
            or before.pages ~= pages or before.jumps ~= jumps then
        return
    end
    if pageno > before.page and pageno - before.page <= 3 then
        run.pages_turned = run.pages_turned + pageno - before.page
        run.read_seconds = run.read_seconds + math.max(0, math.min(gap, BedtimeCard.PACE_CAP))
    end

    -- A part title is a page of its own right after the chapter: the turn
    -- that follows an answer never asks again.
    local just_asked = run.just_asked
    run.just_asked = nil

    local armed = run.armed == doc.file
    if not armed and (just_asked or not BedtimeCard.isLate(now)) then return end
    if not ui.toc or not BedtimeCard.isOneTurn(ui, before.page, pageno) then return end
    local ended = BedtimeCard.endedChapter(ui, before.page, pageno)
    if not ended or not BedtimeCard.isBookOnTop(ui) then return end

    local night = BedtimeCard.night(now)
    if run.asked.night ~= night then run.asked = { night = night } end
    local key = doc.file .. "|" .. ended.index
    if run.asked[key] then return end
    run.asked[key] = true
    if armed then run.armed = nil end
    BedtimeCard.show(plugin, {
        armed    = armed,
        now      = now,
        chapter  = ended.title,
        fraction = pages > 0 and math.min((ended.start - 1) / pages, 1) or nil,
        sitting  = now - run.sitting_start,
        next_minutes = BedtimeCard.nextMinutes(ui, ended.start),
    })
end

-- How long the chapter that begins on page `start` takes at the pace of this
-- sitting; nil after too few pages. A part title of one page is no chapter.
function BedtimeCard.nextMinutes(ui, start)
    if run.pages_turned < BedtimeCard.PACE_PAGES then return nil end
    local pages = ui.toc.getChapterPageCount and ui.toc:getChapterPageCount(start)
    if type(pages) ~= "number" or pages < 2 then return nil end
    return math.max(1, math.floor(pages * run.read_seconds / run.pages_turned / 60 + 0.5))
end

-- ── Bedtime card: the card ──────────────────────────────────────────────────

-- What the card says, apart from how it is drawn: the time, the label beside
-- it, the chapter's title (nil when it has none) and up to three numbers, each
-- { parts, label } with the parts as { text, big }.
function BedtimeCard.words(ask)
    local function duration(minutes)
        local parts = {}
        if minutes >= 60 then
            table.insert(parts, { tostring(math.floor(minutes / 60)), true })
            table.insert(parts, { " h", false })
            minutes = minutes % 60
            if minutes == 0 then return parts end
            table.insert(parts, { " " .. minutes, true })
            table.insert(parts, { " m", false })
            return parts
        end
        return { { tostring(minutes), true }, { " min", false } }
    end
    local cells = {}
    if ask.sitting >= 60 then
        table.insert(cells, { duration(math.floor(ask.sitting / 60)), "this sitting" })
    end
    local more = BedtimeCard.moreTonight(ask.now)
    if more > 0 then table.insert(cells, { { { tostring(more), true } }, "more tonight" }) end
    if ask.next_minutes then table.insert(cells, { duration(ask.next_minutes), "next chapter" }) end
    local title
    if type(ask.chapter) == "string" and ask.chapter:find("%S") then
        title = ask.chapter:gsub("%s+", " "):gsub("^ ", ""):gsub(" $", "")
    end
    return {
        time  = BedtimeCard.clock(ask.now),
        label = ask.armed and "STOP AFTER THIS CHAPTER" or "BEDTIME " .. BedtimeCard.clockLabel(),
        title = title,
        cells = cells,
        yes   = ask.armed and "Keep reading" or "One more chapter",
    }
end

-- Sizes in pixels of a 1236 x 1648 page at 300 ppi; the type is a line of
-- { size, line height }.
local SHEET = {
    MARGIN = 60, RADIUS = 24, EDGE = 10, LINE = 2,
    GRIP_TOP = 16, GRIP_W = 80, GRIP_H = 8,
    TIME = { 64, 72 }, CAPS = { 26, 34 }, TITLE = { 44, 52 }, NUMBER = { 44, 50 }, UNIT = 28,
    LABEL = { 30, 40 }, BUTTON = 32,
    CAPS_SPACING = 0.12,
    TIME_TOP = 36, BAND_BOTTOM = 22, BODY_TOP = 32, CAPS_GAP = 6, BOX_GAP = 28,
    BOX_PAD = 14, CELL_PAD = 24, BOX_RADIUS = 12, SHADOW_X = 5, SHADOW_Y = 8,
    BUTTONS_GAP = 40, PILL_H = 88, PILL_GAP = 24, BOTTOM = 44,
}

-- The sheet rising from the bottom edge. pick(1) = Good night, pick(2) = the
-- other button. Drawn directly: KOReader has no widget for most of its parts.
function BedtimeCard.sheet(words, pick)
    local Blitbuffer     = require("ffi/blitbuffer")
    local Device         = require("device")
    local Font           = require("ui/font")
    local Geom           = require("ui/geometry")
    local GestureRange   = require("ui/gesturerange")
    local InputContainer = require("ui/widget/container/inputcontainer")
    local RenderText     = require("ui/rendertext")
    local TextBoxWidget  = require("ui/widget/textboxwidget")
    local TextWidget     = require("ui/widget/textwidget")
    local UIManager      = require("ui/uimanager")
    local Screen         = Device.screen
    local floor, max     = math.floor, math.max

    local W, H = Screen:getWidth(), Screen:getHeight()
    -- As large in the hand on every screen, but always 1000 design px wide.
    local k = math.min(Screen:getDPI() / 300, math.min(W, H) / 1000)
    local function S(v) return max(1, floor(v * k + 0.5)) end
    local per_size = Screen:scaleBySize(1000) / 1000
    local function face(bold, px) return Font:getFace(bold and "tfont" or "infofont", px * k / per_size) end

    local INK, GREY = Blitbuffer.Color8(0x11), Blitbuffer.Color8(0x44)
    local ON_BAND, HAIR = Blitbuffer.Color8(0xc8), Blitbuffer.Color8(0xcf)
    local SHADOW, EDGE, WHITE = Blitbuffer.Color8(0xb4), Blitbuffer.Color8(0x2e), Blitbuffer.Color8(0xff)

    local x0, inner = S(SHEET.MARGIN), W - 2 * S(SHEET.MARGIN)
    local title = words.title and TextBoxWidget:new{
        text = words.title,
        face = face(true, SHEET.TITLE[1]),
        width = inner,
        line_height = SHEET.TITLE[2] / SHEET.TITLE[1] - 1,
        fgcolor = INK,
        auto_para_direction = true,
        height = S(2 * SHEET.TITLE[2] + 4),
        height_adjust = true,
        height_overflow_show_ellipsis = true,
    }

    -- From the sheet's top edge down.
    local band_h = S(SHEET.TIME_TOP) + S(SHEET.TIME[2]) + S(SHEET.BAND_BOTTOM)
    local caps_y = band_h + S(SHEET.BODY_TOP)
    local y = caps_y + S(SHEET.CAPS[2])
    local title_y = y + S(SHEET.CAPS_GAP)
    if title then y = title_y + title:getSize().h end
    local box_y, box_h = y + S(SHEET.BOX_GAP), 2 * S(SHEET.BOX_PAD) + S(SHEET.NUMBER[2]) + S(SHEET.LABEL[2])
    if #words.cells > 0 then y = box_y + box_h end
    local pill_y, pill_h = y + S(SHEET.BUTTONS_GAP), S(SHEET.PILL_H)
    local height = pill_y + pill_h + S(SHEET.BOTTOM)
    local top = H - height

    local pill_w = floor((inner - S(SHEET.PILL_GAP)) / 2)
    local pills = {
        { text = "Good night", x = x0, filled = true },
        { text = words.yes, x = x0 + inner - pill_w },
    }

    -- One number alone gets a box as wide as a button, not a row of empty space.
    local box_w = #words.cells == 1 and pill_w or inner

    local card = InputContainer:new{ dimen = Geom:new{ x = 0, y = 0, w = W, h = H } }
    card.region = Geom:new{ x = 0, y = top - S(SHEET.EDGE), w = W, h = height + S(SHEET.EDGE) }
    card.pick = pick

    -- One line of text centred in a line box; returns its width.
    local function text(bb, x, line_top, line_h, str, font, color, max_width)
        local widget = TextWidget:new{ text = str, face = font, fgcolor = color, padding = 0, max_width = max_width }
        if bb then widget:paintTo(bb, x, line_top + floor((line_h - widget:getSize().h) / 2)) end
        local width = widget:getWidth()
        widget:free()
        return width
    end
    -- Small letter-spaced capitals; right-aligned when `right` is given.
    local function caps(bb, x, base, str, color, right)
        local font, spacing = face(true, SHEET.CAPS[1]), SHEET.CAPS_SPACING * SHEET.CAPS[1] * k
        local pads = {}
        for i = 1, #str do pads[i] = spacing end
        if right then
            x = right - floor(RenderText:sizeUtf8Text(0, W * 2, font, str, true, false).x + spacing * (#str - 1))
        end
        RenderText:renderUtf8Text(bb, x, base, font, str, true, false, color, nil, pads)
    end
    -- Where letters stand in a line box (Noto Sans: 1.069 em above, 0.293 below).
    local function baseline(line_top, line) return line_top + floor((line[2] / 2 + line[1] * 0.388) * k + 0.5) end

    local function paintBand(bb, sheet_y)
        -- Night mode inverts the page. A black band would light up white, so
        -- there the sheet stays plain and comes out dark from top to bottom.
        local night = Screen.night_mode
        local ink = night and INK or WHITE
        bb:paintRoundedRect(0, sheet_y - S(SHEET.EDGE), W, S(100), SHADOW, S(SHEET.RADIUS))
        bb:paintRoundedRect(0, sheet_y, W, S(100), INK, S(SHEET.RADIUS))
        if night then
            bb:paintRoundedRect(0, sheet_y + S(SHEET.LINE), W, S(100), WHITE, S(SHEET.RADIUS))
            bb:paintRect(0, sheet_y + S(60), W, height - S(60), WHITE)
            bb:paintRect(x0, sheet_y + band_h - S(SHEET.LINE), inner, S(SHEET.LINE), INK)
        else
            bb:paintRect(0, sheet_y + S(60), W, band_h - S(60), INK)
            bb:paintRect(0, sheet_y + band_h, W, height - band_h, WHITE)
        end
        bb:paintRoundedRect(floor((W - S(SHEET.GRIP_W)) / 2), sheet_y + S(SHEET.GRIP_TOP),
            S(SHEET.GRIP_W), S(SHEET.GRIP_H), ink, S(SHEET.GRIP_H / 2))
        local time_y = sheet_y + S(SHEET.TIME_TOP)
        text(bb, x0, time_y, S(SHEET.TIME[2]), words.time, face(true, SHEET.TIME[1]), ink)
        caps(bb, nil, baseline(time_y, SHEET.TIME), words.label, night and GREY or ON_BAND, x0 + inner)
    end

    local function paintBox(bb, by)
        local r = S(SHEET.BOX_RADIUS)
        bb:paintRoundedRect(x0 + S(SHEET.SHADOW_X), by + S(SHEET.SHADOW_Y), box_w, box_h, SHADOW, r)
        bb:paintRoundedRect(x0 - 1, by - 1, box_w + 2, box_h + 2, EDGE, r + 1)
        bb:paintRoundedRect(x0, by, box_w, box_h, WHITE, r)
        local cell_w, pad = box_w / #words.cells, S(SHEET.BOX_PAD)
        for i, cell in ipairs(words.cells) do
            local cx = x0 + floor((i - 1) * cell_w)
            if i > 1 then bb:paintRect(cx, by + pad, S(SHEET.LINE), box_h - 2 * pad, HAIR) end
            cx = cx + S(SHEET.CELL_PAD)
            local px, base = cx, baseline(by + pad, SHEET.NUMBER)
            for _, part in ipairs(cell[1]) do
                local widget = TextWidget:new{ text = part[1], fgcolor = INK, padding = 0,
                    face = face(true, part[2] and SHEET.NUMBER[1] or SHEET.UNIT) }
                widget:paintTo(bb, px, base - widget:getBaseline())
                px = px + widget:getWidth()
                widget:free()
            end
            text(bb, cx, by + pad + S(SHEET.NUMBER[2]), S(SHEET.LABEL[2]), cell[2], face(false, SHEET.LABEL[1]),
                GREY, floor(cell_w) - 2 * S(SHEET.CELL_PAD))
        end
    end

    local function paintPill(bb, py, pill, focused)
        local r, line = floor(pill_h / 2), S(SHEET.LINE)
        if focused then  -- moved to with the keys: a ring around it
            local out = 3 * line
            bb:paintRoundedRect(pill.x - out, py - out, pill_w + 2 * out, pill_h + 2 * out, INK, r + out)
            bb:paintRoundedRect(pill.x - 2 * line, py - 2 * line, pill_w + 4 * line, pill_h + 4 * line, WHITE, r + 2 * line)
        end
        bb:paintRoundedRect(pill.x, py, pill_w, pill_h, INK, r)
        if not pill.filled then
            bb:paintRoundedRect(pill.x + line, py + line, pill_w - 2 * line, pill_h - 2 * line, WHITE, r - line)
        end
        local font = face(true, SHEET.BUTTON)
        local room = pill_w - 2 * S(SHEET.CELL_PAD)
        local width = text(nil, 0, 0, 0, pill.text, font, INK, room)
        text(bb, pill.x + floor((pill_w - width) / 2), py, pill_h, pill.text, font, pill.filled and WHITE or INK, room)
    end

    function card:paintTo(bb, _, oy)
        local sheet_y = oy + top
        paintBand(bb, sheet_y)
        caps(bb, x0, baseline(sheet_y + caps_y, SHEET.CAPS), "CHAPTER DONE", GREY)
        if title then title:paintTo(bb, x0, sheet_y + title_y) end
        if #words.cells > 0 then paintBox(bb, sheet_y + box_y) end
        for i, pill in ipairs(pills) do paintPill(bb, sheet_y + pill_y, pill, self.focused == i) end
    end

    -- Taps beside the buttons do nothing: the finger that turned the page must
    -- not answer the question.
    if Device:isTouchDevice() then
        card.ges_events.Tap = { GestureRange:new{ ges = "tap", range = card.dimen } }
    end
    function card:onTap(_, ges)
        local reach = floor(S(SHEET.PILL_GAP) / 2)
        for i, pill in ipairs(pills) do
            if ges.pos.x >= pill.x - reach and ges.pos.x < pill.x + pill_w + reach
                    and ges.pos.y >= top + pill_y - reach and ges.pos.y < top + pill_y + pill_h + reach then
                pick(i)
                break
            end
        end
        return true
    end

    -- Readers with keys: left and right choose, the middle key presses, Back
    -- closes the card without an answer.
    if Device:hasKeys() then
        card.key_events.Close = { { Device.input.group.Back } }
        card.key_events.Choose1 = { { "Left" }, event = "Choose", args = 1 }
        card.key_events.Choose2 = { { "Right" }, event = "Choose", args = 2 }
        card.key_events.Press = { { "Press" } }
        if Device.hasDPad and Device:hasDPad() then card.focused = 1 end
    end
    function card:onChoose(i)
        self.focused = i
        UIManager:setDirty(self, function() return "ui", self.region end)
        return true
    end
    function card:onPress()
        if self.focused then pick(self.focused) end
        return true
    end
    function card:onClose()
        BedtimeCard.close()
        return true
    end
    function card:onShow()
        UIManager:setDirty(self, function() return "ui", self.region end)
    end
    function card:onCloseWidget()
        -- A full flash: the black band would leave a ghost on the page.
        UIManager:setDirty(nil, function() return "flashui", self.region end)
        if title then title:free() end
    end
    return card
end

function BedtimeCard.show(plugin, ask)
    local card = BedtimeCard.sheet(BedtimeCard.words(ask), function(i)
        BedtimeCard.close()
        run.just_asked = true
        if i == 1 then
            BedtimeCard.record(plugin, ask, ask.armed and "stop" or "night")
            BedtimeCard.sleep()
        elseif not ask.armed then
            BedtimeCard.record(plugin, ask, "more")
        end
    end)
    run.card = card
    require("ui/uimanager"):show(card)
    -- Drop taps made before the card is really on the screen.
    local input = require("device").input
    if input.inhibitInputUntil then input:inhibitInputUntil(true) end
end

function BedtimeCard.close()
    local card = run.card
    run.card = nil
    if card then require("ui/uimanager"):close(card) end
end

function BedtimeCard.canSleep()
    local Device = require("device")
    return Device.canSuspend ~= nil and Device:canSuspend() and true or false
end

function BedtimeCard.sleep()
    if not G_reader_settings:nilOrTrue(SLEEP) or not BedtimeCard.canSleep() then return end
    local UIManager = require("ui/uimanager")
    UIManager:scheduleIn(0.5, function() UIManager:suspend() end)
end

-- The device went to sleep or the book closed with the card still open: it
-- goes away without an answer. A closed book also ends the armed stop.
function BedtimeCard.onLeave(plugin, closing)
    BedtimeCard.close()
    if closing then
        run.armed = nil
        run.just_asked = nil
        plugin._bedtime_page = nil
    end
end

-- ── Bedtime card: answers and the bedtime on Tome ───────────────────────────

function BedtimeCard.record(plugin, ask, choice)
    local now = os.time()
    if choice == "more" then
        G_reader_settings:saveSetting(MORE, {
            night = BedtimeCard.night(now), count = BedtimeCard.moreTonight(now) + 1 })
    end
    if BedtimeCard.host.tracking(plugin) then
        local queue = G_reader_settings:readSetting(QUEUE) or {}
        table.insert(queue, {
            uuid     = require("random").uuid(true),
            book_id  = tonumber(BedtimeCard.host.bookId(plugin)),
            at       = now,
            choice   = choice,
            fraction = ask.fraction,
            chapter  = type(ask.chapter) == "string" and ask.chapter or nil,
            device   = BedtimeCard.host.deviceName(),
        })
        while #queue > BedtimeCard.QUEUE_CAP do table.remove(queue, 1) end
        G_reader_settings:saveSetting(QUEUE, queue)
    end
    -- KOReader writes its settings only on a clean exit; an answer should
    -- outlive a flat battery.
    G_reader_settings:flush()
end

-- Minutes the way KOReader's settings keep them, from "23:30"; nil otherwise.
function BedtimeCard.parse(text)
    if type(text) ~= "string" then return nil end
    local hour, min = text:match("^(%d%d?):(%d%d)$")
    hour, min = tonumber(hour), tonumber(min)
    if not hour or hour > 23 or min > 59 then return nil end
    return hour * 60 + min
end

-- Minutes to add to local time to get UTC, as JavaScript counts them.
function BedtimeCard.tzOffset()
    local now = os.time()
    local utc, here = os.date("!*t", now), os.date("*t", now)
    utc.isdst = here.isdst
    return math.floor(os.difftime(os.time(utc), os.time(here)) / 60 + 0.5)
end

function BedtimeCard.set(minutes)
    if minutes then
        G_reader_settings:saveSetting(KEY, minutes)
    else
        G_reader_settings:delSetting(KEY)
    end
end

-- No answer Tome would give: 404 or 405 from a Tome without the route, or its
-- web page instead of JSON. Such a Tome is left alone for a day, restarts of
-- KOReader included, and what is owed stays owed.
local function routeMissing(code)
    G_reader_settings:saveSetting(NO_ROUTES, os.time())
    require("logger").info("TomeSync: this Tome has no bedtime routes yet", tostring(code))
end

local function leftAlone()
    local asked = G_reader_settings:readSetting(NO_ROUTES)
    if type(asked) ~= "number" then return false end
    local age = os.time() - asked
    if age >= 0 and age < BedtimeCard.RETRY_ROUTES then return true end
    G_reader_settings:delSetting(NO_ROUTES)  -- over, or the clock was set back
    return false
end

-- Refused for good (not signed out, not busy): sending it again cannot help.
local function refused(code)
    return code == 400 or code == 413 or code == 422
end

function BedtimeCard.sendOwed()
    local request = BedtimeCard.host.request
    local queue = G_reader_settings:readSetting(QUEUE)
    if type(queue) == "table" and #queue > 0 then
        local answer, code = request("POST", "/tome-sync/chapter-stops", { events = queue })
        if type(answer) == "table" and answer.stored ~= nil or refused(code) then
            G_reader_settings:delSetting(QUEUE)
            G_reader_settings:flush()
        elseif code == 404 or code == 405 or code == 200 then
            return routeMissing(code)
        else
            return  -- offline, backing off, or an error that may pass
        end
    end
    if G_reader_settings:isTrue(OWED) then
        local minutes = G_reader_settings:readSetting(KEY)
        local body = { bedtime = minutes
            and string.format("%02d:%02d", math.floor(minutes / 60), minutes % 60)
            or require("rapidjson").null }
        local answer, code = request("PUT",
            "/tome-sync/bedtime?tz_offset=" .. BedtimeCard.tzOffset(), body)
        if type(answer) == "table" and answer.bedtime ~= nil or refused(code) then
            G_reader_settings:delSetting(OWED)
            G_reader_settings:flush()
            run.pulled_at = os.time()
        elseif code == 404 or code == 405 or code == 200 then
            routeMissing(code)
        end
    end
end

function BedtimeCard.flush(plugin)
    if not BedtimeCard.host.tracking(plugin) or leftAlone() then return end
    BedtimeCard.sendOwed()
end

-- The last change wins: a bedtime set on this device goes to Tome first; only
-- when nothing is owed does Tome's value replace the one here.
function BedtimeCard.sync(plugin, force)
    if not BedtimeCard.host.tracking(plugin) then return end
    -- "Sync now" always asks: Tome may just have been updated.
    if force then G_reader_settings:delSetting(NO_ROUTES) end
    if leftAlone() then return end
    BedtimeCard.sendOwed()
    if G_reader_settings:isTrue(OWED) or leftAlone() then return end
    if not force and os.time() - run.pulled_at < BedtimeCard.PULL_EVERY then return end
    local answer, code = BedtimeCard.host.request("GET", "/tome-sync/bedtime")
    if type(answer) == "table" and answer.bedtime ~= nil then
        run.pulled_at = os.time()
        -- JSON null (not a string) = no bedtime.
        BedtimeCard.set(BedtimeCard.parse(answer.bedtime))
    elseif code == 404 or code == 405 or code == 200 then
        routeMissing(code)
    end
end

-- ── Bedtime card: menu and gesture ──────────────────────────────────────────

function BedtimeCard.changeBedtime(minutes)
    BedtimeCard.set(minutes)
    G_reader_settings:makeTrue(OWED)
    G_reader_settings:flush()
end

function BedtimeCard.clockLabel()
    local minutes = G_reader_settings:readSetting(KEY)
    if type(minutes) ~= "number" then return "Off" end
    return BedtimeCard.clock(os.time{ year = 2024, month = 1, day = 15,
        hour = math.floor(minutes / 60), min = minutes % 60 })
end

function BedtimeCard.pickTime(touchmenu)
    local UIManager = require("ui/uimanager")
    local minutes = G_reader_settings:readSetting(KEY)
    local function done()
        if touchmenu then touchmenu:updateItems() end
    end
    local picker
    picker = require("ui/widget/datetimewidget"):new{
        hour       = math.floor((minutes or 23 * 60) / 60),
        min        = (minutes or 23 * 60) % 60,
        title_text = "Bedtime",
        info_text  = "From this time until 4 in the morning, a card asks at "
                  .. "the end of each chapter whether to read one more.",
        ok_text    = "Set bedtime",
        callback   = function(time)
            BedtimeCard.changeBedtime(time.hour * 60 + time.min)
            done()
        end,
        extra_text = minutes and "Turn off" or nil,
        extra_callback = function()
            UIManager:close(picker)
            BedtimeCard.changeBedtime(nil)
            done()
        end,
    }
    UIManager:show(picker)
end

function BedtimeCard.hasChapters(plugin)
    local ui = plugin.ui
    if not (ui and ui.document and ui.toc) then return false end
    ui.toc:fillToc()
    return ui.toc.toc ~= nil and #ui.toc.toc > 0
end

-- Arms or disarms the one-shot stop. Returns what to tell the reader.
function BedtimeCard.toggleStop(plugin, quiet)
    local text
    if BedtimeCard.isArmed(plugin) then
        run.armed = nil
        text = "Stop after this chapter: off"
    elseif not (plugin.ui and plugin.ui.document) then
        text = "Open a book first."
    elseif not BedtimeCard.hasChapters(plugin) then
        text = "This book has no table of contents."
    elseif plugin.ui.toc.pageno and not plugin.ui.toc:getNextChapter(plugin.ui.toc.pageno) then
        text = "This is the last chapter."
    else
        run.armed = plugin.ui.document.file
        if quiet then return end
        text = "Stop after this chapter: on"
    end
    if quiet and text:find("^Stop") then return end
    require("ui/uimanager"):show(require("ui/widget/notification"):new{ text = text })
end

function BedtimeCard.registerAction()
    require("dispatcher"):registerAction("tome_stop_after_chapter", {
        category = "none",
        event    = "TomeStopAfterChapter",
        title    = "TomeSync: Stop after this chapter",
        reader   = true,
    })
end

function BedtimeCard.menuItem(plugin)
    return {
        text = "Bedtime",
        help_text = "After this time a card at the end of each chapter asks "
                 .. "whether to read one more.",
        sub_item_table = {
            {
                text_func      = function() return "Time: " .. BedtimeCard.clockLabel() end,
                keep_menu_open = true,
                callback       = function(touchmenu) BedtimeCard.pickTime(touchmenu) end,
            },
            {
                text         = "Sleep the reader after Good night",
                enabled_func = BedtimeCard.canSleep,
                checked_func = function() return G_reader_settings:nilOrTrue(SLEEP) end,
                callback     = function()
                    G_reader_settings:saveSetting(SLEEP,
                        not G_reader_settings:nilOrTrue(SLEEP))
                end,
            },
            {
                text         = "Stop after this chapter",
                help_text    = "Shows the card once, at the end of the chapter "
                            .. "you are in, at any time of day.",
                enabled_func = function() return BedtimeCard.hasChapters(plugin) end,
                checked_func = function() return BedtimeCard.isArmed(plugin) end,
                callback     = function(touchmenu) BedtimeCard.toggleStop(plugin, touchmenu ~= nil) end,
            },
        },
    }
end
end
-- BEDTIME_CARD_END
'''


def _main_impl_lua(server_url: str, api_key: str, username: str) -> str:
    return f'''--[[
TomeSync KOReader Plugin — implementation (replaced in place by self-update).
Syncs reading progress and sessions with a Tome library server.
Browse and download series. Tracks reading sessions and syncs position across devices.

Loaded by the frozen shim (main.lua). Contains the baked config; the shim does not.
]]

local logger = require("logger")
logger.info("TomeSync: main_impl.lua loading...")

local WidgetContainer = require("ui/widget/container/widgetcontainer")
local InfoMessage      = require("ui/widget/infomessage")
local Notification     = require("ui/widget/notification")
local UIManager        = require("ui/uimanager")
local Device           = require("device")
local NetworkMgr       = require("ui/network/manager")
local http             = require("socket.http")
local ltn12            = require("ltn12")
local mime             = require("mime")
local rapidjson        = require("rapidjson")
local lfs              = require("libs/libkoreader-lfs")
local util             = require("util")
local Menu             = require("ui/widget/menu")
local InputDialog      = require("ui/widget/inputdialog")
local ConfirmBox       = require("ui/widget/confirmbox")
local socketutil       = require("socketutil")
local Dispatcher       = require("dispatcher")
local Event            = require("ui/event")
local LuaSettings      = require("luasettings")
local DataStorage      = require("datastorage")
local ButtonDialog     = require("ui/widget/buttondialog")

-- ── Register in wrench menu (tools tab, after calibre) ──────────────────────
-- Runs once per KOReader process via require() caching.
do
    local reader_order = require("ui/elements/reader_menu_order")
    local fm_order = require("ui/elements/filemanager_menu_order")
    local function insert_after(order_table, section, after_item, new_item)
        local list = order_table[section]
        if not list then return end
        for _, v in ipairs(list) do
            if v == new_item then return end  -- already present
        end
        for i, v in ipairs(list) do
            if v == after_item then
                table.insert(list, i + 1, new_item)
                return
            end
        end
        table.insert(list, new_item)  -- fallback: append
    end
    insert_after(reader_order, "tools", "calibre", "tomesync")
    insert_after(fm_order, "tools", "calibre", "tomesync")
end

-- ── Config (defaults baked in at download time) ─────────────────────────────

-- Defaults baked in at download time; overridable in Settings > Server.
local DEFAULT_SERVER_URL = {_lua_string(server_url)}
local DEFAULT_API_KEY    = {_lua_string(api_key)}
local DEFAULT_USERNAME   = {_lua_string(username)}

local function liveSetting(key, default)
    local v = G_reader_settings:readSetting(key)
    if v == nil or v == "" then return default end
    return v
end
-- Connection settings. The server URL is user-editable in Settings so a device
-- whose baked address went stale can be repointed without reinstalling (it
-- cannot self-update its way out — updates come from the old, dead URL). The
-- API key and username are never typed: "Sign in with code" (Quick Connect
-- pairing) writes both, and the username is only ever the server's answer to
-- "who does this key belong to" — the key alone decides the account.
local function apiKey()        return liveSetting("tomesync_api_key",    DEFAULT_API_KEY) end
local function username()      return liveSetting("tomesync_username",   DEFAULT_USERNAME) end
local function hasOverrides()
    return G_reader_settings:readSetting("tomesync_server_url") ~= nil
        or G_reader_settings:readSetting("tomesync_fallback_url") ~= nil
        or G_reader_settings:readSetting("tomesync_api_key") ~= nil
        or G_reader_settings:readSetting("tomesync_username") ~= nil
end

-- TOMESYNC_NET_BEGIN (uses only liveSetting, DEFAULT_SERVER_URL,
-- G_reader_settings, socketutil, http, ltn12 and logger — extracted and run
-- under luajit by the backend test suite with fakes for those)
--
-- Every request runs on KOReader's UI thread, so a server that does not
-- answer while the device is online freezes the screen for the whole connect
-- timeout (issue #249). Offline costs nothing (apiRequest returns before
-- touching the network); "online but Tome unreachable" is what this guards.
--
-- Back-off: after ONE request that got no answer, requests are skipped for a
-- while, and the wait doubles with each further miss (1, 2, 4, 8 min, capped
-- at 15). Time-based, never a latch: once the window passes the next request
-- goes through as the probe. A success, WiFi reconnecting, or any interactive
-- action (whenConnected) clears it. Builds before 49 waited for three misses
-- with a flat 60 s window, so a dead server froze the reader about once a
-- minute and up to three times in a row on book open.
local BACKOFF_BASE  = 60    -- seconds after the first miss
local BACKOFF_MAX   = 900   -- cap: one probe every 15 minutes at most
local net_failures  = 0     -- requests in a row that got no answer
local backoff_until = 0     -- os.time() before which requests are skipped

local function backoffSeconds(failures)
    return math.min(BACKOFF_BASE * 2 ^ (failures - 1), BACKOFF_MAX)
end
local function noteNetFailure()
    net_failures = net_failures + 1
    backoff_until = os.time() + backoffSeconds(net_failures)
end
local function resetBackoff()
    net_failures = 0
    backoff_until = 0
end
local function inBackoff()
    return net_failures > 0 and os.time() < backoff_until
end

-- Server addresses. The main URL is user-editable in Settings so a device
-- whose baked address went stale can be repointed without reinstalling (it
-- cannot self-update its way out — updates come from the old, dead URL). An
-- optional fallback URL covers networks where the main one does not answer:
-- a router without hairpin NAT, a VPN address only reachable from outside
-- (issue #249). The address that last answered is tried first and remembered
-- across restarts (tomesync_active_url), so a device on one network pays for
-- the dead address once per network switch, not on every request.
local function primaryURL() return liveSetting("tomesync_server_url", DEFAULT_SERVER_URL) end
local function fallbackURL()
    local v = G_reader_settings:readSetting("tomesync_fallback_url")
    if v == nil or v == "" or v == primaryURL() then return nil end
    return v
end
-- Addresses in the order to try them: the one that last answered first.
local function serverURLs()
    local primary, fallback = primaryURL(), fallbackURL()
    if not fallback then return {{ primary }} end
    if G_reader_settings:readSetting("tomesync_active_url") == fallback then
        return {{ fallback, primary }}
    end
    return {{ primary, fallback }}
end
-- The address requests go to right now (also what the menus show).
local function serverURL() return serverURLs()[1] end
local function rememberURL(base)
    local v = (base ~= primaryURL()) and base or nil
    if G_reader_settings:readSetting("tomesync_active_url") ~= v then
        if v then
            G_reader_settings:saveSetting("tomesync_active_url", v)
        else
            G_reader_settings:delSetting("tomesync_active_url")
        end
    end
end

-- One HTTP exchange with Tome, trying each address in turn while there is
-- no answer at all (an HTTP error status IS an answer and is returned as-is).
-- spec: method, path (e.g. "/api/health"), headers, body (string or nil),
-- sink (a function returning a fresh ltn12 sink per attempt — a failed
-- attempt may have written into the previous one), block / total timeouts.
-- Returns ok, code exactly like http.request. Does not check the back-off
-- window: background callers do that (apiRequest), interactive ones do not.
local function serverRequest(spec)
    local ok, code
    for _, base in ipairs(serverURLs()) do
        socketutil:set_timeout(spec.block, spec.total)
        ok, code = http.request({{
            url     = base .. spec.path,
            method  = spec.method,
            headers = spec.headers,
            source  = spec.body and ltn12.source.string(spec.body) or nil,
            sink    = spec.sink(),
        }})
        socketutil:reset_timeout()
        if ok then
            rememberURL(base)
            resetBackoff()
            return ok, code
        end
        logger.warn("TomeSync: no answer from", base, tostring(code))
    end
    noteNetFailure()
    logger.warn("TomeSync: server unreachable, next try in",
                backoffSeconds(net_failures), "s (miss " .. net_failures .. ")")
    return ok, code
end
-- TOMESYNC_NET_END

-- Chunk-local (shared across plugin instances): dedupes _initSession when the
-- ReaderReady event reaches more than one live TomeSync instance for the same
-- open. Cleared in onCloseDocument so an immediate reopen still inits.
local last_session_init = {{ book_id = nil, at = 0 }}
-- Once-per-process guard for the state prune (init runs per reader instance).
local state_pruned = false
-- Library-sweep latch: one sweep at a time per KOReader process.
local sweep_running = false
local meta_sync_running = false
local meta_sync_launched = false
local meta_last_auto = 0     -- os.time() of the last automatic run (debounce)
-- Status sync (build 54): same latches as the metadata sync, its own setting.
local status_sync_running = false
local status_sync_launched = false
local status_sync_unsupported = false   -- server answered 404/405: stop asking
local status_last_auto = 0
-- Device inventory (build 50): one launch push per process, one pending
-- debounced push shared by every TomeSync instance (file manager + reader).
local inventory_launched = false
local inventory_task = nil
local SWEEP_EXTS = {{ epub = true, pdf = true, cbz = true, cbr = true, mobi = true, azw3 = true }}

-- ── HTTP client ──────────────────────────────────────────────────────────────

local HEARTBEAT_PAGES = 50
-- Longest credible gap between page turns. Anything beyond it is idle time
-- (device left awake, reader asleep) and is not booked to the session. The
-- user can change or disable this in settings; 0 = off.
local IDLE_CAP_DEFAULT_MINUTES = 10
local PLUGIN_VERSION  = "{TOMESYNC_PLUGIN_VERSION}"
local BUILD           = {TOMESYNC_PLUGIN_BUILD}      -- monotonic; the only thing compared
local SEMVER          = "{TOMESYNC_PLUGIN_SEMVER}"   -- human-facing display only

local function urlEncode(s)
    return s:gsub("([^%w%-%.%_%~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end)
end

-- rapidjson decodes JSON null to a sentinel (rapidjson.null), not Lua nil.
-- Normalize it so "no rating" compares equal to an absent baseline value.
local function jval(v)
    if v == nil or v == rapidjson.null then return nil end
    return v
end

-- A non-empty string, else nil. JSON null is a truthy userdata, so `a or b`
-- alone lets a null win over a real fallback (issue #259).
local function jstr(v)
    if type(v) == "string" and v ~= "" then return v end
    return nil
end

-- Device identity as reported to Tome: the label on live sessions and imported
-- history, and the key of this device's reading-history sync watermark. A
-- user-set name (Settings > Device name) wins; otherwise KOReader's
-- Device.model ("KindlePaperWhite4", "Kobo_clara", an Android product name);
-- "KOReader" only when neither exists. Builds before 40 always reported the
-- literal "KOReader" (they called a Device method that does not exist in
-- KOReader), so every device of a user shared ONE history watermark - see
-- _adoptDeviceName for the one-time migration.
local LEGACY_DEVICE_NAME = "KOReader"
local function autoDeviceName()
    local model = Device and Device.model
    if type(model) == "string" and model ~= "" then return model end
    return LEGACY_DEVICE_NAME
end
local function deviceName()
    local custom = G_reader_settings:readSetting("tomesync_device_name")
    if type(custom) == "string" and custom ~= "" then return custom end
    return autoDeviceName()
end

local function idleCapSeconds()
    local mins = G_reader_settings:readSetting("tomesync_idle_cap_minutes")
    if mins == nil then mins = IDLE_CAP_DEFAULT_MINUTES end
    if mins == 0 then return math.huge end
    return mins * 60
end

-- opts.token: bearer override for the few calls that authenticate with
-- something other than the plugin API key (the Quick Connect pairing JWT).
local function apiRequest(method, path, body, opts)
    -- Skip immediately if WiFi is not connected — zero blocking
    if not NetworkMgr:isConnected() then
        return nil, "offline"
    end

    -- Skip requests while the back-off window is open (see TOMESYNC_NET).
    -- Once it expires the next request goes through as the probe.
    if inBackoff() then
        logger.dbg("TomeSync: skipping request (server unreachable, backing off)")
        return nil, "backoff"
    end

    local req_body = body and rapidjson.encode(body) or nil
    local resp_chunks

    local headers = {{
        ["Authorization"] = "Bearer " .. ((opts and opts.token) or apiKey()),
        ["Content-Type"]  = "application/json",
        ["Accept"]        = "application/json",
    }}
    if req_body then
        headers["Content-Length"] = tostring(#req_body)
    end

    -- Bounded per-request timeouts (block, total) via socketutil — no global
    -- http.TIMEOUT mutation. Block 5s catches a dead route fast; the total is
    -- deliberately generous: annotation-sync responses can be large and slow
    -- device wifi through an HTTPS proxy must not get truncated mid-body.
    local ok, code = serverRequest({{
        method  = method,
        path    = "/api" .. path,
        headers = headers,
        body    = req_body,
        sink    = function()
            resp_chunks = {{}}
            return ltn12.sink.table(resp_chunks)
        end,
        block   = 5,
        total   = 45,
    }})
    if not ok then return nil, code end

    local resp_body = table.concat(resp_chunks)
    if code >= 200 and code < 300 then
        local ok2, parsed = pcall(rapidjson.decode, resp_body)
        if ok2 then return parsed, code end
        return {{}}, code
    end

    if code ~= 404 then logger.warn("TomeSync: HTTP", code, resp_body) end
    return nil, code, resp_body
end

-- ── Format preference & download helpers ────────────────────────────────────

local FORMAT_PREFERENCE = {{"epub", "kepub.epub", "cbz", "pdf", "mobi", "azw3"}}

local function pickBestFile(files)
    if not files or #files == 0 then return nil end
    for _, fmt in ipairs(FORMAT_PREFERENCE) do
        for _, f in ipairs(files) do
            if f.format == fmt then return f end
        end
    end
    return files[1]
end

local function downloadFile(book_id, file_id, dest_path, total_size, progress_cb)
    if not NetworkMgr:isConnected() then
        return false, "offline"
    end

    -- Opened per attempt ("wb" truncates), so bytes from an attempt that
    -- broke off on one address never end up in front of the next one's.
    local fh
    local function makeSink()
        if fh then pcall(fh.close, fh) end
        fh = io.open(dest_path, "wb")
        if not fh then error("cannot open file for writing") end
        -- Count bytes as they stream to disk; repaint at most every 5% (known
        -- size) or 256 KB (unknown) so e-ink isn't flooded — a 300 MB CBZ
        -- used to sit mute for minutes with no sign of life.
        local sink = ltn12.sink.file(fh)
        if not progress_cb then return sink end
        local base_sink, received, last_bucket = sink, 0, 0
        return function(chunk, err)
            if chunk then
                received = received + #chunk
                local bucket
                if type(total_size) == "number" and total_size > 0 then
                    bucket = math.floor(received * 20 / total_size)
                else
                    bucket = math.floor(received / 262144)
                end
                if bucket ~= last_bucket then
                    last_bucket = bucket
                    pcall(progress_cb, received, total_size)
                end
            end
            return base_sink(chunk, err)
        end
    end

    -- Generous total budget for large files; the block timeout still catches
    -- a stalled connection quickly (no global http.TIMEOUT mutation).
    local rok, ok, code = pcall(serverRequest, {{
        method  = "GET",
        path    = "/api/tome-sync/download/" .. book_id .. "/" .. file_id,
        headers = {{ ["Authorization"] = "Bearer " .. apiKey() }},
        sink    = makeSink,
        block   = 15,
        total   = 900,
    }})
    -- ltn12 closes the file when a body completes; an attempt that got no
    -- answer leaves it open. pcall: closing a closed file raises.
    if fh then pcall(fh.close, fh) end
    if not rok then
        socketutil:reset_timeout()
        os.remove(dest_path)
        return false, tostring(ok)
    end

    if not ok or (type(code) == "number" and code >= 300) then
        os.remove(dest_path)
        return false, tostring(code or "request failed")
    end

    return true
end

-- ── Download path templates ──────────────────────────────────────────────────

-- mkdir -p: create every missing directory level of an absolute path.
local function mkdirp(path)
    local acc = path:sub(1, 1) == "/" and "/" or ""
    for seg in path:gmatch("[^/]+") do
        acc = acc .. seg
        lfs.mkdir(acc)
        acc = acc .. "/"
    end
end

-- TOMESYNC_TEMPLATE_BEGIN (kept dependency-free except util — extracted and
-- unit-tested standalone by the backend test suite)
-- Render a download path template into a relative path (no extension).
-- Tokens: {{book_type}} {{series}} {{title}} {{author}} {{volume}} {{volume:00}}
-- plus {{Lower(token)}} / {{Upper(token)}}. "/" separates folders. Empty tokens
-- are dropped along with orphaned ASCII separators around them, so one
-- template works for series books and standalones alike. Every segment is
-- sanitized, so a template can never escape the base directory. Returns nil
-- when a token is unknown or the whole template renders to nothing usable —
-- callers fall back to the built-in layout.
local function renderDownloadPath(template, ctx)
    local function fmtVolume(spec)
        local vol = ctx.volume
        if type(vol) ~= "number" then return "" end
        if vol == math.floor(vol) then
            local pad = spec and spec:match("^:(0+)$")
            if pad then return string.format("%0" .. #pad .. "d", vol) end
            return tostring(math.floor(vol))
        end
        return tostring(vol)
    end
    local function tokenValue(name)
        local case
        local inner = name:match("^Lower%((.+)%)$")
        if inner then case, name = "lower", inner end
        if not case then
            inner = name:match("^Upper%((.+)%)$")
            if inner then case, name = "upper", inner end
        end
        local val
        if name == "volume" or name:match("^volume:") then
            val = fmtVolume(name:match("^volume(:.*)$"))
        elseif name == "book_type" then val = ctx.book_type or ""
        elseif name == "series" then val = ctx.series or ""
        elseif name == "title" then val = ctx.title or ""
        elseif name == "author" then val = ctx.author or ""
        else return nil end
        if case == "lower" then val = val:lower()
        elseif case == "upper" then val = val:upper() end
        -- A "/" inside a value must not create folders (only template
        -- slashes separate segments).
        return (val:gsub("/", "-"))
    end
    local unknown = false
    local rendered = template:gsub("%{{(.-)%}}", function(name)
        local v = tokenValue(name)
        if v == nil then unknown = true; return "" end
        return v
    end)
    if unknown then return nil end
    local segments = {{}}
    for seg in rendered:gmatch("[^/]+") do
        seg = seg:gsub("%s+", " ")
        -- Collapse separator runs left behind by empty tokens ("a - - b"),
        -- then strip orphaned separators at the ends. ASCII-only on purpose:
        -- multibyte chars in Lua pattern classes match stray bytes.
        local prev
        repeat
            prev = seg
            seg = seg:gsub("([%-_,])%s*[%-_,]", "%1")
        until seg == prev
        seg = seg:gsub("^[%s%-_,.]+", ""):gsub("[%s%-_,.]+$", "")
        seg = util.getSafeFilename(seg)
        if seg ~= "" and seg ~= "." and seg ~= ".." then
            table.insert(segments, seg)
        end
    end
    if #segments == 0 then return nil end
    return table.concat(segments, "/")
end
-- TOMESYNC_TEMPLATE_END

-- Preset for "Flat in home folder": no folders, series + volume in the
-- filename so flat layouts cannot collide across series. Separator-only
-- between tokens (no glued literals like "Vol."), so empty tokens collapse
-- cleanly for standalones. ASCII separators only (see the cleanup note in
-- renderDownloadPath).
local FLAT_TEMPLATE = "{{series}} - {{volume:00}} - {{title}}"

-- ── Connectivity (issue #38) ─────────────────────────────────────────────────
-- Interactive entry points route through this instead of hitting the network
-- directly. Default: run the action as-is, so the existing isConnected guards
-- behave exactly as before. With "Auto-connect WiFi" enabled, KOReader brings
-- the connection back up first (per the user's wifi_enable_action setting) and
-- runs the action once connected — devices like PocketBook aggressively sleep
-- the radio, which otherwise leaves every action failing with "offline".
local function whenConnected(fn)
    -- Something the user asked for always really tries: it clears the
    -- back-off window (issue #249), so "Sync now" right after the server
    -- comes back does not wait out the background retry timer.
    resetBackoff()
    if G_reader_settings:isTrue("tomesync_auto_connect")
            and not NetworkMgr:isConnected() then
        NetworkMgr:runWhenConnected(fn)
        return
    end
    fn()
end

-- ── Self-update helpers ──────────────────────────────────────────────────────

local function implDir()
    local source = debug.getinfo(1, "S").source
    return source:match("^@(.*)/[^/]+$") or "."
end

local IMPL_PATH = implDir() .. "/main_impl.lua"
local IMPL_BAK  = IMPL_PATH .. ".bak"

local function readWhole(path)
    local f = io.open(path, "rb"); if not f then return nil end
    local d = f:read("*a"); f:close(); return d
end

-- Writes data and reads it back. False when the write, the close (where a
-- full disk usually shows) or the read-back fails, or the bytes differ.
local function writeWhole(path, data)
    local f = io.open(path, "wb"); if not f then return false end
    local wok = f:write(data)
    local cok = f:close()
    if not wok or not cok then return false end
    return readWhole(path) == data
end

-- Raw (non-JSON) authenticated GET, used to fetch the new impl text.
local function fetchText(path)
    if not NetworkMgr:isConnected() then return nil, "offline" end
    local chunks
    local ok, code = serverRequest({{
        method  = "GET",
        path    = "/api" .. path,
        headers = {{ ["Authorization"] = "Bearer " .. apiKey() }},
        sink    = function()
            chunks = {{}}
            return ltn12.sink.table(chunks)
        end,
        block   = 10,
        total   = 60,
    }})
    if not ok then return nil, code end
    if type(code) == "number" and code >= 300 then return nil, code end
    return table.concat(chunks), code
end

-- Reject anything that isn't a plausible, compilable impl before swapping it in.
local function validateImpl(body)
    if not body or #body < 15000 then return false, "too small" end
    if not load(body) then return false, "does not compile" end
    if not body:find("function TomeSync:init", 1, true) then return false, "missing init" end
    if not body:find("return TomeSync", 1, true) then return false, "missing return" end
    return true
end

-- ── Plugin widget ────────────────────────────────────────────────────────────

{_BEDTIME_CARD_LUA}
BedtimeCard.host = {{
    request    = function(method, path, body)
        local ok, answer, code = pcall(apiRequest, method, path, body)
        if ok then return answer, code end
    end,
    bookId     = function(plugin) return plugin.book_id end,
    tracking   = function(plugin) return plugin.enabled end,
    deviceName = deviceName,
}}

local TomeSync = WidgetContainer:extend{{
    name        = "tomesync",
    is_doc_only = false,
}}

function TomeSync:init()
    self.book_id        = nil
    self.session_start  = nil
    self.page_count     = 0
    self.active_seconds = 0
    self.last_activity  = nil
    self.progress_start = nil
    self.last_progress  = nil
    self.enabled        = true
    -- Dedicated state file: the plugin's data tables live in their own
    -- LuaSettings file, NOT in G_reader_settings — KOReader parses the global
    -- settings file at every boot, and these tables grow with the library.
    -- (tomesync_update stays global: the frozen shim reads it and is never
    -- replaced by self-update.)
    self.state = LuaSettings:open(DataStorage:getSettingsDir() .. "/tomesync_state.lua")
    self:_migrateState()
    self.book_map       = self.state:readSetting("tomesync_book_map") or {{}}
    self.pending_sessions = self.state:readSetting("tomesync_pending_sessions") or {{}}
    -- Positions that failed to PUT, latest per book (string book_id ->
    -- {{ pc=, xp=, t= }}). Only the sync code reads these; see _putPosition.
    self.pending_positions = self.state:readSetting("tomesync_pending_positions") or {{}}
    -- Send-to-KOReader inbox (beta): enabled only if the server reports the
    -- feature; count drives the menu badge. Populated by the launch poll below.
    self.inbox_enabled  = false
    self.inbox_count    = 0
    self.inbox_items    = {{}}
    -- Web-adoption ledger: real_anchor -> provisional "web:" anchor, persisted so a
    -- failed push retries next sync (baseline alone would swallow the adoption).
    self.adopt_pending = self.state:readSetting("tomesync_adopt_pending") or {{}}
    -- "<book_id>|<local pos0>" -> {{ anchor, anchor_end }} of the SERVER
    -- identity for foreign highlights that had to be re-anchored on this copy
    -- (see _applyForeign). Keys are book-scoped: xPointers are only unique
    -- WITHIN a book, and structurally common positions (p[1]/text().0) would
    -- otherwise collide across books and mistranslate pushes. Persisted so
    -- repairs survive restarts.
    self.repair_map = self.state:readSetting("tomesync_repair_map") or {{}}
    self._heartbeat_armed = false
    self._heartbeat_task = function() self:_heartbeatNow() end
    -- Annotation baselines written by builds before 57: book_id -> {{ anchor ->
    -- mtime }}. The baseline now lives in each book's sidecar (see
    -- _syncAnnotations); an entry here is dropped at that book's next sync.
    self.annot_baseline = self.state:readSetting("tomesync_annot_baseline") or {{}}
    -- Per-book rating sync baseline: book_id (string) -> {{ rating=, review= }} as of
    -- the last reconcile. Lets a diff tell which side (device or Tome) changed.
    self.rating_baseline = self.state:readSetting("tomesync_rating_baseline") or {{}}
    -- Ratings set offline (or lost to a server error) that never reached Tome.
    -- Keyed by book_id (string) so re-rating the same book before a flush keeps
    -- only the latest value. Flushed on resume / Sync now / close like sessions:
    -- the per-book open/close push alone misses a book you rate and never reopen
    -- (e.g. a finished book), so the rating would otherwise sit unsent forever.
    self.pending_ratings = self.state:readSetting("tomesync_pending_ratings") or {{}}
    -- Metadata sync ledger: device path -> what we last wrote (see the
    -- "Metadata sync" section). Pruned with book_map.
    self.meta_ledger = self.state:readSetting("tomesync_meta_ledger") or {{}}
    -- Status sync baseline: device path -> file hash + the Tome status last
    -- seen for it (see the "Status sync" section). Pruned with book_map.
    self.status_base = self.state:readSetting("tomesync_status_base") or {{}}
    -- Books Tome holds no file for: book_id (string) -> true, as the server
    -- last said (see _noteNoFile). Pruned with book_map.
    self.no_file = self.state:readSetting("tomesync_no_file") or {{}}
    self:_pruneState()
    self:onDispatcherRegisterActions()
    self.ui.menu:registerToMainMenu(self)
    logger.info("TomeSync: init complete, menu registered,",
                #self.pending_sessions, "pending sessions")

    -- Anti-brick confirm (§3): init() reached the end, so this build is good.
    -- Mark it confirmed now (and flush) so the shim never rolls it back.
    local ustate = G_reader_settings:readSetting("tomesync_update")
    if ustate and ustate.build == BUILD and not ustate.confirmed then
        ustate.confirmed = true
        G_reader_settings:saveSetting("tomesync_update", ustate)
        G_reader_settings:flush()
        logger.info("TomeSync: confirmed build", BUILD)
    end

    -- Opt-in: a deferred, non-blocking update check shortly after startup.
    if G_reader_settings:isTrue("tomesync_auto_check") then
        UIManager:scheduleIn(8, function()
            self:checkForUpdate(function(avail)
                if avail then self:_promptUpdate(avail) end
            end)
        end)
    end

    -- Send-to-KOReader inbox: a deferred, non-blocking poll so the menu can show
    -- an "Inbox (N)" badge. Guarded (offline = no-op; 404 = feature off → no
    -- badge), so it is safe to run on every launch regardless of server support.
    UIManager:scheduleIn(8, function() pcall(function() self:_refreshInbox() end) end)

    -- Reading-history backfill: opt-in, deferred, non-blocking. First run pushes
    -- the entire KOReader history (chunked + resumable); later runs only new rows.
    if G_reader_settings:isTrue("tomesync_auto_sync_stats") then
        UIManager:scheduleIn(12, function() pcall(function() self:_syncReadingStats(false) end) end)
    end

    -- Metadata sync (Tome -> device): opt-in, deferred, once per KOReader
    -- process (init runs again for every ReaderUI, so a chunk-local latch
    -- keeps a book open from re-running the whole library pass).
    -- Device inventory: once per process, after the launch-time requests.
    if not inventory_launched then
        inventory_launched = true
        UIManager:scheduleIn(15, function() pcall(function() self:_pushDeviceBooks(false) end) end)
    end

    if not meta_sync_launched and G_reader_settings:isTrue("tomesync_meta_sync") then
        meta_sync_launched = true
        UIManager:scheduleIn(20, function() pcall(function() self:_syncMetadata(false) end) end)
    end

    if not status_sync_launched and self.enabled then
        status_sync_launched = true
        UIManager:scheduleIn(25, function() pcall(function() self:_syncStatuses(false) end) end)
        UIManager:scheduleIn(27, function() pcall(BedtimeCard.sync, self) end)
    end
end

-- The data tables that live in the dedicated state file (tomesync_update and
-- the boolean preferences stay in G_reader_settings — the frozen shim reads
-- the former, and the latter are what user-settings files are for).
local STATE_KEYS = {{
    "tomesync_book_map", "tomesync_pending_sessions", "tomesync_adopt_pending",
    "tomesync_repair_map", "tomesync_annot_baseline", "tomesync_rating_baseline",
    "tomesync_pending_ratings", "tomesync_meta_ledger",
    "tomesync_pending_positions", "tomesync_scan_mark", "tomesync_status_base",
    "tomesync_no_file",
}}

function TomeSync:_saveState(key, value)
    self.state:saveSetting(key, value)
    -- G_reader_settings flushed on app close; our file must flush itself. Save
    -- sites are already at meaningful boundaries (sync done, queue changed), so
    -- write-through is the right durability trade for a file this small.
    self.state:flush()
    -- Every way a book lands on the device (download, inbox, resolve on open,
    -- library sweep) goes through a book_map save: tell Tome a little later.
    if key == "tomesync_book_map" then self:_scheduleDeviceBooks() end
end

function TomeSync:_migrateState()
    -- One-time move of the data tables out of G_reader_settings. Crash-safe
    -- order: write + flush the new file FIRST, delete the old keys after — a
    -- crash in between leaves a harmless duplicate, and the marker branch
    -- below re-deletes leftovers on the next boot.
    if self.state:readSetting("migrated_from_global") then
        local leftover = false
        for _, k in ipairs(STATE_KEYS) do
            if G_reader_settings:has(k) then
                G_reader_settings:delSetting(k)
                leftover = true
            end
        end
        if leftover then G_reader_settings:flush() end
        return
    end
    local found = false
    for _, k in ipairs(STATE_KEYS) do
        local v = G_reader_settings:readSetting(k)
        if v ~= nil then
            self.state:saveSetting(k, v)
            found = true
        end
    end
    self.state:saveSetting("migrated_from_global", true)
    self.state:flush()
    for _, k in ipairs(STATE_KEYS) do G_reader_settings:delSetting(k) end
    G_reader_settings:flush()
    if found then
        logger.info("TomeSync: migrated plugin state to tomesync_state.lua")
    end
end

function TomeSync:_pruneState()
    -- Drop per-book state whose file is gone so the state file can't grow
    -- unboundedly. Queues (pending_sessions/pending_ratings) are never pruned —
    -- they are owed to the server regardless of the local file's fate. Baseline
    -- loss is delete-safe by construction: deletes are only ever pushed FROM
    -- baseline entries, so a wrongly-pruned baseline can only cause a harmless
    -- re-upsert echo, never a delete.
    if state_pruned then return end
    state_pruned = true
    local changed = false
    local ids = {{}}
    for path, id in pairs(self.book_map) do
        if lfs.attributes(path, "mode") == "file" then
            ids[tostring(id)] = true
        else
            self.book_map[path] = nil
            changed = true
        end
    end
    local function pruneById(tbl)
        for key in pairs(tbl) do
            -- repair_map keys are "<book_id>|<anchor>"; baselines use "<book_id>"
            local id = key:match("^(%d+)|") or key
            if not ids[id] then
                tbl[key] = nil
                changed = true
            end
        end
    end
    pruneById(self.annot_baseline)
    pruneById(self.rating_baseline)
    pruneById(self.repair_map)
    pruneById(self.no_file or {{}})
    -- Sweep ledger is keyed by file path directly.
    local sweep = self.state:readSetting("tomesync_sweep")
    if sweep and sweep.done then
        for path in pairs(sweep.done) do
            if lfs.attributes(path, "mode") ~= "file" then
                sweep.done[path] = nil
                changed = true
            end
        end
        if changed then self.state:saveSetting("tomesync_sweep", sweep) end
    end
    for path in pairs(self.meta_ledger) do
        if lfs.attributes(path, "mode") ~= "file" then
            self.meta_ledger[path] = nil
            changed = true
        end
    end
    for path in pairs(self.status_base) do
        if lfs.attributes(path, "mode") ~= "file" then
            self.status_base[path] = nil
            changed = true
        end
    end
    if changed then
        self.state:saveSetting("tomesync_book_map", self.book_map)
        self.state:saveSetting("tomesync_meta_ledger", self.meta_ledger)
        self.state:saveSetting("tomesync_status_base", self.status_base)
        self.state:saveSetting("tomesync_annot_baseline", self.annot_baseline)
        self.state:saveSetting("tomesync_rating_baseline", self.rating_baseline)
        self.state:saveSetting("tomesync_repair_map", self.repair_map)
        self.state:saveSetting("tomesync_no_file", self.no_file or {{}})
        self.state:flush()
        logger.info("TomeSync: pruned state for books no longer on disk")
    end
end

function TomeSync:onDispatcherRegisterActions()
    Dispatcher:registerAction("tome_open_menu", {{
        category = "none",
        event    = "TomeOpenMenu",
        title    = "TomeSync: Open menu",
        general  = true,
    }})
    Dispatcher:registerAction("tome_browse_series", {{
        category = "none",
        event    = "TomeBrowseSeries",
        title    = "TomeSync: Browse series",
        general  = true,
    }})
    Dispatcher:registerAction("tome_sync_annotations", {{
        category = "none",
        event    = "TomeSyncAnnotations",
        title    = "TomeSync: Sync highlights",
        reader   = true,
    }})
    Dispatcher:registerAction("tome_sync_stats", {{
        category = "none",
        event    = "TomeSyncStats",
        title    = "TomeSync: Sync reading history",
        general  = true,
    }})
    Dispatcher:registerAction("tome_show_sync_code", {{
        category = "none",
        event    = "TomeShowSyncCode",
        title    = "TomeSync: Show sync code",
        general  = true,
    }})
    BedtimeCard.registerAction()
end

function TomeSync:onTomeStopAfterChapter()
    BedtimeCard.toggleStop(self)
    return true
end

function TomeSync:onTomeShowSyncCode()
    self:_showSyncCode()
    return true
end

function TomeSync:onTomeOpenMenu()
    self:_openMenu()
    return true
end

function TomeSync:onTomeBrowseSeries()
    self:_browseSeriesMenu()
    return true
end

function TomeSync:onTomeSyncAnnotations()
    if not self.book_id then
        UIManager:show(InfoMessage:new{{ text = "No book resolved. Open a book first.", timeout = 3 }})
        return true
    end
    whenConnected(function()
        local resp = self:_syncAnnotations()
        if resp == nil and not NetworkMgr:isConnected() then
            UIManager:show(InfoMessage:new{{ text = "Offline — highlights will sync later.", timeout = 3 }})
        else
            local n = (resp and resp.annotations) and #resp.annotations or 0
            UIManager:show(InfoMessage:new{{ text = "Highlights synced (" .. n .. " on this book).", timeout = 3 }})
        end
    end)
    return true
end

function TomeSync:onTomeSyncStats()
    whenConnected(function() self:_syncReadingStats(true) end)
    return true
end

function TomeSync:onReaderReady()
    if not self.enabled then return end
    local doc = self.ui and self.ui.document
    if not doc then return end

    self._reader_ready = true
    self._unknown_turns = 0
    self.book_id = self.book_map[doc.file]

    if self.book_id then
        self:_afterOpen()
        return
    end

    -- No cached mapping: resolve by filename. Deferred so the book is on
    -- screen first — the lookup is a network call on the UI thread, and an
    -- online-but-unreachable server would hold the open for the whole connect
    -- timeout (issue #249).
    local file = doc.file
    UIManager:scheduleIn(1, function()
        pcall(function()
            if not (self.ui and self.ui.document and self.ui.document.file == file) then
                return
            end
            if not self.book_id then self:_tryResolve() end
            if self.book_id then self:_afterOpen() end
        end)
    end)
end

-- The per-open sync once the book is known. Only local state is set here;
-- every network call is scheduled, so opening a book never waits on Tome.
function TomeSync:_afterOpen()
    self:_initSession()
    -- Pull highlights from other devices (and push any local changes). This is the
    -- moment a device picks up annotations made elsewhere. Deferred a tick so the
    -- annotation module is fully settled before we merge into it.
    UIManager:scheduleIn(1, function() pcall(function() self:_syncAnnotations() end) end)
    -- Reconcile the book's rating with Tome (pull web rating onto the device, or
    -- push a device rating that never reached the server). Deferred likewise.
    UIManager:scheduleIn(1, function() pcall(function() self:_pullRatingAtOpen() end) end)
end

-- Scroll mode reports positions instead of page turns.
function TomeSync:onPosUpdate(_, pageno)
    BedtimeCard.onTurn(self, pageno)
end

function TomeSync:onPageUpdate(pageno)
    -- Before anything that may wait for the network: the card belongs to the
    -- page turn (and works while tracking is paused).
    BedtimeCard.onTurn(self, pageno)
    if not self.enabled then return end
    if pageno == false then return end

    -- Retry resolve if book wasn't matched on open (e.g. WiFi was not ready).
    -- Not before ReaderReady: KOReader sends the first PageUpdate while the
    -- book is still opening, before onReaderReady has looked up the cached
    -- mapping, so this used to fire a resolve request (and wait out the
    -- connect timeout on a dead server) on every open, mapped books included
    -- (issue #249).
    if not self.book_id then
        if not self._reader_ready then return end
        local doc = self.ui and self.ui.document
        -- A few pages into a book Tome does not have, ask Tome to add it.
        self._unknown_turns = (self._unknown_turns or 0) + 1
        local add = self._unknown_turns >= TomeSync.ADD_AFTER_TURNS
            and self:_addUnknownBooks()
        if doc and self:_resolveMissFresh(doc.file)
                and not (add and not self._resolve_miss.added) then
            return
        end
        self:_tryResolve(add)
        if self.book_id then
            self:_initSession()
        end
        return
    end

    self:_creditActivity(os.time())
    self.page_count = self.page_count + 1
    -- Idle-debounced heartbeat: reaching the page threshold ARMS the push, and
    -- every further turn re-delays it — the HTTP call runs 10s after the LAST
    -- page turn, never on the page-turn path itself (which used to stall the
    -- turn for up to the request timeout on a flaky network).
    if self.page_count % HEARTBEAT_PAGES == 0 or self._heartbeat_armed then
        self._heartbeat_armed = true
        UIManager:unschedule(self._heartbeat_task)
        UIManager:scheduleIn(10, self._heartbeat_task)
    end
end

-- Credit the time spent on the page just finished, capped at the idle
-- limit — a gap longer than the cap means the device sat awake unread.
function TomeSync:_creditActivity(now)
    if self.last_activity then
        local gap = now - self.last_activity
        if gap > 0 then
            self.active_seconds = (self.active_seconds or 0) + math.min(gap, idleCapSeconds())
        end
    end
    self.last_activity = now
end

-- Active reading time and honest end for the current session. Every gap
-- between page turns is credited at most the idle cap, including the tail
-- after the last turn — a device left awake overnight books the evening's
-- reading, not the night, and the session ends when the reading did. With
-- the cap off this degrades to exactly now - session_start / now.
function TomeSync:_sessionTotals(now)
    if not self.session_start then return 0, now end
    local last = self.last_activity or self.session_start
    local tail = now - last
    if tail > 0 then tail = math.min(tail, idleCapSeconds()) else tail = 0 end
    return (self.active_seconds or 0) + tail, last + tail
end

function TomeSync:_heartbeatNow()
    self._heartbeat_armed = false
    if not self.enabled or not self.book_id then return end
    local pct = self:_getCurrentPercentage()
    self.last_progress = pct
    self:_putPosition(self.book_id, self:_getCurrentProgress(), pct, deviceName())
    -- Flush any offline sessions while we know WiFi is up
    self:_flushPendingSessions()
    self:_flushPendingRatings()
    BedtimeCard.flush(self)
end

function TomeSync:onSuspend()
    UIManager:unschedule(self._heartbeat_task)
    self._heartbeat_armed = false
    BedtimeCard.onLeave(self)
    if not self.enabled then return end

    if self.book_id then
        -- Record the reading session (lid close = end of session)
        local pct      = self:_getCurrentPercentage()
        local cfi      = self:_getCurrentProgress()
        local duration, session_end = self:_sessionTotals(os.time())
        local dev      = deviceName()

        self:_putPosition(self.book_id, cfi, pct, dev)

        -- Sync highlights/notes alongside position (bidirectional merge with the server).
        pcall(function() self:_syncAnnotations() end)
        -- Push a rating set this session (lid close ends the session like a book close).
        pcall(function() self:_pushRatingOnLeave() end)

        if duration > 10 then
            local session = {{
                book_id          = self.book_id,
                started_at       = os.date("!%Y-%m-%dT%H:%M:%SZ", self.session_start),
                ended_at         = os.date("!%Y-%m-%dT%H:%M:%SZ", session_end),
                duration_seconds = duration,
                progress_start   = self.progress_start,
                progress_end     = pct,
                pages_turned     = self.page_count,
                device           = dev,
                session_uuid     = string.format("%d-%d-%s", self.book_id, self.session_start or 0, dev),
            }}
            self:_postSessionOrQueue(session)
        end
    end
    BedtimeCard.flush(self)

    self:_suspendSync()
end

-- Sync on suspend (issue #128): before the device sleeps, catch up everything
-- still queued — pending sessions/ratings and, when the launch backfill is
-- enabled, the KOReader reading-history import — so stats are current in the
-- morning without waking the device. Two opt-in levels:
--   tomesync_sync_on_suspend   sync only if WiFi is already connected
--   tomesync_suspend_wifi      also bring the radio up first (aggressive)
-- The device may finish suspending before WiFi associates or mid-transfer;
-- every step here is queue-or-resume safe (sessions/ratings re-flush, the
-- history import resumes from the server watermark), so a cut connection just
-- finishes on the next opportunity.
function TomeSync:_suspendSync()
    if not G_reader_settings:isTrue("tomesync_sync_on_suspend") then return end
    local function catchUp()
        self:_flushPendingSessions()
        self:_flushPendingRatings()
        BedtimeCard.flush(self)
        if G_reader_settings:isTrue("tomesync_auto_sync_stats") then
            pcall(function() self:_syncReadingStats(false) end)
        end
    end
    if NetworkMgr:isConnected() then
        catchUp()
    elseif G_reader_settings:isTrue("tomesync_suspend_wifi") then
        -- Deliberately NOT beforeWifiAction/whenConnected: those honour the
        -- user's wifi_enable_action, and "prompt" would pop a dialog onto the
        -- sleep screen. The toggle's promise is "turn WiFi on", so do exactly
        -- that. The system powers the radio back down as part of suspend.
        pcall(function() NetworkMgr:turnOnWifiAndWaitForConnection(catchUp) end)
    end
end

function TomeSync:onResume()
    -- Device inventory catches deletes made while the device slept (or in the
    -- file manager); runs for the file manager instance too, no book needed.
    if self.enabled then self:_scheduleDeviceBooks() end
    -- Statuses changed from another device while this one slept (issue #296).
    if self.enabled then
        UIManager:scheduleIn(8, function() pcall(function() self:_syncStatuses(false) end) end)
        UIManager:scheduleIn(9, function() pcall(BedtimeCard.sync, self) end)
    end
    if not self.enabled or not self.book_id then return end

    -- Start a fresh session (lid open = new session)
    self.session_start  = os.time()
    self.page_count     = 0
    self.active_seconds = 0
    self.last_activity  = self.session_start
    self.progress_start = self:_getCurrentPercentage()
    self.last_progress  = self.progress_start

    -- Push position on wake — catches up after offline periods
    self:_pushPosition()

    -- Flush any pending sessions / ratings from offline periods
    self:_flushPendingSessions()
    self:_flushPendingRatings()
end

-- WiFi just came back: clear the back-off immediately so we don't sit out
-- the window, then catch up anything queued while we were offline. The state
-- is chunk-local, so clearing it here unblocks every TomeSync instance at once.
function TomeSync:onNetworkConnected()
    resetBackoff()
    self._resolve_miss = nil  -- a book Tome did not know is asked about again
    -- No book_id guard: pending sessions/ratings and the history import are
    -- device-level, and WiFi often comes up in the file manager (morning
    -- catch-up) before any book is opened.
    if not self.enabled then return end
    self:_flushPendingSessions()
    self:_flushPendingRatings()
    self:_scheduleDeviceBooks()
    -- Catch the reading-history backfill up too — previously launch-only, so
    -- turning WiFi on without restarting KOReader left stats stale (issue #128).
    -- Deferred so it doesn't contend with whatever brought the network up.
    if G_reader_settings:isTrue("tomesync_auto_sync_stats") then
        UIManager:scheduleIn(4, function()
            pcall(function() self:_syncReadingStats(false) end)
        end)
    end
    if G_reader_settings:isTrue("tomesync_meta_sync") then
        UIManager:scheduleIn(6, function() pcall(function() self:_syncMetadata(false) end) end)
    end
    UIManager:scheduleIn(8, function() pcall(function() self:_syncStatuses(false) end) end)
    UIManager:scheduleIn(9, function() pcall(BedtimeCard.sync, self) end)
end

-- ── KOReader statistics.sqlite3 import (reading-history backfill) ────────────
-- Pushes KOReader's own per-page reading log to Tome (time & pages ONLY — never
-- read-status). Chunked + resumable: the server keeps a per-device watermark, so
-- an interrupted run resumes next launch and never re-sends (idempotent server
-- side). First run backfills the whole history; later runs send only new rows.
function TomeSync:_statsDbPath()
    return require("datastorage"):getSettingsDir() .. "/statistics.sqlite3"
end

-- Move this device's imported reading history (page-stat rows + sync
-- watermark) from the name it previously reported to the one it reports now.
-- Live sessions keep the label they were recorded with: on a multi-device
-- setup the old label was shared, so they can't be attributed after the fact.
-- Idempotent server-side; a failed call is simply retried on the next sync.
function TomeSync:_renameDeviceHistory(from, to)
    if not from or from == "" or from == to then return true end
    local ok, resp = pcall(apiRequest, "POST", "/tome-sync/stats/rename-device",
        {{ from_device = from, to_device = to }})
    return ok and type(resp) == "table"
end

-- `tomesync_device_name_adopted` remembers the last name whose history was
-- migrated. First run on build 40+ moves the pre-40 "KOReader" history; a
-- later rename in Settings moves it again from the previous name.
-- Returns true when this device's history is known to be filed under its
-- current name (nothing to do, or the move succeeded). False = the server did
-- not confirm; the caller must NOT sync history from watermark 0 in that state,
-- or sittings the user deleted in Tome would be re-imported.
function TomeSync:_adoptDeviceName()
    local name = deviceName()
    if name == LEGACY_DEVICE_NAME then return true end
    local adopted = G_reader_settings:readSetting("tomesync_device_name_adopted")
    if adopted == name then return true end
    if self:_renameDeviceHistory(adopted or LEGACY_DEVICE_NAME, name) then
        G_reader_settings:saveSetting("tomesync_device_name_adopted", name)
        return true
    end
    return false
end

-- Settings > Device name: the label Tome shows for this device. Empty restores
-- the automatic name (KOReader's device model).
function TomeSync:_editDeviceName()
    local current = G_reader_settings:readSetting("tomesync_device_name") or ""
    local dialog
    dialog = InputDialog:new{{
        title       = "Device name",
        input       = current,
        input_hint  = autoDeviceName(),
        description = "How this device is labelled in Tome's reading log and "
                      .. "stats. Leave empty to use the automatic name "
                      .. "(\\"" .. autoDeviceName() .. "\\"). Give each "
                      .. "device a distinct name - the reading-history sync "
                      .. "keeps its place per device name.",
        buttons     = {{{{
            {{
                text     = "Cancel",
                id       = "close",
                callback = function() UIManager:close(dialog) end,
            }},
            {{
                text             = "Save",
                is_enter_default = true,
                callback         = function()
                    -- No commas: Tome's device filters list several devices
                    -- comma-separated (on_device=Kindle,Boox).
                    local name = dialog:getInputText():gsub(",", " ")
                        :gsub("^%s+", ""):gsub("%s+$", "")
                    if name == "" then
                        G_reader_settings:delSetting("tomesync_device_name")
                    else
                        G_reader_settings:saveSetting("tomesync_device_name", name)
                    end
                    UIManager:close(dialog)
                    if NetworkMgr:isConnected() then
                        pcall(function() self:_adoptDeviceName() end)
                    end
                    UIManager:show(InfoMessage:new{{
                        text = "Device name: " .. deviceName(), timeout = 2 }})
                end,
            }},
        }}}},
    }}
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

-- cleared_text: what the confirmation shows when the field is saved empty
-- (defaults to the hint, which for the server URL is the baked-in default).
function TomeSync:_editStringSetting(key, title, hint, description, cleared_text)
    local current = G_reader_settings:readSetting(key) or ""
    local dialog
    dialog = InputDialog:new{{
        title       = title,
        input       = current,
        input_hint  = hint,
        description = description,
        buttons     = {{{{
            {{
                text     = "Cancel",
                id       = "close",
                callback = function() UIManager:close(dialog) end,
            }},
            {{
                text             = "Save",
                is_enter_default = true,
                callback         = function()
                    local v = dialog:getInputText():gsub("^%s+", ""):gsub("%s+$", "")
                    if v == "" then
                        G_reader_settings:delSetting(key)
                    else
                        G_reader_settings:saveSetting(key, v)
                    end
                    -- Written at once, like the pairing: a crash must not
                    -- lose a server address.
                    G_reader_settings:flush()
                    UIManager:close(dialog)
                    UIManager:show(InfoMessage:new{{
                        text = title .. ": " .. (v ~= "" and v or cleared_text or hint),
                        timeout = 2 }})
                end,
            }},
        }}}},
    }}
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

-- Settings > Reset connection: back to the server, key and account baked in
-- at download, written at once like every connection setting.
function TomeSync:_resetConnection()
    G_reader_settings:delSetting("tomesync_server_url")
    G_reader_settings:delSetting("tomesync_fallback_url")
    G_reader_settings:delSetting("tomesync_active_url")
    G_reader_settings:delSetting("tomesync_api_key")
    G_reader_settings:delSetting("tomesync_username")
    G_reader_settings:flush()
    UIManager:show(InfoMessage:new{{
        text = "Connection reset.\\nServer: " .. serverURL()
               .. "\\nAccount: " .. username(),
        timeout = 4,
    }})
end

-- Settings > Sign in with code: Quick Connect pairing. The device asks the
-- server for a short code, the user enters it in the Tome web UI on an
-- already-signed-in browser, and the device exchanges the resulting JWT for a
-- freshly minted plugin API key. No token typing on the device, ever.
function TomeSync:_signInWithCode()
    if not NetworkMgr:isConnected() then
        UIManager:show(InfoMessage:new{{ text = "Connect to WiFi first.", timeout = 3 }})
        return
    end
    resetBackoff()
    local resp = apiRequest("POST", "/auth/quick-connect/initiate", {{}})
    if type(resp) ~= "table" or not resp.code or not resp.poll_token then
        UIManager:show(InfoMessage:new{{
            text = "Could not reach " .. serverURL()
                   .. "\\nCheck the server URL, then try again.",
            timeout = 5,
        }})
        return
    end
    local qc_code, poll_token = resp.code, resp.poll_token
    local deadline = os.time() + 5 * 60   -- codes expire server-side after 5 min
    local cancelled = false
    local waiting
    waiting = InfoMessage:new{{
        text = "Pairing code:  " .. qc_code .. "\\n\\n"
               .. "In Tome (signed in, any browser) open\\n"
               .. "Settings > Security > Quick Connect\\n"
               .. "and enter this code.\\n\\n"
               .. "Waiting\\u{{2026}}  Tap to cancel.",
        dismiss_callback = function() cancelled = true end,
    }}
    UIManager:show(waiting)

    local function finish(jwt)
        local key_resp = apiRequest("POST", "/plugin/api-keys",
            {{ label = "KOReader Plugin (" .. deviceName() .. ", paired)" }},
            {{ token = jwt }})
        if type(key_resp) ~= "table" or not key_resp.key then
            UIManager:close(waiting)
            UIManager:show(InfoMessage:new{{
                text = "Pairing failed while creating the API key.", timeout = 5 }})
            return
        end
        local me = apiRequest("GET", "/auth/me", nil, {{ token = jwt }})
        G_reader_settings:saveSetting("tomesync_api_key", key_resp.key)
        if type(me) == "table" and type(me.username) == "string" and me.username ~= "" then
            G_reader_settings:saveSetting("tomesync_username", me.username)
        else
            G_reader_settings:delSetting("tomesync_username")
        end
        -- KOReader writes its settings file only on a clean exit, so a crash
        -- before then lost the new key and the device asked to pair again.
        G_reader_settings:flush()
        UIManager:close(waiting)
        UIManager:show(InfoMessage:new{{
            text = "Signed in as " .. username() .. "\\n" .. serverURL(),
            timeout = 4,
        }})
    end

    local function poll()
        if cancelled then return end
        if os.time() > deadline then
            UIManager:close(waiting)
            UIManager:show(InfoMessage:new{{
                text = "Pairing code expired. Try again.", timeout = 4 }})
            return
        end
        local r, c = apiRequest("POST", "/auth/quick-connect/poll",
            {{ code = qc_code, poll_token = poll_token }})
        if type(r) == "table" and r.status == "authorized" and r.access_token then
            finish(r.access_token)
        elseif c == 410 then   -- consumed or expired server-side
            UIManager:close(waiting)
            UIManager:show(InfoMessage:new{{
                text = "Pairing code expired. Try again.", timeout = 4 }})
        else
            -- pending, or a transient network error: keep polling to the deadline
            UIManager:scheduleIn(3, poll)
        end
    end
    UIManager:scheduleIn(3, poll)
end

function TomeSync:_syncReadingStats(manual)
    local function tell(msg)
        if manual then UIManager:show(InfoMessage:new{{ text = msg, timeout = 3 }}) end
    end
    if self._stats_syncing then tell("Reading-history sync already running."); return end
    if not NetworkMgr:isConnected() then tell("Offline - reading history will sync later."); return end
    local path = self:_statsDbPath()
    if lfs.attributes(path, "mode") ~= "file" then tell("No KOReader statistics database found."); return end

    -- Carry this device's history + watermark over from the name it used to
    -- report, so a name change (incl. the build-40 move off "KOReader") resumes
    -- instead of re-sending the whole database. Until the server confirms the
    -- move, don't sync at all: a run from watermark 0 would re-import sittings
    -- the user deleted in Tome.
    if not self:_adoptDeviceName() then
        tell("Could not register this device's name with Tome - reading-history sync postponed.")
        return
    end

    -- Server is the source of truth for "how far did we get".
    local wm = apiRequest("GET", "/tome-sync/stats/watermark?device=" .. urlEncode(deviceName()))
    local since = 0
    if type(wm) == "table" and tonumber(wm.last_start_time_synced) then
        since = tonumber(wm.last_start_time_synced)
    end

    local SQ3 = require("lua-ljsqlite3/init")

    -- One cheap metadata pass: the book table is one row per book, and COUNT(*)
    -- sizes the progress message. Page rows are windowed below — memory stays
    -- flat no matter how many years of history the device holds (a real Kindle
    -- DB measures tens of thousands of page_stat_data rows; the old slurp-all
    -- approach materialised every one of them as a Lua table at once).
    local books_by_id, total = {{}}, 0
    do
        local opened, conn = pcall(SQ3.open, path, "ro")
        if not opened or not conn then tell("Could not open statistics database."); return end
        local read_ok = pcall(function()
            -- ljsqlite3 returns INTEGER columns as int64 cdata, which rapidjson can't
            -- encode — tonumber() every numeric field. (TEXT comes back as Lua strings.)
            local bstmt = conn:prepare("SELECT id, md5, title, authors, pages, total_read_pages FROM book")
            for r in bstmt:rows() do
                books_by_id[tonumber(r[1])] = {{ ko_id = tonumber(r[1]), md5 = r[2] or "", title = r[3] or "",
                                                 authors = r[4], pages = tonumber(r[5]), total_read_pages = tonumber(r[6]) }}
            end
            bstmt:close()
            local cstmt = conn:prepare("SELECT COUNT(*) FROM page_stat_data WHERE start_time >= " .. since)
            for r in cstmt:rows() do total = tonumber(r[1]) or 0 end
            cstmt:close()
        end)
        pcall(function() conn:close() end)
        if not read_ok then tell("Could not read statistics database."); return end
    end
    if total == 0 then tell("Reading history already up to date."); return end

    self._stats_syncing = true
    local dev   = deviceName()
    local CHUNK = 500
    local sent  = 0
    -- Keyset cursor, strictly after (start_time, rowid). Starting at
    -- (watermark, -1) keeps the old ">= watermark" boundary refetch: rows that
    -- share the watermark second are re-sent and no-op server-side (the import
    -- is INSERT OR IGNORE on the identity key). An interrupted run resumes
    -- from the server watermark on the next launch, exactly as before.
    local cur_start, cur_rowid = since, -1

    local function readWindow()
        local opened, conn = pcall(SQ3.open, path, "ro")
        if not opened or not conn then return nil end
        local rows = {{}}
        local ok = pcall(function()
            local stmt = conn:prepare(string.format(
                "SELECT rowid, id_book, page, start_time, duration, total_pages FROM page_stat_data "
                .. "WHERE start_time > %d OR (start_time = %d AND rowid > %d) "
                .. "ORDER BY start_time, rowid LIMIT %d", cur_start, cur_start, cur_rowid, CHUNK))
            for r in stmt:rows() do
                rows[#rows + 1] = {{ rowid = tonumber(r[1]), ko_id = tonumber(r[2]), page = tonumber(r[3]),
                                     start_time = tonumber(r[4]), duration = tonumber(r[5]), total_pages = tonumber(r[6]) }}
            end
            stmt:close()
        end)
        pcall(function() conn:close() end)
        if not ok then return nil end
        return rows
    end

    local function finish(msg, force)
        self._stats_syncing = false
        if manual or force then UIManager:show(InfoMessage:new{{ text = msg, timeout = 3 }}) end
    end
    local sendNext
    sendNext = function()
        if not NetworkMgr:isConnected() then
            finish("Reading-history sync paused (offline). Resumes later.")
            return
        end
        local rows = readWindow()
        if rows == nil then
            finish("Could not read statistics database.")
            return
        end
        if #rows == 0 then
            finish(string.format("Reading history synced (%d records).", sent))
            return
        end
        -- Send only the books this window references, not the whole table
        -- with every chunk. Rows whose book row has vanished are still sent
        -- (server skips them, same as before) but never block the cursor.
        local chunk_books, seen = {{}}, {{}}
        local payload = {{}}
        for i = 1, #rows do
            local r = rows[i]
            if books_by_id[r.ko_id] and not seen[r.ko_id] then
                seen[r.ko_id] = true
                chunk_books[#chunk_books + 1] = books_by_id[r.ko_id]
            end
            payload[#payload + 1] = {{ ko_id = r.ko_id, page = r.page, start_time = r.start_time,
                                       duration = r.duration, total_pages = r.total_pages }}
        end
        local resp = apiRequest("POST", "/tome-sync/stats/import",
            {{ device = dev, books = chunk_books, page_stats = payload }})
        if type(resp) ~= "table" then
            finish("Reading-history sync interrupted. Resumes next launch.")
            return
        end
        local last = rows[#rows]
        cur_start, cur_rowid = last.start_time, last.rowid
        sent = sent + #rows
        -- Yield to the UI between chunks (the device stays responsive).
        UIManager:scheduleIn(0.05, sendNext)
    end
    if manual then
        UIManager:show(InfoMessage:new{{
            text = string.format("Syncing reading history (%d records)...", total), timeout = 2 }})
    end
    sendNext()
end

-- ── Offline queues ───────────────────────────────────────────────────────────
-- Sessions that failed to POST wait here for the next flush (resume, Sync
-- now, WiFi up, suspend). The cap keeps the state file bounded; a very long
-- offline stretch that hits it drops the oldest sessions.
local PENDING_SESSIONS_CAP = 200

function TomeSync:_postSessionOrQueue(session)
    local sok, sresult, scode = pcall(apiRequest, "POST", "/tome-sync/session", session)
    if sok and sresult and not (type(scode) == "number" and scode >= 300) then
        return true
    end
    table.insert(self.pending_sessions, session)
    while #self.pending_sessions > PENDING_SESSIONS_CAP do
        table.remove(self.pending_sessions, 1)
    end
    self:_saveState("tomesync_pending_sessions", self.pending_sessions)
    logger.info("TomeSync: session queued for retry, pending:", #self.pending_sessions)
    return false
end

-- Position PUT that remembers the write when the server cannot be reached,
-- so an offline stretch still has a position per book to hand over in the
-- sync code. Latest write per book only. An entry is dropped by the next
-- successful PUT for that book (the device caught up on its own) or when a
-- code carrying it is marked scanned. Positions are deliberately NOT
-- re-flushed on reconnect: the server is last-write-wins for positions, and
-- a stale device position must not overwrite what the phone did meanwhile.
-- Tome answered a position for `sent` on another book: the record it had
-- made for a file it did not have was replaced by the library book. Every
-- file kept under the old id moves to the new one, so later requests
-- (status, highlights, metadata) name the real book.
function TomeSync:_followMovedBook(sent, now)
    sent, now = tonumber(sent), tonumber(now)
    if not sent or not now or sent == now then return end
    local changed = false
    for path, id in pairs(self.book_map) do
        if tonumber(id) == sent then
            self.book_map[path] = now
            changed = true
        end
    end
    if changed then self:_saveState("tomesync_book_map", self.book_map) end
    if tonumber(self.book_id) == sent then self.book_id = now end
    self:_noteNoFile(sent, false)
    logger.info("TomeSync: book", sent, "is now", now)
end

function TomeSync:_putPosition(book_id, progress, pct, dev)
    local ok, resp, code = pcall(apiRequest, "PUT", "/tome-sync/position/" .. book_id, {{
        progress = progress, percentage = pct, device = dev,
    }})
    local key = tostring(book_id)
    if ok and resp and type(code) == "number" and code < 300 then
        if type(resp) == "table" then
            self:_followMovedBook(book_id, resp.book_id)
            self:_noteNoFile(resp.book_id, resp.no_file)
        end
        if self.pending_positions[key] ~= nil then
            self.pending_positions[key] = nil
            self:_saveState("tomesync_pending_positions", self.pending_positions)
        end
        return true
    end
    -- Only transport failures (offline, backoff, timeout) and server errors
    -- are worth carrying; a 4xx (book gone, key revoked) would never succeed.
    if type(code) == "number" and code < 500 then return false end
    self.pending_positions[key] = {{ pc = pct, xp = progress, t = os.time() }}
    self:_saveState("tomesync_pending_positions", self.pending_positions)
    return false
end

-- ── Sync code (QR hand-off from an offline device) ──────────────────────────
-- Everything queued while offline (sessions, positions, ratings) rendered as
-- QR pages for a phone to scan and post to Tome. Format and write rules live
-- in backend/services/sync_code.py; the phone only reads the page header and
-- the server decodes. "Scanned" moves a watermark so the next code carries
-- only newer items; the queues themselves are untouched and still flush over
-- WiFi, where the server dedups them.
-- base64 chars per page. With medium error correction this lands around QR
-- version 17 (85 modules): big modules for a phone camera on e-ink, and a
-- quarter of the symbol can be unreadable before a page fails.
local SYNC_CODE_CHUNK = 480
local SYNC_CODE_EC_LEVEL = 2  -- luaqrcode: 1 = L, 2 = M, 3 = Q, 4 = H

local function daysFromCivil(y, m, d)
    if m <= 2 then y = y - 1 end
    local era = math.floor(y / 400)
    local yoe = y - era * 400
    local mp = (m + 9) % 12
    local doy = math.floor((153 * mp + 2) / 5) + d - 1
    local doe = yoe * 365 + math.floor(yoe / 4) - math.floor(yoe / 100) + doy
    return era * 146097 + doe - 719468
end

-- "2026-09-24T13:05:00Z" -> epoch seconds. Queued sessions store ISO strings
-- (what the session endpoint takes); the code carries epochs to stay small.
local function isoUtcToEpoch(str)
    if type(str) ~= "string" then return nil end
    local y, mo, d, h, mi, se = str:match("^(%d+)%-(%d+)%-(%d+)T(%d+):(%d+):(%d+)")
    if not y then return nil end
    return daysFromCivil(tonumber(y), tonumber(mo), tonumber(d)) * 86400
        + tonumber(h) * 3600 + tonumber(mi) * 60 + tonumber(se)
end

-- include_live: add the open book's live position (the code wants it; the
-- menu count does not, it would read "(1)" whenever a book is open).
function TomeSync:_syncCodeItems(include_live)
    local mark = self.state:readSetting("tomesync_scan_mark") or 0
    local sessions, positions, ratings = {{}}, {{}}, {{}}
    for _, s in ipairs(self.pending_sessions) do
        -- The start epoch comes from the dedup key, so the server rebuilds the
        -- exact "book-start-device" key the WiFi flush will send later.
        local st = tonumber((s.session_uuid or ""):match("^%d+%-(%d+)%-")) or isoUtcToEpoch(s.started_at)
        local en = isoUtcToEpoch(s.ended_at) or (st and s.duration_seconds and st + s.duration_seconds) or st
        if st and en > mark then
            table.insert(sessions, {{
                b = s.book_id, st = st, en = en, d = s.duration_seconds,
                ps = s.progress_start, pe = s.progress_end, pg = s.pages_turned,
            }})
        end
    end
    for key, p in pairs(self.pending_positions) do
        if (p.t or 0) > mark and tonumber(key) then
            table.insert(positions, {{ b = tonumber(key), pc = p.pc or 0, xp = p.xp, t = p.t }})
        end
    end
    -- The open book's live position, replacing any queued entry for it.
    if include_live and self.book_id and self.ui and self.ui.document then
        for i = #positions, 1, -1 do
            if positions[i].b == self.book_id then table.remove(positions, i) end
        end
        table.insert(positions, {{
            b = self.book_id, pc = self:_getCurrentPercentage(),
            xp = self:_getCurrentProgress(), t = os.time(),
        }})
    end
    for key, r in pairs(self.pending_ratings) do
        if tonumber(key) then
            table.insert(ratings, {{
                b = tonumber(key), r = r.rating or rapidjson.null, rv = r.review or rapidjson.null,
            }})
        end
    end
    return sessions, positions, ratings
end

function TomeSync:_syncCodePages()
    local sessions, positions, ratings = self:_syncCodeItems(true)
    if #sessions == 0 and #positions == 0 and #ratings == 0 then
        return nil, "empty"
    end
    local zok, zlib = pcall(require, "ffi/zlib")
    if not zok or type(zlib) ~= "table" or not zlib.zlib_compress then
        return nil, "This KOReader build cannot compress the sync code."
    end
    local now = os.time()
    local id = string.format("%08x", (now * 7919 + math.floor((os.clock() * 1000) % 1000)) % 0x7fffffff)
    local payload = {{ v = 1, id = id, dev = deviceName(), t = now }}
    if #sessions  > 0 then payload.s = sessions  end
    if #positions > 0 then payload.p = positions end
    if #ratings   > 0 then payload.r = ratings   end
    local eok, json = pcall(rapidjson.encode, payload)
    if not eok or type(json) ~= "string" then return nil, "Could not encode the sync code." end
    local cok, packed = pcall(zlib.zlib_compress, json)
    if not cok or type(packed) ~= "string" then return nil, "Could not compress the sync code." end
    local b64 = (mime.b64(packed))
    local n = math.max(1, math.ceil(#b64 / SYNC_CODE_CHUNK))
    local pages = {{}}
    for i = 1, n do
        pages[i] = string.format("TSC1:%s:%d/%d:%s", id, i, n,
            b64:sub((i - 1) * SYNC_CODE_CHUNK + 1, i * SYNC_CODE_CHUNK))
    end
    return pages, nil, {{ t = now, sessions = #sessions, positions = #positions, ratings = #ratings }}
end

-- "Show sync code" ends the sitting in progress and starts a fresh one, as a
-- lid close followed by a lid open would: the reading done so far in the open
-- book becomes a queued session the code can carry, instead of staying
-- invisible until the next suspend. The later close or suspend then posts a
-- new session with a new start key, so nothing collides on the server. Same
-- steps as onSuspend minus the annotation sync (highlights are not part of
-- the code by design).
function TomeSync:_cutSittingForSyncCode()
    if not self.enabled or not self.book_id or not self.ui or not self.ui.document then return end
    local now      = os.time()
    local pct      = self:_getCurrentPercentage()
    local cfi      = self:_getCurrentProgress()
    local duration, session_end = self:_sessionTotals(now)
    local dev      = deviceName()

    self:_putPosition(self.book_id, cfi, pct, dev)
    pcall(function() self:_pushRatingOnLeave() end)

    if duration > 10 then
        self:_postSessionOrQueue({{
            book_id          = self.book_id,
            started_at       = os.date("!%Y-%m-%dT%H:%M:%SZ", self.session_start),
            ended_at         = os.date("!%Y-%m-%dT%H:%M:%SZ", session_end),
            duration_seconds = duration,
            progress_start   = self.progress_start,
            progress_end     = pct,
            pages_turned     = self.page_count,
            device           = dev,
            session_uuid     = string.format("%d-%d-%s", self.book_id, self.session_start or 0, dev),
        }})
    end

    self.session_start  = now
    self.page_count     = 0
    self.active_seconds = 0
    self.last_activity  = now
    self.progress_start = pct
    self.last_progress  = pct
end

function TomeSync:_showSyncCode()
    self:_cutSittingForSyncCode()
    local pages, err, info = self:_syncCodePages()
    if not pages then
        UIManager:show(InfoMessage:new{{
            text = err == "empty"
                and "Nothing to hand over: every session and position since the last scan has already reached Tome."
                or err,
            timeout = 5,
        }})
        return
    end
    self:_showSyncCodePage(pages, 1, info)
end

local function plural(n, word)
    return n .. " " .. word .. (n == 1 and "" or "s")
end

-- KOReader's QRWidget picks the error-correction level itself (whatever fits
-- the smallest symbol, usually L); a code read off e-ink under glass wants M.
-- Same painting as QRWidget, with the level pinned.
local function syncCodeImage(qrencode, ImageWidget, Blitbuffer, text, size)
    local ok, grid = qrencode.qrcode(text, SYNC_CODE_EC_LEVEL)
    if not ok then
        logger.warn("TomeSync: QR encode failed:", tostring(grid))
        return ImageWidget:new{{ image = Blitbuffer.new(size, size) }}
    end
    local n = #grid
    local sq = math.max(1, math.floor(size / n))
    local bb = Blitbuffer.new(sq * n, sq * n)
    bb:fill(Blitbuffer.COLOR_BLACK)
    for x, col in ipairs(grid) do
        for y, v in ipairs(col) do
            if v < 0 then bb:paintRect((x - 1) * sq, (y - 1) * sq, sq, sq, Blitbuffer.COLOR_WHITE) end
        end
    end
    return ImageWidget:new{{ image = bb, width = sq * n, height = sq * n }}
end

function TomeSync:_showSyncCodePage(pages, index, info)
    local Screen          = Device.screen
    local Blitbuffer      = require("ffi/blitbuffer")
    local CenterContainer = require("ui/widget/container/centercontainer")
    local FrameContainer  = require("ui/widget/container/framecontainer")
    local InputContainer  = require("ui/widget/container/inputcontainer")
    local VerticalGroup   = require("ui/widget/verticalgroup")
    local VerticalSpan    = require("ui/widget/verticalspan")
    local TextBoxWidget   = require("ui/widget/textboxwidget")
    local ImageWidget     = require("ui/widget/imagewidget")
    local qrencode        = require("ffi/qrencode")
    local Geom            = require("ui/geometry")
    local GestureRange    = require("ui/gesturerange")
    local Font            = require("ui/font")
    local Size            = require("ui/size")

    local n = #pages
    local screen_w, screen_h = Screen:getWidth(), Screen:getHeight()
    local text_w = math.floor(screen_w * 0.85)
    -- Leave room for the two lines above and below; the code itself is the
    -- largest square that fits so the modules stay big for the camera.
    local qr_size = math.min(screen_w - Screen:scaleBySize(40), screen_h - Screen:scaleBySize(220))
    local summary = {{}}
    if info.sessions  > 0 then table.insert(summary, plural(info.sessions, "session")) end
    if info.positions > 0 then table.insert(summary, plural(info.positions, "position")) end
    if info.ratings   > 0 then table.insert(summary, plural(info.ratings, "rating")) end
    local title = n > 1 and string.format("Sync code, page %d of %d", index, n) or "Sync code"
    local hint = index < n
        and "Scan with the Tome app or the web UI, then tap for the next page."
        or "Scan with the Tome app or the web UI, then tap."

    local body = VerticalGroup:new{{
        align = "center",
        TextBoxWidget:new{{ text = title, face = Font:getFace("tfont", 22), width = text_w, alignment = "center" }},
        TextBoxWidget:new{{ text = table.concat(summary, ", "), face = Font:getFace("cfont", 16), width = text_w, alignment = "center" }},
        VerticalSpan:new{{ width = Size.padding.large }},
        syncCodeImage(qrencode, ImageWidget, Blitbuffer, pages[index], qr_size),
        VerticalSpan:new{{ width = Size.padding.large }},
        TextBoxWidget:new{{ text = hint, face = Font:getFace("cfont", 16), width = text_w, alignment = "center" }},
    }}
    local widget = InputContainer:new{{
        modal = true,
        dimen = Geom:new{{ x = 0, y = 0, w = screen_w, h = screen_h }},
        FrameContainer:new{{
            background = Blitbuffer.COLOR_WHITE,
            bordersize = 0,
            padding = 0,
            width = screen_w,
            height = screen_h,
            CenterContainer:new{{ dimen = Geom:new{{ w = screen_w, h = screen_h }}, body }},
        }},
    }}
    local function advance()
        -- Close with a full (flashing) refresh: a partial one leaves the
        -- dense code ghosting on e-ink until the next full repaint.
        UIManager:close(widget, "full")
        if index < n then
            self:_showSyncCodePage(pages, index + 1, info)
        else
            self:_syncCodeDone(pages, info)
        end
        return true
    end
    widget.ges_events.Tap = {{ GestureRange:new{{ ges = "tap", range = widget.dimen }} }}
    widget.onTap = advance
    if Device:hasKeys() then
        widget.key_events.AnyKeyPressed = {{ {{ Device.input.group.Any }} }}
        widget.onAnyKeyPressed = advance
    end
    -- Full refresh: a partial one leaves the page behind ghosting through the
    -- code, and a camera reads ghosting as modules.
    UIManager:show(widget, "full")
end

function TomeSync:_syncCodeDone(pages, info)
    local dialog
    dialog = ButtonDialog:new{{
        title = "Did the phone confirm the scan?\\n\\n"
             .. "Scanned: the next code only carries what is new. Everything "
             .. "stays queued for the next WiFi sync either way; Tome ignores "
             .. "what it has already seen.",
        buttons = {{
            {{
                {{ text = "Show again", callback = function()
                    UIManager:close(dialog)
                    self:_showSyncCodePage(pages, 1, info)
                end }},
                {{ text = "Later", callback = function() UIManager:close(dialog) end }},
            }},
            {{
                {{ text = "Scanned", callback = function()
                    UIManager:close(dialog, "full")
                    self:_markSyncCodeScanned(info.t)
                end }},
            }},
        }},
    }}
    UIManager:show(dialog)
end

function TomeSync:_markSyncCodeScanned(t)
    self:_saveState("tomesync_scan_mark", t)
    -- Positions carried by that code are done with. Sessions stay for the
    -- WiFi flush, which the server turns into a no-op.
    local kept = {{}}
    for key, p in pairs(self.pending_positions) do
        if (p.t or 0) > t then kept[key] = p end
    end
    self.pending_positions = kept
    self:_saveState("tomesync_pending_positions", kept)
    UIManager:show(InfoMessage:new{{
        text = "Marked as scanned. The next code only carries newer reading.",
        timeout = 3,
    }})
end

function TomeSync:_flushPendingSessions()
    if #self.pending_sessions == 0 then return end
    if not NetworkMgr:isConnected() then return end

    local remaining = {{}}
    for _, session in ipairs(self.pending_sessions) do
        local ok, result, code = pcall(apiRequest, "POST", "/tome-sync/session", session)
        if not ok or not result or (type(code) == "number" and code >= 300) then
            table.insert(remaining, session)
        end
    end

    self.pending_sessions = remaining
    self:_saveState("tomesync_pending_sessions", remaining)
    if #remaining == 0 then
        logger.info("TomeSync: all pending sessions flushed")
    else
        logger.info("TomeSync:", #remaining, "sessions still pending")
    end
end

function TomeSync:onCloseDocument()
    UIManager:unschedule(self._heartbeat_task)
    self._heartbeat_armed = false
    BedtimeCard.onLeave(self, true)
    if not self.enabled or not self.book_id then return end

    local pct      = self:_getCurrentPercentage()
    local cfi      = self:_getCurrentProgress()
    local duration, session_end = self:_sessionTotals(os.time())
    local dev      = deviceName()

    self:_putPosition(self.book_id, cfi, pct, dev)

    -- Flush + merge highlights/notes before the book closes.
    pcall(function() self:_syncAnnotations() end)
    -- Push a rating the reader set this session up to Tome before we drop book_id.
    pcall(function() self:_pushRatingOnLeave() end)

    if duration > 10 then
        -- Queued on failure like the suspend path: closing a book while
        -- offline used to drop the session on the floor.
        self:_postSessionOrQueue({{
            book_id          = self.book_id,
            started_at       = os.date("!%Y-%m-%dT%H:%M:%SZ", self.session_start),
            ended_at         = os.date("!%Y-%m-%dT%H:%M:%SZ", session_end),
            duration_seconds = duration,
            progress_start   = self.progress_start,
            progress_end     = pct,
            pages_turned     = self.page_count,
            device           = dev,
            session_uuid     = string.format("%d-%d-%s", self.book_id, self.session_start or 0, dev),
        }})
    end
    BedtimeCard.flush(self)

    self.book_id        = nil
    self.session_start  = nil
    self.page_count     = 0
    self.active_seconds = 0
    self.last_activity  = nil
    self.progress_start = nil
    self.last_progress  = nil
    last_session_init.book_id = nil
end

-- ── Helpers ──────────────────────────────────────────────────────────────────

-- A book Tome does not have is asked about again only after this long (or
-- when WiFi reconnects); the lookup blocks the UI thread, so asking on every
-- page turn made each turn wait on the server.
local RESOLVE_RETRY = 300

-- True while the server's last answer for this file was "not found".
function TomeSync:_resolveMissFresh(file)
    local miss = self._resolve_miss
    return miss ~= nil and miss.file == file
        and (os.time() - miss.at) < RESOLVE_RETRY
end

-- A book Tome does not have gets an entry there without the file, so its
-- reading syncs like any other book (tomesync_add_unknown_books, on unless
-- switched off). Asked for only after this many page turns, or by "Sync
-- now": a file that was only opened and closed makes no entry.
-- Fields of the class, not locals: the handlers further up use them, and the
-- chunk is close to Lua's limit of 200 locals.
TomeSync.ADD_AFTER_TURNS = 3
-- Set when the server answered that it has no such route (a Tome from before
-- this build); the plugin then stops asking until KOReader restarts.
TomeSync.add_unsupported = false

function TomeSync:_addUnknownBooks()
    return G_reader_settings:nilOrTrue("tomesync_add_unknown_books")
        and not TomeSync.add_unsupported
end

-- Whether Tome holds no file for this book, as a resolve or position answer
-- says. nil (a Tome from before build 60) says nothing and changes nothing.
function TomeSync:_noteNoFile(book_id, no_file)
    if type(no_file) ~= "boolean" or not book_id then return end
    self.no_file = self.no_file or {{}}
    local key = tostring(book_id)
    if (self.no_file[key] or false) == no_file then return end
    self.no_file[key] = no_file or nil
    self:_saveState("tomesync_no_file", self.no_file)
end

-- What KOReader read from the open file, for the entry Tome makes.
function TomeSync:_deviceMetadata()
    local out = {{}}
    pcall(function()
        local p = self.ui.doc_props
        if type(p) ~= "table" then p = self.ui.document:getProps() end
        if type(p) ~= "table" then return end
        local function text(v)
            if type(v) ~= "string" then return nil end
            v = v:gsub("^%s+", ""):gsub("%s+$", "")
            if v == "" then return nil end
            return v
        end
        out.title   = text(p.title)
        out.authors = text(p.authors)
        out.series  = text(p.series)
        if type(p.series_index) == "number" and p.series_index == p.series_index then
            out.series_index = p.series_index
        end
        local ids = text(p.identifiers)
        if ids then
            out.isbn = ids:match("[Ii][Ss][Bb][Nn][:%s]*([%dXx][%dXx%-]+)")
        end
    end)
    return out
end

-- add: when Tome has no book for the file, ask it to make an entry from the
-- file's own metadata (POST), instead of only looking it up (GET).
function TomeSync:_tryResolve(add)
    local doc = self.ui and self.ui.document
    if not doc then return end
    add = add and self:_addUnknownBooks() or false
    local filename = doc.file:match("([^/]+)$") or doc.file
    -- KOReader's own file identity, computed FRESH from the file (~12KB of
    -- reads). The sidecar's partial_md5_checksum is only a fallback: metadata
    -- archive restores can inherit it from ANOTHER copy of the book, so it is
    -- not a reliable hash of these bytes (observed in emulator testing). The
    -- server matches against the hashes recorded when it scanned or served
    -- the artifact; the filename heuristics remain as final fallback.
    local mok, md5 = pcall(function() return require("util").partialMD5(doc.file) end)
    if not mok or type(md5) ~= "string" then
        md5 = self.ui.doc_settings and self.ui.doc_settings:readSetting("partial_md5_checksum")
    end
    logger.info("TomeSync: resolving filename:", filename)
    local rok, result, rcode
    if add then
        local body = {{ filename = filename, ko_md5 = md5 }}
        local meta = self:_deviceMetadata()
        if next(meta) ~= nil then body.metadata = meta end
        rok, result, rcode = pcall(apiRequest, "POST", "/tome-sync/resolve", body)
    else
        rok, result, rcode = pcall(apiRequest, "GET",
            "/tome-sync/resolve?filename=" .. urlEncode(filename)
            .. (md5 and ("&ko_md5=" .. urlEncode(md5)) or ""))
    end
    if rok and result and type(rcode) == "number" and rcode == 200 and result.book_id then
        self.book_id = result.book_id
        self.book_map[doc.file] = self.book_id
        self:_saveState("tomesync_book_map", self.book_map)
        -- "device_book" is how a Tome from before build 60 says the same.
        self:_noteNoFile(self.book_id,
            result.no_file == true or result.method == "device_book")
        logger.info("TomeSync: resolved to book_id", self.book_id, result.method or "")
        self._resolve_miss = nil
    else
        logger.dbg("TomeSync: could not resolve", filename)
        -- A Tome from before this build has the lookup but not the POST.
        if add and rok and rcode == 405 then
            TomeSync.add_unsupported = true
            logger.info("TomeSync: this server cannot add books from the device")
        end
        -- Only a real answer counts as a miss; offline / back-off / no
        -- answer is already throttled by the network layer. "added" records
        -- that Tome was also asked to make the entry, so the page-turn path
        -- asks for that once and then waits like any other miss.
        if rok and type(rcode) == "number" then
            local was = self._resolve_miss
            self._resolve_miss = {{
                file  = doc.file,
                at    = os.time(),
                added = add or (was ~= nil and was.file == doc.file and was.added) or false,
            }}
        end
    end
end

function TomeSync:_initSession()
    if self.book_id == last_session_init.book_id
            and (os.time() - last_session_init.at) < 5 then
        logger.dbg("TomeSync: duplicate session init skipped, id =", self.book_id)
        return
    end
    last_session_init.book_id = self.book_id
    last_session_init.at = os.time()

    logger.dbg("TomeSync: book opened, id =", self.book_id)
    self.session_start  = os.time()
    self.page_count     = 0
    self.active_seconds = 0
    self.last_activity  = self.session_start
    -- The device position is the baseline until (and unless) the server's
    -- answer moves it; the pull itself runs once the book is on screen.
    self.progress_start = self:_getCurrentPercentage()
    self.last_progress  = self.progress_start

    local book_id = self.book_id
    UIManager:scheduleIn(0.5, function()
        pcall(function() self:_pullPositionAtOpen(book_id) end)
    end)
end

-- Book-open position pull, scheduled by _initSession so the open never waits
-- on the network (issue #249: a dead server used to hold the book closed for
-- the full connect timeout).
function TomeSync:_pullPositionAtOpen(book_id)
    if self.book_id ~= book_id or not (self.ui and self.ui.document) then return end
    local ok, pos, code = pcall(apiRequest, "GET", "/tome-sync/position/" .. book_id)
    if self.book_id ~= book_id or not (self.ui and self.ui.document) then return end
    if ok and pos and code == 200 then
        self:_noteNoFile(book_id, pos.no_file)
        local server_pct = pos.percentage or 0
        local local_pct  = self:_getCurrentPercentage()
        -- Pull-conflict strategy (like stock kosync): forward and backward
        -- pulls each get prompt / silent / never. Defaults keep the historic
        -- behavior: forward silent, backward never.
        local mode = nil
        if server_pct > (local_pct + 0.01) and server_pct < 0.99 then
            mode = G_reader_settings:readSetting("tomesync_pull_forward") or "silent"
        elseif server_pct < (local_pct - 0.01) and server_pct > 0.01 then
            mode = G_reader_settings:readSetting("tomesync_pull_backward") or "never"
        end
        if mode == "silent" then
            self.progress_start = server_pct
            self.last_progress  = server_pct
            -- Must be a toast (Notification), not an InfoMessage: this shows
            -- right when Profiles auto-exec ("on book opening") dispatches its
            -- actions, and UIManager:sendEvent drops events at the topmost
            -- non-toast window — an InfoMessage here silently eats the user's
            -- layout profile (font size, margins, columns).
            UIManager:show(Notification:new{{
                text = string.format(
                    "TomeSync: Server at %.0f%% (device: %.0f%%).",
                    server_pct * 100, local_pct * 100
                ),
                timeout = 3,
            }})
            self:_gotoServerPosition(pos, server_pct)
        elseif mode == "prompt" then
            -- Deferred: a ConfirmBox is a non-toast window, and showing one at
            -- open time would eat the Profiles auto-exec dispatch exactly like
            -- the InfoMessage bug above. 1.5s lets the open settle first.
            UIManager:scheduleIn(1.5, function()
                if not self.ui or not self.ui.document then return end
                UIManager:show(ConfirmBox:new{{
                    text = string.format(
                        "TomeSync: Server position is at %.0f%% (this device: %.0f%%).\\nJump there?",
                        server_pct * 100, local_pct * 100
                    ),
                    ok_text = "Jump",
                    ok_callback = function()
                        self.progress_start = server_pct
                        self:_gotoServerPosition(pos, server_pct)
                    end,
                }})
            end)
        end
        -- Otherwise the open-time baseline set by _initSession stands.
    end
end

function TomeSync:_gotoServerPosition(pos, server_pct)
    if not (self.ui and self.ui.rolling) then return end
    if type(pos.progress) == "string" and pos.progress:sub(1, 1) == "/" then
        pcall(function()
            self.ui.rolling:onGotoXPointer(pos.progress, pos.progress)
        end)
    else
        -- Not a crengine xpointer (e.g. the web reader stores a
        -- foliate epubcfi here) — onGotoXPointer with it lands on
        -- page 1, so jump by percentage instead.
        pcall(function()
            self.ui.rolling:onGotoPercent(server_pct * 100)
        end)
    end
end

function TomeSync:_getCurrentPercentage()
    if not self.ui or not self.ui.document then return 0 end
    local ok, result = pcall(function()
        if self.ui.document.info.has_pages then
            return self.ui.paging:getLastPercent()
        else
            return self.ui.rolling:getLastPercent()
        end
    end)
    return (ok and result) or 0
end

function TomeSync:_getCurrentProgress()
    if not self.ui or not self.ui.document then return nil end
    local ok, result = pcall(function()
        if self.ui.document.info.has_pages then
            return tostring(self.ui.paging:getLastProgress())
        else
            return self.ui.rolling:getLastProgress()
        end
    end)
    return ok and result or nil
end

function TomeSync:_pushPosition()
    local pct = self:_getCurrentPercentage()
    self.last_progress = pct
    self:_putPosition(self.book_id, self:_getCurrentProgress(), pct, deviceName())
end

-- "Sync now" position sync (issue #175): pull first, then push. This was
-- push-only, so a device that was behind overwrote newer progress from
-- another device on the server. The pull reuses the same conflict strategy
-- as book open (forward silent/prompt, backward never, by default); the push
-- is deferred until the pull has settled — including through the prompt — so
-- the final server state reflects the outcome.
function TomeSync:_syncPositionNow()
    local ok, pos, code = pcall(apiRequest, "GET", "/tome-sync/position/" .. self.book_id)
    if ok and pos and code == 200 then
        self:_noteNoFile(self.book_id, pos.no_file)
        local server_pct = pos.percentage or 0
        local local_pct  = self:_getCurrentPercentage()
        -- Shifts the session's start by the jump so the jumped-over range is
        -- not credited as reading (progress made before the jump stays counted).
        local function shiftSessionStart()
            if self.progress_start then
                self.progress_start = math.max(0, math.min(1,
                    self.progress_start + (server_pct - local_pct)))
            end
        end
        local mode = nil
        if server_pct > (local_pct + 0.01) and server_pct < 0.99 then
            mode = G_reader_settings:readSetting("tomesync_pull_forward") or "silent"
        elseif server_pct < (local_pct - 0.01) and server_pct > 0.01 then
            mode = G_reader_settings:readSetting("tomesync_pull_backward") or "never"
        end
        if mode == "silent" then
            shiftSessionStart()
            self:_gotoServerPosition(pos, server_pct)
            self:_pushPosition()
            return
        elseif mode == "prompt" then
            -- Menu context, book already open — no Profiles auto-exec dispatch
            -- to protect here, unlike the open-time prompt.
            UIManager:show(ConfirmBox:new{{
                text = string.format(
                    "TomeSync: Server position is at %.0f%% (this device: %.0f%%).\\nJump there?",
                    server_pct * 100, local_pct * 100
                ),
                ok_text = "Jump",
                ok_callback = function()
                    shiftSessionStart()
                    self:_gotoServerPosition(pos, server_pct)
                    self:_pushPosition()
                end,
                cancel_callback = function()
                    -- Explicit keep-local: the device wins, last-write-wins.
                    self:_pushPosition()
                end,
            }})
            return
        end
    end
    self:_pushPosition()
end

-- TOMESYNC_UPLOAD_BEGIN
-- ── Upload the open book (build 60) ──────────────────────────────────────────
-- For a book Tome only has an entry for: send the file, and the entry becomes
-- a library book under the same id, so the reading stays where it is. Only
-- ever by a tap; nothing here runs from a sync, a suspend or a close.
-- Class fields, not locals: see ADD_AFTER_TURNS.

-- Set when the server has no upload route (a Tome from before this build);
-- the menu item then stays away until KOReader restarts.
TomeSync.upload_unsupported = false
-- Seconds one send or the wait for the answer may take. No total limit: a
-- large file over slow WiFi is fine as long as something moves.
TomeSync.UPLOAD_STALL = 120
TomeSync.UPLOAD_CHUNK = 65536
-- Once sending has failed, an answer is there already or never comes.
TomeSync.UPLOAD_LAST_WORD = 10

function TomeSync:_canOfferUpload()
    return not TomeSync.upload_unsupported and self.book_id ~= nil
        and self.ui ~= nil and self.ui.document ~= nil
        and (self.no_file or {{}})[tostring(self.book_id)] == true
end

function TomeSync:_uploadSay(text, timeout)
    UIManager:show(InfoMessage:new{{ text = text, timeout = timeout or 6 }})
end

function TomeSync._fmtSize(n)
    if n < 1048576 then return string.format("%d KB", math.max(1, math.floor(n / 1024 + 0.5))) end
    return string.format("%.1f MB", n / 1048576)
end

-- Why an upload could not be started or did not go through, in plain words.
-- code: an HTTP status, or the network layer's word for "no answer"; raw: the
-- body of the answer. Only Tome's own words for "no such route" mean a Tome
-- that cannot take uploads; the same status from a proxy says nothing.
function TomeSync:_uploadFailure(code, raw)
    if code == "offline" then
        return "This device is offline. Connect to WiFi and try again."
    end
    local dok, res = pcall(rapidjson.decode, raw or "")
    local detail = dok and type(res) == "table" and jstr(res.detail) or nil
    if code == 404 and detail == "Book not found" then
        return "Tome has no entry for this book any more."
    end
    if (code == 404 and detail == "Not Found")
        or (code == 405 and detail == "Method Not Allowed") then
        TomeSync.upload_unsupported = true
        return "This Tome server cannot take uploads from the reader. "
            .. "It needs a newer version of Tome."
    end
    if code == 401 then
        return "Tome did not accept this device's sign-in. Use Settings > \\"Sign in with code\\"."
    end
    if code == 404 or code == 502 or code == 503 or code == 504
        or (type(code) == "number" and code < 400) then
        return "Your Tome server did not answer as expected. Try again later."
    end
    if detail then return detail end
    if code == 413 then
        -- Tome names its own limit; without that the answer is a proxy's.
        return "The file is too large for a proxy in front of your Tome server."
    end
    if type(code) == "number" then
        return "Tome could not take the file (HTTP " .. code .. ")."
    end
    return "Your Tome server did not answer. Try again later."
end

-- Tome has the file now: keep the id it answered with for this file.
function TomeSync:_uploadSettled(book_id, now)
    self:_followMovedBook(book_id, now)
    self:_noteNoFile(book_id, false)
end

function TomeSync:_uploadBook()
    whenConnected(function()
        if not self:_canOfferUpload() then return end
        local file, book_id = self.ui.document.file, self.book_id
        local size = lfs.attributes(file, "size")
        local mok, md5 = pcall(util.partialMD5, file)
        if not size or not mok or type(md5) ~= "string" then
            self:_uploadSay("The file of this book could not be read.")
            return
        end
        local name = file:match("([^/]+)$") or file
        local rok, res, code, raw = pcall(apiRequest, "GET", "/tome-sync/upload/" .. book_id
            .. "?size=" .. string.format("%d", size) .. "&ko_md5=" .. md5
            .. "&filename=" .. urlEncode(name))
        if not rok then res, code = nil, nil end
        if type(res) ~= "table" or type(res.can_upload) ~= "boolean" then
            self:_uploadSay(self:_uploadFailure(code, raw))
            return
        end
        if res.in_library then
            self:_uploadSettled(book_id, res.book_id)
            self:_uploadSay("Tome already has this file. Your reading is on that library book.")
            return
        end
        if not res.can_upload then
            self:_uploadSay(jstr(res.message) or "Tome cannot take this file.", 8)
            return
        end
        local title = self:_deviceMetadata().title or name:gsub("%.[^.]+$", "")
        UIManager:show(ConfirmBox:new{{
            text = string.format("Upload \\"%s\\" (%s) to Tome?\\n\\n"
                .. "It becomes a book in your Tome library. KOReader waits "
                .. "until the upload is done.", title, TomeSync._fmtSize(size))
                .. (res.shared == true
                    and "\\n\\nEveryone on this Tome server will be able to see it." or ""),
            ok_text = "Upload",
            ok_callback = function()
                -- After the box has closed; the upload holds the screen.
                UIManager:scheduleIn(0.2, function()
                    local why_not = self:_uploadOvertaken(file, book_id)
                    if why_not then
                        self:_uploadSay(why_not)
                        return
                    end
                    self:_uploadSend(file, title, book_id,
                        "?filename=" .. urlEncode(name) .. "&ko_md5=" .. md5)
                end)
            end,
        }})
    end)
end

-- The question can stay on the screen while the reader moves on. Why the file
-- it was asked for is not sent any more, or nil to go ahead. Each opened book
-- has a plugin instance of its own, so what is open now is KOReader's to say:
-- with tracking paused this instance keeps its book_id when its book closes.
function TomeSync:_uploadOvertaken(file, book_id)
    local reader = package.loaded["apps/reader/readerui"]
    local ui = reader and reader.instance
    local open_file = ui and ui.document and ui.document.file
    if not open_file then
        return "Nothing was uploaded: the book is not open any more."
    end
    if open_file ~= file then
        return "Nothing was uploaded: another book is open now."
    end
    if self.book_id and (self.book_id ~= book_id
            or not (self.no_file or {{}})[tostring(book_id)]) then
        return "Tome has this book in your library now. Nothing needed to be uploaded."
    end
    if not self.book_id or ui ~= self.ui then
        return "Nothing was uploaded: the book was closed in the meantime."
    end
end

-- A proxy that refuses a large file answers and hangs up while the file is
-- still on its way. http.request stops at the send that fails and never reads
-- the answer, so the reader would only see a broken connection. This makes the
-- socket http.request would make for this address, with one difference: a send
-- that fails is noted in keep.failed and passed off as done, and http.request
-- goes on to read the answer that is waiting. keep.status is the status line
-- as it came, should the rest of the answer be cut off. For the upload only.
-- nil (http.request then uses its own socket) when the network library is not
-- the one KOReader has today.
function TomeSync._uploadSocket(address, keep)
    local scheme = (http.PROXY or address):match("^(%a+):")
    local kind = type(http.schemes) == "table" and http.schemes[(scheme or ""):lower()]
    if type(kind) ~= "table" or type(kind.create) ~= "function" then return nil end
    local cok, create = pcall(kind.create, {{}})
    if not cok or type(create) ~= "function" then return nil end
    return function()
        local sock, err = create()
        if not sock then return nil, err end
        keep.sock = sock
        local own = {{}}
        function own.send(_, data, ...)
            if keep.failed then return #data end
            local n, serr, last = sock:send(data, ...)
            if n then return n, serr, last end
            keep.failed = serr or "closed"
            pcall(function() sock:settimeout(TomeSync.UPLOAD_LAST_WORD) end)
            return #data
        end
        function own.receive(_, ...)
            local data, rerr, part = sock:receive(...)
            if not keep.status and type(data) == "string" then
                keep.status = tonumber(data:match("^HTTP/%d%.%d ([2-5]%d%d)"))
            end
            return data, rerr, part
        end
        return setmetatable(own, {{ __index = function(_, name)
            local v = sock[name]
            if type(v) ~= "function" then return v end
            return function(_, ...) return v(sock, ...) end
        end }})
    end
end

function TomeSync:_uploadSend(file, title, book_id, query)
    local fh = io.open(file, "rb")
    local total = fh and fh:seek("end")
    if not total then
        if fh then fh:close() end
        self:_uploadSay("The file of this book could not be read.")
        return
    end
    fh:seek("set", 0)

    local notice
    local function show(line)
        if notice then UIManager:close(notice) end
        notice = InfoMessage:new{{
            text = string.format("Uploading to Tome\\n%s\\n\\n%s", title, line),
        }}
        UIManager:show(notice)
        UIManager:forceRePaint()
    end
    show("0% of " .. TomeSync._fmtSize(total))

    -- One piece of the file at a time; the notice moves at most every 5%, so
    -- e-ink is not flooded and a slow link still shows it is alive.
    local sent, step, all_sent = 0, 0, false
    local keep = {{}}
    local function source()
        if keep.failed then return nil end
        local chunk = fh:read(TomeSync.UPLOAD_CHUNK)
        if not chunk then
            all_sent = sent >= total
            pcall(show, "Sent. Tome is adding the book...")
            return nil
        end
        local now = math.floor(sent * 20 / total)
        if now ~= step then
            step = now
            pcall(show, string.format("%d%% of %s", now * 5, TomeSync._fmtSize(total)))
        end
        sent = sent + #chunk
        return chunk
    end

    -- Not through serverRequest: the address that just answered the question
    -- is the one to use, a file is not sent twice, and an upload that broke
    -- off must not make the next syncs back off.
    local answer = {{}}
    local address = serverURL() .. "/api/tome-sync/upload/" .. book_id .. query
    local request = {{
        url     = address,
        method  = "POST",
        create  = TomeSync._uploadSocket(address, keep),
        headers = {{
            ["Authorization"]  = "Bearer " .. apiKey(),
            ["Content-Type"]   = "application/octet-stream",
            ["Accept"]         = "application/json",
            ["Content-Length"] = string.format("%d", total),
        }},
        source  = source,
        sink    = ltn12.sink.table(answer),
    }}
    socketutil:set_timeout(TomeSync.UPLOAD_STALL, -1)
    local rok, ok, code = pcall(http.request, request)
    socketutil:reset_timeout()
    fh:close()
    if keep.sock then
        -- Closed already unless something raised; an https socket that never
        -- got through its handshake can only be closed by its inner one.
        if not pcall(function() keep.sock:close() end) then
            pcall(function() keep.sock.sock:close() end)
        end
    end
    if not (rok and ok) and keep.status then
        rok, ok, code = true, 1, keep.status
    end
    if notice then UIManager:close(notice) end

    local raw = table.concat(answer)
    local jok, res = pcall(rapidjson.decode, raw)
    if not jok or type(res) ~= "table" then res = {{}} end
    if rok and ok and code == 200 and res.book_id then
        self:_uploadSettled(book_id, res.book_id)
        logger.info("TomeSync: uploaded book", book_id, tostring(res.result))
        self:_uploadSay("Uploaded. It is in your Tome library now.")
        return
    end
    logger.warn("TomeSync: upload failed:", tostring(ok), tostring(code), tostring(keep.failed))
    if rok and ok then
        self:_uploadSay(self:_uploadFailure(code, raw), 8)
    elseif all_sent then
        -- Tome has every byte and may be adding the book at this moment.
        self:_uploadSay("The file was sent, but Tome has not answered yet. "
            .. "Look in your Tome library in a moment before you try again.", 10)
    else
        self:_uploadSay("The upload did not finish: the connection to Tome broke off. "
            .. "If this keeps happening with a large file, a proxy in front of Tome "
            .. "may limit the upload size.", 10)
    end
end
-- TOMESYNC_UPLOAD_END

-- ── Rating sync (bidirectional, per open book) ───────────────────────────────
-- KOReader's native Book status screen stores a 1–5 star rating + a free-text
-- review in the per-book sidecar under `summary` (`rating` / `note`). Tome holds
-- the same per-user rating/review on UserBookStatus. We mirror both directions
-- using a saved baseline to tell which side changed since the last reconcile:
--   only device changed  -> push device → Tome
--   only Tome changed     -> write Tome → device sidecar
--   both changed (tie)    -> Tome wins (single source of truth)
-- `summary.status` (reading/complete/abandoned) is left untouched here — the
-- status sync (build 54, "Status sync" section) owns it.
--
-- Half-stars (build 31): Tome ratings can be 4.5 etc.; KOReader's sidecar is
-- whole-star, so a pulled half-star is rounded to the NEAREST star for the
-- device (halves round up: 4.5 → 5). The baseline
-- therefore keeps TWO values per book — `remote` (Tome's exact value) and
-- `device` (what we wrote to the sidecar) — so the rounded copy is never
-- mistaken for a local edit and pushed back (which would destroy the half-star
-- server-side). Old single-value baselines ({{rating=...}}) migrate on read.

local function ratingBase(tbl, key)
    local base = tbl[key] or {{}}
    if base.rating ~= nil and base.remote == nil and base.device == nil then
        base.remote, base.device = base.rating, base.rating
        base.rating = nil
    end
    return base
end

local function deviceStars(rating)
    -- Sidecar value for a (possibly half-star) Tome rating: nearest whole
    -- star, halves rounding UP (4.5 → 5).
    if type(rating) ~= "number" then return rating end
    return math.floor(rating + 0.5)
end

-- Read the live sidecar summary's rating/review for the open book.
function TomeSync:_localRating()
    local ds = self.ui and self.ui.doc_settings
    if not ds then return nil end
    local summary = ds:readSetting("summary") or {{}}
    return {{ rating = summary.rating, review = summary.note }}, summary
end

-- Reconcile on open: pull Tome's rating into the device sidecar, or push a
-- device rating that hasn't reached Tome yet (e.g. set last session, offline).
function TomeSync:_pullRatingAtOpen()
    if not self.enabled or not self.book_id then return end
    local loc = self:_localRating()
    if not loc then return end

    local ok, status, code = pcall(apiRequest, "GET", "/tome-sync/rating/" .. self.book_id)
    if not ok or not status or code ~= 200 then return end
    local remote_rating = jval(status.rating)
    local remote_review = jval(status.review)

    local key  = tostring(self.book_id)
    local base = ratingBase(self.rating_baseline, key)
    -- Local edits compare against what we last WROTE to the sidecar (whole
    -- stars); remote changes compare against Tome's exact value. A pulled 4.5
    -- rounded to 4 on the device is neither.
    local local_changed  = (loc.rating ~= base.device) or (loc.review ~= base.review)
    local remote_changed = (remote_rating ~= base.remote) or (remote_review ~= base.review)

    if remote_changed then
        -- Tome changed (and, on a both-changed tie, Tome wins): write the sidecar.
        local device_rating = deviceStars(remote_rating)
        local _, summary = self:_localRating()
        summary.rating   = device_rating
        summary.note     = remote_review
        summary.modified = os.date("%Y-%m-%d")
        self.ui.doc_settings:saveSetting("summary", summary)
        if type(device_rating) == "number" then
            pcall(function()
                require("ui/widget/booklist")
                    .setBookInfoCacheProperty(self.ui.document.file, "rating", device_rating)
            end)
        end
        base.remote, base.device, base.review = remote_rating, device_rating, remote_review
        self.rating_baseline[key] = base
        self:_saveState("tomesync_rating_baseline", self.rating_baseline)
        -- Tome's value supersedes any device rating still queued for this book.
        if self.pending_ratings[key] ~= nil then
            self.pending_ratings[key] = nil
            self:_saveState("tomesync_pending_ratings", self.pending_ratings)
        end
        logger.info("TomeSync: applied Tome rating to device for book", self.book_id)
    elseif local_changed then
        self:_pushRating(loc.rating, loc.review)
    end
end

-- PUT a rating/review for an arbitrary book up to Tome and advance its baseline
-- on success. Returns true on success, false otherwise (offline / server error).
-- nil must go on the wire as JSON null (an absent Lua key would be dropped from
-- the body, leaving Tome's old value in place instead of clearing it). rating is
-- always nil or 1–5, never 0, so `or` is safe.
function TomeSync:_putRating(book_id, rating, review)
    local sok, resp, code = pcall(apiRequest, "PUT",
        "/tome-sync/rating/" .. book_id,
        {{ rating = rating or rapidjson.null, review = review or rapidjson.null }})
    if not (sok and resp and type(code) == "number" and code < 300) then
        return false
    end
    local key = tostring(book_id)
    local base = ratingBase(self.rating_baseline, key)
    -- A device push is whole-star, so remote and device coincide.
    base.remote, base.device, base.review = rating, rating, review
    self.rating_baseline[key] = base
    self:_saveState("tomesync_rating_baseline", self.rating_baseline)
    return true
end

-- Push the open book's rating up to Tome. On failure, persist it to the pending
-- queue so a later flush retries it even if this book is never reopened (the
-- close-time trigger only ever fires for the book you're currently in).
function TomeSync:_pushRating(rating, review)
    if not self.book_id then return end
    local key = tostring(self.book_id)
    if self:_putRating(self.book_id, rating, review) then
        if self.pending_ratings[key] ~= nil then
            self.pending_ratings[key] = nil
            self:_saveState("tomesync_pending_ratings", self.pending_ratings)
        end
        logger.info("TomeSync: pushed device rating to Tome for book", self.book_id)
    else
        self.pending_ratings[key] = {{ rating = rating, review = review }}
        self:_saveState("tomesync_pending_ratings", self.pending_ratings)
        logger.info("TomeSync: rating queued for retry for book", self.book_id)
    end
end

-- Flush ratings that failed to send earlier (set offline, or while the server
-- was unreachable). Mirrors _flushPendingSessions; survives reboots via
-- G_reader_settings. A blind last-write-wins push, same as the close-time path.
function TomeSync:_flushPendingRatings()
    if not next(self.pending_ratings) then return end
    if not NetworkMgr:isConnected() then return end

    local remaining = {{}}
    local flushed = false
    for key, entry in pairs(self.pending_ratings) do
        if self:_putRating(key, entry.rating, entry.review) then
            flushed = true
        else
            remaining[key] = entry
        end
    end
    self.pending_ratings = remaining
    self:_saveState("tomesync_pending_ratings", remaining)
    if flushed then logger.info("TomeSync: pending ratings flushed") end
end

-- Reconcile on close/suspend: if the device rating changed during the session,
-- push it up. Tome-wins at open already settled any conflict, so a divergence
-- here is a fresh on-device edit and is safe to send.
function TomeSync:_pushRatingOnLeave()
    if not self.enabled or not self.book_id then return end
    local loc = self:_localRating()
    if not loc then return end
    local base = ratingBase(self.rating_baseline, tostring(self.book_id))
    -- Compare against what we wrote to the sidecar (whole stars): a rounded
    -- half-star pull must not read as a local edit.
    if loc.rating == base.device and loc.review == base.review then return end
    self:_pushRating(loc.rating, loc.review)
end

-- ── Annotation sync (bidirectional: KOReader <-> Tome <-> KOReader) ──────────
-- Identity is the anchor (pos0 xPointer). Edits resolve last-write-wins by
-- KOReader's modification time; deletes use server tombstones + a per-book
-- baseline so a highlight removed on one device can't be resurrected by another's
-- stale copy. All timestamps are KOReader local wall-clock strings (sortable).

local function cleanAnnotation(a)
    -- JSON null is truthy userdata in rapidjson. Keep it out of KOReader's
    -- sidecar/UI, including annotations imported by an older plugin build.
    for _, key in ipairs({{ "note", "text", "chapter", "color", "datetime",
                            "datetime_updated", "anchor_end", "highlighted_text", "pos1" }}) do
        a[key] = jval(a[key])
    end
end

local function annotMtime(a)
    return a.datetime_updated or a.datetime or ""
end

local function annotAnchor(a)
    -- pos0 is an xPointer string for EPUB (stable identity); PDF uses table
    -- positions, so fall back to the creation datetime (can't render cross-device).
    return (type(a.pos0) == "string" and a.pos0) or a.datetime
end

local function isWebAnchor(anchor)
    -- Provisional anchor of a highlight created in Tome's web reader; carries no
    -- usable position. This device "adopts" it by locating the text natively.
    return type(anchor) == "string" and anchor:sub(1, 4) == "web:"
end

function TomeSync:_annotItem(a)
    local anchor = annotAnchor(a)
    if not anchor then return nil end
    return {{
        anchor           = anchor,
        anchor_end       = (type(a.pos1) == "string" and a.pos1) or nil,
        highlighted_text = a.text,
        note             = a.note,
        chapter          = a.chapter,
        color            = a.color,
        datetime         = a.datetime,
        datetime_updated = a.datetime_updated,
    }}
end

function TomeSync:_localAnnotationMap()
    -- anchor -> {{ item = <koreader annotation>, mtime }}; nil if module unavailable
    -- (so we never sync a state we can't read).
    local ann = self.ui and self.ui.annotation
    local list = ann and ann.annotations
    if type(list) ~= "table" then return nil end
    local map = {{}}
    for _, a in ipairs(list) do
        cleanAnnotation(a)
        local anchor = annotAnchor(a)
        if anchor then
            -- Repaired foreign highlights render at a local position but keep
            -- their SERVER identity: index them under the server anchor so
            -- edits/deletes/tombstones from other devices reach them, and our
            -- own pushes never mint a duplicate identity for the same words.
            local alias = self.repair_map and self.book_id
                and self.repair_map[tostring(self.book_id) .. "|" .. anchor]
            map[(alias and alias.anchor) or anchor] = {{ item = a, mtime = annotMtime(a) }}
        end
    end
    return map
end

function TomeSync:_applyServerState(alive, tombstones)
    -- Merge the server's reconciled state into the local annotation set so this
    -- device shows highlights made on other devices, and drops ones deleted there.
    local ann = self.ui and self.ui.annotation
    if not ann or type(ann.annotations) ~= "table" then return end
    local changed = false
    local localmap = self:_localAnnotationMap() or {{}}

    -- Clamp incoming stamps to this device's clock: server-minted stamps
    -- already arrive shifted into our frame (device_time), but stamps from a
    -- third device with a fast clock can still be "in the future" here — and a
    -- future stamp stored locally would outrank every later local edit. Never
    -- store or compare a stamp ahead of now.
    local device_now = os.date("%Y-%m-%d %H:%M:%S")
    local function clampStamp(stamp)
        if type(stamp) == "string" and stamp > device_now then return device_now end
        return stamp
    end

    local pending_web = {{}}
    for _, s in ipairs(alive or {{}}) do
        cleanAnnotation(s)
        if isWebAnchor(s.anchor) then
            -- Not a real position — never addItem it; adopt it below instead.
            table.insert(pending_web, s)
        elseif s.anchor then
            s.datetime         = clampStamp(s.datetime)
            s.datetime_updated = clampStamp(s.datetime_updated)
            local L = localmap[s.anchor]
            local smtime = s.datetime_updated or s.datetime or ""
            if not L then
                -- New highlight from another device: verify it reproduces its
                -- text on THIS copy before drawing; repair or skip otherwise
                -- (paging docs reconstruct nothing — see _applyForeign).
                changed = self:_applyForeign(ann, s) or changed
            elseif smtime > L.mtime then
                -- Newer edit from elsewhere wins (note/color/text).
                L.item.text  = s.highlighted_text
                L.item.note  = s.note
                L.item.color = s.color
                L.item.datetime_updated = s.datetime_updated
                changed = true
            end
        end
    end

    for _, t in ipairs(tombstones or {{}}) do
        local map2 = self:_localAnnotationMap() or {{}}
        local L = map2[t.anchor]
        if L and L.mtime <= clampStamp(jval(t.deleted_at) or "") then
            for i = #ann.annotations, 1, -1 do
                if ann.annotations[i] == L.item then
                    table.remove(ann.annotations, i); changed = true; break
                end
            end
        end
    end

    if #pending_web > 0 then
        local adopted = self:_adoptWebAnnotations(pending_web)
        changed = changed or (adopted > 0)
    end

    if changed then
        pcall(function() self.ui:handleEvent(Event:new("AnnotationsModified", {{ nb_highlights_added = 0 }})) end)
        pcall(function() UIManager:setDirty(self.ui.dialog, "full") end)
    end
end

function TomeSync:_locateText(text, chapter)
    -- Find `text` in the open (rolling) document; when several places carry
    -- the same words prefer the hit inside `chapter`. Returns start/end
    -- xPointers or nil. Shared by web adoption and foreign-highlight repair.
    local ok, results = pcall(function()
        -- (pattern, case_insensitive, nb_context_words, max_hits, regex)
        return self.ui.document:findAllText(text, false, 2, 5, false)
    end)
    if not ok or type(results) ~= "table" then return nil end
    local hit = results[1]
    if #results > 1 and chapter then
        for _, r in ipairs(results) do
            local okc, title = pcall(function()
                local page = self.ui.document:getPageFromXPointer(r.start)
                return self.ui.toc:getTocTitleByPage(page)
            end)
            if okc and title == chapter then hit = r; break end
        end
    end
    if hit and type(hit.start) == "string" and type(hit["end"]) == "string" then
        return hit.start, hit["end"]
    end
    return nil
end

function TomeSync:_applyForeign(ann, s)
    cleanAnnotation(s)
    -- A highlight made on another device. NEVER paint it on the wrong words:
    -- verify that the anchor reproduces the highlighted text on THIS copy of
    -- the book, repair by text search when it doesn't (a different bake of the
    -- same book shifts xPointers), and skip entirely when the text can't be
    -- located. Repairs keep the SERVER identity (repair_map) so the origin
    -- device's anchor is never rewritten — no cross-device anchor ping-pong.
    local function norm(t)
        if type(t) ~= "string" then return nil end
        t = t:gsub("\194\173", "")       -- soft hyphens (U+00AD)
        t = t:gsub("%s+", " ")
        return t:match("^%s*(.-)%s*$")
    end
    local function add(p0, p1)
        return pcall(function()
            ann:addItem({{
                page = p0, pos0 = p0, pos1 = p1,
                text = s.highlighted_text, note = s.note, chapter = s.chapter,
                color = s.color, drawer = "lighten",
                datetime = s.datetime, datetime_updated = s.datetime_updated,
            }})
        end) == true
    end

    if not self.ui.rolling then
        -- Paging (PDF/CBZ) docs can't reconstruct foreign annotations at all:
        -- they need a numeric page and rect tables, which sync anchors don't
        -- carry — planting strings corrupts the annotation list and crashes
        -- the reader on repaint. They stay server-side only (skipped items
        -- never enter the local map or baseline, so nothing is resurrected
        -- or spuriously deleted).
        return false
    end

    local want = norm(s.highlighted_text)
    if s.anchor:sub(1, 5) == "/body" then
        local okx, got = pcall(function()
            return self.ui.document:getTextFromXPointers(s.anchor, s.anchor_end or s.anchor)
        end)
        if okx and (not want or norm(got) == want) then
            -- verified (or nothing to verify against): draw at the real anchor
            return add(s.anchor, s.anchor_end or s.anchor)
        end
    end

    if not want or want == "" then return false end
    local p0, p1 = self:_locateText(s.highlighted_text, s.chapter)
    if not p0 then return false end   -- unlocatable here: skip, never wrong words
    for _, a in ipairs(ann.annotations or {{}}) do
        if a.pos0 == p0 then return false end   -- already rendered by an earlier repair
    end
    if not add(p0, p1) then return false end
    self.repair_map[tostring(self.book_id) .. "|" .. p0] = {{ anchor = s.anchor, anchor_end = s.anchor_end }}
    self:_saveState("tomesync_repair_map", self.repair_map)
    logger.info("TomeSync: repaired foreign highlight to", p0)
    return true
end

function TomeSync:_adoptWebAnnotations(pending)
    -- Highlights created in Tome's web reader arrive with a provisional "web:"
    -- anchor and no position. Locate each one's text with crengine and create a
    -- NATIVE annotation (real xPointers); the next push carries adopted_from so
    -- the server retires the provisional row. Anchors are deterministic per book
    -- copy, so two devices adopting the same highlight converge on one anchor.
    -- EPUB (rolling) only — PDF positions aren't xPointer strings.
    local ann = self.ui and self.ui.annotation
    if not ann or not self.ui.rolling or not self.ui.document then return 0 end
    local adopted = 0
    -- Text-level dedupe: a passage already highlighted locally (e.g. adopted on a
    -- previous pull whose push failed) must not be adopted twice.
    local seen_text = {{}}
    for _, a in ipairs(ann.annotations or {{}}) do
        if a.text then seen_text[a.text] = true end
    end
    for _, s in ipairs(pending) do
        local text = s.highlighted_text
        if type(text) == "string" and text ~= "" and not seen_text[text] then
            local hit_start, hit_end = self:_locateText(text, s.chapter)
            if hit_start then
                local okAdd = pcall(function()
                    ann:addItem({{
                        page = hit_start, pos0 = hit_start, pos1 = hit_end,
                        text = text, note = s.note, chapter = s.chapter,
                        color = s.color, drawer = "lighten",
                        datetime = s.datetime, datetime_updated = s.datetime_updated,
                    }})
                end)
                if okAdd then
                    seen_text[text] = true
                    self.adopt_pending[hit_start] = s.anchor
                    adopted = adopted + 1
                end
            end
            -- Unlocatable text (e.g. selection spanning a page-break element):
            -- leave the provisional alone — it stays web-only, never wrong.
        end
    end
    if adopted > 0 then
        self:_saveState("tomesync_adopt_pending", self.adopt_pending)
    end
    return adopted
end

function TomeSync:_syncAnnotations()
    -- Push local changes (diff vs baseline) and pull everyone else's, in one call.
    if not self.book_id then return nil end
    local localmap = self:_localAnnotationMap()
    if not localmap then return nil end
    local bk = tostring(self.book_id)

    -- The baseline lives in the book's own sidecar, next to the annotations
    -- it describes, so one write puts both on disk and they cannot disagree.
    -- It used to live in the plugin's state file, which is written at once,
    -- while KOReader writes the sidecar later: a crash in between left a
    -- baseline that listed highlights the sidecar never got, and the next
    -- sync reported them as deleted (#360: 14 highlights from another device
    -- tombstoned, twice). A missing baseline is always safe: nothing is in
    -- it, so nothing can be reported as deleted. That also covers a fresh
    -- sidecar (book downloaded again) and the first sync after this build,
    -- which does not take over the old baseline because it may be ahead of
    -- the sidecar already.
    local ds = self.ui.doc_settings
    local stored = ds and ds:readSetting("tomesync_annot_baseline")
    if type(stored) ~= "table" then stored = nil end
    local baseline = {{}}
    for anchor, m in pairs(stored or {{}}) do
        if type(m) == "string" then baseline[anchor] = m end
    end

    -- Future-watermark guard: no local stamp may sit ahead of this device's
    -- clock. Future stamps arrive via server-minted datetimes applied before
    -- the clock-offset guard existed (or a third device's fast clock) and would
    -- outrank every later local edit until the clock catches up. Clamp the
    -- annotation AND its baseline entry to now — equal values, so no spurious
    -- re-push, and the user's next edit is strictly newer again.
    local now = os.date("%Y-%m-%d %H:%M:%S")   -- local wall-clock, matches KOReader's
    for anchor, L in pairs(localmap) do
        if L.mtime > now then
            if L.item.datetime_updated and L.item.datetime_updated > now then
                L.item.datetime_updated = now
            end
            if L.item.datetime and L.item.datetime > now then
                L.item.datetime = now
            end
            L.mtime = annotMtime(L.item)
            if baseline[anchor] ~= nil then baseline[anchor] = L.mtime end
        end
    end
    for anchor, m in pairs(baseline) do
        if m > now then baseline[anchor] = now end
    end

    local upserts, deletes = {{}}, {{}}
    for anchor, L in pairs(localmap) do
        if baseline[anchor] == nil or baseline[anchor] ~= L.mtime then
            local it = self:_annotItem(L.item)
            if it then
                if it.anchor ~= anchor then
                    -- repaired item: push under its server identity, with the
                    -- ORIGIN device's positions (ours are local rendering only)
                    local alias = self.repair_map[bk .. "|" .. it.anchor]
                    it.anchor = anchor
                    it.anchor_end = (alias and alias.anchor_end) or it.anchor_end
                end
                table.insert(upserts, it)
            end
        end
    end
    for anchor, _ in pairs(baseline) do
        if localmap[anchor] == nil then
            table.insert(deletes, {{ anchor = anchor, datetime = now }})
        end
    end

    -- device_time lets the server shift its own (web-minted) stamps into THIS
    -- device's clock frame — see the server's clock-offset guard.
    local resp = apiRequest("POST", "/tome-sync/annotations/" .. self.book_id .. "/sync",
                            {{ upserts = upserts, deletes = deletes,
                               device_time = os.date("%Y-%m-%d %H:%M:%S") }})
    if not resp then return nil end   -- offline/failed: keep baseline so we retry

    self:_applyServerState(resp.annotations, resp.tombstones)

    -- Push freshly-adopted web annotations right away (adopted_from tells the
    -- server to retire the provisional). On failure adopt_pending persists, so
    -- the next sync retries — the baseline alone would swallow the adoption.
    local adopts = {{}}
    local after1 = self:_localAnnotationMap() or {{}}
    for anchor, prov in pairs(self.adopt_pending) do
        local L = after1[anchor]
        if L then
            local it = self:_annotItem(L.item)
            if it then it.adopted_from = prov; table.insert(adopts, it) end
        else
            self.adopt_pending[anchor] = nil   -- adopted copy gone locally; drop
        end
    end
    if #adopts > 0 then
        local resp2 = apiRequest("POST", "/tome-sync/annotations/" .. self.book_id .. "/sync",
                                 {{ upserts = adopts, deletes = {{}} }})
        if resp2 then
            for _, it in ipairs(adopts) do self.adopt_pending[it.anchor] = nil end
        end
    end
    self:_saveState("tomesync_adopt_pending", self.adopt_pending)

    -- Rebuild the baseline from the post-merge local state.
    local newbase = {{}}
    local after = self:_localAnnotationMap() or {{}}
    for anchor, L in pairs(after) do newbase[anchor] = L.mtime end
    if ds then
        local moved = stored == nil
        if not moved then
            for anchor, m in pairs(newbase) do
                if stored[anchor] ~= m then moved = true; break end
            end
        end
        if not moved then
            for anchor in pairs(stored) do
                if newbase[anchor] == nil then moved = true; break end
            end
        end
        ds:saveSetting("tomesync_annot_baseline", newbase)
        -- Write the sidecar now when this sync changed anything: KOReader's
        -- own save broadcasts SaveSettings first, so the annotations and the
        -- baseline reach the disk in the same file. Without it a change sat
        -- in memory until the next auto-save or book close.
        if moved then pcall(function() self.ui:saveSettings() end) end
    end
    -- The copy older builds kept in the state file is no longer read.
    if self.annot_baseline[bk] ~= nil then
        self.annot_baseline[bk] = nil
        self:_saveState("tomesync_annot_baseline", self.annot_baseline)
    end

    -- Drop aliases whose local rendering is gone (a local delete already went
    -- out under the server identity above) so the map can't grow stale.
    local raw = {{}}
    for _, a in ipairs((self.ui.annotation and self.ui.annotation.annotations) or {{}}) do
        if type(a.pos0) == "string" then raw[a.pos0] = true end
    end
    local pruned = false
    local prefix = bk .. "|"
    for key in pairs(self.repair_map) do
        if key:sub(1, #prefix) == prefix and not raw[key:sub(#prefix + 1)] then
            self.repair_map[key] = nil; pruned = true
        end
    end
    if pruned then self:_saveState("tomesync_repair_map", self.repair_map) end
    return resp
end

function TomeSync:registerBookId(file_path, book_id)
    self.book_map[file_path] = book_id
    self:_saveState("tomesync_book_map", self.book_map)
    logger.info("TomeSync: registered book_id", book_id, "for", file_path)
end

-- ── Series download ─────────────────────────────────────────────────────────

function TomeSync:_downloadSeriesBooks(series_name, books, min_index, book_type, quiet)
    -- `quiet` suppresses the summary popups (used by the inbox, which shows its
    -- own roll-up). Returns {{downloaded, skipped, failed}} so callers can tell
    -- success (file is now on device) from failure.
    -- The server sends "__unserialized__" as the No Series sentinel. Standalone
    -- books are filed per-author (matching Tome's own library layout), so there is
    -- no single folder for the bucket — "No Series" is only a popup label.
    local is_no_series = (series_name == "__unserialized__")
    local batch_label  = is_no_series and "No Series" or series_name

    -- home_dir is the user-set library root (File Manager → long-press → "Set as HOME").
    -- Fall back to download_dir / lastdir for installs where home_dir isn't set.
    local base_dir = G_reader_settings:readSetting("home_dir")
                  or G_reader_settings:readSetting("download_dir")
                  or G_reader_settings:readSetting("lastdir")
    if not base_dir then
        UIManager:show(InfoMessage:new{{
            text = "No download directory configured.",
            timeout = 4,
        }})
        return {{ downloaded = 0, skipped = 0, failed = #books }}
    end

    -- A user template (Settings → Download location & naming) replaces the
    -- built-in layout below; empty/unset means built-in.
    local template = G_reader_settings:readSetting("tomesync_download_template") or ""

    -- Built-in layout: organize by book-type subfolder. A real series shares
    -- one folder; the No Series bucket files each book under its author
    -- (resolved per book below). Dirs are created lazily so a template run
    -- doesn't leave empty default folders behind. The type is resolved PER BOOK
    -- (book.book_type), not from the batch: the No Series bucket mixes types, so
    -- a single batch type would misfile standalone books (issue #88). The batch
    -- `book_type` is only a fallback for older servers that omit the per-book field.
    local function ensureDefaultDirs(effective_type)
        local type_dir = base_dir .. "/" .. effective_type
        lfs.mkdir(type_dir)
        local series_dir
        if not is_no_series then
            series_dir = type_dir .. "/" .. util.getSafeFilename(series_name)
            lfs.mkdir(series_dir)
        end
        return type_dir, series_dir
    end

    -- Build reverse lookup: book_id → local path (to skip already-downloaded books)
    local id_to_path = {{}}
    for path, bid in pairs(self.book_map) do
        id_to_path[bid] = path
    end

    -- Pre-compute the download queue so progress counts only real work.
    local queue = {{}}
    local skipped = 0
    -- Representative "saved to" folder for the summary popup. With per-book
    -- types the No Series bucket can span several folders, so this is just the
    -- first real destination — a sensible "look here" pointer, not the only one.
    local save_location
    for _, book in ipairs(books) do
        if min_index and type(book.series_index) == "number" and book.series_index <= min_index then
            skipped = skipped + 1
        elseif id_to_path[book.id] and lfs.attributes(id_to_path[book.id]) then
            skipped = skipped + 1
        else
            local file = pickBestFile(book.files)
            if not file then
                table.insert(queue, {{book = book, file = nil, dest = nil}})
            else
                local ext = file.format or "epub"
                -- Per-book type (server >= build 24); fall back to the batch
                -- type for older servers. This is what fixes mixed-type No
                -- Series downloads landing in the wrong folder (issue #88).
                -- Both are checked: mixed-list downloads pass the per-book
                -- value, possibly null, as the batch type (issue #259).
                local effective_type = jstr(book.book_type) or jstr(book_type) or "book"
                local dest
                if template ~= "" then
                    local rel = renderDownloadPath(template, {{
                        book_type = effective_type,
                        series    = (not is_no_series) and series_name or "",
                        volume    = type(book.series_index) == "number"
                                    and book.series_index or nil,
                        title     = book.title or "",
                        author    = type(book.author) == "string" and book.author or "",
                    }})
                    if rel then
                        dest = base_dir .. "/" .. rel .. "." .. ext
                        mkdirp(dest:match("^(.*)/[^/]+$"))
                    end
                end
                if not dest then
                    -- Built-in layout (also the fallback when a template
                    -- renders to nothing usable for this book).
                    local type_dir, series_dir = ensureDefaultDirs(effective_type)
                    local display_title
                    if type(book.series_index) == "number" then
                        local vol = book.series_index
                        if vol == math.floor(vol) then vol = math.floor(vol) end
                        display_title = "Vol. " .. tostring(vol) .. " — " .. book.title
                    else
                        display_title = book.title
                    end
                    local fname = util.getSafeFilename(display_title .. "." .. ext)
                    -- Real series → shared series_dir. No Series → per-author folder,
                    -- falling back to the type dir when the book has no author.
                    local dest_dir = series_dir
                    if is_no_series then
                        if type(book.author) == "string" and book.author ~= "" then
                            dest_dir = type_dir .. "/" .. util.getSafeFilename(book.author)
                            lfs.mkdir(dest_dir)
                        else
                            dest_dir = type_dir
                        end
                    end
                    dest = dest_dir .. "/" .. fname
                end
                if lfs.attributes(dest) then
                    skipped = skipped + 1
                else
                    save_location = save_location or dest:match("^(.*)/[^/]+$")
                    table.insert(queue, {{book = book, file = file, dest = dest}})
                end
            end
        end
    end

    if #queue == 0 then
        if not quiet then
            UIManager:show(InfoMessage:new{{
                text = string.format(
                    "%s\\n\\nNothing to download.\\nSkipped: %d",
                    batch_label, skipped
                ),
                timeout = 5,
            }})
        end
        -- Nothing queued means every book is already on disk → success.
        return {{ downloaded = 0, skipped = skipped, failed = 0 }}
    end

    -- Live progress popup — replace the message between each book.
    -- forceRePaint guarantees the widget is drawn before the blocking HTTP call.
    local progress_msg
    local function showProgress(text)
        if progress_msg then UIManager:close(progress_msg) end
        progress_msg = InfoMessage:new{{ text = text }}
        UIManager:show(progress_msg)
        UIManager:forceRePaint()
    end

    local function fmtMB(n)
        return string.format("%.1f MB", n / 1048576)
    end
    local downloaded, failed = 0, 0
    local failed_books = {{}}
    for i, item in ipairs(queue) do
        local head = string.format("%s\\n\\nDownloading %d of %d\\n%s",
                                   batch_label, i, #queue, item.book.title)
        showProgress(head)
        if not item.file then
            failed = failed + 1
            table.insert(failed_books, item.book)
        else
            local total = type(item.file.file_size) == "number" and item.file.file_size or nil
            local ok, err = downloadFile(item.book.id, item.file.id, item.dest, total,
                function(received, size)
                    if size then
                        showProgress(string.format("%s\\n%d%% of %s", head,
                            math.floor(received * 100 / size), fmtMB(size)))
                    else
                        showProgress(string.format("%s\\n%s", head, fmtMB(received)))
                    end
                end)
            if ok then
                downloaded = downloaded + 1
                self.book_map[item.dest] = item.book.id
            else
                logger.warn("TomeSync: download failed for", item.book.title, err)
                failed = failed + 1
                table.insert(failed_books, item.book)
            end
        end
    end
    if progress_msg then UIManager:close(progress_msg) end

    -- Persist book_map
    self:_saveState("tomesync_book_map", self.book_map)

    if not quiet then
        if failed > 0 and #failed_books > 0 then
            -- Offer a retry instead of a one-shot failure count: transient
            -- WiFi drops are the usual culprit and a second pass fixes them.
            UIManager:show(ConfirmBox:new{{
                text = string.format(
                    "%s\\n\\nDownloaded: %d\\nSkipped: %d\\nFailed: %d",
                    batch_label, downloaded, skipped, failed
                ),
                ok_text = "Retry failed",
                cancel_text = "Close",
                ok_callback = function()
                    self:_downloadSeriesBooks(series_name, failed_books, min_index, book_type, quiet)
                end,
            }})
        else
            UIManager:show(InfoMessage:new{{
                text = string.format(
                    "%s\\n\\nDownloaded: %d\\nSkipped: %d\\nFailed: %d\\n\\nSaved to: %s",
                    batch_label, downloaded, skipped, failed, save_location or base_dir
                ),
                timeout = 8,
            }})
            if downloaded == 1 and #queue == 1 and queue[1].dest then
                -- Single fresh download: offer to jump straight into it.
                local dest = queue[1].dest
                UIManager:show(ConfirmBox:new{{
                    text = string.format('Open "%s" now?', queue[1].book.title or "book"),
                    ok_text = "Open",
                    cancel_text = "Later",
                    ok_callback = function()
                        require("apps/reader/readerui"):showReader(dest)
                    end,
                }})
            end
        end
    end
    return {{ downloaded = downloaded, skipped = skipped, failed = failed }}
end

-- Shared drill-down list: a "Download all" row plus one row per book. Used by
-- the series browser, the author browser, and search results. Tap downloads a
-- book; hold sets its read status. `data`:
--   title        menu title
--   books        list of server book entries
--   series_name  filing default for books without their own series (optional)
--   book_type    filing fallback for older servers (optional)
--   mixed        true → prefix each row with the book's own series
--   reload       called after a status write-back to rebuild with fresh data
function TomeSync:_bookListMenu(data)
    local items = {{}}
    table.insert(items, {{
        text     = string.format("Download all (%d)", #data.books),
        callback = function() self:_downloadListBooks(data, nil) end,
    }})
    -- book_id → on-device path (same signal the download queue uses to skip)
    local id_to_path = {{}}
    for path, bid in pairs(self.book_map) do
        if lfs.attributes(path) then id_to_path[bid] = path end
    end
    for _, book in ipairs(data.books) do
        local label
        if type(book.series_index) == "number" then
            local vol = book.series_index
            if vol == math.floor(vol) then vol = math.floor(vol) end
            label = "Vol. " .. tostring(vol) .. " — " .. book.title
        else
            label = book.title
        end
        if data.mixed and type(book.series) == "string" and book.series ~= "" then
            label = book.series .. " · " .. label
        end
        if id_to_path[book.id] then
            label = label .. "  · on device"
        end
        -- Status marker (build 33): only for the non-default states.
        if book.status == "reading" or book.status == "read" then
            label = label .. "  · " .. book.status
        end
        table.insert(items, {{
            text     = label,
            book     = book,
            callback = function() self:_downloadListBooks(data, book) end,
        }})
    end

    local menu
    menu = Menu:new{{
        title       = data.title,
        item_table  = items,
        width       = Device.screen:getWidth() - 20,
        height      = Device.screen:getHeight() - 20,
    }}
    -- Hold a book row to set its read status (write-back to Tome).
    menu.onMenuHold = function(_, item)
        if item.book then
            self:_statusDialog(item.book, function()
                UIManager:close(menu)
                if data.reload then data.reload() end
            end)
        end
        return true
    end
    UIManager:show(menu)
end

-- Route one book (or the whole list) into the download machinery with the
-- right filing identity: a book with its own series files under that series;
-- a standalone files like the No Series bucket (book-type/author folders).
function TomeSync:_downloadListBooks(data, book)
    local function seriesOf(b)
        if type(b.series) == "string" and b.series ~= "" then return b.series end
        return data.series_name or "__unserialized__"
    end
    if book then
        self:_downloadSeriesBooks(seriesOf(book), {{ book }}, nil,
                                  jstr(book.book_type) or jstr(data.book_type))
        return
    end
    if data.series_name then
        -- Homogeneous list (one series / the No Series bucket): one batch.
        self:_downloadSeriesBooks(data.series_name, data.books, nil, data.book_type)
        return
    end
    -- Mixed list (author / search): file each book by its own identity, then
    -- roll the counts up into one summary.
    local downloaded, skipped, failed = 0, 0, 0
    for _, b in ipairs(data.books) do
        local r = self:_downloadSeriesBooks(seriesOf(b), {{ b }}, nil, b.book_type, true)
        downloaded = downloaded + (r.downloaded or 0)
        skipped    = skipped + (r.skipped or 0)
        failed     = failed + (r.failed or 0)
    end
    UIManager:show(InfoMessage:new{{
        text = string.format("%s\\n\\nDownloaded: %d\\nSkipped: %d\\nFailed: %d",
                             data.title or "Download", downloaded, skipped, failed),
        timeout = 6,
    }})
end

-- Hold-a-row dialog: set unread/reading/read on the server (deliberate user
-- action — unlike telemetry, which only suggests status).
function TomeSync:_statusDialog(book, on_done)
    local dialog
    local function setStatus(status)
        UIManager:close(dialog)
        whenConnected(function()
            local ok, resp, code = pcall(apiRequest, "PUT", "/tome-sync/status/" .. book.id,
                                         {{ status = status }})
            if ok and type(code) == "number" and code < 300 then
                book.status = status
                UIManager:show(Notification:new{{
                    text = string.format('"%s" marked %s.', book.title or "Book", status),
                    timeout = 2,
                }})
                if on_done then on_done() end
            else
                UIManager:show(InfoMessage:new{{
                    text = "Could not update status (" .. tostring(code) .. ").",
                    timeout = 4,
                }})
            end
        end)
    end
    dialog = ButtonDialog:new{{
        title = (book.title or "Book") .. "\\nSet read status",
        buttons = {{
            {{ {{ text = "Unread",  callback = function() setStatus("unread") end }} }},
            {{ {{ text = "Reading", callback = function() setStatus("reading") end }} }},
            {{ {{ text = "Read",    callback = function() setStatus("read") end }} }},
        }},
    }}
    UIManager:show(dialog)
end

-- Adapter kept for the series flow (name/shape unchanged for its callers).
function TomeSync:_seriesBooksMenu(data)
    local display = data.series_name
    if display == "__unserialized__" then display = "No Series" end
    self:_bookListMenu{{
        title       = display,
        books       = data.books,
        series_name = data.series_name,
        book_type   = data.book_type,
        reload      = function()
            if #data.books > 0 then self:_openSeriesBooks(data.books[1].id) end
        end,
    }}
end

-- ── Author browse axis (build 33) ────────────────────────────────────────────

function TomeSync:_authorsMenu()
    whenConnected(function() self:_authorsMenuImpl() end)
end

function TomeSync:_authorsMenuImpl()
    local ok, authors, code = pcall(apiRequest, "GET", "/tome-sync/authors")
    if not ok or type(authors) ~= "table" or (type(code) == "number" and code >= 300) then
        UIManager:show(ConfirmBox:new{{
            text = "Failed to load authors.",
            ok_text = "Retry",
            cancel_text = "Close",
            ok_callback = function() self:_authorsMenuImpl() end,
        }})
        return
    end
    local items = {{}}
    for _, a in ipairs(authors) do
        local name = a.name
        if name == "__unknown__" then name = "Unknown author" end
        table.insert(items, {{
            text = name .. " (" .. a.book_count .. ")",
            callback = function() self:_openAuthorBooks(a.name) end,
        }})
    end
    UIManager:show(Menu:new{{
        title = "Authors",
        item_table = items,
        width = Device.screen:getWidth() - 20,
        height = Device.screen:getHeight() - 20,
    }})
end

function TomeSync:_openAuthorBooks(author)
    local ok, data, code = pcall(apiRequest, "GET",
        "/tome-sync/author-books?author=" .. urlEncode(author))
    if ok and type(data) == "table" and data.books then
        local display = author
        if display == "__unknown__" then display = "Unknown author" end
        self:_bookListMenu{{
            title  = display,
            books  = data.books,
            mixed  = true,
            reload = function() self:_openAuthorBooks(author) end,
        }}
    else
        UIManager:show(ConfirmBox:new{{
            text = "Failed to load author's books.",
            ok_text = "Retry",
            cancel_text = "Close",
            ok_callback = function() self:_openAuthorBooks(author) end,
        }})
    end
    local _ = code
end

-- ── Shelves axis (build 36) ──────────────────────────────────────────────────

function TomeSync:_shelvesMenu()
    whenConnected(function() self:_shelvesMenuImpl() end)
end

function TomeSync:_shelvesMenuImpl()
    local ok, shelves, code = pcall(apiRequest, "GET", "/tome-sync/shelves")
    if not ok or type(shelves) ~= "table" or (type(code) == "number" and code >= 300) then
        UIManager:show(ConfirmBox:new{{
            text = "Failed to load shelves.",
            ok_text = "Retry",
            cancel_text = "Close",
            ok_callback = function() self:_shelvesMenuImpl() end,
        }})
        return
    end
    if #shelves == 0 then
        UIManager:show(InfoMessage:new{{
            text = "No shelves yet.\\nCreate one in the web app - any filtered view can be saved as a shelf.",
            timeout = 5,
        }})
        return
    end
    local items = {{}}
    for _, s in ipairs(shelves) do
        table.insert(items, {{
            text = s.name .. " (" .. s.book_count .. ")",
            callback = function() self:_openShelfBooks(s.id, s.name) end,
        }})
    end
    UIManager:show(Menu:new{{
        title = "Shelves",
        item_table = items,
        width = Device.screen:getWidth() - 20,
        height = Device.screen:getHeight() - 20,
    }})
end

function TomeSync:_openShelfBooks(shelf_id, shelf_name)
    local ok, data, code = pcall(apiRequest, "GET",
        "/tome-sync/shelf-books?shelf_id=" .. tostring(shelf_id))
    if ok and type(data) == "table" and data.books then
        -- Shelves mix series, so books file by their own identity on download.
        self:_bookListMenu{{
            title  = shelf_name,
            books  = data.books,
            mixed  = true,
            reload = function() self:_openShelfBooks(shelf_id, shelf_name) end,
        }}
    else
        UIManager:show(ConfirmBox:new{{
            text = "Failed to load shelf.",
            ok_text = "Retry",
            cancel_text = "Close",
            ok_callback = function() self:_openShelfBooks(shelf_id, shelf_name) end,
        }})
    end
    local _ = code
end

-- ── Search from the device (build 33) ────────────────────────────────────────

function TomeSync:_recentSearches()
    return self.state:readSetting("tomesync_recent_searches") or {{}}
end

function TomeSync:_rememberSearch(q)
    local recents = self:_recentSearches()
    for i = #recents, 1, -1 do
        if recents[i] == q then table.remove(recents, i) end
    end
    table.insert(recents, 1, q)
    while #recents > 8 do table.remove(recents) end
    self:_saveState("tomesync_recent_searches", recents)
end

function TomeSync:_searchMenu()
    -- Submit-based input (the right call on e-ink), with recent searches one
    -- tap away underneath.
    local dialog
    dialog = InputDialog:new{{
        title = "Search library",
        input_hint = "title, author, or series",
        buttons = {{{{
            {{ text = "Cancel", id = "close",
              callback = function() UIManager:close(dialog) end }},
            {{ text = "Search", is_enter_default = true,
              callback = function()
                  local q = dialog:getInputText()
                  if q and q:match("%S") then
                      UIManager:close(dialog)
                      self:_runSearch(q)
                  end
              end }},
        }}}},
    }}
    local recents = self:_recentSearches()
    if #recents > 0 then
        -- A second row of up to 3 recent queries; the full list lives in the
        -- results menu title history anyway, and 3 covers the muscle-memory case.
        local row = {{}}
        for i = 1, math.min(3, #recents) do
            local q = recents[i]
            table.insert(row, {{ text = q, callback = function()
                UIManager:close(dialog)
                self:_runSearch(q)
            end }})
        end
        table.insert(dialog.buttons, 1, row)
    end
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

function TomeSync:_runSearch(q)
    whenConnected(function()
        local ok, data, code = pcall(apiRequest, "GET",
            "/tome-sync/search?q=" .. urlEncode(q))
        if not ok or type(data) ~= "table" or not data.books
                or (type(code) == "number" and code >= 300) then
            UIManager:show(ConfirmBox:new{{
                text = "Search failed.",
                ok_text = "Retry",
                cancel_text = "Close",
                ok_callback = function() self:_runSearch(q) end,
            }})
            return
        end
        self:_rememberSearch(q)
        if #data.books == 0 then
            UIManager:show(InfoMessage:new{{
                text = 'No results for "' .. q .. '".',
                timeout = 3,
            }})
            return
        end
        local title = string.format('Search: %s (%d)', q, data.total or #data.books)
        if (data.total or 0) > #data.books then
            title = string.format('Search: %s (%d of %d)', q, #data.books, data.total)
        end
        self:_bookListMenu{{
            title  = title,
            books  = data.books,
            mixed  = true,
            reload = function() self:_runSearch(q) end,
        }}
    end)
end

function TomeSync:_browseSeriesMenu()
    whenConnected(function() self:_browseSeriesMenuImpl() end)
end

function TomeSync:_browseSeriesMenuImpl()
    if not NetworkMgr:isConnected() then
        UIManager:show(InfoMessage:new{{
            text = "WiFi not connected.",
            timeout = 3,
        }})
        return
    end

    local ok, series_list, code = pcall(apiRequest, "GET", "/tome-sync/series")
    if not ok or type(series_list) ~= "table" or (type(code) == "number" and code >= 300) then
        UIManager:show(ConfirmBox:new{{
            text = "Failed to load series list.",
            ok_text = "Retry",
            cancel_text = "Close",
            ok_callback = function() self:_browseSeriesMenuImpl() end,
        }})
        return
    end

    local items = {{}}
    -- Cross-axis entry points (build 33): search and the author axis live at
    -- the top of the browser, so standalones aren't stuck behind "No Series".
    table.insert(items, {{
        text     = "Search library…",
        callback = function() self:_searchMenu() end,
    }})
    table.insert(items, {{
        text     = "Browse by author",
        callback = function() self:_authorsMenu() end,
    }})
    table.insert(items, {{
        text      = "Shelves",
        separator = true,
        callback  = function() self:_shelvesMenu() end,
    }})
    for _, s in ipairs(series_list) do
        local name = s.name
        if name == "__unserialized__" then name = "No Series" end
        local text = name .. " (" .. s.book_count .. ")"
        -- type-check guards against JSON null, which rapidjson decodes to a
        -- truthy userdata sentinel rather than nil.
        if type(s.author) == "string" and s.author ~= "" then
            text = text .. " - " .. s.author
        end
        table.insert(items, {{
            text = text,
            callback = function()
                self:_openSeriesBooks(s.first_book_id)
            end,
        }})
    end

    local menu = Menu:new{{
        title = "Series Browser",
        item_table = items,
        width = Device.screen:getWidth() - 20,
        height = Device.screen:getHeight() - 20,
    }}
    UIManager:show(menu)
end

function TomeSync:_openSeriesBooks(first_book_id)
    -- Fetch the books in this series, then drill into a per-book list so a
    -- single title can be downloaded instead of the whole series.
    local ok2, data, code2 = pcall(apiRequest, "GET", "/tome-sync/series/" .. first_book_id)
    if ok2 and type(data) == "table" and data.books then
        self:_seriesBooksMenu(data)
    else
        UIManager:show(ConfirmBox:new{{
            text = "Failed to load series books.",
            ok_text = "Retry",
            cancel_text = "Close",
            ok_callback = function() self:_openSeriesBooks(first_book_id) end,
        }})
    end
    local _ = code2
end

function TomeSync:_downloadCurrentBookSeries(rest_only)
    if not self.book_id then
        UIManager:show(InfoMessage:new{{
            text = "No book resolved. Open a book first.",
            timeout = 3,
        }})
        return
    end

    whenConnected(function() self:_downloadCurrentBookSeriesImpl(rest_only) end)
end

function TomeSync:_downloadCurrentBookSeriesImpl(rest_only)
    local ok, data, code = pcall(apiRequest, "GET",
        "/tome-sync/series/" .. self.book_id)
    if not ok or not data or not data.books then
        UIManager:show(InfoMessage:new{{
            text = "Failed to load series (book may not belong to one).",
            timeout = 4,
        }})
        return
    end

    local min_index = nil
    if rest_only then
        -- Find current book's series_index
        for _, b in ipairs(data.books) do
            if b.id == self.book_id then
                if type(b.series_index) == "number" then
                    min_index = b.series_index
                end
                break
            end
        end
    end

    self:_downloadSeriesBooks(data.series_name, data.books, min_index, data.book_type)
end

-- ── Device inventory (build 50) ──────────────────────────────────────────────
-- Tells Tome which of its books are on this device, so the web and the app
-- can show "On <device name>" and filter by it. The list is the book map
-- (every download, inbox delivery, resolved open and sweep match lands there)
-- minus files that no longer exist, and each upload REPLACES the device's
-- list on the server: KOReader raises no event when a file is deleted, so a
-- delete is picked up by the next push. Ids only, never paths or filenames.
-- Sent on launch, resume, WiFi up, Sync now and a few seconds after the book
-- map changes; an unchanged list is re-sent at most every INVENTORY_REFRESH
-- so the server's "last synced" stays meaningful.
local INVENTORY_REFRESH = 6 * 3600

function TomeSync:_deviceBookIds()
    local seen, ids = {{}}, {{}}
    for path, id in pairs(self.book_map) do
        if type(id) == "number" and not seen[id]
                and lfs.attributes(path, "mode") == "file" then
            seen[id] = true
            table.insert(ids, id)
        end
    end
    table.sort(ids)
    return ids
end

function TomeSync:_pushDeviceBooks(force)
    if not NetworkMgr:isConnected() then return end
    local ids = self:_deviceBookIds()
    local sig = deviceName() .. "|" .. table.concat(ids, ",")
    local ok_sha, sha2 = pcall(require, "ffi/sha2")
    if ok_sha and sha2 and sha2.md5 then sig = sha2.md5(sig) end
    local last = self.state:readSetting("tomesync_inventory_sent") or {{}}
    if not force and last.sig == sig and os.time() - (last.at or 0) < INVENTORY_REFRESH then
        return
    end
    local ok, _, code = pcall(apiRequest, "PUT", "/tome-sync/device-books",
        {{ device = deviceName(), book_ids = ids, plugin_build = BUILD }})
    if ok and type(code) == "number" and code >= 200 and code < 300 then
        self.state:saveSetting("tomesync_inventory_sent", {{ sig = sig, at = os.time() }})
        self.state:flush()
        logger.dbg("TomeSync: device inventory sent,", #ids, "book(s)")
    end
end

-- Debounced: a series download saves the map once per batch, a sweep once
-- per chunk; one push a few seconds after the last change covers them all.
function TomeSync:_scheduleDeviceBooks()
    if inventory_task then UIManager:unschedule(inventory_task) end
    inventory_task = function()
        inventory_task = nil
        pcall(function() self:_pushDeviceBooks(false) end)
    end
    UIManager:scheduleIn(5, inventory_task)
end

-- ── Library sweep: adopt closed books (build 34) ─────────────────────────────
-- Walks the device library for books TomeSync has NEVER synced (pre-Tome
-- history, other launchers, sideloads), resolves them by partial-MD5 in
-- batches, and adopts each sidecar's status/rating/progress. The server fills
-- gaps only, so re-sweeping is always safe. Resumable: every book is ack-gated
-- into a ledger keyed by its sidecar's mtime — re-runs skip everything already
-- taken unless the sidecar changed since.

function TomeSync:_sweepLibrary()
    if sweep_running then
        UIManager:show(InfoMessage:new{{ text = "Library sweep already running.", timeout = 3 }})
        return
    end
    whenConnected(function() self:_sweepLibraryImpl() end)
end

function TomeSync:_sweepLibraryImpl()
    local base_dir = G_reader_settings:readSetting("home_dir")
                  or G_reader_settings:readSetting("download_dir")
                  or G_reader_settings:readSetting("lastdir")
    if not base_dir then
        UIManager:show(InfoMessage:new{{ text = "No home folder configured.", timeout = 4 }})
        return
    end
    local DocSettings = require("docsettings")
    local sweep = self.state:readSetting("tomesync_sweep") or {{}}
    sweep.done = sweep.done or {{}}

    -- Phase 1: walk — never-synced books with a sidecar whose mtime moved past
    -- the ledger. Cheap: no file is opened or hashed here.
    local candidates = {{}}
    local function walk(dir, depth)
        if depth > 10 then return end
        local ok, iter, dirobj = pcall(lfs.dir, dir)
        if not ok then return end
        for entry in iter, dirobj do
            if entry ~= "." and entry ~= ".." and entry:sub(1, 1) ~= "." then
                local path = dir .. "/" .. entry
                local mode = lfs.attributes(path, "mode")
                if mode == "directory" then
                    if not entry:match("%.sdr$") then walk(path, depth + 1) end
                elseif mode == "file" then
                    local ext = entry:match("%.([^.]+)$")
                    if ext and SWEEP_EXTS[ext:lower()] and not self.book_map[path] then
                        local sidecar = DocSettings:findSidecarFile(path)
                        if sidecar then
                            local smtime = lfs.attributes(sidecar, "modification") or 0
                            if (sweep.done[path] or -1) < smtime then
                                table.insert(candidates, {{ path = path, smtime = smtime }})
                            end
                        end
                    end
                end
            end
        end
    end
    walk(base_dir, 0)

    if #candidates == 0 then
        UIManager:show(InfoMessage:new{{ text = "Library sweep: nothing new to adopt.", timeout = 4 }})
        return
    end

    sweep_running = true
    UIManager:show(Notification:new{{
        text = string.format("TomeSync: sweeping %d closed book(s)…", #candidates),
        timeout = 3,
    }})

    local stats = {{ matched = 0, adopted = 0, unmatched = 0, failed = 0 }}
    local idx = 1
    local CHUNK = 5

    local function finish(aborted)
        sweep_running = false
        self:_saveState("tomesync_sweep", sweep)
        UIManager:show(InfoMessage:new{{
            text = string.format(
                "Library sweep %s.\\n\\nMatched in Tome: %d\\nState adopted: %d\\nNot in Tome: %d\\nFailed: %d",
                aborted and "stopped (server unreachable)" or "done",
                stats.matched, stats.adopted, stats.unmatched, stats.failed),
            timeout = 8,
        }})
        -- Newly matched books can now take Tome's metadata too (opt-in).
        if not aborted and stats.matched > 0 then
            UIManager:scheduleIn(1, function() pcall(function() self:_syncMetadata(false) end) end)
        end
    end

    local function step()
        if idx > #candidates then finish(false) return end
        local batch = {{}}
        while idx <= #candidates and #batch < CHUNK do
            table.insert(batch, candidates[idx])
            idx = idx + 1
        end
        -- Phase 2: hash + batch-resolve this chunk, then adopt each match.
        local hashes, by_hash = {{}}, {{}}
        for _, c in ipairs(batch) do
            local md5 = util.partialMD5(c.path)
            if md5 then
                table.insert(hashes, md5)
                by_hash[md5] = c
            else
                stats.failed = stats.failed + 1
            end
        end
        local ok, resp, code = pcall(apiRequest, "POST", "/tome-sync/match-hashes",
                                     {{ hashes = hashes }})
        if not ok or type(resp) ~= "table" or type(resp.matches) ~= "table"
                or (type(code) == "number" and code >= 300) then
            -- Server gone mid-run: stop; the ledger keeps everything adopted so far.
            finish(true)
            return
        end
        for _, md5 in ipairs(hashes) do
            local c = by_hash[md5]
            local book_id = resp.matches[md5]
            if type(book_id) == "number" then
                stats.matched = stats.matched + 1
                -- A sweep match is a real resolve: everything else (positions,
                -- annotations, ratings) now works for this book too.
                self.book_map[c.path] = book_id
                if self:_adoptSidecar(book_id, c.path) then
                    stats.adopted = stats.adopted + 1
                    sweep.done[c.path] = c.smtime
                else
                    stats.failed = stats.failed + 1
                end
            else
                stats.unmatched = stats.unmatched + 1
                -- Ledger it anyway — no point re-hashing every run; a changed
                -- sidecar (mtime) will retry it naturally.
                sweep.done[c.path] = c.smtime
            end
        end
        self:_saveState("tomesync_book_map", self.book_map)
        self:_saveState("tomesync_sweep", sweep)
        UIManager:scheduleIn(0.5, step)
    end
    step()
end

function TomeSync:_adoptSidecar(book_id, path)
    -- Read the CLOSED book's sidecar (no document open) and push its state;
    -- the server fills gaps only, so nothing here can clobber live sync state.
    local DocSettings = require("docsettings")
    local okd, ds = pcall(DocSettings.open, DocSettings, path)
    if not okd or not ds then return false end
    local summary = ds:readSetting("summary") or {{}}
    local pct = tonumber(ds:readSetting("percent_finished"))
    local xp = ds:readSetting("last_xpointer")
    local status = nil
    if summary.status == "complete" then
        status = "read"
    elseif summary.status == "reading" then
        status = "reading"
    end
    -- "abandoned" has no Tome equivalent; the book's other state still adopts.
    local body = {{
        status = status,
        rating = tonumber(summary.rating),
        review = (type(summary.note) == "string" and summary.note ~= "") and summary.note or nil,
        percentage = pct,
        progress = (type(xp) == "string") and xp or nil,
        device = deviceName(),
    }}
    if body.status == nil and body.rating == nil and body.percentage == nil then
        -- Bare sidecar (layout settings only): nothing to adopt, count as done.
        return true
    end
    local ok, _resp, code = pcall(apiRequest, "POST", "/tome-sync/sweep/" .. book_id, body)
    return ok and type(code) == "number" and code < 300
end

-- ── Metadata sync (Tome → device) ────────────────────────────────────────────
-- Writes Tome's metadata into KOReader's own custom-metadata sidecar
-- (custom_metadata.lua + cover.<ext> next to the .sdr) — the same override
-- layer that Book information > Edit fills in by hand. The book file itself
-- is never touched, so its partial-MD5 identity, reading position and sidecar
-- state all stay put; deleting the sidecar file restores the file's own
-- metadata.
--
-- Safety: the server answers ONLY for (book_id, partial-MD5) pairs it has on
-- record for that exact book (hashed when Tome scanned or served the file).
-- A filename-heuristic resolve, a different edition or a sideloaded file it
-- never saw is rejected server-side, so one book's metadata can never land
-- on another file.
--
-- Per-file ledger (dedicated state file, pruned with book_map):
--   path -> {{ id=, md5=, size=, mtime=, fp=, keys={{...}} }}
-- md5/size/mtime skip re-hashing files that have not changed; fp is the
-- server's content fingerprint (a match = nothing to do, nothing sent);
-- keys = which custom_props we own, so a field Tome later clears falls back
-- to the file's embedded value instead of sticking.

local META_CHUNK = 25
local META_MIN_KOREADER = "2023.10"

-- KOReader gained custom metadata in v2023.10; older builds have no
-- DocSettings:flushCustomMetadata, so there is nothing to write into.
local function metaSyncSupported()
    local ok, DocSettings = pcall(require, "docsettings")
    return ok and type(DocSettings) == "table"
        and type(DocSettings.flushCustomMetadata) == "function"
        and type(DocSettings.findCustomMetadataFile) == "function"
end
local META_PROPS = {{ "title", "authors", "series", "series_index", "language",
                     "keywords", "description" }}

-- Tome stores every cover under a .jpg name whatever the bytes are; KOReader
-- picks the decoder by extension, so name the copy by its real format.
local function sniffImageExt(path)
    local fh = io.open(path, "rb")
    if not fh then return nil end
    local head = fh:read(12) or ""
    fh:close()
    local b1, b2 = head:byte(1, 2)
    if b1 == 255 and b2 == 216 then return "jpg" end
    if b1 == 137 and head:sub(2, 4) == "PNG" then return "png" end
    if head:sub(1, 4) == "RIFF" and head:sub(9, 12) == "WEBP" then return "webp" end
    if head:sub(1, 6) == "GIF87a" or head:sub(1, 6) == "GIF89a" then return "gif" end
    return nil
end

-- What the device currently holds for a file's custom metadata: the mtimes
-- of custom_metadata.lua and the custom cover. Stored in the ledger after a
-- write and compared before the next one, so an edit or reset made on the
-- device (KOReader rewrites those files) forces a re-apply even when Tome's
-- fingerprint is unchanged - "Tome is the source of truth" has to hold in
-- that direction too.
local function sidecarSig(path)
    local DocSettings = require("docsettings")
    local cm = DocSettings:findCustomMetadataFile(path)
    local cv = DocSettings:findCustomCoverFile(path)
    return tostring(cm and lfs.attributes(cm, "modification") or 0) .. ":"
        .. tostring(cv and lfs.attributes(cv, "modification") or 0)
end

-- CoverBrowser's BookInfoManager (BIM) caches title/author/series/cover per
-- file in bookinfo_cache.sqlite3, and other plugins (bookshelf) build their
-- shelves and series groups from those rows. Build 42/43 *deleted* the row
-- for every book it touched (InvalidateMetadataCache) and relied on the
-- cover browser re-extracting on display - but only the cover browser does
-- that, only for what it shows, so books not browsed that way dropped out
-- of bookshelf's series views. Now the row is updated in place, and a row
-- that is missing gets a background re-extraction queued (BIM's own
-- subprocess, no UI freeze; covers follow lazily on display).
local function bookInfoManager()
    local ok, bim = pcall(require, "bookinfomanager")
    if ok and type(bim) == "table" and bim.getBookInfo and bim.setBookInfoProperties then
        return bim
    end
    return nil
end

-- Update BIM's cached row with what the device now shows. `props` are the
-- effective custom_props; `cleared` lists keys that went back to the file's
-- own value (NULL them, the next extraction fills the true value in).
-- Returns "updated" | "missing" | nil (no BIM).
local function updateBookInfoRow(path, props, cleared, cover_changed)
    local bim = bookInfoManager()
    if not bim then return nil end
    local ok, row = pcall(bim.getBookInfo, bim, path, false)
    if not ok or type(row) ~= "table" then return "missing" end
    local upd = {{}}
    for _, k in ipairs(META_PROPS) do
        if props[k] ~= nil then
            upd[k] = props[k]
        elseif cleared and cleared[k] then
            upd[k] = false
        end
    end
    if cover_changed then
        -- Keep the old thumbnail on screen; a nil cover_fetched makes the
        -- cover browser / bookshelf re-fetch the cover at their own size.
        upd.cover_fetched = false
    end
    if next(upd) ~= nil then
        pcall(bim.setBookInfoProperties, bim, path, upd)
    end
    return "updated"
end

-- BIM's bookinfo columns, in INSERT order (stable since 2020). Used to write
-- a metadata-only row for a file whose row is missing - exactly what BIM's
-- own extraction produces without cover_specs, minus the document open.
-- Covers follow lazily: cover_fetched stays NULL, so the cover browser and
-- bookshelf fetch one at their own size when they next display the book.
local BIM_COLS = {{
    "directory", "filename", "filesize", "filemtime", "in_progress",
    "unsupported", "cover_fetched", "has_meta", "has_cover", "cover_sizetag",
    "ignore_meta", "ignore_cover", "pages",
    "title", "authors", "series", "series_index", "language", "keywords", "description",
    "cover_w", "cover_h", "cover_bb_type", "cover_bb_stride", "cover_bb_data",
}}

-- Insert (or replace a stale in-progress) row from the merged view KOReader
-- shows: custom props over the file's own. Returns true on success.
local function insertBookInfoRow(path, custom, orig)
    local bim = bookInfoManager()
    if not bim then return false end
    local attr = lfs.attributes(path)
    if not attr then return false end
    local dir, name = util.splitFilePathName(path)
    local row = {{
        directory = dir, filename = name,
        filesize = attr.size, filemtime = attr.modification,
        in_progress = 0, pages = orig and orig.pages or nil,
    }}
    local any = false
    for _, k in ipairs(META_PROPS) do
        local v = custom[k]
        if v == nil and orig then v = orig[k] end
        if v ~= nil then row[k] = v; any = true end
    end
    if any then row.has_meta = "Y" end
    local ok = pcall(function()
        bim:openDbConnection()
        for i, col in ipairs(BIM_COLS) do
            bim.set_stmt:bind1(i, row[col])
        end
        bim.set_stmt:step()
        bim.set_stmt:clearbind():reset()
    end)
    if not ok then
        pcall(function() bim.set_stmt:clearbind():reset() end)
    end
    return ok
end

-- Self-heal for a file we wrote to earlier whose row is gone (deleted by
-- build 42/43): rebuild it from the custom-metadata file we left behind.
local function healBookInfoRow(path)
    local bim = bookInfoManager()
    if not bim then return true end             -- nothing to heal without BIM
    local ok, row = pcall(bim.getBookInfo, bim, path, false)
    if not ok or row ~= nil then return true end
    local DocSettings = require("docsettings")
    local cmf = DocSettings:findCustomMetadataFile(path)
    if not cmf then return true end
    local cds = DocSettings.openSettingsFile(cmf)
    local custom = cds:readSetting("custom_props")
    if type(custom) ~= "table" then return true end
    local ok = insertBookInfoRow(path, custom, cds:readSetting("doc_props"))
    return ok, ok      -- healed?, wrote a row?
end

-- Last resort when a direct row write failed (schema drift): BIM's own
-- background extraction. Deferred a few seconds so it does not collide with
-- the cover browser's post-refresh job (starting a job kills the previous).
local function reextractMissingRows(paths)
    if #paths == 0 then return 0 end
    local bim = bookInfoManager()
    if not bim or not bim.extractInBackground then return 0 end
    local files = {{}}
    for _, path in ipairs(paths) do
        table.insert(files, {{ filepath = path }})
    end
    UIManager:scheduleIn(5, function() pcall(bim.extractInBackground, bim, files) end)
    return #files
end

local function fetchToFile(api_path, dest)
    if not NetworkMgr:isConnected() then return false, "offline" end
    local fh = io.open(dest, "wb")
    if not fh then return false, "cannot open temp file" end
    local ok, code = serverRequest({{
        method  = "GET",
        path    = "/api" .. api_path,
        headers = {{ ["Authorization"] = "Bearer " .. apiKey() }},
        -- Reopened per attempt so a broken-off attempt leaves no bytes behind.
        sink    = function()
            pcall(fh.close, fh)
            fh = io.open(dest, "wb")
            return ltn12.sink.file(fh)
        end,
        block   = 10,
        total   = 60,
    }})
    if fh then pcall(fh.close, fh) end
    if not ok or (type(code) == "number" and code >= 300) then
        os.remove(dest)
        return false, tostring(code or "request failed")
    end
    return true
end

-- The file's own embedded metadata, as KOReader reads it. Stored as doc_props
-- in the custom-metadata file so Book information's "reset" can restore a
-- field (KOReader indexes that table unconditionally, so it must exist).
-- Cheapest source first; opening the document is the last resort — exactly
-- what KOReader itself does when you edit a never-opened book's metadata.
function TomeSync:_originalProps(path)
    local ok, props = pcall(function()
        local cb = self.ui and self.ui.coverbrowser
        if cb and cb.getDocProps then
            local p = cb.getDocProps(path)
            if type(p) == "table" then return p end
        end
        local BookList = require("ui/widget/booklist")
        if BookList.hasBookBeenOpened(path) then
            local ds = BookList.getDocSettings(path)
            local p = ds and ds:readSetting("doc_props")
            if type(p) == "table" then
                local copy = {{}}
                for k, v in pairs(p) do copy[k] = v end
                copy.pages = ds:readSetting("doc_pages") or copy.pages
                return copy
            end
        end
        local DocumentRegistry = require("document/documentregistry")
        local document = DocumentRegistry:hasProvider(path)
                     and DocumentRegistry:openDocument(path)
        if not document then return nil end
        local loaded, pages = true, nil
        if document.loadDocument then           -- CreDocument: metadata only
            if not document:loadDocument(false) then loaded = false end
        else
            pages = document:getPageCount()
        end
        local p = loaded and document:getProps() or nil
        if p then p.pages = pages end
        document:close()
        return p
    end)
    if not ok then
        logger.warn("TomeSync: could not read original props for", path, props)
        return {{}}
    end
    props = type(props) == "table" and props or {{}}
    props.display_title = nil
    return props
end

-- Writes one book's props (+ cover) into its custom-metadata sidecar.
-- Returns ok, err, keys_written, cover_ok. Never opens the book file for
-- writing; a failed cover fetch leaves the props applied and is reported so
-- the caller can retry the cover next run.
function TomeSync:_applyDeviceMetadata(path, entry, prev_keys)
    local DocSettings = require("docsettings")
    local props = type(entry.props) == "table" and entry.props or {{}}
    local custom_file = DocSettings:findCustomMetadataFile(path)
    local cds
    if custom_file then
        cds = DocSettings.openSettingsFile(custom_file)
        if type(cds:readSetting("doc_props")) ~= "table" then
            cds:saveSetting("doc_props", self:_originalProps(path))
        end
    else
        cds = DocSettings.openSettingsFile()
        cds:saveSetting("doc_props", self:_originalProps(path))
    end
    local custom = cds:readSetting("custom_props")
    if type(custom) ~= "table" then custom = {{}} end
    local keys = {{}}
    for _, k in ipairs(META_PROPS) do
        local v = jval(props[k])
        if v ~= nil then
            custom[k] = v
            keys[k] = true
        elseif prev_keys and prev_keys[k] then
            custom[k] = nil     -- Tome cleared a field we set: back to the file's own
        end
    end
    if next(custom) == nil then
        if custom_file then os.remove(custom_file) end
    else
        cds:saveSetting("custom_props", custom)
        if not cds:flushCustomMetadata(path) then
            return false, "could not write custom metadata"
        end
        -- Read back through the same lookup KOReader uses. On read-only book
        -- storage flushCustomMetadata falls back to KOReader's internal
        -- docsettings folder, but a stale copy left in the book folder still
        -- shadows it - the device would keep showing the old values while we
        -- record the book as applied. Count that as a failure instead, so it
        -- is retried rather than forgotten.
        local eff = DocSettings:findCustomMetadataFile(path)
        local seen = eff and DocSettings.openSettingsFile(eff):readSetting("custom_props")
        if type(seen) ~= "table" then
            return false, "custom metadata not readable after write"
        end
        for k in pairs(keys) do
            if seen[k] ~= custom[k] then
                return false, "custom metadata shadowed by a stale sidecar copy"
            end
        end
    end

    local cover_ok = true
    if entry.cover == true then
        local tmp_dir = DataStorage:getDataDir() .. "/cache"
        util.makePath(tmp_dir)
        local tmp = tmp_dir .. "/tomesync_cover_" .. tostring(entry.book_id)
        local fok = fetchToFile("/books/" .. tostring(entry.book_id) .. "/cover", tmp)
        local ext = fok and sniffImageExt(tmp) or nil
        if fok and ext then
            local named = tmp .. "." .. ext     -- flushCustomCover copies as cover.<ext>
            os.rename(tmp, named)
            local old = DocSettings:findCustomCoverFile(path)
            if old then os.remove(old) end
            if not DocSettings:flushCustomCover(path, named) then cover_ok = false end
            os.remove(named)
        else
            cover_ok = false
            os.remove(tmp)
        end
    end
    -- Keep the cover browser's cached row current (it caches the merged
    -- props + cover at extraction time). Updated in place; never deleted.
    local cleared = {{}}
    if prev_keys then
        for k in pairs(prev_keys) do if not keys[k] then cleared[k] = true end end
    end
    local row_state = updateBookInfoRow(path, custom, cleared, entry.cover == true and cover_ok)
    if row_state == "missing" then
        row_state = insertBookInfoRow(path, custom, cds:readSetting("doc_props")) and "inserted" or "missing"
    end
    return true, nil, keys, cover_ok, sidecarSig(path), row_state
end

-- Undo what we wrote for a file Tome no longer vouches for (the file was
-- replaced under the same name, the book was deleted in Tome, visibility
-- changed): drop only the custom_props keys we own and the cover we placed,
-- so the file falls back to its own embedded metadata. Anything the user
-- customised by hand on the device is left alone.
function TomeSync:_revokeDeviceMetadata(path, prev_keys, had_cover)
    local DocSettings = require("docsettings")
    local changed = false
    local custom_file = DocSettings:findCustomMetadataFile(path)
    if custom_file and type(prev_keys) == "table" then
        local cds = DocSettings.openSettingsFile(custom_file)
        local custom = cds:readSetting("custom_props")
        if type(custom) == "table" then
            for k in pairs(prev_keys) do
                if custom[k] ~= nil then custom[k] = nil; changed = true end
            end
            if changed then
                if next(custom) == nil then
                    os.remove(custom_file)
                else
                    cds:saveSetting("custom_props", custom)
                    cds:flushCustomMetadata(path)
                end
            end
        end
    end
    if had_cover then
        local cover = DocSettings:findCustomCoverFile(path)
        if cover then os.remove(cover); changed = true end
    end
    if changed then
        -- The row still holds our values: put the file's own back (NULL where
        -- the file has none) and let the cover be re-fetched on display.
        local bim = bookInfoManager()
        if bim then
            local orig = custom_file and DocSettings.openSettingsFile(custom_file):readSetting("doc_props")
            local upd = {{}}
            for k in pairs(prev_keys or {{}}) do
                local v = type(orig) == "table" and orig[k] or nil
                upd[k] = (v == nil) and false or v
            end
            if had_cover then upd.cover_fetched = false end
            if next(upd) ~= nil then pcall(bim.setBookInfoProperties, bim, path, upd) end
        end
    end
    return changed
end

function TomeSync:_syncMetadata(interactive)
    if not interactive and not G_reader_settings:isTrue("tomesync_meta_sync") then return end
    if not metaSyncSupported() then
        if interactive then
            UIManager:show(InfoMessage:new{{
                text = "Metadata sync needs KOReader " .. META_MIN_KOREADER
                       .. " or newer (custom book metadata).",
                timeout = 5,
            }})
        end
        return
    end
    -- Automatic triggers (launch, WiFi up, sweep) can land within seconds of
    -- each other - KOReader raises NetworkConnected right at startup - and a
    -- second pass would only re-send fingerprints. One automatic run per two
    -- minutes is plenty; "Apply Tome metadata now" is never debounced.
    if not interactive then
        if os.time() - meta_last_auto < 120 then return end
        meta_last_auto = os.time()
    end
    if meta_sync_running then
        if interactive then
            UIManager:show(InfoMessage:new{{ text = "Metadata sync already running.", timeout = 3 }})
        end
        return
    end
    if interactive then
        whenConnected(function() self:_syncMetadataImpl(true) end)
    elseif NetworkMgr:isConnected() then
        self:_syncMetadataImpl(false)
    end
end

function TomeSync:_syncMetadataImpl(interactive)
    -- The book open in the reader right now is left for the next run: its
    -- in-memory doc_props would otherwise disagree with the sidecar.
    local open_file = self.ui and self.ui.document and self.ui.document.file
    local candidates = {{}}
    for path, id in pairs(self.book_map) do
        if type(id) == "number" and path ~= open_file then
            local attr = lfs.attributes(path)
            if attr and attr.mode == "file" then
                table.insert(candidates, {{ path = path, id = id,
                                           size = attr.size, mtime = attr.modification }})
            end
        end
    end
    table.sort(candidates, function(a, b) return a.path < b.path end)
    if #candidates == 0 then
        if interactive then
            UIManager:show(InfoMessage:new{{
                text = "No Tome books on this device yet.\\nOpen or download a book first.",
                timeout = 4,
            }})
        end
        return
    end

    meta_sync_running = true
    local stats = {{ updated = 0, unchanged = 0, rejected = 0, failed = 0,
                     covers_failed = 0, reverted = 0 }}
    local total, done, changed_any = #candidates, 0, false
    local missing_rows = {{}}

    -- Everything below runs as a chain of small scheduled steps - one file
    -- hashed, or one book applied, per tick - so the UI repaints and taps
    -- keep working between them. The first run on a device did all of this
    -- in a few multi-second bursts on the UI thread (hash 25 files, one
    -- request, then 25 cover fetches + document opens back to back) and the
    -- home screen sat frozen for ~30 s (issue #210 follow-up).
    local TICK = 0.05

    local function progress(text)
        if interactive then
            UIManager:show(Notification:new{{ text = text, timeout = 2 }})
        end
    end

    local function finish(err)
        meta_sync_running = false
        self:_saveState("tomesync_meta_ledger", self.meta_ledger)
        local queued = reextractMissingRows(missing_rows)
        if queued > 0 then
            logger.info("TomeSync: queued background metadata extraction for", queued, "file(s)")
        end
        if changed_any or queued > 0 then
            UIManager:broadcastEvent(Event:new("BookMetadataChanged"))
        end
        if interactive then
            local text = (err and (err .. "\\n\\n") or "Metadata sync done.\\n\\n")
                .. string.format("Updated: %d\\nUnchanged: %d\\nNot matched by Tome: %d\\nFailed: %d",
                                 stats.updated, stats.unchanged, stats.rejected, stats.failed)
            if stats.reverted > 0 then
                text = text .. string.format("\\nReverted (no longer a Tome match): %d", stats.reverted)
            end
            if stats.covers_failed > 0 then
                text = text .. string.format("\\nCovers not fetched: %d", stats.covers_failed)
            end
            UIManager:show(InfoMessage:new{{ text = text, timeout = 8 }})
        elseif stats.updated > 0 then
            UIManager:show(Notification:new{{
                text = string.format("TomeSync: metadata updated for %d book(s)", stats.updated),
                timeout = 3,
            }})
        end
    end

    -- Apply the server's answer for one batch, one book per tick.
    local function applyBatch(by_key, resp, on_done)
        local function bump(c)
            done = done + 1
            if done % 5 == 0 or done == total then
                progress(string.format("TomeSync: metadata %d of %d", done, total))
            end
        end
        local function each(list, fn)
            if type(list) ~= "table" then return end
            for _, e in ipairs(list) do
                if type(e) == "table" and e.book_id ~= nil and type(e.ko_md5) == "string" then
                    local cs = by_key[tostring(e.book_id) .. "|" .. e.ko_md5]
                    if cs then for _, c in ipairs(cs) do fn(c, e) end end
                end
            end
        end
        -- Cheap bookkeeping first (no I/O beyond the ledger).
        each(resp.unchanged, function(c)
            stats.unchanged = stats.unchanged + 1
            local led = self.meta_ledger[c.path] or {{}}
            led.id, led.md5, led.size, led.mtime = c.id, c.md5, c.size, c.mtime
            self.meta_ledger[c.path] = led
            -- Self-heal: a book we wrote to earlier whose cache row is gone
            -- (deleted by build 42/43) gets re-extracted in the background.
            if led.keys then
                local healed, wrote = healBookInfoRow(c.path)
                if not healed then
                    table.insert(missing_rows, c.path)
                elseif wrote then
                    -- A cache row was rebuilt: displays must be told, or
                    -- bookshelf keeps its stale series list (Kindle pass).
                    changed_any = true
                end
            end
            bump(c)
        end)
        each(resp.rejected, function(c)
            stats.rejected = stats.rejected + 1
            -- A file we wrote to before is no longer vouched for (replaced on
            -- the device under the same name, book deleted in Tome, ...):
            -- take our metadata back off it so it shows its own again.
            local prev = self.meta_ledger[c.path]
            if prev and (prev.keys or prev.cover) then
                local rok, reverted = pcall(self._revokeDeviceMetadata, self, c.path, prev.keys, prev.cover)
                if rok and reverted then
                    stats.reverted = stats.reverted + 1
                    changed_any = true
                end
            end
            -- Remember the hash (no point re-hashing) but forget any fingerprint
            -- or ownership: nothing of ours may be trusted for this file now.
            self.meta_ledger[c.path] = {{ id = c.id, md5 = c.md5, size = c.size, mtime = c.mtime }}
            bump(c)
        end)
        -- The expensive part - cover fetch, maybe a document open, sidecar
        -- write - one book per tick.
        local work = {{}}
        each(resp.books, function(c, entry) table.insert(work, {{ c = c, entry = entry }}) end)
        local i = 0
        local function step()
            i = i + 1
            local w = work[i]
            if not w then
                self:_saveState("tomesync_meta_ledger", self.meta_ledger)
                on_done()
                return
            end
            local c, entry = w.c, w.entry
            local prev = self.meta_ledger[c.path]
            local aok, res, err, keys, cover_ok, sig, row_state =
                pcall(self._applyDeviceMetadata, self, c.path, entry, prev and prev.keys)
            if aok and res then
                stats.updated = stats.updated + 1
                changed_any = true
                if row_state == "missing" then table.insert(missing_rows, c.path) end
                if not cover_ok then stats.covers_failed = stats.covers_failed + 1 end
                self.meta_ledger[c.path] = {{
                    id = c.id, md5 = c.md5, size = c.size, mtime = c.mtime,
                    -- No fingerprint until the cover made it too, so a failed
                    -- cover fetch is retried next run instead of forgotten.
                    fp = cover_ok and jval(entry.fingerprint) or nil,
                    keys = keys, sig = sig,
                    cover = (entry.cover == true and cover_ok) or nil,
                }}
            else
                stats.failed = stats.failed + 1
                logger.warn("TomeSync: metadata apply failed for", c.path, aok and err or res)
            end
            bump(c)
            UIManager:scheduleIn(TICK, step)
        end
        step()
    end

    -- Hash one candidate per tick; every META_CHUNK hashed (or at the end),
    -- ask the server about that batch and apply it before hashing on.
    local idx = 0
    local items, by_key, batch_n = {{}}, {{}}, 0
    local hashStep
    local function sendBatch()
        local sent_items, sent_keys = items, by_key
        items, by_key, batch_n = {{}}, {{}}, 0
        local ok, resp, code = pcall(apiRequest, "POST", "/tome-sync/metadata", {{ items = sent_items }})
        if not ok or type(resp) ~= "table" or type(code) ~= "number" or code >= 300 then
            if code == 404 or code == 405 then
                finish("Your Tome server does not support metadata sync yet - update Tome first.")
            else
                finish("Metadata sync stopped: server unreachable.")
            end
            return
        end
        applyBatch(sent_keys, resp, function() UIManager:scheduleIn(TICK, hashStep) end)
    end
    hashStep = function()
        idx = idx + 1
        local c = candidates[idx]
        if not c then
            if batch_n > 0 then sendBatch() else finish() end
            return
        end
        local led = self.meta_ledger[c.path]
        local md5
        if led and led.md5 and led.size == c.size and led.mtime == c.mtime then
            md5 = led.md5
        else
            local hok, h = pcall(util.partialMD5, c.path)
            md5 = (hok and type(h) == "string") and h or nil
        end
        if md5 then
            c.md5 = md5
            local untouched = led and led.id == c.id and led.fp
                              and led.sig == sidecarSig(c.path)
            table.insert(items, {{
                book_id = c.id, ko_md5 = md5,
                fingerprint = untouched and led.fp or nil,
            }})
            local key = tostring(c.id) .. "|" .. md5
            by_key[key] = by_key[key] or {{}}
            table.insert(by_key[key], c)
            batch_n = batch_n + 1
        else
            stats.failed = stats.failed + 1
            done = done + 1
        end
        if batch_n >= META_CHUNK then
            sendBatch()
        else
            UIManager:scheduleIn(TICK, hashStep)
        end
    end
    progress(string.format("TomeSync: checking metadata for %d book(s)…", total))
    hashStep()
end

-- ── Status sync (Tome -> device, issue #296) ─────────────────────────────────
-- Tome's per-user reading status, written into KOReader's own book status
-- (sidecar `summary.status`) for the books on this device, so the file
-- browser and the Book status screen agree with Tome. One direction only:
-- device -> Tome status still travels through the position sync (99% =
-- read), the hold menu of the device browser and "Sync closed books".
--
-- `status_base[path]` = {{ id, md5, size, mtime, remote }}: the file's hash
-- (cached, so a steady-state run hashes nothing) and the Tome status seen at
-- the last run. The rule, in statusTarget():
--   * Tome unchanged since the last run -> nothing is written. A status set
--     by hand on the device therefore stays until Tome changes.
--   * first run for a file              -> only fills in: read marks it
--     finished, reading marks a never-opened book as reading, unread writes
--     nothing.
--   * Tome changed                      -> the device follows: read ->
--     finished, reading -> reading (also from finished: a re-read), unread
--     -> a finished book goes back to reading (an opened book has no
--     "unread" on the device; a never-opened one is already unread).
--   * "On hold" (abandoned) has no Tome equivalent and is never touched;
--     a Tome change made meanwhile is applied once the book is off hold.
-- The server only answers for a (book id, partial-MD5) pair it has on
-- record, exactly like the metadata sync.
local STATUS_CHUNK = 100     -- the server's per-request cap

local function statusSyncOn()
    return G_reader_settings:nilOrTrue("tomesync_status_sync")
end

-- remote: Tome status now; base: Tome status at the last run (nil = first
-- run); device: nil (never opened) | "reading" | "complete" | "abandoned".
-- Returns the summary.status to write, or nil to leave the device alone.
local function statusTarget(remote, base, device)
    if device == "abandoned" then return nil end
    if base ~= nil and remote == base then return nil end
    if remote == "read" then
        return device ~= "complete" and "complete" or nil
    end
    if remote == "reading" then
        if base == nil then
            return device == nil and "reading" or nil
        end
        return device ~= "reading" and "reading" or nil
    end
    -- unread
    if base ~= nil and device == "complete" then return "reading" end
    return nil
end

-- The status KOReader shows for a closed book. A sidecar without a status
-- reads as "reading", which is how KOReader itself treats an opened book.
function TomeSync:_deviceStatus(path)
    local DocSettings = require("docsettings")
    if not DocSettings:hasSidecarFile(path) then return nil end
    local summary = DocSettings:open(path):readSetting("summary")
    local st = type(summary) == "table" and summary.status or nil
    if st == "complete" or st == "abandoned" then return st end
    return "reading"
end

-- Same write KOReader's own "mark as finished" does (filemanagerutil
-- .saveSummary): creates the sidecar for a never-opened book.
function TomeSync:_writeDeviceStatus(path, status)
    local DocSettings = require("docsettings")
    local ds = DocSettings:open(path)
    local summary = ds:readSetting("summary")
    if type(summary) ~= "table" then summary = {{}} end
    summary.status = status
    summary.modified = os.date("%Y-%m-%d")
    ds:saveSetting("summary", summary)
    ds:flush()
    -- The file browser paints from this cache; absent on older KOReader,
    -- which re-reads the sidecar instead.
    local okb, BookList = pcall(require, "ui/widget/booklist")
    if okb and type(BookList) == "table" and BookList.setBookInfoCacheProperty then
        BookList.setBookInfoCacheProperty(path, "status", status)
    end
end

-- force: "Sync now" and the settings toggle skip the two-minute debounce.
-- Never interactive: no dialogs, one short notice when something changed.
function TomeSync:_syncStatuses(force)
    if not statusSyncOn() or status_sync_unsupported then return end
    if status_sync_running then return end
    if not force then
        if os.time() - status_last_auto < 120 then return end
    end
    if not NetworkMgr:isConnected() then return end
    status_last_auto = os.time()
    self:_syncStatusesImpl()
end

function TomeSync:_syncStatusesImpl()
    -- The open book is left for the next run: the reader holds its sidecar
    -- in memory and would write the old status back on close.
    local open_file = self.ui and self.ui.document and self.ui.document.file
    local candidates = {{}}
    for path, id in pairs(self.book_map) do
        if type(id) == "number" and path ~= open_file then
            local attr = lfs.attributes(path)
            if attr and attr.mode == "file" then
                table.insert(candidates, {{ path = path, id = id,
                                           size = attr.size, mtime = attr.modification }})
            end
        end
    end
    if #candidates == 0 then return end
    table.sort(candidates, function(a, b) return a.path < b.path end)

    status_sync_running = true
    local TICK = 0.05
    local changed, dirty = 0, false

    local function finish()
        status_sync_running = false
        if dirty then self:_saveState("tomesync_status_base", self.status_base) end
        if changed > 0 then
            local fc = self.ui and self.ui.file_chooser
            if fc and fc.refreshPath then pcall(fc.refreshPath, fc) end
            UIManager:show(Notification:new{{
                text = string.format("TomeSync: reading status updated for %d book(s)", changed),
                timeout = 3,
            }})
        end
    end

    -- Apply one answer: bookkeeping at once, sidecar writes one per tick.
    local function applyBatch(by_key, resp, on_done)
        local function each(list, fn)
            if type(list) ~= "table" then return end
            for _, e in ipairs(list) do
                if type(e) == "table" and e.book_id ~= nil and type(e.ko_md5) == "string" then
                    local cs = by_key[tostring(e.book_id) .. "|" .. e.ko_md5]
                    if cs then for _, c in ipairs(cs) do fn(c, e) end end
                end
            end
        end
        -- Not vouched for (any more): forget what Tome said, write nothing.
        each(resp.rejected, function(c)
            local b = self.status_base[c.path]
            if b and b.remote ~= nil then b.remote = nil; dirty = true end
        end)
        local work = {{}}
        each(resp.statuses, function(c, e)
            local remote = e.status
            if remote ~= "unread" and remote ~= "reading" and remote ~= "read" then return end
            local b = self.status_base[c.path]
            if b and b.remote ~= remote then
                table.insert(work, {{ c = c, remote = remote }})
            end
        end)
        local i = 0
        local function step()
            i = i + 1
            local w = work[i]
            if not w then on_done() return end
            local b = self.status_base[w.c.path]
            local held = false
            local ok, err = pcall(function()
                local device = self:_deviceStatus(w.c.path)
                -- "On hold": nothing is written and the baseline stays, so
                -- the change is still pending when the book comes off hold.
                if device == "abandoned" then held = true return end
                local target = statusTarget(w.remote, b.remote, device)
                if target then
                    self:_writeDeviceStatus(w.c.path, target)
                    changed = changed + 1
                end
            end)
            if held then
                -- leave the baseline alone
            elseif ok then
                b.remote = w.remote
                dirty = true
            else
                -- Baseline not moved, so the next run tries this book again.
                logger.warn("TomeSync: status apply failed for", w.c.path, err)
            end
            UIManager:scheduleIn(TICK, step)
        end
        step()
    end

    -- Hash one candidate per tick (cached after the first run), then ask the
    -- server about each full batch and apply it before going on.
    local idx = 0
    local items, by_key, batch_n = {{}}, {{}}, 0
    local hashStep
    local function sendBatch()
        local sent_items, sent_keys = items, by_key
        items, by_key, batch_n = {{}}, {{}}, 0
        local ok, resp, code = pcall(apiRequest, "POST", "/tome-sync/statuses", {{ items = sent_items }})
        if not ok or type(resp) ~= "table" or type(code) ~= "number" or code >= 300 then
            if code == 404 or code == 405 then
                -- Tome older than this plugin build: quiet until the next launch.
                status_sync_unsupported = true
            end
            finish()
            return
        end
        applyBatch(sent_keys, resp, function() UIManager:scheduleIn(TICK, hashStep) end)
    end
    hashStep = function()
        idx = idx + 1
        local c = candidates[idx]
        if not c then
            if batch_n > 0 then sendBatch() else finish() end
            return
        end
        local b = self.status_base[c.path]
        local md5
        if b and b.md5 and b.size == c.size and b.mtime == c.mtime then
            md5 = b.md5
        else
            local led = self.meta_ledger[c.path]
            if led and led.md5 and led.size == c.size and led.mtime == c.mtime then
                md5 = led.md5
            else
                local hok, h = pcall(util.partialMD5, c.path)
                md5 = (hok and type(h) == "string") and h or nil
            end
        end
        if md5 then
            -- A different file or a different book under this path starts
            -- over: the old baseline says nothing about it.
            if not (b and b.id == c.id and b.md5 == md5) then
                b = {{ id = c.id, md5 = md5 }}
                self.status_base[c.path] = b
                dirty = true
            end
            if b.size ~= c.size or b.mtime ~= c.mtime then
                b.size, b.mtime = c.size, c.mtime
                dirty = true
            end
            table.insert(items, {{ book_id = c.id, ko_md5 = md5 }})
            local key = tostring(c.id) .. "|" .. md5
            by_key[key] = by_key[key] or {{}}
            table.insert(by_key[key], c)
            batch_n = batch_n + 1
        end
        if batch_n >= STATUS_CHUNK then
            sendBatch()
        else
            UIManager:scheduleIn(TICK, hashStep)
        end
    end
    hashStep()
end

-- ── Self-update ──────────────────────────────────────────────────────────────

-- on_result(avail) where avail is a {{build, semver}} table if newer, false if
-- up to date, or nil + err message on failure.
function TomeSync:checkForUpdate(on_result)
    local ok, info, code = pcall(apiRequest, "GET", "/plugin/version")
    if not ok or not info or (type(code) == "number" and code >= 300) then
        on_result(nil, "Could not reach server.")
        return
    end
    local server_build = tonumber(info.build or info.version)
    if not server_build then
        on_result(nil, "Server did not report a build.")
        return
    end
    if server_build > BUILD then
        on_result({{ build = server_build, semver = info.semver }})
    else
        on_result(false)
    end
end

function TomeSync:installUpdate(new_build)
    -- Send the main server address so the server bakes that back in, not
    -- whichever address (e.g. a LAN fallback) this request happened to use.
    local body, code = fetchText("/plugin/main-impl.lua?server_url=" .. urlEncode(primaryURL()))
    if not body then
        UIManager:show(InfoMessage:new{{
            text = "Download failed (" .. tostring(code) .. ").\\nNothing changed.",
            timeout = 5,
        }})
        return
    end
    local valid, why = validateImpl(body)
    if not valid then
        UIManager:show(InfoMessage:new{{
            text = "Update rejected: " .. tostring(why) .. ".\\nNothing changed.",
            timeout = 6,
        }})
        return
    end
    -- Back up the current (known-good) impl, then atomically swap in the new one.
    local current = readWhole(IMPL_PATH)
    if current and not writeWhole(IMPL_BAK, current) then
        UIManager:show(InfoMessage:new{{ text = "Could not write backup.", timeout = 5 }})
        return
    end
    if not writeWhole(IMPL_PATH .. ".new", body) then
        os.remove(IMPL_PATH .. ".new")
        UIManager:show(InfoMessage:new{{ text = "Could not write update.", timeout = 5 }})
        return
    end
    if not os.rename(IMPL_PATH .. ".new", IMPL_PATH) then
        os.remove(IMPL_PATH .. ".new")
        UIManager:show(InfoMessage:new{{ text = "Could not install update.", timeout = 5 }})
        return
    end
    -- Arm the rollback state machine: unconfirmed until the new impl's init() runs.
    local cur_state = G_reader_settings:readSetting("tomesync_update") or {{}}
    G_reader_settings:saveSetting("tomesync_update", {{
        build      = new_build,
        confirmed  = false,
        boots      = 0,
        prev_build = cur_state.build or BUILD,
    }})
    G_reader_settings:flush()
    UIManager:show(InfoMessage:new{{
        text = "TomeSync updated to build " .. new_build .. ".\\nRestart KOReader to apply.",
        timeout = 8,
    }})
end

function TomeSync:_promptUpdate(avail)
    local ConfirmBox = require("ui/widget/confirmbox")
    UIManager:show(ConfirmBox:new{{
        text = string.format("TomeSync update available: %s (build %d).\\nInstall now?",
            avail.semver or "?", avail.build),
        ok_text = "Install",
        ok_callback = function() self:installUpdate(avail.build) end,
    }})
end

-- ── Menu ─────────────────────────────────────────────────────────────────────

-- ── Send-to-KOReader inbox (beta) ────────────────────────────────────────────

-- Poll the server inbox. Sets inbox_enabled (false on 404 = feature off),
-- inbox_items and inbox_count. Offline/transient errors keep the last state.
function TomeSync:_refreshInbox()
    local data, code = apiRequest("GET", "/tome-sync/inbox")
    if code == 404 then
        self.inbox_enabled = false
        self.inbox_count   = 0
        self.inbox_items   = {{}}
        return
    end
    if type(data) == "table" and data.items then
        self.inbox_enabled = true
        self.inbox_items   = data.items
        self.inbox_count   = data.count or #data.items
    end
end

-- Download the given inbox items (filing each by series/author via the shared
-- downloader) and mark each delivered on success. Shows one roll-up popup.
function TomeSync:_deliverInbox(items)
    local delivered, failed = 0, 0
    for _, item in ipairs(items) do
        -- item.series may be JSON null, which rapidjson decodes to a truthy
        -- userdata sentinel (not nil) — so type-check rather than compare to nil.
        local series_name = "__unserialized__"
        if type(item.series) == "string" and item.series ~= "" then
            series_name = item.series
        end
        -- Honour the file pinned at enqueue; otherwise let the downloader choose.
        local files = item.files
        if item.pinned_file_id then
            for _, f in ipairs(item.files or {{}}) do
                if f.id == item.pinned_file_id then files = {{ f }}; break end
            end
        end
        local book = {{
            id = item.book_id, title = item.title,
            series_index = item.series_index, author = item.author,
            files = files,
        }}
        local res = self:_downloadSeriesBooks(series_name, {{ book }}, nil, item.book_type, true)
        if res and res.failed == 0 then
            delivered = delivered + 1
            pcall(apiRequest, "POST", "/tome-sync/inbox/" .. item.id .. "/delivered")
        else
            failed = failed + 1
        end
    end
    pcall(function() self:_refreshInbox() end)
    UIManager:show(InfoMessage:new{{
        text = string.format("Inbox\\n\\nDelivered: %d\\nFailed: %d", delivered, failed),
        timeout = 5,
    }})
end

-- Inbox drill-down: a "Download all" row plus one row per queued book.
function TomeSync:_inboxMenu()
    whenConnected(function() self:_inboxMenuImpl() end)
end

function TomeSync:_inboxMenuImpl()
    if not NetworkMgr:isConnected() then
        UIManager:show(InfoMessage:new{{ text = "WiFi not connected.", timeout = 3 }})
        return
    end
    self:_refreshInbox()
    local items = self.inbox_items or {{}}
    if #items == 0 then
        UIManager:show(InfoMessage:new{{ text = "Inbox is empty.", timeout = 3 }})
        return
    end

    local menu_items = {{}}
    table.insert(menu_items, {{
        text     = string.format("Download all (%d)", #items),
        callback = function()
            if self._inbox_menu then UIManager:close(self._inbox_menu) end
            self:_deliverInbox(items)
        end,
    }})
    for _, item in ipairs(items) do
        local label
        if type(item.series_index) == "number" then
            local vol = item.series_index
            if vol == math.floor(vol) then vol = math.floor(vol) end
            label = "Vol. " .. tostring(vol) .. " — " .. item.title
        else
            label = item.title
        end
        table.insert(menu_items, {{
            text     = label,
            callback = function()
                if self._inbox_menu then UIManager:close(self._inbox_menu) end
                self:_deliverInbox({{ item }})
            end,
        }})
    end

    self._inbox_menu = Menu:new{{
        title       = "Inbox",
        item_table  = menu_items,
        width       = Device.screen:getWidth() - 20,
        height      = Device.screen:getHeight() - 20,
    }}
    UIManager:show(self._inbox_menu)
end

-- Edit the custom download-path template in an input dialog. Validates by
-- rendering a sample book before saving, so an unknown token is rejected here
-- rather than silently falling back to the default layout per download.
function TomeSync:_editDownloadTemplate()
    local current = G_reader_settings:readSetting("tomesync_download_template") or ""
    local dialog
    dialog = InputDialog:new{{
        title       = "Download path template",
        input       = current ~= "" and current
                      or "{{book_type}}/{{series}}/{{volume:00}} - {{title}}",
        description = "Tokens: {{book_type}} {{series}} {{volume}} {{volume:00}} "
                      .. "{{title}} {{author}} \\u{{2014}} wrap in {{Lower(...)}} or "
                      .. "{{Upper(...)}} to force case.\\n"
                      .. "\\"/\\" starts a new folder. The file extension is "
                      .. "appended automatically.\\n"
                      .. "Leave empty to restore the default layout.",
        buttons     = {{{{
            {{
                text     = "Cancel",
                id       = "close",
                callback = function() UIManager:close(dialog) end,
            }},
            {{
                text             = "Save",
                is_enter_default = true,
                callback         = function()
                    local tpl = dialog:getInputText()
                    if tpl == "" then
                        G_reader_settings:delSetting("tomesync_download_template")
                        UIManager:close(dialog)
                        return
                    end
                    local sample = renderDownloadPath(tpl, {{
                        book_type = "novels", series = "Sample Series",
                        volume = 3, title = "Sample Title", author = "Sample Author",
                    }})
                    if not sample then
                        UIManager:show(InfoMessage:new{{
                            text = "Template is invalid (unknown token or "
                                   .. "renders empty) \\u{{2014}} not saved.",
                            timeout = 4,
                        }})
                        return
                    end
                    G_reader_settings:saveSetting("tomesync_download_template", tpl)
                    UIManager:close(dialog)
                    UIManager:show(InfoMessage:new{{
                        text    = "Downloads will be saved as:\\n" .. sample .. ".epub",
                        timeout = 5,
                    }})
                end,
            }},
        }}}},
    }}
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

function TomeSync:_menuItems()
    local in_book = self.ui and self.ui.document

    -- Settings submenu: persistent toggles and diagnostics, set once and
    -- forgotten — kept out of the top level so frequent actions stay reachable.
    local settings_items = {{}}
    table.insert(settings_items, {{
        text         = "Auto-connect WiFi when needed",
        help_text    = "When a TomeSync action needs the server and WiFi is down, "
                       .. "let KOReader re-establish the connection instead of "
                       .. "failing with \\"offline\\". Helps devices that "
                       .. "aggressively sleep WiFi (e.g. PocketBook).",
        checked_func = function() return G_reader_settings:isTrue("tomesync_auto_connect") end,
        callback     = function()
            G_reader_settings:saveSetting("tomesync_auto_connect",
                not G_reader_settings:isTrue("tomesync_auto_connect"))
        end,
    }})
    -- Position pull strategy (like stock kosync): what to do when the server
    -- position differs from this device's on book open.
    local function pullModeItems(key, default)
        local function current()
            return G_reader_settings:readSetting(key) or default
        end
        local items = {{}}
        for _, m in ipairs({{
            {{ "prompt", "Ask before jumping" }},
            {{ "silent", "Jump automatically" }},
            {{ "never",  "Do nothing" }},
        }}) do
            local value, label = m[1], m[2]
            table.insert(items, {{
                text         = label,
                checked_func = function() return current() == value end,
                callback     = function()
                    if value == default then
                        G_reader_settings:delSetting(key)
                    else
                        G_reader_settings:saveSetting(key, value)
                    end
                end,
            }})
        end
        return items
    end
    table.insert(settings_items, {{
        text           = "Server position is ahead",
        help_text      = "What to do on book open when the server position is "
                       .. "further along than this device (you read elsewhere).",
        sub_item_table = pullModeItems("tomesync_pull_forward", "silent"),
    }})
    table.insert(settings_items, {{
        text           = "Server position is behind",
        help_text      = "What to do on book open when the server position is "
                       .. "earlier than this device (e.g. re-reading a section "
                       .. "on another device).",
        sub_item_table = pullModeItems("tomesync_pull_backward", "never"),
    }})
    local function currentTemplate()
        return G_reader_settings:readSetting("tomesync_download_template") or ""
    end
    table.insert(settings_items, {{
        text           = "Download location & naming",
        separator      = true,
        sub_item_table = {{
            {{
                text         = "Default (type and series folders)",
                help_text    = "Downloads land under the home folder as "
                               .. "book-type/series/Vol. N \\u{{2014}} Title; "
                               .. "standalones go under their author instead "
                               .. "of a series folder.",
                checked_func = function() return currentTemplate() == "" end,
                callback     = function()
                    G_reader_settings:delSetting("tomesync_download_template")
                end,
            }},
            {{
                text         = "Flat in home folder",
                help_text    = "Every download lands directly in the home "
                               .. "folder, named \\"Series - NN - Title\\". "
                               .. "Series and volume are dropped for books "
                               .. "that have none.",
                checked_func = function() return currentTemplate() == FLAT_TEMPLATE end,
                callback     = function()
                    G_reader_settings:saveSetting("tomesync_download_template", FLAT_TEMPLATE)
                end,
            }},
            {{
                text         = "Custom template",
                help_text    = "Build the path from tokens: {{book_type}} "
                               .. "{{series}} {{volume}} {{volume:00}} {{title}} "
                               .. "{{author}}, wrapped in {{Lower(...)}} or "
                               .. "{{Upper(...)}} to force case. \\"/\\" starts a "
                               .. "new folder; the file extension is appended "
                               .. "automatically.",
                checked_func = function()
                    local t = currentTemplate()
                    return t ~= "" and t ~= FLAT_TEMPLATE
                end,
                callback     = function()
                    self:_editDownloadTemplate()
                end,
            }},
        }},
    }})

    local sub_items = {{}}

    -- Always-visible items
    table.insert(sub_items, {{
        text     = "Browse series",
        callback = function() self:_browseSeriesMenu() end,
    }})
    table.insert(sub_items, {{
        text     = "Sync reading history",
        callback = function()
            whenConnected(function() self:_syncReadingStats(true) end)
        end,
    }})
    table.insert(sub_items, {{
        text      = "Sync closed books",
        help_text = "Adopt status, rating and progress from books on this "
                  .. "device that TomeSync has never synced (read before Tome, "
                  .. "sideloaded, or opened under another launcher). Only fills "
                  .. "what Tome doesn't already have.",
        callback  = function() self:_sweepLibrary() end,
    }})
    table.insert(sub_items, {{
        text      = "Apply Tome metadata now",
        help_text = "Write Tome's title, author, series, tags, description and "
                  .. "cover for the books on this device into KOReader's custom "
                  .. "metadata. Only books Tome can verify by file hash are "
                  .. "touched; the book files themselves are never modified. "
                  .. "Runs regardless of the automatic setting. Needs "
                  .. "KOReader " .. META_MIN_KOREADER .. " or newer.",
        enabled_func = metaSyncSupported,
        callback  = function() self:_syncMetadata(true) end,
    }})
    -- Inbox: only shown when the server has Send-to-KOReader enabled (set by the
    -- launch poll). Badge shows the pending count.
    if self.inbox_enabled then
        table.insert(sub_items, {{
            text_func = function() return string.format("Inbox (%d)", self.inbox_count or 0) end,
            callback  = function() self:_inboxMenu() end,
        }})
    end
    table.insert(settings_items, {{
        text     = "Test connection",
        callback = function()
            whenConnected(function()
                local ok, result, code = pcall(apiRequest, "GET", "/health")
                if ok and type(code) == "number" and code >= 200 and code < 300 then
                    UIManager:show(InfoMessage:new{{
                        text = "Connected to " .. serverURL()
                               .. "\\nUser: " .. username(),
                        timeout = 4,
                    }})
                else
                    local err = tostring(result or "unknown error")
                    UIManager:show(InfoMessage:new{{
                        text = "Connection failed!\\n" .. serverURL()
                               .. "\\nError: " .. err,
                        timeout = 6,
                    }})
                end
            end)
        end,
    }})
    table.insert(settings_items, {{
        text     = "Re-resolve all books",
        separator = true,
        callback = function()
            self.book_map = {{}}
            self.book_id = nil
            self:_saveState("tomesync_book_map", {{}})
            UIManager:show(InfoMessage:new{{
                text = "All book mappings cleared.\\nRe-open a book to re-resolve.",
                timeout = 3,
            }})
        end,
    }})
    table.insert(settings_items, {{
        text     = "Check for updates",
        callback = function()
            whenConnected(function()
                self:checkForUpdate(function(avail, err)
                    if avail then
                        self:_promptUpdate(avail)
                    elseif avail == false then
                        UIManager:show(InfoMessage:new{{
                            text = "TomeSync is up to date (build " .. BUILD .. ").",
                            timeout = 4,
                        }})
                    else
                        UIManager:show(InfoMessage:new{{
                            text = err or "Update check failed.",
                            timeout = 5,
                        }})
                    end
                end)
            end)
        end,
    }})
    table.insert(settings_items, {{
        text         = "Auto-check for updates on launch",
        checked_func = function() return G_reader_settings:isTrue("tomesync_auto_check") end,
        callback     = function()
            G_reader_settings:saveSetting("tomesync_auto_check",
                not G_reader_settings:isTrue("tomesync_auto_check"))
        end,
    }})
    table.insert(settings_items, {{
        text         = "Auto-sync reading history on launch",
        help_text    = "Pushes KOReader's own page-level reading history to Tome so "
                       .. "your stats include reading from before TomeSync. The first "
                       .. "sync backfills everything (chunked and resumable); later "
                       .. "syncs send only new reading. Reading time and pages only - "
                       .. "never your read/unread status.",
        checked_func = function() return G_reader_settings:isTrue("tomesync_auto_sync_stats") end,
        callback     = function()
            G_reader_settings:saveSetting("tomesync_auto_sync_stats",
                not G_reader_settings:isTrue("tomesync_auto_sync_stats"))
        end,
    }})
    table.insert(settings_items, {{
        text         = "Sync on suspend",
        help_text    = "When the device goes to sleep, catch up anything still "
                       .. "pending - sessions, ratings and (if enabled above) "
                       .. "reading history - so your stats are current in the "
                       .. "morning without waking the device. Only syncs when "
                       .. "WiFi is already connected; enable aggressive sync "
                       .. "below to turn WiFi on first.",
        checked_func = function() return G_reader_settings:isTrue("tomesync_sync_on_suspend") end,
        callback     = function()
            G_reader_settings:saveSetting("tomesync_sync_on_suspend",
                not G_reader_settings:isTrue("tomesync_sync_on_suspend"))
        end,
    }})
    table.insert(settings_items, {{
        text         = "Aggressive sync (turn WiFi on at suspend)",
        help_text    = "If WiFi is off when the device goes to sleep, turn it on, "
                       .. "sync, and let the device power it back down as it "
                       .. "suspends. Uses more battery than plain sync on "
                       .. "suspend. If the device sleeps before the sync "
                       .. "finishes, it completes on the next connection.",
        enabled_func = function() return G_reader_settings:isTrue("tomesync_sync_on_suspend") end,
        checked_func = function() return G_reader_settings:isTrue("tomesync_suspend_wifi") end,
        callback     = function()
            G_reader_settings:saveSetting("tomesync_suspend_wifi",
                not G_reader_settings:isTrue("tomesync_suspend_wifi"))
        end,
    }})
    table.insert(settings_items, {{
        text         = "Apply Tome metadata to this device",
        help_text    = "Keep title, author, series, tags, description and cover "
                       .. "of the books that came from Tome in step with the "
                       .. "Tome library, using KOReader's own custom metadata "
                       .. "(the book files are never modified). Tome is the "
                       .. "source of truth: metadata edited on this device is "
                       .. "overridden. Runs shortly after launch and when WiFi "
                       .. "connects; \\"Apply Tome metadata now\\" runs it on demand. "
                       .. "Needs KOReader " .. META_MIN_KOREADER .. " or newer.",
        enabled_func = metaSyncSupported,
        checked_func = function() return G_reader_settings:isTrue("tomesync_meta_sync") end,
        callback     = function()
            local on = not G_reader_settings:isTrue("tomesync_meta_sync")
            G_reader_settings:saveSetting("tomesync_meta_sync", on)
            if on then self:_syncMetadata(true) end
        end,
    }})
    table.insert(settings_items, {{
        text         = "Apply Tome reading status to this device",
        help_text    = "Mark the books on this device as finished or reading "
                       .. "when their status changes in Tome, for example "
                       .. "after you finished a book on another device. Only a "
                       .. "change in Tome is applied, so a status you set here "
                       .. "by hand stays until then. Books \\"On hold\\" are left "
                       .. "alone. Runs after launch, on wake, when WiFi connects "
                       .. "and with \\"Sync now\\"; the book that is open is "
                       .. "updated after you close it.",
        checked_func = function() return G_reader_settings:nilOrTrue("tomesync_status_sync") end,
        callback     = function()
            local on = not G_reader_settings:nilOrTrue("tomesync_status_sync")
            G_reader_settings:saveSetting("tomesync_status_sync", on)
            if on then
                whenConnected(function() pcall(function() self:_syncStatuses(true) end) end)
            end
        end,
    }})
    table.insert(settings_items, {{
        text         = "Add books Tome does not have",
        help_text    = "A book on this device that is not in your Tome library "
                       .. "gets an entry in Tome without the file, so its "
                       .. "position, reading time and highlights sync like any "
                       .. "other book. Only you see such an entry. It is made "
                       .. "after a few page turns or with \\"Sync now\\"; a "
                       .. "file you only open and close makes none. Off: such "
                       .. "books are not synced.",
        checked_func = function() return G_reader_settings:nilOrTrue("tomesync_add_unknown_books") end,
        callback     = function()
            G_reader_settings:saveSetting("tomesync_add_unknown_books",
                not G_reader_settings:nilOrTrue("tomesync_add_unknown_books"))
        end,
    }})
    -- Idle cap: how long a single page may count before the rest of the gap is
    -- treated as the device sitting awake unread (fell asleep, cover open).
    local function idleCapItems()
        local function current()
            local m = G_reader_settings:readSetting("tomesync_idle_cap_minutes")
            if m == nil then m = IDLE_CAP_DEFAULT_MINUTES end
            return m
        end
        local items = {{}}
        for _, entry in ipairs({{
            {{ 5,  "5 minutes" }},
            {{ 10, "10 minutes (default)" }},
            {{ 15, "15 minutes" }},
            {{ 30, "30 minutes" }},
            {{ 0,  "Off - count wall-clock time" }},
        }}) do
            local value, label = entry[1], entry[2]
            table.insert(items, {{
                text         = label,
                checked_func = function() return current() == value end,
                callback     = function()
                    if value == IDLE_CAP_DEFAULT_MINUTES then
                        G_reader_settings:delSetting("tomesync_idle_cap_minutes")
                    else
                        G_reader_settings:saveSetting("tomesync_idle_cap_minutes", value)
                    end
                end,
            }})
        end
        return items
    end
    table.insert(settings_items, {{
        text           = "Idle time cap",
        separator      = true,
        help_text      = "Longest gap between page turns that still counts as "
                       .. "reading. If the device is left awake without turning "
                       .. "pages - you fell asleep, or the cover did not put it "
                       .. "to sleep - time beyond the cap is not booked to the "
                       .. "reading session.",
        sub_item_table = idleCapItems(),
    }})
    table.insert(settings_items, {{
        text_func      = function() return "Device name: " .. deviceName() end,
        separator      = true,
        help_text      = "The label Tome shows for this device (reading log, "
                       .. "\\"Where you read\\"). Defaults to the device model; "
                       .. "set a name if you use several devices of the same "
                       .. "kind.",
        keep_menu_open = true,
        callback       = function() self:_editDeviceName() end,
    }})
    table.insert(settings_items, {{
        text_func      = function()
            local custom = G_reader_settings:readSetting("tomesync_server_url")
            return "Server URL: " .. primaryURL() .. (custom and " (custom)" or "")
        end,
        help_text      = "The address of your Tome server, e.g. "
                       .. "http://192.168.1.10:8080 or "
                       .. "https://tome.example.com. The plugin download bakes "
                       .. "this in for you; set it here if the server has "
                       .. "moved. Clear it to restore the baked-in default.",
        keep_menu_open = true,
        callback       = function()
            self:_editStringSetting("tomesync_server_url", "Server URL",
                DEFAULT_SERVER_URL, "Your Tome instance address.")
        end,
    }})
    table.insert(settings_items, {{
        text_func      = function()
            local fb = fallbackURL()
            if not fb then return "Fallback server URL: none" end
            local active = serverURL() == fb
            return "Fallback server URL: " .. fb .. (active and " (in use)" or "")
        end,
        help_text      = "A second address for the same Tome server, tried "
                       .. "when the server URL does not answer - for example "
                       .. "the LAN address at home when the main URL only "
                       .. "works from outside (a router without hairpin NAT, "
                       .. "a VPN address). Whichever address answered last "
                       .. "is tried first, so after a network change the "
                       .. "plugin switches once and sticks with it. Leave "
                       .. "empty if you only use one address.",
        keep_menu_open = true,
        callback       = function()
            self:_editStringSetting("tomesync_fallback_url", "Fallback server URL",
                "e.g. http://192.168.1.10:8080",
                "Optional. Tried when the server URL does not answer.", "none")
        end,
    }})
    table.insert(settings_items, {{
        text_func      = function() return "Account: " .. username() end,
        help_text      = "The Tome account this device syncs as. It is decided "
                       .. "by the API key, not editable here - use \\"Sign in "
                       .. "with code\\" below to switch accounts.",
        keep_menu_open = true,
        callback       = function()
            local paired = G_reader_settings:readSetting("tomesync_api_key") ~= nil
            UIManager:show(InfoMessage:new{{
                text = "Account: " .. username()
                       .. "\\nServer: " .. serverURL()
                       .. "\\nAPI key: " .. (paired and "paired on this device"
                                                    or "baked in at download"),
                timeout = 5,
            }})
        end,
    }})
    table.insert(settings_items, {{
        text           = "Sign in with code",
        help_text      = "Connect this device to a Tome account without typing "
                       .. "any credentials: the plugin shows a short code, you "
                       .. "enter it in the Tome web UI (Settings > Security > "
                       .. "Quick Connect), and the device receives its own API "
                       .. "key. Use this after changing the server URL, or to "
                       .. "switch accounts.",
        keep_menu_open = true,
        callback       = function() self:_signInWithCode() end,
    }})
    table.insert(settings_items, {{
        text           = "Reset connection to baked-in defaults",
        help_text      = "Forget the server URLs, API key and account set on "
                       .. "this device and go back to what was baked in when "
                       .. "the plugin was downloaded.",
        enabled_func   = function() return hasOverrides() end,
        keep_menu_open = true,
        callback       = function()
            UIManager:show(ConfirmBox:new{{
                text = "Reset server URLs, API key and account to the baked-in "
                       .. "defaults?",
                ok_text = "Reset",
                ok_callback = function() self:_resetConnection() end,
            }})
        end,
    }})

    -- In-book items
    if in_book then
        table.insert(sub_items, {{
            text     = "Download full series",
            callback = function() self:_downloadCurrentBookSeries(false) end,
        }})
        table.insert(sub_items, {{
            text     = "Download rest of series",
            callback = function() self:_downloadCurrentBookSeries(true) end,
        }})
        table.insert(sub_items, {{
            text         = "Sync now",
            callback     = function()
                whenConnected(function()
                    -- A book Tome does not know yet: look it up again now,
                    -- and have Tome add it, without waiting for page turns
                    -- or for the last miss to age.
                    if not self.book_id and self._reader_ready
                            and self.ui and self.ui.document then
                        pcall(function() self:_tryResolve(true) end)
                        if self.book_id then self:_initSession() end
                    end
                    if self.book_id then
                        self:_syncPositionNow()
                        self:_syncAnnotations()
                        self:_pushRatingOnLeave()
                    end
                    self:_flushPendingSessions()
                    self:_flushPendingRatings()
                    self:_pushDeviceBooks(true)
                    pcall(function() self:_syncStatuses(true) end)
                    pcall(BedtimeCard.sync, self, true)
                    local pending = #self.pending_sessions
                    local msg
                    if self.book_id then
                        local pct = self:_getCurrentPercentage()
                        msg = string.format("Synced: %.1f%%", pct * 100)
                    elseif not G_reader_settings:nilOrTrue("tomesync_add_unknown_books") then
                        msg = "This book is not in Tome (position not synced).\\n"
                           .. "Settings > \\"Add books Tome does not have\\" is off."
                    elseif TomeSync.add_unsupported then
                        msg = "This book is not in Tome (position not synced).\\n"
                           .. "Update Tome to have books added from this device."
                    else
                        msg = "Book not resolved (position not synced)"
                    end
                    if pending > 0 then
                        msg = msg .. string.format("\\n%d session(s) still pending", pending)
                    end
                    UIManager:show(InfoMessage:new{{
                        text = msg,
                        timeout = 4,
                    }})
                end)
            end,
        }})
        -- Only for a book Tome holds no file for.
        if self:_canOfferUpload() then
            table.insert(sub_items, {{
                text      = "Upload this book to Tome",
                help_text = "Tome has no file for this book, only your reading "
                            .. "of it. This sends the file, and the book joins "
                            .. "your Tome library with your reading on it. "
                            .. "Nothing is ever uploaded without a tap here.",
                callback  = function() self:_uploadBook() end,
            }})
        end
        table.insert(sub_items, {{
            text = self.enabled and "Tracking: on (tap to pause)"
                or "Tracking: paused (tap to resume)",
            help_text = "Pauses all automatic tracking and syncing — sessions, "
                        .. "position, highlights — until resumed. Resets to on "
                        .. "when KOReader restarts.",
            callback = function()
                self.enabled = not self.enabled
                UIManager:show(InfoMessage:new{{
                    text    = self.enabled and "TomeSync tracking resumed."
                        or "Tracking paused for this session.\\nTurns back on at next KOReader start.",
                    timeout = 3,
                }})
            end,
        }})
        table.insert(sub_items, {{
            separator = true,
            text_func = function()
                local n = #self.pending_sessions
                if n > 0 then
                    return string.format("Pending sessions (%d)", n)
                end
                return "Pending sessions (0)"
            end,
            callback = function()
                local n = #self.pending_sessions
                if n == 0 then
                    UIManager:show(InfoMessage:new{{
                        text = "No pending sessions.",
                        timeout = 3,
                    }})
                else
                    local lines = string.format("%d session(s) waiting to sync.\\n", n)
                    for i, s in ipairs(self.pending_sessions) do
                        if i > 5 then lines = lines .. "\\n..."; break end
                        lines = lines .. string.format("\\n%s (%s)",
                            s.started_at or "?", s.device or "?")
                    end
                    UIManager:show(InfoMessage:new{{
                        text = lines,
                        timeout = 8,
                    }})
                end
            end,
        }})
    end

    table.insert(sub_items, {{
        text_func = function()
            local s, p, r = self:_syncCodeItems(false)
            local n = #s + #p + #r
            if n > 0 then return string.format("Show sync code (%d)", n) end
            return "Show sync code"
        end,
        help_text = "Hands the reading done while offline to a phone that is "
                 .. "online: sessions, positions and ratings that could not "
                 .. "be sent are shown as a QR code. Scan it with the Tome app "
                 .. "or the web UI (Settings > KOReader > Scan a sync code). "
                 .. "Nothing is removed here; the next WiFi sync still runs "
                 .. "and Tome ignores what it already has.",
        callback = function() self:_showSyncCode() end,
    }})
    table.insert(sub_items, BedtimeCard.menuItem(self))
    table.insert(sub_items, {{
        text           = "Settings",
        sub_item_table = settings_items,
    }})
    table.insert(sub_items, {{
        text     = "About",
        callback = function()
            UIManager:show(InfoMessage:new{{
                text    = "TomeSync " .. SEMVER .. " (build " .. BUILD .. ")"
                          .. "\\nSyncs with your Tome library.",
                timeout = 4,
            }})
        end,
    }})

    return sub_items
end

function TomeSync:addToMainMenu(menu_items)
    menu_items.tomesync = {{
        text = "TomeSync",
        -- Rebuilt each open so the Inbox badge/visibility reflects the latest
        -- poll rather than the state frozen at init().
        sub_item_table_func = function() return self:_menuItems() end,
    }}
end

-- Show the full TomeSync menu as a standalone popup (used by the "Open menu"
-- gesture). Reuses _menuItems() so it always matches the wrench-menu contents.
-- The plain Menu widget has no checkboxes or nested tables (TouchMenu-only),
-- so toggles get their state appended to the label and submenus open as
-- another popup.
function TomeSync:_openMenu()
    self:_showPopupMenu("TomeSync", self:_menuItems())
end

function TomeSync:_showPopupMenu(title, raw)
    local items = {{}}
    for _, it in ipairs(raw) do
        local orig      = it.callback
        local sub       = it.sub_item_table
        local text_func = it.text_func
        if it.checked_func and not text_func then
            local base, checked_func = it.text, it.checked_func
            text_func = function()
                return base .. (checked_func() and ": on" or ": off")
            end
        elseif sub and not text_func then
            text_func = function() return it.text .. " \\u{{25B8}}" end
        end
        table.insert(items, {{
            text      = it.text,
            text_func = text_func,
            callback  = function()
                if self._gesture_menu then UIManager:close(self._gesture_menu) end
                if sub then
                    self:_showPopupMenu(it.text, sub)
                elseif orig then
                    orig()
                end
            end,
        }})
    end
    self._gesture_menu = Menu:new{{
        title       = title,
        item_table  = items,
        width       = Device.screen:getWidth() - 20,
        height      = Device.screen:getHeight() - 20,
    }}
    UIManager:show(self._gesture_menu)
end

logger.info("TomeSync: main_impl.lua loaded successfully, returning plugin class")
return TomeSync
'''
