"""Phase 3 tests: causal swing indicators, 3 new strategies, and tuned swing behavior."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from src.bots.runner import BotRunnerService
from src.bots.search import CandidateParams, build_strategy
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    STRATEGIES,
    STRATEGIES_BY_ID,
    BarContext,
    DonchianBreakoutStrategy,
    MeanReversionZScoreStrategy,
    RegimeSwingPullbackStrategy,
    VolatilitySqueezeStrategy,
    VwapPullbackStrategy,
    build_bar_contexts,
    list_bot_strategies,
)
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import Candle, Timeframe


def _make_daily_candles(
    closes: list[str], *, spread: str = "1.0", vol: str = "1000"
) -> list[Candle]:
    t0 = datetime(2026, 1, 5, 0, 0, tzinfo=UTC)
    s = Decimal(spread)
    v = Decimal(vol)
    candles: list[Candle] = []
    for idx, c_str in enumerate(closes):
        c = Decimal(c_str)
        o = Decimal(closes[idx - 1]) if idx > 0 else c
        candles.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.D1,
                ts=t0 + timedelta(days=idx),
                open=o,
                high=max(o, c) + s,
                low=min(o, c) - s,
                close=c,
                volume=v,
            )
        )
    return candles


def test_all_strategies_registered_and_buildable(tmp_path: Path) -> None:
    assert len(BOT_STRATEGY_IDS) == 20
    assert len(STRATEGIES) == 20
    assert {
        "donchian_breakout",
        "volatility_squeeze",
        "regime_swing_pullback",
        "keltner_impulse",
        "exhaustion_reversion",
        "breakout_retest",
        "composite_regime_orchestrator",
        "tqbr_ibs_mean_reversion",
        "tqbr_cross_sectional_momentum",
        "forts_carry_trend",
        "pairs_zscore_reversion",
        "forts_tsmom_continuous",
    }.issubset(STRATEGIES_BY_ID)
    assert len(list_bot_strategies()) == 20

    for sid in BOT_STRATEGY_IDS:
        params = CandidateParams(
            strategy_id=sid,
            tp_atr_mult=Decimal("4.5"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=24,
        )
        strat = build_strategy(params)
        assert strat.id == sid

    engine = create_sqlite_engine(tmp_path / "state.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    service = BotRunnerService(
        session_factory=make_session_factory(engine),
        market_store=MarketStore(tmp_path / "market"),
    )
    tournament = service.get_tournament()
    assert tournament["total_bots"] == 20
    assert tournament["available_timeframes"] == ["5m", "15m", "1h", "4h", "1d"]


def test_swing_indicators_strictly_causal_no_lookahead() -> None:
    base_closes = [str(Decimal("100") + Decimal(i) * Decimal("0.3")) for i in range(120)]
    alt_closes = list(base_closes)
    # Wildly mutate future bars > 80.
    for i in range(81, 120):
        alt_closes[i] = str(Decimal("500") if i % 2 == 0 else Decimal("10"))

    ctx_base = build_bar_contexts(_make_daily_candles(base_closes))
    ctx_alt = build_bar_contexts(_make_daily_candles(alt_closes))

    for i in range(81):
        a, b = ctx_base[i], ctx_alt[i]
        assert a.ema100 == b.ema100
        assert a.atr_sma20 == b.atr_sma20
        assert a.rsi14 == b.rsi14
        assert a.donchian_high_20 == b.donchian_high_20
        assert a.donchian_low_20 == b.donchian_low_20
        assert a.bb_mid_20 == b.bb_mid_20
        assert a.bb_upper_20 == b.bb_upper_20
        assert a.bb_lower_20 == b.bb_lower_20
        assert a.kc_upper_20 == b.kc_upper_20
        assert a.kc_lower_20 == b.kc_lower_20
        assert a.bb_squeeze == b.bb_squeeze
        assert a.prev_bb_squeeze == b.prev_bb_squeeze


def test_new_strategies_emit_expected_signals() -> None:
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    bar_up = Candle(
        ticker="IMOEXF",
        timeframe=Timeframe.H4,
        ts=t0,
        open=Decimal("2000"),
        high=Decimal("2050"),
        low=Decimal("1995"),
        close=Decimal("2045"),
        volume=Decimal("5000"),
    )
    ctx_donchian = BarContext(
        ticker="IMOEXF",
        timeframe=Timeframe.H4,
        idx=30,
        ts=t0,
        bar=bar_up,
        session="main",
        bars_in_session=2,
        prev_close=Decimal("2010"),
        donchian_high_20=Decimal("2020"),
        donchian_low_20=Decimal("1900"),
        ema20=Decimal("2005"),
        ema50=Decimal("1980"),
        atr=Decimal("20"),
        atr_sma20=Decimal("18"),
    )
    sig_d = DonchianBreakoutStrategy().on_bar(ctx_donchian)
    assert sig_d is not None and sig_d.direction == "LONG"

    ctx_sqz = BarContext(
        ticker="IMOEXF",
        timeframe=Timeframe.H4,
        idx=30,
        ts=t0,
        bar=bar_up,
        session="main",
        bars_in_session=2,
        prev_bb_squeeze=True,
        bb_upper_20=Decimal("2030"),
        bb_lower_20=Decimal("1970"),
        rvol=Decimal("1.4"),
    )
    sig_s = VolatilitySqueezeStrategy().on_bar(ctx_sqz)
    assert sig_s is not None and sig_s.direction == "LONG"

    ctx_pull = BarContext(
        ticker="IMOEXF",
        timeframe=Timeframe.H4,
        idx=110,
        ts=t0,
        bar=Candle(
            ticker="IMOEXF",
            timeframe=Timeframe.H4,
            ts=t0,
            open=Decimal("2002"),
            high=Decimal("2020"),
            low=Decimal("1998"),
            close=Decimal("2015"),
            volume=Decimal("2000"),
        ),
        session="main",
        bars_in_session=2,
        ema20=Decimal("2000"),
        ema50=Decimal("1960"),
        ema100=Decimal("1900"),
        atr=Decimal("20"),
        rsi14=Decimal("55"),
    )
    sig_p = RegimeSwingPullbackStrategy().on_bar(ctx_pull)
    assert sig_p is not None and sig_p.direction == "LONG"


def test_vwap_pullback_and_mean_reversion_work_on_swing_1d() -> None:
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    bar_bull = Candle(
        ticker="SBER",
        timeframe=Timeframe.D1,
        ts=t0,
        open=Decimal("299"),
        high=Decimal("305"),
        low=Decimal("297"),
        close=Decimal("304"),
        volume=Decimal("1000"),
    )
    ctx_vp = BarContext(
        ticker="SBER",
        timeframe=Timeframe.D1,
        idx=60,
        ts=t0,
        bar=bar_bull,
        session="morning",
        bars_in_session=1,
        vwap=None,
        ema20=Decimal("300"),
        ema50=Decimal("290"),
    )
    sig_vp = VwapPullbackStrategy().on_bar(ctx_vp)
    assert sig_vp is not None and sig_vp.direction == "LONG"

    bar_mr = Candle(
        ticker="SBER",
        timeframe=Timeframe.D1,
        ts=t0,
        open=Decimal("275"),
        high=Decimal("280"),
        low=Decimal("274"),
        close=Decimal("279"),
        volume=Decimal("1000"),
    )
    ctx_mr = BarContext(
        ticker="SBER",
        timeframe=Timeframe.D1,
        idx=60,
        ts=t0,
        bar=bar_mr,
        session="morning",
        bars_in_session=1,
        vwap=None,
        bb_mid_20=Decimal("300"),
        bb_std_20=Decimal("10"),
    )
    sig_mr = MeanReversionZScoreStrategy(std_mult=Decimal("2.0")).on_bar(ctx_mr)
    assert sig_mr is not None and sig_mr.direction == "LONG"
