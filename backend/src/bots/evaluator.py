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

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Literal

from pydantic import Field, field_validator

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
from src.domain.instruments import InstrumentSpec, get_instrument_spec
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

ExitReason = Literal["TP", "SL", "TIME_EXIT"]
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
    short_borrow_bps_per_day: Decimal | None = None
    fixed_rub_per_contract: Decimal | None = None
    fee_model: Literal["percent_notional", "fixed_rub_per_contract"] | None = None
    instrument_spec: InstrumentSpec | None = None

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

    def resolved_spec(self) -> InstrumentSpec:
        """Return the active :class:`InstrumentSpec` honoring explicit ReplayConfig overrides."""
        if self.instrument_spec is not None:
            updates: dict[str, object] = {}
            if self.fee_model is not None:
                updates["fee_model"] = self.fee_model
            if self.fixed_rub_per_contract is not None:
                updates["fixed_rub_per_contract"] = self.fixed_rub_per_contract
            if self.overnight_funding_bps_per_day is not None:
                updates["overnight_funding_bps_per_day"] = self.overnight_funding_bps_per_day
            if self.short_borrow_bps_per_day is not None:
                updates["short_borrow_bps_per_day"] = self.short_borrow_bps_per_day
            return (
                self.instrument_spec.model_copy(update=updates) if updates else self.instrument_spec
            )
        return get_instrument_spec(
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
    funding_cost_rub: Decimal = ZERO
    last_msk_date: str = ""
    min_price: Decimal = ZERO
    max_price: Decimal = ZERO


@dataclass(slots=True)
class _PendingEntry:
    signal: Signal
    signal_ctx: BarContext
    remaining_ttl: int
    limit_px: Decimal | None = None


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
    is_futures = spec.asset_class == "forts_futures"
    price_step = spec.price_step
    funding_bps_per_day = spec.overnight_funding_bps_per_day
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

            # 0. Charge overnight funding / equity short-borrow on MSK date rollovers.
            if (
                pos is not None
                and allow_overnight
                and pos.last_msk_date
                and pos.last_msk_date != cur_msk_day
            ):
                daily_carry_bps = funding_bps_per_day
                if not is_futures and pos.direction == "SHORT":
                    daily_carry_bps = daily_carry_bps + short_borrow_bps_per_day
                if daily_carry_bps > ZERO:
                    prev_date = datetime.fromisoformat(pos.last_msk_date).date()
                    days_elapsed = max(1, (cur_msk_date - prev_date).days)
                    ref_notional = q2(bar.open * pos.unit_mult)
                    day_funding = q2(
                        ref_notional * (daily_carry_bps / _TEN_THOUSAND) * Decimal(days_elapsed)
                    )
                    pos.funding_cost_rub = q2(pos.funding_cost_rub + day_funding)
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
                        risk_per_lot = sl_dist * lot_unit_mult
                        lots_by_risk = int(
                            (planned_risk_rub / risk_per_lot).to_integral_value(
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
                                funding_cost_rub=ZERO,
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
                    if (
                        config.execution_mode == "limit_pullback"
                        and ctx.atr is not None
                        and ctx.atr > ZERO
                    ):
                        offset = q4(config.limit_offset_atr * ctx.atr)
                        next_limit_px = (
                            q4(ctx.bar.close - offset)
                            if signal.direction == "LONG"
                            else q4(ctx.bar.close + offset)
                        )
                    pending = _PendingEntry(
                        signal=signal,
                        signal_ctx=ctx,
                        remaining_ttl=config.limit_ttl_bars,
                        limit_px=next_limit_px,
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
    # Stress 2× test: doubles ALL cost legs (fees × 2, slippage × 2, funding/borrow × 2)
    # so stress_2x_net_pnl_rub = gross_pnl_rub − 2 × (fees + slippage + funding).
    stress_2x_net_pnl_rub = q2(gross_pnl_rub - _TWO * total_costs_rub)
    stress_r_values: list[Decimal] = []
    for trade in trades:
        if trade.risk_rub > ZERO:
            trade_stress = q2(trade.pnl_gross_rub - _TWO * trade.total_costs_rub)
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
