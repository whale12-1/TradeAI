"""Tests for shared-equity portfolio replay, daily_t_stat invariance, and directional funding."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    ReplayConfig,
    compute_avg_pairwise_corr,
    run_portfolio_replay,
    run_strategy_replay,
    stress_2x_trade_net,
)
from src.bots.search import _compute_t_stat
from src.bots.strategies import BarContext, BotStrategy, Signal, build_bar_contexts
from src.domain.instruments import FORTS_FUNDING_PRESETS, get_instrument_spec
from src.domain.models import ZERO, Candle, Timeframe, q2


class _PeriodicLongStrategy(BotStrategy):
    id = "test_periodic_long"
    name_ru = "Periodic Long"
    description_ru = "Enters LONG every N bars for deterministic portfolio tests."

    def __init__(self, entry_bars: set[int]) -> None:
        self._entry_bars = entry_bars

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx in self._entry_bars:
            return Signal(direction="LONG", reason="periodic long")
        return None


class _OnceDirectionStrategy(BotStrategy):
    id = "test_once_dir"
    name_ru = "Once Dir"
    description_ru = "Emits one configured direction on bar 0."

    def __init__(self, direction: str) -> None:
        self._direction = direction

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx == 0:
            return Signal(
                direction="LONG" if self._direction == "LONG" else "SHORT",
                reason="once",
            )
        return None


def _make_ctx(
    idx: int,
    ts: datetime,
    ticker: str,
    timeframe: Timeframe,
    o: str,
    h: str,
    lo: str,
    c: str,
    *,
    atr: str = "2.00",
) -> BarContext:
    bar = Candle(
        ticker=ticker,
        timeframe=timeframe,
        ts=ts,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=Decimal("1000"),
    )
    return BarContext(
        ticker=ticker,
        timeframe=timeframe,
        idx=idx,
        ts=ts,
        bar=bar,
        session="main",
        bars_in_session=idx + 1,
        atr=Decimal(atr),
    )


def _synthetic_candles(ticker: str, n: int = 80) -> list[Candle]:
    t0 = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
    candles: list[Candle] = []
    px = Decimal("2800.0")
    for i in range(n):
        # Mild upward drift with noise so both mean and variance of daily returns are positive.
        move = Decimal(((i * 5) % 7) - 2) * Decimal("4.0") + Decimal("3.0")
        o = px
        c = max(Decimal("100.0"), px + move)
        h = max(o, c) + Decimal("8.0")
        lo = max(Decimal("50.0"), min(o, c) - Decimal("6.0"))
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=t0 + timedelta(days=i),
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=Decimal("5000"),
            )
        )
        px = c
    return candles


def test_duplicating_ticker_3x_does_not_inflate_daily_t_stat() -> None:
    """Duplicating the exact same ticker 3× inflates trade t-stat, NOT daily_t_stat."""
    entry_bars = {20, 30, 40, 50, 60}
    strat = _PeriodicLongStrategy(entry_bars)
    # Run 1-ticker vs 3× duplicated basket with small enough risk_per_trade_pct
    # so all 3 equity legs fit comfortably within shared 3M cash (no heat rejection).
    cfg_1 = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("3000000.00"),
        risk_per_trade_pct=Decimal("0.20"),
        max_concurrent_positions=3,
        max_portfolio_risk_pct=Decimal("3.00"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=5,
        base_slippage_pct=ZERO,
    )
    gate_cfg = GateConfig(base_spread_bps=Decimal("0.01"))
    base_eq = _synthetic_candles("DUPA", n=80)
    ctxs_eq_1 = {"DUPA": build_bar_contexts(base_eq)}
    ctxs_eq_3 = {
        "DUPA": build_bar_contexts(base_eq),
        "DUPB": build_bar_contexts([c.model_copy(update={"ticker": "DUPB"}) for c in base_eq]),
        "DUPC": build_bar_contexts([c.model_copy(update={"ticker": "DUPC"}) for c in base_eq]),
    }
    res_eq_1 = run_portfolio_replay(ctxs_eq_1, strat, cfg_1, use_gates=False, gate_config=gate_cfg)
    res_eq_3 = run_portfolio_replay(ctxs_eq_3, strat, cfg_1, use_gates=False, gate_config=gate_cfg)
    assert res_eq_1.trades_count == 5
    assert res_eq_3.trades_count == res_eq_1.trades_count * 3
    assert res_eq_3.rejected_portfolio_heat == 0
    assert res_eq_1.daily_t_stat is not None
    assert res_eq_3.daily_t_stat is not None
    # Trade-level t-stat inflates by ~sqrt(3) when trades are duplicated 3×.
    t_trade_1 = _compute_t_stat([t.pnl_r for t in res_eq_1.trades])
    t_trade_3 = _compute_t_stat([t.pnl_r for t in res_eq_3.trades])
    assert t_trade_1 is not None and t_trade_3 is not None
    assert t_trade_3 > t_trade_1 * Decimal("1.5")
    # Daily portfolio t-stat MUST NOT inflate! (Allow tiny lot-rounding / compounding drift.)
    assert abs(res_eq_3.daily_t_stat - res_eq_1.daily_t_stat) < Decimal("0.15")
    assert res_eq_3.concurrent_overlap_pct == Decimal("100.00")
    # Exact accounting identity on the shared account (0.00 kopeck drift).
    assert res_eq_3.final_equity_rub == q2(res_eq_3.initial_capital_rub + res_eq_3.net_pnl_rub)


def test_portfolio_heat_blocks_excess_concurrent_positions_and_risk() -> None:
    """Shared-equity replay rejects entries exceeding max_concurrent_positions / risk cap."""
    base = _synthetic_candles("DUPA", n=50)
    ctxs = {
        "DUPA": build_bar_contexts(base),
        "DUPB": build_bar_contexts([c.model_copy(update={"ticker": "DUPB"}) for c in base]),
        "DUPC": build_bar_contexts([c.model_copy(update={"ticker": "DUPC"}) for c in base]),
    }
    cfg = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("3000000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        max_concurrent_positions=1,
        max_portfolio_risk_pct=Decimal("2.00"),
        tp_atr_mult=Decimal("5.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=6,
        base_slippage_pct=ZERO,
    )
    res = run_portfolio_replay(
        ctxs,
        _PeriodicLongStrategy({20}),
        cfg,
        use_gates=False,
        gate_config=GateConfig(base_spread_bps=Decimal("0.01")),
    )
    assert res.trades_count == 1
    assert res.rejected_portfolio_heat == 2
    assert res.overlap_days == 0
    assert res.concurrent_overlap_pct == ZERO
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)


def test_directional_asymmetric_funding_preset() -> None:
    """Asymmetric preset charges LONG 5 bps/day and SHORT 0 bps/day on FORTS perpetuals."""
    assert FORTS_FUNDING_PRESETS["asymmetric"] == (Decimal("5.00"), Decimal("0.00"))
    spec = get_instrument_spec(
        "IMOEXF",
        long_funding_bps_override=Decimal("5.00"),
        short_funding_bps_override=Decimal("0.00"),
    )
    assert spec.effective_funding_bps_per_day("LONG") == Decimal("5.00")
    assert spec.effective_funding_bps_per_day("SHORT") == Decimal("0.00")

    d0 = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    ctxs = [
        _make_ctx(0, d0, "IMOEXF", Timeframe.D1, "3000", "3010", "2990", "3000", atr="20"),
        _make_ctx(
            1,
            d0 + timedelta(days=1),
            "IMOEXF",
            Timeframe.D1,
            "3000",
            "3010",
            "2990",
            "3000",
            atr="20",
        ),
        _make_ctx(
            2,
            d0 + timedelta(days=2),
            "IMOEXF",
            Timeframe.D1,
            "3000",
            "3010",
            "2990",
            "3000",
            atr="20",
        ),
    ]
    cfg = ReplayConfig(
        ticker="IMOEXF",
        timeframe=Timeframe.D1,
        funding_preset="asymmetric",
        base_slippage_pct=ZERO,
    )
    gates = GateConfig(base_spread_bps=Decimal("0.01"))
    res_long = run_strategy_replay(
        [], _OnceDirectionStrategy("LONG"), cfg, use_gates=False, gate_config=gates, contexts=ctxs
    )
    res_short = run_strategy_replay(
        [], _OnceDirectionStrategy("SHORT"), cfg, use_gates=False, gate_config=gates, contexts=ctxs
    )
    assert res_long.funding_debit_rub > ZERO
    assert res_long.funding_credit_rub == ZERO
    assert res_long.funding_rub == res_long.funding_debit_rub
    assert res_short.funding_debit_rub == ZERO
    assert res_short.funding_credit_rub == ZERO
    assert res_short.funding_rub == ZERO


def test_stress_2x_never_doubles_positive_carry() -> None:
    """Stress 2× doubles negative costs (fees, slippage, debit), NEVER positive carry credit."""
    d0 = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    ctxs = [
        _make_ctx(0, d0, "IMOEXF", Timeframe.D1, "3000", "3010", "2990", "3000", atr="20"),
        _make_ctx(
            1,
            d0 + timedelta(days=1),
            "IMOEXF",
            Timeframe.D1,
            "3000",
            "3010",
            "2990",
            "3000",
            atr="20",
        ),
        _make_ctx(
            2,
            d0 + timedelta(days=2),
            "IMOEXF",
            Timeframe.D1,
            "3000",
            "3010",
            "2990",
            "3000",
            atr="20",
        ),
    ]
    # Negative short_funding_bps_per_day = positive carry received by SHORT.
    cfg = ReplayConfig(
        ticker="IMOEXF",
        timeframe=Timeframe.D1,
        long_funding_bps_per_day=Decimal("5.00"),
        short_funding_bps_per_day=Decimal("-10.00"),
        base_slippage_pct=ZERO,
    )
    gates = GateConfig(base_spread_bps=Decimal("0.01"))
    res = run_strategy_replay(
        [], _OnceDirectionStrategy("SHORT"), cfg, use_gates=False, gate_config=gates, contexts=ctxs
    )
    assert res.trades_count == 1
    tr = res.trades[0]
    assert tr.funding_credit_rub > ZERO
    assert tr.funding_debit_rub == ZERO
    assert tr.funding_cost_rub == -tr.funding_credit_rub
    # Exact accounting identity holds with signed net funding.
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)
    assert res.net_pnl_rub == q2(
        res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub
    )
    # Stress 2× doubles fees + slippage + debit, keeps credit at 1×!
    expected_stress = q2(
        res.gross_pnl_rub
        - Decimal("2") * (res.fees_rub + res.slippage_rub + res.funding_debit_rub)
        + res.funding_credit_rub
    )
    assert res.stress_2x_net_pnl_rub == expected_stress
    assert stress_2x_trade_net(tr) == expected_stress
    # Verify carry was NOT doubled (strictly less than doubling credit).
    assert res.stress_2x_net_pnl_rub < q2(expected_stress + res.funding_credit_rub)


def test_avg_pairwise_corr_exact_decimal() -> None:
    same = {
        "A": {
            "2026-01-01": Decimal("0.01"),
            "2026-01-02": Decimal("-0.02"),
            "2026-01-03": Decimal("0.03"),
        },
        "B": {
            "2026-01-01": Decimal("0.02"),
            "2026-01-02": Decimal("-0.04"),
            "2026-01-03": Decimal("0.06"),
        },
    }
    assert compute_avg_pairwise_corr(same) == Decimal("1.0000")
    inv = {
        "A": {
            "2026-01-01": Decimal("0.01"),
            "2026-01-02": Decimal("-0.02"),
            "2026-01-03": Decimal("0.03"),
        },
        "B": {
            "2026-01-01": Decimal("-0.01"),
            "2026-01-02": Decimal("0.02"),
            "2026-01-03": Decimal("-0.03"),
        },
    }
    assert compute_avg_pairwise_corr(inv) == Decimal("-1.0000")
