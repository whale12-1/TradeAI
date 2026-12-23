"""Stage 21A-1 backend contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from src.db.market_store import MarketStore
from src.domain.models import Candle, Timeframe


def _candle(ticker: str, timeframe: Timeframe, ts: datetime, value: str, volume: str) -> Candle:
    close = Decimal(value)
    return Candle(
        ticker=ticker,
        timeframe=timeframe,
        ts=ts,
        open=close - Decimal("1"),
        high=close + Decimal("2"),
        low=close - Decimal("2"),
        close=close,
        volume=Decimal(volume),
    )


def test_market_store_weekly_resampling_uses_monday_msk_and_invalidates_cache(
    tmp_path: Path,
) -> None:
    store = MarketStore(tmp_path / "market")
    # Sunday 23:30 MSK belongs to the previous week; Monday 10:00 MSK starts the next one.
    rows = [
        _candle("SBER", Timeframe.D1, datetime(2026, 12, 20, 20, 30, tzinfo=UTC), "100", "10"),
        _candle("SBER", Timeframe.D1, datetime(2026, 12, 21, 7, 0, tzinfo=UTC), "110", "20"),
        _candle("SBER", Timeframe.D1, datetime(2026, 12, 22, 7, 0, tzinfo=UTC), "120", "30"),
    ]
    store.upsert_candles(Timeframe.D1, rows)

    weekly = store.get_candles("SBER", Timeframe.W1, limit=10)
    assert [bar.ts for bar in weekly] == [
        datetime(2026, 12, 13, 21, 0, tzinfo=UTC),
        datetime(2026, 12, 20, 21, 0, tzinfo=UTC),
    ]
    assert weekly[1].open == Decimal("109.0000")
    assert weekly[1].high == Decimal("122.0000")
    assert weekly[1].low == Decimal("108.0000")
    assert weekly[1].close == Decimal("120.0000")
    assert weekly[1].volume == Decimal("50.0000")

    store.upsert_candles(
        Timeframe.D1,
        [_candle("SBER", Timeframe.D1, datetime(2026, 12, 23, 7, 0, tzinfo=UTC), "130", "40")],
    )
    refreshed = store.get_candles("SBER", Timeframe.W1, limit=10)
    assert refreshed[-1].close == Decimal("130.0000")
    assert refreshed[-1].volume == Decimal("90.0000")


def test_market_store_4h_resampling_contract_is_unchanged(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    start = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)  # 09:00 MSK
    rows = [
        _candle("SBER", Timeframe.H1, start + timedelta(hours=i), str(100 + i), str(i + 1))
        for i in range(5)
    ]
    store.upsert_candles(Timeframe.H1, rows)
    bars = store.get_candles("SBER", Timeframe.H4, limit=10)
    assert [bar.ts for bar in bars] == [
        datetime(2026, 12, 21, 5, 0, tzinfo=UTC),
        datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
    ]
    assert bars[0].volume == Decimal("6.0000")
    assert bars[1].volume == Decimal("9.0000")
