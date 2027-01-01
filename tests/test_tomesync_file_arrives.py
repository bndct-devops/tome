"""The file of a book the plugin added reaches the library afterwards.

A plugin device that synced a file Tome did not have got a book record
without a file (``tests/test_tomesync_add_unknown_books.py``). Once the real
book is in the library, the reading must not stay behind on that record:

- the very same file (same content id) uploaded by the same user: the library
  book takes the record over when the file is recorded;
- the same file added by someone else: on the device's next sync, where what
  the user may see is settled;
- another edition of the file: by hand, with the link on the book page, which
  has to offer records the plugin made (no KOSync account involved);
- either way the device, which keeps the old book id, is answered on the
  library book and told its id.
"""
import time

import pytest

from backend.api.tome_sync import _main_impl_lua
from backend.core.security import create_access_token, hash_password
from backend.models.audit_log import AuditLog
from backend.models.book import BOOK_NO_FILE, Book, BookFile
from backend.models.kosync import BookMove, KOSyncDocumentMap
from backend.models.library import Library
from backend.models.tome_sync import Annotation, ApiKey, PositionHistory, ReadingSession, TomeSyncPosition
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.services.ko_hash import ko_partial_md5, record_ko_hash

MD5 = "cd" * 16
OTHER_MD5 = "ef" * 16
FILE = "Marrow Tide - Ines Calder.epub"
META = {"title": "Marrow Tide", "authors": "Ines Calder"}
XP = "/body/DocFragment[3]/body/p[4]/text().0"


def _key(db, user) -> dict:
    plaintext = ApiKey.generate()
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key(plaintext),
                  key_prefix=plaintext[:11], label="kindle"))
    db.flush()
    return {"Authorization": f"Bearer {plaintext}"}


def _member(db, name="reader") -> User:
    user = User(username=name, email=f"{name}@example.com", hashed_password=hash_password("pw"),
                is_active=True, is_admin=False, role="member", must_change_password=False)
    db.add(user)
    db.flush()
    return user


def _web(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(subject=user.id)}"}


@pytest.fixture()
def kindle(db, client):
    """A member with a plugin key: ``(user, plugin headers)``."""
    user = _member(db)
    return user, _key(db, user)


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _read(client, headers, ko_md5=MD5, filename=FILE, pct=0.31) -> int:
    """The device adds the unknown file and reads in it: a position, a
    session and a highlight land on the record. Returns the record's id."""
    r = client.post("/api/tome-sync/resolve", headers=headers,
                    json={"filename": filename, "ko_md5": ko_md5, "metadata": META})
    assert r.status_code == 200, r.text
    book_id = r.json()["book_id"]
    r = client.put(f"/api/tome-sync/position/{book_id}", headers=headers,
                   json={"progress": XP, "percentage": pct, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == book_id, r.text
    now = int(time.time())
    r = client.post("/api/tome-sync/session", headers=headers, json={
        "book_id": book_id, "started_at": _stamp(now - 1200), "ended_at": _stamp(now - 300),
        "duration_seconds": 900, "progress_start": 0.2, "progress_end": pct, "pages_turned": 30,
        "device": "Kindle", "session_uuid": f"{book_id}-{now - 1200}-{ko_md5[:4]}"})
    assert r.status_code in (200, 201), r.text
    r = client.post(f"/api/tome-sync/annotations/{book_id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "the tide keeps its own ledger",
                     "datetime": "2026-12-01 10:00:00"}], "deletes": []})
    assert r.status_code == 200, r.text
    return book_id


def _library_book(db, owner, title="Marrow Tide", author="Ines Calder", ko_md5=MD5) -> Book:
    """A book as an upload leaves it: the row, a file, and the file's content
    id recorded (which is where a waiting record is handed over)."""
    book = Book(title=title, author=author, status="active", added_by=owner.id if owner else None)
    db.add(book)
    db.flush()
    db.add(BookFile(book_id=book.id, file_path=f"/library/{title}-{book.id}.epub", format="epub",
                    file_size=1024))
    db.flush()
    if ko_md5:
        record_ko_hash(db, book.id, ko_md5, "raw")
    db.commit()
    return book


def _everything_is_on(db, user, book_id: int) -> None:
    db.expire_all()
    assert [s.book_id for s in db.query(ReadingSession).filter_by(user_id=user.id)] == [book_id]
    pos = db.query(TomeSyncPosition).filter_by(user_id=user.id).one()
    assert (pos.book_id, pos.percentage, pos.progress) == (book_id, 0.31, XP)
    assert {h.book_id for h in db.query(PositionHistory).filter_by(user_id=user.id)} == {book_id}
    assert [a.book_id for a in db.query(Annotation).filter_by(user_id=user.id)] == [book_id]
    status = db.query(UserBookStatus).filter_by(user_id=user.id).one()
    assert (status.book_id, status.status) == (book_id, "reading")
    assert db.query(KOSyncDocumentMap).filter_by(tome_user_id=user.id, document=MD5).one().book_id == book_id


# ── the same file, uploaded by the reader ────────────────────────────────────

def test_the_readers_own_upload_takes_the_record_over_at_once(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)

    real = _library_book(db, user)

    db.expire_all()
    assert db.get(Book, old_id) is None
    assert db.query(Book).filter(Book.status == BOOK_NO_FILE).count() == 0
    _everything_is_on(db, user, real.id)
    move = db.query(BookMove).one()
    assert (move.user_id, move.old_book_id, move.new_book_id) == (user.id, old_id, real.id)
    entry = db.query(AuditLog).filter(AuditLog.action == "books.deleted").one()
    assert entry.resource_id == old_id and "merged_into" in (entry.details or "")


def test_a_real_upload_through_the_api_takes_the_record_over(client, db, admin_user, tmp_path, monkeypatch):
    """End to end through ``POST /books/upload``: the content id is the one
    KOReader computes for the very bytes that were uploaded."""
    user, _token = admin_user
    headers = _key(db, user)
    db.commit()
    payload = b"PK\x03\x04" + b"marrow tide, the whole of it. " * 400
    probe = tmp_path / "probe.epub"
    probe.write_bytes(payload)
    md5 = ko_partial_md5(probe)
    monkeypatch.setattr("backend.api.books.extract_metadata",
                        lambda *a, **kw: {"title": "Marrow Tide", "author": "Ines Calder"})

    r = client.post("/api/tome-sync/resolve", headers=headers,
                    json={"filename": FILE, "ko_md5": md5, "metadata": META})
    old_id = r.json()["book_id"]
    assert r.json()["method"] == "device_book"
    assert client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                      json={"progress": XP, "percentage": 0.4, "device": "Kindle"}).status_code == 200

    r = client.post("/api/books/upload", files={"file": ("marrow.epub", payload, "application/epub+zip")})
    assert r.status_code == 201, r.text
    new_id = r.json()["id"]

    db.expire_all()
    assert new_id != old_id and db.get(Book, old_id) is None
    assert db.query(TomeSyncPosition).filter_by(user_id=user.id).one().book_id == new_id
    # The device still names the old id and is answered on the uploaded book.
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.45, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == new_id
    assert client.get("/api/tome-sync/resolve", headers=headers,
                      params={"filename": FILE, "ko_md5": md5}).json()["book_id"] == new_id


def test_a_status_the_reader_set_on_the_record_survives(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    assert client.put(f"/api/tome-sync/status/{old_id}", headers=headers,
                      json={"status": "read"}).status_code == 200
    real = _library_book(db, user)
    db.expire_all()
    status = db.query(UserBookStatus).filter_by(user_id=user.id).one()
    assert (status.book_id, status.status) == (real.id, "read")


# ── the device keeps the old id ──────────────────────────────────────────────

def test_the_device_is_answered_on_the_library_book_under_the_old_id(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    real = _library_book(db, user)

    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.5, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == real.id
    assert client.get(f"/api/tome-sync/position/{old_id}", headers=headers).json()["percentage"] == 0.5
    now = int(time.time())
    r = client.post("/api/tome-sync/session", headers=headers, json={
        "book_id": old_id, "started_at": _stamp(now - 200), "ended_at": _stamp(now - 20),
        "duration_seconds": 180, "progress_start": 0.31, "progress_end": 0.5, "pages_turned": 9,
        "device": "Kindle", "session_uuid": f"{old_id}-{now - 200}-queued"})
    assert r.status_code in (200, 201), r.text
    assert client.put(f"/api/tome-sync/status/{old_id}", headers=headers,
                      json={"status": "read"}).status_code == 200
    r = client.get(f"/api/tome-sync/annotations/{old_id}", headers=headers)
    assert r.status_code == 200 and len(r.json()["annotations"]) == 1

    db.expire_all()
    assert {s.book_id for s in db.query(ReadingSession).filter_by(user_id=user.id)} == {real.id}
    assert db.query(ReadingSession).filter_by(user_id=user.id).count() == 2
    assert db.query(TomeSyncPosition).filter_by(user_id=user.id).one().book_id == real.id
    assert db.query(UserBookStatus).filter_by(user_id=user.id).one().status == "read"
    # A fresh lookup of the file gives the library book.
    assert client.get("/api/tome-sync/resolve", headers=headers,
                      params={"filename": FILE, "ko_md5": MD5}).json()["book_id"] == real.id


def test_a_replaced_id_only_answers_its_own_user(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    _library_book(db, user)
    other = _key(db, _member(db, "other"))
    db.commit()
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=other,
                   json={"progress": XP, "percentage": 0.5, "device": "Kobo"})
    assert r.status_code == 404


def test_a_replaced_id_answers_nobody_else_even_on_a_book_all_can_see(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    old_id = _read(client, headers)
    real = _library_book(db, admin)                  # unfiled admin upload: visible to all
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,   # the reader: taken over
                   json={"progress": XP, "percentage": 0.4, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == real.id
    other = _key(db, _member(db, "other"))
    db.commit()
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=other,
                   json={"progress": XP, "percentage": 0.5, "device": "Kobo"})
    assert r.status_code == 404
    assert client.get(f"/api/tome-sync/rating/{old_id}", headers=other).status_code == 404


def test_every_sync_route_follows_a_replaced_id(client, db, kindle):
    from backend.models.tome_sync import Annotation as A
    user, headers = kindle
    old_id = _read(client, headers)
    real = _library_book(db, user)
    assert client.put(f"/api/tome-sync/rating/{old_id}", headers=headers,
                      json={"rating": 4}).status_code == 200
    assert client.get(f"/api/tome-sync/rating/{old_id}", headers=headers).json()["rating"] == 4
    r = client.post(f"/api/tome-sync/annotations/{old_id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP + "9", "highlighted_text": "under the old id",
                     "datetime": "2026-12-08 10:00:00"}], "deletes": []})
    assert r.status_code == 200, r.text
    state = client.get(f"/api/tome-sync/annotations/{old_id}", headers=headers).json()
    assert len(state["annotations"]) == 2
    db.expire_all()
    assert {a.book_id for a in db.query(A).filter_by(user_id=user.id)} == {real.id}
    from backend.models.user_book_status import UserBookStatus as S
    assert db.query(S).filter_by(user_id=user.id).one().book_id == real.id


def test_an_id_that_was_never_replaced_stays_unknown(client, db, kindle):
    _user, headers = kindle
    r = client.put("/api/tome-sync/position/987654", headers=headers,
                   json={"progress": XP, "percentage": 0.5, "device": "Kindle"})
    assert r.status_code == 404


def test_the_library_book_deleted_later_ends_the_answering(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    real = _library_book(db, user)
    db.delete(db.get(Book, real.id))
    db.commit()
    db.expire_all()
    assert db.query(BookMove).one().new_book_id is None
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.5, "device": "Kindle"})
    assert r.status_code == 404


# ── the same file, added by someone else ─────────────────────────────────────

def test_a_file_someone_else_added_waits_for_the_readers_next_sync(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    old_id = _read(client, headers)
    real = _library_book(db, admin)          # unfiled admin upload: every member sees it

    db.expire_all()
    assert db.get(Book, old_id) is not None  # nothing moved behind the reader's back

    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.31, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == real.id
    db.expire_all()
    assert db.get(Book, old_id) is None
    _everything_is_on(db, user, real.id)


def test_a_file_in_a_library_the_reader_cannot_see_takes_nothing(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    old_id = _read(client, headers)
    real = _library_book(db, admin)
    private = Library(name="Private", is_public=False, owner_id=admin.id)
    private.books.append(real)
    db.add(private)
    db.commit()

    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.6, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == old_id
    db.expire_all()
    assert db.get(Book, old_id).status == BOOK_NO_FILE
    assert db.query(TomeSyncPosition).filter_by(user_id=user.id).one().book_id == old_id
    assert db.query(BookMove).count() == 0


def test_another_users_record_for_the_same_file_is_left_alone(client, db, kindle):
    user, headers = kindle
    mine = _read(client, headers)
    second = _member(db, "second")
    theirs = _read(client, _key(db, second))
    assert theirs != mine

    real = _library_book(db, user)           # the first reader uploads it

    db.expire_all()
    assert db.get(Book, mine) is None
    assert db.get(Book, theirs).status == BOOK_NO_FILE
    assert db.query(ReadingSession).filter_by(user_id=second.id).one().book_id == theirs
    assert db.query(ReadingSession).filter_by(user_id=user.id).one().book_id == real.id


def test_a_record_two_files_stand_for_stays_until_the_second_is_settled(client, db, kindle):
    """Same rule as a KOSync reader's record: a record another document still
    uses is kept, with the reading on it."""
    user, headers = kindle
    old_id = _read(client, headers)
    r = client.post("/api/tome-sync/resolve", headers=headers,
                    json={"filename": "marrow (1).epub", "ko_md5": OTHER_MD5, "metadata": META})
    assert r.json()["book_id"] == old_id     # the same title and author: the same record

    real = _library_book(db, user)

    db.expire_all()
    assert db.get(Book, old_id) is not None
    maps = {m.document: m.book_id for m in db.query(KOSyncDocumentMap).filter_by(tome_user_id=user.id)}
    assert maps == {MD5: real.id, OTHER_MD5: old_id}
    assert db.query(ReadingSession).filter_by(user_id=user.id).one().book_id == old_id


# ── what both books already hold ─────────────────────────────────────────────

def test_the_newer_position_and_the_library_books_own_highlight_stay(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    real = _library_book(db, user, ko_md5=None)      # another edition: nothing moves by itself
    # The reader also read the library book in the web reader, further on.
    r = client.put(f"/api/tome-sync/position/{real.id}", headers=headers,
                   json={"progress": "/body/DocFragment[9]/body/p[1]/text().0", "percentage": 0.8,
                         "device": "Web"})
    assert r.status_code == 200
    r = client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "kept from the library book",
                     "datetime": "2026-12-05 10:00:00"}], "deletes": []})
    assert r.status_code == 200

    r = client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user), json={"document": MD5})
    assert r.status_code == 200, r.text

    db.expire_all()
    pos = db.query(TomeSyncPosition).filter_by(user_id=user.id).one()
    assert (pos.book_id, pos.percentage, pos.device) == (real.id, 0.8, "Web")
    [note] = db.query(Annotation).filter_by(user_id=user.id).all()
    assert (note.book_id, note.highlighted_text) == (real.id, "kept from the library book")
    assert db.query(ReadingSession).filter_by(user_id=user.id).one().book_id == real.id


# ── another edition: the link on the book page ───────────────────────────────

def test_the_book_page_offers_a_record_the_plugin_made(client, db, kindle):
    """No KOSync account anywhere: before, the page offered nothing and the
    link answered 400."""
    user, headers = kindle
    _read(client, headers)
    real = _library_book(db, user, ko_md5=None)

    r = client.get(f"/api/books/{real.id}/kosync-progress", headers=_web(user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["linked"] is False
    [doc] = body["unlinked_documents"]
    assert (doc["document"], doc["title"], doc["percentage"], doc["device"]) == (
        MD5, "Marrow Tide", 0.31, "Kindle")
    assert doc["timestamp"] > 0


def test_linking_moves_what_the_plugin_recorded(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    real = _library_book(db, user, ko_md5=None)

    r = client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user), json={"document": MD5})
    assert r.status_code == 200, r.text

    db.expire_all()
    assert db.get(Book, old_id) is None
    _everything_is_on(db, user, real.id)
    # The device, still on the old id, follows.
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.31, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == real.id
    # And the page has nothing left to offer.
    r = client.get(f"/api/books/{real.id}/kosync-progress", headers=_web(user))
    assert r.json()["unlinked_documents"] == []


def test_the_record_itself_and_other_users_are_offered_nothing(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)
    real = _library_book(db, None, ko_md5=None)      # a legacy book every member sees
    other = _member(db, "other")
    db.commit()
    assert client.get(f"/api/books/{old_id}/kosync-progress",
                      headers=_web(user)).json()["unlinked_documents"] == []
    assert client.get(f"/api/books/{real.id}/kosync-progress",
                      headers=_web(other)).json()["unlinked_documents"] == []
    r = client.post(f"/api/books/{real.id}/link-kosync", headers=_web(other), json={"document": MD5})
    assert r.status_code == 400
    db.expire_all()
    assert db.get(Book, old_id) is not None


def test_a_document_nobody_synced_is_still_refused(client, db, kindle):
    user, headers = kindle
    _read(client, headers)
    real = _library_book(db, user, ko_md5=None)
    r = client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user), json={"document": "00" * 16})
    assert r.status_code == 400


# ── plugin: it keeps the id Tome answers with ────────────────────────────────

def test_the_plugin_takes_the_new_id_from_a_position_answer():
    lua = _main_impl_lua("http://localhost:8080", "tk_test", "tester")
    start = lua.index("function TomeSync:_followMovedBook(")
    follow = lua[start:lua.index("function TomeSync:_putPosition(", start)]
    assert "self.book_map[path] = now" in follow
    assert 'self:_saveState("tomesync_book_map", self.book_map)' in follow
    assert "self.book_id = now" in follow
    put = lua[lua.index("function TomeSync:_putPosition("):]
    put = put[:put.index("\nend\n")]
    assert "self:_followMovedBook(book_id," in put and "resp.book_id" in put


# ── a replaced id is never given to another book ─────────────────────────────

def test_the_next_book_does_not_get_a_replaced_records_id(client, db, kindle):
    """SQLite hands the id of the newest deleted row to the next row. The
    device may still sync under the record's id, so a new book with that id
    would receive its reading."""
    user, headers = kindle
    # In the library before the record, under another title (the same title
    # would have been linked straight away).
    older = _library_book(db, user, title="Marrow Tide, illustrated", ko_md5=None)
    old_id = _read(client, headers)                  # the newest book row
    assert old_id > older.id
    r = client.post(f"/api/books/{older.id}/link-kosync", headers=_web(user), json={"document": MD5})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Book, old_id) is None

    first = _library_book(db, user, title="Another", author="Someone", ko_md5=None)
    a, b = Book(title="Batch one", status="active"), Book(title="Batch two", status="active")
    db.add_all([a, b])                               # several in one flush
    db.commit()
    assert len({first.id, a.id, b.id}) == 3 and min(first.id, a.id, b.id) > old_id

    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.9, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == older.id
    db.expire_all()
    assert db.query(TomeSyncPosition).filter_by(user_id=user.id).one().book_id == older.id


def _replaced_newest_record(client, db, user, headers) -> tuple[Book, int]:
    """A record that was the newest book row, replaced by an older library
    book: the state in which SQLite would hand the record's id out again."""
    older = _library_book(db, user, title="Marrow Tide, illustrated", ko_md5=None)
    old_id = _read(client, headers)
    r = client.post(f"/api/books/{older.id}/link-kosync", headers=_web(user), json={"document": MD5})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Book, old_id) is None
    return older, old_id


def test_several_books_added_at_once_get_ids_of_their_own(client, db, kindle):
    user, headers = kindle
    _older, old_id = _replaced_newest_record(client, db, user, headers)
    batch = [Book(title=f"Batch {n}", status="active") for n in range(4)]
    db.add_all(batch)                                # the first books after the replacement, one flush
    db.commit()
    ids = [b.id for b in batch]
    assert len(set(ids)) == 4 and min(ids) > old_id


def test_a_replaced_id_stays_free_after_the_library_book_is_deleted(client, db, kindle):
    user, headers = kindle
    older, old_id = _replaced_newest_record(client, db, user, headers)
    db.delete(db.get(Book, older.id))
    db.commit()
    one = _library_book(db, user, title="One", author="A", ko_md5=None)
    two = _library_book(db, user, title="Two", author="B", ko_md5=None)
    assert old_id not in (one.id, two.id)
    r = client.put(f"/api/tome-sync/position/{old_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.9, "device": "Kindle"})
    assert r.status_code == 404
    assert db.query(TomeSyncPosition).filter_by(user_id=user.id).count() == 0


def test_a_record_replaced_twice_under_one_id_answers_on_the_newer_book(client, db, kindle):
    """An id from before the guard, replaced once already: the second
    replacement updates the stored answer instead of failing on it."""
    from backend.services.kosync_books import take_over
    user, headers = kindle
    first = _library_book(db, user, title="One", author="A", ko_md5=None)
    old_id = _read(client, headers)
    db.add(BookMove(user_id=user.id, old_book_id=old_id, new_book_id=first.id))
    real = _library_book(db, user, title="Two", author="B", ko_md5=None)
    assert take_over(db, user, db.get(Book, old_id), real, MD5)
    db.commit()
    db.expire_all()
    assert db.query(BookMove).one().new_book_id == real.id


def test_the_id_guard_comes_with_the_book_model():
    """A script that imports only the book model must have it too."""
    from sqlalchemy import event
    from backend.models import book as book_module
    assert event.contains(Book, "before_insert", book_module._keep_replaced_ids_free)


def test_the_id_guard_waits_for_its_turn_instead_of_failing_the_insert(tmp_path):
    """A book is added in a savepoint (the Calibre import) while something
    else saves. The guard must not fix the view of the data before the INSERT,
    or that save makes the INSERT fail at once with "database is locked"."""
    import sqlite3

    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import Session

    from backend.core.database import Base, _set_wal_mode

    path = tmp_path / "tome.db"
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", _set_wal_mode)
    Base.metadata.create_all(engine)
    tried = []

    def someone_else_saves(conn, cursor, statement, *_):
        if not statement.startswith("INSERT INTO books "):
            return
        other = sqlite3.connect(path, timeout=0)
        try:
            other.execute("INSERT INTO someone_elses VALUES (1)")
            other.commit()
            tried.append("saved")
        except sqlite3.OperationalError as exc:
            tried.append(str(exc))
        finally:
            other.close()

    with sqlite3.connect(path) as setup:
        setup.execute("CREATE TABLE someone_elses (n INTEGER)")
    event.listen(engine, "before_cursor_execute", someone_else_saves)
    with Session(engine, autoflush=False) as s:
        with s.begin_nested():
            s.add(Book(title="Copper Weather", status="active"))
            s.flush()
        s.commit()
        assert s.query(Book).count() == 1
    assert tried == ["database is locked"]  # it waits, not the book
    engine.dispose()


def test_books_are_numbered_as_before_when_nothing_was_replaced(client, db, kindle):
    user, _headers = kindle
    one = _library_book(db, user, ko_md5=None)
    two = _library_book(db, user, title="Another", author="Someone", ko_md5=None)
    assert two.id == one.id + 1 and db.query(BookMove).count() == 0


# ── highlights and covers ────────────────────────────────────────────────────

def test_a_highlight_deleted_on_the_library_book_stays_deleted(client, db, kindle):
    user, headers = kindle
    old_id = _read(client, headers)                  # holds a highlight at XP
    real = _library_book(db, user, ko_md5=None)
    r = client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "made and removed", "datetime": "2026-12-05 10:00:00"}],
        "deletes": []})
    assert r.status_code == 200
    r = client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [], "deletes": [{"anchor": XP, "datetime": "2026-12-06 10:00:00"}]})
    assert r.status_code == 200, r.text
    assert client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user),
                       json={"document": MD5}).status_code == 200
    state = client.get(f"/api/tome-sync/annotations/{old_id}", headers=headers).json()
    assert state["annotations"] == [] and [t["anchor"] for t in state["tombstones"]] == [XP]


def test_a_cover_set_on_the_record_is_removed_with_it(client, db, kindle):
    from backend.core.config import settings
    user, headers = kindle
    old_id = _read(client, headers)
    settings.covers_dir.mkdir(parents=True, exist_ok=True)
    cover = settings.covers_dir / f"record-{old_id}.jpg"
    cover.write_bytes(b"jpg")
    db.get(Book, old_id).cover_path = cover.name
    db.commit()
    _library_book(db, user)
    assert db.get(Book, old_id) is None and not cover.exists()


def test_a_cover_stays_when_the_upload_is_rolled_back(client, db, kindle):
    from backend.core.config import settings
    user, headers = kindle
    old_id = _read(client, headers)
    settings.covers_dir.mkdir(parents=True, exist_ok=True)
    cover = settings.covers_dir / f"record-{old_id}.jpg"
    cover.write_bytes(b"jpg")
    db.get(Book, old_id).cover_path = cover.name
    db.commit()
    # An upload: the book row, its file, the content id recorded (the record
    # is taken over here) ... and then the request fails.
    upload = db.begin_nested()                       # stands for the request's transaction
    book = Book(title="Marrow Tide", author="Ines Calder", status="active", added_by=user.id)
    db.add(book)
    db.flush()
    db.add(BookFile(book_id=book.id, file_path="/library/rolled-back.epub", format="epub", file_size=1))
    db.flush()
    record_ko_hash(db, book.id, MD5, "raw")
    db.expire_all()
    assert db.get(Book, old_id) is None and cover.exists()   # taken over, nothing committed yet
    upload.rollback()
    db.expire_all()
    assert db.get(Book, old_id).cover_path == cover.name and cover.exists()
    db.commit()                                      # a later commit must not take it either
    assert cover.exists()
    cover.unlink()


def _highlights(client, headers, book_id) -> tuple[list, list]:
    state = client.get(f"/api/tome-sync/annotations/{book_id}", headers=headers).json()
    return [a["anchor"] for a in state["annotations"]], [t["anchor"] for t in state["tombstones"]]


def test_a_highlight_made_again_on_the_record_after_the_delete_stays(client, db, kindle):
    user, headers = kindle
    real = _library_book(db, user, title="Marrow Tide, illustrated", ko_md5=None)
    client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "first", "datetime": "2026-11-01 10:00:00"}],
        "deletes": []})
    client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [], "deletes": [{"anchor": XP, "datetime": "2026-11-02 10:00:00"}]})
    old_id = _read(client, headers)                  # made again on 1 December
    assert client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user),
                       json={"document": MD5}).status_code == 200
    assert _highlights(client, headers, real.id) == ([XP], [])


def test_a_newer_delete_on_the_record_is_kept(client, db, kindle):
    user, headers = kindle
    real = _library_book(db, user, title="Marrow Tide, illustrated", ko_md5=None)
    client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "first", "datetime": "2026-11-01 10:00:00"}],
        "deletes": []})
    old_id = _read(client, headers)
    client.post(f"/api/tome-sync/annotations/{old_id}/sync", headers=headers, json={
        "upserts": [], "deletes": [{"anchor": XP, "datetime": "2026-12-10 10:00:00"}]})
    assert client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user),
                       json={"document": MD5}).status_code == 200
    assert _highlights(client, headers, real.id) == ([], [XP])


def test_equal_times_keep_the_library_books_state(client, db, kindle):
    user, headers = kindle
    real = _library_book(db, user, title="Marrow Tide, illustrated", ko_md5=None)
    client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "first", "datetime": "2026-11-01 10:00:00"}],
        "deletes": []})
    client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [], "deletes": [{"anchor": XP, "datetime": "2026-12-01 10:00:00"}]})
    _read(client, headers)                           # made on the record at that very second
    assert client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user),
                       json={"document": MD5}).status_code == 200
    assert _highlights(client, headers, real.id) == ([], [XP])


def test_a_note_written_in_the_web_survives_an_old_copy_arriving_late(client, db, kindle):
    """The device hands in its old, unedited copy of the highlight only after
    the note was written: when Tome stored a row says nothing about its age."""
    user, headers = kindle
    old_id = _read(client, headers)                  # highlight stamped 1 December
    note = db.query(Annotation).filter_by(user_id=user.id, book_id=old_id).one()
    note.note, note.koreader_datetime_updated, note.server_minted = "my web note", "2026-12-06 09:00:00", True
    db.commit()
    real = _library_book(db, user, title="Marrow Tide, illustrated", ko_md5=None)
    r = client.post(f"/api/tome-sync/annotations/{real.id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "the tide keeps its own ledger",
                     "datetime": "2026-12-01 10:00:00"}], "deletes": []})
    assert r.status_code == 200
    assert client.post(f"/api/books/{real.id}/link-kosync", headers=_web(user),
                       json={"document": MD5}).status_code == 200
    db.expire_all()
    assert [a.note for a in db.query(Annotation).filter_by(user_id=user.id)] == ["my web note"]


# ── take_over refuses what is not a reader's own record ──────────────────────

def test_take_over_refuses_another_owners_record_and_a_book_that_is_not_in_the_library(client, db, kindle):
    from backend.services.kosync_books import take_over
    user, headers = kindle
    old_id = _read(client, headers)
    other = _member(db, "other")
    real = _library_book(db, user, title="Another", author="Someone", ko_md5=None)
    assert take_over(db, other, db.get(Book, old_id), real, MD5) is False
    real.status = "deleted"
    db.flush()
    assert take_over(db, user, db.get(Book, old_id), real, MD5) is False
    db.rollback()


# ── a book the reader may not see is never the answer ────────────────────────

def _hide(db, owner, book) -> None:
    private = Library(name="Private", is_public=False, owner_id=owner.id)
    private.books.append(book)
    db.add(private)
    db.commit()


def test_a_file_only_a_hidden_book_holds_gets_a_record_of_its_own(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    hidden = _library_book(db, admin, title="Hidden Ledger", author="Odile Brandt")
    _hide(db, admin, hidden)
    meta = {"title": "Hidden Ledger", "authors": "Odile Brandt"}
    for verb in ("by content", "by name"):
        md5 = MD5 if verb == "by content" else OTHER_MD5
        r = client.get("/api/tome-sync/resolve", headers=headers,
                       params={"filename": "Hidden Ledger.epub", "ko_md5": md5})
        assert r.status_code == 404, verb
    r = client.post("/api/tome-sync/resolve", headers=headers,
                    json={"filename": "Hidden Ledger.epub", "ko_md5": MD5, "metadata": meta})
    assert r.status_code == 200, r.text
    record = db.get(Book, r.json()["book_id"])
    assert record.id != hidden.id and record.status == BOOK_NO_FILE and record.added_by == user.id
    r = client.put(f"/api/tome-sync/position/{record.id}", headers=headers,
                   json={"progress": XP, "percentage": 0.3, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == record.id


def test_a_second_device_lands_on_the_record_not_on_a_hidden_copy(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    old_id = _read(client, headers)
    hidden = _library_book(db, admin)                # the same file, added by someone else
    _hide(db, admin, hidden)
    r = client.get("/api/tome-sync/resolve", headers=headers, params={"filename": FILE, "ko_md5": MD5})
    assert r.status_code == 200 and r.json()["book_id"] == old_id
    r = client.post("/api/tome-sync/resolve", headers=headers,
                    json={"filename": FILE, "ko_md5": MD5, "metadata": META})
    assert r.status_code == 200 and r.json()["book_id"] == old_id


def test_a_copy_the_reader_can_see_is_found_past_a_hidden_one(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    hidden = _library_book(db, admin, title="Marrow Tide (private)")
    _hide(db, admin, hidden)
    shared = _library_book(db, admin, title="Marrow Tide (shared)")
    r = client.get("/api/tome-sync/resolve", headers=headers, params={"filename": "x.epub", "ko_md5": MD5})
    assert r.status_code == 200 and r.json()["book_id"] == shared.id
    r = client.post("/api/tome-sync/match-hashes", headers=headers, json={"hashes": [MD5]})
    assert r.json()["matches"] == {MD5: shared.id}


def test_a_file_name_only_a_hidden_book_has_is_no_answer(client, db, kindle, admin_user):
    user, headers = kindle
    admin, _ = admin_user
    hidden = Book(title="Quiet Harbour", author="Odile Brandt", status="active", added_by=admin.id)
    shared = Book(title="Something else entirely", author="Odile Brandt", status="active", added_by=admin.id)
    db.add_all([hidden, shared])
    db.flush()
    db.add(BookFile(book_id=hidden.id, file_path="/library/a/zz-export-41.epub", format="epub", file_size=1))
    db.commit()
    _hide(db, admin, hidden)
    name = {"filename": "zz-export-41.epub", "ko_md5": ""}
    assert client.get("/api/tome-sync/resolve", headers=headers, params=name).status_code == 404
    # The same name in a book the reader can see is found past the hidden one.
    db.add(BookFile(book_id=shared.id, file_path="/library/b/zz-export-41.epub", format="epub", file_size=1))
    db.commit()
    r = client.get("/api/tome-sync/resolve", headers=headers, params=name)
    assert r.status_code == 200 and r.json()["book_id"] == shared.id


def test_a_kosync_reader_is_linked_past_a_hidden_copy_too(client, db, kindle, admin_user):
    from backend.api.kosync import _find_or_hash_link
    user, _headers = kindle
    admin, _ = admin_user
    hidden = _library_book(db, admin, title="Marrow Tide (private)")
    _hide(db, admin, hidden)
    assert _find_or_hash_link(db, user.id, MD5) is None
    shared = _library_book(db, admin, title="Marrow Tide (shared)")
    assert _find_or_hash_link(db, user.id, MD5).book_id == shared.id
    assert _find_or_hash_link(db, 987654, MD5) is None
