"""SQLAlchemy 2.0 models for AI Trade Journal and Copilot Feedback."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.sqlite import Base, utc_now


class JournalEntry(Base):
    """Per-trade journal tags, trader note, and AI analytical review."""

    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trade_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("paper_trades.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    order_diff_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("order_diffs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ai_review_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    discipline_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class CopilotFeedback(Base):
    """User quality rating and optional corrected answer for a Copilot message."""

    __tablename__ = "copilot_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("copilot_messages.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    rating: Mapped[str] = mapped_column(String(8), nullable=False)
    corrected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )
