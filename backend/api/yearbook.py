"""Yearbook: a reader's year in books (``backend/services/yearbook.py``).

Static paths under /stats in their own router, registered before stats.py,
so nothing there can shadow them.

- ``GET /stats/yearbook?year=&tz=&tz_offset=&private=`` the year's payload.
  ``private`` (repeatable) names the series to keep out of it; without the
  parameter the reader's stored choice applies, and ``private=`` (empty)
  asks for the payload with nothing kept private.
- ``GET /stats/yearbook/years`` the years that have a Yearbook.
- ``GET /stats/yearbook/private?year=`` the stored choice, plus (with a
  year) the series the reader could keep private for that year.
- ``PUT /stats/yearbook/private`` replaces the stored choice.
- ``GET /stats/yearbook/offer`` the Home card and the season:
  ``{offer: {year, running} | null, season: {open, why, opens_on}}``
  (both rules are in ``backend/services/yearbook_offer.py``).

Outside the season the story, the years list and both private routes answer
403 ``{detail, reason: "out_of_season", opens_on}``; the offer route and the
card's dismiss keep answering (the offer is then null).
- ``POST /stats/yearbook/offer/{year}/dismiss`` closes that card for the year.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.stats import _memoized_db
from backend.core.database import get_db
from backend.core.security import get_current_user
from backend.models.user import User
from backend.models.yearbook import YearbookPrivateSeries
from backend.services import yearbook as yearbook_service
from backend.services import yearbook_offer
from backend.services.reading_day import DayCtx

router = APIRouter(tags=["stats"])

MAX_PRIVATE_SERIES = 500
SERIES_NAME_MAX = 512


def stored_private(db: Session, user_id: int) -> list[str]:
    """The reader's private series, by name."""
    rows = db.query(YearbookPrivateSeries.series_name).filter(YearbookPrivateSeries.user_id == user_id).all()
    return sorted((r[0] for r in rows), key=str.casefold)


class PrivateSeriesIn(BaseModel):
    series: list[str] = Field(default_factory=list, max_length=MAX_PRIVATE_SERIES)


@router.get("/stats/yearbook/years")
def get_yearbook_years(
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: str | None = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    yearbook_offer.ensure_open(db, day)
    return yearbook_service.available_years(db, current_user, day)


@router.get("/stats/yearbook/offer")
def get_yearbook_offer(
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: str | None = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    today = yearbook_offer.today_for(day)
    return {"offer": yearbook_offer.card(db, current_user, day, today),
            "season": yearbook_offer.season(db, day, today).payload()}


@router.post("/stats/yearbook/offer/{year}/dismiss")
def dismiss_yearbook_offer(
    year: int = Path(..., ge=1970, le=9999),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """No audit entry: a personal display preference, like the private list."""
    yearbook_offer.dismiss(db, current_user, year)
    return {"ok": True}


@router.get("/stats/yearbook/private")
def get_yearbook_private(
    year: int | None = Query(None, ge=1970, le=9999, description="Also list the series read in this year"),
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: str | None = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    yearbook_offer.ensure_open(db, day)
    out: dict = {"private": stored_private(db, current_user.id)}
    if year is not None:
        out["choices"] = yearbook_service.series_choices(db, current_user, day, year)
    return out


@router.put("/stats/yearbook/private")
def put_yearbook_private(
    body: PrivateSeriesIn,
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: str | None = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    yearbook_offer.ensure_open(db, DayCtx(tz_offset, tz))
    wanted = {s.strip()[:SERIES_NAME_MAX] for s in body.series if s and s.strip()}
    have = {r.series_name: r for r in
            db.query(YearbookPrivateSeries).filter(YearbookPrivateSeries.user_id == current_user.id).all()}
    for name, row in have.items():
        if name not in wanted:
            db.delete(row)
    for name in sorted(wanted - set(have)):
        db.add(YearbookPrivateSeries(user_id=current_user.id, series_name=name))
    db.commit()
    return {"private": stored_private(db, current_user.id)}


@router.get("/stats/yearbook")
def get_yearbook(
    year: int | None = Query(None, ge=1970, le=9999, description="The year; default the current one"),
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: str | None = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    private: list[str] | None = Query(None, description="Series to keep private; default the stored choice"),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    yearbook_offer.ensure_open(db, day)
    keep = stored_private(db, current_user.id) if private is None else [p for p in private if p]
    return yearbook_service.yearbook(db, current_user, day, year if year is not None else day.today().year,
                                     private=keep)
