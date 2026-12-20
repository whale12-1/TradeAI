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
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator

from src.bots.evaluator import (
    GateConfig,
    ReplayConfig,
    StrategyReplayResult,
    run_strategy_replay,
)
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    DipBuySweepStrategy,
    MeanReversionZScoreStrategy,
    OrbRvolStrategy,
    build_bar_contexts,
)
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, Timeframe, q2, q4
from src.domain.risk_engine import parse_strict_decimal

SessionFilter = Literal["all", "main_only", "no_evening"]
SearchVerdict = Literal[
    "PROMOTED_SHADOW",
    "CANDIDATE_WATCH",
    "REJECTED_OVERFIT",
    "REJECTED_COSTS",
]

SESSION_FILTERS: tuple[str, ...] = ("all", "main_only", "no_evening")
SEARCH_VERDICTS: tuple[str, ...] = (
    "PROMOTED_SHADOW",
    "CANDIDATE_WATCH",
    "REJECTED_OVERFIT",
    "REJECTED_COSTS",
)

DEFAULT_TICKERS: tuple[str, ...] = ("SBER", "LKOH", "T", "GAZP")
DEFAULT_TIMEFRAMES: tuple[Timeframe, ...] = (Timeframe.M5, Timeframe.M15, Timeframe.H1)
DEFAULT_TP_OPTIONS: tuple[Decimal, ...] = (Decimal("2.0"), Decimal("3.0"), Decimal("4.0"))
DEFAULT_SL_OPTIONS: tuple[Decimal, ...] = (Decimal("1.5"), Decimal("2.0"), Decimal("2.5"))
DEFAULT_TIME_EXIT_OPTIONS: tuple[int, ...] = (8, 16, 32)
DEFAULT_RVOL_OPTIONS: tuple[Decimal, ...] = (Decimal("1.2"), Decimal("1.5"), Decimal("2.0"))
DEFAULT_ZSCORE_OPTIONS: tuple[Decimal, ...] = (Decimal("1.5"), Decimal("2.0"), Decimal("2.5"))
MIN_STABILITY_PCT = Decimal("50.00")
MAX_CANDIDATES_IN_REPORT = 24
_MAX_COST_PENALTY_PCT = Decimal("500")
_DEFAULT_RVOL_MIN = Decimal("1.5")
_DEFAULT_ZSCORE = Decimal("2.0")


class WalkForwardError(ValueError):
    """Raised when history is too short to build even a single Walk-Forward fold."""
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
    seed: int = Field(default=42, ge=0, le=2_000_000_000)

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
    candidates: list[CandidateResult] = Field(default_factory=list)
    trials: list[TrialSummary] = Field(default_factory=list)



_ONE = Decimal("1")
MAX_TRIALS_IN_REPORT = 64


@dataclass(frozen=True, slots=True)
class _TrialSpec:
    """One grid point: dataset (ticker + timeframe) and its parameter set."""

    ticker: str
    timeframe: Timeframe
    params: CandidateParams


def build_strategy(params: CandidateParams) -> BotStrategy:
    """Instantiate a Stage 10 base strategy with the candidate thresholds applied."""
    strategy_id = params.strategy_id
    if strategy_id == "orb_rvol":
        return OrbRvolStrategy(rvol_min=params.rvol_min or _DEFAULT_RVOL_MIN)
    if strategy_id == "mean_reversion_zscore":
        return MeanReversionZScoreStrategy(std_mult=params.zscore_threshold or _DEFAULT_ZSCORE)
    if strategy_id == "dip_buy_sweep":
        return DipBuySweepStrategy(volume_spike_mult=params.rvol_min or _DEFAULT_RVOL_MIN)
    if strategy_id == "vwap_pullback":
        return STRATEGIES_BY_ID["vwap_pullback"]
    raise ValueError(f"Неизвестная стратегия бота: {strategy_id}")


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
) -> list[CandidateParams]:
    tp_opts = request.tp_atr_options or list(DEFAULT_TP_OPTIONS)
    sl_opts = request.sl_atr_options or list(DEFAULT_SL_OPTIONS)
    te_opts = request.time_exit_options or list(DEFAULT_TIME_EXIT_OPTIONS)
    rvol_opts = request.rvol_options or list(DEFAULT_RVOL_OPTIONS)
    zscore_opts = request.zscore_options or list(DEFAULT_ZSCORE_OPTIONS)
    comm_opts = request.commission_pct_options
    thresholds: list[Decimal | None]
    if strategy_id == "orb_rvol":
        thresholds = list(rvol_opts)
    elif strategy_id == "mean_reversion_zscore":
        thresholds = list(zscore_opts)
    elif strategy_id == "dip_buy_sweep":
        thresholds = list(rvol_opts)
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
                                        if strategy_id in ("orb_rvol", "dip_buy_sweep")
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
            for strategy_id in strategy_ids:
                for params in _param_sets_for_strategy(strategy_id, request, session_filters):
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
    max_dd_pct: Decimal = ZERO
    days: int = 0
    profitable_days: int = 0

    def add(self, result: StrategyReplayResult) -> None:
        self.trades += result.trades_count
        self.wins += result.wins_count
        self.pnl_r_sum += sum((trade.pnl_r for trade in result.trades), ZERO)
        self.net_pnl_rub = q2(self.net_pnl_rub + result.net_pnl_rub)
        self.gross_pnl_rub = q2(self.gross_pnl_rub + result.gross_pnl_rub)
        if result.max_dd_pct > self.max_dd_pct:
            self.max_dd_pct = result.max_dd_pct
        self.days += result.days_traded
        self.profitable_days += sum(1 for value in result.daily_pnl.values() if value > ZERO)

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

    def cost_dominated(self, threshold: Decimal) -> bool:
        if self.trades <= 0:
            return False
        pct = self.fees_to_gross_pct
        return self.gross_pnl_rub <= ZERO or (pct is not None and pct > threshold)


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
    )
    is_agg = _SideAggregate()
    oos_agg = _SideAggregate()
    fold_metrics: list[FoldMetrics] = []
    boundaries: list[WalkForwardFold] = []
    positive_folds = 0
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
        if oos_result.expectancy_r is not None and oos_result.expectancy_r > ZERO:
            positive_folds += 1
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
            try:
                folds = build_walk_forward_folds(
                    len(filtered),
                    folds=request.folds,
                    embargo_bars=request.embargo_bars,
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


    results.sort(
        key=lambda item: (
            -item.composite_score,
            item.ticker,
            item.timeframe.value,
            item.params.strategy_id,
        )
    )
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
        embargo_bars=request.embargo_bars,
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
        candidates=results[:MAX_CANDIDATES_IN_REPORT],
        trials=[item.to_summary() for item in results[:MAX_TRIALS_IN_REPORT]],
    )

