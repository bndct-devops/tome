"""Goodreads / StoryGraph CSV import — parse, match, fill-gaps apply."""
import io

from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.models.user_book_status import UserBookStatus
from backend.services.reading_import import _clean_isbn, match_rows, merge_rows, parse_csv

GOODREADS = '''Book Id,Title,Author,ISBN,ISBN13,My Rating,Date Read,Exclusive Shelf,My Review
1,"Mistborn: The Final Empire","Brandon Sanderson","=""0765311780""","=""9780765311788""",5,2023/07/18,read,"Loved it"
2,"The Way of Kings","Brandon Sanderson",,,0,,currently-reading,
3,"Some TBR Book","Nobody",,,0,,to-read,
'''

STORYGRAPH = """Title,Authors,ISBN/UID,Format,Read Status,Last Date Read,Star Rating,Review
"Mistborn: The Final Empire","Brandon Sanderson",9780765311788,paperback,read,2023-07-18,4.5,
"Unknown Thing","Ghost Writer",,,read,2022-01-01,3.0,
"""


def test_parse_goodreads_dialect():
    dialect, rows, skipped = parse_csv(GOODREADS.encode())
    assert dialect == "goodreads"
    assert skipped == 1  # to-read dropped
    assert rows[0]["isbn"] == "9780765311788"  # ="..." unwrapped
    assert rows[0]["rating"] == 5.0
    assert rows[0]["finished_on"] == "2023-07-18"
    assert rows[1]["status"] == "reading"
    assert rows[1]["rating"] is None


def test_parse_storygraph_dialect():
    dialect, rows, skipped = parse_csv(STORYGRAPH.encode())
    assert dialect == "storygraph"
    assert rows[0]["rating"] == 4.5


def test_preview_matches_and_flags_gaps(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    b1 = make_book(title="Mistborn: The Final Empire", author="Brandon Sanderson")
    b1.isbn = "9780765311788"
    b2 = make_book(title="The Way of Kings", author="Brandon Sanderson")
    # b1 already has a rating -> preview must mark rating as no-op
    db.add(UserBookStatus(user_id=user.id, book_id=b1.id, rating=3.0))
    db.flush()

    r = client.post("/api/import/reading-csv",
                    files={"file": ("goodreads.csv", io.BytesIO(GOODREADS.encode()), "text/csv")})
    assert r.status_code == 200
    data = r.json()
    assert data["dialect"] == "goodreads"
    assert data["skipped_unread"] == 1
    by_title = {m["title"]: m for m in data["matched"]}
    m1 = by_title["Mistborn: The Final Empire"]
    assert m1["book_id"] == b1.id
    assert m1["match_via"] == "isbn"
    assert m1["will_apply"]["rating"] is False   # existing rating survives
    assert m1["will_apply"]["status"] is True
    m2 = by_title["The Way of Kings"]
    assert m2["match_via"] == "title"
    assert data["unmatched"] == []


def test_apply_fills_gaps_only(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="Gapped Book", author="A. Author")
    db.add(UserBookStatus(user_id=user.id, book_id=book.id,
                          status="reading", rating=None))
    db.flush()

    r = client.post("/api/import/reading-csv/apply", json={"items": [{
        "book_id": book.id, "status": "read", "rating": 4.0,
        "finished_on": "2023-05-01", "review": "imported review",
    }]})
    assert r.status_code == 200
    applied = r.json()["applied"]
    # status NOT applied (already 'reading'); rating/finish/review filled.
    assert applied["status"] == 0
    assert applied["rating"] == 1
    assert applied["finished_on"] == 1
    assert applied["review"] == 1

    row = db.query(UserBookStatus).filter_by(user_id=user.id, book_id=book.id).one()
    db.refresh(row)
    assert row.status == "reading"      # untouched
    assert row.rating == 4.0
    assert row.finished_at.date().isoformat() == "2023-05-01"


def test_bad_csv_rejected(client: TestClient):
    r = client.post("/api/import/reading-csv",
                    files={"file": ("x.csv", io.BytesIO(b"foo,bar\n1,2\n"), "text/csv")})
    assert r.status_code == 422


# ── Issue #365: several rows of one export for the same book ────────────────
# A StoryGraph export has one row per edition, so a reader who logged the
# hardcover and later the ebook has two rows for what is one book in Tome.
# The header is StoryGraph's real one; the books are invented.

SG_HEADER = (
    "Title,Authors,Contributors,ISBN/UID,Format,Read Status,Date Added,Last Date Read,"
    "Dates Read,Read Count,Moods,Pace,Character- or Plot-Driven?,"
    "Strong Character Development?,Loveable Characters?,Diverse Characters?,"
    "Flawed Characters?,Star Rating,Review,Content Warnings,"
    "Content Warning Description,Tags,Owned?\n"
)


def _sg(title, author="Ada Quill", uid="", status="read", last="", rating="", review=""):
    return (f'"{title}","{author}","",{uid},digital,{status},2024/01/01,{last},{last},1,'
            f'"",,,,,,,{rating},"{review}","",,"",No\n')


def _preview(client, body):
    r = client.post("/api/import/reading-csv",
                    files={"file": ("sg.csv", io.BytesIO((SG_HEADER + body).encode()), "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def _apply(client, matched):
    """What the web sends: the preview's proposals, field for field."""
    return client.post("/api/import/reading-csv/apply", json={"items": [
        {"book_id": m["book_id"], "status": m["status"], "rating": m["rating"],
         "finished_on": m["finished_on"], "review": m["review"]} for m in matched
    ]})


def test_two_editions_become_one_proposal(client: TestClient, db: Session, admin_user, make_book):
    book = make_book(title="The Hollow Lantern", author="Ada Quill")
    other = make_book(title="Salt and Ember", author="Ada Quill")
    data = _preview(client,
        _sg("The Hollow Lantern", uid="9781111111116")
        + _sg("Salt and Ember", last="2024/05/05", rating="3.5")
        + _sg("The Hollow Lantern", uid="9782222222223", last="2025/02/01", rating="5.0",
              review="Second time through"))
    assert [m["book_id"] for m in data["matched"]] == [book.id, other.id]
    m = data["matched"][0]
    assert m["entries"] == 2
    assert m["status"] == "read"
    assert m["rating"] == 5.0
    assert m["finished_on"] == "2025-02-01"
    assert m["review"] == "Second time through"
    assert data["matched"][1]["entries"] == 1


def test_two_editions_apply_end_to_end(client: TestClient, db: Session, admin_user, make_book):
    """The reported crash: preview, then apply everything, as the page does."""
    user, _ = admin_user
    book = make_book(title="The Hollow Lantern", author="Ada Quill")
    data = _preview(client,
        _sg("The Hollow Lantern", uid="9781111111116")
        + _sg("The Hollow Lantern", uid="9782222222223", last="2025/02/01", rating="4.0"))
    r = _apply(client, data["matched"])
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == {"status": 1, "rating": 1, "finished_on": 1, "review": 0}
    rows = db.query(UserBookStatus).filter_by(user_id=user.id, book_id=book.id).all()
    assert len(rows) == 1
    assert rows[0].status == "read"
    assert rows[0].progress_pct == 1.0
    assert rows[0].rating == 4.0
    assert rows[0].finished_at.date().isoformat() == "2025-02-01"


def test_apply_takes_two_items_for_one_book(client: TestClient, db: Session, admin_user, make_book):
    """A client that still sends one item per export row (an older web bundle
    kept by the browser, a script) must not get a 500."""
    user, _ = admin_user
    book = make_book(title="The Hollow Lantern", author="Ada Quill")
    r = client.post("/api/import/reading-csv/apply", json={"items": [
        {"book_id": book.id, "status": "read", "rating": None, "finished_on": None, "review": None},
        {"book_id": book.id, "status": "read", "rating": 4.5, "finished_on": "2024-03-23", "review": None},
        {"book_id": book.id, "status": "reading", "rating": None, "finished_on": None, "review": "note"},
    ]})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == {"status": 1, "rating": 1, "finished_on": 1, "review": 1}
    row = db.query(UserBookStatus).filter_by(user_id=user.id, book_id=book.id).one()
    assert (row.status, row.rating, row.review) == ("read", 4.5, "note")
    assert row.finished_at.date().isoformat() == "2024-03-23"


def test_two_items_for_one_book_still_only_fill_gaps(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    book = make_book(title="The Hollow Lantern", author="Ada Quill")
    db.add(UserBookStatus(user_id=user.id, book_id=book.id, status="reading", rating=2.0))
    db.flush()
    r = client.post("/api/import/reading-csv/apply", json={"items": [
        {"book_id": book.id, "status": "read", "rating": 5.0, "finished_on": None, "review": None},
        {"book_id": book.id, "status": "read", "rating": None, "finished_on": "2024-03-23", "review": None},
    ]})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == {"status": 0, "rating": 0, "finished_on": 1, "review": 0}
    row = db.query(UserBookStatus).filter_by(user_id=user.id, book_id=book.id).one()
    db.refresh(row)
    assert (row.status, row.rating) == ("reading", 2.0)


def test_merge_rows_rules():
    one = {"title": "A", "status": "reading", "rating": None, "finished_on": None, "review": None}
    assert merge_rows([one]) == {**one, "entries": 1}
    merged = merge_rows([
        {"title": "A", "status": "reading", "rating": 2.0, "finished_on": None, "review": "undated"},
        {"title": "A2", "status": "read", "rating": None, "finished_on": "2023-01-01", "review": None},
        {"title": "A3", "status": "read", "rating": 4.0, "finished_on": "2024-06-01", "review": None},
    ])
    assert merged["title"] == "A"                 # the first row names it
    assert merged["status"] == "read"             # read beats reading
    assert merged["finished_on"] == "2024-06-01"  # the latest finish
    assert merged["rating"] == 4.0                # of the most recently finished row
    assert merged["review"] == "undated"          # the only one there is
    assert merged["entries"] == 3


def test_asin_is_not_an_isbn():
    # StoryGraph's ISBN/UID column holds an ASIN for Kindle editions. Stripped
    # of its letters, B0BSMDGBYJ and B0BVNHVYPJ were both the "ISBN" 0.
    assert _clean_isbn("B0BSMDGBYJ") is None
    assert _clean_isbn("B0BVNHVYPJ") is None
    assert _clean_isbn("B000FBFODM") is None
    assert _clean_isbn("12345") is None
    assert _clean_isbn("") is None and _clean_isbn(None) is None
    assert _clean_isbn("9780765311788") == "9780765311788"
    assert _clean_isbn("978-0-7653-1178-8") == "9780765311788"
    assert _clean_isbn('="0765311780"') == "9780765311788"   # ISBN-10 -> ISBN-13
    assert _clean_isbn("080442957x") == "9780804429573"


def test_asin_rows_do_not_match_by_isbn(client: TestClient, db: Session, admin_user, make_book):
    # A library book whose stored identifier is an ASIN, and two export rows
    # for other books with ASINs that strip down to the same digits.
    held = make_book(title="Salt and Ember", author="Ada Quill")
    held.isbn = "B0BY7TCLSF"
    db.flush()
    data = _preview(client,
        _sg("A Kettle of Crows", author="Nell Marsh", uid="B0BSMDGBYJ")
        + _sg("Winter Ledger", author="Tom Reed", uid="B0BVNHVYPJ"))
    assert data["matched"] == []
    assert len(data["unmatched"]) == 2


def test_isbn10_row_matches_isbn13_book(client: TestClient, db: Session, admin_user, make_book):
    book = make_book(title="Completely Different Stored Title", author="Ada Quill")
    book.isbn = "9780765311788"
    db.flush()
    data = _preview(client, _sg("The Hollow Lantern", uid="0765311780"))
    assert [(m["book_id"], m["match_via"]) for m in data["matched"]] == [(book.id, "isbn")]


def test_other_volume_is_not_a_fuzzy_match(client: TestClient, db: Session, admin_user, make_book):
    """The library holds volume 1 only. Rows for volumes 2 and 3 are alike
    enough for the fuzzy rule, and used to be filed on volume 1."""
    v1 = make_book(title="The Hollow Lantern Chronicles, Vol. 1", author="Ada Quill")
    data = _preview(client,
        _sg("The Hollow Lantern Chronicles, Vol. 1", last="2024/02/01")
        + _sg("The Hollow Lantern Chronicles, Vol. 2", last="2024/03/01")
        + _sg("The Hollow Lantern Chronicles, Vol. 3", last="2024/04/01")
        + _sg("The Hollow Lantern Chronicles: Book II")
        + _sg("The Hollow Lantern Chronicles, Part Two"))
    assert [(m["book_id"], m["entries"], m["finished_on"]) for m in data["matched"]] == [
        (v1.id, 1, "2024-02-01")]
    assert len(data["unmatched"]) == 4


def test_bare_title_is_not_a_fuzzy_match_for_a_numbered_volume():
    class B:  # the only book held is volume 2
        id, title, author, isbn = 7, "Ember Road 2", "Ada Quill", None
    rows = [{"title": "Ember Road", "author": "Ada Quill", "isbn": None, "status": "read",
             "rating": None, "finished_on": None, "review": None, "line": 2}]
    matched, unmatched = match_rows(rows, [B])
    assert matched == [] and len(unmatched) == 1


def test_fuzzy_still_catches_a_small_spelling_difference(client: TestClient, db: Session, admin_user, make_book):
    book = make_book(title="The Hollow Lantern Chronicles, Vol. 2", author="Ada Quill")
    data = _preview(client, _sg("The Hollow Lantern Chronicle, Vol 2"))
    assert [(m["book_id"], m["match_via"]) for m in data["matched"]] == [(book.id, "fuzzy")]


def test_preview_then_apply_never_500s_on_a_mixed_export(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    a = make_book(title="The Hollow Lantern", author="Ada Quill")
    b = make_book(title="Salt and Ember", author="Ada Quill")
    data = _preview(client,
        _sg("The Hollow Lantern", uid="B0BSMDGBYJ")
        + _sg("Salt and Ember", uid="B0BVNHVYPJ", status="currently-reading")
        + _sg("The Hollow Lantern", uid="9781111111116", last="2024/01/27", rating="4.5")
        + _sg("Salt and Ember", uid="9782222222223", last="2024/06/19")
        + _sg("Left on the Shelf", status="to-read")
        + _sg("Put Down Early", status="did-not-finish")
        + _sg("No Status At All", status=""))
    assert data["skipped_unread"] == 3
    assert sorted(m["book_id"] for m in data["matched"]) == sorted([a.id, b.id])
    assert all(m["entries"] == 2 for m in data["matched"])
    assert _apply(client, data["matched"]).status_code == 200
    assert db.query(UserBookStatus).filter_by(user_id=user.id).count() == 2
    assert db.query(UserBookStatus).filter_by(user_id=user.id, book_id=b.id).one().status == "read"
