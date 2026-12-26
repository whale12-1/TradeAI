"""SQLAlchemy 2.0 SQLite operational and paper-trading storage."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Engine,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)
from sqlalchemy.types import TypeDecorator


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(UTC)


class ExactDecimal(TypeDecorator[Decimal]):
    """Store Decimal values as plain decimal strings to avoid SQLite float drift."""

    impl = String(40)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if isinstance(value, bool | float):
            raise TypeError(
                f"ExactDecimal requires Decimal, int, or str; got {type(value).__name__}"
            )
        if isinstance(value, Decimal):
            dec = value
        elif isinstance(value, int | str):
            try:
                dec = Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid decimal value: {value!r}") from exc
        else:
            raise TypeError(
                f"ExactDecimal requires Decimal, int, or str; got {type(value).__name__}"
            )
        if not dec.is_finite():
            raise ValueError(f"ExactDecimal requires a finite Decimal; got {dec!r}")
        return format(dec, "f")

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        return Decimal(str(value))


class Base(DeclarativeBase):
    """Declarative base for operational SQLite tables."""


class PaperAccount(Base):
    """Virtual paper-trading account state."""

    __tablename__ = "paper_accounts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="RUB")
    cash_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    initial_cash_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    commission_rate_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0.05"),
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

    positions: Mapped[list[PaperPosition]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    trades: Mapped[list[PaperTrade]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    active_orders: Mapped[list[PaperActiveOrder]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )


class PaperPosition(Base):
    """Open position inside a paper account."""

    __tablename__ = "paper_positions"
    __table_args__ = (
        UniqueConstraint("account_id", "ticker", name="uq_paper_positions_account_ticker"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("paper_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    avg_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    account: Mapped[PaperAccount] = relationship(back_populates="positions")


class PaperTrade(Base):
    """Executed paper trade record."""

    __tablename__ = "paper_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("paper_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    commission_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    realized_pnl_rub: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    account: Mapped[PaperAccount] = relationship(back_populates="trades")


class PaperActiveOrder(Base):
    """Passive resting LIMIT order inside a paper account with reserved cash or shares."""

    __tablename__ = "paper_active_orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("paper_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False, default="LIMIT")
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    limit_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    reserved_cash_rub: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0"),
    )
    reserved_shares: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE", index=True)
    diff_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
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
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    account: Mapped[PaperAccount] = relationship(back_populates="active_orders")


class RiskSetting(Base):
    """Global risk limits and kill-switch state."""

    __tablename__ = "risk_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trading_halted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_position_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("25.00"),
    )
    max_position_weight_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("25.00"),
    )
    max_risk_per_trade_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("1.50"),
    )
    daily_loss_limit_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("3.00"),
    )
    max_daily_loss_rub: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("50000.00"),
    )
    max_trades_per_day: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    cooldown_losses_trigger: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    cooldown_until_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    stock_commission_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0.05"),
    )
    futures_commission_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0.01"),
    )
    block_overnight_warn: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    antitilt_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class ChartAnnotationRecord(Base):
    __tablename__ = "chart_annotations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    timeframe: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    shape_type: Mapped[str] = mapped_column(String(32), nullable=False)
    price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    price_end: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    price_channel: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    ts_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ts_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ts_channel: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    style: Mapped[str] = mapped_column(String(32), nullable=False, default="solid")
    color: Mapped[str] = mapped_column(String(32), nullable=False, default="accent")
    locked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class IndicatorPresetRecord(Base):
    __tablename__ = "indicator_presets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    indicators_json: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TransactionPocketItemRecord(Base):
    """Human-staged draft order stored in the Transaction Pocket."""

    __tablename__ = "transaction_pocket_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)
    lots: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    time_in_force: Mapped[str] = mapped_column(String(16), nullable=False, default="DAY")
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class RiskAuditEvent(Base):
    """Audit trail for risk control events such as anti-tilt cooldown trigger/reset."""

    __tablename__ = "risk_audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    previous_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


class OrderDiffRecord(Base):
    """Persisted Order Diff draft/executed/rejected ticket with RiskEngine snapshot."""

    __tablename__ = "order_diffs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    broker_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False, default="MARKET")
    limit_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    entry_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    stop_loss: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    take_profit: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    risk_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    risk_rub: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="DRAFT", index=True)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False, default="OK")
    before_after_json: Mapped[str] = mapped_column(Text, nullable=False)
    checks_json: Mapped[str] = mapped_column(Text, nullable=False)
    execution_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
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
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ModelProfile(Base):
    """Registered local or downloaded GGUF model profile for Model Hub."""

    __tablename__ = "model_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    file_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    lora_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    download_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params_b: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    quantization: Mapped[str | None] = mapped_column(String(32), nullable=True)
    context_length: Mapped[int] = mapped_column(Integer, nullable=False, default=8192)
    gpu_layers: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    supports_vision: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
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


class LlmConfig(Base):
    """Singleton Model Hub configuration. Stores DPAPI vault key reference only."""

    __tablename__ = "llm_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    active_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="fallback")
    active_model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llama_server_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    ollama_url: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        default="http://127.0.0.1:11434",
    )
    ollama_model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    cloud_base_url: Mapped[str | None] = mapped_column(String(256), nullable=True)
    cloud_model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    cloud_api_key_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    battery_saver_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ctx_size: Mapped[int] = mapped_column(Integer, nullable=False, default=8192)
    n_gpu_layers: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class CopilotMessage(Base):
    """Persisted AI Copilot chat message with optional tool trace and OrderDiff link."""

    __tablename__ = "copilot_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    mentions_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_trace_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_diff_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("order_diffs.id", ondelete="SET NULL"),
        nullable=True,
    )
    attachment_meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


class BrokerProfile(Base):
    """Broker mode metadata. Stores DPAPI vault key references only, never raw tokens."""

    __tablename__ = "broker_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    token_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class XrayTradeRecord(Base):
    """Persisted closed trade for Account X-Ray analytics and personal Meta-Model training."""

    __tablename__ = "xray_trades"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    asset_class: Mapped[str] = mapped_column(String(24), nullable=False, default="stock")
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    entry_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    exit_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    entry_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    exit_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    gross_pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    commission_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    net_pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    net_pnl_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    hold_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    features_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


class MetaModelRunRecord(Base):
    """Training run snapshot for the local personal Meta-Model (CatBoost / HGB)."""

    __tablename__ = "meta_model_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    engine: Mapped[str] = mapped_column(String(40), nullable=False)
    trades_count: Mapped[int] = mapped_column(Integer, nullable=False)
    train_count: Mapped[int] = mapped_column(Integer, nullable=False)
    val_count: Mapped[int] = mapped_column(Integer, nullable=False)
    train_time_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    val_auc: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    val_accuracy: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    val_precision_top_bucket: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    val_pnl_baseline_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    val_pnl_filtered_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    val_pnl_saved_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    model_path: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    trained_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class NewsSourceRecord(Base):
    """Configured news source for the MOEX News Radar engine."""

    __tablename__ = "news_sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    items_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )


class NewsItemRecord(Base):
    """Deduplicated and classified financial news item."""

    __tablename__ = "news_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dedup_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    primary_source: Mapped[str] = mapped_column(String(160), nullable=False)
    sources_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    repost_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tickers_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    sentiment: Mapped[str] = mapped_column(String(16), nullable=False)
    impact_score: Mapped[int] = mapped_column(Integer, nullable=False)
    shock_level: Mapped[str] = mapped_column(String(16), nullable=False)
    trigger_phrases_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    classified_by: Mapped[str] = mapped_column(String(32), nullable=False, default="rules")
    ts_published_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    ts_received_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class ModuleStateRecord(Base):
    """Persisted Stage 8 modular terminal state, active profile, and cache retention."""

    __tablename__ = "module_states"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    active_profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=90)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class UserWorkspaceRecord(Base):
    """Persisted Stage 8 user workspace layout preset."""

    __tablename__ = "user_workspaces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    view_type: Mapped[str] = mapped_column(String(32), nullable=False, default="trading")
    layout_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    layout_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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


class NotificationRecord(Base):
    """Unified persistent notification history."""

    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    ticker: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    dedup_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class NotificationSettingsRecord(Base):
    """Non-secret Notification Center routing preferences."""

    __tablename__ = "notification_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    telegram_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    webhook_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    categories_enabled_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    min_severity: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    sound_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    desktop_toast_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    quiet_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class UserHotkeyRecord(Base):
    """Server-persisted normalized terminal hotkey binding."""

    __tablename__ = "user_hotkeys"

    action_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key_combo: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ScreenerFilterPresetRecord(Base):
    """Saved safe-Decimal screener formula filter preset (Stage 22-2A)."""

    __tablename__ = "screener_filter_presets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    expr: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ScreenerFormatRuleRecord(Base):
    """Server-side screener conditional formatting rule using an Obsidian tone."""

    __tablename__ = "screener_format_rules"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    target_column: Mapped[str] = mapped_column(String(48), nullable=False, default="*")
    expr: Mapped[str] = mapped_column(Text, nullable=False)
    tone: Mapped[str] = mapped_column(String(16), nullable=False, default="neutral")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ProxySettingsRecord(Base):
    """Non-secret outbound proxy settings; credentials live only in the DPAPI vault."""

    __tablename__ = "proxy_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    scheme: Mapped[str] = mapped_column(String(16), nullable=False, default="http")
    host: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    no_proxy_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class AiWidgetRecord(Base):
    """Stage 24B persistent read-only declarative AI widget."""

    __tablename__ = "ai_widgets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    renderer: Mapped[str] = mapped_column(String(32), nullable=False)
    subtitle: Mapped[str | None] = mapped_column(String(160), nullable=True)
    spec_json: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_config_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class AiPlaybookRecord(Base):
    """Stage 24B built-in and custom AI Playbooks (/skills)."""

    __tablename__ = "ai_playbooks"

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(240), nullable=False, default="")
    prompt_template: Mapped[str] = mapped_column(Text, nullable=False)
    tools_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class QuantResearchRunRecord(Base):
    """Stage 24C bounded iterative Quant Investigator research runs."""

    __tablename__ = "quant_research_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    goal: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="COMPLETED")
    verdict: Mapped[str] = mapped_column(String(32), nullable=False)
    iterations_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    adopt_shadow_candidate_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class TraderRulesRecord(Base):
    """Stage 25A singleton user-authored `.traderules` Markdown document."""

    __tablename__ = "trader_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class AiStructuredFeedbackRecord(Base):
    """Stage 25A structured thumbs-up/down feedback for AI traces and LoRA curation."""

    __tablename__ = "ai_structured_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    vote: Mapped[str] = mapped_column(String(16), nullable=False)
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ResearchDocumentRecord(Base):
    """Stage 25B local research document metadata stored under data/research_docs/."""

    __tablename__ = "research_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    extension: Mapped[str] = mapped_column(String(16), nullable=False)
    mime_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="application/octet-stream"
    )
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    storage_relpath: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class ResearchDocChunkRecord(Base):
    """Stage 25B extracted page chunks for CPU-only BM25 lexical retrieval."""

    __tablename__ = "research_doc_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("research_documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    bbox_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class BrokerTransactionRecord(Base):
    """Stage 28A unified execution ledger for broker orders, stops, rejections, and blocks."""

    __tablename__ = "broker_transactions"
    __table_args__ = (
        Index("ix_broker_transactions_ts_status", "ts_utc", "status"),
        Index("ix_broker_transactions_ticker_ts", "ticker", "ts_utc"),
    )

    tx_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ts_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    broker_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str | None] = mapped_column(String(8), nullable=True)
    lots: Mapped[int | None] = mapped_column(Integer, nullable=True)
    requested_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    reference_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    filled_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    slippage_bps: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)


class OtoLinkedOrderRecord(Base):
    """Stage 28B OTO ('По исполнению') linked entry-limit + protective broker-server SL/TP."""

    __tablename__ = "oto_linked_orders"
    __table_args__ = (
        Index("ix_oto_linked_orders_status_ticker", "status", "ticker"),
        Index("ix_oto_linked_orders_entry_order_id", "entry_order_id"),
    )

    oto_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
    broker_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    entry_side: Mapped[str] = mapped_column(String(8), nullable=False)
    entry_lots: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    time_in_force: Mapped[str] = mapped_column(String(16), nullable=False, default="DAY")
    entry_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sl_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    tp_price: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    protective_spread_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("0.20")
    )
    trigger_venue: Mapped[str] = mapped_column(
        String(32), nullable=False, default="LOCAL_TERMINAL_ON_FILL"
    )
    protection_venue: Mapped[str] = mapped_column(
        String(32), nullable=False, default="BROKER_SERVER"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ARMED_WAITING_FILL")
    filled_lots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sl_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tp_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class NewsSourceConfigRecord(Base):
    """Stage 30A tiered multi-source news registry and runtime health state."""

    __tablename__ = "news_source_configs"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    tier: Mapped[int] = mapped_column(Integer, nullable=False, default=2, index=True)
    trust_weight: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("0.80")
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="rss")
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    telegram_slug: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    last_ok_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    items_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class NewsStoryRecord(Base):
    """Stage 30A clustered, cross-source verified news story with Decimal impact & reaction."""

    __tablename__ = "news_stories"
    __table_args__ = (
        Index("ix_news_stories_first_seen_impact", "first_seen_utc", "impact_score"),
        Index("ix_news_stories_verification_first_seen", "verification_status", "first_seen_utc"),
    )

    story_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dedup_signature: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    canonical_title: Mapped[str] = mapped_column(Text, nullable=False)
    sanitized_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    primary_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    primary_source_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    primary_source_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    tickers_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    sentiment: Mapped[str] = mapped_column(String(16), nullable=False, default="NEUTRAL")
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    credibility_multiplier: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("0.60")
    )
    novelty_multiplier: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("1.00")
    )
    reaction_multiplier: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("1.00")
    )
    taxonomy_base_score: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("30.00")
    )
    impact_score: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("0"), index=True
    )
    reaction_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    reaction_ticker: Mapped[str | None] = mapped_column(String(32), nullable=True)
    price_delta_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    price_delta_atr: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    volume_spike_ratio: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    sources_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    last_seen_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class NewsStorySourceRecord(Base):
    """Stage 30A individual source observation linked to a canonical news story."""

    __tablename__ = "news_story_sources"
    __table_args__ = (
        UniqueConstraint("story_id", "source_id", name="uq_news_story_sources_story_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    story_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("news_stories.story_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_name: Mapped[str] = mapped_column(String(160), nullable=False)
    tier: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ts_published_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class NotificationInboxRecord(Base):
    """Stage 30B unified actionable notification inbox."""

    __tablename__ = "notification_inbox"
    __table_args__ = (
        Index("ix_notification_inbox_is_read_ts", "is_read", "ts_utc"),
        Index("ix_notification_inbox_category_ts", "category", "ts_utc"),
    )

    notif_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ts_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    category: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ticker: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    source_label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    verification_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action_target_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    dedup_key: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)


class NotificationPreferencesRecord(Base):
    """Stage 30B singleton notification routing & DND preferences."""

    __tablename__ = "notification_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    dnd_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    categories_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


def create_sqlite_engine(db_path: Path) -> Engine:
    """Create a SQLAlchemy engine configured for SQLite with WAL and foreign keys."""
    is_memory = str(db_path) == ":memory:"
    if is_memory:
        url = "sqlite:///:memory:"
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{db_path.resolve().as_posix()}"

    engine = create_engine(
        url,
        future=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()

    return engine


def _migrate_existing_tables(engine: Engine) -> None:
    """Safely add Stage 2 columns to pre-existing SQLite databases (idempotent)."""
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(risk_settings)")).fetchall()}
        migrations: tuple[tuple[str, str], ...] = (
            ("max_position_weight_pct", "VARCHAR(40) NOT NULL DEFAULT '25.00'"),
            ("max_risk_per_trade_pct", "VARCHAR(40) NOT NULL DEFAULT '1.50'"),
            ("daily_loss_limit_pct", "VARCHAR(40) NOT NULL DEFAULT '3.00'"),
            ("max_trades_per_day", "INTEGER NOT NULL DEFAULT 8"),
            ("cooldown_losses_trigger", "INTEGER NOT NULL DEFAULT 2"),
            ("cooldown_minutes", "INTEGER NOT NULL DEFAULT 15"),
            ("cooldown_until_utc", "TEXT"),
            ("stock_commission_pct", "TEXT NOT NULL DEFAULT '0.05'"),
            ("futures_commission_pct", "TEXT NOT NULL DEFAULT '0.01'"),
            ("block_overnight_warn", "INTEGER NOT NULL DEFAULT 1"),
            ("antitilt_enabled", "INTEGER NOT NULL DEFAULT 1"),
        )
        for col_name, col_def in migrations:
            if col_name not in cols:
                conn.execute(text(f"ALTER TABLE risk_settings ADD COLUMN {col_name} {col_def}"))
        if "max_position_pct" in cols and "max_position_weight_pct" not in cols:
            conn.execute(
                text("UPDATE risk_settings SET max_position_weight_pct = max_position_pct")
            )

        trade_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(paper_trades)")).fetchall()
        }
        if "realized_pnl_rub" not in trade_cols:
            conn.execute(text("ALTER TABLE paper_trades ADD COLUMN realized_pnl_rub TEXT"))

        diff_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(order_diffs)")).fetchall()
        }
        diff_migrations: tuple[tuple[str, str], ...] = (
            ("order_type", "VARCHAR(16) NOT NULL DEFAULT 'MARKET'"),
            ("limit_price", "VARCHAR(40)"),
            ("account_id", "VARCHAR(128)"),
        )
        for col_name, col_def in diff_migrations:
            if col_name not in diff_cols:
                conn.execute(text(f"ALTER TABLE order_diffs ADD COLUMN {col_name} {col_def}"))
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_order_diffs_account_id ON order_diffs (account_id)")
        )

        # Phase 2: idempotent chart_annotations columns for parallel_channel
        ann_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(chart_annotations)")).fetchall()
        }
        if ann_cols:
            if "price_channel" not in ann_cols:
                conn.execute(
                    text("ALTER TABLE chart_annotations ADD COLUMN price_channel VARCHAR(40)")
                )
            if "ts_channel" not in ann_cols:
                conn.execute(text("ALTER TABLE chart_annotations ADD COLUMN ts_channel DATETIME"))

        # Stage 23-1: idempotent user_workspaces.layout_version migration
        ws_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(user_workspaces)")).fetchall()
        }
        if ws_cols and "layout_version" not in ws_cols:
            conn.execute(
                text(
                    "ALTER TABLE user_workspaces "
                    "ADD COLUMN layout_version INTEGER NOT NULL DEFAULT 0"
                )
            )


def _ensure_stage22_tables(engine: Engine) -> None:
    """Idempotently add Stage 22-2A columns/indexes to pre-existing SQLite tables."""
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    column_specs: dict[str, tuple[tuple[str, str], ...]] = {
        "screener_filter_presets": (
            ("name", "VARCHAR(120) NOT NULL DEFAULT ''"),
            ("expr", "TEXT NOT NULL DEFAULT ''"),
        ),
        "screener_format_rules": (
            ("name", "VARCHAR(120) NOT NULL DEFAULT ''"),
            ("enabled", "INTEGER NOT NULL DEFAULT 1"),
            ("target_column", "VARCHAR(48) NOT NULL DEFAULT '*'"),
            ("expr", "TEXT NOT NULL DEFAULT ''"),
            ("tone", "VARCHAR(16) NOT NULL DEFAULT 'neutral'"),
            ("priority", "INTEGER NOT NULL DEFAULT 100"),
        ),
        "proxy_settings": (
            ("enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("scheme", "VARCHAR(16) NOT NULL DEFAULT 'http'"),
            ("host", "VARCHAR(255) NOT NULL DEFAULT ''"),
            ("port", "INTEGER NOT NULL DEFAULT 0"),
            ("no_proxy_json", "TEXT NOT NULL DEFAULT '[]'"),
        ),
    }
    with engine.begin() as conn:
        for table_name, columns in column_specs.items():
            if table_name not in table_names:
                continue
            existing = {col["name"] for col in inspector.get_columns(table_name)}
            for col_name, col_def in columns:
                if col_name not in existing:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_screener_format_rules_enabled_priority "
                "ON screener_format_rules (enabled, priority)"
            )
        )


def init_sqlite_db(engine: Engine) -> None:
    """Create all operational SQLite tables and apply idempotent column migrations."""
    # Ensure Stage 4 journal & Copilot feedback models are registered on Base.metadata.
    from src.db import journal_models as _journal_models  # noqa: F401

    Base.metadata.create_all(engine)
    _migrate_existing_tables(engine)
    _ensure_stage22_tables(engine)
    _ensure_stage24_tables(engine)
    _ensure_stage25_tables(engine)
    _ensure_stage28_tables(engine)
    _ensure_stage30a_tables(engine)
    _ensure_stage30b_tables(engine)


def _ensure_stage30b_tables(engine: Engine) -> None:
    """Idempotently ensure Stage 30B notification inbox indexes on pre-existing DBs."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_notification_inbox_is_read_ts "
                "ON notification_inbox (is_read, ts_utc)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_notification_inbox_category_ts "
                "ON notification_inbox (category, ts_utc)"
            )
        )


def _ensure_stage30a_tables(engine: Engine) -> None:
    """Idempotently ensure Stage 30A news intelligence indexes on pre-existing DBs."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_news_stories_first_seen_impact "
                "ON news_stories (first_seen_utc, impact_score)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_news_stories_verification_first_seen "
                "ON news_stories (verification_status, first_seen_utc)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_news_story_sources_story_id "
                "ON news_story_sources (story_id)"
            )
        )


def _ensure_stage28_tables(engine: Engine) -> None:
    """Idempotently ensure Stage 28 indexes on pre-existing SQLite databases."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_broker_transactions_ts_status "
                "ON broker_transactions (ts_utc, status)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_broker_transactions_ticker_ts "
                "ON broker_transactions (ticker, ts_utc)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_broker_transactions_broker_order_id "
                "ON broker_transactions (broker_order_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_oto_linked_orders_status_ticker "
                "ON oto_linked_orders (status, ticker)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_oto_linked_orders_entry_order_id "
                "ON oto_linked_orders (entry_order_id)"
            )
        )


def _ensure_stage24_tables(engine: Engine) -> None:
    """Idempotently ensure Stage 24 indexes on pre-existing SQLite databases."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_quant_research_runs_created_at "
                "ON quant_research_runs (created_at)"
            )
        )


def _ensure_stage25_tables(engine: Engine) -> None:
    """Idempotently ensure Stage 25 indexes on pre-existing SQLite databases."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_ai_structured_feedback_trace_id "
                "ON ai_structured_feedback (trace_id)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_ai_structured_feedback_created_at "
                "ON ai_structured_feedback (created_at)"
            )
        )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a configured SQLAlchemy session factory."""
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def prune_telemetry_tables(
    session_factory: sessionmaker[Session],
    *,
    drift_days: int = 30,
    drift_max_rows: int = 20_000,
    basis_days: int = 90,
    iv_days: int = 90,
    notification_days: int = 30,
    notification_max_rows: int = 5_000,
    quant_runs_days: int = 90,
    quant_runs_max_rows: int = 500,
    transaction_days: int = 90,
    transaction_max_rows: int = 50_000,
    news_stories_days: int = 90,
    news_stories_max_rows: int = 10_000,
    inbox_days: int = 90,
    inbox_max_rows: int = 20_000,
    now_utc: datetime | None = None,
) -> dict[str, int]:
    """Prune high-growth telemetry tables to bounded retention windows (idempotent).

    Tables managed:
    - ``bot_drift_events``: last ``drift_days`` days AND at most ``drift_max_rows`` rows.
    - ``perpetual_basis_snapshots``: last ``basis_days`` days.
    - ``option_iv_snapshots``: last ``iv_days`` days.
    - ``notifications``: last ``notification_days`` days AND at most ``notification_max_rows`` rows.
    - ``quant_research_runs``: last ``quant_runs_days`` days AND at most ``quant_runs_max_rows``.
    - ``broker_transactions``: last ``transaction_days`` days AND at most ``transaction_max_rows``.
    - ``news_stories``: last ``news_stories_days`` days AND at most ``news_stories_max_rows``.
    - ``notification_inbox``: last ``inbox_days`` days AND at most ``inbox_max_rows``.
    """
    from datetime import timedelta

    from sqlalchemy import delete, func, select

    from src.db.bot_store import (
        BotDriftEventRecord,
        OptionIvSnapshotRecord,
        PerpetualBasisSnapshotRecord,
    )

    now = now_utc or utc_now()
    drift_cutoff = now - timedelta(days=max(1, int(drift_days)))
    basis_cutoff = now - timedelta(days=max(1, int(basis_days)))
    iv_cutoff = now - timedelta(days=max(1, int(iv_days)))
    notification_cutoff = now - timedelta(days=max(1, int(notification_days)))
    quant_cutoff = now - timedelta(days=max(1, int(quant_runs_days)))
    tx_cutoff = now - timedelta(days=max(1, int(transaction_days)))
    news_stories_cutoff = now - timedelta(days=max(1, int(news_stories_days)))
    inbox_cutoff = now - timedelta(days=max(1, int(inbox_days)))

    deleted_drift = 0
    deleted_basis = 0
    deleted_iv = 0
    deleted_notifications = 0
    deleted_quant = 0
    deleted_tx = 0
    deleted_news_stories = 0
    deleted_inbox = 0

    with session_factory() as session:
        res_drift = session.execute(
            delete(BotDriftEventRecord).where(BotDriftEventRecord.created_at < drift_cutoff)
        )
        deleted_drift += int(getattr(res_drift, "rowcount", 0) or 0)

        max_rows = max(1, int(drift_max_rows))
        total_drift = int(session.execute(select(func.count(BotDriftEventRecord.id))).scalar() or 0)
        if total_drift > max_rows:
            excess = total_drift - max_rows
            oldest_ids = (
                session.execute(
                    select(BotDriftEventRecord.id)
                    .order_by(BotDriftEventRecord.created_at.asc(), BotDriftEventRecord.id.asc())
                    .limit(excess)
                )
                .scalars()
                .all()
            )
            if oldest_ids:
                res_cap = session.execute(
                    delete(BotDriftEventRecord).where(BotDriftEventRecord.id.in_(oldest_ids))
                )
                deleted_drift += int(getattr(res_cap, "rowcount", 0) or 0)

        res_basis = session.execute(
            delete(PerpetualBasisSnapshotRecord).where(
                PerpetualBasisSnapshotRecord.ts_utc < basis_cutoff
            )
        )
        deleted_basis += int(getattr(res_basis, "rowcount", 0) or 0)

        res_iv = session.execute(
            delete(OptionIvSnapshotRecord).where(OptionIvSnapshotRecord.ts_utc < iv_cutoff)
        )
        deleted_iv += int(getattr(res_iv, "rowcount", 0) or 0)

        res_notifications = session.execute(
            delete(NotificationRecord).where(NotificationRecord.created_at < notification_cutoff)
        )
        deleted_notifications += int(getattr(res_notifications, "rowcount", 0) or 0)
        notification_cap = max(1, int(notification_max_rows))
        total_notifications = int(
            session.execute(select(func.count(NotificationRecord.id))).scalar() or 0
        )
        if total_notifications > notification_cap:
            excess = total_notifications - notification_cap
            oldest_notification_ids = (
                session.execute(
                    select(NotificationRecord.id)
                    .order_by(NotificationRecord.created_at.asc(), NotificationRecord.id.asc())
                    .limit(excess)
                )
                .scalars()
                .all()
            )
            if oldest_notification_ids:
                result = session.execute(
                    delete(NotificationRecord).where(
                        NotificationRecord.id.in_(oldest_notification_ids)
                    )
                )
                deleted_notifications += int(getattr(result, "rowcount", 0) or 0)

        res_quant = session.execute(
            delete(QuantResearchRunRecord).where(QuantResearchRunRecord.created_at < quant_cutoff)
        )
        deleted_quant += int(getattr(res_quant, "rowcount", 0) or 0)
        quant_cap = max(1, int(quant_runs_max_rows))
        total_quant = int(
            session.execute(select(func.count(QuantResearchRunRecord.id))).scalar() or 0
        )
        if total_quant > quant_cap:
            excess_q = total_quant - quant_cap
            oldest_quant_ids = (
                session.execute(
                    select(QuantResearchRunRecord.id)
                    .order_by(
                        QuantResearchRunRecord.created_at.asc(),
                        QuantResearchRunRecord.id.asc(),
                    )
                    .limit(excess_q)
                )
                .scalars()
                .all()
            )
            if oldest_quant_ids:
                res_q_cap = session.execute(
                    delete(QuantResearchRunRecord).where(
                        QuantResearchRunRecord.id.in_(oldest_quant_ids)
                    )
                )
                deleted_quant += int(getattr(res_q_cap, "rowcount", 0) or 0)

        res_tx = session.execute(
            delete(BrokerTransactionRecord).where(BrokerTransactionRecord.ts_utc < tx_cutoff)
        )
        deleted_tx += int(getattr(res_tx, "rowcount", 0) or 0)
        tx_cap = max(1, int(transaction_max_rows))
        total_tx = int(
            session.execute(select(func.count(BrokerTransactionRecord.tx_id))).scalar() or 0
        )
        if total_tx > tx_cap:
            excess_tx = total_tx - tx_cap
            oldest_tx_ids = (
                session.execute(
                    select(BrokerTransactionRecord.tx_id)
                    .order_by(
                        BrokerTransactionRecord.ts_utc.asc(),
                        BrokerTransactionRecord.tx_id.asc(),
                    )
                    .limit(excess_tx)
                )
                .scalars()
                .all()
            )
            if oldest_tx_ids:
                res_tx_cap = session.execute(
                    delete(BrokerTransactionRecord).where(
                        BrokerTransactionRecord.tx_id.in_(oldest_tx_ids)
                    )
                )
                deleted_tx += int(getattr(res_tx_cap, "rowcount", 0) or 0)

        res_ns = session.execute(
            delete(NewsStoryRecord).where(NewsStoryRecord.first_seen_utc < news_stories_cutoff)
        )
        deleted_news_stories += int(getattr(res_ns, "rowcount", 0) or 0)
        ns_cap = max(1, int(news_stories_max_rows))
        total_ns = int(session.execute(select(func.count(NewsStoryRecord.story_id))).scalar() or 0)
        if total_ns > ns_cap:
            excess_ns = total_ns - ns_cap
            oldest_ns_ids = (
                session.execute(
                    select(NewsStoryRecord.story_id)
                    .order_by(
                        NewsStoryRecord.first_seen_utc.asc(),
                        NewsStoryRecord.story_id.asc(),
                    )
                    .limit(excess_ns)
                )
                .scalars()
                .all()
            )
            if oldest_ns_ids:
                res_ns_cap = session.execute(
                    delete(NewsStoryRecord).where(NewsStoryRecord.story_id.in_(oldest_ns_ids))
                )
                deleted_news_stories += int(getattr(res_ns_cap, "rowcount", 0) or 0)

        res_inbox = session.execute(
            delete(NotificationInboxRecord).where(NotificationInboxRecord.ts_utc < inbox_cutoff)
        )
        deleted_inbox += int(getattr(res_inbox, "rowcount", 0) or 0)
        inbox_cap = max(1, int(inbox_max_rows))
        total_inbox = int(
            session.execute(select(func.count(NotificationInboxRecord.notif_id))).scalar() or 0
        )
        if total_inbox > inbox_cap:
            excess_inb = total_inbox - inbox_cap
            oldest_inb_ids = (
                session.execute(
                    select(NotificationInboxRecord.notif_id)
                    .order_by(
                        NotificationInboxRecord.ts_utc.asc(),
                        NotificationInboxRecord.notif_id.asc(),
                    )
                    .limit(excess_inb)
                )
                .scalars()
                .all()
            )
            if oldest_inb_ids:
                res_inb_cap = session.execute(
                    delete(NotificationInboxRecord).where(
                        NotificationInboxRecord.notif_id.in_(oldest_inb_ids)
                    )
                )
                deleted_inbox += int(getattr(res_inb_cap, "rowcount", 0) or 0)

        session.commit()

    return {
        "bot_drift_events_deleted": deleted_drift,
        "perpetual_basis_snapshots_deleted": deleted_basis,
        "option_iv_snapshots_deleted": deleted_iv,
        "notifications_deleted": deleted_notifications,
        "quant_research_runs_deleted": deleted_quant,
        "broker_transactions_deleted": deleted_tx,
        "news_stories_deleted": deleted_news_stories,
        "notification_inbox_deleted": deleted_inbox,
    }
