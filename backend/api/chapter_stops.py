"""Bedtime, the answers of the reader's "One more chapter" card, and the page
turns of Tome's own readers.

``router`` holds the routes of the web and the apps (``/api/reading/...``),
``plugin_router`` the ones the KOReader plugin calls with its key
(``/api/tome-sync/...``).
"""
import math
import time
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.api.tome_sync import _get_api_key_user
from backend.core.database import get_db
from backend.core.permissions import book_visibility_filter, visible_book_or_404
from backend.core.security import get_current_user
from backend.models.book import Book
from backend.models.chapter_stop import CHOICES, ChapterStop
from backend.models.reader_turn import ReaderTurn
from backend.models.user import User
from backend.services import bedtime as bedtime_service
from backend.services.audit import audit
from backend.services.reading_day import DayCtx

router = APIRouter(tags=["reading"])
plugin_router = APIRouter(tags=["tome-sync"])

MAX_EVENTS = 200
MAX_TURNS = 500
# A turn shorter than this is leafing through; a longer one than the cap is a
# reader who has put the book down.
MIN_TURN_SECONDS = 2
MAX_TURN_SECONDS = 120
# A device clock may run ahead a little; an answer from further on is wrong.
MAX_AHEAD_SECONDS = 24 * 3600


# ── Bedtime ──────────────────────────────────────────────────────────────────

class BedtimeBody(BaseModel):
    # Required, so an empty body cannot switch the bedtime off by accident.
    bedtime: Optional[str]

    @field_validator("bedtime")
    @classmethod
    def _hhmm(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            bedtime_service.parse_hhmm(value)
        return value


def _shape(minutes: Optional[int]) -> dict:
    return {"bedtime": None if minutes is None else bedtime_service.format_hhmm(minutes)}


def _change_bedtime(db: Session, user: User, body: BedtimeBody, ctx: DayCtx) -> dict:
    old = bedtime_service.current(db, user.id)
    wanted = None if body.bedtime is None else bedtime_service.parse_hhmm(body.bedtime)
    new = bedtime_service.set_bedtime(db, user.id, wanted, ctx.today())
    if new != old:
        audit(
            db, "reading.bedtime_changed",
            user_id=user.id, username=user.username, resource_type="user", resource_id=user.id,
            details={"old": _shape(old)["bedtime"], "new": _shape(new)["bedtime"]},
            commit=False,
        )
    db.commit()
    return _shape(new)


@router.get("/reading/bedtime")
def get_bedtime(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return _shape(bedtime_service.current(db, current_user.id))


@router.put("/reading/bedtime")
def put_bedtime(
    body: BedtimeBody,
    tz_offset: int = Query(0, description="JS getTimezoneOffset() in minutes"),
    tz: Optional[str] = Query(None, description="IANA zone name; wins over tz_offset"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Set the bedtime from the reader's today on; null switches it off."""
    return _change_bedtime(db, current_user, body, DayCtx(tz_offset, tz))


@plugin_router.get("/tome-sync/bedtime")
def plugin_get_bedtime(
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
) -> dict:
    return _shape(bedtime_service.current(db, user.id))


@plugin_router.put("/tome-sync/bedtime")
def plugin_put_bedtime(
    body: BedtimeBody,
    tz_offset: int = Query(0, description="JS getTimezoneOffset() in minutes"),
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
) -> dict:
    return _change_bedtime(db, user, body, DayCtx(tz_offset))


# ── Answers of the card ──────────────────────────────────────────────────────

class ChapterStopEvent(BaseModel):
    uuid: str = Field(min_length=36, max_length=36)
    book_id: Optional[int] = None
    at: int
    choice: str
    fraction: Optional[float] = None
    chapter: Optional[str] = None
    device: Optional[str] = None


class ChapterStopsBody(BaseModel):
    events: list[ChapterStopEvent] = Field(max_length=MAX_EVENTS)


def _clean(text: Optional[str], limit: int) -> Optional[str]:
    """Trimmed and cut to the column, so a long title never blocks a queue."""
    text = (text or "").strip()
    return text[:limit] or None


def _store_stops(db: Session, user: User, body: ChapterStopsBody) -> dict:
    """Store what the card was answered. A uuid Tome already has is counted as
    ``known`` and changes nothing, so a device may send its queue again."""
    latest = int(time.time()) + MAX_AHEAD_SECONDS
    # SQLite integers end at 2**63; no book has such an id.
    asked = {e.book_id for e in body.events if e.book_id is not None and 0 < e.book_id < 2**63}
    visible = {
        row[0]
        for row in db.query(Book.id).filter(Book.id.in_(asked), book_visibility_filter(db, user))
    } if asked else set()

    stored = known = skipped = 0
    for event in body.events:
        if event.choice not in CHOICES or not 0 < event.at <= latest:
            skipped += 1
            continue
        fraction = event.fraction
        if fraction is not None and not 0 <= fraction <= 1:  # also NaN
            fraction = None
        result = db.execute(
            sqlite_insert(ChapterStop)
            .values(
                user_id=user.id,
                book_id=event.book_id if event.book_id in visible else None,
                at=event.at,
                choice=event.choice,
                fraction=fraction,
                chapter=_clean(event.chapter, 512),
                device=_clean(event.device, 255),
                event_uuid=event.uuid,
                created_at=datetime.utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["event_uuid"])
        )
        if result.rowcount:
            stored += 1
        else:
            known += 1
    db.commit()
    return {"stored": stored, "known": known, "skipped": skipped}


@plugin_router.post("/tome-sync/chapter-stops")
def post_chapter_stops(
    body: ChapterStopsBody,
    db: Session = Depends(get_db),
    user: User = Depends(_get_api_key_user),
) -> dict:
    return _store_stops(db, user, body)


@router.post("/reading/chapter-stops")
def post_web_chapter_stops(
    body: ChapterStopsBody,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """The same answers from Tome's own readers."""
    return _store_stops(db, current_user, body)


# ── Page turns of Tome's own readers ─────────────────────────────────────────

class Turn(BaseModel):
    at: int
    seconds: int
    fraction: float
    screen: float


class TurnsBody(BaseModel):
    book_id: int
    source: Literal["web"] = "web"
    turns: list[Turn] = Field(max_length=MAX_TURNS)


def _share(value: float) -> float:
    """Clamped to 0..1; NaN and infinities become 0."""
    return min(max(value, 0.0), 1.0) if math.isfinite(value) else 0.0


@router.post("/reading/turns")
def post_turns(
    body: TurnsBody,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Store page turns. One Tome already has (same book, same second) counts
    as ``known`` and changes nothing, so a reader may send a batch again."""
    if not 0 < body.book_id < 2**63:
        raise HTTPException(status_code=404, detail="Book not found")
    book = visible_book_or_404(db, current_user, body.book_id)
    latest = int(time.time()) + MAX_AHEAD_SECONDS

    stored = known = 0
    for turn in body.turns:
        if turn.seconds < MIN_TURN_SECONDS or not 0 < turn.at <= latest:
            continue
        result = db.execute(
            sqlite_insert(ReaderTurn)
            .values(
                user_id=current_user.id,
                book_id=book.id,
                at=turn.at,
                seconds=min(turn.seconds, MAX_TURN_SECONDS),
                fraction=_share(turn.fraction),
                screen=_share(turn.screen),
                source=body.source,
                created_at=datetime.utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["user_id", "book_id", "at", "source"])
        )
        if result.rowcount:
            stored += 1
        else:
            known += 1
    db.commit()
    return {"stored": stored, "known": known}
