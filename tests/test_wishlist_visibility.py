"""The wishlist must not show a member books they are not allowed to see.

Three ways a book is hidden from a member: it sits in someone's private
library, it is another member's unfiled upload, or it carries a tag excluded
for the account. Every wishlist surface is walked against all three.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from backend.core.security import create_access_token, hash_password
from backend.models.book import Book, BookFile, BookTag
from backend.models.library import Library
from backend.models.notification import Notification
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.models.wish import Wish
from backend.services.wish_matcher import find_matching_books, match_on_book_created


def _member(db: Session, name: str, excluded: list[str] | None = None):
    u = User(
        username=name, email=f"{name}@example.com",
        hashed_password=hash_password("password123"),
        is_active=True, is_admin=False, role="member", must_change_password=False,
        excluded_tags=json.dumps(excluded) if excluded else None,
    )
    db.add(u)
    db.flush()
    return u, {"Authorization": f"Bearer {create_access_token(subject=u.id)}"}


def _book(db: Session, title: str, owner_id: int, series: str | None = None,
          index: float | None = None, isbn: str | None = None,
          content_hash: str | None = None) -> Book:
    b = Book(title=title, author="A. Writer", series=series, series_index=index,
             isbn=isbn, status="active", added_by=owner_id, content_hash=content_hash)
    db.add(b)
    db.flush()
    db.add(BookFile(book_id=b.id, file_path=f"/library/{b.id}/x.epub", format="epub",
                    file_size=10, content_hash=content_hash))
    db.flush()
    return b


def _wish(db: Session, user: User, **kw) -> Wish:
    w = Wish(user_id=user.id, status="open", kind="wish", **kw)
    db.add(w)
    db.flush()
    return w


@pytest.fixture()
def cast(db: Session, admin_user):
    """An admin, the owner of the hidden books and the member who must not
    see them, plus one book for each way of being hidden and one visible."""
    admin, _ = admin_user
    alice, alice_h = _member(db, "alice")
    mallory, mallory_h = _member(db, "mallory", excluded=["adult"])

    lib = Library(name="Alice private", is_public=False, owner_id=alice.id)
    db.add(lib)
    db.flush()
    in_private = _book(db, "Quiet Orchard 1", admin.id, series="Quiet Orchard", index=1)
    in_private.libraries.append(lib)
    unfiled = _book(db, "Quiet Orchard 2", alice.id, series="Quiet Orchard", index=2)
    tagged = _book(db, "Quiet Orchard 3", admin.id, series="Quiet Orchard", index=3)
    db.add(BookTag(book_id=tagged.id, tag="Adult", source="user"))
    shown = _book(db, "Quiet Orchard 4", admin.id, series="Quiet Orchard", index=4)
    db.flush()
    return {
        "admin": admin, "alice": alice, "alice_h": alice_h,
        "mallory": mallory, "mallory_h": mallory_h,
        "hidden": [in_private, unfiled, tagged], "shown": shown,
    }


# ── series coverage ───────────────────────────────────────────────────────────

def test_coverage_lists_only_visible_volumes(client, db, cast):
    for b in cast["hidden"]:
        assert client.get(f"/api/books/{b.id}", headers=cast["mallory_h"]).status_code == 404

    r = client.post("/api/wishlist", headers=cast["mallory_h"],
                    json={"title": "Quiet Orchard", "series": "Quiet Orchard"})
    assert r.status_code == 201, r.text
    wish = client.get("/api/wishlist", headers=cast["mallory_h"]).json()[0]
    assert [c["id"] for c in wish["series_coverage"]] == [cast["shown"].id]


def test_coverage_title_prefix_does_not_reach_hidden_books(client, db, cast):
    """The pull variant: a one-letter series matches every title that starts
    with it."""
    r = client.post("/api/wishlist", headers=cast["mallory_h"],
                    json={"title": "Anything", "series": "q"})
    assert r.status_code == 201, r.text
    wish = client.get("/api/wishlist", headers=cast["mallory_h"]).json()[0]
    assert [c["id"] for c in wish["series_coverage"]] == [cast["shown"].id]


def test_admin_coverage_still_lists_every_volume(client, db, cast):
    _wish(db, cast["mallory"], title="Quiet Orchard", series="Quiet Orchard")
    rows = client.get("/api/admin/wishlist").json()
    assert len(rows[0]["series_coverage"]) == 4


# ── forward matcher (a new book arrives) ──────────────────────────────────────

def test_hidden_arrival_tells_the_requester_nothing(client, db, cast):
    wish = _wish(db, cast["mallory"], title="Quiet Orchard", series="Quiet Orchard")
    for b in cast["hidden"]:
        match_on_book_created(db, b)
    db.flush()

    assert db.query(Notification).filter_by(user_id=cast["mallory"].id).count() == 0
    assert db.query(UserBookStatus).filter_by(user_id=cast["mallory"].id).count() == 0
    assert client.get("/api/notifications", headers=cast["mallory_h"]).json() == []
    mine = client.get("/api/wishlist", headers=cast["mallory_h"]).json()[0]
    assert not mine["suggested_book_ids"]

    # The admin still gets the suggestion: it is their list to act on.
    assert sorted(json.loads(wish.suggested_book_ids)) == sorted(b.id for b in cast["hidden"])


def test_visible_arrival_still_notifies(client, db, cast):
    _wish(db, cast["mallory"], title="Quiet Orchard", series="Quiet Orchard")
    match_on_book_created(db, cast["shown"])
    db.flush()

    notes = client.get("/api/notifications", headers=cast["mallory_h"]).json()
    assert [n["link"] for n in notes] == [f"/books/{cast['shown'].id}"]
    row = db.query(UserBookStatus).filter_by(user_id=cast["mallory"].id).one()
    assert (row.book_id, row.status) == (cast["shown"].id, "want_to_read")
    mine = client.get("/api/wishlist", headers=cast["mallory_h"]).json()[0]
    assert mine["suggested_book_ids"] == [cast["shown"].id]


def test_stored_suggestions_are_cut_to_visible_books(client, db, cast):
    """Ids stored before this fix, or for a book hidden later, stay in the
    column; the member routes leave them out."""
    ids = [b.id for b in cast["hidden"]] + [cast["shown"].id]
    _wish(db, cast["mallory"], title="Quiet Orchard 4", suggested_book_ids=json.dumps(ids))
    mine = client.get("/api/wishlist", headers=cast["mallory_h"]).json()[0]
    assert mine["suggested_book_ids"] == [cast["shown"].id]


# ── reverse matcher (Hardcover shelf pull, admin list) ────────────────────────

def test_reverse_matcher_respects_the_viewer(db, cast):
    series = Wish(user_id=cast["mallory"].id, title="x", series="Quiet Orchard")
    assert find_matching_books(db, series, cast["mallory"]) == [cast["shown"]]
    assert len(find_matching_books(db, series, cast["admin"])) == 4

    hidden = cast["hidden"][1]
    hidden.isbn = "9781111111111"
    db.flush()
    by_isbn = Wish(user_id=cast["mallory"].id, title="x", isbn="9781111111111")
    assert find_matching_books(db, by_isbn, cast["mallory"]) == []

    fuzzy = Wish(user_id=cast["mallory"].id, title="Quiet Orchard 2", author="A. Writer")
    assert hidden not in find_matching_books(db, fuzzy, cast["mallory"])
    assert hidden in find_matching_books(db, fuzzy, cast["alice"])


# ── upload ────────────────────────────────────────────────────────────────────

@pytest.fixture()
def dirs(tmp_path: Path, monkeypatch):
    lib = tmp_path / "library"
    lib.mkdir()
    monkeypatch.setattr("backend.core.config.settings.library_dir", lib)
    return lib


def test_private_upload_reaches_no_other_member(client, db, cast, dirs, monkeypatch):
    _wish(db, cast["mallory"], title="Any", series="Still Harbour")
    monkeypatch.setattr("backend.api.books.extract_metadata", lambda *a, **kw: {
        "title": "Still Harbour 7", "author": "Alice Writer",
        "series": "Still Harbour", "series_index": 7.0})
    r = client.post("/api/books/upload", headers=cast["alice_h"],
                    files={"file": ("a.epub", b"alice-private-bytes", "application/epub+zip")})
    assert r.status_code == 201, r.text
    # Which wishes a book matches is for the admin's prompt only.
    assert not r.json().get("matched_wish_ids")
    book_id = r.json()["id"]
    assert client.get(f"/api/books/{book_id}", headers=cast["mallory_h"]).status_code == 404

    assert client.get("/api/notifications", headers=cast["mallory_h"]).json() == []
    mine = client.get("/api/wishlist", headers=cast["mallory_h"]).json()[0]
    assert not mine["suggested_book_ids"]
    assert not mine["series_coverage"]


def test_same_file_as_a_hidden_book_returns_no_record(client, db, cast, dirs):
    from backend.services.metadata import sha256_file
    probe = dirs / "probe.bin"
    probe.write_bytes(b"the-very-same-bytes")
    digest = sha256_file(probe)
    probe.unlink()
    secret = _book(db, "Alice's Manuscript", cast["alice"].id, content_hash=digest)
    db.query(BookFile).filter_by(book_id=secret.id).delete()
    db.flush()

    r = client.post("/api/books/upload", headers=cast["mallory_h"],
                    files={"file": ("m.epub", b"the-very-same-bytes", "application/epub+zip")})
    assert r.status_code == 409, r.text
    assert "Manuscript" not in r.text and "id" not in r.json()
    # Nothing was attached to the other member's book.
    assert db.query(BookFile).filter_by(book_id=secret.id).count() == 0
