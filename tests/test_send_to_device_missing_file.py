"""Send to device with a book file that is gone from disk.

Before: the route asked ``record_served_artifact`` for the served file's
KOReader hash before it checked the file existed, and ``os.path.samefile``
raised FileNotFoundError: a 500. A missing file is likelier since a Calibre
library can be used by reference (Calibre moves a book's files when its title
changes). Now the single send answers 404 and the bulk send reports the book
in its errors and sends the rest.
"""
from pathlib import Path

import pytest

from backend.core.config import settings
from backend.models.book import Book, BookFile
from backend.models.user_device import UserDevice


@pytest.fixture()
def mail(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.invalid")
    monkeypatch.setattr(settings, "smtp_from", "tome@example.com")


def _book(db, admin, path: Path, title: str) -> tuple[Book, BookFile]:
    book = Book(title=title, author="Ida Fenwick", status="active", added_by=admin.id, is_reviewed=True)
    db.add(book)
    db.flush()
    bf = BookFile(book_id=book.id, file_path=str(path), format="epub", file_size=10)
    db.add(bf)
    db.commit()
    return book, bf


def _device(db, admin) -> UserDevice:
    device = UserDevice(user_id=admin.id, name="Reader", email="reader@kindle.example")
    db.add(device)
    db.commit()
    return device


def test_single_send_of_a_missing_file_is_404(client, db, admin_user, mail, tmp_path, monkeypatch):
    admin, _ = admin_user
    book, bf = _book(db, admin, tmp_path / "gone" / "Salt Lantern.epub", "Salt Lantern")
    device = _device(db, admin)
    sent = []
    monkeypatch.setattr("backend.api.send_to_device.send_book_to_device", lambda *a, **k: sent.append(a))

    resp = client.post(f"/api/books/{book.id}/send", json={"device_id": device.id, "file_id": bf.id})

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Book file not found on disk"
    assert sent == []


def test_bulk_send_skips_a_missing_file_and_sends_the_rest(client, db, admin_user, mail, tmp_path, monkeypatch):
    admin, _ = admin_user
    present = tmp_path / "here" / "Copper Kite.epub"
    present.parent.mkdir()
    present.write_bytes(b"not really an epub, served raw")
    gone_book, _ = _book(db, admin, tmp_path / "gone" / "Salt Lantern.epub", "Salt Lantern")
    here_book, _ = _book(db, admin, present, "Copper Kite")
    device = _device(db, admin)
    batches = []

    def fake_bulk(email, items):
        batches.append([title for title, _name, _path, _fmt in items])
        return [(title, None) for title, _name, _path, _fmt in items]

    monkeypatch.setattr("backend.api.send_to_device.send_books_bulk", fake_bulk)

    resp = client.post("/api/send-to-device/bulk",
                       json={"book_ids": [gone_book.id, here_book.id], "device_id": device.id})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["sent"] == 1
    assert body["failed"] == 1
    assert body["errors"] == [{"book_id": gone_book.id, "error": "File not found on disk"}]
    assert batches == [["Copper Kite"]]


def test_served_artifact_bookkeeping_never_raises_for_a_missing_file(db, admin_user, tmp_path):
    from backend.services.ko_hash import record_served_artifact

    admin, _ = admin_user
    book, bf = _book(db, admin, tmp_path / "gone.epub", "Salt Lantern")
    record_served_artifact(db, book.id, bf, Path(bf.file_path))  # no exception
