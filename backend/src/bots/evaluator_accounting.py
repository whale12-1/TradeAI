"""Accounting models, position state, cost/slippage math, and status helpers.

Extracted from :mod:`src.bots.evaluator` in Stage 18A for readability while preserving
100% backwards-compatible re-exports from ``src.bots.evaluator``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator

from src.bots.layers import ExitPolicy
from src.bots.strategies import (
    MSK_TZ,
    SESSION_BUCKETS,
    BarContext,
    BotStrategy,
    SessionBucket,
    SessionFilter,
    Signal,
    SignalDirection,
)
from src.domain.instruments import (
    FundingPreset,
    InstrumentSpec,
    get_instrument_spec,
    resolve_funding_preset_bps,
)
from src.domain.models import (
    HUNDRED,
    ZERO,
    DecimalModel,
    Timeframe,
    q2,
    q4,
)
from src.domain.risk_engine import parse_strict_decimal

ExitReason = Literal[
    "TP", "SL", "TIME_EXIT", "PARTIAL_TP", "STAGNATION", "EOD_FLAT", "STRATEGY_EXIT"
]
BotDecision = Literal["SHADOW_READY", "HOLD", "FROZEN"]
GateBlockReason = Literal["SPREAD_TO_ATR", "ACTIVE_NEWS_SHOCK", "LOW_ML_SCORE"]
CostFlag = Literal["OK", "COST_DOMINATED"]
ExecutionMode = Literal["market_next_open", "limit_pullback"]

_ONE = Decimal("1")
_TWO = Decimal("2")
_THREE = Decimal("3")
_MATH_PRECISION = 34
_TEN_THOUSAND = Decimal("10000")
_ATR_SLIPPAGE_SHARE = Decimal("0.10")
_P25 = Decimal("0.25")
_P50 = Decimal("0.50")
_P75 = Decimal("0.75")
_ATR_SLIPPAGE_TF_DIVISOR: dict[Timeframe, Decimal] = {
    Timeframe.H4: _TWO,
    Timeframe.D1: _THREE,
}


class GateConfig(DecimalModel):
    """No-Trade Gate thresholds plus decision thresholds for bot statuses."""

    max_spread_to_atr_ratio: Decimal = Decimal("0.35")
    base_spread_bps: Decimal = Decimal("4.00")
    thin_session_spread_mult: Decimal = Decimal("2.0")
    news_shock_window_minutes: int = Field(default=30, ge=1, le=240)
    min_ml_score: Decimal = Decimal("0.50")
    min_trades_for_shadow: int = Field(default=5, ge=1, le=1000)
    max_dd_pct_for_shadow: Decimal = Decimal("12.00")
    min_expectancy_r_for_shadow: Decimal = Decimal("0.05")
    hold_floor_expectancy_r: Decimal = Decimal("-0.05")
    cost_dominated_pct: Decimal = Decimal("80.00")

    @field_validator(
        "max_spread_to_atr_ratio",
        "base_spread_bps",
        "thin_session_spread_mult",
        "min_ml_score",
        "max_dd_pct_for_shadow",
        "min_expectancy_r_for_shadow",
        "hold_floor_expectancy_r",
        "cost_dominated_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("base_spread_bps", "thin_session_spread_mult", "cost_dominated_pct")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть больше нуля.")
        return value

    @field_validator("max_dd_pct_for_shadow")
    @classmethod
    def _validate_dd(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("max_dd_pct_for_shadow должен быть больше нуля.")
        return value


class ReplayConfig(DecimalModel):
    """Parameters of a single-strategy Triple-Barrier replay."""

    ticker: str = "SBER"
    timeframe: Timeframe = Timeframe.H1
    initial_capital_rub: Decimal = Decimal("1000000.00")
    risk_per_trade_pct: Decimal = Decimal("1.00")
    tp_atr_mult: Decimal = Decimal("3.0")
    sl_atr_mult: Decimal = Decimal("2.0")
    time_exit_bars: int = Field(default=16, ge=1, le=500)
    commission_pct: Decimal = Decimal("0.05")
    base_slippage_pct: Decimal = Decimal("0.02")
    lot_size: int = Field(default=1, ge=1, le=1_000_000)
    session_filter: SessionFilter = "all"
    allow_overnight: bool | None = None
    allow_short: bool | None = None
    execution_mode: ExecutionMode = "market_next_open"
    limit_offset_atr: Decimal = ZERO
    limit_ttl_bars: int = Field(default=1, ge=1, le=20)
    overnight_funding_bps_per_day: Decimal | None = None
    long_funding_bps_per_day: Decimal | None = None
    short_funding_bps_per_day: Decimal | None = None
    funding_preset: FundingPreset | None = None
    short_borrow_bps_per_day: Decimal | None = None
    fixed_rub_per_contract: Decimal | None = None
    fee_model: Literal["percent_notional", "fixed_rub_per_contract"] | None = None
    instrument_spec: InstrumentSpec | None = None
    # Stage 17A modular layers (optional, strictly backward-compatible)
    exit_policy: ExitPolicy | None = None
    dd_throttle_pct: Decimal | None = None
    dd_throttle_mult: Decimal = Decimal("0.50")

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
        "limit_offset_atr",
        "overnight_funding_bps_per_day",
        "long_funding_bps_per_day",
        "short_funding_bps_per_day",
        "short_borrow_bps_per_day",
        "fixed_rub_per_contract",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("initial_capital_rub", "tp_atr_mult", "sl_atr_mult", "risk_per_trade_pct")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть больше нуля.")
        return value

    @field_validator("commission_pct", "base_slippage_pct")
    @classmethod
    def _validate_costs(cls, value: Decimal, info: object) -> Decimal:
        if value < ZERO or value >= HUNDRED:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть в [0, 100).")
        return value

    @field_validator(
        "limit_offset_atr",
        "overnight_funding_bps_per_day",
        "short_borrow_bps_per_day",
        "fixed_rub_per_contract",
    )
    @classmethod
    def _validate_optional_non_negative(cls, value: Decimal | None, info: object) -> Decimal | None:
        if value is not None and value < ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} не может быть отрицательным.")
        return value

    def effective_allow_overnight(self) -> bool:
        """Default overnight carrying to ``True`` for swing horizons (``4h`` / ``1d``)."""
        if self.allow_overnight is not None:
            return self.allow_overnight
        return self.timeframe in (Timeframe.H4, Timeframe.D1)

    def effective_allow_short(self, spec: InstrumentSpec | None = None) -> bool:
        """Default shorting to the instrument's ``short_allowed`` capability.

        * FORTS perpetuals allow shorts by default (``True``).
        * MOEX TQBR equities default to ``long_only`` (``False``) unless explicitly
          enabled via ``allow_short=True`` (which then charges ``short_borrow_bps_per_day``).
        """
        if self.allow_short is not None:
            return self.allow_short
        resolved = spec if spec is not None else self.resolved_spec()
        return resolved.short_allowed

    def effective_directional_funding_bps(
        self,
        spec: InstrumentSpec | None = None,
    ) -> tuple[Decimal | None, Decimal | None]:
        """Resolve ``(long_bps, short_bps)`` honoring explicit fields over ``funding_preset``."""
        long_bps = self.long_funding_bps_per_day
        short_bps = self.short_funding_bps_per_day
        if self.funding_preset is not None:
            preset_long, preset_short = resolve_funding_preset_bps(self.funding_preset, spec)
            if long_bps is None:
                long_bps = preset_long
            if short_bps is None:
                short_bps = preset_short
        return long_bps, short_bps

    def resolved_spec(self) -> InstrumentSpec:
        """Return the active :class:`InstrumentSpec` honoring explicit ReplayConfig overrides."""
        if self.instrument_spec is not None:
            long_bps, short_bps = self.effective_directional_funding_bps(self.instrument_spec)
            updates: dict[str, object] = {}
            if self.fee_model is not None:
                updates["fee_model"] = self.fee_model
            if self.fixed_rub_per_contract is not None:
                updates["fixed_rub_per_contract"] = self.fixed_rub_per_contract
            if self.overnight_funding_bps_per_day is not None:
                updates["overnight_funding_bps_per_day"] = self.overnight_funding_bps_per_day
            if long_bps is not None:
                updates["long_funding_bps_per_day"] = long_bps
            if short_bps is not None:
                updates["short_funding_bps_per_day"] = short_bps
            if self.short_borrow_bps_per_day is not None:
                updates["short_borrow_bps_per_day"] = self.short_borrow_bps_per_day
            return (
                self.instrument_spec.model_copy(update=updates) if updates else self.instrument_spec
            )
        base_spec = get_instrument_spec(
            self.ticker,
            lot_size_override=(self.lot_size if "lot_size" in self.model_fields_set else None),
            commission_pct_override=(
                self.commission_pct if "commission_pct" in self.model_fields_set else None
            ),
            fee_model_override=self.fee_model,
            fixed_rub_per_contract_override=self.fixed_rub_per_contract,
            overnight_funding_bps_override=self.overnight_funding_bps_per_day,
            short_borrow_bps_override=self.short_borrow_bps_per_day,
        )
        long_bps, short_bps = self.effective_directional_funding_bps(base_spec)
        if long_bps is not None or short_bps is not None:
            spec_updates: dict[str, object] = {}
            if long_bps is not None:
                spec_updates["long_funding_bps_per_day"] = long_bps
            if short_bps is not None:
                spec_updates["short_funding_bps_per_day"] = short_bps
            return base_spec.model_copy(update=spec_updates)
        return base_spec


class SignalFunnel(DecimalModel):
    """Stage 11.2 signal funnel: why a strategy emitted few or zero executed trades."""

    raw_signals_count: int = 0
    blocked_by_session: int = 0
    blocked_by_spread_atr: int = 0
    blocked_by_news_shock: int = 0
    blocked_by_ml_gate: int = 0
    blocked_by_risk_or_cooldown: int = 0
    executed_trades_count: int = 0

    def plus(self, other: SignalFunnel) -> SignalFunnel:
        """Return the element-wise sum of two funnels (used to pool folds)."""
        return SignalFunnel(
            raw_signals_count=self.raw_signals_count + other.raw_signals_count,
            blocked_by_session=self.blocked_by_session + other.blocked_by_session,
            blocked_by_spread_atr=self.blocked_by_spread_atr + other.blocked_by_spread_atr,
            blocked_by_news_shock=self.blocked_by_news_shock + other.blocked_by_news_shock,
            blocked_by_ml_gate=self.blocked_by_ml_gate + other.blocked_by_ml_gate,
            blocked_by_risk_or_cooldown=(
                self.blocked_by_risk_or_cooldown + other.blocked_by_risk_or_cooldown
            ),
            executed_trades_count=self.executed_trades_count + other.executed_trades_count,
        )

    @property
    def blocked_total(self) -> int:
        """Total signals rejected by any gate, session or risk check."""
        return (
            self.blocked_by_session
            + self.blocked_by_spread_atr
            + self.blocked_by_news_shock
            + self.blocked_by_ml_gate
            + self.blocked_by_risk_or_cooldown
        )


class TradeSim(DecimalModel):
    """Closed round-trip produced by the Triple-Barrier engine (strict Decimal)."""

    entry_ts: str
    exit_ts: str
    direction: SignalDirection
    entry_price: Decimal
    exit_price: Decimal
    lots: int
    quantity: int
    exit_reason: ExitReason
    pnl_gross_rub: Decimal
    pnl_rub: Decimal
    pnl_r: Decimal
    commission_rub: Decimal
    slippage_cost_rub: Decimal
    funding_cost_rub: Decimal = ZERO
    funding_debit_rub: Decimal = ZERO
    funding_credit_rub: Decimal = ZERO
    total_costs_rub: Decimal
    session: SessionBucket
    tp_price: Decimal
    sl_price: Decimal
    bars_held: int
    entry_reason: str
    risk_rub: Decimal = ZERO
    mae_r: Decimal | None = None
    mfe_r: Decimal | None = None


class EquityPoint(DecimalModel):
    """End-of-day equity snapshot with underwater drawdown (``<= 0``)."""

    date: str
    equity_rub: Decimal
    drawdown_pct: Decimal


class SessionStats(DecimalModel):
    """Per-session (MSK) aggregated trade statistics."""

    trades_count: int = 0
    wins_count: int = 0
    win_rate_pct: Decimal | None = None
    net_pnl_rub: Decimal = ZERO
    expectancy_r: Decimal | None = None


class StrategyReplayResult(DecimalModel):
    """Complete Triple-Barrier report for one strategy in one mode (raw or gated)."""

    strategy_id: str
    strategy_name_ru: str
    ticker: str
    timeframe: Timeframe
    gated: bool
    use_news_gate: bool = False
    use_ml_gate: bool = False
    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    trades_count: int
    wins_count: int
    win_rate_pct: Decimal | None = None
    expectancy_r: Decimal | None = None
    net_pnl_rub: Decimal = ZERO
    gross_pnl_rub: Decimal = ZERO
    commission_rub: Decimal = ZERO
    slippage_cost_rub: Decimal = ZERO
    funding_rub: Decimal = ZERO
    funding_debit_rub: Decimal = ZERO
    funding_credit_rub: Decimal = ZERO
    total_costs_rub: Decimal = ZERO
    fees_rub: Decimal = ZERO
    slippage_rub: Decimal = ZERO
    fees_to_gross_pct: Decimal | None = None
    cost_share_pct: Decimal | None = None
    cost_dominated: bool = False
    cost_flag: CostFlag = "OK"
    max_dd_pct: Decimal = ZERO
    max_dd_rub: Decimal = ZERO
    days_traded: int = 0
    distinct_trading_days: int = 0
    avg_bars_held: Decimal | None = None
    blocked_signals: int = 0
    blocked_reasons: dict[str, int] = Field(default_factory=dict)
    # Stage 11.2 signal funnel (why a strategy produced 0 executed trades).
    raw_signals_count: int = 0
    blocked_by_session: int = 0
    blocked_by_spread_atr: int = 0
    blocked_by_news_shock: int = 0
    blocked_by_ml_gate: int = 0
    blocked_by_risk_or_cooldown: int = 0
    executed_trades_count: int = 0
    # Stage 11.2 trade-distribution & excursion diagnostics.
    median_r: Decimal | None = None
    p25_r: Decimal | None = None
    p75_r: Decimal | None = None
    max_consecutive_losses: int = 0
    max_consecutive_wins: int = 0
    avg_mae_r: Decimal | None = None
    avg_mfe_r: Decimal | None = None
    # Stage 11.2 2× cost stress test (fees × 2, slippage × 2, funding/borrow × 2).
    stress_2x_net_pnl_rub: Decimal = ZERO
    stress_2x_expectancy_r: Decimal | None = None
    # Statistical outlier diagnostics (strict Decimal).
    net_pnl_ex_top1_rub: Decimal = ZERO
    top1_trade_share_pct: Decimal | None = None
    outlier_dependent: bool = False
    unfilled_limit_orders: int = 0
    asset_class: str = "moex_equity"
    fee_model: str = "percent_notional"
    allow_overnight: bool = False
    session_breakdown: dict[str, SessionStats] = Field(default_factory=dict)
    daily_pnl: dict[str, Decimal] = Field(default_factory=dict)
    equity_curve: list[EquityPoint] = Field(default_factory=list)
    trades: list[TradeSim] = Field(default_factory=list)
    status: BotDecision = "HOLD"
    status_reason_ru: str = ""

    def funnel(self) -> SignalFunnel:
        """Return the flat funnel counters as a :class:`SignalFunnel` payload."""
        return SignalFunnel(
            raw_signals_count=self.raw_signals_count,
            blocked_by_session=self.blocked_by_session,
            blocked_by_spread_atr=self.blocked_by_spread_atr,
            blocked_by_news_shock=self.blocked_by_news_shock,
            blocked_by_ml_gate=self.blocked_by_ml_gate,
            blocked_by_risk_or_cooldown=self.blocked_by_risk_or_cooldown,
            executed_trades_count=self.executed_trades_count,
        )


class GatedRawDelta(DecimalModel):
    """Difference ``gated − raw`` (positive = gates improved the strategy)."""

    net_pnl_rub: Decimal = ZERO
    expectancy_r: Decimal | None = None
    trades_count: int = 0
    win_rate_pct: Decimal | None = None
    max_dd_pct: Decimal = ZERO
    cost_share_pct: Decimal | None = None


class ReplayOutcome(DecimalModel):
    """Raw vs gated comparison with final bot decision for one strategy."""

    strategy_id: str
    strategy_name_ru: str
    description_ru: str
    ticker: str
    timeframe: Timeframe
    bars_count: int
    start_ts: str | None = None
    end_ts: str | None = None
    raw: StrategyReplayResult
    gated: StrategyReplayResult
    delta: GatedRawDelta
    status: BotDecision
    status_reason_ru: str


@dataclass(slots=True)
class _OpenPosition:
    direction: SignalDirection
    entry_ts: datetime
    entry_idx: int
    entry_price: Decimal
    cash_before_entry: Decimal
    qty: int
    lots: int
    tp_price: Decimal
    sl_price: Decimal
    risk_rub: Decimal
    entry_comm: Decimal
    entry_slip_cost: Decimal
    session: SessionBucket
    reason: str
    risk_per_unit: Decimal = ZERO
    unit_mult: Decimal = _ONE
    funding_debit_rub: Decimal = ZERO
    funding_credit_rub: Decimal = ZERO
    last_msk_date: str = ""
    min_price: Decimal = ZERO
    max_price: Decimal = ZERO
    ticker: str = ""
    initial_margin_rub: Decimal | None = None
    is_futures: bool = False
    spec: InstrumentSpec | None = None
    slip_rate_series: list[Decimal] | None = None
    last_close: Decimal = ZERO
    # Stage 17A smart exit state
    atr_at_entry: Decimal = ZERO
    partial_tp_taken: bool = False
    entry_msk_date: str = ""
    signal_score: Decimal = ZERO
    is_intraday_fee_mode: bool = False
    stagnation_bars_override: int | None = None
    # Stage 17E roll-aware continuous futures state
    realized_roll_pnl: Decimal = ZERO
    roll_count: int = 0
    roll_costs_rub: Decimal = ZERO

    @property
    def funding_cost_rub(self) -> Decimal:
        """Signed net funding cost (``debit - credit``; positive = paid, negative = received)."""
        return q2(self.funding_debit_rub - self.funding_credit_rub)


@dataclass(slots=True)
class _PendingEntry:
    signal: Signal
    signal_ctx: BarContext
    remaining_ttl: int
    limit_px: Decimal | None = None
    risk_multiplier: Decimal = _ONE


def _quantile(values: Sequence[Decimal], q: Decimal) -> Decimal | None:
    """Linear-interpolated Decimal quantile; ``None`` for an empty sample."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return q4(ordered[0])
    pos = q * Decimal(len(ordered) - 1)
    lower = int(pos.to_integral_value(rounding=ROUND_FLOOR))
    upper = min(lower + 1, len(ordered) - 1)
    frac = pos - Decimal(lower)
    return q4(ordered[lower] + (ordered[upper] - ordered[lower]) * frac)


def _streak_stats(trades: Sequence[TradeSim]) -> tuple[int, int]:
    """Return ``(max_consecutive_losses, max_consecutive_wins)`` in trade order."""
    max_losses = 0
    max_wins = 0
    run_losses = 0
    run_wins = 0
    for trade in trades:
        if trade.pnl_rub > ZERO:
            run_wins += 1
            run_losses = 0
            if run_wins > max_wins:
                max_wins = run_wins
        else:
            run_losses += 1
            run_wins = 0
            if run_losses > max_losses:
                max_losses = run_losses
    return max_losses, max_wins


def _mean_or_none(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    return q4(sum(values, ZERO) / Decimal(len(values)))


def _trade_msk_date(ts: str) -> str | None:
    """Convert an ISO timestamp of a trade leg into its MSK calendar date."""
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=MSK_TZ)
    return parsed.astimezone(MSK_TZ).date().isoformat()


def _estimate_spread_bps(ctx: BarContext, gate_config: GateConfig) -> Decimal:
    """Spread assumption in bps: base spread, doubled in thin morning/evening sessions."""
    base = gate_config.base_spread_bps
    if ctx.session in ("morning", "evening"):
        base = base * gate_config.thin_session_spread_mult
    return q4(base)


def _dynamic_slippage_rate(
    ctx: BarContext,
    config: ReplayConfig,
    spread_bps: Decimal,
) -> Decimal:
    """Dynamic slippage fraction: base + half-spread + 10% of 1h-normalized ATR%.

    For swing bars (``4h`` / ``1d``), raw bar ATR scales as ``sqrt(T)`` relative to
    intraday bars; dividing by ``2`` (``4h``) and ``3`` (``1d``) prevents penalizing
    swing entries at bar open with 4×–6× overstated market-impact slippage.
    """
    half_spread = spread_bps / _TWO / _TEN_THOUSAND
    vol_component = ZERO
    if ctx.atr is not None and ctx.bar.close > ZERO:
        atr_pct = ctx.atr / ctx.bar.close * HUNDRED
        tf_divisor = _ATR_SLIPPAGE_TF_DIVISOR.get(config.timeframe, _ONE)
        vol_component = (atr_pct / HUNDRED * _ATR_SLIPPAGE_SHARE) / tf_divisor
    return config.base_slippage_pct / HUNDRED + half_spread + vol_component


def _gate_block_reason(
    ctx: BarContext,
    gate_config: GateConfig,
    spread_bps: Decimal,
    news_shock_resolver: Callable[[datetime], bool] | None,
    ml_score_provider: Callable[[BarContext], Decimal | None] | None,
) -> GateBlockReason | None:
    """Return the first No-Trade Gate that blocks a signal, or ``None``."""
    if ctx.atr is not None and ctx.atr > ZERO and ctx.bar.close > ZERO:
        atr_bps = ctx.atr / ctx.bar.close * _TEN_THOUSAND
        if atr_bps > ZERO and (spread_bps / atr_bps) > gate_config.max_spread_to_atr_ratio:
            return "SPREAD_TO_ATR"
    if news_shock_resolver is not None:
        try:
            if news_shock_resolver(ctx.ts):
                return "ACTIVE_NEWS_SHOCK"
        except Exception:  # noqa: BLE001 - resolver failure must never enable trading
            return "ACTIVE_NEWS_SHOCK"
    if ml_score_provider is not None:
        try:
            score = ml_score_provider(ctx)
        except Exception:  # noqa: BLE001 - scorer failure blocks the signal conservatively
            score = None
        if score is not None and score < gate_config.min_ml_score:
            return "LOW_ML_SCORE"
    return None


def decide_status(
    *,
    trades_count: int,
    expectancy_r: Decimal | None,
    max_dd_pct: Decimal,
    gate_config: GateConfig,
    cost_dominated: bool = False,
    fees_to_gross_pct: Decimal | None = None,
) -> tuple[BotDecision, str]:
    """Classify a strategy into ``SHADOW_READY`` / ``HOLD`` / ``FROZEN``.

    ``cost_dominated`` (Stage 11) freezes the strategy before any promotion:
    trading a configuration whose costs eat the whole gross edge is never a
    «плюс, который просто пока не виден».
    """
    if trades_count < gate_config.min_trades_for_shadow:
        return (
            "HOLD",
            f"Мало сделок для решения: {trades_count} < {gate_config.min_trades_for_shadow}.",
        )
    if max_dd_pct > gate_config.max_dd_pct_for_shadow:
        return (
            "FROZEN",
            f"Просадка {max_dd_pct}% превышает лимит {gate_config.max_dd_pct_for_shadow}%.",
        )
    if cost_dominated:
        pct = format(fees_to_gross_pct, "f") if fees_to_gross_pct is not None else "—"
        return (
            "FROZEN",
            f"COST_DOMINATED: издержки {pct}% валового результата "
            f"(порог {gate_config.cost_dominated_pct}%) — тариф/ТФ душит стратегию.",
        )
    if expectancy_r is None:
        return "HOLD", "Матожидание не рассчитано."
    if expectancy_r >= gate_config.min_expectancy_r_for_shadow:
        return (
            "SHADOW_READY",
            f"Expectancy {expectancy_r}R ≥ {gate_config.min_expectancy_r_for_shadow}R "
            f"при Max DD {max_dd_pct}%.",
        )
    if expectancy_r >= gate_config.hold_floor_expectancy_r:
        return "HOLD", f"Expectancy {expectancy_r}R в серой зоне — наблюдение."
    return "FROZEN", f"Отрицательное Expectancy {expectancy_r}R — заморозка."


def _empty_result(
    strategy: BotStrategy,
    config: ReplayConfig,
    gate_config: GateConfig,
    *,
    use_gates: bool,
    use_news_gate: bool,
    use_ml_gate: bool,
    reason: str,
) -> StrategyReplayResult:
    status, status_reason = decide_status(
        trades_count=0,
        expectancy_r=None,
        max_dd_pct=ZERO,
        gate_config=gate_config,
    )
    return StrategyReplayResult(
        strategy_id=strategy.id,
        strategy_name_ru=strategy.name_ru,
        ticker=config.ticker,
        timeframe=config.timeframe,
        gated=use_gates,
        use_news_gate=use_news_gate,
        use_ml_gate=use_ml_gate,
        initial_capital_rub=q2(config.initial_capital_rub),
        final_equity_rub=q2(config.initial_capital_rub),
        trades_count=0,
        wins_count=0,
        session_breakdown={bucket: SessionStats() for bucket in SESSION_BUCKETS},
        status=status,
        status_reason_ru=status_reason or reason,
    )


def _build_session_breakdown(trades: list[TradeSim]) -> dict[str, SessionStats]:
    breakdown: dict[str, SessionStats] = {}
    for bucket in SESSION_BUCKETS:
        bucket_trades = [t for t in trades if t.session == bucket]
        count = len(bucket_trades)
        wins = sum(1 for t in bucket_trades if t.pnl_rub > ZERO)
        net = q2(sum((t.pnl_rub for t in bucket_trades), ZERO))
        expectancy: Decimal | None = None
        win_rate: Decimal | None = None
        if count > 0:
            expectation_sum = sum((t.pnl_r for t in bucket_trades), ZERO)
            expectancy = q4(expectation_sum / Decimal(count))
            win_rate = q2(Decimal(wins) / Decimal(count) * HUNDRED)
        breakdown[bucket] = SessionStats(
            trades_count=count,
            wins_count=wins,
            win_rate_pct=win_rate,
            net_pnl_rub=net,
            expectancy_r=expectancy,
        )
    return breakdown


def _optional_delta(gated: Decimal | None, raw: Decimal | None) -> Decimal | None:
    if gated is None or raw is None:
        return None
    return q2(gated - raw)


def _build_delta(raw: StrategyReplayResult, gated: StrategyReplayResult) -> GatedRawDelta:
    expectancy_delta: Decimal | None = None
    if gated.expectancy_r is not None and raw.expectancy_r is not None:
        expectancy_delta = q4(gated.expectancy_r - raw.expectancy_r)
    return GatedRawDelta(
        net_pnl_rub=q2(gated.net_pnl_rub - raw.net_pnl_rub),
        expectancy_r=expectancy_delta,
        trades_count=gated.trades_count - raw.trades_count,
        win_rate_pct=_optional_delta(gated.win_rate_pct, raw.win_rate_pct),
        max_dd_pct=q2(gated.max_dd_pct - raw.max_dd_pct),
        cost_share_pct=_optional_delta(gated.cost_share_pct, raw.cost_share_pct),
    )


_ANNUALIZATION_DAYS = Decimal("252")


def stress_2x_trade_net(trade: TradeSim) -> Decimal:
    """Stress 2× net P&L: doubles ONLY negative cost legs; positive carry is NEVER doubled."""
    neg_costs = q2(trade.commission_rub + trade.slippage_cost_rub + trade.funding_debit_rub)
    return q2(trade.pnl_gross_rub - _TWO * neg_costs + trade.funding_credit_rub)


def compute_daily_equity_stats(
    daily_returns: Sequence[Decimal],
) -> tuple[Decimal | None, Decimal | None]:
    """Return ``(annualized_daily_sharpe, daily_t_stat)`` in pure Decimal from daily returns."""
    n = len(daily_returns)
    if n < 2:
        return None, None
    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PRECISION
        n_dec = Decimal(n)
        mean_r = sum(daily_returns, ZERO) / n_dec
        var = sum(((r - mean_r) * (r - mean_r) for r in daily_returns), ZERO) / Decimal(n - 1)
        if var <= ZERO:
            return None, None
        std_r = var.sqrt()
        if std_r <= ZERO:
            return None, None
        sharpe = q4((mean_r / std_r) * _ANNUALIZATION_DAYS.sqrt())
        t_stat = q4(mean_r / (std_r / n_dec.sqrt()))
        return sharpe, t_stat


def compute_avg_pairwise_corr(
    ticker_daily_returns: dict[str, dict[str, Decimal]],
) -> Decimal | None:
    """Mean pairwise Pearson correlation of daily underlying returns across basket tickers."""
    tickers = sorted(ticker_daily_returns)
    if len(tickers) < 2:
        return None
    corrs: list[Decimal] = []
    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PRECISION
        for i in range(len(tickers)):
            r_a = ticker_daily_returns[tickers[i]]
            for j in range(i + 1, len(tickers)):
                r_b = ticker_daily_returns[tickers[j]]
                common = sorted(set(r_a) & set(r_b))
                if len(common) < 3:
                    continue
                xs = [r_a[d] for d in common]
                ys = [r_b[d] for d in common]
                n_dec = Decimal(len(common))
                mx = sum(xs, ZERO) / n_dec
                my = sum(ys, ZERO) / n_dec
                cov = sum(((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)), ZERO)
                vx = sum(((x - mx) * (x - mx) for x in xs), ZERO)
                vy = sum(((y - my) * (y - my) for y in ys), ZERO)
                if vx <= ZERO or vy <= ZERO:
                    continue
                corr = cov / (vx * vy).sqrt()
                # Clamp tiny rounding overshoot into [-1, 1].
                if corr > _ONE:
                    corr = _ONE
                elif corr < -_ONE:
                    corr = -_ONE
                corrs.append(corr)
    if not corrs:
        return None
    return q4(sum(corrs, ZERO) / Decimal(len(corrs)))
