"""The stats routes of the released CrossInk 2.0.0 firmware (issue #355).

From firmware commit c551ceb9 on, the reader sends its lifetime totals and its
per-book counters to ``/stats/counters/global`` and ``/stats/counters/books``
and has no fallback to the older ``/stats/global`` and ``/stats/books``. The
bodies are the older ones plus a ``counter_id`` (32 lower-case hex digits) on
each snapshot, each day and each book; the id changes when the reader's stats
are reset, and counters from before the firmware had ids carry sixteen zero
bytes.

``_delivered`` is the firmware's acceptance check for these two routes
(``StatsUploadClient::acceptUpload`` at tag v2.0.0): everything the older
routes need, and ``counter_ids`` equal to 1. A 404 here is shown on the reader
as "Server error (HTTP 404)" and ends the sync before any day or session is
sent (``ReadingSyncUpload::globalStats``), which is what the issue reported.
"""
import pytest

from backend.models.ko_stats import KoHash
from backend.models.kosync import KOSyncBookStats, KOSyncDailyStats, KOSyncDeviceStats, KOSyncUser
from backend.models.tome_sync import ReadingSession
from backend.services import kosync_stats
from tests.test_kosync_attributed_pages import _age, _pages, _row, _sess, _sid
from tests.test_kosync_book_pages import BASE, DEVICE, DOC, DOC2, _account, _headers, _item, _link, _own
from tests.test_kosync_stats import _delivered as _delivered_old
from tests.test_kosync_stats import _global, _put_sessions, _session

LEGACY_ID = "0" * 32          # counters that existed before the firmware update
ID_A = "5f2c8a1e9b3d4c6f8e7a1b2c3d4e5f60"
ID_B = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
DAILY_ID = "c0ffee00c0ffee00c0ffee00c0ffee00"


# ── helpers ───────────────────────────────────────────────────────────────────

def _delivered(response, **what):
    """StatsUploadClient::acceptUpload for an endpoint under /stats/counters/."""
    if not _delivered_old(response, **what):
        return False
    counter_ids = response.json().get("counter_ids")
    return isinstance(counter_ids, int) and not isinstance(counter_ids, bool) and counter_ids == 1


def _global_body(counter_id=LEGACY_ID, day=None, seconds=61, **overrides):
    """StatsUploadPayload::global at v2.0.0, with one day when ``day`` is set."""
    daily = None if day is None else [{"date": day, "seconds": seconds, "counter_id": DAILY_ID}]
    return _global(daily=daily, counter_id=counter_id, **overrides)


def _put_global(client, acc, **body):
    return client.put(f"{BASE}/stats/counters/global", headers=_headers(acc), json=_global_body(**body))


def _put_books(client, acc, *items, device_id=DEVICE):
    return client.put(f"{BASE}/stats/counters/books", headers=_headers(acc),
                      json={"device_id": device_id, "items": list(items)})


def _snap(client, acc, pages, counter_id=LEGACY_ID, seconds=None, document=DOC):
    """One book's counter as StatsUploadPayload::BookBatch::add writes it."""
    seconds = pages * 30 if seconds is None else seconds
    item = _item(document=document, pages=pages, seconds=seconds)
    if counter_id is not None:
        item["counter_id"] = counter_id
    r = _put_books(client, acc, item)
    assert _delivered(r, book_count=1), r.text
    return r


@pytest.fixture()
def user(admin_user):
    return admin_user[0]


@pytest.fixture()
def acc(db, user):
    return _account(db, user)


@pytest.fixture()
def book(db, user, make_book):
    b = make_book(title="Counted With An Id")
    _link(db, user, b)
    return b


# ── the sync the issue reported ───────────────────────────────────────────────

def test_a_whole_sync_of_the_released_firmware_is_delivered(db, client, acc, user, make_book):
    """ReadingSyncUpload::globalStats in its order (totals, each pending day,
    each pending session), then the open book's counters."""
    book = make_book(title="Read On The Released Firmware")
    db.add(KoHash(book_id=book.id, ko_partial_md5=DOC, kind="baked"))
    db.flush()

    assert _delivered(_put_global(client, acc))
    assert _delivered(_put_global(client, acc, day="2026-12-01", seconds=1260), daily=True)
    assert _delivered(_put_global(client, acc, day="2026-12-02", seconds=61), daily=True)
    assert _delivered_old(_put_sessions(client, acc, _session()), session_id="a" * 32)
    assert _delivered(_put_books(client, acc, _item(counter_id=LEGACY_ID)), book_count=1)

    session = db.query(ReadingSession).one()
    assert (session.user_id, session.book_id, session.duration_seconds) == (user.id, book.id, 600)
    assert session.device == "CrossInk"
    days = {row.day: row.seconds for row in db.query(KOSyncDailyStats)}
    assert days == {"2026-12-01": 1260, "2026-12-02": 61}
    assert db.query(KOSyncBookStats).one().pages == 300
    assert _own(client, book)["pages_turned"] == 300


def test_the_reply_is_the_older_one_plus_counter_ids(client, acc):
    reply = _put_global(client, acc, day="2026-12-01").json()
    assert set(reply) == {"until", "accepted_daily", "counter_ids"}
    assert (reply["accepted_daily"], reply["counter_ids"]) == (1, 1)

    reply = _put_books(client, acc, _item(counter_id=ID_A), _item(document=DOC2, counter_id=ID_B)).json()
    assert set(reply) == {"until", "accepted", "accepted_daily", "counter_ids"}
    assert (reply["accepted"], reply["accepted_daily"], reply["counter_ids"]) == (2, 0, 1)


def test_a_bulk_batch_is_acknowledged_by_its_count(db, client, acc):
    """StatsUploadActivity::flushBookStats sends several books in one request."""
    items = [_item(document=f"{n:032x}", counter_id=ID_A) for n in range(1, 9)]
    assert _delivered(_put_books(client, acc, *items), book_count=8)
    assert db.query(KOSyncBookStats).count() == 8


def test_the_older_routes_still_answer_older_firmware(client, acc):
    """Firmware from before the change (2.0.0-rc) writes to the older routes
    and does not know ``counter_ids``; its replies stay as they were."""
    h = _headers(acc)
    r = client.put(f"{BASE}/stats/global", headers=h, json=_global())
    assert _delivered_old(r) and set(r.json()) == {"until", "accepted_daily"}
    r = client.put(f"{BASE}/stats/books", headers=h, json={"device_id": DEVICE, "items": [_item()]})
    assert _delivered_old(r, book_count=1) and set(r.json()) == {"until", "accepted", "accepted_daily"}


def test_the_snapshot_keeps_its_counter_id(db, client, acc):
    import json

    _put_global(client, acc, counter_id=ID_A)
    assert json.loads(db.query(KOSyncDeviceStats).one().snapshot)["counter_id"] == ID_A
    _snap(client, acc, 120, counter_id=ID_B)
    assert json.loads(_row(db).snapshot)["counter_id"] == ID_B


def test_a_repeated_upload_changes_nothing(db, client, acc, book):
    """The reader repeats a request it got no answer to."""
    _snap(client, acc, 120, counter_id=ID_A)
    _snap(client, acc, 120, counter_id=ID_A)
    row = _row(db)
    assert (row.pages, row.counter_epoch, row.pages_pending) == (120, 0, 0)
    assert db.query(KOSyncBookStats).count() == 1


# ── what is refused, and what never is ────────────────────────────────────────

def test_an_account_without_a_tome_user_gets_the_404_of_every_stats_route(db, client):
    acc = KOSyncUser(username="unlinked", userkey="k" * 32, user_id=None)
    db.add(acc)
    db.flush()
    assert _put_global(client, acc).status_code == 404
    assert _put_books(client, acc, _item()).status_code == 404
    assert db.query(KOSyncDeviceStats).count() == 0


def test_the_routes_need_the_kosync_credentials(client, acc):
    wrong = {"x-auth-user": acc.username, "x-auth-key": "x" * 32}
    assert client.put(f"{BASE}/stats/counters/global", headers=wrong, json=_global_body()).status_code == 401
    assert client.put(f"{BASE}/stats/counters/books", headers=wrong,
                      json={"device_id": DEVICE, "items": [_item()]}).status_code == 401


def test_refusals_are_those_of_the_older_routes(db, client, acc):
    h = _headers(acc)
    body = _global_body()
    del body["device_id"]
    assert client.put(f"{BASE}/stats/counters/global", headers=h, json=body).status_code == 400
    assert _put_global(client, acc, day="2026-13-40").status_code == 400
    assert _put_books(client, acc).status_code == 400
    assert _put_books(client, acc, _item(document="not-a-document")).status_code == 400
    assert db.query(KOSyncDeviceStats).count() == 0 and db.query(KOSyncBookStats).count() == 0


@pytest.mark.parametrize("counter_id", [None, "", "XYZ", 7, "ABCDEF" * 6, "0" * 31])
def test_an_id_tome_cannot_read_never_blocks_the_upload(db, client, acc, book, counter_id):
    """A refused upload would be shown as an error and sent again for ever.
    Without a readable id Tome falls back to what it did before ids."""
    assert _delivered(_put_global(client, acc, counter_id=counter_id))
    assert _delivered(_put_books(client, acc, _item(pages=100, counter_id=ID_A)), book_count=1)
    assert _delivered(_put_books(client, acc, _item(pages=130, counter_id=counter_id)), book_count=1)
    assert (_row(db).pages, _row(db).counter_epoch) == (130, 0)


# ── the id tells a reset from growth ──────────────────────────────────────────

def test_growth_under_one_id_goes_to_the_sessions_in_between(db, client, acc, book):
    _snap(client, acc, 100, counter_id=ID_A)
    _age(db, 10)
    _sess(client, acc, _sid(1), 5, 1200)
    _snap(client, acc, 140, counter_id=ID_A)
    assert _pages(db, _sid(1)) == [(40, True)]
    assert _row(db).counter_epoch == 0
    assert _own(client, book)["pages_turned"] == 140


def test_the_first_upload_after_the_firmware_update_is_not_a_reset(db, client, acc, book):
    """A reader that synced with older firmware has a stored snapshot without
    an id. After the update its counters carry the zero id and go on counting:
    the pages read in between belong to the sessions in between."""
    r = client.put(f"{BASE}/stats/books", headers=_headers(acc),
                   json={"device_id": DEVICE, "items": [_item(pages=100, seconds=3000)]})
    assert r.status_code == 200
    _age(db, 10)
    _sess(client, acc, _sid(1), 5, 1200)
    _snap(client, acc, 140, counter_id=LEGACY_ID)
    assert _pages(db, _sid(1)) == [(40, True)]
    assert _row(db).counter_epoch == 0
    assert _own(client, book)["pages_turned"] == 140


def test_a_new_id_is_a_reset_even_when_the_counter_is_not_lower(db, client, acc, book, caplog):
    """"Delete book stats" on the reader, then more pages than before read
    without a sync: the new counter is higher than the old one but it is
    another counter. Its pages are not growth of the old one."""
    _snap(client, acc, 100, counter_id=LEGACY_ID)
    _age(db, 10)
    _sess(client, acc, _sid(1), 8, 1200)
    _snap(client, acc, 140, counter_id=LEGACY_ID)
    assert _pages(db, _sid(1)) == [(40, True)]
    _age(db, 4)
    _sess(client, acc, _sid(2), 2, 600)
    with caplog.at_level("INFO", logger="backend.services.kosync_stats"):
        _snap(client, acc, 150, counter_id=ID_A)
    assert "has a new id" in caplog.text and "treating it as a reset" in caplog.text
    row = _row(db)
    assert (row.pages, row.counter_epoch, row.pages_attributed, row.pages_pending) == (150, 1, 0, 0)
    # Nothing of the new counter is handed to a session as if it were growth.
    assert _pages(db, _sid(1), _sid(2)) == [(40, True), (0, True)]
    # The earlier session keeps its pages; the reader's counter starts again.
    assert _own(client, book)["pages_turned"] == 40 + 150

    _age(db, 1)
    _sess(client, acc, _sid(3), 0.5, 600)
    _snap(client, acc, 165, counter_id=ID_A)
    assert _pages(db, _sid(3)) == [(15, True)]
    assert kosync_stats.reader_pages(db, book.added_by)[book.id].pages == 150
    assert _own(client, book)["pages_turned"] == 40 + 165


def test_a_lower_counter_under_the_same_id_is_still_a_reset(db, client, acc, book):
    """A card restored from an older backup keeps its id and counts less than
    Tome last saw. As before ids: a new base, never a negative delta."""
    _snap(client, acc, 100, counter_id=ID_A)
    _age(db, 4)
    _snap(client, acc, 60, counter_id=ID_A)
    row = _row(db)
    assert (row.pages, row.counter_epoch) == (60, 1)


def test_each_book_has_its_own_id(db, client, acc, user, make_book):
    """One book's reset does not touch another book of the same reader."""
    first, second = make_book(title="First Of Two"), make_book(title="Second Of Two")
    _link(db, user, first, DOC)
    _link(db, user, second, DOC2)
    _snap(client, acc, 100, counter_id=ID_A, document=DOC)
    _snap(client, acc, 200, counter_id=ID_B, document=DOC2)
    _age(db, 4, document=DOC)
    _age(db, 4, document=DOC2)
    r = _put_books(client, acc,
                   _item(document=DOC, pages=110, counter_id=DAILY_ID),      # reset
                   _item(document=DOC2, pages=230, counter_id=ID_B))         # growth
    assert _delivered(r, book_count=2)
    assert _row(db, DOC).counter_epoch == 1
    assert _row(db, DOC2).counter_epoch == 0
