"""Yearbook: when it is available at all (the season) and when Tome offers it
to a reader (the Home card and the one bell notice).

The season (``season_status``, the one place the window is decided):

- Open from ``SEASON_OPENS`` (1 December) to ``SEASON_CLOSES`` (31 January),
  both days included, in the reader's own reading day (``DayCtx.today``,
  with its 04:00 rollover).
- Also open for ``INTRODUCTION_DAYS`` after the server first runs a version
  with Yearbook (``KEY_INTRODUCED``, stored on first use as the server's own
  UTC date, never a date derived from a client's timezone).
- ``TOME_YEARBOOK_ALWAYS`` (default false) opens it on every day; it does
  not change the offer below, so nobody is shown the card in July.
- Closed on every other day: the story, the years list, keep private and
  making or refreshing a share link are refused (``YearbookOutOfSeason``,
  403 ``reason: "out_of_season"`` with ``opens_on``). Share links already
  made keep working: they are frozen copies with their own expiry.

The offer, inside an open season (``offer_candidates``):

- In the season's December half (``SEASON_RUNNING_FROM_MONTH`` on): the
  running year, so far. In its January half: the year that just ended.
- In the introduction window outside the season: the running year from
  July on, else the year that ended; the other one when the first has
  nothing to show.

A year is offered only when it has enough to show (``worthy``): at least
``MIN_SECONDS`` of reading in it, or a book marked read in it.

Both rules are pure (tested); change them here.

The bell notice is made by ``ensure_notice``, called from the bell's own
request (``GET /api/notifications``): no scheduler, and only readers who
open Tome pay for the check. It is made at most once per user and year,
also with several workers: the ``yearbook_offers`` row is created with
INSERT .. ON CONFLICT DO NOTHING and claimed with a conditional UPDATE
(``notified_at IS NULL``); only the request whose UPDATE changed the row adds
the notice, in the same transaction. Nothing records opens, saves or shares.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models.instance_setting import InstanceSetting
from backend.models.notification import Notification
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.models.yearbook import YearbookOffer
from backend.services import reconciled_reading as rr
from backend.services.reading_day import DayCtx
from backend.services.reading_stats import finished_date

# ── The season: change the window here, nowhere else ─────────────────────────
SEASON_OPENS = (12, 1)    # (month, day): the first open day
SEASON_CLOSES = (1, 31)   # (month, day): the last open day (the season may wrap the new year)
INTRODUCTION_DAYS = 14    # also open this many days after the server first has Yearbook
SEASON_RUNNING_FROM_MONTH = 7  # from this month on the running year is offered, before it the year that ended

KEY_INTRODUCED = "yearbook_introduced_on"
MIN_SECONDS = 3600
NOTICE_KIND = "yearbook"

# A reader with nothing to show is checked again at most this often (per process).
_NEGATIVE_TTL_SECONDS = 600
_negative: dict[tuple[int, int, date], float] = {}
_negative_lock = threading.Lock()


# ── The rules ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Season:
    """``open``: Yearbook can be used today. ``why``: "season",
    "introduction" or "always" (``TOME_YEARBOOK_ALWAYS``) while open, None
    while closed. ``opens_on``: the next first day of the season while
    closed, None while open."""
    open: bool
    why: Optional[Literal["season", "introduction", "always"]]
    opens_on: Optional[date]

    def payload(self) -> dict:
        return {"open": self.open, "why": self.why,
                "opens_on": self.opens_on.isoformat() if self.opens_on else None}


def _in_season(today: date) -> bool:
    md = (today.month, today.day)
    if SEASON_OPENS <= SEASON_CLOSES:
        return SEASON_OPENS <= md <= SEASON_CLOSES
    return md >= SEASON_OPENS or md <= SEASON_CLOSES


def _introducing(today: date, introduced_on: Optional[date]) -> bool:
    return introduced_on is not None and introduced_on <= today < introduced_on + timedelta(days=INTRODUCTION_DAYS)


def season_status(today: date, introduced_on: Optional[date], always: bool = False) -> Season:
    """Whether Yearbook is available on the reader's ``today``. THE season
    rule: everything else (routes, Home card, bell, Stats entry) asks this.
    ``always`` (``TOME_YEARBOOK_ALWAYS``) opens it on every day; the offer
    (``offer_candidates``) never passes it, so the card and the bell keep
    their season either way."""
    if _in_season(today):
        return Season(True, "season", None)
    if _introducing(today, introduced_on):
        return Season(True, "introduction", None)
    if always:
        return Season(True, "always", None)
    opens = date(today.year, *SEASON_OPENS)
    if opens <= today:
        opens = date(today.year + 1, *SEASON_OPENS)
    return Season(False, None, opens)


def offer_candidates(today: date, introduced_on: Optional[date]) -> list[tuple[int, bool]]:
    """The years to offer on ``today``, in order of preference, as
    ``(year, running)``. Empty = nothing is offered today (always so while
    the season is closed). The caller takes the first one that has enough
    to show."""
    season = season_status(today, introduced_on)
    if not season.open:
        return []
    running, ended = (today.year, True), (today.year - 1, False)
    late = today.month >= SEASON_RUNNING_FROM_MONTH
    if season.why == "season":
        return [running] if late else [ended]
    return [running, ended] if late else [ended, running]


# ── Inputs of the rules ──────────────────────────────────────────────────────

def today_for(day: DayCtx) -> date:
    """The reader's today for the season and the offer (tests replace this
    to set the date; nothing else reads the clock here)."""
    return day.today()


def server_today() -> date:
    """The server's own date (UTC). Instance-wide values are written from
    this, never from a reader's clock (tests replace it)."""
    return datetime.now(timezone.utc).date()


def introduced_on(db: Session) -> date:
    """The day this server first offered Yearbook (stored on first use). The
    stored day is the server's UTC date (``server_today``): it opens the
    introduction window for every reader, so no client's ``tz_offset`` or
    ``tz`` may move it."""
    row = db.get(InstanceSetting, KEY_INTRODUCED)
    if row is not None:
        try:
            return date.fromisoformat(row.value)
        except ValueError:
            pass
    first = server_today()
    try:
        if row is None:
            db.add(InstanceSetting(key=KEY_INTRODUCED, value=first.isoformat()))
        else:
            row.value = first.isoformat()
        db.commit()
    except IntegrityError:
        db.rollback()
        row = db.get(InstanceSetting, KEY_INTRODUCED)
        if row is not None:
            try:
                return date.fromisoformat(row.value)
            except ValueError:
                pass
    return first


class YearbookOutOfSeason(Exception):
    """Yearbook is closed today. The app answers 403 with
    ``{detail, reason: "out_of_season", opens_on}`` (handler in main.py)."""
    reason = "out_of_season"

    def __init__(self, opens_on: date):
        self.opens_on = opens_on
        super().__init__(f"Yearbook is available from {_day_name(SEASON_OPENS)} to {_day_name(SEASON_CLOSES)}. "
                         f"It opens again on {opens_on.isoformat()}.")


def _day_name(md: tuple[int, int]) -> str:
    d = date(2000, *md)
    return f"{d.day} {d.strftime('%B')}"


def season(db: Session, day: DayCtx, today: Optional[date] = None) -> Season:
    """The season for this reader today (stores the introduction day on first
    use), with ``TOME_YEARBOOK_ALWAYS``."""
    from backend.core.config import settings
    today = today or today_for(day)
    return season_status(today, introduced_on(db), always=settings.yearbook_always)


def ensure_open(db: Session, day: DayCtx) -> None:
    """Raise ``YearbookOutOfSeason`` unless Yearbook is available today."""
    s = season(db, day)
    if not s.open:
        assert s.opens_on is not None
        raise YearbookOutOfSeason(s.opens_on)


Showing = Literal["reading", "status"]


def showing(db: Session, user: User, day: DayCtx, year: int) -> Optional[Showing]:
    """What the year has to show: ``"reading"`` with ``MIN_SECONDS`` of reading
    in it, ``"status"`` with books marked read in it but no reading time at
    all (a status-only Yearbook: no hours to promise), else None. A year with
    some reading under ``MIN_SECONDS`` and a book marked read is ``"reading"``."""
    from backend.services.yearbook import _epoch, _reading_day_start_utc
    covered = rr.covered_book_ids(db, user.id)
    start = _reading_day_start_utc(day, date(year, 1, 1))
    end = _reading_day_start_utc(day, date(year + 1, 1, 1))
    seconds, _n, _p = rr.totals(db, user.id, day, covered, start, end, sessions=False)
    if seconds >= MIN_SECONDS:
        return "reading"
    for row in (db.query(UserBookStatus)
                .filter(UserBookStatus.user_id == user.id, UserBookStatus.status == "read")
                .all()):
        fd = finished_date(row)
        if fd is not None and day.py_day(_epoch(fd)).year == year:
            return "reading" if seconds > 0 else "status"
    return None


def worthy(db: Session, user: User, day: DayCtx, year: int) -> bool:
    """Enough to show: ``MIN_SECONDS`` of reading in the year, or a book marked
    read in it (a status-only Yearbook)."""
    return showing(db, user, day, year) is not None


def _showing_cached(db: Session, user: User, day: DayCtx, year: int, today: date) -> Optional[Showing]:
    key = (user.id, year, today)
    now = time.monotonic()
    with _negative_lock:
        seen = _negative.get(key)
        if seen is not None and now - seen < _NEGATIVE_TTL_SECONDS:
            return None
    ok = showing(db, user, day, year)
    if not ok:
        with _negative_lock:
            if len(_negative) > 10_000:
                _negative.clear()
            _negative[key] = now
    return ok


def reset_cache() -> None:
    """Forget the "nothing to show" answers (tests)."""
    with _negative_lock:
        _negative.clear()


# ── What the reader is offered ───────────────────────────────────────────────

def current_offer(db: Session, user: User, day: DayCtx, today: Optional[date] = None) -> Optional[dict]:
    """``{year, running, reading}`` of the Yearbook offered today, or None.
    ``reading`` is false for a year with marked books and no reading time,
    so the card does not promise hours."""
    today = today or today_for(day)
    for year, running in offer_candidates(today, introduced_on(db)):
        kind = _showing_cached(db, user, day, year, today)
        if kind:
            return {"year": year, "running": running, "reading": kind == "reading"}
    return None


def _offer_row(db: Session, user_id: int, year: int) -> Optional[YearbookOffer]:
    return db.query(YearbookOffer).filter_by(user_id=user_id, year=year).first()


def card(db: Session, user: User, day: DayCtx, today: Optional[date] = None) -> Optional[dict]:
    """The Home card: the offer unless the reader closed it for that year."""
    offer = current_offer(db, user, day, today)
    if offer is None:
        return None
    row = _offer_row(db, user.id, offer["year"])
    if row is not None and row.dismissed_at is not None:
        return None
    return offer


def dismiss(db: Session, user: User, year: int) -> None:
    """The reader closed the Home card for ``year``: it stays closed."""
    _ensure_row(db, user.id, year)
    db.execute(update(YearbookOffer)
               .where(YearbookOffer.user_id == user.id, YearbookOffer.year == year,
                      YearbookOffer.dismissed_at.is_(None))
               .values(dismissed_at=datetime.utcnow()))
    db.commit()


def _ensure_row(db: Session, user_id: int, year: int) -> None:
    db.execute(sqlite_insert(YearbookOffer)
               .values(user_id=user_id, year=year, created_at=datetime.utcnow())
               .on_conflict_do_nothing(index_elements=["user_id", "year"]))


def ensure_notice(db: Session, user: User, day: DayCtx, today: Optional[date] = None) -> bool:
    """Make the one bell notice for the year offered today, if it is not made
    yet. True when this call made it. Never raises: the bell must load."""
    try:
        today = today or today_for(day)
        candidates = offer_candidates(today, introduced_on(db))
        if not candidates:
            return False
        years = [y for y, _r in candidates]
        done = (db.query(YearbookOffer.id)
                .filter(YearbookOffer.user_id == user.id, YearbookOffer.year.in_(years),
                        YearbookOffer.notified_at.isnot(None))
                .first())
        if done is not None:
            return False
        offer = None
        for year, running in candidates:
            kind = _showing_cached(db, user, day, year, today)
            if kind:
                offer = (year, running, kind)
                break
        if offer is None:
            return False
        year, running, kind = offer
        _ensure_row(db, user.id, year)
        claimed = db.execute(update(YearbookOffer)
                             .where(YearbookOffer.user_id == user.id, YearbookOffer.year == year,
                                    YearbookOffer.notified_at.is_(None))
                             .values(notified_at=datetime.utcnow()))
        if claimed.rowcount != 1:
            db.commit()  # another request made it; the row is theirs
            return False
        db.add(Notification(
            user_id=user.id,
            kind=NOTICE_KIND,
            title=f"Your {year} so far in the Yearbook" if running else f"Your Yearbook for {year} is ready",
            body=_notice_body(year, running, kind),
            link=f"/yearbook/{year}",
        ))
        db.commit()
        return True
    except Exception:  # noqa: BLE001 - a notice must never break the bell
        db.rollback()
        return False


def _notice_body(year: int, running: bool, kind: Showing) -> str:
    """The bell notice's line. A year of marked books with no reading time
    promises no reading time."""
    if kind == "status":
        return (f"The books you marked as read in {year}, as pages to click through, up to today."
                if running else f"The books you marked as read in {year}, as pages to click through.")
    return ("Your reading year as pages to click through, up to today."
            if running else "Your reading year as pages to click through.")
