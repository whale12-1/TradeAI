"""Stage 10/11 BotRunnerService: bot states, replay, Walk-Forward search, and guards."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any, Literal, cast

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.bots.basis_collector import BasisCarryCollector
from src.bots.evaluator import (
    GateConfig,
    ReplayConfig,
    ReplayOutcome,
    StrategyReplayResult,
    evaluate_strategy_pair,
)
from src.bots.layers import ExitPolicy, compute_edge_to_cost_ratio, is_at_or_after_eod_msk
from src.bots.portfolio_vol import (
    AllocationMode,
    StrategyRiskParityAllocator,
    compute_cash_overlay_plan,
    compute_live_vol_scale,
)
from src.bots.search import (
    BotSearchRequest,
    CandidateParams,
    CandidateResult,
    SearchBreakdowns,
    SearchFunnelSummary,
    SearchReport,
    build_strategy,
    run_portfolio_search,
    run_walk_forward_search,
)
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    STRATEGIES,
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    SessionFilter,
    build_bar_contexts,
    list_bot_strategies,
    session_allowed,
)
from src.bots.tsmom import should_rebalance_lots
from src.brokers.base import OrderRequest, StopOrderRequest
from src.brokers.tinvest import PendingExitRetryQueue
from src.db.bot_store import (
    AutopilotRiskConfigRecord,
    BotCandidateRecord,
    BotConfigRecord,
    BotDriftEventRecord,
    BotLiveSignalRecord,
    BotRunRecord,
    BotSearchRunRecord,
    BotStateRecord,
    BotTradeRecord,
    BotTrialRecord,
)
from src.db.sqlite import utc_now
from src.domain.instruments import InstrumentSpec, get_instrument_spec
from src.domain.models import ZERO, BrokerMode, DecimalModel, OrderSide, Timeframe, q2, q4
from src.domain.risk_engine import parse_strict_decimal
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)

_TIMEFRAME_DURATION: dict[Timeframe, timedelta] = {
    Timeframe.M1: timedelta(minutes=1),
    Timeframe.M5: timedelta(minutes=5),
    Timeframe.M15: timedelta(minutes=15),
    Timeframe.H1: timedelta(hours=1),
    Timeframe.H4: timedelta(hours=4),
    Timeframe.D1: timedelta(days=1),
}
_DEFAULT_LIVE_TICKER = "SBER"
_DEFAULT_LIVE_TIMEFRAME = Timeframe.H1
_DEFAULT_TP_ATR_MULT = Decimal("3.0")
_DEFAULT_SL_ATR_MULT = Decimal("2.0")

BotMode = Literal["STOPPED", "SHADOW", "PAPER", "PAUSED", "FROZEN", "KILLED"]
BOT_MODES: tuple[str, ...] = ("STOPPED", "SHADOW", "PAPER", "PAUSED", "FROZEN", "KILLED")
_ACTIVE_MODES: frozenset[str] = frozenset({"SHADOW", "PAPER"})
_DEFAULT_DAILY_STOP_LIMIT_RUB = Decimal("5000.00")
_MAX_PERSISTED_CANDIDATES = 24


class BotNotFoundError(KeyError):
    """Raised when an operation references an unknown bot id."""


class CandidateNotFoundError(KeyError):
    """Raised when an operation references an unknown Stage 11 candidate id."""


class SearchRunNotFoundError(KeyError):
    """Raised when an operation references an unknown search run id."""


class BotBlockedError(ValueError):
    """Raised when a mode transition violates the Kill Switch / anti-promotion guards."""


class CandidateBlockedError(ValueError):
    """Raised when an adoption/promotion is blocked (COST_DOMINATED or bad verdict)."""


class DriftGuardConfig(DecimalModel):
    """Thresholds of the Stage 11 Drift & Cost Guard for ``SHADOW`` / ``PAPER`` bots."""

    loss_streak_limit: int = Field(default=3, ge=1, le=100)
    rolling_expectancy_window: int = Field(default=10, ge=2, le=200)
    min_trades_for_drift: int = Field(default=4, ge=1, le=200)
    min_rolling_expectancy_r: Decimal = Decimal("-0.05")
    max_dd_pct: Decimal = Decimal("12.00")
    cost_dominated_pct: Decimal = Decimal("80.00")

    @field_validator(
        "min_rolling_expectancy_r",
        "max_dd_pct",
        "cost_dominated_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("max_dd_pct", "cost_dominated_pct")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть больше нуля.")
        return value


class AutopilotBotCreateRequest(DecimalModel):
    """Request payload for hot-adding a bot to the live Autopilot runtime."""

    bot_id: str | None = Field(default=None, max_length=64)
    name_ru: str | None = Field(default=None, max_length=160)
    strategy_id: str
    timeframe: Timeframe = Timeframe.D1
    tickers: list[str] = Field(min_length=1)
    execution_mode: Literal["market_open", "limit_pullback"] = "limit_pullback"
    risk_pct: Decimal = Decimal("1.00")
    tp_atr_mult: Decimal = Decimal("3.0")
    sl_atr_mult: Decimal = Decimal("2.0")
    time_exit_bars: int = Field(default=16, ge=1, le=500)
    session_filter: str = "all"
    ml_mode: Literal["off", "meta_gate", "meta_sizing"] = "off"
    ml_min_prob: Decimal = Decimal("0.50")
    mode: Literal["SHADOW", "PAPER", "PAUSED", "shadow", "paper", "paused"] = "SHADOW"
    daily_stop_limit_rub: Decimal = _DEFAULT_DAILY_STOP_LIMIT_RUB
    # Stage 17A/17G optional modular layers
    exit_policy: ExitPolicy | None = None
    max_cluster_risk_pct: Decimal | None = None
    dd_throttle_pct: Decimal | None = None
    force_eod_flat: bool = False
    min_atr_to_cost_ratio: Decimal | None = None

    @field_validator("strategy_id")
    @classmethod
    def _validate_strategy(cls, value: str) -> str:
        clean = value.strip()
        if clean not in STRATEGIES_BY_ID:
            raise ValueError(f"Неизвестная стратегия бота: {clean}")
        return clean

    @field_validator("tickers")
    @classmethod
    def _normalize_tickers(cls, value: list[str]) -> list[str]:
        clean: list[str] = []
        for raw in value:
            sym = str(raw).upper().strip()
            if sym and sym not in clean:
                clean.append(sym)
        if not clean:
            raise ValueError("Список тикеров не может быть пустым.")
        return clean

    @field_validator(
        "risk_pct",
        "tp_atr_mult",
        "sl_atr_mult",
        "ml_min_prob",
        "daily_stop_limit_rub",
        "max_cluster_risk_pct",
        "dd_throttle_pct",
        "min_atr_to_cost_ratio",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("risk_pct")
    @classmethod
    def _validate_risk_pct(cls, value: Decimal) -> Decimal:
        if value <= ZERO or value > Decimal("5.00"):
            raise ValueError("risk_pct должен быть в диапазоне (0; 5.00].")
        return q2(value)

    @field_validator("ml_min_prob")
    @classmethod
    def _validate_ml_min_prob(cls, value: Decimal) -> Decimal:
        if value < Decimal("0.05") or value > Decimal("0.95"):
            raise ValueError("ml_min_prob должен быть в диапазоне [0.05; 0.95].")
        return q4(value)


class AutopilotBotUpdateRequest(DecimalModel):
    """Partial hot-update payload for a single Autopilot bot without affecting others."""

    mode: str | None = None
    tickers: list[str] | None = None
    execution_mode: Literal["market_open", "limit_pullback"] | None = None
    risk_pct: Decimal | None = None
    ml_mode: Literal["off", "meta_gate", "meta_sizing"] | None = None
    ml_min_prob: Decimal | None = None
    daily_stop_limit_rub: Decimal | None = None
    reason: str | None = None
    # Stage 17A/17G optional modular layers
    exit_policy: ExitPolicy | None = None
    max_cluster_risk_pct: Decimal | None = None
    dd_throttle_pct: Decimal | None = None
    force_eod_flat: bool | None = None
    min_atr_to_cost_ratio: Decimal | None = None

    @field_validator(
        "risk_pct",
        "ml_min_prob",
        "daily_stop_limit_rub",
        "max_cluster_risk_pct",
        "dd_throttle_pct",
        "min_atr_to_cost_ratio",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))


class BotReplayRequest(DecimalModel):
    """Request payload for ``POST /api/v1/bots/replay`` (offline tournament run)."""

    ticker: str = "SBER"
    timeframe: Timeframe = Timeframe.H1
    strategies: list[str] | None = None
    bars: int = Field(default=4000, ge=60, le=20000)
    initial_capital_rub: Decimal = Decimal("1000000.00")
    risk_per_trade_pct: Decimal = Decimal("1.00")
    tp_atr_mult: Decimal = Decimal("3.0")
    sl_atr_mult: Decimal = Decimal("2.0")
    time_exit_bars: int = Field(default=16, ge=1, le=500)
    commission_pct: Decimal = Decimal("0.05")
    base_slippage_pct: Decimal = Decimal("0.02")
    use_gates: bool = True
    apply_news_gate: bool = True

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("ticker должен быть строкой.")
        normalized = value.upper().strip()
        if not normalized:
            raise ValueError("ticker не может быть пустым.")
        return normalized

    @field_validator(
        "initial_capital_rub",
        "risk_per_trade_pct",
        "tp_atr_mult",
        "sl_atr_mult",
        "commission_pct",
        "base_slippage_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("strategies")
    @classmethod
    def _validate_strategies(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        clean: list[str] = []
        for raw in value:
            strategy_id = str(raw).strip()
            if strategy_id not in STRATEGIES_BY_ID:
                raise ValueError(f"Неизвестная стратегия бота: {strategy_id}")
            if strategy_id not in clean:
                clean.append(strategy_id)
        if not clean:
            raise ValueError("strategies не может быть пустым списком.")
        return clean


class AutopilotPortfolioRiskUpdateRequest(DecimalModel):
    """Stage 17C hot-update payload for live Vol-Targeting & Cash-Overlay settings."""

    vol_target_enabled: bool | None = None
    target_annual_vol_pct: Decimal | None = None
    max_vol_scale: Decimal | None = None
    max_portfolio_heat_pct: Decimal | None = None
    cash_overlay_enabled: bool | None = None
    cash_overlay_ticker: str | None = None
    cash_overlay_target_pct: Decimal | None = None
    allocation_mode: AllocationMode | None = None

    @field_validator(
        "target_annual_vol_pct",
        "max_vol_scale",
        "max_portfolio_heat_pct",
        "cash_overlay_target_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("target_annual_vol_pct")
    @classmethod
    def _validate_target_vol(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        allowed = {Decimal("0"), Decimal("10"), Decimal("12"), Decimal("15")}
        if q2(value) not in {q2(v) for v in allowed}:
            raise ValueError("target_annual_vol_pct должен быть одним из: 0, 10, 12, 15.")
        return q2(value)

    @field_validator("max_vol_scale")
    @classmethod
    def _validate_max_scale(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if value < Decimal("0.50") or value > Decimal("3.00"):
            raise ValueError("max_vol_scale должен быть в диапазоне [0.50, 3.00].")
        return q2(value)

    @field_validator("max_portfolio_heat_pct")
    @classmethod
    def _validate_heat(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if value <= ZERO or value > Decimal("20.00"):
            raise ValueError("max_portfolio_heat_pct должен быть в диапазоне (0, 20].")
        return q2(value)

    @field_validator("cash_overlay_target_pct")
    @classmethod
    def _validate_overlay_pct(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if value < ZERO or value > Decimal("80.00"):
            raise ValueError(
                "cash_overlay_target_pct должен быть в [0, 80] (минимум 20% буфер под ГО)."
            )
        return q2(value)


def compute_one_r_lots(
    equity_rub: Decimal,
    risk_pct: Decimal,
    entry_price: Decimal,
    stop_loss: Decimal,
    spec: InstrumentSpec,
    *,
    ml_size_mult: Decimal = Decimal("1"),
    vol_scale: Decimal = Decimal("1"),
    max_vol_scale: Decimal = Decimal("2.50"),
    min_lots: int = 1,
) -> int:
    """Compute exact ``Decimal`` 1R position size in lots (``ROUND_FLOOR``).

    Single source of truth shared by ``runner.py`` and ``app.py`` matching
    ``evaluator.py`` sizing via ``spec.unit_multiplier`` (``lot_size * point_value``).
    For bond specs quoted in ``%`` of par, ``step_price / price_step`` converts
    percentage-point moves directly into RUB per bond.
    """
    if equity_rub <= ZERO or risk_pct <= ZERO or entry_price <= ZERO:
        return min_lots
    sl_dist = abs(entry_price - stop_loss)
    if sl_dist <= ZERO:
        return min_lots
    unit_mult = spec.unit_multiplier
    if unit_mult <= ZERO:
        return min_lots
    risk_per_lot = sl_dist * unit_mult
    if risk_per_lot <= ZERO:
        return min_lots
    clamped_vol = max(ZERO, min(max_vol_scale, vol_scale))
    effective_mult = max(ZERO, ml_size_mult) * clamped_vol
    risk_budget = equity_rub * (risk_pct / Decimal("100")) * effective_mult
    raw_lots = int((risk_budget / risk_per_lot).to_integral_value(rounding=ROUND_FLOOR))
    # Ensure notional/margin sanity when capital is available.
    if spec.initial_margin_rub is not None and spec.initial_margin_rub > ZERO:
        max_margin_lots = int(
            (equity_rub * Decimal("0.80") / spec.initial_margin_rub).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )
        raw_lots = min(raw_lots, max_margin_lots)
    return (
        max(min_lots, raw_lots)
        if raw_lots >= min_lots
        else (0 if effective_mult <= ZERO else min_lots)
    )


def _fmt_dec(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _pearson(x: list[Decimal], y: list[Decimal]) -> Decimal | None:
    """Pure Decimal Pearson correlation; returns ``None`` for degenerate series."""
    n = len(x)
    if n < 2 or len(y) != n:
        return None
    n_dec = Decimal(n)
    mean_x = sum(x, ZERO) / n_dec
    mean_y = sum(y, ZERO) / n_dec
    cov = sum(((a - mean_x) * (b - mean_y) for a, b in zip(x, y, strict=True)), ZERO)
    var_x = sum(((a - mean_x) * (a - mean_x) for a in x), ZERO)
    var_y = sum(((b - mean_y) * (b - mean_y) for b in y), ZERO)
    if var_x <= ZERO or var_y <= ZERO:
        return None
    return q2(cov / (var_x.sqrt() * var_y.sqrt()))


def _int_field(source: dict[str, Any], key: str, default: int = 0) -> int:
    """Read an integer counter from a JSON metric payload without raising."""
    value = source.get(key, default)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _funnel_payload(
    metrics: dict[str, Any] | None,
    *,
    strategy_id: str,
    ticker: str | None = None,
    timeframe: str | None = None,
) -> dict[str, Any]:
    """Normalize Stage 11.2 signal-funnel counters from a replay metrics payload."""
    source = metrics if isinstance(metrics, dict) else {}
    executed = _int_field(
        source,
        "executed_trades_count",
        _int_field(source, "trades_count"),
    )
    return {
        "strategy_id": strategy_id,
        "ticker": source.get("ticker", ticker),
        "timeframe": source.get("timeframe", timeframe),
        "raw_signals_count": _int_field(source, "raw_signals_count"),
        "blocked_by_session": _int_field(source, "blocked_by_session"),
        "blocked_by_spread_atr": _int_field(source, "blocked_by_spread_atr"),
        "blocked_by_news_shock": _int_field(source, "blocked_by_news_shock"),
        "blocked_by_ml_gate": _int_field(source, "blocked_by_ml_gate"),
        "blocked_by_risk_or_cooldown": _int_field(source, "blocked_by_risk_or_cooldown"),
        "executed_trades_count": executed,
    }


def _outcome_summary(outcome: ReplayOutcome) -> dict[str, Any]:
    """Serialize a replay outcome without the heavy per-trade arrays."""
    payload = outcome.model_dump(mode="json")
    for key in ("raw", "gated"):
        section = payload.get(key)
        if isinstance(section, dict):
            section.pop("trades", None)
    active = payload.get("gated") if isinstance(payload.get("gated"), dict) else payload.get("raw")
    payload["signal_funnel"] = _funnel_payload(
        active if isinstance(active, dict) else None,
        strategy_id=outcome.strategy_id,
        ticker=outcome.ticker,
        timeframe=outcome.timeframe.value,
    )
    return payload


class BotRunnerService:
    """Runs the 4-strategy tournament, persists bot state, and enforces safety guards."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        market_store: Any,
        kill_switch_provider: Callable[[], bool] | None = None,
        broker_mode_provider: Callable[[], BrokerMode] | None = None,
        news_radar: Any | None = None,
        gate_config: GateConfig | None = None,
        ml_score_provider: Callable[[str, BarContext], Decimal | None] | None = None,
        ml_gate_blocking: bool = False,
        regime_provider: Callable[[str], dict[str, str] | None] | None = None,
        signal_callback: Callable[[dict[str, Any]], None] | None = None,
        paper_order_handler: Callable[[dict[str, Any]], Any] | None = None,
        broker_adapter_provider: Callable[[], Any] | None = None,
        quote_provider: Callable[[str], Any] | None = None,
        basis_collector: BasisCarryCollector | None = None,
        drift_guard: DriftGuardConfig | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._kill_switch_provider = kill_switch_provider
        self._broker_mode_provider = broker_mode_provider
        self._news_radar = news_radar
        self._gate_config = gate_config or GateConfig()
        self._ml_score_provider = ml_score_provider
        self._ml_gate_blocking = ml_gate_blocking
        self._regime_provider = regime_provider
        self._signal_callback = signal_callback
        self._paper_order_handler = paper_order_handler
        self._broker_adapter_provider = broker_adapter_provider
        self._quote_provider = quote_provider
        self._basis_collector = basis_collector or BasisCarryCollector(
            session_factory=session_factory,
            market_store=market_store,
        )
        self._drift_guard = drift_guard or DriftGuardConfig(
            cost_dominated_pct=self._gate_config.cost_dominated_pct
        )
        self._live_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._seen_signal_keys: set[str] = set()
        self._autopilot_paused: bool = False
        self._started_at: datetime | None = None
        self._last_cycle_at: datetime | None = None
        self._cycles_count: int = 0
        self._last_bot_errors: dict[str, str] = {}
        self._last_reconcile_status: str = "IDLE"
        self._exit_retry_queue: PendingExitRetryQueue = PendingExitRetryQueue()
        self._ml_daily_cache: dict[tuple[str, str, str, str], Any] = {}
        self._ensure_seeded()

    # ------------------------------------------------------------------ seeding

    def _ensure_seeded(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            existing = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            changed = False
            for strategy in STRATEGIES:
                if strategy.id not in existing:
                    session.add(
                        BotStateRecord(
                            id=strategy.id,
                            strategy_id=strategy.id,
                            name_ru=strategy.name_ru,
                            mode="STOPPED",
                            decision=None,
                            decision_reason_ru=None,
                            daily_stop_limit_rub=_DEFAULT_DAILY_STOP_LIMIT_RUB,
                            daily_pnl_rub=Decimal("0.00"),
                            daily_date=None,
                            last_metrics_json="{}",
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    changed = True
            if changed:
                session.commit()

    # ------------------------------------------------------------------ guards

    def _is_global_kill_active(self) -> bool:
        """Fail-closed global Kill Switch probe (unknown state blocks bots)."""
        if self._kill_switch_provider is None:
            return False
        try:
            return bool(self._kill_switch_provider())
        except Exception:  # noqa: BLE001 - fail closed when risk state is unreadable
            return True

    # ------------------------------------------------------------------ payloads

    def _bot_payload(
        self,
        strategy: BotStrategy,
        row: BotStateRecord | None,
        metrics: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        active_metrics = metrics.get("gated") if isinstance(metrics.get("gated"), dict) else None
        cost_dominated = False
        fees_to_gross_pct: Any = None
        cost_flag = "OK"
        if isinstance(active_metrics, dict):
            cost_dominated = bool(active_metrics.get("cost_dominated", False))
            raw_fees_pct = active_metrics.get(
                "fees_to_gross_pct", active_metrics.get("cost_share_pct")
            )
            if raw_fees_pct is not None and not isinstance(raw_fees_pct, bool):
                if isinstance(raw_fees_pct, Decimal):
                    fees_to_gross_pct = raw_fees_pct
                else:
                    try:
                        fees_to_gross_pct = parse_strict_decimal(
                            str(raw_fees_pct), field_name="fees_to_gross_pct"
                        )
                    except ValueError:
                        fees_to_gross_pct = None
            cost_flag = str(
                active_metrics.get("cost_flag", "COST_DOMINATED" if cost_dominated else "OK")
            )
        active_funnel_source: Any = metrics.get("gated")
        if not isinstance(active_funnel_source, dict):
            active_funnel_source = metrics.get("raw")
        signal_funnel = _funnel_payload(
            active_funnel_source if isinstance(active_funnel_source, dict) else None,
            strategy_id=strategy.id,
            ticker=row.last_ticker if row is not None else None,
            timeframe=row.last_timeframe if row is not None else None,
        )
        return {
            "bot_id": strategy.id,
            "strategy_id": strategy.id,
            "name_ru": strategy.name_ru,
            "description_ru": strategy.description_ru,
            "mode": row.mode if row is not None else "STOPPED",
            "decision": row.decision if row is not None else None,
            "decision_reason_ru": row.decision_reason_ru if row is not None else None,
            "note": row.note if row is not None else None,
            "signal_funnel": signal_funnel,
            "daily_pnl_rub": _fmt_dec(row.daily_pnl_rub) if row is not None else "0.00",
            "daily_stop_limit_rub": (
                _fmt_dec(row.daily_stop_limit_rub)
                if row is not None
                else _fmt_dec(_DEFAULT_DAILY_STOP_LIMIT_RUB)
            ),
            "daily_date": row.daily_date if row is not None else None,
            "last_ticker": row.last_ticker if row is not None else None,
            "last_timeframe": row.last_timeframe if row is not None else None,
            "last_run_at": row.updated_at.isoformat() if row is not None else None,
            "cost_dominated": cost_dominated,
            "cost_flag": cost_flag,
            "fees_to_gross_pct": (
                _fmt_dec(fees_to_gross_pct) if isinstance(fees_to_gross_pct, Decimal) else None
            ),
            "config": config,
            "raw": metrics.get("raw"),
            "gated": metrics.get("gated"),
            "delta": metrics.get("delta"),
            "status": metrics.get("status"),
            "status_reason_ru": metrics.get("status_reason_ru"),
        }

    def _trade_payload(self, row: BotTradeRecord) -> dict[str, Any]:
        total_costs = q2(row.commission_rub + row.slippage_cost_rub)
        return {
            "id": row.id,
            "run_id": row.run_id,
            "group_id": row.group_id,
            "bot_id": row.bot_id,
            "ticker": row.ticker,
            "timeframe": row.timeframe,
            "direction": row.direction,
            "is_gated": bool(row.is_gated),
            "entry_ts": row.entry_ts,
            "exit_ts": row.exit_ts,
            "entry_price": _fmt_dec(row.entry_price),
            "exit_price": _fmt_dec(row.exit_price),
            "lots": row.lots,
            "quantity": row.quantity,
            "exit_reason": row.exit_reason,
            "pnl_rub": _fmt_dec(row.pnl_rub),
            "pnl_r": _fmt_dec(row.pnl_r),
            "commission_rub": _fmt_dec(row.commission_rub),
            "slippage_cost_rub": _fmt_dec(row.slippage_cost_rub),
            "total_costs_rub": _fmt_dec(total_costs),
            "session": row.session,
            "entry_reason": row.entry_reason,
        }

    # ------------------------------------------------------------------ tournament

    def get_tournament(self) -> dict[str, Any]:
        """Return the 4-bot table with modes, decisions, last raw/gated metrics."""
        self._ensure_seeded()
        with self._session_factory() as session:
            states = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            latest_run = (
                session.execute(
                    select(BotRunRecord)
                    .order_by(BotRunRecord.created_at.desc(), BotRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            configs = {
                row.bot_id: row for row in session.execute(select(BotConfigRecord)).scalars().all()
            }
            drift_rows = (
                session.execute(
                    select(BotDriftEventRecord)
                    .order_by(BotDriftEventRecord.created_at.desc(), BotDriftEventRecord.id.desc())
                    .limit(30)
                )
                .scalars()
                .all()
            )
            latest_search = (
                session.execute(
                    select(BotSearchRunRecord)
                    .order_by(BotSearchRunRecord.created_at.desc(), BotSearchRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )

        bots: list[dict[str, Any]] = []
        for strategy in STRATEGIES:
            row = states.get(strategy.id)
            metrics: dict[str, Any] = {}
            if row is not None and row.last_metrics_json:
                try:
                    loaded = json.loads(row.last_metrics_json)
                    if isinstance(loaded, dict):
                        metrics = loaded
                except ValueError:
                    metrics = {}
            bots.append(
                self._bot_payload(
                    strategy,
                    row,
                    metrics,
                    config=self._config_payload(configs.get(strategy.id)),
                )
            )

        last_run: dict[str, Any] | None = None
        if latest_run is not None:
            last_run = {
                "group_id": latest_run.group_id,
                "ticker": latest_run.ticker,
                "timeframe": latest_run.timeframe,
                "bars_count": latest_run.bars_count,
                "use_gates": bool(latest_run.use_gates),
                "created_at": latest_run.created_at.isoformat(),
            }
        last_search_payload: dict[str, Any] | None = None
        if latest_search is not None:
            try:
                summary = json.loads(latest_search.summary_json)
            except ValueError:
                summary = {}
            last_search_payload = {
                "run_id": latest_search.id,
                "status": latest_search.status,
                "created_at": latest_search.created_at.isoformat(),
                "summary": summary,
            }
        return {
            "bots": bots,
            "strategies": [m.model_dump(mode="json") for m in list_bot_strategies()],
            "available_timeframes": ["5m", "15m", "1h", "4h", "1d"],
            "global_kill_switch": self._is_global_kill_active(),
            "last_run": last_run,
            "last_search": last_search_payload,
            "drift_events": [self._drift_event_payload(row) for row in drift_rows],
            "total_bots": len(bots),
        }

    def _config_payload(self, row: BotConfigRecord | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "bot_id": row.bot_id,
            "candidate_id": row.candidate_id,
            "strategy_id": row.strategy_id,
            "ticker": row.ticker,
            "timeframe": row.timeframe,
            "tp_atr_mult": _fmt_dec(row.tp_atr_mult),
            "sl_atr_mult": _fmt_dec(row.sl_atr_mult),
            "time_exit_bars": row.time_exit_bars,
            "session_filter": row.session_filter,
            "rvol_min": _fmt_dec(row.rvol_min),
            "zscore_threshold": _fmt_dec(row.zscore_threshold),
            "commission_pct": _fmt_dec(row.commission_pct),
            "source": row.source,
            "adopted_at": row.adopted_at.isoformat(),
        }

    def _drift_event_payload(self, row: BotDriftEventRecord) -> dict[str, Any]:
        try:
            metrics = json.loads(row.metrics_json)
        except ValueError:
            metrics = {}
        return {
            "id": row.id,
            "bot_id": row.bot_id,
            "event_type": row.event_type,
            "severity": row.severity,
            "action": row.action,
            "previous_mode": row.previous_mode,
            "new_mode": row.new_mode,
            "reason_ru": row.reason_ru,
            "metrics": metrics if isinstance(metrics, dict) else {},
            "created_at": row.created_at.isoformat(),
        }

    def get_drift_events(
        self,
        *,
        bot_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return the Drift & Cost Guard journal (newest first)."""
        self._ensure_seeded()
        clamped = max(1, min(int(limit), 200))
        with self._session_factory() as session:
            stmt = select(BotDriftEventRecord)
            if bot_id:
                stmt = stmt.where(BotDriftEventRecord.bot_id == bot_id)
            rows = (
                session.execute(
                    stmt.order_by(
                        BotDriftEventRecord.created_at.desc(), BotDriftEventRecord.id.desc()
                    ).limit(clamped)
                )
                .scalars()
                .all()
            )
        return [self._drift_event_payload(row) for row in rows]

    # ------------------------------------------------------------------ replay

    def _lot_size_for(self, ticker: str) -> int:
        meta = DEFAULT_TICKER_META.get(ticker.upper())
        return int(meta.lot_size) if meta is not None else 1

    def _build_news_resolver(self, ticker: str) -> Callable[[datetime], bool] | None:
        radar = self._news_radar
        if radar is None or not hasattr(radar, "get_active_shock"):
            return None
        cache: dict[datetime, bool] = {}
        window = self._gate_config.news_shock_window_minutes

        def _resolve(ts: datetime) -> bool:
            key = ts.replace(second=0, microsecond=0)
            cached = cache.get(key)
            if cached is not None:
                return cached
            try:
                shock = radar.get_active_shock(ticker, window_minutes=window, now_utc=key)
                hit = shock is not None
            except Exception:  # noqa: BLE001 - fail closed when news lookup breaks
                hit = True
            cache[key] = hit
            return hit

        return _resolve

    def _build_strategy_for_config(
        self,
        strategy_id: str,
        config_row: BotConfigRecord | None,
    ) -> BotStrategy:
        """Instantiate strategy with adopted BotConfigRecord overrides when present."""
        if config_row is None:
            return STRATEGIES_BY_ID[strategy_id]
        params = CandidateParams(
            strategy_id=strategy_id,
            tp_atr_mult=config_row.tp_atr_mult,
            sl_atr_mult=config_row.sl_atr_mult,
            time_exit_bars=config_row.time_exit_bars,
            session_filter=cast(SessionFilter, config_row.session_filter or "all"),
            rvol_min=config_row.rvol_min,
            zscore_threshold=config_row.zscore_threshold,
            commission_pct=config_row.commission_pct,
        )
        return build_strategy(params)

    def run_replay(self, request: BotReplayRequest) -> dict[str, Any]:
        """Run the offline tournament for all requested strategies and persist results."""
        ticker = request.ticker.upper().strip()
        strategy_ids = list(request.strategies) if request.strategies else list(BOT_STRATEGY_IDS)
        base_config = ReplayConfig(
            ticker=ticker,
            timeframe=request.timeframe,
            initial_capital_rub=request.initial_capital_rub,
            risk_per_trade_pct=request.risk_per_trade_pct,
            tp_atr_mult=request.tp_atr_mult,
            sl_atr_mult=request.sl_atr_mult,
            time_exit_bars=request.time_exit_bars,
            commission_pct=request.commission_pct,
            base_slippage_pct=request.base_slippage_pct,
            lot_size=self._lot_size_for(ticker),
        )
        candles = self._market_store.get_candles(ticker, request.timeframe, limit=request.bars)
        if not candles:
            raise ValueError(f"Нет свечей {ticker} {request.timeframe.value} для офлайн-реплея.")

        contexts = build_bar_contexts(candles)
        resolver = (
            self._build_news_resolver(ticker)
            if request.apply_news_gate and self._news_radar is not None
            else None
        )
        # Stage 12B invariant: ML provider is strictly read-only unless explicitly blocking.
        provider: Callable[[BarContext], Decimal | None] | None = None
        if self._ml_score_provider is not None and self._ml_gate_blocking:
            scorer = self._ml_score_provider

            def _provider(ctx: BarContext) -> Decimal | None:
                return scorer(ticker, ctx)

            provider = _provider

        explicit_fields = set(request.model_fields_set)
        group_id = f"grp_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        outcomes: list[ReplayOutcome] = []
        configs_applied: list[str] = []

        with self._session_factory() as session:
            states = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            bot_configs = {
                row.bot_id: row for row in session.execute(select(BotConfigRecord)).scalars().all()
            }
            for strategy_id in strategy_ids:
                cfg_row = bot_configs.get(strategy_id)
                strategy = self._build_strategy_for_config(strategy_id, cfg_row)
                config = base_config
                if cfg_row is not None:
                    configs_applied.append(strategy_id)
                    config = base_config.model_copy(
                        update={
                            "tp_atr_mult": (
                                request.tp_atr_mult
                                if "tp_atr_mult" in explicit_fields
                                else cfg_row.tp_atr_mult
                            ),
                            "sl_atr_mult": (
                                request.sl_atr_mult
                                if "sl_atr_mult" in explicit_fields
                                else cfg_row.sl_atr_mult
                            ),
                            "time_exit_bars": (
                                request.time_exit_bars
                                if "time_exit_bars" in explicit_fields
                                else cfg_row.time_exit_bars
                            ),
                            "commission_pct": (
                                request.commission_pct
                                if "commission_pct" in explicit_fields
                                else cfg_row.commission_pct
                            ),
                            "session_filter": cast(SessionFilter, cfg_row.session_filter or "all"),
                        }
                    )
                outcome = evaluate_strategy_pair(
                    candles,
                    strategy,
                    config,
                    gate_config=self._gate_config,
                    news_shock_resolver=resolver,
                    ml_score_provider=provider,
                    contexts=contexts,
                )
                outcomes.append(outcome)
                run_id = f"run_{uuid.uuid4().hex[:10]}"
                raw_payload = outcome.raw.model_dump(mode="json")
                gated_payload = outcome.gated.model_dump(mode="json")
                raw_payload.pop("trades", None)
                gated_payload.pop("trades", None)
                session.add(
                    BotRunRecord(
                        id=run_id,
                        group_id=group_id,
                        bot_id=strategy.id,
                        strategy_id=strategy.id,
                        ticker=ticker,
                        timeframe=request.timeframe.value,
                        mode=(states[strategy.id].mode if strategy.id in states else "STOPPED"),
                        use_gates=request.use_gates,
                        bars_count=len(contexts),
                        initial_capital_rub=q2(config.initial_capital_rub),
                        raw_json=json.dumps(raw_payload, ensure_ascii=False),
                        gated_json=json.dumps(gated_payload, ensure_ascii=False),
                        status=outcome.status,
                        status_reason_ru=outcome.status_reason_ru,
                        created_at=now,
                    )
                )
                self._persist_trades(
                    session,
                    run_id=run_id,
                    group_id=group_id,
                    strategy_id=strategy.id,
                    ticker=ticker,
                    timeframe=request.timeframe.value,
                    result=outcome.raw,
                    is_gated=False,
                    created_at=now,
                )
                self._persist_trades(
                    session,
                    run_id=run_id,
                    group_id=group_id,
                    strategy_id=strategy.id,
                    ticker=ticker,
                    timeframe=request.timeframe.value,
                    result=outcome.gated,
                    is_gated=True,
                    created_at=now,
                )

                row = states.get(strategy.id)
                if row is not None:
                    row.decision = outcome.status
                    row.decision_reason_ru = outcome.status_reason_ru
                    row.last_run_id = run_id
                    row.last_group_id = group_id
                    row.last_ticker = ticker
                    row.last_timeframe = request.timeframe.value
                    row.last_metrics_json = json.dumps(
                        {
                            "raw": raw_payload,
                            "gated": gated_payload,
                            "delta": outcome.delta.model_dump(mode="json"),
                            "status": outcome.status,
                            "status_reason_ru": outcome.status_reason_ru,
                            "config_applied": cfg_row is not None,
                            "run_at": now.isoformat(),
                        },
                        ensure_ascii=False,
                    )
                    self._apply_drift_guard(
                        session,
                        row,
                        outcome.gated if request.use_gates else outcome.raw,
                        now=now,
                    )
                    row.updated_at = now
            session.commit()

        return {
            "group_id": group_id,
            "ticker": ticker,
            "timeframe": request.timeframe.value,
            "bars_count": len(contexts),
            "start_ts": outcomes[0].start_ts if outcomes else None,
            "end_ts": outcomes[0].end_ts if outcomes else None,
            "use_gates": request.use_gates,
            "news_gate_active": resolver is not None,
            "ml_gate_active": provider is not None,
            "ml_diagnostic_active": self._ml_score_provider is not None,
            "configs_applied": configs_applied,
            "created_at": now.isoformat(),
            "results": [_outcome_summary(outcome) for outcome in outcomes],
        }

    def _persist_trades(
        self,
        session: Session,
        *,
        run_id: str,
        group_id: str,
        strategy_id: str,
        ticker: str,
        timeframe: str,
        result: StrategyReplayResult,
        is_gated: bool,
        created_at: datetime,
    ) -> None:
        for trade in result.trades:
            session.add(
                BotTradeRecord(
                    run_id=run_id,
                    group_id=group_id,
                    bot_id=strategy_id,
                    ticker=ticker,
                    timeframe=timeframe,
                    direction=trade.direction,
                    is_gated=is_gated,
                    entry_ts=trade.entry_ts,
                    exit_ts=trade.exit_ts,
                    entry_price=trade.entry_price,
                    exit_price=trade.exit_price,
                    lots=trade.lots,
                    quantity=trade.quantity,
                    exit_reason=trade.exit_reason,
                    pnl_rub=trade.pnl_rub,
                    pnl_r=trade.pnl_r,
                    commission_rub=trade.commission_rub,
                    slippage_cost_rub=trade.slippage_cost_rub,
                    session=trade.session,
                    entry_reason=trade.entry_reason,
                    created_at=created_at,
                )
            )

    def _apply_daily_stop_limit(
        self,
        row: BotStateRecord,
        result: StrategyReplayResult,
    ) -> None:
        """Track per-bot daily P&L and auto-pause active bots on the daily stop-limit."""
        if not result.daily_pnl:
            return
        last_day = max(result.daily_pnl)
        day_pnl = q2(result.daily_pnl[last_day])
        row.daily_date = last_day
        row.daily_pnl_rub = day_pnl
        if row.mode in _ACTIVE_MODES and day_pnl <= -row.daily_stop_limit_rub:
            row.mode = "PAUSED"
            row.note = (
                f"Дневной стоп-лимит бота: {_fmt_dec(day_pnl)} ₽ "
                f"≤ −{_fmt_dec(row.daily_stop_limit_rub)} ₽ ({last_day})."
            )

    # ------------------------------------------------------------------ drift guard

    def _log_drift_event(
        self,
        session: Session,
        *,
        bot_id: str,
        event_type: str,
        severity: str,
        action: str,
        previous_mode: str | None,
        new_mode: str | None,
        reason_ru: str,
        metrics: dict[str, Any],
        now: datetime,
    ) -> BotDriftEventRecord | None:
        """Persist a Drift Guard event, skipping an identical newest record."""
        last = (
            session.execute(
                select(BotDriftEventRecord)
                .where(BotDriftEventRecord.bot_id == bot_id)
                .order_by(BotDriftEventRecord.created_at.desc(), BotDriftEventRecord.id.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if (
            last is not None
            and last.event_type == event_type
            and last.action == action
            and last.reason_ru == reason_ru
        ):
            return None
        event = BotDriftEventRecord(
            bot_id=bot_id,
            event_type=event_type,
            severity=severity,
            action=action,
            previous_mode=previous_mode,
            new_mode=new_mode,
            reason_ru=reason_ru,
            metrics_json=json.dumps(metrics, ensure_ascii=False),
            created_at=now,
        )
        session.add(event)
        return event

    def _apply_drift_guard(
        self,
        session: Session,
        row: BotStateRecord,
        result: StrategyReplayResult,
        *,
        now: datetime,
    ) -> None:
        """Drift & Cost Guard: auto-PAUSED / auto-FROZEN for SHADOW/PAPER bots.

        * daily stop-limit breach → ``PAUSED``;
        * ``loss_streak_limit`` consecutive losing trades → ``PAUSED``;
        * rolling ``Expectancy (R)`` below ``min_rolling_expectancy_r`` → ``FROZEN``;
        * ``Max DD`` above ``max_dd_pct`` → ``FROZEN``;
        * ``COST_DOMINATED`` → promotion is blocked and recorded in the journal.
        """
        guard = self._drift_guard
        previous_mode = row.mode
        active = previous_mode in _ACTIVE_MODES
        trades = sorted(result.trades, key=lambda trade: (trade.exit_ts, trade.entry_ts))
        base_metrics: dict[str, Any] = {
            "trades_count": result.trades_count,
            "expectancy_r": _fmt_dec(result.expectancy_r),
            "max_dd_pct": _fmt_dec(result.max_dd_pct),
            "fees_to_gross_pct": _fmt_dec(result.fees_to_gross_pct),
            "net_pnl_rub": _fmt_dec(result.net_pnl_rub),
            "gross_pnl_rub": _fmt_dec(result.gross_pnl_rub),
            "cost_flag": result.cost_flag,
        }

        # 1. Daily stop-limit (Stage 10 behaviour, now journaled).
        if result.daily_pnl:
            last_day = max(result.daily_pnl)
            day_pnl = q2(result.daily_pnl[last_day])
            row.daily_date = last_day
            row.daily_pnl_rub = day_pnl
            if active and day_pnl <= -row.daily_stop_limit_rub:
                row.mode = "PAUSED"
                row.note = (
                    f"Дневной стоп-лимит бота: {_fmt_dec(day_pnl)} ₽ "
                    f"≤ −{_fmt_dec(row.daily_stop_limit_rub)} ₽ ({last_day})."
                )
                self._log_drift_event(
                    session,
                    bot_id=row.id,
                    event_type="DAILY_STOP_LIMIT",
                    severity="CRITICAL",
                    action="PAUSED",
                    previous_mode=previous_mode,
                    new_mode="PAUSED",
                    reason_ru=row.note,
                    metrics={**base_metrics, "day_pnl_rub": _fmt_dec(day_pnl)},
                    now=now,
                )
                previous_mode = "PAUSED"
                active = False

        # 2. Consecutive losing trades streak.
        streak = 0
        for trade in reversed(trades):
            if trade.pnl_rub <= ZERO:
                streak += 1
            else:
                break
        if active and streak >= guard.loss_streak_limit:
            row.mode = "PAUSED"
            row.note = (
                f"Drift Guard: серия из {streak} убыточных сделок подряд "
                f"(лимит {guard.loss_streak_limit})."
            )
            self._log_drift_event(
                session,
                bot_id=row.id,
                event_type="LOSS_STREAK",
                severity="CRITICAL",
                action="PAUSED",
                previous_mode=previous_mode,
                new_mode="PAUSED",
                reason_ru=row.note,
                metrics={**base_metrics, "loss_streak": streak},
                now=now,
            )
            previous_mode = "PAUSED"
            active = False

        # 3. Rolling Expectancy (R) over the last N closed trades.
        window = trades[-guard.rolling_expectancy_window :]
        rolling_expectancy: Decimal | None = None
        if len(window) >= guard.min_trades_for_drift:
            rolling_expectancy = q4(
                sum((trade.pnl_r for trade in window), ZERO) / Decimal(len(window))
            )
        if (
            active
            and rolling_expectancy is not None
            and rolling_expectancy < guard.min_rolling_expectancy_r
        ):
            row.mode = "FROZEN"
            row.note = (
                f"Drift Guard: скользящая Expectancy {_fmt_dec(rolling_expectancy)}R "
                f"< {_fmt_dec(guard.min_rolling_expectancy_r)}R — заморозка."
            )
            self._log_drift_event(
                session,
                bot_id=row.id,
                event_type="EXPECTANCY_DROP",
                severity="CRITICAL",
                action="FROZEN",
                previous_mode=previous_mode,
                new_mode="FROZEN",
                reason_ru=row.note,
                metrics={**base_metrics, "rolling_expectancy_r": _fmt_dec(rolling_expectancy)},
                now=now,
            )
            previous_mode = "FROZEN"
            active = False

        # 4. Max DD breach.
        if active and result.max_dd_pct > guard.max_dd_pct:
            row.mode = "FROZEN"
            row.note = (
                f"Drift Guard: Max DD {_fmt_dec(result.max_dd_pct)}% "
                f"> {_fmt_dec(guard.max_dd_pct)}% — заморозка."
            )
            self._log_drift_event(
                session,
                bot_id=row.id,
                event_type="MAX_DD_BREACH",
                severity="CRITICAL",
                action="FROZEN",
                previous_mode=previous_mode,
                new_mode="FROZEN",
                reason_ru=row.note,
                metrics=base_metrics,
                now=now,
            )

        # 5. Cost-dominated configurations can never be promoted.
        if result.cost_dominated:
            self._log_drift_event(
                session,
                bot_id=row.id,
                event_type="COST_DOMINATED",
                severity="WARN",
                action="BLOCKED_PROMOTION",
                previous_mode=row.mode,
                new_mode=None,
                reason_ru=(
                    f"COST_DOMINATED: издержки {_fmt_dec(result.fees_to_gross_pct)}% валового "
                    f"результата при gross {_fmt_dec(result.gross_pnl_rub)} ₽ — "
                    "авто-промоут в SHADOW заблокирован."
                ),
                metrics=base_metrics,
                now=now,
            )

    # ------------------------------------------------------------------ modes

    # ------------------------------------------------------------------ modes

    def _is_readonly_broker_mode(self) -> bool:
        if self._broker_mode_provider is None:
            return False
        try:
            return self._broker_mode_provider() == BrokerMode.TINVEST_READONLY
        except Exception:  # noqa: BLE001
            return True  # fail-closed

    @property
    def exit_retry_queue(self) -> PendingExitRetryQueue:
        return self._exit_retry_queue

    @staticmethod
    def _parse_config_tickers(cfg_row: BotConfigRecord | None) -> list[str]:
        if cfg_row is None:
            return [_DEFAULT_LIVE_TICKER]
        raw_json = getattr(cfg_row, "tickers_json", None)
        if raw_json:
            try:
                loaded = json.loads(raw_json)
                if isinstance(loaded, list):
                    clean = [str(x).upper().strip() for x in loaded if str(x).strip()]
                    if clean:
                        return list(dict.fromkeys(clean))
            except ValueError:
                pass
        return [(cfg_row.ticker or _DEFAULT_LIVE_TICKER).upper().strip()]

    def _serialize_autopilot_bot(
        self,
        row: BotStateRecord,
        cfg: BotConfigRecord | None,
        last_signal: BotLiveSignalRecord | None = None,
        telemetry: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tickers = self._parse_config_tickers(cfg)
        open_pos: dict[str, Any] | None = None
        if cfg is not None and cfg.open_position_json:
            try:
                loaded = json.loads(cfg.open_position_json)
                if isinstance(loaded, dict):
                    open_pos = loaded
            except ValueError:
                open_pos = None
        strategy = STRATEGIES_BY_ID.get(row.strategy_id)
        exit_policy_dict: dict[str, Any] | None = None
        if (
            cfg is not None
            and cfg.exit_policy_json
            and cfg.exit_policy_json.strip() not in ("", "{}")
        ):
            try:
                loaded_ep = json.loads(cfg.exit_policy_json)
                if isinstance(loaded_ep, dict) and loaded_ep:
                    exit_policy_dict = loaded_ep
            except ValueError:
                exit_policy_dict = None
        active_layers: list[str] = []
        if cfg is not None:
            if cfg.max_cluster_risk_pct is not None and cfg.max_cluster_risk_pct > ZERO:
                active_layers.append("Cluster")
            if exit_policy_dict:
                try:
                    ep_obj = ExitPolicy.model_validate(exit_policy_dict)
                    for lbl in ep_obj.active_labels():
                        if lbl not in active_layers:
                            active_layers.append(lbl)
                except ValueError:
                    pass
            if bool(cfg.force_eod_flat) and "EOD" not in active_layers:
                active_layers.append("EOD")
            if cfg.dd_throttle_pct is not None and cfg.dd_throttle_pct > ZERO:
                active_layers.append("DD")
            if cfg.min_atr_to_cost_ratio is not None and cfg.min_atr_to_cost_ratio > ZERO:
                norm_e2c = format(cfg.min_atr_to_cost_ratio.normalize(), "f")
                active_layers.append(f"E2C ≥ {norm_e2c}")
        active_contracts: dict[str, str] = {}
        for sym in tickers:
            spec = get_instrument_spec(sym)
            if spec.is_continuous_future and spec.active_front_contract:
                active_contracts[sym] = spec.active_front_contract
        return {
            "bot_id": row.id,
            "strategy_id": row.strategy_id,
            "name_ru": row.name_ru or (strategy.name_ru if strategy else row.strategy_id),
            "mode": row.mode,
            "timeframe": cfg.timeframe if cfg is not None else (row.last_timeframe or "1d"),
            "tickers": tickers,
            "active_contracts": active_contracts,
            "execution_mode": cfg.execution_mode if cfg is not None else "market_open",
            "risk_pct": _fmt_dec(cfg.risk_pct) if cfg is not None else "1.00",
            "tp_atr_mult": _fmt_dec(cfg.tp_atr_mult) if cfg is not None else "3.0",
            "sl_atr_mult": _fmt_dec(cfg.sl_atr_mult) if cfg is not None else "2.0",
            "time_exit_bars": int(cfg.time_exit_bars) if cfg is not None else 16,
            "session_filter": cfg.session_filter if cfg is not None else "all",
            "ml_mode": cfg.ml_mode if cfg is not None else "off",
            "ml_min_prob": _fmt_dec(cfg.ml_min_prob) if cfg is not None else "0.50",
            "is_autopilot": bool(cfg.is_autopilot) if cfg is not None else False,
            "daily_pnl_rub": _fmt_dec(row.daily_pnl_rub),
            "daily_stop_limit_rub": _fmt_dec(row.daily_stop_limit_rub),
            "broker_stop_order_id": cfg.broker_stop_order_id if cfg is not None else None,
            "open_position": open_pos,
            "exit_policy": exit_policy_dict,
            "max_cluster_risk_pct": (
                _fmt_dec(cfg.max_cluster_risk_pct)
                if cfg is not None and cfg.max_cluster_risk_pct is not None
                else None
            ),
            "dd_throttle_pct": (
                _fmt_dec(cfg.dd_throttle_pct)
                if cfg is not None and cfg.dd_throttle_pct is not None
                else None
            ),
            "force_eod_flat": bool(cfg.force_eod_flat) if cfg is not None else False,
            "min_atr_to_cost_ratio": (
                _fmt_dec(cfg.min_atr_to_cost_ratio)
                if cfg is not None and cfg.min_atr_to_cost_ratio is not None
                else None
            ),
            "active_layers": active_layers,
            "last_error": self._last_bot_errors.get(row.id),
            "last_signal": (
                self._signal_record_to_payload(last_signal) if last_signal is not None else None
            ),
            "signals_total": int(telemetry["signals_total"]) if telemetry else 0,
            "orders_filled": int(telemetry["orders_filled"]) if telemetry else 0,
            "fill_rate_pct": telemetry.get("fill_rate_pct") if telemetry else None,
            "avg_slippage_bps": telemetry.get("avg_slippage_bps") if telemetry else None,
            "server_stop_active": bool(cfg is not None and cfg.broker_stop_order_id),
            "last_reconcile_status": self._last_reconcile_status,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    def get_autopilot_status(self) -> dict[str, Any]:
        """Return runtime status and all registered Autopilot bots."""
        self._ensure_seeded()
        broker_mode = (
            self._broker_mode_provider().value
            if self._broker_mode_provider is not None
            else BrokerMode.PAPER.value
        )
        with self._session_factory() as session:
            states = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            configs = {
                row.bot_id: row for row in session.execute(select(BotConfigRecord)).scalars().all()
            }
            autopilot_ids = [
                bot_id
                for bot_id, cfg in configs.items()
                if bool(cfg.is_autopilot) and bot_id in states
            ]
            # Also include any non-STOPPED bots so operators see active legacy bots too.
            for bot_id, row in states.items():
                if bot_id not in autopilot_ids and row.mode in _ACTIVE_MODES:
                    autopilot_ids.append(bot_id)
            autopilot_ids.sort()

            recent_signals = (
                session.execute(
                    select(BotLiveSignalRecord)
                    .order_by(BotLiveSignalRecord.created_at.desc(), BotLiveSignalRecord.id.desc())
                    .limit(40)
                )
                .scalars()
                .all()
            )
            last_sig_by_bot: dict[str, BotLiveSignalRecord] = {}
            for sig in recent_signals:
                last_sig_by_bot.setdefault(sig.bot_id, sig)

            all_signals = (
                session.execute(
                    select(BotLiveSignalRecord).where(
                        BotLiveSignalRecord.bot_id.in_(tuple(autopilot_ids))
                    )
                )
                .scalars()
                .all()
                if autopilot_ids
                else []
            )
            telemetry_by_bot: dict[str, dict[str, Any]] = {}
            _filled_statuses = frozenset(
                {"PAPER_SUBMITTED", "SANDBOX_SUBMITTED", "FILLED", "PARTIAL_TP"}
            )
            for bid in autopilot_ids:
                sigs = [s for s in all_signals if s.bot_id == bid]
                total = len(sigs)
                filled = sum(1 for s in sigs if s.execution_status in _filled_statuses)
                fill_rate: str | None = (
                    format(q2((Decimal(filled) / Decimal(total)) * Decimal("100")), "f")
                    if total > 0
                    else None
                )
                slips = [s.slippage_bps for s in sigs if s.slippage_bps is not None]
                avg_slip: str | None = (
                    format(q2(sum(slips, ZERO) / Decimal(len(slips))), "f") if slips else None
                )
                telemetry_by_bot[bid] = {
                    "signals_total": total,
                    "orders_filled": filled,
                    "fill_rate_pct": fill_rate,
                    "avg_slippage_bps": avg_slip,
                }

            bots_payload = [
                self._serialize_autopilot_bot(
                    states[bid],
                    configs.get(bid),
                    last_sig_by_bot.get(bid),
                    telemetry=telemetry_by_bot.get(bid),
                )
                for bid in autopilot_ids
            ]
            # Stage 17G forward-test readiness summary across active autopilot fleet
            frozen_candidates = [
                configs[bid].adopted_at
                for bid in autopilot_ids
                if bid in configs and configs[bid].adopted_at is not None
            ]
            frozen_at = min(frozen_candidates).isoformat() if frozen_candidates else None
            distinct_days = len({s.created_at.date().isoformat() for s in all_signals})
            ft_total = len(all_signals)
            ft_filled = sum(1 for s in all_signals if s.execution_status in _filled_statuses)
            ft_e2c_filtered = sum(1 for s in all_signals if s.execution_status == "E2C_FILTERED")
            ft_fill_rate: str | None = (
                format(q2((Decimal(ft_filled) / Decimal(ft_total)) * Decimal("100")), "f")
                if ft_total > 0
                else None
            )
            ft_slips = [s.slippage_bps for s in all_signals if s.slippage_bps is not None]
            ft_avg_slip: str | None = (
                format(q2(sum(ft_slips, ZERO) / Decimal(len(ft_slips))), "f") if ft_slips else None
            )
            forward_test = {
                "frozen_at": frozen_at,
                "active_trading_days": distinct_days,
                "target_days": 20,
                "signals_total": ft_total,
                "orders_filled": ft_filled,
                "e2c_filtered_count": ft_e2c_filtered,
                "fill_rate_pct": ft_fill_rate,
                "avg_slippage_bps": ft_avg_slip,
                "ready_for_review": distinct_days >= 20,
            }

        active_bots_count = sum(1 for b in bots_payload if b["mode"] in _ACTIVE_MODES)
        sandbox_auto_bots_count = sum(1 for b in bots_payload if b["mode"] == "PAPER")
        portfolio_risk = self.get_portfolio_risk_status(bots_payload=bots_payload)
        alloc_weights = portfolio_risk.get("allocation_weights", {})
        alloc_mults = portfolio_risk.get("allocation_multipliers", {})
        for b in bots_payload:
            bid = str(b["bot_id"])
            w_str = alloc_weights.get(bid)
            b["allocation_weight"] = w_str
            b["allocation_weight_pct"] = (
                format(q2(Decimal(w_str) * Decimal("100")), "f") if w_str is not None else None
            )
            b["risk_parity_multiplier"] = alloc_mults.get(bid, "1.0000")
        now = utc_now()
        uptime_sec = (
            int(max(0.0, (now - self._started_at).total_seconds()))
            if self._started_at is not None
            else 0
        )
        return {
            "autopilot_paused": self._autopilot_paused,
            "running": self._live_task is not None and not self._live_task.done(),
            "broker_mode": broker_mode,
            "live_blocked": broker_mode == BrokerMode.TINVEST_LIVE.value,
            "kill_switch_active": self._is_global_kill_active(),
            "started_at": self._started_at.isoformat() if self._started_at else None,
            "last_cycle_at": self._last_cycle_at.isoformat() if self._last_cycle_at else None,
            "uptime_sec": uptime_sec,
            "cycles_count": self._cycles_count,
            "active_bots_count": active_bots_count,
            "sandbox_auto_bots_count": sandbox_auto_bots_count,
            "pending_exit_retries": self._exit_retry_queue.list_pending(),
            "last_reconcile_status": self._last_reconcile_status,
            "portfolio_risk": portfolio_risk,
            "forward_test": forward_test,
            "bots": bots_payload,
            "recent_events": [self._signal_record_to_payload(s) for s in recent_signals[:20]],
        }

    def _get_or_create_risk_config_row(self, session: Session) -> AutopilotRiskConfigRecord:
        row = session.get(AutopilotRiskConfigRecord, "default")
        if row is None:
            row = AutopilotRiskConfigRecord(
                id="default",
                vol_target_enabled=False,
                target_annual_vol_pct=Decimal("12.00"),
                max_vol_scale=Decimal("2.50"),
                max_portfolio_heat_pct=Decimal("8.00"),
                cash_overlay_enabled=False,
                cash_overlay_ticker="LQDT",
                cash_overlay_target_pct=Decimal("80.00"),
                allocation_mode="equal",
                updated_at=utc_now(),
            )
            session.add(row)
            session.flush()
        return row

    def compute_current_vol_scale(
        self,
        daily_returns: Sequence[Decimal] | None = None,
    ) -> Decimal:
        """Compute strictly causal live Vol-Target scale factor clamped to ``max_vol_scale``."""
        with self._session_factory() as session:
            row = self._get_or_create_risk_config_row(session)
            if not row.vol_target_enabled or row.target_annual_vol_pct <= ZERO:
                return Decimal("1.0000")
            target_vol = row.target_annual_vol_pct
            max_scale = row.max_vol_scale
        series = list(daily_returns) if daily_returns is not None else []
        if not series:
            return Decimal("1.0000")
        return compute_live_vol_scale(
            series,
            target_annual_vol_pct=target_vol,
            max_leverage=max_scale,
        )

    def compute_allocation_weights(
        self,
        bot_ids: Sequence[str],
        bot_daily_returns: dict[str, Sequence[Decimal]] | None = None,
        *,
        allocation_mode: AllocationMode | None = None,
    ) -> tuple[AllocationMode, dict[str, Decimal], dict[str, Decimal]]:
        """Compute causal ``(mode, weights, multipliers)`` for active Autopilot bots."""
        if allocation_mode is None:
            with self._session_factory() as session:
                row = self._get_or_create_risk_config_row(session)
                raw_mode = str(row.allocation_mode or "equal").strip().lower()
                mode: AllocationMode = "risk_parity" if raw_mode == "risk_parity" else "equal"
        else:
            mode = allocation_mode

        unique_ids = list(dict.fromkeys(bot_ids))
        k = len(unique_ids)
        if k == 0:
            return mode, {}, {}

        if mode == "risk_parity":
            returns_map: dict[str, Sequence[Decimal]] = {
                bid: (
                    list(bot_daily_returns[bid])
                    if bot_daily_returns and bid in bot_daily_returns
                    else []
                )
                for bid in unique_ids
            }
            weights = StrategyRiskParityAllocator().compute_weights(returns_map)
            multipliers: dict[str, Decimal] = {}
            k_dec = Decimal(k)
            for bid in unique_ids:
                raw_mult = q4(weights[bid] * k_dec)
                multipliers[bid] = q4(max(Decimal("0.25"), min(Decimal("2.00"), raw_mult)))
            return mode, weights, multipliers

        # Equal weight mode
        weights = StrategyRiskParityAllocator._finalize_simplex(
            {bid: Decimal("1") / Decimal(k) for bid in unique_ids}
        )
        multipliers = {bid: Decimal("1.0000") for bid in unique_ids}
        return mode, weights, multipliers

    def get_portfolio_risk_status(
        self,
        *,
        bots_payload: list[dict[str, Any]] | None = None,
        daily_returns: Sequence[Decimal] | None = None,
        bot_daily_returns: dict[str, Sequence[Decimal]] | None = None,
        equity_rub: Decimal = Decimal("1000000.00"),
        used_margin_rub: Decimal = ZERO,
        current_lqdt_rub: Decimal = ZERO,
    ) -> dict[str, Any]:
        """Return persisted Vol-Target / Cash-Overlay / Risk-Parity settings + telemetry."""
        with self._session_factory() as session:
            row = self._get_or_create_risk_config_row(session)
            session.commit()
            vt_enabled = bool(row.vol_target_enabled)
            target_vol = q2(row.target_annual_vol_pct)
            max_scale = q2(row.max_vol_scale)
            max_heat = q2(row.max_portfolio_heat_pct)
            ov_enabled = bool(row.cash_overlay_enabled)
            ov_ticker = str(row.cash_overlay_ticker or "LQDT").upper()
            ov_target_pct = q2(row.cash_overlay_target_pct)
            raw_alloc = str(row.allocation_mode or "equal").strip().lower()
            alloc_mode: AllocationMode = "risk_parity" if raw_alloc == "risk_parity" else "equal"
            db_active_ids: list[str] = []
            if bots_payload is None and not bot_daily_returns:
                db_active_ids = sorted(
                    str(s.id)
                    for s in session.execute(select(BotStateRecord)).scalars().all()
                    if s.mode in _ACTIVE_MODES
                )

        vol_scale = (
            compute_live_vol_scale(
                list(daily_returns),
                target_annual_vol_pct=target_vol,
                max_leverage=max_scale,
            )
            if vt_enabled and target_vol > ZERO and daily_returns
            else Decimal("1.0000")
        )

        bot_ids_for_alloc: list[str] = []
        if bots_payload:
            active_ids = [str(b["bot_id"]) for b in bots_payload if b.get("mode") in _ACTIVE_MODES]
            bot_ids_for_alloc = (
                active_ids if active_ids else [str(b["bot_id"]) for b in bots_payload]
            )
        elif bot_daily_returns:
            bot_ids_for_alloc = list(bot_daily_returns.keys())
        else:
            bot_ids_for_alloc = db_active_ids
        _m, alloc_weights, alloc_mults = self.compute_allocation_weights(
            bot_ids_for_alloc,
            bot_daily_returns=bot_daily_returns,
            allocation_mode=alloc_mode,
        )

        # Current heat across active bots with open positions (bounded by max_portfolio_heat_pct).
        current_heat = ZERO
        if bots_payload:
            for b in bots_payload:
                if b.get("mode") in _ACTIVE_MODES and b.get("open_position") is not None:
                    try:
                        bid = str(b["bot_id"])
                        rp_m = alloc_mults.get(bid, Decimal("1.0000"))
                        current_heat += Decimal(str(b.get("risk_pct") or "0")) * rp_m
                    except Exception:  # noqa: BLE001
                        continue
        current_heat = q2(current_heat * vol_scale)

        overlay_plan = compute_cash_overlay_plan(
            equity_rub=equity_rub,
            used_margin_rub=used_margin_rub,
            cash_overlay_target_pct=ov_target_pct,
            current_lqdt_rub=current_lqdt_rub,
        )
        return {
            "vol_target_enabled": vt_enabled,
            "target_annual_vol_pct": format(target_vol, "f"),
            "max_vol_scale": format(max_scale, "f"),
            "max_portfolio_heat_pct": format(max_heat, "f"),
            "current_vol_scale": format(vol_scale, "f"),
            "current_heat_pct": format(current_heat, "f"),
            "cash_overlay_enabled": ov_enabled,
            "cash_overlay_ticker": ov_ticker,
            "cash_overlay_target_pct": format(ov_target_pct, "f"),
            "cash_overlay_blocked_live": self._is_live_broker_mode(),
            "allocation_mode": alloc_mode,
            "allocation_weights": {k: format(v, "f") for k, v in alloc_weights.items()},
            "allocation_multipliers": {k: format(v, "f") for k, v in alloc_mults.items()},
            **overlay_plan,
        }

    def update_portfolio_risk_config(
        self,
        request: AutopilotPortfolioRiskUpdateRequest,
    ) -> dict[str, Any]:
        """Persist Stage 17C/17F portfolio Vol-Targeting, Cash-Overlay & Risk-Parity settings."""
        with self._session_factory() as session:
            row = self._get_or_create_risk_config_row(session)
            if request.target_annual_vol_pct is not None:
                if request.target_annual_vol_pct == ZERO:
                    row.vol_target_enabled = False
                    row.target_annual_vol_pct = ZERO
                else:
                    row.target_annual_vol_pct = request.target_annual_vol_pct
                    if request.vol_target_enabled is None:
                        row.vol_target_enabled = True
            if request.vol_target_enabled is not None:
                row.vol_target_enabled = bool(request.vol_target_enabled)
                if row.vol_target_enabled and row.target_annual_vol_pct <= ZERO:
                    row.target_annual_vol_pct = Decimal("12.00")
            if request.max_vol_scale is not None:
                row.max_vol_scale = request.max_vol_scale
            if request.max_portfolio_heat_pct is not None:
                row.max_portfolio_heat_pct = request.max_portfolio_heat_pct
            if request.cash_overlay_enabled is not None:
                row.cash_overlay_enabled = bool(request.cash_overlay_enabled)
            if request.cash_overlay_ticker is not None:
                clean_t = request.cash_overlay_ticker.upper().strip()
                if clean_t in ("LQDT", "TMON"):
                    row.cash_overlay_ticker = clean_t
            if request.cash_overlay_target_pct is not None:
                row.cash_overlay_target_pct = request.cash_overlay_target_pct
            if request.allocation_mode is not None:
                row.allocation_mode = request.allocation_mode
            row.updated_at = utc_now()
            session.add(
                BotDriftEventRecord(
                    bot_id="autopilot",
                    event_type="PORTFOLIO_RISK_UPDATED",
                    severity="INFO",
                    action="UPDATED",
                    reason_ru=(
                        f"Vol-Target: {'ВКЛ' if row.vol_target_enabled else 'ВЫКЛ'} "
                        f"({row.target_annual_vol_pct}%), "
                        f"Аллокация: {row.allocation_mode}, "
                        f"Cash-Overlay: {'ВКЛ' if row.cash_overlay_enabled else 'ВЫКЛ'} "
                        f"({row.cash_overlay_ticker} {row.cash_overlay_target_pct}%)"
                    ),
                    metrics_json="{}",
                    created_at=utc_now(),
                )
            )
            session.commit()
        return self.get_autopilot_status()

    def rebalance_sandbox_cash_overlay(
        self,
        *,
        equity_rub: Decimal,
        used_margin_rub: Decimal,
        current_lqdt_rub: Decimal = ZERO,
    ) -> dict[str, Any]:
        """Compute (and block in ``tinvest_live``) sandbox LQDT cash-overlay rebalance plan."""
        if self._is_live_broker_mode():
            raise BotBlockedError(
                "Стена AI-to-Money: авто-парковка LQDT жёстко заблокирована в tinvest_live."
            )
        if self._is_readonly_broker_mode():
            raise BotBlockedError("Авто-парковка LQDT недоступна в режиме tinvest_readonly.")
        status = self.get_portfolio_risk_status(
            equity_rub=equity_rub,
            used_margin_rub=used_margin_rub,
            current_lqdt_rub=current_lqdt_rub,
        )
        return {
            "status": "PLAN_READY" if status["cash_overlay_enabled"] else "DISABLED",
            "broker_mode": (
                self._broker_mode_provider().value
                if self._broker_mode_provider is not None
                else BrokerMode.PAPER.value
            ),
            **status,
        }

    def pause_autopilot(self, reason: str | None = None) -> dict[str, Any]:
        """Soft-pause new Autopilot entries while keeping stops and PendingExitRetry active."""
        self._autopilot_paused = True
        with self._session_factory() as session:
            session.add(
                BotDriftEventRecord(
                    bot_id="autopilot",
                    event_type="AUTOPILOT_PAUSED",
                    severity="INFO",
                    action="PAUSED",
                    reason_ru=(
                        reason or "Автопилот поставлен на мягкую паузу (новые входы остановлены)."
                    ).strip(),
                    metrics_json="{}",
                    created_at=utc_now(),
                )
            )
            session.commit()
        return self.get_autopilot_status()

    def resume_autopilot(self, reason: str | None = None) -> dict[str, Any]:
        """Resume Autopilot new entries (blocked if global Kill Switch is active)."""
        if self._is_global_kill_active():
            raise BotBlockedError("Нельзя возобновить автопилот: активен глобальный Kill Switch.")
        self._autopilot_paused = False
        with self._session_factory() as session:
            session.add(
                BotDriftEventRecord(
                    bot_id="autopilot",
                    event_type="AUTOPILOT_RESUMED",
                    severity="INFO",
                    action="RESUMED",
                    reason_ru=(reason or "Автопилот возобновлён.").strip(),
                    metrics_json="{}",
                    created_at=utc_now(),
                )
            )
            session.commit()
        return self.get_autopilot_status()

    def create_autopilot_bot(self, request: AutopilotBotCreateRequest) -> dict[str, Any]:
        """Hot-add a new bot directly into the live Autopilot runtime without restarting."""
        self._ensure_seeded()
        target_mode = request.mode.strip().upper()
        if target_mode == "PAPER" and self._is_live_broker_mode():
            raise BotBlockedError("AI-to-Money: авто-режим PAPER запрещён в tinvest_live.")
        if target_mode in _ACTIVE_MODES and self._is_global_kill_active():
            raise BotBlockedError("Нельзя активировать бота при включённом глобальном Kill Switch.")
        strategy = STRATEGIES_BY_ID[request.strategy_id]
        raw_id = (request.bot_id or "").strip()
        bot_id = (
            raw_id or f"ap_{request.strategy_id}_{request.timeframe.value}_{uuid.uuid4().hex[:6]}"
        )
        now = utc_now()
        display_name = (
            request.name_ru.strip()
            if request.name_ru and request.name_ru.strip()
            else f"{strategy.name_ru} ({request.timeframe.value})"
        )
        primary_ticker = request.tickers[0]
        with self._session_factory() as session:
            state = session.get(BotStateRecord, bot_id)
            if state is None:
                state = BotStateRecord(
                    id=bot_id,
                    strategy_id=request.strategy_id,
                    name_ru=display_name,
                    mode=target_mode,
                    daily_stop_limit_rub=q2(request.daily_stop_limit_rub),
                    daily_pnl_rub=Decimal("0.00"),
                    last_ticker=primary_ticker,
                    last_timeframe=request.timeframe.value,
                    last_metrics_json="{}",
                    created_at=now,
                    updated_at=now,
                )
                session.add(state)
            else:
                if state.mode == "KILLED" and target_mode in _ACTIVE_MODES:
                    raise BotBlockedError(
                        f"Бот {bot_id} находится в состоянии KILLED и не может быть перезапущен."
                    )
                state.strategy_id = request.strategy_id
                state.name_ru = display_name
                state.mode = target_mode
                state.daily_stop_limit_rub = q2(request.daily_stop_limit_rub)
                state.last_ticker = primary_ticker
                state.last_timeframe = request.timeframe.value
                state.updated_at = now

            cfg = session.get(BotConfigRecord, bot_id)
            if cfg is None:
                cfg = BotConfigRecord(
                    bot_id=bot_id,
                    candidate_id=None,
                    strategy_id=request.strategy_id,
                    ticker=primary_ticker,
                    timeframe=request.timeframe.value,
                    tp_atr_mult=request.tp_atr_mult,
                    sl_atr_mult=request.sl_atr_mult,
                    time_exit_bars=request.time_exit_bars,
                    session_filter=request.session_filter,
                    commission_pct=Decimal("0.05"),
                    tickers_json=json.dumps(request.tickers, ensure_ascii=False),
                    execution_mode=request.execution_mode,
                    risk_pct=q2(request.risk_pct),
                    ml_mode=request.ml_mode,
                    ml_min_prob=q4(request.ml_min_prob),
                    is_autopilot=True,
                    exit_policy_json=(
                        request.exit_policy.model_dump_json(exclude_none=True)
                        if request.exit_policy is not None
                        else "{}"
                    ),
                    max_cluster_risk_pct=(
                        q2(request.max_cluster_risk_pct)
                        if request.max_cluster_risk_pct is not None
                        else None
                    ),
                    dd_throttle_pct=(
                        q2(request.dd_throttle_pct) if request.dd_throttle_pct is not None else None
                    ),
                    force_eod_flat=bool(
                        request.force_eod_flat
                        or (request.exit_policy is not None and request.exit_policy.force_eod_flat)
                    ),
                    min_atr_to_cost_ratio=(
                        q2(request.min_atr_to_cost_ratio)
                        if request.min_atr_to_cost_ratio is not None
                        else None
                    ),
                    source="AUTOPILOT",
                    adopted_at=now,
                    updated_at=now,
                )
                session.add(cfg)
            else:
                cfg.strategy_id = request.strategy_id
                cfg.ticker = primary_ticker
                cfg.timeframe = request.timeframe.value
                cfg.tp_atr_mult = request.tp_atr_mult
                cfg.sl_atr_mult = request.sl_atr_mult
                cfg.time_exit_bars = request.time_exit_bars
                cfg.session_filter = request.session_filter
                cfg.tickers_json = json.dumps(request.tickers, ensure_ascii=False)
                cfg.execution_mode = request.execution_mode
                cfg.risk_pct = q2(request.risk_pct)
                cfg.ml_mode = request.ml_mode
                cfg.ml_min_prob = q4(request.ml_min_prob)
                cfg.is_autopilot = True
                if request.exit_policy is not None:
                    cfg.exit_policy_json = request.exit_policy.model_dump_json(exclude_none=True)
                cfg.max_cluster_risk_pct = (
                    q2(request.max_cluster_risk_pct)
                    if request.max_cluster_risk_pct is not None
                    else None
                )
                cfg.dd_throttle_pct = (
                    q2(request.dd_throttle_pct) if request.dd_throttle_pct is not None else None
                )
                cfg.force_eod_flat = bool(
                    request.force_eod_flat
                    or (request.exit_policy is not None and request.exit_policy.force_eod_flat)
                )
                cfg.min_atr_to_cost_ratio = (
                    q2(request.min_atr_to_cost_ratio)
                    if request.min_atr_to_cost_ratio is not None
                    else None
                )
                cfg.updated_at = now
            session.commit()
            return self._serialize_autopilot_bot(state, cfg)

    def update_autopilot_bot(
        self, bot_id: str, request: AutopilotBotUpdateRequest
    ) -> dict[str, Any]:
        """Hot-update a single Autopilot bot without interrupting other bots."""
        self._ensure_seeded()
        now = utc_now()
        with self._session_factory() as session:
            state = session.get(BotStateRecord, bot_id)
            cfg = session.get(BotConfigRecord, bot_id)
            if state is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")

            if request.mode is not None:
                norm_mode = request.mode.strip().upper()
                if norm_mode not in BOT_MODES:
                    raise ValueError(f"Недопустимый режим бота: {request.mode!r}.")
                if norm_mode == "PAPER" and self._is_live_broker_mode():
                    raise BotBlockedError("AI-to-Money: авто-режим PAPER запрещён в tinvest_live.")
                if norm_mode in _ACTIVE_MODES and self._is_global_kill_active():
                    raise BotBlockedError(
                        "Нельзя активировать бота при включённом глобальном Kill Switch."
                    )
                if state.mode == "KILLED" and norm_mode in _ACTIVE_MODES:
                    raise BotBlockedError(f"Бот {bot_id} находится в состоянии KILLED.")
                state.mode = norm_mode
                if request.reason:
                    state.note = request.reason.strip()
            if request.daily_stop_limit_rub is not None:
                if request.daily_stop_limit_rub <= ZERO:
                    raise ValueError("daily_stop_limit_rub должен быть больше нуля.")
                state.daily_stop_limit_rub = q2(request.daily_stop_limit_rub)
            state.updated_at = now

            if cfg is not None:
                if request.tickers is not None:
                    clean_tickers = [t.upper().strip() for t in request.tickers if t.strip()]
                    if not clean_tickers:
                        raise ValueError("Список тикеров не может быть пустым.")
                    cfg.tickers_json = json.dumps(
                        list(dict.fromkeys(clean_tickers)), ensure_ascii=False
                    )
                    cfg.ticker = clean_tickers[0]
                    state.last_ticker = clean_tickers[0]
                if request.execution_mode is not None:
                    cfg.execution_mode = request.execution_mode
                if request.risk_pct is not None:
                    if request.risk_pct <= ZERO or request.risk_pct > Decimal("5.00"):
                        raise ValueError("risk_pct должен быть в диапазоне (0; 5.00].")
                    cfg.risk_pct = q2(request.risk_pct)
                if request.ml_mode is not None:
                    cfg.ml_mode = request.ml_mode
                if request.ml_min_prob is not None:
                    cfg.ml_min_prob = q4(request.ml_min_prob)
                if request.exit_policy is not None:
                    cfg.exit_policy_json = request.exit_policy.model_dump_json(exclude_none=True)
                if "max_cluster_risk_pct" in request.model_fields_set:
                    cfg.max_cluster_risk_pct = (
                        q2(request.max_cluster_risk_pct)
                        if request.max_cluster_risk_pct is not None
                        else None
                    )
                if "dd_throttle_pct" in request.model_fields_set:
                    cfg.dd_throttle_pct = (
                        q2(request.dd_throttle_pct) if request.dd_throttle_pct is not None else None
                    )
                if request.force_eod_flat is not None:
                    cfg.force_eod_flat = bool(request.force_eod_flat)
                if "min_atr_to_cost_ratio" in request.model_fields_set:
                    cfg.min_atr_to_cost_ratio = (
                        q2(request.min_atr_to_cost_ratio)
                        if request.min_atr_to_cost_ratio is not None
                        else None
                    )
                cfg.updated_at = now

            session.commit()
            return self._serialize_autopilot_bot(state, cfg)

    def delete_autopilot_bot(self, bot_id: str) -> dict[str, Any]:
        """Remove a single Autopilot bot cleanly without affecting others."""
        self._ensure_seeded()
        with self._session_factory() as session:
            state = session.get(BotStateRecord, bot_id)
            cfg = session.get(BotConfigRecord, bot_id)
            if state is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")
            if bot_id in STRATEGIES_BY_ID:
                # Built-in tournament row: detach from autopilot and stop cleanly.
                state.mode = "STOPPED"
                state.updated_at = utc_now()
                if cfg is not None:
                    cfg.is_autopilot = False
                    cfg.updated_at = utc_now()
            else:
                if cfg is not None:
                    session.delete(cfg)
                session.delete(state)
            session.commit()
        self._last_bot_errors.pop(bot_id, None)
        return {"deleted": True, "bot_id": bot_id}

    def _upsert_preset_bot(self, spec: AutopilotBotCreateRequest) -> tuple[dict[str, Any], bool]:
        """Create or idempotently update preset layer params without resetting open positions."""
        bot_id = spec.bot_id or ""
        with self._session_factory() as session:
            existing_state = session.get(BotStateRecord, bot_id)
            existing_cfg = session.get(BotConfigRecord, bot_id)
            if existing_state is not None and existing_cfg is not None:
                now = utc_now()
                existing_cfg.strategy_id = spec.strategy_id
                existing_cfg.timeframe = spec.timeframe.value
                existing_cfg.tickers_json = json.dumps(spec.tickers, ensure_ascii=False)
                existing_cfg.ticker = spec.tickers[0]
                existing_cfg.execution_mode = spec.execution_mode
                existing_cfg.risk_pct = q2(spec.risk_pct)
                existing_cfg.tp_atr_mult = spec.tp_atr_mult
                existing_cfg.sl_atr_mult = spec.sl_atr_mult
                existing_cfg.time_exit_bars = spec.time_exit_bars
                existing_cfg.ml_mode = spec.ml_mode
                existing_cfg.exit_policy_json = (
                    spec.exit_policy.model_dump_json(exclude_none=True)
                    if spec.exit_policy is not None
                    else "{}"
                )
                existing_cfg.max_cluster_risk_pct = (
                    q2(spec.max_cluster_risk_pct) if spec.max_cluster_risk_pct is not None else None
                )
                existing_cfg.dd_throttle_pct = (
                    q2(spec.dd_throttle_pct) if spec.dd_throttle_pct is not None else None
                )
                existing_cfg.force_eod_flat = bool(
                    spec.force_eod_flat
                    or (spec.exit_policy is not None and spec.exit_policy.force_eod_flat)
                )
                existing_cfg.min_atr_to_cost_ratio = (
                    q2(spec.min_atr_to_cost_ratio)
                    if spec.min_atr_to_cost_ratio is not None
                    else None
                )
                existing_cfg.is_autopilot = True
                existing_cfg.updated_at = now
                existing_state.name_ru = spec.name_ru or existing_state.name_ru
                existing_state.updated_at = now
                # Preserve open_position_json and broker_stop_order_id untouched!
                session.commit()
                return self._serialize_autopilot_bot(existing_state, existing_cfg), False
        return self.create_autopilot_bot(spec), True

    def deploy_sandbox_forts_preset(self) -> dict[str, Any]:
        """Idempotently deploy the verified 1D FORTS fleet without duplicates.

        Stage 17A ablation-verified defaults:
        * ``max_cluster_risk_pct=1.25`` on all 3 bots (boosted Donchian daily_t 1.63 -> 1.97).
        * Smart Exit (BE +1.0R, Partial TP 50% @ +1.5R, Chandelier 2.5x ATR, Stagnation 12b)
          enabled ONLY on ``volatility_squeeze`` (daily_t 1.75 -> 2.17, Max DD 4.48% -> 3.17%).
        * ``dd_throttle_pct`` intentionally kept OFF (reduced OOS return/t-stat in ablation).
        """
        forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
        target_active_mode: Literal["SHADOW", "PAPER"] = (
            "SHADOW" if self._is_live_broker_mode() else "PAPER"
        )
        squeeze_smart_exit = ExitPolicy(
            breakeven_r=Decimal("1.0"),
            partial_tp_r=Decimal("1.5"),
            partial_tp_fraction=Decimal("0.50"),
            chandelier_atr_mult=Decimal("2.5"),
            stagnation_bars=12,
        )
        preset_specs = [
            AutopilotBotCreateRequest(
                bot_id="forts_1d_vol_squeeze",
                name_ru="FORTS 1D Volatility Squeeze",
                strategy_id="volatility_squeeze",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="limit_pullback",
                risk_pct=Decimal("0.75"),
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.25"),
                exit_policy=squeeze_smart_exit,
                mode=target_active_mode,
            ),
            AutopilotBotCreateRequest(
                bot_id="forts_1d_donchian",
                name_ru="FORTS 1D Donchian Breakout",
                strategy_id="donchian_breakout",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="limit_pullback",
                risk_pct=Decimal("0.75"),
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.25"),
                mode=target_active_mode,
            ),
            AutopilotBotCreateRequest(
                bot_id="forts_1d_adaptive_swing",
                name_ru="FORTS 1D Adaptive Multi-Layer Swing",
                strategy_id="adaptive_multi_layer_swing",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="limit_pullback",
                risk_pct=Decimal("0.75"),
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.25"),
                mode=target_active_mode,
            ),
            AutopilotBotCreateRequest(
                bot_id="forts_1d_orchestrator",
                name_ru="FORTS 1D Composite Regime Orchestrator",
                strategy_id="composite_regime_orchestrator",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="limit_pullback",
                risk_pct=Decimal("0.50"),
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.25"),
                mode="SHADOW",
            ),
        ]
        deployed: list[dict[str, Any]] = []
        created_count = 0
        for spec in preset_specs:
            bot_payload, created = self._upsert_preset_bot(spec)
            deployed.append(bot_payload)
            if created:
                created_count += 1
        return {
            "preset": "sandbox-forts-1d",
            "created_count": created_count,
            "total_bots": len(deployed),
            "bots": deployed,
        }

    def deploy_sandbox_equities_preset(self) -> dict[str, Any]:
        """Idempotently deploy Stage 17C TQBR & FORTS Carry-Trend bots.

        Only ``forts_carry_trend`` passed ``PROMOTED_SHADOW`` in Experiment 2
        (``N=211``, ``S2x=+34 123 RUB``, ``DD=9.42%``, ``daily_t=1.75``, ``trade_t=2.24``),
        so it is eligible for ``PAPER`` (always ``SHADOW`` in ``tinvest_live``).
        ``tqbr_cross_sectional_momentum`` and ``tqbr_ibs_mean_reversion`` stay strictly
        in ``SHADOW`` (observation only).
        """
        tqbr_common = [
            "SBER",
            "LKOH",
            "GAZP",
            "ROSN",
            "NVTK",
            "YDEX",
            "T",
            "GMKN",
            "PLZL",
            "MOEX",
            "VTBR",
            "TATN",
            "SNGS",
            "NLMK",
            "CHMF",
            "MTSS",
            "ALRS",
            "PHOR",
        ]
        forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
        promoted_mode: Literal["SHADOW", "PAPER"] = (
            "SHADOW" if self._is_live_broker_mode() else "PAPER"
        )
        preset_specs = [
            AutopilotBotCreateRequest(
                bot_id="forts_1d_carry_trend",
                name_ru="FORTS 1D Carry-Trend (асимметр.)",
                strategy_id="forts_carry_trend",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="limit_pullback",
                risk_pct=Decimal("0.75"),
                tp_atr_mult=Decimal("3.5"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.25"),
                mode=promoted_mode,
            ),
            AutopilotBotCreateRequest(
                bot_id="tqbr_1d_xmom",
                name_ru="TQBR 1D X-Sectional Momentum",
                strategy_id="tqbr_cross_sectional_momentum",
                timeframe=Timeframe.D1,
                tickers=tqbr_common,
                execution_mode="market_open",
                risk_pct=Decimal("0.75"),
                tp_atr_mult=Decimal("4.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=20,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.50"),
                mode="SHADOW",
            ),
            AutopilotBotCreateRequest(
                bot_id="tqbr_1d_ibs_mr",
                name_ru="TQBR 1D IBS Mean-Reversion",
                strategy_id="tqbr_ibs_mean_reversion",
                timeframe=Timeframe.D1,
                tickers=tqbr_common,
                execution_mode="limit_pullback",
                risk_pct=Decimal("0.50"),
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=7,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.50"),
                mode="SHADOW",
            ),
        ]
        deployed: list[dict[str, Any]] = []
        created_count = 0
        for spec in preset_specs:
            bot_payload, created = self._upsert_preset_bot(spec)
            deployed.append(bot_payload)
            if created:
                created_count += 1
        return {
            "preset": "sandbox-equities",
            "created_count": created_count,
            "total_bots": len(deployed),
            "bots": deployed,
        }

    def deploy_sandbox_pairs_preset(self) -> dict[str, Any]:
        """Idempotently deploy Stage 17C/17D pairs stat-arb bots.

        Stage 17D honest quant audit demoted ``SBER/SBERP`` ``long_only_switch`` strictly
        to ``SHADOW``: 91.5% of gross P&L (+412k of +450k RUB) came from accidental long
        ``SBER`` market beta on rebound days, while pure spread alpha (+38.4k RUB) was
        smaller than round-trip costs (44.5k RUB). Market-neutral ``long_short`` with
        16%/yr stock borrow is deeply unprofitable. All three pairs stay in ``SHADOW``.
        """
        preset_specs = [
            AutopilotBotCreateRequest(
                bot_id="pairs_sber_sberp",
                name_ru="Пары SBER/SBERP (Switch, SHADOW — beta audit)",
                strategy_id="pairs_zscore_reversion",
                timeframe=Timeframe.D1,
                tickers=["SBER", "SBERP"],
                execution_mode="market_open",
                risk_pct=Decimal("0.75"),
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.50"),
                mode="SHADOW",
            ),
            AutopilotBotCreateRequest(
                bot_id="pairs_sngs_sngsp",
                name_ru="Пары SNGS/SNGSP (Switch, SHADOW)",
                strategy_id="pairs_zscore_reversion",
                timeframe=Timeframe.D1,
                tickers=["SNGS", "SNGSP"],
                execution_mode="market_open",
                risk_pct=Decimal("0.50"),
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.00"),
                mode="SHADOW",
            ),
            AutopilotBotCreateRequest(
                bot_id="pairs_fx_usdrubf_cnyrubf",
                name_ru="Пары FX USDRUBF/CNYRUBF (SHADOW)",
                strategy_id="pairs_zscore_reversion",
                timeframe=Timeframe.D1,
                tickers=["USDRUBF", "CNYRUBF"],
                execution_mode="market_open",
                risk_pct=Decimal("0.50"),
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.00"),
                mode="SHADOW",
            ),
        ]
        deployed: list[dict[str, Any]] = []
        created_count = 0
        for spec in preset_specs:
            bot_payload, created = self._upsert_preset_bot(spec)
            deployed.append(bot_payload)
            if created:
                created_count += 1
        return {
            "preset": "sandbox-pairs",
            "created_count": created_count,
            "total_bots": len(deployed),
            "bots": deployed,
        }

    def deploy_sandbox_commodities_preset(self) -> dict[str, Any]:
        """Idempotently deploy Stage 17E/17F FORTS dated commodity futures bots in strict SHADOW.

        Hard-blocked in ``tinvest_live``. Per the honest Stage 17F benchmark on the 8-contract
        liquid basket (``BR/NG/SV/GD/PT/PD/CE/CC``, 0 bps daily funding + honest roll costs):
        * ``comm_vol_squeeze_1d`` reached ``CANDIDATE_WATCH`` (Stress 2x = +81.5k RUB,
          daily_t = 1.64, trade_t = 1.83, DD = 4.17%, r = +0.07 vs Core7 Trio);
        * ``comm_donchian_1d`` reached ``CANDIDATE_WATCH`` (Stress 2x = +43.6k RUB,
          daily_t = 1.16, trade_t = 1.45, r = +0.11);
        * ``comm_tsmom_cont_1d`` stayed positive in Stress 2x (+5.7k RUB, DD = 0.94%,
          daily_t = 0.86, r = +0.07).
        None cleared ``PROMOTED_SHADOW`` (daily_t >= 1.65 & trade_t >= 1.65), so all deploy
        strictly in ``SHADOW``.
        """
        if self._is_live_broker_mode():
            raise BotBlockedError(
                "Пресет Товары FORTS (sandbox-commodities) заблокирован в режиме tinvest_live."
            )
        commodity_tickers = [
            "BR_CONT",
            "NG_CONT",
            "SV_CONT",
            "GD_CONT",
            "PT_CONT",
            "PD_CONT",
            "CE_CONT",
            "CC_CONT",
        ]
        smart_exit = ExitPolicy(
            breakeven_r=Decimal("1.2"),
            partial_tp_r=Decimal("1.5"),
            partial_tp_fraction=Decimal("0.50"),
            chandelier_atr_mult=Decimal("2.5"),
            stagnation_bars=12,
            stagnation_min_r=Decimal("0.30"),
        )
        preset_specs = [
            AutopilotBotCreateRequest(
                bot_id="comm_donchian_1d",
                name_ru="Товары Donchian+Cluster (SHADOW, WATCH)",
                strategy_id="donchian_breakout",
                timeframe=Timeframe.D1,
                tickers=commodity_tickers,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.00"),
                exit_policy=smart_exit,
                mode="SHADOW",
            ),
            AutopilotBotCreateRequest(
                bot_id="comm_tsmom_cont_1d",
                name_ru="Товары TSMOM Continuous buf=35% (SHADOW)",
                strategy_id="forts_tsmom_continuous",
                timeframe=Timeframe.D1,
                tickers=commodity_tickers,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.00"),
                mode="SHADOW",
            ),
            AutopilotBotCreateRequest(
                bot_id="comm_vol_squeeze_1d",
                name_ru="Товары Vol-Squeeze+SmartExit (SHADOW)",
                strategy_id="volatility_squeeze",
                timeframe=Timeframe.D1,
                tickers=commodity_tickers,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.00"),
                exit_policy=smart_exit,
                mode="SHADOW",
            ),
        ]
        deployed: list[dict[str, Any]] = []
        created_count = 0
        for spec in preset_specs:
            bot_payload, created = self._upsert_preset_bot(spec)
            deployed.append(bot_payload)
            if created:
                created_count += 1
        return {
            "preset": "sandbox-commodities",
            "created_count": created_count,
            "total_bots": len(deployed),
            "bots": deployed,
        }

    def deploy_sandbox_portable_alpha_preset(self) -> dict[str, Any]:
        """Idempotently deploy Stage 17G 4-leg Stress-Hardened Portable Alpha fleet.

        Hard-blocked in ``tinvest_live`` (``AI-to-Money`` wall). Applies the honest
        Stage 17G benchmark verdicts:
        * ``pa_core_vol_squeeze_1d`` (``PROMOTED_SHADOW``: ``S2x=+191.7k``, ``DD=3.29%``,
          ``dt=2.41``, ``tt=3.22`` with ``min_atr_to_cost_ratio=4.0``) -> ``PAPER``
          in sandbox (strictly ``SHADOW`` in live).
        * ``pa_core_carry_trend_1d`` (``PROMOTED_SHADOW``: ``S2x=+83.1k``, ``dt=1.83``,
          ``tt=2.68`` with ``e2c=OFF``) -> ``PAPER`` in sandbox (strictly ``SHADOW`` in live).
        * ``pa_comm_vol_squeeze_1d`` (``CANDIDATE_WATCH``: ``dt=1.64 < 1.65``) -> ``SHADOW``.
        * ``pa_comm_donchian_1d`` (``CANDIDATE_WATCH``: ``dt=1.16 < 1.65``) -> ``SHADOW``.

        Configures portfolio risk to the winning Stage 17G settings:
        ``allocation_mode="risk_parity"``, ``VT=12%``, ``max_vol_scale=3.00``,
        ``cash_overlay_enabled=True`` (``LQDT 80%``).
        """
        if self._is_live_broker_mode():
            raise BotBlockedError(
                "Стена AI-to-Money: пресет Portable Alpha жёстко заблокирован в tinvest_live."
            )
        forts_basket = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
        commodity_basket = [
            "BR_CONT",
            "NG_CONT",
            "SV_CONT",
            "GD_CONT",
            "PT_CONT",
            "PD_CONT",
            "CE_CONT",
            "CC_CONT",
        ]
        smart_exit = ExitPolicy(
            breakeven_r=Decimal("1.2"),
            partial_tp_r=Decimal("1.5"),
            partial_tp_fraction=Decimal("0.50"),
            chandelier_atr_mult=Decimal("2.5"),
            stagnation_bars=12,
            stagnation_min_r=Decimal("0.30"),
        )
        promoted_mode: Literal["SHADOW", "PAPER"] = (
            "SHADOW" if self._is_live_broker_mode() else "PAPER"
        )
        preset_specs = [
            AutopilotBotCreateRequest(
                bot_id="pa_core_vol_squeeze_1d",
                name_ru="PA Core Vol-Squeeze+SE (E2C≥4)",
                strategy_id="volatility_squeeze",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.50"),
                exit_policy=smart_exit,
                min_atr_to_cost_ratio=Decimal("4.00"),
                mode=promoted_mode,
            ),
            AutopilotBotCreateRequest(
                bot_id="pa_core_carry_trend_1d",
                name_ru="PA Core Carry-Trend+SE",
                strategy_id="forts_carry_trend",
                timeframe=Timeframe.D1,
                tickers=forts_basket,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.50"),
                exit_policy=smart_exit,
                min_atr_to_cost_ratio=None,
                mode=promoted_mode,
            ),
            AutopilotBotCreateRequest(
                bot_id="pa_comm_vol_squeeze_1d",
                name_ru="PA Comm Vol-Squeeze 8B (SHADOW)",
                strategy_id="volatility_squeeze",
                timeframe=Timeframe.D1,
                tickers=commodity_basket,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.50"),
                exit_policy=smart_exit,
                min_atr_to_cost_ratio=None,
                mode="SHADOW",
            ),
            AutopilotBotCreateRequest(
                bot_id="pa_comm_donchian_1d",
                name_ru="PA Comm Donchian 8B (SHADOW)",
                strategy_id="donchian_breakout",
                timeframe=Timeframe.D1,
                tickers=commodity_basket,
                execution_mode="market_open",
                risk_pct=Decimal("1.00"),
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=25,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("2.50"),
                exit_policy=smart_exit,
                min_atr_to_cost_ratio=None,
                mode="SHADOW",
            ),
        ]
        deployed: list[dict[str, Any]] = []
        created_count = 0
        for spec in preset_specs:
            bot_payload, created = self._upsert_preset_bot(spec)
            deployed.append(bot_payload)
            if created:
                created_count += 1

        # Persist winning Stage 17G portfolio risk defaults.
        self.update_portfolio_risk_config(
            AutopilotPortfolioRiskUpdateRequest(
                vol_target_enabled=True,
                target_annual_vol_pct=Decimal("12.00"),
                max_vol_scale=Decimal("3.00"),
                cash_overlay_enabled=True,
                cash_overlay_target_pct=Decimal("80.00"),
                allocation_mode="risk_parity",
            )
        )
        return {
            "preset": "sandbox-portable-alpha",
            "created_count": created_count,
            "total_bots": len(deployed),
            "allocation_mode": "risk_parity",
            "target_annual_vol_pct": "12.00",
            "max_vol_scale": "3.00",
            "bots": deployed,
        }

    def deploy_sandbox_bonds_preset(self) -> dict[str, Any]:
        """Idempotently deploy the liquid OFZ-PD ``bond_carry_rotation`` bot in safe SHADOW mode.

        Long-only over verified TQOB OFZ-PD issues plus ``RGBIF``. Defaults strictly to
        ``SHADOW`` until operator verifies Walk-Forward OOS promotion.
        """
        bonds_basket = [
            "SU26238RMFS4",
            "SU26243RMFS4",
            "SU26244RMFS2",
            "SU26246RMFS7",
            "SU26247RMFS5",
            "SU26248RMFS3",
            "RGBIF",
        ]
        spec = AutopilotBotCreateRequest(
            bot_id="bonds_1d_carry_rotation",
            name_ru="ОФЗ 1D Carry + Rotation",
            strategy_id="bond_carry_rotation",
            timeframe=Timeframe.D1,
            tickers=bonds_basket,
            execution_mode="limit_pullback",
            risk_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("4.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=40,
            ml_mode="off",
            max_cluster_risk_pct=Decimal("2.50"),
            mode="SHADOW",
        )
        bot_payload, created = self._upsert_preset_bot(spec)
        return {
            "preset": "sandbox-bonds",
            "created_count": 1 if created else 0,
            "total_bots": 1,
            "bots": [bot_payload],
        }

    def deploy_sandbox_neo_intraday_preset(self) -> dict[str, Any]:
        """Idempotently deploy SPBDMFUT neo-asset intraday bots in safe SHADOW mode.

        Stage 17A ablation showed negative OOS expectancy after realistic 6 bps spread
        on 1h/15m intraday neo-assets, so this preset strictly defaults to ``SHADOW``
        for live signal observation without auto-execution.
        """
        neo_basket = [
            "TSLAPERPA",
            "NVDAPERPA",
            "AMDPERPA",
            "COINPERPA",
            "AAPLPERPA",
            "AMZNPERPA",
        ]
        neo_exit = ExitPolicy(
            breakeven_r=Decimal("1.0"),
            chandelier_atr_mult=Decimal("2.0"),
            force_eod_flat=True,
            eod_flat_time_msk="23:40",
        )
        preset_specs = [
            AutopilotBotCreateRequest(
                bot_id="neo_1h_intraday_momentum",
                name_ru="Neo 1H Intraday Momentum",
                strategy_id="neo_intraday_momentum",
                timeframe=Timeframe.H1,
                tickers=neo_basket,
                execution_mode="market_open",
                risk_pct=Decimal("0.50"),
                tp_atr_mult=Decimal("2.5"),
                sl_atr_mult=Decimal("1.5"),
                time_exit_bars=12,
                ml_mode="off",
                max_cluster_risk_pct=Decimal("1.00"),
                exit_policy=neo_exit,
                force_eod_flat=True,
                mode="SHADOW",
            ),
        ]
        deployed: list[dict[str, Any]] = []
        created_count = 0
        for spec in preset_specs:
            bot_payload, created = self._upsert_preset_bot(spec)
            deployed.append(bot_payload)
            if created:
                created_count += 1
        return {
            "preset": "sandbox-neo-intraday",
            "created_count": created_count,
            "total_bots": len(deployed),
            "bots": deployed,
        }

    def _is_live_broker_mode(self) -> bool:
        if self._broker_mode_provider is None:
            return False
        try:
            return self._broker_mode_provider() == BrokerMode.TINVEST_LIVE
        except Exception:  # noqa: BLE001
            return True  # fail-closed

    def demote_paper_bots_for_live(self, reason: str | None = None) -> int:
        """AI-to-Money Wall: force all PAPER bots to SHADOW when terminal enters tinvest_live."""
        self._ensure_seeded()
        now = utc_now()
        msg = (
            str(reason).strip()
            if reason
            else "AI-to-Money: автоматический перевод в SHADOW при входе в tinvest_live."
        )
        demoted = 0
        with self._session_factory() as session:
            rows = (
                session.execute(select(BotStateRecord).where(BotStateRecord.mode == "PAPER"))
                .scalars()
                .all()
            )
            for row in rows:
                row.mode = "SHADOW"
                row.note = msg
                row.updated_at = now
                session.add(
                    BotDriftEventRecord(
                        bot_id=row.id,
                        event_type="AUTO_DEMOTE_LIVE_WALL",
                        severity="WARN",
                        action="DEMOTED",
                        previous_mode="PAPER",
                        new_mode="SHADOW",
                        reason_ru=msg,
                        metrics_json="{}",
                        created_at=now,
                    )
                )
                demoted += 1
            if demoted > 0:
                session.commit()
        return demoted

    def set_mode(
        self,
        bot_id: str,
        mode: str,
        *,
        reason: str | None = None,
        daily_stop_limit_rub: Decimal | str | None = None,
    ) -> dict[str, Any]:
        """Switch one bot between STOPPED / SHADOW / PAPER / PAUSED / KILLED."""
        self._ensure_seeded()
        norm_mode = mode.strip().upper()
        if norm_mode not in BOT_MODES:
            raise ValueError(
                f"Недопустимый режим бота: {mode!r}. Разрешены: {', '.join(BOT_MODES)}."
            )
        parsed_limit: Decimal | None = None
        if daily_stop_limit_rub is not None:
            parsed_limit = parse_strict_decimal(
                daily_stop_limit_rub, field_name="daily_stop_limit_rub"
            )
            if parsed_limit is None or parsed_limit <= ZERO:
                raise ValueError("daily_stop_limit_rub должен быть больше нуля.")

        now = utc_now()
        with self._session_factory() as session:
            row = session.get(BotStateRecord, bot_id)
            if row is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")
            if norm_mode == "PAPER" and self._is_live_broker_mode():
                raise BotBlockedError(
                    "AI-to-Money: в режиме tinvest_live запуск PAPER-ботов и авто-исполнение "
                    "жёстко заблокированы."
                )
            if norm_mode in _ACTIVE_MODES and self._is_global_kill_active():
                raise BotBlockedError(
                    "Глобальный Kill Switch активен — перевод бота в SHADOW/PAPER запрещён."
                )
            if row.mode == "KILLED" and norm_mode not in ("KILLED", "STOPPED"):
                raise BotBlockedError(
                    "Бот остановлен через Kill Switch: сначала переведите его в STOPPED."
                )
            if parsed_limit is not None:
                row.daily_stop_limit_rub = parsed_limit
            row.mode = norm_mode
            if norm_mode == "KILLED":
                row.killed_at = now
                row.note = str(reason).strip() if reason else "Kill Switch бота"
            elif norm_mode == "STOPPED":
                row.killed_at = None
                row.note = str(reason).strip() if reason else "Остановлен оператором"
            elif norm_mode == "PAUSED":
                row.note = str(reason).strip() if reason else "Пауза оператором"
            else:
                row.note = (
                    str(reason).strip() if reason else f"Режим {norm_mode} подтверждён оператором"
                )
            row.updated_at = now
            session.commit()
            strategy = STRATEGIES_BY_ID[row.strategy_id]
            metrics: dict[str, Any] = {}
            if row.last_metrics_json:
                try:
                    loaded = json.loads(row.last_metrics_json)
                    if isinstance(loaded, dict):
                        metrics = loaded
                except ValueError:
                    metrics = {}
            return self._bot_payload(strategy, row, metrics)

    def on_global_kill_switch(self, active: bool, reason: str | None = None) -> dict[str, Any]:
        """Cascade the global RiskEngine Kill Switch to every bot."""
        self._ensure_seeded()
        if not active:
            return {"active": False, "killed_bots": 0}
        now = utc_now()
        killed = 0
        with self._session_factory() as session:
            rows = session.execute(select(BotStateRecord)).scalars().all()
            for row in rows:
                if row.mode != "KILLED":
                    row.mode = "KILLED"
                    row.killed_at = now
                    row.note = str(reason).strip() if reason else "Глобальный Kill Switch"
                    row.updated_at = now
                    killed += 1
            session.commit()
        cancelled_retries = self._exit_retry_queue.cancel_all(
            reason=str(reason).strip() if reason else "Глобальный Kill Switch"
        )
        return {
            "active": True,
            "killed_bots": killed,
            "cancelled_exit_retries": cancelled_retries,
        }

    # ------------------------------------------------------------------ search

    def _search_summary(self, report: SearchReport) -> dict[str, Any]:
        return {
            "run_id": report.run_id,
            "created_at": report.created_at,
            "tickers": report.tickers,
            "timeframes": report.timeframes,
            "folds_requested": report.folds_requested,
            "embargo_bars": report.embargo_bars,
            "trials_total": report.trials_total,
            "trials_evaluated": report.trials_evaluated,
            "trials_skipped": report.trials_skipped,
            "skipped_datasets": report.skipped_datasets,
            "promoted_shadow": report.promoted_shadow,
            "candidate_watch": report.candidate_watch,
            "rejected_overfit": report.rejected_overfit,
            "rejected_costs": report.rejected_costs,
            "cost_dominated_trials": report.cost_dominated_trials,
            "cost_dominated_pairs": report.cost_dominated_pairs,
            "oos_survivors": report.oos_survivors,
            "duration_ms": report.duration_ms,
            "preset": report.preset,
            "filter_config": report.filter_config.model_dump(mode="json"),
            "funnel_summary": report.funnel_summary.model_dump(mode="json"),
            "breakdowns": report.breakdowns.model_dump(mode="json"),
        }

    @staticmethod
    def _empty_funnel_summary() -> dict[str, Any]:
        return SearchFunnelSummary().model_dump(mode="json")

    @staticmethod
    def _empty_breakdowns() -> dict[str, Any]:
        return SearchBreakdowns().model_dump(mode="json")

    def run_search(self, request: BotSearchRequest) -> dict[str, Any]:
        """Run the mass Walk-Forward search, persist trials/candidates, optionally promote."""
        self._ensure_seeded()
        report = run_walk_forward_search(
            request,
            candle_provider=lambda ticker, timeframe, limit: self._market_store.get_candles(
                ticker, timeframe, limit=limit
            ),
            lot_size_provider=self._lot_size_for,
            gate_config=self._gate_config,
        )
        now = utc_now()
        with self._session_factory() as session:
            session.add(
                BotSearchRunRecord(
                    id=report.run_id,
                    status="COMPLETED",
                    request_json=request.model_dump_json(),
                    summary_json=json.dumps(self._search_summary(report), ensure_ascii=False),
                    filter_config_json=report.filter_config.model_dump_json(),
                    created_at=now,
                )
            )
            for trial in report.trials:
                session.add(
                    BotTrialRecord(
                        run_id=report.run_id,
                        candidate_id=trial.candidate_id,
                        strategy_id=trial.strategy_id,
                        ticker=trial.ticker,
                        timeframe=trial.timeframe.value,
                        verdict=trial.verdict,
                        composite_score=trial.composite_score,
                        is_expectancy_r=trial.is_expectancy_r,
                        oos_expectancy_r=trial.oos_expectancy_r,
                        is_trades=trial.is_trades,
                        oos_trades=trial.oos_trades,
                        is_net_pnl_rub=trial.is_net_pnl_rub,
                        oos_net_pnl_rub=trial.oos_net_pnl_rub,
                        oos_gross_pnl_rub=trial.oos_gross_pnl_rub,
                        oos_fees_to_gross_pct=trial.oos_fees_to_gross_pct,
                        cost_dominated=trial.cost_dominated,
                        oos_max_dd_pct=trial.oos_max_dd_pct,
                        stability_pct=trial.stability_pct,
                        verdict_reason_ru=trial.verdict_reason_ru,
                        params_json=json.dumps(
                            {
                                "tp_atr_mult": _fmt_dec(trial.tp_atr_mult),
                                "sl_atr_mult": _fmt_dec(trial.sl_atr_mult),
                                "time_exit_bars": trial.time_exit_bars,
                                "session_filter": trial.session_filter,
                                "rvol_min": _fmt_dec(trial.rvol_min),
                                "zscore_threshold": _fmt_dec(trial.zscore_threshold),
                                "commission_pct": _fmt_dec(trial.commission_pct),
                            },
                            ensure_ascii=False,
                        ),
                        created_at=now,
                    )
                )
            for candidate in report.candidates[:_MAX_PERSISTED_CANDIDATES]:
                session.add(
                    BotCandidateRecord(
                        id=candidate.candidate_id,
                        run_id=report.run_id,
                        strategy_id=candidate.params.strategy_id,
                        ticker=candidate.ticker,
                        timeframe=candidate.timeframe.value,
                        verdict=candidate.verdict,
                        composite_score=candidate.composite_score,
                        is_expectancy_r=candidate.is_expectancy_r,
                        oos_expectancy_r=candidate.oos_expectancy_r,
                        oos_net_pnl_rub=candidate.oos_net_pnl_rub,
                        oos_fees_to_gross_pct=candidate.oos_fees_to_gross_pct,
                        cost_dominated=candidate.cost_dominated,
                        oos_max_dd_pct=candidate.oos_max_dd_pct,
                        stability_pct=candidate.stability_pct,
                        verdict_reason_ru=candidate.verdict_reason_ru,
                        payload_json=candidate.model_dump_json(),
                        filter_config_json=report.filter_config.model_dump_json(),
                        funnel_json=json.dumps(
                            {
                                "is": candidate.is_funnel.model_dump(mode="json"),
                                "oos": candidate.oos_funnel.model_dump(mode="json"),
                            },
                            ensure_ascii=False,
                        ),
                        filter_reasons_json=json.dumps(
                            candidate.filter_reasons, ensure_ascii=False
                        ),
                        passes_filters=candidate.passes_filters,
                        oos_distinct_days=candidate.oos_distinct_trading_days,
                        folds_positive_net=candidate.folds_positive_net,
                        oos_median_r=candidate.median_r,
                        max_consecutive_losses=candidate.max_consecutive_losses,
                        oos_stress_2x_net_pnl_rub=candidate.stress_2x_net_pnl_rub,
                        adopted=False,
                        created_at=now,
                    )
                )
            session.commit()
        auto_promoted: list[dict[str, Any]] = []
        if request.auto_promote:
            auto_promoted = self._auto_promote_candidates(report.candidates)
        payload = report.model_dump(mode="json")
        payload["summary"] = self._search_summary(report)
        payload["auto_promoted"] = auto_promoted
        return payload

    def _auto_promote_candidates(
        self,
        candidates: Sequence[CandidateResult],
    ) -> list[dict[str, Any]]:
        """Auto-promote ``PROMOTED_SHADOW`` candidates (never ``COST_DOMINATED``) to SHADOW."""
        promotions: list[dict[str, Any]] = []
        kill_active = self._is_global_kill_active()
        promoted_bots: set[str] = set()
        for candidate in candidates:
            bot_id = candidate.params.strategy_id
            if candidate.cost_dominated or candidate.verdict == "REJECTED_COSTS":
                now = utc_now()
                with self._session_factory() as session:
                    reason = (
                        f"COST_DOMINATED: издержки {_fmt_dec(candidate.oos_fees_to_gross_pct)}% "
                        "валового OOS-результата — авто-промоут заблокирован."
                    )
                    self._log_drift_event(
                        session,
                        bot_id=bot_id,
                        event_type="COST_DOMINATED",
                        severity="WARN",
                        action="BLOCKED_PROMOTION",
                        previous_mode=None,
                        new_mode=None,
                        reason_ru=reason,
                        metrics={
                            "candidate_id": candidate.candidate_id,
                            "ticker": candidate.ticker,
                            "timeframe": candidate.timeframe.value,
                            "oos_gross_pnl_rub": _fmt_dec(candidate.oos_gross_pnl_rub),
                            "oos_net_pnl_rub": _fmt_dec(candidate.oos_net_pnl_rub),
                            "oos_fees_to_gross_pct": _fmt_dec(candidate.oos_fees_to_gross_pct),
                        },
                        now=now,
                    )
                    session.commit()
                continue
            if candidate.verdict != "PROMOTED_SHADOW":
                continue
            if bot_id in promoted_bots:
                continue
            if not candidate.passes_filters:
                now = utc_now()
                reasons = "; ".join(candidate.filter_reasons[:3]) or "фильтры отбора не пройдены"
                with self._session_factory() as session:
                    self._log_drift_event(
                        session,
                        bot_id=bot_id,
                        event_type="FILTER_BLOCK",
                        severity="WARN",
                        action="BLOCKED_PROMOTION",
                        previous_mode=None,
                        new_mode=None,
                        reason_ru=(
                            f"Кандидат {candidate.candidate_id} не прошёл фильтры отбора "
                            f"({reasons}) — авто-промоут в SHADOW заблокирован."
                        ),
                        metrics={
                            "candidate_id": candidate.candidate_id,
                            "filter_reasons": list(candidate.filter_reasons),
                        },
                        now=now,
                    )
                    session.commit()
                continue
            if kill_active:
                now = utc_now()
                with self._session_factory() as session:
                    self._log_drift_event(
                        session,
                        bot_id=bot_id,
                        event_type="KILL_SWITCH_BLOCK",
                        severity="CRITICAL",
                        action="BLOCKED_PROMOTION",
                        previous_mode=None,
                        new_mode=None,
                        reason_ru=(
                            "Глобальный Kill Switch активен — авто-промоут кандидата "
                            f"{candidate.candidate_id} в SHADOW запрещён."
                        ),
                        metrics={"candidate_id": candidate.candidate_id},
                        now=now,
                    )
                    session.commit()
                continue
            try:
                adopted = self.adopt_candidate(
                    candidate.candidate_id,
                    reason=(
                        f"Авто-промоут Walk-Forward: {candidate.ticker} "
                        f"{candidate.timeframe.value} · OOS {_fmt_dec(candidate.oos_expectancy_r)}R"
                    ),
                    source="AUTO_PROMOTED",
                )
            except (BotBlockedError, CandidateBlockedError, CandidateNotFoundError):
                continue
            promoted_bots.add(bot_id)
            promotions.append(adopted)
        return promotions

    def adopt_candidate(
        self,
        candidate_id: str,
        *,
        reason: str | None = None,
        source: str = "ADOPTED",
    ) -> dict[str, Any]:
        """Apply a Walk-Forward candidate to its bot in ``SHADOW`` with an audit trail."""
        self._ensure_seeded()
        now = utc_now()
        with self._session_factory() as session:
            candidate = session.get(BotCandidateRecord, candidate_id)
            if candidate is None:
                raise CandidateNotFoundError(f"Кандидат не найден: {candidate_id}")
            bot_id = candidate.strategy_id
            row = session.get(BotStateRecord, bot_id)
            if row is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")
            params = self._candidate_params(candidate)
            if candidate.cost_dominated or candidate.verdict == "REJECTED_COSTS":
                note = (
                    f"COST_DOMINATED: издержки {_fmt_dec(candidate.oos_fees_to_gross_pct)}% "
                    f"валового OOS-результата — кандидат {candidate_id} не применяется."
                )
                self._log_drift_event(
                    session,
                    bot_id=bot_id,
                    event_type="COST_DOMINATED",
                    severity="WARN",
                    action="BLOCKED_PROMOTION",
                    previous_mode=row.mode,
                    new_mode=None,
                    reason_ru=note,
                    metrics={"candidate_id": candidate_id},
                    now=now,
                )
                session.commit()
                raise CandidateBlockedError(note)
            if candidate.verdict == "REJECTED_OVERFIT":
                note = (
                    f"REJECTED_OVERFIT: кандидат {candidate_id} признан переобученным на OOS "
                    "— применение в SHADOW заблокировано."
                )
                self._log_drift_event(
                    session,
                    bot_id=bot_id,
                    event_type="OVERFIT_BLOCK",
                    severity="WARN",
                    action="BLOCKED_PROMOTION",
                    previous_mode=row.mode,
                    new_mode=None,
                    reason_ru=note,
                    metrics={"candidate_id": candidate_id, "verdict": candidate.verdict},
                    now=now,
                )
                session.commit()
                raise CandidateBlockedError(note)
            if not candidate.passes_filters:
                filter_reasons = self._candidate_filter_reasons(candidate)
                reason_tail = (
                    "; ".join(filter_reasons[:3])
                    if filter_reasons
                    else "активные фильтры отбора не пройдены"
                )
                note = (
                    f"FILTER_BLOCK: кандидат {candidate_id} не прошёл фильтры ({reason_tail}) "
                    "— применение в SHADOW заблокировано."
                )
                self._log_drift_event(
                    session,
                    bot_id=bot_id,
                    event_type="FILTER_BLOCK",
                    severity="WARN",
                    action="BLOCKED_PROMOTION",
                    previous_mode=row.mode,
                    new_mode=None,
                    reason_ru=note,
                    metrics={"candidate_id": candidate_id, "filter_reasons": filter_reasons},
                    now=now,
                )
                session.commit()
                raise CandidateBlockedError(note)
            if params is None:
                raise CandidateBlockedError(
                    f"Кандидат {candidate_id} повреждён: отсутствуют параметры конфигурации."
                )
            if self._is_global_kill_active():
                raise BotBlockedError(
                    "Глобальный Kill Switch активен — применение кандидата в SHADOW запрещено."
                )
            if row.mode == "KILLED":
                raise BotBlockedError(
                    "Бот остановлен через Kill Switch: сначала переведите его в STOPPED."
                )
            previous_mode = row.mode
            row.mode = "SHADOW"
            base_reason = reason.strip() if reason else "Кандидат Walk-Forward применён в SHADOW"
            row.note = (
                f"{base_reason} · {candidate.ticker} {candidate.timeframe} · "
                f"OOS {_fmt_dec(candidate.oos_expectancy_r)}R · {candidate.verdict}"
            )
            row.updated_at = now
            config = session.get(BotConfigRecord, bot_id)
            if config is None:
                config = BotConfigRecord(
                    bot_id=bot_id,
                    candidate_id=candidate_id,
                    strategy_id=bot_id,
                    ticker=candidate.ticker,
                    timeframe=candidate.timeframe,
                    tp_atr_mult=params.tp_atr_mult,
                    sl_atr_mult=params.sl_atr_mult,
                    time_exit_bars=params.time_exit_bars,
                    session_filter=params.session_filter,
                    rvol_min=params.rvol_min,
                    zscore_threshold=params.zscore_threshold,
                    commission_pct=params.commission_pct,
                    source=source,
                    adopted_at=now,
                    updated_at=now,
                )
                session.add(config)
            else:
                config.candidate_id = candidate_id
                config.ticker = candidate.ticker
                config.timeframe = candidate.timeframe
                config.tp_atr_mult = params.tp_atr_mult
                config.sl_atr_mult = params.sl_atr_mult
                config.time_exit_bars = params.time_exit_bars
                config.session_filter = params.session_filter
                config.rvol_min = params.rvol_min
                config.zscore_threshold = params.zscore_threshold
                config.commission_pct = params.commission_pct
                config.source = source
                config.adopted_at = now
                config.updated_at = now
            candidate.adopted = True
            candidate.adopted_bot_id = bot_id
            candidate.adopted_at = now
            event = self._log_drift_event(
                session,
                bot_id=bot_id,
                event_type="AUTO_PROMOTED_SHADOW" if source == "AUTO_PROMOTED" else "ADOPTED",
                severity="INFO",
                action="SHADOW",
                previous_mode=previous_mode,
                new_mode="SHADOW",
                reason_ru=row.note,
                metrics={
                    "candidate_id": candidate_id,
                    "ticker": candidate.ticker,
                    "timeframe": candidate.timeframe,
                    "oos_expectancy_r": _fmt_dec(candidate.oos_expectancy_r),
                    "is_expectancy_r": _fmt_dec(candidate.is_expectancy_r),
                    "oos_fees_to_gross_pct": _fmt_dec(candidate.oos_fees_to_gross_pct),
                    "source": source,
                },
                now=now,
            )
            session.flush()
            event_id = event.id if event is not None else None
            session.commit()
            config_payload = self._config_payload(config)
            payload = {
                "candidate_id": candidate_id,
                "bot_id": bot_id,
                "mode": "SHADOW",
                "previous_mode": previous_mode,
                "note": row.note,
                "source": source,
                "config": config_payload,
                "audit_event_id": event_id,
            }
        return payload

    def _candidate_params(self, candidate: BotCandidateRecord) -> CandidateParams | None:
        try:
            loaded = json.loads(candidate.payload_json or "{}")
        except ValueError:
            return None
        if not isinstance(loaded, dict):
            return None
        raw_params = loaded.get("params")
        if not isinstance(raw_params, dict):
            return None
        try:
            return CandidateParams.model_validate(raw_params)
        except ValueError:
            return None

    def run_portfolio_search(self, request: BotSearchRequest) -> dict[str, Any]:
        """Run shared-equity cross-instrument Walk-Forward search across a ticker basket."""
        self._ensure_seeded()
        report = run_portfolio_search(
            request,
            candle_provider=lambda ticker, timeframe, limit: self._market_store.get_candles(
                ticker, timeframe, limit=limit
            ),
            lot_size_provider=self._lot_size_for,
            gate_config=self._gate_config,
        )
        return report.model_dump(mode="json")

    # ------------------------------------------------------------------ live scanner loop

    @staticmethod
    def _signal_record_to_payload(row: BotLiveSignalRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "dedup_key": row.dedup_key,
            "bot_id": row.bot_id,
            "strategy_id": row.strategy_id,
            "ticker": row.ticker,
            "timeframe": row.timeframe,
            "bar_ts": row.bar_ts,
            "direction": row.direction,
            "entry_price": _fmt_dec(row.entry_price),
            "stop_loss": _fmt_dec(row.stop_loss),
            "take_profit": _fmt_dec(row.take_profit),
            "atr": _fmt_dec(row.atr),
            "mode": row.mode,
            "reason": row.reason,
            "ml_score": _fmt_dec(row.ml_score),
            "regime_id": row.regime_id,
            "regime_label_ru": row.regime_label_ru,
            "execution_status": row.execution_status,
            "order_diff_id": row.order_diff_id,
            "broker_order_id": row.broker_order_id,
            "broker_stop_order_id": row.broker_stop_order_id,
            "execution_venue": row.execution_venue,
            "slippage_bps": _fmt_dec(row.slippage_bps),
            "created_at": row.created_at.isoformat(),
        }

    def list_live_signals(
        self,
        *,
        ticker: str | None = None,
        bot_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return persisted live bot signals newest first."""
        self._ensure_seeded()
        clamped = max(1, min(int(limit), 200))
        with self._session_factory() as session:
            stmt = select(BotLiveSignalRecord)
            if ticker and ticker.strip():
                stmt = stmt.where(BotLiveSignalRecord.ticker == ticker.upper().strip())
            if bot_id and bot_id.strip():
                stmt = stmt.where(BotLiveSignalRecord.bot_id == bot_id.strip())
            rows = (
                session.execute(
                    stmt.order_by(
                        BotLiveSignalRecord.created_at.desc(), BotLiveSignalRecord.id.desc()
                    ).limit(clamped)
                )
                .scalars()
                .all()
            )
            return [self._signal_record_to_payload(row) for row in rows]

    async def start(self, poll_interval_sec: float = 15.0) -> None:
        """Start the background causal live scanner loop for SHADOW/PAPER bots."""
        if self._live_task is not None and not self._live_task.done():
            return
        self._started_at = utc_now()
        with contextlib.suppress(Exception):
            await self.reconcile_positions_on_boot()
        self._stop_event = asyncio.Event()
        self._live_task = asyncio.create_task(
            self._live_loop(max(0.5, poll_interval_sec)),
            name="bot-runner-live-scanner",
        )

    def _get_broker_adapter(self) -> Any | None:
        if self._broker_adapter_provider is None:
            return None
        try:
            return self._broker_adapter_provider()
        except Exception:  # noqa: BLE001
            return None

    async def reconcile_positions_on_boot(self) -> dict[str, Any]:
        """Reconcile SQLite ``open_position_json`` and ``broker_stop_order_id`` on boot.

        Never re-submits orders. Clears phantom positions closed while offline and
        logs a ``BOOT_RECONCILE_CLOSED`` drift event for operator visibility.
        """
        broker = self._get_broker_adapter()
        if broker is None:
            self._last_reconcile_status = "SKIPPED_NO_BROKER"
            return {"status": self._last_reconcile_status, "cleared": 0}
        try:
            portfolio = await broker.get_portfolio()
            open_pos_by_ticker = {
                str(p.ticker).upper(): p for p in getattr(portfolio, "positions", []) if p.lots > 0
            }
            active_stop_ids: set[str] = set()
            get_stops = getattr(broker, "get_stop_orders", None)
            if callable(get_stops):
                stops = await get_stops()
                active_stop_ids = {
                    str(s.stop_order_id) for s in stops if getattr(s, "stop_order_id", None)
                }
        except Exception as exc:  # noqa: BLE001
            self._last_reconcile_status = "ERROR"
            logger.warning("BotRunner boot reconciliation failed: %s", exc)
            return {"status": "ERROR", "error": str(exc), "cleared": 0}

        now = utc_now()
        cleared = 0
        stops_cleared = 0
        with self._session_factory() as session:
            cfgs = session.execute(select(BotConfigRecord)).scalars().all()
            for cfg in cfgs:
                changed = False
                pos_data: dict[str, Any] | None = None
                if cfg.open_position_json:
                    try:
                        loaded = json.loads(cfg.open_position_json)
                        if isinstance(loaded, dict):
                            pos_data = loaded
                    except ValueError:
                        pos_data = None
                if pos_data is not None and pos_data.get("status") != "PENDING_LIMIT":
                    ticker = str(pos_data.get("ticker") or "").upper()
                    if ticker and ticker not in open_pos_by_ticker:
                        cfg.open_position_json = None
                        cfg.broker_stop_order_id = None
                        cfg.updated_at = now
                        changed = True
                        cleared += 1
                        self._log_drift_event(
                            session,
                            bot_id=cfg.bot_id,
                            event_type="BOOT_RECONCILE_CLOSED",
                            severity="INFO",
                            action="CLEARED_STALE_POSITION",
                            previous_mode=None,
                            new_mode=None,
                            reason_ru=(
                                f"Boot reconciliation: позиция {ticker} отсутствует у брокера "
                                "(закрыта по стопу/вручную во время простоя) — состояние очищено."
                            ),
                            metrics={"ticker": ticker},
                            now=now,
                        )
                if (
                    cfg.broker_stop_order_id
                    and not changed
                    and cfg.broker_stop_order_id not in active_stop_ids
                ):
                    stale_stop = cfg.broker_stop_order_id
                    cfg.broker_stop_order_id = None
                    if pos_data is not None:
                        pos_data["broker_stop_order_id"] = None
                        cfg.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                    cfg.updated_at = now
                    stops_cleared += 1
                    self._log_drift_event(
                        session,
                        bot_id=cfg.bot_id,
                        event_type="BOOT_RECONCILE_STOP_MISSING",
                        severity="WARN",
                        action="CLEARED_STALE_STOP",
                        previous_mode=None,
                        new_mode=None,
                        reason_ru=(
                            f"Boot reconciliation: серверный стоп {stale_stop} не найден у брокера."
                        ),
                        metrics={"broker_stop_order_id": stale_stop},
                        now=now,
                    )
            session.commit()
        self._last_reconcile_status = "OK"
        return {"status": "OK", "cleared": cleared, "stops_cleared": stops_cleared}

    async def _replace_server_stop_safely(
        self,
        *,
        bot_id: str,
        ticker: str,
        is_long: bool,
        lots: int,
        new_stop_price: Decimal,
        old_stop_order_id: str | None,
    ) -> str | None:
        """Replace a ``BROKER_SERVER`` stop without leaving the position unprotected.

        Invariant: ALWAYS place the new stop FIRST, confirm success, and ONLY THEN
        cancel the old stop order. Returns the new ``stop_order_id`` on success, or
        ``old_stop_order_id`` unchanged if placement fails.
        """
        broker = self._get_broker_adapter()
        if broker is None or lots <= 0:
            return old_stop_order_id
        post_stop = getattr(broker, "post_stop_order", None)
        if not callable(post_stop):
            return old_stop_order_id
        spec = get_instrument_spec(ticker)
        stop_px = self._quantize_for_ticker(ticker, new_stop_price)
        offset = spec.price_step * Decimal("2")
        limit_px = max(spec.price_step, stop_px - offset) if is_long else (stop_px + offset)
        try:
            stop_res = await post_stop(
                StopOrderRequest(
                    ticker=ticker,
                    side=OrderSide.SELL if is_long else OrderSide.BUY,
                    lots=lots,
                    stop_order_type="STOP_LIMIT",
                    stop_price=stop_px,
                    price=limit_px,
                    client_order_id=f"botstop:{bot_id}:{uuid.uuid4().hex[:8]}",
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Safe stop replacement aborted for %s/%s (keeping old stop %s): %s",
                bot_id,
                ticker,
                old_stop_order_id,
                exc,
            )
            return old_stop_order_id
        new_stop_id = getattr(stop_res, "stop_order_id", None)
        if not new_stop_id:
            return old_stop_order_id
        if old_stop_order_id and old_stop_order_id != new_stop_id:
            cancel_stop = getattr(broker, "cancel_stop_order", None)
            if callable(cancel_stop):
                try:
                    await cancel_stop(old_stop_order_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Failed to cancel old stop %s after placing %s: %s",
                        old_stop_order_id,
                        new_stop_id,
                        exc,
                    )
        return str(new_stop_id)

    async def _submit_reduce_only_close(
        self,
        *,
        bot_id: str,
        ticker: str,
        is_long: bool,
        lots: int,
        reason: str,
    ) -> bool:
        """Close ``lots`` on the active sandbox/paper broker strictly reduce-only."""
        if self._is_live_broker_mode() or self._is_readonly_broker_mode():
            return False
        broker = self._get_broker_adapter()
        if broker is None or lots <= 0:
            return False
        place_order = getattr(broker, "place_order", None)
        if not callable(place_order):
            return False
        try:
            await place_order(
                OrderRequest(
                    ticker=ticker,
                    side=OrderSide.SELL if is_long else OrderSide.BUY,
                    order_type="MARKET",
                    lots=lots,
                    client_order_id=f"botexit:{bot_id}:{uuid.uuid4().hex[:8]}",
                    reduce_only=True,
                )
            )
            logger.info("Bot %s closed %d lots of %s (%s)", bot_id, lots, ticker, reason)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Reduce-only exit failed for %s/%s: %s", bot_id, ticker, exc)
            return False

    async def _manage_pending_limit_live(
        self,
        *,
        bot_id: str,
        cfg_row: BotConfigRecord,
        pos_data: dict[str, Any],
        last_ctx: BarContext,
        effective_now: datetime,
    ) -> bool:
        """Track a working ``limit_pullback`` order; return True while still pending."""
        broker = self._get_broker_adapter()
        ticker = str(pos_data.get("ticker") or "").upper()
        broker_order_id = pos_data.get("broker_order_id")
        ttl_bars = int(pos_data.get("ttl_bars") or 1)
        bars_waited = int(pos_data.get("bars_waited") or 0)
        last_bar_ts = pos_data.get("last_bar_ts")
        cur_bar_ts = last_ctx.ts.isoformat()
        if last_bar_ts != cur_bar_ts:
            bars_waited += 1
            pos_data["bars_waited"] = bars_waited
            pos_data["last_bar_ts"] = cur_bar_ts

        # Check if the broker already filled the position.
        if broker is not None:
            try:
                portfolio = await broker.get_portfolio()
                pos_obj = next(
                    (
                        p
                        for p in getattr(portfolio, "positions", [])
                        if str(p.ticker).upper() == ticker and p.lots > 0
                    ),
                    None,
                )
                if pos_obj is not None:
                    is_long = str(pos_data.get("direction") or "LONG") == "LONG"
                    sl_raw = pos_data.get("stop_loss")
                    new_stop_id: str | None = pos_data.get("broker_stop_order_id")
                    if sl_raw and not new_stop_id:
                        new_stop_id = await self._replace_server_stop_safely(
                            bot_id=bot_id,
                            ticker=ticker,
                            is_long=is_long,
                            lots=int(pos_obj.lots),
                            new_stop_price=Decimal(str(sl_raw)),
                            old_stop_order_id=None,
                        )
                    pos_data["status"] = "OPEN"
                    pos_data["lots"] = int(pos_obj.lots)
                    pos_data["bars_held"] = 0
                    pos_data["partial_tp_taken"] = False
                    pos_data["broker_stop_order_id"] = new_stop_id
                    pos_data["high_watermark"] = pos_data.get("entry_price")
                    pos_data["low_watermark"] = pos_data.get("entry_price")
                    with self._session_factory() as session:
                        cfg_upd = session.get(BotConfigRecord, bot_id)
                        if cfg_upd is not None:
                            cfg_upd.broker_stop_order_id = new_stop_id
                            cfg_upd.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                            cfg_upd.updated_at = effective_now
                            session.commit()
                    return False
            except Exception as exc:  # noqa: BLE001
                logger.debug("Pending limit fill check failed for %s: %s", bot_id, exc)

        # Cancel if TTL expired.
        if bars_waited >= ttl_bars:
            if broker is not None and broker_order_id:
                cancel_fn = getattr(broker, "cancel_order", None)
                if callable(cancel_fn):
                    with contextlib.suppress(Exception):
                        await cancel_fn(str(broker_order_id))
            with self._session_factory() as session:
                cfg_upd = session.get(BotConfigRecord, bot_id)
                if cfg_upd is not None:
                    cfg_upd.open_position_json = None
                    cfg_upd.broker_stop_order_id = None
                    cfg_upd.updated_at = effective_now
                    self._log_drift_event(
                        session,
                        bot_id=bot_id,
                        event_type="LIMIT_TTL_CANCELLED",
                        severity="INFO",
                        action="CANCELLED",
                        previous_mode=None,
                        new_mode=None,
                        reason_ru=(
                            f"limit_pullback заявка {broker_order_id or ticker} отменена "
                            f"по TTL ({bars_waited}/{ttl_bars} баров)."
                        ),
                        metrics={"ticker": ticker, "bars_waited": bars_waited},
                        now=effective_now,
                    )
                    session.commit()
            return False

        with self._session_factory() as session:
            cfg_upd = session.get(BotConfigRecord, bot_id)
            if cfg_upd is not None:
                cfg_upd.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                cfg_upd.updated_at = effective_now
                session.commit()
        return True

    async def _manage_open_position_live(
        self,
        *,
        bot_id: str,
        cfg_row: BotConfigRecord,
        pos_data: dict[str, Any],
        last_ctx: BarContext,
        effective_now: datetime,
    ) -> None:
        """Apply live ``ExitPolicy`` rules to an open bot position on each closed bar/cycle."""
        if self._is_live_broker_mode() or self._is_readonly_broker_mode():
            return
        ticker = str(pos_data.get("ticker") or "").upper()
        if not ticker or ticker != last_ctx.ticker.upper():
            return
        policy = ExitPolicy()
        if cfg_row.exit_policy_json and cfg_row.exit_policy_json.strip() not in ("", "{}"):
            with contextlib.suppress(ValueError):
                policy = ExitPolicy.model_validate_json(cfg_row.exit_policy_json)
        if cfg_row.force_eod_flat and not policy.force_eod_flat:
            policy = policy.model_copy(update={"force_eod_flat": True})
        if not policy.has_any_active():
            return

        is_long = str(pos_data.get("direction") or "LONG") == "LONG"
        entry_px = Decimal(str(pos_data.get("entry_price") or "0"))
        cur_sl = Decimal(str(pos_data.get("stop_loss") or "0"))
        open_lots = max(1, int(pos_data.get("lots") or 1))
        risk_per_unit = Decimal(str(pos_data.get("risk_per_unit") or "0"))
        if risk_per_unit <= ZERO and entry_px > ZERO and cur_sl > ZERO:
            risk_per_unit = abs(entry_px - cur_sl)
            pos_data["risk_per_unit"] = _fmt_dec(risk_per_unit)
        if entry_px <= ZERO or risk_per_unit <= ZERO:
            return

        cur_close = last_ctx.bar.close
        prev_high = Decimal(str(pos_data.get("high_watermark") or entry_px))
        prev_low = Decimal(str(pos_data.get("low_watermark") or entry_px))
        high_wm = max(prev_high, last_ctx.bar.high)
        low_wm = min(prev_low, last_ctx.bar.low)
        pos_data["high_watermark"] = _fmt_dec(high_wm)
        pos_data["low_watermark"] = _fmt_dec(low_wm)

        cur_bar_ts = last_ctx.ts.isoformat()
        bars_held = int(pos_data.get("bars_held") or 0)
        if pos_data.get("last_bar_ts") != cur_bar_ts:
            bars_held += 1
            pos_data["bars_held"] = bars_held
            pos_data["last_bar_ts"] = cur_bar_ts

        # 1. EOD Flat check (uses real MSK timestamp)
        if policy.force_eod_flat and is_at_or_after_eod_msk(
            effective_now, policy.eod_flat_time_msk
        ):
            closed = await self._submit_reduce_only_close(
                bot_id=bot_id,
                ticker=ticker,
                is_long=is_long,
                lots=open_lots,
                reason="EOD_FLAT",
            )
            if closed:
                old_stop = cfg_row.broker_stop_order_id or pos_data.get("broker_stop_order_id")
                broker = self._get_broker_adapter()
                if old_stop and broker is not None:
                    cancel_stop = getattr(broker, "cancel_stop_order", None)
                    if callable(cancel_stop):
                        with contextlib.suppress(Exception):
                            await cancel_stop(str(old_stop))
                with self._session_factory() as session:
                    cfg_upd = session.get(BotConfigRecord, bot_id)
                    if cfg_upd is not None:
                        cfg_upd.open_position_json = None
                        cfg_upd.broker_stop_order_id = None
                        cfg_upd.updated_at = effective_now
                        session.commit()
            return

        # 2. Stagnation exit
        unrealized_r = (
            ((cur_close - entry_px) / risk_per_unit)
            if is_long
            else ((entry_px - cur_close) / risk_per_unit)
        )
        if (
            policy.stagnation_bars is not None
            and bars_held >= policy.stagnation_bars
            and unrealized_r < policy.stagnation_min_r
        ):
            closed = await self._submit_reduce_only_close(
                bot_id=bot_id,
                ticker=ticker,
                is_long=is_long,
                lots=open_lots,
                reason="STAGNATION",
            )
            if closed:
                old_stop = cfg_row.broker_stop_order_id or pos_data.get("broker_stop_order_id")
                broker = self._get_broker_adapter()
                if old_stop and broker is not None:
                    cancel_stop = getattr(broker, "cancel_stop_order", None)
                    if callable(cancel_stop):
                        with contextlib.suppress(Exception):
                            await cancel_stop(str(old_stop))
                with self._session_factory() as session:
                    cfg_upd = session.get(BotConfigRecord, bot_id)
                    if cfg_upd is not None:
                        cfg_upd.open_position_json = None
                        cfg_upd.broker_stop_order_id = None
                        cfg_upd.updated_at = effective_now
                        session.commit()
            return

        # 3. Partial TP (only when open_lots >= 2 and not yet taken)
        old_stop_id = cfg_row.broker_stop_order_id or pos_data.get("broker_stop_order_id")
        new_stop_id = old_stop_id
        changed = False
        if (
            policy.partial_tp_r is not None
            and not bool(pos_data.get("partial_tp_taken", False))
            and open_lots >= 2
        ):
            fav_px = high_wm if is_long else low_wm
            fav_r = (
                ((fav_px - entry_px) / risk_per_unit)
                if is_long
                else ((entry_px - fav_px) / risk_per_unit)
            )
            if fav_r >= policy.partial_tp_r:
                close_lots = int(
                    (Decimal(open_lots) * policy.partial_tp_fraction).to_integral_value(
                        rounding=ROUND_FLOOR
                    )
                )
                close_lots = max(1, min(open_lots - 1, close_lots))
                if await self._submit_reduce_only_close(
                    bot_id=bot_id,
                    ticker=ticker,
                    is_long=is_long,
                    lots=close_lots,
                    reason="PARTIAL_TP",
                ):
                    open_lots -= close_lots
                    pos_data["lots"] = open_lots
                    pos_data["partial_tp_taken"] = True
                    changed = True
                    if cur_sl > ZERO:
                        new_stop_id = await self._replace_server_stop_safely(
                            bot_id=bot_id,
                            ticker=ticker,
                            is_long=is_long,
                            lots=open_lots,
                            new_stop_price=cur_sl,
                            old_stop_order_id=str(old_stop_id) if old_stop_id else None,
                        )
                        old_stop_id = new_stop_id

        # 4. Breakeven + Chandelier trailing stop ratchet (strictly toward profit)
        target_sl = cur_sl
        fav_px = high_wm if is_long else low_wm
        fav_r = (
            ((fav_px - entry_px) / risk_per_unit)
            if is_long
            else ((entry_px - fav_px) / risk_per_unit)
        )
        if policy.breakeven_r is not None and fav_r >= policy.breakeven_r:
            fee_buf = policy.breakeven_fee_buffer_bps / Decimal("10000")
            be_px = (
                entry_px * (Decimal("1") + fee_buf)
                if is_long
                else entry_px * (Decimal("1") - fee_buf)
            )
            be_px = self._quantize_for_ticker(ticker, be_px)
            if (is_long and be_px > target_sl) or (
                not is_long and (target_sl <= ZERO or be_px < target_sl)
            ):
                target_sl = be_px
        if (
            policy.chandelier_atr_mult is not None
            and last_ctx.atr is not None
            and last_ctx.atr > ZERO
        ):
            cand_sl = (
                high_wm - policy.chandelier_atr_mult * last_ctx.atr
                if is_long
                else low_wm + policy.chandelier_atr_mult * last_ctx.atr
            )
            cand_sl = self._quantize_for_ticker(ticker, max(Decimal("0.0001"), cand_sl))
            if (is_long and cand_sl > target_sl) or (
                not is_long and (target_sl <= ZERO or cand_sl < target_sl)
            ):
                target_sl = cand_sl

        if target_sl != cur_sl and target_sl > ZERO:
            new_stop_id = await self._replace_server_stop_safely(
                bot_id=bot_id,
                ticker=ticker,
                is_long=is_long,
                lots=open_lots,
                new_stop_price=target_sl,
                old_stop_order_id=str(old_stop_id) if old_stop_id else None,
            )
            if new_stop_id != old_stop_id or self._get_broker_adapter() is None:
                pos_data["stop_loss"] = _fmt_dec(target_sl)
                pos_data["broker_stop_order_id"] = new_stop_id
                changed = True

        if changed or prev_high != high_wm or prev_low != low_wm:
            with self._session_factory() as session:
                cfg_upd = session.get(BotConfigRecord, bot_id)
                if cfg_upd is not None:
                    cfg_upd.broker_stop_order_id = new_stop_id
                    cfg_upd.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                    cfg_upd.updated_at = effective_now
                    session.commit()

    async def stop(self) -> None:
        """Stop the background live scanner loop cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._live_task is not None:
            self._live_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._live_task
            self._live_task = None

    def get_basis_radar(self, *, history_limit: int = 12) -> dict[str, Any]:
        """Return latest perpetual-vs-spot basis snapshots and historical 1D cache stats."""
        return self._basis_collector.get_basis_radar(history_limit=history_limit)

    def collect_basis_snapshot(self, *, now_utc: datetime | None = None) -> list[dict[str, Any]]:
        """Collect one live perpetual-vs-spot basis snapshot without failing the loop."""
        return self._basis_collector.collect_once(self._quote_provider, now_utc=now_utc)

    @staticmethod
    def compute_tsmom_rebalance_decision(
        *,
        current_lots: int,
        target_lots: int,
        buffer_pct: Decimal = Decimal("0.30"),
    ) -> dict[str, Any]:
        """Evaluate Stage 17D TSMOM delta-lot rebalance decision under the buffer deadband."""
        should_trade = should_rebalance_lots(current_lots, target_lots, buffer_pct)
        return {
            "current_lots": current_lots,
            "target_lots": target_lots,
            "delta_lots": (target_lots - current_lots) if should_trade else 0,
            "should_rebalance": should_trade,
            "buffer_pct": format(buffer_pct, "f"),
        }

    async def _live_loop(self, poll_interval_sec: float) -> None:
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.run_live_cycle(closed_bar_only=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("BotRunner live cycle error: %s", exc)
            try:
                now_utc = utc_now()
                if self._quote_provider is not None and self._basis_collector.should_collect(
                    now_utc
                ):
                    await asyncio.to_thread(self.collect_basis_snapshot, now_utc=now_utc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("BasisCarryCollector tick skipped: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_interval_sec)
            except TimeoutError:
                continue

    @staticmethod
    def _quantize_for_ticker(ticker: str, value: Decimal) -> Decimal:
        spec = get_instrument_spec(ticker)
        step = spec.price_step
        if step > ZERO and step < Decimal("0.01"):
            ticks = (value / step).to_integral_value()
            return (ticks * step).normalize() if ticks != ZERO else ZERO
        return q2(value)

    def _train_live_ml_model_sync(
        self,
        bot_id: str,
        strategy_id: str,
        strategy: BotStrategy,
        ticker: str,
        timeframe: Timeframe,
        cfg_row: BotConfigRecord | None,
        eval_candles: list[Any],
        cutoff_ts: datetime,
    ) -> Any:
        """Train a purged l2_logistic meta-model strictly on closed historical bars."""
        from src.ml.meta_labeling import (
            collect_purged_train_events,
            train_meta_model_from_samples,
        )

        if len(eval_candles) < 40:
            return None
        train_ctxs = build_bar_contexts(eval_candles[:-1])
        embargo_cutoff = cutoff_ts - _TIMEFRAME_DURATION.get(timeframe, timedelta(days=1))

        def _rcfg_factory(sym: str) -> ReplayConfig:
            return ReplayConfig(
                ticker=sym,
                timeframe=timeframe,
                lot_size=self._lot_size_for(sym),
                tp_atr_mult=cfg_row.tp_atr_mult if cfg_row is not None else _DEFAULT_TP_ATR_MULT,
                sl_atr_mult=cfg_row.sl_atr_mult if cfg_row is not None else _DEFAULT_SL_ATR_MULT,
                time_exit_bars=int(cfg_row.time_exit_bars) if cfg_row is not None else 16,
            )

        samples, _purged = collect_purged_train_events(
            {ticker: train_ctxs},
            strategy,
            _rcfg_factory,
            embargo_cutoff,
            use_gates=True,
            gate_config=self._gate_config,
        )
        if len(samples) < 8:
            return None
        return train_meta_model_from_samples(samples, kind="l2_logistic")

    async def _evaluate_live_ml_gate(
        self,
        *,
        bot_id: str,
        strategy_id: str,
        strategy: BotStrategy,
        ticker: str,
        timeframe: Timeframe,
        cfg_row: BotConfigRecord | None,
        eval_candles: list[Any],
        last_ctx: BarContext,
        signal: Any,
        now_utc: datetime,
    ) -> tuple[Decimal | None, Decimal | None]:
        """Return ``(prob_decimal, size_mult)`` for live ML meta_gate/meta_sizing."""
        from src.ml.meta_labeling import apply_meta_policy, extract_meta_features

        ml_mode = (cfg_row.ml_mode if cfg_row is not None else "off") or "off"
        if ml_mode == "off":
            return None, Decimal("1")

        day_key = now_utc.strftime("%Y-%m-%d")
        cache_key = (bot_id, strategy_id, ticker, day_key)
        model = self._ml_daily_cache.get(cache_key)
        if model is None:
            model = await asyncio.to_thread(
                self._train_live_ml_model_sync,
                bot_id,
                strategy_id,
                strategy,
                ticker,
                timeframe,
                cfg_row,
                eval_candles,
                last_ctx.ts,
            )
            if model is not None:
                self._ml_daily_cache[cache_key] = model

        if model is None:
            return None, Decimal("1")

        feats = extract_meta_features(last_ctx, signal, spread_bps=Decimal("5"))
        prob = model.predict_proba_decimal(feats)
        min_prob = cfg_row.ml_min_prob if cfg_row is not None else Decimal("0.50")
        size_mult = apply_meta_policy(
            prob,
            cast(Literal["off", "meta_gate", "meta_sizing"], ml_mode),
            min_prob=min_prob,
        )
        return prob, size_mult

    async def run_live_cycle(
        self,
        *,
        closed_bar_only: bool = True,
        now_utc: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Evaluate active SHADOW/PAPER bots on the latest closed bar with dedup & isolation."""
        self._ensure_seeded()
        effective_now = (
            now_utc.replace(tzinfo=UTC)
            if (now_utc is not None and now_utc.tzinfo is None)
            else (now_utc.astimezone(UTC) if now_utc is not None else datetime.now(tz=UTC))
        )
        self._last_cycle_at = effective_now
        self._cycles_count += 1

        if self._is_global_kill_active():
            self._exit_retry_queue.cancel_all(reason="Global Kill Switch active")
            return []

        if self._autopilot_paused:
            return []

        with self._session_factory() as session:
            active_bots = (
                session.execute(
                    select(BotStateRecord).where(BotStateRecord.mode.in_(tuple(_ACTIVE_MODES)))
                )
                .scalars()
                .all()
            )
            if not active_bots:
                return []
            bot_configs = {
                row.bot_id: row for row in session.execute(select(BotConfigRecord)).scalars().all()
            }
            bot_specs: list[tuple[str, str, str, BotConfigRecord | None]] = [
                (b.id, b.strategy_id, b.mode, bot_configs.get(b.id)) for b in active_bots
            ]

        emitted: list[dict[str, Any]] = []
        for bot_id, strategy_id, mode, cfg_row in bot_specs:
            if self._is_global_kill_active():
                break
            try:
                bot_emitted = await self._run_single_bot_cycle(
                    bot_id=bot_id,
                    strategy_id=strategy_id,
                    mode=mode,
                    cfg_row=cfg_row,
                    closed_bar_only=closed_bar_only,
                    effective_now=effective_now,
                )
                self._last_bot_errors.pop(bot_id, None)
                emitted.extend(bot_emitted)
            except Exception as exc:  # noqa: BLE001 - strict per-bot isolation
                err_msg = f"{type(exc).__name__}: {exc}"
                self._last_bot_errors[bot_id] = err_msg
                logger.warning("Isolated error in bot %s: %s", bot_id, err_msg)
        return emitted

    async def _run_single_bot_cycle(
        self,
        *,
        bot_id: str,
        strategy_id: str,
        mode: str,
        cfg_row: BotConfigRecord | None,
        closed_bar_only: bool,
        effective_now: datetime,
    ) -> list[dict[str, Any]]:
        """Evaluate one bot across all its configured tickers independently."""
        tickers = self._parse_config_tickers(cfg_row)
        raw_tf = cfg_row.timeframe if cfg_row is not None else _DEFAULT_LIVE_TIMEFRAME.value
        try:
            timeframe = Timeframe(raw_tf)
        except ValueError:
            timeframe = _DEFAULT_LIVE_TIMEFRAME

        sess_filter: SessionFilter = cast(
            SessionFilter, (cfg_row.session_filter if cfg_row is not None else "all")
        )
        strategy = self._build_strategy_for_config(strategy_id, cfg_row)
        emitted: list[dict[str, Any]] = []

        for ticker in tickers:
            if self._is_global_kill_active():
                break
            candles = list(self._market_store.get_candles(ticker, timeframe, limit=250))
            if len(candles) < 2:
                continue

            # Strict causality: never act on an unclosed forming bar.
            eval_candles = candles
            if closed_bar_only:
                last_bar_ts = candles[-1].ts
                last_ts_utc = (
                    last_bar_ts.replace(tzinfo=UTC)
                    if last_bar_ts.tzinfo is None
                    else last_bar_ts.astimezone(UTC)
                )
                duration = _TIMEFRAME_DURATION.get(timeframe, timedelta(hours=1))
                if effective_now < last_ts_utc + duration:
                    eval_candles = candles[:-1]
                if len(eval_candles) < 2:
                    continue

            contexts = build_bar_contexts(eval_candles)
            last_ctx = contexts[-1]

            # Manage existing pending limit orders or open positions BEFORE new entries.
            if cfg_row is not None and mode == "PAPER":
                raw_pos_json = cfg_row.open_position_json
                if raw_pos_json:
                    pos_obj: dict[str, Any] | None = None
                    with contextlib.suppress(ValueError):
                        loaded = json.loads(raw_pos_json)
                        if isinstance(loaded, dict):
                            pos_obj = loaded
                    if pos_obj is not None and str(pos_obj.get("ticker") or "").upper() == ticker:
                        if pos_obj.get("status") == "PENDING_LIMIT":
                            await self._manage_pending_limit_live(
                                bot_id=bot_id,
                                cfg_row=cfg_row,
                                pos_data=pos_obj,
                                last_ctx=last_ctx,
                                effective_now=effective_now,
                            )
                            continue
                        await self._manage_open_position_live(
                            bot_id=bot_id,
                            cfg_row=cfg_row,
                            pos_data=pos_obj,
                            last_ctx=last_ctx,
                            effective_now=effective_now,
                        )
                        continue

            if not session_allowed(sess_filter, last_ctx.session):
                continue

            signal = strategy.on_bar(last_ctx)
            if signal is None:
                continue

            bar_ts_iso = last_ctx.ts.isoformat()
            dedup_key = f"{bot_id}:{ticker}:{timeframe.value}:{bar_ts_iso}"
            if dedup_key in self._seen_signal_keys:
                continue

            with self._session_factory() as session:
                exists = session.execute(
                    select(BotLiveSignalRecord.id).where(BotLiveSignalRecord.dedup_key == dedup_key)
                ).scalar_one_or_none()
                if exists is not None:
                    self._seen_signal_keys.add(dedup_key)
                    continue

            entry_px = self._quantize_for_ticker(ticker, last_ctx.bar.close)
            raw_atr = last_ctx.atr
            safe_atr = (
                raw_atr if raw_atr is not None and raw_atr > ZERO else (entry_px * Decimal("0.01"))
            )
            sl_mult = cfg_row.sl_atr_mult if cfg_row is not None else _DEFAULT_SL_ATR_MULT
            tp_mult = cfg_row.tp_atr_mult if cfg_row is not None else _DEFAULT_TP_ATR_MULT
            if signal.direction == "LONG":
                stop_loss = self._quantize_for_ticker(
                    ticker, max(Decimal("0.0001"), entry_px - safe_atr * sl_mult)
                )
                take_profit = self._quantize_for_ticker(ticker, entry_px + safe_atr * tp_mult)
            else:
                stop_loss = self._quantize_for_ticker(ticker, entry_px + safe_atr * sl_mult)
                take_profit = self._quantize_for_ticker(
                    ticker, max(Decimal("0.0001"), entry_px - safe_atr * tp_mult)
                )

            # Stage 17G causal Edge-to-Cost live parity filter (same formula as evaluator.py).
            e2c_threshold = cfg_row.min_atr_to_cost_ratio if cfg_row is not None else None
            e2c_filtered = False
            live_edge_ratio: Decimal | None = None
            if e2c_threshold is not None and e2c_threshold > ZERO:
                spec_chk = get_instrument_spec(ticker)
                if raw_atr is not None and raw_atr > ZERO and entry_px > ZERO:
                    ten_k = Decimal("10000")
                    two = Decimal("2")
                    if spec_chk.fee_model == "fixed_rub_per_contract":
                        notional_chk = entry_px * spec_chk.unit_multiplier
                        rt_comm_bps = (
                            (two * spec_chk.fixed_rub_per_contract / notional_chk) * ten_k
                            if notional_chk > ZERO
                            else ZERO
                        )
                    else:
                        rt_comm_bps = two * spec_chk.commission_pct * Decimal("100")
                    rt_slip_bps = two * Decimal("0.0002") * ten_k
                    daily_fund_bps = max(
                        ZERO, spec_chk.effective_funding_bps_per_day(signal.direction)
                    )
                    if (
                        spec_chk.asset_class not in ("forts_futures", "neo_perp")
                        and signal.direction == "SHORT"
                    ):
                        daily_fund_bps = daily_fund_bps + max(
                            ZERO, spec_chk.short_borrow_bps_per_day
                        )
                    hold_days = 8 if timeframe == Timeframe.D1 else 0
                    live_edge_ratio = compute_edge_to_cost_ratio(
                        atr=raw_atr,
                        close_price=entry_px,
                        round_trip_commission_bps=rt_comm_bps,
                        round_trip_slippage_bps=rt_slip_bps,
                        daily_funding_bps=daily_fund_bps,
                        expected_holding_days=hold_days,
                    )
                if live_edge_ratio is None or live_edge_ratio < e2c_threshold:
                    e2c_filtered = True

            # Live ML meta-gate / meta-sizing (optional; default ml_mode="off")
            ml_score: Decimal | None = None
            ml_size_mult: Decimal | None = Decimal("1")
            ml_mode = (cfg_row.ml_mode if cfg_row is not None else "off") or "off"
            if ml_mode != "off":
                try:
                    ml_score, ml_size_mult = await self._evaluate_live_ml_gate(
                        bot_id=bot_id,
                        strategy_id=strategy_id,
                        strategy=strategy,
                        ticker=ticker,
                        timeframe=timeframe,
                        cfg_row=cfg_row,
                        eval_candles=eval_candles,
                        last_ctx=last_ctx,
                        signal=signal,
                        now_utc=effective_now,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Live ML meta-gate skipped for %s/%s: %s", bot_id, ticker, exc)
                    ml_score, ml_size_mult = None, Decimal("1")
            elif self._ml_score_provider is not None:
                try:
                    ml_score = self._ml_score_provider(ticker, last_ctx)
                except Exception:  # noqa: BLE001
                    ml_score = None

            regime_id: str | None = None
            regime_label_ru: str | None = None
            if self._regime_provider is not None:
                try:
                    reg = self._regime_provider(ticker)
                    if isinstance(reg, dict):
                        regime_id = reg.get("regime_id")
                        regime_label_ru = reg.get("label_ru")
                except Exception:  # noqa: BLE001
                    pass

            execution_status = "SHADOW_LOGGED"
            submitted_lots = 1
            order_diff_id: str | None = None
            broker_order_id: str | None = None
            broker_stop_order_id: str | None = None
            execution_venue: str | None = None
            slippage_bps: Decimal | None = None
            sig_id = f"sig_{uuid.uuid4().hex[:12]}"
            risk_status = self.get_portfolio_risk_status()
            eff_max_vol_scale = Decimal(str(risk_status["max_vol_scale"]))
            rp_mult_map = risk_status.get("allocation_multipliers", {})
            rp_weight_map = risk_status.get("allocation_weights", {})
            bot_rp_mult = Decimal(str(rp_mult_map.get(bot_id, "1.0000")))
            eff_vol_scale = q4(
                min(
                    eff_max_vol_scale,
                    Decimal(str(risk_status["current_vol_scale"])) * bot_rp_mult,
                )
            )
            eff_max_heat = Decimal(str(risk_status["max_portfolio_heat_pct"]))
            current_heat = Decimal(str(risk_status["current_heat_pct"]))
            heat_blocked = current_heat >= eff_max_heat

            signal_dict: dict[str, Any] = {
                "id": sig_id,
                "dedup_key": dedup_key,
                "bot_id": bot_id,
                "strategy_id": strategy_id,
                "ticker": ticker,
                "timeframe": timeframe.value,
                "bar_ts": bar_ts_iso,
                "direction": signal.direction,
                "entry_price": _fmt_dec(entry_px),
                "stop_loss": _fmt_dec(stop_loss),
                "take_profit": _fmt_dec(take_profit),
                "atr": _fmt_dec(q4(safe_atr)),
                "mode": mode,
                "execution_mode": cfg_row.execution_mode if cfg_row is not None else "market_open",
                "risk_pct": _fmt_dec(cfg_row.risk_pct) if cfg_row is not None else "1.00",
                "ml_size_mult": _fmt_dec(ml_size_mult) if ml_size_mult is not None else "1",
                "vol_scale": _fmt_dec(eff_vol_scale),
                "max_vol_scale": _fmt_dec(eff_max_vol_scale),
                "allocation_mode": risk_status.get("allocation_mode", "equal"),
                "allocation_weight": rp_weight_map.get(bot_id),
                "risk_parity_multiplier": _fmt_dec(bot_rp_mult),
                "reason": signal.reason,
                "ml_score": _fmt_dec(ml_score),
                "edge_to_cost_ratio": _fmt_dec(live_edge_ratio),
                "regime_id": regime_id,
                "regime_label_ru": regime_label_ru,
            }

            if e2c_filtered:
                execution_status = "E2C_FILTERED"
            elif ml_mode != "off" and ml_size_mult is None:
                execution_status = "ML_FILTERED"
            elif mode == "PAPER" and heat_blocked:
                execution_status = "HEAT_CAP_BLOCKED"
            elif mode == "PAPER" and self._paper_order_handler is not None:
                # AI-to-Money Wall: strictly blocked in tinvest_live and tinvest_readonly.
                if self._is_live_broker_mode():
                    execution_status = "LIVE_WALL_BLOCKED"
                elif self._is_readonly_broker_mode():
                    execution_status = "READONLY_BLOCKED"
                elif self._is_global_kill_active():
                    execution_status = "PAPER_BLOCKED"
                else:
                    try:
                        handler_res = self._paper_order_handler(signal_dict)
                        if asyncio.iscoroutine(handler_res):
                            handler_res = await handler_res
                        if isinstance(handler_res, dict):
                            execution_status = str(handler_res.get("status") or "PAPER_SUBMITTED")
                            submitted_lots = int(handler_res.get("lots") or 1)
                            order_diff_id = handler_res.get("order_diff_id")
                            broker_order_id = handler_res.get("broker_order_id")
                            broker_stop_order_id = handler_res.get("broker_stop_order_id")
                            execution_venue = handler_res.get("execution_venue")
                            raw_slip = handler_res.get("slippage_bps")
                            if raw_slip is not None:
                                try:
                                    slippage_bps = q2(Decimal(str(raw_slip)))
                                except Exception:  # noqa: BLE001
                                    slippage_bps = None
                        else:
                            execution_status = "PAPER_SUBMITTED"
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("PAPER bot order routing failed for %s: %s", bot_id, exc)
                        execution_status = "PAPER_ERROR"

            now_save = utc_now()
            rec = BotLiveSignalRecord(
                id=sig_id,
                dedup_key=dedup_key,
                bot_id=bot_id,
                strategy_id=strategy_id,
                ticker=ticker,
                timeframe=timeframe.value,
                bar_ts=bar_ts_iso,
                direction=signal.direction,
                entry_price=entry_px,
                stop_loss=stop_loss,
                take_profit=take_profit,
                atr=q4(safe_atr),
                mode=mode,
                reason=signal.reason,
                ml_score=ml_score,
                regime_id=regime_id,
                regime_label_ru=regime_label_ru,
                execution_status=execution_status,
                order_diff_id=order_diff_id,
                broker_order_id=broker_order_id,
                broker_stop_order_id=broker_stop_order_id,
                execution_venue=execution_venue,
                slippage_bps=slippage_bps,
                created_at=now_save,
            )
            with self._session_factory() as session:
                session.add(rec)
                if broker_stop_order_id is not None or execution_status in (
                    "PAPER_SUBMITTED",
                    "SANDBOX_SUBMITTED",
                    "LIMIT_PENDING",
                ):
                    cfg_upd = session.get(BotConfigRecord, bot_id)
                    if cfg_upd is not None:
                        is_pending_limit = execution_status == "LIMIT_PENDING" or (
                            (cfg_row.execution_mode if cfg_row is not None else "")
                            == "limit_pullback"
                            and broker_stop_order_id is None
                            and broker_order_id is not None
                        )
                        if broker_stop_order_id is not None:
                            cfg_upd.broker_stop_order_id = broker_stop_order_id
                        risk_unit = abs(entry_px - stop_loss)
                        cfg_upd.open_position_json = json.dumps(
                            {
                                "status": "PENDING_LIMIT" if is_pending_limit else "OPEN",
                                "ticker": ticker,
                                "direction": signal.direction,
                                "entry_price": _fmt_dec(entry_px),
                                "stop_loss": _fmt_dec(stop_loss),
                                "take_profit": _fmt_dec(take_profit),
                                "risk_per_unit": _fmt_dec(risk_unit),
                                "lots": submitted_lots,
                                "bars_held": 0,
                                "bars_waited": 0,
                                "ttl_bars": 2,
                                "partial_tp_taken": False,
                                "high_watermark": _fmt_dec(entry_px),
                                "low_watermark": _fmt_dec(entry_px),
                                "last_bar_ts": bar_ts_iso,
                                "broker_order_id": broker_order_id,
                                "broker_stop_order_id": broker_stop_order_id,
                                "execution_venue": execution_venue,
                            },
                            ensure_ascii=False,
                        )
                        cfg_upd.updated_at = now_save
                session.commit()
                payload = self._signal_record_to_payload(rec)
            self._seen_signal_keys.add(dedup_key)
            if self._signal_callback is not None:
                with contextlib.suppress(Exception):
                    self._signal_callback(payload)
            emitted.append(payload)
        return emitted

    # ------------------------------------------------------------------ search reads

    def _empty_search_run(self) -> dict[str, Any]:
        return {
            "has_data": False,
            "run_id": None,
            "status": None,
            "created_at": None,
            "request": None,
            "summary": None,
            "preset": None,
            "filter_config": None,
            "funnel_summary": self._empty_funnel_summary(),
            "breakdowns": self._empty_breakdowns(),
            "candidates": [],
            "trials": [],
            "total_trials": 0,
        }

    @staticmethod
    def _candidate_filter_reasons(row: BotCandidateRecord) -> list[str]:
        try:
            loaded = json.loads(row.filter_reasons_json or "[]")
        except ValueError:
            return []
        if isinstance(loaded, list):
            return [str(item) for item in loaded]
        return []

    @staticmethod
    def _candidate_funnels(row: BotCandidateRecord) -> dict[str, Any]:
        try:
            loaded = json.loads(row.funnel_json or "{}")
        except ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def _search_run_payload(
        self,
        run: BotSearchRunRecord,
        candidates: Sequence[BotCandidateRecord],
        trials: Sequence[BotTrialRecord],
    ) -> dict[str, Any]:
        try:
            request_payload = json.loads(run.request_json)
        except ValueError:
            request_payload = {}
        try:
            summary_payload = json.loads(run.summary_json)
        except ValueError:
            summary_payload = {}
        request_dict = request_payload if isinstance(request_payload, dict) else {}
        summary_dict = summary_payload if isinstance(summary_payload, dict) else {}
        try:
            run_filter_config = json.loads(run.filter_config_json or "{}")
        except ValueError:
            run_filter_config = {}
        filter_config: dict[str, Any] | None = None
        if isinstance(run_filter_config, dict) and run_filter_config:
            filter_config = run_filter_config
        else:
            summary_filter = summary_dict.get("filter_config")
            if isinstance(summary_filter, dict):
                filter_config = summary_filter
        preset = summary_dict.get("preset") or request_dict.get("preset")
        funnel_summary = summary_dict.get("funnel_summary")
        if not isinstance(funnel_summary, dict):
            funnel_summary = self._empty_funnel_summary()
        breakdowns = summary_dict.get("breakdowns")
        if not isinstance(breakdowns, dict):
            breakdowns = self._empty_breakdowns()
        candidates_payload: list[dict[str, Any]] = []
        for candidate_row in candidates:
            try:
                payload = json.loads(candidate_row.payload_json)
            except ValueError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            payload["candidate_id"] = candidate_row.id
            payload["adopted"] = bool(candidate_row.adopted)
            payload["adopted_bot_id"] = candidate_row.adopted_bot_id
            payload["adopted_at"] = (
                candidate_row.adopted_at.isoformat()
                if candidate_row.adopted_at is not None
                else None
            )
            # Stage 11.2 columns keep old payloads compatible with the new diagnostics UI.
            payload.setdefault("filter_reasons", self._candidate_filter_reasons(candidate_row))
            payload.setdefault("passes_filters", bool(candidate_row.passes_filters))
            payload.setdefault(
                "oos_distinct_trading_days", int(candidate_row.oos_distinct_days or 0)
            )
            payload.setdefault("folds_positive_net", int(candidate_row.folds_positive_net or 0))
            payload.setdefault(
                "max_consecutive_losses", int(candidate_row.max_consecutive_losses or 0)
            )
            if candidate_row.oos_stress_2x_net_pnl_rub is not None:
                payload.setdefault(
                    "stress_2x_net_pnl_rub", _fmt_dec(candidate_row.oos_stress_2x_net_pnl_rub)
                )
                payload.setdefault(
                    "stress_2x_positive",
                    candidate_row.oos_stress_2x_net_pnl_rub > ZERO,
                )
            if candidate_row.oos_median_r is not None:
                payload.setdefault("median_r", _fmt_dec(candidate_row.oos_median_r))
            funnels = self._candidate_funnels(candidate_row)
            if isinstance(funnels.get("is"), dict):
                payload.setdefault("is_funnel", funnels["is"])
            if isinstance(funnels.get("oos"), dict):
                payload.setdefault("oos_funnel", funnels["oos"])
            candidates_payload.append(payload)
        candidates_payload.sort(
            key=lambda item: (
                -(1 if bool(item.get("passes_filters", False)) else 0),
                -(1 if int(item.get("oos_trades", 0) or 0) > 0 else 0),
                -(1 if bool(item.get("stress_2x_positive", False)) else 0),
                -(0 if bool(item.get("cost_dominated", False)) else 1),
                -(
                    Decimal(str(item.get("composite_score", "0")))
                    if item.get("composite_score") is not None
                    else ZERO
                ),
                str(item.get("ticker", "")),
                str(item.get("timeframe", "")),
                str(
                    (item.get("params") or {}).get("strategy_id", "")
                    if isinstance(item.get("params"), dict)
                    else ""
                ),
                str(item.get("candidate_id", "")),
            )
        )
        trials_payload: list[dict[str, Any]] = []
        for trial_row in trials:
            trials_payload.append(
                {
                    "candidate_id": trial_row.candidate_id,
                    "strategy_id": trial_row.strategy_id,
                    "ticker": trial_row.ticker,
                    "timeframe": trial_row.timeframe,
                    "verdict": trial_row.verdict,
                    "composite_score": _fmt_dec(trial_row.composite_score),
                    "is_trades": trial_row.is_trades,
                    "oos_trades": trial_row.oos_trades,
                    "is_expectancy_r": _fmt_dec(trial_row.is_expectancy_r),
                    "oos_expectancy_r": _fmt_dec(trial_row.oos_expectancy_r),
                    "is_net_pnl_rub": _fmt_dec(trial_row.is_net_pnl_rub),
                    "oos_net_pnl_rub": _fmt_dec(trial_row.oos_net_pnl_rub),
                    "oos_gross_pnl_rub": _fmt_dec(trial_row.oos_gross_pnl_rub),
                    "oos_fees_to_gross_pct": _fmt_dec(trial_row.oos_fees_to_gross_pct),
                    "cost_dominated": bool(trial_row.cost_dominated),
                    "oos_max_dd_pct": _fmt_dec(trial_row.oos_max_dd_pct),
                    "stability_pct": _fmt_dec(trial_row.stability_pct),
                    "verdict_reason_ru": trial_row.verdict_reason_ru,
                }
            )
        return {
            "has_data": True,
            "run_id": run.id,
            "status": run.status,
            "created_at": run.created_at.isoformat(),
            "request": request_dict,
            "summary": summary_dict,
            "preset": preset,
            "filter_config": filter_config,
            "funnel_summary": funnel_summary,
            "breakdowns": breakdowns,
            "candidates": candidates_payload,
            "trials": trials_payload,
            "total_trials": len(trials_payload),
        }

    def _load_search_run(self, run_id: str | None) -> dict[str, Any]:
        with self._session_factory() as session:
            if run_id is None:
                run = (
                    session.execute(
                        select(BotSearchRunRecord)
                        .order_by(
                            BotSearchRunRecord.created_at.desc(), BotSearchRunRecord.id.desc()
                        )
                        .limit(1)
                    )
                    .scalars()
                    .first()
                )
                if run is None:
                    return self._empty_search_run()
            else:
                run = session.get(BotSearchRunRecord, run_id)
                if run is None:
                    raise SearchRunNotFoundError(f"Поиск не найден: {run_id}")
            candidates = (
                session.execute(
                    select(BotCandidateRecord)
                    .where(BotCandidateRecord.run_id == run.id)
                    .order_by(
                        BotCandidateRecord.composite_score.desc(),
                        BotCandidateRecord.id.asc(),
                    )
                )
                .scalars()
                .all()
            )
            trials = (
                session.execute(
                    select(BotTrialRecord)
                    .where(BotTrialRecord.run_id == run.id)
                    .order_by(BotTrialRecord.composite_score.desc(), BotTrialRecord.id.asc())
                    .limit(60)
                )
                .scalars()
                .all()
            )
        return self._search_run_payload(run, candidates, trials)

    def get_search_run(self, run_id: str) -> dict[str, Any]:
        """Return a persisted Walk-Forward run: top candidates, IS/OOS, rejection reasons."""
        self._ensure_seeded()
        return self._load_search_run(run_id)

    def latest_search_run(self) -> dict[str, Any]:
        """Return the most recent Walk-Forward run (or ``has_data: False``)."""
        self._ensure_seeded()
        return self._load_search_run(None)

    # ------------------------------------------------------------------ trades
    # ------------------------------------------------------------------ trades

    def list_trades(
        self,
        bot_id: str,
        *,
        limit: int = 100,
        gated: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Return trades of the latest run for one bot (gated set by default)."""
        self._ensure_seeded()
        with self._session_factory() as session:
            if session.get(BotStateRecord, bot_id) is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")
            latest = (
                session.execute(
                    select(BotRunRecord)
                    .where(BotRunRecord.bot_id == bot_id)
                    .order_by(BotRunRecord.created_at.desc(), BotRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            if latest is None:
                return []
            want_gated = bool(latest.use_gates) if gated is None else bool(gated)
            rows = (
                session.execute(
                    select(BotTradeRecord)
                    .where(
                        BotTradeRecord.run_id == latest.id,
                        BotTradeRecord.is_gated == want_gated,
                    )
                    .order_by(BotTradeRecord.exit_ts.desc(), BotTradeRecord.id.desc())
                    .limit(max(1, min(int(limit), 500)))
                )
                .scalars()
                .all()
            )
        return [self._trade_payload(row) for row in rows]

    # ------------------------------------------------------------------ analytics

    def _empty_analytics(self) -> dict[str, Any]:
        return {
            "has_data": False,
            "group_id": None,
            "ticker": None,
            "timeframe": None,
            "created_at": None,
            "initial_capital_rub": "0.00",
            "total_net_pnl_rub": "0.00",
            "total_gross_pnl_rub": "0.00",
            "total_costs_rub": "0.00",
            "total_fees_rub": "0.00",
            "total_slippage_rub": "0.00",
            "cost_share_pct": None,
            "cost_flag": "OK",
            "combined_max_dd_pct": "0.00",
            "combined_max_dd_rub": "0.00",
            "combined_end_equity_rub": "0.00",
            "combined_equity_curve": [],
            "bots": [],
            "correlation": {"bot_ids": [], "bot_names": [], "dates": [], "matrix": []},
        }

    def get_analytics(self) -> dict[str, Any]:
        """Aggregate equity curves, drawdown, cost share, and cross-bot correlation."""
        self._ensure_seeded()
        with self._session_factory() as session:
            latest = (
                session.execute(
                    select(BotRunRecord)
                    .order_by(BotRunRecord.created_at.desc(), BotRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            if latest is None:
                return self._empty_analytics()
            runs = (
                session.execute(
                    select(BotRunRecord).where(BotRunRecord.group_id == latest.group_id)
                )
                .scalars()
                .all()
            )

        runs_by_bot = {run.bot_id: run for run in runs}
        ordered_runs = [runs_by_bot[s.id] for s in STRATEGIES if s.id in runs_by_bot]
        if not ordered_runs:
            return self._empty_analytics()

        bot_ids: list[str] = []
        bot_names: list[str] = []
        daily_series: list[dict[str, Decimal]] = []
        equity_series: list[dict[str, Decimal]] = []
        initial_by_bot: list[Decimal] = []
        bots_payload: list[dict[str, Any]] = []
        total_net = ZERO
        total_costs = ZERO
        total_gross = ZERO
        total_fees = ZERO
        total_slippage = ZERO
        all_dates: set[str] = set()

        for run in ordered_runs:
            try:
                gated = json.loads(run.gated_json)
            except ValueError:
                continue
            if not isinstance(gated, dict):
                continue
            bot_ids.append(run.bot_id)
            bot_names.append(STRATEGIES_BY_ID[run.bot_id].name_ru)
            raw_daily = gated.get("daily_pnl")
            daily_map: dict[str, Decimal] = {}
            if isinstance(raw_daily, dict):
                daily_map = {str(k): Decimal(str(v)) for k, v in raw_daily.items()}
            daily_series.append(daily_map)
            all_dates.update(daily_map.keys())
            raw_curve = gated.get("equity_curve")
            curve: list[Any] = raw_curve if isinstance(raw_curve, list) else []
            equity_map: dict[str, Decimal] = {}
            for point in curve:
                if isinstance(point, dict) and "date" in point and "equity_rub" in point:
                    equity_map[str(point["date"])] = Decimal(str(point["equity_rub"]))
            equity_series.append(equity_map)
            initial = Decimal(str(gated.get("initial_capital_rub", "0")))
            initial_by_bot.append(initial)
            net = Decimal(str(gated.get("net_pnl_rub", "0")))
            costs = Decimal(str(gated.get("total_costs_rub", "0")))
            gross = Decimal(str(gated.get("gross_pnl_rub", "0")))
            fees = Decimal(str(gated.get("fees_rub", gated.get("commission_rub", "0"))))
            slippage = Decimal(str(gated.get("slippage_rub", gated.get("slippage_cost_rub", "0"))))
            total_net += net
            total_costs += costs
            total_gross += gross
            total_fees += fees
            total_slippage += slippage
            fees_to_gross = gated.get("fees_to_gross_pct", gated.get("cost_share_pct"))
            bots_payload.append(
                {
                    "bot_id": run.bot_id,
                    "name_ru": STRATEGIES_BY_ID[run.bot_id].name_ru,
                    "ticker": run.ticker,
                    "timeframe": run.timeframe,
                    "run_id": run.id,
                    "initial_capital_rub": _fmt_dec(initial),
                    "net_pnl_rub": _fmt_dec(net),
                    "gross_pnl_rub": _fmt_dec(gross),
                    "expectancy_r": gated.get("expectancy_r"),
                    "win_rate_pct": gated.get("win_rate_pct"),
                    "max_dd_pct": gated.get("max_dd_pct"),
                    "cost_share_pct": gated.get("cost_share_pct"),
                    "fees_to_gross_pct": fees_to_gross,
                    "cost_dominated": bool(gated.get("cost_dominated", False)),
                    "cost_flag": gated.get("cost_flag", "OK"),
                    "total_costs_rub": _fmt_dec(costs),
                    "status": gated.get("status"),
                    "daily_pnl": {day: _fmt_dec(value) for day, value in daily_map.items()},
                    "equity_curve": curve,
                }
            )

        dates = sorted(all_dates)
        vectors: list[list[Decimal]] = [
            [series.get(day, ZERO) for day in dates] for series in daily_series
        ]
        matrix: list[list[Decimal | None]] = []
        for i in range(len(vectors)):
            row_corr: list[Decimal | None] = []
            for j in range(len(vectors)):
                if i == j:
                    row_corr.append(Decimal("1.00"))
                else:
                    row_corr.append(_pearson(vectors[i], vectors[j]))
            matrix.append(row_corr)

        combined_curve: list[dict[str, Any]] = []
        initial_total = sum(initial_by_bot, ZERO)
        running_peak = initial_total
        combined_max_dd = ZERO
        combined_max_dd_rub = ZERO
        last_equity = list(initial_by_bot)
        combined_end_equity = initial_total
        for day in dates:
            day_equity = ZERO
            for idx, equity_map in enumerate(equity_series):
                if day in equity_map:
                    last_equity[idx] = equity_map[day]
                day_equity += last_equity[idx]
            combined_end_equity = day_equity
            if day_equity > running_peak:
                running_peak = day_equity
            dd = (
                q2((day_equity - running_peak) / running_peak * Decimal("100"))
                if running_peak > ZERO
                else ZERO
            )
            if dd < ZERO and (-dd) > combined_max_dd:
                combined_max_dd = -dd
            dd_rub = q2(running_peak - day_equity)
            if dd_rub > combined_max_dd_rub:
                combined_max_dd_rub = dd_rub
            combined_curve.append(
                {
                    "date": day,
                    "equity_rub": _fmt_dec(q2(day_equity)),
                    "drawdown_pct": _fmt_dec(dd),
                }
            )

        cost_share_pct: str | None = None
        if total_gross != ZERO:
            cost_share_pct = _fmt_dec(q2(total_costs / abs(total_gross) * Decimal("100")))
        cost_flag = "OK"
        fees_pct = Decimal(cost_share_pct) if cost_share_pct is not None else ZERO
        cost_limit_pct = self._gate_config.cost_dominated_pct
        if (total_gross <= ZERO and total_net != ZERO) or fees_pct > cost_limit_pct:
            cost_flag = "COST_DOMINATED"

        return {
            "has_data": True,
            "group_id": latest.group_id,
            "ticker": latest.ticker,
            "timeframe": latest.timeframe,
            "created_at": latest.created_at.isoformat(),
            "initial_capital_rub": _fmt_dec(q2(initial_total)),
            "total_net_pnl_rub": _fmt_dec(q2(total_net)),
            "total_gross_pnl_rub": _fmt_dec(q2(total_gross)),
            "total_costs_rub": _fmt_dec(q2(total_costs)),
            "total_fees_rub": _fmt_dec(q2(total_fees)),
            "total_slippage_rub": _fmt_dec(q2(total_slippage)),
            "cost_share_pct": cost_share_pct,
            "cost_flag": cost_flag,
            "combined_max_dd_pct": _fmt_dec(q2(combined_max_dd)),
            "combined_max_dd_rub": _fmt_dec(q2(combined_max_dd_rub)),
            "combined_end_equity_rub": _fmt_dec(q2(combined_end_equity)),
            "combined_equity_curve": combined_curve,
            "bots": bots_payload,
            "correlation": {
                "bot_ids": bot_ids,
                "bot_names": bot_names,
                "dates": dates,
                "matrix": [
                    [_fmt_dec(value) if value is not None else None for value in row]
                    for row in matrix
                ],
            },
        }
