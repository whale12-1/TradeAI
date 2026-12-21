"""Stage 17A tests: multi-asset specs, 5-layer modular bot engine, causality & exact accounting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    run_portfolio_replay,
)
from src.bots.layers import (
    CrossSectionalAllocator,
    DrawdownThrottle,
    ExitPolicy,
    RankedCandidate,
    project_htf_context,
)
from src.bots.strategies import (
    AdaptiveMultiLayerSwingStrategy,
    BarContext,
    BotStrategy,
    NeoIntradayMomentumStrategy,
    Signal,
    build_bar_contexts,
)
from src.domain.instruments import get_instrument_spec
from src.domain.models import ZERO, Candle, Timeframe


def _make_candle(
    ticker: str,
    ts: datetime,
    close: str,
    *,
    tf: Timeframe = Timeframe.D1,
    open_: str | None = None,
    high: str | None = None,
    low: str | None = None,
    volume: str = "1000",
) -> Candle:
    c = Decimal(close)
    o = Decimal(open_) if open_ is not None else c
    h = Decimal(high) if high is not None else max(o, c) + Decimal("0.50")
    lo = Decimal(low) if low is not None else max(Decimal("0.01"), min(o, c) - Decimal("0.50"))
    return Candle(
        ticker=ticker,
        timeframe=tf,
        ts=ts,
        open=o,
        high=h,
        low=lo,
        close=c,
        volume=Decimal(volume),
    )


def _synth_trending_series(
    ticker: str,
    n: int,
    *,
    tf: Timeframe = Timeframe.H1,
    start: datetime = datetime(2026, 6, 1, 7, 0, tzinfo=UTC),
    step: timedelta = timedelta(hours=1),
    base_price: Decimal = Decimal("100"),
) -> list[Candle]:
    bars: list[Candle] = []
    px = base_price
    for i in range(n):
        drift = Decimal("0.60") if (i % 7) not in (2, 5) else Decimal("-0.35")
        o = px
        c = max(Decimal("10"), px + drift)
        h = max(o, c) + Decimal("0.80")
        lo = max(Decimal("1"), min(o, c) - Decimal("0.80"))
        vol = Decimal("1500") if i % 5 == 0 else Decimal("900")
        bars.append(
            Candle(
                ticker=ticker,
                timeframe=tf,
                ts=start + i * step,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=vol,
            )
        )
        px = c
    return bars


# ---------------------------------------------------------------------------
# 1. Neo-asset & extended FORTS contract specs
# ---------------------------------------------------------------------------


def test_neo_perp_spec_point_value_and_zero_intraday_fee() -> None:
    spec = get_instrument_spec("TSLAPERPA")
    assert spec.asset_class == "neo_perp"
    assert spec.board == "SPBDMFUT"
    assert spec.risk_cluster == "US_TECH"
    assert spec.force_eod_flat is True
    assert spec.price_step == Decimal("0.01")
    assert spec.step_price == Decimal("0.8317")
    assert spec.point_value == Decimal("83.17")
    # 0% intraday commission, positive overnight carry
    assert spec.leg_commission_rub(Decimal("100000.00"), 1, is_intraday=True) == ZERO
    assert spec.default_long_funding_bps_per_day > ZERO
    assert spec.default_short_funding_bps_per_day > ZERO


def test_btcusdf_spec_verified_from_sandbox() -> None:
    spec = get_instrument_spec("BTCUSDF")
    assert spec.asset_class == "forts_futures"
    assert spec.risk_cluster == "CRYPTO"
    assert spec.price_step == Decimal("1")
    assert spec.step_price == Decimal("0.08345")
    assert spec.point_value == Decimal("0.08345")
    assert spec.initial_margin_rub == Decimal("957.65")


# ---------------------------------------------------------------------------
# 2. Layer 1 — Causal MTF projection prefix-invariance
# ---------------------------------------------------------------------------


def test_htf_projection_is_strictly_prefix_invariant() -> None:
    ltf = _synth_trending_series(
        "TSLAPERPA",
        120,
        tf=Timeframe.H1,
        start=datetime(2026, 6, 1, 7, 0, tzinfo=UTC),
        step=timedelta(hours=1),
    )
    htf = _synth_trending_series(
        "TSLAPERPA",
        30,
        tf=Timeframe.D1,
        start=datetime(2026, 5, 10, 0, 0, tzinfo=UTC),
        step=timedelta(days=1),
    )
    full_proj = project_htf_context([b.ts for b in ltf], htf, htf_timeframe=Timeframe.D1)
    for cut in (20, 50, 85, 119):
        prefix_proj = project_htf_context(
            [b.ts for b in ltf[: cut + 1]], htf, htf_timeframe=Timeframe.D1
        )
        assert prefix_proj[cut] == full_proj[cut]

    # Mutating a future HTF bar on day D+1 must NOT affect LTF bar on day D
    htf_mutated = list(htf)
    last_ts = htf_mutated[-1].ts
    htf_mutated[-1] = htf_mutated[-1].model_copy(update={"close": Decimal("999999.00")})
    early_ltf = [b.ts for b in ltf if b.ts.date() <= last_ts.date()]
    assert early_ltf
    orig = project_htf_context(early_ltf, htf, htf_timeframe=Timeframe.D1)
    mut = project_htf_context(early_ltf, htf_mutated, htf_timeframe=Timeframe.D1)
    assert orig == mut


def test_new_strategies_prefix_invariance() -> None:
    bars_1d = _synth_trending_series(
        "USDRUBF",
        160,
        tf=Timeframe.D1,
        start=datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
        step=timedelta(days=1),
        base_price=Decimal("90"),
    )
    bars_1h = _synth_trending_series(
        "TSLAPERPA",
        160,
        tf=Timeframe.H1,
        start=datetime(2026, 6, 1, 7, 0, tzinfo=UTC),
        step=timedelta(hours=1),
        base_price=Decimal("300"),
    )
    htf_1d = _synth_trending_series(
        "TSLAPERPA",
        60,
        tf=Timeframe.D1,
        start=datetime(2026, 4, 15, 0, 0, tzinfo=UTC),
        step=timedelta(days=1),
        base_price=Decimal("280"),
    )
    full_1d = build_bar_contexts(bars_1d)
    full_1h = build_bar_contexts(bars_1h, htf_candles=htf_1d, htf_timeframe=Timeframe.D1)
    strat_swing = AdaptiveMultiLayerSwingStrategy()
    strat_neo = NeoIntradayMomentumStrategy()

    for cut in (60, 100, 140):
        pref_1d = build_bar_contexts(bars_1d[: cut + 1])
        assert pref_1d[cut] == full_1d[cut]
        assert strat_swing.on_bar(pref_1d[cut]) == strat_swing.on_bar(full_1d[cut])

        pref_1h = build_bar_contexts(
            bars_1h[: cut + 1], htf_candles=htf_1d, htf_timeframe=Timeframe.D1
        )
        assert pref_1h[cut] == full_1h[cut]
        assert strat_neo.on_bar(pref_1h[cut]) == strat_neo.on_bar(full_1h[cut])


# ---------------------------------------------------------------------------
# 3. Layer 2 — Cluster Risk Cap & Cross-Sectional Ranking
# ---------------------------------------------------------------------------


def test_cross_sectional_allocator_ranks_by_score_and_caps_cluster() -> None:
    alloc = CrossSectionalAllocator(
        max_concurrent_positions=4,
        max_portfolio_risk_pct=Decimal("4.00"),
        max_cluster_risk_pct=Decimal("1.25"),
    )
    candidates = [
        RankedCandidate(
            ticker="CNYRUBF",
            risk_cluster="FX_RUB",
            signal_score=Decimal("1.10"),
            intended_risk_rub=Decimal("8000"),
        ),
        RankedCandidate(
            ticker="USDRUBF",
            risk_cluster="FX_RUB",
            signal_score=Decimal("2.40"),
            intended_risk_rub=Decimal("8000"),
        ),
    ]
    decisions = alloc.allocate_batch(
        candidates,
        equity_rub=Decimal("1000000"),
        open_positions_count=0,
        open_portfolio_risk_rub=ZERO,
        open_cluster_risk_rub={},
    )
    # Higher signal_score (USDRUBF) wins full allocation first!
    assert decisions[0].ticker == "USDRUBF"
    assert decisions[0].accepted is True
    assert decisions[0].scale_factor == Decimal("1")
    # Second FX_RUB signal (CNYRUBF) is scaled down to remaining 4500 / 8000 = 0.5625!
    assert decisions[1].ticker == "CNYRUBF"
    assert decisions[1].accepted is True
    assert decisions[1].scale_factor == Decimal("0.5625")


# ---------------------------------------------------------------------------
# 4. Layer 3 — Smart Exit Manager (partial TP, stagnation, EOD flat) & exact accounting
# ---------------------------------------------------------------------------


class _OnceLongStrategy(BotStrategy):
    id = "test_once_long"
    name_ru = "Test Once Long"
    description_ru = "Emits one LONG signal at bar 20."

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx == 20:
            return Signal(direction="LONG", reason="test entry", signal_score=Decimal("2.0"))
        return None


def test_smart_exit_partial_tp_and_exact_accounting() -> None:
    start = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    bars: list[Candle] = []
    for i in range(45):
        if i <= 20:
            c = Decimal("1000.00")
            h, lo = Decimal("1010.00"), Decimal("990.00")
        elif i == 21:
            c = Decimal("1005.00")
            h, lo = Decimal("1010.00"), Decimal("1000.00")
        elif i == 22:
            # Hits +1.5R partial TP (atr=20, sl=30, 1.5R=45 -> 1050) without full +4.0R TP (1085)
            c = Decimal("1045.00")
            h, lo = Decimal("1065.00"), Decimal("1002.00")
        elif i == 23:
            c = Decimal("1050.00")
            h, lo = Decimal("1060.00"), Decimal("1040.00")
        else:
            c = Decimal("1055.00")
            h, lo = Decimal("1065.00"), Decimal("1045.00")
        bars.append(
            _make_candle(
                "GLDRUBF",
                start + timedelta(days=i),
                format(c, "f"),
                open_=format(c, "f"),
                high=format(h, "f"),
                low=format(lo, "f"),
                tf=Timeframe.D1,
            )
        )
    ctxs = {"GLDRUBF": build_bar_contexts(bars)}
    cfg = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("1.5"),
        time_exit_bars=20,
        execution_mode="market_next_open",
        allow_overnight=True,
        exit_policy=ExitPolicy(
            breakeven_r=Decimal("1.0"),
            partial_tp_r=Decimal("1.5"),
            partial_tp_fraction=Decimal("0.50"),
            chandelier_atr_mult=Decimal("2.0"),
        ),
    )
    res = run_portfolio_replay(
        ctxs, _OnceLongStrategy(), cfg, use_gates=False, gate_config=GateConfig()
    )
    assert any(t.exit_reason == "PARTIAL_TP" for t in res.trades)
    # Exact accounting identity holds to the kopeck!
    assert abs(res.final_equity_rub - (cfg.initial_capital_rub + res.net_pnl_rub)) <= Decimal(
        "0.02"
    )


def test_force_eod_flat_closes_before_midnight_msk_with_zero_fee() -> None:
    # Start 08:00 UTC (11:00 MSK), run 48 hours so bar 20 (04:00 UTC / 07:00 MSK day 2)
    # is held past 23:40 MSK (20:40 UTC) on day 2 and triggers EOD_FLAT.
    start = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
    bars: list[Candle] = []
    for i in range(48):
        ts = start + timedelta(hours=i)
        c = Decimal("300.00") + Decimal(i) * Decimal("0.10")
        bars.append(
            _make_candle(
                "TSLAPERPA",
                ts,
                format(c, "f"),
                open_=format(c, "f"),
                high=format(c + Decimal("0.50"), "f"),
                low=format(c - Decimal("0.50"), "f"),
                tf=Timeframe.H1,
            )
        )
    ctxs = {"TSLAPERPA": build_bar_contexts(bars)}
    cfg = PortfolioReplayConfig(
        timeframe=Timeframe.H1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("0.50"),
        tp_atr_mult=Decimal("10.0"),
        sl_atr_mult=Decimal("10.0"),
        time_exit_bars=24,
        execution_mode="market_next_open",
        allow_overnight=False,
        exit_policy=ExitPolicy(force_eod_flat=True, eod_flat_time_msk="23:40"),
    )
    res = run_portfolio_replay(
        ctxs, _OnceLongStrategy(), cfg, use_gates=False, gate_config=GateConfig()
    )
    assert len(res.trades) >= 1
    assert res.trades[0].exit_reason == "EOD_FLAT"
    assert res.trades[0].commission_rub == ZERO
    assert res.trades[0].funding_cost_rub == ZERO
    assert abs(res.final_equity_rub - (cfg.initial_capital_rub + res.net_pnl_rub)) <= Decimal(
        "0.02"
    )


# ---------------------------------------------------------------------------
# 5. Layer 4 — Drawdown Throttle hysteresis
# ---------------------------------------------------------------------------


def test_drawdown_throttle_scales_and_recovers_with_hysteresis() -> None:
    th = DrawdownThrottle(
        dd_throttle_pct=Decimal("4.00"),
        dd_throttle_mult=Decimal("0.50"),
    )
    assert th.update(Decimal("1000000"), Decimal("1000000")) == Decimal("1")
    assert th.update(Decimal("970000"), Decimal("1000000")) == Decimal("1")
    # Breaches 4.0% DD -> throttled to 0.5x
    assert th.update(Decimal("959000"), Decimal("1000000")) == Decimal("0.50")
    assert th.active is True
    # Recovers to 3.0% DD -> still throttled (hysteresis recovery at 2.0%)
    assert th.update(Decimal("970000"), Decimal("1000000")) == Decimal("0.50")
    assert th.active is True
    # Recovers to 1.8% DD -> throttle released!
    assert th.update(Decimal("982000"), Decimal("1000000")) == Decimal("1")
    assert th.active is False
