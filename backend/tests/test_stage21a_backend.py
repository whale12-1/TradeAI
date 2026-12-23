"""Stage 21A-1 backend contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.chart_indicators import ema, macd, rsi
from src.domain.microstructure import build_price_clusters, enrich_tape_prints
from src.domain.models import Candle, TapePrint, Timeframe
from src.market_data.moex import MoexIssClient
from src.services.chart import ChartService, IndicatorComputeRequest, IndicatorSpec
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffConflictError, OrderDiffService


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


def test_large_prints_and_clusters_are_decimal_and_deterministic() -> None:
    ts = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    tape = [
        TapePrint(ts=ts, price=Decimal("100.01"), lots=1, side="BUY", notional_rub=Decimal("100")),
        TapePrint(
            ts=ts + timedelta(seconds=1),
            price=Decimal("100.02"),
            lots=2,
            side="SELL",
            notional_rub=Decimal("200"),
        ),
        TapePrint(
            ts=ts + timedelta(seconds=2),
            price=Decimal("100.01"),
            lots=10,
            side="BUY",
            notional_rub=Decimal("1000000"),
        ),
        TapePrint(
            ts=ts + timedelta(seconds=3),
            price=Decimal("100.02"),
            lots=1,
            side="SELL",
            notional_rub=Decimal("100"),
        ),
        TapePrint(
            ts=ts + timedelta(seconds=4),
            price=Decimal("100.01"),
            lots=1,
            side="BUY",
            notional_rub=Decimal("100"),
        ),
    ]
    enriched = enrich_tape_prints(tape)
    assert [item.is_large_print for item in enriched] == [False, False, True, False, False]
    response = build_price_clusters("SBER", tape, price_step=Decimal("0.01"))
    assert len(response.clusters) == 2
    assert response.clusters[0].price_bucket == Decimal("100.01")
    assert response.clusters[0].delta_lots == 12
    assert response.clusters[0].imbalance_side == "BUY"
    assert response.clusters[0].is_poc is True
    assert response.clusters[1].delta_lots == -3
    assert response.clusters[1].imbalance_side == "SELL"


def test_chart_indicators_are_prefix_invariant() -> None:
    values = [Decimal(index) for index in range(1, 80)]
    for size in range(30, len(values) + 1):
        assert ema(values, 20)[:size] == ema(values[:size], 20)
        assert rsi(values, 14)[:size] == rsi(values[:size], 14)
        assert macd(values, 12, 26, 9)[:size] == macd(values[:size], 12, 26, 9)


def test_chart_service_defaults_vpvr_compare_and_missing_market_series(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "chart21.db")
    init_sqlite_db(engine)
    store = MarketStore(tmp_path / "market21")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for ticker, offset in (("SBER", 100), ("IMOEX", 200)):
        store.upsert_candles(
            Timeframe.D1,
            [
                _candle(ticker, Timeframe.D1, start + timedelta(days=i), str(offset + i), "100")
                for i in range(220)
            ],
        )
    service = ChartService(make_session_factory(engine), store)
    for preset_id in ("default-ema", "default-vwap-atr", "default-bb-rsi"):
        response = service.compute_indicators(
            IndicatorComputeRequest(ticker="SBER", timeframe=Timeframe.D1, preset_id=preset_id)
        )
        assert response.series
    unavailable = service.compute_indicators(
        IndicatorComputeRequest(
            ticker="SBER",
            timeframe=Timeframe.D1,
            indicators=[IndicatorSpec(kind="CVD"), IndicatorSpec(kind="OI")],
        )
    )
    assert {issue.code for issue in unavailable.data_issues} == {
        "CVD_UNAVAILABLE",
        "OI_UNAVAILABLE",
    }
    assert all(
        point.values["value"] is None for item in unavailable.series for point in item.points
    )
    vpvr = service.vpvr("SBER", Timeframe.D1, None, None, 24)
    assert len(vpvr.bins) == 24
    assert sum((item.volume for item in vpvr.bins), Decimal("0")) == vpvr.total_volume
    compared = service.compare("SBER", "IMOEX", Timeframe.D1, "normalized_pct")
    assert len(compared.points) == 220
    assert compared.points[0].value == Decimal("0")


@pytest.mark.asyncio
async def test_manual_position_close_and_reverse_short_guard(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "positions21.db")
    init_sqlite_db(engine)
    factory = make_session_factory(engine)
    settings = Settings(data_dir=tmp_path / "data21")
    hub = MarketHub(
        settings=settings,
        session_factory=factory,
        market_store=MarketStore(tmp_path / "market-positions"),
        moex_client=MoexIssClient(timeout=1.0),
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    service = OrderDiffService(hub, factory)
    before = await hub.active_broker.get_portfolio()
    position = next(item for item in before.positions if item.ticker == "SBER")
    with pytest.raises(OrderDiffConflictError, match="SHORT_NOT_ALLOWED"):
        await service.reverse_position_action(
            "SBER", target_lots=1, idempotency_key="reverse-guard", confirm_live=False
        )
    result = await service.close_position_action(
        "SBER",
        lots=1,
        order_type="MARKET",
        limit_price=None,
        idempotency_key="close-one",
        confirm_live=False,
        now_utc=datetime(2026, 12, 23, 12, tzinfo=UTC),
    )
    assert result.status == "CLOSED"
    assert result.remaining_position_lots == position.lots - 1
    assert result.legs[0].filled_lots == 1
