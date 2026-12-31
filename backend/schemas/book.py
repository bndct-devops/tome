from datetime import datetime
from typing import Optional
from pydantic import BaseModel


class BookFileOut(BaseModel):
    id: int
    format: str
    filename: str | None = None
    file_size: Optional[int] = None
    added_at: datetime
    # The file is used where it is (outside Tome's library) and never changed by Tome.
    external: bool = False

    class Config:
        from_attributes = True


class BookTagOut(BaseModel):
    id: int
    tag: str
    source: Optional[str] = None

    class Config:
        from_attributes = True


class BookOut(BaseModel):
    id: int
    title: str
    subtitle: Optional[str] = None
    author: Optional[str] = None
    series: Optional[str] = None
    series_index: Optional[float] = None
    year: Optional[int] = None
    language: Optional[str] = None
    word_count: Optional[int] = None
    # Versions the cover URL (``/books/{id}/cover?v=``), so grids can cache covers.
    updated_at: Optional[datetime] = None
    status: str
    content_type: str
    cover_path: Optional[str] = None
    # Placeholder tint ("#rrggbb") while the cover image loads.
    cover_color: Optional[str] = None
    added_at: datetime
    files: list[BookFileOut] = []
    tags: list[BookTagOut] = []
    library_ids: list[int] = []
    book_type_id: Optional[int] = None
    # Only populated by GET /books?group_by_series=true — number of volumes
    # in this book's series that matched the active filters, and the IDs of
    # the next volumes with covers (for the stacked-card fan effect).
    series_count: Optional[int] = None
    stack_cover_ids: Optional[list[int]] = None

    @classmethod
    def from_orm_with_libraries(cls, book):
        obj = cls.model_validate(book)
        obj.library_ids = [lib.id for lib in book.libraries]
        return obj

    class Config:
        from_attributes = True


class BookWithDescriptionOut(BookOut):
    """List item for GET /books?include=description.

    The default list item leaves the description out (the largest text field);
    a client that keeps an offline copy of the library asks for it.
    """
    description: Optional[str] = None


class BookDetailOut(BookOut):
    isbn: Optional[str] = None
    publisher: Optional[str] = None
    description: Optional[str] = None
    content_hash: Optional[str] = None
    added_by: Optional[int] = None
    updated_at: datetime
    # Matched Hardcover edition's page count (set by the sync matcher). Lets the
    # UI show a font-size-agnostic "page ~X of Y" from progress_pct.
    hardcover_pages: Optional[int] = None
    # Matched record's slug — the book page shows a "Hardcover" details entry
    # linking to hardcover.app/books/{slug} when set.
    hardcover_slug: Optional[str] = None
    # Wishlist: populated on upload/ingest when the new book matches open wishes.
    # list of wish IDs (not book IDs) — frontend uses this to prompt "Fulfill N wishes?".
    # None means matcher was not run or no matches found.
    matched_wish_ids: Optional[list[int]] = None

    class Config:
        from_attributes = True


class BookBriefOut(BaseModel):
    """What a picker row needs to show a book."""
    id: int
    title: str
    author: Optional[str] = None
    series: Optional[str] = None
    series_index: Optional[float] = None
    cover_path: Optional[str] = None
    cover_color: Optional[str] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class LikelyBookOut(BookBriefOut):
    # The title says itself which volume it is ("Vol. 3").
    volume_in_title: bool = False


class LibraryMatchOut(BaseModel):
    """Which library book an entry without a file probably is."""
    suggestion: Optional[LikelyBookOut] = None
    candidates: list[LikelyBookOut] = []
    more: bool = False


class MoveReadingRequest(BaseModel):
    target_book_id: int


class BookUpdate(BaseModel):
    title: Optional[str] = None
    subtitle: Optional[str] = None
    author: Optional[str] = None
    series: Optional[str] = None
    series_index: Optional[float] = None
    isbn: Optional[str] = None
    publisher: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = None
    year: Optional[int] = None
    tags: Optional[list[str]] = None  # if set, replace all tags
    book_type_id: Optional[int] = None
    content_type: Optional[str] = None


class MetadataCandidateOut(BaseModel):
    source: str
    source_id: str
    title: str
    author: Optional[str] = None
    description: Optional[str] = None
    cover_url: Optional[str] = None
    publisher: Optional[str] = None
    year: Optional[int] = None
    page_count: Optional[int] = None
    isbn: Optional[str] = None
    language: Optional[str] = None
    tags: list[str] = []
    series: Optional[str] = None
    series_index: Optional[float] = None


class ApplyMetadataRequest(BaseModel):
    cover_url: Optional[str] = None   # if set, download and replace cover
    title: Optional[str] = None
    author: Optional[str] = None
    description: Optional[str] = None
    publisher: Optional[str] = None
    year: Optional[int] = None
    language: Optional[str] = None
    isbn: Optional[str] = None
    tags: Optional[list[str]] = None  # if set, replace all tags
    series: Optional[str] = None
    series_index: Optional[float] = None


class ScanResultOut(BaseModel):
    found: int
    added: int
    skipped: int
    duplicates: int
    errors: int
    error_details: list[str] = []
