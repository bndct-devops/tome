"""Page turns sent by Tome's own readers (the web reader, later the apps).

KOReader's page turns arrive through its statistics import (``ko_page_stats``)
and also carry the reading time Stats counts. These rows are only the timing
of a sitting that Tome's own reader already records as a session, so they are
kept apart: nothing that adds up reading time reads this table. Deep reading
and "One more chapter" read both.

One row is one page shown (paged mode) or one screen of text moved past
(scroll mode): when it came up (``at``, epoch seconds), how long it stayed
(``seconds``), where in the book it began (``fraction`` 0..1) and how much of
the book one screen holds (``screen`` 0..1), from which a page number and a
page count follow.
"""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class ReaderTurn(Base):
    __tablename__ = "reader_turns"
    __table_args__ = (
        UniqueConstraint("user_id", "book_id", "at", "source", name="uq_reader_turn_identity"),
        Index("ix_reader_turns_user_book_at", "user_id", "book_id", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    book_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    at: Mapped[int] = mapped_column(Integer, nullable=False)
    seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fraction: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    screen: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # "web" today; the apps get their own value when they send turns.
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="web")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
