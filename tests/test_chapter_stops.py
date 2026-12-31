"""POST /api/tome-sync/chapter-stops: what the card at a chapter end was answered."""
import time
import uuid

import pytest
from sqlalchemy.orm import Session

from backend.core.security import create_access_token, hash_password
from backend.models.book import Book
from backend.models.chapter_stop import ChapterStop
from backend.models.tome_sync import ApiKey
from backend.models.user import User

URL = "/api/tome-sync/chapter-stops"


def _member(db: Session, name: str) -> tuple[User, dict]:
    user = User(username=name, email=f"{name}@example.com", hashed_password=hash_password("pw"),
                is_active=True, is_admin=False, role="member", must_change_password=False)
    db.add(user)
    db.flush()
    key = f"tk_{name}"
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key(key), label="t"))
    db.flush()
    return user, {"Authorization": f"Bearer {key}"}


@pytest.fixture()
def reader(db: Session) -> tuple[User, dict]:
    return _member(db, "nightreader")


def _event(**over) -> dict:
    return {"uuid": str(uuid.uuid4()), "book_id": None, "at": int(time.time()) - 60,
            "choice": "more", "fraction": 0.41, "chapter": "Chapter 3", "device": "Kobo", **over}


def test_stores_what_was_sent(client, db, reader, make_book):
    user, headers = reader
    book = make_book(title="The Glass Orchard")
    event = _event(book_id=book.id, choice="night")
    r = client.post(URL, json={"events": [event]}, headers=headers)
    assert r.status_code == 200
    assert r.json() == {"stored": 1, "known": 0, "skipped": 0}
    row = db.query(ChapterStop).one()
    assert (row.user_id, row.book_id, row.at, row.choice, row.fraction, row.chapter, row.device,
            row.event_uuid) == (user.id, book.id, event["at"], "night", 0.41, "Chapter 3", "Kobo",
                                event["uuid"])


def test_sending_again_stores_nothing_twice(client, db, reader):
    _, headers = reader
    first, second = _event(), _event(choice="stop")
    client.post(URL, json={"events": [first]}, headers=headers)
    r = client.post(URL, json={"events": [first, second, second]}, headers=headers)
    assert r.json() == {"stored": 1, "known": 2, "skipped": 0}
    assert db.query(ChapterStop).count() == 2


def test_missing_or_hidden_book_is_stored_without_it(client, db, reader):
    _, headers = reader
    other, _ = _member(db, "someoneelse")
    hidden = Book(title="Private Notes", status="active", added_by=other.id)
    db.add(hidden)
    db.flush()
    r = client.post(URL, headers=headers, json={"events": [
        _event(book_id=hidden.id), _event(book_id=987654), _event(book_id=-1), _event(book_id=2**70)]})
    assert r.json()["stored"] == 4
    assert {row.book_id for row in db.query(ChapterStop)} == {None}


def test_unknown_choice_and_far_future_are_skipped(client, db, reader):
    _, headers = reader
    now = int(time.time())
    r = client.post(URL, headers=headers, json={"events": [
        _event(choice="later"), _event(at=now + 2 * 86400), _event(at=0), _event(at=now + 3600)]})
    assert r.json() == {"stored": 1, "known": 0, "skipped": 3}


def test_odd_values_do_not_block_the_batch(client, db, reader):
    _, headers = reader
    r = client.post(URL, headers=headers, json={"events": [
        _event(chapter="x" * 900, device="  ", fraction=1.7),
        {"uuid": str(uuid.uuid4()), "at": 1700000000, "choice": "stop"}]})
    assert r.json()["stored"] == 2
    row = db.query(ChapterStop).order_by(ChapterStop.id).first()
    assert (len(row.chapter), row.device, row.fraction) == (512, None, None)


@pytest.mark.parametrize("body", [
    {}, {"events": "x"}, {"events": [{"uuid": "short", "at": 1, "choice": "more"}]},
    {"events": [{"uuid": "0" * 36, "choice": "more"}]},
])
def test_malformed_body_is_422(client, db, reader, body):
    assert client.post(URL, json=body, headers=reader[1]).status_code == 422
    assert db.query(ChapterStop).count() == 0


def test_at_most_200_per_call(client, reader):
    _, headers = reader
    assert client.post(URL, json={"events": [_event() for _ in range(201)]}, headers=headers).status_code == 422
    assert client.post(URL, json={"events": [_event() for _ in range(200)]},
                       headers=headers).json()["stored"] == 200
    assert client.post(URL, json={"events": []}, headers=headers).json() == {
        "stored": 0, "known": 0, "skipped": 0}


def test_reader_key_and_web_token_are_refused(client, db, reader):
    user, _ = reader
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key("tk_xteink"), label="r",
                  kind=ApiKey.KIND_READER))
    db.flush()
    assert client.post(URL, json={"events": [_event()]},
                       headers={"Authorization": "Bearer tk_xteink"}).status_code == 401
    assert client.post(URL, json={"events": [_event()]}).status_code == 401
    assert db.query(ChapterStop).count() == 0


# ── The same answers from the web reader ─────────────────────────────────────

WEB_URL = "/api/reading/chapter-stops"


def test_web_reader_answers_are_stored_for_the_signed_in_user(client, db, admin_user, make_book):
    book = make_book(title="The Glass Orchard")
    event = _event(book_id=book.id, device="web")
    r = client.post(WEB_URL, json={"events": [event]})
    assert (r.status_code, r.json()) == (200, {"stored": 1, "known": 0, "skipped": 0})
    row = db.query(ChapterStop).one()
    assert (row.user_id, row.book_id, row.choice, row.device) == (admin_user[0].id, book.id, "more", "web")
    r = client.post(WEB_URL, json={"events": [event, _event(choice="later")]})
    assert r.json() == {"stored": 0, "known": 1, "skipped": 1}


def test_web_route_wants_a_sign_in_not_a_plugin_key(client, db, reader):
    assert client.post(WEB_URL, json={"events": [_event()]}, headers=reader[1]).status_code == 401
    assert db.query(ChapterStop).count() == 0


def test_web_route_leaves_a_hidden_book_out(client, db, reader):
    user, _ = reader
    other, _ = _member(db, "someoneelse")
    hidden = Book(title="Private Notes", status="active", added_by=other.id)
    db.add(hidden)
    db.flush()
    r = client.post(WEB_URL, json={"events": [_event(book_id=hidden.id)]},
                    headers={"Authorization": f"Bearer {create_access_token(subject=user.id)}"})
    assert r.json()["stored"] == 1
    assert db.query(ChapterStop).one().book_id is None
