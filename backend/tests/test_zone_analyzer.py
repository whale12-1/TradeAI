"""Offline unit tests for Cursor Zone AI analyzer, REST endpoints, and honest closed-market mode."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.intraday import create_intraday_router
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import Candle, Quote, Timeframe
from src.domain.risk_engine import MSK_TZ
from src.domain.zone_analyzer import PATTERN_LABELS_RU, analyze_zone
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub


def _make_bar(
    ticker: str,
    ts: datetime,
    open_p: str,
    high_p: str,
    low_p: str,
    close_p: str,
    volume: str = "1000",
    tf: Timeframe = Timeframe.D1,
) -> Candle:
    return Candle(
        ticker=ticker,
        timeframe=tf,
        ts=ts,
        open=Decimal(open_p),
        high=Decimal(high_p),
        low=Decimal(low_p),
        close=Decimal(close_p),
        volume=Decimal(volume),
    )


def _base_ts() -> datetime:
    return datetime(2026, 3, 1, 10, 0, tzinfo=UTC)


def test_zone_pattern_downtrend_with_poc_and_annotations() -> None:
    t0 = _base_ts()
    bars: list[Candle] = []
    # Build 20 prior bars for EMA/RSI/ATR baseline
    for i in range(20):
        p = Decimal("300")
        bars.append(
            _make_bar(
                "SBER",
                t0 + timedelta(days=i),
                str(p),
                str(p + Decimal("2")),
                str(p - Decimal("2")),
                str(p + Decimal("0.5")),
                "1000",
            )
        )
    # 10 bearish bars forming a clear directional downtrend with massive volume near 280.00
    for j in range(10):
        op = Decimal("300") - Decimal(j * 3)
        cl = op - Decimal("2.5")
        hi = op + Decimal("0.3")
        lo = cl - Decimal("0.3")
        vol = "50000" if (Decimal("279") <= cl <= Decimal("283")) else "1200"
        bars.append(
            _make_bar(
                "SBER",
                t0 + timedelta(days=20 + j),
                str(op),
                str(hi),
                str(lo),
                str(cl),
                vol,
            )
        )

    zone_from = (t0 + timedelta(days=20)).date().isoformat()
    zone_to = (t0 + timedelta(days=29)).date().isoformat()

    analysis = analyze_zone("SBER", Timeframe.D1, zone_from, zone_to, candles=bars)
    assert analysis.bars_count == 10
    assert analysis.pattern_type == "downtrend"
    assert analysis.pattern_label_ru == PATTERN_LABELS_RU["downtrend"]
    assert analysis.change_pct is not None and analysis.change_pct < Decimal("-8")
    assert analysis.close_position_pct is not None and analysis.close_position_pct < Decimal("15")
    assert analysis.volume_poc_price is not None
    # POC must land inside the high-volume price zone [279, 285]
    assert Decimal("278.00") <= analysis.volume_poc_price <= Decimal("286.00")
    assert len(analysis.volume_bins) == 16
    assert analysis.vwap is None  # Daily TF has no intraday VWAP
    assert analysis.ema20 is not None
    assert analysis.rsi14_start is not None and analysis.rsi14_end is not None
    assert analysis.atr14 is not None and analysis.atr14 > Decimal("0")
    assert analysis.move_in_atr is not None and analysis.move_in_atr > Decimal("3")
    assert isinstance(analysis.open, Decimal)
    assert isinstance(analysis.change_rub, Decimal)

    by_kind = {a.kind: a for a in analysis.chart_annotations}
    assert set(by_kind.keys()) == {"poc", "support", "resistance"}
    assert by_kind["poc"].label == "Volume POC"
    assert by_kind["poc"].color == "#f59e0b"
    assert by_kind["support"].label == "Поддержка зоны"
    assert by_kind["support"].color == "#10b981"
    assert by_kind["resistance"].label == "Сопротивление зоны"
    assert by_kind["resistance"].color == "#f43f5e"


def test_zone_pattern_impulse_up() -> None:
    t0 = _base_ts()
    bars = [
        _make_bar(
            "LKOH",
            t0 + timedelta(days=i),
            str(Decimal("7000") + Decimal(i * 40)),
            str(Decimal("7045") + Decimal(i * 40)),
            str(Decimal("6995") + Decimal(i * 40)),
            str(Decimal("7038") + Decimal(i * 40)),
            str(1000 + i * 250),
        )
        for i in range(10)
    ]
    analysis = analyze_zone("LKOH", Timeframe.D1, None, None, candles=bars)
    assert analysis.pattern_type == "impulse_up"
    assert analysis.pattern_label_ru == PATTERN_LABELS_RU["impulse_up"]
    assert analysis.volume_trend == "rising"
    assert analysis.change_pct is not None and analysis.change_pct > Decimal("5")


def test_zone_pattern_consolidation() -> None:
    t0 = _base_ts()
    bars = [
        _make_bar(
            "GMKN",
            t0 + timedelta(days=i),
            "120.00",
            "121.00",
            "119.00",
            "120.40" if i % 2 == 0 else "119.60",
            "1000",
        )
        for i in range(10)
    ]
    analysis = analyze_zone("GMKN", Timeframe.D1, None, None, candles=bars)
    assert analysis.pattern_type == "consolidation"
    assert analysis.pattern_label_ru == PATTERN_LABELS_RU["consolidation"]
    assert analysis.volume_trend == "flat"


def test_zone_pattern_dip_buy() -> None:
    t0 = _base_ts()
    bars = [
        _make_bar(
            "YDEX",
            t0 + timedelta(days=i),
            "3500.00",
            "3515.00",
            "3420.00",
            "3510.00",
            "2000",
        )
        for i in range(8)
    ]
    analysis = analyze_zone("YDEX", Timeframe.D1, None, None, candles=bars)
    assert analysis.pattern_type == "dip_buy"
    assert analysis.pattern_label_ru == PATTERN_LABELS_RU["dip_buy"]
    assert any("нижние" in f for f in analysis.pattern_facts)


def test_zone_pattern_distribution() -> None:
    t0 = _base_ts()
    bars = [
        _make_bar(
            "T",
            t0 + timedelta(days=i),
            "3000.00",
            "3090.00",
            "2990.00",
            "2995.00",
            "2000",
        )
        for i in range(8)
    ]
    analysis = analyze_zone("T", Timeframe.D1, None, None, candles=bars)
    assert analysis.pattern_type == "distribution"
    assert analysis.pattern_label_ru == PATTERN_LABELS_RU["distribution"]
    assert any("верхние" in f for f in analysis.pattern_facts)


def test_zone_pattern_sharp_gap() -> None:
    t0 = _base_ts()
    bars = [
        _make_bar("GAZP", t0 + timedelta(days=0), "150.00", "151.00", "149.00", "150.00", "1000"),
        _make_bar("GAZP", t0 + timedelta(days=1), "150.00", "151.00", "149.50", "150.20", "1000"),
        # +4% sharp gap up
        _make_bar("GAZP", t0 + timedelta(days=2), "156.50", "157.50", "155.80", "156.90", "8000"),
        _make_bar("GAZP", t0 + timedelta(days=3), "156.90", "157.80", "156.20", "157.10", "3000"),
    ]
    analysis = analyze_zone("GAZP", Timeframe.D1, None, None, candles=bars)
    assert analysis.pattern_type == "sharp_gap"
    assert analysis.pattern_label_ru == PATTERN_LABELS_RU["sharp_gap"]
    assert any("гэпы > 1.5%" in f for f in analysis.pattern_facts)


def test_zone_intraday_vwap_and_edge_cases() -> None:
    t0 = datetime(2026, 3, 2, 7, 0, tzinfo=UTC)
    bars = [
        _make_bar(
            "SBER",
            t0 + timedelta(minutes=5 * i),
            str(Decimal("280") + Decimal(i) * Decimal("0.2")),
            str(Decimal("280.5") + Decimal(i) * Decimal("0.2")),
            str(Decimal("279.8") + Decimal(i) * Decimal("0.2")),
            str(Decimal("280.3") + Decimal(i) * Decimal("0.2")),
            str(500 + i * 100),
            tf=Timeframe.M5,
        )
        for i in range(18)
    ]
    analysis = analyze_zone("SBER", Timeframe.M5, None, None, candles=bars)
    assert analysis.vwap is not None
    assert analysis.vwap_dist_pct is not None
    assert analysis.atr14 is not None
    assert analysis.rsi14_end is not None

    # Empty zone
    empty = analyze_zone(
        "SBER",
        Timeframe.D1,
        "2030-01-01",
        "2030-01-10",
        candles=bars,
    )
    assert empty.bars_count == 0
    assert empty.chart_annotations == []
    assert empty.volume_poc_price is None

    # Single bar edge case (high == low)
    flat_single = [_make_bar("SBER", t0, "280.00", "280.00", "280.00", "280.00", "100")]
    single = analyze_zone("SBER", Timeframe.D1, None, None, candles=flat_single)
    assert single.bars_count == 1
    assert single.range_pct == Decimal("0.00")
    assert single.close_position_pct == Decimal("50.00")
    assert single.volume_poc_price == Decimal("280.00")


class _StubMoexClient(MoexIssClient):
    """Offline stub returning fake live quotes to verify closed-market never claims moex_live."""

    async def fetch_live_quotes(self, tickers: list[str]) -> dict[str, Quote]:
        now = datetime.now(tz=UTC)
        return {
            "SBER": Quote(
                ticker="SBER",
                name="Сбербанк",
                sector="Финансы",
                lot_size=10,
                last_price=Decimal("285.50"),
                prev_close=Decimal("284.00"),
                change_abs=Decimal("1.50"),
                change_pct=Decimal("0.53"),
                volume=Decimal("123456"),
                updated_at=now,
            )
        }


class _StubMlService:
    def analyze_analogues(self, ticker: str, **kwargs: Any) -> Any:
        class _Rep:
            summary_ru = f"Найдено 5 исторических аналогов для {ticker}."

        return _Rep()


def _make_hub(
    tmp_path: Path,
    *,
    clock_dt: datetime,
    moex_client: MoexIssClient | None = None,
    allow_live_moex: bool = False,
) -> tuple[MarketHub, MarketStore, Any]:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    store = MarketStore(settings.resolved_market_dir)
    t0 = _base_ts()
    store.upsert_candles(
        Timeframe.D1,
        [
            _make_bar(
                "SBER",
                t0 + timedelta(days=i),
                str(Decimal("280") + Decimal(i)),
                str(Decimal("282") + Decimal(i)),
                str(Decimal("279") + Decimal(i)),
                str(Decimal("281") + Decimal(i)),
                "10000",
            )
            for i in range(25)
        ],
    )
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=moex_client or MoexIssClient(timeout=1.0),
        vault=InMemoryVault(),
        allow_live_moex=allow_live_moex,
        clock=lambda: clock_dt,
    )
    return hub, store, engine


@pytest.mark.asyncio
async def test_honest_closed_market_pauses_ticks_and_simulator_resumes(tmp_path: Path) -> None:
    # Saturday 20:00 MSK (2026-12-19 is Saturday) -> CLOSED
    saturday_20_msk = datetime(2026, 12, 19, 20, 0, tzinfo=MSK_TZ).astimezone(UTC)
    hub, _store, engine = _make_hub(
        tmp_path,
        clock_dt=saturday_20_msk,
        moex_client=_StubMoexClient(),
        allow_live_moex=True,
    )
    try:
        assert hub.get_session_status().is_open is False
        assert hub.simulator_enabled is False
        assert hub.feed_status == "market_closed"

        msg1 = await hub.build_ws_message("SBER", msg_type="tick")
        msg2 = await hub.build_ws_message("SBER", msg_type="tick")

        assert msg1["feed_status"] == "market_closed"
        assert msg1["simulator_enabled"] is False
        assert msg1["session_is_open"] is False
        assert msg1["source"] == "moex_replay"
        assert msg1["source"] != "moex_live"
        assert msg1["tape"] == []
        assert msg2["tape"] == []

        sber1 = next(q for q in msg1["quotes"] if q["ticker"] == "SBER")
        sber2 = next(q for q in msg2["quotes"] if q["ticker"] == "SBER")
        assert sber1["last_price"] == sber2["last_price"]
        assert msg1["orderbook"]["bids"] == msg2["orderbook"]["bids"]

        # Toggle simulator ON -> feed_status == "simulator", ticks & tape resume
        sim_state = hub.set_simulator_enabled(True)
        assert sim_state["simulator_enabled"] is True
        assert sim_state["feed_status"] == "simulator"

        sim_msg1 = await hub.build_ws_message("SBER", msg_type="tick")
        sim_msg2 = await hub.build_ws_message("SBER", msg_type="tick")
        assert sim_msg1["feed_status"] == "simulator"
        assert sim_msg1["source"] == "simulator"
        assert sim_msg1["simulator_enabled"] is True
        assert len(sim_msg1["tape"]) > 0
        sber_sim1 = next(q for q in sim_msg1["quotes"] if q["ticker"] == "SBER")
        sber_sim2 = next(q for q in sim_msg2["quotes"] if q["ticker"] == "SBER")
        assert sber_sim1["last_price"] != sber_sim2["last_price"]
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_weekday_main_session_allows_moex_live(tmp_path: Path) -> None:
    # Wednesday 12:00 MSK -> MAIN (is_open=True)
    wednesday_12_msk = datetime(2026, 12, 16, 12, 0, tzinfo=MSK_TZ).astimezone(UTC)
    hub, _store, engine = _make_hub(
        tmp_path,
        clock_dt=wednesday_12_msk,
        moex_client=_StubMoexClient(),
        allow_live_moex=True,
    )
    try:
        assert hub.get_session_status().is_open is True
        _quotes, src = await hub.refresh_quotes(force_live=True)
        assert src == "moex_live"
        assert hub.feed_status == "moex_live"
    finally:
        engine.dispose()


def test_analyze_zone_and_simulator_endpoints(tmp_path: Path) -> None:
    saturday_20_msk = datetime(2026, 12, 19, 20, 0, tzinfo=MSK_TZ).astimezone(UTC)
    hub, store, engine = _make_hub(tmp_path, clock_dt=saturday_20_msk)
    try:
        app = FastAPI()
        app.include_router(create_intraday_router(hub, store, None, ml_service=_StubMlService()))
        with TestClient(app) as client:
            # Feed status initially market_closed
            fs = client.get("/api/v1/market/feed-status")
            assert fs.status_code == 200
            fs_data = fs.json()
            assert fs_data["feed_status"] == "market_closed"
            assert fs_data["simulator_enabled"] is False
            assert fs_data["is_open"] is False

            # Toggle simulator ON via REST
            sim_on = client.post("/api/v1/market/simulator", json={"enabled": True})
            assert sim_on.status_code == 200
            assert sim_on.json()["simulator_enabled"] is True
            assert sim_on.json()["feed_status"] == "simulator"

            # Analyze zone endpoint
            t0 = _base_ts()
            resp = client.post(
                "/api/v1/market/SBER/analyze-zone",
                json={
                    "timeframe": "1d",
                    "from_ts": (t0 + timedelta(days=5)).date().isoformat(),
                    "to_ts": (t0 + timedelta(days=20)).date().isoformat(),
                },
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["ticker"] == "SBER"
            assert payload["bars_count"] == 16
            assert payload["pattern_type"] == "impulse_up"
            assert len(payload["chart_annotations"]) == 3
            assert payload["cnn_analogues_summary"] == "Найдено 5 исторических аналогов для SBER."

            # Unknown ticker returns 404
            bad = client.post(
                "/api/v1/market/NOPE/analyze-zone",
                json={"timeframe": "1d"},
            )
            assert bad.status_code == 404
    finally:
        engine.dispose()
