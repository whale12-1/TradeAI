"""Unit tests for Model Hub compatibility, GGUF validation, Auto-Swap, downloads, and BYOK."""

from __future__ import annotations

import asyncio
import hashlib
import struct
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.ai.model_hub import (
    ModelHub,
    build_llama_server_args,
    evaluate_model_compatibility,
    inspect_gguf_file,
)
from src.api.routers.models import create_models_router
from src.core.config import Settings
from src.core.hardware import GpuInfo, HardwareTelemetry
from src.core.vault import InMemoryVault, vault_key_for_llm_cloud
from src.db.sqlite import LlmConfig, create_sqlite_engine, init_sqlite_db, make_session_factory

FAKE_API_KEY = "sk-proj-SUPER_SECRET_BYOK_KEY_1234567890"


def _make_hardware(
    *,
    ram_total_gb: float = 27.8,
    cuda: bool = False,
    backend: str = "vulkan/igpu",
) -> HardwareTelemetry:
    return HardwareTelemetry(
        os_name="Windows 11",
        cpu_model="AMD Ryzen 7 8845H",
        physical_cores=8,
        logical_cores=16,
        ram_total_gb=ram_total_gb,
        ram_used_gb=12.0,
        ram_free_gb=ram_total_gb - 12.0,
        ram_percent=43.2,
        gpus=[
            GpuInfo(
                name="AMD Radeon 780M Graphics",
                vram_total_gb=4.0,
                vram_free_gb=None,
                driver_version="32.0",
                cuda_available=cuda,
                backend=backend,
            )
        ],
        torch_version="2.5.1+cpu",
        cuda_available=cuda,
        recommended_llm_slot="1 слот: Vulkan",
        max_active_llm_slots=1,
        ml_device_policy="cpu",
    )


def _write_dummy_gguf(path: Path, payload: bytes = b"dummy-weights") -> bytes:
    header = b"GGUF" + struct.pack("<IQQ", 3, 1, 2)
    content = header + payload
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return content


class FakeProcess:
    def __init__(self, pid: int, args: list[str]) -> None:
        self.pid = pid
        self.args = args
        self.terminated = False
        self.killed = False
        self._returncode: int | None = None

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = 0

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        _ = timeout
        if self._returncode is None:
            self._returncode = 0
        return self._returncode


def test_compatibility_scoring_for_radeon_780m_32gb() -> None:
    hw = _make_hardware(ram_total_gb=27.8, cuda=False, backend="vulkan/igpu")

    opt = evaluate_model_compatibility(Decimal("8"), Decimal("5.0"), False, hw)
    assert opt.compatibility == "optimal"
    assert "Оптимально" in opt.compatibility_label

    heavy = evaluate_model_compatibility(Decimal("14"), Decimal("9.0"), False, hw)
    assert heavy.compatibility == "heavy"
    assert "частичный оффлоад" in heavy.compatibility_label

    vision = evaluate_model_compatibility(Decimal("7"), Decimal("5.5"), True, hw)
    assert vision.compatibility == "vision"
    assert "Vision" in vision.compatibility_label

    too_big = evaluate_model_compatibility(Decimal("70"), Decimal("40.0"), False, hw)
    assert too_big.compatibility == "insufficient"


def test_gguf_validation_and_vulkan_args(tmp_path: Path) -> None:
    model_file = tmp_path / "qwen3.gguf"
    lora_file = tmp_path / "adapter.gguf"
    _write_dummy_gguf(model_file)
    _write_dummy_gguf(lora_file)

    meta = inspect_gguf_file(model_file)
    assert meta.valid_magic is True
    assert meta.version == 3
    assert meta.tensor_count == 1
    assert meta.kv_count == 2

    bad_ext = tmp_path / "model.bin"
    bad_ext.write_bytes(b"GGUF" + b"\x00" * 24)
    with pytest.raises(ValueError, match=r"\.gguf"):
        inspect_gguf_file(bad_ext)

    bad_magic = tmp_path / "corrupt.gguf"
    bad_magic.write_bytes(b"NOPE" + b"\x00" * 24)
    with pytest.raises(ValueError, match="GGUF"):
        inspect_gguf_file(bad_magic)

    args = build_llama_server_args(
        executable="llama-server.exe",
        model_path=str(model_file),
        port=12345,
        ctx_size=8192,
        gpu_layers=28,
        lora_path=str(lora_file),
    )
    assert "--host" in args and "127.0.0.1" in args
    assert "--port" in args and "12345" in args
    assert "--cache-type-k" in args and "q8_0" in args
    assert "--n-gpu-layers" in args and "28" in args
    assert "--lora" in args and str(lora_file) in args


async def test_autoswap_ollama_download_and_byok_vault(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    vault = InMemoryVault()

    spawned: list[FakeProcess] = []

    def fake_spawn(args: list[str]) -> FakeProcess:
        proc = FakeProcess(pid=1000 + len(spawned), args=args)
        spawned.append(proc)
        return proc

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        return httpx.Response(404)

    gguf_bytes = b"GGUF" + struct.pack("<IQQ", 3, 0, 0) + b"x" * 2048
    valid_sha = hashlib.sha256(gguf_bytes).hexdigest()

    def dl_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": str(len(gguf_bytes))},
            content=gguf_bytes,
        )

    hub = ModelHub(
        settings=settings,
        session_factory=sf,
        vault=vault,
        hardware_provider=lambda: _make_hardware(),
        process_factory=fake_spawn,
        ollama_transport=httpx.MockTransport(ollama_handler),
        download_transport=httpx.MockTransport(dl_handler),
        llama_server_finder=lambda _p: "llama-server.exe",
    )

    try:
        m1_path = tmp_path / "m1.gguf"
        m2_path = tmp_path / "m2.gguf"
        _write_dummy_gguf(m1_path)
        _write_dummy_gguf(m2_path)

        m1 = hub.register_local_model(name="Model 1", file_path=str(m1_path))
        m2 = hub.register_local_model(name="Model 2", file_path=str(m2_path))

        st1 = await hub.load_model(m1.id)
        assert st1.server_running is True
        assert st1.active_mode == "local_gguf"
        assert len(spawned) == 1

        # Auto-Swap: loading m2 terminates m1 first
        st2 = await hub.load_model(m2.id)
        assert spawned[0].terminated is True
        assert len(spawned) == 2
        assert st2.active_model_id == m2.id
        target = hub.get_inference_target()
        assert target is not None and target.provider == "local_gguf"
        assert target.base_url.endswith("/v1")

        # Ollama auto-detect and switch stops llama-server
        st_ol = await hub.select_ollama_model("qwen3:8b")
        assert spawned[1].terminated is True
        assert st_ol.ollama_running is True
        assert st_ol.active_mode == "ollama"
        assert "qwen3:8b" in st_ol.ollama_models

        # BYOK key stored strictly in vault, never SQLite or responses
        st_cloud = await hub.update_cloud_config(
            enabled=True,
            base_url="https://api.example.com/v1",
            model="gpt-4o-mini",
            api_key=FAKE_API_KEY,
        )
        assert st_cloud.active_mode == "cloud_byok"
        assert st_cloud.cloud_key_configured is True
        assert FAKE_API_KEY not in st_cloud.model_dump_json()
        assert vault.get_token(vault_key_for_llm_cloud()) == FAKE_API_KEY

        with sf() as session:
            cfg = session.execute(select(LlmConfig)).scalar_one()
            assert cfg.cloud_api_key_ref == vault_key_for_llm_cloud()
            assert cfg.cloud_api_key_ref != FAKE_API_KEY

        # Background download with SHA-256 verification
        job = await hub.start_download(
            name="Downloaded GGUF",
            url="https://example.com/dl.gguf",
            sha256=valid_sha,
        )
        for _ in range(40):
            cur = hub.get_download_job(job.job_id)
            if cur is not None and cur.status in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        done = hub.get_download_job(job.job_id)
        assert done is not None and done.status == "completed"
        assert done.sha256_actual == valid_sha
        assert done.model_id is not None

        # SHA-256 mismatch rejects and deletes partial file
        bad_job = await hub.start_download(
            name="Bad SHA",
            url="https://example.com/bad.gguf",
            sha256="0" * 64,
        )
        for _ in range(40):
            cur = hub.get_download_job(bad_job.job_id)
            if cur is not None and cur.status in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        bad_done = hub.get_download_job(bad_job.job_id)
        assert bad_done is not None and bad_done.status == "failed"
        assert not Path(bad_done.target_path).exists()

        # Unload and router smoke test
        st_un = await hub.unload_model()
        assert st_un.active_mode == "fallback"
        assert hub.get_inference_target() is None

        app = FastAPI()
        app.include_router(create_models_router(hub))
        client = TestClient(app)
        assert client.get("/api/v1/models/status").status_code == 200
        cat = client.get("/api/v1/models/catalog")
        assert cat.status_code == 200
        assert len(cat.json()) >= 5
        assert any(item["compatibility"] == "optimal" for item in cat.json())
        assert any(item["compatibility"] == "heavy" for item in cat.json())
        assert any(item["supports_vision"] is True for item in cat.json())
    finally:
        hub.shutdown()
        engine.dispose()


def test_model_hub_shutdown_cleans_process(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    proc = FakeProcess(pid=4242, args=["llama-server.exe"])
    hub = ModelHub(
        settings=settings,
        session_factory=sf,
        vault=InMemoryVault(),
        hardware_provider=lambda: _make_hardware(),
        process_factory=lambda _args: proc,
        llama_server_finder=lambda _p: "llama-server.exe",
    )
    try:
        m = tmp_path / "m.gguf"
        _write_dummy_gguf(m)
        rec = hub.register_local_model(name="M", file_path=str(m))
        asyncio.run(hub.load_model(rec.id))
        hub.shutdown()
        assert proc.terminated is True
    finally:
        engine.dispose()


def test_model_hub_dict_keys_match_contract(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    hub = ModelHub(
        settings=settings,
        session_factory=sf,
        vault=InMemoryVault(),
        hardware_provider=lambda: _make_hardware(),
    )
    try:
        status: dict[str, Any] = asyncio.run(hub.get_status()).model_dump(mode="json")
        for key in (
            "active_mode",
            "server_running",
            "ollama_running",
            "ollama_models",
            "cloud_key_configured",
            "cloud_key_masked",
            "max_active_slots",
            "hardware",
            "registered_models",
            "download_jobs",
        ):
            assert key in status
    finally:
        engine.dispose()
