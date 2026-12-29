"""POST /api/reading/turns: page turns of Tome's own readers."""
import time

import pytest
from sqlalchemy.orm import Session

from backend.core.security import create_access_token, hash_password
from backend.models.book import Book
from backend.models.reader_turn import ReaderTurn
from backend.models.user import User

URL = "/api/reading/turns"


def _user(db: Session, name: str, role: str = "member") -> tuple[User, dict]:
    user = User(username=name, email=f"{name}@example.com", hashed_password=hash_password("pw"),
                is_active=True, is_admin=False, role=role, must_change_password=False)
    db.add(user)
    db.flush()
    return user, {"Authorization": f"Bearer {create_access_token(subject=user.id)}"}


def _turn(at: int, **over) -> dict:
    return {"at": at, "seconds": 23, "fraction": 0.4012, "screen": 0.0021, **over}


def _body(book_id: int, *turns: dict) -> dict:
    return {"book_id": book_id, "source": "web", "turns": list(turns)}


def test_stores_turns_once(client, db, make_book, admin_user):
    book = make_book(title="The Glass Orchard")
    now = int(time.time())
    first, second = _turn(now - 60), _turn(now - 30, fraction=0.4033)
    r = client.post(URL, json=_body(book.id, first))
    assert (r.status_code, r.json()) == (200, {"stored": 1, "known": 0})
    r = client.post(URL, json=_body(book.id, first, second))
    assert r.json() == {"stored": 1, "known": 1}
    row = db.query(ReaderTurn).order_by(ReaderTurn.at).first()
    assert (row.user_id, row.book_id, row.at, row.seconds, row.fraction, row.screen, row.source) == (
        admin_user[0].id, book.id, now - 60, 23, 0.4012, 0.0021, "web")


def test_same_second_in_another_book_or_by_another_reader_is_its_own_turn(client, db, make_book):
    one, two = make_book(title="The Glass Orchard"), make_book(title="Salt and Ember")
    _, member = _user(db, "second")
    turn = _turn(int(time.time()) - 60)
    assert client.post(URL, json=_body(one.id, turn)).json()["stored"] == 1
    assert client.post(URL, json=_body(two.id, turn)).json()["stored"] == 1
    assert client.post(URL, json=_body(one.id, turn), headers=member).json()["stored"] == 1


def test_short_and_future_turns_are_dropped_and_long_ones_capped(client, db, make_book):
    book = make_book(title="The Glass Orchard")
    now = int(time.time())
    r = client.post(URL, json=_body(
        book.id, _turn(now - 500, seconds=1), _turn(now - 400, seconds=-5), _turn(0),
        _turn(now + 2 * 86400), _turn(2**70), _turn(now - 300, seconds=2), _turn(now - 200, seconds=9000)))
    assert r.json() == {"stored": 2, "known": 0}
    assert [t.seconds for t in db.query(ReaderTurn).order_by(ReaderTurn.at)] == [2, 120]


def test_fraction_and_screen_stay_between_zero_and_one(client, db, make_book):
    book = make_book(title="The Glass Orchard")
    assert client.post(URL, json=_body(
        book.id, _turn(int(time.time()) - 60, fraction=1.4, screen=-0.2))).status_code == 200
    row = db.query(ReaderTurn).one()
    assert (row.fraction, row.screen) == (1.0, 0.0)


def test_hidden_and_missing_books_are_404(client, db):
    owner, _ = _user(db, "owner")
    _, other = _user(db, "other")
    hidden = Book(title="Private Notes", status="active", added_by=owner.id)
    db.add(hidden)
    db.flush()
    turn = _turn(int(time.time()) - 60)
    for book_id in (hidden.id, 987654, -1, 2**70):
        assert client.post(URL, json=_body(book_id, turn), headers=other).status_code == 404
    assert db.query(ReaderTurn).count() == 0


def test_a_guest_may_send_turns_for_a_book_they_can_read(client, db, make_book):
    guest, headers = _user(db, "visitor", role="guest")
    book = make_book(title="The Glass Orchard")
    r = client.post(URL, json=_body(book.id, _turn(int(time.time()) - 60)), headers=headers)
    assert (r.status_code, r.json()["stored"]) == (200, 1)
    assert db.query(ReaderTurn).one().user_id == guest.id


def test_at_most_500_turns_per_call(client, make_book):
    book = make_book(title="The Glass Orchard")
    start = int(time.time()) - 5000
    turns = [_turn(start + 3 * i, seconds=3) for i in range(501)]
    assert client.post(URL, json=_body(book.id, *turns)).status_code == 422
    assert client.post(URL, json=_body(book.id, *turns[:500])).json() == {"stored": 500, "known": 0}
    assert client.post(URL, json=_body(book.id)).json() == {"stored": 0, "known": 0}


@pytest.mark.parametrize("over", [
    {"book_id": None}, {"turns": "x"}, {"turns": [{"at": 1}]}, {"source": "somewhere"},
])
def test_malformed_body_is_422(client, make_book, over):
    body = {**_body(make_book(title="The Glass Orchard").id, _turn(1700000000)), **over}
    assert client.post(URL, json=body).status_code == 422


def test_needs_a_sign_in(client, make_book):
    body = _body(make_book(title="The Glass Orchard").id, _turn(1700000000))
    assert client.post(URL, json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
