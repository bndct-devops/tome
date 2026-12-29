"""Public share links: shelves, series and single books (metadata only), and
the owner's Yearbook for one year (reading statistics only). By construction.

THE BOUNDARY (owner's explicit constraint, do not loosen): a shelf, series or
book share exposes cover, title, author/series identity, tags, description,
the owner's rating, and their highlights. A Yearbook share exposes the
owner's reading statistics of one year as the owner chose to show them
(their private series redacted before anything is stored) and frozen when
the link was made or last refreshed: totals, days, hours, the books and
series read with title, author, series, index, word count, cover colour and
cover URL. Nothing else, for any kind. No file paths, no download routes, no
reader, no route from a share to any book content, ever.

A Yearbook link may also carry one picture for link previews in chat apps:
the story's summary card, drawn by the owner's browser from the payload that
was just stored (the public copy, fetched back through the public route, not
the owner's live data), so it shows nothing the link does not. The server
takes it from the owner only, for their own link and the snapshot it was
drawn from, decodes and re-encodes it (``_reencode_preview``) and keeps the
bytes on the row; refresh drops it with the old payload, revoke and user
deletion drop it with the row. The page at ``/share/<token>`` carries Open
Graph tags for a live Yearbook link (``yearbook_share_page``), built from the
same frozen payload: the year and one line of totals, no name, no title.

That boundary is structural: this module imports nothing from the file-serving
side (downloads, metadata_embed, book files), and every public response is
built through an explicit whitelist (``_serialize_books`` for the book kinds,
``_YEARBOOK_SPEC`` / ``_yearbook_public`` for the Yearbook): a field that
isn't listed here cannot leak. The Yearbook whitelist runs when the payload
is stored and again when it is served. The only binaries a share page
touches are the cover endpoint, which is already public, and a Yearbook
link's own preview picture. Tokens are 128-bit random and revocable;
responses carry X-Robots-Tag: noindex.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer

from backend.core.database import get_db
from backend.core.security import get_current_user
from backend.models.library import SavedFilter, ShareLink
from backend.models.tome_sync import Annotation
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.services.audit import audit
from backend.services.reading_day import TZ_NAME_MAX, TZ_OFFSET_LIMIT
from backend.services.shelf_resolver import shelf_query

log = logging.getLogger(__name__)
router = APIRouter(tags=["share"])


def _own_shelf_or_404(db: Session, user: User, shelf_id: int) -> SavedFilter:
    sf = db.get(SavedFilter, shelf_id)
    if not sf or sf.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Shelf not found")
    return sf


# ── Management (authenticated, owner only) ────────────────────────────────────

_EXPIRY_CHOICES = {1, 7, 30}


class ShareCreate(BaseModel):
    # None/omitted = never expires. Fixed presets keep the semantics simple.
    expires_in_days: Optional[int] = None


def _expiry_from(body: Optional[ShareCreate]):
    days = body.expires_in_days if body else None
    if days is None:
        return None
    if days not in _EXPIRY_CHOICES:
        raise HTTPException(status_code=422, detail=f"expires_in_days must be one of {sorted(_EXPIRY_CHOICES)}")
    return datetime.utcnow() + timedelta(days=days)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _link_out(link: ShareLink) -> dict:
    return {
        "token": link.token,
        "expires_at": _iso(link.expires_at),
    }


def _kind(link: ShareLink) -> str:
    """The row's one target. Yearbook first: its row sets no other target."""
    if link.year is not None:
        return "yearbook"
    if link.saved_filter_id is not None:
        return "shelf"
    if link.series_name is not None:
        return "series"
    return "book"


def _get_or_create(db: Session, user: User, *, resource_type: str,
                   resource_title: str, expires_at=None, **target) -> ShareLink:
    link = db.query(ShareLink).filter_by(owner_id=user.id, **target).first()
    if link is None:
        link = ShareLink(token=secrets.token_urlsafe(16), owner_id=user.id,
                         expires_at=expires_at, **target)
        db.add(link)
        db.commit()
        db.refresh(link)
        audit(db, "share_link.created", user_id=user.id, username=user.username,
              resource_type=resource_type, resource_title=resource_title,
              details={"expires_at": link.expires_at.isoformat() if link.expires_at else None})
    return link


def _revoke(db: Session, user: User, *, resource_type: str,
            resource_title: str, **target) -> None:
    link = db.query(ShareLink).filter_by(owner_id=user.id, **target).first()
    if link:
        db.delete(link)
        db.commit()
        audit(db, "share_link.revoked", user_id=user.id, username=user.username,
              resource_type=resource_type, resource_title=resource_title)

@router.get("/shelves/{shelf_id}/share")
def get_share(
    shelf_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _own_shelf_or_404(db, current_user, shelf_id)
    link = db.query(ShareLink).filter(ShareLink.saved_filter_id == shelf_id).first()
    return _link_out(link) if link else {"token": None, "expires_at": None}


@router.post("/shelves/{shelf_id}/share", status_code=201)
def create_share(
    shelf_id: int,
    body: Optional[ShareCreate] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    sf = _own_shelf_or_404(db, current_user, shelf_id)
    link = _get_or_create(db, current_user, resource_type="shelf",
                          resource_title=sf.name, expires_at=_expiry_from(body),
                          saved_filter_id=shelf_id)
    return _link_out(link)


@router.delete("/shelves/{shelf_id}/share")
def revoke_share(
    shelf_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    sf = _own_shelf_or_404(db, current_user, shelf_id)
    _revoke(db, current_user, resource_type="shelf",
            resource_title=sf.name, saved_filter_id=shelf_id)
    return {"ok": True}


# Series shares: the name is the identity (matches the /series/{name}/meta
# convention). One link per (owner, series).

@router.get("/series/{name}/share")
def get_series_share(
    name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    link = db.query(ShareLink).filter_by(owner_id=current_user.id, series_name=name).first()
    return _link_out(link) if link else {"token": None, "expires_at": None}


@router.post("/series/{name}/share", status_code=201)
def create_series_share(
    name: str,
    body: Optional[ShareCreate] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    from backend.models.book import Book
    from backend.core.permissions import book_visibility_filter
    exists = db.query(Book.id).filter(
        Book.status == "active", Book.series == name,
        book_visibility_filter(db, current_user),
    ).first()
    if not exists:
        raise HTTPException(status_code=404, detail="Series not found")
    link = _get_or_create(db, current_user, resource_type="series",
                          resource_title=name, expires_at=_expiry_from(body),
                          series_name=name)
    return _link_out(link)


@router.delete("/series/{name}/share")
def revoke_series_share(
    name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _revoke(db, current_user, resource_type="series",
            resource_title=name, series_name=name)
    return {"ok": True}


# Single-book shares. One link per (owner, book).

@router.get("/books/{book_id}/share")
def get_book_share(
    book_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    from backend.core.permissions import visible_book_or_404
    visible_book_or_404(db, current_user, book_id)
    link = db.query(ShareLink).filter_by(owner_id=current_user.id, book_id=book_id).first()
    return _link_out(link) if link else {"token": None, "expires_at": None}


@router.post("/books/{book_id}/share", status_code=201)
def create_book_share(
    book_id: int,
    body: Optional[ShareCreate] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    from backend.models.book import Book
    from backend.core.permissions import user_can_see_book
    book = db.get(Book, book_id)
    if not book or book.status != "active" or not user_can_see_book(db, current_user, book):
        raise HTTPException(status_code=404, detail="Book not found")
    link = _get_or_create(db, current_user, resource_type="book",
                          resource_title=book.title, expires_at=_expiry_from(body),
                          book_id=book_id)
    return _link_out(link)


@router.delete("/books/{book_id}/share")
def revoke_book_share(
    book_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    from backend.models.book import Book
    book = db.get(Book, book_id)
    _revoke(db, current_user, resource_type="book",
            resource_title=book.title if book else str(book_id), book_id=book_id)
    return {"ok": True}


# Yearbook shares: one link per (owner, year), frozen. Creating the link
# computes the year's payload once (the owner's private series redacted, the
# client's timezone), runs it through the public whitelist and stores it;
# the public route serves exactly that and never recomputes. Refresh replaces
# the stored payload under the same token and expiry. Create and refresh are
# refused outside the Yearbook season; everything else keeps working.

YEARBOOK_MAX_PAYLOAD_BYTES = 512 * 1024
# One link per (owner, year), and at most this many Yearbook links per owner
# (revoked links do not count; expired ones do until revoked). A year after
# the reader's current one is refused, so links exist only for years that can
# hold reading.
YEARBOOK_MAX_LINKS_PER_USER = 20


class YearbookShareIn(BaseModel):
    """Body of create and refresh. ``private`` None/omitted = the owner's
    stored choice (``GET|PUT /stats/yearbook/private``); a list (also empty)
    replaces it for this snapshot only. ``tz``/``tz_offset`` as on
    ``GET /stats/yearbook``. ``expires_in_days`` is read on create only."""
    expires_in_days: Optional[int] = None
    tz: Optional[str] = Field(None, max_length=TZ_NAME_MAX)
    tz_offset: int = Field(0, ge=-TZ_OFFSET_LIMIT, le=TZ_OFFSET_LIMIT)
    private: Optional[list[str]] = Field(None, max_length=500)


def _yearbook_link_out(link: Optional[ShareLink], year: int) -> dict:
    if link is None:
        return {"token": None, "expires_at": None, "year": year, "snapshot_at": None, "card": None}
    return {**_link_out(link), "year": link.year, "snapshot_at": _iso(link.snapshot_at),
            "card": _card_out(link)}


def _card_out(link: ShareLink) -> dict:
    """The link preview as the page's tags give it (title, line, picture or
    null), so the share panel can show it as a chat app would."""
    try:
        stored = json.loads(link.payload_json or "")
    except ValueError:
        stored = None
    yb = _whitelist(stored, _YEARBOOK_SPEC) if isinstance(stored, dict) else {}
    image = None
    if link.preview_version:
        w, h = YEARBOOK_PREVIEW_SIZE
        image = {"url": _preview_path(link), "width": w, "height": h}
    return {"title": f"Yearbook {link.year}", "description": yearbook_description(link.year, yb or {}),
            "image": image}


def _preview_path(link: ShareLink) -> str:
    return f"/api/share/{link.token}/card.jpg?v={link.preview_version}"


def _yearbook_snapshot(db: Session, user: User, year: int, body: Optional[YearbookShareIn]) -> tuple[str, datetime]:
    """(stored JSON, snapshot time) of the year's public payload. 404 when the
    year has nothing to show, 413 when the payload is over the cap."""
    from backend.api.yearbook import clean_private_names, stored_private
    from backend.services import yearbook as yearbook_service
    from backend.services.reading_day import DayCtx

    body = body or YearbookShareIn()
    if body.private is None:
        keep = stored_private(db, user.id)
    else:
        keep = clean_private_names(body.private, db, user)
    # The stats per-request memo (see backend.api.stats._memoized_db), only
    # around the read: this request writes afterwards.
    db.info["rr_clusters"] = {}
    try:
        payload = yearbook_service.yearbook(db, user, DayCtx(body.tz_offset, body.tz), year, private=keep)
    finally:
        db.info.pop("rr_clusters", None)
    if payload.get("basis") == "none":
        raise HTTPException(status_code=404, detail="No Yearbook for this year")
    raw = json.dumps(_whitelist(payload, _YEARBOOK_SPEC), separators=(",", ":"), ensure_ascii=False)
    if len(raw.encode("utf-8")) > YEARBOOK_MAX_PAYLOAD_BYTES:
        raise HTTPException(status_code=413, detail="This Yearbook is too large to share as a link")
    return raw, datetime.utcnow()


def _yearbook_in_season(db: Session, body: Optional[YearbookShareIn], year: int) -> None:
    """Making or refreshing a link only in the Yearbook season (403
    ``out_of_season`` otherwise) and only for a year that has begun (422).
    Existing links, the list, revoke and the public route are not gated:
    they are frozen copies with their own expiry."""
    from backend.api.yearbook import refuse_future_year
    from backend.services import yearbook_offer
    from backend.services.reading_day import DayCtx
    body = body or YearbookShareIn()
    day = DayCtx(body.tz_offset, body.tz)
    yearbook_offer.ensure_open(db, day)
    refuse_future_year(year, day)


def _yearbook_links_held(db: Session, user: User) -> int:
    return db.query(ShareLink).filter(ShareLink.owner_id == user.id, ShareLink.year.isnot(None)).count()


def _too_many_links() -> HTTPException:
    return HTTPException(status_code=409, detail=(
        f"You already have {YEARBOOK_MAX_LINKS_PER_USER} Yearbook links. "
        "Revoke one before making another."))


def _own_yearbook_link(db: Session, user: User, year: int) -> Optional[ShareLink]:
    return db.query(ShareLink).filter_by(owner_id=user.id, year=year).first()


@router.get("/stats/yearbook/{year}/share")
def get_yearbook_share(
    year: int = Path(..., ge=1970, le=9999),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return _yearbook_link_out(_own_yearbook_link(db, current_user, year), year)


@router.post("/stats/yearbook/{year}/share", status_code=201)
def create_yearbook_share(
    year: int = Path(..., ge=1970, le=9999),
    body: Optional[YearbookShareIn] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Like the other kinds: an existing link is returned as it is (use
    refresh to replace its payload)."""
    _yearbook_in_season(db, body, year)
    link = _own_yearbook_link(db, current_user, year)
    if link is not None:
        return _yearbook_link_out(link, year)
    if _yearbook_links_held(db, current_user) >= YEARBOOK_MAX_LINKS_PER_USER:
        raise _too_many_links()
    expires_at = _expiry_from(ShareCreate(expires_in_days=body.expires_in_days) if body else None)
    raw, taken = _yearbook_snapshot(db, current_user, year, body)
    link = ShareLink(token=secrets.token_urlsafe(16), owner_id=current_user.id,
                     expires_at=expires_at, year=year, payload_json=raw, snapshot_at=taken)
    db.add(link)
    try:
        # The cap is held by counting again inside the transaction that
        # inserts: SQLite lets one writer at a time hold that transaction
        # (the INSERT takes the write lock), so a create counts every link
        # another create committed before it, and the one over the cap
        # rolls back. The count above only saves the snapshot work.
        db.flush()
        if _yearbook_links_held(db, current_user) > YEARBOOK_MAX_LINKS_PER_USER:
            db.rollback()
            raise _too_many_links()
        db.commit()
    except IntegrityError:
        # A second create for the same year won the race: theirs stands.
        db.rollback()
        return _yearbook_link_out(_own_yearbook_link(db, current_user, year), year)
    db.refresh(link)
    audit(db, "share_link.created", user_id=current_user.id, username=current_user.username,
          resource_type="yearbook", resource_title=f"Yearbook {year}",
          details={"expires_at": link.expires_at.isoformat() if link.expires_at else None})
    return _yearbook_link_out(link, year)


@router.post("/stats/yearbook/{year}/share/refresh")
def refresh_yearbook_share(
    year: int = Path(..., ge=1970, le=9999),
    body: Optional[YearbookShareIn] = Body(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _yearbook_in_season(db, body, year)
    link = _own_yearbook_link(db, current_user, year)
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    raw, taken = _yearbook_snapshot(db, current_user, year, body)
    link.payload_json = raw
    link.snapshot_at = taken
    # The old picture was drawn from the old payload (it may show a series
    # kept private since): it goes in the same commit, and the client
    # uploads one drawn from the new payload.
    link.preview_jpeg = None
    link.preview_version = None
    db.commit()
    db.refresh(link)
    audit(db, "share_link.refreshed", user_id=current_user.id, username=current_user.username,
          resource_type="yearbook", resource_title=f"Yearbook {year}",
          details={"snapshot_at": link.snapshot_at.isoformat()})
    return _yearbook_link_out(link, year)


@router.delete("/stats/yearbook/{year}/share")
def revoke_yearbook_share(
    year: int = Path(..., ge=1970, le=9999),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _revoke(db, current_user, resource_type="yearbook",
            resource_title=f"Yearbook {year}", year=year)
    return {"ok": True}


# The link preview picture: the summary card at 1200x630, drawn by the
# owner's browser from the stored public payload and uploaded right after
# create or refresh. Nothing in it is trusted: owner only, own live link,
# the snapshot it was drawn from must be the stored one, a hard size cap, it
# must decode at exactly 1200x630, and the stored bytes are the server's own
# JPEG re-encode (no metadata, no ICC profile, a single frame).

YEARBOOK_PREVIEW_SIZE = (1200, 630)
YEARBOOK_PREVIEW_MAX_BYTES = 1024 * 1024
YEARBOOK_PREVIEW_QUALITY = 85
# The stored JPEG is at most this large: a picture over it is encoded again
# at the lower qualities in turn, and refused (413) when even the last is over.
# A drawn summary card (mostly flat colour) is far below it at the first quality.
YEARBOOK_PREVIEW_STORED_MAX_BYTES = 256 * 1024
YEARBOOK_PREVIEW_FALLBACK_QUALITIES = (70, 55, 40)
_PREVIEW_FORMATS = {"PNG", "JPEG", "WEBP"}
# Where a transparent upload is flattened: the story's stage colour.
_PREVIEW_BACKGROUND = (12, 11, 10)


async def _preview_upload(request: Request) -> bytes:
    """The raw request body, refused at YEARBOOK_PREVIEW_MAX_BYTES before it
    is all read. A dependency, so the route itself stays sync."""
    too_large = HTTPException(status_code=413, detail="The preview picture is too large")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > YEARBOOK_PREVIEW_MAX_BYTES:
        raise too_large
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > YEARBOOK_PREVIEW_MAX_BYTES:
            raise too_large
        chunks.append(chunk)
    return b"".join(chunks)


def _reencode_preview(data: bytes) -> bytes:
    """``data`` decoded and written again as the server's own JPEG, or 422."""
    from PIL import Image

    if not data:
        raise HTTPException(status_code=422, detail="The preview picture is empty")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in _PREVIEW_FORMATS:
                raise HTTPException(status_code=422, detail="The preview picture must be a PNG, JPEG or WebP image")
            # Checked before the pixels are decoded.
            if im.size != YEARBOOK_PREVIEW_SIZE:
                w, h = YEARBOOK_PREVIEW_SIZE
                raise HTTPException(status_code=422, detail=f"The preview picture must be {w}x{h} pixels")
            im.seek(0)
            im.load()
            # Pixels only: a new image the decoded pixels are pasted into, so
            # nothing of the upload's ``info`` (JPEG comment, EXIF, ICC, XMP,
            # PNG text, DPI) reaches the stored file.
            flat = Image.new("RGB", im.size, _PREVIEW_BACKGROUND)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                flat.paste(rgba, mask=rgba.getchannel("A"))
            else:
                flat.paste(im.convert("RGB"))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - any decoder failure is "not an image"
        raise HTTPException(status_code=422, detail="The preview picture is not an image Tome can read")
    for quality in (YEARBOOK_PREVIEW_QUALITY, *YEARBOOK_PREVIEW_FALLBACK_QUALITIES):
        out = io.BytesIO()
        flat.save(out, "JPEG", quality=quality, optimize=True)
        if out.tell() <= YEARBOOK_PREVIEW_STORED_MAX_BYTES:
            return out.getvalue()
    raise HTTPException(status_code=413, detail="The preview picture is too detailed to store")


@router.put("/stats/yearbook/{year}/share/preview")
def upload_yearbook_preview(
    year: int = Path(..., ge=1970, le=9999),
    snapshot: str = Query(..., max_length=40, description="snapshot_at of the payload the picture was drawn from"),
    tz_offset: int = Query(0, ge=-TZ_OFFSET_LIMIT, le=TZ_OFFSET_LIMIT),
    tz: Optional[str] = Query(None, max_length=TZ_NAME_MAX),
    current_user: User = Depends(get_current_user),
    data: bytes = Depends(_preview_upload),
    db: Session = Depends(get_db),
) -> dict:
    """Body: the picture's bytes (PNG, JPEG or WebP, exactly 1200x630, at
    most 1 MB). Season-gated like create and refresh. 409 when the link has
    expired or was refreshed after the picture was drawn (``stale``)."""
    _yearbook_in_season(db, YearbookShareIn(tz_offset=tz_offset, tz=tz), year)
    link = _own_yearbook_link(db, current_user, year)
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    if link.expires_at is not None and link.expires_at < datetime.utcnow():
        raise HTTPException(status_code=409, detail="This link has expired")
    if snapshot != _iso(link.snapshot_at):
        raise HTTPException(status_code=409, detail="The link was refreshed after this picture was drawn")
    jpeg = _reencode_preview(data)
    version = hashlib.sha256(jpeg).hexdigest()[:16]
    # Only onto the snapshot it was drawn from, also against a refresh that
    # lands between the check above and this write.
    hit = (
        db.query(ShareLink)
        .filter(ShareLink.id == link.id, ShareLink.snapshot_at == link.snapshot_at)
        .update({ShareLink.preview_jpeg: jpeg, ShareLink.preview_version: version},
                synchronize_session=False)
    )
    db.commit()
    if not hit:
        raise HTTPException(status_code=409, detail="The link was refreshed after this picture was drawn")
    db.refresh(link)
    audit(db, "share_link.preview_set", user_id=current_user.id, username=current_user.username,
          resource_type="yearbook", resource_title=f"Yearbook {year}",
          details={"snapshot_at": _iso(link.snapshot_at), "bytes": len(jpeg)})
    return _yearbook_link_out(link, year)


# ── Overview: all of the caller's share links in one place ────────────────────

@router.get("/share-links")
def list_my_share_links(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    from backend.models.book import Book

    links = (
        db.query(ShareLink)
        .filter(ShareLink.owner_id == current_user.id)
        .order_by(ShareLink.created_at.desc())
        .all()
    )
    now = datetime.utcnow()
    out = []
    for link in links:
        kind = _kind(link)
        if kind == "yearbook":
            title = str(link.year)
        elif kind == "shelf":
            sf = db.get(SavedFilter, link.saved_filter_id)
            title = sf.name if sf else "(deleted shelf)"
        elif kind == "series":
            title = link.series_name
        else:
            book = db.get(Book, link.book_id) if link.book_id else None
            title = book.title if book else "(deleted book)"
        row = {
            "id": link.id,
            "kind": kind,
            "title": title,
            "token": link.token,
            "created_at": link.created_at.isoformat() + "Z",
            "expires_at": _iso(link.expires_at),
            "expired": link.expires_at is not None and link.expires_at < now,
        }
        if kind == "yearbook":
            row["year"] = link.year
            row["snapshot_at"] = _iso(link.snapshot_at)
        out.append(row)
    return out


@router.delete("/share-links/{link_id}")
def revoke_share_link_by_id(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    link = db.get(ShareLink, link_id)
    if not link or link.owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Link not found")
    kind = _kind(link)
    db.delete(link)
    db.commit()
    audit(db, "share_link.revoked", user_id=current_user.id,
          username=current_user.username, resource_type=kind,
          resource_title=f"Yearbook {link.year}" if kind == "yearbook" else None)
    return {"ok": True}


# ── Public view (no auth — the token IS the capability) ───────────────────────

_GONE = "This share link does not exist (or was revoked)"


def _live_link(db: Session, token: str, *options) -> tuple[Optional[ShareLink], Optional[User]]:
    """(link, owner) for a token that opens, else (None, None): unknown,
    revoked and expired all look the same. An expired Yearbook link that
    still holds a preview picture loses it here (its expiry never moves)."""
    if not token or len(token) > 64:
        return None, None
    link = db.query(ShareLink).options(*options).filter(ShareLink.token == token).first()
    if link is None:
        return None, None
    if link.expires_at is not None and link.expires_at < datetime.utcnow():
        if link.preview_version is not None:
            link.preview_jpeg = None
            link.preview_version = None
            db.commit()
        return None, None
    owner = db.get(User, link.owner_id)
    if owner is None:
        return None, None
    return link, owner


@router.get("/share/{token}")
def public_share(
    token: str,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    link, owner = _live_link(db, token)
    if link is None or owner is None:
        raise HTTPException(status_code=404, detail=_GONE)

    if link.year is not None:
        out = _yearbook_public(link)
        if out is None:
            raise HTTPException(status_code=404, detail="This share link does not exist (or was revoked)")
        return out

    from backend.models.book import Book
    from backend.core.permissions import book_visibility_filter, user_can_see_book

    if link.saved_filter_id is not None:
        sf = db.get(SavedFilter, link.saved_filter_id)
        if sf is None:
            raise HTTPException(status_code=404, detail="This share link does not exist (or was revoked)")
        try:
            params = json.loads(sf.params or "{}")
        except ValueError:
            params = {}
        # Visibility is the OWNER's — a share can never show more than they see.
        query, _unsupported = shelf_query(db, owner, params)
        kind, title = "shelf", sf.name
    elif link.series_name is not None:
        query = db.query(Book).filter(
            Book.status == "active", Book.series == link.series_name,
            book_visibility_filter(db, owner),
        )
        kind, title = "series", link.series_name
    else:
        book = db.get(Book, link.book_id) if link.book_id else None
        if not book or book.status != "active" or not user_can_see_book(db, owner, book):
            raise HTTPException(status_code=404, detail="This share link does not exist (or was revoked)")
        serialized = _serialize_books(db, owner, [book])
        return {
            "kind": "book",
            "title": book.title,
            "totals": {
                "books": 1,
                "read": sum(1 for b in serialized if (b["stats"] or {}).get("status") == "read"),
                "total_seconds": sum((b["stats"] or {}).get("total_seconds", 0) for b in serialized),
            },
            "books": serialized,
        }

    books = (
        query.order_by(Book.series.asc().nullslast(),
                       Book.series_index.asc().nullslast(), Book.title.asc())
        .all()
    )
    seen: set[int] = set()
    unique = [b for b in books if not (b.id in seen or seen.add(b.id))]
    serialized = _serialize_books(db, owner, unique)
    out = {
        "kind": kind,
        "title": title,
        "totals": {
            "books": len(serialized),
            "read": sum(1 for b in serialized if (b["stats"] or {}).get("status") == "read"),
            "total_seconds": sum((b["stats"] or {}).get("total_seconds", 0) for b in serialized),
        },
        "books": serialized,
    }
    if kind == "series":
        out["series"] = _series_context(db, owner, title, unique)
    return out


def head_like_get(request: Request, response: Response) -> Response:
    """For a HEAD request: ``response``'s status and headers (also its
    Content-Length) without the body. Link preview crawlers often send HEAD
    before GET. A file response already answers HEAD on its own."""
    if request.method != "HEAD" or getattr(response, "path", None) is not None:
        return response
    out = Response(status_code=response.status_code)
    out.raw_headers = list(response.raw_headers)
    return out


@router.api_route("/share/{token}/card.jpg", methods=["GET", "HEAD"])
def public_share_card(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """A live Yearbook link's preview picture, the server's own JPEG. The
    same 404 as the JSON route for an unknown, revoked or expired token, for
    a link of another kind, and for a link without a picture. ``?v=`` (the
    version in ``og:image``) is ignored: it only makes caches that key by
    URL fetch again after a refresh. No max-age: every use revalidates (a
    304 while the bytes are the same), so a refresh or revoke shows at once."""
    link, _owner = _live_link(db, token, undefer(ShareLink.preview_jpeg))
    if link is None or link.year is None or not link.preview_jpeg or not link.preview_version:
        raise HTTPException(status_code=404, detail=_GONE)
    etag = f'"{link.preview_version}"'
    headers = {
        "Cache-Control": "no-cache",
        "ETag": etag,
        "X-Robots-Tag": "noindex, nofollow",
        "Content-Disposition": "inline",
    }
    if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    return head_like_get(request, Response(content=link.preview_jpeg, media_type="image/jpeg", headers=headers))


# ── The page at /share/<token>: link preview tags (served by backend.main) ────
#
# Chat apps and other crawlers read the page's HTML and run no script, so a
# Yearbook link's title, line and picture go into the HTML the server sends.
# Only a live Yearbook link gets them; every other answer is the plain page
# (the caller serves the file unchanged), so the page never tells a live
# link of another kind from an expired, revoked or unknown token. The text
# is English: the server does not know the visitor's language.

def _whole(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0


def yearbook_description(year: int, yb: dict) -> str:
    """One plain line from the frozen totals: hours of reading and books
    read (the summary card's first two numbers, rounded as it rounds). With
    no book read, the books started instead, as the card does; never a zero."""
    totals = yb.get("totals") if isinstance(yb.get("totals"), dict) else {}
    finished = yb.get("finished") if isinstance(yb.get("finished"), dict) else {}
    rng = yb.get("range") if isinstance(yb.get("range"), dict) else {}
    seconds = _whole(totals.get("seconds"))
    books = _whole(finished.get("count"))
    parts = []
    if seconds:
        hours = int(seconds / 3600 + 0.5)
        if hours == 0:
            parts.append("Under an hour of reading")
        elif hours == 1:
            parts.append("1 hour of reading")
        else:
            parts.append(f"{hours:,} hours of reading")
    started = _whole(totals.get("books_started"))
    if books:
        parts.append("1 book read" if books == 1 else f"{books:,} books read")
    elif started:
        parts.append("1 book started" if started == 1 else f"{started:,} books started")
    when = f"in {year} so far" if rng.get("is_current") is True else f"in {year}"
    if not parts:
        return f"A reader's year in books, {year}."
    return f"{' and '.join(parts)} {when}."


def _yearbook_head(base: str, link: ShareLink, pub: dict) -> tuple[str, str, str]:
    """(title, description, the tags) for a live Yearbook link."""
    year = link.year
    title = f"Yearbook {year}"
    line = yearbook_description(year, pub.get("yearbook") or {})
    page_url = f"{base}/share/{link.token}"
    tags: list[tuple[str, str, str]] = [
        ("name", "robots", "noindex, nofollow"),
        ("property", "og:type", "website"),
        ("property", "og:site_name", "Tome"),
        ("property", "og:title", title),
        ("property", "og:description", line),
        ("property", "og:url", page_url),
    ]
    if link.preview_version:
        image = f"{base}{_preview_path(link)}"
        w, h = YEARBOOK_PREVIEW_SIZE
        alt = f"Summary card of a reader's Yearbook {year}"
        tags += [
            ("property", "og:image", image),
            ("property", "og:image:type", "image/jpeg"),
            ("property", "og:image:width", str(w)),
            ("property", "og:image:height", str(h)),
            ("property", "og:image:alt", alt),
            ("name", "twitter:card", "summary_large_image"),
            ("name", "twitter:title", title),
            ("name", "twitter:description", line),
            ("name", "twitter:image", image),
            ("name", "twitter:image:alt", alt),
        ]
    else:
        tags += [
            ("name", "twitter:card", "summary"),
            ("name", "twitter:title", title),
            ("name", "twitter:description", line),
        ]
    esc = lambda v: html.escape(v, quote=True)  # noqa: E731
    out = "\n".join(f'    <meta {attr}="{esc(key)}" content="{esc(value)}" />' for attr, key, value in tags)
    return title, line, out


_TITLE_RE = re.compile(r"<title>.*?</title>", re.S | re.I)
_DESCRIPTION_RE = re.compile(r"""<meta\s+name=["']description["'][^>]*>""", re.I)


def yearbook_share_page(db: Session, request: Request, token: str, page: str) -> Optional[str]:
    """``page`` (the app's index.html) with the link preview tags of a live
    Yearbook link, or None to serve the page as it is."""
    from backend.core.urls import public_base_url

    link, _owner = _live_link(db, token)
    if link is None or link.year is None:
        return None
    pub = _yearbook_public(link)
    if pub is None or "</head>" not in page:
        return None
    title, line, tags = _yearbook_head(public_base_url(request), link, pub)
    page = _TITLE_RE.sub(lambda _m: f"<title>{html.escape(title)}</title>", page, count=1)
    page = _DESCRIPTION_RE.sub(
        lambda _m: f'<meta name="description" content="{html.escape(line, quote=True)}" />', page, count=1)
    # The tags go on their own lines just before the line that closes the head.
    at = page.index("</head>")
    at = page.rfind("\n", 0, at) + 1
    return f"{page[:at]}{tags}\n{page[at:]}"


_CLASSIC_PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{title}</title>
    <meta name="description" content="{line}" />
{tags}
    <style>
      html {{ color-scheme: light dark; }}
      body {{ margin: 0; min-height: 100vh; display: grid; place-items: center;
        font: 16px/1.5 system-ui, sans-serif; }}
      main {{ max-width: 28rem; padding: 2rem; }}
      h1 {{ font-size: 1.25rem; margin: 0 0 0.5rem; }}
      p {{ margin: 0; opacity: 0.75; }}
    </style>
  </head>
  <body>
    <main>
      <h1>{title}</h1>
      <p>This Yearbook cannot be shown here. This server runs Tome's classic
      interface, which does not include the Yearbook.</p>
    </main>
  </body>
</html>
"""


def yearbook_classic_page(db: Session, request: Request, token: str) -> Optional[str]:
    """A plain page for a live Yearbook link on a server that serves the
    classic interface (``TOME_UI=classic``), whose share page predates the
    Yearbook and cannot draw it. Carries the same link preview tags. None for
    any other link, which the classic page handles itself."""
    from backend.core.urls import public_base_url

    link, _owner = _live_link(db, token)
    if link is None or link.year is None:
        return None
    pub = _yearbook_public(link)
    if pub is None:
        return None
    title, line, tags = _yearbook_head(public_base_url(request), link, pub)
    return _CLASSIC_PAGE.format(
        title=html.escape(title), line=html.escape(line, quote=True), tags=tags)


def _series_context(db: Session, owner: User, name: str, books: list) -> dict:
    """Series-level metadata for the public page — status, arcs (name, range,
    description), the vol-1 description, and the owner's series rating. All
    curation, no content."""
    from backend.models.series_meta import Arc, SeriesMeta
    from backend.models.user_series_rating import UserSeriesRating

    meta = db.query(SeriesMeta).filter(SeriesMeta.series_name == name).first()
    arcs = (
        db.query(Arc)
        .filter(Arc.series_name == name)
        .order_by(Arc.start_index)
        .all()
    )
    rating_row = (
        db.query(UserSeriesRating)
        .filter(UserSeriesRating.user_id == owner.id,
                UserSeriesRating.series_name == name)
        .first()
    )
    first = books[0] if books else None
    return {
        "author": first.author if first else None,
        "description": first.description if first else None,
        "status": meta.status if meta else None,
        "rating": rating_row.rating if rating_row else None,
        "arcs": [
            {"name": a.name, "start_index": a.start_index,
             "end_index": a.end_index, "description": a.description}
            for a in arcs
        ],
    }


def _serialize_books(db: Session, owner: User, books: list) -> list[dict]:
    """THE whitelist. Every public payload goes through here; a field that
    isn't listed cannot leak.

    Includes the owner's reading stats for each book (time, days, status,
    finish date, per-day activity) — that is the owner's own data, not book
    content, and it is what makes a share worth looking at. Still zero routes
    to files."""
    from backend.services import reconciled_reading as rr
    from backend.services.reading_day import DayCtx

    book_ids = [b.id for b in books]
    status_rows = {
        s.book_id: s
        for s in db.query(UserBookStatus).filter(
            UserBookStatus.user_id == owner.id,
            UserBookStatus.book_id.in_(book_ids or [0]),
        )
    }
    ratings = {bid: s.rating for bid, s in status_rows.items() if s.rating is not None}

    # Reconciled per-day reading (UTC day-bucketing — the owner's exact tz is
    # unknown server-side and a public page doesn't need it to the hour).
    covered = rr.covered_book_ids(db, owner.id)
    day_secs = rr.book_day_seconds(db, owner.id, DayCtx(0), covered)
    activity: dict[int, list[dict]] = {}
    for (bid, day), secs in sorted(day_secs.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        if bid in (set(book_ids)) and secs > 0 and day is not None:
            activity.setdefault(bid, []).append({"date": day, "seconds": secs})

    def _stats(bid: int) -> dict | None:
        days = activity.get(bid, [])
        srow = status_rows.get(bid)
        status = srow.status if srow and srow.status in ("reading", "read") else None
        if not days and not status:
            return None
        return {
            "status": status,
            "total_seconds": sum(d["seconds"] for d in days),
            "reading_days": len(days),
            "first_day": days[0]["date"] if days else None,
            "last_day": days[-1]["date"] if days else None,
            "finished_on": (srow.finished_at.date().isoformat()
                            if srow and srow.finished_at else None),
            "activity": days,
        }
    highlights: dict[int, list[dict]] = {}
    for a in db.query(Annotation).filter(
        Annotation.user_id == owner.id,
        Annotation.book_id.in_(book_ids or [0]),
    ).order_by(Annotation.id):
        highlights.setdefault(a.book_id, []).append({
            # Whitelist within the whitelist: quote text, note, chapter. No
            # anchors, no device metadata.
            "text": a.highlighted_text,
            "note": a.note,
            "chapter": a.chapter,
        })
    return [
        {
            # book id is needed solely for the (already-public) cover
            # endpoint; everything below is the complete public surface.
            "id": b.id,
            "title": b.title,
            "author": b.author,
            "series": b.series,
            "series_index": b.series_index,
            "description": b.description,
            "tags": sorted({t.tag for t in b.tags}),
            "rating": ratings.get(b.id),
            "stats": _stats(b.id),
            "highlights": highlights.get(b.id, []),
        }
        for b in books
    ]


# ── Yearbook: the public whitelist ────────────────────────────────────────────
#
# The shape of ``backend/services/yearbook.py`` (its module docstring), key by
# key. A dict spec keeps only the keys it names; a one-item list spec applies
# its item to every element; ``_S`` is a JSON scalar (anything else becomes
# None); ``_Books`` is the id-keyed ``books`` map; a callable checks a scalar.
# A key the service adds later stays out of every public link until it is
# added here (tests/test_share_yearbook.py fails when the two drift).

_S = "scalar"


class _Books:
    def __init__(self, item: dict):
        self.item = item


_COVER_RE = re.compile(r"^/api/books/\d+/cover(\?v=\d+)?$")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _cover(v):
    return v if isinstance(v, str) and _COVER_RE.match(v) else None


def _color(v):
    return v if isinstance(v, str) and _COLOR_RE.match(v) else None


_GAP = {"series": _S, "from_index": _S, "to_index": _S, "from_book": _S, "to_book": _S,
        "at": _S, "seconds": _S, "then_seconds": _S}
_SPAN = {"book": _S, "days": _S, "from": _S, "to": _S, "words": _S, "seconds": _S,
         "total_days": _S, "read_days": [_S]}

_YEARBOOK_SPEC = {
    "year": _S, "basis": _S, "generated_at": _S,
    "range": {"from": _S, "to": _S, "is_current": _S, "days": _S},
    "totals": {"seconds": _S, "pages": _S, "sittings": _S, "real_sittings": _S, "days_read": _S,
               "days_total": _S, "full_days": _S, "rest_hours": _S, "share_of_year": _S,
               "share_basis": _S, "words": _S, "books_started": _S, "counted_from": _S,
               "days_counted": _S},
    "daily": [[_S]],
    "months": [_S], "hours": [_S], "weekdays": [_S],
    "streak": {"running_days": _S, "running_start": _S, "longest_days": _S,
               "longest_start": _S, "longest_end": _S},
    "best_day": {"date": _S, "seconds": _S, "books": [{"book": _S, "seconds": _S}]},
    "finished": {"count": _S, "never_marked": _S, "marked_no_reading": _S, "marked_not_counted": _S,
                 "by_month": [_S],
                 "books": [{"book": _S, "other": _S, "from": _S, "to": _S, "marked": _S,
                            "seconds": _S, "words": _S}]},
    "eras": {"mean_share": _S, "weeks": _S,
             "list": [{"name": _S, "series": _S, "book": _S, "from": _S, "to": _S, "weeks": _S,
                       "seconds": _S, "other": _S}]},
    "gaps": {"count": _S, "under_5_min": _S, "median_seconds": _S, "longest_seconds": _S,
             "longest": _GAP, "quickest": _GAP, "list": [_GAP]},
    "binges": [{"series": _S, "volumes": _S, "from": _S, "to": _S, "days": _S,
                "days_per_volume": _S, "seconds": _S, "books": [_S]}],
    "night": {"start_at": _S, "end_at": _S, "seconds": _S, "book": _S, "books": [_S], "sittings": _S,
              "after_midnight": _S, "after_3": _S, "after_4": _S},
    "one_more": {"count": _S, "nights": _S, "reading_nights": _S, "past_seconds": _S,
                 "record": {"date": _S, "count": _S, "until": _S, "book": _S},
                 "books": [{"book": _S, "count": _S}], "usual_lights_out": _S,
                 "deep": {"share": _S, "seconds": _S, "total_seconds": _S,
                          "longest": {"seconds": _S, "date": _S, "book": _S}}},
    "spans": {"fastest": _SPAN, "longest": _SPAN, "books": _S},
    "pace": {"wpm": _S, "seconds": _S, "dark_wpm": _S, "dark_seconds": _S, "light_wpm": _S,
             "light_seconds": _S, "hours": [{"hour": _S, "wpm": _S, "seconds": _S}],
             "series": [{"name": _S, "wpm": _S, "seconds": _S}],
             "within": [{"name": _S, "dark_wpm": _S, "light_wpm": _S, "dark_seconds": _S,
                         "light_seconds": _S}]},
    "comeback": {"days": _S, "from": _S, "to": _S, "book": _S, "seconds_since": _S},
    "projection": {"rate_seconds_per_day": _S, "days_left": _S, "last_day": _S, "total_seconds": _S},
    "ratings": {"count": _S, "average": _S, "five_star_count": _S, "five_star": [_S],
                "top": [{"book": _S, "rating": _S}]},
    "one_star": {"count": _S, "books": [{"book": _S, "rating": _S, "seconds": _S, "finished": _S,
                                         "marked": _S}]},
    "top_books": [{"book": _S, "seconds": _S}],
    "top_series": [{"name": _S, "seconds": _S, "volumes": _S, "finished": _S, "books": [_S]}],
    "dna": {"archetype": _S, "summary": _S},
    "books": _Books({"title": _S, "author": _S, "series": _S, "index": _S, "words": _S,
                     "cover": _cover, "color": _color, "finished_on": _S, "seconds": _S}),
}


def _whitelist(value, spec):
    """``value`` cut down to ``spec`` (see above). Never raises on odd input."""
    if spec is _S:
        return value if value is None or isinstance(value, (str, int, float, bool)) else None
    if callable(spec):
        return spec(value)
    if isinstance(spec, list):
        return [_whitelist(v, spec[0]) for v in value] if isinstance(value, list) else None
    if isinstance(spec, _Books):
        if not isinstance(value, dict):
            return None
        return {k: _whitelist(v, spec.item) for k, v in value.items()
                if isinstance(k, str) and k.isdigit()}
    if not isinstance(value, dict):
        return None
    return {k: _whitelist(value[k], sub) for k, sub in spec.items() if k in value}


def _yearbook_public(link: ShareLink) -> Optional[dict]:
    """THE Yearbook whitelist response: the stored story plus the minimum
    around it. No owner name (no share kind exposes one), no ids but the
    book ids the cover URLs carry anyway."""
    try:
        stored = json.loads(link.payload_json or "")
    except ValueError:
        return None
    if not isinstance(stored, dict):
        return None
    return {
        "kind": "yearbook",
        "year": link.year,
        "snapshot_at": _iso(link.snapshot_at),
        "expires_at": _iso(link.expires_at),
        "yearbook": _whitelist(stored, _YEARBOOK_SPEC),
    }
