"""Offline unit tests for Stage 7 BlackBoxStore and BlackBoxRecorder."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import duckdb
from pydantic import BaseModel

from src.db.blackbox_store import BlackBoxStore
from src.db.market_store import MarketStore
from src.domain.models import Candle, Orderbook, OrderbookLevel, TapePrint, Timeframe
from src.services.recorder import BlackBoxRecorder


class _FakeNewsModel(BaseModel):
    id: str
    title: str
    primary_source: str
    repost_count: int = 1
    tickers: list[str]
    category: str
    sentiment: str
    impact_score: int
    shock_level: str
    ts_published_utc: datetime
    ts_received_utc: datetime


def _make_candle(
    ticker: str,
    timeframe: Timeframe,
    ts: datetime,
    close: str,
    volume: str = "100",
) -> Candle:
    price = Decimal(close)
    vol = Decimal(volume)
    return Candle(
        ticker=ticker,
        timeframe=timeframe,
        ts=ts,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=vol,
    )


def _seed_1m_event_candles(
    market_store: MarketStore,
    ticker: str,
    t0: datetime,
    *,
    prior_minutes: int = 30,
    post_minutes: int = 65,
    prior_vol: str = "100",
    spike_vol: str = "350",
) -> None:
    candles: list[Candle] = []
    # Strictly prior bars: price = 100, volume = prior_vol.
    for offset in range(-prior_minutes, 0):
        candles.append(
            _make_candle(ticker, Timeframe.M1, t0 + timedelta(minutes=offset), "100.00", prior_vol)
        )
    # Event bar and forward bars.
    for offset in range(0, post_minutes + 1):
        if offset == 0:
            close = "200.00"
        elif offset == 5:
            close = "204.00"  # +2.0000%
        elif offset == 15:
            close = "210.00"  # +5.0000%
        elif offset == 60:
            close = "195.00"  # -2.5000%
        else:
            close = "202.00"
        vol = spike_vol if 0 <= offset < 15 else prior_vol
        candles.append(
            _make_candle(ticker, Timeframe.M1, t0 + timedelta(minutes=offset), close, vol)
        )
    market_store.upsert_candles(Timeframe.M1, candles)


def test_blackbox_store_roundtrip_and_preserve_labeled(tmp_path: Path) -> None:
    store = BlackBoxStore(tmp_path / "blackbox", max_days=90, max_mb=512)
    now = datetime(2026, 6, 10, 10, 0, tzinfo=UTC)

    written = store.append_market_snapshots(
        [
            {
                "ts_utc": now,
                "ticker": "sber",
                "session_phase": "MAIN",
                "last_price": Decimal("312.45"),
                "spread_bps": Decimal("3.20"),
                "imbalance_ratio": Decimal("0.15"),
                "tape_buy_pressure_pct": Decimal("62.50"),
                "walls_count": 2,
                "rvol": Decimal("1.85"),
                "vwap_dist_pct": Decimal("0.42"),
                "regime": "calm_trend_up",
                "active_news_shock_score": 80,
            }
        ],
        now_utc=now,
    )
    assert written == 1
    assert store.market_snapshots_path.exists()

    snaps = store.list_market_snapshots(ticker="SBER")
    assert len(snaps) == 1
    assert snaps[0]["ticker"] == "SBER"
    assert snaps[0]["last_price"] == Decimal("312.4500")
    assert snaps[0]["spread_bps"] == Decimal("3.2000")
    assert snaps[0]["walls_count"] == 2
    assert snaps[0]["active_news_shock_score"] == 80
    assert snaps[0]["ts_utc"] == now

    # Upsert initial LABELED news event.
    store.upsert_news_events(
        [
            {
                "news_id": "n1",
                "ts_published_utc": now - timedelta(hours=1),
                "ts_received_utc": now - timedelta(hours=1) + timedelta(seconds=5),
                "primary_source": "MOEX",
                "repost_count": 1,
                "tickers_json": '["SBER"]',
                "primary_ticker": "SBER",
                "category": "dividends",
                "sentiment": "positive",
                "impact_score": 85,
                "shock_level": "HIGH",
                "price_t0": Decimal("300.00"),
                "ret_5m_pct": Decimal("1.25"),
                "ret_15m_pct": Decimal("2.50"),
                "ret_60m_pct": Decimal("3.00"),
                "vol_spike_15m": Decimal("2.40"),
                "labeled_status": "LABELED",
                "labeled_at_utc": now,
                "title": "Сбербанк объявил дивиденды",
            }
        ],
        now_utc=now,
    )

    # Re-upsert same news_id as PENDING with higher repost_count -> LABELED metrics preserved.
    store.upsert_news_events(
        [
            {
                "news_id": "n1",
                "ts_published_utc": now - timedelta(hours=1) + timedelta(minutes=2),
                "ts_received_utc": now - timedelta(hours=1) + timedelta(minutes=3),
                "primary_source": "MOEX",
                "repost_count": 3,
                "tickers_json": '["SBER"]',
                "primary_ticker": "SBER",
                "category": "dividends",
                "sentiment": "positive",
                "impact_score": 85,
                "shock_level": "HIGH",
                "price_t0": None,
                "ret_5m_pct": None,
                "ret_15m_pct": None,
                "ret_60m_pct": None,
                "vol_spike_15m": None,
                "labeled_status": "PENDING",
                "labeled_at_utc": None,
                "title": "Сбербанк объявил дивиденды",
            }
        ],
        now_utc=now,
    )

    events = store.list_news_events()
    assert len(events) == 1
    assert events[0]["repost_count"] == 3
    assert events[0]["ts_published_utc"] == now - timedelta(hours=1)
    assert events[0]["labeled_status"] == "LABELED"
    assert events[0]["price_t0"] == Decimal("300.0000")
    assert events[0]["ret_15m_pct"] == Decimal("2.5000")
    assert events[0]["vol_spike_15m"] == Decimal("2.4000")

    counts = store.get_counts()
    assert counts == {
        "market_snapshots_count": 1,
        "news_events_count": 1,
        "labeled_count": 1,
        "pending_count": 0,
    }
    usage = store.get_disk_usage()
    assert usage["disk_bytes"] > 0
    assert set(usage["files"]) == {"market_snapshots.parquet", "news_events_labeled.parquet"}


def test_closed_market_guard_and_hub_metrics(tmp_path: Path) -> None:
    store = BlackBoxStore(tmp_path / "blackbox")
    market_store = MarketStore(tmp_path / "market")

    # Seed intraday 5m-equivalent 1m candles + daily candles for regime/rvol/vwap.
    open_ts = datetime(2026, 6, 10, 10, 0, tzinfo=UTC)  # Wednesday 13:00 MSK (MAIN)
    closed_ts = datetime(2026, 6, 13, 21, 0, tzinfo=UTC)  # Saturday 00:00+1 MSK (CLOSED)

    m1_bars = [
        _make_candle("SBER", Timeframe.M1, open_ts - timedelta(minutes=i), "300.00", "500")
        for i in range(40, -1, -1)
    ]
    market_store.upsert_candles(Timeframe.M1, m1_bars)
    d1_bars = [
        _make_candle("SBER", Timeframe.D1, open_ts - timedelta(days=d), str(280 + d), "100000")
        for d in range(25, 0, -1)
    ]
    market_store.upsert_candles(Timeframe.D1, d1_bars)

    ob = Orderbook(
        ticker="SBER",
        bids=[
            OrderbookLevel(price=Decimal("299.90"), quantity=100, total_rub=Decimal("29990")),
            OrderbookLevel(price=Decimal("299.80"), quantity=20, total_rub=Decimal("5996")),
        ],
        asks=[
            OrderbookLevel(price=Decimal("300.10"), quantity=50, total_rub=Decimal("15005")),
            OrderbookLevel(price=Decimal("300.20"), quantity=20, total_rub=Decimal("6004")),
        ],
        updated_at=open_ts,
        source="paper",
    )
    tape = [
        TapePrint(
            ts=open_ts - timedelta(seconds=10),
            price=Decimal("300.00"),
            lots=10,
            side="BUY",
            notional_rub=Decimal("3000"),
        ),
        TapePrint(
            ts=open_ts - timedelta(seconds=5),
            price=Decimal("300.05"),
            lots=30,
            side="BUY",
            notional_rub=Decimal("9001.50"),
        ),
    ]
    fake_hub = SimpleNamespace(
        _quote_cache={"SBER": SimpleNamespace(last_price=Decimal("300.00"))},
        _last_paper_orderbooks={"SBER": ob},
        _last_paper_tapes={"SBER": tape},
    )
    fake_radar = SimpleNamespace(
        get_active_shock=lambda ticker, now_utc=None: (
            SimpleNamespace(impact_score=77) if ticker == "SBER" else None
        )
    )

    recorder = BlackBoxRecorder(
        store,
        market_store,
        market_hub=fake_hub,
        news_radar=fake_radar,
        tracked_tickers=("SBER",),
    )

    # Closed session skips writing.
    assert recorder.record_market_snapshot(now_utc=closed_ts) == 0
    assert store.get_counts()["market_snapshots_count"] == 0

    # Forced write works even while closed.
    assert recorder.record_market_snapshot(now_utc=closed_ts, force=True) == 1
    assert store.get_counts()["market_snapshots_count"] == 1

    # Open session writes automatically with hub microstructure + news shock.
    assert recorder.record_market_snapshot(now_utc=open_ts) == 1
    rows = store.list_market_snapshots(ticker="SBER")
    assert len(rows) == 2
    open_row = next(r for r in rows if r["session_phase"] == "MAIN")
    assert open_row["last_price"] == Decimal("300.0000")
    assert open_row["spread_bps"] is not None
    assert open_row["tape_buy_pressure_pct"] == Decimal("100.0000")
    assert open_row["active_news_shock_score"] == 77
    assert open_row["regime"] != "unknown"


def test_event_study_exact_decimal_and_zero_lookahead(tmp_path: Path) -> None:
    store = BlackBoxStore(tmp_path / "blackbox")
    market_store = MarketStore(tmp_path / "market")
    t0 = datetime(2026, 6, 10, 10, 0, tzinfo=UTC)
    _seed_1m_event_candles(market_store, "SBER", t0, prior_vol="100", spike_vol="350")

    # Seed 1h-only ticker for fallback honesty check.
    h1_t0 = datetime(2026, 6, 10, 11, 0, tzinfo=UTC)
    market_store.upsert_candles(
        Timeframe.H1,
        [
            _make_candle("LKOH", Timeframe.H1, h1_t0 - timedelta(hours=1), "7000.00", "1000"),
            _make_candle("LKOH", Timeframe.H1, h1_t0, "7000.00", "1000"),
            _make_candle("LKOH", Timeframe.H1, h1_t0 + timedelta(hours=1), "7140.00", "1500"),
        ],
    )

    recorder = BlackBoxRecorder(store, market_store)

    item_m1 = _FakeNewsModel(
        id="ev-sber-1",
        title="Сбер: сильный отчёт",
        primary_source="MOEX",
        repost_count=2,
        tickers=["SBER", "VTBR"],
        category="earnings",
        sentiment="positive",
        impact_score=80,
        shock_level="HIGH",
        ts_published_utc=t0,
        ts_received_utc=t0 + timedelta(seconds=3),
    )
    item_h1 = {
        "id": "ev-lkoh-1",
        "title": "Лукойл: дивидендная рекомендация",
        "primary_source": "ЦРКИ",
        "repost_count": 1,
        "tickers": ["LKOH"],
        "category": "dividends",
        "sentiment": "positive",
        "impact_score": 75,
        "shock_level": "MEDIUM",
        "ts_published_utc": h1_t0.isoformat(),
        "ts_received_utc": (h1_t0 + timedelta(seconds=10)).isoformat(),
    }
    item_macro_imoexf = {
        "id": "ev-macro-1",
        "title": "ЦБ РФ сохранил ставку",
        "primary_source": "ЦБ РФ",
        "tickers": ["MACRO", "IMOEXF"],
        "category": "cbr_rate",
        "sentiment": "neutral",
        "impact_score": 90,
        "shock_level": "HIGH",
        "ts_published_utc": datetime(2026, 6, 15, 10, 0, tzinfo=UTC),  # no candles -> PENDING
        "ts_received_utc": datetime(2026, 6, 15, 10, 0, 5, tzinfo=UTC),
    }

    assert (
        recorder.record_news_events_batch(
            [item_m1, item_h1, item_macro_imoexf],
            now_utc=t0 + timedelta(hours=3),
        )
        == 3
    )

    result = recorder.run_event_study_labeler(now_utc=t0 + timedelta(hours=3))
    assert result == {"checked": 3, "labeled": 2, "still_pending": 1}

    labels = recorder.get_labels_map()
    assert labels["ev-sber-1"] == {
        "price_t0": "200.0000",
        "ret_5m_pct": "2.0000",
        "ret_15m_pct": "5.0000",
        "ret_60m_pct": "-2.5000",
        "vol_spike_15m": "3.5000",
        "labeled_status": "LABELED",
    }
    # 1h fallback honestly leaves 5m/15m/vol_spike as None.
    assert labels["ev-lkoh-1"] == {
        "price_t0": "7000.0000",
        "ret_5m_pct": None,
        "ret_15m_pct": None,
        "ret_60m_pct": "2.0000",
        "vol_spike_15m": None,
        "labeled_status": "LABELED",
    }
    assert labels["ev-macro-1"]["labeled_status"] == "PENDING"

    # Zero-lookahead check: verify primary_ticker resolution on macro+IMOEXF.
    macro_row = next(r for r in store.list_news_events() if r["news_id"] == "ev-macro-1")
    assert macro_row["primary_ticker"] == "IMOEXF"


def test_retention_max_days_and_max_mb(tmp_path: Path) -> None:
    now = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    store = BlackBoxStore(tmp_path / "bb_days", max_days=30, max_mb=512)
    store.append_market_snapshots(
        [
            {"ts_utc": now - timedelta(days=45), "ticker": "SBER", "last_price": "280.00"},
            {"ts_utc": now - timedelta(days=5), "ticker": "SBER", "last_price": "300.00"},
        ],
        now_utc=now,
    )
    rows = store.list_market_snapshots()
    assert len(rows) == 1
    assert rows[0]["last_price"] == Decimal("300.0000")

    # Tiny byte quota forces trimming oldest snapshots.
    tiny_store = BlackBoxStore(tmp_path / "bb_size", max_days=90, max_mb=0.006)
    big_batch = [
        {
            "ts_utc": now - timedelta(minutes=i),
            "ticker": f"TICK{i % 25:02d}",
            "session_phase": "MAIN",
            "last_price": Decimal(f"{100 + i}.1234"),
            "spread_bps": Decimal(f"{i % 20}.5500"),
            "imbalance_ratio": Decimal(f"{(i % 100) / 100:.4f}"),
            "tape_buy_pressure_pct": Decimal(f"{(i * 7) % 100}.2500"),
            "walls_count": i % 5,
            "rvol": Decimal(f"{1 + (i % 4)}.3300"),
            "vwap_dist_pct": Decimal(f"{(i % 15) - 7}.1200"),
            "regime": f"regime_{i % 7}",
            "active_news_shock_score": i % 100,
        }
        for i in range(600)
    ]
    tiny_store.append_market_snapshots(big_batch, now_utc=now)
    remaining = tiny_store.list_market_snapshots(limit=1000)
    assert len(remaining) < len(big_batch)
    if remaining:
        # Newest snapshot survives trimming of oldest rows.
        assert remaining[0]["ts_utc"] == now


def test_stats_category_summary_export_and_secret_redaction(tmp_path: Path) -> None:
    store = BlackBoxStore(tmp_path / "blackbox")
    market_store = MarketStore(tmp_path / "market")
    recorder = BlackBoxRecorder(store, market_store)

    base_ts = datetime(2026, 6, 10, 9, 0, tzinfo=UTC)
    store.upsert_news_events(
        [
            {
                "news_id": "c1",
                "ts_published_utc": base_ts,
                "ts_received_utc": base_ts,
                "primary_source": "MOEX",
                "repost_count": 1,
                "tickers_json": '["SBER"]',
                "primary_ticker": "SBER",
                "category": "dividends",
                "sentiment": "positive",
                "impact_score": 80,
                "shock_level": "HIGH",
                "price_t0": Decimal("300"),
                "ret_5m_pct": Decimal("1.0000"),
                "ret_15m_pct": Decimal("2.0000"),
                "ret_60m_pct": Decimal("4.0000"),
                "vol_spike_15m": Decimal("2.0000"),
                "labeled_status": "LABELED",
                "labeled_at_utc": base_ts + timedelta(hours=2),
                "title": "Div 1",
            },
            {
                "news_id": "c2",
                "ts_published_utc": base_ts + timedelta(minutes=10),
                "ts_received_utc": base_ts + timedelta(minutes=10),
                "primary_source": "ЦРКИ",
                "repost_count": 1,
                "tickers_json": '["LKOH"]',
                "primary_ticker": "LKOH",
                "category": "dividends",
                "sentiment": "positive",
                "impact_score": 82,
                "shock_level": "HIGH",
                "price_t0": Decimal("7000"),
                "ret_5m_pct": Decimal("3.0000"),
                "ret_15m_pct": Decimal("4.0000"),
                "ret_60m_pct": Decimal("6.0000"),
                "vol_spike_15m": Decimal("3.0000"),
                "labeled_status": "LABELED",
                "labeled_at_utc": base_ts + timedelta(hours=2),
                "title": "Div 2",
            },
            {
                "news_id": "c3",
                "ts_published_utc": base_ts + timedelta(minutes=20),
                "ts_received_utc": base_ts + timedelta(minutes=20),
                "primary_source": "RSS",
                "repost_count": 1,
                "tickers_json": '["MACRO"]',
                "primary_ticker": "IMOEX",
                "category": "other",
                "sentiment": "neutral",
                "impact_score": 20,
                "shock_level": "LOW",
                "labeled_status": "PENDING",
                "title": "Pending event",
            },
        ],
        now_utc=base_ts + timedelta(hours=3),
    )

    # Secret redaction in news title.
    secret_tinvest = "t.SuperSecretTokenValue123456"
    secret_openai = "sk-1234567890abcdef1234567890"
    assert recorder.record_news_event(
        {
            "id": "sec-1",
            "title": f"Leak {secret_tinvest} and {secret_openai} Bearer AbCdEfGhIjKlMnOp",
            "primary_source": "test",
            "tickers": ["MACRO"],
            "category": "other",
            "sentiment": "neutral",
            "impact_score": 10,
            "shock_level": "LOW",
            "ts_published_utc": base_ts + timedelta(minutes=30),
            "ts_received_utc": base_ts + timedelta(minutes=30),
        },
        now_utc=base_ts + timedelta(hours=3),
    )
    sec_row = next(r for r in store.list_news_events() if r["news_id"] == "sec-1")
    assert secret_tinvest not in sec_row["title"]
    assert secret_openai not in sec_row["title"]
    assert "AbCdEfGhIjKlMnOp" not in sec_row["title"]
    assert "[REDACTED_TINVEST_TOKEN]" in sec_row["title"]
    assert "[REDACTED_API_KEY]" in sec_row["title"]
    assert sec_row["primary_ticker"] == "IMOEX"

    stats = recorder.get_stats()
    assert stats["enabled"] is True
    assert stats["labeled_count"] == 2
    assert stats["pending_count"] == 2
    assert stats["ml_ready"] is False
    assert "2 из 50" in stats["ml_readiness_note_ru"]

    div_summary = next(c for c in stats["category_summary"] if c["category"] == "dividends")
    assert div_summary == {
        "category": "dividends",
        "count": 2,
        "labeled_count": 2,
        "avg_ret_5m_pct": "2.0000",
        "avg_ret_15m_pct": "3.0000",
        "avg_ret_60m_pct": "5.0000",
    }

    export_path = recorder.export_training_parquet()
    assert export_path.exists()
    with duckdb.connect(":memory:") as con:
        exported = con.execute(
            f"SELECT news_id FROM read_parquet('{export_path.as_posix()}') ORDER BY news_id"
        ).fetchall()
    assert [r[0] for r in exported] == ["c1", "c2"]

    toggled = recorder.set_enabled(False)
    assert toggled["enabled"] is False
    assert recorder.enabled is False


async def test_recorder_async_start_stop(tmp_path: Path) -> None:
    store = BlackBoxStore(tmp_path / "blackbox")
    market_store = MarketStore(tmp_path / "market")
    recorder = BlackBoxRecorder(store, market_store, snapshot_interval_sec=60.0, enabled=False)

    await recorder.start()
    await asyncio.sleep(0.05)
    await recorder.stop()
    await recorder.stop()  # idempotent stop
