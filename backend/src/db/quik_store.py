"""Isolated SQLAlchemy declarative base and table for Stage 8 conditional & OCO orders."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Engine, Index, Integer, String, Text, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.db.sqlite import ExactDecimal, utc_now


class QuikBase(DeclarativeBase):
    """Separate declarative base for Stage 8 QUIK tables on the shared SQLite engine."""


class ConditionalOrderRecord(QuikBase):
    """Persisted STOP_LIMIT, OCO, or TRAILING_STOP conditional order record."""

    __tablename__ = "conditional_orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    broker_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    trigger_ticker: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    ticker_name: Mapped[str] = mapped_column(String(160), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="DRAFT", index=True)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trigger_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    limit_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    protective_spread_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    trail_offset_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    trailing_indent: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    trailing_spread: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    indent_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    peak_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    oco_group_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    linked_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    oco_leg: Mapped[str | None] = mapped_column(String(24), nullable=True)
    take_profit_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    stop_loss_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    estimated_notional_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    estimated_commission_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    max_slippage_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    last_seen_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    executed_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    executed_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_venue: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="LOCAL_TERMINAL",
    )
    broker_stop_order_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )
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
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AlertRecord(QuikBase):
    """Persisted price or indicator alert rule (Stage 13A / Stage 19B)."""

    __tablename__ = "price_alerts"
    __table_args__ = (Index("ix_price_alerts_status_ticker", "status", "ticker"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    rule_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    threshold: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="one_shot")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE", index=True)
    cooldown_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    trigger_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    triggered_value: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    last_triggered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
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


class AlertEventRecord(QuikBase):
    """Historical log of triggered alert events."""

    __tablename__ = "price_alert_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    alert_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    rule_type: Mapped[str] = mapped_column(String(32), nullable=False)
    threshold: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    trigger_value: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class ReconciliationReportRecord(QuikBase):
    """Persisted broker reconciliation report (Stage 14A)."""

    __tablename__ = "reconciliation_reports"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    broker_mode: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    trigger: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    discrepancies_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discrepancies_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    positions_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    synced_actions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


def _ensure_conditional_columns(engine: Engine) -> None:
    """Idempotently add Stage 14A columns to existing SQLite ``conditional_orders`` tables."""
    inspector = inspect(engine)
    if "conditional_orders" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("conditional_orders")}
    stmts: list[str] = []
    if "execution_venue" not in existing:
        stmts.append(
            "ALTER TABLE conditional_orders "
            "ADD COLUMN execution_venue VARCHAR(24) NOT NULL DEFAULT 'LOCAL_TERMINAL'"
        )
    if "broker_stop_order_id" not in existing:
        stmts.append("ALTER TABLE conditional_orders ADD COLUMN broker_stop_order_id VARCHAR(64)")
    if "account_id" not in existing:
        stmts.append("ALTER TABLE conditional_orders ADD COLUMN account_id VARCHAR(128)")
    if "trigger_ticker" not in existing:
        stmts.append("ALTER TABLE conditional_orders ADD COLUMN trigger_ticker VARCHAR(32)")
    if "trailing_indent" not in existing:
        stmts.append("ALTER TABLE conditional_orders ADD COLUMN trailing_indent TEXT")
    if "trailing_spread" not in existing:
        stmts.append("ALTER TABLE conditional_orders ADD COLUMN trailing_spread TEXT")
    if "indent_type" not in existing:
        stmts.append("ALTER TABLE conditional_orders ADD COLUMN indent_type VARCHAR(16)")
    stmts.append(
        "CREATE INDEX IF NOT EXISTS ix_conditional_orders_account_id "
        "ON conditional_orders (account_id)"
    )
    stmts.append(
        "CREATE INDEX IF NOT EXISTS ix_conditional_orders_trigger_ticker "
        "ON conditional_orders (trigger_ticker)"
    )
    if stmts:
        with engine.begin() as conn:
            for stmt in stmts:
                conn.execute(text(stmt))


def _ensure_alert_columns(engine: Engine) -> None:
    """Idempotently add Stage 19B columns and index to existing ``price_alerts`` tables."""
    inspector = inspect(engine)
    if "price_alerts" not in inspector.get_table_names():
        return
    existing = {col["name"] for col in inspector.get_columns("price_alerts")}
    stmts: list[str] = []
    if "triggered_value" not in existing:
        stmts.append("ALTER TABLE price_alerts ADD COLUMN triggered_value TEXT")
    stmts.append(
        "CREATE INDEX IF NOT EXISTS ix_price_alerts_status_ticker ON price_alerts (status, ticker)"
    )
    with engine.begin() as conn:
        for stmt in stmts:
            conn.execute(text(stmt))


def init_quik_db(engine: Engine) -> None:
    """Create all Stage 8 QUIK, Stage 13A/19B alert, and Stage 14A reconciliation tables."""
    QuikBase.metadata.create_all(engine)
    _ensure_conditional_columns(engine)
    _ensure_alert_columns(engine)
    inspector = inspect(engine)
    if "reconciliation_reports" in inspector.get_table_names():
        existing = {col["name"] for col in inspector.get_columns("reconciliation_reports")}
        with engine.begin() as conn:
            if "account_id" not in existing:
                conn.execute(
                    text("ALTER TABLE reconciliation_reports ADD COLUMN account_id VARCHAR(128)")
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_reconciliation_reports_account_id "
                    "ON reconciliation_reports (account_id)"
                )
            )
