"""Stage 11.2 tests: signal funnel, extended metrics, stress 2×, filters, presets, API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from src.api.routers.bots import create_bots_router
from src.bots.evaluator import GateConfig, ReplayConfig, run_strategy_replay
from src.bots.runner import BotRunnerService
from src.bots.search import (
    BotSearchRequest,
    CandidateParams,
    SearchFilterConfig,
    build_walk_forward_folds,
    evaluate_candidate,
    preset_filter_config,
    resolve_filter_config,
    run_walk_forward_search,
)
from src.bots.strategies import (
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    SessionBucket,
    Signal,
    build_bar_contexts,
)
from src.db.bot_store import init_bot_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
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


def _orb_win_days(days: int = 6, bars_per_day: int = 60) -> list[Candle]:
    """Each MSK day: 20 flat bars, RVOL breakout, then a TP-hitting rally."""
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
    """Each MSK day: ORB breakout followed by an immediate 2×ATR stop-out."""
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


def _build_runner(tmp_path: Path, candles: list[Candle]) -> tuple[BotRunnerService, Any]:
    engine = create_sqlite_engine(tmp_path / "stage11_2_bots.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    runner = BotRunnerService(
        session_factory=make_session_factory(engine),
        market_store=_FakeMarketStore(candles),
        kill_switch_provider=lambda: False,
    )
    return runner, engine


def _replay_config(**overrides: Any) -> ReplayConfig:
    defaults: dict[str, Any] = {
        "ticker": "TEST",
        "timeframe": Timeframe.M5,
        "initial_capital_rub": Decimal("100000.00"),
        "risk_per_trade_pct": Decimal("1.00"),
        "tp_atr_mult": Decimal("3.0"),
        "sl_atr_mult": Decimal("2.0"),
        "time_exit_bars": 4,
        "commission_pct": Decimal("0.05"),
        "base_slippage_pct": Decimal("0.02"),
        "lot_size": 1,
    }
    defaults.update(overrides)
    return ReplayConfig(**defaults)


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
# Step 1.1: signal funnel (why a strategy produced zero trades)
# ---------------------------------------------------------------------------


def _signal_contexts_for_funnel() -> list[BarContext]:
    contexts = _flat_contexts(24)
    for idx in (2, 3, 7, 12, 17):
        # Bars where a pending LONG entry can hit TP immediately.
        _with_bar(contexts, idx, open_="100.0000", high="110.0000", low="99.9000", close="100.0")
    return contexts


def test_signal_funnel_tracks_news_and_ml_gates() -> None:
    contexts = _signal_contexts_for_funnel()
    strategy = _SignalOnBarStrategy({1, 6, 11, 16})
    config = _replay_config()
    gates = GateConfig(
        base_spread_bps=Decimal("2.00"),
        thin_session_spread_mult=Decimal("1.0"),
        max_spread_to_atr_ratio=Decimal("10.00"),
    )
    shock_ts = contexts[6].ts.replace(second=0, microsecond=0)

    def resolver(ts: datetime) -> bool:
        return ts.replace(second=0, microsecond=0) == shock_ts

    news_blocked = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=True,
        gate_config=gates,
        news_shock_resolver=resolver,
        contexts=contexts,
    )
    assert news_blocked.raw_signals_count == 4
    assert news_blocked.blocked_by_news_shock == 1
    assert news_blocked.blocked_by_session == 0
    assert news_blocked.blocked_by_spread_atr == 0
    assert news_blocked.blocked_by_ml_gate == 0
    assert news_blocked.executed_trades_count == news_blocked.trades_count == 3
    funnel = news_blocked.funnel()
    assert funnel.raw_signals_count == 4
    assert funnel.blocked_total == 1
    assert funnel.executed_trades_count == 3

    ml_blocked = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=True,
        gate_config=gates,
        ml_score_provider=lambda _ctx: Decimal("0.10"),
        contexts=contexts,
    )
    assert ml_blocked.raw_signals_count == 4
    assert ml_blocked.blocked_by_ml_gate == 4
    assert ml_blocked.executed_trades_count == 0
    assert ml_blocked.trades_count == 0

    tight_gates = GateConfig(
        base_spread_bps=Decimal("2.00"),
        thin_session_spread_mult=Decimal("1.0"),
        max_spread_to_atr_ratio=Decimal("0.01"),
    )
    spread_blocked = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=True,
        gate_config=tight_gates,
        contexts=contexts,
    )
    assert spread_blocked.raw_signals_count == 4
    assert spread_blocked.blocked_by_spread_atr == 4
    assert spread_blocked.executed_trades_count == 0


def test_signal_funnel_tracks_session_filter_and_risk_block() -> None:
    contexts = _flat_contexts(14)
    for idx in (2, 3, 8, 9):
        _with_bar(contexts, idx, open_="100.0000", high="110.0000", low="99.9000", close="100.0")
    contexts[1] = _base_ctx(
        1, contexts[1].ts, contexts[1].bar, session="evening", bars_in_session=2
    )
    strategy = _SignalOnBarStrategy({1, 6})
    config = _replay_config(session_filter="main_only")
    session_blocked = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=False,
        contexts=contexts,
    )
    assert session_blocked.raw_signals_count == 2
    assert session_blocked.blocked_by_session == 1
    assert session_blocked.executed_trades_count == session_blocked.trades_count == 1

    # Signal emitted but the next bar has no ATR → sizing cannot open a position.
    risk_contexts = _flat_contexts(8)
    risk_contexts[1] = _base_ctx(1, risk_contexts[1].ts, risk_contexts[1].bar, atr=None)
    risk_result = run_strategy_replay(
        [],
        _SignalOnBarStrategy({1}),
        _replay_config(),
        use_gates=False,
        contexts=risk_contexts,
    )
    assert risk_result.raw_signals_count == 1
    assert risk_result.blocked_by_risk_or_cooldown == 1
    assert risk_result.executed_trades_count == 0
    assert risk_result.trades_count == 0


# ---------------------------------------------------------------------------
# Step 1.2: extended metrics + 2× cost stress
# ---------------------------------------------------------------------------


def test_replay_extended_metrics_quantiles_streaks_and_stress_2x() -> None:
    candles = _orb_win_days(days=6)
    contexts = build_bar_contexts(candles)
    config = _replay_config(time_exit_bars=16, initial_capital_rub=Decimal("1000000.00"))
    result = run_strategy_replay(
        [],
        STRATEGIES_BY_ID["orb_rvol"],
        config,
        use_gates=False,
        contexts=contexts,
    )
    assert result.trades_count >= 4
    assert result.distinct_trading_days >= 4
    assert result.median_r is not None
    assert result.p25_r is not None and result.p75_r is not None
    assert result.p25_r <= result.median_r <= result.p75_r
    assert result.max_consecutive_wins >= 2
    assert result.max_consecutive_losses == 0
    assert result.avg_mae_r is not None and result.avg_mae_r <= ZERO
    assert result.avg_mfe_r is not None and result.avg_mfe_r >= ZERO
    assert result.total_costs_rub > ZERO
    assert result.stress_2x_net_pnl_rub == q2(
        result.gross_pnl_rub - Decimal("2") * result.total_costs_rub
    )
    assert result.stress_2x_net_pnl_rub < result.net_pnl_rub
    assert result.stress_2x_expectancy_r is not None
    assert result.expectancy_r is not None
    assert result.stress_2x_expectancy_r < result.expectancy_r

    losses = run_strategy_replay(
        [],
        STRATEGIES_BY_ID["orb_rvol"],
        _replay_config(time_exit_bars=16, initial_capital_rub=Decimal("1000000.00")),
        use_gates=False,
        contexts=build_bar_contexts(_orb_loss_days(days=6)),
    )
    assert losses.trades_count >= 3
    assert losses.max_consecutive_losses >= 3
    assert losses.stress_2x_net_pnl_rub == q2(
        losses.gross_pnl_rub - Decimal("2") * losses.total_costs_rub
    )
    assert losses.stress_2x_net_pnl_rub < losses.net_pnl_rub


# ---------------------------------------------------------------------------
# Step 1.3: SearchFilterConfig, presets, filter_reasons and zero-trade funnel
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
    strategy: BotStrategy | None = None,
    gate_config: GateConfig | None = None,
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
        strategy=strategy if strategy is not None else _SignalOnBarStrategy(_SIGNAL_BARS),
        gate_config=gate_config,
    )


def test_filter_config_presets_and_resolution() -> None:
    assert preset_filter_config("conservative_shadow") is not None
    conservative = preset_filter_config("conservative_shadow")
    assert conservative is not None
    assert conservative.min_oos_trades == 10
    assert conservative.min_distinct_days_oos == 5
    assert conservative.require_positive_stress_2x is True
    diagnostics = preset_filter_config("diagnostics")
    assert diagnostics is not None
    assert diagnostics.exclude_cost_dominated is False
    assert diagnostics.min_oos_trades == 0
    with pytest.raises(ValueError):
        preset_filter_config("ghost_preset")

    legacy = resolve_filter_config(_candidate_request())
    assert legacy.min_trades == 2
    assert legacy.min_oos_trades == 2
    assert legacy.min_distinct_days_oos == 1
    assert legacy.exclude_cost_dominated is True

    merged = resolve_filter_config(
        _candidate_request(preset="conservative_shadow", filters={"min_oos_trades": 3})
    )
    assert merged.min_trades == 12
    assert merged.min_oos_trades == 3
    assert merged.require_positive_stress_2x is True


def test_filter_reasons_explain_held_back_candidates() -> None:
    # Permissive filters → a PROMOTED_SHADOW candidate passes with no reasons.
    permissive = SearchFilterConfig(
        min_trades=2,
        min_oos_trades=2,
        min_distinct_days_oos=1,
        min_folds_positive=0,
        max_fees_to_gross_pct=Decimal("500"),
        min_oos_is_ratio=Decimal("0"),
        max_is_oos_delta=Decimal("1000"),
        exclude_cost_dominated=False,
        require_positive_stress_2x=False,
    )
    promoted = _evaluate_signals(
        _candidate_request(filters=permissive),
        contexts=_signal_contexts(),
    )
    assert promoted.verdict == "PROMOTED_SHADOW"
    assert promoted.filter_reasons == []
    assert promoted.passes_filters is True
    assert promoted.oos_distinct_trading_days >= 1
    assert promoted.folds_with_trades == 1
    assert promoted.folds_positive_net == 1
    assert promoted.median_r is not None
    assert promoted.p25_r is not None and promoted.p75_r is not None
    assert promoted.max_consecutive_wins == 4
    assert promoted.max_consecutive_losses == 0
    assert promoted.avg_mae_r is not None
    assert promoted.avg_mfe_r is not None
    assert promoted.stress_2x_net_pnl_rub == q2(
        promoted.oos_gross_pnl_rub
        - Decimal("2") * (promoted.oos_gross_pnl_rub - promoted.oos_net_pnl_rub)
    )
    assert promoted.stress_2x_expectancy_r is not None
    assert promoted.stress_2x_positive is True

    # Strict preset + partial override: Block 2 statistical guards downgrade small-sample
    # (<25 OOS trades) candidates to CANDIDATE_WATCH with LOW_OOS_SAMPLE + filter reasons.
    strict = _evaluate_signals(
        _candidate_request(preset="conservative_shadow", filters={"min_oos_trades": 2}),
        contexts=_signal_contexts(),
    )
    assert strict.verdict == "CANDIDATE_WATCH"
    assert strict.passes_filters is False
    codes = {reason.split(":", 1)[0] for reason in strict.filter_reasons}
    assert "LOW_OOS_SAMPLE" in codes
    assert "MIN_IS_TRADES" in codes
    assert "MIN_FOLDS_POSITIVE" in codes
    assert "MIN_DISTINCT_DAYS_OOS" in codes
    assert "MIN_OOS_TRADES" not in codes  # overridden to 2, and OOS has 4 trades

    # Overfit candidate under the diagnostics preset: thresholds are off, verdict remains.
    overfit = _evaluate_signals(
        _candidate_request(preset="diagnostics"),
        contexts=_signal_contexts(oos_outcome="sl"),
    )
    assert overfit.verdict == "REJECTED_OVERFIT"
    overfit_codes = {reason.split(":", 1)[0] for reason in overfit.filter_reasons}
    assert "VERDICT_REJECTED_OVERFIT" in overfit_codes
    assert "OOS_GROSS_NOT_POSITIVE" in overfit_codes
    assert "MIN_OOS_TRADES" not in overfit_codes
    assert "MIN_DISTINCT_DAYS_OOS" not in overfit_codes
    assert "MIN_FOLDS_POSITIVE" not in overfit_codes
    assert "MIN_OOS_IS_RATIO" not in overfit_codes
    assert overfit.passes_filters is False

    # Stress 2× requirement rejects edge eaten by doubled costs.
    stress_filters = permissive.model_copy(update={"require_positive_stress_2x": True})
    costly = _evaluate_signals(
        _candidate_request(filters=stress_filters),
        contexts=_signal_contexts(),
        commission_pct="1.5",
    )
    assert costly.cost_dominated is True
    assert costly.stress_2x_positive is False
    stress_codes = {reason.split(":", 1)[0] for reason in costly.filter_reasons}
    assert "STRESS_2X_NEGATIVE" in stress_codes
    assert "VERDICT_REJECTED_COSTS" in stress_codes


def test_zero_trade_candidates_explain_signal_funnel() -> None:
    class _NoSignalStrategy(BotStrategy):
        id = "no_signal"
        name_ru = "No signal"
        description_ru = "Never emits a signal."

        def on_bar(self, ctx: BarContext) -> Signal | None:
            return None

    silent = _evaluate_signals(
        _candidate_request(preset="watch_discovery"),
        contexts=_signal_contexts(),
        strategy=_NoSignalStrategy(),
    )
    assert silent.is_trades == 0
    assert silent.oos_trades == 0
    assert silent.verdict == "CANDIDATE_WATCH"
    assert silent.oos_funnel.raw_signals_count == 0
    assert silent.is_funnel.raw_signals_count == 0
    assert silent.oos_funnel.executed_trades_count == 0
    silent_codes = {reason.split(":", 1)[0] for reason in silent.filter_reasons}
    assert "MIN_OOS_TRADES" in silent_codes
    assert "MIN_DISTINCT_DAYS_OOS" in silent_codes
    assert "VERDICT_CANDIDATE_WATCH" in silent_codes

    # Signals exist, but every one of them is rejected by the spread/ATR gate.
    tight_gate = GateConfig(
        base_spread_bps=Decimal("2.00"),
        thin_session_spread_mult=Decimal("1.0"),
        max_spread_to_atr_ratio=Decimal("0.0001"),
    )
    gated = _evaluate_signals(
        _candidate_request(use_gates=True),
        contexts=_signal_contexts(),
        gate_config=tight_gate,
    )
    assert gated.oos_trades == 0
    assert gated.oos_funnel.raw_signals_count == 4
    assert gated.oos_funnel.blocked_by_spread_atr == 4
    assert gated.oos_funnel.executed_trades_count == 0
    assert gated.is_funnel.blocked_by_spread_atr == 4
    assert gated.is_funnel.executed_trades_count == 0


# ---------------------------------------------------------------------------
# Step 1.3 / Step 2: breakdowns, funnel summary, persistence, API and migration
# ---------------------------------------------------------------------------


def test_search_report_breakdowns_and_funnel_summary() -> None:
    candles = _orb_win_days(days=6)
    request = _win_search_request(bars=len(candles), preset="watch_discovery")
    report = run_walk_forward_search(
        request,
        candle_provider=lambda _ticker, _tf, limit: candles[-limit:],
    )
    assert report.preset == "watch_discovery"
    assert report.filter_config.min_trades == 5
    assert report.filter_config.exclude_cost_dominated is True
    assert report.breakdowns.by_strategy
    assert [row.key for row in report.breakdowns.by_strategy] == ["orb_rvol"]
    assert [row.key for row in report.breakdowns.by_timeframe] == ["5m"]
    assert [row.key for row in report.breakdowns.by_ticker] == ["TEST"]
    strategy_row = report.breakdowns.by_strategy[0]
    top = report.candidates[0]
    assert strategy_row.trials == report.trials_evaluated
    assert strategy_row.promoted_shadow == report.promoted_shadow
    assert strategy_row.oos_trades == top.oos_trades
    assert strategy_row.oos_net_pnl_rub == top.oos_net_pnl_rub
    assert strategy_row.oos_expectancy_r == top.oos_expectancy_r
    assert strategy_row.stress_2x_net_pnl_rub == top.stress_2x_net_pnl_rub
    assert report.breakdowns.top_rejection_reasons
    top_codes = {item.code for item in report.breakdowns.top_rejection_reasons}
    assert "MIN_IS_TRADES" in top_codes

    summary = report.funnel_summary
    assert summary.candidates == report.trials_evaluated
    assert summary.executed_trades_count == top.oos_funnel.executed_trades_count
    assert summary.raw_signals_count >= summary.executed_trades_count
    assert "orb_rvol" in summary.by_strategy
    assert summary.by_strategy["orb_rvol"].raw_signals_count >= 1
    assert summary.top_filter_reasons

    # Block 2 statistical guards downgrade small-sample (<25 OOS trades) candidates to WATCH.
    assert top.verdict == "CANDIDATE_WATCH"
    assert top.passes_filters is False
    assert any(reason.startswith("LOW_OOS_SAMPLE:") for reason in top.filter_reasons)
    assert any(reason.startswith("MIN_IS_TRADES:") for reason in top.filter_reasons)
    assert top.stress_2x_net_pnl_rub is not None
    assert top.median_r is not None
    assert top.oos_distinct_trading_days >= 3


def test_bots_search_api_presets_filters_funnel_and_tournament_funnel(tmp_path: Path) -> None:
    candles = _orb_win_days(days=6)
    runner, engine = _build_runner(tmp_path, candles)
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
            "preset": "diagnostics",
            "filters": {
                "min_trades": 1,
                "min_oos_trades": 1,
                "min_distinct_days_oos": 1,
                "min_folds_positive": 0,
                "max_fees_to_gross_pct": "500",
                "min_oos_is_ratio": "0",
                "max_is_oos_delta": "100",
                "exclude_cost_dominated": False,
                "require_positive_stress_2x": False,
            },
        }
        r = client.post("/api/v1/bots/search", json=payload)
        assert r.status_code == 200
        data = r.json()
        run_id = data["run_id"]
        assert data["preset"] == "diagnostics"
        assert data["filter_config"]["min_trades"] == 1
        assert data["funnel_summary"]["candidates"] >= 1
        assert "orb_rvol" in data["funnel_summary"]["by_strategy"]
        assert data["breakdowns"]["by_strategy"][0]["key"] == "orb_rvol"
        assert data["breakdowns"]["by_timeframe"][0]["key"] == "5m"
        assert data["breakdowns"]["by_ticker"][0]["key"] == "TEST"
        promoted = next(c for c in data["candidates"] if c["verdict"] == "PROMOTED_SHADOW")
        assert promoted["filter_reasons"] == []
        assert promoted["passes_filters"] is True
        assert promoted["median_r"] is not None
        assert promoted["oos_distinct_trading_days"] >= 1
        assert promoted["folds_positive_net"] >= 1
        assert promoted["stress_2x_net_pnl_rub"] is not None
        assert promoted["stress_2x_positive"] is True
        assert promoted["oos_funnel"]["raw_signals_count"] >= 1

        r = client.get(f"/api/v1/bots/search/{run_id}")
        assert r.status_code == 200
        stored = r.json()
        assert stored["preset"] == "diagnostics"
        assert stored["filter_config"]["min_trades"] == 1
        assert stored["funnel_summary"]["candidates"] >= 1
        assert stored["breakdowns"]["by_ticker"][0]["key"] == "TEST"
        stored_promoted = next(
            c for c in stored["candidates"] if c["candidate_id"] == promoted["candidate_id"]
        )
        assert stored_promoted["filter_reasons"] == []
        assert stored_promoted["stress_2x_net_pnl_rub"] is not None
        assert stored_promoted["oos_funnel"]["raw_signals_count"] >= 1
        assert stored_promoted["is_funnel"]["raw_signals_count"] >= 1

        r = client.get("/api/v1/bots/search/latest")
        assert r.status_code == 200
        latest = r.json()
        assert latest["run_id"] == run_id
        assert latest["funnel_summary"]["candidates"] >= 1

        # Conservative preset: small OOS sample is held at CANDIDATE_WATCH (never auto-promoted).
        blocked = runner.run_search(
            _win_search_request(
                bars=len(candles),
                preset="conservative_shadow",
                auto_promote=True,
            )
        )
        assert blocked["promoted_shadow"] == 0
        assert blocked["candidate_watch"] >= 1
        assert blocked["auto_promoted"] == []
        orb = next(b for b in runner.get_tournament()["bots"] if b["bot_id"] == "orb_rvol")
        assert orb["mode"] == "STOPPED"

        # Permissive filters + Kill Switch off → auto-promotion into SHADOW is allowed.
        allowed = runner.run_search(
            _win_search_request(
                bars=len(candles),
                auto_promote=True,
                filters={
                    "min_trades": 1,
                    "min_oos_trades": 1,
                    "min_distinct_days_oos": 1,
                    "min_folds_positive": 0,
                    "max_fees_to_gross_pct": "500",
                    "min_oos_is_ratio": "0",
                    "max_is_oos_delta": "100",
                    "exclude_cost_dominated": False,
                    "require_positive_stress_2x": False,
                },
            )
        )
        assert len(allowed["auto_promoted"]) >= 1
        assert allowed["auto_promoted"][0]["source"] == "AUTO_PROMOTED"
        orb = next(b for b in runner.get_tournament()["bots"] if b["bot_id"] == "orb_rvol")
        assert orb["mode"] == "SHADOW"

        # Replay + tournament expose the per-strategy signal funnel.
        r = client.post(
            "/api/v1/bots/replay",
            json={
                "ticker": "TEST",
                "timeframe": "5m",
                "bars": len(candles),
                "strategies": ["orb_rvol"],
                "apply_news_gate": False,
            },
        )
        assert r.status_code == 200
        replay = r.json()
        result = replay["results"][0]
        assert result["signal_funnel"]["raw_signals_count"] >= 1
        assert result["gated"]["raw_signals_count"] >= 1
        assert result["gated"]["blocked_by_session"] == 0
        assert "blocked_by_spread_atr" in result["raw"]
        assert result["gated"]["median_r"] is not None

        r = client.get("/api/v1/bots/tournament")
        assert r.status_code == 200
        tournament = r.json()
        assert len(tournament["bots"]) == 13
        for bot in tournament["bots"]:
            funnel = bot["signal_funnel"]
            assert "raw_signals_count" in funnel
            assert "executed_trades_count" in funnel
        orb_payload = next(b for b in tournament["bots"] if b["bot_id"] == "orb_rvol")
        assert orb_payload["signal_funnel"]["raw_signals_count"] >= 1
        assert (
            orb_payload["signal_funnel"]["executed_trades_count"]
            == orb_payload["gated"]["trades_count"]
        )
    finally:
        engine.dispose()


def test_bot_store_migration_adds_diagnostics_columns(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "legacy_stage11.db")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE bot_search_runs ("
            "id VARCHAR(64) PRIMARY KEY, status VARCHAR(16) NOT NULL, "
            "request_json TEXT NOT NULL, summary_json TEXT NOT NULL, "
            "created_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE bot_candidates ("
            "id VARCHAR(64) PRIMARY KEY, run_id VARCHAR(64) NOT NULL, "
            "strategy_id VARCHAR(64) NOT NULL, ticker VARCHAR(32) NOT NULL, "
            "timeframe VARCHAR(16) NOT NULL, verdict VARCHAR(24) NOT NULL, "
            "composite_score VARCHAR(40) NOT NULL, is_expectancy_r VARCHAR(40), "
            "oos_expectancy_r VARCHAR(40), oos_net_pnl_rub VARCHAR(40) NOT NULL, "
            "oos_fees_to_gross_pct VARCHAR(40), cost_dominated BOOLEAN NOT NULL, "
            "oos_max_dd_pct VARCHAR(40) NOT NULL, stability_pct VARCHAR(40) NOT NULL, "
            "verdict_reason_ru TEXT NOT NULL, payload_json TEXT NOT NULL, "
            "adopted BOOLEAN NOT NULL, adopted_bot_id VARCHAR(64), "
            "adopted_at DATETIME, created_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO bot_search_runs (id, status, request_json, summary_json, created_at) "
            "VALUES ('search_legacy', 'COMPLETED', '{\"tickers\": [\"TEST\"]}', "
            "'{\"trials_evaluated\": 1}', '2026-12-20 10:00:00')"
        )
        connection.exec_driver_sql(
            "INSERT INTO bot_candidates (id, run_id, strategy_id, ticker, timeframe, verdict, "
            "composite_score, is_expectancy_r, oos_expectancy_r, oos_net_pnl_rub, "
            "oos_fees_to_gross_pct, cost_dominated, oos_max_dd_pct, stability_pct, "
            "verdict_reason_ru, payload_json, adopted, created_at) VALUES ("
            "'cand_legacy', 'search_legacy', 'orb_rvol', 'TEST', '5m', 'PROMOTED_SHADOW', "
            "'12.00', '0.4', '0.5', '1000.00', '10.00', 0, '2.00', '100.00', 'legacy', "
            '\'{"params": {"strategy_id": "orb_rvol", "tp_atr_mult": "3.0", '
            '"sl_atr_mult": "2.0", "time_exit_bars": 16, "session_filter": "all", '
            '"rvol_min": "1.5", "zscore_threshold": null, '
            '"commission_pct": "0.05"}}\', 0, \'2026-12-20 10:00:00\')'
        )
    init_sqlite_db(engine)
    init_bot_db(engine)
    init_bot_db(engine)  # idempotent
    columns = {column["name"] for column in inspect(engine).get_columns("bot_candidates")}
    assert {
        "filter_config_json",
        "funnel_json",
        "filter_reasons_json",
        "passes_filters",
        "oos_distinct_days",
        "folds_positive_net",
        "oos_median_r",
        "max_consecutive_losses",
        "oos_stress_2x_net_pnl_rub",
    } <= columns
    run_columns = {column["name"] for column in inspect(engine).get_columns("bot_search_runs")}
    assert "filter_config_json" in run_columns

    runner = BotRunnerService(
        session_factory=make_session_factory(engine),
        market_store=_FakeMarketStore([]),
        kill_switch_provider=lambda: False,
    )
    try:
        stored = runner.get_search_run("search_legacy")
        assert stored["has_data"] is True
        assert stored["funnel_summary"]["candidates"] == 0
        assert stored["breakdowns"]["by_strategy"] == []
        assert stored["filter_config"] is None
        candidate = stored["candidates"][0]
        assert candidate["candidate_id"] == "cand_legacy"
        assert candidate["filter_reasons"] == []
        assert candidate["passes_filters"] is True
        assert candidate["stress_2x_net_pnl_rub"] == "0"
    finally:
        engine.dispose()
