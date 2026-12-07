from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer, HTTPBasic, HTTPBasicCredentials
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.database import get_db

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


@lru_cache(maxsize=1)
def _signing_key() -> str:
    return settings.resolve_secret_key()


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def create_access_token(subject: str | int, device_token_id: str | None = None) -> str:
    """JWT for a user. With `device_token_id` the token is bound to a
    ClientDevice row (as `jti`) and carries no `exp`: it lives until that row
    is revoked (every login is one, see services/client_devices.py). Every
    other token (admin impersonation) expires after `jwt_expire_minutes`."""
    payload: dict = {"sub": str(subject)}
    if device_token_id:
        payload["jti"] = device_token_id
    else:
        payload["exp"] = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode(payload, _signing_key(), algorithm=settings.jwt_algorithm)


# Book-scoped reader tokens: what the web reader puts in `?token=` for <img>
# pages, so the account's login token never lands in a URL (proxy logs,
# browser history). Accepted only by the reader file routes, for one book.
READER_TOKEN_TYPE = "reader"
READER_TOKEN_HOURS = 12


def create_reader_token(
    user_id: int,
    book_id: int,
    device_id: int | None = None,
    api_token_id: int | None = None,
) -> str:
    """Signed token for the reader file routes of one book, valid for
    READER_TOKEN_HOURS. It names the sign-in it was minted from (`did` for a
    device login, `tid` for an API token) so revoking that sign-in ends it too."""
    payload: dict = {
        "sub": str(user_id),
        "typ": READER_TOKEN_TYPE,
        "book": int(book_id),
        "exp": datetime.now(timezone.utc) + timedelta(hours=READER_TOKEN_HOURS),
    }
    if device_id is not None:
        payload["did"] = int(device_id)
    if api_token_id is not None:
        payload["tid"] = int(api_token_id)
    return jwt.encode(payload, _signing_key(), algorithm=settings.jwt_algorithm)


def _user_from_reader_claims(db: Session, claims: dict, book_id: int):
    """The user behind a reader token for `book_id`, else None."""
    from backend.models.user import User

    if claims.get("book") != book_id:
        return None
    try:
        user_id = int(claims["sub"])
    except (KeyError, TypeError, ValueError):
        return None
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.is_active:
        return None
    did = claims.get("did")
    if did is not None:
        from backend.models.client_device import ClientDevice
        device = db.get(ClientDevice, did)
        if device is None or device.revoked_at is not None or device.user_id != user.id:
            return None
    tid = claims.get("tid")
    if tid is not None:
        from backend.models.api_token import ApiToken
        api_token = db.get(ApiToken, tid)
        if api_token is None or api_token.revoked_at is not None or api_token.user_id != user.id:
            return None
    return user


def decode_claims(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, _signing_key(), algorithms=[settings.jwt_algorithm])
    except JWTError:
        return None


def decode_token(token: str) -> Optional[str]:
    claims = decode_claims(token)
    return claims.get("sub") if claims else None


# While an account still has its temporary password (set by an admin), the
# API answers only what the forced-change screen needs: who am I, change the
# password, sign out. Everything else, through every way of signing in (web
# token, API token, ?token= reader routes, OPDS, KOSync, the plugin's key), is
# refused until the password is changed.
PASSWORD_CHANGE_ALLOWED = {
    ("GET", "/api/auth/me"),
    ("PUT", "/api/auth/me/password"),
    ("POST", "/api/auth/logout"),
}
PASSWORD_CHANGE_DETAIL = "Change your temporary password before using this account"


def refuse_if_password_change_pending(user) -> None:
    """403 for an account that must still replace its temporary password.

    Not with SSO as the only sign-in: that password is never used and cannot
    be changed, so waiting for it would lock the account out for good."""
    if settings.oidc_only_active:
        return
    if user is not None and getattr(user, "must_change_password", False):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=PASSWORD_CHANGE_DETAIL)


def _password_change_gate(request: Request, user) -> None:
    if not getattr(user, "must_change_password", False):
        return
    # Compared against the URL path, not the matched route's own path: newer
    # FastAPI reports that one without the router prefix ("/auth/me").
    path = request.scope.get("path") or ""
    root = request.scope.get("root_path") or ""
    if root and path.startswith(root):
        path = path[len(root):]
    if (request.method, path.rstrip("/") or "/") in PASSWORD_CHANGE_ALLOWED:
        return
    refuse_if_password_change_pending(user)


async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    credentials_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if token.startswith("tome_"):
        resolved_token = _resolve_api_token(db, token)
        if resolved_token is None:
            raise credentials_exc
        user, api_token = resolved_token
        if getattr(api_token, "scope", "full") == "readonly" and request.method not in ("GET", "HEAD", "OPTIONS"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This token is read-only",
            )
        request.state.api_token_id = api_token.id
        _password_change_gate(request, user)
        return user

    resolved = resolve_jwt(db, token)
    if resolved is None:
        raise credentials_exc
    user, device = resolved
    if device is not None:
        request.state.device_id = device.id
    _password_change_gate(request, user)
    return user


def _resolve_api_token(db: Session, token: str):
    """(user, ApiToken) for a live `tome_...` API token of an active user, else
    None. Stamps last_used_at."""
    import hashlib
    from backend.models.api_token import ApiToken
    from backend.models.user import User

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    api_token = (
        db.query(ApiToken)
        .filter(ApiToken.token_hash == token_hash, ApiToken.revoked_at.is_(None))
        .first()
    )
    if api_token is None:
        return None
    user = db.query(User).filter(User.id == api_token.user_id).first()
    if user is None or not user.is_active:
        return None
    # Update last_used_at (fire-and-forget)
    try:
        api_token.last_used_at = datetime.utcnow()
        db.commit()
    except Exception:
        db.rollback()
    return user, api_token


def resolve_jwt(db: Session, token: str):
    """(user, device) for a valid JWT of an active user, else None. `device`
    is the ClientDevice a device-bound token belongs to (None for a plain,
    expiring token); a revoked or unknown device makes the token invalid.
    Every JWT check goes through here, including the `?token=` reader routes."""
    from backend.models.user import User

    claims = decode_claims(token)
    try:
        user_id = int(claims["sub"]) if claims and claims.get("sub") is not None else None
    except (TypeError, ValueError):
        user_id = None
    if user_id is None:
        return None
    # A typed token (a book-scoped reader token) is not a login: it only
    # opens the reader file routes, which check it themselves.
    if claims.get("typ"):
        return None

    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.is_active:
        return None

    # Device-bound token: the row must exist, belong to this user and not be revoked.
    jti = claims.get("jti")
    if not jti:
        return user, None
    from backend.models.client_device import ClientDevice
    device = db.query(ClientDevice).filter(ClientDevice.token_id == jti).first()
    if device is None or device.revoked_at is not None or device.user_id != user.id:
        return None
    now = datetime.utcnow()
    if web_session_idle(device, now):
        # Unused too long: sign it out for good and drop it from the list.
        try:
            db.delete(device)
            db.commit()
        except Exception:
            db.rollback()
        return None
    if device.last_seen_at is None or now - device.last_seen_at > timedelta(minutes=5):
        try:
            device.last_seen_at = now
            db.commit()
        except Exception:
            db.rollback()
    return user, device


def web_session_idle(device, now: datetime | None = None) -> bool:
    """True for a browser sign-in unused for `web_session_idle_days`."""
    days = settings.web_session_idle_days
    if device.kind != "web" or days <= 0:
        return False
    seen = device.last_seen_at or device.created_at
    return (now or datetime.utcnow()) - seen > timedelta(days=days)


def user_from_query_token(db: Session, token: str):
    """The user behind a `?token=` query param (img/epub.js/pdf.js fetches
    cannot send an Authorization header). 401 when the token is not valid."""
    resolved = resolve_jwt(db, token)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    refuse_if_password_change_pending(resolved[0])
    return resolved[0]


def user_for_reader_file(db: Session, request: Request, book_id: int, token: str | None):
    """The user for a reader file route (comic pages, read.cbz/pdf/epub).

    Accepts, in this order: `?token=` holding a reader token for this book or a
    login token (the older style, still used by native apps); else an
    `Authorization: Bearer` header with a login token, an API token or a
    reader token for this book. 401 otherwise."""
    invalid = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if not token:
        header = request.headers.get("authorization", "")
        if header[:7].lower() == "bearer ":
            token = header[7:].strip()
            if token.startswith("tome_"):
                resolved_token = _resolve_api_token(db, token)
                if resolved_token is None:
                    raise invalid
                refuse_if_password_change_pending(resolved_token[0])
                return resolved_token[0]
    if not token:
        raise invalid
    claims = decode_claims(token)
    if claims and claims.get("typ") == READER_TOKEN_TYPE:
        user = _user_from_reader_claims(db, claims, book_id)
        if user is None:
            raise invalid
        refuse_if_password_change_pending(user)
        return user
    return user_from_query_token(db, token)


API_TOKEN_CANNOT_MINT = (
    "API tokens cannot create sign-in credentials. Sign in to Tome and do this from Settings."
)


async def get_current_user_no_api_token(request: Request, user=Depends(get_current_user)):
    """get_current_user for routes that mint credentials (API tokens, plugin
    keys, OPDS PINs, device sign-ins): refused for a `tome_...` API token, so
    a leaked token cannot turn itself into longer-lived or wider access."""
    if getattr(request.state, "api_token_id", None) is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=API_TOKEN_CANNOT_MINT)
    return user


async def get_current_admin(user=Depends(get_current_user)):
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


_http_basic = HTTPBasic(auto_error=False)

def get_current_user_basic(
    request: Request,
    credentials: Optional[HTTPBasicCredentials] = Depends(_http_basic),
    db: Session = Depends(get_db),
):
    """HTTP Basic Auth dependency for OPDS endpoints."""
    from backend.core import login_throttle
    from backend.models.user import User

    _unauth = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        headers={"WWW-Authenticate": 'Basic realm="Tome OPDS"'},
    )
    if not credentials:
        raise _unauth

    throttle_key = login_throttle.throttle.key(credentials.username, login_throttle.client_ip(request))
    login_throttle.check(throttle_key)  # 429 before any password check

    user = db.query(User).filter(User.username == credentials.username).first()
    if not user or not user.is_active:
        login_throttle.throttle.failure(throttle_key)
        raise _unauth

    # With SSO as the only sign-in the account password opens nothing, OPDS
    # included: a catalogue app signs in with an OPDS PIN.
    password_ok = (
        not settings.oidc_only_active
        and bcrypt.checkpw(credentials.password.encode(), user.hashed_password.encode())
    )
    if not password_ok:
        # Fall back to checking OPDS PINs
        from backend.models.opds_pin import OpdsPin
        from datetime import datetime as _dt
        matched_pin = None
        pins = db.query(OpdsPin).filter(OpdsPin.user_id == user.id).all()
        for pin in pins:
            if bcrypt.checkpw(credentials.password.encode(), pin.hashed_pin.encode()):
                matched_pin = pin
                break
        if matched_pin is None:
            login_throttle.throttle.failure(throttle_key)
            raise _unauth
        matched_pin.last_used_at = _dt.utcnow()
        db.commit()

    login_throttle.throttle.success(throttle_key)
    refuse_if_password_change_pending(user)
    return user
