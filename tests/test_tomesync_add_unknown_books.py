"""A book that is on a plugin device but not in Tome gets a book record.

A sideloaded EPUB synced from a plugin device only after a KOSync reader
had pushed the same file once, because only a
KOSync reader's push made the book record without a file; the plugin could
find that record and never make it. ``POST /tome-sync/resolve`` (plugin build
58) is the lookup of ``GET /tome-sync/resolve`` followed by what a KOSync
reader's sideloaded file gets: the one library book with the same title and
author, else a record without a file.

Server half: the endpoint. Plugin half: when it asks, run under luajit, plus
contract checks over the generated Lua.
"""
import hashlib
import json
import re
import shutil
import subprocess
import time

import pytest

from backend.api.tome_sync import _main_impl_lua
from backend.core.security import hash_password
from backend.models.audit_log import AuditLog
from backend.models.book import BOOK_NO_FILE, Book
from backend.models.kosync import KOSyncDocumentMap, KOSyncDocumentMeta, KOSyncUser
from backend.models.library import Library
from backend.models.tome_sync import ApiKey, ReadingSession
from backend.models.user import User

MD5 = "ab" * 16
FILE = "Marrow Tide - Ines Calder.epub"
META = {"title": "Marrow Tide", "authors": "Ines Calder"}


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


@pytest.fixture()
def kindle(db, client):
    """A member with a plugin key: ``(user, headers)``."""
    user = _member(db)
    return user, _key(db, user)


def _add(client, headers, filename=FILE, ko_md5=MD5, metadata=META):
    body = {"filename": filename, "ko_md5": ko_md5}
    if metadata is not None:
        body["metadata"] = metadata
    return client.post("/api/tome-sync/resolve", headers=headers, json=body)


def _lookup(client, headers, filename=FILE, ko_md5=MD5):
    return client.get("/api/tome-sync/resolve", headers=headers,
                      params={"filename": filename, "ko_md5": ko_md5})


def _no_file(db) -> list[Book]:
    db.expire_all()
    return db.query(Book).filter(Book.status == BOOK_NO_FILE).order_by(Book.id).all()


# ── a book Tome does not have ────────────────────────────────────────────────

def test_an_unknown_file_gets_a_book_record_without_a_file(client, db, kindle):
    user, headers = kindle
    assert _lookup(client, headers).status_code == 404          # what build 57 got, and all it got

    r = _add(client, headers, metadata={**META, "series": "Saltwater", "series_index": 2,
                                        "isbn": "9780000000002"})
    assert r.status_code == 200, r.text
    [book] = _no_file(db)
    assert r.json() == {"book_id": book.id, "method": "device_book", "no_file": True}
    assert (book.title, book.author, book.series, book.series_index, book.isbn) == (
        "Marrow Tide", "Ines Calder", "Saltwater", 2.0, "9780000000002")
    assert book.added_by == user.id and book.files == []

    link = db.query(KOSyncDocumentMap).one()
    assert (link.tome_user_id, link.document, link.book_id, link.guessed) == (user.id, MD5, book.id, None)
    entry = db.query(AuditLog).filter(AuditLog.action == "books.created_from_reader").one()
    assert entry.user_id == user.id and entry.resource_id == book.id


def test_asking_again_returns_the_same_book(client, db, kindle):
    _user, headers = kindle
    first = _add(client, headers).json()["book_id"]
    again = _add(client, headers)
    assert again.status_code == 200 and again.json()["book_id"] == first
    # The plain lookup finds it too: a reopened book, a second plugin device,
    # a plugin from before build 58.
    assert _lookup(client, headers).json()["book_id"] == first
    assert _lookup(client, headers, filename="renamed.epub").json()["book_id"] == first
    assert len(_no_file(db)) == 1


def test_reading_syncs_on_the_new_record(client, db, kindle):
    user, headers = kindle
    book_id = _add(client, headers).json()["book_id"]
    r = client.put(f"/api/tome-sync/position/{book_id}", headers=headers,
                   json={"progress": "/body/DocFragment[3]/body/p[4]/text().0", "percentage": 0.31,
                         "device": "Kindle"})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tome-sync/position/{book_id}", headers=headers).json()["percentage"] == 0.31
    now = int(time.time())
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    r = client.post("/api/tome-sync/session", headers=headers, json={
        "book_id": book_id, "started_at": stamp(now - 1200), "ended_at": stamp(now - 300),
        "duration_seconds": 900, "progress_start": 0.2, "progress_end": 0.31, "pages_turned": 30,
        "device": "Kindle", "session_uuid": f"{book_id}-{now - 1200}-Kindle"})
    assert r.status_code in (200, 201), r.text
    session = db.query(ReadingSession).one()
    assert (session.user_id, session.book_id) == (user.id, book_id)


def test_the_title_is_the_file_name_when_the_file_names_nothing(client, db, kindle):
    _user, headers = kindle
    r = _add(client, headers, filename="/mnt/us/documents/notes from the ferry.epub", metadata=None)
    assert r.status_code == 200, r.text
    [book] = _no_file(db)
    assert (book.title, book.author) == ("notes from the ferry", None)
    assert db.query(KOSyncDocumentMeta).one().filename == "notes from the ferry.epub"


def test_a_numbered_file_of_a_series_tome_lacks_is_added(client, db, kindle, make_book):
    """The lookup answers "ambiguous" for every numbered file it cannot place,
    also when no library book is even close; that must not block the record."""
    _user, headers = kindle
    make_book(title="Saltwater", author="Ines Calder", series="Saltwater", series_index=1.0)
    name = "Saltwater - Vol. 3 - Low Water.epub"
    assert _lookup(client, headers, filename=name).status_code == 404
    r = _add(client, headers, filename=name,
             metadata={"title": "Low Water", "authors": "Ines Calder", "series": "Saltwater", "series_index": 3})
    assert r.status_code == 200, r.text
    [book] = _no_file(db)
    assert (book.title, book.series_index) == ("Low Water", 3.0)


def test_without_a_content_id_the_file_name_is_the_id(client, db, kindle):
    """The id a KOSync reader in its default mode derives, so the same file
    name on such a reader is the same document."""
    _user, headers = kindle
    r = _add(client, headers, ko_md5="")
    assert r.status_code == 200, r.text
    assert db.query(KOSyncDocumentMap).one().document == hashlib.md5(FILE.encode()).hexdigest()
    assert _add(client, headers, ko_md5="not a hash").json()["book_id"] == r.json()["book_id"]


@pytest.mark.parametrize("metadata", [
    [], "Marrow Tide", 7, {"title": ["a"], "authors": 3, "series_index": "two", "isbn": {}},
    {"title": "x" * 5000, "authors": "a\nb\nc", "series_index": True},
])
def test_odd_metadata_never_fails_the_request(client, db, kindle, metadata):
    _user, headers = kindle
    r = _add(client, headers, metadata=metadata)
    assert r.status_code == 200, r.text
    assert len(_no_file(db)) == 1


# ── a book Tome has ──────────────────────────────────────────────────────────

def test_a_file_the_lookup_finds_is_answered_like_the_lookup(client, db, kindle, make_book):
    _user, headers = kindle
    book = make_book(title="Marrow Tide", author="Ines Calder")
    assert _add(client, headers).json() == _lookup(client, headers).json() == {"book_id": book.id}
    assert _no_file(db) == [] and db.query(KOSyncDocumentMap).count() == 0


def test_the_library_book_with_the_same_title_and_author_is_linked(client, db, kindle, make_book):
    """Another copy of a library book under a name the lookup cannot read:
    the file's own metadata names it, so no second record appears."""
    _user, headers = kindle
    book = make_book(title="Marrow Tide", author="Ines Calder")
    name = "mt_final_v2.epub"
    assert _lookup(client, headers, filename=name).status_code == 404
    r = _add(client, headers, filename=name)
    assert r.status_code == 200, r.text
    assert r.json() == {"book_id": book.id, "method": "device_metadata"}
    assert _no_file(db) == []
    assert _lookup(client, headers, filename=name).json()["book_id"] == book.id


def test_several_matching_library_books_are_left_alone(client, db, kindle, make_book):
    _user, headers = kindle
    make_book(title="Marrow Tide", author="Ines Calder")
    make_book(title="Marrow Tide", author="Ines Calder")
    r = _add(client, headers, filename="mt_final_v2.epub")
    assert r.status_code == 404
    assert _no_file(db) == [] and db.query(KOSyncDocumentMap).count() == 0


def test_a_library_book_the_user_cannot_see_is_not_linked(client, db, kindle, make_book, admin_user):
    admin, _ = admin_user
    private = Library(name="Private", is_public=False, owner_id=admin.id)
    db.add(private)
    hidden = make_book(title="Marrow Tide", author="Ines Calder")
    hidden.libraries.append(private)
    db.flush()
    r = _add(client, kindle[1], filename="mt_final_v2.epub")
    assert r.status_code == 200, r.text
    [own] = _no_file(db)
    assert r.json()["book_id"] == own.id != hidden.id


# ── what it must not do ──────────────────────────────────────────────────────

def test_a_record_the_user_deleted_is_not_made_again(client, db, kindle):
    user, headers = kindle
    book_id = _add(client, headers).json()["book_id"]
    from backend.core.security import create_access_token
    as_user = {"Authorization": f"Bearer {create_access_token(subject=user.id)}"}
    assert client.delete(f"/api/books/{book_id}", headers=as_user).status_code == 204
    assert _add(client, headers).status_code == 404
    assert _lookup(client, headers).status_code == 404
    assert _no_file(db) == []


def test_a_guessed_link_is_not_replaced(client, db, kindle, make_book):
    user, headers = kindle
    other = make_book(title="Something Else Entirely", author="X")
    db.add(KOSyncDocumentMap(tome_user_id=user.id, document=MD5, book_id=other.id, guessed=True))
    db.flush()
    assert _add(client, headers).status_code == 404
    assert _no_file(db) == []
    assert db.query(KOSyncDocumentMap).one().book_id == other.id


def test_each_user_gets_a_record_of_their_own(client, db, kindle):
    _user, headers = kindle
    second = _member(db, "second")
    mine = _add(client, headers).json()["book_id"]
    theirs = _add(client, _key(db, second)).json()["book_id"]
    assert mine != theirs
    assert [b.added_by for b in _no_file(db)] == [kindle[0].id, second.id]
    # ... and neither can sync on the other's
    assert client.put(f"/api/tome-sync/position/{theirs}", headers=headers,
                      json={"progress": "/x", "percentage": 0.5, "device": "Kindle"}).status_code == 404


def test_a_guests_device_only_gets_the_lookup(client, db, make_book):
    """Making a book record is for members, as on the KOSync side."""
    guest = User(username="guest", email="guest@example.com", hashed_password=hash_password("pw"),
                 is_active=True, is_admin=False, role="guest", must_change_password=False)
    db.add(guest)
    db.flush()
    headers = _key(db, guest)
    assert _add(client, headers).status_code == 404
    assert _no_file(db) == [] and db.query(KOSyncDocumentMap).count() == 0
    # A file the lookup finds is still answered.
    make_book(title="Known", author="Someone", file_path="/library/known.epub")
    r = client.post("/api/tome-sync/resolve", headers=headers, json={"filename": "known.epub"})
    assert r.status_code == 200


def test_a_reader_key_and_no_key_are_refused(client, db, kindle):
    user, _headers = kindle
    plaintext = ApiKey.generate()
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key(plaintext), key_prefix=plaintext[:11],
                  label="xteink", kind="reader"))
    db.flush()
    assert _add(client, {"Authorization": f"Bearer {plaintext}"}).status_code == 401
    assert _add(client, {"Authorization": "Bearer tome_nope"}).status_code == 401
    assert _no_file(db) == []


# ── one book for a plugin device and a KOSync reader ─────────────────────────

def _push(client, account, document, metadata):
    return client.put("/api/v1/syncs/progress",
                      headers={"x-auth-user": account.username, "x-auth-key": account.userkey},
                      json={"document": document, "percentage": 0.4, "progress": "/body/x[1]",
                            "device": "CrossInk", "device_id": "A1B2C3D4E5F6", "metadata": metadata})


def test_a_kosync_reader_with_the_same_file_lands_on_the_plugins_record(client, db, kindle):
    """The order the report had the other way round: Kindle first, then the
    Xteink. By content id ("binary" mode) and by the file's own metadata."""
    user, headers = kindle
    account = KOSyncUser(username=user.username, userkey="k" * 32, user_id=user.id)
    db.add(account)
    db.flush()
    book_id = _add(client, headers).json()["book_id"]

    assert _push(client, account, MD5, {"filename": FILE, **META}).status_code == 200
    name_id = hashlib.md5(b"another name.epub").hexdigest()
    assert _push(client, account, name_id, {"filename": "another name.epub", **META}).status_code == 200
    db.expire_all()
    assert {m.book_id for m in db.query(KOSyncDocumentMap).all()} == {book_id}
    assert len(_no_file(db)) == 1


def test_the_plugin_lands_on_a_kosync_readers_record_under_another_name(client, db, kindle):
    """The Xteink pushed it first under its own file name; the Kindle's copy
    has another name and no title in it. The file's metadata is what agrees."""
    user, headers = kindle
    account = KOSyncUser(username=user.username, userkey="k" * 32, user_id=user.id)
    db.add(account)
    db.flush()
    name_id = hashlib.md5(b"xteink copy.epub").hexdigest()
    assert _push(client, account, name_id, {"filename": "xteink copy.epub", **META}).status_code == 200
    [book] = _no_file(db)

    assert _lookup(client, headers, filename="kindle copy.epub").status_code == 404
    r = _add(client, headers, filename="kindle copy.epub")
    assert r.status_code == 200, r.text
    assert r.json() == {"book_id": book.id, "method": "device_book", "no_file": True}
    assert len(_no_file(db)) == 1


# ── plugin: when it asks (luajit) ────────────────────────────────────────────

def _impl() -> str:
    return _main_impl_lua("http://localhost:8080", "tk_test", "tester")


def _block(lua: str, start: str, end: str) -> str:
    i = lua.index(start)
    return lua[i:lua.index(end, i) + len(end)]


def _plugin_parts() -> str:
    lua = _impl()
    resolve = _block(lua, "local RESOLVE_RETRY = 300", "\nfunction TomeSync:_initSession()")
    resolve = resolve[:resolve.rindex("\nfunction TomeSync:_initSession()")]
    page = re.search(r"function TomeSync:onPageUpdate\(pageno\).*?\nend\n", lua, re.S).group(0)
    return resolve + "\n" + page


_HARNESS = r"""
local settings, calls, answers, clock = {}, {}, {}, 1000
os.time = function() return clock end
G_reader_settings = {
    nilOrTrue = function(_, k) return settings[k] == nil or settings[k] == true end,
}
local logger = { info = function() end, dbg = function() end, warn = function() end }
local function urlEncode(s) return s end
package.loaded["util"] = { partialMD5 = function() return "abababababababababababababababab" end }
-- answers[method] = { code, book_id }
local function apiRequest(method, path, body)
    calls[#calls + 1] = { method = method, path = path, body = body }
    local a = answers[method] or { 404 }
    if a[1] == "offline" then return nil, "offline" end
    if a[1] == 200 then return { book_id = a[2] }, 200 end
    return nil, a[1]
end
-- The card at a chapter end has its own tests (test_bedtime_card.py).
local BedtimeCard = { onTurn = function() end }
local TomeSync = {}
TomeSync.__index = TomeSync
"""

_PROBE = r"""
local function device(props)
    local self = setmetatable({
        enabled = true, _reader_ready = true, _unknown_turns = 0, book_map = {}, inits = 0,
        ui = { document = { file = "/mnt/us/documents/Marrow Tide.epub",
                            getProps = function() return props end },
               doc_props = props },
    }, TomeSync)
    self._saveState = function() end
    self._initSession = function(s) s.inits = s.inits + 1 end
    return self
end
local function methods()
    local out = {}
    for i, c in ipairs(calls) do out[i] = c.method end
    return table.concat(out, " ")
end
"""


def _run(scenario: str) -> dict:
    luajit = shutil.which("luajit")
    if luajit is None:
        pytest.skip("luajit not installed")
    proc = subprocess.run([luajit, "-"], input=_HARNESS + _plugin_parts() + _PROBE + scenario,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_tome_is_asked_to_add_the_book_on_the_third_page_turn_and_once():
    out = _run(r"""
        local d = device({ title = "Marrow Tide", authors = "Ines Calder" })
        d:_tryResolve()                       -- the lookup at open: not found
        local at_open = methods()
        d:onPageUpdate(2); d:onPageUpdate(3)
        local before = methods()
        d:onPageUpdate(4)                     -- third turn: asks Tome to add it
        local third = methods()
        for p = 5, 30 do d:onPageUpdate(p) end
        local after = methods()               -- refused: waits like any other miss
        clock = clock + 301
        d:onPageUpdate(31)
        print(string.format('{"at_open":"%s","before":"%s","third":"%s","after":"%s","later":"%s","inits":%d}',
            at_open, before, third, after, methods(), d.inits))
    """)
    assert out == {"at_open": "GET", "before": "GET", "third": "GET POST", "after": "GET POST",
                   "later": "GET POST POST", "inits": 0}


def test_the_added_book_starts_a_session_and_carries_the_files_metadata():
    out = _run(r"""
        local d = device({ title = "  Marrow Tide ", authors = "Ines Calder\nB. Second", series = "Saltwater",
                           series_index = 2, identifiers = "uuid:1234\nISBN:978-0-00-000000-2" })
        d:_tryResolve()
        answers.POST = { 200, 77 }
        for p = 2, 4 do d:onPageUpdate(p) end
        local b = calls[2].body
        print(string.format('{"calls":"%s","book_id":%d,"mapped":%d,"inits":%d,"filename":"%s","md5":"%s",'
            .. '"title":"%s","authors":"%s","series":"%s","index":%d,"isbn":"%s"}',
            methods(), d.book_id, d.book_map[d.ui.document.file], d.inits, b.filename, b.ko_md5,
            b.metadata.title, b.metadata.authors:gsub("\n", "|"), b.metadata.series,
            b.metadata.series_index, b.metadata.isbn))
    """)
    assert out == {"calls": "GET POST", "book_id": 77, "mapped": 77, "inits": 1,
                   "filename": "Marrow Tide.epub", "md5": "ab" * 16, "title": "Marrow Tide",
                   "authors": "Ines Calder|B. Second", "series": "Saltwater", "index": 2,
                   "isbn": "978-0-00-000000-2"}


def test_switched_off_the_plugin_only_looks_the_book_up():
    out = _run(r"""
        settings.tomesync_add_unknown_books = false
        local d = device({ title = "Marrow Tide" })
        d:_tryResolve()
        for p = 2, 30 do d:onPageUpdate(p) end
        d:_tryResolve(true)                   -- "Sync now"
        print(string.format('{"calls":"%s"}', methods()))
    """)
    assert out == {"calls": "GET GET"}


def test_a_tome_without_the_route_is_asked_once_then_only_looked_up():
    out = _run(r"""
        answers.POST = { 405 }
        local d = device({ title = "Marrow Tide" })
        d:_tryResolve()
        for p = 2, 30 do d:onPageUpdate(p) end
        clock = clock + 301
        for p = 31, 40 do d:onPageUpdate(p) end
        d:_tryResolve(true)
        print(string.format('{"calls":"%s","unsupported":%s}', methods(), tostring(TomeSync.add_unsupported)))
    """)
    assert out == {"calls": "GET POST GET GET", "unsupported": True}


def test_offline_nothing_is_remembered_and_the_first_answer_adds_the_book():
    out = _run(r"""
        answers.GET, answers.POST = { "offline" }, { "offline" }
        local d = device({ title = "Marrow Tide" })
        d:_tryResolve()
        for p = 2, 10 do d:onPageUpdate(p) end
        local miss = d._resolve_miss == nil
        answers.POST = { 200, 5 }
        d:onPageUpdate(11)
        print(string.format('{"no_miss":%s,"book_id":%d,"last":"%s","inits":%d}',
            tostring(miss), d.book_id, calls[#calls].method, d.inits))
    """)
    assert out == {"no_miss": True, "book_id": 5, "last": "POST", "inits": 1}


def test_sync_now_asks_at_once_even_after_a_fresh_miss():
    out = _run(r"""
        local d = device({ title = "Marrow Tide" })
        d:_tryResolve()
        d:onPageUpdate(2)
        answers.POST = { 200, 9 }
        d:_tryResolve(true)
        print(string.format('{"calls":"%s","book_id":%d}', methods(), d.book_id))
    """)
    assert out == {"calls": "GET POST", "book_id": 9}


def test_a_file_without_metadata_sends_none():
    out = _run(r"""
        local d = device(nil)
        d.ui.doc_props = nil
        d.ui.document.getProps = function() error("no props") end
        d:_tryResolve(true)
        print(string.format('{"metadata":"%s","filename":"%s"}', tostring(calls[1].body.metadata), calls[1].body.filename))
    """)
    assert out == {"metadata": "nil", "filename": "Marrow Tide.epub"}


# ── plugin: contract ─────────────────────────────────────────────────────────

def test_sync_now_resolves_before_it_reports():
    lua = _impl()
    start = lua.index('text         = "Sync now"')
    body = lua[start:lua.index("UIManager:show(InfoMessage:new", start)]
    assert body.index("self:_tryResolve(true)") < body.index("self:_syncPositionNow()")
    assert "self:_initSession()" in body


def test_the_setting_is_in_the_menu_and_on_unless_switched_off():
    lua = _impl()
    assert 'text         = "Add books Tome does not have"' in lua
    assert lua.count('nilOrTrue("tomesync_add_unknown_books")') >= 3


def test_no_new_chunk_locals():
    """main_impl.lua is close to Lua's limit of 200 locals in one function;
    the new state lives on the class."""
    lua = _impl()
    assert "TomeSync.ADD_AFTER_TURNS = 3" in lua and "TomeSync.add_unsupported = false" in lua
    assert "\nlocal ADD_AFTER_TURNS" not in lua and "\nlocal add_unsupported" not in lua
