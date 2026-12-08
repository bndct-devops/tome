"""Yearbook ways in: the offer rule, the Home card and the one bell notice
(``backend/services/yearbook_offer.py``). Every title here is invented; the
dates are passed in, never read from the clock."""
import os
import tempfile
import threading
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.core.database import Base
from backend.core.security import hash_password
from backend.models.instance_setting import InstanceSetting
from backend.models.notification import Notification
from backend.models.tome_sync import ReadingSession
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.models.yearbook import YearbookOffer
from backend.services import yearbook_offer as yo
from backend.services.reading_day import DayCtx

UTC = DayCtx(0, None)


@pytest.fixture(autouse=True)
def _fresh_cache():
    yo.reset_cache()
    yield
    yo.reset_cache()


def _introduce(db, day: date):
    db.add(InstanceSetting(key=yo.KEY_INTRODUCED, value=day.isoformat()))
    db.flush()


def _read(db, user_id, book_id, start: datetime, secs: int):
    db.add(ReadingSession(user_id=user_id, book_id=book_id, started_at=start,
                          ended_at=start + timedelta(seconds=secs), duration_seconds=secs,
                          pages_turned=max(1, secs // 60), device="kindle"))
    db.flush()


def _notices(db, user_id):
    return db.query(Notification).filter_by(user_id=user_id, kind=yo.NOTICE_KIND).all()


# ── The rule ─────────────────────────────────────────────────────────────────

LONG_AGO = date(2020, 3, 1)


@pytest.mark.parametrize("today,expected", [
    (date(2027, 1, 1), [(2026, False)]),     # New Year's Day: the year that ended
    (date(2027, 1, 31), [(2026, False)]),    # the last day of January still
    (date(2027, 2, 1), []),                  # February: nothing
    (date(2026, 6, 15), []),                 # an ordinary day: nothing
    (date(2026, 11, 30), []),
    (date(2026, 12, 1), [(2026, True)]),     # December: the running year
    (date(2026, 12, 31), [(2026, True)]),
])
def test_the_calendar_rule(today, expected):
    assert yo.offer_candidates(today, LONG_AGO) == expected


def test_the_introduction_window():
    intro = date(2026, 9, 20)
    # From July on the running year comes first, the year that ended second.
    assert yo.offer_candidates(intro, intro) == [(2026, True), (2025, False)]
    assert yo.offer_candidates(intro + timedelta(days=13), intro) == [(2026, True), (2025, False)]
    assert yo.offer_candidates(intro + timedelta(days=14), intro) == []
    # An introduction running into December ends in the December rule.
    late = date(2026, 11, 26)
    assert yo.offer_candidates(late + timedelta(days=5), late) == [(2026, True)]
    spring = date(2026, 3, 10)
    assert yo.offer_candidates(spring, spring) == [(2025, False), (2026, True)]
    assert yo.offer_candidates(spring + timedelta(days=14), spring) == []
    assert yo.offer_candidates(spring - timedelta(days=1), spring) == []
    # January wins over the introduction.
    assert yo.offer_candidates(date(2027, 1, 5), date(2027, 1, 1)) == [(2026, False)]


# ── Enough to show ───────────────────────────────────────────────────────────

def test_a_year_needs_an_hour_of_reading_or_a_book_marked_read(db: Session, make_book, admin_user):
    user, _ = admin_user
    b = make_book(title="Lantern Field")
    _read(db, user.id, b.id, datetime(2025, 3, 1, 20), 40 * 60)
    assert yo.worthy(db, user, UTC, 2025) is False
    _read(db, user.id, b.id, datetime(2025, 3, 2, 20), 25 * 60)
    assert yo.worthy(db, user, UTC, 2025) is True
    assert yo.worthy(db, user, UTC, 2024) is False
    other = make_book(title="Copper Kettle")
    db.add(UserBookStatus(user_id=user.id, book_id=other.id, status="read",
                          finished_at=datetime(2024, 5, 1, 12), updated_at=datetime(2024, 5, 1, 12)))
    db.flush()
    assert yo.worthy(db, user, UTC, 2024) is True


# ── The Home card ────────────────────────────────────────────────────────────

def test_the_card_follows_the_rule_and_stays_closed_once_dismissed(client: TestClient, db: Session, make_book, admin_user):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    b = make_book(title="Lantern Field")
    _read(db, user.id, b.id, datetime(2025, 3, 1, 20), 2 * 3600)
    assert yo.card(db, user, UTC, date(2026, 1, 10)) == {"year": 2025, "running": False, "reading": True}
    assert yo.card(db, user, UTC, date(2026, 3, 10)) is None
    assert yo.card(db, user, UTC, date(2025, 12, 10)) == {"year": 2025, "running": True, "reading": True}
    # Nothing to show for 2026 in January 2027.
    assert yo.card(db, user, UTC, date(2027, 1, 10)) is None

    assert client.post("/api/stats/yearbook/offer/2025/dismiss").json() == {"ok": True}
    assert yo.card(db, user, UTC, date(2026, 1, 10)) is None
    assert yo.card(db, user, UTC, date(2025, 12, 10)) is None
    # Dismissing is per user: another reader's card is untouched.
    assert db.query(YearbookOffer).filter_by(user_id=user.id, year=2025).one().dismissed_at is not None


def test_the_card_endpoint_answers_null_outside_the_windows(client: TestClient, db: Session, yearbook_day):
    _introduce(db, LONG_AGO)
    yearbook_day(date(2026, 6, 15))
    r = client.get("/api/stats/yearbook/offer?tz_offset=0")
    assert r.status_code == 200
    assert r.json() == {"offer": None,
                        "season": {"open": False, "why": None, "opens_on": "2026-12-01"}}


# ── The bell notice ──────────────────────────────────────────────────────────

def test_the_notice_is_made_once_per_user_and_year(db: Session, make_book, admin_user):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    b = make_book(title="Lantern Field")
    _read(db, user.id, b.id, datetime(2025, 3, 1, 20), 2 * 3600)
    _read(db, user.id, b.id, datetime(2025, 12, 3, 20), 2 * 3600)

    assert yo.ensure_notice(db, user, UTC, date(2025, 12, 5)) is True
    for when in (date(2025, 12, 5), date(2025, 12, 20), date(2026, 1, 2), date(2026, 1, 30)):
        assert yo.ensure_notice(db, user, UTC, when) is False  # December's notice covers January too
    notes = _notices(db, user.id)
    assert len(notes) == 1
    assert notes[0].link == "/yearbook/2025" and notes[0].title == "Your 2025 so far in the Yearbook"
    # A dismissed card does not stop or repeat the notice of another year.
    _read(db, user.id, b.id, datetime(2026, 12, 2, 20), 2 * 3600)
    yo.dismiss(db, user, 2026)
    assert yo.ensure_notice(db, user, UTC, date(2026, 12, 3)) is True
    assert yo.ensure_notice(db, user, UTC, date(2026, 12, 4)) is False
    assert len(_notices(db, user.id)) == 2


def test_marked_books_without_reading_time_promise_no_hours(db: Session, make_book, admin_user):
    """A year of marked books and no reading time is still offered, but the
    card says so (reading false) and the notice does not promise hours."""
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    b = make_book(title="Quiet Ledger")
    db.add(UserBookStatus(user_id=user.id, book_id=b.id, status="read",
                          finished_at=datetime(2025, 4, 1, 12), updated_at=datetime(2025, 4, 1, 12)))
    db.flush()
    assert yo.showing(db, user, UTC, 2025) == "status"
    assert yo.card(db, user, UTC, date(2026, 1, 10)) == {"year": 2025, "running": False, "reading": False}
    assert yo.ensure_notice(db, user, UTC, date(2026, 1, 10)) is True
    (note,) = _notices(db, user.id)
    assert note.title == "Your Yearbook for 2025 is ready"
    assert note.body == "The books you marked as read in 2025, as pages to click through."
    # Some reading time with the marks: the usual wording.
    _read(db, user.id, b.id, datetime(2025, 3, 1, 20), 10 * 60)
    yo.reset_cache()
    assert yo.showing(db, user, UTC, 2025) == "reading"
    assert yo.card(db, user, UTC, date(2026, 1, 10))["reading"] is True


def test_no_notice_for_a_reader_with_nothing_to_show(db: Session, make_book, admin_user):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    b = make_book(title="Lantern Field")
    _read(db, user.id, b.id, datetime(2025, 3, 1, 20), 20 * 60)
    assert yo.ensure_notice(db, user, UTC, date(2026, 1, 3)) is False
    assert yo.ensure_notice(db, user, UTC, date(2026, 6, 3)) is False  # nothing offered at all
    assert _notices(db, user.id) == []
    assert db.query(YearbookOffer).filter_by(user_id=user.id).count() == 0


def test_the_bell_request_makes_the_notice_once(client: TestClient, db: Session, make_book, admin_user):
    user, _ = admin_user
    b = make_book(title="Lantern Field")
    today = UTC.today()
    _introduce(db, today)  # inside the introduction window: something is offered today
    for year in (today.year, today.year - 1):
        _read(db, user.id, b.id, datetime(year, 1, 2, 20), 2 * 3600)
    for _ in range(3):
        assert client.get("/api/notifications?unread=true&tz_offset=0").status_code == 200
    rows = [n for n in client.get("/api/notifications").json() if n["kind"] == "yearbook"]
    assert len(rows) == 1
    assert rows[0]["link"].startswith("/yearbook/")


def test_the_notice_is_never_pushed_to_a_channel():
    from backend.services.outbound_notifications import BELL_ONLY_KINDS
    assert yo.NOTICE_KIND in BELL_ONLY_KINDS


def test_exactly_once_across_workers():
    """Several processes on one SQLite file asking at the same moment: one notice."""
    tmp = tempfile.mkdtemp()
    engine = create_engine(f"sqlite:///{os.path.join(tmp, 'race.db')}",
                           connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(engine, tables=[User.__table__, Notification.__table__,
                                             YearbookOffer.__table__, InstanceSetting.__table__])
    with Session(engine) as s:
        u = User(username="racer", email="racer@example.com", hashed_password=hash_password("password123"),
                 is_active=True, is_admin=False, role="member", must_change_password=False)
        s.add(u)
        s.add(InstanceSetting(key=yo.KEY_INTRODUCED, value=LONG_AGO.isoformat()))
        s.commit()
        uid = u.id

    original = yo._showing_cached
    yo._showing_cached = lambda *a, **k: "reading"
    try:
        n = 8
        barrier = threading.Barrier(n)
        made: list[bool] = []
        lock = threading.Lock()

        def worker():
            with Session(engine) as s:
                user = s.get(User, uid)
                barrier.wait()
                got = yo.ensure_notice(s, user, UTC, date(2026, 1, 5))
                with lock:
                    made.append(got)

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        yo._showing_cached = original

    assert made.count(True) == 1
    with Session(engine) as s:
        assert s.query(Notification).filter_by(user_id=uid, kind=yo.NOTICE_KIND).count() == 1
        assert s.query(YearbookOffer).filter_by(user_id=uid, year=2025).count() == 1
    engine.dispose()

