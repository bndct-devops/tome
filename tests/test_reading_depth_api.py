"""GET /api/stats/depth, /stats/depth/sittings and /stats/depth/book/{id}."""
from datetime import date, datetime, timedelta, timezone

import pytest

from backend.core.security import get_current_user, hash_password
from backend.models.book import BookChapter
from backend.models.chapter_stop import ChapterStop, ReadingBedtime
from backend.models.ko_stats import PageStat
from backend.models.library import Library
from backend.models.reader_turn import ReaderTurn
from backend.models.user import User

FIRST = date(2026, 5, 1)
NO_READING = {"one_more": 0, "until": None, "deep_seconds": 0, "seconds": 0}


def _at(d: date, hour: int, minute: int = 0) -> int:
    """UTC epoch; hour 24 and up is after midnight of the same night."""
    return int((datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
                + timedelta(hours=hour, minutes=minute)).timestamp())


def _read(db, user, book, start, pages, *, page=1, secs=60, total=1000):
    for i in range(pages):
        db.add(PageStat(user_id=user.id, book_id=book.id, page=page + i, total_pages=total,
                        start_time=start + i * secs, duration_seconds=secs, device="Reader"))
    db.flush()


def _turns(db, user, book, start, count, *, fraction, screen=0.01, secs=60, source="web"):
    """``count`` screens read on from ``fraction``."""
    for i in range(count):
        db.add(ReaderTurn(user_id=user.id, book_id=book.id, at=start + i * secs, seconds=secs,
                          fraction=fraction + i * screen, screen=screen, source=source))
    db.flush()


def _chapters(db, book, count=10):
    for i in range(count):
        db.add(BookChapter(book_id=book.id, idx=i, title=f"Chapter {i + 1}",
                           start_fraction=i / count, end_fraction=(i + 1) / count))
    db.flush()


def _seven_nights(db, user, book):
    """1 to 7 May: ten minutes each, lights out at 23:00."""
    for i in range(7):
        _read(db, user, book, _at(FIRST + timedelta(days=i), 22, 50), 10)


def _get(client, path="", **params):
    r = client.get(f"/api/stats/depth{path}", params=params)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def member(db, client):
    user = User(username="mina", email="mina@example.com", hashed_password=hash_password("x" * 12),
                is_active=True, is_admin=False, role="member", must_change_password=False)
    db.add(user)
    db.flush()
    client.app.dependency_overrides[get_current_user] = lambda: user
    return user


@pytest.fixture()
def hidden_book(db, make_book, admin_user):
    book = make_book(title="The Locked Cellar")
    lib = Library(name="Admin only", is_public=False, owner_id=admin_user[0].id)
    lib.books.append(book)
    db.add(lib)
    db.flush()
    return book


# ── /stats/depth ─────────────────────────────────────────────────────────────

def test_no_page_rows(client, make_book):
    book = make_book(title="The Glass Orchard")
    assert _get(client, days=0) == {"available": False, "deep": None, "one_more": None}
    assert _get(client, f"/book/{book.id}") == {"available": False, "deep": None, "one_more": None}
    assert _get(client, "/sittings", day="2026-05-01") == {"day": NO_READING, "sittings": []}


def test_deep_numbers(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    start = _at(FIRST, 21, 50)
    _read(db, admin_user[0], book, start, 30)                        # 1800 s, deep
    _read(db, admin_user[0], book, start + 1800 + 100, 10, page=31)  # 600 s, after a break

    deep = _get(client, days=0)["deep"]
    by_hour = {h["hour"]: (h["seconds"], h["deep_seconds"]) for h in deep.pop("by_hour")}
    assert deep == {
        "seconds": 1800, "total_seconds": 2400, "share": 0.75, "stretches": 2, "deep_stretches": 1,
        "typical_stretch_seconds": 1500,          # (1800^2 + 600^2) / 2400
        "breaks_per_hour": 1.5,
        "longest": {"seconds": 1800, "started_at": "2026-05-01T21:50:00Z",
                    "book_id": book.id, "title": "The Glass Orchard"},
    }
    assert len(by_hour) == 24
    assert by_hour[21] == (600, 600)
    assert by_hour[22] == (1800, 1200)
    assert by_hour[23] == (0, 0)


def test_one_more_chapter_after_the_usual_lights_out(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    _seven_nights(db, user, book)
    # The eighth night: page 100 of the first book comes at 22:40, too early.
    # A second book, from 00:20 to 01:00, passes its page 100 at 00:30.
    late = make_book(title="Harbour of Salt")
    _chapters(db, late)
    night = FIRST + timedelta(days=7)
    _read(db, user, book, _at(night, 22, 30), 60, page=90)
    _read(db, user, late, _at(night, 24, 20), 40, page=90)           # to 01:00, page 100 at 00:30

    one = _get(client, start="2026-05-01", end="2026-05-08")["one_more"]
    assert one["count"] == one["nights"] == 1
    assert one["reading_nights"] == 8
    assert one["usual_lights_out"] == "23:00"
    assert one["bedtime"] is None
    assert one["past_seconds"] == 30 * 60
    assert one["record"] == {"date": "2026-05-08", "count": 1, "until": "01:00",
                             "book_id": late.id, "title": "Harbour of Salt"}
    assert one["by_night"] == [{"date": "2026-05-08", "count": 1, "until": "01:00"}]
    assert one["top_books"] == [{"book_id": late.id, "title": "Harbour of Salt", "count": 1}]

    # The same figures on each book's own page.
    assert _get(client, f"/book/{late.id}")["one_more"] == {
        "count": 1, "nights": 1, "record": {"date": "2026-05-08", "count": 1, "until": "01:00"}}
    assert _get(client, f"/book/{book.id}")["one_more"] == {"count": 0, "nights": 0, "record": None}


def test_a_night_with_fewer_than_seven_before_it_has_no_events(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    for i in range(6):
        _read(db, user, book, _at(FIRST + timedelta(days=i), 22, 50), 10)
    _read(db, user, book, _at(FIRST + timedelta(days=6), 24, 0), 40, page=90)
    one = _get(client, days=0)["one_more"]
    assert one["count"] == 0
    assert one["record"] is None


def test_bedtime_overrides_the_usual_from_its_day_on(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    _seven_nights(db, user, book)
    # Two nights alike: page 100 at 23:10, after the usual 23:00.
    for i in (7, 8):
        _read(db, user, book, _at(FIRST + timedelta(days=i), 23, 0), 30, page=90)
    assert _get(client, days=0)["one_more"]["count"] == 2
    assert _get(client, days=0)["one_more"]["measured"] == "usual"

    # A bedtime of half past midnight from the second night on lets that one off.
    db.add(ReadingBedtime(user_id=user.id, minutes=30, effective_from=FIRST + timedelta(days=8)))
    db.flush()
    one = _get(client, days=0)["one_more"]
    assert [n["date"] for n in one["by_night"]] == ["2026-05-08"]
    assert one["bedtime"] == "00:30"
    # The range holds nights from before the bedtime and one after it.
    assert one["measured"] == "mixed"
    assert _get(client, start="2026-05-09", end="2026-05-09")["one_more"]["measured"] == "bedtime"
    # A range from before the bedtime was measured against the usual lights-out alone.
    assert _get(client, start="2026-05-08", end="2026-05-08")["one_more"]["measured"] == "usual"

    # A changed bedtime: the nights of the range were measured against two times.
    db.add(ReadingBedtime(user_id=user.id, minutes=23 * 60, effective_from=FIRST + timedelta(days=9)))
    _read(db, user, book, _at(FIRST + timedelta(days=9), 22, 0), 10, page=200)
    db.flush()
    assert _get(client, start="2026-05-09", end="2026-05-10")["one_more"]["measured"] == "mixed"
    assert _get(client, start="2026-05-10", end="2026-05-10")["one_more"]["measured"] == "bedtime"

    sitting = _get(client, "/sittings", day="2026-05-09")["sittings"][0]
    assert sitting["threshold"] == {"at": "2026-05-10T00:30:00Z", "clock": "00:30", "kind": "bedtime"}
    assert [e["one_more"] for e in sitting["chapter_ends"]] == [False]


def test_the_newest_nights_come_with_every_range(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _seven_nights(db, user, book)                                    # each ends at 23:00
    _read(db, user, book, _at(FIRST + timedelta(days=7), 24, 20), 10)   # ends 00:30
    _read(db, user, book, _at(FIRST + timedelta(days=8), 14, 0), 10)    # an afternoon is no night

    week = [{"date": (FIRST + timedelta(days=i)).isoformat(), "until": "23:00"} for i in range(7)]
    eight = week + [{"date": "2026-05-08", "until": "00:30"}]          # the night of the 8th, past midnight
    assert _get(client, days=0)["one_more"]["recent_nights"] == eight
    # A range without reading still has them: the control sits under an empty chart too.
    assert _get(client, start="2026-04-01", end="2026-04-02")["one_more"]["recent_nights"] == eight

    for i in range(9, 9 + 30):
        _read(db, user, book, _at(FIRST + timedelta(days=i), 21, 0), 10)    # ends 21:10
    recent = _get(client, days=0)["one_more"]["recent_nights"]
    assert [n["until"] for n in recent] == ["21:10"] * 30
    assert (recent[0]["date"], recent[-1]["date"]) == ("2026-05-10", "2026-06-08")


def test_nights_without_a_line_to_read_past_are_measured_against_nothing(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 22), 30)          # no seven nights, no bedtime
    assert _get(client, days=0)["one_more"]["measured"] is None


def test_a_range_picks_sittings_but_not_the_usual(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    _seven_nights(db, user, book)
    # 02:00 belongs to the reading day before.
    _read(db, user, book, _at(FIRST + timedelta(days=7), 26, 0), 30, page=90)

    data = _get(client, start="2026-05-08", end="2026-05-08")
    assert data["deep"]["total_seconds"] == 1800
    assert data["one_more"]["count"] == 1                            # needs the seven nights before
    assert data["one_more"]["usual_lights_out"] == "23:00"
    assert _get(client, start="2026-05-09", end="2026-05-09")["deep"]["total_seconds"] == 0


def test_an_empty_range(client, db, admin_user, make_book):
    _read(db, admin_user[0], make_book(title="The Glass Orchard"), _at(FIRST, 22), 10)
    data = _get(client, start="2026-06-01", end="2026-06-02")
    assert data["available"] is True
    assert data["deep"]["total_seconds"] == 0
    assert data["deep"]["share"] is None
    assert data["deep"]["longest"] is None
    assert data["one_more"]["count"] == 0
    assert data["one_more"]["stops_at_chapter_end_share"] is None


def test_days_counts_back_from_now(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    now = int(datetime.now(timezone.utc).timestamp())
    _read(db, admin_user[0], book, now - 3 * 86400, 10)
    _read(db, admin_user[0], book, now - 60 * 86400, 10)
    assert _get(client)["deep"]["total_seconds"] == 600              # 30 days by default
    assert _get(client, days=0)["deep"]["total_seconds"] == 1200


def test_unknown_page_counts_and_equal_starts(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    start = _at(FIRST, 22)
    _read(db, user, book, start, 10, total=0)
    db.add(PageStat(user_id=user.id, book_id=book.id, page=50, total_pages=0,
                    start_time=start, duration_seconds=60, device="Second reader"))
    db.flush()
    data = _get(client, days=0)
    assert data["deep"]["total_seconds"] == 660
    assert data["one_more"]["stops_at_chapter_end_share"] == 0
    sitting = _get(client, "/sittings", book_id=book.id)["sittings"][0]
    assert sum(s["seconds"] for s in sitting["segments"]) == 600


def test_stops_at_chapter_end_leaves_out_books_without_chapters(client, db, admin_user, make_book):
    user, _ = admin_user
    book, plain = make_book(title="The Glass Orchard"), make_book(title="Harbour of Salt")
    _chapters(db, book)
    _read(db, user, book, _at(FIRST, 12), 10, page=90)               # ends on page 99
    _read(db, user, book, _at(FIRST, 14), 10, page=140)              # ends mid-chapter
    _read(db, user, plain, _at(FIRST, 16), 10, page=90)
    assert _get(client, days=0)["one_more"]["stops_at_chapter_end_share"] == 0.5
    assert _get(client, "/sittings", book_id=plain.id)["sittings"][0]["chapter_ends"] == []


def test_a_sitting_across_four_in_the_morning_stays_in_its_night(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 27, 30), 60)           # 03:30 to 04:30
    data = _get(client, days=0)
    assert data["one_more"]["reading_nights"] == 1
    assert _get(client, "/sittings", day="2026-05-02") == {"day": NO_READING, "sittings": []}
    sitting = _get(client, "/sittings", day="2026-05-01")["sittings"][0]
    assert (sitting["started_at"], sitting["ended_at"]) == ("2026-05-02T03:30:00Z", "2026-05-02T04:30:00Z")


def test_a_night_past_four_in_the_morning_keeps_its_clock(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    _seven_nights(db, user, book)
    # 03:30 to 04:20: page 100 at 04:05, on the night of 8 May.
    _read(db, user, book, _at(FIRST + timedelta(days=7), 27, 30), 50, page=65)
    one = _get(client, days=0)["one_more"]
    assert one["by_night"] == [{"date": "2026-05-08", "count": 1, "until": "04:20"}]
    assert one["past_seconds"] == 15 * 60
    sitting = _get(client, "/sittings", day="2026-05-08")["sittings"][0]
    assert sitting["chapter_ends"] == [{"at": "2026-05-09T04:05:00Z", "title": "Chapter 1", "one_more": True}]

    # That night has a lights-out of its own: with it, 04:20 is the usual
    # once most nights end then.
    for i in range(8, 16):
        _read(db, user, book, _at(FIRST + timedelta(days=i), 27, 30), 50, page=300)
    assert _get(client, start="2026-05-17", end="2026-05-17")["one_more"]["usual_lights_out"] == "04:20"


def test_dst_change_with_a_zone(client, db, admin_user, make_book):
    # Vienna, night of 28 March: 01:30 local (00:30 UTC) to 03:30 local, one
    # hour of reading, because 02:00 to 03:00 does not exist.
    book = make_book(title="The Glass Orchard")
    start = int(datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc).timestamp())
    _read(db, admin_user[0], book, start, 60)
    data = _get(client, start="2026-03-28", end="2026-03-28", tz_offset=-120, tz="Europe/Vienna")
    hours = {h["hour"]: h["seconds"] for h in data["deep"]["by_hour"] if h["seconds"]}
    assert hours == {1: 1800, 3: 1800}
    assert data["one_more"]["reading_nights"] == 1


def test_taps_of_the_range(client, db, admin_user, make_book):
    user, _ = admin_user
    _read(db, user, make_book(title="The Glass Orchard"), _at(FIRST, 22), 10)
    for i, (at, choice) in enumerate([(_at(FIRST, 22), "more"), (_at(FIRST, 25), "night"),
                                      (_at(FIRST, 29), "more")]):      # 05:00, the next day
        db.add(ChapterStop(user_id=user.id, at=at, choice=choice, event_uuid=f"tap-{i}"))
    db.flush()
    assert _get(client, start="2026-05-01", end="2026-05-01")["one_more"]["taps"] \
        == {"more": 1, "night": 1, "stop": 0}


# ── /stats/depth/sittings ────────────────────────────────────────────────────

def test_a_sitting_as_a_picture(client, db, admin_user, make_book):
    user, _ = admin_user
    book, other = make_book(title="The Glass Orchard"), make_book(title="Harbour of Salt")
    _chapters(db, book)
    _seven_nights(db, user, book)
    night = FIRST + timedelta(days=7)
    start = _at(night, 23, 0)
    _read(db, user, book, start, 30, page=90)                         # page 100 at 23:10
    for i, (at, choice, book_id) in enumerate([
        (start - 120, "stop", None), (start + 600, "more", book.id), (start + 1920, "night", book.id),
        (start + 700, "more", other.id), (start - 121, "more", book.id),
    ]):
        db.add(ChapterStop(user_id=user.id, book_id=book_id, at=at, choice=choice, event_uuid=f"tap-{i}"))
    db.flush()

    assert _get(client, "/sittings", day="2026-05-08")["sittings"] == [{
        "book_id": book.id, "title": "The Glass Orchard", "date": "2026-05-08",
        "started_at": "2026-05-08T23:00:00Z", "ended_at": "2026-05-08T23:30:00Z",
        "seconds": 1800, "deep_seconds": 1800,
        "threshold": {"at": "2026-05-08T23:00:00Z", "clock": "23:00", "kind": "usual"},
        "segments": [{"state": "settling", "start": "2026-05-08T23:00:00Z", "seconds": 180},
                     {"state": "deep", "start": "2026-05-08T23:03:00Z", "seconds": 1620}],
        "chapter_ends": [{"at": "2026-05-08T23:10:00Z", "title": "Chapter 1", "one_more": True}],
        "taps": [{"at": "2026-05-08T22:58:00Z", "choice": "stop"},
                 {"at": "2026-05-08T23:10:00Z", "choice": "more"},
                 {"at": "2026-05-08T23:32:00Z", "choice": "night"}],
    }]


def test_threshold_is_left_out_far_from_the_sitting(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _seven_nights(db, user, book)
    day = FIRST + timedelta(days=7)
    _read(db, user, book, _at(day, 20, 40), 20)                       # ends 21:00, two hours before
    _read(db, user, book, _at(day, 12, 0), 20)
    noon, evening = _get(client, "/sittings", day=day.isoformat())["sittings"]
    assert noon["threshold"] is None
    assert evening["threshold"]["clock"] == "23:00"


def test_order_and_limit(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _seven_nights(db, user, book)

    def dates(**params):
        return [s["date"][-2:] for s in _get(client, "/sittings", **params)["sittings"]]

    assert dates(book_id=book.id, limit=3) == ["07", "06", "05"]
    assert dates(**{"from": "2026-05-02T00:00:00Z", "to": "2026-05-04T22:50:00Z"}) == ["02", "03", "04"]
    assert dates(**{"from": "2026-05-02T00:00:00", "to": "2026-05-05T00:49:59+02:00"}) == ["02", "03"]


@pytest.mark.parametrize("params", [
    {}, {"day": "2026-05-01", "book_id": 1}, {"from": "2026-05-01T00:00:00Z"}, {"to": "2026-05-01T00:00:00Z"},
    {"day": "May"}, {"from": "x", "to": "y"}, {"book_id": 1, "limit": 51},
    {"day": "2026-05-01", "from": "2026-05-01T00:00:00Z", "to": "2026-05-02T00:00:00Z"},
])
def test_sittings_wants_one_question(client, params):
    assert client.get("/api/stats/depth/sittings", params=params).status_code == 422


# ── The day's sums ───────────────────────────────────────────────────────────

def test_the_sums_of_a_reading_day(client, db, admin_user, make_book):
    user, _ = admin_user
    book, late = make_book(title="The Glass Orchard"), make_book(title="Harbour of Salt")
    _chapters(db, book)
    _chapters(db, late)
    _seven_nights(db, user, book)
    night = FIRST + timedelta(days=7)
    _read(db, user, book, _at(night, 14), 10, page=300)               # ten minutes in the afternoon
    _read(db, user, book, _at(night, 23, 0), 30, page=90)             # page 100 at 23:10
    _read(db, user, late, _at(night, 25, 0), 70, page=190)            # page 200 at 01:10, to 02:10

    data = _get(client, "/sittings", day="2026-05-08")
    assert data["day"] == {"one_more": 2, "until": "02:10", "deep_seconds": 6000, "seconds": 6600}
    assert len(data["sittings"]) == 3
    assert _get(client, "/sittings", day="2026-05-01")["day"] \
        == {"one_more": 0, "until": "23:00", "deep_seconds": 0, "seconds": 600}


def test_only_a_day_has_sums(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    _seven_nights(db, admin_user[0], book)
    window = {"from": "2026-05-01T00:00:00Z", "to": "2026-05-03T00:00:00Z"}
    for params in ({"book_id": book.id}, window):
        assert _get(client, "/sittings", **params).keys() == {"sittings"}


# ── Turns of the web reader ──────────────────────────────────────────────────

def test_turns_alone_are_enough(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    for i in range(7):
        _turns(db, user, book, _at(FIRST + timedelta(days=i), 22, 50), 10, fraction=0.31, screen=0.001)
    _turns(db, user, book, _at(FIRST + timedelta(days=7), 23, 0), 30, fraction=0.09, screen=0.001)

    data = _get(client, days=0)
    assert data["available"] is True
    assert (data["deep"]["total_seconds"], data["deep"]["seconds"]) == (7 * 600 + 1800, 1800)
    assert data["one_more"]["usual_lights_out"] == "23:00"
    assert data["one_more"]["by_night"] == [{"date": "2026-05-08", "count": 1, "until": "23:30"}]
    assert _get(client, f"/book/{book.id}")["one_more"]["count"] == 1

    answer = _get(client, "/sittings", day="2026-05-08")
    assert answer["day"] == {"one_more": 1, "until": "23:30", "deep_seconds": 1800, "seconds": 1800}
    sitting = answer["sittings"][0]
    assert [(s["state"], s["seconds"]) for s in sitting["segments"]] == [("settling", 180), ("deep", 1620)]
    assert sitting["chapter_ends"] == [{"at": "2026-05-08T23:10:00Z", "title": "Chapter 1", "one_more": True}]


def test_a_sitting_goes_on_from_the_e_reader_to_the_web(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    start = _at(FIRST, 21)
    _turns(db, admin_user[0], book, start + 900, 45, fraction=0.2, screen=0.002, secs=20)
    _read(db, admin_user[0], book, start, 15)
    sitting, = _get(client, "/sittings", book_id=book.id)["sittings"]
    assert (sitting["started_at"], sitting["ended_at"]) == ("2026-05-01T21:00:00Z", "2026-05-01T21:30:00Z")
    # 20 s a screen is the web reader's usual page: no flipping, one deep stretch.
    assert [(s["state"], s["seconds"]) for s in sitting["segments"]] == [("settling", 180), ("deep", 1620)]


def test_two_devices_at_once_both_count(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 21), 10)
    _turns(db, admin_user[0], book, _at(FIRST, 21), 10, fraction=0.2)
    assert _get(client, days=0)["deep"]["total_seconds"] == 1200
    sitting, = _get(client, "/sittings", book_id=book.id)["sittings"]
    assert sum(s["seconds"] for s in sitting["segments"]) == 600


def test_the_same_turns_give_the_same_answer_twice(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    _turns(db, admin_user[0], book, _at(FIRST, 21), 30, fraction=0.05, screen=0.0021)
    path = {"path": "/sittings", "day": "2026-05-01"}
    assert _get(client, **path) == _get(client, **path)
    assert db.query(ReaderTurn).count() == 30
    assert db.query(PageStat).count() == 0


def test_turns_without_a_screen_size_count_as_time_only(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    for i in range(30):
        db.add(ReaderTurn(user_id=admin_user[0].id, book_id=book.id, at=_at(FIRST, 21) + i * 60, seconds=60,
                          fraction=0.4 + i / 100, screen=0.0))
    db.flush()
    data = _get(client, days=0)
    assert data["deep"]["seconds"] == 1800
    assert data["one_more"]["stops_at_chapter_end_share"] == 0
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["chapter_ends"] == []


def test_the_turns_of_others_do_not_count(client, db, admin_user, member, make_book):
    book = make_book(title="The Glass Orchard")
    _turns(db, admin_user[0], book, _at(FIRST, 22), 30, fraction=0.1)
    assert _get(client, days=0)["available"] is False


# ── Visibility ───────────────────────────────────────────────────────────────

def test_a_hidden_book_gives_nothing_away(client, db, member, hidden_book, make_book):
    _chapters(db, hidden_book)
    _seven_nights(db, member, hidden_book)
    _read(db, member, hidden_book, _at(FIRST + timedelta(days=7), 23, 0), 30, page=90)

    data = _get(client, days=0)
    assert data["deep"]["longest"]["book_id"] is data["deep"]["longest"]["title"] is None
    assert data["one_more"]["record"]["book_id"] is data["one_more"]["record"]["title"] is None
    assert data["one_more"]["top_books"] == [{"book_id": None, "title": None, "count": 1}]

    sitting = _get(client, "/sittings", day="2026-05-08")["sittings"][0]
    assert sitting["book_id"] is sitting["title"] is None
    assert [e["title"] for e in sitting["chapter_ends"]] == [None]

    assert _get(client, "/sittings", book_id=hidden_book.id) == {"sittings": []}
    assert client.get(f"/api/stats/depth/book/{hidden_book.id}").status_code == 404
    assert client.get("/api/stats/depth/book/999999").status_code == 404


def test_only_the_own_reading_counts(client, db, admin_user, member, make_book):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 22), 30)
    assert _get(client, days=0)["available"] is False
    assert _get(client, f"/book/{book.id}")["available"] is False


# ── The history kept between requests ────────────────────────────────────────

@pytest.fixture()
def loads(monkeypatch):
    """How often the page rows were read from the database."""
    from backend.services import reading_depth
    calls = []
    real = reading_depth._load_rows

    def counted(db, user_id):
        calls.append(user_id)
        return real(db, user_id)

    monkeypatch.setattr(reading_depth, "_load_rows", counted)
    return calls


def test_the_rows_are_read_once_for_many_requests(client, db, admin_user, make_book, loads):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 22), 30)

    first = _get(client, "/sittings", day="2026-05-01")
    for day in ("2026-05-01", "2026-05-02", "2026-04-30"):
        _get(client, "/sittings", day=day)
    _get(client, days=0)
    _get(client, f"/book/{book.id}")

    assert len(loads) == 1
    assert _get(client, "/sittings", day="2026-05-01") == first


def test_a_new_page_row_is_seen_by_the_next_request(client, db, admin_user, make_book, loads):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 22), 10)
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 600

    _read(db, admin_user[0], book, _at(FIRST, 22, 10), 5, page=11)
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 900
    assert len(loads) == 2


def test_a_changed_or_removed_page_row_is_seen_by_the_next_request(client, db, admin_user, make_book, loads):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 22), 10)
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 600

    rows = db.query(PageStat).order_by(PageStat.start_time).all()
    rows[3].duration_seconds = 30
    db.flush()
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 570

    db.delete(rows[-1])
    db.flush()
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 510
    assert len(loads) == 3


def test_new_turns_of_the_web_reader_are_seen_by_the_next_request(client, db, admin_user, make_book, loads):
    book = make_book(title="The Glass Orchard")
    _turns(db, admin_user[0], book, _at(FIRST, 22), 10, fraction=0.1)
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 600

    _turns(db, admin_user[0], book, _at(FIRST, 22, 10), 5, fraction=0.2)
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["seconds"] == 900
    assert len(loads) == 2


def test_each_way_of_cutting_days_has_its_own_history(client, db, admin_user, make_book, loads):
    book = make_book(title="The Glass Orchard")
    _read(db, admin_user[0], book, _at(FIRST, 26), 10)      # 02:00 UTC on 2 May

    assert len(_get(client, "/sittings", day="2026-05-01")["sittings"]) == 1
    # Five hours west of UTC it is 21:00 on 1 May; five hours east, 07:00 on 2 May.
    assert len(_get(client, "/sittings", day="2026-05-01", tz_offset=300)["sittings"]) == 1
    assert len(_get(client, "/sittings", day="2026-05-02", tz_offset=-300)["sittings"]) == 1
    assert _get(client, "/sittings", day="2026-05-01", tz_offset=-300)["sittings"] == []
    assert len(loads) == 3


def test_a_bedtime_set_later_needs_no_new_read_of_the_rows(client, db, admin_user, make_book, loads):
    user, _ = admin_user
    book = make_book(title="The Glass Orchard")
    _chapters(db, book)
    _read(db, user, book, _at(FIRST, 22, 30), 60, page=90)
    assert _get(client, "/sittings", day="2026-05-01")["sittings"][0]["threshold"] is None

    db.add(ReadingBedtime(user_id=user.id, minutes=23 * 60, effective_from=FIRST))
    db.flush()
    sitting = _get(client, "/sittings", day="2026-05-01")["sittings"][0]
    assert sitting["threshold"]["kind"] == "bedtime"
    assert len(loads) == 1


def test_only_the_own_history_is_served(client, db, admin_user, make_book, loads):
    """Two users, one process: the kept history of one is never the other's."""
    from backend.services import reading_depth
    from backend.services.reading_day import DayCtx
    user, _ = admin_user
    other = User(username="mina", email="mina@example.com", hashed_password=hash_password("x" * 12),
                 is_active=True, is_admin=False, role="member", must_change_password=False)
    db.add(other)
    db.flush()
    book = make_book(title="The Glass Orchard")
    _read(db, user, book, _at(FIRST, 22), 10)
    _read(db, other, book, _at(FIRST, 20), 20)

    day = DayCtx(0, None)
    mine = reading_depth.ReadingDepth(db, user, day)
    theirs = reading_depth.ReadingDepth(db, other, day)
    assert [len(s.rows) for s in mine.sittings] == [10]
    assert [len(s.rows) for s in theirs.sittings] == [20]
    assert [len(s.rows) for s in reading_depth.ReadingDepth(db, user, day).sittings] == [10]
    assert loads == [user.id, other.id]


def test_signed_out(client):
    client.headers.pop("Authorization")
    for path in ("", "/sittings?day=2026-05-01", "/book/1"):
        assert client.get(f"/api/stats/depth{path}").status_code == 401
