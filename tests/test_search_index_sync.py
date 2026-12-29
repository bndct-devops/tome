"""Every path that adds, changes or removes a book keeps the search index
(``books_fts``) in step, so search finds the book without a restart (#372).

Covered here: Bindery accept, auto-import (ingest and the metadata it applies
afterwards) and the duplicate merge. All titles and names are invented.
"""
import asyncio
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.models.book import Book
from backend.services.fts import index_book
from backend.services.metadata_fetch import FetchResult, MetadataCandidate


# ── Helpers ───────────────────────────────────────────────────────────────────

def _indexed_ids(db: Session) -> set[int]:
    return {r[0] for r in db.execute(text("SELECT rowid FROM books_fts")).fetchall()}


def _active_ids(db: Session) -> set[int]:
    return {r[0] for r in db.execute(text("SELECT id FROM books WHERE status = 'active'")).fetchall()}


def _fts_row(db: Session, book_id: int) -> dict | None:
    row = db.execute(
        text("SELECT title, author, series, description, tags FROM books_fts WHERE rowid = :id"),
        {"id": book_id},
    ).mappings().first()
    return dict(row) if row else None


def _search(client: TestClient, q: str) -> set[int]:
    resp = client.get("/api/books", params={"q": q})
    assert resp.status_code == 200, resp.text
    return {b["id"] for b in resp.json()}


def _assert_in_step(db: Session) -> None:
    """The index holds exactly the active books: what the startup check
    compares, so a healthy index needs no rebuild."""
    assert _indexed_ids(db) == _active_ids(db)


@pytest.fixture()
def dirs(tmp_path: Path, monkeypatch):
    bindery = tmp_path / "bindery"
    library = tmp_path / "library"
    data = tmp_path / "data"
    for d in (bindery, library, data):
        d.mkdir()
    monkeypatch.setattr("backend.core.config.settings.incoming_dir", bindery)
    monkeypatch.setattr("backend.core.config.settings.library_dir", library)
    monkeypatch.setattr("backend.core.config.settings.data_dir", data)
    return bindery, library


def _drop(bindery: Path, name: str, payload: bytes = b"PK\x03\x04 invented") -> Path:
    """A file in the Bindery, old enough for auto-import to take it."""
    path = bindery / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    old = time.time() - 3600
    os.utime(path, (old, old))
    return path


# ── Bindery accept ────────────────────────────────────────────────────────────

class TestBinderyAccept:
    @pytest.fixture(autouse=True)
    def _no_parsing(self, monkeypatch):
        monkeypatch.setattr("backend.api.bindery.extract_metadata", lambda *a, **kw: {})
        hashes = iter(f"hash-{n}" for n in range(100))
        monkeypatch.setattr("backend.api.bindery.sha256_file", lambda *a: next(hashes))

    def _accept(self, client: TestClient, *items: dict) -> list[int]:
        resp = client.post("/api/bindery/accept", json={"files": list(items)})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["errors"] == []
        return [a["book_id"] for a in body["accepted"]]

    def test_accepted_book_is_found_by_every_indexed_field(
        self, client: TestClient, dirs, db: Session
    ):
        bindery, _ = dirs
        _drop(bindery, "Saltglass Harbour.cbz")
        (book_id,) = self._accept(client, {
            "path": "Saltglass Harbour.cbz",
            "title": "Saltglass Harbour",
            "author": "Ines Varrow",
            "series": "Tidewardens",
            "series_index": 1.0,
            "description": "A lighthouse keeper charts the drowned quarter.",
            "tags": ["  maritime ", "slowburn", "  "],
            "content_type": "volume",
        })

        assert _search(client, "Saltglass") == {book_id}       # title
        assert _search(client, "Varrow") == {book_id}          # author
        assert _search(client, "Tidewardens") == {book_id}     # series
        assert _search(client, "lighthouse") == {book_id}      # description
        assert _search(client, "maritime") == {book_id}        # tag
        assert _search(client, "slowburn") == {book_id}        # second tag
        assert _search(client, "saltglass varrow") == {book_id}  # two terms
        assert _search(client, "nothinglikeit") == set()

        row = _fts_row(db, book_id)
        assert row == {
            "title": "Saltglass Harbour",
            "author": "Ines Varrow",
            "series": "Tidewardens",
            "description": "A lighthouse keeper charts the drowned quarter.",
            "tags": "maritime slowburn",
        }
        _assert_in_step(db)

    def test_minimal_accept_without_optional_fields(self, client: TestClient, dirs, db: Session):
        bindery, _ = dirs
        _drop(bindery, "Quillmere.cbz")
        (book_id,) = self._accept(client, {
            "path": "Quillmere.cbz", "title": "Quillmere", "content_type": "volume",
        })
        assert _search(client, "Quillmere") == {book_id}
        assert _fts_row(db, book_id) == {
            "title": "Quillmere", "author": "", "series": "", "description": "", "tags": "",
        }
        _assert_in_step(db)

    def test_several_files_in_one_accept_are_all_indexed(
        self, client: TestClient, dirs, db: Session
    ):
        bindery, _ = dirs
        names = ["Emberline v01.cbz", "Emberline v02.cbz", "Emberline v03.cbz"]
        for n in names:
            _drop(bindery, n)
        ids = self._accept(client, *[
            {"path": n, "title": f"Emberline, Vol. {i}", "series": "Emberline",
             "series_index": float(i), "content_type": "volume"}
            for i, n in enumerate(names, start=1)
        ])
        assert len(ids) == 3
        assert _search(client, "Emberline") == set(ids)
        _assert_in_step(db)

    def test_short_and_accented_terms_find_an_accepted_book(
        self, client: TestClient, dirs, db: Session
    ):
        bindery, _ = dirs
        _drop(bindery, "Ölmühle.cbz")
        (book_id,) = self._accept(client, {
            "path": "Ölmühle.cbz", "title": "Die Ölmühle am Xu", "content_type": "volume",
        })
        assert _search(client, "olmuhle") == {book_id}   # accent folding
        assert _search(client, "Xu") == {book_id}        # under three characters

    def test_failed_file_leaves_no_index_row(self, client: TestClient, dirs, db: Session):
        """A file that is not there is reported and nothing is indexed for it."""
        bindery, _ = dirs
        _drop(bindery, "Present.cbz")
        resp = client.post("/api/bindery/accept", json={"files": [
            {"path": "Missing.cbz", "title": "Missing Volume", "content_type": "volume"},
            {"path": "Present.cbz", "title": "Present Volume", "content_type": "volume"},
        ]})
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["errors"]) == 1
        (book_id,) = [a["book_id"] for a in body["accepted"]]
        assert _search(client, "Volume") == {book_id}
        _assert_in_step(db)

    def test_edit_after_accept_replaces_the_row(self, client: TestClient, dirs, db: Session):
        """The accept writes the row once; a later edit must not leave two."""
        bindery, _ = dirs
        _drop(bindery, "Harrowmere.cbz")
        (book_id,) = self._accept(client, {
            "path": "Harrowmere.cbz", "title": "Harrowmere", "content_type": "volume",
        })
        resp = client.put(f"/api/books/{book_id}", json={"title": "Thistlewake"})
        assert resp.status_code == 200, resp.text
        assert _search(client, "Thistlewake") == {book_id}
        assert _search(client, "Harrowmere") == set()
        n = db.execute(text("SELECT count(*) FROM books_fts WHERE rowid = :id"),
                       {"id": book_id}).scalar()
        assert n == 1
        _assert_in_step(db)

    def test_delete_after_accept_removes_the_row(self, client: TestClient, dirs, db: Session):
        bindery, _ = dirs
        _drop(bindery, "Wrenfall.cbz")
        (book_id,) = self._accept(client, {
            "path": "Wrenfall.cbz", "title": "Wrenfall", "content_type": "volume",
        })
        resp = client.delete(f"/api/books/{book_id}")
        assert resp.status_code in (200, 204), resp.text
        assert _search(client, "Wrenfall") == set()
        assert _fts_row(db, book_id) is None
        _assert_in_step(db)

    def test_startup_check_finds_nothing_to_rebuild(self, client: TestClient, dirs, db: Session):
        """The restart used to be the cure: the counts differed and the index
        was rebuilt. After an accept they now agree."""
        bindery, _ = dirs
        _drop(bindery, "Lanternreach.cbz")
        self._accept(client, {
            "path": "Lanternreach.cbz", "title": "Lanternreach", "content_type": "volume",
        })
        fts_n = db.execute(text("SELECT count(*) FROM books_fts")).scalar()
        book_n = db.execute(text("SELECT count(*) FROM books WHERE status = 'active'")).scalar()
        assert fts_n == book_n == 1


# ── Auto-import ───────────────────────────────────────────────────────────────

@pytest.fixture()
def auto_import(db: Session, dirs, monkeypatch):
    """Run one auto-import pass against the test database.

    ``_run_auto_import`` opens its own sessions; they are bound to the test's
    connection so everything rolls back with the test. Returns a function
    taking the embedded metadata per file name, the candidate the metadata
    sources answer with (or None) and the confidence tier it gets.
    """
    from backend import main

    connection = db.get_bind()
    monkeypatch.setattr(
        "backend.core.database.SessionLocal",
        lambda: Session(bind=connection, autoflush=False),
    )

    def run(embedded: dict[str, dict], candidate: MetadataCandidate | None = None,
            tier: str = "full") -> None:
        monkeypatch.setattr(
            "backend.services.metadata.extract_metadata",
            lambda path, *a, **kw: dict(embedded.get(Path(path).name, {})),
        )

        async def fake_fetch(**kw):
            return FetchResult(candidates=[candidate] if candidate else [], query_used="")

        monkeypatch.setattr("backend.services.metadata_fetch.fetch_candidates", fake_fetch)
        monkeypatch.setattr("backend.services.sibling_match.apply_tier", lambda score: tier)
        asyncio.run(main._run_auto_import())
        db.expire_all()

    return run


def _only_book(db: Session) -> Book:
    books = db.query(Book).all()
    assert len(books) == 1, [b.title for b in books]
    return books[0]


class TestAutoImport:
    def test_imported_book_is_searchable_at_once(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        bindery, _ = dirs
        _drop(bindery, "Copperfen.cbz")
        auto_import({"Copperfen.cbz": {
            "title": "Copperfen Almanac",
            "author": "Tobin Ashgrove",
            "series": "Marshlight",
            "description": "Notes on a year in the reed beds.",
            "_genres": ["nature", "diary"],
        }})

        book = _only_book(db)
        assert _search(client, "Copperfen") == {book.id}
        assert _search(client, "Ashgrove") == {book.id}
        assert _search(client, "Marshlight") == {book.id}
        assert _search(client, "reed beds") == {book.id}
        assert _search(client, "diary") == {book.id}
        assert _fts_row(db, book.id)["tags"] == "nature diary"
        _assert_in_step(db)

    def test_filename_only_import_is_searchable(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        """No embedded metadata: the title comes from the file name."""
        bindery, _ = dirs
        _drop(bindery, "Gallowmoss - Pell Okonjo (2019).cbz")
        auto_import({})
        book = _only_book(db)
        assert book.title
        assert _search(client, "Gallowmoss") == {book.id}
        _assert_in_step(db)

    def test_fully_applied_match_is_searchable_by_its_new_fields(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        bindery, _ = dirs
        _drop(bindery, "brackenhollow_raw.cbz")
        auto_import(
            {"brackenhollow_raw.cbz": {"title": "brackenhollow raw", "author": "unknown uploader"}},
            candidate=MetadataCandidate(
                source="open_library", source_id="x1",
                title="Brackenhollow", author="Maren Quist",
                description="A cartographer returns to the valley she mapped wrong.",
                series="Valewrights", series_index=2.0,
                tags=["cartography", " pastoral "],
            ),
            tier="full",
        )
        book = _only_book(db)
        assert book.title == "Brackenhollow" and book.author == "Maren Quist"

        assert _search(client, "Brackenhollow") == {book.id}
        assert _search(client, "Quist") == {book.id}
        assert _search(client, "cartographer") == {book.id}
        assert _search(client, "Valewrights") == {book.id}
        assert _search(client, "pastoral") == {book.id}
        # The replaced author is no longer what the book is found by.
        assert _search(client, "uploader") == set()

        assert _fts_row(db, book.id) == {
            "title": "Brackenhollow",
            "author": "Maren Quist",
            "series": "Valewrights",
            "description": "A cartographer returns to the valley she mapped wrong.",
            "tags": "cartography pastoral",
        }
        _assert_in_step(db)

    def test_fully_applied_match_keeps_the_files_own_tags(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        bindery, _ = dirs
        _drop(bindery, "Fennick.cbz")
        auto_import(
            {"Fennick.cbz": {"title": "Fennick", "author": "Ola Brandt", "_genres": ["heist"]}},
            candidate=MetadataCandidate(
                source="open_library", source_id="x2", title="Fennick", author="Ola Brandt",
                tags=["caper"],
            ),
            tier="full",
        )
        book = _only_book(db)
        assert _search(client, "heist") == {book.id}
        assert _search(client, "caper") == {book.id}
        assert sorted(_fts_row(db, book.id)["tags"].split()) == ["caper", "heist"]

    def test_gap_filling_match_indexes_the_new_description_only(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        bindery, _ = dirs
        _drop(bindery, "Sablewick.cbz")
        auto_import(
            {"Sablewick.cbz": {"title": "Sablewick", "author": "Dara Venn"}},
            candidate=MetadataCandidate(
                source="open_library", source_id="x3",
                title="Some Other Edition", author="Someone Else",
                description="An archivist inventories a house that forgets.",
                series="Not Applied", tags=["notapplied"],
            ),
            tier="fill",
        )
        book = _only_book(db)
        assert book.title == "Sablewick" and book.author == "Dara Venn"
        assert _search(client, "archivist") == {book.id}
        assert _search(client, "Sablewick") == {book.id}
        assert _search(client, "notapplied") == set()
        assert _search(client, "Other Edition") == set()
        assert _fts_row(db, book.id) == {
            "title": "Sablewick", "author": "Dara Venn", "series": "",
            "description": "An archivist inventories a house that forgets.", "tags": "",
        }
        _assert_in_step(db)

    def test_discarded_match_leaves_the_raw_fields_indexed(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        bindery, _ = dirs
        _drop(bindery, "Morrowfield.cbz")
        auto_import(
            {"Morrowfield.cbz": {"title": "Morrowfield", "author": "Jun Sato"}},
            candidate=MetadataCandidate(
                source="open_library", source_id="x4", title="Wrong Book", author="Wrong Person",
                description="Wrongdescription.",
            ),
            tier="discard",
        )
        book = _only_book(db)
        assert _search(client, "Morrowfield") == {book.id}
        assert _search(client, "Wrongdescription") == set()
        _assert_in_step(db)

    def test_several_files_in_one_pass(self, client: TestClient, dirs, db: Session, auto_import):
        bindery, _ = dirs
        _drop(bindery, "a.cbz", b"PK\x03\x04 one")
        _drop(bindery, "b.cbz", b"PK\x03\x04 two")
        _drop(bindery, "sub/c.cbz", b"PK\x03\x04 three")
        auto_import({
            "a.cbz": {"title": "Pinecrest Ledger", "author": "A. Rook"},
            "b.cbz": {"title": "Pinecrest Annex", "author": "A. Rook"},
            "c.cbz": {"title": "Pinecrest Cellar", "author": "A. Rook"},
        })
        ids = {b.id for b in db.query(Book).all()}
        assert len(ids) == 3
        assert _search(client, "Pinecrest") == ids
        assert len(_search(client, "Annex")) == 1
        _assert_in_step(db)

    def test_file_already_in_tome_adds_no_row(
        self, client: TestClient, dirs, db: Session, auto_import
    ):
        bindery, _ = dirs
        _drop(bindery, "first.cbz", b"PK\x03\x04 same bytes")
        auto_import({"first.cbz": {"title": "Oakhaven", "author": "R. Lind"}})
        _drop(bindery, "again.cbz", b"PK\x03\x04 same bytes")
        auto_import({"again.cbz": {"title": "Oakhaven Copy", "author": "R. Lind"}})
        book = _only_book(db)
        assert _search(client, "Oakhaven") == {book.id}
        _assert_in_step(db)


# ── Duplicate merge ───────────────────────────────────────────────────────────

class TestDuplicateMerge:
    def _indexed(self, db: Session, make_book, **kw) -> Book:
        """A book as an upload leaves it: in the table and in the index."""
        book = make_book(**kw)
        db.expire(book, ["tags"])
        index_book(db, book)
        db.flush()
        return book

    def test_merge_drops_the_removed_book_and_indexes_the_taken_tags(
        self, client: TestClient, make_book, db: Session
    ):
        keep = self._indexed(db, make_book, title="Ravenmoor Primer", author="Elke Strand",
                             tags=["shared", "keeponly"])
        gone = self._indexed(db, make_book, title="Ravenmoor Duplicate", author="Elke Strand",
                             tags=["shared", "takenover"])
        other = self._indexed(db, make_book, title="Unrelated Fieldbook", author="N. Hale")
        keep_id, gone_id, other_id = keep.id, gone.id, other.id
        assert _search(client, "takenover") == {gone_id}

        resp = client.post("/api/admin/duplicates/merge",
                           json={"keep_id": keep_id, "remove_ids": [gone_id]})
        assert resp.status_code == 200, resp.text

        assert _fts_row(db, gone_id) is None
        assert _search(client, "Duplicate") == set()
        assert _search(client, "takenover") == {keep_id}
        assert _search(client, "keeponly") == {keep_id}
        assert _search(client, "Ravenmoor") == {keep_id}
        assert _search(client, "Fieldbook") == {other_id}
        assert sorted(_fts_row(db, keep_id)["tags"].split()) == ["keeponly", "shared", "takenover"]
        _assert_in_step(db)

    def test_merge_of_several_books_at_once(self, client: TestClient, make_book, db: Session):
        keep = self._indexed(db, make_book, title="Hollowell Atlas", author="P. Marr", tags=["one"])
        a = self._indexed(db, make_book, title="Hollowell Atlas Copy", author="P. Marr", tags=["two"])
        b = self._indexed(db, make_book, title="Hollowell Atlas Scan", author="P. Marr", tags=["three", "one"])
        keep_id, a_id, b_id = keep.id, a.id, b.id

        resp = client.post("/api/admin/duplicates/merge",
                           json={"keep_id": keep_id, "remove_ids": [a_id, b_id]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["merged"] == 2

        assert _indexed_ids(db) == {keep_id}
        assert _search(client, "Hollowell") == {keep_id}
        for tag in ("one", "two", "three"):
            assert _search(client, tag) == {keep_id}
        assert sorted(_fts_row(db, keep_id)["tags"].split()) == ["one", "three", "two"]
        _assert_in_step(db)

    def test_merge_then_bindery_accept_leaves_no_hidden_drift(
        self, client: TestClient, make_book, db: Session, dirs, monkeypatch
    ):
        """One stale row and one missing row used to cancel out in the
        startup count check, so not even a restart repaired the index."""
        keep = self._indexed(db, make_book, title="Sorrelgate", author="T. Emm")
        gone = self._indexed(db, make_book, title="Sorrelgate Twin", author="T. Emm")
        keep_id, gone_id = keep.id, gone.id
        client.post("/api/admin/duplicates/merge",
                    json={"keep_id": keep_id, "remove_ids": [gone_id]})

        bindery, _ = dirs
        _drop(bindery, "Vetchley.cbz")
        monkeypatch.setattr("backend.api.bindery.extract_metadata", lambda *a, **kw: {})
        monkeypatch.setattr("backend.api.bindery.sha256_file", lambda *a: "hash-vetchley")
        resp = client.post("/api/bindery/accept", json={"files": [
            {"path": "Vetchley.cbz", "title": "Vetchley", "content_type": "volume"},
        ]})
        new_id = resp.json()["accepted"][0]["book_id"]

        assert _indexed_ids(db) == {keep_id, new_id}
        assert _search(client, "Vetchley") == {new_id}
        assert _search(client, "Twin") == set()
        _assert_in_step(db)
