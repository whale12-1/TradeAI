"""Block 2 & 3.1 tests: OUTLIER_DEPENDENT, FOLD_UNSTABLE, STAT_INSIGNIFICANT, ISOLATED_PEAK."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from src.bots.search import (
    DEFAULT_D1_TIME_EXIT_OPTIONS,
    DEFAULT_H4_TIME_EXIT_OPTIONS,
    BotSearchRequest,
    CandidateParams,
    CandidateResult,
    SearchFilterConfig,
    _apply_post_search_stat_checks,
    _compute_deflated_t_stat,
    _compute_t_stat,
    build_candidate_grid,
    run_portfolio_search,
)
from src.domain.models import ZERO, Candle, Timeframe


def test_t_stat_and_deflated_t_stat_pure_decimal() -> None:
    r_values = [Decimal("1.5"), Decimal("0.8"), Decimal("1.2"), Decimal("-0.5"), Decimal("1.0")]
    t = _compute_t_stat(r_values)
    assert t is not None
    assert isinstance(t, Decimal)
    assert t > Decimal("2.0")

    dsr_1 = _compute_deflated_t_stat(t, 1)
    dsr_50 = _compute_deflated_t_stat(t, 50)
    assert dsr_1 == t
    assert dsr_50 is not None
    assert isinstance(dsr_50, Decimal)
    assert dsr_50 < t


def test_isolated_peak_blocks_promotion_when_neighbors_lose() -> None:
    """A lone profitable grid point surrounded by losing neighbors must be flagged ISOLATED_PEAK."""
    candidates: list[CandidateResult] = []
    for tp in (Decimal("3.0"), Decimal("4.5"), Decimal("6.0")):
        for sl in (Decimal("1.5"), Decimal("2.0")):
            for te in (12, 24):
                is_peak = tp == Decimal("4.5") and sl == Decimal("1.5") and te == 12
                candidates.append(
                    CandidateResult(
                        candidate_id=f"c_{tp}_{sl}_{te}",
                        ticker="SBER",
                        timeframe=Timeframe.H4,
                        params=CandidateParams(
                            strategy_id="donchian_breakout",
                            tp_atr_mult=tp,
                            sl_atr_mult=sl,
                            time_exit_bars=te,
                        ),
                        verdict="PROMOTED_SHADOW" if is_peak else "REJECTED_OVERFIT",
                        verdict_reason_ru="ok" if is_peak else "loss",
                        oos_trades=30,
                        oos_net_pnl_rub=Decimal("50000.00") if is_peak else Decimal("-10000.00"),
                        oos_t_stat=Decimal("2.5000") if is_peak else Decimal("-1.0000"),
                        passes_filters=is_peak,
                        filter_reasons=[] if is_peak else ["OOS_GROSS_NOT_POSITIVE: loss"],
                    )
                )

    _apply_post_search_stat_checks(
        candidates,
        n_trials=len(candidates),
        filters=SearchFilterConfig(require_stat_guards=True),
    )
    peak = next(c for c in candidates if c.candidate_id == "c_4.5_1.5_12")
    assert peak.neighborhood_total == 4
    assert peak.neighborhood_positive == 0
    assert peak.neighborhood_positive_pct == Decimal("0.00")
    assert peak.isolated_peak is True
    assert peak.verdict == "CANDIDATE_WATCH"
    assert peak.passes_filters is False
    assert any(r.startswith("ISOLATED_PEAK:") for r in peak.filter_reasons)
    assert peak.n_trials_adjusted == len(candidates)
    assert peak.oos_deflated_t_stat is not None
    assert peak.oos_deflated_t_stat < peak.oos_t_stat  # type: ignore[operator]


def test_timeframe_specific_time_exit_grids() -> None:
    req = BotSearchRequest(
        tickers=["SBER"],
        timeframes=[Timeframe.H4, Timeframe.D1],
        strategies=["donchian_breakout"],
    )
    grid = build_candidate_grid(req)
    h4_tes = sorted({g.params.time_exit_bars for g in grid if g.timeframe == Timeframe.H4})
    d1_tes = sorted({g.params.time_exit_bars for g in grid if g.timeframe == Timeframe.D1})
    assert tuple(h4_tes) == DEFAULT_H4_TIME_EXIT_OPTIONS
    assert tuple(d1_tes) == DEFAULT_D1_TIME_EXIT_OPTIONS


def _synthetic_trending_series(ticker: str, n_bars: int = 360) -> list[Candle]:
    t0 = datetime(2025, 1, 6, 7, 0, tzinfo=UTC)
    candles: list[Candle] = []
    px = Decimal("100.00")
    for i in range(n_bars):
        # Periodic pullback + upward trend so swing strategies generate trades across folds.
        cycle = i % 15
        delta = Decimal("-0.80") if cycle in (4, 5) else Decimal("0.45")
        o = px
        c = max(Decimal("10.00"), px + delta)
        h = max(o, c) + Decimal("0.90")
        lo = max(Decimal("1.00"), min(o, c) - Decimal("0.80"))
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=t0 + timedelta(days=i),
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=Decimal("5000") + Decimal((i % 7) * 500),
            )
        )
        px = c
    return candles


def test_portfolio_search_aggregates_basket_metrics() -> None:
    data = {
        "SBER": _synthetic_trending_series("SBER", 360),
        "LKOH": _synthetic_trending_series("LKOH", 360),
    }
    req = BotSearchRequest(
        tickers=["SBER", "LKOH"],
        timeframes=[Timeframe.D1],
        strategies=["regime_swing_pullback"],
        tp_atr_options=[Decimal("3.0"), Decimal("4.5")],
        sl_atr_options=[Decimal("1.5")],
        time_exit_options=[10, 20],
        folds=2,
        min_train_bars=60,
        min_test_bars=40,
        preset="watch_discovery",
    )
    report = run_portfolio_search(
        req,
        candle_provider=lambda ticker, _tf, _bars: data[ticker],
    )
    assert report.trials_evaluated == 4
    assert len(report.candidates) == 4
    top = report.candidates[0]
    assert top.total_tickers == 2
    assert len(top.per_ticker) == 2
    assert top.portfolio_max_dd_pct >= ZERO
    assert top.oos_net_pnl_rub == (
        top.oos_gross_pnl_rub - top.oos_fees_rub - top.oos_slippage_rub - top.oos_funding_rub
    )
    assert top.neighborhood_total >= 2
