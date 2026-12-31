"""Moving the reading of a book without a file to a book in the library.

A reader's sync makes a book without a file for something Tome does not hold.
When the user has that book in their library after all, under another title,
edition or file, they say so on the entry's page: everything they read on it
goes to the library book and the entry is removed.

The rules these tests hold on to:

- Tome only suggests; one likely book is named, several are only listed;
- the move takes all of the user's reading or changes nothing;
- it works from the entry, so it needs no document and takes all of them;
- a device that still uses the old id is answered on the library book;
- a sync or a second request at the same moment never breaks a move.
"""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.core.config import settings
from backend.core.database import Base, _set_wal_mode, get_db, init_fts
from backend.core.security import create_access_token, hash_password
from backend.models.audit_log import AuditLog
from backend.models.book import BOOK_NO_FILE, Book
from backend.models.chapter_stop import ChapterStop
from backend.models.ko_stats import KoStatsBookMatch, PageStat
from backend.models.kosync import BookMove, KOSyncDocumentMap, KOSyncUser, KOSyncDocumentMeta, OPDSPendingLink, ReadingHistory
from backend.models.library import Library
from backend.models.reading_goal import ReadingGoal
from backend.models.tome_sync import (
    Annotation, AnnotationTombstone, ApiKey, PositionHistory, ReadingSession, TomeSyncPosition,
)
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus

DOC = "0123456789abcdef0123456789abcdef"
DOC2 = "fedcba9876543210fedcba9876543210"
MD5 = "cd" * 16
TITLE = "Harbour Lights, Volume 3: Tidewater"
IN_LIBRARY = "Harbour Lights (Serial), Volume 3: Tidewater"
AUTHOR = "Mara Ellison"
META = {"filename": "Harbour Lights 3.epub", "title": TITLE, "authors": AUTHOR}
XP = "/body/DocFragment[3]/body/p[4]/text().0"
XP2 = "/body/DocFragment[4]/body/p[1]/text().0"


# ── helpers ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def acc(db, admin_user):
    user, _ = admin_user
    row = KOSyncUser(username=user.username, userkey="k" * 32, user_id=user.id)
    db.add(row)
    db.flush()
    return row


def _push(client, acc, document=DOC, percentage=0.25, metadata=META):
    body = {"document": document, "percentage": percentage, "progress": "/body/x[1]",
            "device": "CrossInk", "device_id": "A1B2C3D4E5F6"}
    if metadata is not None:
        body["metadata"] = metadata
    r = client.put("/api/v1/syncs/progress",
                   headers={"x-auth-user": acc.username, "x-auth-key": acc.userkey}, json=body)
    assert r.status_code == 200, r.text


def _reader_session(client, acc, document=DOC, session_id="a" * 32):
    start = int(time.time()) - 7200
    r = client.put("/api/v1/api/v1/stats/sessions",
                   headers={"x-auth-user": acc.username, "x-auth-key": acc.userkey},
                   json={"device_id": "A1B2C3D4E5F6", "items": [{
                       "session_id": session_id, "document": document, "started_at": start,
                       "ended_at": start + 600, "seconds": 600, "utc_offset_minutes": 60}]})
    assert r.status_code == 200, r.text


def _entry(db, user, **fields) -> Book:
    """An entry as a reader's sync leaves it, without any document."""
    book = Book(**{"title": TITLE, "author": AUTHOR, **fields}, status=BOOK_NO_FILE,
                is_reviewed=True, added_by=user.id)
    db.add(book)
    db.flush()
    return book


def _member(db, name="reader") -> tuple[User, dict]:
    user = User(username=name, email=f"{name}@example.com", hashed_password=hash_password("pw"),
                is_active=True, is_admin=False, role="member", must_change_password=False)
    db.add(user)
    db.flush()
    return user, {"Authorization": f"Bearer {create_access_token(subject=user.id)}"}


def _plugin(db, user) -> dict:
    plaintext = ApiKey.generate()
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key(plaintext),
                  key_prefix=plaintext[:11], label="kindle"))
    db.flush()
    return {"Authorization": f"Bearer {plaintext}"}


def _log(client, book_id, minutes=30, **headers):
    r = client.post(f"/api/books/{book_id}/sessions", json={"duration_minutes": minutes}, **headers)
    assert r.status_code == 201, r.text


def _match(client, entry_id, **kw) -> tuple:
    r = client.get(f"/api/books/{entry_id}/library-match", **kw)
    assert r.status_code == 200, r.text
    body = r.json()
    return (body["suggestion"] or {}).get("id"), [c["id"] for c in body["candidates"]]


def _move(client, entry_id, target_id, **kw):
    return client.post(f"/api/books/{entry_id}/move-reading", json={"target_book_id": target_id}, **kw)


def _status(db, user, book_id):
    return db.query(UserBookStatus).filter_by(user_id=user.id, book_id=book_id).one_or_none()


# ── moving ───────────────────────────────────────────────────────────────────

def test_an_entry_with_sessions_and_a_rating_moves_to_the_suggested_book(db, client, admin_user, acc, make_book):
    user, _ = admin_user
    real = make_book(title=IN_LIBRARY, author=AUTHOR)
    _push(client, acc, percentage=0.6)
    entry = db.query(Book).filter(Book.status == BOOK_NO_FILE).one()
    _reader_session(client, acc)
    _log(client, entry.id, 30)
    _log(client, entry.id, 45)
    assert client.put(f"/api/books/{entry.id}/rating", json={"rating": 4.5, "review": "Salt air."}).status_code == 200
    old_id = entry.id

    r = client.get(f"/api/books/{old_id}/library-match")
    suggestion = r.json()["suggestion"]
    assert (suggestion["id"], suggestion["title"], suggestion["author"]) == (real.id, IN_LIBRARY, AUTHOR)
    assert {"series", "series_index", "cover_path", "cover_color", "updated_at"} <= set(suggestion)

    r = _move(client, old_id, real.id)
    assert r.status_code == 200 and r.json() == {"book_id": real.id}, r.text

    db.expire_all()
    assert db.get(Book, old_id) is None
    assert client.get(f"/api/books/{old_id}").status_code == 404
    sessions = db.query(ReadingSession).filter_by(user_id=user.id).all()
    assert [s.book_id for s in sessions] == [real.id] * 3
    assert sorted(s.duration_seconds for s in sessions) == [600, 1800, 2700]
    row = db.query(UserBookStatus).filter_by(user_id=user.id).one()
    assert (row.book_id, row.status, row.rating, row.review) == (real.id, "reading", 4.5, "Salt air.")
    assert row.progress_pct == pytest.approx(0.6)
    assert {h.book_id for h in db.query(ReadingHistory).filter_by(user_id=user.id)} == {real.id}
    # The next push of that file lands on the library book.
    _push(client, acc, percentage=0.7)
    db.expire_all()
    assert db.query(KOSyncDocumentMap).one().book_id == real.id
    assert db.query(Book).filter(Book.status == BOOK_NO_FILE).count() == 0


def test_an_entry_with_no_document_left_moves(db, client, admin_user, make_book):
    user, _ = admin_user
    real = make_book(title=IN_LIBRARY, author=AUTHOR)
    entry = _entry(db, user)
    _log(client, entry.id)
    client.put(f"/api/books/{entry.id}/rating", json={"rating": 5})
    old_id = entry.id
    assert _move(client, old_id, real.id).status_code == 200
    db.expire_all()
    assert db.get(Book, old_id) is None
    assert db.query(ReadingSession).one().book_id == real.id
    assert _status(db, user, real.id).rating == 5


def test_an_entry_nothing_was_recorded_on_goes(db, client, admin_user, make_book):
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    old_id = entry.id
    assert _move(client, old_id, real.id).status_code == 200
    db.expire_all()
    assert db.get(Book, old_id) is None and _status(db, user, real.id) is None


def test_all_documents_of_an_entry_move_together(db, client, admin_user, acc, make_book):
    user, _ = admin_user
    real = make_book(title=IN_LIBRARY, author=AUTHOR)
    _push(client, acc)
    _push(client, acc, document=DOC2, percentage=0.4)
    entry = db.query(Book).filter(Book.status == BOOK_NO_FILE).one()
    _reader_session(client, acc)
    _reader_session(client, acc, document=DOC2, session_id="b" * 32)
    old_id = entry.id
    assert _move(client, old_id, real.id).status_code == 200
    db.expire_all()
    assert {m.document: m.book_id for m in db.query(KOSyncDocumentMap)} == {DOC: real.id, DOC2: real.id}
    assert [s.book_id for s in db.query(ReadingSession)] == [real.id] * 2
    assert {h.book_id for h in db.query(ReadingHistory)} == {real.id}
    assert db.get(Book, old_id) is None


def test_a_library_book_with_a_document_of_its_own_takes_the_reading(db, client, admin_user, acc, make_book):
    user, _ = admin_user
    real = make_book(title=IN_LIBRARY, author=AUTHOR)
    _push(client, acc, document=DOC2, percentage=0.05, metadata=None)
    assert client.post(f"/api/books/{real.id}/link-kosync", json={"document": DOC2}).status_code == 200
    _push(client, acc, percentage=0.6)
    entry = db.query(Book).filter(Book.status == BOOK_NO_FILE).one()
    old_id = entry.id
    assert _move(client, old_id, real.id).status_code == 200
    db.expire_all()
    assert {m.document: m.book_id for m in db.query(KOSyncDocumentMap)} == {DOC: real.id, DOC2: real.id}
    assert db.get(Book, old_id) is None
    assert _status(db, user, real.id).progress_pct == pytest.approx(0.6)


def test_the_library_books_own_rating_stays_and_the_further_reading_carries(db, client, admin_user, make_book):
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    finished = datetime(2026, 11, 3, 20, 0)
    db.add_all([
        UserBookStatus(user_id=user.id, book_id=real.id, status="reading", progress_pct=0.2, rating=3.0),
        UserBookStatus(user_id=user.id, book_id=entry.id, status="read", progress_pct=1.0, rating=5.0,
                       review="Read twice.", finished_at=finished),
    ])
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    db.expire_all()
    row = db.query(UserBookStatus).filter_by(user_id=user.id).one()
    assert (row.book_id, row.status, row.progress_pct, row.rating, row.review, row.finished_at) == (
        real.id, "read", 1.0, 3.0, "Read twice.", finished)


@pytest.mark.parametrize("theirs, mine, kept", [
    ("Salt air.", "Read it twice.", "Salt air.\n\nRead it twice."),
    ("Salt air.", " Salt air.\n", "Salt air."),
    ("Salt air.", None, "Salt air."),
    ("  ", "Read it twice.", "Read it twice."),
    (None, "Read it twice.", "Read it twice."),
])
def test_no_review_is_lost(db, client, admin_user, make_book, theirs, mine, kept):
    """Both texts stay, the library book's first; the same text stays once."""
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    db.add_all([UserBookStatus(user_id=user.id, book_id=real.id, status="read", rating=3.0, review=theirs),
                UserBookStatus(user_id=user.id, book_id=entry.id, status="read", rating=5.0, review=mine)])
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    db.expire_all()
    row = _status(db, user, real.id)
    assert (row.rating, row.review) == (3.0, kept)


@pytest.fixture()
def plugin_entry(db, client):
    """A member whose plugin synced an unknown file: position, session, one
    highlight and one deleted highlight. ``(user, web, plugin, entry id)``."""
    user, web = _member(db)
    plugin = _plugin(db, user)
    r = client.post("/api/tome-sync/resolve", headers=plugin, json={
        "filename": "Harbour Lights 3.epub", "ko_md5": MD5, "metadata": {"title": TITLE, "authors": AUTHOR}})
    assert r.status_code == 200, r.text
    entry_id = r.json()["book_id"]
    assert client.put(f"/api/tome-sync/position/{entry_id}", headers=plugin,
                      json={"progress": XP, "percentage": 0.31, "device": "Kindle"}).status_code == 200
    now = int(time.time())
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    r = client.post("/api/tome-sync/session", headers=plugin, json={
        "book_id": entry_id, "started_at": stamp(now - 1200), "ended_at": stamp(now - 300),
        "duration_seconds": 900, "progress_start": 0.2, "progress_end": 0.31, "pages_turned": 30,
        "device": "Kindle", "session_uuid": "session-1"})
    assert r.status_code in (200, 201), r.text
    r = client.post(f"/api/tome-sync/annotations/{entry_id}/sync", headers=plugin, json={
        "upserts": [{"anchor": XP, "highlighted_text": "the lamp went out twice",
                     "datetime": "2026-12-01 10:00:00"}],
        "deletes": [{"anchor": XP2, "datetime": "2026-12-01 11:00:00"}]})
    assert r.status_code == 200, r.text
    return user, web, plugin, entry_id


def test_what_the_plugin_recorded_moves_and_the_old_id_answers(db, client, admin_user, make_book, plugin_entry):
    user, web, plugin, old_id = plugin_entry
    real = make_book(title=IN_LIBRARY, author=AUTHOR)
    r = _move(client, old_id, real.id, headers=web)
    assert r.status_code == 200, r.text

    db.expire_all()
    assert db.get(Book, old_id) is None
    pos = db.query(TomeSyncPosition).filter_by(user_id=user.id).one()
    assert (pos.book_id, pos.percentage, pos.progress) == (real.id, 0.31, XP)
    assert {h.book_id for h in db.query(PositionHistory).filter_by(user_id=user.id)} == {real.id}
    assert db.query(ReadingSession).filter_by(user_id=user.id).one().book_id == real.id
    assert db.query(Annotation).filter_by(user_id=user.id).one().book_id == real.id
    assert db.query(AnnotationTombstone).filter_by(user_id=user.id, anchor=XP2).one().book_id == real.id
    assert db.query(BookMove).one().new_book_id == real.id

    r = client.put(f"/api/tome-sync/position/{old_id}", headers=plugin,
                   json={"progress": XP, "percentage": 0.35, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == real.id


def test_the_answers_on_the_chapter_card_move_with_the_reading(db, client, admin_user, make_book, plugin_entry):
    """An answer keeps its book: the entry's goes to the library book, and one
    given in another book stays there."""
    user, web, plugin, old_id = plugin_entry
    real, other = make_book(title=IN_LIBRARY, author=AUTHOR), make_book(title="The Glass Ferry", author=AUTHOR)
    now = int(time.time())
    r = client.post("/api/tome-sync/chapter-stops", headers=plugin, json={"events": [
        {"uuid": "1" * 36, "book_id": old_id, "at": now - 900, "choice": "more"},
        {"uuid": "2" * 36, "book_id": old_id, "at": now - 400, "choice": "night"},
        {"uuid": "3" * 36, "book_id": other.id, "at": now - 100, "choice": "more"}]})
    assert r.status_code == 200 and r.json()["stored"] == 3, r.text

    assert _move(client, old_id, real.id, headers=web).status_code == 200
    db.expire_all()
    assert sorted((s.event_uuid[0], s.book_id) for s in db.query(ChapterStop).filter_by(user_id=user.id)) == [
        ("1", real.id), ("2", real.id), ("3", other.id)]


def test_imported_page_statistics_move_once(db, client, admin_user, make_book):
    """The same page, moment and device is one row. Two devices are two."""
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    for book_id, page, device in ((real.id, 1, "Kindle"), (entry.id, 1, "Kindle"), (entry.id, 1, "KOReader"),
                                  (entry.id, 2, "KOReader")):
        db.add(PageStat(user_id=user.id, book_id=book_id, page=page, total_pages=300,
                        start_time=1_700_000_000 + page, duration_seconds=40, device=device))
    db.add(KoStatsBookMatch(user_id=user.id, ko_md5=MD5, book_id=entry.id, method="manual", status="matched"))
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    db.expire_all()
    assert sorted((p.book_id, p.page, p.device) for p in db.query(PageStat)) == [
        (real.id, 1, "KOReader"), (real.id, 1, "Kindle"), (real.id, 2, "KOReader")]
    assert db.query(KoStatsBookMatch).one().book_id == real.id


@pytest.mark.parametrize("already", [False, True])
def test_a_goal_to_finish_the_entry_is_about_the_library_book_now(db, client, admin_user, make_book, already):
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    db.add(ReadingGoal(user_id=user.id, kind="finish_by", target=1, target_book_id=entry.id, due_date=date(2027, 3, 1)))
    if already:
        db.add(ReadingGoal(user_id=user.id, kind="finish_by", target=1, target_book_id=real.id,
                           due_date=date(2027, 2, 1)))
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    db.expire_all()
    goal = db.query(ReadingGoal).one()
    assert (goal.target_book_id, goal.due_date) == (real.id, date(2027, 2 if already else 3, 1))


def test_a_deleted_goal_on_the_library_book_does_not_count(db, client, admin_user, make_book):
    """The entry's live goal moves; the deleted one stays as it was."""
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    db.add_all([
        ReadingGoal(user_id=user.id, kind="finish_by", target=1, target_book_id=real.id, due_date=date(2027, 2, 1),
                    deleted_at=datetime(2026, 12, 1)),
        ReadingGoal(user_id=user.id, kind="finish_by", target=1, target_book_id=entry.id, due_date=date(2027, 3, 1)),
    ])
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    db.expire_all()
    goals = db.query(ReadingGoal).order_by(ReadingGoal.due_date).all()
    assert [(g.target_book_id, g.due_date, g.deleted_at is None) for g in goals] == [
        (real.id, date(2027, 2, 1), False), (real.id, date(2027, 3, 1), True)]


def test_the_documents_are_tracked_again_after_the_move(db, client, admin_user, make_book):
    """A move links the documents by hand, which lifts an earlier "do not make
    this one again". Another user's word on the same file is left alone."""
    user, _ = admin_user
    other, _web = _member(db)
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    for document in (DOC, DOC2):
        db.add_all([KOSyncDocumentMap(tome_user_id=user.id, document=document, book_id=entry.id),
                    KOSyncDocumentMeta(user_id=user.id, document=document, title=TITLE, ignored=True)])
    db.add(KOSyncDocumentMeta(user_id=other.id, document=DOC, title=TITLE, ignored=True))
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    db.expire_all()
    assert {m.document: m.book_id for m in db.query(KOSyncDocumentMap)} == {DOC: real.id, DOC2: real.id}
    assert sorted((m.user_id == user.id, m.ignored) for m in db.query(KOSyncDocumentMeta)) == [
        (False, True), (True, False), (True, False)]


def test_a_waiting_opds_download_of_the_library_book_is_settled(db, client, admin_user, make_book):
    user, _ = admin_user
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    db.add(OPDSPendingLink(user_id=user.id, book_id=real.id))
    db.flush()
    assert _move(client, entry.id, real.id).status_code == 200
    assert db.query(OPDSPendingLink).count() == 0


def test_the_move_and_the_delete_are_audited(db, client, admin_user, acc, make_book):
    user, _ = admin_user
    real = make_book(title=IN_LIBRARY, author=AUTHOR)
    _push(client, acc)
    entry = db.query(Book).filter(Book.status == BOOK_NO_FILE).one()
    _log(client, entry.id)
    old_id = entry.id
    assert _move(client, old_id, real.id).status_code == 200
    moved = db.query(AuditLog).filter_by(action="books.reading_moved").one()
    assert (moved.user_id, moved.resource_id, moved.resource_title) == (user.id, real.id, IN_LIBRARY)
    assert json.loads(moved.details) == {"from_id": old_id, "from_title": TITLE, "to_id": real.id,
                                         "sessions": 1, "highlights": 0, "documents": 1}
    deleted = db.query(AuditLog).filter_by(action="books.deleted").one()
    assert deleted.resource_id == old_id and json.loads(deleted.details) == {"merged_into": real.id}


# ── refusals ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("what", ["session", "document"])
def test_another_accounts_session_or_document_on_the_entry_blocks_the_move(db, client, admin_user, make_book, what):
    """The entry goes with the move, and someone else's session or document
    would go with it or be stranded, so the whole move is refused. Only these
    two block; see the next test for the rest."""
    admin, _ = admin_user
    user, web = _member(db)
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    db.add(KOSyncDocumentMap(tome_user_id=user.id, document=DOC, book_id=entry.id))
    _log(client, entry.id, headers=web)
    db.add(ReadingSession(user_id=admin.id, book_id=entry.id, started_at=datetime(2026, 12, 1), device="manual")
           if what == "session" else KOSyncDocumentMap(tome_user_id=admin.id, document=DOC2, book_id=entry.id))
    db.commit()
    r = _move(client, entry.id, real.id, headers=web)
    assert r.status_code == 409 and "nothing was moved" in r.json()["detail"]
    db.expire_all()
    assert db.get(Book, entry.id) is not None
    assert {m.book_id for m in db.query(KOSyncDocumentMap)} == {entry.id}
    assert {s.book_id for s in db.query(ReadingSession)} == {entry.id}
    assert db.query(AuditLog).filter_by(action="books.reading_moved").count() == 0


def test_what_else_another_account_left_on_the_entry_goes_with_it(db, client, admin_user, make_book):
    """An administrator's rating on a member's entry does not block the move.
    It is deleted with the entry, as when its owner deletes the entry by
    hand, and never lands on the library book."""
    admin, _ = admin_user
    user, web = _member(db)
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    assert client.put(f"/api/books/{entry.id}/rating", json={"rating": 2}).status_code == 200
    old_id = entry.id
    assert _move(client, old_id, real.id, headers=web).status_code == 200
    db.expire_all()
    assert db.get(Book, old_id) is None
    assert db.query(UserBookStatus).filter_by(user_id=admin.id).count() == 0


# ── at the same moment ───────────────────────────────────────────────────────

@pytest.fixture()
def on_disk(tmp_path, monkeypatch):
    """The API on a database file, with a connection per request as on a
    server: ``(client, path, user id, entry id, library book id)``."""
    from backend.main import create_app

    path = tmp_path / "tome.db"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", _set_wal_mode)
    Base.metadata.create_all(engine)
    init_fts(engine)
    with Session(engine, autoflush=False) as s:
        user, web = _member(s)
        real = Book(title=IN_LIBRARY, author=AUTHOR, status="active", added_by=user.id)
        s.add(real)
        entry = _entry(s, user)
        s.add_all([KOSyncDocumentMap(tome_user_id=user.id, document=DOC, book_id=entry.id),
                   ReadingSession(user_id=user.id, book_id=entry.id, started_at=datetime(2026, 12, 1))])
        s.commit()
        ids = (user.id, entry.id, real.id)

    def sessions():
        with Session(engine, autoflush=False) as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_db] = sessions
    # Not entered: the app's startup belongs to the server's own database.
    yield TestClient(app, headers=web, raise_server_exceptions=False), path, *ids
    engine.dispose()


def _rows(path) -> tuple:
    """(book ids, the sessions' books, the documents' books) as saved."""
    with sqlite3.connect(path) as c:
        out = tuple([r[0] for r in c.execute(q)] for q in (
            "SELECT id FROM books ORDER BY id", "SELECT book_id FROM reading_sessions",
            "SELECT book_id FROM kosync_document_map"))
    c.close()
    return out


def _sync(path, wait: float = 0) -> None:
    """Another connection saves something, as a device's sync does."""
    c = sqlite3.connect(path, timeout=wait)
    try:
        c.execute("UPDATE users SET updated_at = updated_at")
        c.commit()
    finally:
        c.close()


def test_a_sync_saved_just_before_the_move_does_not_fail_it(on_disk, monkeypatch):
    """After the route has read both books, and again after the move began."""
    client, path, _user, entry, real = on_disk
    from backend.api import books
    from backend.services import kosync_books
    seen, move_document = [], kosync_books._move_document

    def visible(*args):
        _sync(path)
        seen.append("saved")
        return True

    def documents(*args):
        try:
            _sync(path)
            seen.append("saved")
        except sqlite3.OperationalError:
            seen.append("waits")     # the move has its turn
        return move_document(*args)

    monkeypatch.setattr(books, "user_can_see_book", visible)
    monkeypatch.setattr(kosync_books, "_move_document", documents)
    r = _move(client, entry, real)
    assert r.status_code == 200, r.text
    assert seen == ["saved", "waits"]
    assert _rows(path) == ([real], [real], [real])


def test_the_same_move_sent_four_times_at_once_happens_once(on_disk, monkeypatch):
    client, path, _user, entry, real = on_disk
    from backend.api import books
    together = threading.Barrier(4, timeout=20)
    # All four have found the entry before the first of them moves it.
    monkeypatch.setattr(books, "user_can_see_book", lambda *a: together.wait() >= 0)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _n: _move(client, entry, real), range(4)))
    assert sorted(r.status_code for r in answers) == [200, 404, 404, 404], [r.text for r in answers]
    assert {r.json()["detail"] for r in answers if r.status_code == 404} == {"Book not found"}
    assert _rows(path) == ([real], [real], [real])
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT count(*) FROM audit_logs WHERE action = 'books.reading_moved'").fetchone() == (1,)
    c.close()


def test_a_library_book_that_goes_at_that_moment_takes_nothing(on_disk, monkeypatch):
    client, path, _user, entry, real = on_disk
    from backend.api import books

    def visible(*args):
        c = sqlite3.connect(path)
        c.execute("DELETE FROM books WHERE id = ?", (real,))
        c.commit()
        c.close()
        return True

    monkeypatch.setattr(books, "user_can_see_book", visible)
    assert _move(client, entry, real).status_code == 404
    assert _rows(path) == ([entry], [entry], [entry])


def test_a_database_that_stays_busy_is_answered_so(on_disk, monkeypatch):
    client, path, _user, entry, real = on_disk
    from backend.api import books
    monkeypatch.setattr(books, "user_can_see_book", lambda db, *a: (
        db.connection().exec_driver_sql("PRAGMA busy_timeout=50"), True)[1])
    before = _rows(path)
    busy = sqlite3.connect(path, isolation_level=None)
    busy.execute("BEGIN IMMEDIATE")
    r = _move(client, entry, real)
    busy.execute("ROLLBACK")
    busy.close()
    assert (r.status_code, r.json()["detail"]) == (503, "Tome is busy. Try again in a moment.")
    assert _rows(path) == before
    assert _move(client, entry, real).status_code == 200


def test_only_a_busy_database_is_answered_as_busy(on_disk, monkeypatch):
    client, path, _user, entry, real = on_disk
    from backend.services import kosync_books

    def broken(*args):
        raise OperationalError("UPDATE", {}, sqlite3.OperationalError("disk I/O error"))

    before = _rows(path)
    monkeypatch.setattr(kosync_books, "move_reading", broken)
    assert _move(client, entry, real).status_code == 500
    assert _rows(path) == before


@pytest.fixture()
def cover(on_disk, tmp_path, monkeypatch):
    """The entry of ``on_disk`` with a cover file."""
    _client, path, _user, entry, _real = on_disk
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    settings.covers_dir.mkdir(parents=True, exist_ok=True)
    file = settings.covers_dir / "entry.jpg"
    file.write_bytes(b"x")
    with sqlite3.connect(path) as c:
        c.execute("UPDATE books SET cover_path = 'entry.jpg' WHERE id = ?", (entry,))
    c.close()
    return file


@pytest.mark.parametrize("where", ["settling the download", "the last audit entry"])
def test_a_failure_at_the_very_end_changes_nothing(on_disk, cover, monkeypatch, where):
    client, path, _user, entry, real = on_disk
    from backend.api import kosync
    from backend.services import audit as audits
    write = audits.audit

    def fail(*args, **kwargs):
        raise RuntimeError("no")

    def dump() -> list[str]:
        with sqlite3.connect(path) as c:
            rows = [line for line in c.iterdump()]
        c.close()
        return rows

    before = dump()
    with monkeypatch.context() as m:
        if where == "settling the download":
            m.setattr(kosync, "clear_pending_links", fail)
        else:
            m.setattr(audits, "audit", lambda db, action, **kw: (
                fail() if action == "books.reading_moved" else write(db, action, **kw)))
        assert _move(client, entry, real).status_code == 500
    assert dump() == before
    assert cover.exists()
    _sync(path)     # nothing holds the database
    assert _move(client, entry, real).status_code == 200
    assert _rows(path) == ([real], [real], [real])
    assert not cover.exists()


def test_a_refused_move_keeps_the_cover(on_disk, cover):
    client, path, _user, entry, real = on_disk
    engine = create_engine(f"sqlite:///{path}")
    with Session(engine) as s:
        other, _web = _member(s, "other")
        s.add(KOSyncDocumentMap(tome_user_id=other.id, document=DOC2, book_id=entry))
        s.commit()
    engine.dispose()
    assert _move(client, entry, real).status_code == 409
    assert cover.exists()
    with sqlite3.connect(path) as c:
        c.execute("DELETE FROM kosync_document_map WHERE document = ?", (DOC2,))
    c.close()
    assert _move(client, entry, real).status_code == 200
    assert not cover.exists()


def test_another_users_entry_is_not_found(db, client, admin_user, make_book):
    """Not even for an administrator: an entry is its owner's reading."""
    user, _web = _member(db)
    _other, other_web = _member(db, "other")
    real, entry = make_book(title=IN_LIBRARY, author=AUTHOR), _entry(db, user)
    for kw in ({}, {"headers": other_web}):
        assert client.get(f"/api/books/{entry.id}/library-match", **kw).status_code == 404
        assert _move(client, entry.id, real.id, **kw).status_code == 404
    assert db.get(Book, entry.id) is not None


def test_a_target_the_user_cannot_see_is_not_found(db, client, admin_user, make_book):
    admin, _ = admin_user
    user, web = _member(db)
    hidden, entry = make_book(title=TITLE, author=AUTHOR), _entry(db, user)
    private = Library(name="Private", is_public=False, owner_id=admin.id)
    private.books.append(hidden)
    db.add(private)
    db.flush()
    assert _match(client, entry.id, headers=web) == (None, [])      # and it is never suggested
    assert _move(client, entry.id, hidden.id, headers=web).status_code == 404
    assert db.get(Book, entry.id) is not None


def test_only_a_library_book_can_be_the_target(db, client, admin_user):
    user, _ = admin_user
    entry, other = _entry(db, user), _entry(db, user, title="Another entry")
    for target in (other.id, entry.id, 999_999):
        assert _move(client, entry.id, target).status_code == 404
    assert db.get(Book, entry.id) is not None


def test_a_library_book_is_not_an_entry(db, client, make_book):
    a, b = make_book(title="One"), make_book(title="Two")
    assert client.get(f"/api/books/{a.id}/library-match").status_code == 404
    assert _move(client, a.id, b.id).status_code == 404
    assert client.get("/api/books/999999/library-match").status_code == 404
    assert db.get(Book, a.id) is not None


# ── the suggestion ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("entry, book, likely", [
    # the same ISBN counts under the same title or the same authors only
    ({"isbn": "978-1-4028-9462-6"}, {"title": TITLE, "author": "M. Ellison", "isbn": "9781402894626"}, True),
    ({"isbn": "978-1-4028-9462-6", "author": None}, {"title": TITLE, "isbn": "9781402894626"}, True),
    ({"isbn": "978-1-4028-9462-6"}, {"title": TITLE, "author": "M. Ellison", "isbn": None}, False),
    ({"isbn": "978-1-4028-9462-6"}, {"title": "Hafenlichter 3", "author": "M. Ellison", "isbn": "9781402894626"}, False),
    ({"isbn": "978-1-4028-9462-6"}, {"title": "The Long Way Down", "isbn": "9781402894626"}, False),
    ({"title": "Harbour Lights, Volume 3", "isbn": "9781402894626"},
     {"title": "Harbour Lights, Volume 4", "isbn": "9781402894626"}, False),
    ({"isbn": "978-1-4028-9462-6"}, {"title": "Hafenlichter 3", "author": "M. Ellison", "isbn": None}, False),
    ({}, {"title": "Hafenlichter 3", "author": "M. Ellison", "isbn": None}, False),
    # bracketed parts and punctuation do not count
    ({}, {"title": "Harbour Lights [Digital] Volume 3 - Tidewater (Serial)"}, True),
    ({"title": "Harbour Lights: Tidewater"}, {"title": "Harbour Lights Tidewater \u3010Web\u3011"}, True),
    # a small difference in the title
    ({}, {"title": "Harbor Lights, Vol. 3: Tidewater"}, True),
    # a subtitle on one side, under the same volume
    ({"title": "Harbour Lights, Volume 3"}, {"title": TITLE}, True),
    ({}, {"title": "Harbour Lights", "series_index": 3}, True),
    ({"title": "Keeper, Part 2"}, {"title": "Keeper", "series_index": 2}, True),
    ({"title": "Tidewater"}, {"title": "The Long Way Down"}, False),
    # the authors in another order; another author; none
    ({"author": "Mara Ellison & Tobias Renn"}, {"author": "Tobias Renn and Mara Ellison"}, True),
    ({}, {"author": "Tobias Renn"}, False),
    ({"author": None}, {}, False),
    ({"author": None}, {"author": None}, False),
    # another volume, stated or in the title
    ({"title": "Harbour Lights", "series_index": 3}, {"title": "Harbour Lights", "series_index": 4}, False),
    ({"title": "Harbour Lights", "series_index": 3}, {"title": "Harbour Lights", "series_index": 3}, True),
    ({"title": "Harbour Lights", "series_index": 3}, {"title": "Harbour Lights"}, True),
    ({"isbn": "9781402894626", "series_index": 3}, {"isbn": "9781402894626", "series_index": 4}, False),
    ({"title": "Harbour Lights, Volume 3"}, {"title": "Harbour Lights, Volume 4"}, False),
    ({"title": "Harbour Lights 03"}, {"title": "Harbour Lights 3"}, True),
    ({"title": "Harbour Lights 2"}, {"title": "Harbour Lights"}, False),
    ({"title": "Harbour Lights"}, {"title": "Harbour Lights 2"}, False),
    # a volume in brackets, in words or in Roman numerals is a volume too
    ({"title": "Harbour Lights (Vol. 3)"}, {"title": "Harbour Lights (Vol. 4)"}, False),
    ({"title": "Harbour Lights (Vol. 4)"}, {"title": "Harbour Lights (Vol. 3)"}, False),
    ({"title": "Harbour Lights (Vol. 3)"}, {"title": "Harbour Lights", "series_index": 3}, True),
    ({"title": "Harbour Lights, Volume Three"}, {"title": "Harbour Lights, Volume Four"}, False),
    ({"title": "Harbour Lights, Volume Four"}, {"title": "Harbour Lights, Volume Three"}, False),
    ({"title": "Harbour Lights, Volume Three"}, {"title": "Harbour Lights, Volume 3"}, True),
    ({"title": "Harbour Lights, Volume 3"}, {"title": "Harbour Lights, Volume Three"}, True),
    ({"title": "Harbour Lights Part II"}, {"title": "Harbour Lights Part III"}, False),
    ({"title": "Harbour Lights Part III"}, {"title": "Harbour Lights Part II"}, False),
    # two editions that each name themselves are two books; one that does not may be either
    ({"title": "Harbour Lights (Light Novel)"}, {"title": "Harbour Lights (Manga)"}, False),
    ({"title": "Harbour Lights (Manga)"}, {"title": "Harbour Lights (Light Novel)"}, False),
    ({"title": "Harbour Lights (Digital)"}, {"title": "Harbour Lights (Print)"}, False),
    ({"title": "Harbour Lights (Webnovel)"}, {"title": "Harbour Lights"}, True),
    ({"title": "Harbour Lights"}, {"title": "Harbour Lights (Webnovel)"}, True),
    # a title that is nothing but a bracket is still a title
    ({"title": "(Untitled)"}, {"title": "(Something Else)"}, False),
    ({"title": "(Untitled)"}, {"title": "[Untitled]"}, True),
])
def test_what_counts_as_the_likely_book(db, client, admin_user, make_book, entry, book, likely):
    user, _ = admin_user
    old = _entry(db, user, **entry)
    real = make_book(**{"title": IN_LIBRARY, "author": AUTHOR, **book})
    assert _match(client, old.id) == ((real.id, [real.id]) if likely else (None, []))


def test_the_volume_in_the_file_name_rules_out_another_volume(db, client, acc, make_book):
    make_book(title="Harbour Lights (Serial)", author=AUTHOR, series_index=4)
    third = make_book(title="Harbour Lights (Digital)", author=AUTHOR, series_index=3)
    _push(client, acc, metadata={"filename": "Harbour Lights v03.epub", "title": "Harbour Lights", "authors": AUTHOR})
    entry = db.query(Book).filter(Book.status == BOOK_NO_FILE).one()
    assert _match(client, entry.id) == (third.id, [third.id])


@pytest.fixture()
def one_title_series(make_book):
    """A series stored the way many are: every volume under the same title,
    told apart by ``series_index`` alone. Added out of order."""
    books = {n: make_book(title="Lantern Row", author=AUTHOR, series="Lantern Row", series_index=n)
             for n in (10, 3, 16, 1, 2, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15)}
    make_book(title="The Long Way Down", author=AUTHOR)
    return books


@pytest.mark.parametrize("entry", [
    {"title": "Lantern Row (Light Novel)", "series_index": 10},
    {"title": "Lantern Row, Vol. 10"},
    {"title": "Lantern Row, Vol. 10", "series": "Lantern Row", "series_index": 10},
    {"title": "Lantern Row Volume 10 (North Press)"},
    {"title": "Lantern Row Volume Ten"},
])
def test_the_volume_is_found_among_volumes_of_one_title(db, client, admin_user, one_title_series, entry):
    old = _entry(db, admin_user[0], **entry)
    assert _match(client, old.id) == (one_title_series[10].id, [one_title_series[10].id])


def test_without_a_volume_the_volumes_are_listed_in_order(db, client, admin_user, one_title_series):
    old = _entry(db, admin_user[0], title="Lantern Row (Web)")
    assert _match(client, old.id) == (None, [one_title_series[n].id for n in range(1, 11)])
    assert client.get(f"/api/books/{old.id}/library-match").json()["more"] is True


def test_a_word_more_is_another_title(db, client, admin_user, one_title_series):
    old = _entry(db, admin_user[0], title="Lantern Row X")
    assert _match(client, old.id) == (None, [])


@pytest.mark.parametrize("title", ["Unit No. 8", "Squad Seven"])
def test_a_series_whose_title_ends_in_a_number(db, client, admin_user, make_book, title):
    """The number is part of the title, not the volume of the entry."""
    books = {n: make_book(title=title, author=AUTHOR, series=title, series_index=n).id
             for n in (10, 3, 7, 1, 2, 4, 5, 6, 8, 9)}
    user = admin_user[0]
    assert _match(client, _entry(db, user, title=f"{title} (Digital)").id) == (None, [books[n] for n in range(1, 11)])
    for n in (3, 7, 8):
        for fields in ({"title": f"{title} (Digital)", "series_index": n}, {"title": f"{title}, Vol. {n}"}):
            assert _match(client, _entry(db, user, **fields).id) == (books[n], [books[n]]), fields


def test_a_series_in_parts_that_count_their_volumes_anew(db, client, admin_user, make_book):
    name = "The Keeper of the Harbour Light"
    books = {(part, n): make_book(title=f"{name} Part {part} Volume {n}", author=AUTHOR, series_index=n).id
             for part in (2, 3) for n in (1, 2, 3)}
    for (part, n), book_id in books.items():
        entry = _entry(db, admin_user[0], title=f"{name} (Web) Part {part} Volume {n}")
        assert _match(client, entry.id) == (book_id, [book_id])


def test_volumes_that_all_carry_the_name_of_their_part(db, client, admin_user, make_book):
    """"Part 2" names all three books, so it is not the volume of the entry."""
    books = {n: make_book(title="Keeper Part 2", author=AUTHOR, series_index=n).id for n in (3, 1, 2)}
    user = admin_user[0]
    assert _match(client, _entry(db, user, title="Keeper Part 2 (Digital)").id) == (None, [books[1], books[2], books[3]])
    assert _match(client, _entry(db, user, title="Keeper Part 2 (Digital)", series_index=3).id) == (books[3], [books[3]])


@pytest.mark.parametrize("book, says", [
    ({"title": "Lantern Row, Volume Ten", "series_index": 10}, True),
    ({"title": "Lantern Row", "series_index": 10}, False),
    ({"title": "Lantern Row, Volume Ten", "series_index": None}, False),
])
def test_the_answer_says_whether_the_title_names_the_volume(db, client, admin_user, make_book, book, says):
    make_book(author=AUTHOR, **book)
    entry = _entry(db, admin_user[0], title="Lantern Row, Vol. 10")
    body = client.get(f"/api/books/{entry.id}/library-match").json()
    assert body["suggestion"]["volume_in_title"] is says
    assert body["candidates"] == [body["suggestion"]]


KEEPER = "The Keeper of the Harbour Light"


@pytest.mark.parametrize("entry, book", [
    ({"title": f"{KEEPER} Omnibus 2"}, {"title": KEEPER, "series_index": 2}),
    ({"title": f"{KEEPER} Box Set 2"}, {"title": KEEPER, "series_index": 2}),
    ({"title": f"{KEEPER} EX 2"}, {"title": KEEPER, "series_index": 2}),
    ({"title": f"{KEEPER} Chronicles 2"}, {"title": KEEPER, "series_index": 2}),
    ({"title": f"{KEEPER} Progressive, Vol. 3"}, {"title": KEEPER, "series_index": 3}),
    ({"title": f"{KEEPER}, Vol. 2"}, {"title": f"{KEEPER} Chronicles", "series_index": 2}),
    ({"title": "The Chosen One"}, {"title": "The Chosen", "series_index": 1}),
    ({"title": "The Light Keeper"}, {"title": "The Night Keeper"}),
    ({"title": f"{KEEPER}, Vol. 3"}, {"title": f"{KEEPER} Manga, Vol. 3"}),
    ({"title": f"{KEEPER} Manga, Vol. 3"}, {"title": f"{KEEPER}, Vol. 3"}),
    ({"title": f"{KEEPER} Second Season"}, {"title": f"{KEEPER} Third Season"}),
    ({"title": f"{KEEPER}, First Year Vol. 3"}, {"title": f"{KEEPER}, Third Year Vol. 3"}),
    ({"title": f"{KEEPER}, Volume XXI"}, {"title": f"{KEEPER}, Volume XXII"}),
    ({"title": f"{KEEPER} Volume Thirty"}, {"title": f"{KEEPER} Volume Forty"}),
    ({"title": "\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u7b2c\u4e09\u5dfb"}, {"title": "\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u7b2c\u56db\u5dfb"}),
    ({"title": "\u6e2f\u306e\u706f\u308a\u7269\u8a9e\u7b2c\u4e09\u5dfb"}, {"title": "\u6e2f\u306e\u706f\u308a\u7269\u8a9e\u7b2c\u56db\u5dfb"}),
    ({"title": "\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u4e0a"}, {"title": "\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u4e0b"}),
    ({"title": "Harbour Lights Vol. 3a"}, {"title": "Harbour Lights Vol. 3b"}),
    ({"title": "Harbour Lights Vol. 3, Part A"}, {"title": "Harbour Lights Vol. 3, Part B"}),
    ({"title": "Harbour Lights Act I"}, {"title": "Harbour Lights Act V"}),
    ({"title": "The Harbour Light Letters: Dawn"}, {"title": "The Harbour Light Letters: Dusk"}),
    ({"title": "The Lantern Row"}, {"title": "The Lantern Road"}),
])
def test_a_library_that_only_holds_the_wrong_book_suggests_nothing(db, client, admin_user, make_book, entry, book):
    make_book(author=AUTHOR, **book)
    assert _match(client, _entry(db, admin_user[0], **entry).id) == (None, [])


def test_candidates_are_ordered_by_how_the_titles_match(db, client, admin_user, make_book):
    entry = _entry(db, admin_user[0], title="Harbour Lights, Vol. 3")
    longer = make_book(title="Harbour Lights, Vol. 3: Tidewater", author=AUTHOR)
    respelled = make_book(title="Harbor Lights, Vol. 3", author=AUTHOR)
    unnumbered = make_book(title="Harbour Lights (Serial) Vol. 3", author=AUTHOR)
    numbered = make_book(title="Harbour Lights", author=AUTHOR, series_index=3)
    assert _match(client, entry.id) == (None, [numbered.id, unnumbered.id, respelled.id, longer.id])


def test_two_file_names_that_disagree_give_no_volume(db, client, admin_user, make_book):
    """An entry two files stand for, "v03" and "v04": neither number is its volume."""
    user, _ = admin_user
    books = {n: make_book(title="Harbour Lights", author=AUTHOR, series_index=n).id for n in (3, 4, 5)}
    entry = _entry(db, user, title="Harbour Lights (Web)")

    def file(document, name):
        db.add_all([KOSyncDocumentMap(tome_user_id=user.id, document=document, book_id=entry.id),
                    KOSyncDocumentMeta(user_id=user.id, document=document, filename=name, ignored=False)])
        db.flush()

    file(DOC, "Harbour Lights v03.epub")
    assert _match(client, entry.id) == (books[3], [books[3]])
    file(DOC2, "Harbour Lights v04.epub")
    assert _match(client, entry.id) == (None, [books[3], books[4], books[5]])


def test_two_likely_books_are_listed_and_none_is_suggested(db, client, admin_user, make_book):
    user, _ = admin_user
    entry = _entry(db, user, isbn="9781402894626")
    near = make_book(title="Harbor Lights, Vol. 3: Tidewater", author=AUTHOR)
    exact = make_book(title=IN_LIBRARY, author=AUTHOR)
    isbn = make_book(title=TITLE, author="M. Ellison", isbn="978-1-4028-9462-6")
    make_book(title="The Long Way Down", author=AUTHOR)
    assert _match(client, entry.id) == (None, [isbn.id, exact.id, near.id])      # best first


@pytest.mark.parametrize("copies, more", [(10, False), (11, True)])
def test_no_more_than_ten_candidates(db, client, admin_user, make_book, copies, more):
    """And the answer says when there are more."""
    entry = _entry(db, admin_user[0])
    for letter in "zyxwvutsrqp"[:copies]:
        make_book(title=f"{TITLE} (Copy {letter})", author=AUTHOR)
    body = client.get(f"/api/books/{entry.id}/library-match").json()
    assert body["suggestion"] is None and body["more"] is more
    titles = [c["title"] for c in body["candidates"]]
    assert len(titles) == 10 and titles == sorted(titles)      # equally alike, no volume: by title


def test_another_entry_is_never_suggested(db, client, admin_user):
    user, _ = admin_user
    entry = _entry(db, user)
    _entry(db, user, title=IN_LIBRARY)
    assert _match(client, entry.id) == (None, [])


def test_the_duplicates_tool_still_leaves_entries_alone(db, client, admin_user, make_book):
    user, _ = admin_user
    real, entry = make_book(title=TITLE, author=AUTHOR), _entry(db, user)
    groups = client.get("/api/admin/duplicates").json()["groups"]
    assert all(entry.id not in {b["id"] for b in g["books"]} for g in groups)
    for keep, remove in ((real.id, entry.id), (entry.id, real.id)):
        r = client.post("/api/admin/duplicates/merge", json={"keep_id": keep, "remove_ids": [remove]})
        assert r.status_code >= 400
    assert db.get(Book, entry.id) is not None and db.get(Book, real.id) is not None
