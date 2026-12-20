"""Stage 11 tests: Walk-Forward IS/OOS anti-leakage, COST_DOMINATED, Drift Guard, search API."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.bots import create_bots_router
from src.bots.evaluator import GateConfig, ReplayConfig, run_strategy_replay
from src.bots.runner import (
    BotReplayRequest,
    BotRunnerService,
    CandidateBlockedError,
    CandidateNotFoundError,
    DriftGuardConfig,
)
from src.bots.search import (
    BotSearchRequest,
    CandidateParams,
    WalkForwardError,
    build_walk_forward_folds,
    evaluate_candidate,
    run_walk_forward_search,
)
from src.bots.strategies import (
    BarContext,
    BotStrategy,
    SessionBucket,
    Signal,
    build_bar_contexts,
)
from src.db.bot_store import BotCandidateRecord, init_bot_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory, utc_now
from src.domain.models import ZERO, Candle, Timeframe, q2

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candle(
    ts: datetime,
    *,
    open_: str = "100.00",
    high: str = "100.20",
    low: str = "99.80",
    close: str = "100.00",
    volume: str = "100",
) -> Candle:
    return Candle(
        ticker="TEST",
        timeframe=Timeframe.M5,
        ts=ts,
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume),
    )


def _base_ctx(idx: int, ts: datetime, bar: Candle, **overrides: Any) -> BarContext:
    defaults: dict[str, Any] = {
        "ticker": bar.ticker,
        "timeframe": bar.timeframe,
        "idx": idx,
        "ts": ts,
        "bar": bar,
        "session": "main",
        "bars_in_session": idx + 1,
        "atr": Decimal("1.0000"),
        "vwap": Decimal("100.0000"),
    }
    defaults.update(overrides)
    return BarContext(**defaults)


class _SignalOnBarStrategy(BotStrategy):
    """Deterministic strategy emitting LONG on configured bar indexes."""

    id = "test_signal_on_bar"
    name_ru = "Test signal"
    description_ru = "Emits LONG on given bar indexes."

    def __init__(self, signal_indexes: set[int]) -> None:
        self._signal_indexes = signal_indexes

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx in self._signal_indexes:
            return Signal(direction="LONG", reason="test signal")
        return None


def _flat_contexts(count: int, *, start: datetime | None = None) -> list[BarContext]:
    base_ts = start or datetime(2026, 12, 15, 7, 0, tzinfo=UTC)
    contexts: list[BarContext] = []
    for idx in range(count):
        ts = base_ts + timedelta(minutes=5 * idx)
        contexts.append(_base_ctx(idx, ts, _candle(ts)))
    return contexts


def _with_bar(
    contexts: list[BarContext],
    idx: int,
    *,
    open_: str,
    high: str,
    low: str,
    close: str,
    session: SessionBucket | None = None,
) -> None:
    ctx = contexts[idx]
    bar = _candle(ctx.ts, open_=open_, high=high, low=low, close=close, volume="100")
    contexts[idx] = _base_ctx(
        idx,
        ctx.ts,
        bar,
        session=session or ctx.session,
        bars_in_session=ctx.bars_in_session,
    )


def _orb_win_days(days: int = 8, bars_per_day: int = 60) -> list[Candle]:
    """Each MSK day: 20 flat bars, RVOL breakout, then a TP-hitting rally (profitable)."""
    start = datetime(2026, 11, 2, 7, 0, tzinfo=UTC)
    candles: list[Candle] = []
    for day in range(days):
        day_start = start + timedelta(days=day)
        for idx in range(bars_per_day):
            ts = day_start + timedelta(minutes=5 * idx)
            if idx < 20:
                candles.append(
                    _candle(ts, open_="99.50", high="100.00", low="99.00", close="99.60")
                )
            elif idx == 20:
                candles.append(
                    _candle(
                        ts,
                        open_="99.80",
                        high="101.30",
                        low="99.70",
                        close="101.20",
                        volume="300",
                    )
                )
            elif 21 <= idx <= 30:
                step = Decimal(idx - 21)
                base = Decimal("101.2") + step * Decimal("0.4")
                candles.append(
                    _candle(
                        ts,
                        open_=str(base),
                        high=str(base + Decimal("0.6")),
                        low=str(base - Decimal("0.1")),
                        close=str(base + Decimal("0.5")),
                        volume="120",
                    )
                )
            else:
                candles.append(
                    _candle(
                        ts,
                        open_="105.00",
                        high="105.40",
                        low="104.60",
                        close="105.00",
                        volume="90",
                    )
                )
    return candles


def _orb_loss_days(days: int = 6, bars_per_day: int = 60) -> list[Candle]:
    """Each MSK day: ORB breakout followed by an immediate 2×ATR stop-out (losing)."""
    start = datetime(2026, 11, 2, 7, 0, tzinfo=UTC)
    candles: list[Candle] = []
    for day in range(days):
        day_start = start + timedelta(days=day)
        for idx in range(bars_per_day):
            ts = day_start + timedelta(minutes=5 * idx)
            if idx < 20:
                candles.append(
                    _candle(ts, open_="99.50", high="100.00", low="99.00", close="99.60")
                )
            elif idx == 20:
                candles.append(
                    _candle(
                        ts,
                        open_="99.80",
                        high="101.30",
                        low="99.70",
                        close="101.20",
                        volume="300",
                    )
                )
            elif idx == 21:
                candles.append(
                    _candle(
                        ts,
                        open_="101.20",
                        high="101.30",
                        low="90.00",
                        close="90.50",
                        volume="120",
                    )
                )
            else:
                candles.append(
                    _candle(
                        ts,
                        open_="90.50",
                        high="91.00",
                        low="90.00",
                        close="90.60",
                        volume="80",
                    )
                )
    return candles


class _FakeMarketStore:
    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 500) -> list[Candle]:
        return list(self._candles)[-limit:]


def _test_session_factory(tmp_path: Path) -> tuple[Any, Any]:
    engine = create_sqlite_engine(tmp_path / "stage11_bots.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    return make_session_factory(engine), engine


def _build_runner(
    tmp_path: Path,
    candles: list[Candle],
    *,
    drift_guard: DriftGuardConfig | None = None,
    kill_switch: list[bool] | None = None,
) -> tuple[BotRunnerService, Any, list[bool]]:
    session_factory, engine = _test_session_factory(tmp_path)
    halt_state = kill_switch if kill_switch is not None else [False]
    runner = BotRunnerService(
        session_factory=session_factory,
        market_store=_FakeMarketStore(candles),
        kill_switch_provider=lambda: halt_state[0],
        drift_guard=drift_guard,
    )
    return runner, engine, halt_state


def _win_search_request(**overrides: Any) -> BotSearchRequest:
    defaults: dict[str, Any] = {
        "tickers": ["TEST"],
        "timeframes": [Timeframe.M5],
        "strategies": ["orb_rvol"],
        "bars": 480,
        "max_trials": 4,
        "folds": 1,
        "embargo_bars": 5,
        "min_train_bars": 120,
        "min_test_bars": 60,
        "tp_atr_options": [Decimal("3.0")],
        "sl_atr_options": [Decimal("2.0")],
        "time_exit_options": [16],
        "rvol_options": [Decimal("1.5")],
        "session_filters": ["all"],
        "commission_pct_options": [Decimal("0.0")],
        "min_trades": 2,
        "min_days": 1,
        "use_gates": False,
    }
    defaults.update(overrides)
    return BotSearchRequest(**defaults)



# ---------------------------------------------------------------------------
# Walk-Forward geometry & anti-leakage
# ---------------------------------------------------------------------------


def test_walk_forward_folds_respect_embargo_and_disjoint_windows() -> None:
    folds = build_walk_forward_folds(
        914, folds=3, embargo_bars=20, min_train_bars=120, min_test_bars=60
    )
    assert len(folds) == 3
    block = (914 - 20 * 3) // 4
    assert block == 213
    for idx, fold in enumerate(folds):
        assert fold.fold_index == idx
        assert fold.train_end - fold.train_start == block
        assert fold.test_end - fold.test_start == block
        assert fold.test_start - fold.train_end == 20  # embargo gap in bars
        assert fold.train_end <= fold.test_start
        assert fold.test_end <= 914
        if idx > 0:
            # Rolling origin: fold i trains on exactly the window fold i−1 was tested on.
            assert folds[idx - 1].test_start == fold.train_start
            assert folds[idx - 1].test_end == fold.train_end

    # Requested folds do not fit → the engine deterministically reduces the fold count.
    reduced = build_walk_forward_folds(
        400, folds=3, embargo_bars=20, min_train_bars=120, min_test_bars=60
    )
    assert len(reduced) == 2
    for fold in reduced:
        assert fold.test_start - fold.train_end == 20

    with pytest.raises(WalkForwardError):
        build_walk_forward_folds(
            100, folds=3, embargo_bars=20, min_train_bars=120, min_test_bars=60
        )
    with pytest.raises(ValueError):
        build_walk_forward_folds(1000, folds=0)


def _leak_request() -> BotSearchRequest:
    return _win_search_request(
        bars=480,
        folds=1,
        embargo_bars=10,
        min_train_bars=120,
        min_test_bars=60,
    )


def test_is_window_ignores_future_candles_and_embargo_gap() -> None:
    candles = _orb_win_days()
    request = _leak_request()
    folds = build_walk_forward_folds(
        len(candles),
        folds=request.folds,
        embargo_bars=request.embargo_bars,
        min_train_bars=request.min_train_bars,
        min_test_bars=request.min_test_bars,
    )
    fold = folds[0]
    params = CandidateParams(
        strategy_id="orb_rvol",
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=16,
        session_filter="all",
        rvol_min=Decimal("1.5"),
        commission_pct=Decimal("0.0"),
    )

    def _evaluate(raw: list[Candle]) -> Any:
        return evaluate_candidate(
            ticker="TEST",
            timeframe=Timeframe.M5,
            params=params,
            contexts=build_bar_contexts(raw),
            folds=folds,
            request=request,
            candidate_id="cand_leak",
        )

    base = _evaluate(candles)
    assert base.is_trades >= 1
    assert base.oos_trades >= 1

    # 1) Mutating the embargo gap (past-for-OOS warm-up bars) must not touch the IS window.
    gap_mutated = list(candles)
    for i in range(fold.train_end, fold.test_start):
        c = gap_mutated[i]
        gap_mutated[i] = c.model_copy(
            update={
                "high": c.high * Decimal("3"),
                "low": c.low * Decimal("0.4"),
                "close": c.close * Decimal("2.5"),
                "volume": c.volume * 25,
            }
        )
    gap_result = _evaluate(gap_mutated)
    for field in ("is_trades", "is_expectancy_r", "is_net_pnl_rub", "is_gross_pnl_rub"):
        assert getattr(gap_result, field) == getattr(base, field), field

    # 2) Mutating everything from the OOS start onwards must leave IS untouched.
    future_mutated = list(candles)
    for i in range(fold.test_start, len(future_mutated)):
        c = future_mutated[i]
        future_mutated[i] = c.model_copy(
            update={
                "open": c.open * Decimal("1.5"),
                "high": c.high * Decimal("2.1"),
                "low": c.low * Decimal("0.6"),
                "close": c.close * Decimal("1.9"),
                "volume": c.volume * 10,
            }
        )
    future_result = _evaluate(future_mutated)
    for field in (
        "is_trades",
        "is_expectancy_r",
        "is_net_pnl_rub",
        "is_gross_pnl_rub",
        "is_max_dd_pct",
        "is_fees_to_gross_pct",
    ):
        assert getattr(future_result, field) == getattr(base, field), field
    assert future_result.folds[0].is_expectancy_r == base.folds[0].is_expectancy_r
    # …while the OOS window genuinely reacts to the mutated future.
    assert (future_result.oos_net_pnl_rub, future_result.oos_trades) != (
        base.oos_net_pnl_rub,
        base.oos_trades,
    )

    boundary = base.fold_boundaries[0]
    assert boundary.embargo_bars == 10
    assert boundary.train_end <= boundary.test_start - 10
    assert boundary.train_end_ts is not None
    assert boundary.test_start_ts is not None
    assert datetime.fromisoformat(boundary.train_end_ts) < datetime.fromisoformat(
        boundary.test_start_ts
    )



# ---------------------------------------------------------------------------
# Honest costs & COST_DOMINATED
# ---------------------------------------------------------------------------


def _tp_contexts() -> list[BarContext]:
    contexts = _flat_contexts(8)
    _with_bar(contexts, 2, open_="100.0000", high="100.4000", low="99.9000", close="100.1000")
    _with_bar(contexts, 3, open_="100.5000", high="110.0000", low="100.4000", close="105.0000")
    return contexts


def _replay_basic(commission_pct: Decimal) -> Any:
    config = ReplayConfig(
        ticker="TEST",
        timeframe=Timeframe.M5,
        initial_capital_rub=Decimal("100000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=16,
        commission_pct=commission_pct,
        base_slippage_pct=Decimal("0.00"),
        lot_size=1,
    )
    gates = GateConfig(
        base_spread_bps=Decimal("2.00"),
        thin_session_spread_mult=Decimal("1.0"),
        min_trades_for_shadow=1,
    )
    return run_strategy_replay(
        [],
        _SignalOnBarStrategy({1}),
        config,
        use_gates=False,
        gate_config=gates,
        contexts=_tp_contexts(),
    )


def test_evaluator_cost_dominated_flag_and_frozen_status() -> None:
    # Expensive tariff: the gross edge exists but costs eat > 80% of it.
    result = _replay_basic(Decimal("5.0"))
    assert result.trades_count == 1
    assert result.gross_pnl_rub > ZERO
    assert result.fees_rub == result.commission_rub > ZERO
    assert result.slippage_rub == result.slippage_cost_rub > ZERO
    assert result.net_pnl_rub == q2(result.gross_pnl_rub - result.fees_rub - result.slippage_rub)
    assert result.net_pnl_rub < ZERO
    assert result.fees_to_gross_pct is not None
    assert result.fees_to_gross_pct > Decimal("80")
    assert result.cost_share_pct == result.fees_to_gross_pct
    assert result.cost_dominated is True
    assert result.cost_flag == "COST_DOMINATED"
    assert result.status == "FROZEN"
    assert "COST_DOMINATED" in result.status_reason_ru

    # Cheap tariff on the same setup: costs stay in a normal range.
    cheap = _replay_basic(Decimal("0.05"))
    assert cheap.gross_pnl_rub > ZERO
    assert cheap.fees_to_gross_pct is not None
    assert cheap.fees_to_gross_pct < Decimal("80")
    assert cheap.cost_dominated is False
    assert cheap.cost_flag == "OK"
    assert cheap.status != "FROZEN"

    # Non-positive gross is COST_DOMINATED as well ("эджа нет даже до издержек").
    loss_contexts = _flat_contexts(8)
    _with_bar(loss_contexts, 2, open_="100.0000", high="100.4000", low="70.0000", close="95.0000")
    loss_config = ReplayConfig(
        ticker="TEST",
        timeframe=Timeframe.M5,
        initial_capital_rub=Decimal("100000.00"),
        commission_pct=Decimal("0.05"),
        base_slippage_pct=Decimal("0.00"),
        lot_size=1,
    )
    loss = run_strategy_replay(
        [],
        _SignalOnBarStrategy({1}),
        loss_config,
        use_gates=False,
        gate_config=GateConfig(
            base_spread_bps=Decimal("2.00"), thin_session_spread_mult=Decimal("1.0")
        ),
        contexts=loss_contexts,
    )
    assert loss.trades_count == 1
    assert loss.gross_pnl_rub < ZERO
    assert loss.cost_dominated is True
    assert loss.cost_flag == "COST_DOMINATED"



# ---------------------------------------------------------------------------
# Candidate verdicts: PROMOTED_SHADOW / CANDIDATE_WATCH / REJECTED_*
# ---------------------------------------------------------------------------

_SIGNAL_BARS = {10, 30, 50, 70, 110, 130, 150, 170}


def _candidate_request(**overrides: Any) -> BotSearchRequest:
    defaults: dict[str, Any] = {
        "tickers": ["TEST"],
        "timeframes": [Timeframe.M5],
        "strategies": ["orb_rvol"],
        "bars": 200,
        "max_trials": 1,
        "folds": 1,
        "embargo_bars": 10,
        "min_train_bars": 60,
        "min_test_bars": 40,
        "tp_atr_options": [Decimal("3.0")],
        "sl_atr_options": [Decimal("2.0")],
        "time_exit_options": [16],
        "rvol_options": [Decimal("1.5")],
        "session_filters": ["all"],
        "commission_pct_options": [Decimal("0.05")],
        "min_trades": 2,
        "min_days": 1,
        "use_gates": False,
    }
    defaults.update(overrides)
    return BotSearchRequest(**defaults)


def _signal_contexts(*, oos_outcome: str = "tp") -> list[BarContext]:
    contexts = _flat_contexts(200)
    for idx in (10, 30, 50, 70):
        _with_bar(
            contexts, idx + 2, open_="100.0000", high="110.0000", low="99.9000", close="100.0"
        )
    for idx in (110, 130, 150, 170):
        if oos_outcome == "tp":
            _with_bar(
                contexts, idx + 2, open_="100.0000", high="110.0000", low="99.9000", close="100.0"
            )
        else:
            _with_bar(
                contexts, idx + 2, open_="100.0000", high="100.1000", low="90.0000", close="95.0"
            )
    return contexts


def _evaluate_signals(
    request: BotSearchRequest,
    *,
    contexts: list[BarContext],
    commission_pct: str = "0.05",
) -> Any:
    params = CandidateParams(
        strategy_id="orb_rvol",
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=16,
        session_filter="all",
        rvol_min=Decimal("1.5"),
        commission_pct=Decimal(commission_pct),
    )
    folds = build_walk_forward_folds(
        len(contexts),
        folds=request.folds,
        embargo_bars=request.embargo_bars,
        min_train_bars=request.min_train_bars,
        min_test_bars=request.min_test_bars,
    )
    return evaluate_candidate(
        ticker="TEST",
        timeframe=Timeframe.M5,
        params=params,
        contexts=contexts,
        folds=folds,
        request=request,
        strategy=_SignalOnBarStrategy(_SIGNAL_BARS),
    )



def test_candidate_verdicts_cover_promotion_watch_overfit_and_costs() -> None:
    # 1) Profitable in both IS and OOS with a sane tariff → PROMOTED_SHADOW.
    request = _candidate_request()
    promoted = _evaluate_signals(request, contexts=_signal_contexts())
    assert promoted.is_trades == 4
    assert promoted.oos_trades == 4
    assert promoted.is_expectancy_r is not None and promoted.is_expectancy_r > ZERO
    assert promoted.oos_expectancy_r is not None and promoted.oos_expectancy_r > ZERO
    assert promoted.is_net_pnl_rub > ZERO
    assert promoted.oos_net_pnl_rub > ZERO
    assert promoted.cost_dominated is False
    assert promoted.oos_fees_to_gross_pct is not None
    assert promoted.oos_fees_to_gross_pct < Decimal("80")
    assert promoted.stability_pct == Decimal("100.00")
    assert promoted.degradation_pct is not None
    assert promoted.degradation_pct <= Decimal("50")
    assert promoted.verdict == "PROMOTED_SHADOW"
    assert "OOS" in promoted.verdict_reason_ru
    assert promoted.fold_count == 1
    assert len(promoted.folds) == 1
    fold = promoted.folds[0]
    assert fold.is_trades == 4
    assert fold.oos_trades == 4
    assert fold.oos_expectancy_r == promoted.oos_expectancy_r

    # 2) Not enough OOS trades for the promotion gate → CANDIDATE_WATCH with a penalty.
    strict = _candidate_request(min_trades=10)
    watch = _evaluate_signals(strict, contexts=_signal_contexts())
    assert watch.oos_expectancy_r is not None and watch.oos_expectancy_r > ZERO
    assert watch.verdict == "CANDIDATE_WATCH"
    assert any("малая выборка OOS" in penalty for penalty in watch.penalties)
    assert "мало OOS-сделок" in watch.verdict_reason_ru

    # 3) IS is profitable, OOS stops out → REJECTED_OVERFIT.
    overfit = _evaluate_signals(request, contexts=_signal_contexts(oos_outcome="sl"))
    assert overfit.is_net_pnl_rub > ZERO
    assert overfit.oos_net_pnl_rub < ZERO
    assert overfit.oos_expectancy_r is not None and overfit.oos_expectancy_r < ZERO
    assert overfit.verdict == "REJECTED_OVERFIT"
    assert "OOS" in overfit.verdict_reason_ru
    assert any("OOS Expectancy" in penalty for penalty in overfit.penalties)

    # 4) Dense tariff eats the edge → REJECTED_COSTS (never a silent promotion).
    costly = _evaluate_signals(request, contexts=_signal_contexts(), commission_pct="1.5")
    assert costly.oos_gross_pnl_rub > ZERO
    assert costly.oos_fees_to_gross_pct is not None
    assert costly.oos_fees_to_gross_pct > Decimal("80")
    assert costly.cost_dominated is True
    assert costly.cost_flag == "COST_DOMINATED"
    assert costly.verdict == "REJECTED_COSTS"
    assert "COST_DOMINATED" in costly.verdict_reason_ru


def test_mass_search_report_aggregates_verdicts_and_cost_pairs() -> None:
    candles = _orb_win_days()
    report = run_walk_forward_search(
        _win_search_request(bars=len(candles)),
        candle_provider=lambda _ticker, _tf, limit: candles[-limit:],
    )
    assert report.trials_total >= report.trials_evaluated >= 1
    assert report.trials_skipped == 0
    assert report.promoted_shadow >= 1
    assert report.duration_ms >= 0
    assert report.embargo_bars == 5
    assert report.folds_requested == 1
    top = report.candidates[0]
    assert top.verdict == "PROMOTED_SHADOW"
    assert top.cost_dominated is False
    assert top.oos_gross_pnl_rub > ZERO
    assert top.oos_net_pnl_rub > ZERO
    assert top.oos_expectancy_r is not None and top.oos_expectancy_r >= Decimal("0.05")
    assert top.oos_max_dd_pct <= Decimal("12.00")
    assert top.fold_boundaries[0].embargo_bars == 5
    assert len(report.trials) == report.trials_evaluated
    assert report.trials[0].candidate_id == top.candidate_id
    assert report.trials[0].verdict == "PROMOTED_SHADOW"
    # No cost-dominated pairs on winning days with a zero tariff.
    assert report.rejected_costs == 0
    assert report.cost_dominated_pairs == []

    # Losing days with the default 0.05% tariff + slippage → costs dominate.
    loss_candles = _orb_loss_days(days=6)
    loss_request = _win_search_request(
        bars=len(loss_candles),
        folds=1,
        embargo_bars=5,
        min_train_bars=60,
        min_test_bars=40,
        commission_pct_options=[Decimal("0.05")],
        min_trades=2,
        min_days=1,
    )
    loss_report = run_walk_forward_search(
        loss_request,
        candle_provider=lambda _ticker, _tf, limit: loss_candles[-limit:],
    )
    assert loss_report.trials_evaluated >= 1
    assert loss_report.promoted_shadow == 0
    assert loss_report.rejected_costs + loss_report.rejected_overfit >= 1
    assert loss_report.cost_dominated_trials >= 1
    assert "TEST 5m" in loss_report.cost_dominated_pairs
    worst = next(item for item in loss_report.candidates if item.cost_dominated)
    assert worst.verdict in ("REJECTED_COSTS", "REJECTED_OVERFIT")



# ---------------------------------------------------------------------------
# BotRunnerService: search persistence, adoption, Drift & Cost Guard
# ---------------------------------------------------------------------------


def _orb_row(runner: BotRunnerService) -> dict[str, Any]:
    return next(b for b in runner.get_tournament()["bots"] if b["bot_id"] == "orb_rvol")


def test_runner_search_persists_candidates_and_adopts_to_shadow(tmp_path: Path) -> None:
    candles = _orb_win_days()
    runner, engine, _ = _build_runner(tmp_path, candles)
    try:
        report = runner.run_search(_win_search_request(bars=len(candles)))
        assert report["trials_evaluated"] >= 1
        candidates = report["candidates"]
        assert candidates
        promoted = next(c for c in candidates if c["verdict"] == "PROMOTED_SHADOW")
        cand_id = promoted["candidate_id"]

        # Not promoted yet: the bot stays STOPPED until adoption.
        orb = _orb_row(runner)
        assert orb["mode"] == "STOPPED"
        assert orb["config"] is None
        tournament = runner.get_tournament()
        assert tournament["last_search"]["run_id"] == report["run_id"]
        assert tournament["last_search"]["summary"]["promoted_shadow"] >= 1

        # Persisted run exposes IS/OOS metrics and verdict reasons.
        stored = runner.get_search_run(report["run_id"])
        assert stored["has_data"] is True
        stored_cand = next(c for c in stored["candidates"] if c["candidate_id"] == cand_id)
        assert stored_cand["verdict"] == "PROMOTED_SHADOW"
        assert stored_cand["is_expectancy_r"] is not None
        assert stored_cand["oos_expectancy_r"] is not None
        assert stored_cand["adopted"] is False
        assert stored["trials"]
        assert stored["summary"]["trials_evaluated"] >= 1
        assert stored["request"]["strategies"] == ["orb_rvol"]
        assert runner.latest_search_run()["run_id"] == report["run_id"]

        adopted = runner.adopt_candidate(cand_id, reason="pytest adopt")
        assert adopted["mode"] == "SHADOW"
        assert adopted["bot_id"] == "orb_rvol"
        assert adopted["config"]["candidate_id"] == cand_id
        assert adopted["config"]["ticker"] == "TEST"
        assert adopted["config"]["tp_atr_mult"] == "3.0"
        assert adopted["audit_event_id"] is not None

        orb = _orb_row(runner)
        assert orb["mode"] == "SHADOW"
        assert orb["config"]["time_exit_bars"] == 16
        assert "pytest adopt" in orb["note"]

        events = runner.get_drift_events(bot_id="orb_rvol")
        assert events[0]["event_type"] == "ADOPTED"
        assert events[0]["action"] == "SHADOW"
        assert events[0]["previous_mode"] == "STOPPED"
        assert events[0]["metrics"]["candidate_id"] == cand_id

        stored_after = runner.get_search_run(report["run_id"])
        reloaded = next(c for c in stored_after["candidates"] if c["candidate_id"] == cand_id)
        assert reloaded["adopted"] is True
        assert reloaded["adopted_bot_id"] == "orb_rvol"

        with pytest.raises(CandidateNotFoundError):
            runner.adopt_candidate("cand_ghost")
    finally:
        engine.dispose()


def test_runner_search_auto_promote_blocked_by_kill_switch(tmp_path: Path) -> None:
    candles = _orb_win_days()
    runner, engine, halt_state = _build_runner(tmp_path, candles)
    try:
        halt_state[0] = True
        blocked = runner.run_search(_win_search_request(bars=len(candles), auto_promote=True))
        assert blocked["auto_promoted"] == []
        assert _orb_row(runner)["mode"] == "STOPPED"
        events = runner.get_drift_events(bot_id="orb_rvol")
        assert any(e["event_type"] == "KILL_SWITCH_BLOCK" for e in events)

        halt_state[0] = False
        promoted = runner.run_search(_win_search_request(bars=len(candles), auto_promote=True))
        assert len(promoted["auto_promoted"]) >= 1
        first = promoted["auto_promoted"][0]
        assert first["source"] == "AUTO_PROMOTED"
        assert first["mode"] == "SHADOW"
        assert _orb_row(runner)["mode"] == "SHADOW"
        events = runner.get_drift_events(bot_id="orb_rvol")
        assert events[0]["event_type"] == "AUTO_PROMOTED_SHADOW"
        assert events[0]["action"] == "SHADOW"
    finally:
        engine.dispose()


def _loss_replay(runner: BotRunnerService, *, bars: int = 360) -> dict[str, Any]:
    return runner.run_replay(
        BotReplayRequest(
            ticker="TEST",
            timeframe=Timeframe.M5,
            bars=bars,
            strategies=["orb_rvol"],
            apply_news_gate=False,
        )
    )


def test_drift_guard_pauses_on_loss_streak(tmp_path: Path) -> None:
    runner, engine, _ = _build_runner(tmp_path, _orb_loss_days(days=6))
    try:
        runner.set_mode("orb_rvol", "SHADOW", daily_stop_limit_rub=Decimal("999999.00"))
        report = _loss_replay(runner)
        gated = report["results"][0]["gated"]
        assert gated["trades_count"] >= 3

        orb = _orb_row(runner)
        assert orb["mode"] == "PAUSED"
        assert orb["note"] is not None and "серия" in orb["note"]
        events = runner.get_drift_events(bot_id="orb_rvol")
        streak = [e for e in events if e["event_type"] == "LOSS_STREAK"]
        assert streak
        assert streak[0]["new_mode"] == "PAUSED"
        assert streak[0]["action"] == "PAUSED"
        assert streak[0]["metrics"]["loss_streak"] >= 3
    finally:
        engine.dispose()


def test_drift_guard_freezes_on_expectancy_drop(tmp_path: Path) -> None:
    guard = DriftGuardConfig(
        loss_streak_limit=99,
        min_rolling_expectancy_r=Decimal("-0.05"),
        max_dd_pct=Decimal("99.00"),
    )
    runner, engine, _ = _build_runner(tmp_path, _orb_loss_days(days=6), drift_guard=guard)
    try:
        runner.set_mode("orb_rvol", "SHADOW", daily_stop_limit_rub=Decimal("999999.00"))
        _loss_replay(runner)
        orb = _orb_row(runner)
        assert orb["mode"] == "FROZEN"
        assert orb["note"] is not None and "Expectancy" in orb["note"]
        events = runner.get_drift_events(bot_id="orb_rvol")
        drop = [e for e in events if e["event_type"] == "EXPECTANCY_DROP"]
        assert drop
        assert drop[0]["new_mode"] == "FROZEN"
        assert Decimal(drop[0]["metrics"]["rolling_expectancy_r"]) < Decimal("0")
    finally:
        engine.dispose()


def test_drift_guard_freezes_on_max_drawdown(tmp_path: Path) -> None:
    guard = DriftGuardConfig(
        loss_streak_limit=99,
        min_rolling_expectancy_r=Decimal("-999.00"),
        max_dd_pct=Decimal("0.50"),
    )
    runner, engine, _ = _build_runner(tmp_path, _orb_loss_days(days=6), drift_guard=guard)
    try:
        runner.set_mode("orb_rvol", "SHADOW", daily_stop_limit_rub=Decimal("999999.00"))
        _loss_replay(runner)
        orb = _orb_row(runner)
        assert orb["mode"] == "FROZEN"
        assert orb["note"] is not None and "Max DD" in orb["note"]
        events = runner.get_drift_events(bot_id="orb_rvol")
        breach = [e for e in events if e["event_type"] == "MAX_DD_BREACH"]
        assert breach
        assert breach[0]["new_mode"] == "FROZEN"
        assert Decimal(breach[0]["metrics"]["max_dd_pct"]) > Decimal("0.50")
    finally:
        engine.dispose()


def test_drift_guard_journals_cost_dominated_and_blocks_adoption(tmp_path: Path) -> None:
    runner, engine, _ = _build_runner(tmp_path, _orb_loss_days(days=4))
    try:
        # STOPPED bot is never paused, but COST_DOMINATED is journalled as a blocked promotion.
        report = _loss_replay(runner, bars=240)
        gated = report["results"][0]["gated"]
        assert gated["cost_flag"] == "COST_DOMINATED"
        assert gated["cost_dominated"] is True
        assert gated["fees_to_gross_pct"] is not None
        orb = _orb_row(runner)
        assert orb["mode"] == "STOPPED"
        assert orb["cost_dominated"] is True
        events = runner.get_drift_events(bot_id="orb_rvol")
        cost_events = [e for e in events if e["event_type"] == "COST_DOMINATED"]
        assert cost_events
        assert cost_events[0]["action"] == "BLOCKED_PROMOTION"
        assert "COST_DOMINATED" in cost_events[0]["reason_ru"]

        # A persisted COST_DOMINATED candidate cannot be adopted into SHADOW.
        params_payload = {
            "strategy_id": "orb_rvol",
            "tp_atr_mult": "3.0",
            "sl_atr_mult": "2.0",
            "time_exit_bars": 16,
            "session_filter": "all",
            "rvol_min": "1.5",
            "zscore_threshold": None,
            "commission_pct": "0.05",
        }
        with runner._session_factory() as session:  # noqa: SLF001 - persistence fixture
            session.add(
                BotCandidateRecord(
                    id="cand_cost_blocked",
                    run_id="search_fixture",
                    strategy_id="orb_rvol",
                    ticker="TEST",
                    timeframe="5m",
                    verdict="REJECTED_COSTS",
                    composite_score=Decimal("-15.00"),
                    is_expectancy_r=Decimal("-1.05"),
                    oos_expectancy_r=Decimal("-1.05"),
                    oos_net_pnl_rub=Decimal("-11000.00"),
                    oos_fees_to_gross_pct=Decimal("240.00"),
                    cost_dominated=True,
                    oos_max_dd_pct=Decimal("4.00"),
                    stability_pct=Decimal("0.00"),
                    verdict_reason_ru="COST_DOMINATED: тариф душит стратегию.",
                    payload_json=json.dumps({"params": params_payload}, ensure_ascii=False),
                    adopted=False,
                    created_at=utc_now(),
                )
            )
            session.commit()

        with pytest.raises(CandidateBlockedError):
            runner.adopt_candidate("cand_cost_blocked")
        assert _orb_row(runner)["mode"] == "STOPPED"
        events_after = runner.get_drift_events(bot_id="orb_rvol")
        assert events_after[0]["event_type"] == "COST_DOMINATED"
        assert events_after[0]["action"] == "BLOCKED_PROMOTION"
        assert "cand_cost_blocked" in events_after[0]["reason_ru"]
    finally:
        engine.dispose()




# ---------------------------------------------------------------------------
# REST API: /bots/search/*, /bots/candidates/*/adopt, /bots/drift
# ---------------------------------------------------------------------------


def test_bots_search_router_endpoints(tmp_path: Path) -> None:
    candles = _orb_win_days()
    runner, engine, _ = _build_runner(tmp_path, candles)
    try:
        app = FastAPI()
        app.include_router(create_bots_router(runner))
        client = TestClient(app)

        payload: dict[str, Any] = {
            "tickers": ["TEST"],
            "timeframes": ["5m"],
            "strategies": ["orb_rvol"],
            "bars": len(candles),
            "max_trials": 2,
            "folds": 1,
            "embargo_bars": 5,
            "min_train_bars": 120,
            "min_test_bars": 60,
            "tp_atr_options": ["3.0"],
            "sl_atr_options": ["2.0"],
            "time_exit_options": [16],
            "rvol_options": ["1.5"],
            "session_filters": ["all"],
            "commission_pct_options": ["0.0"],
            "min_trades": 2,
            "min_days": 1,
            "use_gates": False,
        }
        r = client.post("/api/v1/bots/search", json=payload)
        assert r.status_code == 200
        data = r.json()
        assert data["tickers"] == ["TEST"]
        assert data["timeframes"] == ["5m"]
        assert data["trials_total"] >= 1
        assert data["trials_evaluated"] >= 1
        assert data["summary"]["trials_evaluated"] == data["trials_evaluated"]
        candidates = data["candidates"]
        assert candidates
        assert candidates[0]["params"]["strategy_id"] == "orb_rvol"
        promoted = next(c for c in candidates if c["verdict"] == "PROMOTED_SHADOW")
        assert promoted["is_expectancy_r"] is not None
        assert promoted["oos_expectancy_r"] is not None
        assert promoted["fold_boundaries"][0]["embargo_bars"] == 5
        run_id = data["run_id"]

        r = client.get(f"/api/v1/bots/search/{run_id}")
        assert r.status_code == 200
        stored = r.json()
        assert stored["has_data"] is True
        assert stored["run_id"] == run_id
        assert any(c["candidate_id"] == promoted["candidate_id"] for c in stored["candidates"])
        assert stored["trials"]
        assert stored["summary"]["embargo_bars"] == 5

        r = client.get("/api/v1/bots/search/latest")
        assert r.status_code == 200
        assert r.json()["run_id"] == run_id
        r = client.get("/api/v1/bots/search/ghost_run")
        assert r.status_code == 404

        r = client.post(
            f"/api/v1/bots/candidates/{promoted['candidate_id']}/adopt",
            json={"reason": "api adopt"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["mode"] == "SHADOW"
        assert body["bot_id"] == "orb_rvol"
        assert body["source"] == "ADOPTED"
        assert body["config"]["candidate_id"] == promoted["candidate_id"]

        r = client.post("/api/v1/bots/candidates/cand_ghost/adopt")
        assert r.status_code == 404

        r = client.get("/api/v1/bots/drift", params={"bot_id": "orb_rvol", "limit": 10})
        assert r.status_code == 200
        drift = r.json()
        assert drift["count"] >= 1
        assert any(e["event_type"] == "ADOPTED" for e in drift["events"])

        r = client.get("/api/v1/bots/tournament")
        assert r.status_code == 200
        tournament = r.json()
        orb = next(b for b in tournament["bots"] if b["bot_id"] == "orb_rvol")
        assert orb["mode"] == "SHADOW"
        assert orb["config"]["candidate_id"] == promoted["candidate_id"]
        assert tournament["last_search"]["run_id"] == run_id
        assert isinstance(tournament["drift_events"], list)
        assert tournament["drift_events"]

        # Cost-dominated candidate is rejected with 409 through the API.
        with runner._session_factory() as session:  # noqa: SLF001 - persistence fixture
            session.add(
                BotCandidateRecord(
                    id="cand_cost_api",
                    run_id=run_id,
                    strategy_id="orb_rvol",
                    ticker="TEST",
                    timeframe="5m",
                    verdict="REJECTED_COSTS",
                    composite_score=Decimal("-20.00"),
                    is_expectancy_r=Decimal("-1.00"),
                    oos_expectancy_r=Decimal("-1.00"),
                    oos_net_pnl_rub=Decimal("-9000.00"),
                    oos_fees_to_gross_pct=Decimal("300.00"),
                    cost_dominated=True,
                    oos_max_dd_pct=Decimal("3.00"),
                    stability_pct=Decimal("0.00"),
                    verdict_reason_ru="COST_DOMINATED: тариф душит стратегию.",
                    payload_json=json.dumps(
                        {
                            "params": {
                                "strategy_id": "orb_rvol",
                                "tp_atr_mult": "3.0",
                                "sl_atr_mult": "2.0",
                                "time_exit_bars": 16,
                                "session_filter": "all",
                                "rvol_min": "1.5",
                                "zscore_threshold": None,
                                "commission_pct": "0.05",
                            }
                        },
                        ensure_ascii=False,
                    ),
                    adopted=False,
                    created_at=utc_now(),
                )
            )
            session.commit()
        r = client.post("/api/v1/bots/candidates/cand_cost_api/adopt")
        assert r.status_code == 409
        assert "COST_DOMINATED" in r.json()["detail"]
    finally:
        engine.dispose()

