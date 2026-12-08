"""Yearbook: regression tests for the security review (see DECISIONS.md,
"Security review").

1. Keep private compares series names by ``series_key`` (NFC, whitespace,
   case) on both sides, on every way in (stored list, ``private=`` query,
   share body), and never cuts a stored name.
3. A client's ``tz_offset`` / ``tz`` can neither open a closed season nor
   break date arithmetic.
4. The instance-wide introduction day is the server's own date.
6. Yearbook share links are capped per user and refused for future years;
   the card's dismissal too.

Every title and series here is invented.
"""
import json
import unicodedata
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.api.share import YEARBOOK_MAX_LINKS_PER_USER
from backend.api.yearbook import SERIES_NAME_MAX
from backend.models.instance_setting import InstanceSetting
from backend.models.library import ShareLink
from backend.models.yearbook import YearbookOffer, YearbookPrivateSeries
from backend.services import yearbook_offer as yo
from backend.services.reading_day import DayCtx, effective_today
from tests.test_yearbook import Y, _book, _leaks, _read_evenings, _session, _status


@pytest.fixture(autouse=True)
def _fresh_cache():
    yo.reset_cache()
    yield
    yo.reset_cache()


def _year(make_book, db, uid, series: str):
    """A year led by ``series`` (binge, first era, fastest book), with an open
    series second."""
    secret = [_book(make_book, f"Quillmoor Volume {i}", words=40_000, series=series, idx=i,
                    cover=f"quill{i}.jpg") for i in range(1, 5)]
    open_ = [_book(make_book, f"Harbor Lights {i}", words=60_000, series="Harbor Lights", idx=i,
                   cover=f"open{i}.jpg") for i in range(1, 3)]
    start = datetime(Y, 1, 6, 1, 0)
    for i, b in enumerate(secret):
        _session(db, uid, b.id, start + timedelta(days=i), secs=8400, p0=0.0, p1=1.0)
        _status(db, uid, b.id, status="reading", rating=5, rated_at=start + timedelta(days=i, hours=6))
    later = datetime(Y, 4, 7, 21, 0)
    for i, b in enumerate(open_):
        _read_evenings(db, uid, b.id, later + timedelta(days=2 * i), 1, secs=3 * 3600)
    return secret


def _traces(payload, secret, marker: str) -> list:
    """Every trace of the private books: ids, titles, covers, and the series
    name in any case or Unicode form (``marker`` is a word of it)."""
    found = _leaks(payload, set(), {b.title for b in secret}, {b.id for b in secret},
                   {b.cover_path for b in secret})
    # ``spans.books`` is a count, not a reference (it may equal an id).
    found = [f for f in found if f[0] != "/spans/books"]
    text = unicodedata.normalize("NFC", json.dumps(payload, ensure_ascii=False)).casefold()
    if marker.casefold() in text:
        found.append(("series name", marker))
    return found


def _yb(client, **params):
    r = client.get("/api/stats/yearbook", params={"year": Y, "tz_offset": 0, **params})
    assert r.status_code == 200, r.text
    return r.json()


# ── 1. Keep private matches the series whatever its spelling ─────────────────

NFD = unicodedata.normalize("NFD", "Café Quillmoor")
NFC = unicodedata.normalize("NFC", "Café Quillmoor")

VARIANTS = [
    pytest.param("Copper Quillmoor ", "Copper Quillmoor ", id="trailing-space-both"),
    pytest.param("Copper Quillmoor ", "Copper Quillmoor", id="trailing-space-book"),
    pytest.param("  Copper Quillmoor", "Copper Quillmoor", id="leading-space-book"),
    pytest.param("Copper  Quillmoor", "Copper Quillmoor", id="double-space-book"),
    pytest.param("copper QUILLMOOR", "Copper Quillmoor", id="case"),
    pytest.param(NFD, NFC, id="nfd-book-nfc-private"),
    pytest.param(NFC, NFD, id="nfc-book-nfd-private"),
]


@pytest.mark.usefixtures("in_season")
@pytest.mark.parametrize("book_series,private", VARIANTS)
def test_the_stored_choice_matches_every_spelling(client: TestClient, db: Session, admin_user, make_book,
                                                  book_series, private):
    user, _ = admin_user
    secret = _year(make_book, db, user.id, book_series)
    assert _traces(_yb(client), secret, "Quillmoor") != []  # visible before

    assert client.put("/api/stats/yearbook/private", json={"series": [private]}).status_code == 200
    assert _traces(_yb(client), secret, "Quillmoor") == []

    # The share link made from the stored choice: nothing in the public copy.
    link = client.post(f"/api/stats/yearbook/{Y}/share", json={"tz_offset": 0})
    assert link.status_code == 201, link.text
    pub = client.get(f"/api/share/{link.json()['token']}", headers={"Authorization": ""}).json()
    assert _traces(pub["yearbook"], secret, "Quillmoor") == []


@pytest.mark.usefixtures("in_season")
@pytest.mark.parametrize("book_series,private", VARIANTS)
def test_the_query_and_the_share_body_match_every_spelling(client: TestClient, db: Session, admin_user,
                                                           make_book, book_series, private):
    user, _ = admin_user
    secret = _year(make_book, db, user.id, book_series)
    # The query parameter, also with spaces around the name.
    assert _traces(_yb(client, private=f" {private} "), secret, "Quillmoor") == []
    link = client.post(f"/api/stats/yearbook/{Y}/share", json={"tz_offset": 0, "private": [f"\t{private}  "]})
    assert link.status_code == 201, link.text
    pub = client.get(f"/api/share/{link.json()['token']}", headers={"Authorization": ""}).json()
    assert _traces(pub["yearbook"], secret, "Quillmoor") == []
    # And refresh with the body list.
    r = client.post(f"/api/stats/yearbook/{Y}/share/refresh", json={"tz_offset": 0, "private": [private.upper()]})
    assert r.status_code == 200, r.text
    pub = client.get(f"/api/share/{link.json()['token']}", headers={"Authorization": ""}).json()
    assert _traces(pub["yearbook"], secret, "Quillmoor") == []


@pytest.mark.usefixtures("in_season")
def test_a_long_name_is_stored_whole_and_matches(client: TestClient, db: Session, admin_user, make_book):
    """Names were cut at 512 characters, so a longer series never matched."""
    user, _ = admin_user
    long_name = "Quillmoor " + "and the lantern " * 50  # about 800 characters
    secret = _year(make_book, db, user.id, long_name)
    assert client.put("/api/stats/yearbook/private", json={"series": [long_name]}).status_code == 200
    stored = db.query(YearbookPrivateSeries.series_name).filter_by(user_id=user.id).scalar()
    assert stored == long_name.strip()
    assert _traces(_yb(client), secret, "Quillmoor") == []
    pub_link = client.post(f"/api/stats/yearbook/{Y}/share", json={"tz_offset": 0, "private": [long_name]})
    pub = client.get(f"/api/share/{pub_link.json()['token']}", headers={"Authorization": ""}).json()
    assert _traces(pub["yearbook"], secret, "Quillmoor") == []


@pytest.mark.usefixtures("in_season")
def test_a_name_over_the_limit_is_refused_not_cut(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _year(make_book, db, user.id, "Copper Quillmoor")
    too_long = "x" * (SERIES_NAME_MAX + 1)
    r = client.put("/api/stats/yearbook/private", json={"series": [too_long]})
    assert r.status_code == 422
    assert db.query(YearbookPrivateSeries).count() == 0
    assert client.post(f"/api/stats/yearbook/{Y}/share", json={"private": [too_long]}).status_code == 422
    assert client.get("/api/stats/yearbook", params={"year": Y, "private": too_long}).status_code == 422


@pytest.mark.usefixtures("in_season")
def test_rows_stored_by_older_servers_keep_working(client: TestClient, db: Session, admin_user, make_book):
    """Old rows are the trimmed name, cut at 512: both still match, without a
    data migration, and both can be taken out again."""
    user, _ = admin_user
    long_name = "Quillmoor " + "and the lantern " * 50
    a = _year(make_book, db, user.id, "Copper Quillmoor ")
    b = [_book(make_book, "Quillmoor Annex", words=40_000, series=long_name, idx=1, cover="annex.jpg")]
    _session(db, user.id, b[0].id, datetime(Y, 6, 2, 20, 0), secs=7200, p0=0.0, p1=1.0)
    db.add(YearbookPrivateSeries(user_id=user.id, series_name="Copper Quillmoor"))
    db.add(YearbookPrivateSeries(user_id=user.id, series_name=long_name.strip()[:512]))
    db.flush()
    assert _traces(_yb(client), a + b, "Quillmoor") == []

    # The panel shows them ticked under the books' own spellings ...
    r = client.get(f"/api/stats/yearbook/private?year={Y}").json()
    assert set(r["private"]) == {"Copper Quillmoor ", long_name}
    assert set(r["private"]) <= set(r["choices"])
    # ... so unticking one sends a list without it, and it is gone.
    keep = [n for n in r["private"] if n != "Copper Quillmoor "]
    assert client.put("/api/stats/yearbook/private", json={"series": keep}).status_code == 200
    assert _traces(_yb(client), a, "Copper") != []
    assert client.put("/api/stats/yearbook/private", json={"series": []}).json() == {"private": []}


@pytest.mark.usefixtures("in_season")
def test_spellings_of_one_series_are_one_choice(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    one = _book(make_book, "Quillmoor One", words=40_000, series="Copper Quillmoor ", idx=1)
    two = _book(make_book, "Quillmoor Two", words=40_000, series="copper quillmoor", idx=2)
    _session(db, user.id, one.id, datetime(Y, 3, 1, 20, 0), secs=7200)
    _session(db, user.id, two.id, datetime(Y, 3, 2, 20, 0), secs=3600)
    r = client.get(f"/api/stats/yearbook/private?year={Y}").json()
    assert r == {"private": [], "choices": ["Copper Quillmoor "]}
    client.put("/api/stats/yearbook/private", json={"series": ["Copper Quillmoor ", "COPPER QUILLMOOR"]})
    assert db.query(YearbookPrivateSeries).filter_by(user_id=user.id).count() == 1
    assert client.get(f"/api/stats/yearbook/private?year={Y}").json()["private"] == ["Copper Quillmoor "]


# ── 3. A client's clock cannot open the season or break the server ───────────

@pytest.fixture()
def closed(db: Session, monkeypatch):
    """A server that got Yearbook long ago, on a closed day by the real clock
    path (``today_for`` is NOT replaced: the client's offset decides)."""
    db.add(InstanceSetting(key=yo.KEY_INTRODUCED, value="2020-03-01"))
    db.flush()
    # Real clock, real DayCtx.today(); the server's day is 15 June in UTC.
    import backend.services.reading_day as rd

    class _Clock(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 6, 15, 12, 0)

        @classmethod
        def now(cls, tz=None):
            v = datetime(2026, 6, 15, 12, 0)
            return v.replace(tzinfo=timezone.utc).astimezone(tz) if tz else v

    monkeypatch.setattr(rd, "datetime", _Clock)


@pytest.mark.parametrize("path", [
    f"/api/stats/yearbook?year={Y}",
    "/api/stats/yearbook/years",
    f"/api/stats/yearbook/private?year={Y}",
])
@pytest.mark.parametrize("offset", [-57600, -306720, 999999999999, -999999999999, 1441, -1441])
def test_a_wild_offset_is_refused(client: TestClient, db: Session, admin_user, closed, path, offset):
    r = client.get(f"{path}{'&' if '?' in path else '?'}tz_offset={offset}")
    assert r.status_code == 422, (r.status_code, r.text)


@pytest.mark.parametrize("path", ["/api/stats/yearbook/offer", "/api/notifications"])
def test_a_wild_offset_is_refused_on_the_offer_and_the_bell(client: TestClient, db: Session, admin_user,
                                                           closed, path):
    for offset in (-57600, 999999999999):
        assert client.get(f"{path}?tz_offset={offset}").status_code == 422
    assert client.put("/api/stats/yearbook/private?tz_offset=-57600", json={"series": []}).status_code == 422
    assert client.get(f"{path}?tz=" + "A" * 200).status_code == 422


def test_the_season_stays_closed_at_the_edge_of_the_limit(client: TestClient, db: Session, admin_user, closed):
    """Within the accepted range the offset is clamped to a real zone (UTC+14
    at most): 15 June stays 15 June, so the season stays closed."""
    for offset in (-1440, 1440, -840, 720, 0):
        r = client.get(f"/api/stats/yearbook?year={Y}&tz_offset={offset}")
        assert r.status_code == 403, (offset, r.text)
        assert r.json()["reason"] == "out_of_season"


def test_day_ctx_clamps_any_offset():
    """Every DayCtx (also of older routes) clamps the offset, so no input can
    overflow date arithmetic or move today by more than a real zone could."""
    assert DayCtx(999999999999).tz_offset_minutes == 720
    assert DayCtx(-999999999999).tz_offset_minutes == -840
    DayCtx(999999999999).today()
    DayCtx(-999999999999).today()
    effective_today(999999999999)
    # An unknown or overlong zone name is ignored, never an error.
    for name in ("A" * 5000, "../../etc/passwd", "Mars/Olympus", "\x00", "America"):
        assert DayCtx(0, name).tz_name is None


def test_older_stats_routes_survive_a_wild_offset(client: TestClient, db: Session, admin_user):
    for url in ("/api/stats?days=0&tz_offset=999999999999",
                "/api/stats?start=2025-01-01&end=2025-12-31&tz_offset=-999999999999",
                "/api/home/stats?tz_offset=999999999999"):
        assert client.get(url).status_code == 200, url


# ── 4. The introduction day is the server's date ─────────────────────────────

def test_the_introduction_day_ignores_the_clients_clock(client: TestClient, db: Session, admin_user,
                                                      monkeypatch):
    """The first caller's reader day (here 1 July 2027, as an offset far east
    once gave) must not become the instance's introduction day."""
    assert db.get(InstanceSetting, yo.KEY_INTRODUCED) is None
    monkeypatch.setattr(yo, "today_for", lambda _ctx: date(2027, 7, 1))
    client.get("/api/notifications?tz_offset=-840")
    row = db.get(InstanceSetting, yo.KEY_INTRODUCED)
    assert row is not None
    assert row.value == datetime.now(timezone.utc).date().isoformat()


def test_the_bell_with_the_reported_offset_stores_nothing(client: TestClient, db: Session, admin_user):
    assert client.get("/api/notifications?tz_offset=-306720").status_code == 422
    assert db.get(InstanceSetting, yo.KEY_INTRODUCED) is None


# ── 6. Links: a cap per user, no future years ────────────────────────────────

@pytest.mark.usefixtures("in_season")
def test_links_are_capped_per_user(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    b = _book(make_book, "Lantern Road 1", words=60_000, series="Lantern Road", idx=1)
    years = list(range(Y - YEARBOOK_MAX_LINKS_PER_USER, Y + 1))  # one more than the cap
    for y in years:
        _session(db, user.id, b.id, datetime(y, 3, 3, 20, 0), secs=3600)
    for y in years[:-1]:
        assert client.post(f"/api/stats/yearbook/{y}/share", json={}).status_code == 201, y
    r = client.post(f"/api/stats/yearbook/{years[-1]}/share", json={})
    assert r.status_code == 409
    assert "Revoke one" in r.json()["detail"]
    assert db.query(ShareLink).filter(ShareLink.owner_id == user.id, ShareLink.year.isnot(None)).count() \
        == YEARBOOK_MAX_LINKS_PER_USER
    # An existing year still answers with its link; a revoke frees a place.
    assert client.post(f"/api/stats/yearbook/{years[0]}/share", json={}).status_code == 201
    assert client.delete(f"/api/stats/yearbook/{years[0]}/share").status_code == 200
    assert client.post(f"/api/stats/yearbook/{years[-1]}/share", json={}).status_code == 201


@pytest.mark.usefixtures("in_season")
def test_future_years_are_refused(client: TestClient, db: Session, admin_user, make_book):
    """In season on 10 December 2026: 2027 and later have not begun."""
    user, _ = admin_user
    b = _book(make_book, "Lantern Road 1", words=60_000)
    _session(db, user.id, b.id, datetime(2031, 3, 3, 20, 0), secs=3600)  # an imported future start
    for y in (2027, 2031, 9999):
        assert client.post(f"/api/stats/yearbook/{y}/share", json={}).status_code == 422
        assert client.post(f"/api/stats/yearbook/{y}/share/refresh", json={}).status_code == 422
        assert client.put(f"/api/stats/yearbook/{y}/share/preview?snapshot=x", content=b"x").status_code == 422
        assert client.post(f"/api/stats/yearbook/offer/{y}/dismiss").status_code == 422
        # The story and the panel too (9999 was a 500: date math past the last year).
        assert client.get(f"/api/stats/yearbook?year={y}").status_code == 422
        assert client.get(f"/api/stats/yearbook/private?year={y}").status_code == 422
    assert db.query(ShareLink).count() == 0
    assert db.query(YearbookOffer).count() == 0
    assert client.post("/api/stats/yearbook/offer/2026/dismiss").status_code == 200
