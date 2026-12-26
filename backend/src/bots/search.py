"""Stage 11 mass strategy search: Grid/Random trials + Walk-Forward IS/OOS with embargo.

Anti-overfitting invariants
---------------------------
* every candidate is scored on rolling Walk-Forward folds ``train (IS) → embargo → test
  (OOS)``; the embargo gap removes overlapping-barrier leakage between the windows;
* indicators are causal (:class:`~src.bots.strategies.BarContext` at index ``i`` never
  reads a bar ``> i``), therefore the IS window cannot see a single future candle;
* verdicts are driven by the OOS window only: an IS-only «красавец» is rejected as
  ``REJECTED_OVERFIT`` and a positive gross edge eaten by costs is ``REJECTED_COSTS``.

All money/R math is pure :class:`decimal.Decimal` and delegated to
:mod:`src.bots.evaluator` — the search module only slices history and scores.
"""

from __future__ import annotations

import random
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any, Literal

from pydantic import Field, field_validator

from src.bots.evaluator import (
    ExecutionMode,
    GateConfig,
    PortfolioReplayConfig,
    ReplayConfig,
    SignalFunnel,
    StrategyReplayResult,
    compute_avg_pairwise_corr,
    compute_daily_equity_stats,
    run_portfolio_replay,
    run_strategy_replay,
    stress_2x_trade_net,
)
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    MSK_TZ,
    SESSION_FILTERS,
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    BreakoutRetestStrategy,
    CompositeRegimeOrchestratorStrategy,
    DipBuySweepStrategy,
    DonchianBreakoutStrategy,
    ExhaustionReversionStrategy,
    KeltnerImpulseStrategy,
    MeanReversionZScoreStrategy,
    OrbRvolStrategy,
    RegimeSwingPullbackStrategy,
    SessionFilter,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.domain.instruments import FundingPreset
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, Timeframe, q2, q4
from src.domain.risk_engine import parse_strict_decimal
from src.ml.meta_labeling import (
    MetaLabelMode,
    MetaModelKind,
    collect_purged_train_events,
    make_meta_policy_provider,
    train_meta_model_from_samples,
)

SearchVerdict = Literal[
    "PROMOTED_SHADOW",
    "CANDIDATE_WATCH",
    "REJECTED_OVERFIT",
    "REJECTED_COSTS",
]
SearchPreset = Literal["conservative_shadow", "watch_discovery", "diagnostics"]
SEARCH_VERDICTS: tuple[str, ...] = (
    "PROMOTED_SHADOW",
    "CANDIDATE_WATCH",
    "REJECTED_OVERFIT",
    "REJECTED_COSTS",
)
SEARCH_PRESETS: tuple[str, ...] = ("conservative_shadow", "watch_discovery", "diagnostics")

DEFAULT_TICKERS: tuple[str, ...] = ("SBER", "LKOH", "T", "GAZP")
DEFAULT_TIMEFRAMES: tuple[Timeframe, ...] = (Timeframe.M5, Timeframe.M15, Timeframe.H1)
DEFAULT_TP_OPTIONS: tuple[Decimal, ...] = (Decimal("2.5"), Decimal("3.5"), Decimal("5.0"))
DEFAULT_SL_OPTIONS: tuple[Decimal, ...] = (Decimal("1.5"), Decimal("2.0"), Decimal("2.5"))
DEFAULT_TIME_EXIT_OPTIONS: tuple[int, ...] = (12, 24, 48)
DEFAULT_SWING_TP_OPTIONS: tuple[Decimal, ...] = (Decimal("3.0"), Decimal("4.5"), Decimal("6.0"))
DEFAULT_SWING_SL_OPTIONS: tuple[Decimal, ...] = (Decimal("1.5"), Decimal("2.0"), Decimal("2.5"))
DEFAULT_SWING_TIME_EXIT_OPTIONS: tuple[int, ...] = (12, 24, 48)
DEFAULT_H4_TIME_EXIT_OPTIONS: tuple[int, ...] = (12, 24, 48)
DEFAULT_D1_TIME_EXIT_OPTIONS: tuple[int, ...] = (5, 10, 20)
DEFAULT_RVOL_OPTIONS: tuple[Decimal, ...] = (Decimal("1.2"), Decimal("1.5"), Decimal("2.0"))
DEFAULT_ZSCORE_OPTIONS: tuple[Decimal, ...] = (Decimal("1.5"), Decimal("2.0"), Decimal("2.5"))
_DEFAULT_SQUEEZE_RVOL_MIN = Decimal("1.1")
MIN_STABILITY_PCT = Decimal("50.00")
MIN_NEIGHBORHOOD_PCT = Decimal("50.00")
DEFAULT_MIN_OOS_TRADES_FOR_SHADOW = 25
DEFAULT_MIN_OOS_T_STAT = Decimal("1.65")
MAX_CANDIDATES_IN_REPORT = 24
_MAX_COST_PENALTY_PCT = Decimal("500")
_DEFAULT_RVOL_MIN = Decimal("1.5")
_DEFAULT_ZSCORE = Decimal("2.0")


class WalkForwardError(ValueError):
    """Raised when history is too short to build even a single Walk-Forward fold."""


class SearchFilterConfig(DecimalModel):
    """Stage 11.2 tunable promotion filters applied to every Walk-Forward candidate.

    Filters never delete a candidate from the report: they only produce
    ``filter_reasons`` explaining why a candidate did not pass the promotion
    gate (so the UI can still inspect «почти дошедших»).
    """

    min_trades: int = Field(default=5, ge=1, le=500)
    min_oos_trades: int = Field(default=4, ge=0, le=500)
    min_oos_trades_for_shadow: int = Field(default=0, ge=0, le=500)
    min_distinct_days_oos: int = Field(default=2, ge=0, le=200)
    min_folds_positive: int = Field(default=1, ge=0, le=10)
    max_fees_to_gross_pct: Decimal = Decimal("80.00")
    min_oos_is_ratio: Decimal = Decimal("0.25")
    max_is_oos_delta: Decimal = Decimal("0.60")
    min_oos_t_stat: Decimal = ZERO
    exclude_cost_dominated: bool = True
    require_positive_stress_2x: bool = False
    require_stat_guards: bool = False

    @field_validator(
        "max_fees_to_gross_pct",
        "min_oos_is_ratio",
        "max_is_oos_delta",
        "min_oos_t_stat",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("max_fees_to_gross_pct")
    @classmethod
    def _validate_fees(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("max_fees_to_gross_pct должен быть больше нуля.")
        return value

    @field_validator("min_oos_is_ratio", "max_is_oos_delta", "min_oos_t_stat")
    @classmethod
    def _validate_non_negative(cls, value: Decimal, info: object) -> Decimal:
        if value < ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} не может быть отрицательным.")
        return value


def preset_filter_config(preset: str | None) -> SearchFilterConfig | None:
    """Return the canonical :class:`SearchFilterConfig` for a UI preset."""
    if preset is None:
        return None
    if preset == "conservative_shadow":
        return SearchFilterConfig(
            min_trades=12,
            min_oos_trades=10,
            min_oos_trades_for_shadow=DEFAULT_MIN_OOS_TRADES_FOR_SHADOW,
            min_distinct_days_oos=5,
            min_folds_positive=2,
            max_fees_to_gross_pct=Decimal("60.00"),
            min_oos_is_ratio=Decimal("0.50"),
            max_is_oos_delta=Decimal("0.30"),
            min_oos_t_stat=DEFAULT_MIN_OOS_T_STAT,
            exclude_cost_dominated=True,
            require_positive_stress_2x=True,
            require_stat_guards=True,
        )
    if preset == "watch_discovery":
        return SearchFilterConfig(
            min_trades=5,
            min_oos_trades=4,
            min_oos_trades_for_shadow=DEFAULT_MIN_OOS_TRADES_FOR_SHADOW,
            min_distinct_days_oos=2,
            min_folds_positive=1,
            max_fees_to_gross_pct=Decimal("80.00"),
            min_oos_is_ratio=Decimal("0.25"),
            max_is_oos_delta=Decimal("0.60"),
            min_oos_t_stat=DEFAULT_MIN_OOS_T_STAT,
            exclude_cost_dominated=True,
            require_positive_stress_2x=False,
            require_stat_guards=True,
        )
    if preset == "diagnostics":
        return SearchFilterConfig(
            min_trades=1,
            min_oos_trades=0,
            min_oos_trades_for_shadow=0,
            min_distinct_days_oos=0,
            min_folds_positive=0,
            max_fees_to_gross_pct=Decimal("500.00"),
            min_oos_is_ratio=Decimal("0.00"),
            max_is_oos_delta=Decimal("100.00"),
            min_oos_t_stat=ZERO,
            exclude_cost_dominated=False,
            require_positive_stress_2x=False,
            require_stat_guards=False,
        )
    raise ValueError(
        f"Неизвестный пресет фильтров: {preset}. Разрешены: {', '.join(SEARCH_PRESETS)}."
    )


def resolve_filter_config(request: BotSearchRequest) -> SearchFilterConfig:
    """Merge the optional ``preset`` with explicitly provided ``filters``.

    * nothing specified → a Stage 11-compatible config derived from the legacy request
      thresholds (``min_trades``, ``min_days``, ``cost_dominated_pct``) so old runs and
      auto-promotion keep their exact semantics;
    * only ``preset`` → the preset config;
    * only ``filters`` → those filters (unspecified fields fall back to
      :class:`SearchFilterConfig` defaults);
    * both → preset as the base, with only the explicitly set filter fields overriding it.
    """
    preset_cfg = preset_filter_config(request.preset)
    if request.filters is None:
        if preset_cfg is not None:
            return preset_cfg
        return SearchFilterConfig(
            min_trades=request.min_trades,
            min_oos_trades=request.min_trades,
            min_oos_trades_for_shadow=0,
            min_distinct_days_oos=request.min_days,
            min_folds_positive=0,
            max_fees_to_gross_pct=request.cost_dominated_pct,
            min_oos_is_ratio=ZERO,
            max_is_oos_delta=Decimal("1000"),
            min_oos_t_stat=ZERO,
            exclude_cost_dominated=True,
            require_positive_stress_2x=False,
            require_stat_guards=False,
        )
    if preset_cfg is None:
        return request.filters
    overrides = request.filters.model_dump(include=set(request.filters.model_fields_set))
    merged = preset_cfg.model_dump()
    merged.update(overrides)
    return SearchFilterConfig.model_validate(merged)


class BotSearchRequest(DecimalModel):
    """Request payload for ``POST /api/v1/bots/search`` (mass Walk-Forward run)."""

    tickers: list[str] = Field(default_factory=lambda: list(DEFAULT_TICKERS))
    timeframes: list[Timeframe] = Field(default_factory=lambda: list(DEFAULT_TIMEFRAMES))
    strategies: list[str] | None = None
    bars: int = Field(default=4000, ge=120, le=20000)
    max_trials: int = Field(default=96, ge=1, le=2000)
    folds: int = Field(default=3, ge=1, le=6)
    embargo_bars: int = Field(default=20, ge=0, le=1000)
    min_train_bars: int = Field(default=120, ge=30, le=5000)
    min_test_bars: int = Field(default=60, ge=20, le=5000)
    initial_capital_rub: Decimal = Decimal("1000000.00")
    risk_per_trade_pct: Decimal = Decimal("1.00")
    base_slippage_pct: Decimal = Decimal("0.02")
    commission_pct_options: list[Decimal] = Field(default_factory=lambda: [Decimal("0.05")])
    session_filters: list[str] | None = None
    tp_atr_options: list[Decimal] | None = None
    sl_atr_options: list[Decimal] | None = None
    time_exit_options: list[int] | None = None
    rvol_options: list[Decimal] | None = None
    zscore_options: list[Decimal] | None = None
    min_trades: int = Field(default=8, ge=2, le=500)
    min_days: int = Field(default=3, ge=1, le=200)
    min_expectancy_r: Decimal = Decimal("0.05")
    max_dd_pct: Decimal = Decimal("12.00")
    cost_dominated_pct: Decimal = Decimal("80.00")
    max_degradation_pct: Decimal = Decimal("50.00")
    use_gates: bool = True
    auto_promote: bool = False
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
    max_concurrent_positions: int = Field(default=4, ge=1, le=50)
    max_portfolio_risk_pct: Decimal = Decimal("4.00")
    enable_meta_labeling: MetaLabelMode = "off"
    meta_model_kind: MetaModelKind = "l2_logistic"
    meta_min_prob: Decimal = Decimal("0.50")
    seed: int = Field(default=42, ge=0, le=2_000_000_000)
    filters: SearchFilterConfig | None = None
    preset: SearchPreset | None = None

    @field_validator("meta_min_prob", mode="before")
    @classmethod
    def _parse_meta_min_prob(cls, value: object) -> Decimal:
        parsed = parse_strict_decimal(value, field_name="meta_min_prob")
        if parsed is None:
            raise ValueError("meta_min_prob должен быть числом в [0, 1].")
        if parsed < ZERO or parsed > Decimal("1"):
            raise ValueError("meta_min_prob должен быть в [0, 1].")
        return parsed

    @field_validator("tickers", mode="before")
    @classmethod
    def _normalize_tickers(cls, value: object) -> list[str]:
        raw_items: list[object]
        if isinstance(value, str):
            raw_items = [*value.split(",")]
        elif isinstance(value, list | tuple):
            raw_items = list(value)
        else:
            raise ValueError("tickers должен быть списком тикеров.")
        clean: list[str] = []
        for item in raw_items:
            ticker = str(item).upper().strip()
            if ticker and ticker not in clean:
                clean.append(ticker)
        if not clean:
            raise ValueError("tickers не может быть пустым.")
        return clean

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

    @field_validator("session_filters")
    @classmethod
    def _validate_session_filters(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        clean: list[str] = []
        for raw in value:
            name = str(raw).strip()
            if name not in SESSION_FILTERS:
                raise ValueError(
                    f"Неизвестный фильтр сессии: {name}. Разрешены: {', '.join(SESSION_FILTERS)}."
                )
            if name not in clean:
                clean.append(name)
        if not clean:
            raise ValueError("session_filters не может быть пустым списком.")
        return clean

    @field_validator("timeframes")
    @classmethod
    def _validate_timeframes(cls, value: list[Timeframe]) -> list[Timeframe]:
        if not value:
            raise ValueError("timeframes не может быть пустым списком.")
        return value

    @field_validator(
        "initial_capital_rub",
        "risk_per_trade_pct",
        "base_slippage_pct",
        "min_expectancy_r",
        "max_dd_pct",
        "cost_dominated_pct",
        "max_degradation_pct",
        "limit_offset_atr",
        "overnight_funding_bps_per_day",
        "long_funding_bps_per_day",
        "short_funding_bps_per_day",
        "short_borrow_bps_per_day",
        "max_portfolio_risk_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator(
        "commission_pct_options",
        "tp_atr_options",
        "sl_atr_options",
        "rvol_options",
        "zscore_options",
        mode="before",
    )
    @classmethod
    def _parse_decimal_options(cls, value: Any, info: object) -> list[Decimal] | None:
        if value is None:
            return None
        name = str(getattr(info, "field_name", "value"))
        if not isinstance(value, list | tuple):
            raise ValueError(f"{name} должен быть списком.")
        parsed: list[Decimal] = []
        for item in value:
            dec = parse_strict_decimal(item, field_name=name)
            if dec is None:
                continue
            if name == "commission_pct_options":
                if dec < ZERO or dec >= HUNDRED:
                    raise ValueError("commission_pct_options должен быть в [0, 100).")
            elif dec <= ZERO:
                raise ValueError(f"{name} должен быть больше нуля.")
            if dec not in parsed:
                parsed.append(dec)
        if not parsed:
            raise ValueError(f"{name} не может быть пустым списком.")
        return parsed

    @field_validator("initial_capital_rub", "risk_per_trade_pct", "max_dd_pct")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть больше нуля.")
        return value

    @field_validator("cost_dominated_pct")
    @classmethod
    def _validate_cost_pct(cls, value: Decimal) -> Decimal:
        if value <= ZERO or value > HUNDRED:
            raise ValueError("cost_dominated_pct должен быть в (0, 100].")
        return value


class CandidateParams(DecimalModel):
    """One parameter set of a mass-search trial over a Stage 10 base strategy."""

    strategy_id: str
    tp_atr_mult: Decimal
    sl_atr_mult: Decimal
    time_exit_bars: int
    session_filter: SessionFilter = "all"
    rvol_min: Decimal | None = None
    zscore_threshold: Decimal | None = None
    commission_pct: Decimal = Decimal("0.05")


class WalkForwardFold(DecimalModel):
    """Index boundaries of one ``train → embargo → test`` Walk-Forward window."""

    fold_index: int
    train_start: int
    train_end: int
    embargo_bars: int
    test_start: int
    test_end: int
    train_start_ts: str | None = None
    train_end_ts: str | None = None
    test_start_ts: str | None = None
    test_end_ts: str | None = None


class FoldMetrics(DecimalModel):
    """IS vs OOS metrics of a single Walk-Forward fold."""

    fold_index: int
    is_trades: int = 0
    oos_trades: int = 0
    is_expectancy_r: Decimal | None = None
    oos_expectancy_r: Decimal | None = None
    is_net_pnl_rub: Decimal = ZERO
    oos_net_pnl_rub: Decimal = ZERO
    is_gross_pnl_rub: Decimal = ZERO
    oos_gross_pnl_rub: Decimal = ZERO
    is_fees_to_gross_pct: Decimal | None = None
    oos_fees_to_gross_pct: Decimal | None = None
    is_max_dd_pct: Decimal = ZERO
    oos_max_dd_pct: Decimal = ZERO
    is_cost_dominated: bool = False
    oos_cost_dominated: bool = False
    is_win_rate_pct: Decimal | None = None
    oos_win_rate_pct: Decimal | None = None
    is_days: int = 0
    oos_days: int = 0
    oos_profitable_days: int = 0
    is_distinct_days: int = 0
    oos_distinct_days: int = 0
    is_stress_2x_net_pnl_rub: Decimal = ZERO
    oos_stress_2x_net_pnl_rub: Decimal = ZERO


class ReasonCount(DecimalModel):
    """Aggregated rejection/filter reason with its code and occurrence count."""

    code: str
    label: str = ""
    count: int = 0


class SearchBreakdownRow(DecimalModel):
    """Portfolio summary of evaluated trials grouped by strategy / timeframe / ticker."""

    key: str
    trials: int = 0
    promoted_shadow: int = 0
    candidate_watch: int = 0
    rejected_overfit: int = 0
    rejected_costs: int = 0
    cost_dominated: int = 0
    best_score: Decimal | None = None
    oos_trades: int = 0
    oos_net_pnl_rub: Decimal = ZERO
    oos_expectancy_r: Decimal | None = None
    stress_2x_net_pnl_rub: Decimal = ZERO
    top_rejection_reasons: list[ReasonCount] = Field(default_factory=list)


class SearchBreakdowns(DecimalModel):
    """Search report breakdowns: by strategy, timeframe, ticker + top rejections."""

    by_strategy: list[SearchBreakdownRow] = Field(default_factory=list)
    by_timeframe: list[SearchBreakdownRow] = Field(default_factory=list)
    by_ticker: list[SearchBreakdownRow] = Field(default_factory=list)
    top_rejection_reasons: list[ReasonCount] = Field(default_factory=list)


class SearchFunnelSummary(DecimalModel):
    """Pooled signal funnel of the search run (OOS windows of all candidates)."""

    candidates: int = 0
    raw_signals_count: int = 0
    blocked_by_session: int = 0
    blocked_by_spread_atr: int = 0
    blocked_by_news_shock: int = 0
    blocked_by_ml_gate: int = 0
    blocked_by_risk_or_cooldown: int = 0
    executed_trades_count: int = 0
    by_strategy: dict[str, SignalFunnel] = Field(default_factory=dict)
    top_filter_reasons: list[ReasonCount] = Field(default_factory=list)


class TrialSummary(DecimalModel):
    """Compact row of one evaluated trial (persisted in ``bot_trials``)."""

    candidate_id: str
    strategy_id: str
    ticker: str
    timeframe: Timeframe
    verdict: SearchVerdict
    composite_score: Decimal = ZERO
    is_trades: int = 0
    oos_trades: int = 0
    is_expectancy_r: Decimal | None = None
    oos_expectancy_r: Decimal | None = None
    is_net_pnl_rub: Decimal = ZERO
    oos_net_pnl_rub: Decimal = ZERO
    oos_gross_pnl_rub: Decimal = ZERO
    oos_fees_to_gross_pct: Decimal | None = None
    cost_dominated: bool = False
    oos_max_dd_pct: Decimal = ZERO
    stability_pct: Decimal = ZERO
    verdict_reason_ru: str = ""
    tp_atr_mult: Decimal
    sl_atr_mult: Decimal
    time_exit_bars: int
    session_filter: SessionFilter = "all"
    rvol_min: Decimal | None = None
    zscore_threshold: Decimal | None = None
    commission_pct: Decimal = Decimal("0.05")


class CandidateResult(DecimalModel):
    """Full verdict of one Walk-Forward trial including per-fold IS/OOS metrics."""

    candidate_id: str
    ticker: str
    timeframe: Timeframe
    params: CandidateParams
    verdict: SearchVerdict
    verdict_reason_ru: str
    composite_score: Decimal = ZERO
    penalties: list[str] = Field(default_factory=list)
    folds: list[FoldMetrics] = Field(default_factory=list)
    fold_boundaries: list[WalkForwardFold] = Field(default_factory=list)
    is_trades: int = 0
    oos_trades: int = 0
    is_expectancy_r: Decimal | None = None
    oos_expectancy_r: Decimal | None = None
    is_net_pnl_rub: Decimal = ZERO
    oos_net_pnl_rub: Decimal = ZERO
    is_gross_pnl_rub: Decimal = ZERO
    oos_gross_pnl_rub: Decimal = ZERO
    is_fees_to_gross_pct: Decimal | None = None
    oos_fees_to_gross_pct: Decimal | None = None
    is_max_dd_pct: Decimal = ZERO
    oos_max_dd_pct: Decimal = ZERO
    cost_dominated: bool = False
    is_cost_dominated: bool = False
    cost_flag: str = "OK"
    stability_pct: Decimal = ZERO
    daily_win_pct: Decimal | None = None
    degradation_pct: Decimal | None = None
    is_days: int = 0
    oos_days: int = 0
    bars_used: int = 0
    fold_count: int = 0
    # Stage 11.2 diagnostics: filters, day/fold distribution, tails, excursions, stress.
    filter_reasons: list[str] = Field(default_factory=list)
    passes_filters: bool = True
    is_distinct_trading_days: int = 0
    oos_distinct_trading_days: int = 0
    folds_with_trades: int = 0
    folds_positive_net: int = 0
    max_single_fold_pnl_share_pct: Decimal | None = None
    median_r: Decimal | None = None
    p25_r: Decimal | None = None
    p75_r: Decimal | None = None
    max_consecutive_losses: int = 0
    max_consecutive_wins: int = 0
    avg_mae_r: Decimal | None = None
    avg_mfe_r: Decimal | None = None
    stress_2x_net_pnl_rub: Decimal = ZERO
    stress_2x_expectancy_r: Decimal | None = None
    stress_2x_positive: bool = False
    is_funnel: SignalFunnel = Field(default_factory=SignalFunnel)
    oos_funnel: SignalFunnel = Field(default_factory=SignalFunnel)
    asset_class: str = "moex_equity"
    fee_model: str = "percent_notional"
    allow_overnight: bool = False
    unfilled_limit_orders: int = 0
    oos_fees_rub: Decimal = ZERO
    oos_slippage_rub: Decimal = ZERO
    funding_rub: Decimal = ZERO
    # Block 2 statistical guards & OOS robustness diagnostics (strict Decimal).
    net_pnl_ex_top1_rub: Decimal = ZERO
    top1_trade_share_pct: Decimal | None = None
    outlier_dependent: bool = False
    positive_oos_folds: int = 0
    total_oos_folds: int = 0
    worst_fold_net_rub: Decimal | None = None
    fold_unstable: bool = False
    oos_t_stat: Decimal | None = None
    oos_deflated_t_stat: Decimal | None = None
    n_trials_adjusted: int = 1
    stat_insignificant: bool = False
    neighborhood_positive: int = 0
    neighborhood_total: int = 0
    neighborhood_positive_pct: Decimal | None = None
    isolated_peak: bool = False

    def to_summary(self) -> TrialSummary:
        """Return the compact trial row persisted next to the candidate."""
        return TrialSummary(
            candidate_id=self.candidate_id,
            strategy_id=self.params.strategy_id,
            ticker=self.ticker,
            timeframe=self.timeframe,
            verdict=self.verdict,
            composite_score=self.composite_score,
            is_trades=self.is_trades,
            oos_trades=self.oos_trades,
            is_expectancy_r=self.is_expectancy_r,
            oos_expectancy_r=self.oos_expectancy_r,
            is_net_pnl_rub=self.is_net_pnl_rub,
            oos_net_pnl_rub=self.oos_net_pnl_rub,
            oos_gross_pnl_rub=self.oos_gross_pnl_rub,
            oos_fees_to_gross_pct=self.oos_fees_to_gross_pct,
            cost_dominated=self.cost_dominated,
            oos_max_dd_pct=self.oos_max_dd_pct,
            stability_pct=self.stability_pct,
            verdict_reason_ru=self.verdict_reason_ru,
            tp_atr_mult=self.params.tp_atr_mult,
            sl_atr_mult=self.params.sl_atr_mult,
            time_exit_bars=self.params.time_exit_bars,
            session_filter=self.params.session_filter,
            rvol_min=self.params.rvol_min,
            zscore_threshold=self.params.zscore_threshold,
            commission_pct=self.params.commission_pct,
        )


class SearchReport(DecimalModel):
    """Result of one mass Walk-Forward run (trials, verdicts, cost diagnostics)."""

    run_id: str
    created_at: str
    tickers: list[str]
    timeframes: list[str]
    folds_requested: int
    embargo_bars: int
    trials_total: int = 0
    trials_evaluated: int = 0
    trials_skipped: int = 0
    skipped_datasets: list[str] = Field(default_factory=list)
    promoted_shadow: int = 0
    candidate_watch: int = 0
    rejected_overfit: int = 0
    rejected_costs: int = 0
    cost_dominated_trials: int = 0
    cost_dominated_pairs: list[str] = Field(default_factory=list)
    oos_survivors: int = 0
    duration_ms: int = 0
    preset: str | None = None
    filter_config: SearchFilterConfig = Field(default_factory=SearchFilterConfig)
    funnel_summary: SearchFunnelSummary = Field(default_factory=SearchFunnelSummary)
    breakdowns: SearchBreakdowns = Field(default_factory=SearchBreakdowns)
    candidates: list[CandidateResult] = Field(default_factory=list)
    trials: list[TrialSummary] = Field(default_factory=list)


_ONE = Decimal("1")
_TWO = Decimal("2")
_P25 = Decimal("0.25")
_P50 = Decimal("0.50")
_P75 = Decimal("0.75")
MAX_TRIALS_IN_REPORT = 64


@dataclass(frozen=True, slots=True)
class _TrialSpec:
    """One grid point: dataset (ticker + timeframe) and its parameter set."""

    ticker: str
    timeframe: Timeframe
    params: CandidateParams


def build_strategy(params: CandidateParams) -> BotStrategy:
    """Instantiate a base strategy with the candidate thresholds applied."""
    strategy_id = params.strategy_id
    if strategy_id == "orb_rvol":
        return OrbRvolStrategy(rvol_min=params.rvol_min or _DEFAULT_RVOL_MIN)
    if strategy_id == "mean_reversion_zscore":
        return MeanReversionZScoreStrategy(std_mult=params.zscore_threshold or _DEFAULT_ZSCORE)
    if strategy_id == "dip_buy_sweep":
        return DipBuySweepStrategy(volume_spike_mult=params.rvol_min or _DEFAULT_RVOL_MIN)
    if strategy_id == "vwap_pullback":
        return STRATEGIES_BY_ID["vwap_pullback"]
    if strategy_id == "donchian_breakout":
        return DonchianBreakoutStrategy()
    if strategy_id == "volatility_squeeze":
        return VolatilitySqueezeStrategy(rvol_min=params.rvol_min or _DEFAULT_SQUEEZE_RVOL_MIN)
    if strategy_id == "regime_swing_pullback":
        return RegimeSwingPullbackStrategy()
    if strategy_id == "keltner_impulse":
        return KeltnerImpulseStrategy()
    if strategy_id == "exhaustion_reversion":
        return ExhaustionReversionStrategy()
    if strategy_id == "breakout_retest":
        return BreakoutRetestStrategy(rvol_min=params.rvol_min or Decimal("1.0"))
    if strategy_id == "composite_regime_orchestrator":
        return CompositeRegimeOrchestratorStrategy()
    if strategy_id == "adaptive_multi_layer_swing":
        return STRATEGIES_BY_ID["adaptive_multi_layer_swing"]
    if strategy_id == "neo_intraday_momentum":
        return STRATEGIES_BY_ID["neo_intraday_momentum"]
    if strategy_id == "bond_carry_rotation":
        return STRATEGIES_BY_ID["bond_carry_rotation"]
    if strategy_id == "passive_pullback_reversion":
        return STRATEGIES_BY_ID["passive_pullback_reversion"]
    if strategy_id in (
        "tqbr_ibs_mean_reversion",
        "tqbr_cross_sectional_momentum",
        "forts_carry_trend",
        "pairs_zscore_reversion",
        "forts_tsmom_continuous",
        "forts_parabolic_short_carry",
        "tactical_dated_vol_breakout",
        "tactical_asymmetric_carry_trend",
        "tactical_intraday_e2c_impulse",
        "structural_ofz_curve_rotation",
        "structural_vdo_carry_shield",
        "structural_perp_short_carry_trend",
        "structural_cross_asset_dispersion",
    ):
        return STRATEGIES_BY_ID[strategy_id]
    raise ValueError(f"Неизвестная стратегия бота: {strategy_id}")


def candidate_rank_key(
    item: CandidateResult,
) -> tuple[int, int, int, int, Decimal, str, str, str, str]:
    """Canonical ranking key keeping live OOS samples above zero-trade candidates.

    Priority (descending on the first 5 elements):
    ``(passes_filters, oos_trades > 0, passes_stress_2x, not cost_dominated, composite_score)``.
    """
    return (
        -(1 if item.passes_filters else 0),
        -(1 if item.oos_trades > 0 else 0),
        -(1 if item.stress_2x_positive else 0),
        -(0 if item.cost_dominated else 1),
        -item.composite_score,
        item.ticker,
        item.timeframe.value,
        item.params.strategy_id,
        item.candidate_id,
    )


def resolve_embargo_bars(
    timeframe: Timeframe,
    max_time_exit_bars: int,
    requested: int,
    *,
    explicit: bool = False,
) -> int:
    """Resolve Walk-Forward embargo gap preventing barrier overlap without wasting ``1d`` history.

    * Explicit caller values (``embargo_bars`` passed directly) are preserved verbatim.
    * Automatic values for swing horizons (``4h`` / ``1d``) enforce ``max(5, max_time_exit_bars)``
      so positions never leak across IS→OOS while avoiding burning excess daily bars.
    """
    if explicit:
        return max(0, requested)
    if timeframe in (Timeframe.H4, Timeframe.D1):
        return max(5, max_time_exit_bars)
    return max(5, requested)


def filter_contexts_by_session(
    contexts: Sequence[BarContext],
    session_filter: SessionFilter,
) -> list[BarContext]:
    """Keep only the MSK sessions allowed by the candidate's session filter."""
    if session_filter == "all":
        return list(contexts)
    if session_filter == "main_only":
        return [ctx for ctx in contexts if ctx.session == "main"]
    return [ctx for ctx in contexts if ctx.session != "evening"]


def build_walk_forward_folds(
    bars: int,
    *,
    folds: int = 3,
    embargo_bars: int = 20,
    min_train_bars: int = 120,
    min_test_bars: int = 60,
) -> list[WalkForwardFold]:
    """Split ``bars`` into rolling ``train → embargo → test`` Walk-Forward folds.

    Fold ``i`` trains on segment ``i`` and tests on segment ``i + 1``; the gap of
    ``embargo_bars`` bars between them removes overlapping-barrier leakage. When the
    requested number of folds does not fit into the history the fold count is reduced
    deterministically; if even one fold does not fit a :class:`WalkForwardError` is raised.
    """
    if folds < 1:
        raise ValueError("folds должен быть >= 1.")
    if embargo_bars < 0:
        raise ValueError("embargo_bars не может быть отрицательным.")
    min_block = max(min_train_bars, min_test_bars)
    effective_folds = 0
    block = 0
    for candidate_folds in range(folds, 0, -1):
        usable = bars - embargo_bars * candidate_folds
        if usable <= 0:
            continue
        candidate_block = usable // (candidate_folds + 1)
        if candidate_block >= min_block:
            effective_folds = candidate_folds
            block = candidate_block
            break
    if effective_folds == 0:
        required = (folds + 1) * min_block + folds * embargo_bars
        raise WalkForwardError(
            f"Недостаточно баров для Walk-Forward: {bars} < {required} "
            f"(folds={folds}, embargo={embargo_bars}, min_bar={min_block})."
        )
    result: list[WalkForwardFold] = []
    for idx in range(effective_folds):
        train_start = idx * (block + embargo_bars)
        train_end = train_start + block
        test_start = train_end + embargo_bars
        test_end = test_start + block
        result.append(
            WalkForwardFold(
                fold_index=idx,
                train_start=train_start,
                train_end=train_end,
                embargo_bars=embargo_bars,
                test_start=test_start,
                test_end=test_end,
            )
        )
    return result


def _resolve_session_filters(request: BotSearchRequest) -> list[SessionFilter]:
    raw = request.session_filters or list(SESSION_FILTERS)
    resolved: list[SessionFilter] = []
    for item in raw:
        if item == "main_only":
            resolved.append("main_only")
        elif item == "no_evening":
            resolved.append("no_evening")
        else:
            resolved.append("all")
    return resolved


def _param_sets_for_strategy(
    strategy_id: str,
    request: BotSearchRequest,
    session_filters: Sequence[SessionFilter],
    *,
    timeframe: Timeframe | None = None,
) -> list[CandidateParams]:
    is_swing = timeframe in (Timeframe.H4, Timeframe.D1)
    tp_opts = request.tp_atr_options or list(
        DEFAULT_SWING_TP_OPTIONS if is_swing else DEFAULT_TP_OPTIONS
    )
    sl_opts = request.sl_atr_options or list(
        DEFAULT_SWING_SL_OPTIONS if is_swing else DEFAULT_SL_OPTIONS
    )
    if request.time_exit_options:
        te_opts = list(request.time_exit_options)
    elif strategy_id == "exhaustion_reversion":
        te_opts = [4, 8, 12]
    elif timeframe == Timeframe.D1:
        te_opts = list(DEFAULT_D1_TIME_EXIT_OPTIONS)
    elif timeframe == Timeframe.H4:
        te_opts = list(DEFAULT_H4_TIME_EXIT_OPTIONS)
    else:
        te_opts = list(DEFAULT_TIME_EXIT_OPTIONS)
    rvol_opts = request.rvol_options or list(DEFAULT_RVOL_OPTIONS)
    zscore_opts = request.zscore_options or list(DEFAULT_ZSCORE_OPTIONS)
    comm_opts = request.commission_pct_options
    thresholds: list[Decimal | None]
    if strategy_id in ("orb_rvol", "dip_buy_sweep"):
        thresholds = list(rvol_opts)
    elif strategy_id == "volatility_squeeze":
        thresholds = (
            list(request.rvol_options)
            if request.rvol_options
            else [_DEFAULT_SQUEEZE_RVOL_MIN, Decimal("1.5")]
        )
    elif strategy_id == "mean_reversion_zscore":
        thresholds = list(zscore_opts)
    else:
        thresholds = [None]
    param_sets: list[CandidateParams] = []
    for tp_atr in tp_opts:
        for sl_atr in sl_opts:
            for time_exit in te_opts:
                for session_filter in session_filters:
                    for commission_pct in comm_opts:
                        for threshold in thresholds:
                            param_sets.append(
                                CandidateParams(
                                    strategy_id=strategy_id,
                                    tp_atr_mult=tp_atr,
                                    sl_atr_mult=sl_atr,
                                    time_exit_bars=time_exit,
                                    session_filter=session_filter,
                                    rvol_min=(
                                        threshold
                                        if strategy_id
                                        in ("orb_rvol", "dip_buy_sweep", "volatility_squeeze")
                                        else None
                                    ),
                                    zscore_threshold=(
                                        threshold
                                        if strategy_id == "mean_reversion_zscore"
                                        else None
                                    ),
                                    commission_pct=commission_pct,
                                )
                            )
    return param_sets


def build_candidate_grid(request: BotSearchRequest) -> list[_TrialSpec]:
    """Enumerate the full deterministic Grid across tickers, timeframes, and strategies."""
    strategy_ids = list(request.strategies) if request.strategies else list(BOT_STRATEGY_IDS)
    session_filters = _resolve_session_filters(request)
    grid: list[_TrialSpec] = []
    for ticker in request.tickers:
        for timeframe in request.timeframes:
            eff_sessions: Sequence[SessionFilter] = (
                ("all",)
                if timeframe in (Timeframe.H4, Timeframe.D1) and not request.session_filters
                else session_filters
            )
            for strategy_id in strategy_ids:
                for params in _param_sets_for_strategy(
                    strategy_id, request, eff_sessions, timeframe=timeframe
                ):
                    grid.append(_TrialSpec(ticker=ticker, timeframe=timeframe, params=params))
    return grid


def _select_trials(
    grid: Sequence[_TrialSpec],
    max_trials: int,
    seed: int,
) -> list[_TrialSpec]:
    """Deterministically sample ``max_trials`` points, covering every strategy/dataset."""
    if len(grid) <= max_trials:
        return list(grid)
    rng = random.Random(seed)
    groups: dict[tuple[str, str, str], list[_TrialSpec]] = {}
    for spec in grid:
        key = (spec.ticker, spec.timeframe.value, spec.params.strategy_id)
        groups.setdefault(key, []).append(spec)
    keys = sorted(groups)
    rng.shuffle(keys)
    for key in keys:
        rng.shuffle(groups[key])
    selected: list[_TrialSpec] = []
    cursor = 0
    while len(selected) < max_trials and keys:
        key = keys[cursor % len(keys)]
        bucket = groups[key]
        if bucket:
            selected.append(bucket.pop())
        cursor += 1
        if cursor > max_trials * len(keys) * 2:
            break
    return selected


@dataclass(slots=True)
class _SideAggregate:
    """IS or OOS metrics pooled over all Walk-Forward folds of one window."""

    trades: int = 0
    wins: int = 0
    pnl_r_sum: Decimal = ZERO
    net_pnl_rub: Decimal = ZERO
    gross_pnl_rub: Decimal = ZERO
    fees_rub: Decimal = ZERO
    slippage_rub: Decimal = ZERO
    funding_rub: Decimal = ZERO
    max_dd_pct: Decimal = ZERO
    days: int = 0
    profitable_days: int = 0
    distinct_days: set[str] = field(default_factory=set)
    r_values: list[Decimal] = field(default_factory=list)
    trade_pnls: list[Decimal] = field(default_factory=list)
    win_flags: list[bool] = field(default_factory=list)
    mae_values: list[Decimal] = field(default_factory=list)
    mfe_values: list[Decimal] = field(default_factory=list)
    stress_pnl_rub: Decimal = ZERO
    stress_r_sum: Decimal = ZERO
    stress_r_count: int = 0

    def add(self, result: StrategyReplayResult) -> None:
        self.trades += result.trades_count
        self.wins += result.wins_count
        self.pnl_r_sum += sum((trade.pnl_r for trade in result.trades), ZERO)
        self.net_pnl_rub = q2(self.net_pnl_rub + result.net_pnl_rub)
        self.gross_pnl_rub = q2(self.gross_pnl_rub + result.gross_pnl_rub)
        self.fees_rub = q2(self.fees_rub + result.fees_rub)
        self.slippage_rub = q2(self.slippage_rub + result.slippage_rub)
        self.funding_rub = q2(self.funding_rub + result.funding_rub)
        if result.max_dd_pct > self.max_dd_pct:
            self.max_dd_pct = result.max_dd_pct
        self.days += result.days_traded
        self.profitable_days += sum(1 for value in result.daily_pnl.values() if value > ZERO)
        for trade in result.trades:
            self.r_values.append(trade.pnl_r)
            self.trade_pnls.append(trade.pnl_rub)
            self.win_flags.append(trade.pnl_rub > ZERO)
            entry_day = _iso_msk_date(trade.entry_ts)
            exit_day = _iso_msk_date(trade.exit_ts)
            if entry_day is not None:
                self.distinct_days.add(entry_day)
            if exit_day is not None:
                self.distinct_days.add(exit_day)
            if trade.mae_r is not None:
                self.mae_values.append(trade.mae_r)
            if trade.mfe_r is not None:
                self.mfe_values.append(trade.mfe_r)
            stress_net = stress_2x_trade_net(trade)
            self.stress_pnl_rub = q2(self.stress_pnl_rub + stress_net)
            if trade.risk_rub > ZERO:
                self.stress_r_sum += stress_net / trade.risk_rub
                self.stress_r_count += 1

    @property
    def expectancy_r(self) -> Decimal | None:
        if self.trades <= 0:
            return None
        return q4(self.pnl_r_sum / Decimal(self.trades))

    @property
    def win_rate_pct(self) -> Decimal | None:
        if self.trades <= 0:
            return None
        return q2(Decimal(self.wins) / Decimal(self.trades) * HUNDRED)

    @property
    def costs_rub(self) -> Decimal:
        return q2(self.gross_pnl_rub - self.net_pnl_rub)

    @property
    def fees_to_gross_pct(self) -> Decimal | None:
        if self.gross_pnl_rub == ZERO:
            return None
        return q2(self.costs_rub / abs(self.gross_pnl_rub) * HUNDRED)

    @property
    def stress_2x_expectancy_r(self) -> Decimal | None:
        if self.stress_r_count <= 0:
            return None
        return q4(self.stress_r_sum / Decimal(self.stress_r_count))

    @property
    def median_r(self) -> Decimal | None:
        return _quantile(self.r_values, _P50)

    @property
    def p25_r(self) -> Decimal | None:
        return _quantile(self.r_values, _P25)

    @property
    def p75_r(self) -> Decimal | None:
        return _quantile(self.r_values, _P75)

    @property
    def max_consecutive(self) -> tuple[int, int]:
        max_losses = 0
        max_wins = 0
        run_losses = 0
        run_wins = 0
        for is_win in self.win_flags:
            if is_win:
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

    @property
    def avg_mae_r(self) -> Decimal | None:
        return _mean_or_none(self.mae_values)

    @property
    def avg_mfe_r(self) -> Decimal | None:
        return _mean_or_none(self.mfe_values)

    @property
    def net_pnl_ex_top1_rub(self) -> Decimal:
        if not self.trade_pnls:
            return ZERO
        return q2(self.net_pnl_rub - max(self.trade_pnls))

    @property
    def top1_trade_share_pct(self) -> Decimal | None:
        if not self.trade_pnls or self.net_pnl_rub <= ZERO:
            return None
        return q2(max(self.trade_pnls) / self.net_pnl_rub * HUNDRED)

    @property
    def outlier_dependent(self) -> bool:
        return self.net_pnl_rub > ZERO and self.net_pnl_ex_top1_rub <= ZERO

    @property
    def t_stat(self) -> Decimal | None:
        return _compute_t_stat(self.r_values)

    def cost_dominated(self, threshold: Decimal) -> bool:
        if self.trades <= 0:
            return False
        pct = self.fees_to_gross_pct
        return self.gross_pnl_rub <= ZERO or (pct is not None and pct > threshold)


def _iso_msk_date(ts: str) -> str | None:
    """Parse an ISO timestamp and return its MSK calendar date (``YYYY-MM-DD``)."""
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(MSK_TZ).date().isoformat()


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


def _mean_or_none(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    return q4(sum(values, ZERO) / Decimal(len(values)))


def _compute_t_stat(r_values: Sequence[Decimal]) -> Decimal | None:
    """Pure-Decimal one-sample t-statistic of trade R-multiples against 0."""
    n = len(r_values)
    if n < 2:
        return None
    n_dec = Decimal(n)
    mean_r = sum(r_values, ZERO) / n_dec
    var = sum(((r - mean_r) * (r - mean_r) for r in r_values), ZERO) / Decimal(n - 1)
    if var <= ZERO:
        return None
    se = var.sqrt() / n_dec.sqrt()
    if se <= ZERO:
        return None
    return q4(mean_r / se)


def _compute_deflated_t_stat(t_stat: Decimal | None, n_trials: int) -> Decimal | None:
    """Multiple-testing adjusted t-stat: ``t_stat - sqrt(2 * ln(n_trials))`` in pure Decimal."""
    if t_stat is None:
        return None
    if n_trials <= 1:
        return t_stat
    z0 = (_TWO * Decimal(n_trials).ln()).sqrt()
    return q4(t_stat - z0)


def _fmt_dec(value: Decimal | None, default: str = "—") -> str:
    return format(value, "f") if value is not None else default


def _score_candidate(
    *,
    is_agg: _SideAggregate,
    oos_agg: _SideAggregate,
    stability_pct: Decimal,
    degradation_pct: Decimal | None,
    request: BotSearchRequest,
    cost_threshold: Decimal,
) -> tuple[Decimal, list[str], SearchVerdict, str]:
    """Return ``(composite_score, penalties, verdict, verdict_reason_ru)``."""
    is_exp = is_agg.expectancy_r
    oos_exp = oos_agg.expectancy_r
    is_cost_dominated = is_agg.cost_dominated(cost_threshold)
    oos_cost_dominated = oos_agg.cost_dominated(cost_threshold)
    oos_fees_pct = oos_agg.fees_to_gross_pct
    penalties_with_weights: list[tuple[Decimal, str]] = []

    def add_penalty(weight: str, text: str) -> None:
        penalties_with_weights.append((Decimal(weight), text))

    if is_agg.trades < request.min_trades:
        add_penalty("15", f"малая выборка IS: {is_agg.trades} < {request.min_trades}")
    if oos_agg.trades < request.min_trades:
        add_penalty("25", f"малая выборка OOS: {oos_agg.trades} < {request.min_trades}")
    if oos_agg.days < request.min_days:
        add_penalty("10", f"мало торговых дней OOS: {oos_agg.days} < {request.min_days}")
    if oos_exp is not None and oos_exp <= ZERO:
        add_penalty("25", f"OOS Expectancy {_fmt_dec(oos_exp)}R ≤ 0")
    if oos_cost_dominated:
        add_penalty("20", f"COST_DOMINATED на OOS ({_fmt_dec(oos_fees_pct)}%)")
    degradation_too_deep = (
        is_exp is not None
        and is_exp > ZERO
        and degradation_pct is not None
        and degradation_pct > request.max_degradation_pct
    )
    if degradation_too_deep and degradation_pct is not None:
        add_penalty(
            "15",
            f"деградация OOS {_fmt_dec(degradation_pct)}% > {request.max_degradation_pct}%",
        )
    if oos_agg.max_dd_pct > request.max_dd_pct:
        add_penalty("15", f"Max DD OOS {_fmt_dec(oos_agg.max_dd_pct)}% > {request.max_dd_pct}%")
    if stability_pct < MIN_STABILITY_PCT:
        add_penalty("10", f"нестабильность по фолдам: {_fmt_dec(stability_pct)}% OOS+")

    score = ZERO
    if oos_exp is not None:
        score += oos_exp * Decimal("40")
    if is_exp is not None:
        score += is_exp * Decimal("10")
    score += stability_pct * Decimal("0.2")
    score -= oos_agg.max_dd_pct * Decimal("1.5")
    if oos_fees_pct is not None:
        score -= min(abs(oos_fees_pct), _MAX_COST_PENALTY_PCT) * Decimal("0.05")
    for weight, _text in penalties_with_weights:
        score -= weight
    penalties = [text for _weight, text in penalties_with_weights]
    score = q2(score)

    if oos_agg.trades == 0:
        if is_agg.trades == 0:
            return (
                score,
                penalties,
                "CANDIDATE_WATCH",
                "Нет сделок ни в IS, ни в OOS — нужна доборка данных/сессий.",
            )
        return (
            score,
            penalties,
            "CANDIDATE_WATCH",
            f"Нет сделок на OOS (в IS {is_agg.trades}) — нужна доборка данных/сессий.",
        )
    if oos_cost_dominated and oos_agg.gross_pnl_rub > ZERO:
        return (
            score,
            penalties,
            "REJECTED_COSTS",
            f"COST_DOMINATED: издержки {_fmt_dec(oos_fees_pct)}% валового OOS-результата "
            f"(порог {_fmt_dec(cost_threshold)}%) — тариф/ТФ душит стратегию.",
        )
    if oos_agg.gross_pnl_rub <= ZERO:
        return (
            score,
            penalties,
            "REJECTED_OVERFIT",
            f"OOS валовой результат {_fmt_dec(oos_agg.gross_pnl_rub)} ₽ ≤ 0 — "
            "эджа нет даже до издержек.",
        )
    if oos_exp is None or oos_exp <= ZERO or oos_agg.net_pnl_rub <= ZERO:
        return (
            score,
            penalties,
            "REJECTED_OVERFIT",
            f"OOS Expectancy {_fmt_dec(oos_exp)}R ≤ 0 — стратегия сливает вне выборки.",
        )
    if degradation_too_deep and degradation_pct is not None:
        return (
            score,
            penalties,
            "REJECTED_OVERFIT",
            f"Деградация OOS {_fmt_dec(degradation_pct)}% относительно IS "
            f"> {_fmt_dec(request.max_degradation_pct)}% — переобучение.",
        )
    missing: list[str] = []
    if is_agg.trades == 0:
        missing.append("нет сделок в IS")
    elif is_exp is None or is_exp <= ZERO:
        missing.append(f"IS Expectancy {_fmt_dec(is_exp)}R ≤ 0")
    elif is_agg.trades < request.min_trades:
        missing.append(f"мало IS-сделок {is_agg.trades} < {request.min_trades}")
    if oos_agg.trades < request.min_trades:
        missing.append(f"мало OOS-сделок {oos_agg.trades} < {request.min_trades}")
    if oos_agg.days < request.min_days:
        missing.append(f"мало торговых дней OOS {oos_agg.days} < {request.min_days}")
    if oos_exp < request.min_expectancy_r:
        missing.append(
            f"OOS Expectancy {_fmt_dec(oos_exp)}R < {_fmt_dec(request.min_expectancy_r)}R"
        )
    if oos_agg.max_dd_pct > request.max_dd_pct:
        missing.append(
            f"Max DD OOS {_fmt_dec(oos_agg.max_dd_pct)}% > {_fmt_dec(request.max_dd_pct)}%"
        )
    if stability_pct < MIN_STABILITY_PCT:
        missing.append(f"стабильность {_fmt_dec(stability_pct)}% < {_fmt_dec(MIN_STABILITY_PCT)}%")
    if is_cost_dominated:
        missing.append("IS COST_DOMINATED")
    if missing:
        return (
            score,
            penalties,
            "CANDIDATE_WATCH",
            "Потенциал есть, но: " + "; ".join(missing) + ".",
        )
    return (
        score,
        penalties,
        "PROMOTED_SHADOW",
        f"IS {_fmt_dec(is_exp)}R → OOS {_fmt_dec(oos_exp)}R · стабильность "
        f"{_fmt_dec(stability_pct)}% · издержки {_fmt_dec(oos_fees_pct)}% валового · "
        f"Max DD OOS {_fmt_dec(oos_agg.max_dd_pct)}%.",
    )


def _fold_boundaries_with_ts(
    fold: WalkForwardFold,
    contexts: Sequence[BarContext],
) -> WalkForwardFold:
    """Attach ISO timestamps of the first/last bar of both windows to a fold."""

    def _ts(index: int) -> str | None:
        if 0 <= index < len(contexts):
            return contexts[index].ts.isoformat()
        return None

    return WalkForwardFold(
        fold_index=fold.fold_index,
        train_start=fold.train_start,
        train_end=fold.train_end,
        embargo_bars=fold.embargo_bars,
        test_start=fold.test_start,
        test_end=fold.test_end,
        train_start_ts=_ts(fold.train_start),
        train_end_ts=_ts(fold.train_end - 1),
        test_start_ts=_ts(fold.test_start),
        test_end_ts=_ts(fold.test_end - 1),
    )


def _replay_slice(
    contexts: Sequence[BarContext],
    strategy: BotStrategy,
    config: ReplayConfig,
    gate_config: GateConfig,
    *,
    use_gates: bool,
) -> StrategyReplayResult:
    return run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=use_gates,
        gate_config=gate_config,
        contexts=list(contexts),
    )


def _reason_code(reason: str) -> str:
    return reason.split(":", 1)[0].strip()


def _reason_label(reason: str) -> str:
    if ":" in reason:
        return reason.split(":", 1)[1].strip()
    return reason


def _count_reasons(reasons: Sequence[str], counter: dict[str, ReasonCount]) -> None:
    for reason in reasons:
        code = _reason_code(reason)
        existing = counter.get(code)
        if existing is None:
            counter[code] = ReasonCount(code=code, label=_reason_label(reason), count=1)
        else:
            existing.count += 1


def _top_reason_counts(counter: dict[str, ReasonCount], limit: int = 8) -> list[ReasonCount]:
    return sorted(counter.values(), key=lambda item: (-item.count, item.code))[:limit]


def _build_filter_reasons(
    *,
    filters: SearchFilterConfig,
    verdict: SearchVerdict,
    verdict_reason_ru: str,
    is_trades: int,
    oos_trades: int,
    is_exp: Decimal | None,
    oos_exp: Decimal | None,
    oos_distinct_days: int,
    folds_positive_net: int,
    oos_gross_pnl_rub: Decimal,
    oos_fees_to_gross_pct: Decimal | None,
    cost_dominated: bool,
    stress_2x_net_pnl_rub: Decimal,
    outlier_dependent: bool = False,
    net_pnl_ex_top1_rub: Decimal = ZERO,
    fold_unstable: bool = False,
    total_oos_folds: int = 0,
    stat_insignificant: bool = False,
    oos_t_stat: Decimal | None = None,
    low_oos_sample: bool = False,
) -> list[str]:
    """Return ``CODE: reason`` entries explaining why a candidate is held back."""
    reasons: list[str] = []
    if is_trades < filters.min_trades:
        reasons.append(f"MIN_IS_TRADES: мало IS-сделок {is_trades} < {filters.min_trades}")
    if oos_trades < filters.min_oos_trades:
        reasons.append(f"MIN_OOS_TRADES: мало OOS-сделок {oos_trades} < {filters.min_oos_trades}")
    if low_oos_sample:
        reasons.append(
            f"LOW_OOS_SAMPLE: мало OOS-сделок для PROMOTED_SHADOW "
            f"{oos_trades} < {filters.min_oos_trades_for_shadow}"
        )
    if oos_distinct_days < filters.min_distinct_days_oos:
        reasons.append(
            f"MIN_DISTINCT_DAYS_OOS: мало торговых дней OOS "
            f"{oos_distinct_days} < {filters.min_distinct_days_oos}"
        )
    if folds_positive_net < filters.min_folds_positive:
        reasons.append(
            f"MIN_FOLDS_POSITIVE: прибыльных фолдов OOS {folds_positive_net} < "
            f"{filters.min_folds_positive}"
        )
    if filters.exclude_cost_dominated and cost_dominated:
        reasons.append("COST_DOMINATED: издержки съедают валовой результат OOS")
    if oos_fees_to_gross_pct is not None and oos_fees_to_gross_pct > filters.max_fees_to_gross_pct:
        reasons.append(
            f"MAX_FEES_TO_GROSS: издержки OOS {_fmt_dec(oos_fees_to_gross_pct)}% > "
            f"{_fmt_dec(filters.max_fees_to_gross_pct)}%"
        )
    if oos_trades > 0 and oos_gross_pnl_rub <= ZERO:
        reasons.append(
            f"OOS_GROSS_NOT_POSITIVE: OOS валовой результат {_fmt_dec(oos_gross_pnl_rub)} ₽ ≤ 0"
        )
    if outlier_dependent:
        reasons.append(
            f"OUTLIER_DEPENDENT: OOS-прибыль держится на 1 сделке "
            f"(Net без лучшей {_fmt_dec(net_pnl_ex_top1_rub)} ₽ ≤ 0)"
        )
    if fold_unstable:
        reasons.append(
            f"FOLD_UNSTABLE: OOS-плюс нестабилен по фолдам "
            f"({folds_positive_net}/{total_oos_folds} активных фолдов в плюсе)"
        )
    if stat_insignificant:
        reasons.append(
            f"STAT_INSIGNIFICANT: OOS t-stat {_fmt_dec(oos_t_stat)} < "
            f"{_fmt_dec(filters.min_oos_t_stat)}"
        )
    if is_exp is not None and is_exp <= ZERO:
        reasons.append(f"IS_EXPECTANCY_NOT_POSITIVE: IS Expectancy {_fmt_dec(is_exp)}R ≤ 0")
    if is_exp is not None and is_exp > ZERO and filters.min_oos_is_ratio > ZERO:
        ratio = oos_exp / is_exp if oos_exp is not None else None
        if ratio is None or ratio < filters.min_oos_is_ratio:
            ratio_txt = _fmt_dec(ratio) if ratio is not None else "—"
            reasons.append(
                f"MIN_OOS_IS_RATIO: OOS/IS Retention {ratio_txt} < "
                f"{_fmt_dec(filters.min_oos_is_ratio)}"
            )
    if is_exp is not None and oos_exp is not None:
        delta = q4(is_exp - oos_exp)
        if delta > filters.max_is_oos_delta:
            reasons.append(
                f"MAX_IS_OOS_DELTA: падение IS→OOS {_fmt_dec(delta)}R > "
                f"{_fmt_dec(filters.max_is_oos_delta)}R"
            )
    if filters.require_positive_stress_2x and stress_2x_net_pnl_rub <= ZERO:
        reasons.append(
            f"STRESS_2X_NEGATIVE: стресс 2× издержек {_fmt_dec(stress_2x_net_pnl_rub)} ₽ ≤ 0"
        )
    if verdict == "REJECTED_OVERFIT":
        reasons.append(f"VERDICT_REJECTED_OVERFIT: {verdict_reason_ru}")
    elif verdict == "REJECTED_COSTS":
        reasons.append(f"VERDICT_REJECTED_COSTS: {verdict_reason_ru}")
    elif verdict == "CANDIDATE_WATCH":
        reasons.append(f"VERDICT_CANDIDATE_WATCH: {verdict_reason_ru}")
    return reasons


@dataclass(slots=True)
class _BreakdownBucket:
    key: str
    trials: int = 0
    promoted_shadow: int = 0
    candidate_watch: int = 0
    rejected_overfit: int = 0
    rejected_costs: int = 0
    cost_dominated: int = 0
    best_score: Decimal | None = None
    oos_trades: int = 0
    oos_net_pnl_rub: Decimal = ZERO
    stress_2x_net_pnl_rub: Decimal = ZERO
    expectancy_weighted_sum: Decimal = ZERO
    expectancy_weight: int = 0
    reasons: dict[str, ReasonCount] = field(default_factory=dict)

    def add(self, item: CandidateResult) -> None:
        self.trials += 1
        if item.verdict == "PROMOTED_SHADOW":
            self.promoted_shadow += 1
        elif item.verdict == "CANDIDATE_WATCH":
            self.candidate_watch += 1
        elif item.verdict == "REJECTED_OVERFIT":
            self.rejected_overfit += 1
        elif item.verdict == "REJECTED_COSTS":
            self.rejected_costs += 1
        if item.cost_dominated:
            self.cost_dominated += 1
        if self.best_score is None or item.composite_score > self.best_score:
            self.best_score = item.composite_score
        self.oos_trades += item.oos_trades
        self.oos_net_pnl_rub = q2(self.oos_net_pnl_rub + item.oos_net_pnl_rub)
        self.stress_2x_net_pnl_rub = q2(self.stress_2x_net_pnl_rub + item.stress_2x_net_pnl_rub)
        if item.oos_expectancy_r is not None and item.oos_trades > 0:
            self.expectancy_weighted_sum += item.oos_expectancy_r * Decimal(item.oos_trades)
            self.expectancy_weight += item.oos_trades
        _count_reasons(item.filter_reasons, self.reasons)

    def to_row(self) -> SearchBreakdownRow:
        expectancy: Decimal | None = None
        if self.expectancy_weight > 0:
            expectancy = q4(self.expectancy_weighted_sum / Decimal(self.expectancy_weight))
        return SearchBreakdownRow(
            key=self.key,
            trials=self.trials,
            promoted_shadow=self.promoted_shadow,
            candidate_watch=self.candidate_watch,
            rejected_overfit=self.rejected_overfit,
            rejected_costs=self.rejected_costs,
            cost_dominated=self.cost_dominated,
            best_score=self.best_score,
            oos_trades=self.oos_trades,
            oos_net_pnl_rub=self.oos_net_pnl_rub,
            oos_expectancy_r=expectancy,
            stress_2x_net_pnl_rub=self.stress_2x_net_pnl_rub,
            top_rejection_reasons=_top_reason_counts(self.reasons, limit=3),
        )


def _build_breakdowns(results: Sequence[CandidateResult]) -> SearchBreakdowns:
    """Aggregate trial verdicts / P&L / rejections by strategy, timeframe and ticker."""
    by_strategy: dict[str, _BreakdownBucket] = {}
    by_timeframe: dict[str, _BreakdownBucket] = {}
    by_ticker: dict[str, _BreakdownBucket] = {}
    global_reasons: dict[str, ReasonCount] = {}
    for item in results:
        for bucket_map, key in (
            (by_strategy, item.params.strategy_id),
            (by_timeframe, item.timeframe.value),
            (by_ticker, item.ticker),
        ):
            bucket = bucket_map.get(key)
            if bucket is None:
                bucket = _BreakdownBucket(key=key)
                bucket_map[key] = bucket
            bucket.add(item)
        _count_reasons(item.filter_reasons, global_reasons)
    return SearchBreakdowns(
        by_strategy=[by_strategy[key].to_row() for key in sorted(by_strategy)],
        by_timeframe=[by_timeframe[key].to_row() for key in sorted(by_timeframe)],
        by_ticker=[by_ticker[key].to_row() for key in sorted(by_ticker)],
        top_rejection_reasons=_top_reason_counts(global_reasons),
    )


def _build_funnel_summary(results: Sequence[CandidateResult]) -> SearchFunnelSummary:
    """Pool the OOS signal funnels of every evaluated candidate."""
    total = SignalFunnel()
    by_strategy: dict[str, SignalFunnel] = {}
    reason_counter: dict[str, ReasonCount] = {}
    for item in results:
        total = total.plus(item.oos_funnel)
        strategy_id = item.params.strategy_id
        by_strategy[strategy_id] = by_strategy.get(strategy_id, SignalFunnel()).plus(
            item.oos_funnel
        )
        _count_reasons(item.filter_reasons, reason_counter)
    return SearchFunnelSummary(
        candidates=len(results),
        raw_signals_count=total.raw_signals_count,
        blocked_by_session=total.blocked_by_session,
        blocked_by_spread_atr=total.blocked_by_spread_atr,
        blocked_by_news_shock=total.blocked_by_news_shock,
        blocked_by_ml_gate=total.blocked_by_ml_gate,
        blocked_by_risk_or_cooldown=total.blocked_by_risk_or_cooldown,
        executed_trades_count=total.executed_trades_count,
        by_strategy={key: by_strategy[key] for key in sorted(by_strategy)},
        top_filter_reasons=_top_reason_counts(reason_counter),
    )


def evaluate_candidate(
    *,
    ticker: str,
    timeframe: Timeframe,
    params: CandidateParams,
    contexts: list[BarContext],
    folds: Sequence[WalkForwardFold],
    request: BotSearchRequest,
    lot_size: int = 1,
    gate_config: GateConfig | None = None,
    candidate_id: str | None = None,
    strategy: BotStrategy | None = None,
) -> CandidateResult:
    """Run one candidate over every Walk-Forward fold and classify IS vs OOS.

    ``strategy`` overrides the strategy built from ``params`` (used by tests to drive
    the verdict math with a deterministic signal stream).
    """
    if not folds:
        raise WalkForwardError("Список Walk-Forward фолдов пуст.")
    gate_cfg = gate_config or GateConfig(cost_dominated_pct=request.cost_dominated_pct)
    filters = resolve_filter_config(request)
    cid = candidate_id or f"cand_{uuid.uuid4().hex[:12]}"
    resolved_strategy = strategy if strategy is not None else build_strategy(params)
    config = ReplayConfig(
        ticker=ticker,
        timeframe=timeframe,
        initial_capital_rub=request.initial_capital_rub,
        risk_per_trade_pct=request.risk_per_trade_pct,
        tp_atr_mult=params.tp_atr_mult,
        sl_atr_mult=params.sl_atr_mult,
        time_exit_bars=params.time_exit_bars,
        commission_pct=params.commission_pct,
        base_slippage_pct=request.base_slippage_pct,
        lot_size=lot_size,
        session_filter=params.session_filter,
        allow_overnight=request.allow_overnight,
        allow_short=request.allow_short,
        execution_mode=request.execution_mode,
        limit_offset_atr=request.limit_offset_atr,
        limit_ttl_bars=request.limit_ttl_bars,
        overnight_funding_bps_per_day=request.overnight_funding_bps_per_day,
        long_funding_bps_per_day=request.long_funding_bps_per_day,
        short_funding_bps_per_day=request.short_funding_bps_per_day,
        funding_preset=request.funding_preset,
        short_borrow_bps_per_day=request.short_borrow_bps_per_day,
    )
    resolved_spec = config.resolved_spec()
    effective_allow_overnight = config.effective_allow_overnight()
    is_agg = _SideAggregate()
    oos_agg = _SideAggregate()
    fold_metrics: list[FoldMetrics] = []
    boundaries: list[WalkForwardFold] = []
    positive_folds = 0
    folds_with_trades = 0
    folds_positive_net = 0
    oos_fold_nets: list[Decimal] = []
    is_funnel = SignalFunnel()
    oos_funnel = SignalFunnel()
    oos_unfilled_limits = 0
    oos_funding_rub = ZERO
    for fold in folds:
        train_result = _replay_slice(
            contexts[fold.train_start : fold.train_end],
            resolved_strategy,
            config,
            gate_cfg,
            use_gates=request.use_gates,
        )
        oos_result = _replay_slice(
            contexts[fold.test_start : fold.test_end],
            resolved_strategy,
            config,
            gate_cfg,
            use_gates=request.use_gates,
        )
        is_agg.add(train_result)
        oos_agg.add(oos_result)
        is_funnel = is_funnel.plus(train_result.funnel())
        oos_funnel = oos_funnel.plus(oos_result.funnel())
        oos_unfilled_limits += oos_result.unfilled_limit_orders
        oos_funding_rub = q2(oos_funding_rub + oos_result.funding_rub)
        if oos_result.expectancy_r is not None and oos_result.expectancy_r > ZERO:
            positive_folds += 1
        if oos_result.trades_count > 0:
            folds_with_trades += 1
        if oos_result.net_pnl_rub > ZERO:
            folds_positive_net += 1
        oos_fold_nets.append(oos_result.net_pnl_rub)
        fold_metrics.append(
            FoldMetrics(
                fold_index=fold.fold_index,
                is_trades=train_result.trades_count,
                oos_trades=oos_result.trades_count,
                is_expectancy_r=train_result.expectancy_r,
                oos_expectancy_r=oos_result.expectancy_r,
                is_net_pnl_rub=train_result.net_pnl_rub,
                oos_net_pnl_rub=oos_result.net_pnl_rub,
                is_gross_pnl_rub=train_result.gross_pnl_rub,
                oos_gross_pnl_rub=oos_result.gross_pnl_rub,
                is_fees_to_gross_pct=train_result.fees_to_gross_pct,
                oos_fees_to_gross_pct=oos_result.fees_to_gross_pct,
                is_max_dd_pct=train_result.max_dd_pct,
                oos_max_dd_pct=oos_result.max_dd_pct,
                is_cost_dominated=train_result.cost_dominated,
                oos_cost_dominated=oos_result.cost_dominated,
                is_win_rate_pct=train_result.win_rate_pct,
                oos_win_rate_pct=oos_result.win_rate_pct,
                is_days=train_result.days_traded,
                oos_days=oos_result.days_traded,
                oos_profitable_days=sum(
                    1 for value in oos_result.daily_pnl.values() if value > ZERO
                ),
                is_distinct_days=train_result.distinct_trading_days,
                oos_distinct_days=oos_result.distinct_trading_days,
                is_stress_2x_net_pnl_rub=train_result.stress_2x_net_pnl_rub,
                oos_stress_2x_net_pnl_rub=oos_result.stress_2x_net_pnl_rub,
            )
        )
        boundaries.append(_fold_boundaries_with_ts(fold, contexts))

    fold_count = len(folds)
    stability_pct = q2(Decimal(positive_folds) / Decimal(fold_count) * HUNDRED)
    is_exp = is_agg.expectancy_r
    oos_exp = oos_agg.expectancy_r
    degradation: Decimal | None = None
    if is_exp is not None and oos_exp is not None and is_exp > ZERO:
        degradation = q2((_ONE - oos_exp / is_exp) * HUNDRED)
    daily_win_pct = (
        q2(Decimal(oos_agg.profitable_days) / Decimal(oos_agg.days) * HUNDRED)
        if oos_agg.days > 0
        else None
    )
    positive_fold_sum = sum((value for value in oos_fold_nets if value > ZERO), ZERO)
    max_single_fold_pnl_share_pct: Decimal | None = None
    if positive_fold_sum > ZERO:
        max_single_fold_pnl_share_pct = q2(max(oos_fold_nets) / positive_fold_sum * HUNDRED)
    max_consecutive_losses, max_consecutive_wins = oos_agg.max_consecutive
    stress_2x_net_pnl_rub = oos_agg.stress_pnl_rub
    score, penalties, verdict, reason = _score_candidate(
        is_agg=is_agg,
        oos_agg=oos_agg,
        stability_pct=stability_pct,
        degradation_pct=degradation,
        request=request,
        cost_threshold=request.cost_dominated_pct,
    )
    oos_cost_dominated = oos_agg.cost_dominated(request.cost_dominated_pct)
    is_cost_dominated = is_agg.cost_dominated(request.cost_dominated_pct)
    oos_distinct_days = len(oos_agg.distinct_days)

    # Block 2 statistical guards (strict Decimal).
    net_pnl_ex_top1_rub = oos_agg.net_pnl_ex_top1_rub
    top1_trade_share_pct = oos_agg.top1_trade_share_pct
    outlier_dependent = oos_agg.outlier_dependent
    active_fold_nets = [fm.oos_net_pnl_rub for fm in fold_metrics if fm.oos_trades > 0]
    worst_fold_net_rub = (
        min(active_fold_nets)
        if active_fold_nets
        else (min(oos_fold_nets) if oos_fold_nets else None)
    )
    fold_unstable = (
        fold_count >= 2
        and oos_agg.net_pnl_rub > ZERO
        and (
            folds_with_trades <= 1
            or folds_positive_net <= 1
            or folds_positive_net * 2 < folds_with_trades
        )
    )
    oos_t_stat = oos_agg.t_stat
    oos_deflated_t_stat = _compute_deflated_t_stat(oos_t_stat, 1)
    stat_insignificant = (
        filters.require_stat_guards
        and filters.min_oos_t_stat > ZERO
        and oos_agg.trades > 0
        and oos_agg.net_pnl_rub > ZERO
        and (oos_t_stat is None or oos_t_stat < filters.min_oos_t_stat)
    )
    low_oos_sample = (
        filters.min_oos_trades_for_shadow > 0
        and oos_agg.trades > 0
        and oos_agg.trades < filters.min_oos_trades_for_shadow
    )
    if verdict == "PROMOTED_SHADOW":
        stat_blocks: list[str] = []
        if outlier_dependent:
            stat_blocks.append("OUTLIER_DEPENDENT (прибыль от 1 сделки)")
        if filters.require_stat_guards and fold_unstable:
            stat_blocks.append(
                f"FOLD_UNSTABLE ({folds_positive_net}/{folds_with_trades} фолдов в плюсе)"
            )
        if stat_insignificant:
            stat_blocks.append(f"STAT_INSIGNIFICANT (t={_fmt_dec(oos_t_stat)})")
        if low_oos_sample:
            stat_blocks.append(
                f"LOW_OOS_SAMPLE ({oos_agg.trades} < {filters.min_oos_trades_for_shadow})"
            )
        if stat_blocks:
            verdict = "CANDIDATE_WATCH"
            reason = "Потенциал есть, но стат-фильтры: " + "; ".join(stat_blocks) + "."

    filter_reasons = _build_filter_reasons(
        filters=filters,
        verdict=verdict,
        verdict_reason_ru=reason,
        is_trades=is_agg.trades,
        oos_trades=oos_agg.trades,
        is_exp=is_exp,
        oos_exp=oos_exp,
        oos_distinct_days=oos_distinct_days,
        folds_positive_net=folds_positive_net,
        oos_gross_pnl_rub=oos_agg.gross_pnl_rub,
        oos_fees_to_gross_pct=oos_agg.fees_to_gross_pct,
        cost_dominated=oos_cost_dominated,
        stress_2x_net_pnl_rub=stress_2x_net_pnl_rub,
        outlier_dependent=outlier_dependent,
        net_pnl_ex_top1_rub=net_pnl_ex_top1_rub,
        fold_unstable=fold_unstable if filters.require_stat_guards else False,
        total_oos_folds=folds_with_trades,
        stat_insignificant=stat_insignificant,
        oos_t_stat=oos_t_stat,
        low_oos_sample=low_oos_sample,
    )
    return CandidateResult(
        candidate_id=cid,
        ticker=ticker,
        timeframe=timeframe,
        params=params,
        verdict=verdict,
        verdict_reason_ru=reason,
        composite_score=score,
        penalties=penalties,
        folds=fold_metrics,
        fold_boundaries=boundaries,
        is_trades=is_agg.trades,
        oos_trades=oos_agg.trades,
        is_expectancy_r=is_exp,
        oos_expectancy_r=oos_exp,
        is_net_pnl_rub=is_agg.net_pnl_rub,
        oos_net_pnl_rub=oos_agg.net_pnl_rub,
        is_gross_pnl_rub=is_agg.gross_pnl_rub,
        oos_gross_pnl_rub=oos_agg.gross_pnl_rub,
        is_fees_to_gross_pct=is_agg.fees_to_gross_pct,
        oos_fees_to_gross_pct=oos_agg.fees_to_gross_pct,
        is_max_dd_pct=is_agg.max_dd_pct,
        oos_max_dd_pct=oos_agg.max_dd_pct,
        cost_dominated=oos_cost_dominated,
        is_cost_dominated=is_cost_dominated,
        cost_flag="COST_DOMINATED" if (oos_cost_dominated or is_cost_dominated) else "OK",
        stability_pct=stability_pct,
        daily_win_pct=daily_win_pct,
        degradation_pct=degradation,
        is_days=is_agg.days,
        oos_days=oos_agg.days,
        bars_used=len(contexts),
        fold_count=fold_count,
        filter_reasons=filter_reasons,
        passes_filters=len(filter_reasons) == 0,
        is_distinct_trading_days=len(is_agg.distinct_days),
        oos_distinct_trading_days=oos_distinct_days,
        folds_with_trades=folds_with_trades,
        folds_positive_net=folds_positive_net,
        max_single_fold_pnl_share_pct=max_single_fold_pnl_share_pct,
        median_r=oos_agg.median_r,
        p25_r=oos_agg.p25_r,
        p75_r=oos_agg.p75_r,
        max_consecutive_losses=max_consecutive_losses,
        max_consecutive_wins=max_consecutive_wins,
        avg_mae_r=oos_agg.avg_mae_r,
        avg_mfe_r=oos_agg.avg_mfe_r,
        stress_2x_net_pnl_rub=stress_2x_net_pnl_rub,
        stress_2x_expectancy_r=oos_agg.stress_2x_expectancy_r,
        stress_2x_positive=stress_2x_net_pnl_rub > ZERO,
        is_funnel=is_funnel,
        oos_funnel=oos_funnel,
        asset_class=resolved_spec.asset_class,
        fee_model=resolved_spec.fee_model,
        allow_overnight=effective_allow_overnight,
        unfilled_limit_orders=oos_unfilled_limits,
        oos_fees_rub=oos_agg.fees_rub,
        oos_slippage_rub=oos_agg.slippage_rub,
        funding_rub=oos_funding_rub,
        net_pnl_ex_top1_rub=net_pnl_ex_top1_rub,
        top1_trade_share_pct=top1_trade_share_pct,
        outlier_dependent=outlier_dependent,
        positive_oos_folds=folds_positive_net,
        total_oos_folds=folds_with_trades,
        worst_fold_net_rub=worst_fold_net_rub,
        fold_unstable=fold_unstable,
        oos_t_stat=oos_t_stat,
        oos_deflated_t_stat=oos_deflated_t_stat,
        n_trials_adjusted=1,
        stat_insignificant=stat_insignificant,
    )


def run_walk_forward_search(
    request: BotSearchRequest,
    *,
    candle_provider: Callable[[str, Timeframe, int], Sequence[Candle]],
    lot_size_provider: Callable[[str], int] | None = None,
    gate_config: GateConfig | None = None,
) -> SearchReport:
    """Run the mass Walk-Forward search over ``tickers × timeframes × strategies × grid``.

    ``candle_provider(ticker, timeframe, bars)`` returns the raw candles; indicators are
    built once per dataset and then sliced into IS/OOS windows per fold.
    """
    started = time.perf_counter()
    gate_cfg = gate_config or GateConfig(cost_dominated_pct=request.cost_dominated_pct)
    grid = build_candidate_grid(request)
    selected = _select_trials(grid, request.max_trials, request.seed)
    context_cache: dict[tuple[str, str], list[BarContext] | None] = {}
    fold_cache: dict[
        tuple[str, str, str], tuple[list[BarContext], list[WalkForwardFold]] | None
    ] = {}
    skipped = 0
    skipped_datasets: list[str] = []
    results: list[CandidateResult] = []

    explicit_embargo = "embargo_bars" in request.model_fields_set
    max_te_by_tf: dict[str, int] = {}
    for spec in selected:
        tf_val = spec.timeframe.value
        prev = max_te_by_tf.get(tf_val, 0)
        if spec.params.time_exit_bars > prev:
            max_te_by_tf[tf_val] = spec.params.time_exit_bars
    embargos_used: list[int] = []

    for spec in selected:
        dataset_key = (spec.ticker, spec.timeframe.value)
        if dataset_key not in context_cache:
            candles = list(candle_provider(spec.ticker, spec.timeframe, request.bars))
            context_cache[dataset_key] = build_bar_contexts(candles) if candles else None
        all_contexts = context_cache[dataset_key]
        if not all_contexts:
            skipped += 1
            label = f"{spec.ticker} {spec.timeframe.value}"
            if label not in skipped_datasets:
                skipped_datasets.append(label)
            continue
        fold_key = (spec.ticker, spec.timeframe.value, spec.params.session_filter)
        if fold_key not in fold_cache:
            filtered = filter_contexts_by_session(all_contexts, spec.params.session_filter)
            embargo_for_tf = resolve_embargo_bars(
                spec.timeframe,
                max_te_by_tf.get(spec.timeframe.value, 0),
                request.embargo_bars,
                explicit=explicit_embargo,
            )
            embargos_used.append(embargo_for_tf)
            try:
                folds = build_walk_forward_folds(
                    len(filtered),
                    folds=request.folds,
                    embargo_bars=embargo_for_tf,
                    min_train_bars=request.min_train_bars,
                    min_test_bars=request.min_test_bars,
                )
            except WalkForwardError:
                fold_cache[fold_key] = None
            else:
                fold_cache[fold_key] = (filtered, folds)
        cached = fold_cache[fold_key]
        if cached is None:
            skipped += 1
            label = f"{spec.ticker} {spec.timeframe.value}"
            if label not in skipped_datasets:
                skipped_datasets.append(label)
            continue
        filtered_contexts, folds = cached
        lot_size = lot_size_provider(spec.ticker) if lot_size_provider is not None else 1
        results.append(
            evaluate_candidate(
                ticker=spec.ticker,
                timeframe=spec.timeframe,
                params=spec.params,
                contexts=filtered_contexts,
                folds=folds,
                request=request,
                lot_size=lot_size,
                gate_config=gate_cfg,
            )
        )

    # Block 2 post-pass: multiple-testing deflated t-stat & parameter-neighborhood plateau.
    n_evaluated = max(1, len(results))
    filters = resolve_filter_config(request)
    _apply_post_search_stat_checks(results, n_trials=n_evaluated, filters=filters)

    results.sort(key=candidate_rank_key)
    reported_embargo = max(embargos_used) if embargos_used else request.embargo_bars
    promoted = sum(1 for item in results if item.verdict == "PROMOTED_SHADOW")
    watch = sum(1 for item in results if item.verdict == "CANDIDATE_WATCH")
    rejected_overfit = sum(1 for item in results if item.verdict == "REJECTED_OVERFIT")
    rejected_costs = sum(1 for item in results if item.verdict == "REJECTED_COSTS")
    cost_dominated_trials = sum(1 for item in results if item.cost_dominated)
    cost_pairs = sorted(
        {
            f"{item.ticker} {item.timeframe.value}"
            for item in results
            if item.cost_dominated or item.verdict == "REJECTED_COSTS"
        }
    )
    oos_survivors = sum(
        1
        for item in results
        if item.oos_trades > 0
        and item.oos_expectancy_r is not None
        and item.oos_expectancy_r > ZERO
        and item.oos_net_pnl_rub > ZERO
    )
    duration_ms = int((time.perf_counter() - started) * 1000)
    return SearchReport(
        run_id=f"search_{uuid.uuid4().hex[:12]}",
        created_at=datetime.now(UTC).isoformat(),
        tickers=list(request.tickers),
        timeframes=[tf.value for tf in request.timeframes],
        folds_requested=request.folds,
        embargo_bars=reported_embargo,
        trials_total=len(grid),
        trials_evaluated=len(results),
        trials_skipped=skipped,
        skipped_datasets=sorted(skipped_datasets),
        promoted_shadow=promoted,
        candidate_watch=watch,
        rejected_overfit=rejected_overfit,
        rejected_costs=rejected_costs,
        cost_dominated_trials=cost_dominated_trials,
        cost_dominated_pairs=cost_pairs,
        oos_survivors=oos_survivors,
        duration_ms=duration_ms,
        preset=request.preset,
        filter_config=filters,
        funnel_summary=_build_funnel_summary(results),
        breakdowns=_build_breakdowns(results),
        candidates=results[:MAX_CANDIDATES_IN_REPORT],
        trials=[item.to_summary() for item in results[:MAX_TRIALS_IN_REPORT]],
    )


def _apply_post_search_stat_checks(
    results: list[CandidateResult],
    *,
    n_trials: int,
    filters: SearchFilterConfig,
) -> None:
    """Attach multiple-testing deflated t-stat and 1-step parameter-neighborhood plateau check."""
    if not results:
        return
    # Group candidates sharing the same (ticker, timeframe, strategy, session, comm, threshold).
    groups: dict[tuple[object, ...], list[CandidateResult]] = {}
    for item in results:
        key = (
            item.ticker,
            item.timeframe.value,
            item.params.strategy_id,
            item.params.session_filter,
            item.params.commission_pct,
            item.params.rvol_min,
            item.params.zscore_threshold,
        )
        groups.setdefault(key, []).append(item)

    for group in groups.values():
        tp_vals = sorted({c.params.tp_atr_mult for c in group})
        sl_vals = sorted({c.params.sl_atr_mult for c in group})
        te_vals = sorted({c.params.time_exit_bars for c in group})
        tp_idx = {v: i for i, v in enumerate(tp_vals)}
        sl_idx = {v: i for i, v in enumerate(sl_vals)}
        te_idx = {v: i for i, v in enumerate(te_vals)}
        coord_map: dict[tuple[int, int, int], CandidateResult] = {
            (
                tp_idx[c.params.tp_atr_mult],
                sl_idx[c.params.sl_atr_mult],
                te_idx[c.params.time_exit_bars],
            ): c
            for c in group
        }

        for cand in group:
            cand.n_trials_adjusted = n_trials
            cand.oos_deflated_t_stat = _compute_deflated_t_stat(cand.oos_t_stat, n_trials)
            ci = (
                tp_idx[cand.params.tp_atr_mult],
                sl_idx[cand.params.sl_atr_mult],
                te_idx[cand.params.time_exit_bars],
            )
            neighbors: list[CandidateResult] = []
            for d0, d1, d2 in (
                (-1, 0, 0),
                (1, 0, 0),
                (0, -1, 0),
                (0, 1, 0),
                (0, 0, -1),
                (0, 0, 1),
            ):
                nb = coord_map.get((ci[0] + d0, ci[1] + d1, ci[2] + d2))
                if nb is not None:
                    neighbors.append(nb)
            nb_total = len(neighbors)
            nb_pos = sum(1 for nb in neighbors if nb.oos_net_pnl_rub > ZERO)
            nb_pct = q2(Decimal(nb_pos) / Decimal(nb_total) * HUNDRED) if nb_total > 0 else None
            cand.neighborhood_total = nb_total
            cand.neighborhood_positive = nb_pos
            cand.neighborhood_positive_pct = nb_pct
            isolated = (
                cand.oos_net_pnl_rub > ZERO
                and nb_total >= 2
                and nb_pct is not None
                and nb_pct < MIN_NEIGHBORHOOD_PCT
            )
            cand.isolated_peak = isolated
            if isolated and filters.require_stat_guards:
                cand.filter_reasons.append(
                    f"ISOLATED_PEAK: одинокий пик параметров "
                    f"(соседи в плюсе: {nb_pos}/{nb_total} = {_fmt_dec(nb_pct)}%)"
                )
                cand.passes_filters = False
                if cand.verdict == "PROMOTED_SHADOW":
                    cand.verdict = "CANDIDATE_WATCH"
                    cand.verdict_reason_ru = (
                        f"Потенциал есть, но ISOLATED_PEAK: соседи в плюсе "
                        f"{nb_pos}/{nb_total} ({_fmt_dec(nb_pct)}%)."
                    )


class PortfolioTickerSummary(DecimalModel):
    """Per-ticker OOS summary inside a cross-instrument portfolio evaluation."""

    ticker: str
    oos_trades: int = 0
    oos_gross_pnl_rub: Decimal = ZERO
    oos_fees_rub: Decimal = ZERO
    oos_slippage_rub: Decimal = ZERO
    oos_funding_rub: Decimal = ZERO
    oos_net_pnl_rub: Decimal = ZERO
    oos_expectancy_r: Decimal | None = None
    profitable: bool = False


class PortfolioCandidateResult(DecimalModel):
    """Single strategy parameter set evaluated across a whole basket of instruments."""

    candidate_id: str
    timeframe: Timeframe
    params: CandidateParams
    tickers: list[str]
    verdict: SearchVerdict
    verdict_reason_ru: str
    oos_trades: int = 0
    oos_expectancy_r: Decimal | None = None
    oos_gross_pnl_rub: Decimal = ZERO
    oos_fees_rub: Decimal = ZERO
    oos_slippage_rub: Decimal = ZERO
    oos_funding_rub: Decimal = ZERO
    oos_funding_debit_rub: Decimal = ZERO
    oos_funding_credit_rub: Decimal = ZERO
    oos_net_pnl_rub: Decimal = ZERO
    net_pnl_ex_top1_rub: Decimal = ZERO
    top1_trade_share_pct: Decimal | None = None
    outlier_dependent: bool = False
    portfolio_max_dd_pct: Decimal = ZERO
    portfolio_max_dd_rub: Decimal = ZERO
    stress_2x_net_pnl_rub: Decimal = ZERO
    stress_2x_positive: bool = False
    fees_to_gross_pct: Decimal | None = None
    cost_dominated: bool = False
    profitable_tickers: int = 0
    total_tickers: int = 0
    positive_oos_folds: int = 0
    total_oos_folds: int = 0
    fold_unstable: bool = False
    oos_t_stat: Decimal | None = None
    daily_sharpe: Decimal | None = None
    daily_t_stat: Decimal | None = None
    avg_pairwise_corr: Decimal | None = None
    concurrent_overlap_pct: Decimal = ZERO
    rejected_portfolio_heat: int = 0
    oos_deflated_t_stat: Decimal | None = None
    n_trials_adjusted: int = 1
    stat_insignificant: bool = False
    neighborhood_positive: int = 0
    neighborhood_total: int = 0
    neighborhood_positive_pct: Decimal | None = None
    isolated_peak: bool = False
    filter_reasons: list[str] = Field(default_factory=list)
    passes_filters: bool = True
    # Stage 15B Purged Walk-Forward ML Meta-Labeling honest A/B diagnostics.
    meta_labeling_mode: MetaLabelMode = "off"
    meta_model_kind: str | None = None
    baseline_daily_t_stat: Decimal | None = None
    ml_daily_t_stat: Decimal | None = None
    delta_daily_t_stat: Decimal | None = None
    baseline_max_dd_pct: Decimal | None = None
    ml_max_dd_pct: Decimal | None = None
    baseline_oos_net_pnl_rub: Decimal | None = None
    ml_filtered_signals_count: int = 0
    ml_purged_train_events: int = 0
    ml_improved_oos: bool = False
    per_ticker: list[PortfolioTickerSummary] = Field(default_factory=list)


class PortfolioSearchReport(DecimalModel):
    """Result of a cross-instrument portfolio Walk-Forward search over a ticker basket."""

    run_id: str
    created_at: str
    tickers: list[str]
    timeframes: list[str]
    trials_evaluated: int = 0
    promoted_shadow: int = 0
    candidate_watch: int = 0
    rejected_overfit: int = 0
    rejected_costs: int = 0
    duration_ms: int = 0
    candidates: list[PortfolioCandidateResult] = Field(default_factory=list)


def _ticker_daily_close_returns(contexts: Sequence[BarContext]) -> dict[str, Decimal]:
    """Compute daily close-to-close underlying returns (pure Decimal) keyed by MSK date."""
    last_close_by_day: dict[str, Decimal] = {}
    for ctx in contexts:
        day = ctx.ts.astimezone(MSK_TZ).date().isoformat()
        last_close_by_day[day] = ctx.bar.close
    returns: dict[str, Decimal] = {}
    prev_close: Decimal | None = None
    for day in sorted(last_close_by_day):
        close = last_close_by_day[day]
        if prev_close is not None and prev_close > ZERO:
            returns[day] = (close - prev_close) / prev_close
        prev_close = close
    return returns


def evaluate_portfolio_candidate(
    *,
    tickers: Sequence[str],
    timeframe: Timeframe,
    params: CandidateParams,
    contexts_by_ticker: dict[str, list[BarContext]],
    folds_by_ticker: dict[str, list[WalkForwardFold]],
    request: BotSearchRequest,
    lot_size_provider: Callable[[str], int] | None = None,
    gate_config: GateConfig | None = None,
) -> PortfolioCandidateResult:
    """Evaluate one parameter set across a basket using a single shared-equity account."""
    gate_cfg = gate_config or GateConfig(cost_dominated_pct=request.cost_dominated_pct)
    filters = resolve_filter_config(request)
    strategy = build_strategy(params)
    cid = f"port_{uuid.uuid4().hex[:12]}"

    active_tickers = [t for t in tickers if t in contexts_by_ticker and t in folds_by_ticker]
    all_fold_indices = sorted({f.fold_index for t in active_tickers for f in folds_by_ticker[t]})
    port_cfg = PortfolioReplayConfig(
        timeframe=timeframe,
        initial_capital_rub=request.initial_capital_rub,
        risk_per_trade_pct=request.risk_per_trade_pct,
        max_concurrent_positions=request.max_concurrent_positions,
        max_portfolio_risk_pct=request.max_portfolio_risk_pct,
        tp_atr_mult=params.tp_atr_mult,
        sl_atr_mult=params.sl_atr_mult,
        time_exit_bars=params.time_exit_bars,
        commission_pct=params.commission_pct,
        base_slippage_pct=request.base_slippage_pct,
        session_filter=params.session_filter,
        allow_overnight=request.allow_overnight,
        allow_short=request.allow_short,
        execution_mode=request.execution_mode,
        limit_offset_atr=request.limit_offset_atr,
        limit_ttl_bars=request.limit_ttl_bars,
        overnight_funding_bps_per_day=request.overnight_funding_bps_per_day,
        long_funding_bps_per_day=request.long_funding_bps_per_day,
        short_funding_bps_per_day=request.short_funding_bps_per_day,
        funding_preset=request.funding_preset,
        short_borrow_bps_per_day=request.short_borrow_bps_per_day,
    )

    fold_net_by_idx: dict[int, Decimal] = {}
    fold_trades_by_idx: dict[int, int] = {}
    all_trades_pnl: list[Decimal] = []
    all_trades_r: list[Decimal] = []
    pooled_daily_returns: list[Decimal] = []
    oos_gross = ZERO
    oos_fees = ZERO
    oos_slip = ZERO
    oos_funding_debit = ZERO
    oos_funding_credit = ZERO
    oos_funding_net = ZERO
    oos_net = ZERO
    stress_net = ZERO
    port_max_dd_pct = ZERO
    port_max_dd_rub = ZERO
    rejected_portfolio_heat = 0
    ml_filtered_signals_count = 0
    ml_purged_train_events = 0
    active_meta_kind: str | None = None
    ml_mode: MetaLabelMode = request.enable_meta_labeling
    base_pooled_daily_returns: list[Decimal] = []
    base_max_dd_pct = ZERO
    base_oos_net = ZERO
    total_active_days = 0
    total_overlap_days = 0
    per_ticker_accum: dict[str, dict[str, Decimal | int]] = {
        t: {
            "trades": 0,
            "gross": ZERO,
            "fees": ZERO,
            "slip": ZERO,
            "funding": ZERO,
            "net": ZERO,
            "r_sum": ZERO,
        }
        for t in active_tickers
    }
    ticker_oos_returns: dict[str, dict[str, Decimal]] = {t: {} for t in active_tickers}

    for fidx in all_fold_indices:
        fold_ctxs: dict[str, list[BarContext]] = {}
        train_ctxs: dict[str, list[BarContext]] = {}
        train_end_timestamps: list[datetime] = []
        for ticker in active_tickers:
            match = next((f for f in folds_by_ticker[ticker] if f.fold_index == fidx), None)
            if match is None:
                continue
            sliced = contexts_by_ticker[ticker][match.test_start : match.test_end]
            if sliced:
                fold_ctxs[ticker] = sliced
                ticker_oos_returns[ticker].update(_ticker_daily_close_returns(sliced))
            if ml_mode != "off":
                t_slice = contexts_by_ticker[ticker][match.train_start : match.train_end]
                if t_slice:
                    train_ctxs[ticker] = t_slice
                    train_end_timestamps.append(t_slice[-1].ts)
        if not fold_ctxs:
            continue

        meta_provider = None
        if ml_mode != "off":
            baseline_res = run_portfolio_replay(
                fold_ctxs,
                strategy,
                port_cfg,
                use_gates=request.use_gates,
                gate_config=gate_cfg,
                lot_size_provider=lot_size_provider,
            )
            base_pooled_daily_returns.extend(baseline_res.daily_returns)
            base_oos_net = q2(base_oos_net + baseline_res.net_pnl_rub)
            if baseline_res.max_dd_pct > base_max_dd_pct:
                base_max_dd_pct = baseline_res.max_dd_pct
            if train_ctxs and train_end_timestamps:
                embargo_cutoff_ts = min(train_end_timestamps)
                samples, purged_cnt = collect_purged_train_events(
                    train_ctxs,
                    strategy,
                    lambda t: port_cfg.to_replay_config(
                        t,
                        lot_size=lot_size_provider(t) if lot_size_provider is not None else None,
                    ),
                    embargo_cutoff_ts,
                    use_gates=request.use_gates,
                    gate_config=gate_cfg,
                )
                ml_purged_train_events += purged_cnt
                meta_model = train_meta_model_from_samples(
                    samples,
                    kind=request.meta_model_kind,
                    random_seed=request.seed + fidx,
                )
                active_meta_kind = meta_model.active_kind
                meta_provider = make_meta_policy_provider(
                    meta_model,
                    ml_mode,
                    min_prob=request.meta_min_prob,
                )

        res = run_portfolio_replay(
            fold_ctxs,
            strategy,
            port_cfg,
            use_gates=request.use_gates,
            gate_config=gate_cfg,
            lot_size_provider=lot_size_provider,
            meta_policy_provider=meta_provider,
        )
        ml_filtered_signals_count += res.ml_filtered_signals_count
        oos_gross = q2(oos_gross + res.gross_pnl_rub)
        oos_fees = q2(oos_fees + res.fees_rub)
        oos_slip = q2(oos_slip + res.slippage_rub)
        oos_funding_debit = q2(oos_funding_debit + res.funding_debit_rub)
        oos_funding_credit = q2(oos_funding_credit + res.funding_credit_rub)
        oos_funding_net = q2(oos_funding_net + res.funding_rub)
        oos_net = q2(oos_net + res.net_pnl_rub)
        stress_net = q2(stress_net + res.stress_2x_net_pnl_rub)
        rejected_portfolio_heat += res.rejected_portfolio_heat
        total_active_days += res.active_days
        total_overlap_days += res.overlap_days
        if res.max_dd_pct > port_max_dd_pct:
            port_max_dd_pct = res.max_dd_pct
        if res.max_dd_rub > port_max_dd_rub:
            port_max_dd_rub = res.max_dd_rub
        pooled_daily_returns.extend(res.daily_returns)
        fold_net_by_idx[fidx] = res.net_pnl_rub
        fold_trades_by_idx[fidx] = res.trades_count
        for tr in res.trades:
            all_trades_pnl.append(tr.pnl_rub)
            all_trades_r.append(tr.pnl_r)
        for ticker, stats in res.per_ticker.items():
            acc = per_ticker_accum[ticker]
            acc["trades"] = int(acc["trades"]) + stats.trades_count
            acc["gross"] = q2(Decimal(acc["gross"]) + stats.gross_pnl_rub)
            acc["fees"] = q2(Decimal(acc["fees"]) + stats.fees_rub)
            acc["slip"] = q2(Decimal(acc["slip"]) + stats.slippage_rub)
            acc["funding"] = q2(Decimal(acc["funding"]) + stats.funding_rub)
            acc["net"] = q2(Decimal(acc["net"]) + stats.net_pnl_rub)
            acc["r_sum"] = Decimal(acc["r_sum"]) + sum((tr.pnl_r for tr in stats.trades), ZERO)

    per_ticker: list[PortfolioTickerSummary] = []
    for ticker in active_tickers:
        acc = per_ticker_accum[ticker]
        t_cnt = int(acc["trades"])
        t_net = q2(Decimal(acc["net"]))
        t_exp = q4(Decimal(acc["r_sum"]) / Decimal(t_cnt)) if t_cnt > 0 else None
        per_ticker.append(
            PortfolioTickerSummary(
                ticker=ticker,
                oos_trades=t_cnt,
                oos_gross_pnl_rub=q2(Decimal(acc["gross"])),
                oos_fees_rub=q2(Decimal(acc["fees"])),
                oos_slippage_rub=q2(Decimal(acc["slip"])),
                oos_funding_rub=q2(Decimal(acc["funding"])),
                oos_net_pnl_rub=t_net,
                oos_expectancy_r=t_exp,
                profitable=t_net > ZERO,
            )
        )

    oos_trades = len(all_trades_pnl)
    oos_expectancy_r = q4(sum(all_trades_r, ZERO) / Decimal(oos_trades)) if oos_trades > 0 else None
    net_pnl_ex_top1_rub = q2(oos_net - max(all_trades_pnl)) if all_trades_pnl else ZERO
    top1_trade_share_pct = (
        q2(max(all_trades_pnl) / oos_net * HUNDRED) if all_trades_pnl and oos_net > ZERO else None
    )
    outlier_dependent = oos_net > ZERO and net_pnl_ex_top1_rub <= ZERO
    total_costs = q2(oos_fees + oos_slip + oos_funding_net)
    fees_to_gross_pct = q2(total_costs / abs(oos_gross) * HUNDRED) if oos_gross != ZERO else None
    cost_dominated = oos_trades > 0 and (
        oos_gross <= ZERO
        or (fees_to_gross_pct is not None and fees_to_gross_pct > request.cost_dominated_pct)
    )
    concurrent_overlap_pct = (
        q2(Decimal(total_overlap_days) / Decimal(total_active_days) * HUNDRED)
        if total_active_days > 0
        else ZERO
    )
    daily_sharpe, daily_t_stat = compute_daily_equity_stats(pooled_daily_returns)
    avg_pairwise_corr = compute_avg_pairwise_corr(ticker_oos_returns)
    oos_t_stat = _compute_t_stat(all_trades_r)

    baseline_daily_t_stat: Decimal | None = None
    ml_daily_t_stat: Decimal | None = None
    delta_daily_t_stat: Decimal | None = None
    baseline_max_dd_pct_out: Decimal | None = None
    ml_max_dd_pct_out: Decimal | None = None
    baseline_oos_net_out: Decimal | None = None
    ml_improved_oos = False
    if ml_mode != "off":
        _b_sharpe, baseline_daily_t_stat = compute_daily_equity_stats(base_pooled_daily_returns)
        ml_daily_t_stat = daily_t_stat
        if baseline_daily_t_stat is not None and ml_daily_t_stat is not None:
            delta_daily_t_stat = q4(ml_daily_t_stat - baseline_daily_t_stat)
        baseline_max_dd_pct_out = q2(base_max_dd_pct)
        ml_max_dd_pct_out = q2(port_max_dd_pct)
        baseline_oos_net_out = q2(base_oos_net)
        if oos_trades > 0 and stress_net > ZERO:
            if delta_daily_t_stat is not None and (
                delta_daily_t_stat > ZERO
                or (delta_daily_t_stat == ZERO and port_max_dd_pct < base_max_dd_pct)
            ):
                ml_improved_oos = True
        elif (
            oos_trades > 0
            and base_oos_net <= ZERO
            and oos_net > base_oos_net
            and port_max_dd_pct <= base_max_dd_pct
        ):
            ml_improved_oos = True

    total_tickers = len(per_ticker)
    profitable_tickers = sum(1 for item in per_ticker if item.profitable)
    total_oos_folds = sum(1 for cnt in fold_trades_by_idx.values() if cnt > 0)
    positive_oos_folds = sum(
        1
        for fidx, net in fold_net_by_idx.items()
        if fold_trades_by_idx.get(fidx, 0) > 0 and net > ZERO
    )
    fold_unstable = (
        len(fold_net_by_idx) >= 2
        and oos_net > ZERO
        and (
            total_oos_folds <= 1
            or positive_oos_folds <= 1
            or positive_oos_folds * 2 < total_oos_folds
        )
    )
    # Require BOTH daily portfolio t-stat (correlation-safe!) and trade t-stat to pass.
    stat_insignificant = (
        filters.require_stat_guards
        and filters.min_oos_t_stat > ZERO
        and oos_trades > 0
        and oos_net > ZERO
        and (
            daily_t_stat is None
            or daily_t_stat < filters.min_oos_t_stat
            or oos_t_stat is None
            or oos_t_stat < filters.min_oos_t_stat
        )
    )
    low_oos_sample = (
        filters.min_oos_trades_for_shadow > 0
        and oos_trades > 0
        and oos_trades < filters.min_oos_trades_for_shadow
    )
    filter_reasons: list[str] = []
    if oos_trades == 0:
        verdict: SearchVerdict = "CANDIDATE_WATCH"
        reason = "Нет сделок на OOS по портфелю."
        filter_reasons.append("NO_OOS_TRADES: нет OOS-сделок")
    elif cost_dominated and oos_gross > ZERO:
        verdict = "REJECTED_COSTS"
        reason = f"COST_DOMINATED: издержки {_fmt_dec(fees_to_gross_pct)}% валового."
        filter_reasons.append("COST_DOMINATED: издержки съедают валовой результат")
    elif oos_gross <= ZERO or oos_net <= ZERO:
        verdict = "REJECTED_OVERFIT"
        reason = f"Портфельный OOS Net {_fmt_dec(oos_net)} ₽ ≤ 0."
        filter_reasons.append("OOS_NET_NOT_POSITIVE: портфельный OOS Net ≤ 0")
    else:
        if outlier_dependent:
            filter_reasons.append("OUTLIER_DEPENDENT: прибыль держится на 1 сделке")
        if fold_unstable:
            filter_reasons.append(
                f"FOLD_UNSTABLE: {positive_oos_folds}/{total_oos_folds} фолдов в плюсе"
            )
        if stat_insignificant:
            filter_reasons.append(
                f"STAT_INSIGNIFICANT: daily_t={_fmt_dec(daily_t_stat)}, "
                f"trade_t={_fmt_dec(oos_t_stat)}"
            )
        if low_oos_sample:
            filter_reasons.append(
                f"LOW_OOS_SAMPLE: {oos_trades} < {filters.min_oos_trades_for_shadow}"
            )
        if total_tickers >= 2 and profitable_tickers * 2 < total_tickers:
            filter_reasons.append(
                f"LOW_BREADTH: прибыльных тикеров {profitable_tickers}/{total_tickers} < 50%"
            )
        if port_max_dd_pct > request.max_dd_pct:
            filter_reasons.append(
                f"MAX_DD_EXCEEDED: портфельный Max DD {port_max_dd_pct}% > {request.max_dd_pct}%"
            )
        if filters.require_positive_stress_2x and stress_net <= ZERO:
            filter_reasons.append(f"STRESS_2X_NEGATIVE: Stress 2× {stress_net} ₽ ≤ 0")
        if filter_reasons:
            verdict = "CANDIDATE_WATCH"
            reason = "Портфель в плюсе, но: " + "; ".join(filter_reasons) + "."
        else:
            verdict = "PROMOTED_SHADOW"
            reason = (
                f"Портфель {profitable_tickers}/{total_tickers} тикеров · "
                f"OOS {oos_trades} сделок · Net {oos_net} ₽ · "
                f"daily_t={_fmt_dec(daily_t_stat)} · Max DD {port_max_dd_pct}%."
            )

    return PortfolioCandidateResult(
        candidate_id=cid,
        timeframe=timeframe,
        params=params,
        tickers=[item.ticker for item in per_ticker],
        verdict=verdict,
        verdict_reason_ru=reason,
        oos_trades=oos_trades,
        oos_expectancy_r=oos_expectancy_r,
        oos_gross_pnl_rub=oos_gross,
        oos_fees_rub=oos_fees,
        oos_slippage_rub=oos_slip,
        oos_funding_rub=oos_funding_net,
        oos_funding_debit_rub=oos_funding_debit,
        oos_funding_credit_rub=oos_funding_credit,
        oos_net_pnl_rub=oos_net,
        net_pnl_ex_top1_rub=net_pnl_ex_top1_rub,
        top1_trade_share_pct=top1_trade_share_pct,
        outlier_dependent=outlier_dependent,
        portfolio_max_dd_pct=port_max_dd_pct,
        portfolio_max_dd_rub=port_max_dd_rub,
        stress_2x_net_pnl_rub=stress_net,
        stress_2x_positive=stress_net > ZERO,
        fees_to_gross_pct=fees_to_gross_pct,
        cost_dominated=cost_dominated,
        profitable_tickers=profitable_tickers,
        total_tickers=total_tickers,
        positive_oos_folds=positive_oos_folds,
        total_oos_folds=total_oos_folds,
        fold_unstable=fold_unstable,
        oos_t_stat=oos_t_stat,
        daily_sharpe=daily_sharpe,
        daily_t_stat=daily_t_stat,
        avg_pairwise_corr=avg_pairwise_corr,
        concurrent_overlap_pct=concurrent_overlap_pct,
        rejected_portfolio_heat=rejected_portfolio_heat,
        oos_deflated_t_stat=_compute_deflated_t_stat(daily_t_stat, 1),
        n_trials_adjusted=1,
        stat_insignificant=stat_insignificant,
        filter_reasons=filter_reasons,
        passes_filters=len(filter_reasons) == 0,
        meta_labeling_mode=ml_mode,
        meta_model_kind=active_meta_kind,
        baseline_daily_t_stat=baseline_daily_t_stat,
        ml_daily_t_stat=ml_daily_t_stat,
        delta_daily_t_stat=delta_daily_t_stat,
        baseline_max_dd_pct=baseline_max_dd_pct_out,
        ml_max_dd_pct=ml_max_dd_pct_out,
        baseline_oos_net_pnl_rub=baseline_oos_net_out,
        ml_filtered_signals_count=ml_filtered_signals_count,
        ml_purged_train_events=ml_purged_train_events,
        ml_improved_oos=ml_improved_oos,
        per_ticker=per_ticker,
    )


def run_portfolio_search(
    request: BotSearchRequest,
    *,
    candle_provider: Callable[[str, Timeframe, int], Sequence[Candle]],
    lot_size_provider: Callable[[str], int] | None = None,
    gate_config: GateConfig | None = None,
) -> PortfolioSearchReport:
    """Evaluate shared strategy parameter sets across the entire requested ticker basket."""
    started = time.perf_counter()
    gate_cfg = gate_config or GateConfig(cost_dominated_pct=request.cost_dominated_pct)
    filters = resolve_filter_config(request)
    strategy_ids = list(request.strategies) if request.strategies else list(BOT_STRATEGY_IDS)
    session_filters = _resolve_session_filters(request)
    explicit_embargo = "embargo_bars" in request.model_fields_set

    results: list[PortfolioCandidateResult] = []
    for timeframe in request.timeframes:
        eff_sessions: Sequence[SessionFilter] = (
            ("all",)
            if timeframe in (Timeframe.H4, Timeframe.D1) and not request.session_filters
            else session_filters
        )
        param_list: list[CandidateParams] = []
        for strategy_id in strategy_ids:
            param_list.extend(
                _param_sets_for_strategy(strategy_id, request, eff_sessions, timeframe=timeframe)
            )
        if not param_list:
            continue
        max_te = max(p.time_exit_bars for p in param_list)
        embargo_for_tf = resolve_embargo_bars(
            timeframe, max_te, request.embargo_bars, explicit=explicit_embargo
        )
        # Preload contexts and folds per (ticker, session_filter).
        raw_ctxs: dict[str, list[BarContext]] = {}
        for ticker in request.tickers:
            candles = list(candle_provider(ticker, timeframe, request.bars))
            if candles:
                raw_ctxs[ticker] = build_bar_contexts(candles)
        folds_cache: dict[
            str, tuple[dict[str, list[BarContext]], dict[str, list[WalkForwardFold]]]
        ] = {}
        for sf in {p.session_filter for p in param_list}:
            c_map: dict[str, list[BarContext]] = {}
            f_map: dict[str, list[WalkForwardFold]] = {}
            for ticker, ctxs in raw_ctxs.items():
                filtered = filter_contexts_by_session(ctxs, sf)
                try:
                    folds = build_walk_forward_folds(
                        len(filtered),
                        folds=request.folds,
                        embargo_bars=embargo_for_tf,
                        min_train_bars=request.min_train_bars,
                        min_test_bars=request.min_test_bars,
                    )
                except WalkForwardError:
                    continue
                c_map[ticker] = filtered
                f_map[ticker] = folds
            folds_cache[sf] = (c_map, f_map)

        for params in param_list:
            c_map, f_map = folds_cache[params.session_filter]
            if not c_map:
                continue
            results.append(
                evaluate_portfolio_candidate(
                    tickers=request.tickers,
                    timeframe=timeframe,
                    params=params,
                    contexts_by_ticker=c_map,
                    folds_by_ticker=f_map,
                    request=request,
                    lot_size_provider=lot_size_provider,
                    gate_config=gate_cfg,
                )
            )

    # Apply multiple-testing deflated t-stat & 1-step parameter-neighborhood plateau check.
    n_trials = max(1, len(results))
    groups: dict[tuple[object, ...], list[PortfolioCandidateResult]] = {}
    for item in results:
        key = (
            item.timeframe.value,
            item.params.strategy_id,
            item.params.session_filter,
            item.params.commission_pct,
            item.params.rvol_min,
            item.params.zscore_threshold,
        )
        groups.setdefault(key, []).append(item)
    for group in groups.values():
        tp_vals = sorted({c.params.tp_atr_mult for c in group})
        sl_vals = sorted({c.params.sl_atr_mult for c in group})
        te_vals = sorted({c.params.time_exit_bars for c in group})
        tp_idx = {v: i for i, v in enumerate(tp_vals)}
        sl_idx = {v: i for i, v in enumerate(sl_vals)}
        te_idx = {v: i for i, v in enumerate(te_vals)}
        coord_map = {
            (
                tp_idx[c.params.tp_atr_mult],
                sl_idx[c.params.sl_atr_mult],
                te_idx[c.params.time_exit_bars],
            ): c
            for c in group
        }
        for cand in group:
            cand.n_trials_adjusted = n_trials
            cand.oos_deflated_t_stat = _compute_deflated_t_stat(cand.daily_t_stat, n_trials)
            ci = (
                tp_idx[cand.params.tp_atr_mult],
                sl_idx[cand.params.sl_atr_mult],
                te_idx[cand.params.time_exit_bars],
            )
            nbs = [
                coord_map[k]
                for k in (
                    (ci[0] - 1, ci[1], ci[2]),
                    (ci[0] + 1, ci[1], ci[2]),
                    (ci[0], ci[1] - 1, ci[2]),
                    (ci[0], ci[1] + 1, ci[2]),
                    (ci[0], ci[1], ci[2] - 1),
                    (ci[0], ci[1], ci[2] + 1),
                )
                if k in coord_map
            ]
            cand.neighborhood_total = len(nbs)
            cand.neighborhood_positive = sum(1 for nb in nbs if nb.oos_net_pnl_rub > ZERO)
            cand.neighborhood_positive_pct = (
                q2(Decimal(cand.neighborhood_positive) / Decimal(cand.neighborhood_total) * HUNDRED)
                if cand.neighborhood_total > 0
                else None
            )
            isolated = (
                cand.oos_net_pnl_rub > ZERO
                and cand.neighborhood_total >= 2
                and cand.neighborhood_positive_pct is not None
                and cand.neighborhood_positive_pct < MIN_NEIGHBORHOOD_PCT
            )
            cand.isolated_peak = isolated
            if isolated and filters.require_stat_guards:
                cand.filter_reasons.append(
                    f"ISOLATED_PEAK: соседи в плюсе "
                    f"{cand.neighborhood_positive}/{cand.neighborhood_total} "
                    f"({_fmt_dec(cand.neighborhood_positive_pct)}%)"
                )
                cand.passes_filters = False
                if cand.verdict == "PROMOTED_SHADOW":
                    cand.verdict = "CANDIDATE_WATCH"
                    cand.verdict_reason_ru = (
                        f"Портфель в плюсе, но ISOLATED_PEAK "
                        f"({cand.neighborhood_positive}/{cand.neighborhood_total})."
                    )

    results.sort(
        key=lambda c: (
            -(1 if c.passes_filters else 0),
            -(1 if c.oos_trades > 0 else 0),
            -(1 if c.stress_2x_positive else 0),
            -(0 if c.cost_dominated else 1),
            -c.oos_net_pnl_rub,
            c.timeframe.value,
            c.params.strategy_id,
        )
    )
    duration_ms = int((time.perf_counter() - started) * 1000)
    return PortfolioSearchReport(
        run_id=f"portsearch_{uuid.uuid4().hex[:12]}",
        created_at=datetime.now(UTC).isoformat(),
        tickers=list(request.tickers),
        timeframes=[tf.value for tf in request.timeframes],
        trials_evaluated=len(results),
        promoted_shadow=sum(1 for r in results if r.verdict == "PROMOTED_SHADOW"),
        candidate_watch=sum(1 for r in results if r.verdict == "CANDIDATE_WATCH"),
        rejected_overfit=sum(1 for r in results if r.verdict == "REJECTED_OVERFIT"),
        rejected_costs=sum(1 for r in results if r.verdict == "REJECTED_COSTS"),
        duration_ms=duration_ms,
        candidates=results[:MAX_CANDIDATES_IN_REPORT],
    )
