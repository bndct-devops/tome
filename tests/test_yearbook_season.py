"""Yearbook is seasonal: open 1 December to 31 January (and in the
introduction window), closed the rest of the year
(``backend/services/yearbook_offer.py:season_status``).

The date is set through ``yearbook_offer.today_for`` (the ``yearbook_day``
fixture), never the clock. Every title and series here is invented.
"""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.core.config import settings
from backend.models.instance_setting import InstanceSetting
from backend.models.library import ShareLink
from backend.models.notification import Notification
from backend.models.yearbook import YearbookPrivateSeries
from backend.services import yearbook_offer as yo
from backend.services.reading_day import DayCtx
from tests.test_yearbook import Y, _book, _read_evenings

UTC = DayCtx(0, None)
LONG_AGO = date(2020, 3, 1)
SHARE = f"/api/stats/yearbook/{Y}/share"
CLOSED_DAY = date(2026, 6, 15)
OPEN_DAY = date(2026, 12, 10)


@pytest.fixture(autouse=True)
def _fresh_cache():
    yo.reset_cache()
    yield
    yo.reset_cache()


def _introduce(db, day: date):
    db.add(InstanceSetting(key=yo.KEY_INTRODUCED, value=day.isoformat()))
    db.flush()


def _a_year(make_book, db, uid):
    b = _book(make_book, "Lantern Road 1", words=60_000, series="Lantern Road", idx=1, cover="lr1.jpg")
    _read_evenings(db, uid, b.id, datetime(Y, 3, 3, 20, 0), 4, secs=3600)
    return b


def _assert_closed(r, opens_on="2026-12-01"):
    assert r.status_code == 403, r.text
    assert r.json() == {
        "detail": f"Yearbook is available from 1 December to 31 January. It opens again on {opens_on}.",
        "reason": "out_of_season",
        "opens_on": opens_on,
    }


# ── The rule ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("today,is_open,opens_on", [
    (date(2026, 11, 30), False, date(2026, 12, 1)),
    (date(2026, 12, 1), True, None),
    (date(2026, 12, 31), True, None),     # the year rollover stays open
    (date(2027, 1, 1), True, None),
    (date(2027, 1, 31), True, None),
    (date(2027, 2, 1), False, date(2027, 12, 1)),
    (date(2028, 2, 29), False, date(2028, 12, 1)),  # a leap day is an ordinary closed day
    (date(2026, 6, 15), False, date(2026, 12, 1)),
])
def test_the_season_boundaries(today, is_open, opens_on):
    s = yo.season_status(today, LONG_AGO)
    assert (s.open, s.opens_on) == (is_open, opens_on)
    assert s.why == ("season" if is_open else None)


def test_the_introduction_window_opens_it_outside_the_season():
    intro = date(2026, 6, 1)
    assert yo.season_status(intro, intro).why == "introduction"
    assert yo.season_status(intro + timedelta(days=yo.INTRODUCTION_DAYS - 1), intro).open is True
    ended = yo.season_status(intro + timedelta(days=yo.INTRODUCTION_DAYS), intro)
    assert (ended.open, ended.opens_on) == (False, date(2026, 12, 1))
    assert yo.season_status(intro - timedelta(days=1), intro).open is False
    # An introduction running into December hands over to the season.
    late = date(2026, 11, 26)
    assert yo.season_status(date(2026, 11, 30), late).why == "introduction"
    assert yo.season_status(date(2026, 12, 1), late).why == "season"
    assert yo.season_status(date(2026, 12, 20), late).why == "season"


def test_without_an_introduction_day_only_the_season_counts():
    assert yo.season_status(CLOSED_DAY, None).open is False
    assert yo.season_status(date(2027, 1, 10), None).open is True


def test_always_opens_every_day_but_the_offer_keeps_its_season():
    s = yo.season_status(CLOSED_DAY, LONG_AGO, always=True)
    assert (s.open, s.why, s.opens_on) == (True, "always", None)
    assert yo.season_status(OPEN_DAY, LONG_AGO, always=True).why == "season"
    assert yo.offer_candidates(CLOSED_DAY, LONG_AGO) == []
    assert yo.offer_candidates(OPEN_DAY, LONG_AGO) == [(2026, True)]


def test_the_offer_is_empty_whenever_the_season_is_closed():
    day = date(2026, 1, 1)
    while day < date(2028, 1, 1):
        if not yo.season_status(day, LONG_AGO).open:
            assert yo.offer_candidates(day, LONG_AGO) == [], day
        else:
            assert yo.offer_candidates(day, LONG_AGO) != [], day
        day += timedelta(days=1)


# ── Routes while closed ──────────────────────────────────────────────────────

def test_every_yearbook_route_is_refused_while_closed(client: TestClient, db: Session, admin_user,
                                                     make_book, yearbook_day):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    _a_year(make_book, db, user.id)
    yearbook_day(CLOSED_DAY)

    _assert_closed(client.get(f"/api/stats/yearbook?year={Y}&tz_offset=0"))
    _assert_closed(client.get("/api/stats/yearbook"))
    _assert_closed(client.get("/api/stats/yearbook/years?tz_offset=0"))
    _assert_closed(client.get(f"/api/stats/yearbook/private?year={Y}"))
    _assert_closed(client.get("/api/stats/yearbook/private"))
    _assert_closed(client.put("/api/stats/yearbook/private?tz_offset=0", json={"series": ["Lantern Road"]}))
    assert db.query(YearbookPrivateSeries).count() == 0
    _assert_closed(client.post(SHARE, json={"tz_offset": 0}))
    _assert_closed(client.post(SHARE))
    assert db.query(ShareLink).filter_by(owner_id=user.id).count() == 0
    _assert_closed(client.post(f"{SHARE}/refresh", json={"tz_offset": 0}))

    # The offer route still answers (nothing offered, the season says closed).
    r = client.get("/api/stats/yearbook/offer?tz_offset=0")
    assert r.status_code == 200
    assert r.json() == {"offer": None, "season": {"open": False, "why": None, "opens_on": "2026-12-01"}}
    # The bell loads and makes no notice.
    assert client.get("/api/notifications?tz_offset=0").status_code == 200
    assert db.query(Notification).filter_by(user_id=user.id, kind=yo.NOTICE_KIND).count() == 0


def test_the_same_routes_work_while_open(client: TestClient, db: Session, admin_user, make_book, yearbook_day):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    _a_year(make_book, db, user.id)
    for day in (date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 31)):
        yearbook_day(day)
        assert client.get(f"/api/stats/yearbook?year={Y}&tz_offset=0").status_code == 200, day
        assert Y in client.get("/api/stats/yearbook/years?tz_offset=0").json()["years"]
        assert client.get(f"/api/stats/yearbook/private?year={Y}").status_code == 200
        assert client.put("/api/stats/yearbook/private?tz_offset=0", json={"series": []}).status_code == 200
        assert client.get("/api/stats/yearbook/offer?tz_offset=0").json()["season"]["open"] is True
    yearbook_day(date(2027, 1, 31))
    assert client.post(SHARE, json={"tz_offset": 0}).status_code == 201
    assert client.post(f"{SHARE}/refresh", json={"tz_offset": 0}).status_code == 200
    yearbook_day(date(2027, 2, 1))
    _assert_closed(client.get(f"/api/stats/yearbook?year={Y}"), opens_on="2027-12-01")
    yearbook_day(date(2026, 11, 30))
    _assert_closed(client.get(f"/api/stats/yearbook?year={Y}"))


def test_an_existing_link_keeps_working_while_closed(client: TestClient, db: Session, admin_user,
                                                    make_book, yearbook_day):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    _a_year(make_book, db, user.id)
    yearbook_day(date(2027, 1, 20))
    link = client.post(SHARE, json={"tz_offset": 0}).json()
    stored = db.query(ShareLink).filter_by(owner_id=user.id, year=Y).one().payload_json

    yearbook_day(date(2027, 3, 1))
    pub = client.get(f"/api/share/{link['token']}", headers={"Authorization": ""})
    assert pub.status_code == 200 and pub.json()["kind"] == "yearbook"
    assert client.get(SHARE).json()["token"] == link["token"]
    rows = client.get("/api/share-links").json()
    assert [r["kind"] for r in rows] == ["yearbook"]
    _assert_closed(client.post(f"{SHARE}/refresh", json={"tz_offset": 0}), opens_on="2027-12-01")
    _assert_closed(client.post(SHARE, json={"tz_offset": 0}), opens_on="2027-12-01")
    db.expire_all()
    assert db.query(ShareLink).filter_by(owner_id=user.id, year=Y).one().payload_json == stored

    # Revoke works both ways while closed.
    assert client.delete(f"/api/share-links/{rows[0]['id']}").status_code == 200
    assert client.get(f"/api/share/{link['token']}", headers={"Authorization": ""}).status_code == 404
    yearbook_day(date(2027, 1, 20))
    again = client.post(SHARE, json={"tz_offset": 0}).json()
    yearbook_day(date(2027, 3, 1))
    assert client.delete(SHARE).status_code == 200
    assert client.get(f"/api/share/{again['token']}", headers={"Authorization": ""}).status_code == 404


# ── Mid-session changes ──────────────────────────────────────────────────────

def test_a_story_open_at_midnight_on_31_january(client: TestClient, db: Session, admin_user,
                                               make_book, yearbook_day):
    """The story loaded on 31 January; its next request on 1 February is
    refused with the closed reason (the page turns into the closed page)."""
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    _a_year(make_book, db, user.id)
    yearbook_day(date(2026, 1, 31))
    assert client.get(f"/api/stats/yearbook?year={Y}").status_code == 200
    yearbook_day(date(2026, 2, 1))
    _assert_closed(client.get(f"/api/stats/yearbook?year={Y}"))
    _assert_closed(client.put("/api/stats/yearbook/private", json={"series": ["Lantern Road"]}))


def test_the_introduction_window_ending_mid_session(client: TestClient, db: Session, admin_user,
                                                   make_book, yearbook_day):
    user, _ = admin_user
    intro = date(2026, 6, 1)
    _introduce(db, intro)
    _a_year(make_book, db, user.id)
    yearbook_day(intro + timedelta(days=yo.INTRODUCTION_DAYS - 1))
    assert client.get(f"/api/stats/yearbook?year={Y}").status_code == 200
    assert client.get("/api/stats/yearbook/offer").json()["season"] == {
        "open": True, "why": "introduction", "opens_on": None}
    yearbook_day(intro + timedelta(days=yo.INTRODUCTION_DAYS))
    _assert_closed(client.get(f"/api/stats/yearbook?year={Y}"))
    _assert_closed(client.get("/api/stats/yearbook/years"))


def test_a_server_without_an_introduction_day(client: TestClient, db: Session, admin_user,
                                             make_book, yearbook_day):
    """The first request stores today as the introduction day, so a server
    that just got Yearbook is open for the window, then closes."""
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    assert db.get(InstanceSetting, yo.KEY_INTRODUCED) is None
    yearbook_day(CLOSED_DAY)
    assert client.get("/api/stats/yearbook/years").status_code == 200
    assert db.get(InstanceSetting, yo.KEY_INTRODUCED).value == CLOSED_DAY.isoformat()
    yearbook_day(CLOSED_DAY + timedelta(days=yo.INTRODUCTION_DAYS))
    _assert_closed(client.get("/api/stats/yearbook/years"))


def test_a_notice_from_the_season_leads_to_the_closed_answer(client: TestClient, db: Session, admin_user,
                                                            make_book, yearbook_day):
    """The bell notice made in January still links to its year; clicked in
    February the story answers closed (the page shows the closed page)."""
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    _a_year(make_book, db, user.id)
    yearbook_day(date(2026, 1, 5))
    client.get("/api/notifications?tz_offset=0")
    notes = db.query(Notification).filter_by(user_id=user.id, kind=yo.NOTICE_KIND).all()
    assert [n.link for n in notes] == [f"/yearbook/{Y}"]
    yearbook_day(date(2026, 2, 3))
    _assert_closed(client.get(f"/api/stats/yearbook?year={Y}&tz_offset=0"))


# ── TOME_YEARBOOK_ALWAYS ─────────────────────────────────────────────────────

def test_always_on_keeps_every_route_open_but_offers_nothing_mid_year(
        client: TestClient, db: Session, admin_user, make_book, yearbook_day, monkeypatch):
    user, _ = admin_user
    _introduce(db, LONG_AGO)
    _a_year(make_book, db, user.id)
    yearbook_day(CLOSED_DAY)
    monkeypatch.setattr(settings, "yearbook_always", True)

    assert client.get(f"/api/stats/yearbook?year={Y}").status_code == 200
    assert Y in client.get("/api/stats/yearbook/years").json()["years"]
    assert client.get(f"/api/stats/yearbook/private?year={Y}").status_code == 200
    assert client.put("/api/stats/yearbook/private", json={"series": []}).status_code == 200
    assert client.post(SHARE, json={"tz_offset": 0}).status_code == 201
    assert client.post(f"{SHARE}/refresh", json={"tz_offset": 0}).status_code == 200
    r = client.get("/api/stats/yearbook/offer").json()
    assert r == {"offer": None, "season": {"open": True, "why": "always", "opens_on": None}}
    client.get("/api/notifications?tz_offset=0")
    assert db.query(Notification).filter_by(user_id=user.id, kind=yo.NOTICE_KIND).count() == 0
    # In December the card and the notice come as usual.
    yearbook_day(date(2025, 12, 10))
    assert client.get("/api/stats/yearbook/offer").json()["offer"] == {"year": 2025, "running": True, "reading": True}


def test_always_off_is_the_default_and_closes(client: TestClient, db: Session, yearbook_day):
    assert settings.yearbook_always is False
    _introduce(db, LONG_AGO)
    yearbook_day(CLOSED_DAY)
    _assert_closed(client.get("/api/stats/yearbook/years"))
