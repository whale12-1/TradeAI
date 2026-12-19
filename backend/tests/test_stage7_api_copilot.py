"""Offline Stage 7 integration tests: News/Recorder API, RiskEngine shock, Zone news, Copilot."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai.copilot import (
    ChartContext,
    ChartSelection,
    CopilotChatRequest,
    CopilotService,
    parse_mentions,
)
from src.ai.tools import ALLOWED_TOOLS, FORBIDDEN_TOOL_NAMES, OPENAI_TOOL_SCHEMAS, ToolExecutor
from src.api.routers.news import create_news_router
from src.brokers.paper import PaperBrokerAdapter
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import (
    BrokerMode,
    Candle,
    Orderbook,
    OrderbookLevel,
    OrderSide,
    PortfolioSummary,
    Quote,
    Timeframe,
)
from src.domain.risk_engine import OrderDiffRequest, RiskLimits, evaluate_order_diff
from src.domain.zone_analyzer import analyze_zone
from src.services.orders import OrderDiffService


class FakeNewsRadar:
    """In-memory mock matching the Stage 7 NewsRadarService contract."""

    def __init__(self) -> None:
        now = datetime(2026, 12, 19, 10, 30, tzinfo=UTC)
        self.items: list[dict[str, Any]] = [
            {
                "id": "news-sber-high",
                "title": "Сбербанк рекомендовал рекордные дивиденды",
                "summary": "Набсовет рекомендовал выплатить рекордные дивиденды.",
                "url": "https://www.moex.com/n1",
                "primary_source": "MOEX",
                "sources_list": ["MOEX", "ЦРКИ"],
                "repost_count": 2,
                "tickers": ["SBER"],
                "category": "dividends",
                "sentiment": "BULLISH",
                "impact_score": 88,
                "shock_level": "HIGH",
                "ts_published_utc": (now - timedelta(minutes=8)).isoformat(),
                "ts_received_utc": (now - timedelta(minutes=7)).isoformat(),
            },
            {
                "id": "news-plzl-med",
                "title": "Полюс обновил прогноз добычи золота на год",
                "summary": "Компания повысила ориентир производства.",
                "url": "https://www.e-disclosure.ru/p1",
                "primary_source": "ЦРКИ",
                "sources_list": ["ЦРКИ"],
                "repost_count": 1,
                "tickers": ["PLZL"],
                "category": "earnings",
                "sentiment": "BULLISH",
                "impact_score": 62,
                "shock_level": "MEDIUM",
                "ts_published_utc": (now - timedelta(minutes=45)).isoformat(),
                "ts_received_utc": (now - timedelta(minutes=44)).isoformat(),
            },
        ]
        self.sources: list[dict[str, Any]] = [
            {
                "id": "moex-iss-news",
                "name": "MOEX ISS",
                "source_type": "moex_iss",
                "url": "https://iss.moex.com/iss/sitenews.json",
                "enabled": True,
                "is_builtin": True,
            }
        ]
        self.last_range_call: tuple[str, datetime, datetime, bool, int] | None = None
        self.active_shock: dict[str, Any] | None = {
            "id": "news-sber-high",
            "title": "Сбербанк рекомендовал рекордные дивиденды",
            "sentiment": "BULLISH",
            "impact_score": 88,
            "shock_level": "HIGH",
            "minutes_ago": 8,
            "category": "dividends",
            "tickers": ["SBER"],
            "primary_source": "MOEX",
            "url": "https://www.moex.com/n1",
            "ts_published_utc": (now - timedelta(minutes=8)).isoformat(),
        }
        self.refresh_called = 0
        self.seed_called = 0

    def list_news(
        self,
        *,
        ticker: str | None = None,
        shock_level: str | None = None,
        category: str | None = None,
        hours: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        _ = hours
        out = list(self.items)
        if ticker:
            t = ticker.upper()
            out = [i for i in out if t in i["tickers"] or "MACRO" in i["tickers"]]
        if shock_level:
            s = shock_level.upper()
            out = [i for i in out if i["shock_level"].upper() == s]
        if category:
            c = category.lower()
            out = [i for i in out if i["category"].lower() == c]
        return out[:limit]

    def get_active_shock(
        self,
        ticker: str,
        *,
        window_minutes: int = 30,
        now_utc: datetime | None = None,
    ) -> dict[str, Any] | None:
        _ = (window_minutes, now_utc)
        if self.active_shock and ticker.upper() in self.active_shock.get("tickers", []):
            return dict(self.active_shock)
        return None

    def get_news_in_range(
        self,
        ticker: str,
        from_ts: datetime,
        to_ts: datetime,
        *,
        include_macro: bool = True,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        self.last_range_call = (ticker, from_ts, to_ts, include_macro, limit)
        return [dict(self.items[0])][:limit]

    def get_chart_markers(
        self,
        ticker: str,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        *,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        _ = (from_ts, to_ts)
        return [
            {
                "id": item["id"],
                "ts": item["ts_published_utc"],
                "time_unix": 1766139720,
                "title": item["title"],
                "category": item["category"],
                "sentiment": item["sentiment"],
                "impact_score": item["impact_score"],
                "shock_level": item["shock_level"],
                "repost_count": item["repost_count"],
                "primary_source": item["primary_source"],
                "tickers": item["tickers"],
                "url": item["url"],
                "ret_5m_pct": None,
                "ret_15m_pct": None,
            }
            for item in self.list_news(ticker=ticker, limit=limit)
        ]

    async def refresh_now(self) -> dict[str, Any]:
        self.refresh_called += 1
        return {"sources_checked": len(self.sources), "new_items": 1, "updated_items": 0}

    def seed_demo_news(self) -> dict[str, Any]:
        self.seed_called += 1
        return {"inserted": len(self.items), "updated": 0}

    def list_sources(self) -> list[dict[str, Any]]:
        return list(self.sources)

    def add_source(
        self,
        *,
        name: str,
        source_type: str,
        url: str,
        enabled: bool = True,
    ) -> dict[str, Any]:
        if "127.0.0.1" in url or "localhost" in url:
            raise ValueError("SSRF blocked: private or loopback URL is forbidden")
        created = {
            "id": f"src-{len(self.sources) + 1}",
            "name": name,
            "source_type": source_type,
            "url": url,
            "enabled": enabled,
            "is_builtin": False,
        }
        self.sources.append(created)
        return created

    def toggle_source(self, source_id: str, enabled: bool) -> dict[str, Any]:
        for src in self.sources:
            if src["id"] == source_id:
                src["enabled"] = enabled
                return dict(src)
        raise KeyError(source_id)

    def delete_source(self, source_id: str) -> None:
        for idx, src in enumerate(self.sources):
            if src["id"] == source_id:
                if src["is_builtin"]:
                    raise ValueError("Cannot delete built-in source")
                del self.sources[idx]
                return
        raise KeyError(source_id)


class FakeRecorder:
    """In-memory mock matching the Stage 7 BlackBoxRecorder contract."""

    def __init__(self) -> None:
        self.enabled = True
        self.recorded_batches: list[list[Any]] = []
        self.label_runs = 0
        self.labels_map: dict[str, dict[str, Any]] = {
            "news-sber-high": {
                "price_t0": "280.0000",
                "ret_5m_pct": "1.2500",
                "ret_15m_pct": "2.1000",
                "ret_60m_pct": "2.8000",
                "vol_spike_15m": "3.4000",
                "labeled_status": "LABELED",
            }
        }

    def get_labels_map(self) -> dict[str, dict[str, Any]]:
        return dict(self.labels_map)

    def record_news_events_batch(self, items: list[Any]) -> int:
        self.recorded_batches.append(list(items))
        return len(items)

    def run_event_study_labeler(self) -> dict[str, Any]:
        self.label_runs += 1
        return {"checked": 2, "labeled": 1, "still_pending": 1}

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        self.enabled = enabled
        return self.get_stats()

    def get_stats(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "market_snapshots_count": 42,
            "news_events_count": 10,
            "labeled_count": 4,
            "pending_count": 6,
            "disk_bytes": 24576,
            "disk_kb": 24.0,
            "disk_mb": 0.02,
            "max_days": 90,
            "max_mb": 512,
            "ml_ready": False,
            "ml_readiness_note_ru": "Накоплено 4 из 50 размеченных событий.",
            "category_summary": [
                {
                    "category": "dividends",
                    "count": 2,
                    "labeled_count": 2,
                    "avg_ret_5m_pct": "1.25",
                    "avg_ret_15m_pct": "2.10",
                    "avg_ret_60m_pct": "2.80",
                }
            ],
            "last_snapshot_at": "2026-12-19T10:29:00+00:00",
            "last_labeled_at": "2026-12-19T10:30:00+00:00",
        }


def _make_candles() -> list[Candle]:
    base = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
    bars: list[Candle] = []
    for i in range(12):
        o = Decimal("280.00") + Decimal(i) * Decimal("0.50")
        bars.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.M5,
                ts=base + timedelta(minutes=i * 5),
                open=o,
                high=o + Decimal("1.00"),
                low=o - Decimal("0.40"),
                close=o + Decimal("0.40"),
                volume=Decimal("10000"),
            )
        )
    return bars


class FakeMarketHub:
    def __init__(self, session_factory: Any) -> None:
        self.active_mode = BrokerMode.PAPER
        self.active_broker = PaperBrokerAdapter(session_factory)
        self._candles = _make_candles()

    async def get_portfolio(self) -> PortfolioSummary:
        return await self.active_broker.get_portfolio()

    async def refresh_quotes(self) -> tuple[list[Quote], datetime]:
        quotes = await self.get_tickers()
        return quotes, datetime(2026, 12, 19, 10, 30, tzinfo=UTC)

    async def get_tickers(self) -> list[Quote]:
        now = datetime(2026, 12, 19, 10, 30, tzinfo=UTC)
        return [
            Quote(
                ticker="SBER",
                name="Сбербанк",
                sector="Финансы",
                lot_size=10,
                last_price=Decimal("285.00"),
                change_pct=Decimal("1.50"),
                volume=Decimal("500000"),
                updated_at=now,
            ),
            Quote(
                ticker="PLZL",
                name="Полюс",
                sector="Металлургия",
                lot_size=1,
                last_price=Decimal("1400.00"),
                change_pct=Decimal("0.40"),
                volume=Decimal("100000"),
                updated_at=now,
            ),
        ]

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 120) -> list[Candle]:
        _ = (ticker, timeframe)
        return self._candles[-limit:]

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        _ = depth
        return Orderbook(
            ticker=ticker,
            bids=[
                OrderbookLevel(
                    price=Decimal("284.90"),
                    quantity=50,
                    total_rub=Decimal("14245.00"),
                )
            ],
            asks=[
                OrderbookLevel(
                    price=Decimal("285.10"),
                    quantity=40,
                    total_rub=Decimal("11404.00"),
                )
            ],
            spread_abs=Decimal("0.20"),
            spread_pct=Decimal("0.07"),
            source="mock",
            updated_at=datetime(2026, 12, 19, 10, 30, tzinfo=UTC),
        )

    def push_order_update(self, event: Any) -> None:
        _ = event


class FakeMlService:
    def analyze_analogues(
        self,
        ticker: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        top_k: int = 15,
        preview_count: int = 5,
    ) -> dict[str, Any]:
        _ = (start_date, end_date, top_k, preview_count)
        return {
            "ticker": ticker,
            "mode": "feature_fallback",
            "matches": [
                {"ticker": ticker, "date": "2026-05-10", "similarity_pct": "91.20"},
            ],
            "horizons": [
                {
                    "horizon_days": 5,
                    "positive_pct": "66.70",
                    "p10_pct": "-1.50",
                    "p50_pct": "2.10",
                    "p90_pct": "4.80",
                    "median_mae_pct": "-0.90",
                }
            ],
        }

    def get_regimes(self) -> list[Any]:
        return []

    def get_ticker_regime(self, ticker: str) -> Any | None:
        _ = ticker
        return None

    def analyze_stop_noise(
        self,
        ticker: str,
        stop_loss: Decimal,
        *,
        entry_price: Decimal | None = None,
        side: str = "buy",
    ) -> Any:
        _ = (ticker, stop_loss, entry_price, side)
        return None

    def analyze_portfolio_correlations(
        self,
        tickers: list[str],
        *,
        weights_by_ticker: dict[str, float] | None = None,
        window_days: int = 60,
    ) -> Any:
        _ = (tickers, weights_by_ticker, window_days)
        return None


def _make_session_factory(tmp_path: Path) -> Any:
    engine = create_sqlite_engine(tmp_path / "stage7_test.db")
    init_sqlite_db(engine)
    return make_session_factory(engine)


def test_news_and_recorder_rest_endpoints() -> None:
    radar = FakeNewsRadar()
    recorder = FakeRecorder()
    app = FastAPI()
    app.include_router(create_news_router(radar, recorder))
    client = TestClient(app)

    # GET /api/v1/news enriches items with Event-Study labels
    res = client.get("/api/v1/news?ticker=SBER")
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 1
    assert data["items"][0]["id"] == "news-sber-high"
    assert data["items"][0]["ret_5m_pct"] == "1.2500"
    assert data["items"][0]["ret_15m_pct"] == "2.1000"
    assert data["items"][0]["labeled_status"] == "LABELED"

    # GET /api/v1/news/chart-markers/{ticker} enriches markers & validates dates
    m_res = client.get(
        "/api/v1/news/chart-markers/SBER",
        params={"from_ts": "2026-12-19T08:00:00", "to_ts": "2026-12-19T12:00:00Z"},
    )
    assert m_res.status_code == 200
    m_data = m_res.json()
    assert m_data["markers"][0]["ret_5m_pct"] == "1.2500"
    assert m_data["markers"][0]["ret_15m_pct"] == "2.1000"

    bad_ts = client.get("/api/v1/news/chart-markers/SBER?from_ts=not-a-date")
    assert bad_ts.status_code == 400

    # POST /api/v1/news/refresh triggers recorder batch & labeler
    r_res = client.post("/api/v1/news/refresh")
    assert r_res.status_code == 200
    assert radar.refresh_called == 1
    assert len(recorder.recorded_batches) == 1
    assert recorder.label_runs == 1
    assert r_res.json()["labeling"]["labeled"] == 1

    # POST /api/v1/news/seed-demo triggers recorder + returns stats
    s_res = client.post("/api/v1/news/seed-demo")
    assert s_res.status_code == 200
    s_data = s_res.json()
    assert radar.seed_called == 1
    assert recorder.label_runs == 2
    assert s_data["recorded"] == 2
    assert s_data["items_count"] == 2
    assert s_data["stats"]["labeled_count"] == 4

    # Sources CRUD + SSRF 400 + 404 + builtin delete 400
    assert client.get("/api/v1/news/sources").json()["count"] == 1

    ssrf_res = client.post(
        "/api/v1/news/sources",
        json={"name": "Bad", "source_type": "rss", "url": "http://127.0.0.1/rss"},
    )
    assert ssrf_res.status_code == 400

    add_res = client.post(
        "/api/v1/news/sources",
        json={"name": "Good RSS", "source_type": "rss", "url": "https://example.com/rss"},
    )
    assert add_res.status_code == 200
    new_id = add_res.json()["id"]

    tog_res = client.put(f"/api/v1/news/sources/{new_id}", json={"enabled": False})
    assert tog_res.status_code == 200
    assert tog_res.json()["enabled"] is False

    assert client.put("/api/v1/news/sources/missing", json={"enabled": False}).status_code == 404
    assert client.delete("/api/v1/news/sources/missing").status_code == 404
    assert client.delete("/api/v1/news/sources/moex-iss-news").status_code == 400
    assert client.delete(f"/api/v1/news/sources/{new_id}").status_code == 200

    # Recorder endpoints
    st_res = client.get("/api/v1/recorder/status")
    assert st_res.status_code == 200
    assert st_res.json()["market_snapshots_count"] == 42

    rec_tog = client.post("/api/v1/recorder/toggle", json={"enabled": False})
    assert rec_tog.status_code == 200
    assert rec_tog.json()["enabled"] is False

    lbl_res = client.post("/api/v1/recorder/label-now")
    assert lbl_res.status_code == 200
    assert lbl_res.json()["labeled"] == 1
    assert recorder.label_runs == 3


@pytest.mark.asyncio
async def test_risk_engine_and_order_diff_active_news_shock(tmp_path: Path) -> None:
    session_factory = _make_session_factory(tmp_path)
    hub = FakeMarketHub(session_factory)
    radar = FakeNewsRadar()

    portfolio = await hub.get_portfolio()
    limits = RiskLimits()
    req = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        lots=1,
        entry_price=Decimal("285.00"),
        stop_loss=Decimal("275.00"),
        take_profit=Decimal("305.00"),
    )

    ev_clean = evaluate_order_diff(req, portfolio, limits)
    assert ev_clean.active_news_shock is None
    assert not any(c.code == "ACTIVE_NEWS_SHOCK" for c in ev_clean.checks)

    shock = radar.get_active_shock("SBER")
    assert shock is not None
    ev_shock = evaluate_order_diff(req, portfolio, limits, active_news_shock=shock)
    assert ev_shock.active_news_shock is not None
    assert ev_shock.verdict == "WARN"
    shock_check = next(c for c in ev_shock.checks if c.code == "ACTIVE_NEWS_SHOCK")
    assert shock_check.severity == "WARN"
    assert "Свежий новостной шок 8 мин назад" in shock_check.message
    assert "Сбербанк рекомендовал рекордные дивиденды" in shock_check.message
    assert shock_check.details is not None
    assert shock_check.details["sentiment"] == "BULLISH"
    assert shock_check.details["impact_score"] == 88

    # End-to-end through OrderDiffService persistence (no SQLite schema migration required)
    service = OrderDiffService(cast(Any, hub), session_factory, news_radar=radar)
    draft = await service.create_diff(req, now_utc=datetime(2026, 12, 19, 10, 30, tzinfo=UTC))
    assert draft.active_news_shock is not None
    assert draft.active_news_shock["id"] == "news-sber-high"
    assert any(c.code == "ACTIVE_NEWS_SHOCK" and c.severity == "WARN" for c in draft.checks)

    fetched = service.get_diff(draft.id)
    assert fetched is not None
    assert fetched.active_news_shock is not None
    assert fetched.active_news_shock["title"] == "Сбербанк рекомендовал рекордные дивиденды"


@pytest.mark.asyncio
async def test_zone_analyzer_and_copilot_news_recorder_and_single_disclaimer(
    tmp_path: Path,
) -> None:
    # Pure domain ZoneAnalysis accepts related_news cleanly
    candles = _make_candles()
    zone = analyze_zone(
        "SBER",
        Timeframe.M5,
        candles[0].ts,
        candles[-1].ts,
        candles=candles,
        related_news=[{"id": "n1", "title": "Тест новость"}],
    )
    assert zone.related_news == [{"id": "n1", "title": "Тест новость"}]

    # Mentions parser
    pm = parse_mentions("что по @news и @новости @PLZL и @recorder @архив?")
    assert pm.wants_news is True
    assert pm.wants_recorder is True
    assert pm.tickers == ["PLZL"]

    # ToolExecutor + CopilotService integration
    session_factory = _make_session_factory(tmp_path)
    hub = FakeMarketHub(session_factory)
    radar = FakeNewsRadar()
    recorder = FakeRecorder()
    ml = FakeMlService()
    orders = OrderDiffService(cast(Any, hub), session_factory, news_radar=radar)

    copilot = CopilotService(
        session_factory=session_factory,
        market_hub=hub,
        order_service=orders,
        ml_service=ml,
        news_radar=radar,
        recorder=recorder,
    )

    # @news market-wide
    news_resp = await copilot.chat(
        CopilotChatRequest(message="что по новостям @news?", active_ticker="SBER")
    )
    tools_called = [t.tool for t in news_resp.assistant_message.tool_trace]
    assert tools_called == ["get_news_radar"]
    assert "Сбербанк рекомендовал рекордные дивиденды" in news_resp.assistant_message.content
    assert "Полюс обновил прогноз добычи золота на год" in news_resp.assistant_message.content
    assert "ИИР" in news_resp.assistant_message.content

    # @PLZL @news filtered
    plzl_resp = await copilot.chat(
        CopilotChatRequest(message="есть ли новости по @PLZL @news?", active_ticker="SBER")
    )
    assert "Полюс обновил прогноз добычи золота на год" in plzl_resp.assistant_message.content
    assert "Сбербанк рекомендовал рекордные дивиденды" not in plzl_resp.assistant_message.content

    # @recorder
    rec_resp = await copilot.chat(
        CopilotChatRequest(message="статус чёрного ящика @recorder", active_ticker="SBER")
    )
    assert [t.tool for t in rec_resp.assistant_message.tool_trace] == ["get_blackbox_status"]
    assert "42" in rec_resp.assistant_message.content
    assert "ИИР" in rec_resp.assistant_message.content

    # @selection with related_news AND analogues -> SINGLE disclaimer (no double ИИР!)
    chart_ctx = ChartContext(
        ticker="SBER",
        timeframe="5m",
        selection=ChartSelection.model_validate(
            {
                "from": candles[0].ts.isoformat(),
                "to": candles[-1].ts.isoformat(),
                "bars_count": len(candles),
            }
        ),
    )
    sel_resp = await copilot.chat(
        CopilotChatRequest(
            message="разбери выделение @selection",
            active_ticker="SBER",
            timeframe="5m",
            chart_context=chart_ctx,
        )
    )
    assert radar.last_range_call is not None
    req_ticker, req_from, req_to, req_macro, _ = radar.last_range_call
    assert req_ticker == "SBER"
    assert req_from == candles[0].ts - timedelta(minutes=15)
    assert req_to == candles[-1].ts
    assert req_macro is True

    sel_text = sel_resp.assistant_message.content
    assert "Сбербанк рекомендовал рекордные дивиденды" in sel_text
    assert "Новостной фон в диапазоне" in sel_text
    assert "impact 88" in sel_text
    assert "ML-аналоги SBER" in sel_text
    assert sel_text.count("ИИР") == 1, f"Expected single IIR disclaimer, got: {sel_text}"

    # Verify ToolExecutor AI-to-Money wall remains intact
    schema_names = {item["function"]["name"] for item in OPENAI_TOOL_SCHEMAS}
    assert schema_names == ALLOWED_TOOLS
    assert "get_news_radar" in ALLOWED_TOOLS
    assert "get_blackbox_status" in ALLOWED_TOOLS

    executor = ToolExecutor(
        market_hub=hub,
        order_service=orders,
        news_radar=radar,
        recorder=recorder,
    )
    for forbidden in sorted(FORBIDDEN_TOOL_NAMES):
        res = await executor.execute(forbidden, {})
        assert res.trace.status == "blocked"
