"""Stage 10/11 Triple-Barrier evaluator with honest costs, No-Trade gates, and sessions.

Every number is computed with :class:`decimal.Decimal`. The evaluator runs the same
:class:`~src.bots.strategies.BarContext` stream twice (``raw`` without gates and
``gated`` with the No-Trade Gate) so the tournament can show the ``Gated − Raw``
delta honestly.

Stage 11 accounting contract (``Decimal``, exact identities):

* ``gross_pnl_rub`` — P&L **before** commissions and slippage;
* ``fees_rub`` / ``slippage_rub`` — broker commission and adverse slippage;
* ``net_pnl_rub`` — realised equity change ``gross_pnl_rub − fees_rub − slippage_rub``;
* ``fees_to_gross_pct`` — ``total_costs / |gross| * 100`` and the ``COST_DOMINATED``
  flag when costs eat more than ``cost_dominated_pct`` (80% by default) of gross or
  when the gross result is not positive;
* ``max_dd_pct`` / ``max_dd_rub`` — true peak-to-trough drawdown of the single
  per-bar mark-to-market equity curve (same curve that feeds ``equity_curve``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import TYPE_CHECKING, Literal

from pydantic import Field, field_validator

from src.bots.layers import (
    CrossSectionalAllocator,
    DrawdownThrottle,
    ExitPolicy,
    RankedCandidate,
    compute_edge_to_cost_ratio,
    is_at_or_after_eod_msk,
)
from src.bots.strategies import (
    MSK_TZ,
    SESSION_BUCKETS,
    BarContext,
    BotStrategy,
    SessionBucket,
    SessionFilter,
    Signal,
    SignalDirection,
    build_bar_contexts,
    session_allowed,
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
    Candle,
    DecimalModel,
    Timeframe,
    q2,
    q4,
)
from src.domain.risk_engine import parse_strict_decimal

if TYPE_CHECKING:
    from src.market_data.continuous_futures import ContinuousBar, ContinuousSeriesBundle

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


def _run_with_contexts(
    contexts: list[BarContext],
    strategy: BotStrategy,
    config: ReplayConfig,
    gate_config: GateConfig,
    *,
    use_gates: bool,
    news_shock_resolver: Callable[[datetime], bool] | None,
    ml_score_provider: Callable[[BarContext], Decimal | None] | None,
) -> StrategyReplayResult:
    use_news_gate = use_gates and news_shock_resolver is not None
    use_ml_gate = use_gates and ml_score_provider is not None
    if len(contexts) < 2:
        return _empty_result(
            strategy,
            config,
            gate_config,
            use_gates=use_gates,
            use_news_gate=use_news_gate,
            use_ml_gate=use_ml_gate,
            reason="Недостаточно баров для реплея.",
        )

    n = len(contexts)
    spec = config.resolved_spec()
    allow_overnight = config.effective_allow_overnight()
    allow_short = config.effective_allow_short(spec)
    lot_unit_mult = spec.unit_multiplier
    is_futures = spec.asset_class in ("forts_futures", "neo_perp")
    price_step = spec.price_step
    short_borrow_bps_per_day = spec.short_borrow_bps_per_day
    planned_risk_rub = config.initial_capital_rub * config.risk_per_trade_pct / HUNDRED

    spread_bps_series = [_estimate_spread_bps(ctx, gate_config) for ctx in contexts]
    slip_rate_series = [
        _dynamic_slippage_rate(ctx, config, spread_bps_series[i]) for i, ctx in enumerate(contexts)
    ]

    cash = q2(config.initial_capital_rub)
    peak_equity = cash
    max_dd_pct = ZERO
    max_dd_rub = ZERO
    pos: _OpenPosition | None = None
    pending: _PendingEntry | None = None
    trades: list[TradeSim] = []
    trade_days: set[str] = set()
    distinct_days: set[str] = set()
    blocked_signals = 0
    blocked_reasons: dict[str, int] = {}
    raw_signals_count = 0
    blocked_by_session = 0
    blocked_by_spread_atr = 0
    blocked_by_news_shock = 0
    blocked_by_ml_gate = 0
    blocked_by_risk_or_cooldown = 0
    unfilled_limit_orders = 0
    daily_equity: dict[str, Decimal] = {}

    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PRECISION
        for idx, ctx in enumerate(contexts):
            bar = ctx.bar
            cur_msk_date = ctx.ts.astimezone(MSK_TZ).date()
            cur_msk_day = cur_msk_date.isoformat()
            intrabar_limit_fill = False

            # 0. Charge/credit directional overnight funding, bond coupon carry & short-borrow.
            if (
                pos is not None
                and allow_overnight
                and pos.last_msk_date
                and pos.last_msk_date != cur_msk_day
            ):
                prev_date = datetime.fromisoformat(pos.last_msk_date).date()
                days_elapsed = max(1, (cur_msk_date - prev_date).days)
                if spec.is_bond and pos.direction == "LONG":
                    coupon_carry = spec.daily_coupon_rub(pos.qty, days_elapsed)
                    if coupon_carry > ZERO:
                        pos.funding_credit_rub = q2(pos.funding_credit_rub + coupon_carry)
                else:
                    daily_carry_bps = spec.effective_funding_bps_per_day(pos.direction)
                    if not is_futures and pos.direction == "SHORT":
                        daily_carry_bps = daily_carry_bps + short_borrow_bps_per_day
                    if daily_carry_bps != ZERO:
                        ref_notional = q2(bar.open * pos.unit_mult)
                        day_funding = q2(
                            ref_notional * (daily_carry_bps / _TEN_THOUSAND) * Decimal(days_elapsed)
                        )
                        if day_funding >= ZERO:
                            pos.funding_debit_rub = q2(pos.funding_debit_rub + day_funding)
                        else:
                            pos.funding_credit_rub = q2(pos.funding_credit_rub + (-day_funding))
                pos.last_msk_date = cur_msk_day

            # 1. Execute the pending entry (signal from a strictly earlier closed bar).
            if pending is not None and pos is None:
                signal_ctx = pending.signal_ctx
                pending_signal = pending.signal
                atr = signal_ctx.atr
                same_session_day = signal_ctx.ts.astimezone(MSK_TZ).date() == cur_msk_date
                day_ok = allow_overnight or same_session_day
                opened = False
                keep_pending = False
                if atr is not None and atr > ZERO and bar.open > ZERO and day_ok:
                    entry_price: Decimal | None = None
                    entry_ref: Decimal = bar.open
                    if config.execution_mode == "limit_pullback":
                        # Conservative limit fill: price must strictly cross THROUGH limit
                        # by at least 1 price_step, never on bare touch. Gap-through fills
                        # at bar.open (no fantasy prices).
                        limit_px = pending.limit_px
                        if limit_px is not None and limit_px > ZERO:
                            if pending_signal.direction == "LONG":
                                if bar.low <= (limit_px - price_step):
                                    entry_ref = min(bar.open, limit_px)
                                    entry_price = q4(entry_ref)
                                    intrabar_limit_fill = bar.open > limit_px
                            elif bar.high >= (limit_px + price_step):
                                entry_ref = max(bar.open, limit_px)
                                entry_price = q4(entry_ref)
                                intrabar_limit_fill = bar.open < limit_px
                        if entry_price is None:
                            pending.remaining_ttl -= 1
                            if pending.remaining_ttl > 0:
                                keep_pending = True
                            else:
                                unfilled_limit_orders += 1
                    else:
                        slip = slip_rate_series[idx]
                        if pending_signal.direction == "LONG":
                            entry_price = q4(bar.open * (_ONE + slip))
                        else:
                            entry_price = q4(bar.open * (_ONE - slip))

                    sl_dist = q4(config.sl_atr_mult * atr)
                    tp_dist = q4(config.tp_atr_mult * atr)
                    if (
                        entry_price is not None
                        and sl_dist > ZERO
                        and tp_dist > ZERO
                        and entry_price > ZERO
                    ):
                        eff_risk_mult = (
                            pending.risk_multiplier if pending.risk_multiplier > ZERO else ZERO
                        )
                        risk_per_lot = sl_dist * lot_unit_mult
                        lots_by_risk = int(
                            (planned_risk_rub * eff_risk_mult / risk_per_lot).to_integral_value(
                                rounding=ROUND_FLOOR
                            )
                        )
                        # Notional is capped by available equity in both directions so
                        # positions can never exceed the account (no hidden leverage).
                        if spec.fee_model == "fixed_rub_per_contract":
                            unit_cost = entry_price * lot_unit_mult + spec.fixed_rub_per_contract
                        else:
                            unit_cost = (
                                entry_price * lot_unit_mult * (_ONE + spec.commission_pct / HUNDRED)
                            )
                        lots_by_cash = (
                            int((cash / unit_cost).to_integral_value(rounding=ROUND_FLOOR))
                            if unit_cost > ZERO
                            else 0
                        )
                        lots = min(lots_by_risk, lots_by_cash)
                        if lots > 0:
                            qty = lots * spec.lot_size
                            unit_mult = Decimal(lots) * lot_unit_mult
                            entry_notional = q2(entry_price * unit_mult)
                            entry_comm = spec.leg_commission_rub(entry_notional, lots)
                            cash_before_entry = cash
                            if pending_signal.direction == "LONG":
                                tp_price = q4(entry_price + tp_dist)
                                sl_price = q4(entry_price - sl_dist)
                                if not is_futures:
                                    cash = q2(cash - entry_notional - entry_comm)
                                else:
                                    cash = q2(cash - entry_comm)
                            else:
                                tp_price = q4(entry_price - tp_dist)
                                sl_price = q4(entry_price + sl_dist)
                                if not is_futures:
                                    cash = q2(cash + entry_notional - entry_comm)
                                else:
                                    cash = q2(cash - entry_comm)
                            entry_slip_cost = q2(abs(entry_price - entry_ref) * unit_mult)
                            pos = _OpenPosition(
                                direction=pending_signal.direction,
                                entry_ts=signal_ctx.ts,
                                entry_idx=idx,
                                entry_price=entry_price,
                                cash_before_entry=cash_before_entry,
                                qty=qty,
                                lots=lots,
                                tp_price=tp_price,
                                sl_price=sl_price,
                                risk_rub=q2(sl_dist * unit_mult),
                                entry_comm=entry_comm,
                                entry_slip_cost=entry_slip_cost,
                                session=ctx.session,
                                reason=pending_signal.reason,
                                risk_per_unit=sl_dist,
                                unit_mult=unit_mult,
                                funding_debit_rub=ZERO,
                                funding_credit_rub=ZERO,
                                last_msk_date=cur_msk_day,
                                min_price=bar.low,
                                max_price=bar.high,
                            )
                            opened = True
                elif config.execution_mode == "limit_pullback":
                    unfilled_limit_orders += 1
                if not opened and not keep_pending:
                    # Signal passed gates but risk sizing / limit fill / next-day / ATR blocked.
                    blocked_by_risk_or_cooldown += 1
                if not keep_pending:
                    pending = None

            # 2. Manage the open position: Triple-Barrier with SL priority on same bar.
            if pos is not None:
                if bar.low < pos.min_price:
                    pos.min_price = bar.low
                if bar.high > pos.max_price:
                    pos.max_price = bar.high
                exit_reason: ExitReason | None = None
                exit_ref: Decimal | None = None
                # On an intrabar limit fill, high/low order within the fill bar is unknown:
                # check SL conservatively, but never grant an optimistic same-bar TP fill.
                allow_same_bar_tp = not (intrabar_limit_fill and pos.entry_idx == idx)
                if pos.direction == "LONG":
                    sl_hit = bar.low <= pos.sl_price
                    tp_hit = allow_same_bar_tp and bar.high >= pos.tp_price
                    if sl_hit:
                        exit_reason = "SL"
                        exit_ref = bar.open if bar.open <= pos.sl_price else pos.sl_price
                    elif tp_hit:
                        exit_reason = "TP"
                        exit_ref = bar.open if bar.open >= pos.tp_price else pos.tp_price
                else:
                    sl_hit = bar.high >= pos.sl_price
                    tp_hit = allow_same_bar_tp and bar.low <= pos.tp_price
                    if sl_hit:
                        exit_reason = "SL"
                        exit_ref = bar.open if bar.open >= pos.sl_price else pos.sl_price
                    elif tp_hit:
                        exit_reason = "TP"
                        exit_ref = bar.open if bar.open <= pos.tp_price else pos.tp_price
                if exit_reason is None:
                    is_last_bar = idx == n - 1
                    session_ended = (
                        not allow_overnight
                        and not is_last_bar
                        and contexts[idx + 1].ts.astimezone(MSK_TZ).date() != cur_msk_date
                    )
                    if idx - pos.entry_idx >= config.time_exit_bars or is_last_bar or session_ended:
                        exit_reason = "TIME_EXIT"
                        exit_ref = bar.close

                if exit_reason is not None and exit_ref is not None:
                    exit_slip = slip_rate_series[idx]
                    if pos.direction == "LONG":
                        exit_fill = q4(exit_ref * (_ONE - exit_slip))
                    else:
                        exit_fill = q4(exit_ref * (_ONE + exit_slip))
                    exit_fill = max(ZERO, exit_fill)
                    exit_notional = q2(exit_fill * pos.unit_mult)
                    exit_comm = spec.leg_commission_rub(exit_notional, pos.lots)
                    funding_cost = q2(pos.funding_cost_rub)
                    dir_sign = _ONE if pos.direction == "LONG" else -_ONE
                    if is_futures:
                        variation_margin = q2(
                            dir_sign * (exit_fill - pos.entry_price) * pos.unit_mult
                        )
                        cash = q2(cash + variation_margin - exit_comm - funding_cost)
                    elif pos.direction == "LONG":
                        cash = q2(cash + exit_notional - exit_comm - funding_cost)
                    else:
                        cash = q2(cash - exit_notional - exit_comm - funding_cost)
                    total_comm = q2(pos.entry_comm + exit_comm)
                    exit_slip_cost = q2(abs(exit_ref - exit_fill) * pos.unit_mult)
                    total_slip = q2(pos.entry_slip_cost + exit_slip_cost)
                    total_costs = q2(total_comm + total_slip + funding_cost)
                    # Cash is the single source of truth: the realised round-trip P&L is the
                    # exact equity delta, gross is restored by adding all cost legs back.
                    pnl_net = q2(cash - pos.cash_before_entry)
                    gross = q2(pnl_net + total_costs)
                    pnl_r = q4(pnl_net / pos.risk_rub) if pos.risk_rub > ZERO else ZERO
                    exit_day = cur_msk_day
                    entry_day = pos.entry_ts.astimezone(MSK_TZ).date().isoformat()
                    trade_days.add(exit_day)
                    distinct_days.add(exit_day)
                    distinct_days.add(entry_day)
                    # Intrabar excursions in R (MAE ≤ 0 adverse, MFE ≥ 0 favourable).
                    mae_r: Decimal | None = None
                    mfe_r: Decimal | None = None
                    if pos.risk_per_unit > ZERO:
                        if pos.direction == "LONG":
                            mae_r = q4((pos.min_price - pos.entry_price) / pos.risk_per_unit)
                            mfe_r = q4((pos.max_price - pos.entry_price) / pos.risk_per_unit)
                        else:
                            mae_r = q4((pos.entry_price - pos.max_price) / pos.risk_per_unit)
                            mfe_r = q4((pos.entry_price - pos.min_price) / pos.risk_per_unit)
                    trades.append(
                        TradeSim(
                            entry_ts=pos.entry_ts.isoformat(),
                            exit_ts=ctx.ts.isoformat(),
                            direction=pos.direction,
                            entry_price=pos.entry_price,
                            exit_price=exit_fill,
                            lots=pos.lots,
                            quantity=pos.qty,
                            exit_reason=exit_reason,
                            pnl_gross_rub=gross,
                            pnl_rub=pnl_net,
                            pnl_r=pnl_r,
                            commission_rub=total_comm,
                            slippage_cost_rub=total_slip,
                            funding_cost_rub=funding_cost,
                            funding_debit_rub=q2(pos.funding_debit_rub),
                            funding_credit_rub=q2(pos.funding_credit_rub),
                            total_costs_rub=total_costs,
                            session=pos.session,
                            tp_price=pos.tp_price,
                            sl_price=pos.sl_price,
                            bars_held=idx - pos.entry_idx,
                            entry_reason=pos.reason,
                            risk_rub=pos.risk_rub,
                            mae_r=mae_r,
                            mfe_r=mfe_r,
                        )
                    )
                    pos = None

            # 3. Mark-to-market equity, running drawdown, and end-of-day snapshot.
            equity = cash
            if pos is not None:
                dir_sign = _ONE if pos.direction == "LONG" else -_ONE
                if is_futures:
                    equity = q2(
                        cash
                        + dir_sign * (bar.close - pos.entry_price) * pos.unit_mult
                        - pos.funding_cost_rub
                    )
                else:
                    equity = q2(cash + dir_sign * pos.unit_mult * bar.close - pos.funding_cost_rub)
            if equity > peak_equity:
                peak_equity = equity
            if peak_equity > ZERO:
                dd = q2((equity - peak_equity) / peak_equity * HUNDRED)
                if -dd > max_dd_pct:
                    max_dd_pct = -dd
                dd_rub = q2(peak_equity - equity)
                if dd_rub > max_dd_rub:
                    max_dd_rub = dd_rub
            daily_equity[cur_msk_day] = equity

            # 4. Evaluate the strategy on the closed bar if flat and no pending entry.
            if pos is None and pending is None and idx < n - 1:
                signal = strategy.on_bar(ctx)
                if signal is not None:
                    raw_signals_count += 1
                    if signal.direction == "SHORT" and not allow_short:
                        blocked_by_risk_or_cooldown += 1
                        continue
                    if not session_allowed(config.session_filter, ctx.session):
                        blocked_by_session += 1
                        continue
                    if use_gates:
                        blocked = _gate_block_reason(
                            ctx,
                            gate_config,
                            spread_bps_series[idx],
                            news_shock_resolver,
                            ml_score_provider,
                        )
                        if blocked is not None:
                            blocked_signals += 1
                            blocked_reasons[blocked] = blocked_reasons.get(blocked, 0) + 1
                            if blocked == "SPREAD_TO_ATR":
                                blocked_by_spread_atr += 1
                            elif blocked == "ACTIVE_NEWS_SHOCK":
                                blocked_by_news_shock += 1
                            elif blocked == "LOW_ML_SCORE":
                                blocked_by_ml_gate += 1
                            continue
                    next_limit_px: Decimal | None = None
                    if config.execution_mode == "limit_pullback":
                        if (
                            signal.limit_price_override is not None
                            and signal.limit_price_override > ZERO
                        ):
                            next_limit_px = q4(signal.limit_price_override)
                        elif ctx.atr is not None and ctx.atr > ZERO:
                            offset = q4(config.limit_offset_atr * ctx.atr)
                            next_limit_px = (
                                q4(ctx.bar.close - offset)
                                if signal.direction == "LONG"
                                else q4(ctx.bar.close + offset)
                            )
                    eff_mult = signal.risk_multiplier if signal.risk_multiplier > ZERO else ZERO
                    if eff_mult <= ZERO:
                        blocked_by_risk_or_cooldown += 1
                        continue
                    pending = _PendingEntry(
                        signal=signal,
                        signal_ctx=ctx,
                        remaining_ttl=config.limit_ttl_bars,
                        limit_px=next_limit_px,
                        risk_multiplier=eff_mult,
                    )

    equity_curve: list[EquityPoint] = []
    daily_pnl: dict[str, Decimal] = {}
    running_peak = q2(config.initial_capital_rub)
    prev_equity = q2(config.initial_capital_rub)
    for day, equity_value in daily_equity.items():
        if equity_value > running_peak:
            running_peak = equity_value
        day_dd = (
            q2((equity_value - running_peak) / running_peak * HUNDRED)
            if running_peak > ZERO
            else ZERO
        )
        equity_curve.append(EquityPoint(date=day, equity_rub=q2(equity_value), drawdown_pct=day_dd))
        daily_pnl[day] = q2(equity_value - prev_equity)
        prev_equity = equity_value

    trades_count = len(trades)
    wins_count = sum(1 for t in trades if t.pnl_rub > ZERO)
    win_rate_pct = (
        q2(Decimal(wins_count) / Decimal(trades_count) * HUNDRED) if trades_count else None
    )
    expectancy_r: Decimal | None = None
    if trades_count:
        expectancy_r = q4(sum((t.pnl_r for t in trades), ZERO) / Decimal(trades_count))
    net_pnl_rub = q2(sum((t.pnl_rub for t in trades), ZERO))
    gross_pnl_rub = q2(sum((t.pnl_gross_rub for t in trades), ZERO))
    commission_rub = q2(sum((t.commission_rub for t in trades), ZERO))
    slippage_cost_rub = q2(sum((t.slippage_cost_rub for t in trades), ZERO))
    funding_rub = q2(sum((t.funding_cost_rub for t in trades), ZERO))
    funding_debit_rub = q2(sum((t.funding_debit_rub for t in trades), ZERO))
    funding_credit_rub = q2(sum((t.funding_credit_rub for t in trades), ZERO))
    total_costs_rub = q2(commission_rub + slippage_cost_rub + funding_rub)
    fees_to_gross_pct: Decimal | None = None
    if gross_pnl_rub != ZERO:
        fees_to_gross_pct = q2(total_costs_rub / abs(gross_pnl_rub) * HUNDRED)
    cost_dominated = trades_count > 0 and (
        gross_pnl_rub <= ZERO
        or (fees_to_gross_pct is not None and fees_to_gross_pct > gate_config.cost_dominated_pct)
    )
    cost_flag: CostFlag = "COST_DOMINATED" if cost_dominated else "OK"
    avg_bars_held: Decimal | None = None
    if trades_count:
        avg_bars_held = q2(
            sum((Decimal(t.bars_held) for t in trades), ZERO) / Decimal(trades_count)
        )
    r_series = [t.pnl_r for t in trades]
    median_r = _quantile(r_series, _P50)
    p25_r = _quantile(r_series, _P25)
    p75_r = _quantile(r_series, _P75)
    max_consecutive_losses, max_consecutive_wins = _streak_stats(trades)
    mae_values: list[Decimal] = []
    mfe_values: list[Decimal] = []
    for trade in trades:
        if trade.mae_r is not None:
            mae_values.append(trade.mae_r)
        if trade.mfe_r is not None:
            mfe_values.append(trade.mfe_r)
    avg_mae_r = _mean_or_none(mae_values)
    avg_mfe_r = _mean_or_none(mfe_values)
    # Stress 2× test: doubles ONLY negative cost legs (fees, slippage, positive funding debit).
    # Positive carry (funding_credit_rub) is NEVER doubled!
    negative_costs_rub = q2(commission_rub + slippage_cost_rub + funding_debit_rub)
    stress_2x_net_pnl_rub = q2(gross_pnl_rub - _TWO * negative_costs_rub + funding_credit_rub)
    stress_r_values: list[Decimal] = []
    for trade in trades:
        if trade.risk_rub > ZERO:
            trade_stress = stress_2x_trade_net(trade)
            stress_r_values.append(q4(trade_stress / trade.risk_rub))
    stress_2x_expectancy_r = _mean_or_none(stress_r_values)

    # Outlier dependency: net P&L excluding the single best trade.
    net_pnl_ex_top1_rub = ZERO
    top1_trade_share_pct: Decimal | None = None
    if trades:
        best_trade_pnl = max(t.pnl_rub for t in trades)
        net_pnl_ex_top1_rub = q2(net_pnl_rub - best_trade_pnl)
        if net_pnl_rub > ZERO:
            top1_trade_share_pct = q2(best_trade_pnl / net_pnl_rub * HUNDRED)
    outlier_dependent = net_pnl_rub > ZERO and net_pnl_ex_top1_rub <= ZERO

    status, status_reason = decide_status(
        trades_count=trades_count,
        expectancy_r=expectancy_r,
        max_dd_pct=max_dd_pct,
        gate_config=gate_config,
        cost_dominated=cost_dominated,
        fees_to_gross_pct=fees_to_gross_pct,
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
        final_equity_rub=q2(cash),
        trades_count=trades_count,
        wins_count=wins_count,
        win_rate_pct=win_rate_pct,
        expectancy_r=expectancy_r,
        net_pnl_rub=net_pnl_rub,
        gross_pnl_rub=gross_pnl_rub,
        commission_rub=commission_rub,
        slippage_cost_rub=slippage_cost_rub,
        funding_rub=funding_rub,
        funding_debit_rub=funding_debit_rub,
        funding_credit_rub=funding_credit_rub,
        total_costs_rub=total_costs_rub,
        fees_rub=commission_rub,
        slippage_rub=slippage_cost_rub,
        fees_to_gross_pct=fees_to_gross_pct,
        cost_share_pct=fees_to_gross_pct,
        cost_dominated=cost_dominated,
        cost_flag=cost_flag,
        max_dd_pct=q2(max_dd_pct),
        max_dd_rub=q2(max_dd_rub),
        days_traded=len(trade_days),
        distinct_trading_days=len(distinct_days),
        avg_bars_held=avg_bars_held,
        blocked_signals=blocked_signals,
        blocked_reasons=blocked_reasons,
        raw_signals_count=raw_signals_count,
        blocked_by_session=blocked_by_session,
        blocked_by_spread_atr=blocked_by_spread_atr,
        blocked_by_news_shock=blocked_by_news_shock,
        blocked_by_ml_gate=blocked_by_ml_gate,
        blocked_by_risk_or_cooldown=blocked_by_risk_or_cooldown,
        executed_trades_count=trades_count,
        median_r=median_r,
        p25_r=p25_r,
        p75_r=p75_r,
        max_consecutive_losses=max_consecutive_losses,
        max_consecutive_wins=max_consecutive_wins,
        avg_mae_r=avg_mae_r,
        avg_mfe_r=avg_mfe_r,
        stress_2x_net_pnl_rub=stress_2x_net_pnl_rub,
        stress_2x_expectancy_r=stress_2x_expectancy_r,
        net_pnl_ex_top1_rub=net_pnl_ex_top1_rub,
        top1_trade_share_pct=top1_trade_share_pct,
        outlier_dependent=outlier_dependent,
        unfilled_limit_orders=unfilled_limit_orders,
        asset_class=spec.asset_class,
        fee_model=spec.fee_model,
        allow_overnight=allow_overnight,
        session_breakdown=_build_session_breakdown(trades),
        daily_pnl=daily_pnl,
        equity_curve=equity_curve,
        trades=trades,
        status=status,
        status_reason_ru=status_reason,
    )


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


def run_strategy_replay(
    candles: Sequence[Candle],
    strategy: BotStrategy,
    config: ReplayConfig,
    *,
    use_gates: bool = True,
    gate_config: GateConfig | None = None,
    news_shock_resolver: Callable[[datetime], bool] | None = None,
    ml_score_provider: Callable[[BarContext], Decimal | None] | None = None,
    contexts: list[BarContext] | None = None,
) -> StrategyReplayResult:
    """Run a single Triple-Barrier replay for one strategy (raw or gated)."""
    gates = gate_config or GateConfig()
    ctxs = contexts if contexts is not None else build_bar_contexts(candles)
    return _run_with_contexts(
        ctxs,
        strategy,
        config,
        gates,
        use_gates=use_gates,
        news_shock_resolver=news_shock_resolver,
        ml_score_provider=ml_score_provider,
    )


def evaluate_strategy_pair(
    candles: Sequence[Candle],
    strategy: BotStrategy,
    config: ReplayConfig,
    *,
    gate_config: GateConfig | None = None,
    news_shock_resolver: Callable[[datetime], bool] | None = None,
    ml_score_provider: Callable[[BarContext], Decimal | None] | None = None,
    contexts: list[BarContext] | None = None,
) -> ReplayOutcome:
    """Run ``raw`` (no gates) and ``gated`` replays over the same causal contexts."""
    gates = gate_config or GateConfig()
    ctxs = contexts if contexts is not None else build_bar_contexts(candles)
    raw = _run_with_contexts(
        ctxs,
        strategy,
        config,
        gates,
        use_gates=False,
        news_shock_resolver=None,
        ml_score_provider=None,
    )
    gated = _run_with_contexts(
        ctxs,
        strategy,
        config,
        gates,
        use_gates=True,
        news_shock_resolver=news_shock_resolver,
        ml_score_provider=ml_score_provider,
    )
    bars_count = len(ctxs)
    return ReplayOutcome(
        strategy_id=strategy.id,
        strategy_name_ru=strategy.name_ru,
        description_ru=strategy.description_ru,
        ticker=config.ticker,
        timeframe=config.timeframe,
        bars_count=bars_count,
        start_ts=ctxs[0].ts.isoformat() if ctxs else None,
        end_ts=ctxs[-1].ts.isoformat() if ctxs else None,
        raw=raw,
        gated=gated,
        delta=_build_delta(raw, gated),
        status=gated.status,
        status_reason_ru=gated.status_reason_ru,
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


class PortfolioReplayConfig(DecimalModel):
    """Shared-equity multi-ticker Triple-Barrier replay configuration."""

    timeframe: Timeframe = Timeframe.H4
    initial_capital_rub: Decimal = Decimal("1000000.00")
    risk_per_trade_pct: Decimal = Decimal("1.00")
    max_concurrent_positions: int = Field(default=4, ge=1, le=50)
    max_portfolio_risk_pct: Decimal = Decimal("4.00")
    tp_atr_mult: Decimal = Decimal("3.0")
    sl_atr_mult: Decimal = Decimal("2.0")
    time_exit_bars: int = Field(default=24, ge=1, le=500)
    commission_pct: Decimal = Decimal("0.05")
    base_slippage_pct: Decimal = Decimal("0.02")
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
    # Stage 17A modular layers (optional, strictly backward-compatible)
    max_cluster_risk_pct: Decimal | None = None
    exit_policy: ExitPolicy | None = None
    dd_throttle_pct: Decimal | None = None
    dd_throttle_mult: Decimal = Decimal("0.50")
    # Stage 17F causal Edge-to-Cost entry filter (optional)
    min_atr_to_cost_ratio: Decimal | None = None
    expected_holding_days: int = Field(default=8, ge=1, le=60)

    @field_validator(
        "initial_capital_rub",
        "risk_per_trade_pct",
        "max_portfolio_risk_pct",
        "max_cluster_risk_pct",
        "dd_throttle_pct",
        "dd_throttle_mult",
        "min_atr_to_cost_ratio",
        "tp_atr_mult",
        "sl_atr_mult",
        "commission_pct",
        "base_slippage_pct",
        "limit_offset_atr",
        "overnight_funding_bps_per_day",
        "long_funding_bps_per_day",
        "short_funding_bps_per_day",
        "short_borrow_bps_per_day",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    def effective_allow_overnight(self) -> bool:
        if self.allow_overnight is not None:
            return self.allow_overnight
        return self.timeframe in (Timeframe.H4, Timeframe.D1)

    def to_replay_config(self, ticker: str, *, lot_size: int | None = None) -> ReplayConfig:
        kwargs: dict[str, object] = {
            "ticker": ticker,
            "timeframe": self.timeframe,
            "initial_capital_rub": self.initial_capital_rub,
            "risk_per_trade_pct": self.risk_per_trade_pct,
            "tp_atr_mult": self.tp_atr_mult,
            "sl_atr_mult": self.sl_atr_mult,
            "time_exit_bars": self.time_exit_bars,
            "commission_pct": self.commission_pct,
            "base_slippage_pct": self.base_slippage_pct,
            "session_filter": self.session_filter,
            "allow_overnight": self.allow_overnight,
            "allow_short": self.allow_short,
            "execution_mode": self.execution_mode,
            "limit_offset_atr": self.limit_offset_atr,
            "limit_ttl_bars": self.limit_ttl_bars,
            "overnight_funding_bps_per_day": self.overnight_funding_bps_per_day,
            "long_funding_bps_per_day": self.long_funding_bps_per_day,
            "short_funding_bps_per_day": self.short_funding_bps_per_day,
            "funding_preset": self.funding_preset,
            "short_borrow_bps_per_day": self.short_borrow_bps_per_day,
            "exit_policy": self.exit_policy,
            "dd_throttle_pct": self.dd_throttle_pct,
            "dd_throttle_mult": self.dd_throttle_mult,
        }
        if lot_size is not None and lot_size >= 1:
            kwargs["lot_size"] = lot_size
        return ReplayConfig.model_validate(kwargs)


class PortfolioTickerReplayStats(DecimalModel):
    """Per-ticker contribution within a shared-equity portfolio replay."""

    ticker: str
    trades: list[TradeSim] = Field(default_factory=list)
    trades_count: int = 0
    gross_pnl_rub: Decimal = ZERO
    fees_rub: Decimal = ZERO
    slippage_rub: Decimal = ZERO
    funding_rub: Decimal = ZERO
    funding_debit_rub: Decimal = ZERO
    funding_credit_rub: Decimal = ZERO
    net_pnl_rub: Decimal = ZERO
    roll_costs_rub: Decimal = ZERO
    roll_count: int = 0


class PortfolioReplayResult(DecimalModel):
    """Complete report of a synchronized shared-equity multi-ticker replay."""

    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    trades_count: int = 0
    wins_count: int = 0
    gross_pnl_rub: Decimal = ZERO
    fees_rub: Decimal = ZERO
    slippage_rub: Decimal = ZERO
    funding_rub: Decimal = ZERO
    funding_debit_rub: Decimal = ZERO
    funding_credit_rub: Decimal = ZERO
    total_costs_rub: Decimal = ZERO
    net_pnl_rub: Decimal = ZERO
    stress_2x_net_pnl_rub: Decimal = ZERO
    max_dd_pct: Decimal = ZERO
    max_dd_rub: Decimal = ZERO
    rejected_portfolio_heat: int = 0
    rejected_cluster_cap: int = 0
    dd_throttle_triggers: int = 0
    unfilled_limit_orders: int = 0
    ml_filtered_signals_count: int = 0
    blocked_by_edge_to_cost: int = 0
    active_days: int = 0
    overlap_days: int = 0
    concurrent_overlap_pct: Decimal = ZERO
    roll_costs_rub: Decimal = ZERO
    roll_count: int = 0
    daily_returns: list[Decimal] = Field(default_factory=list)
    daily_pnl: dict[str, Decimal] = Field(default_factory=dict)
    daily_sharpe: Decimal | None = None
    daily_t_stat: Decimal | None = None
    equity_curve: list[EquityPoint] = Field(default_factory=list)
    trades: list[TradeSim] = Field(default_factory=list)
    per_ticker: dict[str, PortfolioTickerReplayStats] = Field(default_factory=dict)


def run_portfolio_replay(
    contexts_by_ticker: dict[str, list[BarContext]],
    strategy: BotStrategy,
    config: PortfolioReplayConfig,
    *,
    use_gates: bool = True,
    gate_config: GateConfig | None = None,
    lot_size_provider: Callable[[str], int] | None = None,
    meta_policy_provider: Callable[[BarContext, Signal, Decimal], Decimal | None] | None = None,
    continuous_bundles: Mapping[str, ContinuousSeriesBundle] | None = None,
) -> PortfolioReplayResult:
    """Run a synchronized shared-equity replay across multiple tickers simultaneously.

    Enforces ``max_concurrent_positions``, ``max_portfolio_risk_pct``, and available
    cash / initial-margin constraints across all open positions in a single account.
    """
    gates = gate_config or GateConfig()
    allow_overnight = config.effective_allow_overnight()
    active_tickers = [t for t, ctxs in sorted(contexts_by_ticker.items()) if len(ctxs) >= 2]
    if not active_tickers:
        return PortfolioReplayResult(
            initial_capital_rub=q2(config.initial_capital_rub),
            final_equity_rub=q2(config.initial_capital_rub),
        )

    specs: dict[str, InstrumentSpec] = {}
    allow_shorts: dict[str, bool] = {}
    spread_series: dict[str, list[Decimal]] = {}
    slip_series: dict[str, list[Decimal]] = {}
    bar_counts: dict[str, int] = {}
    cont_maps: dict[str, dict[str, ContinuousBar]] = {}
    # Each event: (ts, ticker, idx) grouped by exact timestamp.
    events_by_ts: dict[datetime, list[tuple[str, int]]] = {}
    for ticker in active_tickers:
        if continuous_bundles is not None and ticker in continuous_bundles:
            cont_maps[ticker] = continuous_bundles[ticker].bar_map_by_date()
        ctxs = contexts_by_ticker[ticker]
        lot_override = lot_size_provider(ticker) if lot_size_provider is not None else None
        rcfg = config.to_replay_config(ticker, lot_size=lot_override)
        spec = rcfg.resolved_spec()
        specs[ticker] = spec
        allow_shorts[ticker] = rcfg.effective_allow_short(spec)
        sp_list = [_estimate_spread_bps(ctx, gates) for ctx in ctxs]
        spread_series[ticker] = sp_list
        slip_series[ticker] = [
            _dynamic_slippage_rate(ctx, rcfg, sp_list[i]) for i, ctx in enumerate(ctxs)
        ]
        bar_counts[ticker] = len(ctxs)
        for idx, ctx in enumerate(ctxs):
            events_by_ts.setdefault(ctx.ts, []).append((ticker, idx))

    cash = q2(config.initial_capital_rub)
    peak_equity = cash
    max_dd_pct = ZERO
    max_dd_rub = ZERO
    positions: dict[str, _OpenPosition] = {}
    pendings: dict[str, _PendingEntry] = {}
    all_trades: list[TradeSim] = []
    trades_by_ticker: dict[str, list[TradeSim]] = {t: [] for t in active_tickers}
    rejected_portfolio_heat = 0
    rejected_cluster_cap = 0
    dd_throttle_triggers = 0
    unfilled_limit_orders = 0
    ml_filtered_signals_count = 0
    blocked_by_edge_to_cost = 0
    total_roll_costs_rub = ZERO
    total_roll_count = 0
    roll_costs_by_ticker: dict[str, Decimal] = {t: ZERO for t in active_tickers}
    roll_count_by_ticker: dict[str, int] = {t: 0 for t in active_tickers}
    daily_equity: dict[str, Decimal] = {}
    max_open_by_day: dict[str, int] = {}

    def _cont_bar(ticker: str, ctx: BarContext) -> ContinuousBar | None:
        bm = cont_maps.get(ticker)
        if not bm:
            return None
        return bm.get(ctx.ts.date().isoformat())

    def _raw_bar_ohlc(ticker: str, ctx: BarContext) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        cb = _cont_bar(ticker, ctx)
        if cb is not None and cb.raw_open > ZERO and cb.raw_close > ZERO:
            return cb.raw_open, cb.raw_high, cb.raw_low, cb.raw_close
        b = ctx.bar
        return b.open, b.high, b.low, b.close

    def _raw_scale(ticker: str, ctx: BarContext) -> Decimal:
        cb = _cont_bar(ticker, ctx)
        if cb is not None and cb.cum_ratio > ZERO:
            return cb.cum_ratio
        return _ONE

    allocator = CrossSectionalAllocator(
        max_concurrent_positions=config.max_concurrent_positions,
        max_portfolio_risk_pct=config.max_portfolio_risk_pct,
        max_cluster_risk_pct=config.max_cluster_risk_pct,
    )
    dd_throttle = DrawdownThrottle(
        dd_throttle_pct=config.dd_throttle_pct,
        dd_throttle_mult=config.dd_throttle_mult,
    )
    was_dd_throttled = False
    policy = config.exit_policy or ExitPolicy()

    def _current_equity() -> Decimal:
        eq = cash
        for p in positions.values():
            dir_sign = _ONE if p.direction == "LONG" else -_ONE
            if p.is_futures:
                eq = q2(
                    eq
                    + dir_sign * (p.last_close - p.entry_price) * p.unit_mult
                    - p.funding_cost_rub
                )
            else:
                eq = q2(eq + dir_sign * p.unit_mult * p.last_close - p.funding_cost_rub)
        return eq

    def _committed_capital() -> Decimal:
        total = ZERO
        for p in positions.values():
            if p.is_futures and p.initial_margin_rub is not None and p.initial_margin_rub > ZERO:
                total += p.initial_margin_rub * Decimal(p.lots)
            else:
                total += p.entry_price * p.unit_mult
        return q2(total)

    def _close_position(
        ticker: str,
        pos: _OpenPosition,
        idx: int,
        ctx: BarContext,
        exit_reason: ExitReason,
        exit_ref: Decimal,
    ) -> None:
        nonlocal cash
        spec = specs[ticker]
        is_futures = pos.is_futures
        exit_slip = slip_series[ticker][idx]
        exit_fill = (
            q4(exit_ref * (_ONE - exit_slip))
            if pos.direction == "LONG"
            else q4(exit_ref * (_ONE + exit_slip))
        )
        exit_fill = max(ZERO, exit_fill)
        exit_notional = q2(exit_fill * pos.unit_mult)
        is_intraday_rt = pos.is_intraday_fee_mode or (
            pos.entry_msk_date != ""
            and pos.entry_msk_date == ctx.ts.astimezone(MSK_TZ).date().isoformat()
        )
        exit_comm = spec.leg_commission_rub(exit_notional, pos.lots, is_intraday=is_intraday_rt)
        funding_debit = q2(pos.funding_debit_rub)
        funding_credit = q2(pos.funding_credit_rub)
        net_funding = q2(funding_debit - funding_credit)
        dir_sign = _ONE if pos.direction == "LONG" else -_ONE
        if is_futures:
            final_leg_pnl = q2(dir_sign * (exit_fill - pos.entry_price) * pos.unit_mult)
            cash = q2(cash + final_leg_pnl - exit_comm - net_funding)
        elif pos.direction == "LONG":
            final_leg_pnl = ZERO
            cash = q2(cash + exit_notional - exit_comm - net_funding)
        else:
            final_leg_pnl = ZERO
            cash = q2(cash - exit_notional - exit_comm - net_funding)
        total_comm = q2(pos.entry_comm + exit_comm)
        exit_slip_cost = q2(abs(exit_ref - exit_fill) * pos.unit_mult)
        total_slip = q2(pos.entry_slip_cost + exit_slip_cost)
        total_costs = q2(total_comm + total_slip + net_funding)
        entry_notional = q2(pos.entry_price * pos.unit_mult)
        if is_futures:
            price_pnl = q2(pos.realized_roll_pnl + final_leg_pnl)
        else:
            price_pnl = q2(dir_sign * (exit_notional - entry_notional))
        pnl_net = q2(price_pnl - total_comm - net_funding)
        gross = q2(pnl_net + total_costs)
        pnl_r = q4(pnl_net / pos.risk_rub) if pos.risk_rub > ZERO else ZERO
        mae_r: Decimal | None = None
        mfe_r: Decimal | None = None
        if pos.risk_per_unit > ZERO:
            if pos.direction == "LONG":
                mae_r = q4((pos.min_price - pos.entry_price) / pos.risk_per_unit)
                mfe_r = q4((pos.max_price - pos.entry_price) / pos.risk_per_unit)
            else:
                mae_r = q4((pos.entry_price - pos.max_price) / pos.risk_per_unit)
                mfe_r = q4((pos.entry_price - pos.min_price) / pos.risk_per_unit)
        trade = TradeSim(
            entry_ts=pos.entry_ts.isoformat(),
            exit_ts=ctx.ts.isoformat(),
            direction=pos.direction,
            entry_price=pos.entry_price,
            exit_price=exit_fill,
            lots=pos.lots,
            quantity=pos.qty,
            exit_reason=exit_reason,
            pnl_gross_rub=gross,
            pnl_rub=pnl_net,
            pnl_r=pnl_r,
            commission_rub=total_comm,
            slippage_cost_rub=total_slip,
            funding_cost_rub=net_funding,
            funding_debit_rub=funding_debit,
            funding_credit_rub=funding_credit,
            total_costs_rub=total_costs,
            session=pos.session,
            tp_price=pos.tp_price,
            sl_price=pos.sl_price,
            bars_held=idx - pos.entry_idx,
            entry_reason=pos.reason,
            risk_rub=pos.risk_rub,
            mae_r=mae_r,
            mfe_r=mfe_r,
        )
        all_trades.append(trade)
        trades_by_ticker[ticker].append(trade)
        del positions[ticker]

    def _close_partial_position(
        ticker: str,
        pos: _OpenPosition,
        lots_to_close: int,
        idx: int,
        ctx: BarContext,
        exit_ref: Decimal,
    ) -> None:
        nonlocal cash
        if lots_to_close <= 0 or lots_to_close >= pos.lots:
            return
        spec = specs[ticker]
        is_futures = pos.is_futures
        total_lots = pos.lots
        frac = Decimal(lots_to_close) / Decimal(total_lots)
        lot_unit_mult = spec.unit_multiplier
        close_unit_mult = Decimal(lots_to_close) * lot_unit_mult
        close_qty = lots_to_close * spec.lot_size

        exit_slip = slip_series[ticker][idx]
        exit_fill = (
            q4(exit_ref * (_ONE - exit_slip))
            if pos.direction == "LONG"
            else q4(exit_ref * (_ONE + exit_slip))
        )
        exit_fill = max(ZERO, exit_fill)
        exit_notional = q2(exit_fill * close_unit_mult)
        is_intraday_rt = pos.is_intraday_fee_mode or (
            pos.entry_msk_date != ""
            and pos.entry_msk_date == ctx.ts.astimezone(MSK_TZ).date().isoformat()
        )
        exit_comm = spec.leg_commission_rub(
            exit_notional, lots_to_close, is_intraday=is_intraday_rt
        )

        # Split entry costs, funding, and risk_rub proportionally; keep exact remainder on pos.
        part_entry_comm = q2(pos.entry_comm * frac)
        part_entry_slip = q2(pos.entry_slip_cost * frac)
        part_funding_debit = q2(pos.funding_debit_rub * frac)
        part_funding_credit = q2(pos.funding_credit_rub * frac)
        part_risk_rub = q2(pos.risk_rub * frac)
        part_roll_pnl = q2(pos.realized_roll_pnl * frac)
        part_net_funding = q2(part_funding_debit - part_funding_credit)

        dir_sign = _ONE if pos.direction == "LONG" else -_ONE
        if is_futures:
            variation_margin = q2(dir_sign * (exit_fill - pos.entry_price) * close_unit_mult)
            cash = q2(cash + variation_margin - exit_comm - part_net_funding)
            price_pnl = q2(part_roll_pnl + variation_margin)
        elif pos.direction == "LONG":
            cash = q2(cash + exit_notional - exit_comm - part_net_funding)
            entry_notional_part = q2(pos.entry_price * close_unit_mult)
            price_pnl = q2(exit_notional - entry_notional_part)
        else:
            cash = q2(cash - exit_notional - exit_comm - part_net_funding)
            entry_notional_part = q2(pos.entry_price * close_unit_mult)
            price_pnl = q2(entry_notional_part - exit_notional)

        total_comm = q2(part_entry_comm + exit_comm)
        exit_slip_cost = q2(abs(exit_ref - exit_fill) * close_unit_mult)
        total_slip = q2(part_entry_slip + exit_slip_cost)
        total_costs = q2(total_comm + total_slip + part_net_funding)
        pnl_net = q2(price_pnl - total_comm - part_net_funding)
        gross = q2(pnl_net + total_costs)
        pnl_r = q4(pnl_net / part_risk_rub) if part_risk_rub > ZERO else ZERO

        trade = TradeSim(
            entry_ts=pos.entry_ts.isoformat(),
            exit_ts=ctx.ts.isoformat(),
            direction=pos.direction,
            entry_price=pos.entry_price,
            exit_price=exit_fill,
            lots=lots_to_close,
            quantity=close_qty,
            exit_reason="PARTIAL_TP",
            pnl_gross_rub=gross,
            pnl_rub=pnl_net,
            pnl_r=pnl_r,
            commission_rub=total_comm,
            slippage_cost_rub=total_slip,
            funding_cost_rub=part_net_funding,
            funding_debit_rub=part_funding_debit,
            funding_credit_rub=part_funding_credit,
            total_costs_rub=total_costs,
            session=pos.session,
            tp_price=pos.tp_price,
            sl_price=pos.sl_price,
            bars_held=idx - pos.entry_idx,
            entry_reason=f"{pos.reason} [partial_tp]",
            risk_rub=part_risk_rub,
        )
        all_trades.append(trade)
        trades_by_ticker[ticker].append(trade)

        # Update remaining open position with exact remainders.
        pos.lots = total_lots - lots_to_close
        pos.qty = pos.lots * spec.lot_size
        pos.unit_mult = Decimal(pos.lots) * lot_unit_mult
        pos.entry_comm = q2(pos.entry_comm - part_entry_comm)
        pos.entry_slip_cost = q2(pos.entry_slip_cost - part_entry_slip)
        pos.funding_debit_rub = q2(pos.funding_debit_rub - part_funding_debit)
        pos.funding_credit_rub = q2(pos.funding_credit_rub - part_funding_credit)
        pos.risk_rub = q2(pos.risk_rub - part_risk_rub)
        pos.realized_roll_pnl = q2(pos.realized_roll_pnl - part_roll_pnl)
        pos.partial_tp_taken = True

    def _manage_position_on_bar(
        ticker: str,
        idx: int,
        ctx: BarContext,
        *,
        allow_same_bar_tp: bool,
    ) -> None:
        pos = positions.get(ticker)
        if pos is None:
            return
        spec = specs[ticker]
        b_open, b_high, b_low, b_close = _raw_bar_ohlc(ticker, ctx)
        raw_atr_now = (ctx.atr / _raw_scale(ticker, ctx)) if ctx.atr is not None else None
        pos.last_close = b_close
        if b_low < pos.min_price:
            pos.min_price = b_low
        if b_high > pos.max_price:
            pos.max_price = b_high
        exit_reason: ExitReason | None = None
        exit_ref: Decimal | None = None
        if pos.direction == "LONG":
            sl_hit = b_low <= pos.sl_price
            tp_hit = allow_same_bar_tp and b_high >= pos.tp_price
            if sl_hit:
                exit_reason = "SL"
                exit_ref = b_open if b_open <= pos.sl_price else pos.sl_price
            elif tp_hit:
                exit_reason = "TP"
                exit_ref = b_open if b_open >= pos.tp_price else pos.tp_price
        else:
            sl_hit = b_high >= pos.sl_price
            tp_hit = allow_same_bar_tp and b_low <= pos.tp_price
            if sl_hit:
                exit_reason = "SL"
                exit_ref = b_open if b_open >= pos.sl_price else pos.sl_price
            elif tp_hit:
                exit_reason = "TP"
                exit_ref = b_open if b_open <= pos.tp_price else pos.tp_price

        # Layer 3 — Smart Exit Manager (partial TP, breakeven, Chandelier, stagnation, EOD flat)
        if exit_reason is None and pos.risk_per_unit > ZERO:
            if (
                allow_same_bar_tp
                and policy.partial_tp_r is not None
                and not pos.partial_tp_taken
                and pos.lots >= 2
            ):
                if pos.direction == "LONG":
                    ptp_level = q4(pos.entry_price + policy.partial_tp_r * pos.risk_per_unit)
                    if b_high >= ptp_level:
                        lots_close = max(
                            1,
                            min(
                                pos.lots - 1,
                                int(
                                    (
                                        Decimal(pos.lots) * policy.partial_tp_fraction
                                    ).to_integral_value(rounding=ROUND_FLOOR)
                                ),
                            ),
                        )
                        _close_partial_position(
                            ticker,
                            pos,
                            lots_close,
                            idx,
                            ctx,
                            b_open if b_open >= ptp_level else ptp_level,
                        )
                else:
                    ptp_level = q4(pos.entry_price - policy.partial_tp_r * pos.risk_per_unit)
                    if b_low <= ptp_level:
                        lots_close = max(
                            1,
                            min(
                                pos.lots - 1,
                                int(
                                    (
                                        Decimal(pos.lots) * policy.partial_tp_fraction
                                    ).to_integral_value(rounding=ROUND_FLOOR)
                                ),
                            ),
                        )
                        _close_partial_position(
                            ticker,
                            pos,
                            lots_close,
                            idx,
                            ctx,
                            b_open if b_open <= ptp_level else ptp_level,
                        )

            # Breakeven stop ratchet (only moves toward profit, applied for subsequent bars)
            if policy.breakeven_r is not None:
                fee_buf = policy.breakeven_fee_buffer_bps / _TEN_THOUSAND
                if pos.direction == "LONG":
                    fav_r = (pos.max_price - pos.entry_price) / pos.risk_per_unit
                    if fav_r >= policy.breakeven_r:
                        be_stop = q4(pos.entry_price * (_ONE + fee_buf))
                        if be_stop > pos.sl_price:
                            pos.sl_price = be_stop
                else:
                    fav_r = (pos.entry_price - pos.min_price) / pos.risk_per_unit
                    if fav_r >= policy.breakeven_r:
                        be_stop = q4(pos.entry_price * (_ONE - fee_buf))
                        if be_stop < pos.sl_price:
                            pos.sl_price = be_stop

            # Chandelier ATR trailing stop (only ratchets toward profit)
            if (
                policy.chandelier_atr_mult is not None
                and raw_atr_now is not None
                and raw_atr_now > ZERO
            ):
                if pos.direction == "LONG":
                    cand_sl = q4(pos.max_price - policy.chandelier_atr_mult * raw_atr_now)
                    if cand_sl > pos.sl_price and cand_sl < b_close:
                        pos.sl_price = cand_sl
                else:
                    cand_sl = q4(pos.min_price + policy.chandelier_atr_mult * raw_atr_now)
                    if cand_sl < pos.sl_price and cand_sl > b_close:
                        pos.sl_price = cand_sl

            # Stagnation exit (cut flat/losing trades early to save funding)
            eff_stagnation_bars = (
                pos.stagnation_bars_override
                if pos.stagnation_bars_override is not None
                else policy.stagnation_bars
            )
            if eff_stagnation_bars is not None and idx - pos.entry_idx >= eff_stagnation_bars:
                dir_sign = _ONE if pos.direction == "LONG" else -_ONE
                unrealized_r = (dir_sign * (b_close - pos.entry_price)) / pos.risk_per_unit
                if unrealized_r < policy.stagnation_min_r:
                    exit_reason = "STAGNATION"
                    exit_ref = b_close

        # Stage 17C optional strategy-specific causal exit (e.g. IBS rebound on TQBR).
        if exit_reason is None and idx > pos.entry_idx:
            strat_exit = strategy.check_exit(ctx, pos.direction)
            if strat_exit is not None:
                exit_reason = "STRATEGY_EXIT"
                exit_ref = b_close

        if exit_reason is None:
            cur_msk_date = ctx.ts.astimezone(MSK_TZ).date()
            ctxs = contexts_by_ticker[ticker]
            is_last_bar = idx == bar_counts[ticker] - 1
            force_eod = policy.force_eod_flat or (not allow_overnight and spec.force_eod_flat)
            eod_cutoff = policy.eod_flat_time_msk or spec.eod_flat_time_msk
            eod_triggered = force_eod and (
                is_at_or_after_eod_msk(ctx.ts, eod_cutoff)
                or (not is_last_bar and ctxs[idx + 1].ts.astimezone(MSK_TZ).date() != cur_msk_date)
            )
            session_ended = (
                not allow_overnight
                and not is_last_bar
                and ctxs[idx + 1].ts.astimezone(MSK_TZ).date() != cur_msk_date
            )
            if eod_triggered:
                exit_reason = "EOD_FLAT"
                exit_ref = b_close
            elif idx - pos.entry_idx >= config.time_exit_bars or is_last_bar or session_ended:
                exit_reason = "TIME_EXIT"
                exit_ref = b_close
        if exit_reason is not None and exit_ref is not None:
            _close_position(ticker, pos, idx, ctx, exit_reason, exit_ref)

    with localcontext() as ctx_prec:
        ctx_prec.prec = _MATH_PRECISION
        for ts in sorted(events_by_ts):
            batch = sorted(events_by_ts[ts], key=lambda pair: pair[0])
            cur_msk_date = ts.astimezone(MSK_TZ).date()
            cur_msk_day = cur_msk_date.isoformat()

            # 0. Honest contract roll + directional overnight funding / short-borrow rollover.
            for ticker, idx in batch:
                pos = positions.get(ticker)
                if pos is None:
                    continue
                ctx = contexts_by_ticker[ticker][idx]
                cb = _cont_bar(ticker, ctx)
                spec = specs[ticker]
                if (
                    pos.is_futures
                    and cb is not None
                    and cb.is_roll_date
                    and cb.exit_old_open is not None
                    and cb.entry_new_open is not None
                    and cb.exit_old_open > ZERO
                    and cb.entry_new_open > ZERO
                ):
                    dir_sign = _ONE if pos.direction == "LONG" else -_ONE
                    r_slip = slip_series[ticker][idx]
                    old_exit_ref = cb.exit_old_open
                    new_entry_ref = cb.entry_new_open
                    if pos.direction == "LONG":
                        old_exit_fill = q4(max(ZERO, old_exit_ref * (_ONE - r_slip)))
                        new_entry_fill = q4(max(ZERO, new_entry_ref * (_ONE + r_slip)))
                    else:
                        old_exit_fill = q4(max(ZERO, old_exit_ref * (_ONE + r_slip)))
                        new_entry_fill = q4(max(ZERO, new_entry_ref * (_ONE - r_slip)))
                    old_leg_pnl = q2(dir_sign * (old_exit_fill - pos.entry_price) * pos.unit_mult)
                    old_exit_comm = spec.leg_commission_rub(
                        q2(old_exit_fill * pos.unit_mult), pos.lots
                    )
                    old_exit_slip = q2(abs(old_exit_fill - old_exit_ref) * pos.unit_mult)
                    new_entry_comm = spec.leg_commission_rub(
                        q2(new_entry_fill * pos.unit_mult), pos.lots
                    )
                    new_entry_slip = q2(abs(new_entry_fill - new_entry_ref) * pos.unit_mult)
                    roll_cost_leg = q2(
                        old_exit_comm + old_exit_slip + new_entry_comm + new_entry_slip
                    )
                    cash = q2(cash + old_leg_pnl - old_exit_comm - new_entry_comm)
                    pos.realized_roll_pnl = q2(pos.realized_roll_pnl + old_leg_pnl)
                    pos.entry_comm = q2(pos.entry_comm + old_exit_comm + new_entry_comm)
                    pos.entry_slip_cost = q2(pos.entry_slip_cost + old_exit_slip + new_entry_slip)
                    gap_shift = q4(new_entry_fill - old_exit_fill)
                    pos.entry_price = new_entry_fill
                    pos.tp_price = q4(pos.tp_price + gap_shift)
                    pos.sl_price = q4(pos.sl_price + gap_shift)
                    pos.min_price = min(cb.raw_low, new_entry_fill)
                    pos.max_price = max(cb.raw_high, new_entry_fill)
                    pos.roll_count += 1
                    pos.roll_costs_rub = q2(pos.roll_costs_rub + roll_cost_leg)
                    total_roll_count += 1
                    total_roll_costs_rub = q2(total_roll_costs_rub + roll_cost_leg)
                    roll_count_by_ticker[ticker] = roll_count_by_ticker.get(ticker, 0) + 1
                    roll_costs_by_ticker[ticker] = q2(
                        roll_costs_by_ticker.get(ticker, ZERO) + roll_cost_leg
                    )
                r_open, _r_high, _r_low, r_close = _raw_bar_ohlc(ticker, ctx)
                pos.last_close = r_close
                if allow_overnight and pos.last_msk_date and pos.last_msk_date != cur_msk_day:
                    prev_date = datetime.fromisoformat(pos.last_msk_date).date()
                    days_elapsed = max(1, (cur_msk_date - prev_date).days)
                    if spec.is_bond and pos.direction == "LONG":
                        coupon_carry = spec.daily_coupon_rub(pos.qty, days_elapsed)
                        if coupon_carry > ZERO:
                            pos.funding_credit_rub = q2(pos.funding_credit_rub + coupon_carry)
                    else:
                        daily_carry_bps = spec.effective_funding_bps_per_day(pos.direction)
                        if not pos.is_futures and pos.direction == "SHORT":
                            daily_carry_bps = daily_carry_bps + spec.short_borrow_bps_per_day
                        if daily_carry_bps != ZERO:
                            ref_notional = q2(r_open * pos.unit_mult)
                            day_funding = q2(
                                ref_notional
                                * (daily_carry_bps / _TEN_THOUSAND)
                                * Decimal(days_elapsed)
                            )
                            if day_funding >= ZERO:
                                pos.funding_debit_rub = q2(pos.funding_debit_rub + day_funding)
                            else:
                                pos.funding_credit_rub = q2(pos.funding_credit_rub + (-day_funding))
                    pos.last_msk_date = cur_msk_day

            # 1. Manage existing open positions first (frees slots, risk budget & capital).
            for ticker, idx in batch:
                if ticker in positions:
                    ctx = contexts_by_ticker[ticker][idx]
                    _manage_position_on_bar(ticker, idx, ctx, allow_same_bar_tp=True)

            # 2. Process pending entries ranked by causal signal_score (Layer 2 + Layer 4).
            eq_for_throttle = _current_equity()
            dd_mult = dd_throttle.update(eq_for_throttle, peak_equity)
            if dd_throttle.active and not was_dd_throttled:
                dd_throttle_triggers += 1
            was_dd_throttled = dd_throttle.active

            ranked_batch = sorted(
                (
                    (ticker, idx)
                    for ticker, idx in batch
                    if ticker in pendings and ticker not in positions
                ),
                key=lambda pair: (-pendings[pair[0]].signal.signal_score, pair[0]),
            )
            for ticker, idx in ranked_batch:
                pending = pendings.get(ticker)
                if pending is None or ticker in positions:
                    continue
                ctx = contexts_by_ticker[ticker][idx]
                b_open, b_high, b_low, b_close = _raw_bar_ohlc(ticker, ctx)
                entry_scale = _raw_scale(ticker, ctx)
                spec = specs[ticker]
                is_futures = spec.asset_class in ("forts_futures", "neo_perp")
                is_intraday_fee_mode = (
                    not allow_overnight
                    or policy.force_eod_flat
                    or (spec.intraday_commission_bps is not None and spec.force_eod_flat)
                )
                lot_unit_mult = spec.unit_multiplier
                price_step = spec.price_step
                signal_ctx = pending.signal_ctx
                pending_signal = pending.signal
                raw_atr = (signal_ctx.atr / entry_scale) if signal_ctx.atr is not None else None
                same_session_day = signal_ctx.ts.astimezone(MSK_TZ).date() == cur_msk_date
                day_ok = allow_overnight or same_session_day
                keep_pending = False
                intrabar_limit_fill = False
                opened = False

                if raw_atr is not None and raw_atr > ZERO and b_open > ZERO and day_ok:
                    entry_price: Decimal | None = None
                    entry_ref: Decimal = b_open
                    if config.execution_mode == "limit_pullback":
                        limit_px = (
                            (pending.limit_px / entry_scale)
                            if pending.limit_px is not None
                            else None
                        )
                        if limit_px is not None and limit_px > ZERO:
                            if pending_signal.direction == "LONG":
                                if b_low <= (limit_px - price_step):
                                    entry_ref = min(b_open, limit_px)
                                    entry_price = q4(entry_ref)
                                    intrabar_limit_fill = b_open > limit_px
                            elif b_high >= (limit_px + price_step):
                                entry_ref = max(b_open, limit_px)
                                entry_price = q4(entry_ref)
                                intrabar_limit_fill = b_open < limit_px
                        if entry_price is None:
                            pending.remaining_ttl -= 1
                            if pending.remaining_ttl > 0:
                                keep_pending = True
                            else:
                                unfilled_limit_orders += 1
                    else:
                        slip = slip_series[ticker][idx]
                        entry_price = (
                            q4(b_open * (_ONE + slip))
                            if pending_signal.direction == "LONG"
                            else q4(b_open * (_ONE - slip))
                        )

                    sl_dist = q4(config.sl_atr_mult * raw_atr)
                    tp_dist = q4(config.tp_atr_mult * raw_atr)
                    if (
                        entry_price is not None
                        and sl_dist > ZERO
                        and tp_dist > ZERO
                        and entry_price > ZERO
                    ):
                        # Portfolio heat check 1: max concurrent positions.
                        if len(positions) >= config.max_concurrent_positions:
                            rejected_portfolio_heat += 1
                        else:
                            eq_now = _current_equity()
                            planned_risk_rub = eq_now * config.risk_per_trade_pct / HUNDRED
                            eff_risk_mult = (
                                pending.risk_multiplier * dd_mult
                                if pending.risk_multiplier > ZERO
                                else ZERO
                            )
                            # Layer 2: Cross-sectional cluster risk cap check (scale or reject).
                            cluster_scale = _ONE
                            if config.max_cluster_risk_pct is not None and eff_risk_mult > ZERO:
                                open_cluster_risk: dict[str, Decimal] = {}
                                for p_tkr, p_obj in positions.items():
                                    cl = specs[p_tkr].risk_cluster
                                    open_cluster_risk[cl] = (
                                        open_cluster_risk.get(cl, ZERO) + p_obj.risk_rub
                                    )
                                open_port_risk = sum((p.risk_rub for p in positions.values()), ZERO)
                                alloc_decisions = allocator.allocate_batch(
                                    [
                                        RankedCandidate(
                                            ticker=ticker,
                                            risk_cluster=spec.risk_cluster,
                                            signal_score=pending_signal.signal_score,
                                            intended_risk_rub=planned_risk_rub,
                                            risk_multiplier=eff_risk_mult,
                                        )
                                    ],
                                    equity_rub=eq_now,
                                    open_positions_count=len(positions),
                                    open_portfolio_risk_rub=open_port_risk,
                                    open_cluster_risk_rub=open_cluster_risk,
                                )
                                dec = alloc_decisions[0]
                                if not dec.accepted:
                                    if dec.reject_reason == "CLUSTER_RISK_CAP":
                                        rejected_cluster_cap += 1
                                    else:
                                        rejected_portfolio_heat += 1
                                    eff_risk_mult = ZERO
                                else:
                                    cluster_scale = dec.scale_factor
                                    eff_risk_mult = q4(eff_risk_mult * cluster_scale)

                            risk_per_lot = sl_dist * lot_unit_mult
                            lots_by_risk = (
                                int(
                                    (
                                        planned_risk_rub * eff_risk_mult / risk_per_lot
                                    ).to_integral_value(rounding=ROUND_FLOOR)
                                )
                                if eff_risk_mult > ZERO and risk_per_lot > ZERO
                                else 0
                            )
                            # Single-leg notional never exceeds account equity.
                            single_leg_unit = entry_price * lot_unit_mult
                            if is_intraday_fee_mode and spec.intraday_commission_bps is not None:
                                single_leg_unit *= (
                                    _ONE + spec.intraday_commission_bps / _TEN_THOUSAND
                                )
                            elif spec.fee_model == "fixed_rub_per_contract":
                                single_leg_unit += spec.fixed_rub_per_contract
                            else:
                                single_leg_unit *= _ONE + spec.commission_pct / HUNDRED
                            lots_by_eq = (
                                int(
                                    (eq_now / single_leg_unit).to_integral_value(
                                        rounding=ROUND_FLOOR
                                    )
                                )
                                if single_leg_unit > ZERO
                                else 0
                            )
                            lots = min(lots_by_risk, lots_by_eq)
                            if lots > 0:
                                unit_mult = Decimal(lots) * lot_unit_mult
                                entry_notional = q2(entry_price * unit_mult)
                                entry_comm = spec.leg_commission_rub(
                                    entry_notional, lots, is_intraday=is_intraday_fee_mode
                                )
                                new_risk_rub = q2(sl_dist * unit_mult)
                                open_risk_rub = sum((p.risk_rub for p in positions.values()), ZERO)
                                max_total_risk_rub = q2(
                                    eq_now * config.max_portfolio_risk_pct / HUNDRED
                                )
                                if (
                                    is_futures
                                    and spec.initial_margin_rub is not None
                                    and spec.initial_margin_rub > ZERO
                                ):
                                    new_committed = q2(spec.initial_margin_rub * Decimal(lots))
                                else:
                                    new_committed = entry_notional
                                committed_now = _committed_capital()
                                cash_ok = is_futures or (
                                    pending_signal.direction == "SHORT"
                                    or cash >= entry_notional + entry_comm
                                )
                                if (
                                    open_risk_rub + new_risk_rub > max_total_risk_rub
                                    or committed_now + new_committed > eq_now
                                    or not cash_ok
                                ):
                                    rejected_portfolio_heat += 1
                                else:
                                    qty = lots * spec.lot_size
                                    if pending_signal.direction == "LONG":
                                        tp_price = q4(entry_price + tp_dist)
                                        sl_price = q4(entry_price - sl_dist)
                                        if not is_futures:
                                            cash = q2(cash - entry_notional - entry_comm)
                                        else:
                                            cash = q2(cash - entry_comm)
                                    else:
                                        tp_price = q4(entry_price - tp_dist)
                                        sl_price = q4(entry_price + sl_dist)
                                        if not is_futures:
                                            cash = q2(cash + entry_notional - entry_comm)
                                        else:
                                            cash = q2(cash - entry_comm)
                                    entry_slip_cost = q2(abs(entry_price - entry_ref) * unit_mult)
                                    raw_stag = pending_signal.meta.get("stagnation_bars")
                                    stag_override: int | None = None
                                    if raw_stag is not None:
                                        try:
                                            parsed_stag = int(raw_stag)
                                            if parsed_stag > 0:
                                                stag_override = parsed_stag
                                        except ValueError:
                                            stag_override = None
                                    positions[ticker] = _OpenPosition(
                                        direction=pending_signal.direction,
                                        entry_ts=signal_ctx.ts,
                                        entry_idx=idx,
                                        entry_price=entry_price,
                                        cash_before_entry=cash,
                                        qty=qty,
                                        lots=lots,
                                        tp_price=tp_price,
                                        sl_price=sl_price,
                                        risk_rub=new_risk_rub,
                                        entry_comm=entry_comm,
                                        entry_slip_cost=entry_slip_cost,
                                        session=ctx.session,
                                        reason=pending_signal.reason,
                                        risk_per_unit=sl_dist,
                                        unit_mult=unit_mult,
                                        funding_debit_rub=ZERO,
                                        funding_credit_rub=ZERO,
                                        last_msk_date=cur_msk_day,
                                        min_price=b_low,
                                        max_price=b_high,
                                        ticker=ticker,
                                        initial_margin_rub=spec.initial_margin_rub,
                                        is_futures=is_futures,
                                        spec=spec,
                                        slip_rate_series=slip_series[ticker],
                                        last_close=b_close,
                                        atr_at_entry=raw_atr,
                                        partial_tp_taken=False,
                                        entry_msk_date=cur_msk_day,
                                        signal_score=pending_signal.signal_score,
                                        is_intraday_fee_mode=is_intraday_fee_mode,
                                        stagnation_bars_override=stag_override,
                                    )
                                    opened = True
                                    # Check SL/TP on fill bar (no same-bar TP on limit fill).
                                    _manage_position_on_bar(
                                        ticker,
                                        idx,
                                        ctx,
                                        allow_same_bar_tp=not intrabar_limit_fill,
                                    )
                elif config.execution_mode == "limit_pullback":
                    unfilled_limit_orders += 1

                if not keep_pending:
                    del pendings[ticker]
                _ = opened

            # 3. Unified MTM equity snapshot, drawdown, and overlap tracking.
            eq_now = _current_equity()
            if eq_now > peak_equity:
                peak_equity = eq_now
            if peak_equity > ZERO:
                dd_rub = q2(peak_equity - eq_now)
                dd_pct = q2(dd_rub / peak_equity * HUNDRED)
                if dd_rub > max_dd_rub:
                    max_dd_rub = dd_rub
                if dd_pct > max_dd_pct:
                    max_dd_pct = dd_pct
            daily_equity[cur_msk_day] = eq_now
            prev_open = max_open_by_day.get(cur_msk_day, 0)
            if len(positions) > prev_open:
                max_open_by_day[cur_msk_day] = len(positions)

            # 4. Evaluate signals on flat tickers with no pending order.
            for ticker, idx in batch:
                if ticker in positions or ticker in pendings or idx >= bar_counts[ticker] - 1:
                    continue
                ctx = contexts_by_ticker[ticker][idx]
                signal = strategy.on_bar(ctx)
                if signal is None:
                    continue
                if signal.direction == "SHORT" and not allow_shorts[ticker]:
                    continue
                if not session_allowed(config.session_filter, ctx.session):
                    continue
                if use_gates:
                    blocked = _gate_block_reason(
                        ctx,
                        gates,
                        spread_series[ticker][idx],
                        None,
                        None,
                    )
                    if blocked is not None:
                        continue
                if config.min_atr_to_cost_ratio is not None and config.min_atr_to_cost_ratio > ZERO:
                    spec_chk = specs[ticker]
                    if ctx.atr is None or ctx.atr <= ZERO or ctx.bar.close <= ZERO:
                        blocked_by_edge_to_cost += 1
                        continue
                    _r_o, _r_h, _r_l, r_close_chk = _raw_bar_ohlc(ticker, ctx)
                    raw_atr_chk = ctx.atr / _raw_scale(ticker, ctx)
                    if spec_chk.fee_model == "fixed_rub_per_contract":
                        notional_chk = r_close_chk * spec_chk.unit_multiplier
                        rt_comm_bps = (
                            (_TWO * spec_chk.fixed_rub_per_contract / notional_chk) * _TEN_THOUSAND
                            if notional_chk > ZERO
                            else ZERO
                        )
                    else:
                        rt_comm_bps = _TWO * spec_chk.commission_pct * HUNDRED
                    rt_slip_bps = _TWO * slip_series[ticker][idx] * _TEN_THOUSAND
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
                    hold_days = config.expected_holding_days if allow_overnight else 0
                    edge_ratio = compute_edge_to_cost_ratio(
                        atr=raw_atr_chk,
                        close_price=r_close_chk,
                        round_trip_commission_bps=rt_comm_bps,
                        round_trip_slippage_bps=rt_slip_bps,
                        daily_funding_bps=daily_fund_bps,
                        expected_holding_days=hold_days,
                    )
                    if edge_ratio is None or edge_ratio < config.min_atr_to_cost_ratio:
                        blocked_by_edge_to_cost += 1
                        continue
                eff_mult = signal.risk_multiplier if signal.risk_multiplier > ZERO else ZERO
                if eff_mult <= ZERO:
                    continue
                if meta_policy_provider is not None:
                    ml_mult = meta_policy_provider(ctx, signal, spread_series[ticker][idx])
                    if ml_mult is None or ml_mult <= ZERO:
                        ml_filtered_signals_count += 1
                        continue
                    eff_mult = eff_mult * ml_mult
                next_limit_px: Decimal | None = None
                if config.execution_mode == "limit_pullback":
                    if (
                        signal.limit_price_override is not None
                        and signal.limit_price_override > ZERO
                    ):
                        next_limit_px = q4(signal.limit_price_override)
                    elif ctx.atr is not None and ctx.atr > ZERO:
                        offset = q4(config.limit_offset_atr * ctx.atr)
                        next_limit_px = (
                            q4(ctx.bar.close - offset)
                            if signal.direction == "LONG"
                            else q4(ctx.bar.close + offset)
                        )
                pendings[ticker] = _PendingEntry(
                    signal=signal,
                    signal_ctx=ctx,
                    remaining_ttl=config.limit_ttl_bars,
                    limit_px=next_limit_px,
                    risk_multiplier=eff_mult,
                )

    equity_curve: list[EquityPoint] = []
    daily_pnl: dict[str, Decimal] = {}
    daily_returns: list[Decimal] = []
    running_peak = q2(config.initial_capital_rub)
    prev_eq = q2(config.initial_capital_rub)
    for day in sorted(daily_equity):
        eq_val = q2(daily_equity[day])
        if eq_val > running_peak:
            running_peak = eq_val
        day_dd = (
            q2((eq_val - running_peak) / running_peak * HUNDRED) if running_peak > ZERO else ZERO
        )
        equity_curve.append(EquityPoint(date=day, equity_rub=eq_val, drawdown_pct=day_dd))
        daily_pnl[day] = q2(eq_val - prev_eq)
        if prev_eq > ZERO:
            daily_returns.append((eq_val - prev_eq) / prev_eq)
        prev_eq = eq_val

    active_days = sum(1 for cnt in max_open_by_day.values() if cnt >= 1)
    overlap_days = sum(1 for cnt in max_open_by_day.values() if cnt >= 2)
    concurrent_overlap_pct = (
        q2(Decimal(overlap_days) / Decimal(active_days) * HUNDRED) if active_days > 0 else ZERO
    )

    trades_count = len(all_trades)
    wins_count = sum(1 for t in all_trades if t.pnl_rub > ZERO)
    gross_pnl_rub = q2(sum((t.pnl_gross_rub for t in all_trades), ZERO))
    fees_rub = q2(sum((t.commission_rub for t in all_trades), ZERO))
    slippage_rub = q2(sum((t.slippage_cost_rub for t in all_trades), ZERO))
    funding_debit_rub = q2(sum((t.funding_debit_rub for t in all_trades), ZERO))
    funding_credit_rub = q2(sum((t.funding_credit_rub for t in all_trades), ZERO))
    funding_rub = q2(funding_debit_rub - funding_credit_rub)
    total_costs_rub = q2(fees_rub + slippage_rub + funding_rub)
    net_pnl_rub = q2(sum((t.pnl_rub for t in all_trades), ZERO))
    neg_costs = q2(fees_rub + slippage_rub + funding_debit_rub)
    stress_2x_net = q2(gross_pnl_rub - _TWO * neg_costs + funding_credit_rub)

    per_ticker_stats: dict[str, PortfolioTickerReplayStats] = {}
    for ticker in active_tickers:
        t_trades = trades_by_ticker[ticker]
        per_ticker_stats[ticker] = PortfolioTickerReplayStats(
            ticker=ticker,
            trades=t_trades,
            trades_count=len(t_trades),
            gross_pnl_rub=q2(sum((t.pnl_gross_rub for t in t_trades), ZERO)),
            fees_rub=q2(sum((t.commission_rub for t in t_trades), ZERO)),
            slippage_rub=q2(sum((t.slippage_cost_rub for t in t_trades), ZERO)),
            funding_rub=q2(sum((t.funding_cost_rub for t in t_trades), ZERO)),
            funding_debit_rub=q2(sum((t.funding_debit_rub for t in t_trades), ZERO)),
            funding_credit_rub=q2(sum((t.funding_credit_rub for t in t_trades), ZERO)),
            net_pnl_rub=q2(sum((t.pnl_rub for t in t_trades), ZERO)),
            roll_costs_rub=roll_costs_by_ticker.get(ticker, ZERO),
            roll_count=roll_count_by_ticker.get(ticker, 0),
        )

    daily_sharpe, daily_t_stat = compute_daily_equity_stats(daily_returns)
    return PortfolioReplayResult(
        initial_capital_rub=q2(config.initial_capital_rub),
        final_equity_rub=q2(cash),
        trades_count=trades_count,
        wins_count=wins_count,
        gross_pnl_rub=gross_pnl_rub,
        fees_rub=fees_rub,
        slippage_rub=slippage_rub,
        funding_rub=funding_rub,
        funding_debit_rub=funding_debit_rub,
        funding_credit_rub=funding_credit_rub,
        total_costs_rub=total_costs_rub,
        net_pnl_rub=net_pnl_rub,
        stress_2x_net_pnl_rub=stress_2x_net,
        max_dd_pct=q2(max_dd_pct),
        max_dd_rub=q2(max_dd_rub),
        rejected_portfolio_heat=rejected_portfolio_heat,
        rejected_cluster_cap=rejected_cluster_cap,
        dd_throttle_triggers=dd_throttle_triggers,
        unfilled_limit_orders=unfilled_limit_orders,
        ml_filtered_signals_count=ml_filtered_signals_count,
        blocked_by_edge_to_cost=blocked_by_edge_to_cost,
        active_days=active_days,
        overlap_days=overlap_days,
        concurrent_overlap_pct=concurrent_overlap_pct,
        roll_costs_rub=total_roll_costs_rub,
        roll_count=total_roll_count,
        daily_returns=daily_returns,
        daily_pnl=daily_pnl,
        daily_sharpe=daily_sharpe,
        daily_t_stat=daily_t_stat,
        equity_curve=equity_curve,
        trades=all_trades,
        per_ticker=per_ticker_stats,
    )
