"""Deep reading and "One more chapter", from the stored page turns.

Everything is derived from one pass over the user's page rows: KOReader's
``ko_page_stats`` and the turns Tome's own readers send (``reader_turns``),
merged per book in time order:

- A **sitting** is consecutive rows of one book with at most
  ``SESSION_GAP_SECONDS`` between a row's end and the next row's start. Only
  sittings with ``REAL_SITTING_SECONDS`` of reading count.
- A **break** splits a sitting into **stretches**: a pause of more than
  ``BREAK_PAUSE_SECONDS``, or a page held much longer than the reader's usual
  page in that book on that kind of reader (a web page and an e-reader page
  hold different amounts of text). The held page counts as one usual page of reading, the
  rest of its time is break.
- A stretch of ``DEEP_SECONDS`` or more is **deep**.
- A **chapter end read past** after the night's threshold (the bedtime in force
  on that reading day, else the reader's usual lights-out) is "one more chapter".

The usual page time and the usual lights-out always come from the whole history,
so a short range never changes them. The routes are in
``backend/api/reading_depth.py``.
"""
from __future__ import annotations

import threading
from bisect import bisect_left, bisect_right
from calendar import timegm
from collections import OrderedDict, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from typing import Iterable, Mapping, NamedTuple, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from backend.core.permissions import book_visibility_filter
from backend.models.book import Book, BookChapter
from backend.models.chapter_stop import CHOICES, ChapterStop
from backend.models.reader_turn import ReaderTurn
from backend.models.user import User
from backend.services import bedtime
from backend.services.reading_day import DayCtx, effective_hours
from backend.services.reconciled_reading import SESSION_GAP_SECONDS

REAL_SITTING_SECONDS = 300
BREAK_PAUSE_SECONDS = 45
HELD_FACTOR = 3
HELD_MIN_SECONDS = 75
DEEP_SECONDS = 1200
SETTLING_SECONDS = 180
FLIP_MIN_ROWS = 4
FLIP_FACTOR = 0.45

CHAPTER_MIN_FRACTION = 0.004
CHAPTERS_MIN = 5
CROSSING_MAX_PAGES = 3
READ_ON_SECONDS = 180
STOP_PAGES_BEFORE = 1.5
STOP_PAGES_AFTER = 1.0

LIGHTS_OUT_FROM = 20 * 60
USUAL_NIGHTS_MAX = 30
USUAL_NIGHTS_MIN = 7

BY_NIGHT_MAX = 400
TOP_BOOKS_MAX = 5
WINDOW_SITTINGS_MAX = 200
THRESHOLD_NEAR_SECONDS = 2 * 3600
TAP_NEAR_SECONDS = 120

KOREADER = "koreader"

# start_time, duration_seconds, page, total_pages, source (KOREADER, or the
# reader that sent the turn: "web")
Row = tuple[int, int, int, int, str]


def turn_row(at: int, seconds: int, fraction: float, screen: float, source: str) -> Row:
    """A turn of Tome's own readers as a page row. A turn that does not know how
    much a screen holds gets one page in all, which places it nowhere."""
    total = max(1, round(1 / screen)) if screen > 0 else 1
    return at, max(seconds, 0), round(fraction * total), total, source


# ── Sittings, stretches, segments (no database) ──────────────────────────────

class Stretch(NamedTuple):
    lo: int          # first row
    hi: int          # one past the last row
    start: int       # epoch of the first row
    end: int         # epoch the reading stops (a held last page is trimmed)
    seconds: float   # reading seconds

    @property
    def deep(self) -> bool:
        return self.seconds >= DEEP_SECONDS


class Sitting:
    """One sitting of one book. ``read`` holds each row's reading seconds, with
    a held page that causes a break trimmed to the usual page time. ``usual`` is
    the usual page time of each source among the rows."""

    __slots__ = ("book_id", "rows", "usual", "day", "start", "end", "_split")

    def __init__(self, book_id: int, rows: list[Row], usual: Mapping[str, float], day: Optional[date] = None):
        self.book_id = book_id
        self.rows = rows
        self.usual = usual
        self.day = day
        self.start = rows[0][0]
        self.end = max(r[0] + r[1] for r in rows)
        self._split: Optional[tuple[list[Stretch], list[float]]] = None

    @property
    def stretches(self) -> list[Stretch]:
        return self._parts()[0]

    @property
    def read(self) -> list[float]:
        return self._parts()[1]

    def _parts(self) -> tuple[list[Stretch], list[float]]:
        if self._split is None:
            self._split = _split(self.rows, self.usual, self.end)
        return self._split


def split_sittings(rows: list[Row]) -> list[list[Row]]:
    """One book's rows (by start) as its real sittings."""
    out: list[list[Row]] = []
    lo = 0
    for i in range(1, len(rows) + 1):
        if i == len(rows) or rows[i][0] - (rows[i - 1][0] + rows[i - 1][1]) > SESSION_GAP_SECONDS:
            part = rows[lo:i]
            if sum(r[1] for r in part) >= REAL_SITTING_SECONDS:
                out.append(part)
            lo = i
    return out


def _split(rows: list[Row], usual: Mapping[str, float], sitting_end: int) -> tuple[list[Stretch], list[float]]:
    held_from = {source: max(HELD_FACTOR * u, HELD_MIN_SECONDS) for source, u in usual.items()}
    read: list[float] = [r[1] for r in rows]
    stretches: list[Stretch] = []
    lo = 0
    for i in range(1, len(rows)):
        prev_start, prev_dur, _, _, source = rows[i - 1]
        nxt = rows[i][0]
        held = prev_dur >= held_from[source]
        if not held and nxt - (prev_start + prev_dur) <= BREAK_PAUSE_SECONDS:
            continue
        if held:
            read[i - 1] = usual[source]
        # Rows of two devices can overlap; a stretch never reaches into the next.
        end = min(prev_start + int(round(read[i - 1])), nxt)
        stretches.append(Stretch(lo, i, rows[lo][0], end, sum(read[lo:i])))
        lo = i
    stretches.append(Stretch(lo, len(rows), rows[lo][0], sitting_end, sum(read[lo:])))
    return stretches, read


def _flipping_runs(sitting: Sitting, stretch: Stretch) -> list[tuple[int, int]]:
    """(start, end) epochs of the runs of quickly turned pages in a stretch."""
    limit = {source: FLIP_FACTOR * u for source, u in sitting.usual.items()}
    rows = sitting.rows
    out: list[tuple[int, int]] = []
    lo = stretch.lo
    for i in range(stretch.lo, stretch.hi + 1):
        if i < stretch.hi and rows[i][1] < limit[rows[i][4]]:
            continue
        if i - lo >= FLIP_MIN_ROWS:
            out.append((rows[lo][0], rows[i - 1][0] + rows[i - 1][1]))
        lo = i + 1
    return out


def segments(sitting: Sitting) -> list[tuple[str, int, int]]:
    """The sitting as (state, start, end), in time order, covering all of it."""
    out: list[tuple[str, int, int]] = []
    cursor = sitting.start

    def until(state: str, end: int) -> None:
        # Each segment starts where the last one ended, so none can overlap.
        nonlocal cursor
        if end <= cursor:
            return
        if out and out[-1][0] == state:
            out[-1] = (state, out[-1][1], end)
        else:
            out.append((state, cursor, end))
        cursor = end

    for s in sitting.stretches:
        until("break", s.start)
        until("settling", min(s.start + SETTLING_SECONDS, s.end))
        base = "deep" if s.deep else "reading"
        for a, b in _flipping_runs(sitting, s):
            until(base, min(a, s.end))
            until("flipping", min(b, s.end))
        until(base, s.end)
    return out


# ── Chapter ends (no database) ───────────────────────────────────────────────

class ChapterMap:
    """The real chapters of a book; ``starts`` is empty when it has too few."""

    __slots__ = ("starts", "titles", "last_end")

    def __init__(self, chapters: Iterable[tuple[float, float, Optional[str]]] = ()):
        self.starts: list[float] = []
        self.titles: list[Optional[str]] = []   # of the chapter that ends at each start
        self.last_end = 1.0                     # where the last real chapter ends
        before: Optional[str] = None
        before_is_long = False
        for start, end, title in sorted(chapters, key=lambda c: c[0]):
            long = end - start >= CHAPTER_MIN_FRACTION
            if long and start > 0:
                self.starts.append(start)
                self.titles.append(before)
                self.last_end = end
            # A divider page between two chapters does not take the title.
            if long or not before_is_long:
                before, before_is_long = title or None, long
        if len(self.starts) < CHAPTERS_MIN:
            self.starts, self.titles = [], []


class ChapterEnd(NamedTuple):
    at: int
    row: int
    title: Optional[str]


def _read_on(before: Row, after: Row) -> bool:
    """Whether ``after`` is at most a few pages further on than ``before``, not a
    jump. Both must have a known place in the book."""
    _, _, page, total, source = after
    _, _, prev_page, prev_total, prev_source = before
    if total == prev_total:
        return total > 1 and 0 < page - prev_page <= CROSSING_MAX_PAGES
    # KOReader changes its page count only with the layout. Tome's readers lay out
    # one file of the book at a time, so how much a screen holds, and with it the
    # page count, changes just where a chapter ends: there the move is measured in
    # the larger of the two screens.
    if source != prev_source or source == KOREADER or min(total, prev_total) <= 1:
        return False
    moved = (page / total - prev_page / prev_total) * min(total, prev_total)
    return 0 < moved <= CROSSING_MAX_PAGES


def chapter_ends(sitting: Sitting, chapters: ChapterMap) -> list[ChapterEnd]:
    """The chapter ends the reader read straight past in this sitting."""
    starts = chapters.starts
    if not starts:
        return []
    rows = sitting.rows
    found: list[ChapterEnd] = []
    follows = 0.0
    # Backwards, so the reading that follows each row is at hand.
    for i in range(len(rows) - 1, 0, -1):
        follows += sitting.read[i]
        if follows < READ_ON_SECONDS or not _read_on(rows[i - 1], rows[i]):
            continue
        j = bisect_right(starts, rows[i - 1][2] / rows[i - 1][3])
        if j < len(starts) and starts[j] <= rows[i][2] / rows[i][3]:
            found.append(ChapterEnd(rows[i][0], i, chapters.titles[j]))
    found.reverse()
    return found


def stops_at_chapter_end(sitting: Sitting, chapters: ChapterMap) -> bool:
    """Whether the last page read is at a chapter start or at the end of the
    book, which may come before the back matter."""
    _, _, page, total, _ = sitting.rows[-1]
    if total <= 1:   # not known
        return False
    starts, here = chapters.starts, page / total
    j = bisect_right(starts, here)
    eps = 1e-9
    return (
        (j < len(starts) and (starts[j] - here) * total <= STOP_PAGES_BEFORE + eps)
        or (j > 0 and (here - starts[j - 1]) * total <= STOP_PAGES_AFTER + eps)
        or (1 - here) * total <= STOP_PAGES_BEFORE + eps
        or abs(chapters.last_end - here) * total <= STOP_PAGES_BEFORE + eps
    )


# ── Nights (no database) ─────────────────────────────────────────────────────

def night_clock(day: DayCtx, epoch: int, d: date) -> float:
    """Local minutes since the midnight reading day ``d`` began with. Half past
    midnight is 1470, and a night that runs on past 04:00 keeps counting."""
    return (day.shifted_epochs([epoch], rollover=False)[0] - timegm(d.timetuple())) / 60


def night_instant(day: DayCtx, d: date, minutes: float) -> int:
    """The epoch at which reading day ``d`` reaches ``minutes`` on its night clock."""
    local = datetime.combine(d, time.min) + timedelta(minutes=minutes)
    if day.tz_name:
        return int(local.replace(tzinfo=ZoneInfo(day.tz_name)).timestamp())
    return timegm(local.timetuple()) - effective_hours(day.tz_offset_minutes, 0) * 3600


def hhmm(day: DayCtx, epoch: int) -> str:
    return bedtime.format_hhmm(day.shifted_epochs([epoch], rollover=False)[0] % 86400 // 60)


class LightsOut:
    """The night-clock end of each reading day that ended in the evening."""

    def __init__(self, by_day: dict[date, float]):
        self._days = sorted(d for d, m in by_day.items() if m >= LIGHTS_OUT_FROM)
        self._minutes = [by_day[d] for d in self._days]

    def usual(self, d: date) -> Optional[float]:
        """The usual lights-out as of reading day ``d``, from the days before it."""
        hi = bisect_left(self._days, d)
        recent = self._minutes[max(0, hi - USUAL_NIGHTS_MAX):hi]
        return median(recent) if len(recent) >= USUAL_NIGHTS_MIN else None

    def recent(self) -> list[tuple[date, float]]:
        """The newest nights with their night-clock ends, oldest first: what
        the usual lights-out of the next night is taken from."""
        return list(zip(self._days[-USUAL_NIGHTS_MAX:], self._minutes[-USUAL_NIGHTS_MAX:]))


# ── The user's reading ───────────────────────────────────────────────────────

class _Night:
    """The "one more chapter" events of one reading day."""

    __slots__ = ("count", "books", "first")

    def __init__(self) -> None:
        self.count = 0
        self.books: dict[int, int] = defaultdict(int)
        self.first = 0

    def add(self, book_id: int, at: int) -> None:
        self.first = at if self.count == 0 else min(self.first, at)
        self.count += 1
        self.books[book_id] += 1


class _History(NamedTuple):
    """A user's page turns as sittings, for one way of cutting days. Nothing in
    it depends on the request, so requests share it and must not change it."""
    books_with_rows: frozenset[int]
    sittings: tuple[Sitting, ...]            # by book, then start
    day_end: Mapping[date, int]
    lights_out: LightsOut


def _build_history(db: Session, user_id: int, day: DayCtx) -> _History:
    rows = _load_rows(db, user_id)
    sittings: list[Sitting] = []
    for book_id, book_rows in rows.items():
        parts = split_sittings(book_rows)
        if not parts:
            continue
        usual = _usual_page_times(parts)
        sittings.extend(Sitting(book_id, p, usual, day.py_day(p[0][0])) for p in parts)
    ends: dict[date, int] = {}
    for s in sittings:
        ends[s.day] = max(ends.get(s.day, 0), s.end)
    return _History(
        frozenset(rows), tuple(sittings), ends,
        LightsOut({d: night_clock(day, e, d) for d, e in ends.items()}),
    )


def _signature(db: Session, user_id: int) -> tuple:
    """Changes whenever a page row of the user is added, removed or changed.
    Two aggregate reads: a small fraction of loading the rows themselves."""
    cur = db.connection().connection.cursor()
    try:
        pages = cur.execute(
            "SELECT COUNT(*), MAX(id), SUM(duration_seconds), SUM(start_time), "
            "SUM(book_id), SUM(page), SUM(total_pages) FROM ko_page_stats WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        turns = cur.execute(
            "SELECT COUNT(*), MAX(id), SUM(seconds), SUM(at), SUM(book_id), "
            "SUM(fraction), SUM(screen) FROM reader_turns WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    finally:
        cur.close()
    return tuple(pages), tuple(turns)


# One request used to rebuild the whole history, and a page asks for several
# days at once: the Calendar waited ten rebuilds for one day card. The history
# is kept per user and day cut until the user's rows change. In memory, so one
# server process is assumed, like the other in-memory state of Tome.
HISTORY_CACHE_MAX = 8
_history_cache: OrderedDict[tuple, tuple[tuple, _History]] = OrderedDict()
_history_guard = threading.Lock()
_history_builds: dict[tuple, threading.Lock] = {}


def clear_history_cache() -> None:
    with _history_guard:
        _history_cache.clear()
        _history_builds.clear()


def _cached_history(key: tuple, signature: tuple) -> Optional[_History]:
    hit = _history_cache.get(key)
    if hit is None or hit[0] != signature:
        return None
    _history_cache.move_to_end(key)
    return hit[1]


def _history(db: Session, user_id: int, day: DayCtx) -> _History:
    key = (user_id, day.tz_offset_minutes, day.tz_name, day.rollover_hours)
    # Read before the rows: rows written in between are then newer than the
    # signature stored with them, and the next request builds again.
    signature = _signature(db, user_id)
    with _history_guard:
        found = _cached_history(key, signature)
        if found is not None:
            return found
        building = _history_builds.setdefault(key, threading.Lock())
    # Requests that arrive together wait for one build and do not each run it.
    with building:
        with _history_guard:
            found = _cached_history(key, signature)
        if found is not None:
            return found
        built = _build_history(db, user_id, day)
        with _history_guard:
            _history_cache[key] = (signature, built)
            _history_cache.move_to_end(key)
            while len(_history_cache) > HISTORY_CACHE_MAX:
                _history_cache.popitem(last=False)
    return built


class ReadingDepth:
    """One request's view of a user's page turns: the history shared between
    requests, then what the request derives from it."""

    def __init__(self, db: Session, user: User, day: DayCtx):
        self.db, self.user, self.day = db, user, day
        history = _history(db, user.id, day)
        self.books_with_rows = history.books_with_rows
        self.sittings: list[Sitting] = list(history.sittings)       # by book, then start
        self.day_end = history.day_end
        self.lights_out = history.lights_out
        self._bedtimes = bedtime.history(db, user.id)
        self._thresholds: dict[date, Optional[tuple[float, str]]] = {}
        self._chapters: dict[int, ChapterMap] = {}

    def threshold(self, d: date) -> Optional[tuple[float, str]]:
        """(night-clock minutes, "bedtime" | "usual") of a reading day, or None."""
        if d not in self._thresholds:
            set_time = self._bedtimes.for_day(d)
            usual = None if set_time is not None else self.lights_out.usual(d)
            self._thresholds[d] = (
                (float(bedtime.night_minutes(set_time)), "bedtime") if set_time is not None
                else (usual, "usual") if usual is not None
                else None
            )
        return self._thresholds[d]

    def is_one_more(self, sitting: Sitting, end: ChapterEnd) -> bool:
        limit = self.threshold(sitting.day)
        return limit is not None and night_clock(self.day, end.at, sitting.day) >= limit[0]

    def load_chapters(self, sittings: Iterable[Sitting]) -> None:
        wanted = {s.book_id for s in sittings} - self._chapters.keys()
        if not wanted:
            return
        by_book: dict[int, list] = defaultdict(list)
        for book_id, start, end, title in (
            self.db.query(BookChapter.book_id, BookChapter.start_fraction,
                          BookChapter.end_fraction, BookChapter.title)
            .filter(BookChapter.book_id.in_(wanted))
            .order_by(BookChapter.book_id, BookChapter.idx)
        ):
            by_book[book_id].append((start, end, title))
        for book_id in wanted:
            self._chapters[book_id] = ChapterMap(by_book.get(book_id, ()))

    def chapters(self, book_id: int) -> ChapterMap:
        return self._chapters[book_id]

    def nights(self, sittings: list[Sitting]) -> dict[date, _Night]:
        """Reading day → its events, for the days that have any, oldest first."""
        self.load_chapters(sittings)
        out: dict[date, _Night] = defaultdict(_Night)
        for s in sittings:
            if self.threshold(s.day) is None:
                continue
            for end in chapter_ends(s, self.chapters(s.book_id)):
                if self.is_one_more(s, end):
                    out[s.day].add(s.book_id, end.at)
        return dict(sorted(out.items()))

    def visible_titles(self, book_ids: Iterable[int]) -> dict[int, str]:
        """book_id → title, only for books the user may see."""
        ids = set(book_ids)
        if not ids:
            return {}
        return dict(
            self.db.query(Book.id, Book.title)
            .filter(Book.id.in_(ids), book_visibility_filter(self.db, self.user))
            .all()
        )


def _usual_page_times(sittings: list[list[Row]]) -> dict[str, float]:
    """The median page time of a book, for each source of its rows."""
    times: dict[str, list[int]] = defaultdict(list)
    for rows in sittings:
        for row in rows:
            times[row[4]].append(row[1])
    return {source: float(median(t)) for source, t in times.items()}


def _load_rows(db: Session, user_id: int) -> dict[int, list[Row]]:
    """Every page row of the user from both sources, by book and start. Plain
    DB-API tuples: Row objects cost more than the query for this many rows."""
    cur = db.connection().connection.cursor()
    try:
        fetched = cur.execute(
            "SELECT book_id, start_time, duration_seconds, page, total_pages "
            "FROM ko_page_stats WHERE user_id = ? ORDER BY book_id, start_time, page, id",
            (user_id,),
        ).fetchall()
    finally:
        cur.close()
    out: dict[int, list[Row]] = {}
    current, rows = None, []
    for book_id, start, dur, page, total in fetched:
        if book_id != current:
            current, rows = book_id, []
            out[book_id] = rows
        rows.append((start, max(dur or 0, 0), page, total or 0, KOREADER))

    with_turns = set()
    for book_id, at, seconds, fraction, screen, source in db.query(
        ReaderTurn.book_id, ReaderTurn.at, ReaderTurn.seconds,
        ReaderTurn.fraction, ReaderTurn.screen, ReaderTurn.source,
    ).filter(ReaderTurn.user_id == user_id).order_by(ReaderTurn.book_id, ReaderTurn.at, ReaderTurn.id):
        out.setdefault(book_id, []).append(turn_row(at, seconds, fraction, screen, source))
        with_turns.add(book_id)
    for book_id in with_turns:
        out[book_id].sort(key=lambda row: row[0])
    return out


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat() + "Z"


# ── Answers ──────────────────────────────────────────────────────────────────

def _deep_numbers(sittings: list[Sitting]) -> tuple[dict, Optional[tuple[Stretch, int]]]:
    """The figures both the page and the book show, and the longest stretch."""
    total = deep = squares = 0.0
    count = deep_count = breaks = 0
    longest: Optional[tuple[Stretch, int]] = None
    for s in sittings:
        breaks += len(s.stretches) - 1
        for st in s.stretches:
            count += 1
            total += st.seconds
            squares += st.seconds * st.seconds
            if st.deep:
                deep_count += 1
                deep += st.seconds
            if st.seconds > 0 and (longest is None or st.seconds > longest[0].seconds):
                longest = (st, s.book_id)
    return {
        "seconds": round(deep),
        "total_seconds": round(total),
        "share": round(deep / total, 4) if total else None,
        "stretches": count,
        "deep_stretches": deep_count,
        "typical_stretch_seconds": round(squares / total) if total else None,
        "breaks_per_hour": round(breaks / (total / 3600), 2) if total else None,
    }, longest


def _by_hour(sittings: list[Sitting], day: DayCtx) -> list[dict]:
    """Reading seconds by the local clock hour each page was opened in."""
    seconds, deep = [0.0] * 24, [0.0] * 24
    for s in sittings:
        local = day.shifted_epochs([r[0] for r in s.rows], rollover=False)
        for st in s.stretches:
            for i in range(st.lo, st.hi):
                hour = local[i] % 86400 // 3600
                seconds[hour] += s.read[i]
                if st.deep:
                    deep[hour] += s.read[i]
    return [{"hour": h, "seconds": round(seconds[h]), "deep_seconds": round(deep[h])} for h in range(24)]


def _night_item(day: DayCtx, d: date, count: int, end: int) -> dict:
    return {"date": d.isoformat(), "count": count, "until": hhmm(day, end)}


def depth_payload(db: Session, user: User, day: DayCtx,
                  first: Optional[date] = None, last: Optional[date] = None) -> dict:
    """GET /stats/depth for the reading days ``first``..``last`` (inclusive)."""
    data = ReadingDepth(db, user, day)
    if not data.books_with_rows:
        return {"available": False, "deep": None, "one_more": None}

    def in_range(d: date) -> bool:
        return (first is None or d >= first) and (last is None or d <= last)

    sittings = [s for s in data.sittings if in_range(s.day)]
    deep, longest = _deep_numbers(sittings)

    nights = data.nights(sittings)
    past = sum(
        s.read[i]
        for s in sittings if s.day in nights
        for i, row in enumerate(s.rows) if row[0] >= nights[s.day].first
    )
    per_book: dict[int, int] = defaultdict(int)
    for n in nights.values():
        for book_id, count in n.books.items():
            per_book[book_id] += count
    top = sorted(per_book.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_BOOKS_MAX]
    record = max(nights.items(), key=lambda kv: kv[1].count, default=None)
    record_book = max(record[1].books.items(), key=lambda kv: kv[1])[0] if record else None

    with_chapters = [s for s in sittings if data.chapters(s.book_id).starts]
    stops = sum(stops_at_chapter_end(s, data.chapters(s.book_id)) for s in with_chapters)

    taps = dict.fromkeys(CHOICES, 0)
    for at, choice in db.query(ChapterStop.at, ChapterStop.choice).filter(ChapterStop.user_id == user.id):
        if choice in taps and in_range(day.py_day(at)):
            taps[choice] += 1

    usual = data.lights_out.usual(last or day.today())
    bedtime_now = bedtime.current(db, user.id)
    # What the nights of the range were measured against. A bedtime counts from
    # the day it was set, so a range can hold nights of both kinds.
    limits = {limit for limit in (data.threshold(d) for d in {s.day for s in sittings}) if limit is not None}
    if not limits:
        measured = None
    elif all(kind == "usual" for _, kind in limits):
        measured = "usual"
    elif bedtime_now is not None and limits == {(float(bedtime.night_minutes(bedtime_now)), "bedtime")}:
        measured = "bedtime"
    else:
        measured = "mixed"
    titles = data.visible_titles(
        [b for b, _ in top] + [b for b in (record_book, longest[1] if longest else None) if b is not None])

    def ref(book_id: int) -> dict:
        return {"book_id": book_id if book_id in titles else None, "title": titles.get(book_id)}

    return {
        "available": True,
        "deep": {
            **deep,
            "longest": {
                "seconds": round(longest[0].seconds), "started_at": _iso(longest[0].start), **ref(longest[1]),
            } if longest else None,
            "by_hour": _by_hour(sittings, day),
        },
        "one_more": {
            "count": sum(n.count for n in nights.values()),
            "nights": len(nights),
            "reading_nights": len({s.day for s in sittings}),
            "usual_lights_out": bedtime.format_hhmm(int(usual)) if usual is not None else None,
            "bedtime": bedtime.format_hhmm(bedtime_now) if bedtime_now is not None else None,
            "measured": measured,
            # Where the reading of the newest nights ended, whatever the range:
            # the bedtime control draws them next to the time being set.
            "recent_nights": [
                {"date": d.isoformat(), "until": bedtime.format_hhmm(int(m))} for d, m in data.lights_out.recent()
            ],
            "past_seconds": round(past),
            "record": {
                **_night_item(day, record[0], record[1].count, data.day_end[record[0]]), **ref(record_book),
            } if record else None,
            "by_night": [
                _night_item(day, d, n.count, data.day_end[d]) for d, n in list(nights.items())[-BY_NIGHT_MAX:]
            ],
            "top_books": [{**ref(b), "count": count} for b, count in top],
            "stops_at_chapter_end_share": round(stops / len(with_chapters), 4) if with_chapters else None,
            "taps": taps,
        },
    }


def book_payload(db: Session, user: User, day: DayCtx, book_id: int) -> dict:
    """GET /stats/depth/book/{id}; the caller has checked the user may see it."""
    data = ReadingDepth(db, user, day)
    if book_id not in data.books_with_rows:
        return {"available": False, "deep": None, "one_more": None}
    sittings = [s for s in data.sittings if s.book_id == book_id]
    deep, longest = _deep_numbers(sittings)
    nights = data.nights(sittings)
    record = max(nights.items(), key=lambda kv: kv[1].count, default=None)
    return {
        "available": True,
        "deep": {
            **{k: deep[k] for k in ("seconds", "total_seconds", "share", "breaks_per_hour")},
            "longest": {
                "seconds": round(longest[0].seconds), "started_at": _iso(longest[0].start),
            } if longest else None,
        },
        "one_more": {
            "count": sum(n.count for n in nights.values()),
            "nights": len(nights),
            # Until when this book was read that night, not any other.
            "record": _night_item(day, record[0], record[1].count,
                                  max(s.end for s in sittings if s.day == record[0])) if record else None,
        },
    }


def sittings_payload(db: Session, user: User, day: DayCtx, *, on_day: Optional[date] = None,
                     book_id: Optional[int] = None, limit: int = 8,
                     window: Optional[tuple[float, float]] = None) -> dict:
    """GET /stats/depth/sittings: of a reading day, the newest of a book, or
    those that start inside ``window`` (epoch seconds, both ends included). Only
    a reading day also gets its sums, as ``day``."""
    data = ReadingDepth(db, user, day)
    if book_id is not None:
        if not data.visible_titles([book_id]):
            return {"sittings": []}
        chosen = [s for s in data.sittings if s.book_id == book_id][-limit:][::-1]
    else:
        chosen = sorted(
            (s for s in data.sittings
             if (s.day == on_day if window is None else window[0] <= s.start <= window[1])),
            key=lambda s: (s.start, s.book_id),
        )
        if window is not None:
            chosen = chosen[:WINDOW_SITTINGS_MAX]
    out: dict = {"day": _day_sums(data, on_day, chosen)} if on_day is not None else {}
    if not chosen:
        return {**out, "sittings": []}

    data.load_chapters(chosen)
    titles = data.visible_titles(s.book_id for s in chosen)
    taps = (
        db.query(ChapterStop.at, ChapterStop.choice, ChapterStop.book_id)
        .filter(ChapterStop.user_id == user.id,
                ChapterStop.at >= min(s.start for s in chosen) - TAP_NEAR_SECONDS,
                ChapterStop.at <= max(s.end for s in chosen) + TAP_NEAR_SECONDS)
        .order_by(ChapterStop.at, ChapterStop.id)
        .all()
    )
    return {**out, "sittings": [_sitting_item(data, s, titles, taps) for s in chosen]}


def _day_sums(data: ReadingDepth, d: date, sittings: list[Sitting]) -> dict:
    """What the calendar says about a reading day; ``sittings`` are all of it."""
    stretches = [st for s in sittings for st in s.stretches]
    return {
        "one_more": sum(n.count for n in data.nights(sittings).values()),
        "until": hhmm(data.day, data.day_end[d]) if sittings else None,
        "deep_seconds": round(sum(st.seconds for st in stretches if st.deep)),
        "seconds": round(sum(st.seconds for st in stretches)),
    }


def _sitting_item(data: ReadingDepth, s: Sitting, titles: dict[int, str], taps: list) -> dict:
    visible = s.book_id in titles
    threshold = None
    limit = data.threshold(s.day)
    if limit is not None:
        at = night_instant(data.day, s.day, limit[0])
        if s.start - THRESHOLD_NEAR_SECONDS <= at <= s.end + THRESHOLD_NEAR_SECONDS:
            threshold = {"at": _iso(at), "clock": bedtime.format_hhmm(int(limit[0])), "kind": limit[1]}
    return {
        "book_id": s.book_id if visible else None,
        "title": titles.get(s.book_id),
        "date": s.day.isoformat(),
        "started_at": _iso(s.start),
        "ended_at": _iso(s.end),
        "seconds": round(sum(st.seconds for st in s.stretches)),
        "deep_seconds": round(sum(st.seconds for st in s.stretches if st.deep)),
        "threshold": threshold,
        "segments": [{"state": state, "start": _iso(a), "seconds": b - a} for state, a, b in segments(s)],
        "chapter_ends": [
            # A chapter's title would give a hidden book away.
            {"at": _iso(e.at), "title": e.title if visible else None, "one_more": data.is_one_more(s, e)}
            for e in chapter_ends(s, data.chapters(s.book_id))
        ],
        "taps": [
            # Two books read back to back: an answer given in one is not the other's.
            {"at": _iso(at), "choice": choice} for at, choice, tap_book in taps
            if s.start - TAP_NEAR_SECONDS <= at <= s.end + TAP_NEAR_SECONDS and tap_book in (None, s.book_id)
        ],
    }
