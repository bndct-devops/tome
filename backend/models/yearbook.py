"""Yearbook: the series a reader keeps private in their Yearbook, and the
ways in a reader was offered (``YearbookOffer``).

One row per (user, series name). A private series still counts in every
total, but the Yearbook payload never names it (``backend/services/yearbook.py``).
The choice is per reader, not per year: a series kept private stays private
in every year's Yearbook until the reader takes it out.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


class YearbookPrivateSeries(Base):
    __tablename__ = "yearbook_private_series"
    __table_args__ = (UniqueConstraint("user_id", "series_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Stored as the reader picked it (NFC, trimmed) and compared only by
    # ``services.yearbook.series_key``. Up to 4096 characters
    # (``api.yearbook.SERIES_NAME_MAX``); rows of older servers were cut at
    # 512 and still match (``LEGACY_PRIVATE_NAME_CUT``). SQLite does not
    # enforce the length, so no table change is needed.
    series_name: Mapped[str] = mapped_column(String(4096), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class YearbookOffer(Base):
    """One row per (user, year) once Tome has offered that year's Yearbook:
    ``notified_at`` = the bell notice was made (exactly once, held by the
    unique key and a conditional update), ``dismissed_at`` = the reader closed
    the Home card for that year. Nothing about opening or sharing is stored.
    See ``backend/services/yearbook_offer.py``."""
    __tablename__ = "yearbook_offers"
    __table_args__ = (UniqueConstraint("user_id", "year", name="uq_yearbook_offers_user_year"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    dismissed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
