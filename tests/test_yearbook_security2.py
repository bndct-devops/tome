"""Yearbook: regression tests for the second security review (see
DECISIONS.md, "Security review").

1. The Keep private choices are the series of every book the payload can
   name (also books rated in the year but read earlier, and a status-only
   year), so ticking every choice leaves no named series anywhere.
2. ``series_key`` folds invisible characters, compatibility forms and dashes.
3. A series name longer than SERIES_NAME_MAX that is an offered choice can be
   ticked.
4. The cap on Yearbook links holds against parallel creates.
5. Rows cut at 512 by older servers match also when the cut split a
   decomposed character.
7. HEAD on the share page and its picture answers like GET, without a body.

Every title and series here is invented.
"""
import json
import threading
import unicodedata
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from starlette.testclient import TestClient

from backend.api.share import YEARBOOK_MAX_LINKS_PER_USER
from backend.api.yearbook import SERIES_NAME_MAX
from backend.core.database import Base, _set_wal_mode, get_db
from backend.core.security import create_access_token, hash_password
from backend.models.book import Book
from backend.models.instance_setting import InstanceSetting
from backend.models.library import ShareLink
from backend.models.tome_sync import ReadingSession
from backend.models.user import User
from backend.models.yearbook import YearbookPrivateSeries
from backend.services import yearbook_offer as yo
from backend.services.yearbook import series_key
from tests.test_yearbook import Y, _book, _session, _status

pytestmark = pytest.mark.usefixtures("in_season")

STATUS_YEAR = Y - 2  # a year with books only marked read


@pytest.fixture(autouse=True)
def _fresh_cache():
    yo.reset_cache()
    yield
    yo.reset_cache()


def _full_year(make_book, db, uid) -> dict[str, list]:
    """Every block populated, each by a different series."""
    out: dict[str, list] = {}
    # Binge, eras, gaps, latest night, fastest and longest, top books and series.
    out["Copper Run"] = [_book(make_book, f"Copper Run {i}", words=40_000, series="Copper Run", idx=i,
                               cover=f"cr{i}.jpg") for i in range(1, 4)]
    start = datetime(Y, 1, 6, 1, 0)
    for i, b in enumerate(out["Copper Run"]):
        _session(db, uid, b.id, start + timedelta(days=i), secs=8400, p0=0.0, p1=1.0)
    out["Slow Meadow"] = [_book(make_book, "Slow Meadow 1", words=200_000, series="Slow Meadow", idx=1,
                                cover="sm.jpg")]
    for d in range(6):
        _session(db, uid, out["Slow Meadow"][0].id, datetime(Y, 2, 2 + 3 * d, 20, 0), secs=5400,
                 p0=d / 6, p1=(d + 1) / 6)
    # The way back after a long break: the book picked up that day.
    out["Return Path"] = [_book(make_book, "Return Path 1", words=50_000, series="Return Path", idx=1,
                                cover="rp.jpg")]
    _session(db, uid, out["Return Path"][0].id, datetime(Y, 7, 10, 20, 0), secs=3600, p0=0.0, p1=0.3)
    # Read in an earlier year, rated in this one: one star and favourites.
    out["Lamp Orchard"] = [_book(make_book, "Lamp Orchard 1", words=50_000, series="Lamp Orchard", idx=1,
                                 cover="lo.jpg")]
    out["Pear Lantern"] = [_book(make_book, "Pear Lantern 1", words=50_000, series="Pear Lantern", idx=1,
                                 cover="pl.jpg")]
    for b, rating, day in ((out["Lamp Orchard"][0], 1, 1), (out["Pear Lantern"][0], 5, 2)):
        _session(db, uid, b.id, datetime(Y - 1, 5, day, 20, 0), secs=7200, p0=0.0, p1=1.0)
        _status(db, uid, b.id, status="read", finished_at=datetime(Y - 1, 5, day, 22, 0), rating=rating,
                rated_at=datetime(Y, 3, day, 12, 0))
    # A year with books only marked read.
    out["Marked Shelf"] = [_book(make_book, "Marked Shelf 1", words=50_000, series="Marked Shelf", idx=1,
                                 cover="ms.jpg")]
    _status(db, uid, out["Marked Shelf"][0].id, status="read", finished_at=datetime(STATUS_YEAR, 5, 1, 12, 0))
    return out


def _named_series(payload: dict) -> set[str]:
    """Every series the payload names, as keys: in ``books`` and in every
    block that carries a series name."""
    names = {b["series"] for b in payload["books"].values() if b.get("series")}
    for e in (payload.get("eras") or {}).get("list", []):
        if e.get("series"):
            names.add(e["series"])
    for g in (payload.get("gaps") or {}).get("list", []):
        if g.get("series"):
            names.add(g["series"])
    for b in payload.get("binges") or []:
        names.add(b["series"])
    for s in payload.get("top_series") or []:
        names.add(s["name"])
    pace = payload.get("pace") or {}
    names |= {s["name"] for s in pace.get("series", []) + pace.get("within", [])}
    return {series_key(n) for n in names}


@pytest.mark.parametrize("year", [Y, STATUS_YEAR])
def test_every_named_series_is_a_choice(client: TestClient, db: Session, admin_user, make_book, year):
    user, _ = admin_user
    books = _full_year(make_book, db, user.id)
    payload = client.get(f"/api/stats/yearbook?year={year}").json()
    if year == Y:
        # The fixture means something: every block that names a book has one.
        for block in ("best_day", "finished", "eras", "gaps", "binges", "night", "spans", "comeback",
                      "ratings", "one_star", "top_books", "top_series"):
            assert payload[block], block
        assert payload["one_star"]["books"][0]["book"] == books["Lamp Orchard"][0].id
        assert payload["ratings"]["five_star"]
    else:
        assert payload["basis"] == "status"
        assert payload["finished"]["books"][0]["book"] == books["Marked Shelf"][0].id
    choices = client.get(f"/api/stats/yearbook/private?year={year}").json()["choices"]
    named = _named_series(payload)
    assert named and named <= {series_key(c) for c in choices}

    # Ticking every choice: no book of a series, no series name, anywhere.
    assert client.put("/api/stats/yearbook/private", json={"series": choices}).status_code == 200
    red = client.get(f"/api/stats/yearbook?year={year}").json()
    assert _named_series(red) == set()
    link = client.post(f"/api/stats/yearbook/{year}/share", json={"tz_offset": 0})
    assert link.status_code == 201, link.text
    pub = client.get(f"/api/share/{link.json()['token']}", headers={"Authorization": ""}).json()["yearbook"]
    assert _named_series(pub) == set()
    text = json.dumps(pub, ensure_ascii=False)
    for series, bs in books.items():
        assert series not in text
        for b in bs:
            assert b.title not in text and f"/api/books/{b.id}/" not in text and str(b.id) not in pub["books"]


# ── 2. Spellings series_key folds ────────────────────────────────────────────

@pytest.mark.parametrize("variant", [
    pytest.param("Lamp​Orchard-Tales", id="zero-width-space"),
    pytest.param("Lamp‍Orchard-Tales", id="zero-width-joiner"),
    pytest.param("Lamp­Orchard-Tales", id="soft-hyphen"),
    pytest.param("﻿LampOrchard-Tales", id="byte-order-mark"),
    pytest.param("ＬａｍｐＯｒｃｈａｒｄ-Tales", id="full-width"),
    pytest.param("LampOrchard–Tales", id="en-dash"),
    pytest.param("LampOrchard−Tales", id="minus-sign"),
])
def test_invisible_and_compatibility_spellings_are_one_series(client: TestClient, db: Session, admin_user,
                                                             make_book, variant):
    user, _ = admin_user
    plain = _book(make_book, "Orchard Plain", words=40_000, series="LampOrchard-Tales", idx=1, cover="p.jpg")
    other = _book(make_book, "Orchard Variant", words=40_000, series=variant, idx=2, cover="v.jpg")
    _session(db, user.id, plain.id, datetime(Y, 3, 1, 20, 0), secs=7200)
    _session(db, user.id, other.id, datetime(Y, 3, 2, 20, 0), secs=3600)
    choices = client.get(f"/api/stats/yearbook/private?year={Y}").json()["choices"]
    assert choices == ["LampOrchard-Tales"]
    client.put("/api/stats/yearbook/private", json={"series": choices})
    red = client.get(f"/api/stats/yearbook?year={Y}").json()
    assert "Orchard" not in json.dumps(red, ensure_ascii=False)


def test_series_key_is_idempotent_and_keeps_old_rows():
    samples = ["Copper Gate ", "Cáfé", "Ｆｕｌｌ", "a​­b", "x—y",
               "ﬁre", "① One", "Lamp Оrchard", "STRASSE", "Straße"]
    for s in samples:
        assert series_key(series_key(s)) == series_key(s)
    # What the first fix matched still matches.
    assert series_key("Copper Gate ") == series_key("copper  gate")
    assert series_key(unicodedata.normalize("NFD", "Café")) == series_key("Café")
    # Look-alike letters of another script stay a different series.
    assert series_key("Lamp Оrchard") != series_key("Lamp Orchard")


# ── 3. A long offered name can be ticked ─────────────────────────────────────

def test_an_offered_name_over_the_limit_can_be_ticked(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    long_name = "Quillmoor " + "and the long lantern road " * 200  # over 5000 characters
    assert len(long_name.strip()) > SERIES_NAME_MAX
    b = _book(make_book, "Quillmoor Long 1", words=40_000, series=long_name, idx=1, cover="ql.jpg")
    _session(db, user.id, b.id, datetime(Y, 3, 1, 20, 0), secs=7200, p0=0.0, p1=1.0)
    choices = client.get(f"/api/stats/yearbook/private?year={Y}").json()["choices"]
    assert choices == [long_name]
    r = client.put("/api/stats/yearbook/private", json={"series": choices})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/stats/yearbook/private?year={Y}").json()["private"] == [long_name]
    assert "Quillmoor" not in json.dumps(client.get(f"/api/stats/yearbook?year={Y}").json())
    # The share body and the query take it as well.
    assert client.post(f"/api/stats/yearbook/{Y}/share", json={"private": [long_name]}).status_code == 201
    assert client.get("/api/stats/yearbook", params={"year": Y, "private": long_name}).status_code == 200
    # A long name that is no series the reader can see is still refused.
    assert client.put("/api/stats/yearbook/private", json={"series": ["z" * (SERIES_NAME_MAX + 1)]}).status_code == 422


# ── 5. Old rows cut through a decomposed character ───────────────────────────

@pytest.mark.parametrize("sent_form", ["NFD", "NFC"])
def test_a_legacy_cut_through_an_accent_still_matches(client: TestClient, db: Session, admin_user,
                                                      make_book, sent_form):
    """The old server stored ``name.strip()[:512]`` of what the panel sent.
    With the accent decomposed, the cut fell between the letter and its
    accent; the row must still hide the series."""
    user, _ = admin_user
    name = unicodedata.normalize("NFD", "Quillmoor " + "a" * 501 + "é" + " and more" * 20)
    assert len(name) > 512 and unicodedata.category(name[512]) == "Mn"  # the cut splits e + accent
    b = _book(make_book, "Quillmoor Accent 1", words=40_000, series=name, idx=1, cover="qa.jpg")
    _session(db, user.id, b.id, datetime(Y, 3, 1, 20, 0), secs=7200, p0=0.0, p1=1.0)
    sent = unicodedata.normalize(sent_form, name)
    db.add(YearbookPrivateSeries(user_id=user.id, series_name=sent.strip()[:512]))
    db.flush()
    assert "Quillmoor" not in json.dumps(client.get(f"/api/stats/yearbook?year={Y}").json())


# ── 4. The link cap holds against parallel creates ───────────────────────────

def test_parallel_creates_end_at_the_cap(tmp_path, monkeypatch):
    """A file database (WAL, as in production), a fresh session per request,
    and many creates at once for different years: exactly the cap is held."""
    engine = create_engine(f"sqlite:///{tmp_path / 'cap.db'}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", _set_wal_mode)
    Base.metadata.create_all(bind=engine)
    Sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    held, parallel = YEARBOOK_MAX_LINKS_PER_USER - 3, 12
    with Sessions() as s:
        u = User(username="capreader", email="cap@example.com", hashed_password=hash_password("password123"),
                 is_active=True, is_admin=True, role="admin", must_change_password=False)
        s.add(u)
        s.add(InstanceSetting(key=yo.KEY_INTRODUCED, value="2020-03-01"))
        s.flush()
        book = Book(title="Cap Road 1", author="Ada Inkwell", series="Cap Road", series_index=1, added_by=u.id,
                    word_count=40_000)
        s.add(book)
        s.flush()
        for i in range(held):
            s.add(ShareLink(token=f"held{i}", owner_id=u.id, year=1980 + i, payload_json="{}",
                            snapshot_at=datetime(2026, 1, 1)))
        years = list(range(2000, 2000 + parallel))
        for y in years:
            st = datetime(y, 3, 3, 20, 0)
            s.add(ReadingSession(user_id=u.id, book_id=book.id, started_at=st, ended_at=st + timedelta(hours=1),
                                 duration_seconds=3600, pages_turned=50, device="kindle"))
        s.commit()
        uid = u.id
    monkeypatch.setattr(yo, "today_for", lambda _ctx: date(2026, 12, 10))

    from backend.main import create_app
    app = create_app()

    def per_request_db():
        s = Sessions()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = per_request_db
    headers = {"Authorization": f"Bearer {create_access_token(subject=uid)}"}
    codes: list[int] = []
    with TestClient(app) as c:
        gate = threading.Barrier(parallel)

        def one(y):
            gate.wait()
            codes.append(c.post(f"/api/stats/yearbook/{y}/share", json={}, headers=headers).status_code)

        threads = [threading.Thread(target=one, args=(y,)) for y in years]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    app.dependency_overrides.clear()
    with Sessions() as s:
        total = s.query(ShareLink).filter(ShareLink.owner_id == uid, ShareLink.year.isnot(None)).count()
    engine.dispose()
    assert total == YEARBOOK_MAX_LINKS_PER_USER, (total, sorted(codes))
    assert sorted(codes) == [201] * 3 + [409] * (parallel - 3)
