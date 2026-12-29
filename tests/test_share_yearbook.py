"""Yearbook share links: the fourth share kind (owner + year), frozen.

The year's payload is computed once when the link is made (the owner's
private series redacted, the client's timezone), whitelisted, stored on the
row, and served as it is until the owner refreshes it. Every title and
series here is invented; the year is 2025, a finished year, so the range is
the whole year whatever day the suite runs on.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.core.security import create_access_token, hash_password
from backend.models.audit_log import AuditLog
from backend.models.library import SavedFilter, ShareLink
from backend.models.user import User, UserPermission
from backend.models.yearbook import YearbookPrivateSeries
from tests.test_yearbook import (
    SECRET, Y, _book, _late_nights, _leaks, _member, _read_evenings, _session, _year_with_a_private_series,
)

# Every test runs inside an open Yearbook season (tests/conftest.py:in_season);
# the closed season has its own tests in tests/test_yearbook_season.py.
pytestmark = pytest.mark.usefixtures("in_season")

PUBLIC_KEYS = {"kind", "year", "snapshot_at", "expires_at", "yearbook"}
LINK_KEYS = {"token", "expires_at", "year", "snapshot_at", "card"}
URL = f"/api/stats/yearbook/{Y}/share"


def _a_year(make_book, db, uid, title="Lantern Road 1", series="Lantern Road", idx=1):
    b = _book(make_book, title, words=60_000, series=series, idx=idx, cover=f"{title}.jpg")
    _read_evenings(db, uid, b.id, datetime(Y, 3, 3, 20, 0), 4, secs=3600)
    return b


def _public(client, token):
    return client.get(f"/api/share/{token}", headers={"Authorization": ""})


# ── Lifecycle ────────────────────────────────────────────────────────────────

def test_create_get_and_public_payload(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    b = _a_year(make_book, db, user.id)

    assert client.get(URL).json() == {"token": None, "expires_at": None, "year": Y, "snapshot_at": None,
                                      "card": None}
    r = client.post(URL, json={"tz": "Europe/Vienna", "tz_offset": -60})
    assert r.status_code == 201, r.text
    link = r.json()
    assert set(link) == LINK_KEYS
    assert len(link["token"]) >= 20 and link["year"] == Y and link["expires_at"] is None
    assert link["snapshot_at"].endswith("Z")
    assert client.get(URL).json() == link

    pub = _public(client, link["token"])
    assert pub.status_code == 200
    assert "noindex" in pub.headers.get("X-Robots-Tag", "")
    data = pub.json()
    assert set(data) == PUBLIC_KEYS
    assert (data["kind"], data["year"], data["snapshot_at"]) == ("yearbook", Y, link["snapshot_at"])
    yb = data["yearbook"]
    assert yb["year"] == Y and yb["totals"]["seconds"] == 4 * 3600
    assert yb["books"][str(b.id)]["title"] == "Lantern Road 1"
    assert yb["books"][str(b.id)]["cover"].startswith(f"/api/books/{b.id}/cover")

    # A second create returns the same link, as the other kinds do.
    again = client.post(URL, json={"expires_in_days": 7})
    assert again.status_code == 201 and again.json() == link
    assert db.query(ShareLink).filter_by(owner_id=user.id, year=Y).count() == 1


def test_payload_equals_the_yearbook_endpoint(client: TestClient, db: Session, admin_user, make_book):
    """The whitelist keeps every field the story uses (a rich year: binges,
    eras, gaps, night, spans, ratings): stored == GET /stats/yearbook apart
    from the generation time. Fails when the service grows a field the
    whitelist does not know."""
    user, _ = admin_user
    _year_with_a_private_series(make_book, db, user.id)
    live = client.get(f"/api/stats/yearbook?year={Y}&private=").json()
    token = client.post(URL, json={"private": []}).json()["token"]
    stored = _public(client, token).json()["yearbook"]
    live.pop("generated_at")
    assert stored.pop("generated_at")
    assert stored == live
    for block in ("binges", "eras", "gaps", "night", "spans", "pace", "ratings", "top_series",
                  "finished", "best_day", "streak"):
        assert stored[block], block


def test_a_year_without_reading_cannot_be_shared(client: TestClient, db: Session, admin_user):
    r = client.post("/api/stats/yearbook/2019/share")
    assert r.status_code == 404
    assert db.query(ShareLink).count() == 0
    assert client.post("/api/stats/yearbook/1900/share").status_code == 422


# ── Frozen ───────────────────────────────────────────────────────────────────

def test_the_link_is_frozen_until_refreshed(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    first = _a_year(make_book, db, user.id)
    made = client.post(URL, json={"expires_in_days": 30}).json()
    before = _public(client, made["token"]).json()

    # More reading, a new book and a changed title after the link was made.
    later = _book(make_book, "Lantern Road 2", words=60_000, series="Lantern Road", idx=2)
    _read_evenings(db, user.id, later.id, datetime(Y, 5, 5, 20, 0), 3, secs=7200)
    first.title = "Lantern Road 1 (renamed)"
    db.flush()
    assert _public(client, made["token"]).json() == before

    r = client.post(f"{URL}/refresh", json={})
    assert r.status_code == 200
    refreshed = r.json()
    assert (refreshed["token"], refreshed["expires_at"]) == (made["token"], made["expires_at"])
    assert refreshed["snapshot_at"] >= made["snapshot_at"]
    after = _public(client, made["token"]).json()
    assert after["yearbook"]["totals"]["seconds"] == 4 * 3600 + 3 * 7200
    assert after["yearbook"]["books"][str(first.id)]["title"] == "Lantern Road 1 (renamed)"
    assert str(later.id) in after["yearbook"]["books"]
    assert after["expires_at"] == before["expires_at"]

    acts = [a.action for a in db.query(AuditLog).filter(AuditLog.resource_type == "yearbook")]
    assert acts == ["share_link.created", "share_link.refreshed"]


def test_refresh_without_a_link_404(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    assert client.post(f"{URL}/refresh").status_code == 404


def test_the_stored_payload_is_capped(client: TestClient, db: Session, admin_user, make_book, monkeypatch):
    from backend.api import share

    user, _ = admin_user
    _a_year(make_book, db, user.id)
    monkeypatch.setattr(share, "YEARBOOK_MAX_PAYLOAD_BYTES", 200)
    assert client.post(URL).status_code == 413
    assert db.query(ShareLink).count() == 0


# ── Keep private ─────────────────────────────────────────────────────────────

def _all_strings_and_keys(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            out.append(str(k))
            _all_strings_and_keys(v, out)
    elif isinstance(o, list):
        for v in o:
            _all_strings_and_keys(v, out)
    elif o is not None:
        out.append(str(o))
    return out


def test_a_private_series_leaves_no_trace_in_the_public_output(client: TestClient, db: Session,
                                                               admin_user, make_book):
    user, _ = admin_user
    secret, open_ = _year_with_a_private_series(make_book, db, user.id)
    ids = {b.id for b in secret}
    titles = {b.title for b in secret}
    covers = {b.cover_path for b in secret}

    # Stored choice applies when the request names none.
    client.put("/api/stats/yearbook/private", json={"series": [SECRET]})
    token = client.post(URL).json()["token"]
    r = _public(client, token)
    data = r.json()
    assert _leaks(data["yearbook"], {SECRET}, titles, ids, covers) == []
    assert _leaks(data, {SECRET}, titles, ids, covers) == []
    flat = _all_strings_and_keys(data, [])
    assert not [s for s in flat if SECRET in s or any(t in s for t in titles)]
    assert SECRET not in r.text and not any(t in r.text for t in titles)
    # Not on the stored row either: the redaction happens before storing.
    row = db.query(ShareLink).filter_by(token=token).one()
    assert SECRET not in row.payload_json and not any(t in row.payload_json for t in titles)
    # Still counted.
    assert data["yearbook"]["finished"]["count"] == 8

    # A list in the request replaces the stored choice for that snapshot.
    client.post(f"{URL}/refresh", json={"private": []})
    assert _public(client, token).json()["yearbook"]["binges"][0]["series"] == SECRET
    client.post(f"{URL}/refresh", json={"private": [SECRET]})
    data = _public(client, token).json()
    assert _leaks(data, {SECRET}, titles, ids, covers) == []
    assert [b["series"] for b in data["yearbook"]["binges"]] == ["Harbor Lights"]


def test_whitelist_walk_has_no_owner_or_file_data(client: TestClient, db: Session, admin_user, make_book):
    """Every key of the public response is one the whitelist names, and no
    value carries the owner's identity or anything file-shaped."""
    from backend.api.share import _Books, _S, _YEARBOOK_SPEC

    user, _ = admin_user
    _year_with_a_private_series(make_book, db, user.id)
    token = client.post(URL, json={"private": []}).json()["token"]
    r = _public(client, token)
    data = r.json()
    assert set(data) == PUBLIC_KEYS

    def walk(o, spec, path):
        if spec is _S or callable(spec):
            assert not isinstance(o, (dict, list)), path
        elif isinstance(spec, list):
            for v in o:
                walk(v, spec[0], path + "[]")
        elif isinstance(spec, _Books):
            for k, v in o.items():
                assert k.isdigit(), path
                walk(v, spec.item, f"{path}/{k}")
        elif o is not None:
            assert set(o) <= set(spec), (path, set(o) - set(spec))
            for k, v in o.items():
                walk(v, spec[k], f"{path}/{k}")

    walk(data["yearbook"], _YEARBOOK_SPEC, "")
    low = r.text.lower()
    for needle in (user.username.lower(), user.email.lower(), "hashed", "file", "path", "download",
                   ".epub", ".jpg", "hash", "owner", "user_id", "email"):
        assert needle not in low, needle
    for b in data["yearbook"]["books"].values():
        assert b["cover"] is None or b["cover"].startswith("/api/books/")


def test_whitelist_drops_unknown_and_malformed_fields():
    from backend.api.share import _YEARBOOK_SPEC, _whitelist

    got = _whitelist({
        "year": 2025, "user_id": 1, "email": "x@example.com",
        "totals": {"seconds": 5, "secret": "x"},
        "months": [1, {"nested": "x"}, [2]],
        "books": {"7": {"title": "A", "file_path": "/books/a.epub", "cover": "/books/a.jpg",
                        "color": "red"},
                  "../etc": {"title": "B"}},
        "night": "not a dict",
    }, _YEARBOOK_SPEC)
    assert got == {"year": 2025, "totals": {"seconds": 5}, "months": [1, None, None],
                   "books": {"7": {"title": "A", "cover": None, "color": None}}, "night": None}


# ── Expiry, revoke, listing ──────────────────────────────────────────────────

def test_expiry_and_revoke_404_like_the_other_kinds(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    assert client.post(URL, json={"expires_in_days": 3}).status_code == 422
    r = client.post(URL, json={"expires_in_days": 7})
    token = r.json()["token"]
    assert r.json()["expires_at"] is not None
    assert _public(client, token).status_code == 200

    link = db.query(ShareLink).filter_by(token=token).one()
    link.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    gone = _public(client, token)
    assert gone.status_code == 404
    # The same answer as an unknown token: nothing tells an expired link apart.
    assert gone.json() == _public(client, "no-such-token").json()

    assert client.delete(URL).json() == {"ok": True}
    assert _public(client, token).status_code == 404
    assert client.get(URL).json()["token"] is None
    revoked = db.query(AuditLog).filter(AuditLog.action == "share_link.revoked").one()
    assert (revoked.resource_type, revoked.resource_title) == ("yearbook", f"Yearbook {Y}")


def test_listed_and_revocable_from_the_overview(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    b = _a_year(make_book, db, user.id)
    book_token = client.post(f"/api/books/{b.id}/share").json()["token"]
    made = client.post(URL).json()

    rows = client.get("/api/share-links").json()
    assert {r["kind"] for r in rows} == {"book", "yearbook"}
    yb = next(r for r in rows if r["kind"] == "yearbook")
    assert yb["token"] == made["token"] and yb["title"] == str(Y) and yb["year"] == Y
    assert yb["snapshot_at"] == made["snapshot_at"] and yb["expired"] is False
    assert "year" not in next(r for r in rows if r["kind"] == "book")

    assert client.delete(f"/api/share-links/{yb['id']}").status_code == 200
    assert _public(client, made["token"]).status_code == 404
    assert _public(client, book_token).status_code == 200
    revoked = db.query(AuditLog).filter(AuditLog.action == "share_link.revoked").one()
    assert revoked.resource_type == "yearbook"


def test_one_link_per_year_and_per_owner(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    b26 = _book(make_book, "Ember Steps", words=50_000)
    _session(db, user.id, b26.id, datetime(2026, 1, 5, 20, 0), secs=3600, p0=0.0, p1=0.5)
    t25 = client.post(URL).json()["token"]
    t26 = client.post("/api/stats/yearbook/2026/share").json()["token"]
    assert t25 != t26

    member, hdr = _member(db, "yearbookshare_member")
    mb = _book(make_book, "Member Shelf Story", words=50_000)
    _read_evenings(db, member.id, mb.id, datetime(Y, 8, 1, 20, 0), 2)
    tm = client.post(URL, headers=hdr).json()["token"]
    assert tm not in (t25, t26)
    # The member's link holds the member's year, not the admin's.
    assert _public(client, tm).json()["yearbook"]["totals"]["seconds"] == 2 * 3600
    # Neither sees nor revokes the other's.
    assert client.get(URL, headers=hdr).json()["token"] == tm
    assert all(r["token"] != tm for r in client.get("/api/share-links").json())
    mid = db.query(ShareLink).filter_by(token=tm).one().id
    assert client.delete(f"/api/share-links/{mid}").status_code == 404
    client.delete(URL)
    assert _public(client, tm).status_code == 200


# ── Gate and cascade ─────────────────────────────────────────────────────────

def test_the_gate_is_the_one_of_the_other_kinds(client: TestClient, db: Session, admin_user, make_book):
    """Creating any share needs a signed-in user and nothing more (no role:
    the deprecated ``can_share`` flag is read nowhere). The Yearbook kind
    answers exactly as the book kind does, for a guest too."""
    assert client.post(URL, headers={"Authorization": ""}).status_code == 401
    assert client.post(f"{URL}/refresh", headers={"Authorization": ""}).status_code == 401
    assert client.get(URL, headers={"Authorization": ""}).status_code == 401
    assert client.delete(URL, headers={"Authorization": ""}).status_code == 401

    guest = User(username="yearbookguest", email="yearbookguest@example.com",
                 hashed_password=hash_password("password123"), is_active=True, is_admin=False,
                 role="guest", must_change_password=False)
    db.add(guest)
    db.flush()
    db.add(UserPermission(user_id=guest.id, can_share=False))
    db.flush()
    hdr = {"Authorization": f"Bearer {create_access_token(subject=guest.id)}"}
    b = _a_year(make_book, db, guest.id)
    book_status = client.post(f"/api/books/{b.id}/share", headers=hdr).status_code
    yearbook_status = client.post(URL, headers=hdr).status_code
    assert yearbook_status == book_status


def test_deleting_the_owner_deletes_the_link(client: TestClient, db: Session, admin_user, make_book):
    member, hdr = _member(db, "yearbookshare_leaver")
    b = _book(make_book, "Short Stay", words=50_000)
    _read_evenings(db, member.id, b.id, datetime(Y, 8, 1, 20, 0), 2)
    token = client.post(URL, headers=hdr).json()["token"]
    assert client.delete(f"/api/users/{member.id}").status_code == 204
    assert db.query(ShareLink).filter_by(token=token).count() == 0
    assert _public(client, token).status_code == 404


# ── Upgrade of an installed server ───────────────────────────────────────────

# share_links as every released server has it (before the Yearbook kind).
OLD_SHARE_LINKS = [
    """CREATE TABLE share_links (
        id INTEGER NOT NULL,
        token VARCHAR(64) NOT NULL,
        saved_filter_id INTEGER,
        series_name TEXT,
        book_id INTEGER,
        owner_id INTEGER NOT NULL,
        created_at DATETIME NOT NULL,
        expires_at DATETIME,
        PRIMARY KEY (id),
        UNIQUE (saved_filter_id),
        FOREIGN KEY(saved_filter_id) REFERENCES saved_filters (id) ON DELETE CASCADE,
        FOREIGN KEY(book_id) REFERENCES books (id) ON DELETE CASCADE,
        FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE
    )""",
    "CREATE UNIQUE INDEX ix_share_links_token ON share_links (token)",
    "CREATE INDEX ix_share_links_owner_id ON share_links (owner_id)",
]
NEW_COLUMNS = {"year", "payload_json", "snapshot_at", "preview_jpeg", "preview_version"}


def test_upgrade_from_the_released_shape(tmp_path: Path):
    import backend.main  # noqa: F401  registers every model
    from backend.core.database import Base, get_db
    from backend.main import create_app, upgrade_share_links
    from backend.models.book import Book
    from backend.models.tome_sync import ReadingSession

    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}", connect_args={"check_same_thread": False})
    event.listen(eng, "connect", lambda c, _r: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(bind=eng)
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE share_links"))
        for stmt in OLD_SHARE_LINKS:
            conn.execute(text(stmt))
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(share_links)"))}
    # The old shape is the current model minus the Yearbook columns.
    assert cols == {c.name for c in ShareLink.__table__.columns} - NEW_COLUMNS

    with Session(eng) as s:
        owner = User(username="upgrader", email="upgrader@example.com",
                     hashed_password=hash_password("password123"), is_active=True, is_admin=True,
                     role="admin", must_change_password=False)
        s.add(owner)
        s.flush()
        shelf = SavedFilter(name="Kept Shelf", owner_id=owner.id, params="{}")
        book = Book(title="Kept Book", author="An Author", series="Kept Series", series_index=1,
                    added_by=owner.id)
        s.add_all([shelf, book])
        s.flush()
        s.add(ReadingSession(user_id=owner.id, book_id=book.id, started_at=datetime(Y, 6, 1, 20),
                             ended_at=datetime(Y, 6, 1, 21), duration_seconds=3600,
                             pages_turned=40, device="kindle"))
        s.commit()
        ids = (owner.id, shelf.id, book.id)
    with eng.begin() as conn:
        for tok, col, val, exp in (("old-shelf-token-0001", "saved_filter_id", ids[1], None),
                                   ("old-series-token-001", "series_name", "Kept Series", None),
                                   ("old-book-token-00001", "book_id", ids[2], "2999-01-01 00:00:00")):
            conn.execute(text(
                f"INSERT INTO share_links (token, {col}, owner_id, created_at, expires_at) "
                f"VALUES (:t, :v, :o, '2026-01-02 03:04:05', :e)"), {"t": tok, "v": val, "o": ids[0], "e": exp})

    upgrade_share_links(eng)
    upgrade_share_links(eng)  # idempotent

    with eng.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(share_links)"))}
        rows = conn.execute(text("SELECT token, expires_at, year FROM share_links ORDER BY id")).fetchall()
        idx = {r[1] for r in conn.execute(text("PRAGMA index_list(share_links)"))}
    assert NEW_COLUMNS <= cols
    assert [(r[0], r[2]) for r in rows] == [("old-shelf-token-0001", None), ("old-series-token-001", None),
                                            ("old-book-token-00001", None)]
    assert rows[2][1].startswith("2999-01-01")
    assert "uq_share_links_owner_year" in idx

    session = Session(eng, autoflush=False)
    app = create_app()

    def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as c:
            c.headers["Authorization"] = f"Bearer {create_access_token(subject=ids[0])}"
            kinds = {}
            for tok in ("old-shelf-token-0001", "old-series-token-001", "old-book-token-00001"):
                r = c.get(f"/api/share/{tok}")
                assert r.status_code == 200, (tok, r.text)
                kinds[tok] = r.json()["kind"]
            assert kinds == {"old-shelf-token-0001": "shelf", "old-series-token-001": "series",
                             "old-book-token-00001": "book"}
            assert c.get(f"/api/shelves/{ids[1]}/share").json()["token"] == "old-shelf-token-0001"

            made = c.post(URL)
            assert made.status_code == 201, made.text
            pub = c.get(f"/api/share/{made.json()['token']}").json()
            assert pub["kind"] == "yearbook" and pub["yearbook"]["totals"]["seconds"] == 3600
            listed = c.get("/api/share-links").json()
            assert sorted(r["kind"] for r in listed) == ["book", "series", "shelf", "yearbook"]

            # The unique index holds one Yearbook link per (owner, year) in the database too.
            with eng.begin() as conn:
                try:
                    conn.execute(text(
                        "INSERT INTO share_links (token, owner_id, created_at, year) "
                        "VALUES ('dupe-token-000000001', :o, '2026-01-01', :y)"), {"o": ids[0], "y": Y})
                    raise AssertionError("duplicate Yearbook link was accepted")
                except Exception as exc:  # noqa: BLE001
                    assert "UNIQUE" in str(exc)
    finally:
        app.dependency_overrides.clear()
        session.close()
        eng.dispose()


def test_private_series_rows_stay_out_of_share_storage(client: TestClient, db: Session, admin_user,
                                                       make_book):
    """The stored choice is read, never written, by the share routes."""
    user, _ = admin_user
    _year_with_a_private_series(make_book, db, user.id)
    client.post(URL, json={"private": [SECRET]})
    assert db.query(YearbookPrivateSeries).count() == 0
    stored = json.loads(db.query(ShareLink).one().payload_json)
    assert stored["year"] == Y


def test_one_star_and_book_facts_go_through_the_whitelist(client: TestClient, db: Session, admin_user,
                                                         make_book):
    """The one-star block and the per-book facts of the hover label are in the
    public copy, exactly as the whitelist names them; a private one-star book
    is in neither."""
    from backend.api.share import _YEARBOOK_SPEC
    from backend.models.user_book_status import UserBookStatus

    user, _ = admin_user
    b = _a_year(make_book, db, user.id, title="Grey Corridor 1", series="Grey Corridor")
    db.add(UserBookStatus(user_id=user.id, book_id=b.id, status="read", rating=1.0,
                          rated_at=datetime(Y, 3, 20, 9, 0), updated_at=datetime(Y, 3, 20, 9, 0)))
    secret = _book(make_book, "Whisper Volume 7", series=SECRET, idx=7, cover="secret7.jpg")
    _session(db, user.id, secret.id, datetime(Y, 5, 1, 20, 0), secs=7200, p0=0.0, p1=0.4)
    db.add(UserBookStatus(user_id=user.id, book_id=secret.id, status="reading", rating=0.5,
                          rated_at=datetime(Y, 5, 2, 9, 0), updated_at=datetime(Y, 5, 2, 9, 0)))
    db.flush()

    live = client.get(f"/api/stats/yearbook?year={Y}&private={SECRET}").json()
    token = client.post(URL, json={"private": [SECRET]}).json()["token"]
    pub = _public(client, token).json()["yearbook"]
    assert pub["one_star"] == live["one_star"] == {"count": 1, "books": [
        {"book": b.id, "rating": 1.0, "seconds": 4 * 3600, "finished": True, "marked": True}]}
    assert set(pub["one_star"]) == set(_YEARBOOK_SPEC["one_star"])
    assert set(pub["one_star"]["books"][0]) == set(_YEARBOOK_SPEC["one_star"]["books"][0])
    entry = pub["books"][str(b.id)]
    assert set(entry) == set(_YEARBOOK_SPEC["books"].item)
    assert (entry["finished_on"], entry["seconds"]) == ("2025-03-06", 4 * 3600)
    assert "description" not in entry
    assert str(secret.id) not in pub["books"]
    assert _leaks(pub, {SECRET}, {secret.title}, {secret.id}, {secret.cover_path}) == []


def test_whitelist_keeps_only_the_named_one_star_and_fact_fields():
    from backend.api.share import _YEARBOOK_SPEC, _whitelist

    got = _whitelist({
        "one_star": {"count": 1, "owner": "x", "books": [{"book": 3, "rating": 1.0, "seconds": 60,
                                                           "finished": False, "marked": True,
                                                           "review": "awful"}]},
        "books": {"3": {"title": "A", "finished_on": "2025-02-01", "seconds": 60,
                        "description": "a long synopsis", "review": "awful"}},
    }, _YEARBOOK_SPEC)
    assert got == {"one_star": {"count": 1, "books": [{"book": 3, "rating": 1.0, "seconds": 60,
                                                       "finished": False, "marked": True}]},
                   "books": {"3": {"title": "A", "finished_on": "2025-02-01", "seconds": 60}}}


def test_one_more_in_a_link_names_no_private_book(client: TestClient, db: Session, admin_user, make_book):
    from backend.api.share import _YEARBOOK_SPEC

    user, _ = admin_user
    secret, glass, paper = _late_nights(make_book, db, user.id)
    client.post(URL, json={"private": [SECRET]})
    stored = json.loads(db.query(ShareLink).one().payload_json)
    one = stored["one_more"]
    assert one == client.get(f"/api/stats/yearbook?year={Y}&private={SECRET}").json()["one_more"]
    assert set(one) == set(_YEARBOOK_SPEC["one_more"])
    assert one["count"] == 22  # still counted
    assert one["record"]["book"] == glass.id
    assert [b["book"] for b in one["books"]] == [glass.id, paper.id]
    assert one["deep"]["longest"]["book"] == glass.id
    assert _leaks(stored, {SECRET}, {secret.title}, {secret.id}, {secret.cover_path}) == []

    # Only private books: the counts, and no book at all.
    glass.series = paper.series = SECRET
    db.flush()
    assert client.post(f"{URL}/refresh", json={"private": [SECRET]}).status_code == 200
    db.expire_all()
    one = json.loads(db.query(ShareLink).one().payload_json)["one_more"]
    assert (one["count"], one["record"], one["books"]) == (22, None, [])


def test_whitelist_drops_unknown_fields_of_one_more():
    from backend.api.share import _YEARBOOK_SPEC, _whitelist

    clean = {"count": 22, "nights": 3, "reading_nights": 10, "past_seconds": 60,
             "record": {"date": "2025-01-09", "count": 7, "until": "00:25", "book": 3},
             "books": [{"book": 3, "count": 7}], "usual_lights_out": "23:00",
             "deep": {"share": 0.8, "seconds": 60, "total_seconds": 75,
                      "longest": {"seconds": 60, "date": "2025-01-09", "book": 3}}}
    noisy = json.loads(json.dumps(clean))
    noisy["by_night"] = [{"date": "2025-01-08"}]
    noisy["record"]["title"] = noisy["books"][0]["title"] = "Whisper Volume 1"
    noisy["deep"]["by_hour"] = [1]
    noisy["deep"]["longest"]["title"] = "Whisper Volume 1"
    assert _whitelist({"one_more": noisy}, _YEARBOOK_SPEC) == {"one_more": clean}


def test_a_link_made_before_one_more_is_served_as_it_was(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _late_nights(make_book, db, user.id)
    token = client.post(URL, json={}).json()["token"]
    link = db.query(ShareLink).one()
    old = json.loads(link.payload_json)
    del old["one_more"]
    link.payload_json = json.dumps(old)
    db.flush()
    r = _public(client, token)
    assert r.status_code == 200
    assert r.json()["yearbook"] == old
