"""Yearbook: GET /api/stats/yearbook, /years, /private and the service rules.

Every title and series here is invented. Most tests use 2025, a finished
year, so the range is the whole year whatever day the suite runs on; the
mid-year tests call the service with ``as_of`` so they never depend on
today. Without a ``tz`` the reading day is UTC with the 04:00 rollover.
"""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.core.security import create_access_token, hash_password
from backend.models.book import BookChapter
from backend.models.ko_stats import PageStat
from backend.models.library import Library
from backend.models.tome_sync import ReadingSession
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.services import yearbook as yb
from backend.services.reading_day import DayCtx

# Every test runs inside an open Yearbook season (tests/conftest.py:in_season);
# the closed season has its own tests in tests/test_yearbook_season.py.
pytestmark = pytest.mark.usefixtures("in_season")

Y = 2025
UTC = DayCtx(0, None)


def _session(db, user_id, book_id, start, secs=3600, p0=None, p1=None, device="kindle"):
    db.add(ReadingSession(user_id=user_id, book_id=book_id, started_at=start,
                          ended_at=start + timedelta(seconds=secs), duration_seconds=secs,
                          pages_turned=max(1, secs // 60), progress_start=p0, progress_end=p1,
                          device=device))
    db.flush()


def _epoch(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def _pages(db, user_id, book_id, start, first_page, n, total=100, per_page=60, device="kindle"):
    t = _epoch(start)
    for i in range(n):
        db.add(PageStat(user_id=user_id, book_id=book_id, page=first_page + i, total_pages=total,
                        start_time=t + i * per_page, duration_seconds=per_page, device=device))
    db.flush()


def _book(make_book, title, words=None, series=None, idx=None, cover=None):
    b = make_book(title=title, series=series, series_index=idx, cover_path=cover)
    if words is not None:
        b.word_count = words
    return b


def _status(db, user_id, book_id, status="read", finished_at=None, rating=None, rated_at=None):
    db.add(UserBookStatus(user_id=user_id, book_id=book_id, status=status, finished_at=finished_at,
                          rating=rating, rated_at=rated_at, updated_at=finished_at or datetime(Y, 1, 1)))
    db.flush()


def _member(db, name="yearbookmember"):
    u = User(username=name, email=f"{name}@example.com", hashed_password=hash_password("password123"),
             is_active=True, is_admin=False, role="member", must_change_password=False)
    db.add(u)
    db.flush()
    return u, {"Authorization": f"Bearer {create_access_token(subject=u.id)}"}


def _get(client, year=Y, headers=None, tz_offset=0, tz=None, private=None):
    url = f"/api/stats/yearbook?year={year}&tz_offset={tz_offset}"
    if tz:
        url += f"&tz={tz}"
    for p in private or []:
        url += f"&private={p}"
    r = client.get(url, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def _read_evenings(db, uid, bid, first_day: datetime, n, secs=3600, end=1.0):
    """n evenings in a row at ``first_day``'s time, progress spread evenly to ``end``."""
    for i in range(n):
        _session(db, uid, bid, first_day + timedelta(days=i), secs=secs,
                 p0=round(end * i / n, 4), p1=round(end * (i + 1) / n, 4))


# ── Rule 1: a sitting under five minutes never decides a start or an end ─────

def test_short_touch_does_not_stretch_the_book(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "The Glass Orchard", words=50_000)
    _read_evenings(db, user.id, b.id, datetime(Y, 3, 3, 20, 0), 5)
    # A 4-minute look seven weeks later, and a 2-minute one before.
    _session(db, user.id, b.id, datetime(Y, 4, 21, 20, 0), secs=240, p0=0.99, p1=1.0)
    _session(db, user.id, b.id, datetime(Y, 2, 1, 20, 0), secs=120, p0=0.0, p1=0.0)

    data = _get(client)
    (f,) = data["finished"]["books"]
    assert (f["book"], f["from"], f["to"]) == (b.id, "2025-03-03", "2025-03-07")
    fastest = data["spans"]["fastest"]
    assert fastest["book"] == b.id
    assert (fastest["total_days"], fastest["read_days"]) == (5, [0, 1, 2, 3, 4])
    assert fastest["days"] == round((4 * 86400 + 3600) / 86400, 2)
    # The touches still count in the total time and as sittings.
    assert data["totals"]["seconds"] == 5 * 3600 + 240 + 120
    assert data["totals"]["sittings"] == 7
    assert data["totals"]["real_sittings"] == 5


# ── Rule 2: finished from reading ────────────────────────────────────────────

def test_marked_read_without_reading_is_not_counted(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    read = _book(make_book, "Paper Harbour", words=50_000)
    _read_evenings(db, user.id, read.id, datetime(Y, 5, 1, 20, 0), 4)
    _status(db, user.id, read.id, finished_at=datetime(Y, 5, 4, 22, 0))
    only_marked = _book(make_book, "Marked Only", words=70_000)
    _status(db, user.id, only_marked.id, finished_at=datetime(Y, 6, 1, 12, 0))
    started = _book(make_book, "Marked Halfway", words=70_000)  # some reading, not to the end
    _session(db, user.id, started.id, datetime(Y, 6, 3, 20, 0), secs=3600, p0=0.0, p1=0.4)
    _status(db, user.id, started.id, finished_at=datetime(Y, 6, 4, 12, 0))

    data = _get(client)
    fin = data["finished"]
    assert data["basis"] == "reading"
    assert [f["book"] for f in fin["books"]] == [read.id]
    assert fin["books"][0]["marked"] is True
    assert (fin["count"], fin["never_marked"]) == (1, 0)
    assert fin["marked_no_reading"] == 1
    assert fin["marked_not_counted"] == 1
    assert str(only_marked.id) not in data["books"]
    assert data["totals"]["words"] == 50_000


def test_read_to_the_end_but_never_marked_is_counted(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Unmarked Tides", words=60_000)
    _read_evenings(db, user.id, b.id, datetime(Y, 7, 1, 20, 0), 4)

    fin = _get(client)["finished"]
    assert (fin["count"], fin["never_marked"]) == (1, 1)
    assert fin["books"][0]["marked"] is False
    assert fin["by_month"][6] == 1


def test_finish_needs_progress_and_a_plausible_speed(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    half = _book(make_book, "Halfway House", words=50_000)
    _read_evenings(db, user.id, half.id, datetime(Y, 8, 1, 20, 0), 3, end=0.96)
    skimmed = _book(make_book, "Skimmed Atlas", words=100_000)   # to the end in 20 minutes: 5000 wpm
    _session(db, user.id, skimmed.id, datetime(Y, 8, 10, 20, 0), secs=1200, p0=0.0, p1=1.0)
    slow = _book(make_book, "Left Open", words=30_000)            # 30k words in 5 hours: 100 wpm
    _read_evenings(db, user.id, slow.id, datetime(Y, 8, 14, 20, 0), 5)
    edge = _book(make_book, "Just In Time", words=36_000)        # 36k in 5 hours: 120 wpm, kept
    _read_evenings(db, user.id, edge.id, datetime(Y, 9, 1, 20, 0), 5)
    comic = _book(make_book, "Picture Volume")                    # no word count: no speed check
    _session(db, user.id, comic.id, datetime(Y, 8, 12, 20, 0), secs=900, p0=0.0, p1=0.98)

    fin = _get(client)["finished"]
    assert [f["book"] for f in fin["books"]] == [comic.id, edge.id]


def test_finished_in_the_year_of_its_last_real_sitting(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Turn of the Year", words=50_000)
    _session(db, user.id, b.id, datetime(Y - 1, 12, 30, 20, 0), secs=3 * 3600, p0=0.0, p1=0.6)
    _session(db, user.id, b.id, datetime(Y, 1, 2, 20, 0), secs=2 * 3600, p0=0.6, p1=1.0)

    fin = _get(client)["finished"]
    assert (fin["books"][0]["from"], fin["books"][0]["to"]) == ("2024-12-30", "2025-01-02")
    assert _get(client, year=Y - 1)["finished"] is None


def test_finished_from_page_stats(client: TestClient, make_book, admin_user, db: Session):
    """Imported page-stats carry the position; a live session they describe is not counted twice."""
    user, _ = admin_user
    b = _book(make_book, "Kindle Sketches", words=30_000)
    for i in range(3):
        _pages(db, user.id, b.id, datetime(Y, 9, 1 + i, 20, 0), first_page=1 + i * 34, n=34, total=100)
    _session(db, user.id, b.id, datetime(Y, 9, 1, 20, 0), secs=34 * 60, device="kindle")

    data = _get(client)
    assert data["totals"]["seconds"] == 3 * 34 * 60
    (f,) = data["finished"]["books"]
    assert (f["from"], f["to"]) == ("2025-09-01", "2025-09-03")


def test_a_user_with_statuses_only_falls_back_to_them(client: TestClient, make_book, db: Session):
    u, hdr = _member(db)
    a = _book(make_book, "Shelf Memory", words=80_000)
    b = _book(make_book, "Second Shelf")
    _status(db, u.id, a.id, finished_at=datetime(Y, 2, 14, 12, 0))
    _status(db, u.id, b.id, finished_at=datetime(Y, 9, 3, 12, 0))

    data = _get(client, headers=hdr)
    assert data["basis"] == "status"
    fin = data["finished"]
    assert [(f["book"], f["from"], f["to"]) for f in fin["books"]] == [(a.id, None, "2025-02-14"),
                                                                       (b.id, None, "2025-09-03")]
    assert fin["by_month"][1] == 1 and fin["by_month"][8] == 1
    assert (fin["marked_no_reading"], fin["marked_not_counted"]) == (0, 0)
    assert data["totals"]["seconds"] == 0 and data["totals"]["words"] == 80_000
    assert data["daily"] == []
    for key in ("eras", "gaps", "binges", "night", "spans", "pace", "comeback", "top_books"):
        assert data[key] is None, key
    years = client.get("/api/stats/yearbook/years", headers=hdr).json()
    assert years == {"years": [Y], "status_only": [Y]}


# ── Rule 3: eras ─────────────────────────────────────────────────────────────

def test_eras_merge_weeks_with_the_same_winner(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    a1 = _book(make_book, "Ember Road 1", series="Ember Road", idx=1)
    a2 = _book(make_book, "Ember Road 2", series="Ember Road", idx=2)
    b1 = _book(make_book, "Salt Kingdom 1", series="Salt Kingdom", idx=1)
    side = _book(make_book, "A Quiet Standalone")
    monday = datetime(Y, 3, 3, 20, 0)  # a Monday
    _session(db, user.id, a1.id, monday, secs=3 * 3600)
    _session(db, user.id, side.id, monday + timedelta(days=1), secs=3600)
    _session(db, user.id, a2.id, monday + timedelta(days=8), secs=2 * 3600)
    _session(db, user.id, b1.id, monday + timedelta(days=14), secs=2 * 3600)
    _session(db, user.id, side.id, monday + timedelta(days=21), secs=3 * 3600)  # a one-week detour
    _session(db, user.id, b1.id, monday + timedelta(days=28), secs=2 * 3600)

    eras = _get(client)["eras"]
    assert [(e["name"], e["series"], e["weeks"], e["from"], e["to"]) for e in eras["list"]] == [
        ("Ember Road", "Ember Road", 2, "2025-03-03", "2025-03-16"),
        ("Salt Kingdom", "Salt Kingdom", 1, "2025-03-17", "2025-03-23"),
        ("A Quiet Standalone", None, 1, "2025-03-24", "2025-03-30"),
        ("Salt Kingdom", "Salt Kingdom", 1, "2025-03-31", "2025-04-06"),
    ]
    assert eras["list"][0]["book"] == a1.id  # the lowest volume read
    assert eras["list"][0]["seconds"] == 5 * 3600
    assert eras["weeks"] == 5
    assert eras["mean_share"] == round((0.75 + 1 + 1 + 1 + 1) / 5, 3)


# ── Rule 4: gaps between volumes ─────────────────────────────────────────────

def test_a_peek_at_the_next_volume_is_not_a_handover(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    v = [_book(make_book, f"Copper Wings {i}", series="Copper Wings", idx=i) for i in range(1, 5)]
    _session(db, user.id, v[0].id, datetime(Y, 4, 1, 20, 0), secs=3600)       # ends 21:00
    _session(db, user.id, v[1].id, datetime(Y, 4, 1, 21, 1), secs=120)        # a 2-minute peek
    _session(db, user.id, v[1].id, datetime(Y, 4, 3, 20, 0), secs=3600)       # really starts here
    _session(db, user.id, v[2].id, datetime(Y, 4, 3, 21, 2), secs=2400)       # straight on
    _session(db, user.id, v[3].id, datetime(Y, 4, 5, 20, 0), secs=1800)       # 4 started ...
    _session(db, user.id, v[2].id, datetime(Y, 4, 6, 20, 0), secs=1800)       # ... before 3 was done

    gaps = _get(client)["gaps"]
    assert gaps["count"] == 2  # 3 -> 4 has no handover to measure
    assert gaps["under_5_min"] == 1
    first, second = gaps["list"]
    assert (first["from_index"], first["to_index"], first["from_book"], first["to_book"]) == (1, 2, v[0].id, v[1].id)
    assert first["seconds"] == 47 * 3600
    assert first["at"] == "2025-04-03T20:00"
    assert (second["seconds"], second["then_seconds"]) == (120, 2400)
    assert gaps["longest"]["to_book"] == v[1].id and gaps["longest_seconds"] == 47 * 3600
    assert gaps["quickest"]["to_book"] == v[2].id
    assert gaps["median_seconds"] == (47 * 3600 + 120) / 2


# ── Rule 5: binges ───────────────────────────────────────────────────────────

def test_binge_runs_of_close_volumes(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    vols = [_book(make_book, f"Moth Lantern {i}", series="Moth Lantern", idx=i) for i in range(1, 8)]
    start = datetime(Y, 10, 1, 20, 0)
    for i, v in enumerate(vols[:4]):  # one a day, 90 minutes each
        _session(db, user.id, v.id, start + timedelta(days=i), secs=5400)
    _session(db, user.id, vols[4].id, start + timedelta(days=9), secs=5400)   # five days later
    _session(db, user.id, vols[5].id, start + timedelta(days=10), secs=5400)  # next day
    _session(db, user.id, vols[6].id, start + timedelta(days=11), secs=1800)  # under an hour

    binges = _get(client)["binges"]
    assert [(b["volumes"], b["from"], b["to"]) for b in binges] == [(4, "2025-10-01", "2025-10-04"),
                                                                    (2, "2025-10-10", "2025-10-11")]
    b = binges[0]
    assert b["series"] == "Moth Lantern"
    assert b["books"] == [v.id for v in vols[:4]]
    assert b["days"] == 3 and b["days_per_volume"] == 0.75   # 20:00 on the 1st to 21:30 on the 4th
    assert b["seconds"] == 4 * 5400


def test_a_peek_does_not_start_a_binge_volume(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    v1 = _book(make_book, "Iron Bloom 1", series="Iron Bloom", idx=1)
    v2 = _book(make_book, "Iron Bloom 2", series="Iron Bloom", idx=2)
    _session(db, user.id, v1.id, datetime(Y, 5, 1, 20, 0), secs=5400)
    _session(db, user.id, v2.id, datetime(Y, 5, 1, 21, 40), secs=60)   # peek right after
    _session(db, user.id, v2.id, datetime(Y, 5, 20, 20, 0), secs=5400)  # read weeks later
    assert _get(client)["binges"] is None


def test_a_binge_across_new_year_shows_in_each_year_with_its_volumes(client: TestClient, make_book,
                                                                       admin_user, db: Session):
    user, _ = admin_user
    v = [_book(make_book, f"Frost Gate {i}", series="Frost Gate", idx=i) for i in range(1, 5)]
    _session(db, user.id, v[0].id, datetime(Y, 12, 28, 20, 0), secs=5400)
    _session(db, user.id, v[1].id, datetime(Y, 12, 30, 20, 0), secs=5400)
    _session(db, user.id, v[1].id, datetime(Y + 1, 1, 1, 20, 0), secs=3600)   # finished in January
    _session(db, user.id, v[2].id, datetime(Y + 1, 1, 2, 20, 0), secs=5400)
    _session(db, user.id, v[3].id, datetime(Y + 1, 1, 3, 20, 0), secs=5400)

    old = yb.yearbook(db, user, UTC, Y)["binges"]
    assert [b["books"] for b in old] == [[v[0].id, v[1].id]]
    new = yb.yearbook(db, user, UTC, Y + 1, as_of=date(Y + 1, 1, 10))["binges"]
    assert [(b["books"], b["from"]) for b in new] == [([v[1].id, v[2].id, v[3].id], "2025-12-30")]


def test_a_slow_run_of_volumes_is_not_a_binge(client: TestClient, make_book, admin_user, db: Session):
    """Volumes read one after another but a week apart each: close handovers,
    no binge pace. No run at that pace means no binges at all."""
    user, _ = admin_user
    vols = [_book(make_book, f"Slow Tide {i}", series="Slow Tide", idx=i) for i in range(1, 6)]
    start = datetime(Y, 3, 2, 20, 0)
    for i, v in enumerate(vols):  # each volume over a week of evenings, the next one the day after
        for k in range(7):
            _session(db, user.id, v.id, start + timedelta(days=7 * i + k), secs=1200)
    assert _get(client)["binges"] is None


def test_a_binge_at_pace_leads_over_a_bigger_slow_run(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    slow = [_book(make_book, f"Long Road {i}", series="Long Road", idx=i) for i in range(1, 7)]
    for i, v in enumerate(slow):  # 6 volumes, a volume every 6 days
        for k in range(6):
            _session(db, user.id, v.id, datetime(Y, 2, 2, 20, 0) + timedelta(days=6 * i + k), secs=900)
    quick = [_book(make_book, f"Bright Run {i}", series="Bright Run", idx=i) for i in range(1, 5)]
    for i, v in enumerate(quick):  # 4 volumes, one a day
        _session(db, user.id, v.id, datetime(Y, 6, 1, 20, 0) + timedelta(days=i), secs=5400)

    binges = _get(client)["binges"]
    assert [(b["series"], b["volumes"]) for b in binges] == [("Bright Run", 4), ("Long Road", 6)]
    assert binges[0]["days_per_volume"] <= yb.BINGE_MAX_DAYS_PER_VOLUME < binges[1]["days_per_volume"]


# ── Rule 6: latest night ─────────────────────────────────────────────────────

def test_latest_night(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    owl = _book(make_book, "Owl Hours")
    other = _book(make_book, "Daylight Errands")
    _session(db, user.id, owl.id, datetime(Y, 5, 10, 23, 0), secs=int(3.5 * 3600))   # to 02:30
    _session(db, user.id, owl.id, datetime(Y, 5, 12, 1, 0), secs=3 * 3600)           # 01:00 to 04:00
    _session(db, user.id, other.id, datetime(Y, 5, 12, 4, 10), secs=900)             # 10 min later: merges, to 04:25
    _session(db, user.id, owl.id, datetime(Y, 5, 14, 21, 0), secs=3600)              # 21:00 to 22:00
    _session(db, user.id, other.id, datetime(Y, 5, 16, 14, 0), secs=3600)            # afternoon
    _session(db, user.id, other.id, datetime(Y, 5, 17, 18, 30), secs=2 * 3600)       # starts 18:30: not a night
    _session(db, user.id, other.id, datetime(Y, 5, 18, 22, 0), secs=13 * 3600)       # ends 11:00: not a night
    _session(db, user.id, other.id, datetime(Y, 5, 20, 4, 30), secs=120)             # 2 minutes: ignored
    _session(db, user.id, owl.id, datetime(Y, 5, 22, 2, 0), secs=2 * 3600 + 600)     # to 04:10

    data = _get(client)
    n = data["night"]
    assert (n["start_at"], n["end_at"]) == ("2025-05-12T01:00", "2025-05-12T04:25")
    assert n["book"] == owl.id and n["books"] == [owl.id, other.id]
    assert n["seconds"] == 3 * 3600 + 900
    assert n["sittings"] == data["totals"]["sittings"] == 8
    # Night sittings that ended past midnight / after 03:00 / after 04:00.
    assert (n["after_midnight"], n["after_3"], n["after_4"]) == (3, 2, 2)


def test_latest_night_in_the_reader_timezone(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Midnight Ledger")
    _session(db, user.id, b.id, datetime(Y, 1, 20, 22, 0), secs=3600)  # UTC 22-23 = Berlin 23-00
    n = _get(client, tz="Europe/Berlin", tz_offset=-60)["night"]
    assert (n["start_at"], n["end_at"]) == ("2025-01-20T23:00", "2025-01-21T00:00")
    assert n["after_midnight"] == 1


def test_no_latest_night_without_a_sitting_past_midnight(client: TestClient, make_book, admin_user,
                                                         db: Session):
    user, _ = admin_user
    b = _book(make_book, "Lamp Hours")
    _session(db, user.id, b.id, datetime(Y, 3, 3, 21, 0), secs=5400)   # 21:00 to 22:30
    _session(db, user.id, b.id, datetime(Y, 3, 5, 22, 30), secs=5340)  # to 23:59
    assert _get(client)["night"] is None
    _session(db, user.id, b.id, datetime(Y, 3, 8, 23, 30), secs=3600)  # to 00:30
    n = _get(client)["night"]
    assert n["end_at"] == "2025-03-09T00:30" and n["after_midnight"] == 1


def test_a_private_night_past_midnight_does_not_make_a_visible_one(client: TestClient, make_book,
                                                                   admin_user, db: Session):
    """When only a private series ran past midnight, the latest visible night
    did not: there is no latest night to tell."""
    user, _ = admin_user
    secret = _book(make_book, "Whisper Volume 1", series=SECRET, idx=1)
    open_ = _book(make_book, "Harbor Lights 1", series="Harbor Lights", idx=1)
    _session(db, user.id, secret.id, datetime(Y, 4, 1, 23, 0), secs=2 * 3600)  # to 01:00
    _session(db, user.id, open_.id, datetime(Y, 4, 3, 21, 0), secs=3600)      # to 22:00
    assert _get(client)["night"]["book"] == secret.id
    assert _get(client, private=[SECRET])["night"] is None


# ── One more chapter ─────────────────────────────────────────────────────────

def _late_nights(make_book, db, uid):
    """Seven nights with lights out at 23:00, then three nights that run on: a
    private series passes 11 chapter ends (to 01:05), "The Glass Orchard" 7
    (to 00:25), "Paper Harbour" 4 (to 23:55). One page a minute, a chapter
    every ten pages."""
    quiet = _book(make_book, "Lamp Hours")  # no chapters: never counted
    for i in range(7):
        _pages(db, uid, quiet.id, datetime(Y, 1, 1 + i, 22, 50), 1 + 10 * i, 10, total=1000)
    secret = _book(make_book, "Whisper Volume 1", series=SECRET, idx=1, cover="secret-late.jpg")
    glass = _book(make_book, "The Glass Orchard", cover="glass.jpg")
    paper = _book(make_book, "Paper Harbour", cover="paper.jpg")
    for n, (b, pages) in enumerate(((secret, 120), (glass, 80), (paper, 50))):
        for c in range(100):
            db.add(BookChapter(book_id=b.id, idx=c, title=f"{b.title}, chapter {c + 1}",
                               start_fraction=c / 100, end_fraction=(c + 1) / 100))
        _pages(db, uid, b.id, datetime(Y, 1, 8 + n, 23, 5), 41, pages, total=1000)
    return secret, glass, paper


def test_one_more_chapter(make_book, admin_user, client: TestClient, db: Session):
    user, _ = admin_user
    secret, glass, paper = _late_nights(make_book, db, user.id)
    one = _get(client)["one_more"]
    assert one == {
        "count": 22, "nights": 3, "reading_nights": 10,
        "past_seconds": (111 + 71 + 41) * 60,  # from the first chapter end of each night on
        "record": {"date": "2025-01-08", "count": 11, "until": "01:05", "book": secret.id},
        "books": [{"book": secret.id, "count": 11}, {"book": glass.id, "count": 7},
                  {"book": paper.id, "count": 4}],
        "usual_lights_out": "23:00",
        "deep": {"share": 0.7812, "seconds": 250 * 60, "total_seconds": 320 * 60,
                 "longest": {"seconds": 120 * 60, "date": "2025-01-08", "book": secret.id}},
    }


@pytest.mark.parametrize("tz", [None, "Europe/Berlin"])
def test_one_more_equals_stats_for_the_same_range(make_book, admin_user, client: TestClient, db: Session, tz):
    user, _ = admin_user
    _late_nights(make_book, db, user.id)
    one = _get(client, tz=tz, tz_offset=-60 if tz else 0)["one_more"]
    stats = client.get("/api/stats/depth", params={
        "start": f"{Y}-01-01", "end": f"{Y}-12-31", "tz_offset": -60 if tz else 0, **({"tz": tz} if tz else {}),
    }).json()
    more, deep = stats["one_more"], stats["deep"]
    for key in ("count", "nights", "reading_nights", "past_seconds", "usual_lights_out"):
        assert one[key] == more[key], key
    assert one["count"] >= yb.ONE_MORE_MIN_COUNT
    rec = more["record"]
    assert one["record"] == {"date": rec["date"], "count": rec["count"], "until": rec["until"], "book": rec["book_id"]}
    assert one["books"] == [{"book": b["book_id"], "count": b["count"]} for b in more["top_books"][:3]]
    for key in ("share", "seconds", "total_seconds"):
        assert one["deep"][key] == deep[key], key
    assert (one["deep"]["longest"]["seconds"], one["deep"]["longest"]["book"]) == (
        deep["longest"]["seconds"], deep["longest"]["book_id"])


def test_one_more_counts_a_private_series_but_never_names_it(make_book, admin_user, client: TestClient, db: Session):
    user, _ = admin_user
    secret, glass, paper = _late_nights(make_book, db, user.id)
    full = _get(client)["one_more"]
    data = _get(client, private=[SECRET])
    red = data["one_more"]
    for key in ("count", "nights", "reading_nights", "past_seconds", "usual_lights_out"):
        assert red[key] == full[key], key
    assert red["deep"]["share"] == full["deep"]["share"]
    assert red["record"] == {"date": "2025-01-09", "count": 7, "until": "00:25", "book": glass.id}
    assert red["books"] == [{"book": glass.id, "count": 7}, {"book": paper.id, "count": 4}]
    assert red["deep"]["longest"] == {"seconds": 80 * 60, "date": "2025-01-09", "book": glass.id}
    assert _leaks(data, {SECRET}, {secret.title}, {secret.id}, {secret.cover_path}) == []
    # The panel offers the series, so it can be ticked there.
    assert SECRET in client.get(f"/api/stats/yearbook/private?year={Y}").json()["choices"]

    # Nothing visible at all: the counts stay, no book is named.
    glass.series = paper.series = SECRET
    db.flush()
    red = _get(client, private=[SECRET])["one_more"]
    assert (red["count"], red["record"], red["books"]) == (22, None, [])


def test_one_more_needs_ten_on_three_nights(make_book, admin_user, client: TestClient, db: Session, monkeypatch):
    user, _ = admin_user
    _late_nights(make_book, db, user.id)
    monkeypatch.setattr(yb, "ONE_MORE_MIN_COUNT", 22)
    assert _get(client)["one_more"]["count"] == 22
    monkeypatch.setattr(yb, "ONE_MORE_MIN_COUNT", 23)
    assert _get(client)["one_more"] is None
    monkeypatch.setattr(yb, "ONE_MORE_MIN_COUNT", 10)
    # Eighteen on two nights is not enough.
    db.query(PageStat).filter(PageStat.start_time >= _epoch(datetime(Y, 1, 10, 12))).delete()
    db.flush()
    assert _get(client)["one_more"] is None
    assert (yb.ONE_MORE_MIN_NIGHTS, yb.ONE_MORE_MIN_COUNT) == (3, 10)


def test_no_page_turns_no_one_more(make_book, admin_user, client: TestClient, db: Session):
    user, _ = admin_user
    b = _book(make_book, "The Glass Orchard")
    _read_evenings(db, user.id, b.id, datetime(Y, 3, 3, 23, 0), 12, secs=7200)
    data = _get(client)
    assert data["night"] and data["one_more"] is None
    # Page turns of another year do not count for this one.
    _late_nights(make_book, db, user.id)
    assert _get(client, year=Y - 1)["one_more"] is None


# ── Rule 7: fastest and longest ──────────────────────────────────────────────

def test_fastest_and_longest(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    quick = _book(make_book, "Lantern Weather", words=40_000)
    slow = _book(make_book, "The Long Ferry", words=90_000)
    no_words = _book(make_book, "Sketchbook")  # no word count: not compared
    _read_evenings(db, user.id, quick.id, datetime(Y, 2, 1, 20, 0), 2, secs=2 * 3600)
    for i in range(6):  # every fourth day
        _session(db, user.id, slow.id, datetime(Y, 6, 1, 20, 0) + timedelta(days=4 * i), secs=3600,
                 p0=i / 6, p1=(i + 1) / 6)
    _session(db, user.id, no_words.id, datetime(Y, 7, 1, 20, 0), secs=600, p0=0.0, p1=1.0)

    spans = _get(client)["spans"]
    assert spans["books"] == 2
    assert spans["fastest"]["book"] == quick.id
    assert spans["fastest"]["days"] == round((86400 + 2 * 3600) / 86400, 2)
    assert spans["longest"]["book"] == slow.id
    assert (spans["longest"]["total_days"], spans["longest"]["read_days"]) == (21, [0, 4, 8, 12, 16, 20])
    assert spans["longest"]["words"] == 90_000


# ── Rule 8: pace in words ────────────────────────────────────────────────────

def test_pace_after_dark_and_in_daylight(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Starlit Pages 1", words=100_000, series="Starlit Pages", idx=1)
    pos = 0.0
    for i in range(4):  # 22:00, 15% of the book an hour: 250 words a minute
        _session(db, user.id, b.id, datetime(Y, 3, 1 + 2 * i, 22, 0), secs=3600, p0=pos, p1=pos + 0.15)
        pos += 0.15
    for i in range(4):  # 10:00, 10% an hour: 166.7 words a minute
        _session(db, user.id, b.id, datetime(Y, 3, 2 + 2 * i, 10, 0), secs=3600, p0=pos, p1=pos + 0.1)
        pos += 0.1
    fast = _book(make_book, "Flip Book", words=100_000)    # 10% in 10 minutes: 1000 wpm, dropped
    _session(db, user.id, fast.id, datetime(Y, 3, 20, 22, 0), secs=600, p0=0.0, p1=0.1)
    crawl = _book(make_book, "Stuck Page", words=100_000)  # 0.5% in 10 minutes: 50 wpm, dropped
    _session(db, user.id, crawl.id, datetime(Y, 3, 21, 22, 0), secs=600, p0=0.0, p1=0.005)
    short = _book(make_book, "Short Look", words=100_000)  # under 10 minutes: not paced
    _session(db, user.id, short.id, datetime(Y, 3, 22, 22, 0), secs=540, p0=0.0, p1=0.02)
    lone = _book(make_book, "One Afternoon", words=100_000)  # 2 hours at 15:00: under the hour bar
    _session(db, user.id, lone.id, datetime(Y, 4, 1, 15, 0), secs=7200, p0=0.0, p1=0.2)

    p = _get(client)["pace"]
    assert p["dark_wpm"] == 250.0 and p["dark_seconds"] == 4 * 3600
    assert p["light_seconds"] == 6 * 3600
    assert p["light_wpm"] == round((40_000 + 20_000) * 60 / (6 * 3600), 1)
    assert [(h["hour"], h["wpm"]) for h in p["hours"]] == [(10, 166.7), (22, 250.0)]
    assert p["series"] == []  # under 10 hours
    assert p["within"] == [{"name": "Starlit Pages", "dark_wpm": 250.0, "light_wpm": 166.7,
                            "dark_seconds": 4 * 3600, "light_seconds": 4 * 3600}]


def test_pace_per_series_needs_ten_hours(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    long_ = _book(make_book, "Deep Tide 1", words=600_000, series="Deep Tide", idx=1)
    for i in range(10):  # ten hours at 300 wpm (18,000 words = 3% an hour)
        _session(db, user.id, long_.id, datetime(Y, 6, 1 + i, 22, 0), secs=3600, p0=0.03 * i, p1=0.03 * (i + 1))
    brief = _book(make_book, "Brief Light 1", words=100_000, series="Brief Light", idx=1)
    _session(db, user.id, brief.id, datetime(Y, 6, 20, 22, 0), secs=3 * 3600, p0=0.0, p1=0.5)

    p = _get(client)["pace"]
    assert p["series"] == [{"name": "Deep Tide", "wpm": 300.0, "seconds": 10 * 3600}]
    assert p["within"] == []  # no daylight reading at all


# ── Rule 9: the longest break and the way back ───────────────────────────────

def test_longest_break_and_the_way_back(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    a = _book(make_book, "Winter Map")
    back = _book(make_book, "Spring Return")
    peek = _book(make_book, "Pocket Almanac")
    _session(db, user.id, a.id, datetime(Y, 1, 10, 20, 0), secs=3600)
    _session(db, user.id, a.id, datetime(Y, 1, 20, 20, 0), secs=3600)
    _session(db, user.id, peek.id, datetime(Y, 3, 15, 19, 0), secs=60)   # a glance first
    _session(db, user.id, back.id, datetime(Y, 3, 15, 20, 0), secs=1800)
    _session(db, user.id, back.id, datetime(Y, 3, 16, 20, 0), secs=1800)

    c = _get(client)["comeback"]
    assert c == {"days": 53, "from": "2025-01-21", "to": "2025-03-15", "book": back.id,
                 "seconds_since": 3660}


def test_a_break_across_new_year_counts_whole(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Long Winter")
    _session(db, user.id, b.id, datetime(Y - 1, 12, 20, 20, 0), secs=3600)
    _session(db, user.id, b.id, datetime(Y, 1, 15, 20, 0), secs=3600)
    c = _get(client)["comeback"]
    assert (c["days"], c["from"], c["to"]) == (25, "2024-12-21", "2025-01-15")


# ── Days, streaks, totals for a finished year ────────────────────────────────

def test_basics_for_a_past_year(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    a = _book(make_book, "Field Notes", cover="field.jpg")
    b = _book(make_book, "River Index")
    _session(db, user.id, a.id, datetime(Y, 2, 3, 20, 0), secs=3600)   # a Monday
    _session(db, user.id, b.id, datetime(Y, 2, 3, 21, 30), secs=1800)
    _session(db, user.id, a.id, datetime(Y, 2, 4, 8, 0), secs=1200)
    _status(db, user.id, a.id, status="reading", rating=5, rated_at=datetime(Y, 2, 5, 9, 0))
    _status(db, user.id, b.id, status="reading", rating=3.5, rated_at=datetime(Y - 1, 12, 1, 9, 0))

    data = _get(client)
    t = data["totals"]
    # 21:00 to 21:30 is a 30-minute break: three sittings.
    assert (t["seconds"], t["sittings"], t["days_read"], t["days_total"]) == (6600, 3, 2, 365)
    assert data["range"] == {"from": "2025-01-01", "to": "2025-12-31", "is_current": False, "days": 365}
    assert len(data["daily"]) == 365 and data["daily"][33] == ["2025-02-03", 5400]
    assert data["best_day"] == {"date": "2025-02-03", "seconds": 5400,
                                "books": [{"book": a.id, "seconds": 3600}, {"book": b.id, "seconds": 1800}]}
    assert data["hours"][20] == 3600 and data["hours"][21] == 1800 and data["hours"][8] == 1200
    assert data["weekdays"][0] == 5400 and data["weekdays"][1] == 1200
    assert data["months"][1] == 6600
    assert data["streak"]["longest_days"] == 2 and data["streak"]["longest_start"] == "2025-02-03"
    assert data["top_books"][0] == {"book": a.id, "seconds": 4800}
    assert data["ratings"] == {"count": 1, "average": 5.0, "five_star_count": 1,
                               "five_star": [a.id], "top": [{"book": a.id, "rating": 5.0}]}
    assert data["projection"] is None  # a finished year has nothing to project
    entry = data["books"][str(a.id)]
    assert entry["title"] == "Field Notes"
    assert entry["cover"].startswith(f"/api/books/{a.id}/cover")
    assert data["books"][str(b.id)]["cover"] is None


def test_time_as_days_and_share_of_the_year(make_book, admin_user, db: Session):
    """The same reading as a share of the days so far while the year runs,
    and of the whole year once it is over."""
    user, _ = admin_user
    b = _book(make_book, "Clockwork Field")
    for i in range(10):  # 10 days of 6 h in January: 60 h
        _session(db, user.id, b.id, datetime(Y, 1, 1 + i, 9, 0), secs=6 * 3600)

    running = yb.yearbook(db, user, UTC, Y, as_of=date(Y, 1, 10))
    t = running["totals"]
    assert running["range"]["is_current"] is True
    assert (t["days_total"], t["full_days"], t["rest_hours"]) == (10, 2, 12)
    assert (t["share_of_year"], t["share_basis"]) == (0.25, "so_far")

    done = yb.yearbook(db, user, UTC, Y)
    t = done["totals"]
    assert done["range"]["is_current"] is False
    assert (t["share_of_year"], t["share_basis"]) == (round(60 / (365 * 24), 4), "year")


# ── Mid-year: nothing assumes December ───────────────────────────────────────

def test_a_mid_year_request_with_projection(make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Almanac of Small Things", words=60_000)
    _read_evenings(db, user.id, b.id, datetime(Y, 5, 1, 20, 0), 4)            # 4 h in May, finished
    _session(db, user.id, b.id, datetime(Y, 6, 20, 20, 0), secs=6000)        # in the last 60 days
    _session(db, user.id, b.id, datetime(Y, 7, 5, 20, 0), secs=9999)         # after the request day

    data = yb.yearbook(db, user, UTC, Y, as_of=date(Y, 6, 30))
    # 30 June has no reading yet: the range stops the day before.
    assert data["range"] == {"from": "2025-01-01", "to": "2025-06-29", "is_current": True, "days": 180}
    assert data["totals"]["seconds"] == 4 * 3600 + 6000
    assert data["finished"]["count"] == 1
    proj = data["projection"]
    window = 6000 + sum(3600 for d in range(1, 5) if date(Y, 5, d) >= date(Y, 6, 29) - timedelta(days=59))
    assert proj["last_day"] == "2025-06-29"
    assert proj["days_left"] == (date(Y, 12, 31) - date(Y, 6, 29)).days
    assert proj["rate_seconds_per_day"] == round(window / 60, 1)
    assert proj["total_seconds"] == round(data["totals"]["seconds"] + window / 60 * proj["days_left"])
    # A year that has not started has nothing in it.
    ahead = yb.yearbook(db, user, UTC, Y + 1, as_of=date(Y, 6, 30))
    assert ahead["basis"] == "none" and ahead["range"]["to"] is None


def test_no_projection_when_there_is_nothing_to_project(make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Summer Only")
    for i in range(20):  # 20 hours in March, nothing since
        _session(db, user.id, b.id, datetime(Y, 3, 1 + i, 20, 0), secs=3600)
    assert yb.yearbook(db, user, UTC, Y, as_of=date(Y, 9, 1))["projection"] is None
    # A trickle: 4 minutes a day over the last 60 days is under the floor.
    for i in range(60):
        _session(db, user.id, b.id, datetime(Y, 7, 3, 20, 0) + timedelta(days=i), secs=240)
    assert yb.yearbook(db, user, UTC, Y, as_of=date(Y, 9, 1))["projection"] is None
    # Ten more hours in July lift the rate over the floor.
    for i in range(10):
        _session(db, user.id, b.id, datetime(Y, 7, 5 + i, 9, 0), secs=3600)
    proj = yb.yearbook(db, user, UTC, Y, as_of=date(Y, 8, 31))["projection"]
    assert proj["rate_seconds_per_day"] == round((60 * 240 + 10 * 3600) / 60, 1)


def test_no_projection_without_recent_reading(make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Early Autumn")
    for i in range(25):  # an hour a day from 1 to 25 July
        _session(db, user.id, b.id, datetime(Y, 7, 1 + i, 20, 0), secs=3600)
    # 31 August: 25 h in the 60-day window (25 min a day), but none in the last 30 days.
    assert yb.yearbook(db, user, UTC, Y, as_of=date(Y, 8, 31))["projection"] is None
    assert yb.yearbook(db, user, UTC, Y, as_of=date(Y, 8, 20))["projection"] is not None


def test_days_count_from_the_first_recorded_reading(make_book, admin_user, db: Session):
    """A reader whose reading begins inside the year has the days counted from
    that day; a reader with reading the year before from 1 January."""
    user, _ = admin_user
    b = _book(make_book, "First Pages", words=200_000)
    for d in (5, 6, 8, 12):
        _session(db, user.id, b.id, datetime(Y, 11, d, 21, 0), secs=1800, p0=0.0, p1=0.1)
    data = yb.yearbook(db, user, UTC, Y, as_of=date(Y, 11, 25))
    t = data["totals"]
    assert data["range"]["to"] == "2025-11-24"
    assert (t["counted_from"], t["days_counted"], t["days_read"]) == ("2025-11-05", 20, 4)
    assert t["days_total"] == 328  # the heat grid still runs from 1 January
    assert t["books_started"] == 1 and data["finished"] is None
    # Reading the year before: counted from 1 January as before.
    _session(db, user.id, b.id, datetime(Y - 1, 12, 20, 21, 0), secs=1800)
    t = yb.yearbook(db, user, UTC, Y, as_of=date(Y, 11, 25))["totals"]
    assert (t["counted_from"], t["days_counted"]) == (None, 328)
    # A book started the year before is not started this year.
    assert t["books_started"] == 0


def test_current_year_stops_yesterday_without_reading_today(client: TestClient, make_book, admin_user,
                                                           db: Session):
    user, _ = admin_user
    today = UTC.today()
    if today.month == 1 and today.day <= 2:
        return  # nothing before yesterday in the year yet
    b = _book(make_book, "Daybook")
    _session(db, user.id, b.id, datetime.combine(today - timedelta(days=2), datetime.min.time())
             + timedelta(hours=12), secs=1800)
    data = _get(client, year=today.year)
    assert data["range"]["is_current"] is True
    assert data["range"]["to"] == (today - timedelta(days=1)).isoformat()
    assert data["totals"]["share_basis"] == "so_far"


# ── No data at all ───────────────────────────────────────────────────────────

def test_a_user_with_no_data(client: TestClient, db: Session):
    _u, hdr = _member(db)
    data = _get(client, headers=hdr)
    assert data["basis"] == "none"
    assert data["totals"]["seconds"] == 0 and data["totals"]["days_read"] == 0
    for key in ("streak", "best_day", "finished", "eras", "gaps", "binges", "night", "spans", "pace",
                "comeback", "projection", "ratings", "top_books", "top_series", "dna"):
        assert data[key] is None, key
    assert data["books"] == {} and data["daily"] == []
    years = client.get("/api/stats/yearbook/years", headers=hdr).json()
    assert years == {"years": [], "status_only": []}


def test_rejects_bad_year(client: TestClient):
    assert client.get("/api/stats/yearbook?year=abc").status_code == 422
    assert client.get("/api/stats/yearbook?year=12").status_code == 422


# ── Time zones ───────────────────────────────────────────────────────────────

def test_day_rollover_around_midnight_new_year(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Countdown Stories")
    # 00:30 in Berlin on 1 January is still the reading day of 31 December ...
    _session(db, user.id, b.id, datetime(Y, 12, 31, 23, 30), secs=1800)
    # ... 04:30 is the new year's first reading day.
    _session(db, user.id, b.id, datetime(Y + 1, 1, 1, 3, 30), secs=1200)

    old = _get(client, year=Y, tz="Europe/Berlin", tz_offset=-60)
    assert old["totals"]["seconds"] == 1800
    assert old["daily"][-1] == ["2025-12-31", 1800]
    new = yb.yearbook(db, user, DayCtx(-60, "Europe/Berlin"), Y + 1, as_of=date(Y + 1, 1, 1))
    assert new["daily"] == [[f"{Y + 1}-01-01", 1200]]
    assert new["totals"]["seconds"] == 1200
    # Without a zone (UTC), 23:30 is 31 December and 03:30 still belongs to it.
    assert _get(client, year=Y)["totals"]["seconds"] == 3000
    years = client.get("/api/stats/yearbook/years?tz=Europe/Berlin&tz_offset=-60").json()
    assert years["years"] == [Y + 1, Y]


# ── Visibility ───────────────────────────────────────────────────────────────

def test_a_book_the_user_cannot_see_is_left_out(client: TestClient, make_book, admin_user, db: Session):
    admin, _ = admin_user
    u, hdr = _member(db)
    hidden = _book(make_book, "Locked Archive", words=50_000)
    lib = Library(name="Admin only", is_public=False, owner_id=admin.id)
    db.add(lib)
    db.flush()
    hidden.libraries.append(lib)
    seen = _book(make_book, "Open Commons", words=50_000)
    # Late evenings, so the latest night (past midnight) has something to name.
    _read_evenings(db, u.id, hidden.id, datetime(Y, 6, 1, 23, 30), 4)
    _read_evenings(db, u.id, seen.id, datetime(Y, 6, 10, 23, 30), 4)

    data = _get(client, headers=hdr)
    assert [f["book"] for f in data["finished"]["books"]] == [seen.id]
    assert str(hidden.id) not in data["books"]
    assert all(b["book"] != hidden.id for b in data["top_books"])
    assert data["night"]["book"] == seen.id
    assert data["spans"]["fastest"]["book"] == seen.id
    # The user's own reading time stays in the totals, as on the Stats page.
    assert data["totals"]["seconds"] == 8 * 3600


def test_reading_data_is_the_current_users_own(client: TestClient, make_book, admin_user, db: Session):
    admin, _ = admin_user
    _u, hdr = _member(db)
    b = _book(make_book, "Someone Else's Book", words=50_000)
    _read_evenings(db, admin.id, b.id, datetime(Y, 6, 1, 20, 0), 4)
    data = _get(client, headers=hdr)
    assert data["totals"]["seconds"] == 0 and data["finished"] is None


# ── Keep private ─────────────────────────────────────────────────────────────

SECRET = "Velvet Cipher"


def _year_with_a_private_series(make_book, db, uid):
    """A year where the private series leads every page: the biggest binge,
    the first era, the latest night, the fastest book, the biggest day and
    the favourites; an open series comes second everywhere."""
    secret = [_book(make_book, f"Whisper Volume {i}", words=40_000, series=SECRET, idx=i,
                    cover=f"secret{i}.jpg") for i in range(1, 6)]
    open_ = [_book(make_book, f"Harbor Lights {i}", words=60_000, series="Harbor Lights", idx=i,
                   cover=f"open{i}.jpg") for i in range(1, 4)]
    start = datetime(Y, 1, 6, 1, 0)  # a Monday, late at night
    for i, b in enumerate(secret):  # a volume a day, 2 h 20 at 01:00..03:20: 285 wpm
        _session(db, uid, b.id, start + timedelta(days=i), secs=8400, p0=0.0, p1=1.0)
        _status(db, uid, b.id, status="reading", rating=5, rated_at=start + timedelta(days=i, hours=6))
    extras = _book(make_book, "Whisper Extras", series=SECRET, cover="secret-extras.jpg")
    _session(db, uid, extras.id, datetime(Y, 2, 10, 13, 0), secs=6 * 3600, p0=0.1, p1=0.2)  # biggest day
    secret.append(extras)
    later = datetime(Y, 4, 7, 21, 0)
    for i, b in enumerate(open_):  # a volume every second day, 3 h each at 21:00
        _read_evenings(db, uid, b.id, later + timedelta(days=2 * i), 1, secs=3 * 3600)
        _status(db, uid, b.id, status="read", finished_at=later + timedelta(days=2 * i, hours=3),
                rating=5, rated_at=later + timedelta(days=2 * i, hours=4))
    return secret, open_


def _leaks(payload, names, titles, ids, covers) -> list:
    """Every place in the payload where something of the private series shows."""
    ref_keys = {"book", "books", "from_book", "to_book", "five_star"}
    found = []

    def walk(o, path, key):
        if isinstance(o, dict):
            for k, v in o.items():
                if path == "/books" and k in {str(i) for i in ids}:
                    found.append((path, k))
                walk(v, f"{path}/{k}", k)
        elif isinstance(o, list):
            for n, v in enumerate(o):
                walk(v, f"{path}[{n}]", key)
        elif isinstance(o, str):
            for s in names | titles | covers:
                if s in o:
                    found.append((path, s))
            for i in ids:
                if f"/api/books/{i}/" in o:
                    found.append((path, i))
        elif isinstance(o, int) and not isinstance(o, bool) and key in ref_keys and o in ids:
            found.append((path, o))

    walk(payload, "", None)
    return found


def test_a_private_series_leaves_no_trace(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    secret, open_ = _year_with_a_private_series(make_book, db, user.id)
    full = _get(client)
    # Without the private list the series leads, so the test below means something.
    assert full["binges"][0]["series"] == SECRET
    assert full["eras"]["list"][0]["series"] == SECRET
    assert full["spans"]["fastest"]["book"] in {b.id for b in secret}
    assert full["night"]["book"] in {b.id for b in secret}

    red = _get(client, private=[SECRET])
    ids = {b.id for b in secret}
    assert _leaks(red, {SECRET}, {b.title for b in secret}, ids, {b.cover_path for b in secret}) == []
    assert _leaks(full, {SECRET}, set(), ids, set()) != []  # the walk does find them when present

    # Still counted everywhere it is a number.
    assert red["totals"] == full["totals"]
    assert red["daily"] == full["daily"] and red["hours"] == full["hours"]
    assert red["finished"]["count"] == full["finished"]["count"] == 8
    assert red["gaps"]["count"] == full["gaps"]["count"]
    assert red["ratings"]["five_star_count"] == full["ratings"]["five_star_count"] == 8
    assert red["night"]["after_3"] == full["night"]["after_3"]
    # The timelines show it as unnamed other reading.
    first_era = red["eras"]["list"][0]
    assert (first_era["other"], first_era["name"], first_era["book"]) == (True, None, None)
    others = [r for r in red["finished"]["books"] if r.get("other")]
    assert others == [{"book": None, "other": True, "from": "2025-01-05", "to": "2025-01-09"}]
    # Pages built around it move to the next series.
    assert [b["series"] for b in red["binges"]] == ["Harbor Lights"]
    assert red["spans"]["fastest"]["book"] in {b.id for b in open_}
    assert red["night"]["book"] in {b.id for b in open_}
    assert red["best_day"]["date"] == full["best_day"]["date"] and red["best_day"]["books"] == []
    assert set(red["ratings"]["five_star"]) == {b.id for b in open_}
    assert [s["name"] for s in red["top_series"]] == ["Harbor Lights"]
    assert all(g["series"] in (None, "Harbor Lights") for g in red["gaps"]["list"])
    assert red["gaps"]["longest"]["series"] == "Harbor Lights"


def test_the_private_choice_is_stored_per_user(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    secret, _open = _year_with_a_private_series(make_book, db, user.id)
    r = client.get(f"/api/stats/yearbook/private?year={Y}")
    # Most read in the year first (17.7 h against 9 h), not by name.
    assert r.json() == {"private": [], "choices": [SECRET, "Harbor Lights"]}

    r = client.put("/api/stats/yearbook/private", json={"series": [SECRET, "  ", SECRET]})
    assert r.status_code == 200 and r.json() == {"private": [SECRET]}
    assert client.get("/api/stats/yearbook/private").json() == {"private": [SECRET]}

    # The stored choice applies when the request names none ...
    stored = _get(client)
    assert _leaks(stored, {SECRET}, {b.title for b in secret}, {b.id for b in secret}, set()) == []
    # ... and an explicit empty list shows everything.
    assert _get(client, private=[""])["binges"][0]["series"] == SECRET

    # Another reader's choice is their own.
    _u, hdr = _member(db)
    assert client.get("/api/stats/yearbook/private", headers=hdr).json() == {"private": []}

    assert client.put("/api/stats/yearbook/private", json={"series": []}).json() == {"private": []}


def test_private_choices_are_ordered_by_reading_time_in_the_year(client: TestClient, make_book, db: Session, admin_user):
    user, _ = admin_user
    a = _book(make_book, "Amber Coast 1", series="Amber Coast", idx=1)
    z = _book(make_book, "Zinc Harbour 1", series="Zinc Harbour", idx=1)
    z2 = _book(make_book, "Zinc Harbour 2", series="Zinc Harbour", idx=2)
    m = _book(make_book, "Moss Lantern 1", series="Moss Lantern", idx=1)
    _session(db, user.id, a.id, datetime(Y, 3, 1, 20), secs=3600)
    _session(db, user.id, z.id, datetime(Y, 3, 2, 20), secs=1800)
    _session(db, user.id, z2.id, datetime(Y, 3, 3, 20), secs=3000)   # Zinc: 80 min over two volumes
    _session(db, user.id, m.id, datetime(Y, 3, 4, 20), secs=3600)    # a tie with Amber: by name
    _session(db, user.id, m.id, datetime(Y - 1, 6, 1, 20), secs=9 * 3600)  # another year: not counted
    r = client.get(f"/api/stats/yearbook/private?year={Y}")
    assert r.json()["choices"] == ["Zinc Harbour", "Amber Coast", "Moss Lantern"]


# ── Per-book facts for the hover label ────────────────────────────────────────

def test_book_entries_carry_the_years_facts(client: TestClient, make_book, admin_user, db: Session):
    """Each book entry says when it was read to the end in the year and how
    long it was read in the year; nothing it cannot back up, never a description."""
    user, _ = admin_user
    done = _book(make_book, "Copper Lanterns", words=60_000, series="Lantern Road", idx=2, cover="c.jpg")
    half = _book(make_book, "Unfinished Weather", words=200_000, cover="u.jpg")
    _read_evenings(db, user.id, done.id, datetime(Y, 3, 10, 20, 0), 4)      # to the end, last sitting 13 March
    _session(db, user.id, half.id, datetime(Y, 5, 2, 20, 0), secs=2700, p0=0.1, p1=0.3)

    data = _get(client)
    d, h = data["books"][str(done.id)], data["books"][str(half.id)]
    assert (d["finished_on"], d["seconds"]) == ("2025-03-13", 4 * 3600)
    assert (d["series"], d["index"]) == ("Lantern Road", 2)
    assert (h["finished_on"], h["seconds"]) == (None, 2700)
    for entry in data["books"].values():
        assert set(entry) == {"title", "author", "series", "index", "words", "cover", "color",
                              "finished_on", "seconds"}


def test_a_book_without_reading_in_the_year_has_no_seconds(client: TestClient, make_book, admin_user,
                                                          db: Session):
    """Rated this year but read last year: named (favourites), with no hours
    and no finish date for this year."""
    user, _ = admin_user
    old = _book(make_book, "Last Winter's Atlas", words=60_000)
    _read_evenings(db, user.id, old.id, datetime(Y - 1, 11, 3, 20, 0), 4)
    now = _book(make_book, "This Spring", words=60_000)
    _read_evenings(db, user.id, now.id, datetime(Y, 4, 3, 20, 0), 4)
    _status(db, user.id, old.id, status="read", rating=5, rated_at=datetime(Y, 2, 1, 9, 0))

    entry = _get(client)["books"][str(old.id)]
    assert (entry["finished_on"], entry["seconds"]) == (None, None)


# ── The one-star page ─────────────────────────────────────────────────────────

def test_one_star_books_of_the_year(client: TestClient, make_book, admin_user, db: Session):
    """Rated one star or lower in the year, most reading time first; two and
    one and a half stars never; a rating from another year never."""
    user, _ = admin_user
    rated = datetime(Y, 6, 1, 9, 0)
    long_read = _book(make_book, "The Long Grey Corridor", words=150_000, cover="g.jpg")
    _read_evenings(db, user.id, long_read.id, datetime(Y, 3, 3, 20, 0), 8, secs=5400)  # 12 h, to the end
    _status(db, user.id, long_read.id, status="read", rating=1.0, rated_at=rated)
    dropped = _book(make_book, "Abandoned Harbour", words=90_000)
    _session(db, user.id, dropped.id, datetime(Y, 4, 2, 20, 0), secs=3 * 3600, p0=0.0, p1=0.3)
    _status(db, user.id, dropped.id, status="reading", rating=0.5, rated_at=rated + timedelta(days=1))
    unread = _book(make_book, "Never Opened")
    _status(db, user.id, unread.id, status="unread", rating=1.0, rated_at=rated + timedelta(days=2))
    for title, stars, when in (("Two Stars Exactly", 2.0, rated), ("Almost Two", 1.5, rated),
                               ("One Star Last Year", 1.0, datetime(Y - 1, 12, 30, 9, 0))):
        b = _book(make_book, title)
        _session(db, user.id, b.id, datetime(Y, 5, 5, 20, 0), secs=20 * 3600, p0=0.0, p1=0.4)
        _status(db, user.id, b.id, status="reading", rating=stars, rated_at=when)

    one = _get(client)["one_star"]
    assert one == {"count": 3, "books": [
        {"book": long_read.id, "rating": 1.0, "seconds": 8 * 5400, "finished": True, "marked": True},
        {"book": dropped.id, "rating": 0.5, "seconds": 3 * 3600, "finished": False, "marked": False},
        {"book": unread.id, "rating": 1.0, "seconds": 0, "finished": False, "marked": False},
    ]}


def test_two_stars_make_no_one_star_page(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    b = _book(make_book, "Merely Disappointing")
    _session(db, user.id, b.id, datetime(Y, 5, 5, 20, 0), secs=3600)
    _status(db, user.id, b.id, status="reading", rating=2.0, rated_at=datetime(Y, 5, 6, 9, 0))
    data = _get(client)
    assert data["one_star"] is None
    assert data["ratings"]["count"] == 1


def test_one_star_list_is_capped(client: TestClient, make_book, admin_user, db: Session):
    user, _ = admin_user
    for i in range(8):
        b = _book(make_book, f"Grey Pamphlet {i}")
        _session(db, user.id, b.id, datetime(Y, 2, 1 + i, 20, 0), secs=600 * (i + 1))
        _status(db, user.id, b.id, status="reading", rating=1.0, rated_at=datetime(Y, 3, 1, 9, 0))
    one = _get(client)["one_star"]
    assert one["count"] == 8 and len(one["books"]) == yb.ONE_STAR_SHOWN
    assert [x["seconds"] for x in one["books"]] == [600 * k for k in range(8, 2, -1)]


def test_a_private_one_star_book_never_shows(client: TestClient, make_book, admin_user, db: Session):
    """Only private one-star books: no page. A private one beside a visible
    one: only the visible one, and the count leaves the private one out."""
    user, _ = admin_user
    secret = _book(make_book, "Whisper Volume 9", series=SECRET, idx=9, cover="secret9.jpg")
    _session(db, user.id, secret.id, datetime(Y, 2, 1, 20, 0), secs=9 * 3600, p0=0.0, p1=0.5)
    _status(db, user.id, secret.id, status="reading", rating=1.0, rated_at=datetime(Y, 2, 2, 9, 0))

    assert _get(client)["one_star"]["books"][0]["book"] == secret.id
    red = _get(client, private=[SECRET])
    assert red["one_star"] is None
    assert _leaks(red, {SECRET}, {secret.title}, {secret.id}, {secret.cover_path}) == []

    plain = _book(make_book, "Visible Dud")
    _session(db, user.id, plain.id, datetime(Y, 3, 1, 20, 0), secs=600)
    _status(db, user.id, plain.id, status="reading", rating=1.0, rated_at=datetime(Y, 3, 2, 9, 0))
    red = _get(client, private=[SECRET])
    assert red["one_star"] == {"count": 1, "books": [
        {"book": plain.id, "rating": 1.0, "seconds": 600, "finished": False, "marked": False}]}
    assert _leaks(red, {SECRET}, {secret.title}, {secret.id}, {secret.cover_path}) == []
    assert red["ratings"]["count"] == 2  # still counted where it is a number


def test_a_read_mark_alone_is_not_read_to_the_end(client: TestClient, make_book, admin_user, db: Session):
    """Marked read with little reading: marked, not finished (the page then
    never says "you read all of it")."""
    user, _ = admin_user
    b = _book(make_book, "Paper Copy Mostly")
    _session(db, user.id, b.id, datetime(Y, 3, 1, 20, 0), secs=1200, p0=0.0, p1=0.1)
    _status(db, user.id, b.id, status="read", finished_at=datetime(Y, 3, 9, 9, 0), rating=1.0,
            rated_at=datetime(Y, 3, 9, 9, 0))
    assert _get(client)["one_star"]["books"] == [
        {"book": b.id, "rating": 1.0, "seconds": 1200, "finished": False, "marked": True}]
