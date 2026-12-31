"""What every way of adding a book's file to the library writes for it."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from backend.models.book import BookFile, BookTag
from backend.services.ko_hash import ko_partial_md5, record_ko_hash


def add_library_file(db: Session, book_id: int, path: Path, fmt: str, content_hash: str) -> BookFile:
    """The ``BookFile`` row for a file that now sits at ``path``, and
    KOReader's content id for it. Does not commit."""
    row = BookFile(
        book_id=book_id,
        file_path=str(path.resolve()),
        format=fmt,
        file_size=path.stat().st_size,
        content_hash=content_hash,
    )
    db.add(row)
    # Now, not with the next query: a path that is taken must fail as itself,
    # not inside the bookkeeping below.
    db.flush()
    record_ko_hash(db, book_id, ko_partial_md5(path), "raw")
    return row


def add_embedded_tags(db: Session, book_id: int, meta: dict[str, Any]) -> None:
    """The genres named in the file itself (EPUB dc:subject, ComicInfo) as the
    book's tags. Does not commit."""
    source = meta.get("_genre_source", "comic_info")
    for genre in dict.fromkeys(meta.get("_genres") or []):
        exists = db.query(BookTag.id).filter(BookTag.book_id == book_id, BookTag.tag == genre).first()
        if exists is None:
            db.add(BookTag(book_id=book_id, tag=genre, source=source))
