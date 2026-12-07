"""The read-only check of a Calibre library (backend/services/calibre_check.py)."""
import os
import shutil
import stat
import subprocess
import time

import pytest

from backend.services import calibre_check, calibre_job
from backend.services.calibre_check import CalibreLibraryError, check_library
from tests.calibre_lib import CalibreLib, connect, epub_bytes, mobi_bytes


def codes(report: dict) -> dict[str, dict]:
    return {f["code"]: f for f in report["findings"]}


@pytest.fixture()
def lib(tmp_path) -> CalibreLib:
    return CalibreLib(tmp_path / "calibre")


# ── A clean library ──────────────────────────────────────────────────────────

def test_clean_library_has_no_findings(lib: CalibreLib):
    lib.add("One", series="Saga", series_index=1)
    lib.add("Two", series="Saga", series_index=2, formats=("EPUB", "MOBI"))
    lib.add("Three", "Bo Writer", formats=("PDF",))

    report = check_library(lib.root)

    assert report["findings"] == []
    assert report["library"]["books"] == 3
    assert report["library"]["schema_version"] == 26
    assert report["library"]["schema_tested"] is True
    assert report["library"]["formats"] == {"EPUB": 2, "MOBI": 1, "PDF": 1}
    assert report["outcome"] == {"importable": 3, "needs_conversion": 0, "skipped": 0}


def test_empty_library(lib: CalibreLib):
    report = check_library(lib.root)
    assert report["library"]["books"] == 0
    assert report["findings"] == []


# ── The source is never written to ───────────────────────────────────────────

def _messy(lib: CalibreLib) -> None:
    lib.add("Fine")
    lib.add("Gone", write_files=False)
    lib.add("Locked", content={"EPUB": epub_bytes(drm=True)})
    lib.add("Kindle", formats=("AZW3",))
    lib.add("Cut", content={"EPUB": b"PK\x03\x04 not a zip"})
    orphan = lib.root / "Ann Author" / "stray.epub"
    orphan.write_bytes(epub_bytes())


def test_check_changes_nothing_in_the_library(lib: CalibreLib):
    _messy(lib)
    before = lib.fingerprint()
    check_library(lib.root)
    assert lib.fingerprint() == before
    assert sorted(p.name for p in lib.root.iterdir() if p.name.startswith("metadata")) == ["metadata.db"]


def test_check_works_on_a_read_only_library(lib: CalibreLib):
    _messy(lib)
    paths = [lib.root, *lib.root.rglob("*")]
    modes = {p: p.stat().st_mode for p in paths}
    for p in paths:
        p.chmod(modes[p] & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        before = lib.fingerprint()
        report = check_library(lib.root)
        assert lib.fingerprint() == before
        assert report["library"]["books"] == 5
    finally:
        for p in paths:
            p.chmod(modes[p])


def test_hot_journal_is_reported_and_left_alone(lib: CalibreLib):
    lib.add("Fine")
    journal = lib.root / "metadata.db-journal"
    journal.write_bytes(b"\0" * 512)
    before = lib.fingerprint()

    report = check_library(lib.root)

    assert "journal_present" in codes(report)
    assert lib.fingerprint() == before
    assert journal.exists()


# ── Folders that are not a usable library ────────────────────────────────────

def test_missing_folder(tmp_path):
    with pytest.raises(CalibreLibraryError) as exc:
        check_library(tmp_path / "nope")
    assert exc.value.reason == "not_found"


def test_folder_without_metadata_db(tmp_path):
    with pytest.raises(CalibreLibraryError) as exc:
        check_library(tmp_path)
    assert exc.value.reason == "no_metadata_db"
    assert list(tmp_path.iterdir()) == []


def test_metadata_db_that_is_not_sqlite(tmp_path):
    (tmp_path / "metadata.db").write_bytes(b"this is not a database" * 100)
    with pytest.raises(CalibreLibraryError) as exc:
        check_library(tmp_path)
    assert exc.value.reason == "db_unreadable"


def test_sqlite_file_that_is_not_calibre(tmp_path):
    con = connect(tmp_path / "metadata.db")
    con.execute("CREATE TABLE notes (id INTEGER)")
    con.commit()
    con.close()
    with pytest.raises(CalibreLibraryError) as exc:
        check_library(tmp_path)
    assert exc.value.reason == "not_calibre"


def test_truncated_database(lib: CalibreLib):
    for n in range(40):
        lib.add(f"Book {n}")
    data = lib.db_path.read_bytes()
    lib.db_path.write_bytes(data[: len(data) // 2])
    try:
        report = check_library(lib.root)
    except CalibreLibraryError as exc:
        assert exc.reason == "db_unreadable"
    else:
        assert "integrity_failed" in codes(report)


# ── Database and disk disagree ───────────────────────────────────────────────

def test_missing_folder_and_missing_file(lib: CalibreLib):
    lib.add("Gone", write_files=False)
    two = lib.add("Half", formats=("EPUB", "PDF"))
    lib.file_of(two, "PDF").unlink()

    report = check_library(lib.root)
    found = codes(report)

    assert found["missing_folder"]["count"] == 1
    assert found["missing_folder"]["items"][0]["title"] == "Gone"
    assert found["missing_file"]["count"] == 1
    assert found["missing_file"]["items"][0]["format"] == "PDF"
    # "Half" still has its EPUB, "Gone" has nothing.
    assert report["outcome"] == {"importable": 1, "needs_conversion": 0, "skipped": 1}


def test_orphan_files(lib: CalibreLib):
    one = lib.add("Fine")
    folder = lib.file_of(one).parent
    (folder / "extra copy.epub").write_bytes(epub_bytes())
    (folder / "notes.txt").write_text("not a book")
    loose = lib.root / "Loose Folder"
    loose.mkdir()
    (loose / "old.azw3").write_bytes(mobi_bytes())
    trash = lib.root / ".caltrash" / "b"
    trash.mkdir(parents=True)
    (trash / "deleted.epub").write_bytes(epub_bytes())

    found = codes(check_library(lib.root))

    paths = sorted(i["path"] for i in found["orphan_file"]["items"])
    assert paths == sorted([f"Ann Author/Fine ({one})/extra copy.epub", "Loose Folder/old.azw3"])


def test_path_that_leaves_the_library_is_refused(lib: CalibreLib, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Secret - Ann Author.epub").write_bytes(epub_bytes())
    lib.add("Secret", path="../outside")
    lib.add("Absolute", path=str(outside))

    report = check_library(lib.root)
    found = codes(report)

    assert found["unsafe_path"]["count"] == 2
    assert report["outcome"]["importable"] == 0
    assert report["outcome"]["skipped"] == 2


def test_format_name_with_a_path_in_it_is_refused(lib: CalibreLib):
    one = lib.add("Fine")
    lib.sql("UPDATE data SET name = '../../x' WHERE book = ?", one)
    found = codes(check_library(lib.root))
    assert found["unsafe_path"]["count"] == 1


# ── Broken records ───────────────────────────────────────────────────────────

def test_records_without_title_author_or_formats(lib: CalibreLib):
    lib.add("Unknown")
    lib.add("No Author", author=None)
    lib.add("Unknown Author", author="Unknown")
    lib.add("No Formats", formats=())

    report = check_library(lib.root)
    found = codes(report)

    assert found["no_title"]["count"] == 1
    assert found["no_author"]["count"] == 2
    assert found["no_formats"]["count"] == 1
    assert report["outcome"]["skipped"] == 1


def test_dates(lib: CalibreLib):
    lib.add("Undefined", pubdate="0101-01-01 00:00:00+00:00")
    lib.add("Bad", pubdate="sometime in spring")
    lib.add("Impossible", pubdate="2020-13-45 00:00:00+00:00")

    found = codes(check_library(lib.root))

    assert found["bad_date"]["count"] == 2
    assert {i["title"] for i in found["bad_date"]["items"]} == {"Bad", "Impossible"}


def test_duplicate_series_index_and_duplicate_books(lib: CalibreLib):
    lib.add("Vol A", series="Saga", series_index=2)
    lib.add("Vol B", series="Saga", series_index=2)
    lib.add("Vol C", series="Saga", series_index=3)
    lib.add("Same Book")
    lib.add("same  book!")

    found = codes(check_library(lib.root))

    assert found["duplicate_series_index"]["count"] == 2
    assert found["duplicate_in_calibre"]["count"] == 2


def test_covers(lib: CalibreLib):
    one = lib.add("No Cover File")
    two = lib.add("Bad Cover")
    lib.add("No Cover Wanted", cover=False)
    (lib.file_of(one).parent / "cover.jpg").unlink()
    (lib.file_of(two).parent / "cover.jpg").write_bytes(b"<html>not a picture</html>")

    found = codes(check_library(lib.root))

    assert found["cover_missing"]["count"] == 1
    assert found["cover_unreadable"]["count"] == 1


# ── Files that will not work ─────────────────────────────────────────────────

def test_empty_wrong_and_cut_off_files(lib: CalibreLib):
    lib.add("Empty", content={"EPUB": b""})
    lib.add("Html", content={"EPUB": b"<html>a web page saved as epub</html>"})
    lib.add("Cut", content={"EPUB": epub_bytes()[:60]})
    lib.add("No Container", content={"EPUB": _zip_without_container()})
    lib.add("Fake Pdf", formats=("PDF",), content={"PDF": b"PK\x03\x04"})

    report = check_library(lib.root)
    found = codes(report)

    assert found["empty_file"]["count"] == 1
    assert found["wrong_type"]["count"] == 2
    assert found["corrupt_file"]["count"] == 2
    assert report["outcome"] == {"importable": 0, "needs_conversion": 0, "skipped": 5}


def _zip_without_container() -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "hi")
    return buf.getvalue()


def test_drm(lib: CalibreLib):
    lib.add("Adobe", content={"EPUB": epub_bytes(drm=True)})
    lib.add("Kindle", formats=("AZW3",), content={"AZW3": mobi_bytes(drm=True)})
    lib.add("Fonts Only", content={"EPUB": epub_bytes(fonts_only=True)})
    lib.add("Free Mobi", formats=("MOBI",))

    report = check_library(lib.root)
    found = codes(report)

    assert found["drm"]["count"] == 2
    assert {i["title"] for i in found["drm"]["items"]} == {"Adobe", "Kindle"}
    assert report["outcome"]["importable"] == 2


def test_a_good_format_saves_a_book_with_a_bad_one(lib: CalibreLib):
    lib.add("Both", formats=("EPUB", "AZW3"), content={"AZW3": mobi_bytes(drm=True)})
    report = check_library(lib.root)
    assert codes(report)["drm"]["count"] == 1
    assert report["outcome"]["importable"] == 1


def test_conversion_and_unsupported_formats(lib: CalibreLib):
    lib.add("Kindle", formats=("AZW3",))
    lib.add("Kobo", formats=("KEPUB",))
    lib.add("Text", formats=("TXT",))
    lib.add("Audio", formats=("M4B",))
    lib.add("Both", formats=("AZW3", "EPUB"))

    report = check_library(lib.root)
    found = codes(report)

    assert found["needs_conversion"]["count"] == 3
    assert found["unsupported_format"]["count"] == 1
    assert found["unsupported_format"]["items"][0]["formats"] == ["M4B"]
    assert report["outcome"] == {"importable": 1, "needs_conversion": 3, "skipped": 1}


# ── Parts of the database Tome does not know ─────────────────────────────────

def test_newer_and_older_schema(tmp_path):
    newer = CalibreLib(tmp_path / "newer", user_version=calibre_check.SCHEMA_TESTED_MAX + 3)
    older = CalibreLib(tmp_path / "older", user_version=12)

    new_report = check_library(newer.root)
    assert "schema_newer" in codes(new_report)
    assert new_report["library"]["schema_tested"] is False
    assert "schema_older" in codes(check_library(older.root))


def test_newest_calibre_schema_is_known(tmp_path):
    """Schema 27 added the page count table and dropped three unused columns
    from books; schema 28 added per-book viewer storage. Neither is a plugin
    table and neither is a reason to warn."""
    lib = CalibreLib(tmp_path / "calibre", user_version=28)
    lib.add("The Lantern Ledger", "Mara Quill")
    lib.script("""
        DROP VIEW IF EXISTS meta;
        CREATE TABLE books_pages_link (
            book INTEGER PRIMARY KEY,
            pages INTEGER DEFAULT 0 NOT NULL,
            algorithm INTEGER DEFAULT 0 NOT NULL,
            format TEXT DEFAULT '' NOT NULL COLLATE NOCASE,
            format_size INTEGER DEFAULT 0 NOT NULL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            needs_scan INTEGER NOT NULL DEFAULT 0 CHECK(needs_scan IN (0, 1))
        );
        INSERT INTO books_pages_link(book, needs_scan) SELECT id, 1 FROM books;
        CREATE TABLE book_storage (
            id INTEGER PRIMARY KEY,
            book INTEGER NOT NULL,
            format TEXT NOT NULL COLLATE NOCASE,
            user_type TEXT NOT NULL,
            user TEXT NOT NULL,
            timestamp REAL NOT NULL,
            data TEXT NOT NULL DEFAULT '{}',
            UNIQUE(book, format, user_type, user)
        );
        ALTER TABLE books DROP COLUMN flags;
        ALTER TABLE books DROP COLUMN isbn;
        ALTER TABLE books DROP COLUMN lccn;
    """)

    report = check_library(lib.root)
    assert report["library"]["schema_tested"] is True
    assert "schema_newer" not in codes(report)
    assert "unknown_tables" not in codes(report)
    assert report["outcome"] == {"importable": 1, "needs_conversion": 0, "skipped": 0}


def test_plugin_tables_and_custom_columns(lib: CalibreLib):
    lib.add("Fine")
    lib.script("""
        CREATE TABLE goodreads_sync (book INTEGER, shelf TEXT);
        INSERT INTO goodreads_sync VALUES (1, 'read');
        INSERT INTO custom_columns (label, name, datatype, is_multiple, normalized)
            VALUES ('read', 'Read', 'bool', 0, 0);
        CREATE TABLE custom_column_1 (id INTEGER PRIMARY KEY, book INTEGER, value BOOL);
        INSERT INTO custom_column_1 (book, value) VALUES (1, 1);
    """)

    report = check_library(lib.root)
    found = codes(report)

    assert [i["table"] for i in found["unknown_tables"]["items"]] == ["goodreads_sync"]
    assert found["unknown_tables"]["items"][0]["rows"] == 1
    assert report["custom_columns"] == [
        {"label": "read", "name": "Read", "datatype": "bool", "is_multiple": False, "values": 1}
    ]
    assert report["outcome"]["importable"] == 1


def test_old_library_without_newer_tables(lib: CalibreLib):
    """Calibre before 0.8 kept the ISBN on the book row and had no identifiers table."""
    lib.add("Old", isbn="9780000000002")
    lib.script("""
        UPDATE books SET isbn = '9780000000002';
        DROP TABLE identifiers; DROP TABLE languages; DROP TABLE books_languages_link;
        DROP TABLE custom_columns; DROP TABLE annotations; DROP TABLE last_read_positions;
        DROP TABLE books_plugin_data;
    """)
    report = check_library(lib.root)
    assert report["library"]["books"] == 1
    assert report["outcome"]["importable"] == 1


# ── Against Tome's own books ─────────────────────────────────────────────────

def test_books_tome_already_has(lib: CalibreLib, db, make_book):
    make_book(title="The Same Tale", author="Ann Author")
    make_book(title="Other Edition", author="Someone", isbn="978-0-00-000000-2")
    lib.add("The same tale")
    lib.add("Different Title", isbn="9780000000002")
    lib.add("Brand New")

    found = codes(check_library(lib.root, db))

    assert {i["title"] for i in found["already_in_tome"]["items"]} == {"The same tale", "Different Title"}


# ── Files Tome uses by reference ─────────────────────────────────────────────

def _reference(lib: CalibreLib, db, admin, calibre_id: int, fmt: str = "EPUB", *, path=None):
    """Record a referenced file the way an import by reference does."""
    from backend.models.book import Book, BookFile
    from backend.models.calibre_import import CalibreImport

    book = Book(title="Tome Title", author="Tome Author", status="active", added_by=admin.id)
    db.add(book)
    db.flush()
    held = path or lib.file_of(calibre_id, fmt)
    bf = BookFile(book_id=book.id, file_path=str(held.resolve()), format=fmt.lower(),
                  file_size=held.stat().st_size if held.exists() else 1, external=True)
    db.add(bf)
    db.flush()
    db.add(CalibreImport(calibre_library_uuid=lib.library_uuid, calibre_book_id=calibre_id,
                         calibre_book_uuid=lib.uuid_of(calibre_id), format=fmt, source_size=bf.file_size,
                         outcome="referenced", book_id=book.id, book_file_id=bf.id))
    db.commit()
    return book


def test_plan_without_tome_has_no_references(lib: CalibreLib):
    lib.add("Plain")
    plan = check_library(lib.root)["plan"]
    assert plan["referenced"] == {"books": 0, "files": 0, "bytes": 0}
    assert plan["moved"] == 0


def test_referenced_moved_and_gone(lib: CalibreLib, db, admin_user, tmp_path):
    admin, _ = admin_user
    fine = lib.add("In Place")
    moved = lib.add("Moved One")
    gone = lib.add("Gone One")
    _reference(lib, db, admin, fine)
    # Tome holds an old path; Calibre has the file somewhere else now.
    _reference(lib, db, admin, moved, path=tmp_path / "calibre" / "Ann Author" / "Old Name" / "old.epub")
    _reference(lib, db, admin, gone)
    lib.sql("DELETE FROM books WHERE id = ?", gone)
    before = lib.fingerprint()

    report = check_library(lib.root, db)

    assert lib.fingerprint() == before
    size = lib.file_of(fine).stat().st_size + lib.file_of(moved).stat().st_size
    assert report["plan"]["referenced"] == {"books": 2, "files": 2, "bytes": size}
    assert report["plan"]["moved"] == 1
    assert report["plan"]["books"] == 0 and report["plan"]["imported_before"] == 2
    found = codes(report)
    assert found["reference_moved"]["severity"] == "warning"
    assert [(i["book_id"], i["title"], i["format"]) for i in found["reference_moved"]["items"]] == [
        (moved, "Moved One", "EPUB")]
    assert found["reference_moved"]["items"][0]["path"] == str(lib.file_of(moved).relative_to(lib.root))
    assert found["reference_gone"]["severity"] == "warning"
    item = found["reference_gone"]["items"][0]
    assert found["reference_gone"]["count"] == 1
    assert (item["book_id"], item["title"], item["format"]) == (gone, "Tome Title", "EPUB")
    assert item["path"] == "Ann Author/Gone One (3)/Gone One - Ann Author.epub"
    assert {"code", "severity", "summary", "count", "items", "truncated"} <= set(found["reference_gone"])


# ── Size and limits ──────────────────────────────────────────────────────────

def test_item_list_is_capped_but_counts_are_not(lib: CalibreLib):
    for n in range(calibre_check.ITEM_CAP + 25):
        lib.add(f"Gone {n}", write_files=False)

    finding = codes(check_library(lib.root))["missing_folder"]

    assert finding["count"] == calibre_check.ITEM_CAP + 25
    assert len(finding["items"]) == calibre_check.ITEM_CAP
    assert finding["truncated"] is True


def test_cancel(lib: CalibreLib):
    for n in range(5):
        lib.add(f"Book {n}")
    with pytest.raises(calibre_check.CheckCancelled):
        check_library(lib.root, should_stop=lambda: True)


def test_progress_reaches_the_total(lib: CalibreLib):
    for n in range(7):
        lib.add(f"Book {n}")
    seen: list[tuple[int, int]] = []
    check_library(lib.root, on_progress=lambda done, total: seen.append((done, total)))
    assert seen[-1] == (7, 7)


# ── The API ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def job(monkeypatch):
    monkeypatch.setattr(calibre_job, "_open_db", lambda: None)
    calibre_job.reset()
    yield
    calibre_job.cancel()
    _wait()
    calibre_job.reset()


def _wait(timeout: float = 10.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        state = calibre_job.snapshot()
        if state["status"] != "running":
            return state
        time.sleep(0.02)
    raise AssertionError("the check did not finish")


def test_api_runs_a_check_and_returns_the_report(client, lib: CalibreLib, job):
    lib.add("Fine")
    lib.add("Gone", write_files=False)

    resp = client.post("/api/admin/calibre/check", json={"path": str(lib.root)})
    assert resp.status_code == 202
    _wait()

    data = client.get("/api/admin/calibre/check").json()
    assert data["status"] == "done"
    assert data["report"]["library"]["books"] == 2
    assert [f["code"] for f in data["report"]["findings"]] == ["missing_folder"]

    assert client.delete("/api/admin/calibre/check").json()["status"] == "idle"


def test_api_refuses_bad_paths(client, tmp_path, job):
    assert client.post("/api/admin/calibre/check", json={"path": "  "}).status_code == 422
    assert client.post("/api/admin/calibre/check", json={"path": "relative/path"}).status_code == 422
    assert client.post("/api/admin/calibre/check", json={"path": str(tmp_path / "nope")}).status_code == 404
    assert client.post("/api/admin/calibre/check", json={"path": str(tmp_path)}).status_code == 422
    assert calibre_job.snapshot()["status"] == "idle"


def test_api_is_admin_only(client, db, lib: CalibreLib, job):
    from backend.core.security import create_access_token, hash_password
    from backend.models.user import User

    member = User(username="member1", email="m@example.org", hashed_password=hash_password("pw-member-1"),
                  role="member", is_admin=False, is_active=True, must_change_password=False)
    db.add(member)
    db.flush()
    headers = {"Authorization": f"Bearer {create_access_token(subject=member.id)}"}

    assert client.get("/api/admin/calibre/check", headers=headers).status_code == 403
    assert client.post("/api/admin/calibre/check", json={"path": str(lib.root)}, headers=headers).status_code == 403
    assert client.post("/api/admin/calibre/check/cancel", headers=headers).status_code == 403
    assert client.delete("/api/admin/calibre/check", headers=headers).status_code == 403
    assert calibre_job.snapshot()["status"] == "idle"


def test_api_writes_an_audit_entry(client, db, lib: CalibreLib, job):
    from backend.models.audit_log import AuditLog

    client.post("/api/admin/calibre/check", json={"path": str(lib.root)})
    _wait()
    row = db.query(AuditLog).filter(AuditLog.action == "calibre.check_started").one()
    assert str(lib.root) in (row.details or "")


def test_unexpected_error_ends_the_job_with_a_message(client, lib: CalibreLib, job, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("a library nobody thought of")

    monkeypatch.setattr(calibre_check, "check_library", boom)
    client.post("/api/admin/calibre/check", json={"path": str(lib.root)})
    state = _wait()
    assert state["status"] == "error"
    assert state["reason"] == "unexpected"
    assert "nobody thought of" in state["error"]


# ── A library made by Calibre itself (skipped where Calibre is not installed) ─

@pytest.mark.skipif(shutil.which("calibredb") is None, reason="Calibre is not installed")
def test_library_made_by_calibredb(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "one.epub").write_bytes(epub_bytes("One"))
    (src / "two.txt").write_text("plain text book")
    root = tmp_path / "real"
    env = {**os.environ, "CALIBRE_CONFIG_DIRECTORY": str(tmp_path / "cfg")}
    for args in (
        ["-t", "Real One", "-a", "Ann Author", "-s", "Saga", "-S", "1", str(src / "one.epub")],
        ["-t", "Real Two", "-a", "Bo Writer & Cy Third", str(src / "two.txt")],
    ):
        subprocess.run(["calibredb", "add", "--with-library", str(root), *args],
                       check=True, capture_output=True, env=env, timeout=120)

    report = check_library(root)

    assert report["library"]["books"] == 2
    assert report["library"]["schema_tested"] is True
    assert codes(report).keys() <= {"needs_conversion", "cover_missing"}
    assert report["outcome"] == {"importable": 1, "needs_conversion": 1, "skipped": 0}
