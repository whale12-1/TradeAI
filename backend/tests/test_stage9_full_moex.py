"""Offline unit and router tests for Wave 1 full MOEX coverage and lazy LRU candle cache."""

from __future__ import annotations

import os
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.intraday import create_intraday_router
from src.api.routers.market import create_market_router
from src.api.routers.quik import create_quik_router
from src.db.market_store import MarketStore
from src.domain.bonds import BondSnapshot
from src.domain.intraday import build_intraday_scanner
from src.domain.models import Candle, Quote, Timeframe
from src.market_data.bonds import BondsService
from src.market_data.moex import MoexIssClient
from src.market_data.moex_wide import (
    WideInstrument,
    WideMarketFeed,
    compute_spread_bps,
    parse_wide_rfud_payload,
    parse_wide_tqbr_payload,
)
from src.services.screener import ScreenerService


def _make_tqbr_payload() -> dict[str, Any]:
    return {
        "securities": {
            "columns": [
                "SECID",
                "SHORTNAME",
                "SECNAME",
                "PREVPRICE",
                "PREVLEGALCLOSEPRICE",
                "LOTSIZE",
            ],
            "data": [
                ["SBER", "Сбербанк", "Сбербанк России ПАО ао", 295.0, 294.5, 10],
                ["POSI", "Позитив", "Группа Позитив ПАО", 2400.0, 2380.0, 1],
                ["", "INVALID", "Invalid empty secid", 100.0, 100.0, 1],
            ],
        },
        "marketdata": {
            "columns": ["SECID", "LAST", "LCURRENTPRICE", "VALTODAY", "BID", "OFFER", "NUMTRADES"],
            "data": [
                ["SBER", 300.0, 299.9, 15_000_000_000, 299.85, 300.15, 120_000],
                ["POSI", 2450.0, 2448.0, 1_200_000_000, 2449.0, 2451.0, 14_500],
            ],
        },
    }


def _make_rfud_payload() -> dict[str, Any]:
    return {
        "securities": {
            "columns": ["SECID", "SHORTNAME", "SECNAME", "PREVSETTLEPRICE", "LOTSIZE"],
            "data": [
                ["CNYRUBF", "Юань/Рубль", "Вечный фьючерс CNY/RUB", 13.50, 1],
                ["SIH7", "Si-3.27", "Фьючерс USD/RUB", 96500, 1],
                ["DEAD27", "Мертвый", "Неликвидный контракт", 1000, 1],
                ["MIXH7", "MIX-3.27", "Фьючерс IMOEX", 285000, 1],
            ],
        },
        "marketdata": {
            "columns": ["SECID", "LAST", "VALTODAY", "BID", "OFFER", "NUMTRADES", "OPENPOSITION"],
            "data": [
                ["CNYRUBF", 13.65, 0, 13.64, 13.66, 0, 0],  # Perpetual always kept
                ["SIH7", 97200, 8_500_000_000, 97195, 97205, 55_000, 1_200_000],
                ["DEAD27", 1000, 0, None, None, 0, 0],  # Zero activity -> dropped
                ["MIXH7", 286000, 4_200_000_000, 285950, 286050, 21_000, 450_000],
            ],
        },
    }


def _make_candles(
    ticker: str, timeframe: Timeframe, count: int, start_price: Decimal
) -> list[Candle]:
    base = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    step = timedelta(minutes=1) if timeframe == Timeframe.M1 else timedelta(days=1)
    result: list[Candle] = []
    for i in range(count):
        close = start_price + Decimal(i) * Decimal("0.50")
        result.append(
            Candle(
                ticker=ticker,
                timeframe=timeframe,
                ts=base + step * i,
                open=close - Decimal("0.20"),
                high=close + Decimal("0.40"),
                low=close - Decimal("0.40"),
                close=close,
                volume=Decimal(100 + i),
            )
        )
    return result


class _FakeBondsService:
    def __init__(self, bonds: list[BondSnapshot] | None = None) -> None:
        now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        self._bonds = bonds or [
            BondSnapshot(
                secid="SU26238RMFS4",
                isin="RU000A1038V6",
                name="ОФЗ 26238 (длинный, 2041)",
                short_name="ОФЗ 26238",
                bond_type="OFZ",
                credit_tier="AAA",
                board="TQOB",
                price_pct=Decimal("58.42"),
                face_value_rub=Decimal("1000.00"),
                accrued_interest_rub=Decimal("18.63"),
                dirty_price_rub=Decimal("602.83"),
                coupon_value_rub=Decimal("35.40"),
                coupon_rate_pct=Decimal("7.10"),
                coupon_period_days=182,
                next_coupon_date=date(2027, 5, 1),
                maturity_date=date(2041, 5, 15),
                years_to_maturity=Decimal("14.40"),
                ytm_pct=Decimal("14.80"),
                duration_years=Decimal("7.50"),
                spread_to_key_rate_bps=-120,
                turnover_rub=Decimal("1845000000.00"),
                updated_at=now,
            ),
        ]

    def list_bonds(self, **_kwargs: Any) -> list[BondSnapshot]:
        return list(self._bonds)

    def get_bond(self, secid: str) -> BondSnapshot | None:
        needle = secid.upper().strip()
        for b in self._bonds:
            if b.secid.upper() == needle:
                return b
        return None


def test_parse_wide_tqbr_and_rfud_decimal_fidelity() -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    stocks = parse_wide_tqbr_payload(_make_tqbr_payload(), now_utc=now)
    assert [s.ticker for s in stocks] == ["SBER", "POSI"]
    sber = stocks[0]
    assert isinstance(sber.last_price, Decimal)
    assert isinstance(sber.change_pct, Decimal)
    assert isinstance(sber.turnover_rub, Decimal)
    assert sber.spread_bps == compute_spread_bps(Decimal("299.85"), Decimal("300.15"))
    assert sber.spread_bps == 10
    assert sber.lot_size == 10
    assert sber.numtrades == 120_000
    assert sber.board == "TQBR"

    futures = parse_wide_rfud_payload(_make_rfud_payload(), now_utc=now)
    tickers = {f.ticker for f in futures}
    assert tickers == {"CNYRUBF", "SIH7", "MIXH7"}
    assert "DEAD27" not in tickers
    si = next(f for f in futures if f.ticker == "SIH7")
    assert si.open_interest == 1_200_000
    assert si.board == "RFUD"
    assert si.engine == "futures"
    assert si.market == "forts"
    assert isinstance(si.change_pct, Decimal)


@pytest.mark.asyncio
async def test_wide_feed_http_fallback_snapshot_and_offline_mode(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.scheme == "https":
            raise httpx.ConnectError("TLS handshake failed", request=request)
        if "/TQBR/" in request.url.path:
            return httpx.Response(200, json=_make_tqbr_payload())
        if "/RFUD/" in request.url.path:
            return httpx.Response(200, json=_make_rfud_payload())
        return httpx.Response(404)

    bonds_svc = _FakeBondsService()
    feed = WideMarketFeed(
        tmp_path,
        bonds_service=bonds_svc,
        transport=httpx.MockTransport(handler),
    )
    counts = await feed.refresh(force=True)
    assert counts == {"stocks": 2, "futures": 3, "bonds": 1}
    assert any(u.startswith("https://") for u in seen_urls)
    assert any(u.startswith("http://") for u in seen_urls)
    assert feed.snapshot_path.exists()

    # Fresh instance with offline transport must load saved wide_snapshot.json cleanly.
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network down", request=request)

    offline_feed = WideMarketFeed(
        tmp_path,
        bonds_service=bonds_svc,
        transport=httpx.MockTransport(offline_handler),
    )
    offline_counts = await offline_feed.warmup()
    assert offline_counts == {"stocks": 2, "futures": 3, "bonds": 1}
    assert offline_feed.get_instrument("POSI") is not None
    assert offline_feed.get_instrument("SIH7") is not None
    assert offline_feed.get_instrument("SU26238RMFS4") is not None

    # Empty dir with offline transport falls back gracefully to DEFAULT_TICKER_META + bonds.
    empty_feed = WideMarketFeed(
        tmp_path / "empty",
        bonds_service=bonds_svc,
        transport=httpx.MockTransport(offline_handler),
    )
    fallback_counts = await empty_feed.warmup()
    assert fallback_counts["stocks"] >= 20
    assert fallback_counts["futures"] >= 4
    assert fallback_counts["bonds"] == 1


@pytest.mark.asyncio
async def test_market_store_lazy_cache_resample_and_lru_eviction(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market", max_cached_tickers=3)

    class _FakeMoexClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, Timeframe, str, str, str]] = []

        async def fetch_candles_for_board(
            self,
            ticker: str,
            timeframe: Timeframe,
            start_date: date,
            end_date: date,
            *,
            board: str = "TQBR",
            engine: str = "stock",
            market: str = "shares",
        ) -> list[Candle]:
            _ = (start_date, end_date)
            self.calls.append((ticker, timeframe, engine, market, board))
            return _make_candles(ticker, timeframe, 30, Decimal("100.00"))

    fake_client = _FakeMoexClient()

    # Request 5m candles for POSI -> fetches 1m into lazy cache and resamples to 5m.
    m5 = await store.ensure_ticker_candles(
        "POSI",
        Timeframe.M5,
        moex_client=fake_client,
        board="TQBR",
        engine="stock",
        market="shares",
    )
    assert len(m5) == 6
    assert m5[0].timeframe == Timeframe.M5
    assert store.lazy_parquet_path("POSI", Timeframe.M1).exists()
    assert len(fake_client.calls) == 1
    assert fake_client.calls[0][1] == Timeframe.M1

    # Resample 15m hits existing lazy 1m cache with zero extra fetches.
    m15 = await store.ensure_ticker_candles("POSI", Timeframe.M15, moex_client=fake_client)
    assert len(m15) == 2
    assert len(fake_client.calls) == 1

    # Populate 2 more tickers with distinct mtimes so LRU order is deterministic.
    await store.ensure_ticker_candles("ASTR", Timeframe.D1, moex_client=fake_client)
    await store.ensure_ticker_candles("VKCO", Timeframe.D1, moex_client=fake_client)

    base_ns = 1_700_000_000_000_000_000
    os.utime(store.lazy_parquet_path("POSI", Timeframe.M1), ns=(base_ns + 1_000, base_ns + 1_000))
    os.utime(store.lazy_parquet_path("ASTR", Timeframe.D1), ns=(base_ns + 2_000, base_ns + 2_000))
    os.utime(store.lazy_parquet_path("VKCO", Timeframe.D1), ns=(base_ns + 3_000, base_ns + 3_000))

    # Touch POSI by reading it so ASTR becomes the least-recently-used ticker.
    assert len(store.get_candles("POSI", Timeframe.M5)) == 6

    # Adding 4th ticker (HEAD) must evict ASTR (oldest mtime), keeping POSI, VKCO, HEAD.
    await store.ensure_ticker_candles("HEAD", Timeframe.D1, moex_client=fake_client)
    assert not store.lazy_parquet_path("ASTR", Timeframe.D1).exists()
    assert store.lazy_parquet_path("POSI", Timeframe.M1).exists()
    assert store.lazy_parquet_path("VKCO", Timeframe.D1).exists()
    assert store.lazy_parquet_path("HEAD", Timeframe.D1).exists()


def test_wide_feed_search_speed_and_ranking(tmp_path: Path) -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    stocks_data = [
        [f"T{i:03d}", f"Компания {i}", f"ПАО Русская Компания {i}", 100.0 + i, 100.0, 1]
        for i in range(360)
    ]
    stocks_data.append(["SBER", "Сбербанк", "Сбербанк России ПАО", 300.0, 295.0, 10])
    stocks_data.append(["SBERP", "Сбербанк-п", "Сбербанк России ПАО ап", 298.0, 295.0, 10])
    stocks_data.append(["XSBER", "ТестСбер", "Группа Тест Сбер", 50.0, 49.0, 1])

    md_data = [
        [
            row[0],
            row[3],
            row[3],
            50_000_000
            if row[0] == "SBER"
            else (20_000_000 if row[0] == "SBERP" else 1_000_000 + idx),
            99.0,
            100.0,
            100,
        ]
        for idx, row in enumerate(stocks_data)
    ]
    payload = {
        "securities": {
            "columns": [
                "SECID",
                "SHORTNAME",
                "SECNAME",
                "PREVPRICE",
                "PREVLEGALCLOSEPRICE",
                "LOTSIZE",
            ],
            "data": stocks_data,
        },
        "marketdata": {
            "columns": ["SECID", "LAST", "LCURRENTPRICE", "VALTODAY", "BID", "OFFER", "NUMTRADES"],
            "data": md_data,
        },
    }

    feed = WideMarketFeed(tmp_path, bonds_service=_FakeBondsService())
    feed._stocks = parse_wide_tqbr_payload(payload, now_utc=now)
    feed._rebuild_indices()
    feed._loaded = True

    t0 = time.perf_counter()
    res_ticker = feed.search("sber", limit=10)
    res_ru = feed.search("сбер", limit=10)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert elapsed_ms < 50.0
    assert [r.ticker for r in res_ticker[:3]] == ["SBER", "SBERP", "XSBER"]
    assert res_ru[0].ticker == "SBER"
    assert any(r.ticker == "SBERP" for r in res_ru)
    assert any(r.ticker == "XSBER" for r in res_ru)


@pytest.mark.asyncio
async def test_screener_wide_pagination_turnover_and_counts(tmp_path: Path) -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    feed = WideMarketFeed(tmp_path, bonds_service=_FakeBondsService())
    feed._stocks = parse_wide_tqbr_payload(_make_tqbr_payload(), now_utc=now)
    feed._futures = parse_wide_rfud_payload(_make_rfud_payload(), now_utc=now)
    feed._rebuild_indices()
    feed._loaded = True

    class _NoOrderbookHub:
        async def get_tickers(self) -> list[Quote]:
            return []

        async def get_orderbook(self, _ticker: str, depth: int = 3) -> Any:
            raise AssertionError("wide_feed screener must not call get_orderbook per ticker")

    screener = ScreenerService(
        market_hub=_NoOrderbookHub(),
        bonds_service=_FakeBondsService(),
        wide_feed=feed,
    )
    page, total, counts = await screener.get_screener_page(
        min_turnover_rub=Decimal("1000000000"),
        sort_by="turnover_rub",
        sort_dir="desc",
        limit=2,
        offset=1,
    )
    assert counts == {"stocks": 2, "futures": 3, "bonds": 1}
    assert total == 5  # CNYRUBF has turnover 0 and is filtered out
    assert len(page) == 2
    assert page[0].turnover_rub is not None and page[1].turnover_rub is not None
    assert page[0].turnover_rub >= page[1].turnover_rub

    app = FastAPI()
    app.include_router(create_quik_router(screener, _FakeBondsService(), None))
    client = TestClient(app)
    resp = client.get(
        "/api/v1/quik/screener",
        params={"min_turnover_rub": "1000000000", "limit": 2, "offset": 0},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 2
    assert body["total_count"] == 5
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert body["universe_counts"] == {"stocks": 2, "futures": 3, "bonds": 1}


def test_intraday_scanner_ranks_wide_instruments_capped(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    wide_items: list[WideInstrument] = []
    for i in range(70):
        wide_items.append(
            WideInstrument(
                ticker=f"STK{i:02d}",
                name=f"Акция {i}",
                short_name=f"Акц{i}",
                asset_class="futures" if i % 10 == 0 else "stock",
                board="RFUD" if i % 10 == 0 else "TQBR",
                engine="futures" if i % 10 == 0 else "stock",
                market="forts" if i % 10 == 0 else "shares",
                last_price=Decimal("100.00"),
                change_pct=Decimal(i % 12) * Decimal("0.8"),
                turnover_rub=Decimal(i + 1) * Decimal("100000000"),
                updated_at=now,
            )
        )

    rows = build_intraday_scanner(store, wide_instruments=wide_items, max_rows=50)
    assert len(rows) == 50
    assert rows[0].in_play_score >= rows[-1].in_play_score
    assert rows[0].turnover_rub is not None

    futures_only = build_intraday_scanner(
        store,
        asset_filter="futures",
        wide_instruments=wide_items,
        max_rows=50,
    )
    assert len(futures_only) == 7
    assert all(r.asset_class == "futures" for r in futures_only)


@pytest.mark.asyncio
async def test_market_and_intraday_routers_route_ordering_and_lazy_load(tmp_path: Path) -> None:
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    store = MarketStore(tmp_path / "market")
    feed = WideMarketFeed(tmp_path, bonds_service=_FakeBondsService())
    feed._stocks = parse_wide_tqbr_payload(_make_tqbr_payload(), now_utc=now)
    feed._futures = parse_wide_rfud_payload(_make_rfud_payload(), now_utc=now)
    feed._rebuild_indices()
    feed._loaded = True

    class _FakeMoex:
        async def fetch_candles_for_board(
            self,
            ticker: str,
            timeframe: Timeframe,
            start_date: date,
            end_date: date,
            *,
            board: str = "TQBR",
            engine: str = "stock",
            market: str = "shares",
        ) -> list[Candle]:
            _ = (start_date, end_date, board, engine, market)
            return _make_candles(ticker, timeframe, 20, Decimal("200.00"))

    class _FakeHub:
        _allow_live_moex = True
        _moex_client = _FakeMoex()

        async def get_tickers(self) -> list[Quote]:
            return []

        def get_candles(
            self, _ticker: str, _timeframe: Timeframe, limit: int = 500
        ) -> list[Candle]:
            _ = limit
            return []

    hub = _FakeHub()
    app = FastAPI()
    app.include_router(create_market_router(hub, store, wide_feed=feed))
    app.include_router(create_intraday_router(hub, store, None, wide_feed=feed))
    client = TestClient(app)

    # /market/search must NOT be captured by /market/{ticker}/candles
    search_resp = client.get("/api/v1/market/search", params={"q": "POSI", "limit": 5})
    assert search_resp.status_code == 200
    s_body = search_resp.json()
    assert s_body["count"] == 1
    assert s_body["items"][0]["ticker"] == "POSI"
    assert s_body["universe_counts"] == {"stocks": 2, "futures": 3, "bonds": 1}

    # Lazy candles for wide TQBR ticker POSI
    candles_resp = client.get(
        "/api/v1/market/POSI/candles", params={"timeframe": "1d", "limit": 10}
    )
    assert candles_resp.status_code == 200
    c_body = candles_resp.json()
    assert len(c_body) == 10
    assert c_body[-1]["ticker"] == "POSI"

    # Wide ticker SIH7 allowed by intraday overlays; unknown junk still 404
    ov_resp = client.get("/api/v1/intraday/SIH7/overlays", params={"timeframe": "5m"})
    assert ov_resp.status_code == 200
    assert ov_resp.json()["ticker"] == "SIH7"

    junk_resp = client.get("/api/v1/intraday/NO_SUCH_TICKER_XYZ/overlays")
    assert junk_resp.status_code == 404


def test_bonds_service_default_timeout_and_moex_http_fallback() -> None:
    svc = BondsService(Path("data/market"))
    assert svc.timeout == 8.0

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.scheme == "https":
            raise httpx.ConnectError("TLS fail", request=request)
        return httpx.Response(
            200,
            json={
                "candles": {
                    "columns": ["open", "close", "high", "low", "value", "volume", "begin", "end"],
                    "data": [
                        [
                            100.0,
                            101.0,
                            102.0,
                            99.0,
                            1000.0,
                            10,
                            "2026-12-18 00:00:00",
                            "2026-12-18 23:59:59",
                        ]
                    ],
                }
            },
        )

    async def _run() -> list[Candle]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            moex = MoexIssClient(client=http_client, allow_insecure_http_fallback=True)
            return await moex.fetch_candles_for_board(
                "SIH7",
                Timeframe.D1,
                date(2026, 12, 1),
                date(2026, 12, 19),
                board="RFUD",
                engine="futures",
                market="forts",
            )

    import asyncio

    candles = asyncio.run(_run())
    assert len(candles) == 1
    assert candles[0].ticker == "SIH7"
    assert candles[0].close == Decimal("101.00")
    assert any(u.startswith("https://") for u in seen)
    assert any(u.startswith("http://") for u in seen)
