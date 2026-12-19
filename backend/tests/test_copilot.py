"""Tests for AI Copilot @-mentions, fallback router, AI-to-Money Wall, LLM loop, and history."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai.copilot import CopilotChatRequest, CopilotService, parse_mentions
from src.ai.tools import ToolExecutor
from src.api.routers.copilot import create_copilot_router
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import Candle, Timeframe
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffService


@dataclass
class FakeTarget:
    provider: str
    base_url: str
    model: str
    api_key: str | None = None
    supports_vision: bool = False


class FakeModelHub:
    def __init__(self, target: FakeTarget | None) -> None:
        self._target = target

    def get_inference_target(self) -> FakeTarget | None:
        return self._target


def _seed_store(market_dir: Path) -> MarketStore:
    store = MarketStore(market_dir)
    base_ts = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    candles: list[Candle] = []
    for idx in range(60):
        px = Decimal("280.00") + Decimal(idx) * Decimal("0.10")
        candles.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.D1,
                ts=base_ts + timedelta(days=idx),
                open=px - Decimal("0.50"),
                high=px + Decimal("1.00"),
                low=px - Decimal("1.00"),
                close=px,
                volume=Decimal("1000000"),
            )
        )
    candles.append(
        Candle(
            ticker="LKOH",
            timeframe=Timeframe.D1,
            ts=base_ts + timedelta(days=59),
            open=Decimal("7000.00"),
            high=Decimal("7100.00"),
            low=Decimal("6980.00"),
            close=Decimal("7050.00"),
            volume=Decimal("250000"),
        )
    )
    candles.append(
        Candle(
            ticker="T",
            timeframe=Timeframe.D1,
            ts=base_ts + timedelta(days=59),
            open=Decimal("3200.00"),
            high=Decimal("3250.00"),
            low=Decimal("3180.00"),
            close=Decimal("3220.00"),
            volume=Decimal("150000"),
        )
    )
    store.upsert_candles(Timeframe.D1, candles)
    return store


def _build_env(tmp_path: Path) -> tuple[Any, MarketHub, OrderDiffService, Any]:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    store = _seed_store(settings.resolved_market_dir)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=MoexIssClient(timeout=1.0),
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    orders = OrderDiffService(hub, sf)
    return engine, hub, orders, sf


def test_parse_mentions_aliases_and_dedupe() -> None:
    parsed = parse_mentions(
        "разбери @SBER @sber @портфель и @риски со @стакан и @журнал",
        explicit_mentions=["@LKOH", "@portfolio"],
    )
    assert parsed.tickers == ["SBER", "LKOH"]
    assert parsed.wants_portfolio is True
    assert parsed.wants_risk is True
    assert parsed.wants_orderbook is True
    assert parsed.wants_journal is True
    assert parsed.raw.count("@SBER") == 1
    assert parsed.raw.count("@portfolio") == 1


async def test_ai_to_money_wall_blocks_forbidden_tools(tmp_path: Path) -> None:
    engine, hub, orders, _sf = _build_env(tmp_path)
    try:
        executor = ToolExecutor(market_hub=hub, order_service=orders)
        res = await executor.execute("place_order", {"ticker": "SBER", "side": "buy", "lots": 1})
        assert res.trace.status == "blocked"
        assert res.payload.get("blocked") is True
        assert orders.list_trades() == []
    finally:
        engine.dispose()


async def test_copilot_fallback_scenarios_and_history_hydration(tmp_path: Path) -> None:
    engine, hub, orders, sf = _build_env(tmp_path)
    try:
        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            model_hub=None,
        )

        # Portfolio analysis
        p_resp = await copilot.chat(CopilotChatRequest(message="разбери @portfolio"))
        assert p_resp.assistant_message.provider == "fallback_deterministic"
        assert any(t.tool == "get_portfolio_summary" for t in p_resp.assistant_message.tool_trace)

        # Risk settings
        r_resp = await copilot.chat(CopilotChatRequest(message="проверь мои лимиты @risk"))
        assert any(t.tool == "get_risk_settings" for t in r_resp.assistant_message.tool_trace)

        # Ticker snapshot
        s_resp = await copilot.chat(CopilotChatRequest(message="покажи стакан и уровни @SBER"))
        assert any(t.tool == "get_ticker_snapshot" for t in s_resp.assistant_message.tool_trace)
        assert "ИИР" in s_resp.assistant_message.content

        # Order draft with comma decimal risk & stop-loss (must create DRAFT only!)
        d_resp = await copilot.chat(
            CopilotChatRequest(
                message="собери заявку на покупку @LKOH с риском 1,5% и стопом 6800",
                active_ticker="SBER",
            )
        )
        diff = d_resp.assistant_message.order_diff
        assert diff is not None
        assert diff["status"] == "DRAFT"
        assert diff["ticker"] == "LKOH"
        assert orders.list_trades() == []  # Never executed directly!

        # Vision metadata fallback note
        v_resp = await copilot.chat(
            CopilotChatRequest(
                message="разбери график",
                active_ticker="SBER",
                screenshot_base64="AAAA",
            )
        )
        assert "Vision" in v_resp.assistant_message.content

        # History hydrates live order_diff status and raw base64 is NOT stored
        history = copilot.get_history()
        assert len(history) == 10
        assert any(m.order_diff is not None and m.order_diff["id"] == diff["id"] for m in history)

        # Clear history preserves order_diffs
        deleted = copilot.clear_history()
        assert deleted == 10
        assert copilot.get_history() == []
        assert orders.get_diff(diff["id"]) is not None
    finally:
        engine.dispose()


async def test_llm_tool_calling_loop_and_vision_payload(tmp_path: Path) -> None:
    engine, hub, orders, sf = _build_env(tmp_path)
    recorded_payloads: list[dict[str, Any]] = []

    def llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        recorded_payloads.append(body)
        if len(recorded_payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call-1",
                                        "type": "function",
                                        "function": {
                                            "name": "get_risk_settings",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Лимиты проверены: Kill Switch выключен.",
                        }
                    }
                ]
            },
        )

    try:
        target = FakeTarget(
            provider="local_gguf",
            base_url="http://127.0.0.1:18080/v1",
            model="Qwen2.5-VL-7B",
            supports_vision=True,
        )
        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            model_hub=FakeModelHub(target),
            llm_transport=httpx.MockTransport(llm_handler),
        )
        resp = await copilot.chat(
            CopilotChatRequest(
                message="проверь @risk",
                active_ticker="SBER",
                screenshot_base64="iVBORw0KGgo=",
            )
        )
        assert resp.assistant_message.provider == "local_gguf"
        assert len(recorded_payloads) == 2
        user_content = recorded_payloads[0]["messages"][1]["content"]
        assert isinstance(user_content, list)
        assert any(part.get("type") == "image_url" for part in user_content)
        assert any(t.tool == "get_risk_settings" for t in resp.assistant_message.tool_trace)

        # Router smoke test
        app = FastAPI()
        app.include_router(create_copilot_router(copilot))
        client = TestClient(app)
        assert client.get("/api/v1/copilot/history").status_code == 200
        del_resp = client.delete("/api/v1/copilot/history")
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] == 2
    finally:
        engine.dispose()


async def test_llm_error_falls_back_gracefully(tmp_path: Path) -> None:
    engine, hub, orders, sf = _build_env(tmp_path)
    try:
        target = FakeTarget(
            provider="cloud_byok",
            base_url="https://unreachable.invalid/v1",
            model="gpt-4o-mini",
        )

        def fail_handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            model_hub=FakeModelHub(target),
            llm_transport=httpx.MockTransport(fail_handler),
        )
        resp = await copilot.chat(CopilotChatRequest(message="разбери @portfolio"))
        assert resp.assistant_message.provider == "fallback_deterministic"
        assert "временно недоступна" in resp.assistant_message.content
    finally:
        engine.dispose()
