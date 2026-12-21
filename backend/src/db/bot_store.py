"""Isolated SQLAlchemy declarative base and tables for Stage 10 trading bots."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Engine, Index, Integer, String, Text, inspect, text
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


class BotSearchRunRecord(BotBase):
    """One Stage 11 mass Walk-Forward search run (request + summary)."""

    __tablename__ = "bot_search_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="COMPLETED")
    request_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    filter_config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class BotTrialRecord(BotBase):
    """Flat journal row of every evaluated trial (IS vs OOS + verdict)."""

    __tablename__ = "bot_trials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    candidate_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    verdict: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    composite_score: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    is_expectancy_r: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    oos_expectancy_r: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    is_trades: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    oos_trades: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_net_pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    oos_net_pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    oos_gross_pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    oos_fees_to_gross_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    cost_dominated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    oos_max_dd_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    stability_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    verdict_reason_ru: Mapped[str] = mapped_column(Text, nullable=False, default="")
    params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class BotCandidateRecord(BotBase):
    """Best found Walk-Forward candidate with its full IS/OOS payload and adoption state."""

    __tablename__ = "bot_candidates"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    verdict: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    composite_score: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    is_expectancy_r: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    oos_expectancy_r: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    oos_net_pnl_rub: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    oos_fees_to_gross_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    cost_dominated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    oos_max_dd_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    stability_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    verdict_reason_ru: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    filter_config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    funnel_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    filter_reasons_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    passes_filters: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    oos_distinct_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    folds_positive_net: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    oos_median_r: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    max_consecutive_losses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    oos_stress_2x_net_pnl_rub: Mapped[Decimal] = mapped_column(
        ExactDecimal,
        nullable=False,
        default=Decimal("0"),
    )
    adopted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    adopted_bot_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    adopted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class BotConfigRecord(BotBase):
    """Adopted Stage 11 candidate config currently attached to a bot."""

    __tablename__ = "bot_configs"

    bot_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    candidate_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    tp_atr_mult: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    sl_atr_mult: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    time_exit_bars: Mapped[int] = mapped_column(Integer, nullable=False)
    session_filter: Mapped[str] = mapped_column(String(16), nullable=False, default="all")
    rvol_min: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    zscore_threshold: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    commission_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    tickers_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    execution_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="market_open")
    risk_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False, default=Decimal("1.00"))
    ml_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="off")
    ml_min_prob: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("0.50")
    )
    is_autopilot: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    broker_stop_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    open_position_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    exit_policy_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    max_cluster_risk_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    dd_throttle_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    force_eod_flat: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    min_atr_to_cost_ratio: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    source: Mapped[str] = mapped_column(String(24), nullable=False, default="ADOPTED")
    adopted_at: Mapped[datetime] = mapped_column(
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


class BotDriftEventRecord(BotBase):
    """Drift & Cost Guard journal: auto-pauses, freezes, blocked promotions, adoptions."""

    __tablename__ = "bot_drift_events"
    __table_args__ = (
        Index("ix_bot_drift_events_bot_created", "bot_id", "created_at"),
        Index("ix_bot_drift_events_type_created", "event_type", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bot_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="WARN")
    action: Mapped[str] = mapped_column(String(24), nullable=False, default="INFO")
    previous_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    new_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason_ru: Mapped[str] = mapped_column(Text, nullable=False, default="")
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class AutopilotRiskConfigRecord(BotBase):
    """Persisted Stage 17C portfolio-level Vol-Targeting & Cash-Overlay settings."""

    __tablename__ = "autopilot_risk_config"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    vol_target_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    target_annual_vol_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("12.00")
    )
    max_vol_scale: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("2.50")
    )
    max_portfolio_heat_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("8.00")
    )
    cash_overlay_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cash_overlay_ticker: Mapped[str] = mapped_column(String(16), nullable=False, default="LQDT")
    cash_overlay_target_pct: Mapped[Decimal] = mapped_column(
        ExactDecimal, nullable=False, default=Decimal("80.00")
    )
    allocation_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="equal")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class BotLiveSignalRecord(BotBase):
    """Persisted causal live signal emitted on a closed bar by a SHADOW/PAPER bot."""

    __tablename__ = "bot_live_signals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dedup_key: Mapped[str] = mapped_column(String(180), nullable=False, unique=True, index=True)
    bot_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    bar_ts: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    stop_loss: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    take_profit: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    atr: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ml_score: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    regime_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    regime_label_ru: Mapped[str | None] = mapped_column(String(80), nullable=True)
    execution_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SHADOW_LOGGED"
    )
    order_diff_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    broker_stop_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    execution_venue: Mapped[str | None] = mapped_column(String(32), nullable=True)
    slippage_bps: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )


class PerpetualBasisSnapshotRecord(BotBase):
    """Stage 17D live perpetual-vs-spot basis snapshot for future Cash-and-Carry research."""

    __tablename__ = "perpetual_basis_snapshots"
    __table_args__ = (Index("ix_perpetual_basis_perp_ts", "perp_ticker", "ts_utc"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    perp_ticker: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    spot_ticker: Mapped[str] = mapped_column(String(32), nullable=False)
    perp_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    spot_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    basis_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    annualized_basis_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    spread_bps: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)


class OptionIvSnapshotRecord(BotBase):
    """Stage 18B causal ATM IV / 25d Skew snapshot for FORTS ROPD options."""

    __tablename__ = "option_iv_snapshots"
    __table_args__ = (Index("ix_option_iv_underlying_ts", "underlying", "ts_utc"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )
    underlying: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    expiry_date: Mapped[str] = mapped_column(String(10), nullable=False)
    dte: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    underlying_price: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    atm_iv_pct: Mapped[Decimal] = mapped_column(ExactDecimal, nullable=False)
    skew_25d_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    put_call_oi_ratio: Mapped[Decimal | None] = mapped_column(ExactDecimal, nullable=True)
    iv_regime: Mapped[str] = mapped_column(String(16), nullable=False, default="NORMAL")


_STAGE_11_2_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "bot_search_runs": [
        ("filter_config_json", "TEXT NOT NULL DEFAULT '{}'"),
    ],
    "bot_candidates": [
        ("filter_config_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("funnel_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("filter_reasons_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("passes_filters", "BOOLEAN NOT NULL DEFAULT 1"),
        ("oos_distinct_days", "INTEGER NOT NULL DEFAULT 0"),
        ("folds_positive_net", "INTEGER NOT NULL DEFAULT 0"),
        ("oos_median_r", "VARCHAR(40)"),
        ("max_consecutive_losses", "INTEGER NOT NULL DEFAULT 0"),
        ("oos_stress_2x_net_pnl_rub", "VARCHAR(40) NOT NULL DEFAULT '0'"),
    ],
    "bot_configs": [
        ("tickers_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("execution_mode", "VARCHAR(24) NOT NULL DEFAULT 'market_open'"),
        ("risk_pct", "VARCHAR(40) NOT NULL DEFAULT '1.00'"),
        ("ml_mode", "VARCHAR(24) NOT NULL DEFAULT 'off'"),
        ("ml_min_prob", "VARCHAR(40) NOT NULL DEFAULT '0.50'"),
        ("is_autopilot", "BOOLEAN NOT NULL DEFAULT 0"),
        ("broker_stop_order_id", "VARCHAR(64)"),
        ("open_position_json", "TEXT"),
        ("exit_policy_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("max_cluster_risk_pct", "VARCHAR(40)"),
        ("dd_throttle_pct", "VARCHAR(40)"),
        ("force_eod_flat", "BOOLEAN NOT NULL DEFAULT 0"),
        ("min_atr_to_cost_ratio", "VARCHAR(40)"),
    ],
    "bot_live_signals": [
        ("broker_order_id", "VARCHAR(64)"),
        ("broker_stop_order_id", "VARCHAR(64)"),
        ("execution_venue", "VARCHAR(32)"),
        ("slippage_bps", "VARCHAR(40)"),
    ],
    "autopilot_risk_config": [
        ("allocation_mode", "VARCHAR(16) NOT NULL DEFAULT 'equal'"),
    ],
}


_STAGE_18A_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("ix_bot_drift_events_bot_created", "bot_drift_events", "(bot_id, created_at)"),
    ("ix_bot_drift_events_type_created", "bot_drift_events", "(event_type, created_at)"),
    ("ix_perpetual_basis_perp_ts", "perpetual_basis_snapshots", "(perp_ticker, ts_utc)"),
    ("ix_option_iv_underlying_ts", "option_iv_snapshots", "(underlying, ts_utc)"),
)


def _apply_column_migrations(engine: Engine) -> None:
    """Add Stage 11.2 diagnostic columns and Stage 18A indexes to existing SQLite bot tables."""
    inspector = inspect(engine)
    with engine.begin() as connection:
        for table_name, columns in _STAGE_11_2_COLUMNS.items():
            if not inspector.has_table(table_name):
                continue
            existing = {column["name"] for column in inspector.get_columns(table_name)}
            for name, ddl in columns:
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {name} {ddl}"))
        for idx_name, table_name, cols_ddl in _STAGE_18A_INDEXES:
            if inspector.has_table(table_name):
                connection.execute(
                    text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table_name} {cols_ddl}")
                )


def init_bot_db(engine: Engine) -> None:
    """Create all Stage 10/11 bot tables idempotently on ``engine``."""
    BotBase.metadata.create_all(engine)
    _apply_column_migrations(engine)
