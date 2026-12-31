"""A reader sends the file of a book Tome has only an entry for (#375).

A sideloaded book on a plugin device has an entry in Tome without a file.
"Upload this book to Tome" (plugin build 60) asks ``GET
/tome-sync/upload/{id}`` first, then streams the file to ``POST
/tome-sync/upload/{id}``; the entry becomes a library book under the same id.

Server half: the two routes, with real EPUB files. Plugin half: when the menu
item shows and what the reader is told, run under luajit.
"""
import asyncio
import errno
import hashlib
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import time
import zipfile
from datetime import datetime

import httpx
import pytest
from PIL import Image
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from backend.api.tome_sync import _main_impl_lua
from backend.core.config import settings
from backend.core.database import Base, get_db, init_fts
from backend.core.security import create_access_token, hash_password
from backend.models.audit_log import AuditLog
from backend.models.book import BOOK_ACTIVE, BOOK_NO_FILE, Book, BookChapter, BookFile, BookTag
from backend.models.ko_stats import KoHash
from backend.models.kosync import KOSyncDocumentMap, KOSyncDocumentMeta
from backend.models.library import BookType, Library
from backend.models.tome_sync import Annotation, ApiKey, ReadingSession, TomeSyncPosition
from backend.models.user import User
from backend.models.user_book_status import UserBookStatus
from backend.models.wish import Wish
from backend.services import book_types, calibre_import, reader_upload
from backend.services.fts import search_book_ids
from backend.services.ko_hash import ko_partial_md5, record_ko_hash

NAME = "Marrow Tide - Ines Calder.epub"
XP = "/body/DocFragment[2]/body/p[4]/text().0"


def _epub(title="Marrow Tide", author="Ines Calder", extra="", body="The tide keeps its own ledger. ") -> bytes:
    cover = io.BytesIO()
    Image.new("RGB", (300, 450), (40, 90, 120)).save(cover, "JPEG")
    opf = f"""<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
  <dc:identifier id="id">urn:uuid:marrow</dc:identifier>
  <dc:title>{title}</dc:title><dc:creator>{author}</dc:creator><dc:language>en</dc:language>
  <dc:publisher>Saltmarsh Press</dc:publisher><dc:description>A harbour town counts its drowned.</dc:description>
  <dc:date>2019-03-01</dc:date><dc:subject>Sea Stories</dc:subject>{extra}
  <meta name="cover" content="cover"/>
 </metadata>
 <manifest>
  <item id="cover" href="cover.jpg" media-type="image/jpeg"/>
  <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
  <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
  <item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/>
 </manifest>
 <spine toc="ncx"><itemref idref="c1"/><itemref idref="c2"/></spine>
</package>"""
    ncx = """<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head/><docTitle><text>x</text></docTitle><navMap>
<navPoint id="a" playOrder="1"><navLabel><text>Low Water</text></navLabel><content src="c1.xhtml"/></navPoint>
<navPoint id="b" playOrder="2"><navLabel><text>High Water</text></navLabel><content src="c2.xhtml"/></navPoint>
</navMap></ncx>"""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""")
        zf.writestr("content.opf", opf)
        zf.writestr("toc.ncx", ncx)
        zf.writestr("cover.jpg", cover.getvalue())
        for name in ("c1", "c2"):
            zf.writestr(f"{name}.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head>'
                                         f"<body><p>{body * 300}</p></body></html>")
    return out.getvalue()


@pytest.fixture()
def dirs(tmp_path, monkeypatch):
    for name in ("library", "covers"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(settings, "library_dir", tmp_path / "library")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    assert settings.covers_dir == tmp_path / "covers"
    return tmp_path


def _user(db, name="reader", role="member") -> User:
    user = User(username=name, email=f"{name}@example.com", hashed_password=hash_password("pw"),
                is_active=True, is_admin=False, role=role, must_change_password=False)
    db.add(user)
    db.flush()
    return user


def _key(db, user, kind="plugin") -> dict:
    plaintext = ApiKey.generate()
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key(plaintext), key_prefix=plaintext[:11],
                  label="kindle", kind=kind))
    db.flush()
    return {"Authorization": f"Bearer {plaintext}"}


def _web(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(subject=user.id)}"}


@pytest.fixture()
def kindle(db, client, dirs):
    user = _user(db)
    return user, _key(db, user)


def _md5(dirs, data: bytes) -> str:
    probe = dirs / "probe"
    probe.write_bytes(data)
    return ko_partial_md5(probe)


def _entry(client, dirs, headers, data, filename=NAME, metadata=None) -> int:
    r = client.post("/api/tome-sync/resolve", headers=headers, json={
        "filename": filename, "ko_md5": _md5(dirs, data),
        "metadata": metadata or {"title": "Marrow Tide", "authors": "Ines Calder"}})
    assert r.status_code == 200 and r.json()["no_file"] is True, r.text
    return r.json()["book_id"]


def _ask(client, dirs, headers, book_id, data, filename=NAME, size=None):
    r = client.get(f"/api/tome-sync/upload/{book_id}", headers=headers, params={
        "filename": filename, "size": len(data) if size is None else size, "ko_md5": _md5(dirs, data)})
    assert r.status_code == 200, r.text
    return r.json()


def _send(client, headers, book_id, data, filename=NAME, **params):
    return client.post(f"/api/tome-sync/upload/{book_id}", headers=headers,
                       params={"filename": filename, **params}, content=data)


def _on_disk(dirs) -> list[str]:
    return sorted(str(p.relative_to(dirs)) for d in ("library", "covers") for p in (dirs / d).rglob("*"))


def _untouched(db, dirs, book_id) -> None:
    """The entry is what it was and nothing is left on disk."""
    db.expire_all()
    book = db.get(Book, book_id)
    assert (book.status, book.files, book.content_hash, book.cover_path) == (BOOK_NO_FILE, [], None, None)
    assert db.query(BookFile).count() == 0 and db.query(KoHash).count() == 0
    assert db.query(AuditLog).filter(AuditLog.action == "books.uploaded").count() == 0
    assert _on_disk(dirs) == []


# ── the entry becomes a library book ─────────────────────────────────────────

def test_the_entry_becomes_a_library_book_with_the_same_id(client, db, dirs, kindle):
    user, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    db.add(Wish(user_id=user.id, title="Marrow Tide", author="Ines Calder", status="open"))
    db.commit()

    asked = _ask(client, dirs, headers, book_id, data)
    assert asked == {"book_id": book_id, "can_upload": True, "in_library": False, "shared": False,
                     "reason": None, "message": None, "limit_bytes": settings.max_upload_mb * 1024 * 1024}
    r = _send(client, headers, book_id, data)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "book_id": book_id, "result": "uploaded"}

    db.expire_all()
    book = db.get(Book, book_id)
    sha = hashlib.sha256(data).hexdigest()
    assert (book.status, book.added_by, book.content_hash) == (BOOK_ACTIVE, user.id, sha)
    [row] = book.files
    path = dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub"   # the layout of a web upload
    assert (row.file_path, row.format, row.file_size, row.content_hash, row.external) == (
        str(path.resolve()), "epub", len(data), sha, False)
    assert path.read_bytes() == data
    # What the entry lacked comes from the file.
    assert (book.publisher, book.year, book.language, book.description) == (
        "Saltmarsh Press", 2019, "en", "A harbour town counts its drowned.")
    assert book.word_count and book.cover_color and (dirs / "covers" / book.cover_path).is_file()
    assert [t.tag for t in db.query(BookTag).filter_by(book_id=book_id)] == ["Sea Stories"]
    assert [c.title for c in db.query(BookChapter).filter_by(book_id=book_id).order_by(BookChapter.idx)] == [
        "Low Water", "High Water"]
    assert db.query(KoHash).filter_by(book_id=book_id).one().ko_partial_md5 == _md5(dirs, data)
    assert search_book_ids(db, "Marrow") == {book_id} == search_book_ids(db, "drowned")
    assert json.loads(db.query(Wish).one().suggested_book_ids) == [book_id]
    entry = db.query(AuditLog).filter(AuditLog.action == "books.uploaded").one()
    assert (entry.user_id, entry.resource_id) == (user.id, book_id)
    assert json.loads(entry.details) == {"format": "epub", "source": "reader"}
    assert _on_disk(dirs) == [f"covers/{book.cover_path}", "library/Ines Calder",
                              "library/Ines Calder/Marrow Tide (2019).epub"]


def test_the_entrys_reading_is_untouched_and_goes_on(client, db, dirs, kindle):
    user, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    r = client.put(f"/api/tome-sync/position/{book_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.31, "device": "Kindle"})
    assert r.json()["no_file"] is True
    now = int(time.time())
    assert client.post("/api/tome-sync/session", headers=headers, json={
        "book_id": book_id, "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 1200)),
        "ended_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 300)), "duration_seconds": 900,
        "progress_start": 0.2, "progress_end": 0.31, "pages_turned": 30, "device": "Kindle",
        "session_uuid": "s1"}).status_code == 201
    assert client.post(f"/api/tome-sync/annotations/{book_id}/sync", headers=headers, json={
        "upserts": [{"anchor": XP, "highlighted_text": "its own ledger", "datetime": "2026-12-01 10:00:00"}],
        "deletes": []}).status_code == 200
    assert client.put(f"/api/tome-sync/rating/{book_id}", headers=headers, json={"rating": 4}).status_code == 200

    def reading():
        db.expire_all()
        s, p = db.query(ReadingSession).one(), db.query(TomeSyncPosition).one()
        a, st = db.query(Annotation).one(), db.query(UserBookStatus).one()
        link = db.query(KOSyncDocumentMap).one()
        return (s.id, s.book_id, s.duration_seconds, p.id, p.book_id, p.percentage, p.progress, a.id, a.book_id,
                a.highlighted_text, st.id, st.book_id, st.status, st.rating, st.progress_pct, link.book_id)

    before = reading()
    assert _send(client, headers, book_id, data).status_code == 200
    assert reading() == before

    r = client.put(f"/api/tome-sync/position/{book_id}", headers=headers,
                   json={"progress": XP, "percentage": 0.4, "device": "Kindle"})
    assert r.status_code == 200 and r.json()["book_id"] == book_id and r.json()["no_file"] is False
    assert client.get(f"/api/tome-sync/position/{book_id}", headers=headers).json()["no_file"] is False
    r = client.get("/api/tome-sync/resolve", headers=headers, params={"filename": NAME, "ko_md5": _md5(dirs, data)})
    assert r.json() == {"book_id": book_id, "method": "ko_hash"}


def test_what_the_user_corrected_on_the_entry_is_kept(client, db, dirs, kindle):
    _user_, headers = kindle
    data = _epub(title="marrow tide (retail)", author="CALDER, INES", extra=(
        '<meta name="calibre:series" content="Harbour Books"/><meta name="calibre:series_index" content="7"/>'))
    book_id = _entry(client, dirs, headers, data)
    book = db.get(Book, book_id)
    book.title, book.author, book.series, book.series_index = "Marrow Tide", "Ines Calder", "Saltwater", 2
    book.publisher, book.cover_path = "Own Press", "mine.jpg"
    db.add(BookTag(book_id=book_id, tag="Mine", source="user"))
    db.commit()

    assert _send(client, headers, book_id, data).status_code == 200
    db.expire_all()
    book = db.get(Book, book_id)
    assert (book.title, book.author, book.series, book.series_index, book.publisher, book.cover_path) == (
        "Marrow Tide", "Ines Calder", "Saltwater", 2, "Own Press", "mine.jpg")
    assert book.year == 2019 and [t.tag for t in book.tags] == ["Mine"]
    assert book.files[0].file_path.endswith("/library/Saltwater/Marrow Tide v02.epub")
    assert list((dirs / "covers").iterdir()) == []


def test_series_and_volume_come_from_the_file_when_the_entry_has_none(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub(extra='<meta name="calibre:series" content="Saltwater"/>'
                       '<meta name="calibre:series_index" content="3"/>')
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data).status_code == 200
    db.expire_all()
    book = db.get(Book, book_id)
    assert (book.series, book.series_index) == ("Saltwater", 3)


def test_a_name_in_use_is_never_overwritten(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    there = dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub"
    there.parent.mkdir()
    there.write_bytes(b"someone else's file")
    assert _send(client, headers, book_id, data).status_code == 200
    db.expire_all()
    assert there.read_bytes() == b"someone else's file"
    assert db.get(Book, book_id).files[0].filename == "Marrow Tide (2019) (2).epub"


def _other_books_row(db, dirs) -> int:
    """Another book has this very path, its file is gone (a drive that is not
    mounted, a file deleted by hand)."""
    other = Book(title="Other", status="active")
    db.add(other)
    db.flush()
    path = dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub"
    db.add(BookFile(book_id=other.id, file_path=str(path.resolve()), format="epub", content_hash="0" * 64))
    db.commit()
    return other.id


def test_a_name_another_book_claims_is_passed_over_though_its_file_is_gone(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    other = _other_books_row(db, dirs)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Book, book_id).files[0].filename == "Marrow Tide (2019) (2).epub"
    assert [f.filename for f in db.get(Book, other).files] == ["Marrow Tide (2019).epub"]
    assert not (dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub").exists()


def test_a_long_title_gets_a_name_the_disk_takes(client, db, dirs, kindle):
    """255 bytes for one name; 120 of these characters are 360."""
    _u, headers = kindle
    for n in range(2):  # the second one needs room for its number as well
        data = _epub(author="", body=f"The tide {n} keeps its ledger. ")
        book_id = _entry(client, dirs, headers, data, filename=f"m{n}.epub",
                         metadata={"title": "潮" * 119 + "甲乙"[n], "authors": "鷗" * 120})
        r = _send(client, headers, book_id, data, filename=f"m{n}.epub")
        assert r.status_code == 200, r.text
        db.expire_all()
        rel = os.path.relpath(db.get(Book, book_id).files[0].file_path, (dirs / "library").resolve())
        assert all(len(part.encode()) <= 255 for part in rel.split("/")), rel
        folder, name = rel.split("/")
        assert set(folder) == {"鷗"} and name == "潮" * 80 + (" (2)" if n else "") + ".epub"


def test_it_enters_the_library_on_the_day_of_the_upload(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    db.get(Book, book_id).added_at = datetime(2020, 1, 1)
    db.commit()
    before = datetime.utcnow()
    assert _send(client, headers, book_id, data).status_code == 200
    db.expire_all()
    assert before <= db.get(Book, book_id).added_at <= datetime.utcnow()


# ── a library folder on another disk ─────────────────────────────────────────

@pytest.fixture()
def other_disk(monkeypatch):
    """The author's folder is a mount of its own: nothing can be linked or
    renamed into it from outside."""
    crossed = []

    def on_one_disk_only(real):
        def call(src, dst, **kw):
            if os.path.dirname(str(src)) != os.path.dirname(str(dst)):
                crossed.append(str(dst))
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(src, dst, **kw)
        return call

    monkeypatch.setattr(os, "link", on_one_disk_only(os.link))
    monkeypatch.setattr(os, "replace", on_one_disk_only(os.replace))
    return crossed


def test_a_folder_on_another_disk_gets_the_file(client, db, dirs, kindle, other_disk):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 200, r.text
    db.expire_all()
    book = db.get(Book, book_id)
    path = dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub"
    assert book.files[0].file_path == str(path.resolve()) and path.read_bytes() == data
    assert other_disk and _on_disk(dirs) == [f"covers/{book.cover_path}", "library/Ines Calder",
                                             "library/Ines Calder/Marrow Tide (2019).epub"]


def test_an_old_leftover_on_another_disk_goes_too_and_a_running_one_stays(client, db, dirs, kindle, other_disk):
    _u, headers = kindle
    folder = dirs / "library" / "Ines Calder"
    folder.mkdir()
    old, running = (folder / f".tome-upload-{n}.part" for n in ("old", "new"))
    for p in (old, running):
        p.write_bytes(b"half")
    os.utime(old, (time.time() - 2 * 86400,) * 2)
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data).status_code == 200
    assert not old.exists() and running.exists()


@pytest.mark.parametrize("breaks", ["copying", "naming", "afterwards"])
def test_a_failure_on_another_disk_leaves_nothing_on_either(client, db, dirs, kindle, other_disk, monkeypatch, breaks):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)

    def fail(*_a, **_k):
        raise OSError(errno.ENOSPC, "No space left on device")

    where = {"copying": "backend.services.reader_upload.shutil.copyfileobj",
             "naming": "backend.services.reader_upload.place_new",
             "afterwards": "backend.services.fts.index_book"}[breaks]
    monkeypatch.setattr(where, fail)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 507, r.text
    _untouched(db, dirs, book_id)


# ── a share that lets Tome create files, but not delete them ─────────────────

@pytest.fixture()
def no_deleting(dirs, monkeypatch):
    real_unlink, real_replace = pathlib.Path.unlink, os.replace

    def unlink(self, *a, **k):
        if dirs / "library" in self.parents:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_unlink(self, *a, **k)

    def replace(src, dst, **k):
        if str(src).startswith(str(dirs / "library")):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_replace(src, dst, **k)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    monkeypatch.setattr(os, "replace", replace)


def _no_links(monkeypatch, says=errno.ENOTSUP):
    def link(*_a, **_k):
        raise OSError(says, "Operation not supported")
    monkeypatch.setattr(os, "link", link)


@pytest.mark.parametrize("disk", ["same", "other", "no links"])
def test_a_temp_file_that_cannot_be_removed_does_not_stop_the_upload(
        client, db, dirs, kindle, request, monkeypatch, caplog, disk):
    user, headers = kindle
    if disk == "other":
        request.getfixturevalue("other_disk")
    elif disk == "no links":
        _no_links(monkeypatch)
    request.getfixturevalue("no_deleting")
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 200 and r.json() == {"ok": True, "book_id": book_id, "result": "uploaded"}, r.text
    db.expire_all()
    book = db.get(Book, book_id)
    path = dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub"
    assert (book.status, [f.file_path for f in book.files]) == (BOOK_ACTIVE, [str(path.resolve())])
    assert path.read_bytes() == data
    # What stays is hidden from a scan, and the log says so.
    left = {p.name for p in (dirs / "library").rglob("*") if p.is_file()} - {path.name}
    assert left and all(n.startswith(".tome-upload-") and n.endswith(".part") for n in left)
    assert "could not remove" in caplog.text
    # The web upload works there too.
    web = client.post("/api/books/upload", headers=_web(user), files={"file": ("Web.epub", _epub(title="Low Water"))})
    assert web.status_code == 201


def test_a_copy_to_the_final_name_never_replaces_a_file_and_leaves_no_half(tmp_path, monkeypatch):
    """The way it goes where nothing can be linked or renamed."""
    _no_links(monkeypatch)
    real = calibre_import._copy_new
    tmp, dest = tmp_path / ".t.part", tmp_path / "a.epub"
    tmp.write_bytes(b"mine")

    def replace(*_a):
        raise PermissionError(errno.EACCES, "Permission denied")

    def late(src, to):              # another file takes the name in between
        if to == dest and not dest.exists():
            dest.write_bytes(b"theirs")
        real(src, to)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(calibre_import, "_copy_new", late)
    assert calibre_import.place_new(tmp, dest) == tmp_path / "a (2).epub"
    assert dest.read_bytes() == b"theirs" and (tmp_path / "a (2).epub").read_bytes() == b"mine" and not tmp.exists()

    def full(*_a):
        raise OSError(errno.ENOSPC, "No space left on device")

    tmp.write_bytes(b"mine")
    monkeypatch.setattr(calibre_import.shutil, "copyfileobj", full)
    with pytest.raises(OSError, match="No space"):
        calibre_import.place_new(tmp, tmp_path / "b.epub")
    assert not (tmp_path / "b.epub").exists() and tmp.exists()


def test_a_path_from_the_reader_decides_nothing_but_the_extension(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    r = _send(client, headers, book_id, data, filename="../../../../etc/..\\x/evil name.EPUB")
    assert r.status_code == 200, r.text
    db.expire_all()
    [row] = db.get(Book, book_id).files
    assert row.format == "epub" and row.filename == "Marrow Tide (2019).epub"
    assert not any("evil" in p for p in _on_disk(dirs))


def test_the_book_can_be_downloaded_and_read_in_the_web(client, db, dirs, kindle):
    user, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data).status_code == 200
    web = _web(user)
    detail = client.get(f"/api/books/{book_id}", headers=web).json()
    assert detail["status"] == BOOK_ACTIVE
    file_id = detail["files"][0]["id"]
    r = client.get(f"/api/books/{book_id}/download/{file_id}", headers=web)
    assert r.status_code == 200 and zipfile.is_zipfile(io.BytesIO(r.content))
    r = client.get(f"/api/tome-sync/download/{book_id}/{file_id}", headers=headers)
    assert r.status_code == 200 and zipfile.is_zipfile(io.BytesIO(r.content))
    # Where library books are listed, and no longer as a book without a file.
    listed = client.get("/api/books", headers=web).json()
    assert book_id in [b["id"] for b in (listed["items"] if isinstance(listed, dict) else listed)]
    assert client.get("/api/books/ids?include_no_file=true&missing=file", headers=web).json()["ids"] == []


def test_only_the_uploader_sees_it_until_it_is_filed_into_a_library(client, db, dirs, kindle):
    _u, headers = kindle
    other = _user(db, "other")
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert client.get(f"/api/books/{book_id}", headers=_web(other)).status_code == 404
    assert _send(client, headers, book_id, data).status_code == 200
    assert client.get(f"/api/books/{book_id}", headers=_web(other)).status_code == 404
    db.expire_all()
    library = Library(name="Shared", is_public=True)
    db.add(library)
    book = db.get(Book, book_id)
    book.libraries.append(library)
    db.commit()
    assert client.get(f"/api/books/{book_id}", headers=_web(other)).status_code == 200


def _comic(manga=False) -> bytes:
    page = io.BytesIO()
    Image.new("RGB", (60, 90), (200, 40, 40)).save(page, "PNG")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("001.png", page.getvalue())
        zf.writestr("002.png", page.getvalue())
        if manga:
            zf.writestr("ComicInfo.xml", "<ComicInfo><Manga>YesAndRightToLeft</Manga></ComicInfo>")
    return out.getvalue()


def _comic_type(db, public=None, slug="comic") -> BookType:
    """The type of a CBZ; ``public``: its library exists and is that."""
    label = {"comic": "Comics", "manga": "Manga"}[slug]
    comic = db.query(BookType).filter(BookType.slug == slug).first()
    if comic is None:
        comic = BookType(slug=slug, label=label, icon="Layers", color="orange", sort_order=2, folder=label)
        db.add(comic)
    comic.folder = label
    if public is not None:
        library = Library(name=label, is_public=public)
        db.add(library)
        db.flush()
        comic.library_id = library.id
    db.commit()
    return comic


def test_a_comic_gets_its_type_like_a_web_upload(client, db, dirs, kindle):
    _u, headers = kindle
    data = _comic()
    _comic_type(db)
    book_id = _entry(client, dirs, headers, data, filename="Gull Patrol.cbz", metadata={"title": "Gull Patrol"})
    assert _send(client, headers, book_id, data, filename="Gull Patrol.cbz").status_code == 200
    db.expire_all()
    book = db.get(Book, book_id)
    assert book.book_type.slug == "comic" and book.page_count == 2
    assert [lib.id for lib in book.libraries] == [book.book_type.library_id]
    assert "/library/Comics/" in book.files[0].file_path


@pytest.mark.parametrize("role,comic,public,shared", [
    ("member", False, None, False),
    ("admin", False, None, True),      # an admin's book in no library is everyone's
    ("member", True, None, True),      # the type's library is made with its first book, public
    ("member", True, True, True),
    ("member", True, False, False),
    ("admin", True, False, False),     # in a closed library the uploader's role changes nothing
])
def test_the_question_says_when_everyone_will_see_it(client, db, dirs, role, comic, public, shared):
    """Compared with what another account really sees afterwards."""
    user, other = _user(db, role=role), _user(db, "other", role="guest")
    headers = _key(db, user)
    _comic_type(db, public)
    _comic_type(db, False, slug="manga")
    data, filename = (_comic(), "Gull Patrol.cbz") if comic else (_epub(), NAME)
    book_id = _entry(client, dirs, headers, data, filename=filename)
    assert client.get(f"/api/books/{book_id}", headers=_web(other)).status_code == 404
    asked = _ask(client, dirs, headers, book_id, data, filename=filename)
    assert (asked["can_upload"], asked["shared"]) == (True, shared)
    assert _send(client, headers, book_id, data, filename=filename).status_code == 200
    assert client.get(f"/api/books/{book_id}", headers=_web(other)).status_code == (200 if shared else 404)


@pytest.mark.parametrize("comics,mangas,is_manga,says,seen", [
    (False, True, True, True, True),
    (False, True, False, True, False),      # said for nothing: the file is not known yet
    (True, False, True, True, False),
    (True, False, False, True, True),
    (False, None, True, True, True),        # the manga library is made with its first book, public
    (False, False, True, False, False),
    (False, False, False, False, False),
])
@pytest.mark.parametrize("role", ["member", "admin"])
def test_a_comic_that_may_be_manga_is_never_shared_without_a_word(
        client, db, dirs, role, comics, mangas, is_manga, says, seen):
    """The file decides which of the two libraries it goes to, and the
    question comes before the file."""
    user, other = _user(db, role=role), _user(db, "other", role="guest")
    headers = _key(db, user)
    _comic_type(db, comics)
    _comic_type(db, mangas, slug="manga")
    data, filename = _comic(manga=is_manga), "Gull Patrol.cbz"
    book_id = _entry(client, dirs, headers, data, filename=filename)
    for name in (filename, "Gull Patrol.cbr"):
        assert _ask(client, dirs, headers, book_id, data, filename=name)["shared"] is says
    assert _send(client, headers, book_id, data, filename=filename).status_code == 200
    db.expire_all()
    assert db.get(Book, book_id).book_type.slug == ("manga" if is_manga else "comic")
    assert client.get(f"/api/books/{book_id}", headers=_web(other)).status_code == (200 if seen else 404)
    assert says or not seen


def test_a_comic_under_the_other_ones_name_is_taken_like_from_the_web(client, db, dirs, kindle):
    user, headers = kindle
    _comic_type(db)
    rar = b"Rar!\x1a\x07\x01\x00" + b"z" * 4000
    for filename, data in (("Gull One.cbz", rar), ("Gull Two.cbr", _comic())):
        book_id = _entry(client, dirs, headers, data, filename=filename, metadata={"title": filename[:-4]})
        r = _send(client, headers, book_id, data, filename=filename)
        assert r.status_code == 200, r.text
        web = client.post("/api/books/upload", headers=_web(user), files={"file": (filename, data + b"!")})
        assert web.status_code == 201, web.text


# ── Tome has the file already ────────────────────────────────────────────────

def test_uploading_twice_is_answered_without_a_second_copy(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data).status_code == 200
    before = _on_disk(dirs)
    asked = _ask(client, dirs, headers, book_id, data)
    assert (asked["in_library"], asked["can_upload"], asked["book_id"]) == (True, False, book_id)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 200 and r.json() == {"ok": True, "book_id": book_id, "result": "already"}
    db.expire_all()
    assert _on_disk(dirs) == before and db.query(BookFile).count() == 1


def test_a_library_book_with_a_file_takes_no_other_one(client, db, dirs, kindle):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data).status_code == 200
    before = _on_disk(dirs)
    other = _epub(body="Another edition. ")
    asked = _ask(client, dirs, headers, book_id, other)
    assert (asked["can_upload"], asked["in_library"], asked["reason"]) == (False, False, "has_file")
    r = _send(client, headers, book_id, other)
    assert r.status_code == 409 and "already has a file" in r.json()["detail"]
    assert _on_disk(dirs) == before


def test_that_is_said_before_the_bytes_when_the_reader_names_its_file(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data, ko_md5=_md5(dirs, data)).status_code == 200
    received = []
    real = reader_upload.receive

    async def receive(chunks):
        received.append(1)
        return await real(chunks)

    monkeypatch.setattr(reader_upload, "receive", receive)
    other = _epub(body="Another edition. ")
    r = _send(client, headers, book_id, other, ko_md5=_md5(dirs, other))
    assert r.status_code == 409 and "already has a file" in r.json()["detail"] and received == []
    # The same file, and a reader that does not name it: as before.
    r = _send(client, headers, book_id, data, ko_md5=_md5(dirs, data).upper())
    assert r.json()["result"] == "already" and received == [1]
    assert _send(client, headers, book_id, other).status_code == 409 and received == [1, 1]


def _in_library(db, dirs, owner, data, public=True, content_id=True) -> Book:
    path = dirs / "library" / f"held-{owner.id}-{public}.epub"
    path.write_bytes(data)
    book = Book(title="Marrow Tide, Collected", author="I. Calder", status="active", added_by=owner.id,
                content_hash=hashlib.sha256(data).hexdigest())
    book.libraries.append(Library(name=f"L{owner.id}", is_public=public, owner_id=owner.id))
    db.add(book)
    db.flush()
    db.add(BookFile(book_id=book.id, file_path=str(path), format="epub", file_size=len(data),
                    content_hash=hashlib.sha256(data).hexdigest()))
    db.flush()
    if content_id:
        record_ko_hash(db, book.id, ko_partial_md5(path), "raw")
    db.commit()
    return book


def test_a_library_book_with_this_file_takes_the_entry_over_before_a_byte_is_sent(client, db, dirs, kindle):
    user, headers = kindle
    owner = _user(db, "owner")
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    client.put(f"/api/tome-sync/position/{book_id}", headers=headers, json={"progress": XP, "percentage": 0.3})
    # A second document on the entry (the same book on another reader) must
    # not hold it back.
    db.add(KOSyncDocumentMap(tome_user_id=user.id, document="ee" * 16, book_id=book_id))
    held = _in_library(db, dirs, owner, data)
    asked = _ask(client, dirs, headers, book_id, data)
    assert (asked["in_library"], asked["can_upload"], asked["book_id"]) == (True, False, held.id)
    db.expire_all()
    assert db.get(Book, book_id) is None
    assert db.query(TomeSyncPosition).one().book_id == held.id
    assert {m.book_id for m in db.query(KOSyncDocumentMap)} == {held.id}


def test_a_library_book_found_by_its_full_hash_takes_the_uploaded_entry_over(client, db, dirs, kindle):
    _u, headers = kindle
    owner = _user(db, "owner")
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    held = _in_library(db, dirs, owner, data, content_id=False)
    before = _on_disk(dirs)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 200 and r.json() == {"ok": True, "book_id": held.id, "result": "in_library"}
    db.expire_all()
    assert db.get(Book, book_id) is None and _on_disk(dirs) == before
    # The reader still names the old id: answered on the library book.
    again = _send(client, headers, book_id, data)
    assert again.json() == {"ok": True, "book_id": held.id, "result": "already"}


def test_a_copy_the_user_cannot_see_changes_nothing_and_is_not_mentioned(client, db, dirs, kindle):
    _u, headers = kindle
    owner = _user(db, "owner")
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    held = _in_library(db, dirs, owner, data, public=False)
    assert _ask(client, dirs, headers, book_id, data)["can_upload"] is True
    r = _send(client, headers, book_id, data)
    assert r.json() == {"ok": True, "book_id": book_id, "result": "uploaded"}
    db.expire_all()
    assert len(db.get(Book, held.id).files) == 1 and len(db.get(Book, book_id).files) == 1


# ── refused, and the entry stays as it was ───────────────────────────────────

def test_another_file_is_refused(client, db, dirs, kindle):
    _u, headers = kindle
    book_id = _entry(client, dirs, headers, _epub())
    other = _epub(body="Another edition. ")
    assert _ask(client, dirs, headers, book_id, other)["reason"] == "other_file"
    r = _send(client, headers, book_id, other)
    assert r.status_code == 409 and "another copy" in r.json()["detail"]
    _untouched(db, dirs, book_id)


@pytest.mark.parametrize("another_copy", [False, True])
def test_a_book_known_by_its_file_name_only_is_told_apart_from_another_copy(client, db, dirs, kindle, another_copy):
    user, headers = kindle
    data = _epub()
    book = Book(title="Marrow Tide", status=BOOK_NO_FILE, added_by=user.id)
    db.add(book)
    db.flush()
    documents = [hashlib.md5(NAME.encode()).hexdigest(), hashlib.md5(b"Old Name.epub").hexdigest()]
    # The reader has told the name behind the second one.
    db.add(KOSyncDocumentMeta(user_id=user.id, document=documents[1], filename="/books/Old Name.epub"))
    if another_copy:
        documents.append("ab" * 16)
    for document in documents:
        db.add(KOSyncDocumentMap(tome_user_id=user.id, document=document, book_id=book.id))
    db.commit()
    r = client.get("/api/tome-sync/resolve", headers=headers, params={"filename": NAME, "ko_md5": _md5(dirs, data)})
    assert r.json() == {"book_id": book.id, "method": "kosync_document", "no_file": True}

    reason, says = ("other_file", "another copy") if another_copy else ("name_only", "only by its file name")
    asked = _ask(client, dirs, headers, book.id, data)
    assert (asked["can_upload"], asked["reason"]) == (False, reason) and says in asked["message"]
    r = _send(client, headers, book.id, data)
    assert r.status_code == 409 and says in r.json()["detail"]
    _untouched(db, dirs, book.id)


def test_too_large_is_refused_with_the_limit(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    asked = _ask(client, dirs, headers, book_id, data, size=2 * 1024 * 1024)
    assert (asked["can_upload"], asked["reason"], asked["limit_bytes"]) == (False, "too_large", 1024 * 1024)
    assert "(1 MB)" in asked["message"]
    r = _send(client, headers, book_id, data + b"\0" * (2 * 1024 * 1024))
    assert r.status_code == 413 and "(1 MB)" in r.json()["detail"]

    def chunks():  # no Content-Length to go by
        for _ in range(4):
            yield b"x" * (512 * 1024)

    assert _send(client, headers, book_id, chunks()).status_code == 413
    _untouched(db, dirs, book_id)


def test_the_limit_holds_while_the_body_is_read(dirs, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    taken = []

    async def chunks():
        for i in range(100):
            taken.append(i)
            yield b"x" * (256 * 1024)

    with pytest.raises(reader_upload.UploadRefused) as e:
        asyncio.run(reader_upload.receive(chunks()))
    assert e.value.status == 413 and len(taken) == 5
    assert _on_disk(dirs) == []


def test_the_body_is_written_as_it_arrives(dirs):
    """A large file never sits in memory: by the time the last piece comes,
    all but the last MB is on disk."""
    seen = []

    async def chunks():
        for _ in range(64):
            seen.append(sum(p.stat().st_size for p in (dirs / "library").glob(".tome-upload-*.part")))
            yield b"y" * (256 * 1024)

    received = asyncio.run(reader_upload.receive(chunks()))
    assert received.size == 16 * 1024 * 1024 and seen[-1] >= 14 * 1024 * 1024
    assert received.sha256 == hashlib.sha256(b"y" * received.size).hexdigest()
    received.discard()
    assert _on_disk(dirs) == []


@pytest.mark.parametrize("filename,data,says", [
    ("Marrow Tide.fb2", b"<FictionBook/>", "cannot store .fb2"),
    ("Marrow Tide", b"anything", "without an extension"),
    ("Marrow Tide.epub", b"this is no zip file at all" * 20, "not a valid EPUB"),
    ("Marrow Tide.pdf", b"PK\x03\x04 not a pdf" * 20, "not a valid PDF"),
    ("Marrow Tide.cbz", b"%PDF-1.4 not a comic" * 20, "not a valid CBZ"),
    ("Marrow Tide.mobi", b"%PDF-1.4 not a mobi" * 20, "not a valid MOBI"),
])
def test_a_wrong_format_is_refused(client, db, dirs, kindle, filename, data, says):
    _u, headers = kindle
    book_id = _entry(client, dirs, headers, data, filename=filename)
    r = _send(client, headers, book_id, data, filename=filename)
    assert r.status_code == 415 and says in r.json()["detail"], r.text
    if "cannot" in says or "extension" in says:
        assert _ask(client, dirs, headers, book_id, data, filename=filename)["reason"] == "format"
    _untouched(db, dirs, book_id)


def test_an_empty_body_is_refused(client, db, dirs, kindle):
    _u, headers = kindle
    book_id = _entry(client, dirs, headers, _epub())
    assert _send(client, headers, book_id, b"").status_code == 400
    _untouched(db, dirs, book_id)


def test_a_disk_error_while_receiving_changes_nothing(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)

    class Full(io.FileIO):
        def write(self, _data):
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(reader_upload, "open", lambda p, mode: Full(str(p), "xb"), raising=False)
    r = _send(client, headers, book_id, data)
    assert r.status_code == 507 and "free space" in r.json()["detail"]
    _untouched(db, dirs, book_id)


def test_a_disk_error_while_placing_changes_nothing(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)

    def fail(*_a):
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as m:
        m.setattr(reader_upload, "place_new", fail)
        r = _send(client, headers, book_id, data)
    assert r.status_code == 500 and "could not store" in r.json()["detail"]
    _untouched(db, dirs, book_id)
    # Nothing in the way of another try.
    assert _send(client, headers, book_id, data).json()["result"] == "uploaded"


def test_an_error_after_the_file_was_placed_takes_it_back(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)

    def fail(*_a, **_k):
        raise RuntimeError("index broken")

    monkeypatch.setattr("backend.services.fts.index_book", fail)
    with pytest.raises(RuntimeError, match="index broken"):
        _send(client, headers, book_id, data)
    _untouched(db, dirs, book_id)


@pytest.mark.parametrize("scanned", [True, False])
def test_a_file_a_scan_made_a_book_of_stays_when_the_upload_fails(client, db, dirs, kindle, monkeypatch, scanned):
    """A library scan can find the placed file just before it is taken back."""
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    path = dirs / "library" / "Ines Calder" / "Marrow Tide (2019).epub"
    real = reader_upload._Created.undo

    def undo(self, keep=None):
        assert path.is_file()
        if scanned:
            found = Book(title="Found by the scan", status="active")
            db.add(found)
            db.flush()
            db.add(BookFile(book_id=found.id, file_path=str(path.resolve()), format="epub"))
            db.flush()
        real(self, keep)

    def fail(*_a, **_k):
        raise RuntimeError("index broken")

    monkeypatch.setattr(reader_upload._Created, "undo", undo)
    monkeypatch.setattr("backend.services.fts.index_book", fail)
    with pytest.raises(RuntimeError, match="index broken"):
        _send(client, headers, book_id, data)
    if not scanned:
        return _untouched(db, dirs, book_id)
    db.expire_all()
    assert path.read_bytes() == data and db.query(BookFile).one().book.title == "Found by the scan"
    assert (db.get(Book, book_id).status, db.get(Book, book_id).files) == (BOOK_NO_FILE, [])


@pytest.mark.parametrize("fails", [False, True])
def test_another_books_cover_of_the_same_name_is_left_alone(client, db, dirs, kindle, monkeypatch, fails):
    """Covers are named after the file's hash; a book this user cannot see can
    have the same file."""
    _u, headers = kindle
    data = _epub()
    sha = hashlib.sha256(data).hexdigest()
    theirs = dirs / "covers" / f"{sha[:16]}.jpg"
    theirs.write_bytes(b"their cover")
    held = _in_library(db, dirs, _user(db, "owner"), data, public=False)
    held.cover_path = theirs.name
    db.commit()
    book_id = _entry(client, dirs, headers, data)
    if fails:
        def fail(*_a, **_k):
            raise RuntimeError("index broken")
        monkeypatch.setattr("backend.services.fts.index_book", fail)
        with pytest.raises(RuntimeError, match="index broken"):
            _send(client, headers, book_id, data)
    else:
        assert _send(client, headers, book_id, data).status_code == 200
    db.expire_all()
    own = db.get(Book, book_id).cover_path
    assert own == (None if fails else f"{sha[:16]}-{book_id}.jpg")
    assert theirs.read_bytes() == b"their cover" and db.get(Book, held.id).cover_path == theirs.name
    assert sorted(p.name for p in (dirs / "covers").iterdir()) == sorted({theirs.name, own or theirs.name})
    if own:
        assert Image.open(dirs / "covers" / own).size == (300, 450)


# ── on disk, for good ────────────────────────────────────────────────────────

@pytest.fixture()
def synced(monkeypatch):
    """Sizes of the files that were forced to disk, as they were then."""
    sizes, real = [], os.fsync

    def fsync(fd):
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode):
            sizes.append(info.st_size)
        return real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    return sizes


def test_the_received_file_is_forced_to_disk_before_it_is_placed(client, db, dirs, kindle, monkeypatch, synced):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    real, before = reader_upload.place_new, []

    def place_new(*a):
        before.extend(synced)
        return real(*a)

    monkeypatch.setattr(reader_upload, "place_new", place_new)
    assert _send(client, headers, book_id, data).status_code == 200
    assert before == [len(data)] == synced


def test_a_large_file_is_forced_to_disk_once(dirs, synced):
    piece = b"y" * (64 * 1024)

    async def chunks():
        for _ in range(960):
            yield piece
        yield b"the end"          # so little that it would wait in a buffer

    started = time.monotonic()
    received = asyncio.run(reader_upload.receive(chunks()))
    assert synced == [received.size] == [60 * 1024 * 1024 + 7]
    assert time.monotonic() - started < 20
    received.discard()


# ── two readers, one entry ───────────────────────────────────────────────────
# With a database file and a connection for each request, as on a server.

@pytest.fixture()
def server(dirs):
    from backend.main import create_app

    engine = create_engine(f"sqlite:///{dirs / 'own.db'}", poolclass=NullPool,
                           connect_args={"check_same_thread": False})
    connections = set()

    @event.listens_for(engine, "connect")
    def _connect(connection, _record):
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")

    event.listen(engine, "checkout", lambda c, _r, _p: connections.add(id(c)))
    event.listen(engine, "checkin", lambda c, _r: connections.discard(id(c)))
    Base.metadata.create_all(engine)
    init_fts(engine)

    def own_db():
        with Session(engine, autoflush=False) as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_db] = own_db

    class Server:
        def __init__(self):
            self.engine, self.connections = engine, connections
            with Session(engine) as db:
                user = _user(db)
                self.user_id, self.headers = user.id, _key(db, user)
                db.commit()

        def client(self):
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tome.example",
                                     headers=self.headers, timeout=30)

        async def entry(self, c, data, filename=NAME) -> int:
            r = await c.post("/api/tome-sync/resolve", json={
                "filename": filename, "ko_md5": _md5(dirs, data),
                "metadata": {"title": "Marrow Tide", "authors": "Ines Calder"}})
            assert r.status_code == 200, r.text
            return r.json()["book_id"]

    yield Server()
    engine.dispose()


def _one_file(server, dirs, data) -> None:
    with Session(server.engine) as db:
        [row] = db.query(BookFile).all()
        assert row.book.status == BOOK_ACTIVE and pathlib.Path(row.file_path).read_bytes() == data
        assert db.query(AuditLog).filter(AuditLog.action == "books.uploaded").count() == 1
    assert [p.name for p in (dirs / "library").rglob("*") if p.is_file()] == ["Marrow Tide (2019).epub"]


def _slow_extract(monkeypatch):
    """Reading the file takes long enough for the other upload to catch up."""
    real = reader_upload.extract_metadata

    def extract(*a, **k):
        time.sleep(0.4)
        return real(*a, **k)

    monkeypatch.setattr(reader_upload, "extract_metadata", extract)


def test_two_uploads_at_once_make_one_book_and_both_are_told_so(server, dirs, monkeypatch):
    data = _epub()
    _slow_extract(monkeypatch)

    async def go():
        async with server.client() as c:
            book_id = await server.entry(c, data)
            return book_id, await asyncio.gather(*(
                c.post(f"/api/tome-sync/upload/{book_id}", params={"filename": NAME}, content=data) for _ in range(2)))

    book_id, answers = asyncio.run(go())
    assert [r.status_code for r in answers] == [200, 200], [r.text for r in answers]
    assert {r.json()["book_id"] for r in answers} == {book_id}
    assert sorted(r.json()["result"] for r in answers) == ["already", "uploaded"]
    _one_file(server, dirs, data)


def test_an_entry_that_got_its_file_from_another_process_meanwhile_takes_no_second_one(server, dirs, monkeypatch):
    """The lock holds for one process; the database has the last word."""
    data = _epub()
    _slow_extract(monkeypatch)

    class NoLock:
        def __enter__(self): ...
        def __exit__(self, *_a): ...

    monkeypatch.setattr(reader_upload, "_finish_lock", NoLock())

    async def go():
        async with server.client() as c:
            book_id = await server.entry(c, data)
            return await asyncio.gather(*(
                c.post(f"/api/tome-sync/upload/{book_id}", params={"filename": NAME}, content=data) for _ in range(2)))

    answers = sorted(asyncio.run(go()), key=lambda r: r.status_code)
    assert [r.status_code for r in answers] == [200, 409], [r.text for r in answers]
    assert "already has a file" in answers[1].json()["detail"]
    _one_file(server, dirs, data)


@pytest.mark.parametrize("breaks", ["a constraint", "locked"])
def test_a_database_error_after_the_commit_is_logged_and_the_upload_stands(server, dirs, monkeypatch, caplog, breaks):
    """The book is in the library by then; filing it is what failed."""
    data, name = _comic(), "Gull Patrol.cbz"
    with Session(server.engine) as db:
        _comic_type(db, True)
    real, other = book_types.assign_book_to_type_library, server.engine.connect()

    def assign(db, book, book_type):
        if breaks == "locked":
            db.execute(text("PRAGMA busy_timeout=0"))
            other.connection.driver_connection.execute("BEGIN IMMEDIATE")
        else:
            db.add(BookFile(book_id=book.id, file_path=db.query(BookFile).first().file_path, format="cbz"))
        real(db, book, book_type)

    monkeypatch.setattr(book_types, "assign_book_to_type_library", assign)

    async def go():
        async with server.client() as c:
            book_id = await server.entry(c, data, name)
            return book_id, await c.post(f"/api/tome-sync/upload/{book_id}", params={"filename": name}, content=data)

    book_id, r = asyncio.run(go())
    other.connection.driver_connection.rollback()
    other.close()
    assert r.status_code == 200 and r.json() == {"ok": True, "book_id": book_id, "result": "uploaded"}, r.text
    assert f"after-steps for book {book_id}" in caplog.text
    assert ("database is locked" if breaks == "locked" else "UNIQUE constraint") in caplog.text
    with Session(server.engine) as db:
        [row] = db.query(BookFile).all()
        assert (row.book_id, row.book.status) == (book_id, BOOK_ACTIVE)
        assert pathlib.Path(row.file_path).read_bytes() == data


def test_a_slow_upload_holds_nothing_of_the_database(server, dirs):
    data = _epub()
    seen = []

    async def go():
        async with server.client() as c:
            book_id = await server.entry(c, data)

            async def body():
                yield data[:1000]
                seen.append(len(server.connections))
                with server.engine.connect() as other:
                    other.execute(text("PRAGMA busy_timeout=0"))
                    other.execute(text("UPDATE books SET title = 'Marrow Tide, Corrected'"))
                    other.commit()
                yield data[1000:]

            return await c.post(f"/api/tome-sync/upload/{book_id}", params={"filename": NAME}, content=body())

    r = asyncio.run(go())
    assert r.status_code == 200, r.text
    assert seen == [0]
    with Session(server.engine) as db:
        book = db.query(Book).one()
        assert book.title == "Marrow Tide, Corrected"
        assert book.files[0].filename == "Marrow Tide, Corrected (2019).epub"


def test_a_name_taken_at_the_last_moment_fails_as_itself_and_leaves_nothing(client, db, dirs, kindle, monkeypatch):
    """Should the file end up under a name another book claims after all, the
    row is refused by the database; the file goes and that book's row stays."""
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    other = _other_books_row(db, dirs)
    real = reader_upload.place_new
    monkeypatch.setattr(reader_upload, "place_new", lambda tmp, dest, _taken: real(tmp, dest))
    with pytest.raises(IntegrityError, match="book_files.file_path"):
        _send(client, headers, book_id, data)
    db.expire_all()
    assert db.get(Book, book_id).status == BOOK_NO_FILE and _on_disk(dirs) == []
    assert [f.book_id for f in db.query(BookFile)] == [other]


def test_a_reader_that_falls_silent_is_given_up(dirs, monkeypatch):
    assert reader_upload.IDLE_TIMEOUT == 130      # the plugin's own limit is 120
    monkeypatch.setattr(reader_upload, "IDLE_TIMEOUT", 0.05)

    async def chunks():
        for _ in range(4):                        # slow is fine, longer than the limit in all
            await asyncio.sleep(0.02)
            yield b"x" * 1024 * 1024
        assert _on_disk(dirs) != []
        await asyncio.sleep(3600)

    async def go():
        await asyncio.wait_for(reader_upload.receive(chunks()), 5)

    with pytest.raises(reader_upload.UploadRefused) as e:
        asyncio.run(go())
    assert e.value.status == 408 and "nothing more arrived" in e.value.message
    assert _on_disk(dirs) == []


def test_a_reader_that_goes_away_leaves_nothing(dirs):
    async def chunks():
        yield b"x" * (3 * 1024 * 1024)
        raise ConnectionResetError("gone")

    with pytest.raises(reader_upload.UploadRefused):
        asyncio.run(reader_upload.receive(chunks()))
    assert _on_disk(dirs) == []


def test_a_read_only_library_says_so_before_the_upload(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    monkeypatch.setattr(reader_upload, "library_writable", lambda: False)
    assert _ask(client, dirs, headers, book_id, data)["reason"] == "read_only"
    assert _send(client, headers, book_id, data).status_code == 409
    _untouched(db, dirs, book_id)


def test_a_full_disk_says_so_before_the_upload(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    monkeypatch.setattr(reader_upload, "free_bytes", lambda: 100)
    assert _ask(client, dirs, headers, book_id, data)["reason"] == "no_space"
    assert _send(client, headers, book_id, data).status_code == 507
    _untouched(db, dirs, book_id)


def test_some_space_stays_free(client, db, dirs, kindle, monkeypatch):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    monkeypatch.setattr(reader_upload, "free_bytes", lambda: len(data) + 99 * 1024 * 1024)
    assert _ask(client, dirs, headers, book_id, data)["reason"] == "no_space"
    assert _send(client, headers, book_id, data).status_code == 507
    monkeypatch.setattr(reader_upload, "free_bytes", lambda: len(data) + 101 * 1024 * 1024)
    assert _ask(client, dirs, headers, book_id, data)["can_upload"] is True


def test_the_free_space_is_watched_while_the_body_arrives(dirs, monkeypatch):
    """A body without a length: nothing could be checked beforehand."""
    free = iter([500, 101, 99])
    monkeypatch.setattr(reader_upload, "free_bytes", lambda: next(free) * 1024 * 1024)
    monkeypatch.setattr(reader_upload, "_SPACE_CHECK_EVERY", 2 * 1024 * 1024)
    taken = []

    async def chunks():
        for i in range(50):
            taken.append(i)
            yield b"x" * (1024 * 1024)

    with pytest.raises(reader_upload.UploadRefused) as e:
        asyncio.run(reader_upload.receive(chunks()))
    assert e.value.reason == "no_space" and len(taken) == 6
    assert _on_disk(dirs) == []


# ── who may ──────────────────────────────────────────────────────────────────

def test_a_guest_is_refused(client, db, dirs, kindle):
    user, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    user.role = "guest"
    db.commit()
    assert _ask(client, dirs, headers, book_id, data)["reason"] == "not_allowed"
    r = _send(client, headers, book_id, data)
    assert r.status_code == 403 and "not allowed" in r.json()["detail"]
    _untouched(db, dirs, book_id)


def test_another_users_entry_is_not_there(client, db, dirs, kindle, admin_user):
    _u, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    for someone in (_user(db, "other"), admin_user[0]):
        theirs = _key(db, someone)
        r = client.get(f"/api/tome-sync/upload/{book_id}", headers=theirs,
                       params={"filename": NAME, "size": 1, "ko_md5": _md5(dirs, data)})
        assert r.status_code == 404 and r.json() == {"detail": "Book not found"}  # the plugin reads this text
        assert _send(client, theirs, book_id, data).status_code == 404
    _untouched(db, dirs, book_id)


def test_other_keys_are_refused(client, db, dirs, kindle):
    user, headers = kindle
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    for bad in (_key(db, user, kind="reader"), {"Authorization": "Bearer tk_nope"}, _web(user)):
        assert client.get(f"/api/tome-sync/upload/{book_id}", headers=bad).status_code == 401
        assert _send(client, bad, book_id, data).status_code == 401
    _untouched(db, dirs, book_id)


# ── what a crash leaves ──────────────────────────────────────────────────────

def test_an_old_leftover_goes_with_the_next_upload_and_a_running_one_stays(client, db, dirs, kindle):
    _u, headers = kindle
    old, running = (dirs / "library" / f".tome-upload-{n}.part" for n in ("old", "new"))
    for p in (old, running):
        p.write_bytes(b"half")
    os.utime(old, (time.time() - 2 * 86400,) * 2)
    data = _epub()
    book_id = _entry(client, dirs, headers, data)
    assert _send(client, headers, book_id, data).status_code == 200
    assert not old.exists() and running.exists()


# ── plugin (luajit) ──────────────────────────────────────────────────────────

def _impl() -> str:
    return _main_impl_lua("http://tome.example:8080", "tk_test", "tester")


def _parts() -> str:
    lua = _impl()
    upload = lua[lua.index("-- TOMESYNC_UPLOAD_BEGIN"):lua.index("-- TOMESYNC_UPLOAD_END")]

    def func(name):
        i = lua.index(f"function TomeSync:{name}(")
        return lua[i:lua.index("\nend\n", i) + 5]

    return "\n".join(func(n) for n in (
        "_noteNoFile", "_followMovedBook", "_putPosition", "_pullPositionAtOpen", "onCloseDocument")) + "\n" + upload


_HARNESS = r"""
local shown, calls, answers, posts = {}, {}, {}, {}
local confirm
local function widget(kind)
    return { new = function(_, o) o.kind = kind; return o end }
end
local InfoMessage, ConfirmBox = widget("info"), widget("confirm")
local UIManager = {
    show = function(_, w) if w.kind == "confirm" then confirm = w else shown[#shown + 1] = w.text end end,
    close = function() end, forceRePaint = function() end, scheduleIn = function(_, _, fn) fn() end,
    unschedule = function() end,
}
local logger = { info = function() end, dbg = function() end, warn = function() end }
-- The chapter card hooks into closing a book; it has its own tests.
local BedtimeCard = { onLeave = function() end, flush = function() end }
local function whenConnected(fn) fn() end
local function urlEncode(s) return (s:gsub(" ", "%%20")) end
local function jstr(v) if type(v) == "string" and v ~= "" then return v end return nil end
local FILE = os.tmpname()
-- What the plugin does with the network's clock and with files, in order.
local did = {}
local open_files = 0
local real_open = io.open
io.open = function(...)
    local f, err = real_open(...)
    if not f then return f, err end
    open_files = open_files + 1
    return setmetatable({ close = function() open_files = open_files - 1; return f:close() end }, {
        __index = function(_, k) return function(_, ...) return f[k](f, ...) end end })
end
do local f = io.open(FILE, "wb"); f:write(string.rep("z", 300000)); f:close() end
local lfs = { attributes = function(p) local f = io.open(p, "rb"); if not f then return nil end
    local n = f:seek("end"); f:close(); return n end }
local util = { partialMD5 = function() return "abab" end }
local function apiKey() return "tk_test" end
local function serverURL() return "http://tome.example:8080" end
local socketutil = {
    set_timeout = function(_, block, total) did[#did + 1] = "set " .. block .. " " .. total end,
    reset_timeout = function() did[#did + 1] = "reset" end,
}
local ltn12 = { sink = { table = function(t) return function(c) if c then t[#t + 1] = c end return 1 end end } }
-- Flat JSON is enough; anything else is no JSON, as for the real one.
local rapidjson = { decode = function(s)
    if s:sub(1, 1) ~= "{" then return nil, "invalid" end
    return assert(load("return " .. s:gsub('"([%w_]+)"%s*:', '["%1"]=')))()
end }
local function apiRequest(method, path, body)
    calls[#calls + 1] = method .. " " .. path
    local a = answers[method] or { nil, "offline" }
    return a[1], a[2], a[3]
end
-- http_answer: { ok, code, body (a Lua table literal) } ; break_after: bytes
local http_answer, break_after = nil, nil
local http = { request = function(req)
    did[#did + 1] = "request"
    if break_after == "raise" then posts[#posts + 1] = req; error("no such host") end
    local got = 0
    while true do
        local c = req.source()
        if not c then break end
        got = got + #c
        if break_after and got >= break_after then posts[#posts + 1] = req; return nil, "closed" end
    end
    req.got = got
    posts[#posts + 1] = req
    if http_answer[3] then req.sink(http_answer[3]) end
    return http_answer[1], http_answer[2]
end }
local TomeSync = {}
TomeSync.__index = TomeSync
"""

_PROBE = r"""
local saves = 0
local function device(no_file)
    local self = setmetatable({
        book_id = 7, book_map = { [FILE] = 7 }, pending_positions = {},
        ui = { document = { file = FILE } }, no_file = no_file and { ["7"] = true } or {},
    }, TomeSync)
    -- KOReader's reader: what is open now.
    package.loaded["apps/reader/readerui"] = { instance = self.ui }
    self._saveState = function() saves = saves + 1 end
    self._deviceMetadata = function() return { title = "Marrow Tide" } end
    return self
end
local function q(v) return '"' .. tostring(v):gsub('[\\"]', "\\%0"):gsub("\n", "|") .. '"' end
local function out(t)
    local parts = {}
    for k, v in pairs(t) do
        parts[#parts + 1] = q(k) .. ":" .. ((type(v) == "number" or type(v) == "boolean") and tostring(v) or q(v))
    end
    os.remove(FILE)
    print("{" .. table.concat(parts, ",") .. "}")
end
local OK = { can_upload = true, in_library = false, book_id = 7 }
"""


def _run(scenario: str) -> dict:
    luajit = shutil.which("luajit")
    if luajit is None:
        pytest.skip("luajit not installed")
    proc = subprocess.run([luajit, "-"], input=_HARNESS + _parts() + _PROBE + scenario,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_the_item_shows_only_for_an_open_book_tome_has_no_file_for():
    out = _run(r"""
        local yes, no = device(true), device(false)
        local none = device(true); none.book_id = nil
        local closed = device(true); closed.ui = {}
        local old_map = device(false); old_map.no_file = nil     -- a mapping from an earlier build
        out({ yes = yes:_canOfferUpload(), no = no:_canOfferUpload(), none = none:_canOfferUpload(),
              closed = closed:_canOfferUpload(), old_map = old_map:_canOfferUpload() })
    """)
    assert out == {"yes": True, "no": False, "none": False, "closed": False, "old_map": False}


def test_position_answers_keep_the_item_up_to_date():
    out = _run(r"""
        local d = device(false)
        answers.PUT = { { ok = true, book_id = 7 }, 200 }             -- a Tome from before build 60
        d:_putPosition(7, "x", 0.1, "Kindle")
        local older = d:_canOfferUpload()
        answers.PUT = { { ok = true, book_id = 7, no_file = true }, 200 }
        d:_putPosition(7, "x", 0.1, "Kindle")
        local learned, saved = d:_canOfferUpload(), saves
        d:_putPosition(7, "x", 0.2, "Kindle")
        local quiet = saves == saved                                   -- nothing new, nothing written
        answers.PUT = { { ok = true, book_id = 7 }, 200 }
        d:_putPosition(7, "x", 0.2, "Kindle")
        local kept = d:_canOfferUpload()
        answers.PUT = { { ok = true, book_id = 7, no_file = false }, 200 }   -- uploaded elsewhere
        d:_putPosition(7, "x", 0.3, "Kindle")
        out({ older = older, learned = learned, quiet = quiet, kept = kept, gone = d:_canOfferUpload(),
              left = next(d.no_file) == nil })
    """)
    assert out == {"older": False, "learned": True, "quiet": True, "kept": True, "gone": False, "left": True}


def test_an_upload_asks_first_then_streams_the_file():
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        http_answer = { 1, 200, '{ ok = true, book_id = 7, result = "uploaded" }' }
        d:_uploadBook()
        local asked, before = confirm.text, #posts
        confirm.ok_callback()
        local p = posts[1]
        out({ call = calls[1]:gsub("filename=.*", "filename="), asked = asked, before = before, posts = #posts,
              url = p.url:gsub("filename=.*&", "filename=&"), method = p.method, length = p.headers["Content-Length"],
              auth = p.headers["Authorization"], got = p.got, first = shown[1], moving = #shown > 5,
              last = shown[#shown], book_id = d.book_id, mapped = d.book_map[FILE], item = d:_canOfferUpload() })
    """)
    assert out.pop("first") == "Uploading to Tome|Marrow Tide||0% of 293 KB"
    assert out.pop("asked") == ('Upload "Marrow Tide" (293 KB) to Tome?||It becomes a book in your Tome library. '
                                "KOReader waits until the upload is done.")
    assert out == {
        "call": "GET /tome-sync/upload/7?size=300000&ko_md5=abab&filename=", "before": 0, "posts": 1,
        "url": "http://tome.example:8080/api/tome-sync/upload/7?filename=&ko_md5=abab", "method": "POST", "length": "300000",
        "auth": "Bearer tk_test", "got": 300000, "moving": True,
        "last": "Uploaded. It is in your Tome library now.", "book_id": 7, "mapped": 7, "item": False,
    }


@pytest.mark.parametrize("shared,said", [("shared = true", True), ("shared = false", False), ("", False)])
def test_the_question_names_who_will_see_the_book(shared, said):
    out = _run(r"""
        local d = device(true)
        answers.GET = { { can_upload = true, in_library = false, book_id = 7, %s }, 200 }
        d:_uploadBook()
        out({ asked = confirm.text })
    """ % shared)
    assert out["asked"].endswith("||Everyone on this Tome server will be able to see it.") is said
    assert ("Everyone" in out["asked"]) is said


@pytest.mark.parametrize("ending,says", [
    ("http_answer = { 1, 200, '{ book_id = 7 }' }", "Uploaded."),
    ("break_after = 100000", "broke off"),
    ("break_after = 'raise'", "broke off"),
])
def test_timeouts_and_the_file_are_put_back_however_it_ends(ending, says):
    """The long timeout is a setting of the whole network layer: left on, it
    would hold every later request of KOReader."""
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        %s
        d:_uploadBook(); confirm.ok_callback()
        out({ did = table.concat(did, ", "), left_open = open_files, said = shown[#shown] })
    """ % ending)
    assert says in out.pop("said")
    assert out == {"did": "set 120 -1, request, reset", "left_open": 0}


def test_the_plugin_follows_the_book_id_in_the_answer():
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        http_answer = { 1, 200, '{ ok = true, book_id = 40, result = "in_library" }' }
        d:_uploadBook(); confirm.ok_callback()
        out({ book_id = d.book_id, mapped = d.book_map[FILE], item = d:_canOfferUpload() })
    """)
    assert out == {"book_id": 40, "mapped": 40, "item": False}


def test_nothing_is_sent_when_tome_has_the_file():
    out = _run(r"""
        local d = device(true)
        answers.GET = { { can_upload = false, in_library = true, book_id = 40 }, 200 }
        d:_uploadBook()
        out({ said = shown[1], asked = confirm ~= nil, posts = #posts, book_id = d.book_id,
              mapped = d.book_map[FILE], item = d:_canOfferUpload() })
    """)
    assert out == {"said": "Tome already has this file. Your reading is on that library book.", "asked": False,
                   "posts": 0, "book_id": 40, "mapped": 40, "item": False}


def test_what_a_tome_without_the_route_answers(client):
    """Tome's own words, which the plugin goes by."""
    assert client.get("/api/tome-sync/no-such-route/7").json() == {"detail": "Not Found"}
    r = client.delete("/api/tome-sync/upload/7")
    assert r.status_code == 405 and r.json() == {"detail": "Method Not Allowed"}


@pytest.mark.parametrize("answer", [
    "{ nil, 404, '{\"detail\":\"Not Found\"}' }", "{ nil, 405, '{\"detail\":\"Method Not Allowed\"}' }"])
def test_an_older_tome_is_named_once_and_the_item_goes(answer):
    out = _run(r"""
        local d, e = device(true), device(true)
        answers.GET = %s
        d:_uploadBook(); d:_uploadBook()
        out({ said = shown[1], times = #shown, calls = #calls, item = d:_canOfferUpload(), other = e:_canOfferUpload(),
              known = d.no_file["7"] })
    """ % answer)
    assert out.pop("said").startswith("This Tome server cannot take uploads from the reader.")
    assert out == {"times": 1, "calls": 1, "item": False, "other": False, "known": True}


@pytest.mark.parametrize("answer,says", [
    ('{ nil, "offline" }', "offline"),
    ('{ nil, "timeout" }', "did not answer"),
    ("{ nil, 401 }", "sign-in"),
    ("{ nil, 404, '{\"detail\":\"Book not found\"}' }", "no entry for this book"),
    ("{ nil, 500 }", "HTTP 500"),
    ("{ nil, 404 }", "not answer as expected"),                                    # a proxy's
    ("{ nil, 404, '<html>404 page not found</html>' }", "not answer as expected"),
    ("{ nil, 404, '{\"message\":\"no Route matched\"}' }", "not answer as expected"),
    ("{ {}, 200, }", "not answer as expected"),                                    # a sign-in page
    ("{ { status = 'ok' }, 200 }", "not answer as expected"),
    ("{ nil, 302 }", "not answer as expected"),
    ("{ nil, 502, '<html>Bad Gateway</html>' }", "not answer as expected"),
    ("{ nil, 503 }", "not answer as expected"),
    ("{ nil, 504 }", "not answer as expected"),
    ('{ { can_upload = false, reason = "too_large", message = "Larger than the limit (1 MB)." }, 200 }', "(1 MB)"),
    ("{ { can_upload = false }, 200 }", "cannot take this file"),
])
def test_why_it_cannot_start_is_said_and_the_item_stays(answer, says):
    out = _run(r"""
        local d = device(true)
        answers.GET = %s
        d:_uploadBook()
        out({ said = shown[1], shown = #shown, posts = #posts, asked = confirm ~= nil, item = d:_canOfferUpload() })
    """ % answer)
    assert says in out.pop("said")
    assert out == {"shown": 1, "posts": 0, "asked": False, "item": True}


@pytest.mark.parametrize("setup,says", [
    ("break_after = 100000", "broke off. If this keeps happening with a large file, a proxy in front of Tome may "
                             "limit the upload size."),
    ("http_answer = { 1, 413 }", "proxy in front"),
    ("http_answer = { 1, 413, '{ detail = \"over the upload limit (1 MB)\" }' }", "(1 MB)"),
    ("http_answer = { 1, 507, '{ detail = \"not enough free space\" }' }", "free space"),
    ("http_answer = { 1, 500, 'Internal Server Error' }", "HTTP 500"),
    ("http_answer = { 1, 502, '<html>' }", "not answer as expected"),
    ("http_answer = { 1, 404, '' }", "not answer as expected"),
    ("http_answer = { 1, 200, '<html>' }", "not answer as expected"),
    ("http_answer = { 1, 404, '{ detail = \"Book not found\" }' }", "no entry for this book"),
])
def test_a_failed_upload_says_why_and_can_be_tried_again(setup, says):
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        %s
        d:_uploadBook(); confirm.ok_callback()
        local said = shown[#shown]
        local item, id = d:_canOfferUpload(), d.book_id
        break_after, http_answer = nil, { 1, 200, '{ book_id = 7 }' }
        d:_uploadBook(); confirm.ok_callback()
        out({ said = said, item = item, id = id, posts = #posts, last = shown[#shown] })
    """ % setup)
    assert says in out.pop("said")
    assert out == {"item": True, "id": 7, "posts": 2, "last": "Uploaded. It is in your Tome library now."}


@pytest.mark.parametrize("now_open,says", [
    ('"/books/another.epub"', "Nothing was uploaded: another book is open now."),
    ("nil", "Nothing was uploaded: the book is not open any more."),
    ("FILE", "Nothing was uploaded: the book was closed in the meantime."),       # and opened again
])
def test_a_question_that_outlived_its_book_uploads_nothing_and_says_so(now_open, says):
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        d:_uploadBook()
        d.book_id = nil                                    -- closing a book does this
        local file = %s
        package.loaded["apps/reader/readerui"] = { instance = file and { document = { file = file } } or nil }
        confirm.ok_callback()
        out({ posts = #posts, said = shown[1], times = #shown })
    """ % now_open)
    assert out == {"posts": 0, "said": says, "times": 1}


@pytest.mark.parametrize("now_open,says", [
    ('{ document = { file = "/books/another.epub" } }', "Nothing was uploaded: another book is open now."),
    ("nil", "Nothing was uploaded: the book is not open any more."),
    ("{ }", "Nothing was uploaded: the book is not open any more."),
    ("{ document = { file = FILE } }", "Nothing was uploaded: the book was closed in the meantime."),
])
def test_with_tracking_paused_a_closed_book_is_not_uploaded_either(now_open, says):
    """Closing a book then leaves the plugin's book_id as it was."""
    out = _run(r"""
        local d = device(true); d.enabled = false
        answers.GET = { OK, 200 }
        http_answer = { 1, 200, '{ book_id = 7 }' }
        d:_uploadBook()
        d:onCloseDocument()
        local kept = d.book_id
        package.loaded["apps/reader/readerui"] = { instance = %s }
        confirm.ok_callback()
        out({ kept = kept, posts = #posts, said = shown[1], times = #shown })
    """ % now_open)
    assert out == {"kept": 7, "posts": 0, "said": says, "times": 1}


def test_with_tracking_paused_an_open_book_is_uploaded():
    out = _run(r"""
        local d = device(true); d.enabled = false
        answers.GET = { OK, 200 }
        http_answer = { 1, 200, '{ book_id = 7 }' }
        d:_uploadBook(); confirm.ok_callback()
        out({ posts = #posts, said = shown[#shown] })
    """)
    assert out == {"posts": 1, "said": "Uploaded. It is in your Tome library now."}


@pytest.mark.parametrize("meanwhile,book_id", [
    # a library book took the entry over
    ('answers.PUT = { { ok = true, book_id = 40, no_file = false }, 200 }; d:_putPosition(7, "x", 0.1, "Kindle")', 40),
    # another reader uploaded the file
    ('answers.PUT = { { ok = true, book_id = 7, no_file = false }, 200 }; d:_putPosition(7, "x", 0.1, "Kindle")', 7),
    ("d.book_id = 40", 40),                                     # however the id came to be another one
])
def test_a_sync_that_found_the_library_book_makes_the_upload_needless(meanwhile, book_id):
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        d:_uploadBook()
        %s
        confirm.ok_callback()
        out({ posts = #posts, said = shown[1], times = #shown, book_id = d.book_id, item = d:_canOfferUpload() })
    """ % meanwhile)
    assert out == {"posts": 0, "times": 1, "book_id": book_id, "item": False,
                   "said": "Tome has this book in your library now. Nothing needed to be uploaded."}


def test_the_position_at_open_marks_a_book_tome_has_no_file_for():
    """A reader with a mapping from an earlier build never resolves again."""
    out = _run(r"""
        G_reader_settings = { readSetting = function() end }
        local d = device(false)
        d._getCurrentPercentage = function() return 0.3 end
        d.no_file = nil
        local before = d:_canOfferUpload()
        answers.GET = { { percentage = 0.3, no_file = true }, 200 }
        d:_pullPositionAtOpen(7)
        local after = d:_canOfferUpload()
        answers.GET = { { percentage = 0.3, no_file = false }, 200 }
        d:_pullPositionAtOpen(7)
        out({ call = calls[1], before = before, after = after, later = d:_canOfferUpload(), saves = saves })
    """)
    assert out == {"call": "GET /tome-sync/position/7", "before": False, "after": True, "later": False, "saves": 2}


# A stand-in for luasocket's http.request as far as it matters here: it uses
# the socket it is given, closes it and gives up at the first send that fails,
# and reads the status line in two pieces, then headers, then the body.
_NETWORK = r"""
local sock = { sent = 0, sends = 0, closed = 0, timeouts = {} }
-- dies_at: the send that fails; answer: what can still be read, line by line
local dies_at, how, answer = nil, "Broken pipe", {}
function sock:settimeout(t) self.timeouts[#self.timeouts + 1] = t; return 1 end
function sock:connect() return 1 end
function sock:send(data)
    self.sends = self.sends + 1
    if dies_at and self.sends >= dies_at then return nil, how, 0 end
    self.sent = self.sent + #data
    return #data
end
function sock:receive(what, prefix)
    if #answer == 0 then return nil, "closed", "" end
    if what == 5 then local l = answer[1]; answer[1] = l:sub(6); return l:sub(1, 5) end
    return (prefix or "") .. table.remove(answer, 1)
end
function sock:close() self.closed = self.closed + 1; return 1 end
function sock:getfd() return 42 end
local asked_for
local function scheme(name) return { create = function() asked_for = name; return function() return sock end end } end
http.schemes = { http = scheme("http"), https = scheme("https") }
http.request = function(req)
    local c = (req.create or http.schemes.http.create(req))()
    local function try(v, err) if not v then c:close(); error({ err }) end return v end
    local ok, res, code = pcall(function()
        try(c:settimeout(120)); try(c:connect("tome.example", 8080))
        try(c:send("POST / HTTP/1.1\r\n")); try(c:send("\r\n"))
        while true do
            local chunk = req.source()
            if not chunk then break end
            try(c:send(chunk))
        end
        local line = try(c:receive("*l", try(c:receive(5))))
        while try(c:receive("*l")) ~= "" do end
        req.sink(try(c:receive(100)))
        c:close()
        return 1, tonumber(line:match("(%d%d%d)"))
    end)
    if not ok then
        if type(res) ~= "table" then error(res, 0) end     -- not the network's: the socket stays as it is
        return nil, res[1]
    end
    return res, code
end
local function run()
    local d = device(true)
    answers.GET = { OK, 200 }
    d:_uploadBook(); confirm.ok_callback()
    local all_sent = false
    for _, s in ipairs(shown) do if s:find("Sent. Tome is adding", 1, true) then all_sent = true end end
    out({ said = shown[#shown], sends = sock.sends, open = sock.closed == 0, all_sent = all_sent,
          item = d:_canOfferUpload(), timeouts = table.concat(sock.timeouts, " "), scheme = asked_for,
          left_open = open_files })
end
"""


@pytest.mark.parametrize("answer,says", [
    ('"HTTP/1.1 413 Request Entity Too Large", "", ""', "too large for a proxy"),
    ('"HTTP/1.1 413 Payload Too Large", "server: x"', "too large for a proxy"),            # cut off in the headers
    ('"HTTP/1.1 413 Content Too Large", "", \'{"detail":"over the limit (1 MB)"}\'', "over the limit (1 MB)"),
    ('"HTTP/1.1 503 Service Unavailable", "", "<html>"', "not answer as expected"),
    ("", "If this keeps happening with a large file, a proxy"),
])
def test_an_answer_given_while_the_file_is_still_on_its_way_is_read(answer, says):
    out = _run(_NETWORK + "dies_at = 4; answer = { %s }; run()" % answer)
    assert says in out.pop("said")
    # Nothing more of the file is sent, and the wait for the answer is short.
    assert out == {"sends": 4, "open": False, "all_sent": False, "item": True, "timeouts": "120 10", "scheme": "http",
                   "left_open": 0}


def test_an_upload_that_goes_through_uses_the_socket_like_any_other():
    out = _run(_NETWORK + """answer = { "HTTP/1.1 200 OK", "", '{"ok":true,"book_id":7}' }; run()""")
    assert out == {"said": "Uploaded. It is in your Tome library now.", "sends": 7, "open": False, "all_sent": True,
                   "item": False, "timeouts": "120", "scheme": "http", "left_open": 0}


@pytest.mark.parametrize("how", ["timeout", "wantread", "closed"])
def test_a_file_that_was_sent_whole_may_be_in_tome_without_an_answer(how):
    """No word of a connection or a proxy: Tome may be adding the book."""
    out = _run(_NETWORK + r"""
        function sock:receive() return nil, "%s", "" end
        run()""" % how)
    assert out == {"said": "The file was sent, but Tome has not answered yet. Look in your Tome library in a moment "
                           "before you try again.",
                   "sends": 7, "open": False, "all_sent": True, "item": True, "timeouts": "120", "scheme": "http",
                   "left_open": 0}


def test_when_the_last_piece_fails_the_file_was_not_sent():
    out = _run(_NETWORK + "dies_at = 7; run()")
    assert "broke off" in out["said"] and out["sends"] == 7 and out["all_sent"] is False


def test_a_file_that_got_shorter_meanwhile_was_not_sent_whole():
    out = _run(_NETWORK + r"""
        local stretch = io.open
        io.open = function(...)
            local f, err = stretch(...)
            if not f then return f, err end
            return setmetatable({ seek = function(_, how, ...) return f:seek(how, ...) + (how == "end" and 5 or 0) end },
                { __index = function(_, k) return function(_, ...) return f[k](f, ...) end end })
        end
        run()""")
    assert "broke off" in out["said"]


@pytest.mark.parametrize("close", ["nil", "function() error('not wrapped yet') end"])
def test_an_https_socket_is_closed_when_the_handshake_fails(close):
    """LuaSec gives its connection a close only after the handshake; until
    then the socket inside is the one to close."""
    out = _run(_NETWORK + r"""
        local inner = { closed = 0, close = function(s) s.closed = s.closed + 1; return 1 end }
        local conn = { sock = inner, close = %s }
        function conn:settimeout() return 1 end
        function conn:connect() return nil, "certificate verify failed" end
        http.schemes.http.create = function() return function() return conn end end
        local d = device(true)
        answers.GET = { OK, 200 }
        d:_uploadBook(); confirm.ok_callback()
        out({ closed = inner.closed, said = shown[#shown], left_open = open_files })
    """ % close)
    assert "broke off" in out.pop("said")
    assert out == {"closed": 1, "left_open": 0}


def test_the_socket_is_closed_when_something_else_breaks():
    out = _run(_NETWORK + """
        lfs.attributes = function() return 300000 end
        TomeSync.UPLOAD_CHUNK = {}                          -- reading the file raises
        run()""")
    assert "broke off" in out["said"] and out["open"] is False and out["left_open"] == 0


@pytest.mark.parametrize("address,proxy,scheme", [
    ("http://tome.example:8080/x", "nil", "http"),
    ("HTTPS://tome.example/x", "nil", "https"),
    ("https://tome.example/x", '"http://proxy.example:3128"', "http"),    # the reader's own proxy setting
])
def test_the_socket_is_the_one_the_address_needs(address, proxy, scheme):
    out = _run(_NETWORK + r"""
        http.PROXY = %s
        local keep = {}
        local c = TomeSync._uploadSocket("%s", keep)()
        c:send("a")
        out({ scheme = asked_for, passed_on = c:getfd(), sent = sock.sent, same = keep.sock == sock })
    """ % (proxy, address))
    assert out == {"scheme": scheme, "passed_on": 42, "sent": 1, "same": True}


def test_without_the_network_librarys_schemes_the_upload_uses_the_usual_socket():
    out = _run(r"""
        local d = device(true)
        answers.GET = { OK, 200 }
        http_answer = { 1, 200, '{ book_id = 7 }' }
        d:_uploadBook(); confirm.ok_callback()
        out({ create = posts[1].create ~= nil, last = shown[#shown] })
    """)
    assert out == {"create": False, "last": "Uploaded. It is in your Tome library now."}


def test_only_the_upload_has_a_socket_of_its_own():
    lua = _impl()
    assert lua.count("_uploadSocket(") == 2           # its definition and the upload
    assert lua.count(" create  = ") == 1


def test_only_the_menu_item_starts_an_upload():
    lua = _impl()
    assert lua.count(":_uploadBook()") == 2           # its definition and the item's callback
    assert lua.count(":_uploadSend(") == 2            # its definition and the confirmation
    item = lua.index('text      = "Upload this book to Tome"')
    assert "if self:_canOfferUpload() then" in lua[item - 200:item]
    assert "self:_uploadBook()" in lua[item:item + 600]


def test_resolve_answers_mark_the_book():
    """The answer of a current Tome, and "device_book" from one before it."""
    lua = _impl()
    assert 'result.no_file == true or result.method == "device_book")' in lua
    assert '"tomesync_no_file"' in lua[lua.index("local STATE_KEYS"):lua.index("function TomeSync:_saveState")]
