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

import unicodedata
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.stats import _memoized_db
from backend.core.database import get_db
from backend.core.security import get_current_user
from backend.models.user import User
from backend.models.yearbook import YearbookPrivateSeries
from backend.services import yearbook as yearbook_service
from backend.services import yearbook_offer
from backend.services.reading_day import TZ_NAME_MAX, TZ_OFFSET_LIMIT, DayCtx
from backend.services.yearbook import PrivateSeries, series_key

router = APIRouter(tags=["stats"])

MAX_PRIVATE_SERIES = 500
# A private series name is never cut (a cut name could stop matching its
# series). A name longer than this is taken only when it is the series of a
# book the reader can see (book series names are free text with no limit, so
# every offered choice stays tickable); any other longer name is refused (422).
SERIES_NAME_MAX = 4096


def _tz_offset_query():
    return Query(0, ge=-TZ_OFFSET_LIMIT, le=TZ_OFFSET_LIMIT,
                 description="Client timezone offset in minutes (JS getTimezoneOffset)")


def _tz_query():
    return Query(None, max_length=TZ_NAME_MAX, description="IANA timezone name for DST-correct day bucketing")


def _long_series_keys(db: Session, user: User) -> set[str]:
    """Keys of the series longer than SERIES_NAME_MAX of books ``user`` can see."""
    from sqlalchemy import func

    from backend.core.permissions import book_visibility_filter
    from backend.models.book import Book
    q = db.query(Book.series).filter(Book.series.isnot(None), func.length(Book.series) > SERIES_NAME_MAX)
    vis = book_visibility_filter(db, user)
    if vis is not True:
        q = q.filter(vis)
    return {series_key(r[0]) for r in q.distinct().all()}


def clean_private_names(names, db: Session, user: User) -> list[str]:
    """Names from a client for the private list: NFC and trimmed, empty ones
    dropped, one per ``series_key`` (first spelling wins). A name longer than
    SERIES_NAME_MAX is taken only when it is the series of a book ``user``
    can see, else 422. Used for the stored list, the share body and the
    ``private=`` query, so every way in follows one rule."""
    out: list[str] = []
    seen: set[str] = set()
    long_keys: Optional[set[str]] = None
    for raw in names or ():
        if not isinstance(raw, str):
            continue
        name = unicodedata.normalize("NFC", raw).strip()
        k = series_key(name)
        if len(name) > SERIES_NAME_MAX:
            if long_keys is None:
                long_keys = _long_series_keys(db, user)
            if k not in long_keys:
                raise HTTPException(status_code=422,
                                    detail=f"A series name is longer than {SERIES_NAME_MAX} characters")
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(name)
    return out


def refuse_future_year(year: int, day: DayCtx) -> None:
    """422 for a year after the reader's current one: nothing can be in it
    yet, so nothing is stored for it (share links, the card's dismissal)."""
    if year > yearbook_offer.today_for(day).year:
        raise HTTPException(status_code=422, detail="This year has not started yet")


def stored_private(db: Session, user_id: int) -> list[str]:
    """The reader's private series, by name (as stored; compare them only
    through ``PrivateSeries``)."""
    rows = db.query(YearbookPrivateSeries.series_name).filter(YearbookPrivateSeries.user_id == user_id).all()
    return sorted((r[0] for r in rows), key=str.casefold)


class PrivateSeriesIn(BaseModel):
    series: list[str] = Field(default_factory=list, max_length=MAX_PRIVATE_SERIES)


@router.get("/stats/yearbook/years")
def get_yearbook_years(
    tz_offset: int = _tz_offset_query(),
    tz: str | None = _tz_query(),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    yearbook_offer.ensure_open(db, day)
    return yearbook_service.available_years(db, current_user, day)


@router.get("/stats/yearbook/offer")
def get_yearbook_offer(
    tz_offset: int = _tz_offset_query(),
    tz: str | None = _tz_query(),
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
    tz_offset: int = _tz_offset_query(),
    tz: str | None = _tz_query(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """No audit entry: a personal display preference, like the private list.
    A year after the reader's current one is refused (422)."""
    refuse_future_year(year, DayCtx(tz_offset, tz))
    yearbook_offer.dismiss(db, current_user, year)
    return {"ok": True}


@router.get("/stats/yearbook/private")
def get_yearbook_private(
    year: int | None = Query(None, ge=1970, le=9999, description="Also list the series read in this year"),
    tz_offset: int = _tz_offset_query(),
    tz: str | None = _tz_query(),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    yearbook_offer.ensure_open(db, day)
    stored = stored_private(db, current_user.id)
    out: dict = {"private": stored}
    if year is not None:
        refuse_future_year(year, day)
        choices = yearbook_service.series_choices(db, current_user, day, year)
        # A stored name is given in the spelling of the choice it matches, so
        # the panel's tick (an exact compare) shows what the payload does.
        keep = PrivateSeries(stored)
        shown = [c for c in choices if c in keep]
        rest = [n for n in stored if not any(c in PrivateSeries([n]) for c in shown)]
        out["private"] = sorted(shown + rest, key=str.casefold)
        out["choices"] = choices
    return out


@router.put("/stats/yearbook/private")
def put_yearbook_private(
    body: PrivateSeriesIn,
    tz_offset: int = _tz_offset_query(),
    tz: str | None = _tz_query(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    yearbook_offer.ensure_open(db, DayCtx(tz_offset, tz))
    wanted = {series_key(n): n for n in clean_private_names(body.series, db, current_user)}
    kept: set[str] = set()
    for row in db.query(YearbookPrivateSeries).filter(YearbookPrivateSeries.user_id == current_user.id).all():
        k = series_key(row.series_name)
        # A stored spelling stays while its series is wanted (one row per series).
        if k in wanted and k not in kept:
            kept.add(k)
        else:
            db.delete(row)
    db.flush()
    for k, name in sorted(wanted.items()):
        if k not in kept:
            db.add(YearbookPrivateSeries(user_id=current_user.id, series_name=name))
    db.commit()
    return {"private": stored_private(db, current_user.id)}


@router.get("/stats/yearbook")
def get_yearbook(
    year: int | None = Query(None, ge=1970, le=9999, description="The year; default the current one"),
    tz_offset: int = _tz_offset_query(),
    tz: str | None = _tz_query(),
    private: list[str] | None = Query(None, description="Series to keep private; default the stored choice"),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    day = DayCtx(tz_offset, tz)
    yearbook_offer.ensure_open(db, day)
    if private is not None and len(private) > MAX_PRIVATE_SERIES:
        raise HTTPException(status_code=422, detail=f"At most {MAX_PRIVATE_SERIES} series can be kept private")
    keep = stored_private(db, current_user.id) if private is None else clean_private_names(private, db, current_user)
    if year is None:
        year = yearbook_offer.today_for(day).year
    # A future year has nothing in it, and 9999 would overflow the date math.
    refuse_future_year(year, day)
    return yearbook_service.yearbook(db, current_user, day, year, private=keep)
