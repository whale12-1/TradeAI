"""Offline unit and API tests for Stage 10 bot contour, tournament, and QUIK CSV export."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from src.api.routers.bots import create_bots_router
from src.api.routers.quik import create_quik_router
from src.bots.evaluator import (
    GateConfig,
    ReplayConfig,
    decide_status,
    evaluate_strategy_pair,
    run_strategy_replay,
)
from src.bots.runner import (
    BotBlockedError,
    BotNotFoundError,
    BotReplayRequest,
    BotRunnerService,
)
from src.bots.strategies import (
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    SessionBucket,
    Signal,
    build_bar_contexts,
)
from src.core.modules import MODULES, MODULES_BY_ID, ModuleRegistry
from src.core.storage import StorageManager
from src.db.bot_store import init_bot_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import (
    ZERO,
    Candle,
    Timeframe,
    compute_commission,
    q2,
    q4,
)
from src.services.screener import ScreenerRow

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _candle(
    ts: datetime,
    *,
    open_: str = "100.00",
    high: str = "100.50",
    low: str = "99.50",
    close: str = "100.20",
    volume: str = "1000",
    ticker: str = "TEST",
    timeframe: Timeframe = Timeframe.M5,
) -> Candle:
    return Candle(
        ticker=ticker,
        timeframe=timeframe,
        ts=ts,
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume),
    )


def _base_ctx(
    idx: int,
    ts: datetime,
    bar: Candle,
    **overrides: Any,
) -> BarContext:
    defaults: dict[str, Any] = {
        "ticker": bar.ticker,
        "timeframe": bar.timeframe,
        "idx": idx,
        "ts": ts,
        "bar": bar,
        "session": "main",
        "bars_in_session": 10,
    }
    defaults.update(overrides)
    return BarContext(**defaults)


class _SignalOnBarStrategy(BotStrategy):
    """Test strategy emitting a LONG signal on configured bar indexes."""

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
    """Handcrafted flat contexts with ATR=1.00 and price=100 for exact barrier math."""
    base_ts = start or datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    contexts: list[BarContext] = []
    for idx in range(count):
        ts = base_ts + timedelta(minutes=5 * idx)
        bar = _candle(
            ts,
            open_="100.0000",
            high="100.2000",
            low="99.8000",
            close="100.0000",
            volume="1000",
        )
        contexts.append(
            _base_ctx(
                idx,
                ts,
                bar,
                session="main",
                bars_in_session=idx + 1,
                atr=Decimal("1.0000"),
                vwap=Decimal("100.0000"),
            )
        )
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
    """Replace one context's bar keeping its timestamp and indicators."""
    ctx = contexts[idx]
    bar = _candle(
        ctx.ts,
        open_=open_,
        high=high,
        low=low,
        close=close,
        volume="1000",
        ticker=ctx.ticker,
        timeframe=ctx.timeframe,
    )
    contexts[idx] = BarContext(
        ticker=ctx.ticker,
        timeframe=ctx.timeframe,
        idx=ctx.idx,
        ts=ctx.ts,
        bar=bar,
        session=session or ctx.session,
        bars_in_session=ctx.bars_in_session,
        vwap=ctx.vwap,
        ema20=ctx.ema20,
        ema50=ctx.ema50,
        atr=ctx.atr,
        rvol=ctx.rvol,
        avg_volume=ctx.avg_volume,
        or_high=ctx.or_high,
        or_low=ctx.or_low,
        orb_ready=ctx.orb_ready,
        prev_close=ctx.prev_close,
        prev_low=ctx.prev_low,
    )


def _slip_rate(bar: BarContext, *, spread_bps: str = "2.00") -> Decimal:
    atr_pct = (bar.atr or Decimal("0")) / bar.bar.close * Decimal("100")
    return Decimal(spread_bps) / Decimal("2") / Decimal("10000") + atr_pct / Decimal(
        "100"
    ) * Decimal("0.10")


def _test_session_factory(tmp_path: Path) -> tuple[sessionmaker[Any], Any]:
    engine = create_sqlite_engine(tmp_path / "bots_test.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    return make_session_factory(engine), engine


class _FakeMarketStore:
    """Returns a deterministic 60-bar 5m session that triggers ORB+RVOL and then SL."""

    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 500) -> list[Candle]:
        return list(self._candles)[-limit:]


def _orb_loss_candles() -> list[Candle]:
    """60 M5 bars on one MSK session: ORB breakout with RVOL then an immediate stop."""
    start = datetime(2026, 12, 15, 7, 0, tzinfo=UTC)  # 10:00 MSK
    candles: list[Candle] = []
    for idx in range(60):
        ts = start + timedelta(minutes=5 * idx)
        if idx < 20:
            candles.append(
                _candle(ts, open_="99.50", high="100.00", low="99.00", close="99.60", volume="100")
            )
        elif idx == 20:
            # Close breaks above ORH=100.00 with RVOL = 300 / 100 = 3.0
            candles.append(
                _candle(ts, open_="99.80", high="101.30", low="99.70", close="101.20", volume="300")
            )
        elif idx == 21:
            # Entry bar at open=101.20; low crashes through the 2×ATR stop
            candles.append(
                _candle(ts, open_="101.20", high="101.30", low="90.00", close="90.50", volume="120")
            )
        else:
            candles.append(
                _candle(ts, open_="90.50", high="91.00", low="90.00", close="90.60", volume="80")
            )
    return candles


def _build_runner(
    tmp_path: Path,
    candles: list[Candle],
    *,
    kill_switch: list[bool] | None = None,
) -> tuple[BotRunnerService, Any, list[bool]]:
    session_factory, engine = _test_session_factory(tmp_path)
    halt_state = kill_switch if kill_switch is not None else [False]
    runner = BotRunnerService(
        session_factory=session_factory,
        market_store=_FakeMarketStore(candles),
        kill_switch_provider=lambda: halt_state[0],
    )
    return runner, engine, halt_state


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


def test_all_four_strategies_emit_expected_signals() -> None:
    ts = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    base_bar = _candle(
        ts, open_="104.50", high="106.50", low="104.00", close="106.00", volume="500"
    )

    orb = STRATEGIES_BY_ID["orb_rvol"]
    long_ctx = _base_ctx(
        1,
        ts,
        base_bar,
        orb_ready=True,
        or_high=Decimal("105.00"),
        or_low=Decimal("95.00"),
        rvol=Decimal("2.00"),
        prev_close=Decimal("104.00"),
    )
    long_signal = orb.on_bar(long_ctx)
    assert long_signal is not None
    assert long_signal.direction == "LONG"

    short_bar = _candle(ts, open_="95.50", high="95.80", low="93.50", close="94.00", volume="500")
    short_ctx = _base_ctx(
        2,
        ts,
        short_bar,
        orb_ready=True,
        or_high=Decimal("105.00"),
        or_low=Decimal("95.00"),
        rvol=Decimal("2.00"),
        prev_close=Decimal("96.00"),
    )
    short_signal = orb.on_bar(short_ctx)
    assert short_signal is not None
    assert short_signal.direction == "SHORT"

    low_rvol_ctx = _base_ctx(
        3,
        ts,
        base_bar,
        orb_ready=True,
        or_high=Decimal("105.00"),
        or_low=Decimal("95.00"),
        rvol=Decimal("1.20"),
        prev_close=Decimal("104.00"),
    )
    assert orb.on_bar(low_rvol_ctx) is None
    assert orb.on_bar(_base_ctx(4, ts, base_bar, orb_ready=False)) is None

    pullback = STRATEGIES_BY_ID["vwap_pullback"]
    pullback_bar = _candle(
        ts, open_="101.00", high="101.80", low="100.50", close="101.50", volume="1000"
    )
    pullback_ctx = _base_ctx(
        5,
        ts,
        pullback_bar,
        bars_in_session=12,
        vwap=Decimal("100.00"),
        ema20=Decimal("101.00"),
        ema50=Decimal("99.00"),
    )
    pullback_signal = pullback.on_bar(pullback_ctx)
    assert pullback_signal is not None
    assert pullback_signal.direction == "LONG"
    bearish_bar = _candle(
        ts, open_="101.60", high="101.80", low="100.50", close="101.20", volume="1000"
    )
    bearish_ctx = _base_ctx(
        6,
        ts,
        bearish_bar,
        vwap=Decimal("100.00"),
        ema20=Decimal("101.00"),
        ema50=Decimal("99.00"),
    )
    assert pullback.on_bar(bearish_ctx) is None
    downtrend_ctx = _base_ctx(
        7,
        ts,
        pullback_bar,
        vwap=Decimal("102.00"),
        ema20=Decimal("101.00"),
        ema50=Decimal("99.00"),
    )
    assert pullback.on_bar(downtrend_ctx) is None

    mr = STRATEGIES_BY_ID["mean_reversion_zscore"]
    lower_bar = _candle(ts, open_="97.50", high="98.10", low="97.40", close="97.90", volume="900")
    lower_ctx = _base_ctx(
        8,
        ts,
        lower_bar,
        bars_in_session=12,
        vwap=Decimal("100.00"),
        vwap_lower_2s=Decimal("98.00"),
        vwap_upper_2s=Decimal("102.00"),
    )
    mr_long = mr.on_bar(lower_ctx)
    assert mr_long is not None
    assert mr_long.direction == "LONG"
    upper_bar = _candle(
        ts, open_="102.60", high="102.70", low="102.10", close="102.20", volume="900"
    )
    upper_ctx = _base_ctx(
        9,
        ts,
        upper_bar,
        bars_in_session=12,
        vwap=Decimal("100.00"),
        vwap_lower_2s=Decimal("98.00"),
        vwap_upper_2s=Decimal("102.00"),
    )
    mr_short = mr.on_bar(upper_ctx)
    assert mr_short is not None
    assert mr_short.direction == "SHORT"

    dip = STRATEGIES_BY_ID["dip_buy_sweep"]
    sweep_bar = _candle(
        ts, open_="101.20", high="101.60", low="99.20", close="101.50", volume="2000"
    )
    sweep_ctx = _base_ctx(
        10,
        ts,
        sweep_bar,
        prev_low=Decimal("100.00"),
        avg_volume=Decimal("1000.00"),
    )
    sweep_signal = dip.on_bar(sweep_ctx)
    assert sweep_signal is not None
    assert sweep_signal.direction == "LONG"
    quiet_bar = _candle(
        ts, open_="101.20", high="101.60", low="99.20", close="101.50", volume="1100"
    )
    quiet_ctx = _base_ctx(
        11,
        ts,
        quiet_bar,
        prev_low=Decimal("100.00"),
        avg_volume=Decimal("1000.00"),
    )
    assert dip.on_bar(quiet_ctx) is None
    shallow_bar = _candle(
        ts, open_="101.20", high="101.80", low="101.00", close="101.50", volume="2500"
    )
    shallow_ctx = _base_ctx(
        12,
        ts,
        shallow_bar,
        prev_low=Decimal("100.00"),
        avg_volume=Decimal("1000.00"),
    )
    assert dip.on_bar(shallow_ctx) is None


def test_build_bar_contexts_is_causal_and_session_aware() -> None:
    start = datetime(2026, 12, 15, 7, 0, tzinfo=UTC)  # 10:00 MSK
    candles: list[Candle] = []
    for idx in range(40):
        ts = start + timedelta(minutes=5 * idx)
        candles.append(
            _candle(ts, open_="100.00", high="100.50", low="99.50", close="100.10", volume="100")
        )
    contexts = build_bar_contexts(candles)
    assert len(contexts) == 40
    assert contexts[0].idx == 0
    assert contexts[0].prev_close is None
    assert contexts[5].bars_in_session == 6
    assert contexts[6].session == "main"
    assert contexts[25].rvol is not None
    assert contexts[25].rvol == Decimal("1.0000")
    assert contexts[25].atr is not None
    assert contexts[25].vwap is not None
    assert contexts[-1].orb_ready is True
    assert contexts[-1].or_high == Decimal("100.5000")
    assert contexts[-1].or_low == Decimal("99.5000")
    assert contexts[0].orb_ready is False


# ---------------------------------------------------------------------------
# Triple-Barrier in Decimal
# ---------------------------------------------------------------------------


def test_triple_barrier_take_profit_exact_decimal() -> None:
    contexts = _flat_contexts(8)
    _with_bar(contexts, 2, open_="100.0000", high="100.4000", low="99.9000", close="100.1000")
    _with_bar(contexts, 3, open_="100.5000", high="110.0000", low="100.4000", close="105.0000")
    strategy = _SignalOnBarStrategy({1})
    config = ReplayConfig(
        ticker="TEST",
        timeframe=Timeframe.M5,
        initial_capital_rub=Decimal("100000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=16,
        commission_pct=Decimal("0.05"),
        base_slippage_pct=Decimal("0.00"),
        lot_size=1,
    )
    gates = GateConfig(base_spread_bps=Decimal("2.00"), thin_session_spread_mult=Decimal("1.0"))
    result = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=False,
        gate_config=gates,
        contexts=contexts,
    )
    assert result.trades_count == 1
    trade = result.trades[0]
    assert isinstance(trade.pnl_rub, Decimal)
    assert isinstance(trade.pnl_r, Decimal)
    assert trade.exit_reason == "TP"

    entry_slip = _slip_rate(contexts[2])
    entry_price = q4(Decimal("100.0000") * (Decimal("1") + entry_slip))
    tp_price = q4(entry_price + Decimal("3.0000"))
    exit_slip = _slip_rate(contexts[3])
    exit_fill = q4(tp_price * (Decimal("1") - exit_slip))
    assert trade.entry_price == entry_price
    assert trade.tp_price == tp_price
    assert trade.exit_price == exit_fill

    qty = Decimal(trade.quantity)
    entry_comm = compute_commission(q2(entry_price * qty), config.commission_pct)
    exit_comm = compute_commission(q2(exit_fill * qty), config.commission_pct)
    assert trade.commission_rub == q2(entry_comm + exit_comm)
    # Stage 11 accounting: gross is pre-cost (before commissions and slippage),
    # net = gross − fees − slippage holds exactly and equals the realised equity delta.
    assert trade.pnl_gross_rub == q2(trade.pnl_rub + trade.commission_rub + trade.slippage_cost_rub)
    assert trade.pnl_gross_rub >= q2((exit_fill - entry_price) * qty)
    assert trade.pnl_rub == q2(trade.pnl_gross_rub - trade.commission_rub - trade.slippage_cost_rub)
    sl_distance = Decimal("2.0000")
    assert trade.pnl_r == q4(trade.pnl_rub / (sl_distance * qty))
    assert result.net_pnl_rub == trade.pnl_rub
    assert result.final_equity_rub == q2(config.initial_capital_rub + trade.pnl_rub)
    assert result.commission_rub > ZERO
    assert result.slippage_cost_rub > ZERO
    assert result.total_costs_rub == q2(result.commission_rub + result.slippage_cost_rub)
    assert result.fees_rub == result.commission_rub
    assert result.slippage_rub == result.slippage_cost_rub
    assert result.net_pnl_rub == q2(result.gross_pnl_rub - result.fees_rub - result.slippage_rub)
    assert sum(result.daily_pnl.values(), ZERO) == result.net_pnl_rub
    assert result.fees_to_gross_pct is not None
    assert result.cost_dominated is False
    assert result.cost_flag == "OK"


def test_triple_barrier_stop_loss_wins_same_bar_and_time_exit() -> None:
    strategy = _SignalOnBarStrategy({1})
    config = ReplayConfig(
        ticker="TEST",
        timeframe=Timeframe.M5,
        initial_capital_rub=Decimal("100000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=2,
        commission_pct=Decimal("0.05"),
        base_slippage_pct=Decimal("0.00"),
        lot_size=1,
    )
    gates = GateConfig(base_spread_bps=Decimal("2.00"), thin_session_spread_mult=Decimal("1.0"))

    # Both barriers hit on the entry bar: conservative SL execution wins.
    contexts = _flat_contexts(8)
    _with_bar(contexts, 2, open_="100.0000", high="120.0000", low="70.0000", close="100.0000")
    sl_result = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=False,
        gate_config=gates,
        contexts=contexts,
    )
    sl_trade = sl_result.trades[0]
    assert sl_trade.exit_reason == "SL"
    assert sl_trade.pnl_rub < ZERO
    assert sl_trade.pnl_r < ZERO
    assert sl_trade.exit_price < sl_trade.entry_price

    # No barrier hit → TIME_EXIT after 2 bars at the close price.
    contexts2 = _flat_contexts(8)
    _with_bar(contexts2, 2, open_="100.0000", high="100.2000", low="99.9000", close="100.1000")
    _with_bar(contexts2, 3, open_="100.1000", high="100.2000", low="99.9000", close="100.1500")
    _with_bar(contexts2, 4, open_="100.1500", high="100.2500", low="99.9500", close="100.2000")
    time_result = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=False,
        gate_config=gates,
        contexts=contexts2,
    )
    time_trade = time_result.trades[0]
    assert time_trade.exit_reason == "TIME_EXIT"
    assert time_trade.bars_held == 2

    # Session-end (MSK day change) forces a TIME_EXIT at the close of the last bar of the day.
    contexts3 = _flat_contexts(8)
    next_day_ts = contexts3[4].ts + timedelta(days=1)
    next_day_bar = _candle(next_day_ts)
    contexts3[4] = _base_ctx(4, next_day_ts, next_day_bar, atr=Decimal("1.0000"))
    eod_result = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=False,
        gate_config=gates,
        contexts=contexts3,
    )
    eod_trade = eod_result.trades[0]
    assert eod_trade.exit_reason == "TIME_EXIT"
    assert eod_trade.bars_held == 1  # entry at idx 2, forced exit at idx 3 before the day gap


# ---------------------------------------------------------------------------
# raw vs gated No-Trade Gate
# ---------------------------------------------------------------------------


def test_raw_vs_gated_news_shock_and_spread_gates() -> None:
    contexts = _flat_contexts(24)
    # Signals on selected bars; the news gate blocks the second one only.
    strategy = _SignalOnBarStrategy({1, 6, 11, 16})
    config = ReplayConfig(
        ticker="TEST",
        timeframe=Timeframe.M5,
        initial_capital_rub=Decimal("100000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        time_exit_bars=4,
        commission_pct=Decimal("0.05"),
        base_slippage_pct=Decimal("0.00"),
        lot_size=1,
    )
    shock_ts = contexts[6].ts.replace(second=0, microsecond=0)

    def resolver(ts: datetime) -> bool:
        return ts.replace(second=0, microsecond=0) == shock_ts

    gates = GateConfig(
        base_spread_bps=Decimal("2.00"),
        thin_session_spread_mult=Decimal("1.0"),
        max_spread_to_atr_ratio=Decimal("10.00"),
    )
    outcome = evaluate_strategy_pair(
        [],
        strategy,
        config,
        gate_config=gates,
        news_shock_resolver=resolver,
        contexts=contexts,
    )
    assert outcome.raw.trades_count == 4
    assert outcome.gated.trades_count == 3
    assert outcome.gated.blocked_signals == 1
    assert outcome.gated.blocked_reasons == {"ACTIVE_NEWS_SHOCK": 1}
    assert outcome.raw.blocked_signals == 0
    assert outcome.delta.trades_count == outcome.gated.trades_count - outcome.raw.trades_count
    assert outcome.gated.use_news_gate is True
    assert outcome.raw.use_news_gate is False
    assert outcome.delta.net_pnl_rub == q2(outcome.gated.net_pnl_rub - outcome.raw.net_pnl_rub)
    assert outcome.raw.net_pnl_rub != outcome.gated.net_pnl_rub
    assert outcome.status == outcome.gated.status

    # Tight spread/ATR gate blocks the whole low-ATR signal stream.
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
    assert spread_blocked.trades_count == 0
    assert spread_blocked.blocked_reasons.get("SPREAD_TO_ATR", 0) >= 1

    # Optional ML score gate: low CatBoost-like scores block every signal.
    ml_gates = GateConfig(
        base_spread_bps=Decimal("2.00"),
        thin_session_spread_mult=Decimal("1.0"),
        max_spread_to_atr_ratio=Decimal("10.00"),
        min_ml_score=Decimal("0.50"),
    )
    ml_blocked = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=True,
        gate_config=ml_gates,
        ml_score_provider=lambda _ctx: Decimal("0.10"),
        contexts=contexts,
    )
    assert ml_blocked.trades_count == 0
    assert ml_blocked.blocked_reasons.get("LOW_ML_SCORE", 0) == 4
    assert ml_blocked.use_ml_gate is True


def test_session_breakdown_and_decision_statuses() -> None:
    contexts = _flat_contexts(30)
    strategy = _SignalOnBarStrategy({1, 10, 20})
    config = ReplayConfig(
        ticker="TEST",
        timeframe=Timeframe.M5,
        initial_capital_rub=Decimal("100000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        time_exit_bars=2,
        commission_pct=Decimal("0.05"),
        base_slippage_pct=Decimal("0.00"),
        lot_size=1,
    )
    gates = GateConfig(base_spread_bps=Decimal("2.00"), thin_session_spread_mult=Decimal("1.0"))
    result = run_strategy_replay(
        [],
        strategy,
        config,
        use_gates=False,
        gate_config=gates,
        contexts=contexts,
    )
    assert set(result.session_breakdown.keys()) == {"morning", "main", "evening"}
    total = sum(s.trades_count for s in result.session_breakdown.values())
    assert total == result.trades_count
    assert result.win_rate_pct is not None
    assert result.expectancy_r is not None
    assert result.equity_curve
    assert result.daily_pnl

    status, _ = decide_status(
        trades_count=2,
        expectancy_r=Decimal("1.00"),
        max_dd_pct=ZERO,
        gate_config=gates,
    )
    assert status == "HOLD"
    status, _ = decide_status(
        trades_count=10,
        expectancy_r=Decimal("0.50"),
        max_dd_pct=Decimal("99.00"),
        gate_config=gates,
    )
    assert status == "FROZEN"
    status, _ = decide_status(
        trades_count=10,
        expectancy_r=Decimal("0.25"),
        max_dd_pct=Decimal("3.00"),
        gate_config=gates,
    )
    assert status == "SHADOW_READY"
    status, _ = decide_status(
        trades_count=10,
        expectancy_r=Decimal("-0.01"),
        max_dd_pct=Decimal("3.00"),
        gate_config=gates,
    )
    assert status == "HOLD"
    status, _ = decide_status(
        trades_count=10,
        expectancy_r=Decimal("-0.50"),
        max_dd_pct=Decimal("3.00"),
        gate_config=gates,
    )
    assert status == "FROZEN"


# ---------------------------------------------------------------------------
# BotRunnerService: tournament, modes, kill switch, daily stop-limit, analytics
# ---------------------------------------------------------------------------


def test_runner_tournament_replay_modes_and_daily_stop_limit(tmp_path: Path) -> None:
    runner, engine, _ = _build_runner(tmp_path, _orb_loss_candles())
    try:
        tournament = runner.get_tournament()
        assert tournament["total_bots"] == 28
        assert {
            "orb_rvol",
            "vwap_pullback",
            "mean_reversion_zscore",
            "dip_buy_sweep",
            "donchian_breakout",
            "volatility_squeeze",
            "regime_swing_pullback",
            "keltner_impulse",
            "exhaustion_reversion",
            "breakout_retest",
            "composite_regime_orchestrator",
            "adaptive_multi_layer_swing",
            "neo_intraday_momentum",
            "bond_carry_rotation",
            "passive_pullback_reversion",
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
        } == {b["bot_id"] for b in tournament["bots"]}
        assert all(b["mode"] == "STOPPED" for b in tournament["bots"])
        assert tournament["global_kill_switch"] is False
        assert len(tournament["strategies"]) == 28

        # Enable SHADOW with a tiny per-bot daily stop-limit before replay.
        shadow = runner.set_mode(
            "orb_rvol", "SHADOW", reason="test", daily_stop_limit_rub=Decimal("1.00")
        )
        assert shadow["mode"] == "SHADOW"
        assert shadow["daily_stop_limit_rub"] == "1.00"

        response = runner.run_replay(
            BotReplayRequest(
                ticker="TEST",
                timeframe=Timeframe.M5,
                bars=60,
                strategies=["orb_rvol"],
                apply_news_gate=False,
            )
        )
        assert response["bars_count"] == 60
        assert len(response["results"]) == 1
        result = response["results"][0]
        assert result["strategy_id"] == "orb_rvol"
        assert result["raw"]["trades_count"] >= 1
        assert "trades" not in result["raw"]
        assert "trades" not in result["gated"]
        raw_net = Decimal(str(result["raw"]["net_pnl_rub"]))
        assert raw_net < ZERO

        # The losing replay day breached the 1 ₽ daily stop-limit → bot auto-paused.
        after = runner.get_tournament()
        orb_row = next(b for b in after["bots"] if b["bot_id"] == "orb_rvol")
        assert orb_row["mode"] == "PAUSED"
        assert orb_row["note"] is not None
        assert "стоп-лимит" in orb_row["note"]
        assert Decimal(orb_row["daily_pnl_rub"]) <= ZERO
        assert orb_row["gated"] is not None
        assert orb_row["delta"] is not None

        trades = runner.list_trades("orb_rvol")
        assert len(trades) >= 1
        first_trade = trades[0]
        assert first_trade["exit_reason"] in ("TP", "SL", "TIME_EXIT")
        assert Decimal(first_trade["pnl_rub"]) < ZERO
        assert first_trade["is_gated"] is True

        raw_trades = runner.list_trades("orb_rvol", gated=False)
        assert len(raw_trades) >= len(trades)

        # Raising the limit back re-enables SHADOW.
        rearmed = runner.set_mode("orb_rvol", "SHADOW", daily_stop_limit_rub=Decimal("999999.00"))
        assert rearmed["mode"] == "SHADOW"

        analytics = runner.get_analytics()
        assert analytics["has_data"] is True
        assert len(analytics["bots"]) == 1
        assert analytics["bots"][0]["bot_id"] == "orb_rvol"
        assert analytics["correlation"]["matrix"] == [["1.00"]]
        assert analytics["combined_equity_curve"]

        # Full 7-strategy replay for the correlation matrix.
        runner.run_replay(
            BotReplayRequest(
                ticker="TEST",
                timeframe=Timeframe.M5,
                bars=60,
                apply_news_gate=False,
            )
        )
        full = runner.get_analytics()
        assert len(full["bots"]) == 28
        matrix = full["correlation"]["matrix"]
        assert len(matrix) == 28
        assert all(len(row) == 28 for row in matrix)
        assert matrix[0][0] == "1.00"
        assert full["correlation"]["bot_ids"] == [
            "orb_rvol",
            "vwap_pullback",
            "mean_reversion_zscore",
            "dip_buy_sweep",
            "donchian_breakout",
            "volatility_squeeze",
            "regime_swing_pullback",
            "keltner_impulse",
            "exhaustion_reversion",
            "breakout_retest",
            "composite_regime_orchestrator",
            "adaptive_multi_layer_swing",
            "neo_intraday_momentum",
            "bond_carry_rotation",
            "passive_pullback_reversion",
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
        ]
    finally:
        engine.dispose()


def test_runner_modes_kill_switch_and_guards(tmp_path: Path) -> None:
    runner, engine, halt_state = _build_runner(tmp_path, _orb_loss_candles())
    try:
        assert runner.set_mode("vwap_pullback", "SHADOW")["mode"] == "SHADOW"
        assert runner.set_mode("vwap_pullback", "PAUSED", reason="пауза")["mode"] == "PAUSED"
        assert runner.set_mode("vwap_pullback", "PAPER")["mode"] == "PAPER"
        assert runner.set_mode("vwap_pullback", "STOPPED")["mode"] == "STOPPED"

        with pytest.raises(BotNotFoundError):
            runner.set_mode("ghost_bot", "SHADOW")
        with pytest.raises(ValueError):
            runner.set_mode("vwap_pullback", "LIVE")
        with pytest.raises(ValueError):
            runner.set_mode("vwap_pullback", "SHADOW", daily_stop_limit_rub=Decimal("-5"))

        # Per-bot Kill is terminal until an explicit STOPPED re-arm.
        killed = runner.set_mode("dip_buy_sweep", "KILLED", reason="test kill")
        assert killed["mode"] == "KILLED"
        with pytest.raises(BotBlockedError):
            runner.set_mode("dip_buy_sweep", "SHADOW")
        assert runner.set_mode("dip_buy_sweep", "STOPPED")["mode"] == "STOPPED"

        # Global Kill Switch: SHADOW/PAPER blocked and all bots cascaded to KILLED.
        runner.set_mode("orb_rvol", "SHADOW")
        halt_state[0] = True
        with pytest.raises(BotBlockedError):
            runner.set_mode("mean_reversion_zscore", "SHADOW")
        cascade = runner.on_global_kill_switch(True, "Глобальный Kill Switch")
        assert cascade["active"] is True
        assert cascade["killed_bots"] >= 1
        tournament = runner.get_tournament()
        assert tournament["global_kill_switch"] is True
        assert all(b["mode"] == "KILLED" for b in tournament["bots"])

        # Even after the global switch is released bots stay KILLED until re-armed.
        halt_state[0] = False
        assert all(b["mode"] == "KILLED" for b in runner.get_tournament()["bots"])
        assert runner.set_mode("orb_rvol", "STOPPED")["mode"] == "STOPPED"
        assert runner.set_mode("orb_rvol", "SHADOW")["mode"] == "SHADOW"

        # Fail-closed: a broken kill-switch provider blocks active modes.
        def broken_provider() -> bool:
            raise RuntimeError("risk state unavailable")

        runner._kill_switch_provider = broken_provider  # noqa: SLF001 - guard probe test
        with pytest.raises(BotBlockedError):
            runner.set_mode("vwap_pullback", "PAPER")
    finally:
        engine.dispose()


def test_bots_router_end_to_end(tmp_path: Path) -> None:
    runner, engine, _ = _build_runner(tmp_path, _orb_loss_candles())
    try:
        app = FastAPI()
        app.include_router(create_bots_router(runner))
        client = TestClient(app)

        r = client.get("/api/v1/bots/tournament")
        assert r.status_code == 200
        data = r.json()
        assert data["total_bots"] == 28
        assert data["global_kill_switch"] is False

        r = client.post(
            "/api/v1/bots/replay",
            json={
                "ticker": "TEST",
                "timeframe": "5m",
                "bars": 60,
                "strategies": ["orb_rvol", "dip_buy_sweep"],
                "apply_news_gate": False,
            },
        )
        assert r.status_code == 200
        replay = r.json()
        assert replay["bars_count"] == 60
        assert [item["strategy_id"] for item in replay["results"]] == [
            "orb_rvol",
            "dip_buy_sweep",
        ]

        r = client.post("/api/v1/bots/orb_rvol/mode", json={"mode": "SHADOW"})
        assert r.status_code == 200
        assert r.json()["mode"] == "SHADOW"

        r = client.post("/api/v1/bots/orb_rvol/mode", json={"mode": "LIVE"})
        assert r.status_code == 400

        r = client.post("/api/v1/bots/ghost/mode", json={"mode": "SHADOW"})
        assert r.status_code == 404

        r = client.get("/api/v1/bots/orb_rvol/trades", params={"limit": 10})
        assert r.status_code == 200
        payload = r.json()
        assert payload["bot_id"] == "orb_rvol"
        assert payload["count"] == len(payload["trades"])

        r = client.get("/api/v1/bots/ghost/trades")
        assert r.status_code == 404

        r = client.get("/api/v1/bots/analytics")
        assert r.status_code == 200
        analytics = r.json()
        assert analytics["has_data"] is True
        assert len(analytics["bots"]) == 2

        # Kill Switch blocks SHADOW through the API.
        runner.on_global_kill_switch(True, "test")
        r = client.post("/api/v1/bots/dip_buy_sweep/mode", json={"mode": "SHADOW"})
        assert r.status_code == 409
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# QUIK CSV export (UTF-8 BOM for Excel)
# ---------------------------------------------------------------------------


class _FakeScreener:
    def __init__(self, rows: list[ScreenerRow]) -> None:
        self._rows = rows
        self.last_call: dict[str, Any] = {}

    async def get_screener(
        self,
        *,
        asset_class: str = "all",
        preset: str = "all",
        sort_by: str = "turnover_rub",
        sort_dir: str = "desc",
        search: str | None = None,
        min_turnover_rub: Decimal | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[ScreenerRow]:
        self.last_call = {
            "asset_class": asset_class,
            "preset": preset,
            "sort_by": sort_by,
            "sort_dir": sort_dir,
            "search": search,
            "min_turnover_rub": min_turnover_rub,
            "limit": limit,
            "offset": offset,
        }
        return list(self._rows)


def test_quik_screener_csv_export_has_utf8_bom_and_filters() -> None:
    rows = [
        ScreenerRow(
            ticker="SBER",
            name="Сбербанк; ао",
            asset_class="stock",
            board="TQBR",
            last_price=Decimal("285.40"),
            change_pct=Decimal("1.85"),
            turnover_rub=Decimal("14500000000"),
            spread_bps=3,
            rvol=Decimal("2.15"),
            vwap_dist_pct=Decimal("0.42"),
            regime="calm_trend_up",
            active_news_shock={"shock_level": "HIGH"},
            ytm_pct=None,
            plugin_signals={"my_breakout": {"value": "LONG", "tone": "positive"}},
        ),
        ScreenerRow(
            ticker="SiH6",
            name="USD/RUB фьючерс",
            asset_class="futures",
            board="RFUD",
            last_price=Decimal("92450.00"),
            change_pct=Decimal("-0.34"),
            turnover_rub=Decimal("8200000000"),
            spread_bps=1,
            rvol=None,
            vwap_dist_pct=None,
            regime=None,
            active_news_shock=None,
            ytm_pct=None,
        ),
    ]
    screener = _FakeScreener(rows)
    app = FastAPI()
    app.include_router(create_quik_router(screener, None, None))
    client = TestClient(app)

    r = client.get(
        "/api/v1/quik/screener/export.csv",
        params={"asset_class": "stock", "search": "sber", "min_turnover_rub": "1000000"},
    )
    assert r.status_code == 200
    assert r.content.startswith(b"\xef\xbb\xbf")
    assert r.headers["content-type"].startswith("text/csv")
    disposition = r.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert ".csv" in disposition
    assert r.headers["x-export-rows"] == "2"
    assert screener.last_call["asset_class"] == "stock"
    assert screener.last_call["search"] == "sber"
    assert screener.last_call["min_turnover_rub"] == Decimal("1000000")

    decoded = r.content.decode("utf-8-sig")
    lines = decoded.split("\r\n")
    assert lines[0].startswith("Тикер;Название;Класс;Режим торгов")
    assert lines[1].startswith("SBER;Сбербанк, ао;stock;TQBR;285.40;1.85;")
    assert ";SHOCK;" in lines[1]
    assert "my_breakout=LONG" in lines[1]
    assert lines[2].startswith("SiH6;USD/RUB фьючерс;futures;RFUD;92450.00;")

    r_bad = client.get("/api/v1/quik/screener/export.csv", params={"min_turnover_rub": "abc"})
    assert r_bad.status_code == 400


# ---------------------------------------------------------------------------
# Module registry integration
# ---------------------------------------------------------------------------


def _build_registry(tmp_path: Path) -> tuple[ModuleRegistry, StorageManager, Any]:
    engine = create_sqlite_engine(tmp_path / "tradecursor.db")
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    registry = ModuleRegistry(session_factory)
    storage = StorageManager(tmp_path, registry)
    return registry, storage, engine


def test_stage10_modules_registered_and_in_quik_pro_profile(tmp_path: Path) -> None:
    registry, storage, engine = _build_registry(tmp_path)
    try:
        assert len(MODULES) == 10
        ids = {m.id for m in MODULES}
        assert {"bot_runner", "execution_pro", "multi_chart"}.issubset(ids)
        assert MODULES_BY_ID["bot_runner"].name_ru == "Торговые боты и Турнир"
        assert MODULES_BY_ID["execution_pro"].name_ru == "Привод (клик по стакану, экспорт CSV)"
        assert MODULES_BY_ID["multi_chart"].name_ru == "Мульти-график и поводыри (IMOEXF / CNY)"
        assert MODULES_BY_ID["bot_runner"].category == "automation"
        assert MODULES_BY_ID["execution_pro"].category == "quik"
        assert MODULES_BY_ID["multi_chart"].category == "quik"

        status = registry.apply_profile("quik_pro", storage_manager=storage)
        assert status["active_profile"] == "quik_pro"
        assert registry.enabled_module_ids() == ids
        usage_ids = {item["module_id"] for item in storage.get_usage()["modules"]}
        assert {"bot_runner", "execution_pro", "multi_chart"}.issubset(usage_ids)

        toggled_off = registry.toggle_module("bot_runner", False)
        assert toggled_off["enabled"] is False
        assert toggled_off["active_profile"] is None
        toggled_on = registry.toggle_module("bot_runner")
        assert toggled_on["enabled"] is True
        assert toggled_on["active_profile"] == "quik_pro"
    finally:
        engine.dispose()
