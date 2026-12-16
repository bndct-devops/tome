"""Goodreads / StoryGraph CSV import — reading history for books Tome holds.

Two-step, stateless flow:
  parse_csv()  -> dialect-detected rows (read / currently-reading only)
  match_rows() -> proposals against the caller's visible library
                  (ISBN first, then normalized title+author, then fuzzy title),
                  one proposal per book: rows that land on the same book
                  (two editions of one title) are merged, see merge_rows()
The API layer previews the proposals; applying is fill-gaps-only (see the
endpoint) so an import can never overwrite live sync state or curation.

Only read/currently-reading rows are considered: "to read" piles belong to
the wishlist, not reading history — deliberately out of scope here.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Optional

MAX_ROWS = 5000

# Column names that identify each dialect (case-sensitive as exported).
_GOODREADS_MARKERS = {"Exclusive Shelf", "My Rating"}
_STORYGRAPH_MARKERS = {"Read Status", "Star Rating"}


class ImportRow(dict):
    """title, author, isbn, status ('read'|'reading'), rating (float|None),
    finished_on (date-iso|None), review (str|None), line (int)"""


def _clean_isbn(raw: str | None) -> Optional[str]:
    """-> the value as an ISBN-13, or None when it is not an ISBN.

    StoryGraph's column is "ISBN/UID" and holds an Amazon ASIN ("B0BSMDGBYJ")
    for Kindle editions. Stripping the letters from one leaves a few digits
    that unrelated books share, so anything that is not shaped like an ISBN is
    no ISBN at all. ISBN-10 is turned into its ISBN-13 so the two forms of one
    edition match each other.
    """
    if not raw:
        return None
    # Goodreads wraps the value as ="0765311780"; people type hyphens and spaces.
    value = re.sub(r"[\s\-=\"']", "", raw).upper()
    if re.fullmatch(r"\d{13}", value):
        return value
    if re.fullmatch(r"\d{9}[\dX]", value):
        body = "978" + value[:9]
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(body))
        return body + str((10 - total % 10) % 10)
    return None


def _parse_date(raw: str | None) -> Optional[str]:
    if not raw or not raw.strip():
        return None
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _norm(s: str | None) -> str:
    s = (s or "").lower()
    # Drop subtitle/series decorations Goodreads loves: "Title (Series, #3)"
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def parse_csv(data: bytes) -> tuple[str, list[ImportRow], int]:
    """-> (dialect, rows, skipped_unread). Raises ValueError on unknown shape."""
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    headers = set(reader.fieldnames or [])
    if _GOODREADS_MARKERS <= headers:
        dialect = "goodreads"
    elif _STORYGRAPH_MARKERS <= headers:
        dialect = "storygraph"
    else:
        raise ValueError(
            "Unrecognized CSV — expected a Goodreads library export or a StoryGraph export"
        )

    rows: list[ImportRow] = []
    skipped = 0
    for i, rec in enumerate(reader):
        if i >= MAX_ROWS:
            break
        if dialect == "goodreads":
            shelf = (rec.get("Exclusive Shelf") or "").strip().lower()
            status = {"read": "read", "currently-reading": "reading"}.get(shelf)
            if status is None:
                skipped += 1
                continue
            rating_raw = (rec.get("My Rating") or "0").strip()
            rating = float(rating_raw) if rating_raw not in ("", "0") else None
            rows.append(ImportRow(
                title=(rec.get("Title") or "").strip(),
                author=(rec.get("Author") or "").strip(),
                isbn=_clean_isbn(rec.get("ISBN13") or rec.get("ISBN")),
                status=status,
                rating=rating,
                finished_on=_parse_date(rec.get("Date Read")) if status == "read" else None,
                review=(rec.get("My Review") or "").strip() or None,
                line=i + 2,
            ))
        else:
            rs = (rec.get("Read Status") or "").strip().lower()
            status = {"read": "read", "currently-reading": "reading"}.get(rs)
            if status is None:
                skipped += 1
                continue
            rating_raw = (rec.get("Star Rating") or "").strip()
            rating = float(rating_raw) if rating_raw else None
            rows.append(ImportRow(
                title=(rec.get("Title") or "").strip(),
                author=(rec.get("Authors") or rec.get("Author") or "").strip(),
                isbn=_clean_isbn(rec.get("ISBN/UID") or rec.get("ISBN")),
                status=status,
                rating=rating,
                finished_on=_parse_date(rec.get("Last Date Read")) if status == "read" else None,
                review=(rec.get("Review") or "").strip() or None,
                line=i + 2,
            ))
    return dialect, rows, skipped


# Tokens that tell one volume of a series from the next. Two titles that differ
# in these are different books however alike the rest is.
_NUMBER_WORDS = {
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "first", "second", "third", "fourth", "fifth", "sixth",
    "seventh", "eighth", "ninth", "tenth",
}
_ROMAN = re.compile(r"^(?=[ivx])x{0,3}(ix|iv|v?i{0,3})$")


def _numbers(normed: str) -> list[str]:
    """The volume-like tokens of a normalized title, in order."""
    return [
        tok for tok in normed.split()
        if tok.isdigit() or tok in _NUMBER_WORDS or (tok != "i" and _ROMAN.match(tok))
    ]


_STATUS_RANK = {"reading": 1, "read": 2}
_VIA_RANK = {"fuzzy": 1, "title": 2, "isbn": 3}


def merge_rows(rows: list[dict]) -> dict:
    """Several rows for one book -> one. A reader who logged the hardcover and
    later the ebook has two rows for what is one book in Tome.

    Status: read beats reading. Finish date: the latest. Rating and review:
    from the most recently finished row that has one. Everything else comes
    from the first row. `entries` says how many rows went in.
    """
    first = rows[0]
    if len(rows) == 1:
        return {**first, "entries": first.get("entries", 1)}
    # Most recently finished first; rows without a date keep their order after.
    ordered = sorted(rows, key=lambda r: r.get("finished_on") or "", reverse=True)
    merged = dict(first)
    merged["status"] = max(
        (r["status"] for r in rows), key=lambda st: _STATUS_RANK.get(st, 0)
    )
    merged["finished_on"] = ordered[0].get("finished_on") or None
    merged["rating"] = next((r["rating"] for r in ordered if r.get("rating") is not None), None)
    merged["review"] = next((r["review"] for r in ordered if r.get("review")), None)
    if any("match_via" in r for r in rows):
        merged["match_via"] = max(
            (r.get("match_via") for r in rows), key=lambda v: _VIA_RANK.get(v, 0)
        )
    merged["entries"] = sum(r.get("entries", 1) for r in rows)
    return merged


def match_rows(rows: list[ImportRow], books: list) -> tuple[list[dict], list[dict]]:
    """Match rows against Book ORM objects (already visibility-filtered).

    -> (matched, unmatched). matched: {row fields..., book_id, matched_title,
    match_via, entries}, one per book. First ISBN, then exact normalized
    title+author-overlap, then fuzzy title (ratio >= 0.88) with author overlap
    and the same volume numbers."""
    by_isbn: dict[str, object] = {}
    for b in books:
        isbn = _clean_isbn(getattr(b, "isbn", None))
        if isbn:
            by_isbn.setdefault(isbn, b)
    normed = [(b, _norm(b.title), _norm(b.author)) for b in books]

    by_book: dict[int, list[dict]] = {}
    unmatched: list[dict] = []
    for row in rows:
        book = None
        via = None
        if row["isbn"] and row["isbn"] in by_isbn:
            book, via = by_isbn[row["isbn"]], "isbn"
        if book is None:
            nt, na = _norm(row["title"]), _norm(row["author"])
            na_tokens = set(na.split())
            for b, bt, ba in normed:
                if bt == nt and (not na_tokens or na_tokens & set(ba.split())):
                    book, via = b, "title"
                    break
            if book is None and nt:
                best, best_ratio = None, 0.0
                row_numbers = _numbers(nt)
                for b, bt, ba in normed:
                    if na_tokens and not (na_tokens & set(ba.split())):
                        continue
                    # "Vol. 2" is not a misspelt "Vol. 1": a row for a volume
                    # the library lacks must not land on its neighbour.
                    if _numbers(bt) != row_numbers:
                        continue
                    ratio = SequenceMatcher(None, nt, bt).ratio()
                    if ratio > best_ratio:
                        best, best_ratio = b, ratio
                if best is not None and best_ratio >= 0.88:
                    book, via = best, "fuzzy"
        if book is None:
            unmatched.append(dict(row))
        else:
            by_book.setdefault(book.id, []).append({
                **row,
                "book_id": book.id,
                "matched_title": book.title,
                "matched_author": book.author,
                "match_via": via,
            })
    # One proposal per book, in the order the books first appear in the file.
    matched = [merge_rows(group) for group in by_book.values()]
    return matched, unmatched
