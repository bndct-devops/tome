"""Yearbook: one reader's year in books, as one self-contained dict.

``yearbook(db, user, day, year, private=...)`` returns everything the story
pages render, already resolved: titles, series names, cover URLs and every
number. Nothing in it needs a later lookup, so the dict can be stored frozen
(a share link) and rendered from alone. It is plain JSON (str, int, float,
bool, None, list, dict).

How it counts
=============

Built on the Stats machinery, so totals here equal Stats for the same range:

- Time, pages, the day grid, hours and weekdays come from
  ``reconciled_reading`` (page-stats win over the live device sessions they
  describe; every other session stays additive).
- Days are ``DayCtx`` reading days (local day, 04:00 rollover, DST-correct
  with an IANA zone). A sitting belongs to the reading day it started on.
- Units: the live sessions the totals keep, plus page-stat sittings clustered
  per book with the same 30-minute rule as ``reconciled_reading``.
- A book's sittings: its units closer than 30 minutes merged. A *real*
  sitting is 5 minutes or more. Shorter ones count in total time but never
  decide when a book started or ended, a gap between volumes or a binge.
- The year's sittings (``totals.sittings``): all units of the year, across
  books, merged when the next starts less than 20 minutes after the previous
  ended (the same merge the latest night uses): one sit-down is one sitting,
  even when it runs into the next volume.

The range is 1 January to the last counted day: the whole year once it is
over; while it runs, today when there is reading today, else yesterday.
``as_of`` (tests, verification) treats that day as today and ignores
anything after it.

Book-level blocks only name books the user can see (``book_visibility_filter``);
totals, days and hours are the user's own reading, exactly as Stats counts it.

Keep private
============

``private`` is a set of series names. A series is private when its name and
a private name are equal under ``series_key`` (NFKC, format characters
dropped, dashes as "-", whitespace runs collapsed and trimmed, casefolded),
so "Copper Gate ", "copper gate", a full-width or a decomposed spelling are
one series. ``PrivateSeries`` is the only way a name
is compared with the private set. Their reading still counts in every
total and count, but nothing in the payload names them: ``_assemble`` is the
one place that decides what a block may show, and every block goes through
it. Their books never enter ``books``; in ``eras`` and ``finished.books``
(the timelines) they are unnamed ``other`` entries; pages built around one
book or series (binges, fastest and longest, latest night, the way back,
favourites, the "one more chapter" record and books, top lists) pick the
next visible one.

Payload shape
=============

Book references are ids (int) into ``books``; ``books`` holds exactly the
books the payload references. Times ``*_at`` are local wall-clock
"YYYY-MM-DDTHH:MM"; dates are reading days "YYYY-MM-DD". A block without
data is null.

- ``year``, ``basis`` ("reading" | "status" | "none"), ``generated_at`` (UTC ISO).
- ``range``: ``from``, ``to`` (last counted day, null when none), ``is_current``
  (the year is still running), ``days`` (days in the range).
- ``totals``: ``seconds``, ``pages``, ``sittings``, ``real_sittings``,
  ``days_read``, ``days_total``, ``full_days``, ``rest_hours``,
  ``share_of_year`` (0..1), ``share_basis`` ("so_far": of the days in the
  range, while the year runs; "year": of the whole year afterwards),
  ``words`` (word counts of the books read to the end), ``books_started``
  (visible books whose first real sitting is in the year), ``counted_from``
  (the reader's first recorded reading day when it falls inside the year
  after 1 January, else null) and ``days_counted`` (the days of the range
  from that day on; ``days_total`` otherwise).
- ``daily``: [[date, seconds]] for every day of the range (empty without reading).
- ``months``: 12 seconds; ``hours``: 24 seconds by local start hour;
  ``weekdays``: 7 seconds, Monday first.
- ``streak``: ``running_days``, ``running_start`` (the run that reaches the
  range end, counted across years like the Stats streak), ``longest_days``,
  ``longest_start``, ``longest_end`` (inside the year).
- ``best_day``: ``date``, ``seconds``, ``books`` [{book, seconds}].
- ``finished``: ``count``, ``never_marked`` (read to the end, never marked
  read), ``marked_no_reading`` (marked read in the year with no reading in
  it; not counted), ``marked_not_counted`` (marked read in the year, some
  reading, but short of the rule; not counted), ``by_month`` (12 counts),
  ``books``: the year book by book, by first sitting: {book, from, to,
  marked, seconds, words}, or for private reading {book: null, other: true,
  from, to}.
- ``eras``: ``mean_share`` (0..1), ``weeks`` (weeks with reading), ``list``
  [{name, series, book, from, to, weeks, seconds, other}].
- ``gaps``: ``count``, ``under_5_min``, ``median_seconds``,
  ``longest_seconds``, ``longest`` and ``quickest`` (a list item, visible
  series only), ``list`` [{series, from_index, to_index, from_book, to_book,
  at, seconds, then_seconds}] by date (series and books null when private).
- ``binges``: [{series, volumes, from, to, days, days_per_volume, seconds,
  books}]: the runs at binge pace (``BINGE_MAX_DAYS_PER_VOLUME``) biggest
  first, then the slower ones; null when no visible run is at that pace.
- ``night``: ``start_at``, ``end_at``, ``seconds``, ``book``, ``books``,
  ``sittings`` (= totals.sittings), ``after_midnight``, ``after_3``,
  ``after_4`` (night sittings that ended after that clock time); null
  unless the latest night with a visible book ran past midnight.
- ``one_more``: chapter ends read past after the usual lights-out or the
  bedtime, from the page turns (``reading_depth``, so the figures equal
  Stats > Habits for the same range): ``count``, ``nights``,
  ``reading_nights``, ``past_seconds`` (reading from the first one of a night
  on), ``record`` {date, count, until ("HH:MM"), book}: the night with the
  most among those with a visible book, ``books`` [{book, count}] (at most
  ``ONE_MORE_BOOKS``), ``usual_lights_out`` ("HH:MM", at the end of the
  range) and ``deep`` {share, seconds, total_seconds, longest {seconds, date,
  book}} (reading in unbroken stretches of 20 minutes or more). Null under
  ``ONE_MORE_MIN_COUNT`` or ``ONE_MORE_MIN_NIGHTS``.
- ``spans``: ``fastest``, ``longest`` {book, days, from, to, words, seconds,
  total_days, read_days}, ``books`` (how many were compared).
- ``pace``: ``wpm``, ``seconds``, ``dark_wpm``, ``dark_seconds``,
  ``light_wpm``, ``light_seconds``, ``hours`` [{hour, wpm, seconds}],
  ``series`` [{name, wpm, seconds}] fastest first, ``within`` [{name,
  dark_wpm, light_wpm, dark_seconds, light_seconds}].
- ``comeback``: ``days``, ``from`` (first day without reading), ``to`` (the
  day back), ``book``, ``seconds_since``.
- ``projection`` (while the year runs only): ``rate_seconds_per_day``,
  ``days_left``, ``last_day``, ``total_seconds``; null when the rate is
  under ``PROJECTION_MIN_SECONDS_PER_DAY`` or nothing was read in the last
  ``PROJECTION_RECENT_DAYS`` days.
- ``ratings``: ``count``, ``average``, ``five_star_count``, ``five_star``
  (book ids), ``top`` [{book, rating}].
- ``one_star``: ``count`` (visible books rated one star or lower in the year,
  by the same rule as ``ratings``), ``books`` [{book, rating, seconds,
  finished, marked}] most reading time first, at most ``ONE_STAR_SHOWN``;
  ``seconds`` is all the reading time the book has (not only this year's),
  ``finished`` whether the reading itself reached the end (97%), ``marked``
  whether it is marked read. Null when no visible book qualifies: a book of a
  private series is never in it.
- ``top_books`` [{book, seconds}], ``top_series`` [{name, seconds, volumes,
  finished, books}].
- ``dna``: ``archetype``, ``summary`` (the Stats reading profile; only for
  the current and the previous year, since it describes recent reading).
- ``books``: {"<id>": {title, author, series, index, words, cover, color,
  finished_on, seconds}}; ``cover`` is the public cover URL or null, ``color``
  the cover's hex colour, ``finished_on`` the reading day it was read to the
  end in the year (the ``finished.books`` rule) or null, ``seconds`` its
  reading time in the year or null when none was recorded. Never a
  description.
"""
from __future__ import annotations

import statistics
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.core.permissions import book_visibility_filter
from backend.models.book import READING_STATUSES, Book
from backend.models.kosync import ReadingHistory
from backend.models.tome_sync import ReadingSession
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.services import bedtime, reading_depth
from backend.services import reconciled_reading as rr
from backend.services.reading_day import DayCtx
from backend.services.reading_stats import finished_date
from backend.services.streaks import _with_reader_days, streak_summary_from_dates

# Rule 1: a sitting shorter than this is a touch (a peek at the next volume,
# a page flip while shelving): counted in time, never a start, end, gap or binge.
REAL_SITTING_SECONDS = 300
# Units of one book this close merge into one sitting (the stats session gap).
BOOK_SITTING_GAP_SECONDS = rr.SESSION_GAP_SECONDS

# Rule 2: finished from reading.
FINISH_FRACTION = 0.97
FINISH_WPM_MIN = 120
FINISH_WPM_MAX = 600

# Rule 4: a handover under this is "the next volume within five minutes".
QUICK_HANDOVER_SECONDS = 300

# Rule 5: binges.
BINGE_MAX_GAP_SECONDS = 2 * 86400
BINGE_MIN_VOLUME_SECONDS = 3600
BINGE_MIN_VOLUMES = 2
# A run is a binge only at this pace: on average no more days per volume (a
# slow read of a series is not a binge). With no visible run this fast the
# binges block is null; faster runs lead, slower ones stay below them.
BINGE_MAX_DAYS_PER_VOLUME = 5.0

# Rule 6: latest night, and the year's sittings.
SITTING_MERGE_SECONDS = 20 * 60
NIGHT_START_FROM_HOUR = 19   # starts 19:00 or later ...
NIGHT_START_UNTIL_HOUR = 5   # ... or before 05:00
NIGHT_END_BEFORE_HOUR = 11   # and ends before 11:00 the next morning
# The latest night is told only when it ran past midnight: its end at least
# this long after noon of its evening (00:00; the reading day still runs to 04:00).
NIGHT_PAST_MIDNIGHT = timedelta(hours=12)

# One more chapter: told from this many chapter ends on this many nights.
ONE_MORE_MIN_COUNT = 10
ONE_MORE_MIN_NIGHTS = 3
ONE_MORE_BOOKS = 3

# Rule 8: pace in words.
PACE_MIN_SITTING_SECONDS = 600
PACE_WPM_MIN = 100
PACE_WPM_MAX = 700
PACE_HOUR_MIN_SECONDS = 3 * 3600
PACE_SERIES_MIN_SECONDS = 10 * 3600
PACE_WITHIN_MIN_SECONDS = 2 * 3600
DARK_FROM_HOUR = 21          # dark: 21:00 .. 05:00
DARK_UNTIL_HOUR = 5
LIGHT_FROM_HOUR = 6          # daylight: 06:00 .. 18:00
LIGHT_UNTIL_HOUR = 18

PROJECTION_WINDOW_DAYS = 60
# Nothing to project: under this rate over the window, or no reading at all
# in the last PROJECTION_RECENT_DAYS days of it. The projection is then null.
PROJECTION_MIN_SECONDS_PER_DAY = 5 * 60
PROJECTION_RECENT_DAYS = 30
TOP_BOOKS = 10
TOP_SERIES = 10
TOP_RATED = 10
# The one-star page: a rating of one star or lower (ratings are half-star
# steps), at most this many books listed (the lead plus five).
ONE_STAR_MAX = 1.0
ONE_STAR_SHOWN = 6


# ── Units and sittings ────────────────────────────────────────────────────────

@dataclass
class _Unit:
    """One counted piece of reading: a live session or a page-stat sitting."""
    book_id: Optional[int]
    start: int
    end: int
    secs: int
    p0: Optional[float] = None
    p1: Optional[float] = None


@dataclass
class _Sitting:
    start: int
    end: int
    secs: int
    p0: Optional[float] = None
    p1: Optional[float] = None
    book_ids: list[int] = field(default_factory=list)


def _epoch(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def _frac(v: Optional[float]) -> Optional[float]:
    """Session progress as a 0..1 fraction (legacy rows stored percent)."""
    if v is None:
        return None
    v = float(v)
    if v > 1.0:
        v = v / 100.0
    return min(max(v, 0.0), 1.0)


def _units(db: Session, user_id: int, covered: list[int], horizon: datetime) -> list[_Unit]:
    """Every counted reading unit of the user before ``horizon``, by start."""
    out: list[_Unit] = []
    for bid, started, ended, dur, p0, p1 in (
        rr._rs_filtered(db, user_id, covered, None, horizon)
        .with_entities(ReadingSession.book_id, ReadingSession.started_at, ReadingSession.ended_at,
                       ReadingSession.duration_seconds, ReadingSession.progress_start,
                       ReadingSession.progress_end)
        .all()
    ):
        if started is None:
            continue
        s = _epoch(started)
        secs = int(dur or 0)
        e = _epoch(ended) if ended else s + secs
        out.append(_Unit(bid, s, max(e, s), secs, _frac(p0), _frac(p1)))

    if covered:
        # Page-stat sittings, clustered per book exactly as
        # reconciled_reading._cluster_rows (a new one when consecutive row
        # starts are more than SESSION_GAP_SECONDS apart), plus where in the
        # book each started and ended.
        rows = db.execute(text(
            "SELECT book_id, start_time, duration_seconds, page, total_pages FROM ko_page_stats "
            "WHERE user_id = :uid AND start_time < :h ORDER BY book_id, start_time"
        ), {"uid": user_id, "h": _epoch(horizon)}).all()
        cur: Optional[list] = None  # [book, start, last_start, end, secs, p0, p1]

        def flush() -> None:
            if cur is not None and cur[4] > 0:
                out.append(_Unit(cur[0], cur[1], cur[3], cur[4], cur[5], cur[6]))

        for bid, st, dur, page, total in rows:
            st, dur = int(st), int(dur or 0)
            lo = hi = None
            if total and total > 0 and page:
                lo = min(max((page - 1) / total, 0.0), 1.0)
                hi = min(max(page / total, 0.0), 1.0)
            if cur is None or cur[0] != bid or st - cur[2] > rr.SESSION_GAP_SECONDS:
                flush()
                cur = [bid, st, st, st + dur, dur, lo, hi]
            else:
                cur[2] = st
                cur[3] = max(cur[3], st + dur)
                cur[4] += dur
                if cur[5] is None:
                    cur[5] = lo
                if hi is not None:
                    cur[6] = hi if cur[6] is None else max(cur[6], hi)
        flush()
    out.sort(key=lambda u: (u.start, u.book_id or 0))
    return out


def _book_sittings(units: list[_Unit]) -> dict[int, list[_Sitting]]:
    """book_id -> its sittings by start: the book's units closer than the gap merged."""
    by_book: dict[int, list[_Unit]] = defaultdict(list)
    for u in units:
        if u.book_id is not None:
            by_book[u.book_id].append(u)
    out: dict[int, list[_Sitting]] = {}
    for bid, us in by_book.items():
        sits: list[_Sitting] = []
        for u in us:  # already by start
            last = sits[-1] if sits else None
            if last is not None and u.start - last.end <= BOOK_SITTING_GAP_SECONDS:
                last.end = max(last.end, u.end)
                last.secs += u.secs
                if last.p0 is None:
                    last.p0 = u.p0
                if u.p1 is not None:
                    last.p1 = u.p1 if last.p1 is None else max(last.p1, u.p1)
            else:
                sits.append(_Sitting(u.start, u.end, u.secs, u.p0, u.p1, [bid]))
        out[bid] = sits
    return out


def _merged_sittings(units: Iterable[_Unit]) -> list[_Sitting]:
    """Units across books, merged when the next starts under 20 minutes after
    the previous ended: one sit-down, even across a volume change."""
    merged: list[_Sitting] = []
    for u in units:  # by start
        last = merged[-1] if merged else None
        if last is not None and u.start - last.end < SITTING_MERGE_SECONDS:
            last.end = max(last.end, u.end)
            last.secs += u.secs
            if u.book_id is not None and u.book_id not in last.book_ids:
                last.book_ids.append(u.book_id)
        else:
            merged.append(_Sitting(u.start, u.end, u.secs,
                                   book_ids=[u.book_id] if u.book_id is not None else []))
    return merged


# ── Small helpers ─────────────────────────────────────────────────────────────

def _local(day: DayCtx, epoch: int) -> datetime:
    """Local wall-clock time of an epoch (no rollover), as rr.hour_dow buckets hours."""
    return datetime.fromtimestamp(day.shifted_epochs([epoch], rollover=False)[0], timezone.utc).replace(tzinfo=None)


def _local_iso(day: DayCtx, epoch: int) -> str:
    return _local(day, epoch).strftime("%Y-%m-%dT%H:%M")


def _reading_day_start_utc(day: DayCtx, d: date) -> datetime:
    """Naive-UTC instant at which reading day ``d`` begins (local 04:00)."""
    local = datetime(d.year, d.month, d.day, day.rollover_hours, 0)
    if day.tz_name:
        aware = local.replace(tzinfo=ZoneInfo(day.tz_name))
        return aware.astimezone(timezone.utc).replace(tzinfo=None)
    return local + timedelta(minutes=day.tz_offset_minutes)


def _wpm(words: float, secs: float) -> Optional[float]:
    return round(words * 60 / secs, 1) if secs > 0 else None


# ── Keep private: how a series name is compared ──────────────────────────────

# Old servers stored a private name as ``name.strip()[:512]``. A stored row of
# exactly this length may be such a cut: it matches a series whose name, cut
# the same way (in its NFC and its NFD form), has the same key.
LEGACY_PRIVATE_NAME_CUT = 512

# Dashes that are one dash for keep private: every Unicode dash punctuation
# (category Pd) plus the minus sign.
_EXTRA_DASHES = {"\u2212", "\u2043", "\ufe63", "\uff0d"}


def _fold_once(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = "".join("-" if (unicodedata.category(c) == "Pd" or c in _EXTRA_DASHES) else c
                for c in s if unicodedata.category(c) != "Cf")
    s = " ".join(s.split())
    return unicodedata.normalize("NFKC", s.casefold())


def series_key(name: Optional[str]) -> str:
    """The form a series name is compared in for keep private: NFKC (full
    width letters, compatibility forms), format characters dropped (zero
    width space and joiner, soft hyphen, byte order mark: Unicode category
    Cf), every dash one "-", whitespace runs collapsed and trimmed,
    casefolded. Applied until it no longer changes, so it is idempotent.
    Look-alike letters of other scripts (Cyrillic "о") stay different
    series. "" for no name."""
    if not name:
        return ""
    s = name
    for _ in range(4):
        t = _fold_once(s)
        if t == s:
            break
        s = t
    return s


class PrivateSeries:
    """The private set, compared by ``series_key`` on both sides. ``name in
    PrivateSeries(...)`` is the one test the payload uses (``hidden``, pace,
    top series), so a book's series as typed in the editor and the name the
    reader picked match whatever the spaces, case, dashes, invisible
    characters or Unicode form."""

    def __init__(self, names: Iterable[str] = ()):
        self.keys: set[str] = set()
        self._legacy: set[str] = set()
        self._seen: dict[str, bool] = {}
        for n in names:
            k = series_key(n)
            if not k:
                continue
            self.keys.add(k)
            if len(n) == LEGACY_PRIVATE_NAME_CUT:
                self._legacy.add(k)

    def _legacy_hit(self, name: str) -> bool:
        if not self._legacy or len(name.strip()) <= LEGACY_PRIVATE_NAME_CUT:
            return False
        for form in {name, unicodedata.normalize("NFC", name), unicodedata.normalize("NFD", name)}:
            if series_key(form.strip()[:LEGACY_PRIVATE_NAME_CUT]) in self._legacy:
                return True
        return False

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        hit = self._seen.get(name)
        if hit is None:
            k = series_key(name)
            hit = bool(k) and (k in self.keys or self._legacy_hit(name))
            self._seen[name] = hit
        return hit

    def __bool__(self) -> bool:
        return bool(self.keys)


def _series_key(series: Optional[str], book_id: int) -> str:
    return series if series else f"book:{book_id}"


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def _handover(prev: list[_Sitting], first_next: _Sitting) -> int:
    """Seconds from the end of a volume's last real sitting to the next
    volume's first real sitting. Negative when the next volume was started
    before the previous one's last real sitting."""
    return first_next.start - max(s.end for s in prev)


# ── Entry points ──────────────────────────────────────────────────────────────

def available_years(db: Session, user: User, day: DayCtx) -> dict:
    """Years with reading (reading days, as the streak counts them) or with
    books marked read; ``status_only`` are the ones with statuses alone."""
    covered = rr.covered_book_ids(db, user.id)
    reading = {d.year for d in rr.active_days(db, user.id, day, covered)}
    status_years: set[int] = set()
    for row in (
        db.query(UserBookStatus)
        .filter(UserBookStatus.user_id == user.id, UserBookStatus.status == "read")
        .all()
    ):
        fd = finished_date(row)
        if fd is not None:
            status_years.add(day.py_day(_epoch(fd)).year)
    return {
        "years": sorted(reading | status_years, reverse=True),
        "status_only": sorted(status_years - reading, reverse=True),
    }


def series_choices(db: Session, user: User, day: DayCtx, year: int, *,
                   as_of: Optional[date] = None) -> list[str]:
    """Series the reader can keep private for ``year``: the series of every
    book the year's payload can name (``_nameable``, from the same facts
    ``_assemble`` works from, so the panel can never miss a series a page
    or a share link shows), the most read in that year first (ties by
    name). Spellings that are one series under ``series_key`` are one
    choice, named by the spelling with the most reading."""
    return _choices(_facts(db, user, day, year, as_of or day.today()))


def _nameable(F: SimpleNamespace) -> set[int]:
    """Every book any block of the payload may name: read in the year, read
    to the end or marked read in it, in an era, a handover, a binge, a night,
    the fastest and longest, the way back, or rated in the year (also when
    read in an earlier year). ``_assemble`` names no book outside this set,
    and the Keep private choices are the series of exactly these books."""
    ids: set = set(F.year_book_secs)
    ids |= {bid for bid, _d in F.book_day}
    ids |= {r["book_id"] for r in F.finished_rows}
    for _wk, per in F.weeks:
        for books in per.values():
            ids |= set(books)
    for g in F.gaps:
        ids |= {g["from_book"], g["to_book"]}
    for b in F.binges:
        ids |= set(b["books"])
    for _rank, m in F.night or []:
        ids |= set(m.book_ids)
    if F.one_more:
        ids |= {bid for n in F.one_more.nights for bid in n["books"]}
        ids |= {bid for _s, _d, bid in F.one_more.longest}
    ids |= {sp["book"] for sp in F.spans}
    if F.comeback:
        ids |= set(F.comeback["books"])
    ids |= {bid for bid, _r, _at in F.rated}
    return {b for b in ids if b is not None and b in F.meta}


def _choices(F: SimpleNamespace) -> list[str]:
    secs: dict[str, int] = defaultdict(int)
    spellings: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    def add(series: Optional[str], s: int) -> None:
        k = series_key(series)
        if k:
            secs[k] += s
            spellings[k][series] += s

    for bid in _nameable(F):
        add(F.meta[bid].series, F.year_book_secs.get(bid, 0))
    for p in F.pace or []:  # pace names series, not books: every one is offered
        add(p[3], 0)
    name = {k: min(sp, key=lambda n: (-sp[n], n)) for k, sp in spellings.items()}
    return [name[k] for k in sorted(secs, key=lambda k: (-secs[k], name[k].casefold()))]


def yearbook(db: Session, user: User, day: DayCtx, year: int, *,
             private: Iterable[str] = (), as_of: Optional[date] = None) -> dict:
    """The whole year as one self-contained dict (see the module docstring)."""
    facts = _facts(db, user, day, year, as_of or day.today())
    return _assemble(facts, private if isinstance(private, PrivateSeries) else PrivateSeries(private))


# ── Phase 1: what happened (no privacy decisions here) ────────────────────────

def _facts(db: Session, user: User, day: DayCtx, year: int, today: date) -> SimpleNamespace:
    uid = user.id
    F = SimpleNamespace(year=year, today=today, day=day)
    y_first, y_last = date(year, 1, 1), date(year, 12, 31)
    F.is_current = y_first <= today <= y_last
    horizon = _reading_day_start_utc(day, today + timedelta(days=1))
    cutoff = _reading_day_start_utc(day, y_first)
    range_end = min(_reading_day_start_utc(day, y_last + timedelta(days=1)), horizon)

    covered = rr.covered_book_ids(db, uid)
    if covered:
        # With the request memo on (the endpoint's _memoized_db), read the
        # user's page rows once, all of them: the per-book and streak
        # helpers below ask for all time, the totals for the year.
        rr._page_rows(db, uid, None)

    # ── Time, days, hours ────────────────────────────────────────────────────
    if cutoff < range_end:
        F.seconds, _n, F.pages = rr.totals(db, uid, day, covered, cutoff, range_end, sessions=False)
        dmap = rr.daily_map(db, uid, day, covered, cutoff, range_end, sessions=False)
        hd = rr.hour_dow(db, uid, day, covered, cutoff, range_end)
    else:
        F.seconds, F.pages, dmap, hd = 0, 0, {}, {}
    secs_by_day = {d: int(v[0]) for d, v in dmap.items()
                   if y_first.isoformat() <= d <= y_last.isoformat() and v[0] > 0}
    F.secs_by_day = secs_by_day

    if today < y_first:
        range_last: Optional[date] = None
    elif today > y_last:
        range_last = y_last
    else:
        # Today without reading yet is not a missed day: the range stops yesterday.
        range_last = today if secs_by_day.get(today.isoformat(), 0) > 0 else today - timedelta(days=1)
        if range_last < y_first:
            range_last = None
    F.range_last = range_last
    F.days_list = _days(y_first, range_last) if range_last else []
    F.year_days = (y_last - y_first).days + 1

    F.hours = [0] * 24
    F.weekdays = [0] * 7  # Monday first
    for (dow, hour), (secs, _n) in hd.items():
        F.hours[int(hour)] += int(secs)
        F.weekdays[(int(dow) + 6) % 7] += int(secs)  # SQLite %w: Sunday = 0
    F.months = [0] * 12
    for d_iso, s in secs_by_day.items():
        F.months[int(d_iso[5:7]) - 1] += s

    # ── Books the user can see ───────────────────────────────────────────────
    vis = book_visibility_filter(db, user)
    q = db.query(Book.id, Book.title, Book.author, Book.series, Book.series_index,
                 Book.word_count, Book.cover_path, Book.cover_color, Book.updated_at) \
        .filter(Book.status.in_(READING_STATUSES))
    if vis is not True:
        q = q.filter(vis)
    meta = {r.id: r for r in q.all()}
    F.meta = meta

    units = _units(db, uid, covered, horizon)
    sittings = _book_sittings(units)
    real = {bid: [s for s in ss if s.secs >= REAL_SITTING_SECONDS] for bid, ss in sittings.items()}
    book_total = {bid: sum(s.secs for s in ss) for bid, ss in sittings.items()}
    F.book_total = book_total

    def in_year(epoch: int) -> bool:
        d = day.py_day(epoch)
        return range_last is not None and y_first <= d <= range_last

    merged = _merged_sittings(u for u in units if in_year(u.start))
    F.sittings = len(merged)
    F.real_sittings = sum(1 for m in merged if m.secs >= REAL_SITTING_SECONDS)

    # ── Per book, per day (visible books, the year) ──────────────────────────
    book_day = {
        (bid, d): s for (bid, d), s in rr.book_day_seconds(db, uid, day, covered).items()
        if bid in meta and d and range_last is not None
        and y_first.isoformat() <= d <= range_last.isoformat() and s > 0
    }
    F.book_day = book_day
    year_book_secs: dict[int, int] = defaultdict(int)
    for (bid, _d), s in book_day.items():
        year_book_secs[bid] += s
    F.year_book_secs = dict(year_book_secs)

    # ── Rule 2: finished ─────────────────────────────────────────────────────
    _finished(F, db, uid, day, units, real, book_total, in_year, horizon)

    # ── Eras, gaps, binges, night, spans, pace, the way back ─────────────────
    F.weeks = _weeks(book_day, meta)
    F.gaps = _gaps(real, meta, in_year, day)
    F.binges = _binges(real, book_total, meta, in_year, day)
    F.night = _night(merged, day)
    F.one_more = _one_more(db, user, day, y_first, range_last)
    F.spans = _spans(F.finished_rows if F.basis == "reading" else [], real, meta, day)
    F.pace = _pace(sittings, meta, in_year, day)
    F.comeback = _comeback(units, secs_by_day, meta, y_first, range_last, day)

    # ── Books started: a first real sitting in the year (visible books) ──────
    F.books_started = sum(1 for bid, rs in real.items() if bid in meta and rs and in_year(rs[0].start))

    # ── Streaks, and the day the reader's recorded reading begins ────────────
    F.streak = None
    F.counted_from = None
    if range_last is not None and secs_by_day:
        all_days = {d for d in _with_reader_days(db, uid, rr.active_days(db, uid, day, covered))
                    if d <= range_last}
        # A reader whose first recorded reading falls inside the year has the
        # days counted from that day, not from 1 January.
        first_ever = min(all_days) if all_days else None
        if first_ever is not None and y_first < first_ever <= range_last:
            F.counted_from = first_ever
        running = streak_summary_from_dates(all_days, range_last)
        ys = streak_summary_from_dates({date.fromisoformat(d) for d in secs_by_day}, range_last)
        F.streak = {
            "running_days": running.current_days,
            "running_start": running.current_start.isoformat() if running.current_start else None,
            "longest_days": ys.longest_days,
            "longest_start": ys.longest_start.isoformat() if ys.longest_start else None,
            "longest_end": ys.longest_end.isoformat() if ys.longest_end else None,
        }

    # ── Projection (while the year runs) ─────────────────────────────────────
    F.projection = None
    if F.is_current and range_last is not None and range_last < y_last and F.seconds > 0:
        win_first = range_last - timedelta(days=PROJECTION_WINDOW_DAYS - 1)
        win = rr.daily_map(db, uid, day, covered, _reading_day_start_utc(day, win_first),
                           _reading_day_start_utc(day, range_last + timedelta(days=1)), sessions=False)
        win_secs = sum(int(v[0]) for d, v in win.items()
                       if win_first.isoformat() <= d <= range_last.isoformat())
        recent_first = range_last - timedelta(days=PROJECTION_RECENT_DAYS - 1)
        recent_secs = sum(int(v[0]) for d, v in win.items()
                          if recent_first.isoformat() <= d <= range_last.isoformat())
        rate = win_secs / PROJECTION_WINDOW_DAYS
        days_left = (y_last - range_last).days
        if rate >= PROJECTION_MIN_SECONDS_PER_DAY and recent_secs > 0:
            F.projection = {
                "rate_seconds_per_day": round(rate, 1),
                "days_left": days_left,
                "last_day": range_last.isoformat(),
                "total_seconds": round(F.seconds + rate * days_left),
            }

    # ── Ratings given in the year ────────────────────────────────────────────
    rated = []
    for bid, st in F.statuses.items():
        if bid not in meta or st.rating is None or st.rated_at is None:
            continue
        d = day.py_day(_epoch(st.rated_at))
        if d.year == year and d <= today:
            rated.append((bid, float(st.rating), st.rated_at))
    F.rated = sorted(rated, key=lambda r: (r[2], r[0]))

    # ── The reading profile: about recent reading, so only near the year ─────
    F.dna = None
    if F.basis == "reading" and year in (today.year, today.year - 1):
        from backend.services.reading_dna import compute_reading_dna
        got = compute_reading_dna(db, user, day.tz_offset_minutes, day.tz_name)
        if got.get("ready") and got.get("archetype"):
            F.dna = {"archetype": got["archetype"], "summary": got.get("summary")}
    return F


def _finished(F, db: Session, uid: int, day: DayCtx, units: list[_Unit],
              real: dict[int, list[_Sitting]], book_total: dict[int, int], in_year, horizon) -> None:
    """Rule 2. Read to the end from the reading itself: progress >= 97%, the
    last real sitting in the year, and with a word count a plausible speed
    over all its reading. A user with no reading in the year falls back to
    statuses."""
    meta = F.meta
    # Furthest position from reading itself: page-stats, session ends and
    # KOSync position pushes. Not UserBookStatus.progress_pct: marking a book
    # read sets that to 100% without any reading.
    max_progress: dict[int, float] = {}
    for bid, p in (
        db.query(ReadingHistory.book_id, ReadingHistory.percentage)
        .filter(ReadingHistory.user_id == uid, ReadingHistory.book_id.isnot(None),
                ReadingHistory.synced_at < horizon)
        .all()
    ):
        if p is not None:
            max_progress[bid] = max(max_progress.get(bid, 0.0), min(max(float(p), 0.0), 1.0))
    for u in units:
        if u.book_id is not None and u.p1 is not None:
            max_progress[u.book_id] = max(max_progress.get(u.book_id, 0.0), u.p1)

    F.max_progress = max_progress
    F.statuses = {r.book_id: r for r in
                  db.query(UserBookStatus).filter(UserBookStatus.user_id == uid).all()}

    rows: list[dict] = []
    for bid, rs in real.items():
        m = meta.get(bid)
        if m is None or not rs or not in_year(rs[-1].start):
            continue
        if max_progress.get(bid, 0.0) < FINISH_FRACTION:
            continue
        secs = book_total.get(bid, 0)
        if m.word_count:
            wpm = m.word_count * 60 / secs if secs > 0 else None
            if wpm is None or not (FINISH_WPM_MIN <= wpm <= FINISH_WPM_MAX):
                continue
        st = F.statuses.get(bid)
        rows.append({
            "book_id": bid,
            "from": day.py_day(rs[0].start).isoformat(),
            "to": day.py_day(rs[-1].start).isoformat(),
            "marked": bool(st and st.status == "read"),
            "seconds": secs,
            "words": m.word_count,
        })
    finished_ids = {r["book_id"] for r in rows}

    marked_in_year: list[tuple[int, date]] = []
    for bid, st in F.statuses.items():
        if st.status != "read" or bid not in meta:
            continue
        fd = finished_date(st)
        if fd is None:
            continue
        d = day.py_day(_epoch(fd))
        if d.year == F.year and d <= F.today:
            marked_in_year.append((bid, d))
    not_counted = [bid for bid, _d in marked_in_year if bid not in finished_ids]
    F.marked_no_reading = sum(1 for bid in not_counted if F.year_book_secs.get(bid, 0) <= 0)
    F.marked_not_counted = len(not_counted) - F.marked_no_reading

    if F.seconds > 0:
        F.basis = "reading"
    elif marked_in_year:
        # No reading at all this year: the statuses are all there is.
        F.basis = "status"
        rows = [{"book_id": bid, "from": None, "to": d.isoformat(), "marked": True,
                 "seconds": book_total.get(bid, 0), "words": meta[bid].word_count}
                for bid, d in marked_in_year]
        F.marked_no_reading = F.marked_not_counted = 0
    else:
        F.basis = "none"
    rows.sort(key=lambda r: (r["from"] or r["to"], r["to"], r["book_id"]))
    F.finished_rows = rows


# ── Rule 3: eras (the week tables; eras themselves need the private list) ─────

def _weeks(book_day: dict[tuple[int, str], int], meta: dict) -> list[tuple[date, dict[str, dict[int, int]]]]:
    """[(Monday, {series key: {book: seconds}})] for every ISO week with reading, by week."""
    weeks: dict[date, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for (bid, d_iso), s in book_day.items():
        d = date.fromisoformat(d_iso)
        weeks[d - timedelta(days=d.weekday())][_series_key(meta[bid].series, bid)][bid] += s
    return sorted(weeks.items())


def _week_winner(per: dict[str, dict[int, int]]) -> tuple[str, int, int]:
    """(series key, its seconds, the week's seconds) of the week's dominant series."""
    totals = {k: sum(v.values()) for k, v in per.items()}
    key, secs = max(totals.items(), key=lambda kv: (kv[1], kv[0]))
    return key, secs, sum(totals.values())


# ── Rule 4: gaps between volumes ──────────────────────────────────────────────

def _volumes(real: dict[int, list[_Sitting]], meta: dict) -> dict[str, list[tuple[float, int]]]:
    """series -> [(index, book_id)] by index: visible volumes with a real
    sitting, one book per index (the one read most)."""
    per: dict[str, dict[float, int]] = defaultdict(dict)
    for bid, rs in real.items():
        m = meta.get(bid)
        if m is None or not rs or not m.series or m.series_index is None:
            continue
        idx = float(m.series_index)
        have = per[m.series].get(idx)
        if have is None or sum(s.secs for s in rs) > sum(s.secs for s in real[have]):
            per[m.series][idx] = bid
    return {name: sorted(v.items()) for name, v in per.items()}


def _gaps(real: dict[int, list[_Sitting]], meta: dict, in_year, day: DayCtx) -> list[dict]:
    """Every handover N -> N+1 whose N+1 first real sitting is in the year, by date."""
    items = []
    for name, vols in _volumes(real, meta).items():
        by_idx = dict(vols)
        for idx, bid in vols:
            nxt = by_idx.get(idx + 1)
            if nxt is None:
                continue
            first = real[nxt][0]
            if not in_year(first.start):
                continue
            gap = _handover(real[bid], first)
            if gap < 0:
                # The next volume was started before this one's last real
                # sitting: there is no handover between them to measure.
                continue
            items.append({
                "series": name, "from_index": idx, "to_index": idx + 1,
                "from_book": bid, "to_book": nxt,
                "at": _local_iso(day, first.start), "_start": first.start,
                "seconds": gap, "then_seconds": first.secs,
            })
    items.sort(key=lambda g: g["_start"])
    return items


# ── Rule 5: binges ────────────────────────────────────────────────────────────

def _binges(real: dict[int, list[_Sitting]], book_total: dict[int, int], meta: dict,
            in_year, day: DayCtx) -> list[dict]:
    """Runs of consecutive volumes (index + 1 each) where each next volume's
    first real sitting comes within two days of the previous volume's last
    real sitting (or before it). A volume takes part when it has at least an
    hour of reading and a real sitting in the year, so a run across New Year
    shows in each year with the volumes read in it; a volume started in late
    December and finished in January starts the January run."""
    out = []
    for name, vols in _volumes(real, meta).items():
        ok = [(idx, bid) for idx, bid in vols
              if book_total.get(bid, 0) >= BINGE_MIN_VOLUME_SECONDS and any(in_year(s.start) for s in real[bid])]
        runs: list[list[tuple[float, int]]] = []
        for idx, bid in ok:
            if (runs and idx == runs[-1][-1][0] + 1
                    and _handover(real[runs[-1][-1][1]], real[bid][0]) <= BINGE_MAX_GAP_SECONDS):
                runs[-1].append((idx, bid))
            else:
                runs.append([(idx, bid)])
        for run in runs:
            ids = [b for _i, b in run]
            if len(ids) < BINGE_MIN_VOLUMES:
                continue
            start = real[ids[0]][0].start
            last = max((s for b in ids for s in real[b]), key=lambda s: s.start)
            elapsed = max(s.end for b in ids for s in real[b]) - start
            days = max(1, round(elapsed / 86400))
            out.append({
                "series": name,
                "volumes": len(ids),
                "from": day.py_day(start).isoformat(),
                "to": day.py_day(last.start).isoformat(),
                "days": days,
                "days_per_volume": round(days / len(ids), 2),
                "seconds": sum(book_total.get(b, 0) for b in ids),
                "books": ids,
            })
    out.sort(key=lambda b: (-b["volumes"], -b["seconds"], b["series"]))
    return out


# ── Rule 6: latest night ──────────────────────────────────────────────────────

def _night(merged: list[_Sitting], day: DayCtx) -> list[tuple]:
    """Night sittings (real, starting 19:00..05:00, ending before 11:00 the
    next morning) as (rank, sitting), latest first. The rank is how late it
    ended, counted from noon of the evening it belongs to, so 01:00 is later
    than 23:00."""
    out = []
    for m in merged:
        if m.secs < REAL_SITTING_SECONDS:
            continue
        s_loc, e_loc = _local(day, m.start), _local(day, m.end)
        h = s_loc.hour
        if not (h >= NIGHT_START_FROM_HOUR or h < NIGHT_START_UNTIL_HOUR):
            continue
        evening = s_loc.date() if h >= NIGHT_START_FROM_HOUR else s_loc.date() - timedelta(days=1)
        noon = datetime.combine(evening, datetime.min.time()) + timedelta(hours=12)
        if e_loc >= noon + timedelta(hours=12 + NIGHT_END_BEFORE_HOUR):  # next day 11:00
            continue
        out.append((e_loc - noon, m))
    out.sort(key=lambda r: (r[0], r[1].start), reverse=True)
    return out


# ── One more chapter, and deep reading ────────────────────────────────────────

def _one_more(db: Session, user: User, day: DayCtx, first: date, last: Optional[date]) -> Optional[SimpleNamespace]:
    """The year's "one more chapter" nights and its deep reading, worked out by
    ``reading_depth`` over the reading days ``first``..``last``. None when they
    are too few to tell. ``nights`` is by date, each night's ``books`` in the
    order they came up; ``longest`` is each book's longest stretch."""
    if last is None:
        return None
    data = reading_depth.ReadingDepth(db, user, day)
    sittings = [s for s in data.sittings if first <= s.day <= last]
    nights = data.nights(sittings)
    count = sum(n.count for n in nights.values())
    if count < ONE_MORE_MIN_COUNT or len(nights) < ONE_MORE_MIN_NIGHTS:
        return None
    past = total = deep = 0.0
    longest: dict[int, tuple[float, date]] = {}
    for s in sittings:
        night = nights.get(s.day)
        if night is not None:
            past += sum(secs for secs, row in zip(s.read, s.rows) if row[0] >= night.first)
        for st in s.stretches:
            total += st.seconds
            if st.deep:
                deep += st.seconds
            if s.book_id not in longest or st.seconds > longest[s.book_id][0]:
                longest[s.book_id] = (st.seconds, s.day)
    usual = data.lights_out.usual(last)
    return SimpleNamespace(
        count=count,
        past_seconds=round(past),
        reading_nights=len({s.day for s in sittings}),
        nights=[{"date": d.isoformat(), "count": n.count, "books": dict(n.books),
                 "until": reading_depth.hhmm(day, data.day_end[d])} for d, n in nights.items()],
        usual_lights_out=bedtime.format_hhmm(int(usual)) if usual is not None else None,
        deep_seconds=round(deep),
        total_seconds=round(total),
        share=round(deep / total, 4) if total else None,
        longest=[(round(secs), d.isoformat(), bid) for bid, (secs, d) in longest.items()],
    )


# ── Rule 7: fastest and longest book ──────────────────────────────────────────

def _spans(rows: list[dict], real: dict[int, list[_Sitting]], meta: dict, day: DayCtx) -> list[dict]:
    """From the first to the last real sitting, for finished books with a word count."""
    out = []
    for f in rows:
        bid = f["book_id"]
        rs = real.get(bid) or []
        if not meta[bid].word_count or not rs:
            continue
        d0, d1 = day.py_day(rs[0].start), day.py_day(rs[-1].start)
        out.append({
            "book": bid,
            "days": round((rs[-1].end - rs[0].start) / 86400, 2),
            "from": d0.isoformat(),
            "to": d1.isoformat(),
            "words": meta[bid].word_count,
            "seconds": sum(s.secs for s in rs),
            "total_days": (d1 - d0).days + 1,
            "read_days": sorted({(day.py_day(s.start) - d0).days for s in rs}),
        })
    return out


# ── Rule 8: pace in words ─────────────────────────────────────────────────────

def _is_dark(h: int) -> bool:
    return h >= DARK_FROM_HOUR or h < DARK_UNTIL_HOUR


def _is_light(h: int) -> bool:
    return LIGHT_FROM_HOUR <= h < LIGHT_UNTIL_HOUR


def _pace(sittings: dict[int, list[_Sitting]], meta: dict, in_year, day: DayCtx) -> list[tuple]:
    """Paced sittings of the year: (start hour, words, seconds, series or None).
    A book's sitting of 10 minutes or more with a word count and a forward
    progress span; words = span x word count; speeds outside 100..700 wpm are
    dropped (a jump through the book, a stale position)."""
    out = []
    for bid, ss in sittings.items():
        m = meta.get(bid)
        if m is None or not m.word_count:
            continue
        for s in ss:
            if s.secs < PACE_MIN_SITTING_SECONDS or not in_year(s.start):
                continue
            if s.p0 is None or s.p1 is None or s.p1 <= s.p0:
                continue
            words = (s.p1 - s.p0) * m.word_count
            if not (PACE_WPM_MIN <= words * 60 / s.secs <= PACE_WPM_MAX):
                continue
            out.append((_local(day, s.start).hour, words, s.secs, m.series or None))
    return out


# ── Rule 9: the longest break and the way back ────────────────────────────────

def _comeback(units: list[_Unit], secs_by_day: dict[str, int], meta: dict, first: date,
              last: Optional[date], day: DayCtx) -> Optional[dict]:
    """The longest run of days without reading that ended inside the range:
    reading before it (in the year or earlier: a break that began in
    December counts whole) and reading after it. Ties go to the later one.
    ``books`` are who could have ended it, in the order they were picked up
    that day (real sittings first)."""
    if last is None:
        return None
    read_days = sorted(date.fromisoformat(d) for d in secs_by_day)
    if not read_days:
        return None
    before = [day.py_day(u.start) for u in units if u.secs > 0 and day.py_day(u.start) < first]
    best: Optional[tuple[int, date, date]] = None  # (days, first empty day, day back)
    if before and read_days[0] > first:
        prev = max(before)
        best = ((read_days[0] - prev).days - 1, prev + timedelta(days=1), read_days[0])
    for a, b in zip(read_days, read_days[1:]):
        n = (b - a).days - 1
        if n > 0 and (best is None or n >= best[0]):
            best = (n, a + timedelta(days=1), b)
    if best is None or best[0] <= 0:
        return None
    n, gap_from, back = best
    that_day = [u for u in units if u.book_id in meta and u.secs > 0 and day.py_day(u.start) == back]
    that_day.sort(key=lambda u: (u.secs < REAL_SITTING_SECONDS, u.start))
    books: list[int] = []
    for u in that_day:
        if u.book_id not in books:
            books.append(u.book_id)
    return {
        "days": n,
        "from": gap_from.isoformat(),
        "to": back.isoformat(),
        "books": books,
        "seconds_since": sum(s for d, s in secs_by_day.items() if back.isoformat() <= d <= last.isoformat()),
    }


# ── Phase 2: the payload, with the private series taken out ───────────────────

def _assemble(F: SimpleNamespace, private: PrivateSeries) -> dict:
    """Every block of the payload. The one place that decides what a block
    may name: a book of a private series never enters ``books`` or any
    block, while its reading still counts in every total and count."""
    meta = F.meta
    used: set[int] = set()
    # Only books whose series the Keep private panel offers may be named.
    nameable = _nameable(F)

    def hidden(bid: Optional[int]) -> bool:
        return bid is None or bid not in nameable or meta[bid].series in private

    def ref(bid: int) -> int:
        used.add(bid)
        return bid

    has_reading = F.basis == "reading"
    days_total = len(F.days_list)
    year_over = not F.is_current

    # ── Totals and days ──────────────────────────────────────────────────────
    days_read = sum(1 for d in F.days_list if F.secs_by_day.get(d.isoformat(), 0) > 0)
    share_days = F.year_days if year_over else days_total
    totals = {
        "seconds": F.seconds,
        "pages": F.pages,
        "sittings": F.sittings,
        "real_sittings": F.real_sittings,
        "days_read": days_read,
        "days_total": days_total,
        "full_days": F.seconds // 86400,
        "rest_hours": round(F.seconds % 86400 / 3600),
        "share_of_year": round(F.seconds / (share_days * 86400), 4) if share_days else 0.0,
        "share_basis": "year" if year_over else "so_far",
        "words": sum(int(meta[r["book_id"]].word_count or 0) for r in F.finished_rows),
        "books_started": F.books_started if has_reading else 0,
        "counted_from": F.counted_from.isoformat() if F.counted_from else None,
        "days_counted": (len(F.days_list) - (F.counted_from - date(F.year, 1, 1)).days
                         if F.counted_from else days_total),
    }
    daily = ([[d.isoformat(), F.secs_by_day.get(d.isoformat(), 0)] for d in F.days_list]
             if has_reading else [])

    # ── Biggest day: the true one; only visible books are named ──────────────
    best_day = None
    if F.secs_by_day:
        bd, bs = max(F.secs_by_day.items(), key=lambda kv: (kv[1], kv[0]))
        that = sorted(((bid, s) for (bid, d), s in F.book_day.items() if d == bd and not hidden(bid)),
                      key=lambda kv: (-kv[1], kv[0]))
        best_day = {"date": bd, "seconds": bs, "books": [{"book": ref(b), "seconds": s} for b, s in that]}

    # ── Finished: private books are merged "other" bars in the list ──────────
    finished = None
    if F.finished_rows or F.marked_no_reading or F.marked_not_counted:
        by_month = [0] * 12
        for r in F.finished_rows:
            by_month[int(r["to"][5:7]) - 1] += 1
        shown: list[dict] = []
        other: list[list[str]] = []
        for r in F.finished_rows:  # by first sitting
            if hidden(r["book_id"]):
                frm = r["from"] or r["to"]
                if other and frm <= (date.fromisoformat(other[-1][1]) + timedelta(days=1)).isoformat():
                    other[-1][1] = max(other[-1][1], r["to"])
                else:
                    other.append([frm, r["to"]])
                continue
            shown.append({"book": ref(r["book_id"]), "from": r["from"], "to": r["to"],
                          "marked": r["marked"], "seconds": r["seconds"], "words": r["words"]})
        shown += [{"book": None, "other": True, "from": a, "to": b} for a, b in other]
        shown.sort(key=lambda r: (r["from"] or r["to"], r["to"]))
        finished = {
            "count": len(F.finished_rows),
            "never_marked": sum(1 for r in F.finished_rows if not r["marked"]),
            "marked_no_reading": F.marked_no_reading,
            "marked_not_counted": F.marked_not_counted,
            "by_month": by_month,
            "books": shown,
        }

    # ── Eras: a private winner makes the week unnamed "other" reading ────────
    eras = None
    if has_reading and F.weeks:
        shares: list[float] = []
        raw: list[dict] = []
        y_first = date(F.year, 1, 1)
        last = F.range_last or date(F.year, 12, 31)
        for wk, per in F.weeks:
            key, secs, total = _week_winner(per)
            shares.append(secs / total if total else 0.0)
            k = None if any(hidden(b) for b in per[key]) else key
            if raw and raw[-1]["key"] == k:
                e = raw[-1]
                e["weeks"] += 1
                e["seconds"] += secs
                e["last"] = wk
            else:
                e = {"key": k, "weeks": 1, "seconds": secs, "first": wk, "last": wk, "read": defaultdict(int)}
                raw.append(e)
            for b, s in per[key].items():
                e["read"][b] += s
        lst = []
        for e in raw:
            item = {"from": max(y_first, e["first"]).isoformat(),
                    "to": min(last, e["last"] + timedelta(days=6)).isoformat(),
                    "weeks": e["weeks"], "seconds": e["seconds"]}
            if e["key"] is None:
                item.update({"name": None, "series": None, "book": None, "other": True})
            else:
                read = e["read"]
                # The era's face: the lowest volume read in it.
                rep = min(read, key=lambda b: (meta[b].series_index is None, meta[b].series_index or 0,
                                               -read[b], b))
                is_series = not e["key"].startswith("book:")
                item.update({"name": e["key"] if is_series else meta[rep].title,
                             "series": e["key"] if is_series else None,
                             "book": ref(rep), "other": False})
            lst.append(item)
        eras = {"mean_share": round(sum(shares) / len(shares), 3), "weeks": len(shares), "list": lst}

    # ── Gaps: counted all; private handovers stay as unnamed tiles ───────────
    gaps = None
    if has_reading and F.gaps:
        secs = [g["seconds"] for g in F.gaps]

        def private_gap(g: dict) -> bool:
            return hidden(g["from_book"]) or hidden(g["to_book"])

        def gap_item(g: dict) -> dict:
            if private_gap(g):
                return {"series": None, "from_index": None, "to_index": None, "from_book": None,
                        "to_book": None, "at": g["at"], "seconds": g["seconds"],
                        "then_seconds": g["then_seconds"]}
            return {"series": g["series"], "from_index": g["from_index"], "to_index": g["to_index"],
                    "from_book": ref(g["from_book"]), "to_book": ref(g["to_book"]), "at": g["at"],
                    "seconds": g["seconds"], "then_seconds": g["then_seconds"]}

        visible = [g for g in F.gaps if not private_gap(g)]
        longest = max(visible, key=lambda g: (g["seconds"], g["_start"])) if visible else None
        quickest = (min(visible, key=lambda g: (g["seconds"], -g["then_seconds"], g["_start"]))
                    if visible else None)
        gaps = {
            "count": len(secs),
            "under_5_min": sum(1 for s in secs if s < QUICK_HANDOVER_SECONDS),
            "median_seconds": float(statistics.median(secs)),
            "longest_seconds": max(secs),
            "longest": gap_item(longest) if longest else None,
            "quickest": gap_item(quickest) if quickest else None,
            "list": [gap_item(g) for g in F.gaps],
        }

    # ── Binges: a private series' run is left out, the next one leads ────────
    binges = None
    if has_reading:
        visible = [b for b in F.binges if not any(hidden(x) for x in b["books"])]
        # Only a run at binge pace can lead; without one there is no binge.
        fast = [b for b in visible if b["days_per_volume"] <= BINGE_MAX_DAYS_PER_VOLUME]
        if fast:
            bl = fast + [b for b in visible if b["days_per_volume"] > BINGE_MAX_DAYS_PER_VOLUME]
            binges = [dict(b, books=[ref(x) for x in b["books"]]) for b in bl]

    # ── Latest night: the latest one with a visible book ─────────────────────
    # Told only when that night ran past midnight; else the block is null.
    night = None
    best_night = (next(((r, m) for r, m in F.night if any(not hidden(b) for b in m.book_ids)), None)
                  if has_reading and F.night else None)
    if best_night is not None and best_night[0] >= NIGHT_PAST_MIDNIGHT:
        ranks = [r for r, _m in F.night]
        best = best_night[1]
        ids = [ref(b) for b in best.book_ids if not hidden(b)]
        night = {
            "start_at": _local_iso(F.day, best.start), "end_at": _local_iso(F.day, best.end),
            "seconds": best.secs, "book": ids[0], "books": ids,
            "sittings": F.sittings,
            "after_midnight": sum(1 for r in ranks if r >= NIGHT_PAST_MIDNIGHT),
            "after_3": sum(1 for r in ranks if r >= timedelta(hours=15)),
            "after_4": sum(1 for r in ranks if r >= timedelta(hours=16)),
        }

    # ── One more chapter: counted all, the record and the books are visible ───
    one_more = None
    if has_reading and F.one_more:
        o = F.one_more
        record = None
        top = max((n for n in o.nights if any(not hidden(b) for b in n["books"])),
                  key=lambda n: n["count"], default=None)
        if top is not None:
            face = max((b for b in top["books"] if not hidden(b)), key=lambda b: top["books"][b])
            record = {"date": top["date"], "count": top["count"], "until": top["until"], "book": ref(face)}
        per_book: dict[int, int] = defaultdict(int)
        for n in o.nights:
            for b, c in n["books"].items():
                if not hidden(b):
                    per_book[b] += c
        most = sorted(per_book.items(), key=lambda kv: (-kv[1], kv[0]))[:ONE_MORE_BOOKS]
        stretch = max((x for x in o.longest if not hidden(x[2])), key=lambda x: (x[0], x[1]), default=None)
        one_more = {
            "count": o.count,
            "nights": len(o.nights),
            "reading_nights": o.reading_nights,
            "past_seconds": o.past_seconds,
            "record": record,
            "books": [{"book": ref(b), "count": c} for b, c in most],
            "usual_lights_out": o.usual_lights_out,
            "deep": {
                "share": o.share, "seconds": o.deep_seconds, "total_seconds": o.total_seconds,
                "longest": ({"seconds": stretch[0], "date": stretch[1], "book": ref(stretch[2])}
                            if stretch else None),
            },
        }

    # ── Fastest and longest: among visible books ─────────────────────────────
    spans = None
    cand = [s for s in F.spans if not hidden(s["book"])]
    if cand:
        fastest = min(cand, key=lambda s: (s["days"], s["book"]))
        longest_book = max(cand, key=lambda s: (s["days"], -s["book"]))
        ref(fastest["book"])
        ref(longest_book["book"])
        spans = {"fastest": dict(fastest), "longest": dict(longest_book), "books": len(F.spans)}

    # ── Pace: everything counts, only visible series are named ───────────────
    pace = None
    if has_reading and F.pace:
        def agg(items) -> tuple[float, int]:
            return sum(i[1] for i in items), sum(i[2] for i in items)

        P = F.pace
        hours = []
        for h in range(24):
            w, t = agg([p for p in P if p[0] == h])
            if t >= PACE_HOUR_MIN_SECONDS:
                hours.append({"hour": h, "wpm": _wpm(w, t), "seconds": t})
        dw, dt = agg([p for p in P if _is_dark(p[0])])
        lw, lt = agg([p for p in P if _is_light(p[0])])
        aw, at = agg(P)
        series, within = [], []
        for name in sorted({p[3] for p in P if p[3] and p[3] not in private}):
            items = [p for p in P if p[3] == name]
            w, t = agg(items)
            if t >= PACE_SERIES_MIN_SECONDS:
                series.append({"name": name, "wpm": _wpm(w, t), "seconds": t})
            sdw, sdt = agg([p for p in items if _is_dark(p[0])])
            slw, slt = agg([p for p in items if _is_light(p[0])])
            if sdt >= PACE_WITHIN_MIN_SECONDS and slt >= PACE_WITHIN_MIN_SECONDS:
                within.append({"name": name, "dark_wpm": _wpm(sdw, sdt), "light_wpm": _wpm(slw, slt),
                               "dark_seconds": sdt, "light_seconds": slt})
        series.sort(key=lambda s: (-(s["wpm"] or 0), s["name"]))
        within.sort(key=lambda s: (-(s["dark_seconds"] + s["light_seconds"]), s["name"]))
        pace = {"wpm": _wpm(aw, at), "seconds": at, "dark_wpm": _wpm(dw, dt), "dark_seconds": dt,
                "light_wpm": _wpm(lw, lt), "light_seconds": lt, "hours": hours,
                "series": series, "within": within}

    # ── The way back: the first visible book picked up that day ──────────────
    comeback = None
    if has_reading and F.comeback:
        c = F.comeback
        back = next((b for b in c["books"] if not hidden(b)), None)
        comeback = {"days": c["days"], "from": c["from"], "to": c["to"],
                    "book": ref(back) if back is not None else None, "seconds_since": c["seconds_since"]}

    # ── Ratings: counted all, visible books shown ────────────────────────────
    ratings = None
    if F.rated:
        five = [bid for bid, r, _at in F.rated if r >= 5]
        top = sorted(((bid, r, at) for bid, r, at in F.rated if not hidden(bid)),
                     key=lambda x: (-x[1], x[2], x[0]))[:TOP_RATED]
        ratings = {
            "count": len(F.rated),
            "average": round(sum(r for _b, r, _a in F.rated) / len(F.rated), 2),
            "five_star_count": len(five),
            "five_star": [ref(b) for b in five if not hidden(b)],
            "top": [{"book": ref(b), "rating": r} for b, r, _a in top],
        }

    # ── One star: the visible books rated one star or lower in the year ──────
    # Same "rated this year" rule as ratings. A private book is never in it,
    # not even in the count; with only private ones the block is null.
    one_star = None
    low = [(bid, r, at) for bid, r, at in F.rated if r <= ONE_STAR_MAX and not hidden(bid)]
    if low:
        fin_ids = {r["book_id"] for r in F.finished_rows}

        def read_to_end(bid: int) -> bool:
            # From the reading itself (a read mark alone is not "read all of it").
            return bid in fin_ids or F.max_progress.get(bid, 0.0) >= FINISH_FRACTION

        def marked(bid: int) -> bool:
            st = F.statuses.get(bid)
            return bool(st and st.status == "read")

        low.sort(key=lambda x: (-F.book_total.get(x[0], 0), x[2], x[0]))
        one_star = {
            "count": len(low),
            "books": [{"book": ref(b), "rating": r, "seconds": int(F.book_total.get(b, 0)),
                       "finished": read_to_end(b), "marked": marked(b)}
                      for b, r, _at in low[:ONE_STAR_SHOWN]],
        }

    # ── Top books and series: visible ones ───────────────────────────────────
    top_books = top_series = None
    if has_reading and F.year_book_secs:
        tb = sorted(((b, s) for b, s in F.year_book_secs.items() if not hidden(b)),
                    key=lambda kv: (-kv[1], kv[0]))[:TOP_BOOKS]
        top_books = [{"book": ref(b), "seconds": s} for b, s in tb] or None
        finished_ids = {r["book_id"] for r in F.finished_rows}
        s_secs: dict[str, int] = defaultdict(int)
        s_books: dict[str, set[int]] = defaultdict(set)
        for b, s in F.year_book_secs.items():
            name = meta[b].series
            if name and name not in private:
                s_secs[name] += s
                s_books[name].add(b)
        ts = []
        for name, s in sorted(s_secs.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_SERIES]:
            ids = sorted(s_books[name], key=lambda b: (meta[b].series_index is None, meta[b].series_index or 0, b))
            ts.append({"name": name, "seconds": s, "volumes": len(ids),
                       "finished": sum(1 for b in ids if b in finished_ids), "books": [ref(b) for b in ids]})
        top_series = ts or None

    finished_on = {r["book_id"]: r["to"] for r in F.finished_rows}
    books = {}
    for bid in sorted(used):
        m = meta[bid]
        cover = None
        if m.cover_path:
            cover = f"/api/books/{bid}/cover"
            if m.updated_at:
                cover += f"?v={int(m.updated_at.replace(tzinfo=timezone.utc).timestamp())}"
        books[str(bid)] = {"title": m.title, "author": m.author, "series": m.series,
                           "index": m.series_index, "words": m.word_count,
                           "cover": cover, "color": m.cover_color,
                           # The hover label's facts from the year: never a description.
                           "finished_on": finished_on.get(bid),
                           "seconds": F.year_book_secs.get(bid) or None}

    return {
        "year": F.year,
        "basis": F.basis,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z",
        "range": {
            "from": date(F.year, 1, 1).isoformat(),
            "to": F.range_last.isoformat() if F.range_last else None,
            "is_current": F.is_current,
            "days": days_total,
        },
        "totals": totals,
        "daily": daily,
        "months": F.months,
        "hours": F.hours,
        "weekdays": F.weekdays,
        "streak": F.streak,
        "best_day": best_day,
        "finished": finished,
        "eras": eras,
        "gaps": gaps,
        "binges": binges,
        "night": night,
        "one_more": one_more,
        "spans": spans,
        "pace": pace,
        "comeback": comeback,
        "projection": F.projection,
        "ratings": ratings,
        "one_star": one_star,
        "top_books": top_books,
        "top_series": top_series,
        "dna": F.dna,
        "books": books,
    }
