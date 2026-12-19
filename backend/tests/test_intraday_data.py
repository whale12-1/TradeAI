"""Offline unit tests for 1m/5m/15m resampling, FORTS metadata/routing, and intraday overlays."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from src.db.market_store import MarketStore
from src.domain.intraday import (
    MSK_TZ,
    build_intraday_overlays,
    build_intraday_scanner,
    compute_intraday_atr,
    compute_opening_range,
    compute_rvol_by_tod,
    compute_session_vwap_series,
)
from src.domain.models import Candle, Quote, Timeframe, q4
from src.domain.universe import (
    ALL_UNIVERSE_TICKERS,
    DEFAULT_TICKER_META,
    FORTS_PERPETUAL_TICKERS,
    IMOEX_TICKER,
    MOEX_TOP20_TICKERS,
)
from src.market_data.moex import MoexIssClient, parse_iss_quotes, refresh_market_candles


def _msk_dt(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=MSK_TZ).astimezone(UTC)


def _make_1m_series(
    ticker: str,
    day: tuple[int, int, int],
    *,
    start_hour: int = 9,
    start_minute: int = 0,
    count: int = 60,
    base_price: Decimal = Decimal("100.00"),
    step: Decimal = Decimal("0.10"),
    volume: Decimal = Decimal("100"),
) -> list[Candle]:
    start_utc = _msk_dt(day[0], day[1], day[2], start_hour, start_minute)
    candles: list[Candle] = []
    for i in range(count):
        open_px = base_price + step * Decimal(i)
        close_px = open_px + step / Decimal("2")
        high_px = max(open_px, close_px) + Decimal("0.20")
        low_px = min(open_px, close_px) - Decimal("0.20")
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.M1,
                ts=start_utc + timedelta(minutes=i),
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
                volume=volume + Decimal(i),
            )
        )
    return candles


def test_universe_forts_perpetuals_metadata() -> None:
    assert FORTS_PERPETUAL_TICKERS == ("IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF")
    assert len(MOEX_TOP20_TICKERS) == 20
    for t in FORTS_PERPETUAL_TICKERS:
        assert t in ALL_UNIVERSE_TICKERS
        meta = DEFAULT_TICKER_META[t]
        assert meta.asset_class == "futures"
        assert meta.board == "RFUD"
        assert meta.engine == "futures"
        assert meta.market == "forts"
        assert meta.short_allowed is True
        assert meta.default_commission_pct == Decimal("0.01")
        assert meta.lot_size == 1
        assert meta.sector == "Фьючерсы FORTS"
        assert meta.is_index is False

    assert IMOEX_TICKER in ALL_UNIVERSE_TICKERS
    imoex = DEFAULT_TICKER_META[IMOEX_TICKER]
    assert imoex.asset_class == "index"
    assert imoex.board == "SNDX"
    assert imoex.short_allowed is False
    assert imoex.default_commission_pct == Decimal("0")
    assert imoex.is_index is True

    sber = DEFAULT_TICKER_META["SBER"]
    assert sber.asset_class == "stock"
    assert sber.board == "TQBR"
    assert sber.engine == "stock"
    assert sber.market == "shares"
    assert sber.short_allowed is False
    assert sber.default_commission_pct == Decimal("0.05")


def test_duckdb_1m_upsert_and_5m_15m_resampling(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    assert store.get_candles("SBER", Timeframe.M1) == []
    assert store.get_candles("SBER", Timeframe.M5) == []
    assert store.get_candles("SBER", Timeframe.M15) == []
    assert store.get_candles_1m_stats()["total_rows"] == 0

    bars = _make_1m_series("SBER", (2026, 2, 10), count=30, base_price=Decimal("280.00"))
    upserted, new_bars = store.upsert_candles_1m(bars)
    assert upserted == 30
    assert new_bars == 30

    # Deduplication on (ticker, ts) overwrites the updated bar cleanly.
    updated_first = bars[0].model_copy(
        update={"open": Decimal("279.00"), "high": Decimal("285.00"), "volume": Decimal("500")}
    )
    upserted_dup, new_dup = store.upsert_candles_1m([updated_first])
    assert upserted_dup == 1
    assert new_dup == 0

    bars_1m = store.get_candles("SBER", Timeframe.M1, limit=100)
    assert len(bars_1m) == 30
    assert bars_1m[0].open == Decimal("279.00")
    assert bars_1m[0].high == Decimal("285.00")
    assert bars_1m[0].volume == Decimal("500")

    # 30 minutes of 1m bars -> 6 x 5m bars.
    bars_5m = store.get_candles("SBER", Timeframe.M5, limit=100)
    assert len(bars_5m) == 6
    assert bars_5m[0].timeframe == Timeframe.M5
    assert bars_5m[0].ts == bars_1m[0].ts
    assert bars_5m[0].open == bars_1m[0].open
    assert bars_5m[0].high == max(b.high for b in bars_1m[:5])
    assert bars_5m[0].low == min(b.low for b in bars_1m[:5])
    assert bars_5m[0].close == bars_1m[4].close
    assert bars_5m[0].volume == sum((b.volume for b in bars_1m[:5]), Decimal("0"))
    assert isinstance(bars_5m[0].close, Decimal)
    assert isinstance(bars_5m[0].volume, Decimal)

    # Cached read returns identical values (and isolated copy).
    bars_5m_cached = store.get_candles("SBER", Timeframe.M5, limit=100)
    assert bars_5m_cached == bars_5m
    bars_5m_cached.clear()
    assert len(store.get_candles("SBER", Timeframe.M5, limit=100)) == 6

    # 30 minutes of 1m bars -> 2 x 15m bars.
    bars_15m = store.get_candles("SBER", Timeframe.M15, limit=100)
    assert len(bars_15m) == 2
    assert bars_15m[0].timeframe == Timeframe.M15
    assert bars_15m[0].open == bars_1m[0].open
    assert bars_15m[0].close == bars_1m[14].close
    assert bars_15m[0].high == max(b.high for b in bars_1m[:15])
    assert bars_15m[0].low == min(b.low for b in bars_1m[:15])
    assert bars_15m[0].volume == sum((b.volume for b in bars_1m[:15]), Decimal("0"))

    # Start/end filtering on resampled queries works cleanly.
    sliced = store.get_candles("SBER", Timeframe.M5, limit=10, start=bars_1m[10].ts)
    assert len(sliced) == 4
    assert sliced[0].ts == bars_1m[10].ts

    stats_1m = store.get_candles_1m_stats()
    assert stats_1m["total_rows"] == 30
    assert stats_1m["unique_tickers"] == 1
    assert stats_1m["rows_by_ticker"] == {"SBER": 30}

    # Rolling window pruning works when max_days is set.
    old_bar = bars[0].model_copy(
        update={"ts": bars[0].ts - timedelta(days=40), "close": Decimal("250.00")}
    )
    store.upsert_candles_1m([old_bar], max_days=30)
    after_prune = store.get_candles("SBER", Timeframe.M1, limit=100)
    assert len(after_prune) == 30


def test_vwap_resets_across_moscow_day_boundary() -> None:
    # 20:55 UTC = 23:55 MSK (day 10), 21:05 UTC = 00:05 MSK (day 11)
    c1 = Candle(
        ticker="SBER",
        timeframe=Timeframe.M5,
        ts=datetime(2026, 2, 10, 20, 55, tzinfo=UTC),
        open=Decimal("100"),
        high=Decimal("103"),
        low=Decimal("97"),
        close=Decimal("100"),
        volume=Decimal("10"),
    )
    c2 = Candle(
        ticker="SBER",
        timeframe=Timeframe.M5,
        ts=datetime(2026, 2, 10, 20, 59, tzinfo=UTC),
        open=Decimal("110"),
        high=Decimal("110"),
        low=Decimal("110"),
        close=Decimal("110"),
        volume=Decimal("10"),
    )
    c3 = Candle(
        ticker="SBER",
        timeframe=Timeframe.M5,
        ts=datetime(2026, 2, 11, 6, 0, tzinfo=UTC),  # 09:00 MSK
        open=Decimal("200"),
        high=Decimal("200"),
        low=Decimal("200"),
        close=Decimal("200"),
        volume=Decimal("5"),
    )

    series = compute_session_vwap_series([c1, c2, c3])
    # Day 1 bar 1: tp=100, std=0
    assert series[0] == (
        Decimal("100.0000"),
        Decimal("100.0000"),
        Decimal("100.0000"),
        Decimal("100.0000"),
        Decimal("100.0000"),
    )
    # Day 1 bar 2: tp=100 (vol 10) and tp=110 (vol 10) -> vwap=105, pop std=5
    assert series[1] == (
        Decimal("105.0000"),
        Decimal("110.0000"),
        Decimal("100.0000"),
        Decimal("115.0000"),
        Decimal("95.0000"),
    )
    # Day 2 bar 1 resets completely -> vwap=200, std=0
    assert series[2] == (
        Decimal("200.0000"),
        Decimal("200.0000"),
        Decimal("200.0000"),
        Decimal("200.0000"),
        Decimal("200.0000"),
    )


def test_orb_rvol_by_tod_and_atr() -> None:
    # Build 3 days of 5m bars starting 09:00 MSK (10 bars = 50 min per day).
    def _make_5m_day(
        day: tuple[int, int, int],
        *,
        start_hour: int = 9,
        base: Decimal = Decimal("100"),
        vol: Decimal = Decimal("100"),
        bar_range: Decimal = Decimal("1"),
    ) -> list[Candle]:
        start_utc = _msk_dt(day[0], day[1], day[2], start_hour, 0)
        return [
            Candle(
                ticker="SBER",
                timeframe=Timeframe.M5,
                ts=start_utc + timedelta(minutes=5 * i),
                open=base,
                high=base + bar_range,
                low=base - bar_range,
                close=base + Decimal("0.5"),
                volume=vol,
            )
            for i in range(10)
        ]

    d1 = _make_5m_day((2026, 2, 10), vol=Decimal("100"))
    d2 = _make_5m_day((2026, 2, 11), vol=Decimal("200"))
    d3 = _make_5m_day((2026, 2, 12), vol=Decimal("300"))
    # Push 09:10 high and 09:20 low inside ORB window; push 09:40 high outside.
    d3[2] = d3[2].model_copy(update={"high": Decimal("105.00")})
    d3[4] = d3[4].model_copy(update={"low": Decimal("95.00")})
    d3[8] = d3[8].model_copy(update={"high": Decimal("112.00"), "close": Decimal("111.00")})
    d3[9] = d3[9].model_copy(update={"high": Decimal("113.00"), "close": Decimal("112.00")})

    orh, orl = compute_opening_range(d3)
    assert orh == Decimal("105.0000")
    assert orl == Decimal("95.0000")

    # Fallback when session starts after 09:30 MSK: first 6 x 5m bars.
    late_day = _make_5m_day((2026, 2, 13), start_hour=10, base=Decimal("200"))
    late_day[5] = late_day[5].model_copy(update={"high": Decimal("210.00")})
    late_day[6] = late_day[6].model_copy(update={"high": Decimal("250.00")})  # excluded from ORB
    late_orh, late_orl = compute_opening_range(late_day)
    assert late_orh == Decimal("210.0000")
    assert late_orl == Decimal("199.0000")

    # RVOL by TOD: day 1 has no prior days -> None; day 3 vs median(100, 200) = 150 -> 300/150 = 2.0
    combined = [*d1, *d2, *d3]
    rvol = compute_rvol_by_tod(combined)
    assert all(v is None for v in rvol[:10])
    assert rvol[10] == Decimal("2.0000")  # d2 vs d1: 200/100
    assert rvol[20] == Decimal("2.0000")  # d3 vs median(100, 200) = 150 -> 300/150 = 2
    assert rvol[-1] == Decimal("2.0000")

    # ATR(14) over 30 uniform bars with range=2.0 -> 2.0000
    atr = compute_intraday_atr(combined, period=14)
    assert all(v is None for v in atr[:13])
    assert atr[13] == q4(Decimal("2"))
    assert atr[14] is not None and atr[14] > Decimal("0")

    overlays = build_intraday_overlays("SBER", Timeframe.M5, combined)
    assert overlays.ticker == "SBER"
    assert overlays.session_date == "2026-02-12"
    assert overlays.orh == Decimal("105.0000")
    assert overlays.orl == Decimal("95.0000")
    assert overlays.rvol == Decimal("2.0000")
    assert overlays.position_state == "orb_breakout_up"
    assert len(overlays.points) == 30


def test_build_intraday_scanner_ranks_and_filters(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")

    # Create 2 days of 1m bars for SBER (quiet) and IMOEXF (high RVOL + ORB breakout).
    sber_d1 = _make_1m_series(
        "SBER",
        (2026, 2, 11),
        count=60,
        base_price=Decimal("280"),
        step=Decimal("0"),
        volume=Decimal("100"),
    )
    sber_d2 = _make_1m_series(
        "SBER",
        (2026, 2, 12),
        count=60,
        base_price=Decimal("280"),
        step=Decimal("0"),
        volume=Decimal("100"),
    )

    forts_d1 = _make_1m_series(
        "IMOEXF",
        (2026, 2, 11),
        count=60,
        base_price=Decimal("2900"),
        step=Decimal("0"),
        volume=Decimal("100"),
    )
    forts_d2 = _make_1m_series(
        "IMOEXF",
        (2026, 2, 12),
        count=60,
        base_price=Decimal("2900"),
        step=Decimal("0"),
        volume=Decimal("400"),
    )
    # Breakout up sharply after ORB window (09:30+ MSK).
    forts_d2[-1] = forts_d2[-1].model_copy(
        update={"close": Decimal("3010"), "high": Decimal("3012"), "low": Decimal("2995")}
    )

    store.upsert_candles_1m([*sber_d1, *sber_d2, *forts_d1, *forts_d2])

    quotes = {
        "IMOEXF": Quote(
            ticker="IMOEXF",
            name="Индекс МосБиржи (вечн.)",
            sector="Фьючерсы FORTS",
            lot_size=1,
            last_price=Decimal("3010.00"),
            change_pct=Decimal("3.79"),
            updated_at=forts_d2[-1].ts,
            asset_class="futures",
            board="RFUD",
            short_allowed=True,
            default_commission_pct=Decimal("0.01"),
        )
    }

    rows = build_intraday_scanner(store, quotes=quotes)
    tickers = [r.ticker for r in rows]
    assert IMOEX_TICKER not in tickers
    assert len(rows) == len(MOEX_TOP20_TICKERS) + len(FORTS_PERPETUAL_TICKERS)
    assert rows[0].ticker == "IMOEXF"
    assert rows[0].asset_class == "futures"
    assert rows[0].board == "RFUD"
    assert rows[0].orb_signal == "BREAKOUT_UP"
    assert rows[0].position_state == "orb_breakout_up"
    # sum(400+i, i=0..59) / sum(100+i, i=0..59) = 25770 / 7770 = 3.3166
    assert rows[0].rvol == Decimal("3.3166")
    assert rows[0].in_play_score > Decimal("80")

    sber_row = next(r for r in rows if r.ticker == "SBER")
    assert sber_row.orb_signal == "INSIDE"
    assert rows[0].in_play_score > sber_row.in_play_score

    only_futures = build_intraday_scanner(store, quotes=quotes, asset_filter="futures")
    assert {r.ticker for r in only_futures} == set(FORTS_PERPETUAL_TICKERS)
    assert all(r.asset_class == "futures" for r in only_futures)


@pytest.mark.asyncio
async def test_moex_client_forts_routing_1m_pagination_and_timeout_fallback(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        interval = request.url.params.get("interval", "")
        start = request.url.params.get("start", "0")
        calls.append((path, interval, start))

        if "/forts/boards/RFUD/securities/USDRUBF/candles.json" in path:
            raise httpx.ReadTimeout("RFUD timeout", request=request)

        if "/forts/boards/RFUD/securities/IMOEXF/candles.json" in path:
            rows = [
                [
                    2900 + i,
                    2901 + i,
                    2902 + i,
                    2899 + i,
                    1000,
                    25,
                    (datetime(2026, 2, 12, 9, 0) + timedelta(minutes=i)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    (datetime(2026, 2, 12, 9, 1) + timedelta(minutes=i)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                ]
                for i in range(5)
            ]
            return httpx.Response(
                200,
                json={
                    "candles": {
                        "columns": [
                            "open",
                            "close",
                            "high",
                            "low",
                            "value",
                            "volume",
                            "begin",
                            "end",
                        ],
                        "data": rows,
                    }
                },
            )

        if "/shares/boards/TQBR/securities/SBER/candles.json" in path:
            offset = int(start)
            count = 500 if offset == 0 else 3
            rows = [
                [
                    280,
                    281,
                    282,
                    279,
                    1000,
                    10,
                    (datetime(2026, 2, 12, 9, 0) + timedelta(minutes=offset + i)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    (datetime(2026, 2, 12, 9, 1) + timedelta(minutes=offset + i)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                ]
                for i in range(count)
            ]
            return httpx.Response(
                200,
                json={
                    "candles": {
                        "columns": [
                            "open",
                            "close",
                            "high",
                            "low",
                            "value",
                            "volume",
                            "begin",
                            "end",
                        ],
                        "data": rows,
                    }
                },
            )

        if "/forts/boards/RFUD/securities.json" in path:
            raise httpx.ConnectError("RFUD unreachable", request=request)

        if "/shares/boards/TQBR/securities.json" in path:
            return httpx.Response(
                200,
                json={
                    "securities": {
                        "columns": ["SECID", "SHORTNAME", "LOTSIZE", "PREVPRICE"],
                        "data": [["SBER", "Сбербанк", 10, 280.0]],
                    },
                    "marketdata": {
                        "columns": ["SECID", "LAST", "VOLTODAY", "SYSTIME"],
                        "data": [["SBER", 285.0, 10000, "2026-02-12 12:00:00"]],
                    },
                },
            )

        return httpx.Response(404, json={})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = MoexIssClient(client=http_client)

        # 1m pagination for TQBR stock.
        sber_1m = await client.fetch_candles_1m("SBER", days=7, end_date=date(2026, 2, 12))
        assert len(sber_1m) == 503
        assert sber_1m[0].timeframe == Timeframe.M1
        assert (
            "/iss/engines/stock/markets/shares/boards/TQBR/securities/SBER/candles.json",
            "1",
            "0",
        ) in calls
        assert (
            "/iss/engines/stock/markets/shares/boards/TQBR/securities/SBER/candles.json",
            "1",
            "500",
        ) in calls

        # FORTS routes to RFUD endpoint.
        imoexf_1m = await client.fetch_candles_1m("IMOEXF", days=7, end_date=date(2026, 2, 12))
        assert len(imoexf_1m) == 5
        assert any(
            "/iss/engines/futures/markets/forts/boards/RFUD/securities/IMOEXF/candles.json" in p
            and iv == "1"
            for p, iv, _ in calls
        )

        # FORTS timeout gracefully returns empty list instead of crashing batch sync.
        usdrubf_1m = await client.fetch_candles_1m("USDRUBF", days=7, end_date=date(2026, 2, 12))
        assert usdrubf_1m == []

        # Live quotes still return TQBR shares when RFUD fails.
        quotes = await client.fetch_live_quotes(["SBER", "IMOEXF"])
        assert "SBER" in quotes
        assert quotes["SBER"].asset_class == "stock"
        assert quotes["SBER"].board == "TQBR"
        assert "IMOEXF" not in quotes

        # Incremental refresh with include_1m succeeds across stock + FORTS timeout.
        store = MarketStore(tmp_path / "refresh_market")
        result = await refresh_market_candles(
            store,
            ["SBER", "USDRUBF"],
            moex_client=client,
            include_1m=True,
            end_date=date(2026, 2, 12),
        )
        assert result.new_bars_1m == 503
        assert "SBER" in result.updated_tickers


def test_parse_iss_forts_quotes_fields() -> None:
    rfud_payload = {
        "securities": {
            "columns": ["SECID", "SHORTNAME", "LOTSIZE", "PREVSETTLEPRICE"],
            "data": [["CNYRUBF", "Юань вечн.", 1, 12.50]],
        },
        "marketdata": {
            "columns": ["SECID", "LAST", "VOLTODAY", "SYSTIME"],
            "data": [["CNYRUBF", 12.75, 55000, "2026-02-12 15:00:00"]],
        },
    }
    parsed = parse_iss_quotes(rfud_payload, {"CNYRUBF": DEFAULT_TICKER_META["CNYRUBF"]})
    q = parsed["CNYRUBF"]
    assert q.asset_class == "futures"
    assert q.board == "RFUD"
    assert q.short_allowed is True
    assert q.default_commission_pct == Decimal("0.01")
    assert q.last_price == Decimal("12.75")
    assert q.prev_close == Decimal("12.50")
    assert q.change_abs == Decimal("0.25")
    assert q.change_pct == Decimal("2.00")
