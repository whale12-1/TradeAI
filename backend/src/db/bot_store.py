"""Isolated SQLAlchemy declarative base and tables for Stage 10 trading bots."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Engine, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.db.sqlite import ExactDecimal, utc_now


class BotBase(DeclarativeBase):
    """Separate declarative base for Stage 10 bot tables on the shared SQLite engine."""


class BotStateRecord(BotBase):
    """Persisted per-bot mode, decision, daily stop-limit, and last replay metrics."""

    __tablename__ = "bot_states"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name_ru: Mapped[str] = mapped_column(String(160), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="STOPPED", index=True)
    decision: Mapped[str | None] = mapped_column(String(24), nullable=True)
    decision_reason_ru: Mapped[str | None] = mapped_column(Text, nullable=True)
    daily_stop_limit_rub: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("5000.00"),
    )
    daily_pnl_rub: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0.00"),
    )
    daily_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    last_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_group_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_ticker: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_timeframe: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    killed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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


class BotRunRecord(BotBase):
    """Single strategy replay run with raw and gated Triple-Barrier reports."""

    __tablename__ = "bot_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    bot_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="STOPPED")
    use_gates: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    bars_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    initial_capital_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    raw_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    gated_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="HOLD")
    status_reason_ru: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class BotTradeRecord(BotBase):
    """Closed Triple-Barrier trade persisted for one bot run (raw or gated)."""

    __tablename__ = "bot_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    group_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    bot_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False, default="LONG")
    is_gated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    entry_ts: Mapped[str] = mapped_column(String(40), nullable=False)
    exit_ts: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    entry_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    lots: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    exit_reason: Mapped[str] = mapped_column(String(16), nullable=False)
    pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    pnl_r: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    commission_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    slippage_cost_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    session: Mapped[str] = mapped_column(String(16), nullable=False, default="main")
    entry_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


def init_bot_db(engine: Engine) -> None:
    """Create all Stage 10 bot tables idempotently on ``engine``."""
    BotBase.metadata.create_all(engine)
