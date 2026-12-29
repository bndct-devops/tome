"""Stats routes for deep reading and "One more chapter" (``/api/stats/depth*``)."""
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.api.stats import _resolve_range
from backend.core.database import get_db
from backend.core.permissions import visible_book_or_404
from backend.core.security import get_current_user
from backend.models.user import User
from backend.services import reading_depth
from backend.services.reading_day import DayCtx

router = APIRouter(tags=["stats"])


@router.get("/stats/depth")
def get_depth(
    days: int = Query(30, ge=0),
    start: Optional[str] = Query(None, description="Custom range start (YYYY-MM-DD, local). Overrides `days`."),
    end: Optional[str] = Query(None, description="Custom range end (YYYY-MM-DD, local, inclusive)."),
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: Optional[str] = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Unbroken reading and the chapters read past the usual lights-out."""
    day = DayCtx(tz_offset, tz)
    cutoff, _, first, last = _resolve_range(days, start, end, tz_offset)
    if first is None and cutoff is not None:
        # A sitting counts by the reading day it started on, so whole days.
        first = day.py_day(int(cutoff.replace(tzinfo=timezone.utc).timestamp()))
    return reading_depth.depth_payload(db, current_user, day, first, last)


def _instant(value: str, name: str) -> float:
    try:
        at = datetime.fromisoformat(value)
        return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        raise HTTPException(status_code=422, detail=f"{name} must be an ISO 8601 time")


@router.get("/stats/depth/sittings")
def get_depth_sittings(
    on_day: Optional[str] = Query(None, alias="day", description="A reading day (YYYY-MM-DD)"),
    book_id: Optional[int] = Query(None, description="Newest sittings of this book"),
    limit: int = Query(8, ge=1, le=50, description="With `book_id` only"),
    from_: Optional[str] = Query(None, alias="from", description="With `to`: sittings that start in the window"),
    to: Optional[str] = Query(None),
    tz_offset: int = Query(0),
    tz: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Sittings as their stretches, breaks and chapter ends."""
    if (from_ is None) != (to is None):
        raise HTTPException(status_code=422, detail="from and to go together")
    if sum(v is not None for v in (on_day, book_id, from_)) != 1:
        raise HTTPException(status_code=422, detail="Give exactly one of day, book_id, or from and to")
    wanted: Optional[date] = None
    if on_day is not None:
        try:
            wanted = datetime.strptime(on_day, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=422, detail="day must be YYYY-MM-DD")
    window = (_instant(from_, "from"), _instant(to, "to")) if from_ is not None and to is not None else None
    return reading_depth.sittings_payload(
        db, current_user, DayCtx(tz_offset, tz), on_day=wanted, book_id=book_id, limit=limit, window=window)


@router.get("/stats/depth/book/{book_id}")
def get_depth_book(
    book_id: int,
    tz_offset: int = Query(0),
    tz: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """One book's share of deep reading and its chapters read past lights-out."""
    visible_book_or_404(db, current_user, book_id)
    return reading_depth.book_payload(db, current_user, DayCtx(tz_offset, tz), book_id)
