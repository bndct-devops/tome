from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi import Response
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.database import get_db
from backend.core.security import (
    get_current_user,
    get_current_user_no_api_token,
    hash_password,
    verify_password,
)
from backend.models.user import User, UserPermission
from backend.schemas.auth import LoginRequest, SetupRequest, TokenResponse, UserOut
from backend.services.audit import audit
from backend.services.client_devices import issue_token, revoke_all

router = APIRouter(prefix="/auth", tags=["auth"])

# Shown by every client that still offers a password field (the apps, the
# classic interface) when TOME_OIDC_ONLY is on.
PASSWORD_SIGN_IN_OFF = (
    "Password sign-in is turned off on this server. "
    "Sign in with SSO in the browser, or use Quick Connect."
)


@router.get("/setup-needed")
def setup_needed(db: Session = Depends(get_db)):
    """Returns whether first-run setup is required (no users exist yet).

    Never with SSO as the only sign-in: the setup page would create an account
    with a password nobody may use. The first person to sign in through SSO
    becomes the admin instead (``services/oidc.py``).
    """
    if settings.oidc_only_active:
        return {"setup_needed": False}
    count = db.query(User).count()
    return {"setup_needed": count == 0}


@router.post("/setup", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def setup(body: SetupRequest, db: Session = Depends(get_db)):
    """Create the first admin account. Only works when no users exist."""
    if settings.oidc_only_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_SIGN_IN_OFF,
        )
    if db.query(User).count() > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Setup already completed. Use the normal login.",
        )

    user = User(
        username=body.username,
        email=body.email,
        hashed_password=hash_password(body.password),
        is_admin=True,
        role="admin",
        is_active=True,
    )
    db.add(user)
    db.flush()  # get the user id

    # Admin gets all permissions
    perms = UserPermission(
        user_id=user.id,
        can_upload=True,
        can_download=True,
        can_edit_metadata=True,
        can_delete_books=True,
        can_manage_libraries=True,
        can_manage_tags=True,
        can_manage_series=True,
        can_manage_users=True,
        can_approve_bindery=True,
        can_view_stats=True,
        can_use_opds=True,
        can_use_kosync=True,
        can_share=True,
        can_bulk_operations=True,
    )
    db.add(perms)
    db.commit()
    db.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """Login with username or email + password. Returns a JWT."""
    from backend.core import login_throttle

    ip = request.client.host if request.client else None
    throttle_key = login_throttle.throttle.key(body.username, login_throttle.client_ip(request))
    login_throttle.check(throttle_key)  # 429 before any password check
    if settings.oidc_only_active:
        # Before any lookup or password check: the answer is the same for a
        # right and a wrong password, so it says nothing about either. Counted
        # like a wrong password, so repeats end in 429 and cannot fill the
        # audit log.
        login_throttle.throttle.failure(throttle_key)
        audit(db, "auth.login_failed", username=body.username, ip=ip,
              details={"reason": "password sign-in is off (SSO only)"})
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_SIGN_IN_OFF,
        )
    user = (
        db.query(User)
        .filter((User.username == body.username) | (User.email == body.username))
        .first()
    )
    if not user or not verify_password(body.password, user.hashed_password):
        login_throttle.throttle.failure(throttle_key)
        audit(db, "auth.login_failed",
              username=body.username, ip=ip,
              details={"reason": "invalid credentials"})
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )
    login_throttle.throttle.success(throttle_key)
    if not user.is_active:
        audit(db, "auth.login_failed",
              user_id=user.id, username=user.username, ip=ip,
              details={"reason": "account disabled"})
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled",
        )
    token = issue_token(db, user.id, body.device, request.headers.get("user-agent"))
    audit(db, "auth.login", user_id=user.id, username=user.username, ip=ip,
          details={"device": body.device.name} if body.device else None)
    return {"access_token": token, "token_type": "bearer"}


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """End this sign-in for good. A browser's device row is deleted (nothing
    to keep in the list); an app's is marked revoked like a revoke from
    Settings. A token without a device row (impersonation, or a web token
    from before device logins) just expires on its own."""
    from datetime import datetime
    from backend.models.client_device import ClientDevice

    device_id = getattr(request.state, "device_id", None)
    device = db.get(ClientDevice, device_id) if device_id is not None else None
    if device is not None:
        name = device.name
        if device.kind == "web":
            db.delete(device)
        else:
            device.revoked_at = datetime.utcnow()
        db.commit()
        audit(db, "auth.logout", user_id=current_user.id, username=current_user.username,
              resource_type="device", resource_id=device_id, resource_title=name,
              ip=request.client.host if request.client else None)
    return Response(status_code=204)


@router.get("/me", response_model=UserOut)
def me(current_user: User = Depends(get_current_user)):
    """Return the currently authenticated user."""
    return current_user


class UpdateProfileRequest(PydanticBaseModel):
    username: str | None = None
    email: str | None = None
    # First day of the reader's week for calendar-week goals.
    week_start: str | None = None


@router.put("/me", response_model=UserOut)
def update_profile(
    body: UpdateProfileRequest,
    tz_offset: int | None = Query(None, description="JS getTimezoneOffset() in minutes (week_start changes)"),
    tz: str | None = Query(None, description="IANA timezone name (week_start changes)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if body.username is not None and body.username != current_user.username:
        if db.query(User).filter(User.username == body.username).first():
            raise HTTPException(status_code=409, detail="Username already taken")
        current_user.username = body.username
    if body.email is not None and body.email != current_user.email:
        if db.query(User).filter(User.email == body.email).first():
            raise HTTPException(status_code=409, detail="Email already taken")
        current_user.email = body.email
    if body.week_start is not None:
        if body.week_start not in ("monday", "sunday"):
            raise HTTPException(status_code=422, detail="week_start must be monday or sunday")
        if body.week_start != current_user.week_start:
            current_user.week_start = body.week_start
            # A settings change never sends "goal reached": weekly goals already
            # reached in the week under the new rule count as notified for it.
            from backend.services import goals as goals_service
            # Without a zone the change still stays quiet, for the week in progress in any zone.
            zone_known = tz is not None or tz_offset is not None
            goals_service.settle_week_start_change(
                db, current_user, goals_service.day_ctx(tz_offset or 0, tz) if zone_known else None)
    db.commit()
    db.refresh(current_user)
    return current_user


class ChangePasswordRequest(PydanticBaseModel):
    current_password: str
    new_password: str
    # Opt-in: also revoke API tokens, plugin keys, OPDS PINs and the KOSync key.
    revoke_credentials: bool = False


def _revoke_credentials(db: Session, user: User) -> dict[str, int]:
    """Revoke every credential that is not the password or a sign-in: API
    tokens (marked revoked, they stay listed), KOReader plugin keys and OPDS
    PINs (deleted), and the linked KOSync key (blanked, so the sync history
    stays and Settings can link it again). The caller commits."""
    from datetime import datetime
    from backend.models.api_token import ApiToken
    from backend.models.kosync import KOSyncUser
    from backend.models.opds_pin import OpdsPin
    from backend.models.tome_sync import ApiKey

    api_tokens = (
        db.query(ApiToken)
        .filter(ApiToken.user_id == user.id, ApiToken.revoked_at.is_(None))
        .update({ApiToken.revoked_at: datetime.utcnow()}, synchronize_session=False)
    )
    plugin_keys = (
        db.query(ApiKey).filter(ApiKey.user_id == user.id).delete(synchronize_session=False)
    )
    opds_pins = (
        db.query(OpdsPin).filter(OpdsPin.user_id == user.id).delete(synchronize_session=False)
    )
    kosync_keys = (
        db.query(KOSyncUser)
        .filter(KOSyncUser.user_id == user.id, KOSyncUser.userkey != "")
        .update({KOSyncUser.userkey: ""}, synchronize_session=False)
    )
    return {
        "api_tokens_revoked": api_tokens,
        "plugin_keys_revoked": plugin_keys,
        "opds_pins_revoked": opds_pins,
        "kosync_keys_revoked": kosync_keys,
    }


@router.put("/me/password", status_code=204)
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if settings.oidc_only_active:
        # No account password opens or changes anything in this mode; open, this
        # would also tell a session holder whether a guessed password is right.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=PASSWORD_SIGN_IN_OFF)
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if len(body.new_password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
    current_user.hashed_password = hash_password(body.new_password)
    current_user.must_change_password = False
    # Logins do not expire, so a new password signs out every other browser
    # and app. The one changing it stays signed in.
    revoked = revoke_all(db, current_user.id, keep_id=getattr(request.state, "device_id", None))
    details: dict = {"devices_revoked": revoked} if revoked else {}
    if body.revoke_credentials:
        details.update(_revoke_credentials(db, current_user))
    db.commit()
    audit(db, "auth.password_changed", user_id=current_user.id, username=current_user.username,
          details=details or None)
    return Response(status_code=204)


@router.get("/me/kosync")
def my_kosync_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Latest KOReader sync info for the current user, considering both
    TomeSync (in-house plugin) and legacy KOSync clients.
    """
    from datetime import datetime
    from backend.models.kosync import KOSyncUser, KOSyncProgress
    from backend.models.tome_sync import ReadingSession, TomeSyncPosition

    # TomeSync side: most recent non-web reading session = last KOReader push
    ts_latest = (
        db.query(ReadingSession)
        .filter(ReadingSession.user_id == current_user.id)
        .filter((ReadingSession.device != "web") | (ReadingSession.device.is_(None)))
        .order_by(ReadingSession.started_at.desc())
        .first()
    )
    ts_count = (
        db.query(TomeSyncPosition)
        .filter(TomeSyncPosition.user_id == current_user.id)
        .count()
    )

    # Legacy KOSync side
    kosync_latest = None
    kosync_count = 0
    kosync_user = db.query(KOSyncUser).filter(KOSyncUser.username == current_user.username).first()
    if kosync_user:
        kosync_latest = (
            db.query(KOSyncProgress)
            .filter(KOSyncProgress.user_id == kosync_user.id)
            .order_by(KOSyncProgress.timestamp.desc())
            .first()
        )
        kosync_count = db.query(KOSyncProgress).filter(KOSyncProgress.user_id == kosync_user.id).count()

    # TomeSync is the primary source; legacy KOSync is supported but secondary,
    # so TomeSync wins outright whenever it has any history and KOSync is used
    # only as a fallback. (This also sidesteps a type clash: ReadingSession
    # timestamps are datetimes while KOSyncProgress.timestamp is an int epoch —
    # comparing the two raised TypeError and 500'd the endpoint.)
    if ts_latest:
        last_sync, last_device = ts_latest.started_at, ts_latest.device
    elif kosync_latest:
        # Normalise the int epoch to a naive UTC datetime so the ISO output below
        # is uniform with the TomeSync path.
        last_sync = datetime.utcfromtimestamp(kosync_latest.timestamp)
        last_device = kosync_latest.device
    else:
        return {"linked": False}
    return {
        "linked": True,
        "synced_documents": max(ts_count, kosync_count),
        # Explicit UTC marker — naive ISO strings get parsed as local time
        # by JS, which would offset the relative-time display by the local TZ.
        "last_sync": last_sync.isoformat() + "Z" if last_sync else None,
        "last_device": last_device,
    }


@router.post("/me/kosync", status_code=201)
def register_kosync(
    body: dict,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user_no_api_token),
):
    """Register or re-link a KOSync user from the web UI."""
    import hashlib
    from backend.models.kosync import KOSyncUser
    password = str(body.get("password", "")).strip()
    if not password:
        raise HTTPException(status_code=400, detail="Password required")
    userkey = hashlib.md5(password.encode()).hexdigest()

    existing = db.query(KOSyncUser).filter(KOSyncUser.username == current_user.username).first()
    if existing:
        existing.userkey = userkey
        existing.user_id = current_user.id
    else:
        db.add(KOSyncUser(username=current_user.username, userkey=userkey, user_id=current_user.id))
    db.commit()
    return {"username": current_user.username}


@router.get("/me/stats")
def my_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from backend.models.user_book_status import UserBookStatus
    from backend.models.book import Book
    statuses = db.query(UserBookStatus).filter(
        UserBookStatus.user_id == current_user.id
    ).all()
    counts: dict[str, int] = {"unread": 0, "reading": 0, "read": 0}
    for s in statuses:
        if s.status in counts:
            counts[s.status] += 1
    total_books = db.query(Book).filter(Book.status == "active").count()
    counts["total"] = total_books
    counts["untracked"] = total_books - sum(v for k, v in counts.items() if k not in ("total", "untracked"))
    return counts


@router.get("/me/backup")
def export_my_data(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Export all of the current user's data as a JSON download.

    Includes: profile, reading status, reading sessions, sync positions,
    shelves, and legacy KOSync progress/history. Excludes: API tokens,
    KOReader plugin keys, OPDS PINs, KOSync userkey (anything credential-
    bearing). Book content itself is not included — Tome only references
    the files on disk.

    Each book reference includes title, author, and content_hash so the
    export remains human-readable and restoration can match books across
    databases (where IDs may differ but content hashes don't).
    """
    from fastapi.responses import JSONResponse
    from datetime import datetime as _dt

    from backend import __version__
    from backend.models.book import Book, BookFile
    from backend.models.user_book_status import UserBookStatus
    from backend.models.tome_sync import ReadingSession, TomeSyncPosition
    from backend.models.library import SavedFilter
    from backend.models.kosync import (
        KOSyncUser,
        KOSyncProgress,
        KOSyncDocumentMap,
        KOSyncBookStats,
        KOSyncClipping,
        KOSyncDailyStats,
        KOSyncDeviceStats,
        ReadingHistory,
    )
    from backend.services.kosync_clippings import item_out as clipping_out

    # Pre-load book metadata for every book the user has touched, so we can
    # decorate references with title/author/content_hash without N+1.
    touched_book_ids: set[int] = set()
    statuses = db.query(UserBookStatus).filter(UserBookStatus.user_id == current_user.id).all()
    touched_book_ids.update(s.book_id for s in statuses if s.book_id)
    sessions = (
        db.query(ReadingSession)
        .filter(ReadingSession.user_id == current_user.id)
        .order_by(ReadingSession.started_at)
        .all()
    )
    touched_book_ids.update(s.book_id for s in sessions if s.book_id)
    positions = (
        db.query(TomeSyncPosition)
        .filter(TomeSyncPosition.user_id == current_user.id)
        .all()
    )
    touched_book_ids.update(p.book_id for p in positions if p.book_id)

    book_index: dict[int, dict] = {}
    if touched_book_ids:
        books = db.query(Book).filter(Book.id.in_(touched_book_ids)).all()
        for b in books:
            first_file = b.files[0] if b.files else None
            book_index[b.id] = {
                "title": b.title,
                "author": b.author,
                "content_hash": first_file.content_hash if first_file else None,
            }

    def book_ref(book_id: int | None) -> dict:
        if book_id is None:
            return {"book_id": None}
        meta = book_index.get(book_id)
        return {
            "book_id": book_id,
            "book_title": meta.get("title") if meta else None,
            "book_author": meta.get("author") if meta else None,
            "book_content_hash": meta.get("content_hash") if meta else None,
        }

    shelves = (
        db.query(SavedFilter)
        .filter(SavedFilter.owner_id == current_user.id)
        .order_by(SavedFilter.sort_order, SavedFilter.id)
        .all()
    )

    # Legacy KOSync (if the user ever linked the upstream KOSync client)
    kosync_user = (
        db.query(KOSyncUser).filter(KOSyncUser.username == current_user.username).first()
    )
    kosync_progress_rows: list[KOSyncProgress] = []
    if kosync_user:
        kosync_progress_rows = (
            db.query(KOSyncProgress).filter(KOSyncProgress.user_id == kosync_user.id).all()
        )
    kosync_doc_map = (
        db.query(KOSyncDocumentMap)
        .filter(KOSyncDocumentMap.tome_user_id == current_user.id)
        .all()
    )
    reading_history = (
        db.query(ReadingHistory)
        .filter(ReadingHistory.user_id == current_user.id)
        .order_by(ReadingHistory.synced_at)
        .all()
    )

    payload = {
        "schema_version": 1,
        "tome_version": __version__,
        "exported_at": _dt.utcnow().isoformat() + "Z",
        "user": {
            "username": current_user.username,
            "email": current_user.email,
            "role": current_user.role,
            "is_admin": current_user.is_admin,
            "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
        },
        "reading_status": [
            {
                **book_ref(s.book_id),
                "status": s.status,
                "progress_pct": s.progress_pct,
                "cfi": s.cfi,
                "updated_at": s.updated_at.isoformat() if s.updated_at else None,
            }
            for s in statuses
        ],
        "reading_sessions": [
            {
                "id": s.id,
                **book_ref(s.book_id),
                "started_at": s.started_at.isoformat() if s.started_at else None,
                "ended_at": s.ended_at.isoformat() if s.ended_at else None,
                "duration_seconds": s.duration_seconds,
                "progress_start": s.progress_start,
                "progress_end": s.progress_end,
                "pages_turned": s.pages_turned,
                "pages_attributed": bool(s.pages_attributed),
                "device": s.device,
                "session_uuid": s.session_uuid,
            }
            for s in sessions
        ],
        "sync_positions": [
            {
                **book_ref(p.book_id),
                "progress": p.progress,
                "percentage": p.percentage,
                "device": p.device,
                "updated_at": p.updated_at.isoformat() if p.updated_at else None,
            }
            for p in positions
        ],
        "shelves": [
            {
                "name": sh.name,
                "icon": sh.icon,
                "params": sh.params,
                "sort_order": sh.sort_order,
                "created_at": sh.created_at.isoformat() if sh.created_at else None,
            }
            for sh in shelves
        ],
        "kosync_legacy": {
            "linked": kosync_user is not None,
            "progress": [
                {
                    "document": p.document,
                    "progress": p.progress,
                    "percentage": p.percentage,
                    "device": p.device,
                    "device_id": p.device_id,
                    "timestamp": p.timestamp,
                }
                for p in kosync_progress_rows
            ],
            "document_map": [
                {"document": m.document, **book_ref(m.book_id)}
                for m in kosync_doc_map
            ],
            "history": [
                {
                    **book_ref(h.book_id),
                    "document": h.document,
                    "percentage": h.percentage,
                    "device": h.device,
                    "synced_at": h.synced_at.isoformat() if h.synced_at else None,
                }
                for h in reading_history
            ],
            # Stats a reader uploaded over the KOSync account (the sessions
            # themselves are in reading_sessions above).
            "device_stats": [
                {
                    "device_id": d.device_id,
                    "device": d.device,
                    "snapshot": d.snapshot,
                    "updated_at": d.updated_at.isoformat() if d.updated_at else None,
                }
                for d in db.query(KOSyncDeviceStats).filter(KOSyncDeviceStats.user_id == current_user.id).all()
            ],
            "daily_stats": [
                {"device_id": d.device_id, "day": d.day, "seconds": d.seconds}
                for d in db.query(KOSyncDailyStats)
                .filter(KOSyncDailyStats.user_id == current_user.id)
                .order_by(KOSyncDailyStats.day).all()
            ],
            # The latest per-book stats snapshot each reader uploaded, per
            # document (the book it counts for is in document_map above).
            "book_stats": [
                {
                    "device_id": b.device_id,
                    "document": b.document,
                    "pages": b.pages,
                    "seconds": b.seconds,
                    "snapshot": b.snapshot,
                    "updated_at": b.updated_at.isoformat() if b.updated_at else None,
                    "counter_epoch": b.counter_epoch,
                    "pages_attributed": b.pages_attributed,
                    "pages_pending": b.pages_pending,
                    "pending_since": b.pending_since.isoformat() if b.pending_since else None,
                }
                for b in db.query(KOSyncBookStats)
                .filter(KOSyncBookStats.user_id == current_user.id)
                .order_by(KOSyncBookStats.device_id, KOSyncBookStats.document).all()
            ],
            # Clippings a CrossInk reader synced, per document, as the reader
            # would get them back (deleted ones are tombstones with no text).
            "clippings": [
                {"document": c.document, **clipping_out(c, reader=False)}
                for c in db.query(KOSyncClipping)
                .filter(KOSyncClipping.user_id == current_user.id)
                .order_by(KOSyncClipping.revision).all()
            ],
        },
    }

    date_str = _dt.utcnow().strftime("%Y-%m-%d")
    filename = f"tome-backup-{current_user.username}-{date_str}.json"
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
