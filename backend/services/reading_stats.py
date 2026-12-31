"""Reusable reading-statistics aggregation over ReadingSession records.

Used by:
  - GET /books/{book_id}/reading-stats  (per-book stats, Step 1)
  - GET /series/{name}/reading-stats    (per-series stats, Step 2)
"""
from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple, Optional

from sqlalchemy import case, func, Integer
from sqlalchemy.orm import Session

from backend.models.book import Book
from backend.models.tome_sync import ReadingSession
from backend.models.user_book_status import UserBookStatus
from backend.services.reading_day import DayCtx

# Seconds of a session, counted only when the session also counted page turns:
# the denominator for pages-per-minute.
_PACED_SECONDS = case((ReadingSession.pages_turned > 0, ReadingSession.duration_seconds), else_=0)


def finished_date_expr():
    """SQL expression for the date a book was finished.

    finished_at is stamped on the transition into "read". updated_at moves on
    every rating, review or position write, so it is only a fallback for
    legacy read rows from before the finished_at column (NULL there). Use
    together with ``UserBookStatus.status == "read"``.
    """
    return func.coalesce(UserBookStatus.finished_at, UserBookStatus.updated_at)


def finished_date(row) -> Optional[datetime]:
    """Python twin of finished_date_expr() for a loaded status row."""
    return row.finished_at or row.updated_at


# Days of recent reading the finish-date estimate averages over.
FINISH_RATE_WINDOW_DAYS = 14


class _SrcRow(NamedTuple):
    device: str
    seconds: int
    units: int


def _covered_fraction(page_rows) -> float:
    """Fraction of the book covered by dwelled pages, pagination-robust.

    Each (page, total_pages) row covers the fraction interval
    [(page-1)/total, page/total); the union's length is the coverage. Mixing
    absolute page numbers across paginations either under- or over-counts —
    250 pages of a fully-read 250-page pagination cover the whole book even if
    the latest pagination says 1571 pages.
    """
    ivs = sorted(
        ((p - 1) / tp, p / tp)
        for p, tp in page_rows
        if tp and tp > 0 and p and p > 0
    )
    covered = 0.0
    cur_s = cur_e = None
    for s, e in ivs:
        if cur_e is None or s > cur_e + 1e-9:
            if cur_e is not None:
                covered += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        covered += cur_e - cur_s
    return min(covered, 1.0)


# ── Per-book, per-user ────────────────────────────────────────────────────────

def compute_book_reading_stats(
    db: Session,
    *,
    user_id: int,
    book_id: int,
    tz_offset: int = 0,
    tz_name: str | None = None,
) -> dict:
    """Return reading statistics for one user on one book.

    ``tz_offset`` (JS getTimezoneOffset minutes) buckets the timeline/momentum
    by the user's reading day — local day with 4h rollover, matching streaks.

    Returns a dict with keys:
      total_seconds, sessions, pages_turned, avg_session_seconds,
      pace_pages_per_min, first_read, last_read, progress, status,
      session_timeline, estimated_finish_seconds
    """
    base = (
        db.query(ReadingSession)
        .filter(
            ReadingSession.user_id == user_id,
            ReadingSession.book_id == book_id,
        )
    )

    # ── Aggregate totals ─────────────────────────────────────────────────────
    agg = base.with_entities(
        func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("total_seconds"),
        func.count(ReadingSession.id).label("sessions"),
        func.coalesce(func.sum(ReadingSession.pages_turned), 0).label("pages_turned"),
        func.coalesce(func.sum(_PACED_SECONDS), 0).label("paced_seconds"),
        func.min(ReadingSession.started_at).label("first_read"),
        func.max(
            func.coalesce(ReadingSession.ended_at, ReadingSession.started_at)
        ).label("last_read"),
    ).first()

    total_seconds: int = int(agg.total_seconds) if agg and agg.total_seconds else 0
    sessions: int = int(agg.sessions) if agg and agg.sessions else 0
    pages_turned: int = int(agg.pages_turned) if agg and agg.pages_turned else 0

    avg_session_seconds: int = (
        round(total_seconds / sessions) if sessions > 0 else 0
    )

    # Pace: pages per minute, over the sittings that counted pages. Time from
    # a source that reports none (a KOSync reader's uploaded sessions, the web
    # reader) would otherwise read as very slow reading.
    paced_seconds = int(agg.paced_seconds) if agg and agg.paced_seconds else 0
    paced_minutes = paced_seconds / 60.0
    if paced_minutes > 0 and pages_turned > 0:
        pace_pages_per_min: Optional[float] = round(pages_turned / paced_minutes, 2)
    else:
        pace_pages_per_min = None

    first_read: Optional[str] = (
        agg.first_read.isoformat() + "Z" if agg and agg.first_read else None
    )
    last_read: Optional[str] = (
        agg.last_read.isoformat() + "Z" if agg and agg.last_read else None
    )

    # ── Reading status + progress ────────────────────────────────────────────
    status_row = (
        db.query(UserBookStatus)
        .filter_by(user_id=user_id, book_id=book_id)
        .first()
    )
    book_status: str = status_row.status if status_row else "unread"
    # progress_pct is stored as 0-1 fraction in UserBookStatus
    progress: Optional[float] = status_row.progress_pct if status_row else None

    # ── Session timeline — reading-day buckets ────────────────────────────────
    day_ctx = DayCtx(tz_offset, tz_name)
    rs_day = day_ctx.dt_day(ReadingSession.started_at)
    timeline_rows = (
        base.with_entities(
            rs_day.label("date"),
            func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("seconds"),
            func.coalesce(func.sum(ReadingSession.pages_turned), 0).label("pages"),
        )
        .group_by(rs_day)
        .order_by(rs_day)
        .all()
    )
    session_timeline = [
        {"date": row.date, "seconds": int(row.seconds), "pages": int(row.pages)}
        for row in timeline_rows
    ]

    # ── Reconcile with imported KOReader page-stats ──────────────────────────
    # Page-stats win per *sitting* for device reading (same rule as the
    # dashboard's reconciled_reading): a live device session that imported
    # history overlaps is superseded; everything else — web-reader and
    # manual-log sessions, and device sessions no page-stats describe (a second
    # device that never synced its history, issue #181) — stays ADDITIVE on top.
    # Untouched when the book has no page-stats — ps_seconds is 0 and this
    # whole block is skipped.
    from backend.models.ko_stats import PageStat
    from backend.services.reconciled_reading import _cluster_rows, counted_clause

    ps = (
        db.query(
            func.coalesce(func.sum(PageStat.duration_seconds), 0),
            func.min(PageStat.start_time),
            func.max(PageStat.start_time),
            # Furthest *position* as a per-row fraction: a page number only means
            # anything against its own row's pagination (font changes re-paginate),
            # so max(page)/max(total_pages) across paginations understates badly.
            func.max(PageStat.page * 1.0 / PageStat.total_pages),
        )
        .filter(PageStat.user_id == user_id, PageStat.book_id == book_id)
        .one()
    )
    ps_seconds = int(ps[0] or 0)
    ps_total_pages = 0
    ps_position = 0.0
    if ps_seconds > 0:
        ps_position = min(float(ps[3] or 0.0), 1.0)   # furthest fraction reached
        # Latest pagination — total_pages from the max(start_time) row (SQLite's
        # bare-column rule applies: exactly one aggregate). max(total_pages)
        # would let a long-gone pagination inflate the denominator forever.
        latest = (
            db.query(PageStat.total_pages, func.max(PageStat.start_time))
            .filter(PageStat.user_id == user_id, PageStat.book_id == book_id,
                    PageStat.total_pages > 0)
            .one()
        )
        ps_total_pages = int(latest[0] or 0)
        # Pages read = covered fraction × latest pagination, so coverage from
        # different paginations doesn't mix absolute page numbers ("250 of 1571").
        page_rows = (
            db.query(PageStat.page, PageStat.total_pages)
            .filter(PageStat.user_id == user_id, PageStat.book_id == book_id,
                    PageStat.total_pages > 0)
            .distinct()
            .all()
        )
        if ps_total_pages > 0:
            pages_turned = round(_covered_fraction(page_rows) * ps_total_pages)
        else:
            pages_turned = len({p for p, _tp in page_rows})
        # Daily buckets from page-stats, by reading day (local + 4h rollover).
        day_rows = (
            db.query(
                day_ctx.epoch_day(PageStat.start_time).label("day"),
                func.coalesce(func.sum(PageStat.duration_seconds), 0).label("seconds"),
                func.count(func.distinct(PageStat.page)).label("pages"),
            )
            .filter(PageStat.user_id == user_id, PageStat.book_id == book_id)
            .group_by("day")
            .order_by("day")
            .all()
        )

        # Additive sessions: everything not superseded by page-stats — web-reader
        # + manual logs, and device sessions with no overlapping imported history.
        additive = base.filter(counted_clause())
        add_agg = additive.with_entities(
            func.coalesce(func.sum(ReadingSession.duration_seconds), 0),
            func.count(ReadingSession.id),
            func.coalesce(func.sum(ReadingSession.pages_turned), 0),
            func.min(ReadingSession.started_at),
            func.max(func.coalesce(ReadingSession.ended_at, ReadingSession.started_at)),
            func.coalesce(func.sum(_PACED_SECONDS), 0),
        ).one()
        add_secs, add_count, add_pages = int(add_agg[0] or 0), int(add_agg[1] or 0), int(add_agg[2] or 0)

        total_seconds = ps_seconds + add_secs
        pages_turned += add_pages

        day_map: dict[str, list[int]] = {r.day: [int(r.seconds), int(r.pages)] for r in day_rows}
        if add_count:
            add_rows = (
                additive.with_entities(
                    day_ctx.dt_day(ReadingSession.started_at).label("date"),
                    func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("seconds"),
                    func.coalesce(func.sum(ReadingSession.pages_turned), 0).label("pages"),
                )
                .group_by("date")
                .all()
            )
            for r in add_rows:
                e = day_map.setdefault(r.date, [0, 0])
                e[0] += int(r.seconds or 0)
                e[1] += int(r.pages or 0)
        session_timeline = [
            {"date": d, "seconds": v[0], "pages": v[1]}
            for d, v in sorted(day_map.items())
        ]
        # Device reading counts real sittings: gap-clustered page-stats, the
        # same clusters the session log lists — so "Sessions (N)" on the card
        # always equals the rows the dropdown can show (plus additive
        # web/manual sessions, which keep their own counts).
        sessions = len(
            _cluster_rows(db, user_id, day_ctx, None, None, book_id=book_id)
        ) + add_count
        avg_session_seconds = round(total_seconds / sessions) if sessions else 0

        first_dt = (
            datetime.fromtimestamp(int(ps[1]), timezone.utc).replace(tzinfo=None)
            if ps[1] else None
        )
        last_dt = (
            datetime.fromtimestamp(int(ps[2]), timezone.utc).replace(tzinfo=None)
            if ps[2] else None
        )
        if add_agg[3] is not None:
            first_dt = min(first_dt, add_agg[3]) if first_dt else add_agg[3]
        if add_agg[4] is not None:
            last_dt = max(last_dt, add_agg[4]) if last_dt else add_agg[4]
        if first_dt:
            first_read = first_dt.isoformat() + "Z"
        if last_dt:
            last_read = last_dt.isoformat() + "Z"

        # Page-stats time always has pages; additive sessions only where they
        # counted some (same rule as above).
        paced_seconds = ps_seconds + int(add_agg[5] or 0)
        paced_minutes = paced_seconds / 60.0
        if paced_minutes > 0 and pages_turned > 0:
            pace_pages_per_min = round(pages_turned / paced_minutes, 2)

    # ── Hour of day and the longest sitting (the cover card's back) ──────────
    # The same time the totals count: every session when the book has no
    # page-stats, else the page-stat rows plus the additive sessions. Hours are
    # the plain local clock (no rollover: a 01:00 read is hour 1), and a
    # sitting that crosses an hour boundary is split across the hours, so the
    # 24 values add up to total_seconds.
    if ps_seconds > 0:
        spans = [
            (int(s), int(d or 0))
            for s, d in db.query(PageStat.start_time, PageStat.duration_seconds)
            .filter(PageStat.user_id == user_id, PageStat.book_id == book_id)
            .all()
        ]
        add_spans = _session_spans(base.filter(counted_clause()))
        clusters = _cluster_rows(db, user_id, day_ctx, None, None, book_id=book_id)
        longest = max([int(c.secs or 0) for c in clusters] + [d for _s, d in add_spans], default=0)
        spans += add_spans
    else:
        spans = _session_spans(base)
        longest = max((d for _s, d in spans), default=0)
    hour_seconds = _hour_seconds(spans, day_ctx)
    longest_session_seconds: Optional[int] = longest or None

    # ── Pages a KOSync reader counted itself (CrossInk per-book snapshots) ───
    # Its uploaded sessions carry time but no pages, so nothing above holds
    # these pages: they are added, never merged. Lifetime totals only, so they
    # touch the all-time figures and no day, session or window. Pace pairs the
    # reader's pages with the reader's own seconds from the same snapshot.
    from backend.services.kosync_stats import reader_pages
    reader = reader_pages(db, user_id, [book_id]).get(book_id)
    if reader is not None:
        pages_turned += reader.pages
        if reader.paced_pages > 0:
            paced_minutes = (paced_seconds + reader.paced_seconds) / 60.0
            # Tome's own pages only with Tome's own paced time.
            tome_paced_pages = pages_turned - reader.pages if paced_seconds > 0 else 0
            pace_pages_per_min = round((tome_paced_pages + reader.paced_pages) / paced_minutes, 2)

    # ── Journey: cumulative progress per reading day (the progress line) ──────
    # Augments each session_timeline day with the furthest-progress reached, so
    # the frontend can plot a progress arc over the minutes-per-day bars.
    # Page-stat days carry no position (dwell is *coverage* — you can be 35% in
    # having dwelled on 11% of pages); the position comes from the sessions'
    # progress_end and from the position logs merged in below.
    # Every session counts here, superseded ones included: imported page-stats
    # replace a plugin sitting's *time*, not the position it ended at. Filtering
    # them out left a page-stats book with a line from the few sittings the
    # page-stats missed, or no line at all.
    day_progress: dict[str, float] = {}
    prog_rows = (
        base.with_entities(
            day_ctx.dt_day(ReadingSession.started_at).label("date"),
            func.max(ReadingSession.progress_end).label("p"),
        )
        .group_by(day_ctx.dt_day(ReadingSession.started_at))
        .all()
    )
    for r in prog_rows:
        if r.p is not None:
            day_progress[r.date] = min(float(r.p), 1.0)

    # A KOSync reader that uploads sessions (CrossInk) sends them without
    # progress_end, but every position push is logged in reading_history. Its
    # per-day furthest point merges in by max, so a reader with both sources
    # sees the further one. The line still lives on reading days only, so a
    # KOSync app that uploads no sessions gets none from this.
    # The protocol's percentage is a 0..1 fraction (KOReader; CrossInk's
    # KOReaderSyncClient.h says "0.0 to 1.0" and refuses anything above 1 from
    # a server), so a value outside it is only clamped.
    from backend.models.kosync import ReadingHistory
    hist_day = day_ctx.dt_day(ReadingHistory.synced_at)
    hist_rows = (
        db.query(hist_day.label("date"), func.max(ReadingHistory.percentage).label("p"))
        .filter(ReadingHistory.user_id == user_id, ReadingHistory.book_id == book_id)
        .group_by(hist_day)
        .all()
    )
    for r in hist_rows:
        if r.p is None:
            continue
        p = max(0.0, min(float(r.p), 1.0))
        day_progress[r.date] = max(day_progress.get(r.date, 0.0), p)

    # The same for TomeSync positions (the KOReader plugin, the web reader):
    # position_history keeps the newest meaningful moves per book (40 rows at
    # most, so they are walked in Python). A restore (device "restore") exists
    # to undo a bad write such as a device jumping the book to 100%: the rows
    # before it that lie above the restored position are the bad write and do
    # not count, or the line would stay pinned at 100% after the user fixed it.
    from backend.models.tome_sync import PositionHistory
    pos_day = day_ctx.dt_day(PositionHistory.created_at)
    pos_rows = (
        db.query(pos_day.label("date"), PositionHistory.percentage.label("p"),
                 PositionHistory.device.label("device"))
        .filter(PositionHistory.user_id == user_id, PositionHistory.book_id == book_id)
        .order_by(PositionHistory.id)
        .all()
    )
    kept: list[tuple[str, float]] = []
    for r in pos_rows:
        if r.p is None:
            continue
        p = max(0.0, min(float(r.p), 1.0))
        if r.device == "restore":
            kept = [(d, q) for d, q in kept if q <= p]
        kept.append((r.date, p))
    for pos_date, p in kept:
        day_progress[pos_date] = max(day_progress.get(pos_date, 0.0), p)

    # Forward-fill so the arc never dips on a day with reading-time-but-no-progress.
    # Every progress day up to a row's date counts, also one with no reading
    # time (a push made when the reader synced the next morning).
    progress_days = sorted(day_progress.items())
    running = 0.0
    k = 0
    for row in session_timeline:
        while k < len(progress_days) and progress_days[k][0] <= row["date"]:
            running = max(running, progress_days[k][1])
            k += 1
        row["progress_pct"] = round(running * 100, 1) if running > 0 else None

    # ── Where the reading time came from (web reader vs device) ───────────────
    if ps_seconds > 0:
        # Page-stat devices + additive sessions, so a mixed reader actually sees
        # the split (device-only rows used to hide the section). A live device
        # session that counts may carry the same device label as the page-stat
        # rows, so merge by label rather than listing it twice.
        merged: dict[str, list[int]] = {}
        for r in (
            db.query(
                func.coalesce(PageStat.device, "koreader").label("device"),
                func.coalesce(func.sum(PageStat.duration_seconds), 0).label("seconds"),
                func.count(func.distinct(day_ctx.epoch_day(PageStat.start_time))).label("units"),
            )
            .filter(PageStat.user_id == user_id, PageStat.book_id == book_id)
            .group_by("device")
            .all()
        ) + list(
            base.filter(counted_clause())
            .with_entities(
                func.coalesce(ReadingSession.device, "web-reader").label("device"),
                func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("seconds"),
                func.count(ReadingSession.id).label("units"),
            )
            .group_by("device")
            .all()
        ):
            e = merged.setdefault(r.device, [0, 0])
            e[0] += int(r.seconds or 0); e[1] += int(r.units or 0)
        src_rows = [_SrcRow(d, v[0], v[1]) for d, v in merged.items()]
    else:
        src_rows = (
            base.with_entities(
                func.coalesce(ReadingSession.device, "web-reader").label("device"),
                func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("seconds"),
                func.count(ReadingSession.id).label("units"),
            )
            .group_by("device")
            .all()
        )
    by_source = [
        {"device": r.device, "seconds": int(r.seconds), "sessions": int(r.units)}
        for r in sorted(src_rows, key=lambda r: -int(r.seconds))
        if int(r.seconds) > 0
    ]

    # ── Reading momentum: last 7 days vs the 7 before ─────────────────────────
    # "Today" is the user's current reading day, matching the timeline buckets.
    today = day_ctx.today()
    recent_seconds = prior_seconds = 0
    for row in session_timeline:
        try:
            d = datetime.strptime(row["date"], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            continue
        delta_days = (today - d).days
        if 0 <= delta_days < 7:
            recent_seconds += row["seconds"]
        elif 7 <= delta_days < 14:
            prior_seconds += row["seconds"]
    momentum: Optional[dict] = None
    if recent_seconds or prior_seconds:
        if recent_seconds > prior_seconds:
            direction = "up"
        elif recent_seconds < prior_seconds:
            direction = "down"
        else:
            direction = "flat"
        momentum = {
            "recent_seconds": recent_seconds,
            "prior_seconds": prior_seconds,
            # None = no prior-week baseline to compare against.
            "delta_pct": (
                round((recent_seconds - prior_seconds) / prior_seconds * 100)
                if prior_seconds > 0
                else None
            ),
            "direction": direction,
        }

    # ── Finished date (when the book was marked read) ─────────────────────────
    # Prefer the explicit finished_at; updated_at also moves on rating/review/
    # CFI writes, so it only serves as a legacy fallback for pre-column rows.
    finished_at: Optional[str] = None
    if status_row and status_row.status == "read":
        ts = finished_date(status_row)
        if ts:
            finished_at = ts.isoformat() + "Z"

    # ── Progress = how far through the book ──────────────────────────────────
    # Best available evidence of position: the synced reading position OR the
    # furthest position reached (per-row page/total_pages fraction — robust to
    # pagination changes). Page-stats are *coverage*, so use the furthest
    # position, never the distinct-page count (which trails position when pages
    # are skimmed). max() handles both directions: a synced position ahead of
    # the dwell history (you skimmed/jumped), and a stale-low position behind
    # pages you've since read. A finished book is always 100%.
    page_progress = ps_position
    if book_status == "read":
        progress = 1.0
    else:
        candidates = [p for p in (progress, page_progress) if p and p > 0]
        if candidates:
            progress = min(max(candidates), 1.0)

    # ── Estimated time to finish ─────────────────────────────────────────────
    estimated_finish_seconds: Optional[int] = None
    if (
        progress is not None
        and 0 < progress < 1
        and total_seconds > 0
    ):
        # T/p*(1-p): at current pace, how many more seconds remain?
        estimated_finish_seconds = round(total_seconds / progress * (1 - progress))

    # ── Estimated finish *date* ──────────────────────────────────────────────
    # Turns the time left into a calendar date using how much you've actually
    # read this book per day lately (zero days included, so reading every
    # other day halves the rate). Window: the last 14 reading days, or since
    # you started if that's more recent. No reading in the window = paused,
    # so no date rather than a meaningless one years out.
    estimated_finish_date: Optional[str] = None
    if estimated_finish_seconds:
        first_day: Optional[date] = None
        window_secs = 0
        for row in session_timeline:
            try:
                d = date.fromisoformat(row["date"])
            except (ValueError, TypeError):
                continue
            first_day = d if first_day is None else min(first_day, d)
            if 0 <= (today - d).days < FINISH_RATE_WINDOW_DAYS:
                window_secs += row["seconds"]
        if first_day is not None and window_secs > 0:
            window_days = max(1, min(FINISH_RATE_WINDOW_DAYS, (today - first_day).days + 1))
            days_left = max(1, math.ceil(estimated_finish_seconds / (window_secs / window_days)))
            if days_left <= 365:
                estimated_finish_date = (today + timedelta(days=days_left)).isoformat()

    return {
        "total_seconds": total_seconds,
        "sessions": sessions,
        "pages_turned": pages_turned,
        "avg_session_seconds": avg_session_seconds,
        "pace_pages_per_min": pace_pages_per_min,
        "first_read": first_read,
        "last_read": last_read,
        "finished_at": finished_at,
        "progress": progress,
        "status": book_status,
        "session_timeline": session_timeline,
        "by_source": by_source,
        "momentum": momentum,
        "estimated_finish_seconds": estimated_finish_seconds,
        "estimated_finish_date": estimated_finish_date,
        "hour_seconds": hour_seconds,
        "longest_session_seconds": longest_session_seconds,
    }


def _session_spans(query) -> list[tuple[int, int]]:
    """(start epoch seconds, duration seconds) of each ReadingSession in ``query``."""
    out: list[tuple[int, int]] = []
    for started, dur in query.with_entities(ReadingSession.started_at, ReadingSession.duration_seconds).all():
        if started is None:
            continue
        out.append((int(started.replace(tzinfo=timezone.utc).timestamp()), int(dur or 0)))
    return out


def _hour_seconds(spans: list[tuple[int, int]], day_ctx: DayCtx) -> list[int]:
    """Seconds per local hour of day (0-23) over the given sittings; one that
    crosses an hour boundary is split across the hours it covers."""
    hours = [0] * 24
    spans = sorted(s for s in spans if s[1] > 0)
    if not spans:
        return hours
    local = day_ctx.shifted_epochs([s for s, _d in spans], rollover=False)
    for start, (_s, dur) in zip(local, spans):
        t, left = start, dur
        while left > 0:
            into = t % 3600
            take = min(left, 3600 - into)
            hours[(t // 3600) % 24] += take
            t += take
            left -= take
    return hours


# ── Per-book reading intensity (imported KOReader page-stats) ─────────────────

def compute_book_chapter_times(
    db: Session,
    *,
    user_id: int,
    book_id: int,
) -> Optional[list[dict]]:
    """Time spent per chapter for one book: KOReader page-stat dwell mapped
    into the book's TOC chapter boundaries.

    Chapters store device-independent fraction boundaries (see BookChapter);
    each dwell row maps to a fraction via its own pagination
    (``(page - 0.5) / total_pages``, mid-page so boundary pages land in the
    chapter they mostly belong to). Returns None when the book has no chapter
    map or the user has no page-stats for it — the caller hides the section.
    """
    from backend.models.book import BookChapter
    from backend.models.ko_stats import PageStat

    chapters = (
        db.query(BookChapter)
        .filter(BookChapter.book_id == book_id)
        .order_by(BookChapter.idx.asc())
        .all()
    )
    if not chapters:
        return None

    rows = (
        db.query(PageStat.page, PageStat.total_pages, PageStat.duration_seconds,
                 PageStat.start_time)
        .filter(
            PageStat.user_id == user_id,
            PageStat.book_id == book_id,
            PageStat.total_pages > 0,
        )
        .all()
    )
    if not rows:
        return None

    starts = [c.start_fraction for c in chapters]
    seconds = [0] * len(chapters)
    stamps: list[list[tuple[int, int]]] = [[] for _ in chapters]  # (ts, dur)
    for page, total_pages, dur, start_time in rows:
        if not total_pages or total_pages <= 0:
            continue
        frac = (page - 0.5) / total_pages
        frac = min(max(frac, 0.0), 0.999999)
        # bisect into the chapter whose start is the last one ≤ frac. Dwell
        # before the first chapter (cover/front matter) folds into chapter 0.
        i = bisect_right(starts, frac) - 1
        if i < 0:
            i = 0
        d = int(dur or 0)
        seconds[i] += d
        ts = int(start_time or 0)
        if ts:
            stamps[i].append((ts, d))

    if not any(seconds):
        return None

    # WHEN a chapter was read: cluster its dwells into sittings with the same
    # 30-minute-gap rule the session clustering uses. A chapter read across two
    # evenings must be two sittings — a naive min–max range would render as a
    # 28-hour "session".
    GAP = 1800

    def sittings_of(items: list[tuple[int, int]]) -> list[dict]:
        if not items:
            return []
        items.sort()
        out: list[dict] = []
        start, end = items[0][0], items[0][0] + items[0][1]
        for ts, d in items[1:]:
            if ts - end > GAP:
                out.append({"start_ts": start, "end_ts": end})
                start = ts
            end = max(end, ts + d)
        out.append({"start_ts": start, "end_ts": end})
        return out

    return [
        {
            "idx": c.idx,
            "title": c.title,
            "start_fraction": c.start_fraction,
            "end_fraction": c.end_fraction,
            "seconds": seconds[i],
            "sittings": sittings_of(stamps[i]),
        }
        for i, c in enumerate(chapters)
    ]


# A bin of the intensity curve is cut into this many slices to tell a stretch
# that was read again from one that was only read across two days.
REREAD_SLICES = 10


def _reread_bins(slice_days: dict[int, set], bins: int) -> int:
    """How many bins were read again on a later day.

    A book read straight through over several evenings touches most bins on
    one day only, but the bin an evening ends in is touched on two: the page
    the reader stopped on, and often a page or two before it to find the way
    back in. That is not a re-read. A bin counts when more than half of the
    slices that were read at all were read on two or more days, and at least
    two of them were."""
    count = 0
    for b in range(bins):
        read = [slice_days[s] for s in range(b * REREAD_SLICES, (b + 1) * REREAD_SLICES) if s in slice_days]
        twice = sum(1 for days in read if len(days) > 1)
        if twice >= 2 and twice * 2 > len(read):
            count += 1
    return count


def compute_book_page_intensity(
    db: Session,
    *,
    user_id: int,
    book_id: int,
    bins: int = 50,
    tz_offset: int = 0,
    tz_name: str | None = None,
) -> Optional[dict]:
    """Per-page reading intensity for one book, from imported KOReader page-stats.

    Returns None when the user has no page-stats for this book (e.g. it was only
    ever read in the web reader) — the caller hides the section in that case.

    KOReader re-paginates whenever font/margins change, so a row's absolute page
    number is only meaningful against its own ``total_pages``. We map each dwell
    row to a fraction-of-book (``page / total_pages``) and bucket into ``bins``
    slots — pagination-robust, and exactly the "where did the time go across the
    book" curve we want. Distinct pages read (against the latest pagination) gives
    an honest "X of Y pages" denominator without needing an intrinsic page count.
    """
    from backend.models.ko_stats import PageStat

    rows = (
        db.query(
            PageStat.page,
            PageStat.total_pages,
            PageStat.duration_seconds,
            PageStat.start_time,
        )
        .filter(
            PageStat.user_id == user_id,
            PageStat.book_id == book_id,
            PageStat.total_pages > 0,
        )
        .all()
    )
    if not rows:
        return None

    curve = [0] * bins
    # Reading days per slice of a bin (REREAD_SLICES to a bin), for the re-read count.
    slice_days: dict[int, set] = defaultdict(set)
    day_ctx = DayCtx(tz_offset, tz_name)
    total_seconds = 0
    # "Latest" pagination = the most recent row's total_pages. NOT max():
    # reopening a finished 250-page book once at a 1571-page pagination must
    # not turn it into "250 of 1571 pages".
    latest_total_pages = 0
    latest_start = -1
    page_pairs: set[tuple[int, int]] = set()

    for page, total_pages, dur, start_time in rows:
        if not total_pages or total_pages <= 0:
            continue
        frac = (page - 1) / total_pages          # page is 1-based
        frac = min(max(frac, 0.0), 0.99999)
        b = min(int(frac * bins), bins - 1)
        dur = int(dur or 0)
        curve[b] += dur
        total_seconds += dur
        page_pairs.add((int(page), int(total_pages)))
        if int(start_time or 0) >= latest_start:
            latest_start = int(start_time or 0)
            latest_total_pages = int(total_pages)
        slice_days[min(int(frac * bins * REREAD_SLICES), bins * REREAD_SLICES - 1)].add(
            day_ctx.py_day(int(start_time)).toordinal() if start_time else 0)

    # Coverage as a fraction-space interval union — pagination-robust — then
    # expressed against the latest pagination for the "X of Y pages" line.
    covered = _covered_fraction(page_pairs)
    pages_read = round(covered * latest_total_pages) if latest_total_pages else 0
    pct_read = min(round(covered * 100, 1), 100.0) if latest_total_pages else 0.0
    reread_bins = _reread_bins(slice_days, bins)

    return {
        "bins": bins,
        "curve": curve,                 # seconds of dwell per fraction-bin (0..bins-1)
        "total_seconds": total_seconds,
        "total_pages": latest_total_pages,
        "pages_read": pages_read,
        "pct_read": pct_read,           # distinct pages read ÷ total (capped 100)
        "reread_bins": reread_bins,     # bins mostly read again on a later day
    }


# ── Admin aggregate — all users, one book ────────────────────────────────────

def compute_book_aggregate_stats(
    db: Session,
    *,
    book_id: int,
) -> dict:
    """Return library-wide reading statistics for one book (all users combined).

    Reconciled per user the same way the per-book/per-user stats are: imported
    KOReader page-stats win over live sessions for a given reader, so a book read
    only on the device still counts here (was previously shown as 0).

    ``total_sessions`` counts *reading days* for both sources — page-stats have
    no natural session, and mixing raw session counts with day counts made the
    labelled sum lie for mixed-reader books.

    Returns a dict with keys:
      total_seconds, total_sessions, distinct_readers
    """
    from backend.models.ko_stats import PageStat

    # Per-user live-session totals (seconds, distinct reading days).
    sess_by_user = {
        uid: (int(secs or 0), int(cnt or 0))
        for uid, secs, cnt in (
            db.query(
                ReadingSession.user_id,
                func.coalesce(func.sum(ReadingSession.duration_seconds), 0),
                func.count(func.distinct(func.date(ReadingSession.started_at))),
            )
            .filter(ReadingSession.book_id == book_id)
            .group_by(ReadingSession.user_id)
            .all()
        )
    }
    # Per-user page-stat totals (seconds, distinct reading days = "sessions").
    # UTC days on purpose: this aggregates across ALL readers, so there is no
    # single viewer timezone to bucket by — and only the day *count* is used.
    ps_by_user = {
        uid: (int(secs or 0), int(days or 0))
        for uid, secs, days in (
            db.query(
                PageStat.user_id,
                func.coalesce(func.sum(PageStat.duration_seconds), 0),
                func.count(func.distinct(func.cast(PageStat.start_time / 86400, Integer))),
            )
            .filter(PageStat.book_id == book_id)
            .group_by(PageStat.user_id)
            .all()
        )
    }

    total_seconds = 0
    total_sessions = 0
    readers = 0
    for uid in set(sess_by_user) | set(ps_by_user):
        # Page-stats win for this reader when they have any.
        if uid in ps_by_user and ps_by_user[uid][0] > 0:
            secs, units = ps_by_user[uid]
        else:
            secs, units = sess_by_user.get(uid, (0, 0))
        if secs > 0 or units > 0:
            total_seconds += secs
            total_sessions += units
            readers += 1

    return {
        "total_seconds": total_seconds,
        "total_sessions": total_sessions,
        "distinct_readers": readers,
    }


# ── Per-series, per-user ──────────────────────────────────────────────────────

def compute_series_reading_stats(
    db: Session,
    *,
    user: "User",  # type: ignore[name-defined]
    series_name: str,
) -> dict:
    """Return the current user's reading statistics across all visible books in a series.

    Returns a dict with keys:
      total_seconds, sessions, pages_turned,
      books_total, books_finished, books_in_progress, books_with_sessions,
      completion_pct, avg_volume_seconds, estimated_remaining_seconds,
      longest_volume, first_read, last_read, per_volume
    """
    from backend.core.permissions import book_visibility_filter

    # ── Visible books in this series ────────────────────────────────────────
    visibility = book_visibility_filter(db, user)
    books_q = (
        db.query(Book)
        .filter(
            Book.series == series_name,
            Book.status == "active",
        )
    )
    if visibility is not True:
        books_q = books_q.filter(visibility)

    visible_books = books_q.order_by(Book.series_index).all()
    book_ids = [b.id for b in visible_books]
    books_total = len(book_ids)

    if books_total == 0:
        return _empty_series_stats()

    # ── UserBookStatus for visible books ────────────────────────────────────
    status_rows = (
        db.query(UserBookStatus)
        .filter(
            UserBookStatus.user_id == user.id,
            UserBookStatus.book_id.in_(book_ids),
        )
        .all()
    )
    status_by_book: dict[int, str] = {r.book_id: r.status for r in status_rows}
    books_finished = sum(1 for bid in book_ids if status_by_book.get(bid) == "read")
    books_in_progress = sum(1 for bid in book_ids if status_by_book.get(bid) == "reading")

    # ── Aggregate reading sessions ───────────────────────────────────────────
    # A counter-attributed session that imported page-stats supersede gives
    # its pages back to the counter (reader_pages below counts them again),
    # so it adds none here. Other sessions keep their pages as before.
    from sqlalchemy import and_
    from backend.services.reconciled_reading import superseded_clause
    session_pages = case(
        (and_(ReadingSession.pages_attributed.is_(True), superseded_clause()), 0),
        else_=ReadingSession.pages_turned,
    )
    agg = (
        db.query(ReadingSession)
        .filter(
            ReadingSession.user_id == user.id,
            ReadingSession.book_id.in_(book_ids),
        )
        .with_entities(
            func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("total_seconds"),
            func.count(ReadingSession.id).label("sessions"),
            func.coalesce(func.sum(session_pages), 0).label("pages_turned"),
            func.min(ReadingSession.started_at).label("first_read"),
            func.max(
                func.coalesce(ReadingSession.ended_at, ReadingSession.started_at)
            ).label("last_read"),
        )
        .first()
    )

    total_seconds: int = int(agg.total_seconds) if agg and agg.total_seconds else 0
    sessions: int = int(agg.sessions) if agg and agg.sessions else 0
    pages_turned: int = int(agg.pages_turned) if agg and agg.pages_turned else 0

    # ── Pages a KOSync reader counted itself (CrossInk per-book snapshots) ───
    # The counter's rest past what sessions already carry (attributed growth),
    # so nothing is counted twice. Lifetime totals with no dates; the series
    # shows no pace, so only the page total takes them.
    from backend.services.kosync_stats import reader_pages
    pages_turned += sum(r.pages for r in reader_pages(db, user.id, book_ids).values())

    first_read: Optional[str] = (
        agg.first_read.isoformat() + "Z" if agg and agg.first_read else None
    )
    last_read: Optional[str] = (
        agg.last_read.isoformat() + "Z" if agg and agg.last_read else None
    )

    # ── Per-volume seconds ───────────────────────────────────────────────────
    vol_agg_rows = (
        db.query(ReadingSession)
        .filter(
            ReadingSession.user_id == user.id,
            ReadingSession.book_id.in_(book_ids),
        )
        .with_entities(
            ReadingSession.book_id.label("book_id"),
            func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("seconds"),
        )
        .group_by(ReadingSession.book_id)
        .all()
    )
    seconds_by_book: dict[int, int] = {r.book_id: int(r.seconds) for r in vol_agg_rows}
    books_with_sessions = len(seconds_by_book)

    # ── avg_volume_seconds: mean time per FINISHED volume ───────────────────
    finished_seconds = [
        seconds_by_book.get(bid, 0)
        for bid in book_ids
        if status_by_book.get(bid) == "read"
    ]
    if finished_seconds:
        avg_volume_seconds: int = sum(finished_seconds) // len(finished_seconds)
    elif books_with_sessions > 0:
        avg_volume_seconds = total_seconds // books_with_sessions
    else:
        avg_volume_seconds = 0

    # ── estimated_remaining_seconds ─────────────────────────────────────────
    unfinished_count = books_total - books_finished
    if books_finished > 0 and avg_volume_seconds > 0:
        # Use avg of finished volumes as estimate per remaining volume
        finished_avg = sum(finished_seconds) // len(finished_seconds)
        estimated_remaining_seconds: Optional[int] = finished_avg * unfinished_count
    else:
        estimated_remaining_seconds = None

    # ── longest_volume ───────────────────────────────────────────────────────
    longest_volume: Optional[dict] = None
    if seconds_by_book:
        best_bid = max(seconds_by_book, key=seconds_by_book.__getitem__)
        best_book = next((b for b in visible_books if b.id == best_bid), None)
        if best_book:
            longest_volume = {
                "book_id": best_book.id,
                "title": best_book.title,
                "series_index": best_book.series_index,
                "seconds": seconds_by_book[best_bid],
            }

    # ── completion_pct ───────────────────────────────────────────────────────
    completion_pct = round(books_finished / books_total * 100, 1) if books_total > 0 else 0.0

    # ── per_volume list ──────────────────────────────────────────────────────
    per_volume = [
        {
            "book_id": b.id,
            "series_index": b.series_index,
            "title": b.title,
            "seconds": seconds_by_book.get(b.id, 0),
            "status": status_by_book.get(b.id, "unread"),
        }
        for b in visible_books
    ]

    return {
        "total_seconds": total_seconds,
        "sessions": sessions,
        "pages_turned": pages_turned,
        "books_total": books_total,
        "books_finished": books_finished,
        "books_in_progress": books_in_progress,
        "books_with_sessions": books_with_sessions,
        "completion_pct": completion_pct,
        "avg_volume_seconds": avg_volume_seconds,
        "estimated_remaining_seconds": estimated_remaining_seconds,
        "longest_volume": longest_volume,
        "first_read": first_read,
        "last_read": last_read,
        "per_volume": per_volume,
    }


def _empty_series_stats() -> dict:
    return {
        "total_seconds": 0,
        "sessions": 0,
        "pages_turned": 0,
        "books_total": 0,
        "books_finished": 0,
        "books_in_progress": 0,
        "books_with_sessions": 0,
        "completion_pct": 0.0,
        "avg_volume_seconds": 0,
        "estimated_remaining_seconds": None,
        "longest_volume": None,
        "first_read": None,
        "last_read": None,
        "per_volume": [],
    }


# ── Admin aggregate — all users, one series ───────────────────────────────────

def compute_series_aggregate_stats(
    db: Session,
    *,
    series_name: str,
) -> dict:
    """Return library-wide reading statistics for a series (all users combined).

    Returns a dict with keys:
      total_seconds, total_sessions, distinct_readers
    """
    # Collect all book ids in this series (any status — admin sees everything)
    book_ids = [
        row[0]
        for row in db.query(Book.id).filter(
            Book.series == series_name,
            Book.status == "active",
        ).all()
    ]

    if not book_ids:
        return {"total_seconds": 0, "total_sessions": 0, "distinct_readers": 0}

    agg = (
        db.query(ReadingSession)
        .filter(ReadingSession.book_id.in_(book_ids))
        .with_entities(
            func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("total_seconds"),
            func.count(ReadingSession.id).label("total_sessions"),
            func.count(func.distinct(ReadingSession.user_id)).label("distinct_readers"),
        )
        .first()
    )

    return {
        "total_seconds": int(agg.total_seconds) if agg and agg.total_seconds else 0,
        "total_sessions": int(agg.total_sessions) if agg and agg.total_sessions else 0,
        "distinct_readers": int(agg.distinct_readers) if agg and agg.distinct_readers else 0,
    }
