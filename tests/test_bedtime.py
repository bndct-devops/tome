"""The bedtime routes: web and plugin, the history behind them, the audit row."""
import json
from datetime import date

import pytest
from sqlalchemy.orm import Session

from backend.models.audit_log import AuditLog
from backend.models.chapter_stop import ReadingBedtime
from backend.models.tome_sync import ApiKey
from backend.services import bedtime
from backend.services.reading_day import DayCtx

PLUGIN_KEY = "tk_bedtime_plugin"


@pytest.fixture()
def plugin_headers(db: Session, admin_user) -> dict:
    db.add(ApiKey(user_id=admin_user[0].id, key_hash=ApiKey.hash_key(PLUGIN_KEY), label="t"))
    db.flush()
    return {"Authorization": f"Bearer {PLUGIN_KEY}"}


@pytest.fixture()
def today(monkeypatch):
    """Set the reading day the routes see."""
    def set_day(day: date) -> None:
        monkeypatch.setattr(DayCtx, "today", lambda _self: day)
    return set_day


def _audits(db: Session) -> list[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.action == "reading.bedtime_changed").order_by(AuditLog.id).all()


def test_off_until_set_then_off_again(client):
    assert client.get("/api/reading/bedtime").json() == {"bedtime": None}
    r = client.put("/api/reading/bedtime", json={"bedtime": "23:30"})
    assert r.status_code == 200
    assert r.json() == {"bedtime": "23:30"}
    assert client.get("/api/reading/bedtime").json() == {"bedtime": "23:30"}
    assert client.put("/api/reading/bedtime", json={"bedtime": None}).json() == {"bedtime": None}
    assert client.get("/api/reading/bedtime").json() == {"bedtime": None}


def test_after_midnight_time_round_trips(client):
    assert client.put("/api/reading/bedtime", json={"bedtime": "00:05"}).json() == {"bedtime": "00:05"}


@pytest.mark.parametrize("path", ["/api/reading/bedtime", "/api/tome-sync/bedtime"])
@pytest.mark.parametrize("body", [
    {"bedtime": "24:00"}, {"bedtime": "23:60"}, {"bedtime": "2330"}, {"bedtime": ""},
    {"bedtime": "late"}, {"bedtime": "-1:30"}, {"bedtime": 1410}, {},
])
def test_malformed_time_is_422_and_changes_nothing(client, db, plugin_headers, path, body):
    headers = plugin_headers if "tome-sync" in path else {}
    assert client.put(path, json=body, headers=headers).status_code == 422
    assert db.query(ReadingBedtime).count() == 0


def test_change_keeps_earlier_nights(client, db, admin_user, today):
    today(date(2026, 3, 1))
    client.put("/api/reading/bedtime", json={"bedtime": "23:30"})
    today(date(2026, 3, 10))
    client.put("/api/reading/bedtime", json={"bedtime": "00:30"})
    today(date(2026, 3, 20))
    client.put("/api/reading/bedtime", json={"bedtime": None})

    history = bedtime.history(db, admin_user[0].id)
    assert history.for_day(date(2026, 2, 28)) is None
    assert history.for_day(date(2026, 3, 1)) == 1410
    assert history.for_day(date(2026, 3, 9)) == 1410
    assert history.for_day(date(2026, 3, 10)) == 30
    assert history.for_day(date(2026, 3, 19)) == 30
    assert history.for_day(date(2026, 3, 20)) is None


def test_second_change_on_one_day_replaces_it(client, db, today):
    today(date(2026, 3, 1))
    client.put("/api/reading/bedtime", json={"bedtime": "23:30"})
    client.put("/api/reading/bedtime", json={"bedtime": "22:45"})
    rows = db.query(ReadingBedtime).all()
    assert [(r.minutes, r.effective_from) for r in rows] == [(1365, date(2026, 3, 1))]


@pytest.mark.parametrize("path", ["/api/reading/bedtime", "/api/tome-sync/bedtime"])
def test_offset_decides_the_day_it_holds_from(client, db, plugin_headers, path):
    headers = plugin_headers if "tome-sync" in path else {}
    client.put(path, params={"tz_offset": -840}, json={"bedtime": "23:00"}, headers=headers)
    assert db.query(ReadingBedtime).one().effective_from == DayCtx(-840).today()


def test_audit_has_old_and_new_and_only_real_changes(client, db, admin_user):
    client.put("/api/reading/bedtime", json={"bedtime": "23:30"})
    client.put("/api/reading/bedtime", json={"bedtime": "23:30"})
    client.put("/api/reading/bedtime", json={"bedtime": None})
    rows = _audits(db)
    assert [json.loads(r.details) for r in rows] == [
        {"old": None, "new": "23:30"}, {"old": "23:30", "new": None},
    ]
    assert {r.user_id for r in rows} == {admin_user[0].id}


def test_plugin_and_web_share_one_value(client, db, plugin_headers):
    r = client.put("/api/tome-sync/bedtime", json={"bedtime": "22:15"}, headers=plugin_headers)
    assert r.json() == {"bedtime": "22:15"}
    assert client.get("/api/reading/bedtime").json() == {"bedtime": "22:15"}
    client.put("/api/reading/bedtime", json={"bedtime": "23:45"})
    assert client.get("/api/tome-sync/bedtime", headers=plugin_headers).json() == {"bedtime": "23:45"}
    assert len(_audits(db)) == 2


def test_plugin_routes_refuse_a_reader_key_and_a_web_token(client, db, admin_user):
    reader_key = "tk_crosspoint_reader"
    db.add(ApiKey(user_id=admin_user[0].id, key_hash=ApiKey.hash_key(reader_key),
                  label="r", kind=ApiKey.KIND_READER))
    db.flush()
    for headers in ({"Authorization": f"Bearer {reader_key}"}, {}):
        assert client.get("/api/tome-sync/bedtime", headers=headers).status_code == 401
        assert client.put("/api/tome-sync/bedtime", json={"bedtime": "23:00"},
                          headers=headers).status_code == 401


def test_web_routes_need_a_sign_in(client):
    assert client.get("/api/reading/bedtime", headers={"Authorization": "Bearer nope"}).status_code == 401
