"""Models for "One more chapter": the reader's bedtime and what the card was answered.

``ReadingBedtime`` is append-only: every change adds a row, so a night is
judged by the bedtime that was in force on it and changing the time later
never rewrites earlier nights. ``minutes`` is minutes after local midnight
(1410 = 23:30; a time before 04:00 belongs to the night before, so 00:30 is
stored as 30 and read as "half past midnight of that reading day").
``minutes`` NULL means "no bedtime from this day on".

``ChapterStop`` is one answer on the reader's card at a chapter end:
"more" (One more chapter), "night" (Good night) or "stop" (the reader asked
to be stopped after this chapter and was). ``event_uuid`` is made on the
device, so a re-sent batch stores nothing twice.
"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base

CHOICE_MORE = "more"
CHOICE_NIGHT = "night"
CHOICE_STOP = "stop"
CHOICES = (CHOICE_MORE, CHOICE_NIGHT, CHOICE_STOP)


class ReadingBedtime(Base):
    __tablename__ = "reading_bedtimes"
    __table_args__ = (
        Index("ix_reading_bedtimes_user_from", "user_id", "effective_from"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Minutes after local midnight, 0..1439; NULL = bedtime switched off.
    minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The reading day (04:00 rollover) this value holds from.
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class ChapterStop(Base):
    __tablename__ = "chapter_stops"
    __table_args__ = (
        Index("ix_chapter_stops_user_at", "user_id", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    book_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("books.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Device wall clock, epoch seconds (like ko_page_stats.start_time).
    at: Mapped[int] = mapped_column(Integer, nullable=False)
    choice: Mapped[str] = mapped_column(String(8), nullable=False)
    # Where in the book the chapter ended, 0..1, when the device knew it.
    fraction: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    chapter: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    device: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    event_uuid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
