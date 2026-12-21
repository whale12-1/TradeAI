"""Stage 8 tests: ModuleRegistry, StorageManager, Copilot tool gating, workspaces, API router."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai.copilot import CopilotChatRequest, CopilotService
from src.ai.tools import (
    ALLOWED_TOOLS,
    OPENAI_TOOL_SCHEMAS,
    RESERVED_FUTURE_TOOL_MODULES,
    TOOL_METADATA,
    TOOL_MODULE_MAP,
    ToolExecutor,
    get_active_tool_schemas,
)
from src.api.routers.modules import create_modules_router
from src.core.config import Settings
from src.core.modules import (
    CORE_COPILOT_TOOLS,
    MODULES,
    PROFILES,
    ModuleRegistry,
    UnknownModuleError,
    UnknownProfileError,
    WorkspaceConstraintError,
)
from src.core.storage import StorageManager, UnsafeStoragePathError, format_bytes_ru
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import Candle, Timeframe
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffService


@dataclass
class _FakeTarget:
    provider: str
    base_url: str
    model: str
    api_key: str | None = None
    supports_vision: bool = False


class _FakeModelHub:
    def __init__(self, target: _FakeTarget | None) -> None:
        self._target = target

    def get_inference_target(self) -> _FakeTarget | None:
        return self._target


def _build_registry(tmp_path: Path) -> tuple[ModuleRegistry, StorageManager, Any, Any]:
    db_path = tmp_path / "tradecursor.db"
    engine = create_sqlite_engine(db_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    registry = ModuleRegistry(sf)
    storage = StorageManager(tmp_path, registry)
    return registry, storage, engine, sf


def _seed_market_hub(tmp_path: Path, sf: Any) -> tuple[MarketHub, OrderDiffService]:
    settings = Settings(data_dir=tmp_path)
    store = MarketStore(settings.resolved_market_dir)
    base_ts = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    candles = [
        Candle(
            ticker="SBER",
            timeframe=Timeframe.D1,
            ts=base_ts + timedelta(days=idx),
            open=Decimal("280.00"),
            high=Decimal("282.00"),
            low=Decimal("279.00"),
            close=Decimal("281.00"),
            volume=Decimal("100000"),
        )
        for idx in range(30)
    ]
    store.upsert_candles(Timeframe.D1, candles)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=MoexIssClient(timeout=1.0),
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    orders = OrderDiffService(hub, sf)
    return hub, orders


def test_registry_profiles_toggle_and_brokers(tmp_path: Path) -> None:
    registry, storage, engine, _ = _build_registry(tmp_path)
    try:
        assert len(MODULES) == 10
        assert len(PROFILES) == 4

        status = registry.list_status(storage_manager=storage)
        broker_statuses = {b["id"]: b["status"] for b in status["broker_adapters"]}
        assert broker_statuses == {
            "paper": "active",
            "tinvest": "configurable",
            "alor": "roadmap",
            "finam": "roadmap",
            "quik_bridge": "roadmap",
        }

        expected_profiles = {
            "intraday": {"intraday_micro", "market_table", "conditional_orders", "news_blackbox"},
            "swing": {"market_table", "conditional_orders", "news_blackbox", "ml_xray"},
            "bonds_investor": {"market_table", "bonds_yield", "news_blackbox"},
            "quik_pro": {m.id for m in MODULES},
        }
        for profile_id, expected_enabled in expected_profiles.items():
            res = registry.apply_profile(profile_id, storage_manager=storage)
            assert res["active_profile"] == profile_id
            assert registry.get_active_profile() == profile_id
            assert registry.enabled_module_ids() == expected_enabled
            for mod in res["modules"]:
                assert mod["enabled"] is (mod["id"] in expected_enabled)

        # Customizing breaks preset match -> active_profile becomes None.
        toggled = registry.toggle_module("python_sdk", False)
        assert toggled["enabled"] is False
        assert toggled["active_profile"] is None
        assert registry.is_enabled("python_sdk") is False

        # Flipping back without explicit boolean re-enables and matches quik_pro again.
        toggled_back = registry.toggle_module("python_sdk")
        assert toggled_back["enabled"] is True
        assert toggled_back["active_profile"] == "quik_pro"

        # Invalid ids raise domain exceptions.
        with pytest.raises(UnknownModuleError):
            registry.is_enabled("no_such_module")
        with pytest.raises(UnknownProfileError):
            registry.apply_profile("no_such_profile")
    finally:
        engine.dispose()


def test_tool_module_map_and_dynamic_filtering(tmp_path: Path) -> None:
    schema_names = {str((s.get("function") or {}).get("name") or "") for s in OPENAI_TOOL_SCHEMAS}
    assert schema_names == ALLOWED_TOOLS
    assert set(TOOL_MODULE_MAP.keys()) == schema_names
    assert set(CORE_COPILOT_TOOLS) == {k for k, v in TOOL_MODULE_MAP.items() if v is None}
    assert RESERVED_FUTURE_TOOL_MODULES == {}
    assert TOOL_MODULE_MAP["get_market_screener"] == "market_table"
    assert TOOL_MODULE_MAP["get_bonds_screener"] == "bonds_yield"
    assert set(TOOL_METADATA.keys()) == schema_names | set(RESERVED_FUTURE_TOOL_MODULES.keys())

    # Backward compatibility: None returns all schemas.
    assert len(get_active_tool_schemas(None)) == len(OPENAI_TOOL_SCHEMAS)

    # Even with zero modules enabled, all Core tools remain active.
    core_only = {
        str((s.get("function") or {}).get("name") or "") for s in get_active_tool_schemas(set())
    }
    assert core_only == set(CORE_COPILOT_TOOLS)

    registry, storage, engine, _ = _build_registry(tmp_path)
    try:
        bonds_status = registry.apply_profile("bonds_investor", storage_manager=storage)
        bonds_schemas = get_active_tool_schemas(registry.enabled_module_ids())
        bonds_schema_names = {
            str((s.get("function") or {}).get("name") or "") for s in bonds_schemas
        }
        assert set(CORE_COPILOT_TOOLS).issubset(bonds_schema_names)
        assert "get_news_radar" in bonds_schema_names
        assert "get_intraday_scanner" not in bonds_schema_names
        assert "analyze_position_analogues" not in bonds_schema_names

        quik_status = registry.apply_profile("quik_pro", storage_manager=storage)
        quik_schemas = get_active_tool_schemas(registry.enabled_module_ids())
        assert len(bonds_schemas) < len(quik_schemas)
        assert len(quik_schemas) == len(OPENAI_TOOL_SCHEMAS)
        assert (
            bonds_status["active_copilot_tools_count"] < quik_status["active_copilot_tools_count"]
        )
        assert quik_status["active_copilot_tools_count"] == quik_status["total_copilot_tools_count"]
        assert quik_status["total_copilot_tools_count"] == (
            len(CORE_COPILOT_TOOLS) + sum(len(m.copilot_tools) for m in MODULES)
        )
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_copilot_service_filters_llm_tools_and_blocks_disabled_calls(tmp_path: Path) -> None:
    registry, _, engine, sf = _build_registry(tmp_path)
    hub, orders = _seed_market_hub(tmp_path, sf)
    try:
        registry.apply_profile("bonds_investor")
        seen_tools_by_call: list[list[str]] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            sent_names = [str(t["function"]["name"]) for t in body.get("tools", [])]
            seen_tools_by_call.append(sent_names)
            if len(seen_tools_by_call) == 1:
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "tool_calls": [
                                        {
                                            "id": "call-1",
                                            "type": "function",
                                            "function": {
                                                "name": "get_intraday_scanner",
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
                    "choices": [{"message": {"role": "assistant", "content": "Модуль выключен."}}]
                },
            )

        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            model_hub=_FakeModelHub(
                _FakeTarget(provider="mock", base_url="http://mock.local/v1", model="test")
            ),
            module_registry=registry,
            llm_transport=httpx.MockTransport(_handler),
        )
        budget = copilot.get_tool_budget_summary()
        assert budget["active_profile"] == "bonds_investor"
        assert budget["active_llm_tools_count"] < budget["total_llm_tools_count"]
        assert "get_portfolio_summary" in budget["active_llm_tools"]
        assert "get_intraday_scanner" not in budget["active_llm_tools"]

        resp = await copilot.chat(CopilotChatRequest(message="покажи радар"))
        assert len(seen_tools_by_call) >= 1
        assert "get_intraday_scanner" not in seen_tools_by_call[0]
        assert "get_portfolio_summary" in seen_tools_by_call[0]
        assert resp.assistant_message.tool_trace[0].status == "blocked"
        assert "intraday_micro" in resp.assistant_message.tool_trace[0].summary

        # ToolExecutor direct check: disabled module blocked, core tool works.
        executor = ToolExecutor(market_hub=hub, order_service=orders)
        blocked = await executor.execute(
            "get_account_xray_audit", {}, enabled_modules=registry.enabled_module_ids()
        )
        assert blocked.trace.status == "blocked"
        ok = await executor.execute(
            "get_risk_settings", {}, enabled_modules=registry.enabled_module_ids()
        )
        assert ok.trace.status == "ok"

        # Switching to quik_pro makes full schema list available immediately.
        registry.apply_profile("quik_pro")
        quik_budget = copilot.get_tool_budget_summary()
        assert quik_budget["active_llm_tools_count"] == quik_budget["total_llm_tools_count"]
    finally:
        engine.dispose()


def test_storage_usage_safe_purge_and_traversal_guards(tmp_path: Path) -> None:
    registry, storage, engine, _ = _build_registry(tmp_path)
    try:
        db_file = tmp_path / "tradecursor.db"
        env_file = tmp_path / ".env"
        env_file.write_text("SECRET=123\n", encoding="utf-8")
        assert db_file.exists()

        # Populate files for intraday_micro, news_blackbox, ml_xray.
        market_dir = tmp_path / "market"
        market_dir.mkdir(parents=True, exist_ok=True)
        (market_dir / "candles_1m.parquet").write_bytes(b"a" * 2048)
        (market_dir / "candles_5m.parquet").write_bytes(b"b" * 1024)
        (market_dir / "candles_1d.parquet").write_bytes(b"c" * 4096)  # Core/not in intraday_micro

        bb_dir = tmp_path / "blackbox"
        (bb_dir / "sub").mkdir(parents=True, exist_ok=True)
        (bb_dir / "events.parquet").write_bytes(b"d" * 500)
        (bb_dir / "sub" / "snap.parquet").write_bytes(b"e" * 300)

        usage = storage.get_usage()
        by_id = {item["module_id"]: item for item in usage["modules"]}
        assert by_id["intraday_micro"]["bytes"] == 3072
        assert by_id["intraday_micro"]["files_count"] == 2
        assert by_id["news_blackbox"]["bytes"] == 800
        assert by_id["news_blackbox"]["files_count"] == 2
        assert by_id["bonds_yield"]["bytes"] == 0
        assert usage["total_bytes"] == 3872
        assert format_bytes_ru(1536) == "1,5 КБ"

        # Path traversal and protected targets strictly rejected.
        for bad_path in (
            "",
            "../outside.txt",
            "market/../../tradecursor.db",
            str(tmp_path / "market" / "candles_1m.parquet"),
            "tradecursor.db",
            ".env",
            ".",
        ):
            with pytest.raises(UnsafeStoragePathError):
                storage.resolve_safe_storage_path(bad_path)

        # Purge news_blackbox -> deletes contents, recreates dir, leaves db/.env/other files intact.
        purged_bb = storage.purge_module_cache("news_blackbox")
        assert purged_bb["freed_bytes"] == 800
        assert purged_bb["removed_files"] == 2
        assert bb_dir.is_dir()
        assert list(bb_dir.iterdir()) == []
        assert db_file.exists()
        assert env_file.exists()
        assert (market_dir / "candles_1d.parquet").exists()

        # Purge intraday_micro -> deletes only declared 1m/5m/15m files, leaves 1d untouched.
        purged_id = storage.purge_module_cache("intraday_micro")
        assert purged_id["freed_bytes"] == 3072
        assert purged_id["removed_files"] == 2
        assert not (market_dir / "candles_1m.parquet").exists()
        assert not (market_dir / "candles_5m.parquet").exists()
        assert (market_dir / "candles_1d.parquet").exists()
    finally:
        engine.dispose()


def test_workspace_crud_and_last_workspace_guard(tmp_path: Path) -> None:
    registry, _, engine, _ = _build_registry(tmp_path)
    try:
        defaults = registry.list_workspaces()
        assert [w["id"] for w in defaults] == [
            "ws_trading",
            "ws_quik_table",
            "ws_bonds",
            "ws_analytics",
            "ws_autopilot",
            "ws_options",
        ]
        assert all(w["is_default"] for w in defaults)

        created = registry.create_workspace(
            name="Скальпинг MOEX",
            description="Мой интрадей макет",
            view_type="trading",
            layout={"show_sidebar": False, "show_copilot": True, "active_ticker": "LKOH"},
        )
        assert created["name"] == "Скальпинг MOEX"
        assert created["is_default"] is False
        assert created["layout"]["active_ticker"] == "LKOH"

        updated = registry.update_workspace(
            created["id"],
            name="Скальпинг FORTS",
            layout={"show_sidebar": True, "show_copilot": False, "active_ticker": "IMOEXF"},
        )
        assert updated["name"] == "Скальпинг FORTS"
        assert updated["layout"]["active_ticker"] == "IMOEXF"

        registry.delete_workspace(created["id"])
        assert len(registry.list_workspaces()) == 6

        # Delete down to 1 remaining workspace.
        for ws_id in ("ws_quik_table", "ws_bonds", "ws_analytics", "ws_autopilot", "ws_options"):
            registry.delete_workspace(ws_id)
        assert len(registry.list_workspaces()) == 1

        with pytest.raises(WorkspaceConstraintError):
            registry.delete_workspace("ws_trading")
    finally:
        engine.dispose()


def test_modules_api_router_endpoints(tmp_path: Path) -> None:
    registry, storage, engine, _ = _build_registry(tmp_path)
    try:
        bb_dir = tmp_path / "blackbox"
        bb_dir.mkdir(parents=True, exist_ok=True)
        (bb_dir / "sample.bin").write_bytes(b"x" * 1024)

        app = FastAPI()
        app.include_router(create_modules_router(registry, storage))
        client = TestClient(app)

        # GET /api/v1/modules/status
        r = client.get("/api/v1/modules/status")
        assert r.status_code == 200
        data = r.json()
        assert len(data["modules"]) == 10
        assert len(data["profiles"]) == 4
        assert data["total_storage_bytes"] == 1024

        # POST /api/v1/modules/profile/{profile_id}
        r = client.post("/api/v1/modules/profile/bonds_investor")
        assert r.status_code == 200
        assert r.json()["active_profile"] == "bonds_investor"

        r = client.post("/api/v1/modules/profile/unknown")
        assert r.status_code == 404

        # POST /api/v1/modules/{module_id}/toggle
        r = client.post("/api/v1/modules/python_sdk/toggle", json={"enabled": True})
        assert r.status_code == 200
        assert r.json()["toggled"]["enabled"] is True
        assert r.json()["active_profile"] is None

        r = client.post("/api/v1/modules/python_sdk/toggle")
        assert r.status_code == 200
        assert r.json()["toggled"]["enabled"] is False
        assert r.json()["active_profile"] == "bonds_investor"

        r = client.post("/api/v1/modules/ghost/toggle")
        assert r.status_code == 404

        # PUT /api/v1/storage/{module_id}/retention
        r = client.put("/api/v1/storage/news_blackbox/retention", json={"retention_days": 45})
        assert r.status_code == 200
        assert r.json()["retention_days"] == 45

        r = client.put("/api/v1/storage/news_blackbox/retention", json={"retention_days": 0})
        assert r.status_code == 422

        # GET /api/v1/storage/usage & POST /api/v1/storage/{module_id}/purge
        r = client.get("/api/v1/storage/usage")
        assert r.status_code == 200
        assert r.json()["total_bytes"] == 1024

        r = client.post("/api/v1/storage/news_blackbox/purge")
        assert r.status_code == 200
        assert r.json()["freed_bytes"] == 1024
        assert r.json()["removed_files"] == 1

        r = client.get("/api/v1/storage/usage")
        assert r.status_code == 200
        assert r.json()["total_bytes"] == 0

        # Workspaces CRUD
        r = client.get("/api/v1/workspaces")
        assert r.status_code == 200
        assert len(r.json()["workspaces"]) == 6

        r = client.post(
            "/api/v1/workspaces",
            json={"name": "Дивиденды", "view_type": "bonds", "layout": {"active_ticker": "MTSS"}},
        )
        assert r.status_code == 201
        ws_id = r.json()["id"]

        r = client.put(f"/api/v1/workspaces/{ws_id}", json={"name": "Дивидендный портфель"})
        assert r.status_code == 200
        assert r.json()["name"] == "Дивидендный портфель"

        r = client.delete(f"/api/v1/workspaces/{ws_id}")
        assert r.status_code == 200
        assert r.json()["deleted"] is True
        assert len(r.json()["workspaces"]) == 6

        for default_id in (
            "ws_quik_table",
            "ws_bonds",
            "ws_analytics",
            "ws_autopilot",
            "ws_options",
        ):
            assert client.delete(f"/api/v1/workspaces/{default_id}").status_code == 200
        r = client.delete("/api/v1/workspaces/ws_trading")
        assert r.status_code == 409
    finally:
        engine.dispose()
