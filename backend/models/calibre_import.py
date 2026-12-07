"""What the Calibre import took, by copy or by reference (backend/services/calibre_import.py).

One row per (Calibre library, Calibre book, format) the import handled, so a
second run skips what the first one did. ``book_id`` turns NULL when the Tome
book is deleted later: the import then leaves that book alone for good.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class CalibreImport(Base):
    __tablename__ = "calibre_imports"
    __table_args__ = (
        UniqueConstraint("calibre_library_uuid", "calibre_book_uuid", "format",
                         name="uq_calibre_imports_book_format"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Calibre's library_id.uuid ("path:<folder>" for a library without one).
    calibre_library_uuid: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    calibre_book_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # books.uuid ("id:<row id>" for a book without one).
    calibre_book_uuid: Mapped[str] = mapped_column(String(64), nullable=False)
    format: Mapped[str] = mapped_column(String(16), nullable=False)  # Calibre's spelling, e.g. "EPUB"
    source_size: Mapped[int] = mapped_column(Integer, nullable=False)
    # imported (copied) | adopted (an identical file was already in place) |
    # referenced (used where it is in the Calibre folder: BookFile.external;
    # a later copy run brings it in and sets "imported") |
    # already_in_tome (Tome had these bytes; recorded against that book)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="imported")
    book_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("books.id", ondelete="SET NULL"), nullable=True, index=True)
    book_file_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("book_files.id", ondelete="SET NULL"), nullable=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
