"""Tests for Wave 1 HardwareTelemetryService, ModelHub status cache, and `/api/v1/bootstrap`."""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai.model_hub import ModelHub
from src.api.routers.bootstrap import create_bootstrap_router
from src.core.config import Settings
from src.core.hardware import GpuInfo, HardwareTelemetry
from src.core.vault import InMemoryVault
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import BrokerMode, Quote
from src.services.bootstrap import BootstrapService
from src.services.hardware import HardwareTelemetryService

EXPECTED_BOOTSTRAP_KEYS = frozenset(
    {
        "health",
        "modules_status",
        "workspaces",
        "portfolio",
        "broker_status",
        "risk_status",
        "risk_limits",
        "session_status",
        "feed_status",
        "hardware",
        "models_status",
        "tickers_summary",
        "storage_summary",
        "news_badge_count",
        "active_orders",
        "copilot_history",
        "ml_regimes",
        "order_diffs",
        "trades",
    }
)


def _make_hardware(
    cpu_model: str = "AMD Ryzen 7 8845H", ram_total_gb: float = 27.8
) -> HardwareTelemetry:
    return HardwareTelemetry(
        os_name="Windows 11",
        cpu_model=cpu_model,
        physical_cores=8,
        logical_cores=16,
        ram_total_gb=ram_total_gb,
        ram_used_gb=11.0,
        ram_free_gb=ram_total_gb - 11.0,
        ram_percent=39.6,
        gpus=[
            GpuInfo(
                name="AMD Radeon 780M Graphics",
                vram_total_gb=4.0,
                vram_free_gb=None,
                driver_version="32.0",
                cuda_available=False,
                backend="vulkan/igpu",
            )
        ],
        torch_version="2.5.1+cpu",
        cuda_available=False,
        recommended_llm_slot="1 слот: CPU/Vulkan GGUF 7B–8B Q4_K_M (32 ГБ DDR5)",
        max_active_llm_slots=1,
        ml_device_policy="cpu",
    )


@dataclass(frozen=True)
class _FakeMlStatus:
    stage: int = 3
    device: str = "cpu"
    torch_available: bool = True
    torch_version: str = "2.5.1+cpu"
    ready: bool = True
    note: str = "ok"


class _FakeProcess:
    def __init__(self, pid: int = 7777) -> None:
        self.pid = pid
        self.alive = True

    def poll(self) -> int | None:
        return None if self.alive else 0

    def terminate(self) -> None:
        self.alive = False

    def kill(self) -> None:
        self.alive = False

    def wait(self, timeout: float | None = None) -> int:
        _ = timeout
        self.alive = False
        return 0


def test_hardware_service_sync_fallback_never_calls_slow_collector() -> None:
    calls = 0

    def slow_collector() -> HardwareTelemetry:
        nonlocal calls
        calls += 1
        time.sleep(0.5)
        return _make_hardware(cpu_model="SLOW-CPU")

    svc = HardwareTelemetryService(collector=slow_collector, ttl_sec=30.0)
    t0 = time.perf_counter()
    snap = svc.get_cached_sync()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert calls == 0
    assert snap.ram_total_gb > 0
    assert snap.logical_cores >= 1
    assert elapsed_ms < 200.0


async def test_hardware_service_non_blocking_coalesced_and_warm_cache() -> None:
    lock = threading.Lock()
    calls = 0

    def slow_collector() -> HardwareTelemetry:
        nonlocal calls
        with lock:
            calls += 1
        time.sleep(0.12)
        return _make_hardware(cpu_model=f"CPU-{calls}")

    svc = HardwareTelemetryService(collector=slow_collector, ttl_sec=30.0)
    fast_tick_finished_first = False

    async def fast_tick() -> None:
        nonlocal fast_tick_finished_first
        await asyncio.sleep(0.02)
        fast_tick_finished_first = calls <= 1

    # Concurrent cold callers coalesce into a single thread invocation.
    results = await asyncio.gather(svc.get_telemetry(), svc.get_telemetry(), fast_tick())
    assert fast_tick_finished_first is True
    assert calls == 1
    assert results[0].cpu_model == "CPU-1"
    assert results[1].cpu_model == "CPU-1"

    # Warm repeat returns in < 10 ms without calling collector again.
    t0 = time.perf_counter()
    warm = await svc.get_telemetry()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert calls == 1
    assert warm.cpu_model == "CPU-1"
    assert elapsed_ms < 10.0

    # Sync getter now returns cached full telemetry.
    assert svc.get_cached_sync().cpu_model == "CPU-1"
    await svc.stop()


async def test_hardware_service_stale_while_revalidate() -> None:
    calls = 0

    def collector() -> HardwareTelemetry:
        nonlocal calls
        calls += 1
        if calls > 1:
            time.sleep(0.05)
        return _make_hardware(cpu_model=f"GEN-{calls}")

    svc = HardwareTelemetryService(collector=collector, ttl_sec=0.01)
    first = await svc.get_telemetry()
    assert first.cpu_model == "GEN-1"

    await asyncio.sleep(0.02)
    t0 = time.perf_counter()
    stale = await svc.get_telemetry()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # Returns stale value immediately while refresh runs in background.
    assert stale.cpu_model == "GEN-1"
    assert elapsed_ms < 25.0

    await asyncio.sleep(0.1)
    refreshed = await svc.get_telemetry()
    assert refreshed.cpu_model == "GEN-2"
    assert calls == 2
    await svc.stop()


async def test_hardware_service_warmup_and_stop_cancel() -> None:
    started = threading.Event()

    def slow_collector() -> HardwareTelemetry:
        started.set()
        time.sleep(0.2)
        return _make_hardware(cpu_model="WARM")

    svc = HardwareTelemetryService(collector=slow_collector, ttl_sec=30.0)
    await svc.warmup()
    await asyncio.sleep(0.02)
    assert started.is_set()
    await svc.stop()


async def test_model_hub_status_cache_and_invalidation(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    ollama_probes = 0
    hw_calls = 0

    def hw_provider() -> HardwareTelemetry:
        nonlocal hw_calls
        hw_calls += 1
        return _make_hardware()

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ollama_probes
        if request.url.path == "/api/tags":
            ollama_probes += 1
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        return httpx.Response(404)

    fake_proc = _FakeProcess()
    hub = ModelHub(
        settings=settings,
        session_factory=sf,
        vault=InMemoryVault(),
        hardware_provider=hw_provider,
        process_factory=lambda _args: fake_proc,
        ollama_transport=httpx.MockTransport(ollama_handler),
        llama_server_finder=lambda _p: "llama-server.exe",
        status_ttl_sec=15.0,
    )
    try:
        st1 = await hub.get_status()
        assert st1.ollama_running is True
        assert ollama_probes == 1
        assert hw_calls == 1

        # Second call reuses 15s RAM cache without re-probing Ollama or hardware.
        st2 = await hub.get_status()
        assert st2.ollama_models == ["qwen3:8b"]
        assert ollama_probes == 1
        assert hw_calls == 1

        # unload_model() invalidates cache.
        await hub.unload_model()
        assert ollama_probes == 2
        assert hw_calls == 2

        # update_cloud_config() invalidates cache.
        await hub.update_cloud_config(base_url="https://api.example.com/v1", model="gpt-4o-mini")
        assert ollama_probes == 3
        assert hw_calls == 3

        # Cached again after update.
        await hub.get_status()
        assert ollama_probes == 3

        # force_refresh bypasses cache.
        await hub.get_status(force_refresh=True)
        assert ollama_probes == 4

        # Exiting llama-server process invalidates stale server_running=True cache.
        model_file = tmp_path / "m.gguf"
        model_file.write_bytes(b"GGUF" + b"\x03\x00\x00\x00" + b"\x00" * 16)
        reg = hub.register_local_model(name="Local", file_path=str(model_file))
        st_loaded = await hub.load_model(reg.id)
        assert st_loaded.server_running is True
        probes_before_exit = ollama_probes
        fake_proc.alive = False
        st_after_exit = await hub.get_status()
        assert st_after_exit.server_running is False
        assert ollama_probes == probes_before_exit
    finally:
        hub.shutdown()
        engine.dispose()


def test_bootstrap_and_hardware_endpoints_minimal_optional_services() -> None:
    class _MinimalHub:
        active_mode = BrokerMode.PAPER

        def is_trading_halted(self) -> bool:
            return False

        def get_market_stats(self) -> dict[str, Any]:
            return {"tickers_1d": 2}

        async def get_portfolio(self) -> dict[str, Any]:
            return {"total_value_rub": "1000000.00"}

        def get_broker_status(self) -> dict[str, Any]:
            return {"mode": "paper", "trading_halted": False}

        def get_risk_status(self) -> dict[str, Any]:
            return {"trading_halted": False}

        def get_feed_status_payload(self) -> dict[str, Any]:
            return {"simulator_enabled": False, "feed_status": "market_closed"}

        async def get_tickers(self) -> list[Quote]:
            now = datetime.now(tz=UTC)
            return [
                Quote(
                    ticker="SBER",
                    name="Сбербанк",
                    sector="Финансы",
                    last_price=Decimal("280.50"),
                    updated_at=now,
                    asset_class="stock",
                ),
                Quote(
                    ticker="IMOEXF",
                    name="IMOEXF",
                    sector="Индексы",
                    last_price=Decimal("2750.00"),
                    updated_at=now,
                    asset_class="futures",
                ),
            ]

        async def get_active_orders(self) -> list[dict[str, Any]]:
            return []

    hw_service = HardwareTelemetryService(collector=lambda: _make_hardware(), ttl_sec=30.0)
    bootstrap_service = BootstrapService(
        settings=None,
        hub=_MinimalHub(),
        hardware_service=hw_service,
        allow_live_moex=False,
    )
    app = FastAPI()
    app.include_router(create_bootstrap_router(bootstrap_service, hw_service, ml_service=None))

    with TestClient(app) as client:
        resp = client.get("/api/v1/bootstrap")
        assert resp.status_code == 200
        body = resp.json()
        assert set(body.keys()) == EXPECTED_BOOTSTRAP_KEYS
        assert body["health"]["status"] == "ok"
        assert body["tickers_summary"]["universe_counts"] == {
            "stocks": 1,
            "futures": 1,
            "bonds": 0,
        }
        assert body["workspaces"] == {"workspaces": []}
        assert body["news_badge_count"] == 0
        assert body["ml_regimes"] == []
        assert body["order_diffs"] == []
        assert body["trades"] == []
        assert body["copilot_history"] == []
        assert body["models_status"] is None
        assert body["storage_summary"] is None
        assert "hardware" in body["hardware"] and "ml_status" in body["hardware"]

        hw_resp = client.get("/api/v1/system/hardware")
        assert hw_resp.status_code == 200
        hw_body = hw_resp.json()
        assert hw_body["cpu_model"] == "AMD Ryzen 7 8845H"
        assert hw_body["ml_status"] == {}


def test_bootstrap_full_payload_caching_and_latency() -> None:
    counts = {"storage": 0, "stats": 0, "regimes": 0, "news": 0}

    class _Hub:
        active_mode = BrokerMode.PAPER

        def is_trading_halted(self) -> bool:
            return False

        def get_market_stats(self) -> dict[str, Any]:
            counts["stats"] += 1
            return {"tickers_1d": 20}

        async def get_portfolio(self) -> dict[str, Any]:
            return {"total_value_rub": "1000000.00"}

        def get_broker_status(self) -> dict[str, Any]:
            return {"mode": "paper", "trading_halted": False}

        def get_risk_status(self) -> dict[str, Any]:
            return {"trading_halted": False}

        def get_feed_status_payload(self) -> dict[str, Any]:
            return {"simulator_enabled": False, "feed_status": "moex_replay"}

        async def get_tickers(self) -> list[Quote]:
            return [
                Quote(
                    ticker="SBER",
                    name="Сбербанк",
                    sector="Финансы",
                    last_price=Decimal("280.00"),
                    updated_at=datetime.now(tz=UTC),
                    asset_class="stock",
                )
            ]

        async def get_active_orders(self) -> list[dict[str, Any]]:
            return [{"id": "ord-1", "ticker": "SBER"}]

    class _Storage:
        def get_usage(self) -> dict[str, Any]:
            counts["storage"] += 1
            return {
                "data_dir": "data",
                "total_bytes": 1024,
                "total_formatted": "1,0 КБ",
                "total_files_count": 1,
                "modules": [
                    {
                        "module_id": "news_blackbox",
                        "bytes": 1024,
                        "formatted": "1,0 КБ",
                        "files_count": 1,
                    }
                ],
            }

    class _Modules:
        def list_status(self, storage_manager: Any | None = None) -> dict[str, Any]:
            assert storage_manager is None
            return {
                "modules": [
                    {
                        "id": "news_blackbox",
                        "enabled": True,
                        "storage_bytes": 0,
                        "storage_formatted": "0 Б",
                        "storage_files_count": 0,
                    }
                ],
                "profiles": [],
                "active_profile": "swing",
                "total_storage_bytes": 0,
                "total_storage_formatted": "0 Б",
            }

        def list_workspaces(self) -> list[dict[str, Any]]:
            return [{"id": "ws-1", "name": "Основное"}]

    class _Ml:
        def get_status(self) -> _FakeMlStatus:
            return _FakeMlStatus()

        def get_regimes(self) -> list[dict[str, Any]]:
            counts["regimes"] += 1
            return [{"ticker": "SBER", "regime": "TREND_UP"}]

    class _News:
        def list_news(
            self,
            *,
            shock_level: str | None = None,
            hours: int | None = None,
            limit: int = 100,
        ) -> list[dict[str, Any]]:
            _ = (shock_level, hours, limit)
            counts["news"] += 1
            return [{"id": "n1"}, {"id": "n2"}]

    class _Orders:
        def get_risk_settings(self) -> dict[str, Any]:
            return {"max_risk_per_trade_pct": "1.0"}

        def get_session_status(self) -> dict[str, Any]:
            return {"session": "main_open", "is_open": True}

        def list_diffs(self, *, limit: int = 50) -> list[dict[str, Any]]:
            _ = limit
            return [{"id": "diff-1"}]

        def list_trades(self, *, limit: int = 100) -> list[dict[str, Any]]:
            _ = limit
            return [{"id": "tr-1"}]

    class _Copilot:
        def get_history(self, *, limit: int = 100) -> list[dict[str, Any]]:
            _ = limit
            return [{"id": "msg-1", "role": "assistant", "content": "ok"}]

    class _WideFeed:
        def get_universe_counts(self) -> dict[str, int]:
            return {"stocks": 250, "futures": 45, "bonds": 120}

    class _ModelHub:
        async def get_status(self) -> dict[str, Any]:
            return {"active_mode": "fallback", "ollama_running": False}

    hw_service = HardwareTelemetryService(collector=lambda: _make_hardware(), ttl_sec=30.0)
    bootstrap_service = BootstrapService(
        hub=_Hub(),
        hardware_service=hw_service,
        ml_service=_Ml(),
        model_hub=_ModelHub(),
        module_registry=_Modules(),
        storage_manager=_Storage(),
        order_service=_Orders(),
        news_radar=_News(),
        copilot_service=_Copilot(),
        wide_feed=_WideFeed(),
        allow_live_moex=False,
        cache_ttl_sec=15.0,
    )
    app = FastAPI()
    app.include_router(create_bootstrap_router(bootstrap_service, hw_service, ml_service=_Ml()))

    with TestClient(app) as client:
        r1 = client.get("/api/v1/bootstrap")
        assert r1.status_code == 200
        b1 = r1.json()
        assert set(b1.keys()) == EXPECTED_BOOTSTRAP_KEYS
        assert b1["modules_status"]["total_storage_bytes"] == 1024
        assert b1["modules_status"]["modules"][0]["storage_formatted"] == "1,0 КБ"
        assert b1["workspaces"] == {"workspaces": [{"id": "ws-1", "name": "Основное"}]}
        assert b1["tickers_summary"]["universe_counts"] == {
            "stocks": 250,
            "futures": 45,
            "bonds": 120,
        }
        assert b1["news_badge_count"] == 2
        assert len(b1["ml_regimes"]) == 1
        assert len(b1["order_diffs"]) == 1
        assert len(b1["trades"]) == 1
        assert len(b1["copilot_history"]) == 1
        assert b1["hardware"]["ml_status"]["ready"] is True

        # Warm repeat should reuse RAM caches and respond in < 50 ms.
        t0 = time.perf_counter()
        r2 = client.get("/api/v1/bootstrap")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert r2.status_code == 200
        assert elapsed_ms < 50.0
        assert counts == {"storage": 1, "stats": 1, "regimes": 1, "news": 1}

        hw_r = client.get("/api/v1/system/hardware")
        assert hw_r.status_code == 200
        assert hw_r.json()["ml_status"]["device"] == "cpu"
