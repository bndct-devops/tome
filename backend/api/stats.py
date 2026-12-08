"""Personal reading statistics endpoint. TomeSync data only."""
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy import func, case, false, or_
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.core.database import get_db
from backend.core.permissions import book_visibility_filter
from backend.core.security import get_current_user
from backend.models.user import User
from backend.models.user_dashboard import UserDashboard
from backend.models.ko_stats import PageStat
from backend.models.tome_sync import Annotation, ReadingSession, TomeSyncPosition
from backend.models.book import READING_STATUSES, Book, BookFile
from backend.models.user_book_status import UserBookStatus
from backend.models.user_series_rating import UserSeriesRating
from backend.models.library import BookType
from backend.services.streaks import reconciled_streak_summary
from backend.services.reading_day import ROLLOVER_HOURS, DayCtx, clamp_offset
from backend.services import reconciled_reading as rr
from backend.services.reading_stats import finished_date, finished_date_expr
from backend.services.audit import audit
from backend.services.session_hygiene import is_suspect, median_secs_per_page, suggested_seconds

router = APIRouter(tags=["stats"])


def _date_range(days: int) -> Optional[datetime]:
    if days <= 0:
        return None
    return datetime.utcnow() - timedelta(days=days)



def _resolve_range(days: int, start: Optional[str], end: Optional[str], tz_offset: int):
    """(cutoff, range_end, fill_start_local, fill_end_local) for a stats range.

    An explicit `start` switches to a custom date range and overrides `days`.
    Dates are local; convert to UTC for filtering (UTC = local + tz_offset) but
    keep the local dates for the daily-fill window, since the daily rows are
    bucketed by local date. `range_end` is the exclusive upper bound in UTC.
    """
    tz_offset = clamp_offset(tz_offset)
    range_end: Optional[datetime] = None
    fill_start_local = None
    fill_end_local = None
    if start:
        try:
            sdate = datetime.strptime(start, "%Y-%m-%d")
            # Reading day D spans local D 04:00 → D+1 04:00 (the 4h rollover), so
            # the UTC filter bounds shift by the rollover too — otherwise a 1am
            # session inside the range's last day would be filtered out of it.
            cutoff = sdate + timedelta(minutes=tz_offset, hours=ROLLOVER_HOURS)
            fill_start_local = sdate.date()
        except ValueError:
            cutoff = _date_range(days)
        else:
            if end:
                try:
                    edate = datetime.strptime(end, "%Y-%m-%d")
                    range_end = edate + timedelta(days=1) + timedelta(minutes=tz_offset, hours=ROLLOVER_HOURS)
                    fill_end_local = edate.date()
                except ValueError:
                    range_end = None
    else:
        cutoff = _date_range(days)
    return cutoff, range_end, fill_start_local, fill_end_local


def _book_progress(synced, page_pct: float) -> float:
    """How far through a book is, 0-100: the best of the synced position
    (stored 0-1 or 0-100) and the furthest page reached in imported page-stats.
    The Stats page and the completion estimates both use this, so one book
    shows one percentage everywhere."""
    p = synced or 0.0
    p = p * 100 if p <= 1.0 else p
    return round(min(max(p, page_pct or 0.0), 100.0), 1)


def _page_progress(db: Session, user_id: int, book_ids: list[int]) -> dict[int, float]:
    """book_id -> furthest position in imported page-stats, as a percentage."""
    if not book_ids:
        return {}
    rows = (
        db.query(PageStat.book_id, func.max(PageStat.page * 1.0 / PageStat.total_pages))
        .filter(PageStat.user_id == user_id, PageStat.book_id.in_(book_ids), PageStat.total_pages > 0)
        .group_by(PageStat.book_id)
        .all()
    )
    return {bid: min(float(frac or 0.0), 1.0) * 100 for bid, frac in rows}


def _series_next(db: Session, user: User, names: list[str]) -> dict[str, dict]:
    """Per series: the next volume after the highest one read or being read.

    ``next_index`` is that highest index plus one; ``next_book_id`` is the active
    book holding it, or None when the library does not have it. Series without
    numbered volumes get no next index."""
    if not names:
        return {}
    rows = (
        db.query(Book.id, Book.series, Book.series_index, UserBookStatus.status)
        .outerjoin(UserBookStatus, (UserBookStatus.book_id == Book.id) & (UserBookStatus.user_id == user.id))
        .filter(Book.series.in_(names), Book.status == "active", book_visibility_filter(db, user))
        .all()
    )
    top: dict[str, float] = {}
    by_index: dict[tuple[str, float], int] = {}
    for bid, series, idx, status in rows:
        if idx is None:
            continue
        by_index.setdefault((series, float(idx)), bid)
        if status in ("read", "reading"):
            top[series] = max(top.get(series, idx), idx)
    out = {}
    for series, idx in top.items():
        nxt = float(int(idx) + 1)
        out[series] = {"next_index": nxt, "next_book_id": by_index.get((series, nxt))}
    return out

def _last_months(ref, n: int) -> list[date]:
    """First days of the last ``n`` calendar months ending with ``ref``'s
    month, oldest first. Real months: stepping back 30 days from the 31st
    lands twice in one month and skips February."""
    y, m = ref.year, ref.month
    out: list[date] = []
    for _ in range(n):
        out.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    out.reverse()
    return out


def _fill_daily(rows: list, start_date, end_date) -> list[dict]:
    """Fill gaps so every day in [start_date, end_date] has an entry."""
    row_map: dict[str, dict] = {r.date: {"seconds": r.seconds or 0, "sessions": r.sessions or 0, "pages": r.pages or 0} for r in rows}
    return _fill_daily_map(row_map, start_date, end_date)


def _fill_daily_map(day_map: dict, start_date, end_date) -> list[dict]:
    """Fill gaps from a {day_str: dict_or_(secs,sessions,pages)} map."""
    result = []
    d = start_date
    while d <= end_date:
        key = d.isoformat()
        v = day_map.get(key)
        if v is None:
            entry = {"seconds": 0, "sessions": 0, "pages": 0}
        elif isinstance(v, dict):
            entry = {"seconds": v.get("seconds", 0), "sessions": v.get("sessions", 0), "pages": v.get("pages", 0)}
        else:  # tuple (seconds, sessions, pages)
            entry = {"seconds": v[0], "sessions": v[1], "pages": v[2]}
        result.append({"date": key, **entry})
        d += timedelta(days=1)
    return result


def _memoized_db(db: Session = Depends(get_db)):
    """The stats answer asks for the same gap-clustered sessions up to ten
    times. Turn on ``reconciled_reading``'s per-session memo for this request
    only: nothing here writes, and the memo is gone before the next request
    (tests share one session across requests, so it must not linger)."""
    db.info["rr_clusters"] = {}
    try:
        yield db
    finally:
        db.info.pop("rr_clusters", None)


@router.get("/stats")
def get_stats(
    days: int = Query(30, ge=0),
    start: Optional[str] = Query(None, description="Custom range start (YYYY-MM-DD, local). Overrides `days`."),
    end: Optional[str] = Query(None, description="Custom range end (YYYY-MM-DD, local, inclusive)."),
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: Optional[str] = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    now = datetime.utcnow()
    # Day-identity bucketing goes through the canonical DayCtx (local day + 4h
    # rollover, DST-correct per row when the client sends its IANA timezone —
    # see backend/services/reading_day.py) so daily charts, the heatmap and
    # re-read detection agree with the streak. Hour-of-day display picks the
    # no-rollover variant inside rr.hour_dow.
    day_ctx = DayCtx(tz_offset, tz)

    # Range resolution: an explicit `start` switches to a custom date range and
    # overrides `days` (see _resolve_range).
    cutoff, range_end, fill_start_local, fill_end_local = _resolve_range(days, start, end, tz_offset)

    # Effective span (days) for period-comparison + year-summary gating.
    if cutoff is not None:
        effective_days = max(1, ((range_end or now) - cutoff).days)
    else:
        effective_days = 0  # all-time

    # Inclusive fill window for the daily chart. "Today" is the user's current
    # reading day (4h rollover), which at 00:00–04:00 local is still yesterday.
    fill_start = fill_start_local or (cutoff or (now - timedelta(days=365))).date()
    fill_end = fill_end_local or day_ctx.today()

    # Base query filtered to this user (still used by session-level tiles: pace, timeline,
    # pace-by-format — page-stats have no natural "sessions" so those stay session-sourced).
    base = db.query(ReadingSession).filter(ReadingSession.user_id == current_user.id)
    if cutoff:
        base = base.filter(ReadingSession.started_at >= cutoff)
    if range_end:
        base = base.filter(ReadingSession.started_at < range_end)

    # Books whose time comes from imported KOReader page-stats (those win; their live
    # sessions are excluded to avoid double-counting). Empty -> identical to session-only.
    covered = rr.covered_book_ids(db, current_user.id)
    if covered:
        # This answer reads every page-stat row (streaks, lifetime): read them once, up front.
        rr._page_rows(db, current_user.id, None)

    total_seconds, total_sessions, pages_turned = rr.totals(
        db, current_user.id, day_ctx, covered, cutoff, range_end
    )

    avg_session = int(total_seconds / total_sessions) if total_sessions > 0 else 0

    # Books finished (within range)
    finished_query = db.query(UserBookStatus).filter(
        UserBookStatus.user_id == current_user.id,
        UserBookStatus.status == "read",
    )
    finished_on = finished_date_expr()
    if cutoff:
        finished_query = finished_query.filter(finished_on >= cutoff)
    if range_end:
        finished_query = finished_query.filter(finished_on < range_end)
    books_finished_count = finished_query.count()

    # Streaks (all time, local-day with 4h rollover). Reconciled: page-stat days count too.
    streaks = reconciled_streak_summary(db, current_user.id, tz_offset, covered, tz_name=tz,
                                        week_start=getattr(current_user, "week_start", None) or "monday")
    current_streak, longest_streak = streaks.current_days, streaks.longest_days

    # Daily aggregation (for selected range) — reconciled (page-stats win per book).
    daily = _fill_daily_map(
        rr.daily_map(db, current_user.id, day_ctx, covered, cutoff, range_end),
        fill_start, fill_end,
    )

    # Heatmap daily — always last 365 days — reconciled.
    heatmap_cutoff = now - timedelta(days=365)
    heatmap_daily = _fill_daily_map(
        rr.daily_map(db, current_user.id, day_ctx, covered, heatmap_cutoff, None),
        heatmap_cutoff.date(), day_ctx.today(),
    )

    # Books finished list (for chart)
    finished_books = (
        finished_query
        .join(Book, Book.id == UserBookStatus.book_id)
        .with_entities(
            finished_on.label("finished_on"),
            Book.id,
            Book.title,
        )
        .order_by(finished_on)
        .all()
    )
    books_finished_list = [
        {"date": row.finished_on.date().isoformat(), "book_id": row.id, "title": row.title}
        for row in finished_books
    ]

    # Reconciled per-book reading time for the window (page-stats win per book), reused by
    # top-books, category, per-book table, and author-affinity below.
    win_book = rr.book_seconds(db, current_user.id, day_ctx, covered, cutoff, range_end)
    book_meta: dict[int, tuple] = {}
    if win_book:
        for bid, title, author, cover, label in (
            db.query(Book.id, Book.title, Book.author, Book.cover_path,
                     func.coalesce(BookType.label, "Uncategorized"))
            .outerjoin(BookType, BookType.id == Book.book_type_id)
            .filter(Book.id.in_(list(win_book.keys())))
        ):
            book_meta[bid] = (title, author, cover, label)

    def _bsorted():
        return sorted(win_book.items(), key=lambda kv: kv[1][0], reverse=True)

    # Top books by reading time
    top_books = [
        {"book_id": bid, "title": book_meta.get(bid, (None,))[0], "seconds": v[0], "sessions": v[1]}
        for bid, v in _bsorted()[:10]
    ]

    # By category — roll the reconciled per-book time up to book-type.
    _cat: dict[str, list[int]] = {}
    for bid, v in win_book.items():
        label = book_meta.get(bid, (None, None, None, "Uncategorized"))[3] or "Uncategorized"
        e = _cat.setdefault(label, [0, 0, 0])
        e[0] += v[0]; e[1] += v[1]; e[2] += 1
    by_category = [
        {"category": c, "seconds": e[0], "sessions": e[1], "book_count": e[2]}
        for c, e in sorted(_cat.items(), key=lambda kv: kv[1][0], reverse=True)
    ]

    # Reading pace — per session, pages/minute
    pace_rows = (
        base.filter(
            ReadingSession.duration_seconds > 60,
            ReadingSession.pages_turned > 0,
            ReadingSession.book_id.isnot(None),
        )
        .join(Book, Book.id == ReadingSession.book_id)
        .with_entities(
            ReadingSession.id,
            Book.title,
            ReadingSession.started_at,
            ReadingSession.duration_seconds,
            ReadingSession.pages_turned,
        )
        .order_by(ReadingSession.started_at.desc())
        .limit(30)
        .all()
    )
    reading_pace = [
        {
            "session_id": r.id,
            "title": r.title,
            "date": r.started_at.date().isoformat() if r.started_at else None,
            "pages_per_min": round(r.pages_turned / (r.duration_seconds / 60), 2) if r.duration_seconds else 0,
            "duration_seconds": r.duration_seconds,
            "pages_turned": r.pages_turned,
        }
        for r in pace_rows
    ]

    # Books in progress — currently reading with progress
    in_progress_rows = (
        db.query(UserBookStatus)
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.status == "reading",
        )
        .join(Book, Book.id == UserBookStatus.book_id)
        .outerjoin(TomeSyncPosition, (TomeSyncPosition.book_id == Book.id) & (TomeSyncPosition.user_id == current_user.id))
        .with_entities(
            Book.id,
            Book.title,
            Book.author,
            Book.cover_path,
            func.coalesce(TomeSyncPosition.percentage, UserBookStatus.progress_pct, 0.0).label("progress"),
            UserBookStatus.updated_at,
        )
        .order_by(UserBookStatus.updated_at.desc())
        .all()
    )
    page_pct = _page_progress(db, current_user.id, [r.id for r in in_progress_rows])
    books_in_progress = [
        {
            "book_id": r.id,
            "title": r.title,
            "author": r.author,
            "has_cover": bool(r.cover_path),
            "progress": _book_progress(r.progress, page_pct.get(r.id, 0.0)),
            "last_read": r.updated_at.isoformat() + "Z" if r.updated_at else None,
        }
        for r in in_progress_rows
    ]

    # Session timeline — recent sittings with start/end times for timeline view.
    # Reconciled like the session log: imported KOReader clusters ARE the device
    # sittings for covered books, so they're drawn and the superseded live
    # device sessions are excluded — a ribbon has no way to carry the list's
    # "not counted" label, and drawing both would paint the same reading twice.
    tl_base = base.filter(
        ReadingSession.started_at.isnot(None),
        ReadingSession.ended_at.isnot(None),
        ReadingSession.book_id.isnot(None),
    )
    if covered:
        tl_base = tl_base.filter(or_(
            ReadingSession.book_id.notin_(covered),
            rr.counted_clause(),
        ))
    timeline_rows = (
        tl_base
        .join(Book, Book.id == ReadingSession.book_id)
        .with_entities(
            ReadingSession.id,
            ReadingSession.started_at,
            ReadingSession.ended_at,
            ReadingSession.duration_seconds,
            Book.title,
        )
        .order_by(ReadingSession.started_at.desc())
        .limit(50)
        .all()
    )
    session_timeline = [
        {
            "id": r.id,
            "title": r.title,
            "started_at": r.started_at.isoformat() + "Z",
            "ended_at": r.ended_at.isoformat() + "Z",
            "duration_seconds": r.duration_seconds,
        }
        for r in timeline_rows
    ]
    if covered:
        def _tl_iso(epoch: int) -> str:
            return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat() + "Z"

        clusters = rr._cluster_rows(db, current_user.id, day_ctx, cutoff, range_end)
        clusters.sort(key=lambda c: -int(c.start))
        clusters = clusters[:50]
        cl_titles = dict(
            db.query(Book.id, Book.title)
            .filter(Book.id.in_({c.book_id for c in clusters}))
            .all()
        ) if clusters else {}
        session_timeline.extend(
            {
                "id": f"ps-{c.book_id}-{int(c.start)}",
                "title": cl_titles[c.book_id],
                "started_at": _tl_iso(int(c.start)),
                # last page's start — close enough for a ribbon span; the exact
                # end would need that page's dwell, which the aggregate drops.
                "ended_at": _tl_iso(int(c.last_start)),
                "duration_seconds": int(c.secs or 0),
            }
            for c in clusters
            if c.book_id in cl_titles  # deleted books: mirror the join above
        )
        # Fixed-width "YYYY-MM-DDTHH:MM:SSZ" strings sort correctly as text.
        session_timeline.sort(key=lambda e: e["started_at"], reverse=True)
        session_timeline = session_timeline[:50]

    # ── Period comparison ─────────────────────────────────────────────────────
    period_comparison = None
    if cutoff is not None:
        start_date = cutoff
        duration = (range_end or now) - cutoff
        prev_start = start_date - duration
        prev_seconds, prev_sessions, prev_pages = rr.totals(
            db, current_user.id, day_ctx, covered, prev_start, start_date
        )
        # The same counts the headline shows, for the window just before the range,
        # so the page can compare each figure without a second /stats request.
        prev_finished = (
            db.query(UserBookStatus)
            .filter(
                UserBookStatus.user_id == current_user.id,
                UserBookStatus.status == "read",
                finished_on >= prev_start,
                finished_on < start_date,
            )
            .count()
        )
        pct_change: Optional[float] = 0.0
        if prev_seconds > 0:
            pct_change = round(((total_seconds - prev_seconds) / prev_seconds) * 100, 1)
        elif total_seconds > 0:
            # Current period has data but previous has none — not a meaningful percentage
            pct_change = None
        period_comparison = {
            "current_seconds": total_seconds,
            "previous_seconds": int(prev_seconds),
            "pct_change": pct_change,
            "previous_sessions": int(prev_sessions),
            "previous_pages": int(prev_pages),
            "previous_books_finished": prev_finished,
        }

    # ── Year summary ──────────────────────────────────────────────────────────
    year_summary = None
    # A 1y range lands on 364 effective days (the cutoff is exclusive), so the
    # plain 365-day request counts as a year too.
    if cutoff is None or effective_days >= 365 or (not start and days >= 365):
        # Top genre from finished books
        top_genre: Optional[str] = None
        finished_book_ids = [row.id for row in finished_books]
        if finished_book_ids:
            genre_row = (
                db.query(
                    func.coalesce(BookType.label, "Uncategorized").label("genre"),
                    func.count(Book.id).label("cnt"),
                )
                .select_from(Book)
                .filter(Book.id.in_(finished_book_ids))
                .outerjoin(BookType, BookType.id == Book.book_type_id)
                .group_by(func.coalesce(BookType.label, "Uncategorized"))
                .order_by(func.count(Book.id).desc())
                .first()
            )
            if genre_row:
                top_genre = genre_row.genre

        # Most active month from daily data
        most_active_month: Optional[str] = None
        if daily:
            month_secs: dict[str, int] = {}
            for entry in daily:
                if entry["seconds"] > 0:
                    month_key = entry["date"][:7]  # e.g. "2024-03"
                    month_secs[month_key] = month_secs.get(month_key, 0) + entry["seconds"]
            if month_secs:
                best_month_key = max(month_secs, key=lambda k: month_secs[k])
                # Parse to month name: "2024-03" → "March"
                try:
                    most_active_month = datetime.strptime(best_month_key, "%Y-%m").strftime("%B")
                except ValueError:
                    most_active_month = None

        year_summary = {
            "books_finished": books_finished_count,
            "total_hours": round(total_seconds / 3600, 1),
            "top_genre": top_genre,
            "longest_streak_days": longest_streak,
            "total_sessions": total_sessions,
            "most_active_month": most_active_month,
        }

    # ── Per-book time breakdown (full list, no limit) — reconciled ───────────
    # For "all time" only, a book's pages also count what the user's KOSync
    # readers counted themselves (CrossInk per-book snapshots: lifetime totals
    # with no dates; its sessions carry no pages, so nothing is counted twice).
    # Any narrower range keeps session/page-stat pages only.
    reader_extra: dict[int, int] = {}
    if cutoff is None and range_end is None and win_book:
        from backend.services.kosync_stats import reader_pages
        reader_extra = {
            bid: extra.pages
            for bid, extra in reader_pages(db, current_user.id, list(win_book)).items()
        }
    per_book_time = [
        {
            "book_id": bid,
            "title": book_meta.get(bid, (None, None, None, None))[0],
            "author": book_meta.get(bid, (None, None, None, None))[1],
            "has_cover": bool(book_meta.get(bid, (None, None, None, None))[2]),
            "seconds": v[0],
            "sessions": v[1],
            "pages_turned": v[2] + reader_extra.get(bid, 0),
        }
        for bid, v in _bsorted()
    ]

    # ── Monthly comparison (last 12 months) ── reconciled ──────────────────
    month_cutoff = now - timedelta(days=365)
    _mm = rr.monthly_map(db, current_user.id, day_ctx, covered, month_cutoff)
    month_session_map: dict[str, dict] = {
        m: {"seconds": v[0], "sessions": v[1]} for m, v in _mm.items()
    }

    # Books finished per month
    month_finished_rows = (
        db.query(
            func.strftime('%Y-%m', day_ctx.dt_shifted(finished_date_expr())).label("month"),
            func.count(UserBookStatus.id).label("cnt"),
        )
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.status == "read",
            finished_date_expr() >= month_cutoff,
        )
        .group_by(func.strftime('%Y-%m', day_ctx.dt_shifted(finished_date_expr())))
        .all()
    )
    month_finished_map = {r.month: int(r.cnt) for r in month_finished_rows}

    # Build 12-month list
    monthly_comparison = []
    for d in _last_months(now, 12):
        month_key = d.strftime("%Y-%m")
        label = d.strftime("%b")
        sdata = month_session_map.get(month_key, {"seconds": 0, "sessions": 0})
        monthly_comparison.append({
            "month": month_key,
            "label": label,
            "books_finished": month_finished_map.get(month_key, 0),
            "reading_hours": round(sdata["seconds"] / 3600, 1),
            "sessions": sdata["sessions"],
            "reading_seconds": sdata["seconds"],
        })

    # ── Genre over time (last 12 months, stacked) ── reconciled ───────────
    # Reconciled per-(book, month) seconds, rolled up to book-type per month.
    _bm = rr.book_month_seconds(db, current_user.id, day_ctx, covered, month_cutoff)
    _genre_ids = {bid for (bid, _m) in _bm.keys()}
    _genre_cat: dict[int, str] = {}
    if _genre_ids:
        for bid, label in (
            db.query(Book.id, func.coalesce(BookType.label, "Uncategorized"))
            .outerjoin(BookType, BookType.id == Book.book_type_id)
            .filter(Book.id.in_(list(_genre_ids)))
        ):
            _genre_cat[bid] = label or "Uncategorized"
    genre_month_map: dict[str, dict[str, int]] = {}
    all_categories: set[str] = set()
    for (bid, m), secs in _bm.items():
        cat = _genre_cat.get(bid, "Uncategorized")
        genre_month_map.setdefault(m, {})
        genre_month_map[m][cat] = genre_month_map[m].get(cat, 0) + secs
        all_categories.add(cat)

    genre_over_time = []
    for d in _last_months(now, 12):
        month_key = d.strftime("%Y-%m")
        entry: dict[str, int | str] = {"month": month_key}
        cat_data = genre_month_map.get(month_key, {})
        for cat in sorted(all_categories):
            entry[cat] = cat_data.get(cat, 0)
        genre_over_time.append(entry)

    # ── Hour × day-of-week heatmap (168 cells) ── reconciled ─────────────────
    hour_dow_map = rr.hour_dow(db, current_user.id, day_ctx, covered, cutoff, range_end)
    hour_dow_heatmap = [
        {
            "dow": d,
            "hour": h,
            "seconds": hour_dow_map.get((d, h), (0, 0))[0],
            "sessions": hour_dow_map.get((d, h), (0, 0))[1],
        }
        for d in range(7) for h in range(24)
    ]

    # ── Series completion ─────────────────────────────────────────────────────
    series_rows = (
        db.query(
            Book.series.label("series"),
            func.count(Book.id).label("total"),
            func.sum(
                case((UserBookStatus.status == "read", 1), else_=0)
            ).label("read_count"),
            func.sum(
                case((UserBookStatus.status == "reading", 1), else_=0)
            ).label("reading_count"),
            func.min(Book.id).label("sample_book_id"),
        )
        .outerjoin(
            UserBookStatus,
            (UserBookStatus.book_id == Book.id)
            & (UserBookStatus.user_id == current_user.id),
        )
        .filter(
            Book.status == "active",
            book_visibility_filter(db, current_user),
            Book.series.isnot(None),
            Book.series != "",
        )
        .group_by(Book.series)
        .having(
            func.sum(case((UserBookStatus.status.in_(("read", "reading")), 1), else_=0)) > 0
        )
        .order_by(func.max(UserBookStatus.updated_at).desc().nullslast())
        .all()
    )
    series_next = _series_next(db, current_user, [r.series for r in series_rows])
    series_completion = [
        {
            "series": r.series,
            "total": int(r.total),
            "read": int(r.read_count or 0),
            "reading": int(r.reading_count or 0),
            "pct": round((int(r.read_count or 0) / int(r.total)) * 100, 1) if r.total else 0,
            "sample_book_id": r.sample_book_id,
            **series_next.get(r.series, {"next_index": None, "next_book_id": None}),
        }
        for r in series_rows
    ]

    # ── Author affinity ── reconciled: roll per-book time up to author ──────────
    finished_by_author = dict(
        db.query(Book.author, func.count(Book.id))
        .join(UserBookStatus, UserBookStatus.book_id == Book.id)
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.status == "read",
        )
        .group_by(Book.author)
        .all()
    )
    _auth: dict[str, list[int]] = {}
    for bid, v in win_book.items():
        author = (book_meta.get(bid, (None, None))[1] or "").strip()
        if not author:
            continue
        e = _auth.setdefault(author, [0, 0, 0])
        e[0] += v[0]; e[1] += v[1]; e[2] += 1
    author_affinity = [
        {
            "author": a,
            "seconds": e[0],
            "sessions": e[1],
            "book_count": e[2],
            "books_finished": int(finished_by_author.get(a, 0)),
        }
        for a, e in sorted(_auth.items(), key=lambda kv: kv[1][0], reverse=True)[:10]
    ]

    # ── Completion rate ───────────────────────────────────────────────────────
    touched_q = db.query(UserBookStatus).filter(
        UserBookStatus.user_id == current_user.id,
        UserBookStatus.status.in_(("reading", "read")),
    )
    started_count = touched_q.count()
    finished_count_all = db.query(UserBookStatus).filter(
        UserBookStatus.user_id == current_user.id,
        UserBookStatus.status == "read",
    ).count()
    completion_rate = {
        "started": started_count,
        "finished": finished_count_all,
        "pct": round((finished_count_all / started_count) * 100, 1) if started_count else 0.0,
    }

    completion_by_type_rows = (
        db.query(
            func.coalesce(BookType.label, "Uncategorized").label("category"),
            func.sum(case((UserBookStatus.status.in_(("reading", "read")), 1), else_=0)).label("started"),
            func.sum(case((UserBookStatus.status == "read", 1), else_=0)).label("finished"),
        )
        .select_from(UserBookStatus)
        .join(Book, Book.id == UserBookStatus.book_id)
        .outerjoin(BookType, BookType.id == Book.book_type_id)
        .filter(UserBookStatus.user_id == current_user.id)
        .group_by(func.coalesce(BookType.label, "Uncategorized"))
        .all()
    )
    completion_by_type = [
        {
            "category": r.category,
            "started": int(r.started or 0),
            "finished": int(r.finished or 0),
            "pct": round((int(r.finished or 0) / int(r.started or 0)) * 100, 1) if (r.started or 0) else 0.0,
        }
        for r in completion_by_type_rows
        if (r.started or 0) > 0
    ]

    # ── Pace by format ────────────────────────────────────────────────────────
    pace_format_rows = (
        base.filter(
            ReadingSession.duration_seconds > 60,
            ReadingSession.pages_turned > 0,
            ReadingSession.book_id.isnot(None),
        )
        .join(Book, Book.id == ReadingSession.book_id)
        .join(BookFile, BookFile.book_id == Book.id)
        .with_entities(
            BookFile.format.label("format"),
            func.coalesce(func.sum(ReadingSession.pages_turned), 0).label("pages"),
            func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("seconds"),
            func.count(ReadingSession.id).label("sessions"),
        )
        .group_by(BookFile.format)
        .all()
    )
    pace_by_format = [
        {
            "format": r.format,
            "pages_per_min": round((r.pages / (r.seconds / 60)), 2) if r.seconds else 0,
            "sessions": int(r.sessions),
            "pages": int(r.pages),
            "seconds": int(r.seconds),
        }
        for r in pace_format_rows
    ]

    # ── Library growth timeline (last 24 months) ──────────────────────────────
    growth_cutoff = now - timedelta(days=365 * 2)
    growth_rows = (
        db.query(
            func.strftime('%Y-%m', Book.added_at).label("month"),
            func.coalesce(BookType.label, "Uncategorized").label("category"),
            func.count(Book.id).label("added"),
        )
        .outerjoin(BookType, BookType.id == Book.book_type_id)
        .filter(
            Book.status == "active",
            Book.added_at >= growth_cutoff,
            book_visibility_filter(db, current_user),
        )
        .group_by(func.strftime('%Y-%m', Book.added_at), func.coalesce(BookType.label, "Uncategorized"))
        .order_by("month")
        .all()
    )

    monthly_added: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    all_growth_cats: set[str] = set()
    for r in growth_rows:
        monthly_added[r.month][r.category] += int(r.added)
        all_growth_cats.add(r.category)

    library_growth: list[dict] = []
    running_total: dict[str, int] = {c: 0 for c in all_growth_cats}
    for d in _last_months(now, 24):
        month_key = d.strftime("%Y-%m")
        for cat, added in monthly_added.get(month_key, {}).items():
            running_total[cat] += added
        entry: dict = {"month": month_key, "total": sum(running_total.values())}
        for cat in sorted(all_growth_cats):
            entry[cat] = running_total[cat]
        library_growth.append(entry)

    # ── Ratings / taste (all-time, independent of the date window) ─────────────
    # Your taste isn't a 30-day thing, so these ignore cutoff/range entirely.
    book_seconds_all = rr.book_seconds(db, current_user.id, day_ctx, covered, None, None)
    rated_rows = (
        db.query(
            Book.id, Book.title, Book.author, Book.cover_path,
            func.coalesce(BookType.label, "Uncategorized").label("category"),
            UserBookStatus.rating, UserBookStatus.rated_at, UserBookStatus.updated_at,
        )
        .select_from(UserBookStatus)
        .join(Book, Book.id == UserBookStatus.book_id)
        .outerjoin(BookType, BookType.id == Book.book_type_id)
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.rating.isnot(None),
            Book.status.in_(READING_STATUSES),
            book_visibility_filter(db, current_user),
        )
        .all()
    )
    rated_books = sorted(
        [
            {
                "book_id": r.id, "title": r.title, "author": r.author,
                "has_cover": bool(r.cover_path), "category": r.category,
                "rating": float(r.rating),  # half-star steps — do NOT truncate
                "seconds": int(book_seconds_all.get(r.id, (0, 0, 0))[0]),
                "rated_at": (r.rated_at or r.updated_at).isoformat() if (r.rated_at or r.updated_at) else None,
            }
            for r in rated_rows
        ],
        key=lambda b: b["rating"], reverse=True,
    )

    dist_counts = {i: 0 for i in range(1, 6)}
    cat_acc: dict[str, list[float]] = {}
    for b in rated_books:
        if 1 <= b["rating"] <= 5:
            # Histogram keeps whole-star buckets; halves round up (4.5 → 5★),
            # matching the display rounding elsewhere. Averages stay exact.
            dist_counts[min(5, int(b["rating"] + 0.5))] += 1
        cat_acc.setdefault(b["category"], []).append(b["rating"])
    rating_distribution = [{"rating": i, "count": dist_counts[i]} for i in range(1, 6)]
    rating_by_category = [
        {"category": c, "avg": round(sum(v) / len(v), 2), "count": len(v)}
        for c, v in sorted(cat_acc.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True)
    ]

    series_rating_rows = (
        db.query(UserSeriesRating.series_name, UserSeriesRating.rating)
        .filter(UserSeriesRating.user_id == current_user.id, UserSeriesRating.rating.isnot(None))
        .order_by(UserSeriesRating.rating.desc())
        .all()
    )
    series_sample: dict[str, int] = {}
    series_books: dict[str, int] = {}
    if series_rating_rows:
        names = [s.series_name for s in series_rating_rows]
        for sname, bid, n in (
            db.query(Book.series, func.min(Book.id), func.count(Book.id))
            .filter(Book.series.in_(names), Book.status == "active", book_visibility_filter(db, current_user))
            .group_by(Book.series)
        ):
            series_sample[sname] = bid
            series_books[sname] = int(n)
    series_ratings = [
        {"series": s.series_name, "rating": float(s.rating),  # half-star steps
         "sample_book_id": series_sample.get(s.series_name),
         "book_count": series_books.get(s.series_name, 0)}
        for s in series_rating_rows
    ]

    rating_trend = sorted(
        [{"date": b["rated_at"][:10], "rating": b["rating"]} for b in rated_books if b["rated_at"]],
        key=lambda x: x["date"],
    )

    ratings = {
        "count": len(rated_books),
        "avg": round(sum(b["rating"] for b in rated_books) / len(rated_books), 2) if rated_books else 0,
        "distribution": rating_distribution,
        "by_category": rating_by_category,
        "books": rated_books,          # sorted rating desc; powers top/lowest + scatter
        "series": series_ratings,
        "trend": rating_trend,
    }

    # ── Lifetime / records / TBR / language (all-time, ignore the date range) ──
    lt_secs, lt_sessions, lt_pages = rr.totals(db, current_user.id, day_ctx, covered, None, None)
    # All-time pages also count what the user's KOSync readers counted per
    # book (undated lifetime totals, as in the all-time per-book table), on
    # books the user can see. Nothing windowed takes them.
    from backend.services.kosync_stats import reader_pages as _reader_pages
    _lt_reader = _reader_pages(db, current_user.id)
    if _lt_reader:
        _seen = {
            bid for (bid,) in db.query(Book.id).filter(
                Book.id.in_(list(_lt_reader)), Book.status.in_(READING_STATUSES),
                book_visibility_filter(db, current_user))
        }
        lt_pages += sum(extra.pages for bid, extra in _lt_reader.items() if bid in _seen)
    all_daily = rr.daily_map(db, current_user.id, day_ctx, covered, None, None)
    # Reading a KOSync reader counted before it first synced to Tome: lifetime
    # totals and reading days with no dates or books to hang them on, so they
    # go into the all-time figures only (kosync_stats.reader_earlier).
    from backend.services.kosync_stats import reader_earlier as _reader_earlier
    from backend.services.kosync_stats import reader_days as _reader_days
    earlier = _reader_earlier(db, current_user.id)
    # A day another device was read on in Tome is one active day, not two.
    earlier.days = sum(
        1 for d in _reader_days(db, current_user.id)
        if all_daily.get(d.isoformat(), (0,))[0] <= 0)
    lifetime = {
        "seconds": lt_secs + earlier.seconds,
        "sessions": lt_sessions + earlier.sessions,
        "pages": lt_pages + earlier.pages,
        "reader_earlier": earlier.as_dict(),
        "books_finished": db.query(UserBookStatus).filter(
            UserBookStatus.user_id == current_user.id, UserBookStatus.status == "read").count(),
        "active_days": sum(1 for v in all_daily.values() if v[0] > 0) + earlier.days,
        "longest_streak_days": longest_streak,
    }

    # Personal records
    longest_sess = (
        db.query(ReadingSession.duration_seconds, Book.title)
        .join(Book, Book.id == ReadingSession.book_id)
        .filter(ReadingSession.user_id == current_user.id, ReadingSession.duration_seconds.isnot(None))
        .order_by(ReadingSession.duration_seconds.desc())
        .first()
    )
    biggest_day = max(all_daily.items(), key=lambda kv: kv[1][0], default=None)   # by reading time
    pages_day = max(all_daily.items(), key=lambda kv: kv[1][2], default=None)      # by pages turned
    records = {
        "longest_session_seconds": int(longest_sess[0]) if longest_sess else 0,
        "longest_session_title": longest_sess[1] if longest_sess else None,
        "biggest_day_seconds": biggest_day[1][0] if biggest_day else 0,
        "biggest_day_date": biggest_day[0] if biggest_day else None,
        "most_pages_day": pages_day[1][2] if pages_day else 0,
        "most_pages_date": pages_day[0] if pages_day else None,
    }

    # TBR / library completion
    owned = db.query(Book).filter(
        Book.status == "active", book_visibility_filter(db, current_user)).count()
    status_counts = dict(
        db.query(UserBookStatus.status, func.count(UserBookStatus.id))
        .filter(UserBookStatus.user_id == current_user.id).group_by(UserBookStatus.status).all()
    )
    tbr_read = status_counts.get("read", 0)
    tbr_reading = status_counts.get("reading", 0)
    tbr_shelved = status_counts.get("shelved", 0)
    tbr_want = status_counts.get("want_to_read", 0)
    type_rows = (
        db.query(
            func.coalesce(BookType.label, "Uncategorized"),
            func.count(func.distinct(Book.id)),
            func.sum(case((UserBookStatus.status == "read", 1), else_=0)),
        )
        .select_from(Book)
        .outerjoin(BookType, BookType.id == Book.book_type_id)
        .outerjoin(UserBookStatus, (UserBookStatus.book_id == Book.id) & (UserBookStatus.user_id == current_user.id))
        .filter(Book.status == "active", book_visibility_filter(db, current_user))
        .group_by(func.coalesce(BookType.label, "Uncategorized"))
        .all()
    )
    tbr = {
        "owned": owned,
        "read": tbr_read,
        "reading": tbr_reading,
        "shelved": tbr_shelved,
        "want_to_read": tbr_want,
        # books with no status row are implicitly unread
        "unread": max(owned - tbr_read - tbr_reading - tbr_shelved - tbr_want, 0),
        "pct": round(tbr_read / owned * 100, 1) if owned else 0,
        "by_type": sorted(
            [
                {"type": label, "owned": int(o), "read": int(rd or 0),
                 "pct": round(int(rd or 0) / int(o) * 100, 1) if o else 0}
                for label, o, rd in type_rows if o
            ],
            key=lambda x: x["owned"], reverse=True,
        ),
    }

    # Reading time by language (normalized: en/eng/English -> one entry)
    from backend.services.languages import normalize_language, language_label
    lang_acc: dict[str, list] = {}
    if book_seconds_all:
        for bid, lang in db.query(Book.id, Book.language).filter(Book.id.in_(list(book_seconds_all.keys()))):
            code = normalize_language(lang) or ""
            e = lang_acc.setdefault(code, [0, 0])
            e[0] += int(book_seconds_all.get(bid, (0, 0, 0))[0])
            e[1] += 1
    language = sorted(
        [
            {"language": language_label(c) if c else "Unknown", "code": c or "unknown",
             "seconds": v[0], "books": v[1]}
            for c, v in lang_acc.items()
        ],
        key=lambda x: x["seconds"], reverse=True,
    )

    # ── Word-count powered insights (Phase 4, all-time) ────────────────────────
    # Words read (lifetime + by finish-year), true WPM (words ÷ reconciled
    # read-time), and book-length distribution/trend. All derive from one pass
    # over the user's finished ("read") books that have a parsed word_count.
    import statistics as _statistics

    read_word_rows = (
        db.query(
            Book.id, Book.title, Book.author, Book.cover_path, Book.word_count,
            finished_date_expr().label("finished_on"),
        )
        .select_from(UserBookStatus)
        .join(Book, Book.id == UserBookStatus.book_id)
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.status == "read",
            Book.status == "active",
            Book.word_count.isnot(None),
            book_visibility_filter(db, current_user),
        )
        .all()
    )

    WPM_MIN_SECONDS = 300  # below ~5 min of read-time a pace number is just noise

    total_words = 0
    words_by_year: dict[int, int] = {}
    length_books: list[dict] = []
    wpm_books: list[dict] = []
    for r in read_word_rows:
        wc = int(r.word_count)
        total_words += wc
        finished = r.finished_on
        if finished:
            words_by_year[finished.year] = words_by_year.get(finished.year, 0) + wc
        length_books.append({
            "book_id": r.id, "title": r.title, "has_cover": bool(r.cover_path),
            "words": wc,
            "finished": finished.date().isoformat() if finished else None,
        })
        secs = int(book_seconds_all.get(r.id, (0, 0, 0))[0])
        if secs >= WPM_MIN_SECONDS:
            wpm_books.append({
                "book_id": r.id, "title": r.title, "author": r.author,
                "has_cover": bool(r.cover_path),
                "words": wc, "seconds": secs,
                "wpm": round(wc * 60 / secs, 1),
            })

    words = {
        "total_words": total_words,
        "books_counted": len(length_books),
        "by_year": [{"year": y, "words": w} for y, w in sorted(words_by_year.items())],
    }

    wpm_secs = sum(b["seconds"] for b in wpm_books)
    wpm_words = sum(b["words"] for b in wpm_books)
    wpm = {
        "overall": round(wpm_words * 60 / wpm_secs, 1) if wpm_secs else 0,
        "books_counted": len(wpm_books),
        "books": sorted(wpm_books, key=lambda b: b["wpm"], reverse=True),
    }

    length_vals = [b["words"] for b in length_books]
    _bucket_defs = [
        (0, 50_000, "<50k"), (50_000, 100_000, "50–100k"),
        (100_000, 150_000, "100–150k"), (150_000, 250_000, "150–250k"),
        (250_000, None, "250k+"),
    ]
    length_buckets = [
        {"label": lbl, "count": sum(1 for v in length_vals if v >= lo and (hi is None or v < hi))}
        for lo, hi, lbl in _bucket_defs
    ]
    _len_year: dict[int, list[int]] = {}
    for b in length_books:
        if b["finished"]:
            _len_year.setdefault(int(b["finished"][:4]), []).append(b["words"])
    book_lengths = {
        "count": len(length_vals),
        "avg_words": int(_statistics.mean(length_vals)) if length_vals else 0,
        "median_words": int(_statistics.median(length_vals)) if length_vals else 0,
        "longest": max(length_books, key=lambda b: b["words"]) if length_books else None,
        "buckets": length_buckets,
        "by_year": [
            {"year": y, "avg_words": int(_statistics.mean(v)), "count": len(v)}
            for y, v in sorted(_len_year.items())
        ],
        "books": length_books,
    }

    # ── Re-reads (all-time) — books with pages revisited on a later day ─────────
    # A page read on 2+ distinct reading days is a re-read. We rank books by how
    # many of their pages got revisited. Pure page-stats, no plugin work.
    from backend.models.ko_stats import PageStat as _PageStat
    _rows = rr._page_rows(db, current_user.id, None) if covered else None
    if _rows is not None:
        reread_counts = rr.revisited_pages(_rows, day_ctx)
    else:
        _day = day_ctx.epoch_day(_PageStat.start_time)
        _reread_pages_sq = (
            db.query(
                _PageStat.book_id.label("book_id"),
                _PageStat.page.label("page"),
            )
            .filter(_PageStat.user_id == current_user.id)
            # Page N is only "the same page" within one pagination — after a font
            # change, page 10 is different content, not a revisit.
            .group_by(_PageStat.book_id, _PageStat.total_pages, _PageStat.page)
            .having(func.count(func.distinct(_day)) > 1)
            .subquery()
        )
        reread_counts = dict(
            db.query(_reread_pages_sq.c.book_id, func.count())
            .group_by(_reread_pages_sq.c.book_id)
            .all()
        )
    reread_books: list[dict] = []
    if reread_counts:
        rr_ids = list(reread_counts.keys())
        # Latest pagination per book (SQLite bare-column rule with a single
        # max() aggregate) — not max(total_pages), which mixes paginations.
        rr_totals = {
            r[0]: int(r[1] or 0)
            for r in db.query(_PageStat.book_id, _PageStat.total_pages,
                              func.max(_PageStat.start_time))
            .filter(_PageStat.user_id == current_user.id, _PageStat.book_id.in_(rr_ids),
                    _PageStat.total_pages > 0)
            .group_by(_PageStat.book_id).all()
        }
        rr_meta = {
            b.id: b for b in db.query(Book).filter(
                Book.id.in_(rr_ids), Book.status == "active",
                book_visibility_filter(db, current_user),
            )
        }
        for bid, n in reread_counts.items():
            bk = rr_meta.get(bid)
            if not bk or int(n) < 3:          # ignore 1–2 stray revisited pages
                continue
            total = int(rr_totals.get(bid) or 0)
            reread_books.append({
                "book_id": bid, "title": bk.title, "author": bk.author,
                "has_cover": bool(bk.cover_path),
                "reread_pages": int(n), "total_pages": total,
                "pct": round(int(n) / total * 100, 1) if total else 0,
            })
        reread_books.sort(key=lambda b: b["reread_pages"], reverse=True)
    rereads = {"books": reread_books}

    # ── Reading DNA — fixed trailing window, independent of the range selector ──
    from backend.services.reading_dna import compute_reading_dna
    reading_dna = compute_reading_dna(db, current_user, tz_offset, tz)

    # The "All" range shows the all-time figures, so it also takes what the
    # readers counted themselves (per-book page counters, reading from before
    # their first sync). A dated range cannot: none of that has a date.
    all_time = cutoff is None and range_end is None
    if all_time:
        pages_turned = lifetime["pages"]
        if lifetime["reader_earlier"]:
            total_seconds, total_sessions = lifetime["seconds"], lifetime["sessions"]
            avg_session = int(total_seconds / total_sessions) if total_sessions > 0 else 0

    return {
        "range_days": effective_days,
        "headline": {
            "total_reading_seconds": total_seconds,
            "total_sessions": total_sessions,
            "reader_earlier": lifetime["reader_earlier"] if all_time else None,
            "books_finished": books_finished_count,
            "avg_session_seconds": avg_session,
            "current_streak_days": current_streak,
            "longest_streak_days": longest_streak,
            "pages_turned": pages_turned,
            "streaks": streaks.as_dict(),
        },
        "daily": daily,
        "heatmap_daily": heatmap_daily,
        "books_finished": books_finished_list,
        "top_books": top_books,
        "by_category": by_category,
        "reading_pace": reading_pace,
        "books_in_progress": books_in_progress,
        "session_timeline": session_timeline,
        "year_summary": year_summary,
        "period_comparison": period_comparison,
        "per_book_time": per_book_time,
        "monthly_comparison": monthly_comparison,
        "genre_over_time": genre_over_time,
        "hour_dow_heatmap": hour_dow_heatmap,
        "series_completion": series_completion,
        "author_affinity": author_affinity,
        "completion_rate": completion_rate,
        "completion_by_type": completion_by_type,
        "pace_by_format": pace_by_format,
        "library_growth": library_growth,
        "ratings": ratings,
        "lifetime": lifetime,
        "records": records,
        "tbr": tbr,
        "language": language,
        "words": words,
        "wpm": wpm,
        "book_lengths": book_lengths,
        "rereads": rereads,
        "reading_dna": reading_dna,
    }


# Shelf params that the backlog scope honours — the list-endpoint filters a
# saved shelf can carry. Anything else in a shelf's params (sort, view) is ignored.
_SHELF_FILTER_KEYS = {
    "q", "series", "author", "tag", "format", "language", "library_id",
    "reading_status", "min_rating", "min_words", "max_words", "missing", "content_type", "added_by", "ownership",
    "on_device", "not_on_device",
}


def _backlog_books(db: Session, current_user: User, scope: str) -> list[Book]:
    """Resolve a backlog scope to its unstarted books (visibility-gated).

    Scopes: ``want`` (Want to Read), ``unread`` (no status / unread / want),
    ``library:<id>``, ``shelf:<id>``. Finished and in-progress books are never
    part of a backlog, whatever the scope says.
    """
    from backend.api.books import _filtered_books_query
    from backend.models.library import Library, SavedFilter

    kind, _, arg = scope.partition(":")
    kwargs: dict = {}
    if kind == "want":
        kwargs["reading_status"] = "want_to_read"
    elif kind == "unread":
        pass
    elif kind == "library":
        if not arg.isdigit():
            raise HTTPException(status_code=422, detail="Bad library scope")
        lib = db.get(Library, int(arg))
        if not lib:
            raise HTTPException(status_code=404, detail="Library not found")
        kwargs["library_id"] = lib.id
    elif kind == "shelf":
        if not arg.isdigit():
            raise HTTPException(status_code=422, detail="Bad shelf scope")
        shelf = db.get(SavedFilter, int(arg))
        if not shelf or (shelf.owner_id not in (None, current_user.id)):
            raise HTTPException(status_code=404, detail="Shelf not found")
        try:
            params = json.loads(shelf.params or "{}")
        except ValueError:
            params = {}
        for k, v in params.items():
            if k not in _SHELF_FILTER_KEYS or v in (None, ""):
                continue
            if k in ("library_id", "min_rating", "added_by"):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    continue
            kwargs[k] = v
    else:
        raise HTTPException(status_code=422, detail="Unknown scope")

    query, _jr, _er = _filtered_books_query(db, current_user, **kwargs)
    books = query.distinct().all()
    if not books:
        return []
    started = {
        r[0] for r in db.query(UserBookStatus.book_id).filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.book_id.in_([b.id for b in books]),
            UserBookStatus.status.in_(("read", "reading")),
        )
    }
    return [b for b in books if b.id not in started]


@router.get("/stats/backlog")
def get_backlog_estimate(
    scope: str = Query("want", description="want | unread | library:<id> | shelf:<id>"),
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: Optional[str] = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """How long a backlog would take at the user's pace, by book type (#187)."""
    from backend.services import backlog_estimate as be

    books = _backlog_books(db, current_user, scope)
    return {"scope": scope, **be.summarise(db, books, be.compute_pace(db, current_user.id, tz_offset, tz))}


@router.get("/stats/backlog-scopes")
def get_backlog_scopes(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    """Scope options for the Backlog tile: the fixed pair plus the user's
    visible libraries and shelves."""
    from backend.api.libraries import list_libraries, list_saved_filters

    out = [
        {"id": "want", "label": "Want to Read", "group": None},
        {"id": "unread", "label": "All unread", "group": None},
    ]
    out += [{"id": f"library:{l.id}", "label": l.name, "group": "Libraries"} for l in list_libraries(db=db, current_user=current_user)]
    out += [{"id": f"shelf:{f.id}", "label": f.name, "group": "Shelves"} for f in list_saved_filters(db=db, current_user=current_user)]
    return out


@router.get("/stats/completion-estimates")
def get_completion_estimates(
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: Optional[str] = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list:
    """Estimate days remaining for each book the user is currently reading."""
    window_start = datetime.utcnow() - timedelta(days=30)

    in_progress = (
        db.query(UserBookStatus)
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.status == "reading",
        )
        .join(Book, Book.id == UserBookStatus.book_id)
        .outerjoin(
            TomeSyncPosition,
            (TomeSyncPosition.book_id == Book.id) & (TomeSyncPosition.user_id == current_user.id),
        )
        .with_entities(
            Book.id,
            Book.title,
            Book.author,
            Book.cover_path,
            func.coalesce(TomeSyncPosition.percentage, UserBookStatus.progress_pct, 0.0).label("progress_raw"),
        )
        .all()
    )

    from backend.models.ko_stats import PageStat
    window_epoch = int(window_start.replace(tzinfo=timezone.utc).timestamp())

    result = []
    for row in in_progress:
        # Normalise progress to 0–100
        p = row.progress_raw or 0.0
        progress = round(p * 100, 1) if p <= 1.0 else round(p, 1)

        # Sessions for this book in the last 30 days
        session_rows = (
            db.query(ReadingSession)
            .filter(
                ReadingSession.user_id == current_user.id,
                ReadingSession.book_id == row.id,
                ReadingSession.started_at >= window_start,
            )
            .with_entities(
                func.coalesce(func.sum(ReadingSession.duration_seconds), 0).label("total_secs"),
                func.count(ReadingSession.id).label("session_count"),
                func.min(ReadingSession.started_at).label("first_session"),
                func.min(ReadingSession.progress_start).label("earliest_progress"),
            )
            .first()
        )

        total_secs_30 = int(session_rows.total_secs) if session_rows and session_rows.total_secs else 0
        session_count = int(session_rows.session_count) if session_rows and session_rows.session_count else 0

        # Honest progress + pace from imported KOReader page-stats, when present:
        # distinct pages read ÷ real total_pages, and a page-stats reading-day
        # count so device-only books (no live sessions) still get an estimate.
        ps = (
            db.query(
                func.count(func.distinct(case((PageStat.start_time >= window_epoch, PageStat.page)))),
                func.count(func.distinct(case((PageStat.start_time >= window_epoch,
                                               DayCtx(tz_offset, tz).epoch_day(PageStat.start_time))))),
                # Furthest position as a per-row page/total fraction — a page
                # number only means anything against its own row's pagination.
                func.max(PageStat.page * 1.0 / PageStat.total_pages),
            )
            .filter(PageStat.user_id == current_user.id, PageStat.book_id == row.id)
            .one()
        )
        ps_pages_30, ps_days_30 = int(ps[0] or 0), int(ps[1] or 0)
        ps_frac = min(float(ps[2] or 0.0), 1.0)
        # Latest pagination for the remaining-pages arithmetic: total_pages from
        # the max(start_time) row (SQLite bare-column rule, single aggregate) —
        # max(total_pages) would let a long-gone pagination inflate it.
        latest = (
            db.query(PageStat.total_pages, func.max(PageStat.start_time))
            .filter(PageStat.user_id == current_user.id, PageStat.book_id == row.id,
                    PageStat.total_pages > 0)
            .one()
        )
        ps_total = int(latest[0] or 0)
        # Progress = how far through: the best of the synced position (set above)
        # and the furthest position reached. Page-stats are coverage, so use the
        # furthest position, not the distinct-page count. max() covers a synced
        # position ahead of the dwell history *and* a stale position behind it.
        progress = _book_progress(row.progress_raw, ps_frac * 100)

        estimated_days: Optional[int] = None
        if session_count == 0 and ps_total > 0 and ps_pages_30 > 0 and ps_days_30 >= 1 and progress < 100:
            # Device-only: pages read per active-day → days to read the rest.
            # All active days count — subtracting the first day (as the session
            # path does for progress *deltas*) doubles the pace of a 2-day
            # reader, because absolute page counts aren't gained "over gaps".
            pages_per_day = ps_pages_30 / ps_days_30
            # Remaining measured from your position, not from uncovered pages.
            remaining_pages = max(round((1 - progress / 100.0) * ps_total), 0)
            estimated_days = max(1, round(remaining_pages / pages_per_day)) if pages_per_day else None
        elif session_count > 0 and progress >= 5 and progress < 100:
            # Calculate progress gained during the window
            earliest_pct = session_rows.earliest_progress or 0.0
            # Normalise earliest_pct the same way as progress (0-1 → 0-100)
            earliest_pct = round(earliest_pct * 100, 1) if earliest_pct <= 1.0 else round(earliest_pct, 1)
            progress_gained = max(progress - earliest_pct, 0.1)  # floor to avoid div-by-zero

            # Use actual days elapsed since first session, not fixed 30
            days_elapsed = max(1, (datetime.utcnow() - session_rows.first_session).days) if session_rows.first_session else 30
            progress_per_day = progress_gained / days_elapsed
            remaining = 100.0 - progress
            estimated_days = max(1, round(remaining / progress_per_day))

        # Confidence from the signal that actually drove the estimate: live
        # sessions when present (the session path never looks at page-stat
        # pace), else page-stat reading-days. max() of the two let unrelated
        # evidence inflate confidence in the other path's estimate.
        evidence = session_count if session_count > 0 else ps_days_30
        if evidence >= 5:
            confidence = "high"
        elif evidence >= 2:
            confidence = "medium"
        else:
            confidence = "low"

        result.append({
            "book_id": row.id,
            "title": row.title,
            "author": row.author,
            "has_cover": bool(row.cover_path),
            "progress": progress,
            "estimated_days": estimated_days,
            "confidence": confidence,
        })

    # Sort by progress descending (closest to finishing first)
    result.sort(key=lambda x: x["progress"], reverse=True)
    return result


@router.get("/stats/timeline")
def get_reading_timeline(
    tz_offset: int = Query(0, description="Client timezone offset in minutes (JS getTimezoneOffset)"),
    tz: Optional[str] = Query(None, description="IANA timezone name for DST-correct day bucketing"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Lifetime reading timeline: every book with recorded reading and its active
    days, reconciled across live sessions and imported KOReader page-stats.
    Day bucketing is the canonical reading day (4h rollover)."""
    day_ctx = DayCtx(tz_offset, tz)
    covered = rr.covered_book_ids(db, current_user.id)
    day_secs = rr.book_day_seconds(db, current_user.id, day_ctx, covered)
    today = day_ctx.today().isoformat()
    if not day_secs:
        return {"books": [], "today": today}

    per_book: dict[int, dict[str, int]] = defaultdict(dict)
    for (book_id, day), secs in day_secs.items():
        if secs > 0 and day is not None:
            per_book[book_id][day] = secs

    meta = {
        b.id: b
        for b in db.query(Book).filter(
            Book.id.in_(per_book.keys()),
            Book.status.in_(READING_STATUSES),
            book_visibility_filter(db, current_user),
        )
    }
    statuses = {
        s.book_id: s
        for s in db.query(UserBookStatus).filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.book_id.in_(per_book.keys()),
        )
    }
    books = []
    for book_id, days in per_book.items():
        b = meta.get(book_id)
        if b is None or not days:  # deleted/hidden book — its sessions linger; skip
            continue
        if sum(days.values()) < 60:  # sub-minute lifetime totals are page-flip noise
            continue
        ordered = sorted(days.items())
        st = statuses.get(book_id)
        books.append({
            "book_id": book_id,
            "title": b.title,
            "author": b.author,
            "series": b.series,
            "series_index": b.series_index,
            "has_cover": bool(b.cover_path),
            "finished_on": st.finished_at.strftime("%Y-%m-%d") if st and st.finished_at else None,
            "first_day": ordered[0][0],
            "last_day": ordered[-1][0],
            "total_seconds": sum(days.values()),
            "days": [{"date": d, "seconds": s} for d, s in ordered],
        })
    books.sort(key=lambda x: (x["first_day"], x["book_id"]))
    return {"books": books, "today": today}


def _sittings(db: Session, user_id: int, day_ctx: DayCtx, covered: list,
              cutoff: Optional[datetime], range_end: Optional[datetime]) -> list[tuple[int, int, Optional[int]]]:
    """Counted sittings in a window as (start epoch, seconds, book_id): the live
    sessions the totals keep plus the imported page-stat sittings, so their
    number equals the headline's session count for the same window."""
    rows = (
        rr._rs_filtered(db, user_id, covered, cutoff, range_end)
        .with_entities(ReadingSession.started_at, ReadingSession.duration_seconds, ReadingSession.book_id)
        .all()
    )
    out = [
        (int(r.started_at.replace(tzinfo=timezone.utc).timestamp()) if r.started_at else 0,
         int(r.duration_seconds or 0), r.book_id)
        for r in rows
    ]
    if covered:
        out.extend((int(c.start), int(c.secs or 0), c.book_id)
                   for c in rr._cluster_rows(db, user_id, day_ctx, cutoff, range_end))
    return out


SESSION_LENGTH_BUCKETS = [
    ("under_15m", 0, 15 * 60),
    ("15_to_30m", 15 * 60, 30 * 60),
    ("30_to_60m", 30 * 60, 60 * 60),
    ("1_to_2h", 60 * 60, 120 * 60),
    ("over_2h", 120 * 60, None),
]


@router.get("/stats/habits")
def get_habits(
    days: int = Query(30, ge=0),
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    tz_offset: int = Query(0),
    tz: Optional[str] = Query(None),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """What the Habits page needs beyond /stats: the length of the range's
    sittings in five buckets, its longest sitting, and the last 14 reading days
    (4 h rollover) with each day's sittings, for a 04:00-to-04:00 track."""
    day_ctx = DayCtx(tz_offset, tz)
    cutoff, range_end, _, _ = _resolve_range(days, start, end, tz_offset)
    covered = rr.covered_book_ids(db, current_user.id)
    sits = _sittings(db, current_user.id, day_ctx, covered, cutoff, range_end)
    lengths = [
        {"bucket": key, "count": sum(1 for _, secs, _b in sits if secs >= lo and (hi is None or secs < hi))}
        for key, lo, hi in SESSION_LENGTH_BUCKETS
    ]

    today = day_ctx.today()
    first = today - timedelta(days=13)
    # Sittings that may start on one of the 14 days, then bucketed exactly by reading day.
    win_start = datetime.combine(first, datetime.min.time()) - timedelta(days=1)
    recent = [x for x in _sittings(db, current_user.id, day_ctx, covered, win_start, None)
              if first <= day_ctx.py_day(x[0]) <= today]
    longest = max(sits, key=lambda x: x[1], default=None)
    ids = {b for _, _, b in recent if b is not None} | ({longest[2]} if longest and longest[2] else set())
    titles = dict(db.query(Book.id, Book.title).filter(Book.id.in_(ids)).all()) if ids else {}

    def iso(epoch: int) -> str:
        return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat() + "Z"

    daily = rr.daily_map(db, current_user.id, day_ctx, covered, win_start, None)
    by_day: dict[str, list] = defaultdict(list)
    for st, secs, bid in sorted(recent):
        by_day[day_ctx.py_day(st).isoformat()].append(
            {"started_at": iso(st), "seconds": secs, "book_id": bid, "title": titles.get(bid)})
    last_14 = []
    for i in range(14):
        d = (first + timedelta(days=i)).isoformat()
        last_14.append({"date": d, "seconds": int(daily.get(d, (0, 0, 0))[0]), "sittings": by_day.get(d, [])})

    return {
        "sessions": len(sits),
        "session_lengths": lengths,
        "longest_session": {
            "seconds": longest[1], "book_id": longest[2], "title": titles.get(longest[2]),
            "started_at": iso(longest[0]),
        } if longest and longest[1] > 0 else None,
        "last_14_days": last_14,
    }


@router.get("/stats/library")
def get_library_stats(
    tz_offset: int = Query(0),
    tz: Optional[str] = Query(None),
    db: Session = Depends(_memoized_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Finished books by publication year, and how long finishing took.

    Days to finish count inclusively from a book's first reading day to its
    finish, where the finish is the earlier of the finished date and the last
    reading day: a book marked read in bulk weeks after it was last opened
    finished when the reading stopped."""
    day_ctx = DayCtx(tz_offset, tz)
    finished = (
        db.query(UserBookStatus, Book.title, Book.year)
        .join(Book, Book.id == UserBookStatus.book_id)
        .filter(
            UserBookStatus.user_id == current_user.id,
            UserBookStatus.status == "read",
            Book.status == "active",
            book_visibility_filter(db, current_user),
        )
        .all()
    )
    years: dict[int, int] = defaultdict(int)
    no_year = 0
    for _st, _title, year in finished:
        if year:
            years[int(year)] += 1
        else:
            no_year += 1

    covered = rr.covered_book_ids(db, current_user.id)
    first_last: dict[int, list[str]] = {}
    for (bid, d), secs in rr.book_day_seconds(db, current_user.id, day_ctx, covered).items():
        if secs <= 0 or d is None:
            continue
        fl = first_last.setdefault(bid, [d, d])
        fl[0], fl[1] = min(fl[0], d), max(fl[1], d)
    spans = []
    for st, title, _year in finished:
        fl = first_last.get(st.book_id)
        fd = finished_date(st)
        if not fl or fd is None:
            continue
        first = date.fromisoformat(fl[0])
        finish = min(day_ctx.py_day(int(fd.replace(tzinfo=timezone.utc).timestamp())), date.fromisoformat(fl[1]))
        spans.append((max(1, (finish - first).days + 1), st.book_id, title))
    spans.sort()
    buckets = [("1_day", 1, 1), ("2_to_3", 2, 3), ("4_to_7", 4, 7), ("1_to_2_weeks", 8, 14), ("longer", 15, None)]
    n = len(spans)
    median = None
    if n:
        mid = n // 2
        median = spans[mid][0] if n % 2 else (spans[mid - 1][0] + spans[mid][0]) / 2
    return {
        "finished": len(finished),
        "published": {"years": [{"year": y, "count": c} for y, c in sorted(years.items())], "no_year": no_year},
        "time_to_finish": {
            "books": n,
            "median_days": median,
            "buckets": [{"bucket": k, "count": sum(1 for d, _, _ in spans if d >= lo and (hi is None or d <= hi))}
                        for k, lo, hi in buckets],
            "quickest": {"days": spans[0][0], "count": sum(1 for d, _, _ in spans if d == spans[0][0])} if n else None,
            "slowest": {"days": spans[-1][0], "book_id": spans[-1][1], "title": spans[-1][2]} if n else None,
        },
    }


@router.get("/stats/highlights")
def get_highlight_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """How many highlights the user has, in how many books, and the books with the most."""
    q = (
        db.query(Annotation)
        .join(Book, Book.id == Annotation.book_id)
        .filter(Annotation.user_id == current_user.id, Book.status == "active",
                book_visibility_filter(db, current_user))
    )
    count = q.count()
    books = q.with_entities(func.count(func.distinct(Annotation.book_id))).scalar() or 0
    top = (
        q.with_entities(Annotation.book_id, Book.title, func.count(Annotation.id).label("n"))
        .group_by(Annotation.book_id, Book.title)
        .order_by(func.count(Annotation.id).desc(), func.max(Annotation.created_at).desc())
        .limit(5)
        .all()
    )
    return {"count": count, "books": int(books),
            "top": [{"book_id": r.book_id, "title": r.title, "count": int(r.n)} for r in top]}


@router.get("/stats/sessions")
def list_sessions(
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    book_id: Optional[int] = Query(None),
    sort: str = Query("recent", pattern="^(recent|longest)$"),
    tz_offset: int = Query(0),
    tz: Optional[str] = Query(None),
    day: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    counted: str = Query("all", pattern="^(all|counted|not_counted)$"),
    day_totals: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """List the current user's reading sessions, merged with imported KOReader
    history.

    ``counted`` narrows the list to the rows the totals count (``counted``) or
    to the live sessions they leave out (``not_counted``); ``counts`` always
    reports all three sizes. With ``day_totals`` the answer also carries, for
    each local calendar day (no rollover) that has a row on this page, the
    seconds of every counted row that started that day, on this page or not.

    ``day`` (a reading-day string as emitted in ``session_timeline``, bucketed
    with ``tz_offset`` + 4h rollover) narrows the list to sittings that
    *started* on that day — the Activity chart's click-through. A sitting that
    crosses midnight belongs to the day it began, matching how it was counted.

    The list mirrors what reconciled totals count, so every listed row is
    deletable and every deletion moves the totals. Two row kinds:
    - ``session`` — a recorded ReadingSession (live, web, or manual).
    - ``imported`` — a gap-clustered sitting from imported KOReader page-stats,
      carrying ``range_start``/``range_end`` (epoch seconds) for
      ``DELETE /stats/imported-sessions``. Not trimmable (already idle-capped).
    Every row also carries ``counted``: device-origin live sessions whose
    sitting imported page-stats also describe (see
    ``reconciled_reading.superseded_clause``) are ``counted: false`` —
    reconciliation excludes them
    from totals (the imported clusters already describe that reading) but they
    stay listed, labeled, rather than silently hidden.

    ``sort=longest`` and the ``book_id`` filter exist so runaway sessions
    (#150) are findable without paging through the whole history. Session rows
    carry ``suspect`` and, when computable, ``suggested_seconds`` — the
    session's page turns re-priced at the user's median pace — feeding the
    trim dialog's pre-fill.
    """
    covered = set(rr.covered_book_ids(db, current_user.id))
    base = (
        db.query(ReadingSession)
        .filter(ReadingSession.user_id == current_user.id)
    )
    if book_id is not None:
        base = base.filter(ReadingSession.book_id == book_id)
    if day is not None:
        base = base.filter(
            DayCtx(tz_offset, tz).dt_day(ReadingSession.started_at) == day
        )
    # Live sessions the totals leave out: device sittings imported history also
    # describes. Only sessions on covered books can be superseded.
    not_counted_q = (
        base.filter(ReadingSession.book_id.in_(covered), rr.superseded_clause())
        if covered else None
    )
    n_sessions_all = base.count()
    n_not_counted = not_counted_q.count() if not_counted_q is not None else 0
    if counted == "not_counted":
        base = not_counted_q if not_counted_q is not None else base.filter(false())
    elif counted == "counted" and covered:
        base = base.filter(or_(ReadingSession.book_id.notin_(covered), rr.counted_clause()))
    total_sessions = base.count()
    order = (
        ReadingSession.duration_seconds.desc()
        if sort == "longest"
        else ReadingSession.started_at.desc()
    )
    median_pace = median_secs_per_page(db, current_user.id)
    # k-way merge pagination: the merged page [offset, offset+limit) can only
    # contain rows from each source's own top (offset+limit).
    window = offset + limit
    sess_rows = (
        base
        .outerjoin(Book, Book.id == ReadingSession.book_id)
        .with_entities(
            ReadingSession.id,
            ReadingSession.book_id,
            Book.title.label("book_title"),
            ReadingSession.started_at,
            ReadingSession.ended_at,
            ReadingSession.duration_seconds,
            ReadingSession.pages_turned,
            ReadingSession.pages_attributed,
            ReadingSession.device,
            ReadingSession.progress_start,
            ReadingSession.progress_end,
        )
        .order_by(order)
        .limit(window)
        .all()
    )
    clusters = []
    if covered and (book_id is None or book_id in covered):
        # min_secs=0: sub-threshold noise blips (an accidental open of a few
        # seconds) are exactly what people come here to delete — they hold
        # seconds in the totals and draw Activity bars, so they must be listed
        # even though session COUNTS everywhere else keep the noise floor.
        clusters = rr._cluster_rows(
            db, current_user.id, DayCtx(tz_offset, tz), None, None,
            book_id=book_id, min_secs=0,
        )
        if day is not None:
            clusters = [c for c in clusters if c.day == day]
    all_clusters = clusters
    if counted == "not_counted":
        clusters = []
    total = total_sessions + len(clusters)
    counts = {
        "all": n_sessions_all + len(all_clusters),
        "counted": n_sessions_all - n_not_counted + len(all_clusters),
        "not_counted": n_not_counted,
    }

    def _sess_key(r) -> int:
        if sort == "longest":
            return int(r.duration_seconds or 0)
        return (
            int(r.started_at.replace(tzinfo=timezone.utc).timestamp())
            if r.started_at else 0
        )

    def _cluster_key(c) -> int:
        return int(c.secs or 0) if sort == "longest" else int(c.start)

    entries = (
        [(_sess_key(r), "session", r) for r in sess_rows]
        + [(_cluster_key(c), "imported", c) for c in clusters]
    )
    entries.sort(key=lambda t: t[0], reverse=True)
    page = entries[offset:offset + limit]

    cluster_books = {e[2].book_id for e in page if e[1] == "imported"}
    cluster_titles: dict[int, str] = (
        dict(db.query(Book.id, Book.title).filter(Book.id.in_(cluster_books)).all())
        if cluster_books else {}
    )

    def _iso(epoch: int) -> str:
        return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat() + "Z"

    # Which of this page's live sessions are superseded by imported history —
    # one probe over the page's ids, same predicate the totals use.
    page_ids = [e[2].id for e in page if e[1] == "session" and e[2].book_id in covered]
    if counted != "all":
        page_ids = []
    superseded_ids: set[int] = set(
        r[0] for r in db.query(ReadingSession.id)
        .filter(ReadingSession.id.in_(page_ids), rr.superseded_clause()).all()
    ) if page_ids else set()
    if counted == "not_counted":
        superseded_ids = {e[2].id for e in page if e[1] == "session"}

    # A session a KOSync reader uploaded for a file Tome has not matched to a
    # book yet has no book either; that is not a deleted book.
    from backend.services.kosync_stats import unlinked_session_titles
    not_linked = unlinked_session_titles(
        db, current_user.id, [e[2].id for e in page if e[1] == "session" and e[2].book_id is None])

    out = []
    for _, kind, r in page:
        if kind == "session":
            # Pages attributed from a reader's counter are its time re-priced at
            # the window's average pace, so they say nothing about idle time:
            # the runaway checks see such a session as one without pages, as
            # they did before it had any.
            own_pages = None if r.pages_attributed else r.pages_turned
            out.append({
                "id": r.id,
                "kind": "session",
                "counted": r.id not in superseded_ids,
                "book_id": r.book_id,
                "book_title": r.book_title or (
                    (not_linked[r.id] or "(book not linked yet)") if r.id in not_linked else "(deleted book)"),
                "started_at": (r.started_at.isoformat() + "Z") if r.started_at else None,
                "ended_at": (r.ended_at.isoformat() + "Z") if r.ended_at else None,
                "duration_seconds": r.duration_seconds,
                "pages_turned": r.pages_turned,
                "pages_attributed": bool(r.pages_attributed),
                "device": r.device,
                "progress_start": r.progress_start,
                "progress_end": r.progress_end,
                "suspect": is_suspect(r.duration_seconds, own_pages),
                "suggested_seconds": suggested_seconds(
                    r.duration_seconds, own_pages, median_pace
                ),
            })
        else:
            start, last_start = int(r.start), int(r.last_start)
            out.append({
                "id": f"ps-{r.book_id}-{start}",
                "kind": "imported",
                "counted": True,
                "book_id": r.book_id,
                "book_title": cluster_titles.get(r.book_id, "(deleted book)"),
                "started_at": _iso(start),
                "ended_at": _iso(last_start),
                "duration_seconds": int(r.secs or 0),
                "pages_turned": int(r.pages or 0),
                "pages_attributed": False,
                "device": r.device or "KOReader",
                "progress_start": None,
                "progress_end": None,
                "suspect": False,
                "suggested_seconds": None,
                "range_start": start,
                "range_end": last_start,
            })
    result: dict = {"total": total, "counts": counts, "sessions": out}
    if day_totals:
        result["day_totals"] = _calendar_day_totals(
            db, current_user.id, DayCtx(tz_offset, tz, rollover_hours=0), covered, all_clusters,
            book_id, [o["started_at"] for o in out if o["started_at"]],
        )
    return result


def _calendar_day_totals(db: Session, user_id: int, cal: DayCtx, covered: set, clusters: list,
                         book_id: Optional[int], starts: list[str]) -> dict[str, int]:
    """Seconds of every counted row per local calendar day, for the days these
    rows started on. Counted rows are the live sessions the totals keep plus
    every imported sitting, as the session list shows them."""
    def epoch(iso: str) -> int:
        return int(datetime.fromisoformat(iso.rstrip("Z")).replace(tzinfo=timezone.utc).timestamp())

    days = {cal.py_day(epoch(s)).isoformat() for s in starts}
    if not days:
        return {}
    lo = datetime.strptime(min(days), "%Y-%m-%d") - timedelta(days=1)
    hi = datetime.strptime(max(days), "%Y-%m-%d") + timedelta(days=2)
    q = rr._rs_filtered(db, user_id, sorted(covered), lo, hi)
    if book_id is not None:
        q = q.filter(ReadingSession.book_id == book_id)
    out = {d: 0 for d in days}
    for started_at, secs in q.with_entities(ReadingSession.started_at, ReadingSession.duration_seconds):
        if started_at is None:
            continue
        d = cal.py_day(int(started_at.replace(tzinfo=timezone.utc).timestamp())).isoformat()
        if d in out:
            out[d] += int(secs or 0)
    for c in clusters:
        d = cal.py_day(int(c.start)).isoformat()
        if d in out:
            out[d] += int(c.secs or 0)
    return out


@router.delete("/stats/sessions/{session_id}")
def delete_session(
    session_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Delete a single reading session owned by the current user."""
    session = (
        db.query(ReadingSession)
        .filter(ReadingSession.id == session_id, ReadingSession.user_id == current_user.id)
        .first()
    )
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    details = {"book_id": session.book_id, "seconds": session.duration_seconds,
               "started_at": session.started_at.isoformat() if session.started_at else None}
    db.delete(session)
    db.commit()
    audit(db, "session.deleted", user_id=current_user.id, username=current_user.username,
          resource_type="reading_session", resource_id=session_id, details=details)
    return {"ok": True}


@router.delete("/stats/imported-sessions")
def delete_imported_session(
    book_id: int = Query(...),
    start: int = Query(..., description="Cluster range_start (epoch seconds, inclusive)"),
    end: int = Query(..., description="Cluster range_end (epoch seconds, inclusive)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Delete one imported-history cluster: the user's own KOReader page-stat
    rows for a book within [start, end] — the range a `kind: "imported"` row
    from GET /stats/sessions carries. The accidental-open eraser: removes one
    sitting without touching the rest of the book's imported history (the
    per-book purge on BookDetailPage remains the wipe-everything tool).

    Deleting a cluster un-supersedes the live device sessions that overlapped
    it, so they resurface in the totals (they were "not counted" only because
    this imported history described the same sitting) — consistent with
    reconciliation; the session log shows them, and they can be deleted too.
    """
    from backend.models.ko_stats import PageStat

    if end < start:
        raise HTTPException(status_code=400, detail="Invalid range")
    deleted = (
        db.query(PageStat)
        .filter(
            PageStat.user_id == current_user.id,
            PageStat.book_id == book_id,
            PageStat.start_time >= start,
            PageStat.start_time <= end,
        )
        .delete(synchronize_session=False)
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="No imported history in that range")
    db.commit()
    audit(db, "imported_session.deleted", user_id=current_user.id,
          username=current_user.username, resource_type="ko_page_stats",
          resource_id=book_id,
          details={"book_id": book_id, "start": start, "end": end, "rows": deleted})
    return {"ok": True, "deleted_rows": deleted}


class TrimSessionRequest(BaseModel):
    duration_seconds: int


@router.patch("/stats/sessions/{session_id}")
def trim_session(
    session_id: int,
    body: TrimSessionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Shorten a runaway session (#150) without losing the reading it started
    with — a 15-minute read that idled for 8 hours trims back to 15 minutes.

    Trim only: the new duration must be shorter than the recorded one. This
    is a cleanup tool for idle time, not a session editor. ``ended_at`` moves
    back with it so the session's wall span matches the reading."""
    session = (
        db.query(ReadingSession)
        .filter(ReadingSession.id == session_id, ReadingSession.user_id == current_user.id)
        .first()
    )
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.duration_seconds is None:
        raise HTTPException(status_code=400, detail="Session has no duration to trim")
    if body.duration_seconds < 1:
        raise HTTPException(status_code=400, detail="Duration must be positive")
    if body.duration_seconds >= session.duration_seconds:
        raise HTTPException(status_code=400, detail="Trim can only shorten a session")

    details = {
        "book_id": session.book_id,
        "seconds_before": session.duration_seconds,
        "seconds_after": body.duration_seconds,
    }
    session.duration_seconds = body.duration_seconds
    if session.started_at is not None:
        session.ended_at = session.started_at + timedelta(seconds=body.duration_seconds)
    db.commit()
    audit(db, "session.trimmed", user_id=current_user.id, username=current_user.username,
          resource_type="reading_session", resource_id=session_id, details=details)
    return {"ok": True, "duration_seconds": body.duration_seconds}


# ── Dashboard persistence ────────────────────────────────────────────────────
# The customisable stats dashboard (boards/tiles/layouts) is stored per user as
# an opaque JSON blob — the frontend owns the shape, so catalog changes never
# need a backend change. Last write wins across devices.

_DASHBOARD_MAX_BYTES = 256 * 1024


class DashboardPayload(BaseModel):
    data: dict


@router.get("/stats/dashboard")
def get_dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    row = db.query(UserDashboard).filter(UserDashboard.user_id == current_user.id).first()
    return {"data": json.loads(row.data) if row else None}


@router.put("/stats/dashboard")
def put_dashboard(
    payload: DashboardPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    raw = json.dumps(payload.data, separators=(",", ":"))
    if len(raw.encode()) > _DASHBOARD_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Dashboard too large")
    row = db.query(UserDashboard).filter(UserDashboard.user_id == current_user.id).first()
    if row:
        row.data = raw
    else:
        db.add(UserDashboard(user_id=current_user.id, data=raw))
    db.commit()
    return {"ok": True}
