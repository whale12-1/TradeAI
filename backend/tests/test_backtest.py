"""Tests for strict Decimal DuckDB Backtest Lab (domain + service)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from src.db.market_store import MarketStore
from src.domain.backtest import (
    BacktestRequest,
    list_strategies,
    run_backtest,
)
from src.domain.models import Candle, Timeframe, compute_commission, q2, q4
from src.services.backtest import BacktestService


def _make_candle(
    day_idx: int,
    open_: str | Decimal,
    high: str | Decimal,
    low: str | Decimal,
    close: str | Decimal,
    volume: str | Decimal = "100000",
    *,
    ticker: str = "SBER",
    start_date: datetime | None = None,
) -> Candle:
    base = start_date or datetime(2024, 1, 1, 10, 0, tzinfo=UTC)
    return Candle(
        ticker=ticker,
        timeframe=Timeframe.D1,
        ts=base + timedelta(days=day_idx),
        open=Decimal(str(open_)),
        high=Decimal(str(high)),
        low=Decimal(str(low)),
        close=Decimal(str(close)),
        volume=Decimal(str(volume)),
    )


def _series_from_closes(
    closes: Sequence[str | Decimal],
    *,
    volumes: Sequence[str | Decimal] | None = None,
    ticker: str = "SBER",
    start_date: datetime | None = None,
) -> list[Candle]:
    candles: list[Candle] = []
    for idx, raw_close in enumerate(closes):
        close = Decimal(str(raw_close))
        op = Decimal(str(closes[idx - 1])) if idx > 0 else close
        high = max(op, close) + Decimal("0.50")
        low = min(op, close) - Decimal("0.50")
        vol = volumes[idx] if volumes is not None else "100000"
        candles.append(
            _make_candle(
                idx,
                op,
                high,
                low,
                close,
                vol,
                ticker=ticker,
                start_date=start_date,
            )
        )
    return candles


def test_list_strategies_returns_all_four_declarative_strategies() -> None:
    strategies = list_strategies()
    ids = [s.id for s in strategies]
    assert ids == [
        "ema_cross",
        "rsi_pullback",
        "volume_breakout",
        "bollinger_mean_reversion",
        "vwap_reversion",
        "orb_breakout",
        "rvol_momentum",
    ]
    for s in strategies:
        assert s.name
        assert s.description_ru
        assert isinstance(s.default_params, dict)


def test_backtest_request_rejects_float_and_invalid_period() -> None:
    with pytest.raises(ValidationError):
        BacktestRequest(
            ticker="SBER",
            strategy="ema_cross",
            initial_capital_rub=1000000.0,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        BacktestRequest(
            ticker="SBER",
            strategy="ema_cross",
            period_years=4,
        )
    with pytest.raises(ValidationError):
        BacktestRequest(
            ticker="SBER",
            strategy="ema_cross",
            skip_high_vol_stress=True,
            stop_loss_pct=Decimal("100"),
        )


def test_decimal_exact_commission_slippage_and_lot_rounding() -> None:
    # Build a flat warmup, sharp drop to trigger RSI<=35 on bar 14, then sharp rally.
    closes: list[str] = ["100.00"] * 10
    # 5 consecutive drops push RSI(14) cleanly below 35.
    closes.extend(["98.00", "95.00", "92.00", "89.00", "85.00"])
    # Next bars rally sharply to push RSI(14) above 65 and exit at next open.
    closes.extend(["90.00", "96.00", "103.00", "110.00", "118.00", "125.00", "126.00"])
    candles = _series_from_closes(closes)
    # Control exact opens for entry/exit bars.
    candles[15] = candles[15].model_copy(
        update={
            "open": Decimal("86.00"),
            "low": Decimal("85.50"),
            "high": Decimal("91.00"),
            "close": Decimal("90.00"),
        }
    )

    request = BacktestRequest(
        ticker="SBER",
        strategy="rsi_pullback",
        initial_capital_rub=Decimal("10000.00"),
        stop_loss_pct=None,
        take_profit_pct=None,
        commission_rate_pct=Decimal("0.05"),
        slippage_pct=Decimal("0.10"),
        risk_free_rate_pct=Decimal("0.00"),
        params={"rsi_period": 14, "buy_below": "35", "sell_above": "65"},
    )
    # lot_size=10 -> 1 lot costs ~860.86 + comm
    result = run_backtest(candles, request, lot_size=10)
    assert result.trades_count == 1
    trade = result.trades[0]

    expected_entry_fill = q4(Decimal("86.00") * Decimal("1.0010"))
    assert trade.entry_price == Decimal("86.086")
    assert trade.lots == 11
    assert trade.quantity == 110

    expected_entry_notional = q2(expected_entry_fill * Decimal("110"))
    expected_entry_comm = compute_commission(expected_entry_notional, Decimal("0.05"))
    # Ensure 12 lots would exceed cash.
    over_notional = q2(expected_entry_fill * Decimal("120"))
    assert over_notional + compute_commission(over_notional, Decimal("0.05")) > Decimal("10000.00")

    expected_exit_notional = q2(trade.exit_price * Decimal("110"))
    expected_exit_comm = compute_commission(expected_exit_notional, Decimal("0.05"))
    expected_total_comm = q2(expected_entry_comm + expected_exit_comm)
    expected_pnl = q2((expected_exit_notional - expected_entry_notional) - expected_total_comm)

    assert trade.commission_rub == expected_total_comm
    assert trade.pnl_rub == expected_pnl
    assert result.final_equity_rub == q2(result.initial_capital_rub + expected_pnl)
    # Zero losing trades -> profit_factor is None, win_rate_pct is 100.00
    assert result.win_rate_pct == Decimal("100.00")
    assert result.profit_factor is None

    # JSON serialization uses plain decimal strings (no floats).
    dumped = result.model_dump(mode="json")
    assert isinstance(dumped["final_equity_rub"], str)
    assert isinstance(dumped["trades"][0]["pnl_rub"], str)
    assert isinstance(dumped["equity_curve"][0]["equity_rub"], str)


def test_zero_look_ahead_future_mutations_do_not_change_past_trades() -> None:
    closes = ["100.00"] * 10
    # Drop -> entry -> rally -> exit (around bar 20)
    closes.extend(["96.00", "92.00", "88.00", "84.00", "80.00"])
    closes.extend(["88.00", "96.00", "104.00", "112.00", "120.00", "128.00"])
    # Future bars after k=22
    closes.extend(["129.00", "130.00", "131.00", "132.00", "133.00", "134.00"])

    base_candles = _series_from_closes(closes)
    cutoff_idx = 22
    cutoff_date = base_candles[cutoff_idx].ts.date().isoformat()

    mutated_candles = list(base_candles)
    for idx in range(cutoff_idx + 1, len(mutated_candles)):
        mutated_candles[idx] = _make_candle(
            idx,
            "10.00",
            "500.00",
            "1.00",
            "450.00" if idx % 2 == 0 else "5.00",
            volume="9999999",
        )

    request = BacktestRequest(
        ticker="SBER",
        strategy="rsi_pullback",
        initial_capital_rub=Decimal("100000.00"),
        stop_loss_pct=Decimal("5.00"),
        take_profit_pct=Decimal("10.00"),
        params={"rsi_period": 14, "buy_below": "35", "sell_above": "65"},
    )
    res_base = run_backtest(base_candles, request, lot_size=1)
    res_mutated = run_backtest(mutated_candles, request, lot_size=1)

    base_completed = [
        t
        for t in res_base.trades
        if t.exit_date <= cutoff_date and t.exit_reason != "end_of_period"
    ]
    mut_completed = [
        t
        for t in res_mutated.trades
        if t.exit_date <= cutoff_date and t.exit_reason != "end_of_period"
    ]
    assert len(base_completed) >= 1
    assert base_completed == mut_completed
    assert res_base.equity_curve[: cutoff_idx + 1] == res_mutated.equity_curve[: cutoff_idx + 1]


def test_conservative_stop_loss_triggers_before_take_profit_and_gap_down() -> None:
    # Trigger RSI oversold signal at bar 14 close.
    closes = ["100.00"] * 10 + ["96.00", "92.00", "88.00", "84.00", "80.00"]
    candles = _series_from_closes(closes)
    # Bar 15: open 100, touches BOTH SL (95) and TP (110) on the same bar!
    candles.append(_make_candle(15, "100.00", "115.00", "90.00", "105.00"))
    candles.append(_make_candle(16, "105.00", "106.00", "104.00", "105.00"))

    request = BacktestRequest(
        ticker="SBER",
        strategy="rsi_pullback",
        initial_capital_rub=Decimal("100000.00"),
        stop_loss_pct=Decimal("5.00"),
        take_profit_pct=Decimal("10.00"),
        commission_rate_pct=Decimal("0.00"),
        slippage_pct=Decimal("0.00"),
        params={"rsi_period": 14, "buy_below": "35", "sell_above": "65"},
    )
    res_both = run_backtest(candles, request, lot_size=1)
    assert res_both.trades_count == 1
    assert res_both.trades[0].exit_reason == "stop_loss"
    assert res_both.trades[0].exit_price == Decimal("95.00")

    # Now test gap-down below SL on bar 16 (entry at bar 15 open=100, no hit on bar 15).
    candles_gap = _series_from_closes(closes)
    candles_gap.append(_make_candle(15, "100.00", "102.00", "98.00", "101.00"))
    candles_gap.append(_make_candle(16, "88.00", "96.00", "85.00", "90.00"))

    res_gap = run_backtest(candles_gap, request, lot_size=1)
    assert res_gap.trades_count == 1
    assert res_gap.trades[0].exit_reason == "stop_loss"
    # Gap-down fills at worse bar open (88.00), not SL (95.00).
    assert res_gap.trades[0].exit_price == Decimal("88.00")


def test_ml_filter_skips_entries_on_stress_dates_and_allows_exits() -> None:
    closes = ["100.00"] * 10 + ["96.00", "92.00", "88.00", "84.00", "80.00"]
    closes += ["88.00", "96.00", "104.00", "112.00", "120.00", "128.00"]
    candles = _series_from_closes(closes)
    # Signal bars when RSI <= 35 are 14 and 15; marking them as stress blocks entry completely.
    stress_days_single = {candles[14].ts.date().isoformat()}
    stress_days_all = {candles[14].ts.date().isoformat(), candles[15].ts.date().isoformat()}

    req_no_filter = BacktestRequest(
        ticker="SBER",
        strategy="rsi_pullback",
        skip_high_vol_stress=False,
        stop_loss_pct=None,
        take_profit_pct=None,
        params={"rsi_period": 14, "buy_below": "35", "sell_above": "65"},
    )
    req_filtered = req_no_filter.model_copy(update={"skip_high_vol_stress": True})

    res_no_filter = run_backtest(candles, req_no_filter, stress_dates=stress_days_all)
    res_delayed = run_backtest(candles, req_filtered, stress_dates=stress_days_single)
    res_filtered = run_backtest(candles, req_filtered, stress_dates=stress_days_all)

    assert res_no_filter.trades_count == 1
    assert res_no_filter.stress_bars_skipped == 0
    assert res_no_filter.ml_filter_note_ru is None

    # Blocking only bar 14 delays entry to the next non-stress oversold signal bar.
    assert res_delayed.stress_bars_skipped == 1
    assert res_delayed.trades_count == 1
    assert res_delayed.trades[0].entry_date > res_no_filter.trades[0].entry_date

    # Blocking all oversold signal bars prevents opening any position.
    assert res_filtered.trades_count == 0
    assert res_filtered.stress_bars_skipped == 2
    assert res_filtered.ml_filter_note_ru is not None
    assert "2" in res_filtered.ml_filter_note_ru

    # Now verify existing open position CAN still exit on a stress date.
    exit_stress_dates = {c.ts.date().isoformat() for c in candles[16:]}
    res_exit_allowed = run_backtest(candles, req_filtered, stress_dates=exit_stress_dates)
    assert res_exit_allowed.trades_count == 1
    assert res_exit_allowed.trades[0].exit_reason == "signal"


def test_all_four_strategies_run_without_error_and_produce_trades() -> None:
    # 1. ema_cross: downtrend then uptrend then downtrend
    ema_closes = [str(Decimal("120") - Decimal(i) * Decimal("0.5")) for i in range(60)]
    ema_closes += [str(Decimal("90") + Decimal(i) * Decimal("1.5")) for i in range(50)]
    ema_closes += [str(Decimal("165") - Decimal(i) * Decimal("1.8")) for i in range(50)]
    ema_candles = _series_from_closes(ema_closes)
    res_ema = run_backtest(
        ema_candles,
        BacktestRequest(
            ticker="LKOH", strategy="ema_cross", stop_loss_pct=None, take_profit_pct=None
        ),
    )
    assert res_ema.trades_count >= 1
    assert res_ema.strategy == "ema_cross"

    # 2. rsi_pullback
    rsi_closes = ["100"] * 15 + ["95", "90", "85", "80", "85", "95", "105", "115", "125"]
    res_rsi = run_backtest(
        _series_from_closes(rsi_closes),
        BacktestRequest(
            ticker="YDEX", strategy="rsi_pullback", stop_loss_pct=None, take_profit_pct=None
        ),
    )
    assert res_rsi.trades_count >= 1
    assert res_rsi.strategy == "rsi_pullback"

    # 3. volume_breakout
    vb_closes = ["100"] * 22 + ["105", "106", "107", "90", "85"]
    vb_vols = ["1000"] * 22 + ["3000", "1000", "1000", "1000", "1000"]
    res_vb = run_backtest(
        _series_from_closes(vb_closes, volumes=vb_vols),
        BacktestRequest(
            ticker="GAZP",
            strategy="volume_breakout",
            stop_loss_pct=None,
            take_profit_pct=None,
            params={"lookback": 20, "volume_mult": "1.5", "exit_lookback": 5},
        ),
    )
    assert res_vb.trades_count >= 1
    assert res_vb.strategy == "volume_breakout"

    # 4. bollinger_mean_reversion
    bb_closes = [str(Decimal("100") + Decimal(i % 2)) for i in range(22)]
    bb_closes += ["80", "101", "102"]
    res_bb = run_backtest(
        _series_from_closes(bb_closes),
        BacktestRequest(
            ticker="SBER",
            strategy="bollinger_mean_reversion",
            stop_loss_pct=None,
            take_profit_pct=None,
            params={"period": 20, "std_mult": "2.0"},
        ),
    )
    assert res_bb.trades_count >= 1
    assert res_bb.strategy == "bollinger_mean_reversion"


def test_edge_cases_empty_short_tiny_capital_and_end_of_period() -> None:
    req = BacktestRequest(ticker="SBER", strategy="ema_cross")

    # Empty candles
    empty_res = run_backtest([], req)
    assert empty_res.bars_count == 0
    assert empty_res.trades_count == 0
    assert empty_res.win_rate_pct is None
    assert empty_res.profit_factor is None
    assert empty_res.cagr_pct is None
    assert empty_res.sharpe_ratio is None

    # Too few candles
    short_res = run_backtest(_series_from_closes(["100", "101", "102"]), req)
    assert short_res.bars_count == 3
    assert short_res.trades_count == 0
    assert short_res.profit_factor is None
    assert short_res.win_rate_pct is None

    # Capital too small for 1 lot
    bb_closes = [str(Decimal("100") + Decimal(i % 2)) for i in range(22)] + ["80", "102"]
    tiny_req = BacktestRequest(
        ticker="SBER",
        strategy="bollinger_mean_reversion",
        initial_capital_rub=Decimal("50.00"),
    )
    tiny_res = run_backtest(_series_from_closes(bb_closes), tiny_req, lot_size=10)
    assert tiny_res.trades_count == 0
    assert tiny_res.final_equity_rub == Decimal("50.00")

    # End-of-period forced close
    open_closes = ["100"] * 15 + ["95", "90", "85", "80", "82"]
    eop_res = run_backtest(
        _series_from_closes(open_closes),
        BacktestRequest(
            ticker="SBER",
            strategy="rsi_pullback",
            stop_loss_pct=None,
            take_profit_pct=None,
        ),
    )
    assert eop_res.trades_count == 1
    assert eop_res.trades[0].exit_reason == "end_of_period"


def test_backtest_service_warmup_lot_size_and_ml_service(tmp_path: Path) -> None:
    store = MarketStore(market_dir=tmp_path)
    # 500 daily candles ending 2026-12-19 (> 1 year).
    start = datetime(2025, 8, 1, 10, 0, tzinfo=UTC)
    closes = [str(Decimal("250") + Decimal(i % 20 - 10) * Decimal("2")) for i in range(500)]
    candles = _series_from_closes(closes, ticker="SBER", start_date=start)
    store.upsert_candles(Timeframe.D1, candles)

    captured_tickers: list[str] = []

    class _FakeMlService:
        def get_stress_dates(self, ticker: str) -> set[str]:
            captured_tickers.append(ticker)
            return {candles[400].ts.date().isoformat()}

    service = BacktestService(market_store=store, ml_service=_FakeMlService())
    assert len(service.list_strategies()) == 7

    req = BacktestRequest(
        ticker="sber",
        strategy="ema_cross",
        period_years=1,
        skip_high_vol_stress=True,
        params={"fast_period": 10, "slow_period": 25},
    )
    res: Any = service.run(req)
    assert res.ticker == "SBER"
    assert res.bars_count <= 366
    assert res.start_date >= "2025-12-13"
    assert res.end_date == candles[-1].ts.date().isoformat()
    assert captured_tickers == ["SBER"]
    # SBER lot_size in DEFAULT_TICKER_META is 10.
    for trade in res.trades:
        assert trade.quantity == trade.lots * 10
