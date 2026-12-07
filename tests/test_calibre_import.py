"""Import by copy from a Calibre library (backend/services/calibre_import.py)."""
import errno
import functools
import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from backend.core.config import settings
from backend.models.book import Book, BookFile, BookTag
from backend.models.calibre_import import CalibreImport
from backend.services import calibre_check, calibre_import, calibre_import_job, calibre_job
from backend.services.calibre_check import check_library
from backend.services.calibre_import import ImportOptions, run_import
from tests.calibre_lib import CalibreLib, cbz_bytes, epub_bytes, mobi_bytes


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def lib(tmp_path) -> CalibreLib:
    return CalibreLib(tmp_path / "calibre")


@pytest.fixture()
def tome_dirs(tmp_path, monkeypatch):
    library = tmp_path / "tome-library"
    data = tmp_path / "tome-data"
    library.mkdir()
    data.mkdir()
    monkeypatch.setattr(settings, "library_dir", library)
    monkeypatch.setattr(settings, "data_dir", data)
    return library


@pytest.fixture()
def admin(admin_user, db, tome_dirs):
    from backend.services.book_types import seed_book_types

    seed_book_types(db)
    return admin_user[0]


def _run(lib: CalibreLib, db, admin, **kwargs):
    options = kwargs.pop("options", None) or ImportOptions()
    result, cancelled = run_import(lib.root, db, options, user_id=admin.id, **kwargs)
    return result, cancelled


def skipped(result: dict) -> dict[str, dict]:
    return {s["code"]: s for s in result["skipped"]}


def library_files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def no_temp_files(root: Path) -> bool:
    return not any(p.name.endswith(".part") for p in root.rglob("*"))


# ── A clean import ───────────────────────────────────────────────────────────

def test_clean_import_takes_calibre_metadata(lib: CalibreLib, db, admin, tome_dirs):
    calibre_id = lib.add(
        "The Copper Orchard", authors=["Ida Fenwick", "Tom Ashgrove"], formats=("EPUB", "PDF"),
        series="Orchard Tales", series_index=2, isbn="978-0-00-000001-9",
        tags=["Fantasy", "Quiet Reads"],
        comments="<div><p>First &amp; best.</p><p>Second<br/>line&nbsp;here</p></div>",
        publisher="Lantern Press", languages=["eng", "fra"], pubdate="2015-03-04 00:00:00+00:00",
    )

    result, cancelled = _run(lib, db, admin)

    assert cancelled is False
    book = db.query(Book).one()
    assert book.title == "The Copper Orchard"
    assert book.author == "Ida Fenwick, Tom Ashgrove"
    assert book.series == "Orchard Tales"
    assert book.series_index == 2.0
    assert book.isbn == "9780000000019"
    assert book.publisher == "Lantern Press"
    assert book.language == "en"
    assert book.year == 2015
    assert book.description == "First & best.\n\nSecond\nline here"
    assert book.added_by == admin.id
    assert book.is_reviewed is True
    tags = db.query(BookTag).filter(BookTag.book_id == book.id).all()
    assert sorted(t.tag for t in tags) == ["Fantasy", "Quiet Reads"]
    assert {t.source for t in tags} == {"calibre"}
    assert book.cover_path and (settings.covers_dir / book.cover_path).is_file()

    files = sorted(book.files, key=lambda f: f.format)
    assert [f.format for f in files] == ["epub", "pdf"]
    rels = sorted(str(Path(f.file_path).relative_to(tome_dirs.resolve())) for f in files)
    assert rels == ["Orchard Tales/The Copper Orchard v02.epub", "Orchard Tales/The Copper Orchard v02.pdf"]
    for f in files:
        src = lib.file_of(calibre_id, f.format.upper())
        assert Path(f.file_path).read_bytes() == src.read_bytes()
        assert f.content_hash == sha(src)
        assert f.file_size == src.stat().st_size
    assert book.content_hash == files[0].content_hash  # the EPUB is the main file

    rows = db.query(CalibreImport).order_by(CalibreImport.format).all()
    assert [(r.format, r.outcome, r.book_id) for r in rows] == [("EPUB", "imported", book.id), ("PDF", "imported", book.id)]
    assert {r.calibre_library_uuid for r in rows} == {lib.library_uuid}
    assert {r.calibre_book_uuid for r in rows} == {lib.uuid_of(calibre_id)}
    assert {r.book_file_id for r in rows} == {f.id for f in files}

    total = sum(f.file_size for f in files)
    assert result["imported"] == {"books": 1, "files": 2, "bytes": total}
    assert result["added_formats"] == 0
    assert result["book_ids"] == [book.id]
    assert result["failed"]["count"] == 0
    assert no_temp_files(tome_dirs)


def test_undefined_pubdate_language_and_plain_description(lib: CalibreLib, db, admin):
    lib.add("Salt Harbour", "Wren Calloway", pubdate="0101-01-01 00:00:00+00:00",
            languages=["deu"], comments="Just plain text.", cover=False)
    _run(lib, db, admin)
    book = db.query(Book).one()
    assert book.year is None
    assert book.language == "de"
    assert book.description == "Just plain text."
    assert book.series is None and book.series_index is None


def test_author_with_a_comma_in_calibre(lib: CalibreLib, db, admin):
    lib.add("Glass Rivers", authors=["Ashford| Jr.", "Mina Vale"])
    _run(lib, db, admin)
    assert db.query(Book).one().author == "Ashford, Jr., Mina Vale"


def test_cover_falls_back_to_the_book_file(lib: CalibreLib, db, admin):
    lib.add("No Cover File", formats=("CBZ",), cover=False)
    _run(lib, db, admin)
    book = db.query(Book).one()
    assert book.cover_path and (settings.covers_dir / book.cover_path).is_file()
    assert book.page_count == 1


# ── The source is never written to ───────────────────────────────────────────

def _mixed(lib: CalibreLib) -> None:
    lib.add("Lamp One", series="Lamps", series_index=1, formats=("EPUB", "PDF"))
    lib.add("Lamp Two", series="Lamps", series_index=2)
    lib.add("Locked Door", content={"EPUB": epub_bytes(drm=True)})
    lib.add("Kindle Only", formats=("AZW3",))
    lib.add("Gone Book", write_files=False)


def test_import_changes_nothing_in_calibre(lib: CalibreLib, db, admin):
    _mixed(lib)
    before = lib.fingerprint()
    result, _ = _run(lib, db, admin)
    assert result["imported"]["books"] == 2
    assert lib.fingerprint() == before
    assert sorted(p.name for p in lib.root.iterdir() if p.name.startswith("metadata")) == ["metadata.db"]


def test_import_from_a_read_only_library(lib: CalibreLib, db, admin):
    _mixed(lib)
    paths = [lib.root, *lib.root.rglob("*")]
    modes = {p: p.stat().st_mode for p in paths}
    for p in paths:
        p.chmod(modes[p] & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        before = lib.fingerprint()
        # A stat-only upper bound: the copy-protected book still counts here.
        assert calibre_import.preflight(lib.root, db)["books"] == 3
        result, _ = _run(lib, db, admin)
        assert lib.fingerprint() == before
        assert result["imported"]["books"] == 2
        assert result["failed"]["count"] == 0
    finally:
        for p in paths:
            p.chmod(modes[p])


# ── Re-runs ──────────────────────────────────────────────────────────────────

def test_second_run_imports_nothing(lib: CalibreLib, db, admin, tome_dirs):
    _mixed(lib)
    _run(lib, db, admin)
    files_before = library_files(tome_dirs)
    books_before = db.query(Book).count()

    result, _ = _run(lib, db, admin)

    assert result["imported"] == {"books": 0, "files": 0, "bytes": 0}
    assert result["added_formats"] == 0
    assert skipped(result)["imported_before"]["count"] == 2
    assert db.query(Book).count() == books_before
    assert library_files(tome_dirs) == files_before
    with pytest.raises(calibre_import.ImportRefused) as exc:
        calibre_import.preflight(lib.root, db)
    assert exc.value.reason == "nothing_to_import"


def test_new_calibre_book_on_a_rerun(lib: CalibreLib, db, admin):
    lib.add("First Light")
    _run(lib, db, admin)
    lib.add("Second Light")

    result, _ = _run(lib, db, admin)

    assert result["imported"]["books"] == 1
    assert [b.title for b in db.query(Book).order_by(Book.id)] == ["First Light", "Second Light"]
    assert result["book_ids"] == [db.query(Book).filter(Book.title == "Second Light").one().id]


def test_new_format_in_calibre_is_added_to_the_same_book(lib: CalibreLib, db, admin):
    calibre_id = lib.add("Moth Lantern")
    _run(lib, db, admin)
    book = db.query(Book).one()
    folder = lib.file_of(calibre_id).parent
    (folder / "Moth Lantern - Ann Author.pdf").write_bytes(b"%PDF-1.4\n% moth\n%%EOF")
    lib.sql("INSERT INTO data (book, format, uncompressed_size, name) VALUES (?, 'PDF', 0, 'Moth Lantern - Ann Author')",
            calibre_id)

    result, _ = _run(lib, db, admin)

    assert db.query(Book).count() == 1
    assert result["imported"] == {"books": 0, "files": 1, "bytes": len(b"%PDF-1.4\n% moth\n%%EOF")}
    assert result["added_formats"] == 1
    db.refresh(book)
    assert sorted(f.format for f in book.files) == ["epub", "pdf"]


def test_deleted_tome_book_is_not_imported_again(lib: CalibreLib, db, admin):
    from backend.api.books import _delete_book_record

    lib.add("Paper Kite", formats=("EPUB", "PDF"))
    _run(lib, db, admin)
    book = db.query(Book).one()
    _delete_book_record(book, db, admin)
    db.expire_all()
    assert {r.book_id for r in db.query(CalibreImport)} == {None}

    result, _ = _run(lib, db, admin)

    assert db.query(Book).count() == 0
    assert result["imported"]["books"] == 0
    assert skipped(result)["removed_in_tome"]["count"] == 1
    assert skipped(result)["removed_in_tome"]["items"][0]["formats"] == ["EPUB", "PDF"]
    with pytest.raises(calibre_import.ImportRefused):
        calibre_import.preflight(lib.root, db)


# ── Books Tome has already ───────────────────────────────────────────────────

def _tome_book(db, admin, path: Path, *, title: str = "Tome Copy") -> Book:
    book = Book(title=title, author="Someone", status="active", added_by=admin.id, content_hash=sha(path))
    db.add(book)
    db.flush()
    db.add(BookFile(book_id=book.id, file_path=str(path), format=path.suffix.lstrip("."),
                    file_size=path.stat().st_size, content_hash=sha(path)))
    db.commit()
    return book


def test_file_already_in_tome_is_not_copied_twice(lib: CalibreLib, db, admin, tome_dirs, tmp_path):
    calibre_id = lib.add("Iron Meadow")
    existing_file = tome_dirs / "elsewhere" / "iron.epub"
    existing_file.parent.mkdir()
    shutil.copy(lib.file_of(calibre_id), existing_file)
    existing = _tome_book(db, admin, existing_file)

    result, _ = _run(lib, db, admin)

    assert db.query(Book).count() == 1
    assert result["imported"]["books"] == 0
    item = skipped(result)["already_in_tome"]["items"][0]
    assert item["title"] == "Iron Meadow" and item["formats"] == ["EPUB"]
    row = db.query(CalibreImport).one()
    assert (row.outcome, row.book_id) == ("already_in_tome", existing.id)
    assert library_files(tome_dirs) == {existing_file}
    assert not (tome_dirs / "Ann Author").exists()  # no empty folder left behind

    again, _ = _run(lib, db, admin)
    assert skipped(again)["imported_before"]["count"] == 1


def test_missing_format_is_added_to_the_book_tome_has(lib: CalibreLib, db, admin, tome_dirs):
    calibre_id = lib.add("Tin Compass", formats=("EPUB", "PDF"))
    existing_file = tome_dirs / "own" / "tin.epub"
    existing_file.parent.mkdir()
    shutil.copy(lib.file_of(calibre_id, "EPUB"), existing_file)
    existing = _tome_book(db, admin, existing_file)

    result, _ = _run(lib, db, admin)

    assert db.query(Book).count() == 1
    assert result["imported"]["books"] == 0
    assert result["added_formats"] == 1
    assert result["imported"]["files"] == 1
    db.refresh(existing)
    assert sorted(f.format for f in existing.files) == ["epub", "pdf"]
    pdf = next(f for f in existing.files if f.format == "pdf")
    assert Path(pdf.file_path).read_bytes() == lib.file_of(calibre_id, "PDF").read_bytes()
    assert {r.book_id for r in db.query(CalibreImport)} == {existing.id}


def test_duplicate_inside_calibre_is_imported_once(lib: CalibreLib, db, admin):
    data = epub_bytes("Same Bytes")
    lib.add("Twin A", content={"EPUB": data})
    lib.add("Twin B", content={"EPUB": data})
    result, _ = _run(lib, db, admin)
    assert result["imported"]["books"] == 1
    assert skipped(result)["already_in_tome"]["count"] == 1


# ── What stays behind ────────────────────────────────────────────────────────

def test_conversion_broken_and_drm_are_left_out_and_reported(lib: CalibreLib, db, admin):
    lib.add("Kindle Only", formats=("AZW3",))
    lib.add("Locked Door", content={"EPUB": epub_bytes(drm=True)})
    lib.add("Empty One", content={"EPUB": b""})
    lib.add("Audio Only", formats=("M4B",))
    lib.add("Both Kinds", formats=("EPUB", "AZW3"))
    lib.add("Half Locked", formats=("EPUB", "MOBI"), content={"MOBI": mobi_bytes(drm=True)})

    result, _ = _run(lib, db, admin)

    assert sorted(b.title for b in db.query(Book)) == ["Both Kinds", "Half Locked"]
    assert [f.format for f in db.query(Book).filter(Book.title == "Half Locked").one().files] == ["epub"]
    found = skipped(result)
    conv = {i["title"]: i["formats"] for i in found["needs_conversion"]["items"]}
    assert conv == {"Kindle Only": ["AZW3"]}
    bad = {i["title"]: (i.get("formats"), i.get("detail")) for i in found["not_importable"]["items"]}
    assert bad == {
        "Locked Door": (["EPUB"], "drm"),
        "Empty One": (["EPUB"], "empty_file"),
        "Audio Only": (["M4B"], "unsupported_format"),
    }
    # Imported books that left a format behind are their own group, so the
    # two groups above count only books that did not come over at all.
    partial = {i["title"]: (i.get("formats"), i.get("detail")) for i in found["formats_left_out"]["items"]}
    assert partial == {"Both Kinds": (["AZW3"], "needs_conversion"), "Half Locked": (["MOBI"], "drm")}


def test_books_without_title_or_author_go_to_review(lib: CalibreLib, db, admin):
    lib.add("Unknown", "Sela Brook")
    lib.add("Lonely Pages", author=None)
    lib.add("Named Well", "Sela Brook")
    _run(lib, db, admin)
    reviewed = {b.title: b.is_reviewed for b in db.query(Book)}
    assert reviewed["Named Well"] is True
    assert reviewed["Lonely Pages"] is False
    assert [b.is_reviewed for b in db.query(Book) if b.title not in ("Named Well", "Lonely Pages")] == [False]


# ── Failures ─────────────────────────────────────────────────────────────────

def test_a_copy_error_skips_one_book_and_leaves_no_file(lib: CalibreLib, db, admin, tome_dirs, monkeypatch):
    lib.add("Good One")
    lib.add("Bad Copy", formats=("EPUB", "PDF"))
    lib.add("Good Two")
    real = calibre_import.copy_hashed

    def flaky(src, folder):
        if "Bad Copy" in src.name and src.suffix == ".pdf":
            raise OSError("disk said no")
        return real(src, folder)

    monkeypatch.setattr(calibre_import, "copy_hashed", flaky)
    result, _ = _run(lib, db, admin)

    assert sorted(b.title for b in db.query(Book)) == ["Good One", "Good Two"]
    assert result["failed"]["count"] == 1
    assert result["failed"]["items"][0]["title"] == "Bad Copy"
    assert "disk said no" in result["failed"]["items"][0]["error"]
    assert library_files(tome_dirs) == {Path(f.file_path) for f in db.query(BookFile)}
    assert no_temp_files(tome_dirs)
    assert db.query(CalibreImport).count() == 2


def test_a_file_registered_by_a_scan_meanwhile_is_kept(lib: CalibreLib, db, admin, tome_dirs, monkeypatch):
    """A library scan running at the same moment can register the copied file
    before the import writes its rows. The import's book then fails, but the
    file now belongs to the scan's book and must stay."""
    lib.add("Raced Book")
    lib.add("After It")
    real = calibre_import.place_new

    def racing(tmp, dest):
        final = real(tmp, dest)
        if "Raced" not in final.name:
            return final
        scanned = Book(title="Raced Book", author="Ann Author")
        db.add(scanned)
        db.flush()
        db.add(BookFile(book_id=scanned.id, file_path=str(final.resolve()), format="epub",
                        file_size=final.stat().st_size, content_hash="scan"))
        db.commit()
        return final

    monkeypatch.setattr(calibre_import, "place_new", racing)
    result, _ = _run(lib, db, admin)

    assert result["failed"]["count"] == 1
    # The failed write does not break the books after it.
    assert result["imported"]["books"] == 1
    rows = db.query(BookFile).all()
    assert len(rows) == 2
    assert all(Path(r.file_path).is_file() for r in rows)


def test_a_database_error_removes_the_copied_files(lib: CalibreLib, db, admin, tome_dirs, monkeypatch):
    lib.add("Good One")
    lib.add("Broken Row", formats=("EPUB", "PDF"), series="Broken Saga")
    lib.add("Good Two")
    from backend.services import ko_hash

    real = ko_hash.record_ko_hash

    def failing(db_, book_id, md5, kind):
        if db_.get(Book, book_id).title == "Broken Row":
            raise RuntimeError("database refused")
        return real(db_, book_id, md5, kind)

    monkeypatch.setattr(ko_hash, "record_ko_hash", failing)
    result, _ = _run(lib, db, admin)

    assert sorted(b.title for b in db.query(Book)) == ["Good One", "Good Two"]
    assert result["failed"]["count"] == 1
    assert library_files(tome_dirs) == {Path(f.file_path) for f in db.query(BookFile)}
    assert not (tome_dirs / "Broken Saga").exists()
    assert len(list(settings.covers_dir.iterdir())) == 2
    assert db.query(CalibreImport).count() == 2

    # The failed book is not recorded, so the next run tries it again.
    monkeypatch.setattr(ko_hash, "record_ko_hash", real)
    again, _ = _run(lib, db, admin)
    assert again["imported"]["books"] == 1


def test_cancel_finishes_the_book_in_flight(lib: CalibreLib, db, admin, tome_dirs):
    for title in ("One", "Two", "Three", "Four"):
        lib.add(title)
    stop = {"now": False}

    def progress(values):
        if values["current"] == "Two":
            stop["now"] = True

    result, cancelled = _run(lib, db, admin, on_progress=progress, should_stop=lambda: stop["now"])

    assert cancelled is True
    assert sorted(b.title for b in db.query(Book)) == ["One", "Two"]
    assert result["imported"]["books"] == 2
    assert no_temp_files(tome_dirs)
    assert library_files(tome_dirs) == {Path(f.file_path) for f in db.query(BookFile)}

    rest, cancelled = _run(lib, db, admin)
    assert cancelled is False
    assert rest["imported"]["books"] == 2


def test_progress_is_byte_weighted(lib: CalibreLib, db, admin):
    lib.add("Small")
    lib.add("Large", formats=("PDF",), content={"PDF": b"%PDF-1.4\n" + b"x" * 50_000})
    seen = []
    _run(lib, db, admin, on_progress=seen.append)
    last = seen[-1]
    assert last["books_done"] == last["books_total"] == 2
    assert last["bytes_done"] == last["bytes_total"] > 50_000
    assert last["current"] is None


# ── Tome's library folder ────────────────────────────────────────────────────

def test_an_orphaned_identical_file_is_adopted(lib: CalibreLib, db, admin, tome_dirs):
    calibre_id = lib.add("Quiet Ferry")
    dest = tome_dirs / "Ann Author" / "Quiet Ferry (2019).epub"
    dest.parent.mkdir(parents=True)
    shutil.copy(lib.file_of(calibre_id), dest)

    result, _ = _run(lib, db, admin)

    book = db.query(Book).one()
    assert [Path(f.file_path) for f in book.files] == [dest.resolve()]
    assert library_files(tome_dirs) == {dest}
    assert db.query(CalibreImport).one().outcome == "adopted"
    assert result["imported"]["books"] == 1


def test_an_existing_different_file_is_never_overwritten(lib: CalibreLib, db, admin, tome_dirs):
    lib.add("Quiet Ferry")
    dest = tome_dirs / "Ann Author" / "Quiet Ferry (2019).epub"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"somebody else's file")

    _run(lib, db, admin)

    assert dest.read_bytes() == b"somebody else's file"
    book = db.query(Book).one()
    assert Path(book.files[0].file_path).name == "Quiet Ferry (2019) (2).epub"


def _no_hard_links(monkeypatch):
    """A filesystem without hard links (exFAT, some network shares)."""
    def refuse(src, dst, **kwargs):
        raise OSError(errno.ENOTSUP, "Operation not supported")
    monkeypatch.setattr(os, "link", refuse)


def test_import_onto_a_filesystem_without_hard_links(lib: CalibreLib, db, admin, tome_dirs, monkeypatch):
    calibre_id = lib.add("Quiet Ferry")
    _no_hard_links(monkeypatch)

    result, _ = _run(lib, db, admin)

    assert result["imported"]["books"] == 1 and result["failed"]["count"] == 0
    book = db.query(Book).one()
    assert Path(book.files[0].file_path).read_bytes() == lib.file_of(calibre_id).read_bytes()
    assert no_temp_files(tome_dirs)


def test_without_hard_links_an_existing_file_is_still_never_overwritten(lib: CalibreLib, db, admin, tome_dirs, monkeypatch):
    lib.add("Quiet Ferry")
    dest = tome_dirs / "Ann Author" / "Quiet Ferry (2019).epub"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"somebody else's file")
    _no_hard_links(monkeypatch)

    _run(lib, db, admin)

    assert dest.read_bytes() == b"somebody else's file"
    assert Path(db.query(Book).one().files[0].file_path).name == "Quiet Ferry (2019) (2).epub"
    assert no_temp_files(tome_dirs)


def test_a_partial_file_from_an_interrupted_run_is_cleared(lib: CalibreLib, db, admin, tome_dirs):
    """A server killed in the middle of a copy leaves a temp file; the next run removes it."""
    lib.add("Quiet Ferry")
    folder = tome_dirs / "Ann Author"
    folder.mkdir(parents=True)
    stale = folder / f"{calibre_import._TMP_PREFIX}0123abcd{calibre_import._TMP_SUFFIX}"
    stale.write_bytes(b"half a book")

    result, _ = _run(lib, db, admin)

    assert result["imported"]["books"] == 1
    assert not stale.exists() and no_temp_files(tome_dirs)


def test_a_known_identical_file_is_not_adopted(lib: CalibreLib, db, admin, tome_dirs):
    """A file some BookFile already points at belongs to that book."""
    calibre_id = lib.add("Quiet Ferry")
    dest = tome_dirs / "Ann Author" / "Quiet Ferry (2019).epub"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"other bytes")
    other = _tome_book(db, admin, dest, title="Other")
    result, _ = _run(lib, db, admin)
    assert dest.read_bytes() == b"other bytes"
    new = db.query(Book).filter(Book.id != other.id).one()
    assert Path(new.files[0].file_path).read_bytes() == lib.file_of(calibre_id).read_bytes()


# ── Options ──────────────────────────────────────────────────────────────────

def test_options_library_type_and_unreviewed(lib: CalibreLib, db, admin):
    from backend.models.library import BookType, Library

    shelf = Library(name="From Calibre", icon="Library")
    db.add(shelf)
    db.commit()
    novel = db.query(BookType).filter(BookType.slug == "light_novel").one()
    lib.add("Bright Tower")

    _run(lib, db, admin, options=ImportOptions(library_id=shelf.id, book_type_id=novel.id, reviewed=False))

    book = db.query(Book).one()
    assert book.book_type_id == novel.id
    assert book.is_reviewed is False
    assert shelf in book.libraries
    assert any(l.id == novel.library_id for l in book.libraries)


def test_book_type_detection_follows_the_upload_path(lib: CalibreLib, db, admin):
    from backend.models.library import BookType

    lib.add("Comic Strip", formats=("CBZ",))
    lib.add("Manga Page", formats=("CBZ",), content={"CBZ": cbz_bytes("manga", manga=True)})
    lib.add("Plain Prose")
    _run(lib, db, admin)
    slug = {b.title: (db.get(BookType, b.book_type_id).slug if b.book_type_id else None) for b in db.query(Book)}
    assert slug == {"Comic Strip": "comic", "Manga Page": "manga", "Plain Prose": None}


def test_wish_matcher_runs_for_each_new_book(lib: CalibreLib, db, admin, monkeypatch):
    from backend.services import wish_matcher

    seen = []
    monkeypatch.setattr(wish_matcher, "match_on_book_created", lambda db_, book: seen.append(book.title) or [])
    lib.add("Wish One")
    lib.add("Wish Two")
    _run(lib, db, admin)
    assert sorted(seen) == ["Wish One", "Wish Two"]


# ── The plan in the check report ─────────────────────────────────────────────

def test_check_plan_matches_what_the_import_does(lib: CalibreLib, db, admin):
    _mixed(lib)
    lib.add("Half Locked", formats=("EPUB", "MOBI"), content={"MOBI": mobi_bytes(drm=True)})
    plan = check_library(lib.root)["plan"]
    assert plan["books"] == 3 and plan["files"] == 4

    result, _ = _run(lib, db, admin)

    assert result["imported"] == {k: plan[k] for k in ("books", "files", "bytes")}

    # Checked again, nothing is left; a new Calibre book is the whole plan.
    after = check_library(lib.root, db)["plan"]
    assert after == {"books": 0, "files": 0, "bytes": 0, "imported_before": 3,
                     "referenced": {"books": 0, "files": 0, "bytes": 0}, "moved": 0}
    lib.add("Late Arrival")
    assert check_library(lib.root, db)["plan"]["books"] == 1


def test_check_plan_leaves_out_books_deleted_in_tome(lib: CalibreLib, db, admin):
    lib.add("Gone Again")
    _run(lib, db, admin)
    db.delete(db.query(Book).one())
    db.commit()
    db.expire_all()
    plan = check_library(lib.root, db)["plan"]
    assert plan["books"] == 0 and plan["imported_before"] == 1


# ── Schemas ──────────────────────────────────────────────────────────────────

def test_old_library_without_newer_tables(lib: CalibreLib, db, admin):
    lib.add("Old Road", isbn="9780000000002", languages=["eng"])
    lib.script("""
        UPDATE books SET isbn = '9780000000002';
        DROP TABLE identifiers; DROP TABLE languages; DROP TABLE books_languages_link;
        DROP TABLE custom_columns; DROP TABLE annotations; DROP TABLE last_read_positions;
        DROP TABLE books_plugin_data; DROP TABLE library_id;
    """)
    result, _ = _run(lib, db, admin)
    book = db.query(Book).one()
    assert (book.title, book.isbn, book.language) == ("Old Road", "9780000000002", None)
    assert db.query(CalibreImport).one().calibre_library_uuid == "path:" + str(lib.root.resolve())
    again, _ = _run(lib, db, admin)
    assert again["imported"]["books"] == 0


def test_schema_28_library(tmp_path, db, admin):
    lib = CalibreLib(tmp_path / "calibre28", user_version=28)
    lib.add("The Lantern Ledger", "Mara Quill", isbn="9780000000019")
    lib.script("""
        DROP VIEW IF EXISTS meta;
        ALTER TABLE books DROP COLUMN flags;
        ALTER TABLE books DROP COLUMN isbn;
        ALTER TABLE books DROP COLUMN lccn;
    """)
    result, _ = _run(lib, db, admin)
    assert result["imported"]["books"] == 1
    assert db.query(Book).one().isbn == "9780000000019"


# ── The API ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def job(monkeypatch, db, admin):
    """Run the job in the test's session and wait for it in the request."""
    monkeypatch.setattr(calibre_import_job, "_open_db", lambda: db)
    monkeypatch.setattr(calibre_import_job, "_close_db", lambda _db: None)
    monkeypatch.setattr(calibre_import_job, "start",
                        functools.partial(calibre_import_job.start, wait=True))
    calibre_import_job.reset()
    calibre_job.reset()
    yield
    calibre_import_job.cancel()
    with calibre_import_job._lock:
        calibre_import_job._state.update(calibre_import_job._idle())
    calibre_job.reset()


def test_api_imports_and_reports(client, db, lib: CalibreLib, job):
    _mixed(lib)
    idle = client.get("/api/admin/calibre/import").json()
    assert idle["status"] == "idle"
    assert idle["result"] is None and idle["options"] is None
    assert idle["library_writable"] is True and idle["free_bytes"] > 0

    resp = client.post("/api/admin/calibre/import", json={"path": str(lib.root)})
    assert resp.status_code == 202

    data = client.get("/api/admin/calibre/import").json()
    assert data["status"] == "done"
    assert data["path"] == str(lib.root)
    assert data["options"] == {"library_id": None, "book_type_id": None, "reviewed": True, "mode": "copy"}
    assert data["started_at"] and data["finished_at"]
    assert data["error"] is None
    assert data["progress"]["books_done"] == data["progress"]["books_total"] == 2
    assert data["progress"]["current"] is None
    result = data["result"]
    assert result["imported"]["books"] == 2
    assert set(result) == {"mode", "imported", "added_formats", "relinked", "copied_in", "skipped", "failed",
                           "book_ids"}
    assert result["mode"] == "copy"
    assert result["relinked"] == 0
    assert result["copied_in"] == {"books": 0, "files": 0, "bytes": 0}
    assert {s["code"] for s in result["skipped"]} == {"needs_conversion", "not_importable"}
    assert all({"code", "count", "items", "truncated"} <= set(s) for s in result["skipped"])
    assert len(result["book_ids"]) == 2

    assert client.delete("/api/admin/calibre/import").json()["status"] == "idle"


def test_api_writes_audit_entries(client, db, lib: CalibreLib, job):
    from backend.models.audit_log import AuditLog
    import json

    lib.add("Audit Me")
    client.post("/api/admin/calibre/import", json={"path": str(lib.root), "reviewed": False})
    started = db.query(AuditLog).filter(AuditLog.action == "calibre.import_started").one()
    details = json.loads(started.details)
    assert details["path"] == str(lib.root)
    assert details["options"]["reviewed"] is False
    assert details["mode"] == "copy"
    assert details["planned"] == {"books": 1, "files": 1, "bytes": lib.file_of(1).stat().st_size,
                                  "referenced": {"books": 0, "files": 0, "bytes": 0}, "moved": 0}
    finished = db.query(AuditLog).filter(AuditLog.action == "calibre.import_finished").one()
    fin = json.loads(finished.details)
    assert fin["status"] == "done"
    assert fin["mode"] == "copy"
    assert fin["imported"]["books"] == 1
    assert fin["relinked"] == 0


def _reason(resp) -> str:
    assert resp.status_code == 409, resp.text
    return resp.json()["reason"]


def test_api_refusals(client, db, lib: CalibreLib, tmp_path, job, monkeypatch):
    post = lambda **body: client.post("/api/admin/calibre/import", json={"path": str(lib.root), **body})

    # Nothing in the library.
    assert _reason(post()) == "nothing_to_import"
    lib.add("Some Book")

    journal = lib.root / "metadata.db-journal"
    journal.write_bytes(b"\0" * 512)
    assert _reason(post()) == "library_busy"
    journal.unlink()

    real_open = calibre_check.open_library

    def damaged(path, **kw):
        found = real_open(path, **kw)
        found.integrity = ["*** in database main *** Page 7 is never used"]
        return found

    monkeypatch.setattr(calibre_check, "open_library", damaged)
    assert _reason(post()) == "integrity_failed"
    monkeypatch.setattr(calibre_check, "open_library", real_open)

    monkeypatch.setattr(calibre_import, "library_writable", lambda: False)
    assert _reason(post()) == "read_only"
    assert client.get("/api/admin/calibre/import").json()["library_writable"] is False
    monkeypatch.undo()

    monkeypatch.setattr(calibre_import, "free_bytes", lambda: 1000)
    assert _reason(post()) == "no_space"
    monkeypatch.undo()

    # Re-apply the job fixture's patches undone above.
    monkeypatch.setattr(calibre_import_job, "_open_db", lambda: db)
    monkeypatch.setattr(calibre_import_job, "_close_db", lambda _db: None)

    with calibre_import_job._lock:
        calibre_import_job._state["status"] = "running"
    assert _reason(post()) == "running"
    assert _reason(client.post("/api/admin/calibre/check", json={"path": str(lib.root)})) == "running"
    assert client.delete("/api/admin/calibre/import").status_code == 409
    with calibre_import_job._lock:
        calibre_import_job._state["status"] = "idle"

    with calibre_job._lock:
        calibre_job._state["status"] = "running"
    assert _reason(post()) == "running"
    with calibre_job._lock:
        calibre_job._state["status"] = "idle"

    assert db.query(Book).count() == 0


def test_api_untested_schema_needs_confirmation(client, db, tmp_path, job):
    newer = CalibreLib(tmp_path / "newer", user_version=calibre_check.SCHEMA_TESTED_MAX + 3)
    newer.add("Future Shelf")
    resp = client.post("/api/admin/calibre/import", json={"path": str(newer.root)})
    assert _reason(resp) == "schema_untested"
    resp = client.post("/api/admin/calibre/import",
                       json={"path": str(newer.root), "confirm_untested_schema": True})
    assert resp.status_code == 202
    assert db.query(Book).one().title == "Future Shelf"


def test_api_refuses_bad_paths_and_options(client, tmp_path, lib: CalibreLib, job):
    url = "/api/admin/calibre/import"
    assert client.post(url, json={"path": "  "}).status_code == 422
    assert client.post(url, json={"path": "relative/path"}).status_code == 422
    assert client.post(url, json={"path": str(tmp_path / "nope")}).status_code == 404
    (tmp_path / "plain").mkdir()
    assert client.post(url, json={"path": str(tmp_path / "plain")}).status_code == 422
    lib.add("Fine")
    assert client.post(url, json={"path": str(lib.root), "library_id": 9999}).status_code == 422
    assert client.post(url, json={"path": str(lib.root), "book_type_id": 9999}).status_code == 422
    assert calibre_import_job.snapshot()["status"] == "idle"


def test_api_is_admin_only(client, db, lib: CalibreLib, job):
    from backend.core.security import create_access_token, hash_password
    from backend.models.user import User

    member = User(username="member1", email="m@example.org", hashed_password=hash_password("pw-member-1"),
                  role="member", is_admin=False, is_active=True, must_change_password=False)
    db.add(member)
    db.flush()
    headers = {"Authorization": f"Bearer {create_access_token(subject=member.id)}"}
    lib.add("Fine")

    assert client.get("/api/admin/calibre/import", headers=headers).status_code == 403
    assert client.post("/api/admin/calibre/import", json={"path": str(lib.root)}, headers=headers).status_code == 403
    assert client.post("/api/admin/calibre/import/cancel", headers=headers).status_code == 403
    assert client.delete("/api/admin/calibre/import", headers=headers).status_code == 403
    assert db.query(Book).count() == 0


def test_job_cancel_and_status_names(db, admin, lib: CalibreLib, monkeypatch):
    """Cancel while running shows "stopping", then the job ends "cancelled"."""
    import threading

    monkeypatch.setattr(calibre_import_job, "_open_db", lambda: db)
    monkeypatch.setattr(calibre_import_job, "_close_db", lambda _db: None)
    calibre_import_job.reset()
    for title in ("One", "Two", "Three"):
        lib.add(title)
    gate = threading.Event()
    release = threading.Event()
    real = calibre_import.copy_hashed

    def slow(src, folder):
        gate.set()
        release.wait(5)
        return real(src, folder)

    monkeypatch.setattr(calibre_import, "copy_hashed", slow)
    calibre_import_job.start(lib.root, ImportOptions(), {"id": admin.id, "username": admin.username})
    assert gate.wait(5)
    assert calibre_import_job.cancel()["status"] == "stopping"
    assert calibre_import_job.reset() is False
    release.set()
    for _ in range(500):
        state = calibre_import_job.snapshot()
        if state["status"] not in ("running", "stopping"):
            break
        threading.Event().wait(0.01)
    assert state["status"] == "cancelled"
    assert state["result"]["imported"]["books"] == 1
    assert calibre_import_job.reset() is True


def test_check_report_carries_the_plan(lib: CalibreLib):
    calibre_id = lib.add("Planned", formats=("EPUB", "PDF", "AZW3"))
    plan = check_library(lib.root)["plan"]
    size = lib.file_of(calibre_id, "EPUB").stat().st_size + lib.file_of(calibre_id, "PDF").stat().st_size
    assert plan == {"books": 1, "files": 2, "bytes": size, "imported_before": 0,
                    "referenced": {"books": 0, "files": 0, "bytes": 0}, "moved": 0}


# ── A library made by Calibre itself (skipped where Calibre is not installed) ─

@pytest.mark.skipif(shutil.which("calibredb") is None, reason="Calibre is not installed")
def test_import_from_a_library_made_by_calibredb(tmp_path, db, admin, tome_dirs):
    src = tmp_path / "src"
    src.mkdir()
    (src / "one.epub").write_bytes(epub_bytes("Real One"))
    (src / "two.txt").write_text("plain text book")
    root = tmp_path / "real"
    env = {**os.environ, "CALIBRE_CONFIG_DIRECTORY": str(tmp_path / "cfg")}
    for args in (
        ["-t", "Real One", "-a", "Ann Author & Bo Writer", "-s", "Saga", "-S", "3",
         "--tags", "Alpha,Beta", "--languages", "eng", "--isbn", "9780000000019", str(src / "one.epub")],
        ["-t", "Real Two", "-a", "Cy Third", str(src / "two.txt")],
    ):
        subprocess.run(["calibredb", "add", "--with-library", str(root), *args],
                       check=True, capture_output=True, env=env, timeout=120)
    lib = calibre_check.open_library(root)
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}

    result, _ = run_import(root, db, ImportOptions(), user_id=admin.id)

    assert {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")} == before
    assert result["imported"]["books"] == 1
    assert skipped(result)["needs_conversion"]["count"] == 1
    book = db.query(Book).one()
    assert book.title == "Real One"
    assert book.author == "Ann Author, Bo Writer"
    assert (book.series, book.series_index) == ("Saga", 3.0)
    assert book.isbn == "9780000000019"
    assert book.language == "en"
    assert sorted(t.tag for t in book.tags) == ["Alpha", "Beta"]
    assert db.query(CalibreImport).one().calibre_library_uuid == lib.library_uuid


# ══ Import by reference ══════════════════════════════════════════════════════

def _ref(lib: CalibreLib, db, admin, **kwargs):
    options = kwargs.pop("options", None) or ImportOptions(mode="reference")
    return run_import(lib.root, db, options, user_id=admin.id, **kwargs)


def _copy(lib: CalibreLib, db, admin, **kwargs):
    return run_import(lib.root, db, ImportOptions(mode="copy"), user_id=admin.id, **kwargs)


def rename_in_calibre(lib: CalibreLib, calibre_id: int, new_title: str, *, content: dict | None = None) -> None:
    """What Calibre does when a title is edited: the folder and the files get
    the new name, books.path and data.name follow."""
    from tests.calibre_lib import connect

    con = connect(lib.db_path)
    rel = con.execute("SELECT path FROM books WHERE id = ?", (calibre_id,)).fetchone()[0]
    rows = con.execute("SELECT format, name FROM data WHERE book = ?", (calibre_id,)).fetchall()
    con.close()
    author = rel.split("/")[0]
    new_rel = f"{author}/{new_title} ({calibre_id})"
    new_name = f"{new_title} - {author}"
    old_folder, new_folder = lib.root / rel, lib.root / new_rel
    old_folder.rename(new_folder)
    for fmt, name in rows:
        target = new_folder / f"{new_name}.{fmt.lower()}"
        (new_folder / f"{name}.{fmt.lower()}").rename(target)
        if content and fmt in content:
            target.write_bytes(content[fmt])
    lib.sql("UPDATE books SET path = ?, title = ? WHERE id = ?", new_rel, new_title, calibre_id)
    lib.sql("UPDATE data SET name = ? WHERE book = ?", new_name, calibre_id)


def everything_under(root: Path) -> set[Path]:
    return set(root.rglob("*"))


def test_reference_import_uses_the_files_where_they_are(lib: CalibreLib, db, admin, tome_dirs):
    one = lib.add("Lamp One", series="Lamps", series_index=1, formats=("EPUB", "PDF"))
    two = lib.add("Lamp Two", series="Lamps", series_index=2)
    lib.add("Locked Door", content={"EPUB": epub_bytes(drm=True)})
    lib.add("Kindle Only", formats=("AZW3",))
    before = lib.fingerprint()

    result, cancelled = _ref(lib, db, admin)

    assert cancelled is False
    assert lib.fingerprint() == before
    assert everything_under(tome_dirs) == set()  # not even a folder
    assert result["mode"] == "reference"
    assert result["imported"]["books"] == 2 and result["imported"]["files"] == 3
    assert result["relinked"] == 0
    assert result["copied_in"] == {"books": 0, "files": 0, "bytes": 0}
    assert result["failed"]["count"] == 0
    assert {s["code"] for s in result["skipped"]} == {"needs_conversion", "not_importable"}

    files = db.query(BookFile).all()
    assert len(files) == 3 and all(f.external for f in files)
    expected = {str(lib.file_of(one, "EPUB").resolve()), str(lib.file_of(one, "PDF").resolve()),
                str(lib.file_of(two).resolve())}
    assert {f.file_path for f in files} == expected
    for f in files:
        assert f.content_hash == sha(Path(f.file_path))
        assert f.file_size == Path(f.file_path).stat().st_size
    rows = db.query(CalibreImport).all()
    assert {r.outcome for r in rows} == {"referenced"}
    assert result["imported"]["bytes"] == sum(f.file_size for f in files)


def test_reference_import_takes_the_same_metadata_as_a_copy(lib: CalibreLib, tmp_path, db, admin):
    def add(target: CalibreLib) -> None:
        target.add("The Copper Orchard", authors=["Ida Fenwick", "Tom Ashgrove"], formats=("EPUB", "PDF"),
                   series="Orchard Tales", series_index=2, isbn="978-0-00-000001-9", tags=["Fantasy"],
                   comments="<p>First &amp; best.</p>", publisher="Lantern Press", languages=["eng"],
                   pubdate="2015-03-04 00:00:00+00:00")
        target.add("Comic Strip", formats=("CBZ",), cover=False)

    add(lib)
    other = CalibreLib(tmp_path / "calibre-copy")
    other.add("Shift The Ids")  # so the generated files differ from lib's
    add(other)
    _ref(lib, db, admin)
    referenced = {b.title: b for b in db.query(Book)}
    _copy(other, db, admin)  # same metadata, different bytes (book ids differ in the files)
    fields = ("author", "series", "series_index", "isbn", "publisher", "description", "language", "year",
              "is_reviewed", "book_type_id", "page_count", "word_count")
    for title in ("The Copper Orchard", "Comic Strip"):  # an EPUB + PDF book, a CBZ
        pair = db.query(Book).filter(Book.title == title).order_by(Book.id).all()
        assert len(pair) == 2
        a, b = pair
        assert a.id == referenced[title].id
        assert {k: getattr(a, k) for k in fields} == {k: getattr(b, k) for k in fields}
        assert sorted(t.tag for t in a.tags) == sorted(t.tag for t in b.tags)
        assert sorted(l.id for l in a.libraries) == sorted(l.id for l in b.libraries)
        assert a.cover_path and (settings.covers_dir / a.cover_path).is_file()
        assert all(f.external for f in a.files) and not any(f.external for f in b.files)


def test_reference_import_from_a_read_only_library_into_a_read_only_tome_library(
        lib: CalibreLib, db, admin, tome_dirs):
    _mixed(lib)
    paths = [lib.root, *lib.root.rglob("*"), tome_dirs]
    modes = {p: p.stat().st_mode for p in paths}
    for p in paths:
        p.chmod(modes[p] & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        before = lib.fingerprint()
        assert calibre_import.library_writable() is False
        plan = calibre_import.preflight(lib.root, db, mode="reference")
        assert plan["books"] == 3
        with pytest.raises(calibre_import.ImportRefused) as exc:
            calibre_import.preflight(lib.root, db, mode="copy")
        assert exc.value.reason == "read_only"
        result, _ = _ref(lib, db, admin)
        assert lib.fingerprint() == before
        assert result["imported"]["books"] == 2
        assert result["failed"]["count"] == 0
        assert everything_under(tome_dirs) == set()
    finally:
        for p in paths:
            p.chmod(modes[p])


def test_second_reference_run_imports_nothing(lib: CalibreLib, db, admin, tome_dirs):
    _mixed(lib)
    _ref(lib, db, admin)
    rows_before = {(f.id, f.file_path, f.content_hash) for f in db.query(BookFile)}
    before = lib.fingerprint()

    result, _ = _ref(lib, db, admin)

    assert result["imported"] == {"books": 0, "files": 0, "bytes": 0}
    assert result["relinked"] == 0
    assert skipped(result)["imported_before"]["count"] == 2
    assert {(f.id, f.file_path, f.content_hash) for f in db.query(BookFile)} == rows_before
    assert lib.fingerprint() == before
    with pytest.raises(calibre_import.ImportRefused) as exc:
        calibre_import.preflight(lib.root, db, mode="reference")
    assert exc.value.reason == "nothing_to_import"


def test_reference_dedupes_against_a_file_tome_has(lib: CalibreLib, db, admin, tome_dirs):
    calibre_id = lib.add("Iron Meadow", formats=("EPUB", "PDF"))
    existing_file = tome_dirs / "own" / "iron.epub"
    existing_file.parent.mkdir()
    shutil.copy(lib.file_of(calibre_id, "EPUB"), existing_file)
    existing = _tome_book(db, admin, existing_file)

    result, _ = _ref(lib, db, admin)

    assert db.query(Book).count() == 1
    assert result["imported"]["books"] == 0 and result["added_formats"] == 1
    assert skipped(result)["already_in_tome"]["items"][0]["formats"] == ["EPUB"]
    db.refresh(existing)
    by_fmt = {f.format: f for f in existing.files}
    assert by_fmt["epub"].external is False and Path(by_fmt["epub"].file_path) == existing_file
    assert by_fmt["pdf"].external is True
    assert by_fmt["pdf"].file_path == str(lib.file_of(calibre_id, "PDF").resolve())
    outcomes = {r.format: r.outcome for r in db.query(CalibreImport)}
    assert outcomes == {"EPUB": "already_in_tome", "PDF": "referenced"}


def test_reference_duplicate_inside_calibre_is_used_once(lib: CalibreLib, db, admin):
    data = epub_bytes("Same Bytes")
    lib.add("Twin A", content={"EPUB": data})
    lib.add("Twin B", content={"EPUB": data})
    result, _ = _ref(lib, db, admin)
    assert result["imported"]["books"] == 1
    assert skipped(result)["already_in_tome"]["count"] == 1
    assert db.query(BookFile).count() == 1


# ── Tome never changes a referenced file ─────────────────────────────────────

def test_download_of_a_referenced_book(client, db, admin, lib: CalibreLib, tome_dirs):
    calibre_id = lib.add("Glass Rivers", formats=("PDF",))
    _ref(lib, db, admin)
    book = db.query(Book).one()
    bf = book.files[0]
    before = lib.fingerprint()
    data_before = everything_under(settings.data_dir)

    resp = client.get(f"/api/books/{book.id}/download/{bf.id}")

    assert resp.status_code == 200
    assert resp.content.startswith(b"%PDF")
    assert lib.fingerprint() == before
    assert everything_under(tome_dirs) == set()
    baked = settings.data_dir / "baked"
    assert all(p == baked or baked in p.parents for p in everything_under(settings.data_dir) - data_before)
    detail = client.get(f"/api/books/{book.id}").json()
    assert [f["external"] for f in detail["files"]] == [True]
    assert lib.file_of(calibre_id, "PDF").is_file()


def _ref_books(lib: CalibreLib, db, admin, titles, **options):
    ids = [lib.add(t, formats=("EPUB", "PDF")) for t in titles]
    _ref(lib, db, admin, options=ImportOptions(mode="reference", **options))
    return ids


def test_deleting_referenced_books_leaves_calibre_alone(client, db, admin, lib: CalibreLib):
    ids = _ref_books(lib, db, admin, ["Moth One", "Moth Two", "Moth Three"])
    before = lib.fingerprint()
    books = {b.title: b.id for b in db.query(Book)}

    assert client.delete(f"/api/books/{books['Moth One']}").status_code == 204
    resp = client.post("/api/books/bulk-delete", json={"book_ids": [books["Moth Two"], books["Moth Three"]]})
    assert resp.status_code == 200, resp.text

    assert db.query(Book).count() == 0 and db.query(BookFile).count() == 0
    assert lib.fingerprint() == before
    for calibre_id in ids:
        assert lib.file_of(calibre_id, "EPUB").is_file() and lib.file_of(calibre_id, "PDF").is_file()
    # Deleted in Tome: the next run does not bring them back.
    result, _ = _ref(lib, db, admin)
    assert skipped(result)["removed_in_tome"]["count"] == 3


def test_bindery_reject_of_an_unreviewed_referenced_book(client, db, admin, lib: CalibreLib):
    (calibre_id,) = _ref_books(lib, db, admin, ["Pending Moth"], reviewed=False)
    book = db.query(Book).one()
    assert book.is_reviewed is False
    before = lib.fingerprint()

    resp = client.delete(f"/api/bindery/reject/{book.id}")

    assert resp.status_code == 200, resp.text
    assert db.query(Book).count() == 0
    assert lib.fingerprint() == before
    assert lib.file_of(calibre_id).is_file()


def test_reorganize_and_library_health_leave_referenced_files_alone(client, db, admin, lib: CalibreLib, tome_dirs):
    calibre_id = lib.add("Quiet Ferry", formats=("EPUB", "PDF"))
    _ref(lib, db, admin)
    book = db.query(Book).one()
    before = lib.fingerprint()

    health = client.get("/api/books/library-health").json()
    assert health["misplaced_count"] == 0 and health["missing_count"] == 0
    assert health["total_files"] == 2

    ids = [f.id for f in book.files]
    resp = client.post("/api/books/reorganize", json={"file_ids": ids})
    assert resp.status_code == 200
    body = resp.json()
    assert body["moved"] == [] and body["errors"] == []
    assert sorted(s["file_id"] for s in body["skipped"]) == sorted(ids)
    assert lib.fingerprint() == before
    assert everything_under(tome_dirs) == set()

    # A referenced file that is gone (here: moved by hand) is still listed as missing.
    epub = lib.file_of(calibre_id, "EPUB")
    epub.rename(epub.with_name("elsewhere.epub"))
    health = client.get("/api/books/library-health").json()
    assert health["misplaced_count"] == 0
    assert [(m["format"], m["external"]) for m in health["missing"]] == [("epub", True)]
    assert health["missing"][0]["path"] == str(epub.resolve())


# ── Calibre moved a file: re-link ────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["reference", "copy"])
def test_a_renamed_book_is_relinked(lib: CalibreLib, db, admin, tome_dirs, mode):
    moved_id = lib.add("Old Name", formats=("EPUB", "PDF"))
    lib.add("Stays Put")
    _ref(lib, db, admin)
    book = db.query(Book).filter(Book.title == "Old Name").one()
    hashes = {f.format: f.content_hash for f in book.files}
    rename_in_calibre(lib, moved_id, "New Name")

    report = check_library(lib.root, db)
    assert report["plan"]["moved"] == 2
    moved = codes(report)["reference_moved"]
    assert moved["severity"] == "warning" and moved["count"] == 2
    assert {i["format"] for i in moved["items"]} == {"EPUB", "PDF"}
    assert all(i["title"] == "New Name" for i in moved["items"])
    before = lib.fingerprint()

    result, _ = run_import(lib.root, db, ImportOptions(mode=mode), user_id=admin.id)

    assert result["relinked"] == 2
    assert result["failed"]["count"] == 0
    assert lib.fingerprint() == before
    db.expire_all()
    book = db.get(Book, book.id)
    by_fmt = {f.format: f for f in book.files}
    if mode == "reference":
        assert by_fmt["epub"].file_path == str(lib.file_of(moved_id, "EPUB").resolve())
        assert by_fmt["pdf"].file_path == str(lib.file_of(moved_id, "PDF").resolve())
        assert all(f.external for f in book.files)
        assert result["copied_in"]["files"] == 0
    else:
        # Re-linked, then brought in from the new place.
        assert result["copied_in"] == {"books": 2, "files": 3, "bytes": result["copied_in"]["bytes"]}
        assert not any(f.external for f in db.query(BookFile))
        assert Path(by_fmt["epub"].file_path).read_bytes() == lib.file_of(moved_id, "EPUB").read_bytes()
    assert {f.format: f.content_hash for f in book.files} == hashes  # same size: not re-hashed
    assert check_library(lib.root, db)["plan"]["moved"] == 0
    assert "reference_moved" not in codes(check_library(lib.root, db))


def test_relink_rehashes_when_the_size_changed(lib: CalibreLib, db, admin):
    from backend.models.ko_stats import KoHash

    calibre_id = lib.add("Grown Book")
    _ref(lib, db, admin)
    bf = db.query(BookFile).one()
    new_bytes = epub_bytes("Grown Book, second edition with more words")
    rename_in_calibre(lib, calibre_id, "Grown Book Revised", content={"EPUB": new_bytes})

    result, _ = _ref(lib, db, admin)

    assert result["relinked"] == 1
    db.refresh(bf)
    assert bf.file_size == len(new_bytes)
    assert bf.content_hash == hashlib.sha256(new_bytes).hexdigest()
    from backend.services.ko_hash import ko_partial_md5
    md5s = {k.ko_partial_md5 for k in db.query(KoHash).filter(KoHash.book_id == bf.book_id)}
    assert ko_partial_md5(Path(bf.file_path)) in md5s


def test_a_relink_clash_fails_one_book_not_the_run(lib: CalibreLib, db, admin, tome_dirs):
    a = lib.add("Clash Alpha")
    b = lib.add("Clash Beta")
    _ref(lib, db, admin)
    rename_in_calibre(lib, a, "Clash Alpha Renamed")
    rename_in_calibre(lib, b, "Clash Beta Renamed")
    # Something else in Tome already holds Alpha's new path.
    squatter = Book(title="Squatter", author="Nobody", status="active", added_by=admin.id)
    db.add(squatter)
    db.flush()
    db.add(BookFile(book_id=squatter.id, file_path=str(lib.file_of(a).resolve()), format="epub"))
    db.commit()

    result, _ = _ref(lib, db, admin)

    assert result["failed"]["count"] == 1
    assert result["failed"]["items"][0]["title"] == "Clash Alpha Renamed"
    assert result["relinked"] == 1
    beta = db.query(Book).filter(Book.title == "Clash Beta").one()
    assert beta.files[0].file_path == str(lib.file_of(b).resolve())


def test_a_book_gone_from_calibre_is_left_alone(client, lib: CalibreLib, db, admin):
    keep = lib.add("Still Here")
    gone = lib.add("Gone Away", formats=("EPUB", "PDF"))
    half = lib.add("Half Gone", formats=("EPUB", "PDF"))
    _ref(lib, db, admin)
    gone_folder = lib.file_of(gone).parent
    half_pdf = lib.file_of(half, "PDF")
    # What Calibre does when a book or a format is removed there.
    shutil.rmtree(gone_folder)
    lib.sql("DELETE FROM books WHERE id = ?", gone)
    half_pdf.unlink()
    lib.sql("DELETE FROM data WHERE book = ? AND format = 'PDF'", half)

    report = check_library(lib.root, db)
    found = codes(report)["reference_gone"]
    assert found["severity"] == "warning" and found["count"] == 3
    assert sorted((i["title"], i["format"]) for i in found["items"]) == [
        ("Gone Away", "EPUB"), ("Gone Away", "PDF"), ("Half Gone", "PDF")]
    assert all(i["tome_book_id"] for i in found["items"])
    assert report["plan"]["referenced"]["files"] == 2  # Still Here + Half Gone's EPUB
    before = lib.fingerprint()

    result, _ = _ref(lib, db, admin)

    assert result["failed"]["count"] == 0
    assert lib.fingerprint() == before
    titles = sorted(b.title for b in db.query(Book))
    assert titles == ["Gone Away", "Half Gone", "Still Here"]
    gone_book = db.query(Book).filter(Book.title == "Gone Away").one()
    assert len(gone_book.files) == 2 and all(f.external for f in gone_book.files)
    health = client.get("/api/books/library-health").json()
    assert health["missing_count"] == 3
    assert lib.file_of(keep).is_file()


# ── A copy run over referenced files ─────────────────────────────────────────

def test_copy_run_brings_referenced_files_in(lib: CalibreLib, db, admin, tome_dirs):
    one = lib.add("Bright Tower", series="Towers", series_index=1, formats=("EPUB", "PDF"))
    two = lib.add("Dim Tower", series="Towers", series_index=2)
    _ref(lib, db, admin)
    ids_before = {f.id for f in db.query(BookFile)}
    plan = check_library(lib.root, db)["plan"]
    before = lib.fingerprint()
    assert plan["books"] == 0
    assert plan["referenced"]["books"] == 2 and plan["referenced"]["files"] == 3

    preflight = calibre_import.preflight(lib.root, db, mode="copy")
    assert preflight["referenced"] == plan["referenced"]
    result, _ = _copy(lib, db, admin)

    assert result["copied_in"] == plan["referenced"]
    assert result["imported"] == {"books": 0, "files": 0, "bytes": 0}
    assert result["relinked"] == 0
    assert "imported_before" not in skipped(result)
    assert lib.fingerprint() == before
    assert no_temp_files(tome_dirs)
    files = db.query(BookFile).all()
    assert {f.id for f in files} == ids_before  # the same rows, now pointing at the copies
    for f in files:
        assert f.external is False
        assert Path(f.file_path).is_relative_to(tome_dirs.resolve())
        assert f.content_hash == sha(Path(f.file_path))
    assert library_files(tome_dirs) == {Path(f.file_path) for f in files}
    assert {r.outcome for r in db.query(CalibreImport)} == {"imported"}
    for calibre_id in (one, two):
        assert lib.file_of(calibre_id).is_file()
    # Placed where library health expects it.
    from backend.api.books import library_health
    assert library_health(db=db, current_user=admin)["misplaced_count"] == 0

    again, _ = _copy(lib, db, admin)
    assert again["copied_in"]["files"] == 0 and skipped(again)["imported_before"]["count"] == 2
    with pytest.raises(calibre_import.ImportRefused) as exc:
        calibre_import.preflight(lib.root, db, mode="copy")
    assert exc.value.reason == "nothing_to_import"


def test_a_failed_bring_in_leaves_no_temp_and_keeps_the_reference(lib: CalibreLib, db, admin, tome_dirs, monkeypatch):
    calibre_id = lib.add("Fragile Tower")
    _ref(lib, db, admin)
    before = lib.fingerprint()
    real = calibre_import.place_new

    def crash(tmp, dest):
        raise OSError("power went out")

    monkeypatch.setattr(calibre_import, "place_new", crash)
    result, _ = _copy(lib, db, admin)

    assert result["failed"]["count"] == 1
    assert result["copied_in"]["files"] == 0
    assert no_temp_files(tome_dirs) and library_files(tome_dirs) == set()
    bf = db.query(BookFile).one()
    db.refresh(bf)
    assert bf.external is True and bf.file_path == str(lib.file_of(calibre_id).resolve())
    assert db.query(CalibreImport).one().outcome == "referenced"
    assert lib.fingerprint() == before

    monkeypatch.setattr(calibre_import, "place_new", real)
    result, _ = _copy(lib, db, admin)
    assert result["copied_in"]["files"] == 1
    db.refresh(bf)
    assert bf.external is False


def test_copy_run_does_not_bring_back_a_book_deleted_in_tome(lib: CalibreLib, db, admin, tome_dirs):
    from backend.api.books import _delete_book_record

    lib.add("Paper Tower")
    _ref(lib, db, admin)
    _delete_book_record(db.query(Book).one(), db, admin)
    db.expire_all()
    assert check_library(lib.root, db)["plan"]["referenced"]["files"] == 0
    result, _ = _copy(lib, db, admin)
    assert db.query(Book).count() == 0 and result["copied_in"]["files"] == 0
    assert library_files(tome_dirs) == set()


def test_check_plan_matches_what_reference_runs_do(lib: CalibreLib, db, admin):
    _mixed(lib)
    plan = check_library(lib.root, db)["plan"]
    result, _ = _ref(lib, db, admin)
    assert result["imported"] == {k: plan[k] for k in ("books", "files", "bytes")}
    after = check_library(lib.root, db)["plan"]
    assert after["books"] == 0 and after["imported_before"] == 2
    assert after["referenced"] == result["imported"]
    assert after["moved"] == 0


def codes(report: dict) -> dict[str, dict]:
    return {f["code"]: f for f in report["findings"]}


# ── The API, by reference ────────────────────────────────────────────────────

def test_api_mode_must_be_copy_or_reference(client, lib: CalibreLib, job):
    lib.add("Fine")
    resp = client.post("/api/admin/calibre/import", json={"path": str(lib.root), "mode": "link"})
    assert resp.status_code == 422
    assert calibre_import_job.snapshot()["status"] == "idle"
    with pytest.raises(ValueError):
        ImportOptions(mode="move")


def test_api_reference_import(client, db, lib: CalibreLib, job, monkeypatch, tome_dirs):
    from backend.models.audit_log import AuditLog
    import json

    lib.add("Audit Lamp", formats=("EPUB", "PDF"))
    # Neither applies to a run that writes nothing into Tome's library.
    monkeypatch.setattr(calibre_import, "library_writable", lambda: False)
    monkeypatch.setattr(calibre_import, "free_bytes", lambda: 1000)

    resp = client.post("/api/admin/calibre/import", json={"path": str(lib.root), "mode": "reference"})
    assert resp.status_code == 202, resp.text

    data = client.get("/api/admin/calibre/import").json()
    assert data["status"] == "done"
    assert data["options"]["mode"] == "reference"
    assert data["library_writable"] is False and data["free_bytes"] == 1000
    result = data["result"]
    assert result["mode"] == "reference"
    assert result["imported"]["books"] == 1 and result["imported"]["files"] == 2
    assert result["relinked"] == 0 and result["copied_in"] == {"books": 0, "files": 0, "bytes": 0}
    assert everything_under(tome_dirs) == set()

    started = json.loads(db.query(AuditLog).filter(AuditLog.action == "calibre.import_started").one().details)
    assert started["mode"] == "reference" and started["options"]["mode"] == "reference"
    finished = json.loads(db.query(AuditLog).filter(AuditLog.action == "calibre.import_finished").one().details)
    assert finished["mode"] == "reference"
    assert finished["relinked"] == 0 and finished["copied_in"]["files"] == 0

    # Nothing new, nothing moved: a second reference run is refused ...
    client.delete("/api/admin/calibre/import")
    assert _reason(client.post("/api/admin/calibre/import",
                               json={"path": str(lib.root), "mode": "reference"})) == "nothing_to_import"
    # ... a copy run still has the referenced files to bring in, if it may write.
    assert _reason(client.post("/api/admin/calibre/import", json={"path": str(lib.root)})) == "read_only"
    monkeypatch.setattr(calibre_import, "library_writable", lambda: True)
    assert _reason(client.post("/api/admin/calibre/import", json={"path": str(lib.root)})) == "no_space"


def test_api_copy_space_check_counts_referenced_bytes(client, db, admin, lib: CalibreLib, job, monkeypatch):
    lib.add("Big Lamp", formats=("PDF",), content={"PDF": b"%PDF-1.4\n" + b"x" * 300_000})
    _ref(lib, db, admin)
    lib.add("Small Lamp")
    plan = calibre_import.preflight(lib.root, db, mode="copy")
    new_only = calibre_import.space_needed(plan["bytes"])
    assert calibre_import.space_needed(plan["bytes"] + plan["referenced"]["bytes"]) > new_only
    monkeypatch.setattr(calibre_import, "SPACE_MARGIN_MIN", 0)
    monkeypatch.setattr(calibre_import, "free_bytes", lambda: plan["bytes"] + 10)
    assert _reason(client.post("/api/admin/calibre/import", json={"path": str(lib.root)})) == "no_space"
    resp = client.post("/api/admin/calibre/import", json={"path": str(lib.root), "mode": "reference"})
    assert resp.status_code == 202


def test_api_moved_files_are_work_for_a_reference_run(client, db, admin, lib: CalibreLib, job):
    calibre_id = lib.add("Wandering Lamp")
    _ref(lib, db, admin)
    rename_in_calibre(lib, calibre_id, "Wandering Lamp Renamed")
    plan = calibre_import.preflight(lib.root, db, mode="reference")
    assert plan["moved"] == 1 and plan["books"] == 0
    resp = client.post("/api/admin/calibre/import", json={"path": str(lib.root), "mode": "reference"})
    assert resp.status_code == 202
    assert client.get("/api/admin/calibre/import").json()["result"]["relinked"] == 1


# ── book_files.external on an existing install ───────────────────────────────

def test_startup_adds_the_external_column_to_an_old_book_files_table():
    from sqlalchemy import create_engine, text

    from backend.main import migrate_book_file_external

    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(text(
            "CREATE TABLE book_files (id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, file_path TEXT NOT NULL UNIQUE, "
            "format VARCHAR(16) NOT NULL, file_size INTEGER, content_hash VARCHAR(64), added_at DATETIME NOT NULL)"))
        conn.execute(text("INSERT INTO book_files (book_id, file_path, format, added_at) "
                          "VALUES (1, '/books/a.epub', 'epub', '2026-11-01 10:00:00')"))
        conn.commit()
        migrate_book_file_external(conn)
        migrate_book_file_external(conn)  # idempotent
        assert conn.execute(text("SELECT external FROM book_files")).scalar() == 0
        # An older Tome writing to the migrated table does not name the column.
        conn.execute(text("INSERT INTO book_files (book_id, file_path, format, added_at) "
                          "VALUES (1, '/books/b.epub', 'epub', '2026-11-02 10:00:00')"))
        assert [r[0] for r in conn.execute(text("SELECT external FROM book_files ORDER BY id"))] == [0, 0]

    # Read through the model, an old row is external = False.
    from sqlalchemy.orm import Session as _Session

    engine2 = create_engine("sqlite://")
    with engine2.connect() as conn:
        conn.execute(text(
            "CREATE TABLE book_files (id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, file_path TEXT NOT NULL UNIQUE, "
            "format VARCHAR(16) NOT NULL, file_size INTEGER, content_hash VARCHAR(64), added_at DATETIME NOT NULL)"))
        conn.execute(text("INSERT INTO book_files (book_id, file_path, format, added_at) "
                          "VALUES (1, '/books/a.epub', 'epub', '2026-11-01 10:00:00')"))
        conn.commit()
        migrate_book_file_external(conn)
    with _Session(engine2) as session:
        assert session.query(BookFile).one().external is False
