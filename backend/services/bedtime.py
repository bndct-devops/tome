"""The reader's bedtime: one value per user, kept as a history.

A bedtime is minutes after local midnight (23:30 = 1410, 00:30 = 30). On a
night's clock that runs from 04:00 to 04:00, a value before 04:00 lies after
midnight: ``night_minutes`` turns a stored value into that clock (00:30 → 1470),
which is what the reading of a night is compared with.

Setting a bedtime never rewrites the past: the new value holds from the reading
day it was set on (``ReadingBedtime.effective_from``); earlier nights keep the
value that was in force then, or none.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from backend.models.chapter_stop import ReadingBedtime

ROLLOVER_MINUTES = 4 * 60
DAY_MINUTES = 24 * 60


def parse_hhmm(value: str) -> int:
    """"23:30" → 1410. Raises ValueError for anything that is not HH:MM."""
    parts = value.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError("bedtime must be HH:MM")
    hours, minutes = int(parts[0]), int(parts[1])
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError("bedtime must be HH:MM")
    return hours * 60 + minutes


def format_hhmm(minutes: int) -> str:
    minutes %= DAY_MINUTES
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def night_minutes(minutes: int) -> int:
    """Minutes on the night's own clock: a time before 04:00 is after midnight."""
    minutes %= DAY_MINUTES
    return minutes + DAY_MINUTES if minutes < ROLLOVER_MINUTES else minutes


def current(db: Session, user_id: int) -> Optional[int]:
    """The bedtime in force now, in minutes after midnight, or None."""
    row = (
        db.query(ReadingBedtime)
        .filter(ReadingBedtime.user_id == user_id)
        .order_by(ReadingBedtime.effective_from.desc(), ReadingBedtime.id.desc())
        .first()
    )
    return row.minutes if row else None


def set_bedtime(db: Session, user_id: int, minutes: Optional[int], today: date) -> Optional[int]:
    """Set (or with None switch off) the bedtime from reading day ``today`` on.

    A second change on the same reading day replaces that day's row. Returns
    the value now in force. The caller commits."""
    if minutes is not None and not (0 <= minutes < DAY_MINUTES):
        raise ValueError("bedtime out of range")
    row = (
        db.query(ReadingBedtime)
        .filter(ReadingBedtime.user_id == user_id, ReadingBedtime.effective_from == today)
        .order_by(ReadingBedtime.id.desc())
        .first()
    )
    if row is not None:
        row.minutes = minutes
    elif current(db, user_id) != minutes:
        # Off that stays off records nothing.
        db.add(ReadingBedtime(user_id=user_id, minutes=minutes, effective_from=today))
    db.flush()
    return current(db, user_id)


class BedtimeHistory:
    """A user's bedtimes, for looking up the value of many nights in one go."""

    def __init__(self, rows: list[tuple[date, Optional[int]]]):
        rows = sorted(rows, key=lambda r: r[0])
        self._days = [r[0] for r in rows]
        self._minutes = [r[1] for r in rows]

    def for_day(self, day: date) -> Optional[int]:
        """Bedtime in force on reading day ``day`` (minutes after midnight) or None."""
        i = bisect_right(self._days, day) - 1
        return self._minutes[i] if i >= 0 else None


def history(db: Session, user_id: int) -> BedtimeHistory:
    rows = (
        db.query(ReadingBedtime.effective_from, ReadingBedtime.minutes)
        .filter(ReadingBedtime.user_id == user_id)
        .order_by(ReadingBedtime.effective_from, ReadingBedtime.id)
        .all()
    )
    # A later row of the same day wins (set_bedtime keeps one per day; be safe).
    by_day: dict[date, Optional[int]] = {}
    for day, minutes in rows:
        by_day[day] = minutes
    return BedtimeHistory(list(by_day.items()))
