import json
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend import __version__
from backend.core.database import get_db
from backend.core.ratings import validate_rating
from backend.core.security import get_current_user
from backend.core.permissions import require_role, visible_book_or_404
from backend.services.hardcover_sync import nudge as hardcover_nudge
from backend.services.book_progress import (
    upsert_position, clear_position, restart_reading, reset_hardcover_read_state,
)
from backend.models.user import User, UserPermission
from backend.models.user_book_status import UserBookStatus
from backend.models.tome_sync import ReadingSession, TomeSyncPosition
from backend.services.audit import audit

router = APIRouter()


# ── Reading status ──────────────────────────────────────────────────────────

class StatusOut(BaseModel):
    book_id: int
    status: str
    progress_pct: Optional[float]
    cfi: Optional[str] = None
    rating: Optional[float] = None
    review: Optional[str] = None
    updated_at: Optional[str]

    model_config = {"from_attributes": True}


class StatusIn(BaseModel):
    status: str
    progress_pct: Optional[float] = None
    cfi: Optional[str] = None
    # Set by the web reader on its automatic saves. Under it a finished book
    # stays finished (the same sticky rule device position sync uses): status,
    # finished_at and progress_pct are kept, only the position moves. Without
    # it (book page, API clients) a non-"read" status un-finishes as before.
    autosave: bool = False


class RatingIn(BaseModel):
    rating: Optional[float] = None  # 1–5 in half-star steps, or null to clear
    review: Optional[str] = None    # free-text; null leaves it unchanged


def _status_out(row: UserBookStatus) -> StatusOut:
    return StatusOut(
        book_id=row.book_id,
        status=row.status,
        progress_pct=row.progress_pct,
        cfi=row.cfi,
        rating=row.rating,
        review=row.review,
        updated_at=str(row.updated_at),
    )


@router.get("/books/{book_id}/status", response_model=StatusOut)
def get_book_status(
    book_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    visible_book_or_404(db, current_user, book_id)
    row = db.query(UserBookStatus).filter_by(user_id=current_user.id, book_id=book_id).first()
    if not row:
        return StatusOut(book_id=book_id, status="unread", progress_pct=None, cfi=None, updated_at=None)
    return _status_out(row)


@router.put("/books/{book_id}/rating", response_model=StatusOut)
def set_book_rating(
    book_id: int,
    body: RatingIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set or clear the current user's rating/review for a book.

    Rating and review live on the same per-user-per-book row as reading status,
    so rating a book you've never opened just creates an 'unread' row.
    """
    validate_rating(body.rating)
    visible_book_or_404(db, current_user, book_id)

    raw = body.model_dump(exclude_unset=True)
    row = db.query(UserBookStatus).filter_by(user_id=current_user.id, book_id=book_id).first()
    if not row:
        row = UserBookStatus(user_id=current_user.id, book_id=book_id, status="unread")
        db.add(row)

    rating_changed = "rating" in raw and body.rating != row.rating
    if "rating" in raw:
        row.rating = body.rating
        row.rated_at = datetime.utcnow() if body.rating is not None else None
    if "review" in raw:
        row.review = (body.review or None)
    db.commit()
    db.refresh(row)
    if rating_changed:
        hardcover_nudge()
    return _status_out(row)


@router.put("/books/{book_id}/status", response_model=StatusOut)
def set_book_status(
    book_id: int,
    body: StatusIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if body.status not in ("unread", "reading", "read", "shelved", "want_to_read"):
        raise HTTPException(400, "status must be unread, reading, read, shelved, or want_to_read")
    book = visible_book_or_404(db, current_user, book_id)
    row = db.query(UserBookStatus).filter_by(user_id=current_user.id, book_id=book_id).first()
    if body.status == "reading" and body.progress_pct is not None and body.progress_pct >= 0.99:
        # The same finish rule the device paths use (book_progress): a
        # position at 99% or more is a finished book. Without it a client
        # that only reports positions (the iPhone app, API scripts) left the
        # book "reading" at 100% for good.
        body.status = "read"
        body.progress_pct = 1.0
    # Only overwrite progress_pct/cfi when explicitly sent (not just defaulting to None)
    raw = body.model_dump(exclude_unset=True)
    if row and body.autosave and row.status == "read" and body.status != "read":
        # Reader autosave on a finished book: sticky, like the device path
        # (book_progress.apply_progress_to_status). A late or re-read page
        # save never un-finishes the book; only the resume position follows.
        if 'cfi' in raw and body.cfi is not None:
            row.cfi = body.cfi
        row.updated_at = datetime.utcnow()
    elif row:
        was_read = row.status == "read"
        # finished_at marks the transition into "read" (updated_at is useless as
        # a finish date — it moves on every rating/CFI write) and clears when
        # the user un-finishes the book.
        if body.status == "read" and not was_read:
            row.finished_at = datetime.utcnow()
            hardcover_nudge()
        elif body.status != "read":
            row.finished_at = None
        if was_read and body.status != "read":
            # Leaving "read" ends that read-through for the Hardcover mirror.
            reset_hardcover_read_state(row)
        row.status = body.status
        if body.status == 'unread':
            row.progress_pct = None
            row.cfi = None
            # Drop the synced device position too, or the device re-pulls it on
            # open and the "unread" reset silently un-does itself.
            clear_position(db, user_id=current_user.id, book_id=book_id)
        elif body.status == "reading" and was_read and 'progress_pct' not in raw:
            # "Reading again": start over from page one. A client that sends
            # an explicit position (API users) keeps its own bookmark instead.
            restart_reading(db, row)
            if 'cfi' in raw:
                row.cfi = body.cfi
        else:
            if 'progress_pct' in raw:
                row.progress_pct = body.progress_pct
            if 'cfi' in raw:
                row.cfi = body.cfi
        row.updated_at = datetime.utcnow()
    else:
        row = UserBookStatus(
            user_id=current_user.id,
            book_id=book_id,
            status=body.status,
            progress_pct=body.progress_pct,
            cfi=body.cfi,
            finished_at=datetime.utcnow() if body.status == "read" else None,
            updated_at=datetime.utcnow(),
        )
        db.add(row)
    db.commit()
    db.refresh(row)

    # ── Sync position to TomeSyncPosition (for KOReader pickup) ─────────────
    # progress_pct is a 0–1 fraction end-to-end (API field, UserBookStatus.progress_pct,
    # and TomeSyncPosition.percentage), so no scaling is needed.
    if body.progress_pct is not None or body.cfi is not None:
        # Upsert against the UNIQUE(user, book) constraint so a device heartbeat
        # racing this write can't fork a duplicate position row. Preserve the
        # partial-update semantics: only overwrite the fields actually sent.
        existing = db.query(TomeSyncPosition).filter(
            TomeSyncPosition.user_id == current_user.id,
            TomeSyncPosition.book_id == book_id,
        ).first()
        pct = body.progress_pct if body.progress_pct is not None else (
            existing.percentage if existing else 0.0
        )
        cfi = body.cfi if body.cfi is not None else (
            existing.progress if existing else None
        )
        upsert_position(
            db, user_id=current_user.id, book_id=book_id,
            percentage=pct, progress=cfi, device="web",
        )
        db.commit()

    # ── Web reader session tracking ──────────────────────────────────────────
    _track_web_reading_session(
        db=db,
        user_id=current_user.id,
        book_id=book_id,
        status=body.status,
        progress_pct=body.progress_pct,
    )

    return _status_out(row)


def _track_web_reading_session(
    *,
    db: Session,
    user_id: int,
    book_id: int,
    status: str,
    progress_pct: Optional[float],
) -> None:
    """Create or extend a ReadingSession for the web reader.

    Called after every status update from the browser.  The web reader
    calls PUT /api/books/{book_id}/status every ~1.5 s while the book is
    open, so we treat any call within the last 5 minutes as a continuation
    of the same session rather than a new one.
    """
    now: datetime = datetime.utcnow()
    cutoff: datetime = now - timedelta(minutes=5)

    if status == "reading" and progress_pct is not None:
        progress_fraction: float = progress_pct

        # Look for a recent open session to extend
        recent: Optional[ReadingSession] = (
            db.query(ReadingSession)
            .filter(
                ReadingSession.user_id == user_id,
                ReadingSession.book_id == book_id,
                ReadingSession.device == "web",
                ReadingSession.ended_at >= cutoff,
            )
            .order_by(ReadingSession.ended_at.desc())
            .first()
        )

        if recent is not None:
            recent.ended_at = now
            recent.duration_seconds = int((recent.ended_at - recent.started_at).total_seconds())
            recent.progress_end = progress_fraction
        else:
            db.add(
                ReadingSession(
                    user_id=user_id,
                    book_id=book_id,
                    started_at=now,
                    ended_at=now,
                    duration_seconds=0,
                    progress_start=progress_fraction,
                    progress_end=progress_fraction,
                    pages_turned=None,
                    device="web",
                )
            )
        db.commit()

    elif status == "read":
        # Book marked as finished — close any dangling session
        recent = (
            db.query(ReadingSession)
            .filter(
                ReadingSession.user_id == user_id,
                ReadingSession.book_id == book_id,
                ReadingSession.device == "web",
                ReadingSession.ended_at >= cutoff,
            )
            .order_by(ReadingSession.ended_at.desc())
            .first()
        )

        if recent is not None:
            recent.ended_at = now
            recent.duration_seconds = int((recent.ended_at - recent.started_at).total_seconds())
            db.commit()


# ── KOSync progress linking ──────────────────────────────────────────────────

class KOSyncProgressOut(BaseModel):
    document: str
    percentage: float
    device: Optional[str]
    timestamp: int
    # What the reader called the file, when it sent metadata.
    title: Optional[str] = None


class KOSyncStatusOut(BaseModel):
    linked: bool
    percentage: Optional[float] = None
    device: Optional[str] = None
    timestamp: Optional[int] = None
    unlinked_documents: list[KOSyncProgressOut] = []


@router.get("/books/{book_id}/kosync-progress", response_model=KOSyncStatusOut)
def get_book_kosync_progress(
    book_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from backend.models.kosync import KOSyncUser, KOSyncProgress, KOSyncDocumentMap

    shown = visible_book_or_404(db, current_user, book_id)
    kosync_user = db.query(KOSyncUser).filter(KOSyncUser.username == current_user.username).first()
    if not kosync_user:
        # No KOSync account, but the KOReader plugin may have made records
        # without a file for this user: those can be linked here too.
        return KOSyncStatusOut(
            linked=False, unlinked_documents=_plugin_made_documents(db, current_user, shown, set()))

    # Check if this book is already linked to a document
    doc_map = db.query(KOSyncDocumentMap).filter(
        KOSyncDocumentMap.tome_user_id == current_user.id,
        KOSyncDocumentMap.book_id == book_id,
    ).first()

    if doc_map:
        progress = db.query(KOSyncProgress).filter(
            KOSyncProgress.user_id == kosync_user.id,
            KOSyncProgress.document == doc_map.document,
        ).first()
        if progress:
            return KOSyncStatusOut(
                linked=True,
                percentage=progress.percentage,
                device=progress.device,
                timestamp=progress.timestamp,
            )
        # Linked but no matching progress — fall through to show unlinked docs

    # Return all unlinked documents (not mapped to any book for this user)
    all_progress = db.query(KOSyncProgress).filter(
        KOSyncProgress.user_id == kosync_user.id,
    ).all()

    # A document that only has a file-less book (made from the reader's
    # metadata) is still on offer: linking it here is how the real book takes
    # that record over once the file is in the library.
    from backend.models.book import BOOK_NO_FILE, Book
    from backend.services.kosync_books import titles_for

    mapped_docs = {
        m.document for m, book_status in (
            db.query(KOSyncDocumentMap, Book.status)
            .join(Book, Book.id == KOSyncDocumentMap.book_id)
            .filter(KOSyncDocumentMap.tome_user_id == current_user.id)
            .all()
        )
        if book_status != BOOK_NO_FILE or m.book_id == book_id
    }

    open_progress = [p for p in all_progress if p.document not in mapped_docs]
    titles = titles_for(db, current_user.id, [p.document for p in open_progress])
    unlinked = [
        KOSyncProgressOut(
            document=p.document,
            percentage=p.percentage,
            device=p.device,
            timestamp=p.timestamp,
            title=titles.get(p.document),
        )
        for p in open_progress
    ]

    unlinked += _plugin_made_documents(db, current_user, shown, {p.document for p in all_progress})
    return KOSyncStatusOut(linked=False, unlinked_documents=unlinked)


def _plugin_made_documents(db: Session, user: User, shown, known: set[str]) -> list[KOSyncProgressOut]:
    """Files the KOReader plugin synced before Tome had the book: documents of
    this user that point at a record without a file and that no KOSync push
    stands for (those are in ``known`` and listed from their progress). Only
    offered on a library book: that is the one that can take a record over."""
    from backend.models.book import BOOK_ACTIVE, BOOK_NO_FILE, Book
    from backend.models.kosync import KOSyncDocumentMap
    from backend.models.tome_sync import TomeSyncPosition
    from backend.services.kosync_books import titles_for

    if shown.status != BOOK_ACTIVE:
        return []
    rows = (
        db.query(KOSyncDocumentMap, Book)
        .join(Book, Book.id == KOSyncDocumentMap.book_id)
        .filter(
            KOSyncDocumentMap.tome_user_id == user.id,
            Book.status == BOOK_NO_FILE,
            Book.added_by == user.id,
        )
        .order_by(KOSyncDocumentMap.id.desc())
        .all()
    )
    rows = [(m, b) for m, b in rows if m.document not in known]
    if not rows:
        return []
    positions = {
        p.book_id: p for p in db.query(TomeSyncPosition).filter(
            TomeSyncPosition.user_id == user.id,
            TomeSyncPosition.book_id.in_({b.id for _m, b in rows}),
        )
    }
    titles = titles_for(db, user.id, [m.document for m, _b in rows])
    out = []
    for doc_map, old in rows:
        pos = positions.get(old.id)
        when = (pos.updated_at if pos else None) or old.added_at
        out.append(KOSyncProgressOut(
            document=doc_map.document,
            percentage=pos.percentage if pos else 0.0,
            device=pos.device if pos else None,
            timestamp=int(when.replace(tzinfo=timezone.utc).timestamp()) if when else 0,
            title=titles.get(doc_map.document) or old.title,
        ))
    return out


class LinkKOSyncBody(BaseModel):
    document: str


@router.post("/books/{book_id}/link-kosync", status_code=200)
def link_kosync_document(
    book_id: int,
    body: LinkKOSyncBody,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from backend.models.kosync import KOSyncUser, KOSyncProgress, KOSyncDocumentMap

    from backend.services.kosync_stats import attach_sessions, has_sessions_for

    # The user's progress and sessions end up on this book, so it has to be
    # one they can see (same answer as a missing book).
    book = visible_book_or_404(db, current_user, book_id)

    from backend.models.book import BOOK_ACTIVE, BOOK_NO_FILE, Book
    from backend.services.kosync_books import take_over

    # Upsert document map
    existing = db.query(KOSyncDocumentMap).filter(
        KOSyncDocumentMap.tome_user_id == current_user.id,
        KOSyncDocumentMap.document == body.document,
    ).first()
    previous_book_id = existing.book_id if existing else None
    # The record without a file this document has had until now, made from
    # the reader's metadata by a KOSync push or by the KOReader plugin.
    previous = db.get(Book, previous_book_id) if previous_book_id else None
    fileless = (
        previous if previous is not None and previous.id != book_id
        and previous.status == BOOK_NO_FILE and previous.added_by == current_user.id
        and book.status == BOOK_ACTIVE else None
    )

    kosync_user = db.query(KOSyncUser).filter(KOSyncUser.username == current_user.username).first()
    if not kosync_user and fileless is None:
        raise HTTPException(400, "No KOSync account linked")

    progress = db.query(KOSyncProgress).filter(
        KOSyncProgress.user_id == kosync_user.id,
        KOSyncProgress.document == body.document,
    ).first() if kosync_user else None
    # A reader can upload sessions, clippings or book stats for a file it
    # never synced a position for.
    from backend.services.kosync_clippings import has_clippings_for
    from backend.services.kosync_stats import has_snapshot_for
    if (not progress and fileless is None and not has_sessions_for(db, current_user.id, body.document)
            and not has_clippings_for(db, current_user.id, body.document)
            and not has_snapshot_for(db, current_user.id, body.document)):
        raise HTTPException(404, "Document not found in sync history")

    # The real book takes the document over from that record, and with its
    # last document the reading recorded on it by any path (KOSync pushes
    # and the KOReader plugin alike).
    taken = fileless is not None and take_over(db, current_user, fileless, book, body.document)
    if existing:
        existing.book_id = book_id
    else:
        db.add(KOSyncDocumentMap(
            tome_user_id=current_user.id,
            document=body.document,
            book_id=book_id,
        ))
    # Reading sessions uploaded for this document follow the link (also when
    # it corrects an earlier wrong one).
    attach_sessions(db, current_user.id, body.document, book_id, relink=True)
    # So do the logged progress pushes (the book page's progress line).
    from backend.services.kosync_stats import attach_history
    attach_history(db, current_user.id, body.document, book_id, relink=True)

    # The document may have had a file-less book until now (made from the
    # reader's metadata). With nothing left on it, this book takes over its
    # status row and the empty record goes.
    from backend.services.kosync_books import hand_over, remember_document
    leftover = None if taken else hand_over(db, current_user, previous_book_id, book_id)
    remember_document(db, current_user.id, body.document)
    from backend.api.kosync import clear_pending_links
    clear_pending_links(db, current_user.id, book_id)

    # Shared sticky-completion rule — same semantics as a KOSync push landing
    # on an already-linked book (position-sync: tracks the report, downward
    # included; never un-finishes a read book; finishes at 0.99).
    if progress:
        from backend.services.book_progress import apply_progress_to_status
        apply_progress_to_status(
            db, user_id=current_user.id, book_id=book_id,
            pct=progress.percentage, monotonic=False,
        )

    db.commit()
    if leftover is not None:
        from backend.api.books import _delete_book_record
        _delete_book_record(leftover, db, current_user)
    return {"ok": True}


# ── User management (admin only) ────────────────────────────────────────────

def require_admin(current_user: User = Depends(get_current_user)) -> User:
    require_role(current_user, "admin")
    return current_user


class PermissionsSchema(BaseModel):
    can_upload: bool = False
    can_download: bool = True
    can_edit_metadata: bool = False
    can_delete_books: bool = False
    can_manage_libraries: bool = False
    can_manage_tags: bool = False
    can_manage_series: bool = False
    can_manage_users: bool = False
    can_approve_bindery: bool = False
    can_view_stats: bool = True
    can_use_opds: bool = True
    can_use_kosync: bool = True
    can_share: bool = False
    can_bulk_operations: bool = False

    model_config = {"from_attributes": True}


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    is_active: bool
    is_admin: bool
    role: str
    created_at: str
    permissions: Optional[PermissionsSchema]
    # Content restrictions (issue #190)
    excluded_tags: list[str] = []
    download_limit: Optional[int] = None

    model_config = {"from_attributes": True}


def _stored_excluded_tags(user: User) -> list[str]:
    """The admin-entered tag list as stored (original casing), for display."""
    if not user.excluded_tags:
        return []
    try:
        raw = json.loads(user.excluded_tags)
    except (ValueError, TypeError):
        return []
    return [t for t in raw if isinstance(t, str)]


class UserCreate(BaseModel):
    username: str
    email: str
    password: str
    is_admin: bool = False
    role: str = "guest"


class UserUpdate(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    is_active: Optional[bool] = None
    is_admin: Optional[bool] = None
    role: Optional[str] = None


@router.get("/users/list")
def list_users_simple(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return minimal user list for filter dropdowns and library sharing.

    Members need this to share their private libraries with individual users;
    it exposes only id/username/role, no sensitive fields.
    """
    require_role(current_user, "member")
    users = db.query(User).filter(User.is_active == True).all()
    return [
        {
            "id": u.id,
            "username": u.username,
            "role": "admin" if u.is_admin else u.role,
        }
        for u in users
    ]


@router.get("/users", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    users = db.query(User).order_by(User.created_at).all()
    result = []
    for u in users:
        perms = u.permissions
        result.append(
            UserOut(
                id=u.id,
                username=u.username,
                email=u.email,
                is_active=u.is_active,
                is_admin=u.is_admin,
                role="admin" if u.is_admin else u.role,
                created_at=str(u.created_at),
                permissions=PermissionsSchema.model_validate(perms) if perms else None,
                excluded_tags=_stored_excluded_tags(u),
                download_limit=u.download_limit,
            )
        )
    return result


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    if db.query(User).filter(User.username == body.username).first():
        raise HTTPException(400, "Username already taken")
    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(400, "Email already taken")
    hashed = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt()).decode()
    # Keep is_admin and role in sync
    effective_is_admin = body.is_admin or body.role == "admin"
    effective_role = "admin" if effective_is_admin else body.role
    user = User(
        username=body.username,
        email=body.email,
        hashed_password=hashed,
        is_admin=effective_is_admin,
        role=effective_role,
        must_change_password=True,  # Force password change on first login
    )
    db.add(user)
    db.flush()
    perms = UserPermission(user_id=user.id)
    db.add(perms)
    db.commit()
    db.refresh(user)
    audit(db, "users.created", user_id=admin.id, username=admin.username,
          resource_type="user", resource_id=user.id, resource_title=user.username,
          details={"is_admin": user.is_admin, "role": user.role})
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        is_active=user.is_active,
        is_admin=user.is_admin,
        role="admin" if user.is_admin else user.role,
        created_at=str(user.created_at),
        permissions=PermissionsSchema.model_validate(user.permissions),
        excluded_tags=_stored_excluded_tags(user),
        download_limit=user.download_limit,
    )


def _active_admin_count(db: Session, *, exclude_id: Optional[int] = None) -> int:
    """Number of users who can currently log in and act as admin."""
    q = db.query(User).filter(User.is_admin == True, User.is_active == True)  # noqa: E712
    if exclude_id is not None:
        q = q.filter(User.id != exclude_id)
    return q.count()


def _guard_last_admin(db: Session, user: User, *, demote: bool, deactivate: bool) -> None:
    """Refuse a change that would leave the instance with no usable admin."""
    if not (user.is_admin and user.is_active):
        return
    if not (demote or deactivate):
        return
    if _active_admin_count(db, exclude_id=user.id) == 0:
        raise HTTPException(400, "Cannot remove the last admin")


def _update_details(body: UserUpdate, devices_revoked: int) -> dict:
    """Audit details for a user update. The new password itself is never logged."""
    details = body.model_dump(exclude_unset=True)
    if details.pop("password", None) is not None:
        details["password_changed"] = True
        if devices_revoked:
            details["devices_revoked"] = devices_revoked
    return details


@router.put("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    body: UserUpdate,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    if body.username is not None:
        user.username = body.username
    if body.email is not None:
        user.email = body.email
    devices_revoked = 0
    if body.password is not None:
        user.hashed_password = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt()).decode()
        # Logins do not expire, so a reset password signs the user out of every
        # browser and app (an admin resetting their own keeps this browser).
        from backend.services.client_devices import revoke_all
        keep = getattr(request.state, "device_id", None) if user.id == admin.id else None
        devices_revoked = revoke_all(db, user.id, keep_id=keep)
    # Work out the prospective admin/active state, then refuse if it would
    # leave the instance with no usable admin (single-user self-demotion footgun).
    if body.role is not None and body.is_admin is None:
        would_be_admin = body.role == "admin"
    elif body.is_admin is not None:
        would_be_admin = body.is_admin or body.role == "admin"
    else:
        would_be_admin = user.is_admin
    would_be_active = body.is_active if body.is_active is not None else user.is_active
    _guard_last_admin(
        db, user,
        demote=not would_be_admin,
        deactivate=not would_be_active,
    )
    if body.is_active is not None:
        user.is_active = body.is_active
    # Keep is_admin and role in sync
    if body.role is not None and body.is_admin is None:
        # role changed without explicit is_admin — derive is_admin from new role
        user.role = body.role
        user.is_admin = body.role == "admin"
    elif body.is_admin is not None and body.role is None:
        # is_admin changed without explicit role — derive role from is_admin
        user.is_admin = body.is_admin
        user.role = "admin" if body.is_admin else ("guest" if user.role == "admin" else user.role)
    elif body.is_admin is not None and body.role is not None:
        # Both specified — honour both; role wins for the role field
        user.is_admin = body.is_admin or body.role == "admin"
        user.role = "admin" if user.is_admin else body.role
    db.commit()
    db.refresh(user)
    audit(db, "users.updated", user_id=admin.id, username=admin.username,
          resource_type="user", resource_id=user.id, resource_title=user.username,
          details=_update_details(body, devices_revoked))
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        is_active=user.is_active,
        is_admin=user.is_admin,
        role="admin" if user.is_admin else user.role,
        created_at=str(user.created_at),
        permissions=PermissionsSchema.model_validate(user.permissions) if user.permissions else None,
        excluded_tags=_stored_excluded_tags(user),
        download_limit=user.download_limit,
    )


@router.post("/users/{user_id}/impersonate")
def impersonate_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if user_id == admin.id:
        raise HTTPException(400, "Cannot impersonate yourself")
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if not target.is_active:
        raise HTTPException(400, "Cannot impersonate an inactive user")
    from backend.core.security import create_access_token
    token = create_access_token(target.id)
    audit(db, "auth.impersonated", user_id=admin.id, username=admin.username,
          resource_type="user", resource_id=target.id, resource_title=target.username)
    return {"access_token": token, "username": target.username}


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if user_id == admin.id:
        raise HTTPException(400, "Cannot delete yourself")
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    _guard_last_admin(db, user, demote=True, deactivate=True)
    from backend.models.book import Book
    from backend.models.library import Library, SavedFilter

    username = user.username
    # Three references to users have no delete rule; everything else cascades
    # or is set to NULL by the database.
    #
    # Uploads stay and pass to the admin doing the delete. An upload in no
    # library is private to its uploader today; with an admin as uploader it
    # would become shared (book_visibility_filter), so those books first go
    # into a new private library owned by that admin. An admin's unfiled
    # uploads are already shared and stay that way.
    deleted_is_admin = user.is_admin or user.role == "admin"
    unfiled = [] if deleted_is_admin else (
        db.query(Book)
        .filter(Book.added_by == user.id, ~Book.libraries.any())
        .all()
    )
    holding_lib_id: int | None = None
    if unfiled:
        holding = Library(name=f"Uploads from {username}", icon="Archive",
                          is_public=False, owner_id=admin.id)
        db.add(holding)
        db.flush()
        holding.books.extend(unfiled)
        db.flush()
        holding_lib_id = holding.id
    books_reassigned = (
        db.query(Book).filter(Book.added_by == user.id)
        .update({Book.added_by: admin.id}, synchronize_session=False)
    )
    # Libraries keep their visibility and assigned users; the admin owns them.
    libraries_reassigned = (
        db.query(Library).filter(Library.owner_id == user.id)
        .update({Library.owner_id: admin.id}, synchronize_session=False)
    )
    # Shelves are personal; their share links go with them (FK cascade).
    shelves_deleted = (
        db.query(SavedFilter).filter(SavedFilter.owner_id == user.id)
        .delete(synchronize_session=False)
    )
    db.delete(user)
    db.commit()
    # Audit only once the delete is committed.
    audit(db, "users.deleted", user_id=admin.id, username=admin.username,
          resource_type="user", resource_id=user_id, resource_title=username,
          details={
              "books_reassigned": books_reassigned,
              "libraries_reassigned": libraries_reassigned,
              "shelves_deleted": shelves_deleted,
              "unfiled_books_filed_into_library_id": holding_lib_id,
          })


@router.put("/users/{user_id}/permissions", response_model=UserOut)
def set_permissions(
    user_id: int,
    body: PermissionsSchema,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    perms = user.permissions
    if not perms:
        perms = UserPermission(user_id=user.id)
        db.add(perms)
    for field, val in body.model_dump().items():
        setattr(perms, field, val)
    db.commit()
    db.refresh(user)
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        is_active=user.is_active,
        is_admin=user.is_admin,
        role="admin" if user.is_admin else user.role,
        created_at=str(user.created_at),
        permissions=PermissionsSchema.model_validate(user.permissions),
        excluded_tags=_stored_excluded_tags(user),
        download_limit=user.download_limit,
    )


class RestrictionsIn(BaseModel):
    """Content restrictions (issue #190). A dedicated endpoint — deliberately
    not folded into PUT /permissions, whose full-replace contract is left
    untouched."""
    excluded_tags: list[str] = []
    download_limit: Optional[int] = None  # None = unlimited, 0 = disabled, N = files per UTC day


@router.put("/users/{user_id}/restrictions", response_model=UserOut)
def set_restrictions(
    user_id: int,
    body: RestrictionsIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.is_admin or user.role == "admin":
        raise HTTPException(status_code=400, detail="Admin accounts cannot be restricted")
    if body.download_limit is not None and body.download_limit < 0:
        raise HTTPException(status_code=400, detail="download_limit must be 0 or greater")

    # Normalise: trim, drop empties, dedupe case-insensitively (matching is
    # case-insensitive too), keep the admin's casing for display.
    seen: set[str] = set()
    tags: list[str] = []
    for t in body.excluded_tags:
        t = t.strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            tags.append(t)

    user.excluded_tags = json.dumps(tags) if tags else None
    user.download_limit = body.download_limit
    db.commit()
    db.refresh(user)
    audit(db, "users.restrictions_updated", user_id=admin.id, username=admin.username,
          resource_type="user", resource_id=user.id, resource_title=user.username,
          details={"excluded_tags": tags, "download_limit": body.download_limit})
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        is_active=user.is_active,
        is_admin=user.is_admin,
        role="admin" if user.is_admin else user.role,
        created_at=str(user.created_at),
        permissions=PermissionsSchema.model_validate(user.permissions) if user.permissions else None,
        excluded_tags=_stored_excluded_tags(user),
        download_limit=user.download_limit,
    )


@router.get("/admin/sync-status")
def get_sync_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list:
    require_role(current_user, "admin")
    from backend.models.book import Book
    from backend.models.tome_sync import TomeSyncPosition
    from sqlalchemy import or_

    # Fetch all UserBookStatus rows that are not "unread"
    ubs_rows = (
        db.query(UserBookStatus)
        .filter(UserBookStatus.status != "unread")
        .all()
    )

    # Fetch all TomeSyncPosition rows
    tsp_rows = db.query(TomeSyncPosition).all()

    # Build a combined key set: (user_id, book_id)
    keys: set[tuple[int, int]] = set()
    for r in ubs_rows:
        keys.add((r.user_id, r.book_id))
    for r in tsp_rows:
        keys.add((r.user_id, r.book_id))

    # Index for fast lookup
    ubs_index: dict[tuple[int, int], UserBookStatus] = {(r.user_id, r.book_id): r for r in ubs_rows}
    tsp_index: dict[tuple[int, int], TomeSyncPosition] = {(r.user_id, r.book_id): r for r in tsp_rows}

    # Preload books and users
    book_ids = {k[1] for k in keys}
    user_ids = {k[0] for k in keys}
    books: dict[int, Book] = {b.id: b for b in db.query(Book).filter(Book.id.in_(book_ids)).all()}
    users: dict[int, User] = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()}

    result = []
    for user_id, book_id in keys:
        book = books.get(book_id)
        user = users.get(user_id)
        if not book or not user:
            continue

        ubs = ubs_index.get((user_id, book_id))
        tsp = tsp_index.get((user_id, book_id))

        status = ubs.status if ubs else "unread"
        progress_pct = tsp.percentage if tsp else (ubs.progress_pct if ubs else None)
        last_synced = (tsp.updated_at if tsp else (ubs.updated_at if ubs else None))
        device = tsp.device if tsp else None
        source = "tomesync" if tsp else "web"

        result.append({
            "book_id": book.id,
            "book_title": book.title,
            "book_author": book.author,
            "book_series": book.series,
            "book_series_index": book.series_index,
            "user_id": user.id,
            "username": user.username,
            "status": status,
            "progress_pct": progress_pct,
            "last_synced": last_synced.isoformat() + "Z" if last_synced else None,
            "device": device,
            "source": source,
        })

    result.sort(key=lambda x: x["last_synced"] or "", reverse=True)
    return result


@router.delete("/admin/sync-status/{user_id}/{book_id}", status_code=204)
def delete_sync_record(
    user_id: int,
    book_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_role(current_user, "admin")
    from backend.models.tome_sync import TomeSyncPosition, ReadingSession

    tsp = db.query(TomeSyncPosition).filter(
        TomeSyncPosition.user_id == user_id, TomeSyncPosition.book_id == book_id
    ).first()
    if tsp:
        db.query(ReadingSession).filter(
            ReadingSession.user_id == user_id, ReadingSession.book_id == book_id
        ).delete()
        db.delete(tsp)

    ubs = db.query(UserBookStatus).filter(
        UserBookStatus.user_id == user_id, UserBookStatus.book_id == book_id
    ).first()
    if ubs:
        db.delete(ubs)

    db.commit()


@router.get("/admin/audit-logs")
def get_audit_logs(
    page: int = 1,
    per_page: int = 50,
    user_id: Optional[int] = None,
    action: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    require_role(current_user, "admin")
    from backend.models.audit_log import AuditLog
    from datetime import datetime, timedelta
    q = db.query(AuditLog).order_by(AuditLog.created_at.desc())
    if user_id is not None:
        q = q.filter(AuditLog.user_id == user_id)
    if action:
        q = q.filter(AuditLog.action.like(f"{action}%"))
    if from_date:
        q = q.filter(AuditLog.created_at >= datetime.fromisoformat(from_date))
    if to_date:
        q = q.filter(AuditLog.created_at < datetime.fromisoformat(to_date) + timedelta(days=1))
    total = q.count()
    rows = q.offset((page - 1) * per_page).limit(per_page).all()
    return {
        "total": total,
        "page": page,
        "per_page": per_page,
        "items": [
            {
                "id": r.id,
                "user_id": r.user_id,
                "username": r.username,
                "action": r.action,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "resource_title": r.resource_title,
                "details": r.details,
                "ip_address": r.ip_address,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


@router.get("/admin/stats")
def get_admin_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    require_role(current_user, "admin")
    from backend.models.book import Book
    from backend.core.config import settings
    import os
    book_count = db.query(Book).count()
    user_count = db.query(User).count()
    db_path = os.path.join(settings.data_dir, "tome.db")
    db_size_mb = round(os.path.getsize(db_path) / 1024 / 1024, 2) if os.path.exists(db_path) else 0
    covers_dir = os.path.join(settings.data_dir, "covers")
    covers_count = len(os.listdir(covers_dir)) if os.path.exists(covers_dir) else 0
    covers_size_mb = round(
        sum(os.path.getsize(os.path.join(covers_dir, f)) for f in os.listdir(covers_dir) if os.path.isfile(os.path.join(covers_dir, f))) / 1024 / 1024, 2
    ) if os.path.exists(covers_dir) else 0
    thumbs = _cover_thumb_files(settings.cover_thumbs_dir)
    cover_thumbs_size_mb = round(sum(f.stat().st_size for f in thumbs) / 1024 / 1024, 2)
    import sys
    return {
        "book_count": book_count,
        "user_count": user_count,
        "db_size_mb": db_size_mb,
        "covers_count": covers_count,
        "covers_size_mb": covers_size_mb,
        "cover_thumbs_count": len(thumbs),
        "cover_thumbs_size_mb": cover_thumbs_size_mb,
        "library_dir": str(settings.library_dir),
        "data_dir": str(settings.data_dir),
        "incoming_dir": str(settings.incoming_dir),
        "tome_version": __version__,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    }


def _cover_thumb_files(thumbs_dir) -> list:
    """Files in the cover thumbnail cache (data/cover_thumbs)."""
    if not thumbs_dir.is_dir():
        return []
    return [f for f in thumbs_dir.iterdir() if f.is_file()]


@router.delete("/admin/covers-cache")
def clear_covers_cache(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Delete the cover thumbnails; they are made again on the next request.

    Only data/cover_thumbs is touched. data/covers holds the only copy of
    every cover (extracted, fetched or uploaded) and nothing re-extracts
    them, so it is never cleared here."""
    require_role(current_user, "admin")
    from backend.core.config import settings
    deleted = 0
    for f in _cover_thumb_files(settings.cover_thumbs_dir):
        f.unlink(missing_ok=True)
        deleted += 1
    audit(db, "admin.cover_thumbs_cleared", user_id=current_user.id,
          username=current_user.username, details={"deleted": deleted})
    return {"deleted": deleted}
