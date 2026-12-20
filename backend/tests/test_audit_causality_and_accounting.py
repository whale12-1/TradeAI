"""Block 1 audit tests: prefix-invariance causality, edge cases, TQBR shorts, limits, Stress 2x."""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from src.bots.evaluator import GateConfig, ReplayConfig, run_strategy_replay
from src.bots.strategies import (
    STRATEGIES,
    BarContext,
    BotStrategy,
    Signal,
    build_bar_contexts,
)
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Candle, Timeframe, q2


class _ShortSignalStrategy(BotStrategy):
    id = "test_short_only"
    name_ru = "Test Short"
    description_ru = "Emits SHORT on configured bar indices."

    def __init__(self, bars: set[int]) -> None:
        self._bars = bars

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx in self._bars:
            return Signal(direction="SHORT", reason="test short")
        return None


class _LongSignalStrategy(BotStrategy):
    id = "test_long_only"
    name_ru = "Test Long"
    description_ru = "Emits LONG on configured bar indices."

    def __init__(self, bars: set[int]) -> None:
        self._bars = bars

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx in self._bars:
            return Signal(direction="LONG", reason="test long")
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
    vol: str = "1000",
) -> BarContext:
    bar = Candle(
        ticker=ticker,
        timeframe=timeframe,
        ts=ts,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=Decimal(vol),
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


def _synthetic_multi_session_1h(days: int = 8) -> list[Candle]:
    """Generate 1h candles spanning morning (07:00 MSK), main (09:00-18:00 MSK), evening (19-22)."""
    candles: list[Candle] = []
    base = datetime(2026, 11, 2, 4, 0, tzinfo=UTC)  # 07:00 MSK Monday
    px = Decimal("280.00")
    step_idx = 0
    for d in range(days):
        day_start = base + timedelta(days=d)
        for hour_offset in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 13, 14):
            ts = day_start + timedelta(hours=hour_offset)
            delta = Decimal(((step_idx * 7) % 11) - 5) * Decimal("0.40")
            o = px
            c = max(Decimal("10.00"), px + delta)
            h = max(o, c) + Decimal("1.10")
            lo = max(Decimal("1.00"), min(o, c) - Decimal("0.90"))
            vol = Decimal("1000") + Decimal((step_idx * 37) % 1500)
            candles.append(
                Candle(
                    ticker="SBER",
                    timeframe=Timeframe.H1,
                    ts=ts,
                    open=o,
                    high=h,
                    low=lo,
                    close=c,
                    volume=vol,
                )
            )
            px = c
            step_idx += 1
    return candles


def _assert_no_floats(obj: object, path: str = "root") -> None:
    assert not isinstance(obj, float), f"Float leak detected at {path}: {obj!r}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_floats(v, f"{path}[{k!r}]")
    elif isinstance(obj, list | tuple):
        for i, v in enumerate(obj):
            _assert_no_floats(v, f"{path}[{i}]")
    elif hasattr(obj, "__dataclass_fields__"):
        for f in fields(obj):  # type: ignore[arg-type]
            _assert_no_floats(getattr(obj, f.name), f"{path}.{f.name}")


@pytest.mark.parametrize("timeframe", [Timeframe.H1, Timeframe.H4, Timeframe.D1])
def test_prefix_invariance_all_seven_strategies(timeframe: Timeframe) -> None:
    """BarContext[i] and strategy.on_bar(ctx[i]) must be identical for bars[:i+1] vs bars[:N]."""
    raw = _synthetic_multi_session_1h(days=6)
    candles = [c.model_copy(update={"timeframe": timeframe}) for c in raw]
    full_ctxs = build_bar_contexts(candles)
    assert len(full_ctxs) == len(candles)

    for i in range(len(candles)):
        pref_ctx = build_bar_contexts(candles[: i + 1])[-1]
        assert pref_ctx == full_ctxs[i], f"Causality breach at bar {i} ({timeframe.value})"
        _assert_no_floats(pref_ctx, f"ctx[{i}]")
        for strategy in STRATEGIES:
            sig_pref = strategy.on_bar(pref_ctx)
            sig_full = strategy.on_bar(full_ctxs[i])
            assert sig_pref == sig_full, (
                f"Signal look-ahead in {strategy.id} at bar {i} ({timeframe.value})"
            )


def test_market_store_4h_resampler_prefix_invariance(tmp_path: Path) -> None:
    """Completed 4h buckets from 1h prefix must match completed buckets from full 1h stream."""
    candles_1h = _synthetic_multi_session_1h(days=4)
    full_store = MarketStore(tmp_path / "full")
    full_store.upsert_candles(Timeframe.H1, candles_1h)
    full_4h = full_store.get_candles("SBER", Timeframe.H4, limit=1000)
    assert len(full_4h) >= 4

    # Check prefix at end of day 2 (completed buckets strictly before last partial bucket).
    cutoff = len(candles_1h) // 2
    pref_store = MarketStore(tmp_path / "pref")
    pref_store.upsert_candles(Timeframe.H1, candles_1h[:cutoff])
    pref_4h = pref_store.get_candles("SBER", Timeframe.H4, limit=1000)

    # All strictly completed buckets (excluding the potentially still-forming last bucket)
    # must have identical OHLCV and timestamps.
    assert len(pref_4h) >= 2
    for b_pref, b_full in zip(pref_4h[:-1], full_4h[: len(pref_4h) - 1], strict=True):
        assert b_pref.ts == b_full.ts
        assert b_pref.open == b_full.open
        assert b_pref.high == b_full.high
        assert b_pref.low == b_full.low
        assert b_pref.close == b_full.close
        assert b_pref.volume == b_full.volume
        # Bucket timestamp is bucket open; next 4h bucket starts strictly after all 1h bars inside.
        assert b_full.ts < full_4h[full_4h.index(b_full) + 1].ts


def test_all_strategies_handle_edge_cases_without_float_or_crash() -> None:
    """Flat ATR==0 / std==0, zero volume, and >5% dividend gap must never crash or leak float."""
    t0 = datetime(2026, 11, 2, 7, 0, tzinfo=UTC)
    # 1. Flat prices (ATR == 0, std == 0) + zero volume.
    flat = [
        Candle(
            ticker="SBER",
            timeframe=Timeframe.H4,
            ts=t0 + timedelta(hours=4 * i),
            open=Decimal("100.00"),
            high=Decimal("100.00"),
            low=Decimal("100.00"),
            close=Decimal("100.00"),
            volume=ZERO,
        )
        for i in range(60)
    ]
    flat_ctxs = build_bar_contexts(flat)
    for ctx in flat_ctxs:
        _assert_no_floats(ctx)
        for strategy in STRATEGIES:
            sig = strategy.on_bar(ctx)
            assert sig is None or sig.direction in ("LONG", "SHORT")

    # 2. >5% dividend gap (-8% overnight drop).
    gapped = list(flat)
    for i in range(30, 60):
        gapped[i] = gapped[i].model_copy(
            update={
                "open": Decimal("92.00"),
                "high": Decimal("93.00"),
                "low": Decimal("91.00"),
                "close": Decimal("92.50"),
                "volume": Decimal("5000"),
            }
        )
    gap_ctxs = build_bar_contexts(gapped)
    for ctx in gap_ctxs:
        _assert_no_floats(ctx)
        for strategy in STRATEGIES:
            strategy.on_bar(ctx)


def test_tqbr_equity_blocks_shorts_by_default_and_charges_borrow_when_enabled() -> None:
    """TQBR equities default to long_only; enabling allow_short charges short_borrow_bps_per_day."""
    fri = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)  # Friday
    mon = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)  # Monday (+3 calendar days)
    tue = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    ctxs = [
        _make_ctx(0, fri, "SBER", Timeframe.D1, "300.00", "302.00", "298.00", "300.00", atr="3.00"),
        _make_ctx(1, mon, "SBER", Timeframe.D1, "300.00", "301.00", "296.00", "297.00", atr="3.00"),
        _make_ctx(2, tue, "SBER", Timeframe.D1, "297.00", "298.00", "290.00", "291.00", atr="3.00"),
    ]
    # Default SBER: short_allowed=False -> SHORT blocked.
    cfg_default = ReplayConfig(ticker="SBER", timeframe=Timeframe.D1, base_slippage_pct=ZERO)
    res_default = run_strategy_replay(
        [], _ShortSignalStrategy({0}), cfg_default, use_gates=False, contexts=ctxs
    )
    assert res_default.trades_count == 0
    assert res_default.blocked_by_risk_or_cooldown == 1

    # Explicit allow_short=True: SHORT opens and pays 10 bps/day short borrow on Mon->Tue rollover.
    cfg_short = ReplayConfig(
        ticker="SBER",
        timeframe=Timeframe.D1,
        allow_short=True,
        short_borrow_bps_per_day=Decimal("10.00"),
        base_slippage_pct=ZERO,
    )
    res_short = run_strategy_replay(
        [],
        _ShortSignalStrategy({0}),
        cfg_short,
        use_gates=False,
        gate_config=GateConfig(base_spread_bps=Decimal("0.01")),
        contexts=ctxs,
    )
    assert res_short.trades_count == 1
    assert res_short.trades[0].direction == "SHORT"
    assert res_short.funding_rub > ZERO
    # Exact Stress 2x identity includes fees + slippage + funding/borrow.
    assert res_short.stress_2x_net_pnl_rub == q2(
        res_short.gross_pnl_rub
        - Decimal("2") * (res_short.fees_rub + res_short.slippage_rub + res_short.funding_rub)
    )


def test_limit_pullback_ttl_gap_and_no_optimistic_same_bar_tp() -> None:
    """Verify TTL expiry, multi-bar fill, gap-through open fill, and no optimistic same-bar TP."""
    t0 = datetime(2026, 12, 16, 7, 0, tzinfo=UTC)
    # Signal at bar 0 close=100.00, limit_offset_atr=0 -> limit=100.00, price_step=0.01.
    # Bar 1: stays above 100.00 (no fill).
    # Bar 2: crosses to 99.99 AND spikes to 105.00 (above TP=102).
    # With TTL=2: fills on bar 2 at 100.00, must NOT trigger optimistic same-bar TP=102 on bar 2.
    ctxs = [
        _make_ctx(0, t0, "SBER", Timeframe.H1, "99.50", "100.50", "99.00", "100.00", atr="1.00"),
        _make_ctx(
            1,
            t0 + timedelta(hours=1),
            "SBER",
            Timeframe.H1,
            "100.50",
            "101.00",
            "100.10",
            "100.80",
            atr="1.00",
        ),
        _make_ctx(
            2,
            t0 + timedelta(hours=2),
            "SBER",
            Timeframe.H1,
            "100.40",
            "105.00",
            "99.99",
            "101.00",
            atr="1.00",
        ),
        _make_ctx(
            3,
            t0 + timedelta(hours=3),
            "SBER",
            Timeframe.H1,
            "101.00",
            "102.50",
            "100.50",
            "102.20",
            atr="1.00",
        ),
    ]
    cfg = ReplayConfig(
        ticker="SBER",
        timeframe=Timeframe.H1,
        execution_mode="limit_pullback",
        limit_offset_atr=ZERO,
        limit_ttl_bars=2,
        tp_atr_mult=Decimal("2.0"),
        sl_atr_mult=Decimal("1.0"),
        time_exit_bars=5,
        base_slippage_pct=ZERO,
    )
    res = run_strategy_replay([], _LongSignalStrategy({0}), cfg, use_gates=False, contexts=ctxs)
    assert res.trades_count == 1
    trade = res.trades[0]
    assert trade.entry_price == Decimal("100.00")
    assert trade.exit_reason == "TP"
    # Exited on bar 3 (bars_held == 1), NOT optimistically on fill bar 2 (bars_held == 0).
    assert trade.bars_held == 1

    # Gap-through open below limit: must fill at bar.open (98.00), not fantasy limit (100.00).
    ctxs_gap = [
        _make_ctx(0, t0, "SBER", Timeframe.H1, "99.50", "100.50", "99.00", "100.00", atr="1.00"),
        _make_ctx(
            1,
            t0 + timedelta(hours=1),
            "SBER",
            Timeframe.H1,
            "98.00",
            "99.00",
            "97.50",
            "98.50",
            atr="1.00",
        ),
    ]
    res_gap = run_strategy_replay(
        [], _LongSignalStrategy({0}), cfg, use_gates=False, contexts=ctxs_gap
    )
    assert res_gap.trades_count == 1
    assert res_gap.trades[0].entry_price == Decimal("98.00")
