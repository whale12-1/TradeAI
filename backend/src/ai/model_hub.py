"""Model Hub: single-slot local GGUF/Vulkan server lifecycle, catalog, Ollama & Cloud BYOK."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import socket
import struct
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.core.config import Settings
from src.core.hardware import HardwareTelemetry, collect_hardware_telemetry
from src.core.logging import mask_token, redact_secrets
from src.core.tls import create_ssl_context
from src.core.vault import TokenVault, vault_key_for_llm_cloud
from src.db.sqlite import LlmConfig, ModelProfile, utc_now

logger = logging.getLogger(__name__)

ModelHubMode = Literal["fallback", "local_gguf", "ollama", "cloud_byok"]
CompatibilityCode = Literal["optimal", "heavy", "vision", "cpu_only", "insufficient"]
DownloadStatus = Literal["queued", "downloading", "verifying", "completed", "cancelled", "failed"]

_GGUF_MAGIC = b"GGUF"
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_GIB = Decimal(1024**3)


class ProcessHandle(Protocol):
    """Minimal subprocess protocol for injectable llama-server lifecycle tests."""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


ProcessFactory = Callable[[list[str]], ProcessHandle]
HardwareProvider = Callable[[], HardwareTelemetry]
BinaryFinder = Callable[[str | None], str | None]


@dataclass(slots=True)
class InferenceTarget:
    """Active OpenAI-compatible inference endpoint consumed by CopilotService."""

    provider: Literal["local_gguf", "ollama", "cloud_byok"]
    base_url: str
    model: str
    api_key: str | None = None
    supports_vision: bool = False


class GgufMetadata(BaseModel):
    path: str
    size_bytes: int
    valid_magic: bool
    version: int | None = None
    tensor_count: int | None = None
    kv_count: int | None = None


class ModelCompatibility(BaseModel):
    compatibility: CompatibilityCode
    compatibility_label: str
    estimated_ram_gb: str
    recommended_gpu_layers: int
    note: str


class CatalogPreset(BaseModel):
    id: str
    name: str
    params_b: str
    quantization: str
    size_gb: str
    context_length: int
    supports_vision: bool = False
    download_url: str
    sha256: str | None = None


class ModelCatalogItem(CatalogPreset):
    compatibility: CompatibilityCode
    compatibility_label: str
    estimated_ram_gb: str
    recommended_gpu_layers: int
    note: str
    installed: bool = False
    installed_model_id: str | None = None


class RegisteredModelView(BaseModel):
    id: str
    name: str
    source: str
    file_path: str | None = None
    lora_path: str | None = None
    download_url: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    params_b: str | None = None
    quantization: str | None = None
    context_length: int
    gpu_layers: int
    supports_vision: bool
    is_active: bool
    notes: str | None = None
    created_at: str
    updated_at: str


class DownloadJobView(BaseModel):
    job_id: str
    name: str
    url: str
    target_path: str
    status: DownloadStatus
    bytes_downloaded: int = 0
    total_bytes: int | None = None
    progress_pct: str = "0.0"
    speed_mbps: str = "0.0"
    sha256_expected: str | None = None
    sha256_actual: str | None = None
    error: str | None = None
    model_id: str | None = None


class ModelHubStatus(BaseModel):
    active_mode: ModelHubMode
    active_model_id: str | None = None
    active_model_name: str | None = None
    server_running: bool = False
    server_pid: int | None = None
    server_url: str | None = None
    server_port: int | None = None
    llama_server_path: str | None = None
    llama_server_found: bool = False
    ollama_url: str
    ollama_running: bool = False
    ollama_models: list[str] = Field(default_factory=list)
    ollama_model: str | None = None
    cloud_base_url: str | None = None
    cloud_model: str | None = None
    cloud_key_configured: bool = False
    cloud_key_masked: str = "не задан"
    battery_saver_enabled: bool = False
    ctx_size: int = 8192
    n_gpu_layers: int = 24
    max_active_slots: int = 1
    hardware: HardwareTelemetry
    registered_models: list[RegisteredModelView] = Field(default_factory=list)
    download_jobs: list[DownloadJobView] = Field(default_factory=list)


CATALOG_PRESETS: tuple[CatalogPreset, ...] = (
    CatalogPreset(
        id="qwen3-8b-q4km",
        name="Qwen 3 8B Instruct (Q4_K_M)",
        params_b="8",
        quantization="Q4_K_M",
        size_gb="5.0",
        context_length=8192,
        supports_vision=False,
        download_url=(
            "https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf"
        ),
        sha256=None,
    ),
    CatalogPreset(
        id="qwen3-14b-q4km",
        name="Qwen 3 14B Instruct (Q4_K_M)",
        params_b="14",
        quantization="Q4_K_M",
        size_gb="9.0",
        context_length=8192,
        supports_vision=False,
        download_url=(
            "https://huggingface.co/Qwen/Qwen3-14B-GGUF/resolve/main/Qwen3-14B-Q4_K_M.gguf"
        ),
        sha256=None,
    ),
    CatalogPreset(
        id="qwen2.5-vl-7b-q4km",
        name="Qwen2.5-VL 7B Instruct (Q4_K_M)",
        params_b="7",
        quantization="Q4_K_M",
        size_gb="5.5",
        context_length=8192,
        supports_vision=True,
        download_url=(
            "https://huggingface.co/unsloth/Qwen2.5-VL-7B-Instruct-GGUF/resolve/main/"
            "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf"
        ),
        sha256=None,
    ),
    CatalogPreset(
        id="qwen2.5-7b-instruct-q4km",
        name="Qwen2.5 7B Instruct (Q4_K_M)",
        params_b="7",
        quantization="Q4_K_M",
        size_gb="4.7",
        context_length=8192,
        supports_vision=False,
        download_url=(
            "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/resolve/main/"
            "qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf"
        ),
        sha256=None,
    ),
    CatalogPreset(
        id="llama-3.1-8b-instruct-q4km",
        name="Llama 3.1 8B Instruct (Q4_K_M)",
        params_b="8",
        quantization="Q4_K_M",
        size_gb="4.9",
        context_length=8192,
        supports_vision=False,
        download_url=(
            "https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/"
            "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
        ),
        sha256=None,
    ),
)


def evaluate_model_compatibility(
    params_b: Decimal,
    size_gb: Decimal,
    supports_vision: bool,
    hardware: HardwareTelemetry,
) -> ModelCompatibility:
    """Score a GGUF model against host RAM and GPU backend (CUDA / Vulkan iGPU / CPU)."""
    ram_total = Decimal(str(hardware.ram_total_gb))
    # Rough runtime budget: weights + KV cache (~1.5 GB) + overhead (~1.0 GB)
    est_ram = (size_gb + Decimal("2.5")).quantize(Decimal("0.1"))
    has_cuda = hardware.cuda_available or any(g.cuda_available for g in hardware.gpus)
    has_vulkan_igpu = any(g.backend == "vulkan/igpu" for g in hardware.gpus)

    if est_ram >= ram_total * Decimal("0.85"):
        return ModelCompatibility(
            compatibility="insufficient",
            compatibility_label="Недостаточно RAM",
            estimated_ram_gb=format(est_ram, "f"),
            recommended_gpu_layers=0,
            note=(
                f"Требуется ~{est_ram} ГБ при доступных {ram_total} ГБ RAM — возможен своп или OOM."
            ),
        )

    if has_cuda:
        max_vram = max((g.vram_total_gb or 0.0 for g in hardware.gpus), default=0.0)
        layers = 99 if Decimal(str(max_vram)) >= size_gb + Decimal("1.5") else 24
        if supports_vision:
            return ModelCompatibility(
                compatibility="vision",
                compatibility_label="Vision · CUDA",
                estimated_ram_gb=format(est_ram, "f"),
                recommended_gpu_layers=layers,
                note="Подходит для анализа скриншотов графиков с ускорением CUDA.",
            )
        label = "Оптимально (CUDA)" if layers == 99 else "Тяжёлая (частичный оффлоад CUDA)"
        comp: CompatibilityCode = "optimal" if layers == 99 else "heavy"
        return ModelCompatibility(
            compatibility=comp,
            compatibility_label=label,
            estimated_ram_gb=format(est_ram, "f"),
            recommended_gpu_layers=layers,
            note="Ускорение через дискретную GPU (CUDA).",
        )

    if has_vulkan_igpu:
        if params_b >= Decimal("13") or size_gb >= Decimal("7.5"):
            return ModelCompatibility(
                compatibility="heavy",
                compatibility_label="Тяжёлая (частичный оффлоад в DDR5)",
                estimated_ram_gb=format(est_ram, "f"),
                recommended_gpu_layers=20,
                note=(
                    f"~{est_ram} ГБ в общей DDR5 (4 ГБ UMA Vulkan + CPU). "
                    "Закройте тяжёлые приложения."
                ),
            )
        if supports_vision:
            return ModelCompatibility(
                compatibility="vision",
                compatibility_label="Vision · Оптимально (Vulkan/DDR5)",
                estimated_ram_gb=format(est_ram, "f"),
                recommended_gpu_layers=28,
                note="Поддерживает анализ скриншотов графиков и экрана на Radeon 780M.",
            )
        return ModelCompatibility(
            compatibility="optimal",
            compatibility_label="Оптимально (Vulkan/DDR5)",
            estimated_ram_gb=format(est_ram, "f"),
            recommended_gpu_layers=28,
            note="Комфортно работает в 1 LLM-слоте с --cache-type-k q8_0 на 32 ГБ DDR5.",
        )

    if params_b >= Decimal("13"):
        return ModelCompatibility(
            compatibility="heavy",
            compatibility_label="Тяжёлая (только CPU)",
            estimated_ram_gb=format(est_ram, "f"),
            recommended_gpu_layers=0,
            note="Без GPU-ускорения генерация будет медленной.",
        )
    return ModelCompatibility(
        compatibility="vision" if supports_vision else "cpu_only",
        compatibility_label="Vision · CPU" if supports_vision else "Только CPU",
        estimated_ram_gb=format(est_ram, "f"),
        recommended_gpu_layers=0,
        note="GPU Vulkan/CUDA не обнаружен — запуск на CPU-потоках.",
    )


def inspect_gguf_file(path: Path) -> GgufMetadata:
    """Validate extension/existence/GGUF magic header and read basic counts."""
    if path.suffix.lower() != ".gguf":
        raise ValueError(f"Ожидается файл с расширением .gguf, получено: {path.name}")
    if not path.exists():
        raise FileNotFoundError(f"Файл не найден: {path}")
    if not path.is_file():
        raise ValueError(f"Указанный путь не является файлом: {path}")
    size_bytes = path.stat().st_size
    if size_bytes <= 0:
        raise ValueError(f"Файл пуст: {path}")

    with path.open("rb") as fh:
        header = fh.read(24)
    if len(header) < 4 or header[:4] != _GGUF_MAGIC:
        raise ValueError(f"Некорректный GGUF-заголовок (ожидается magic GGUF): {path.name}")

    version: int | None = None
    tensor_count: int | None = None
    kv_count: int | None = None
    if len(header) >= 8:
        version = int(struct.unpack("<I", header[4:8])[0])
    if len(header) >= 24:
        tensor_count, kv_count = struct.unpack("<QQ", header[8:24])
    return GgufMetadata(
        path=str(path),
        size_bytes=size_bytes,
        valid_magic=True,
        version=version,
        tensor_count=int(tensor_count) if tensor_count is not None else None,
        kv_count=int(kv_count) if kv_count is not None else None,
    )


def build_llama_server_args(
    *,
    executable: str,
    model_path: str,
    port: int,
    ctx_size: int,
    gpu_layers: int,
    lora_path: str | None = None,
) -> list[str]:
    """Build deterministic Vulkan-friendly CLI args bound strictly to 127.0.0.1."""
    args = [
        executable,
        "-m",
        model_path,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--ctx-size",
        str(max(512, ctx_size)),
        "--n-gpu-layers",
        str(max(0, gpu_layers)),
        "--cache-type-k",
        "q8_0",
    ]
    if lora_path:
        args.extend(["--lora", lora_path])
    return args


def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _sanitize_filename(url: str, fallback_name: str) -> str:
    raw = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    candidate = _SAFE_FILENAME_RE.sub("_", raw).strip("._")
    if not candidate:
        candidate = _SAFE_FILENAME_RE.sub("_", fallback_name.lower()).strip("._") or "model"
    if not candidate.lower().endswith(".gguf"):
        candidate = f"{candidate}.gguf"
    return candidate


def _normalize_openai_base_url(url: str) -> str:
    clean = url.strip().rstrip("/")
    if not clean.endswith("/v1"):
        clean = f"{clean}/v1"
    return clean


def _model_to_view(row: ModelProfile) -> RegisteredModelView:
    return RegisteredModelView(
        id=row.id,
        name=row.name,
        source=row.source,
        file_path=row.file_path,
        lora_path=row.lora_path,
        download_url=row.download_url,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
        params_b=format(row.params_b, "f") if row.params_b is not None else None,
        quantization=row.quantization,
        context_length=row.context_length,
        gpu_layers=row.gpu_layers,
        supports_vision=bool(row.supports_vision),
        is_active=bool(row.is_active),
        notes=row.notes,
        created_at=row.created_at.isoformat(),
        updated_at=row.updated_at.isoformat(),
    )


def _default_spawn(args: list[str]) -> ProcessHandle:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


class ModelHub:
    """Single-slot Model Hub coordinating local GGUF/Vulkan, Ollama, and Cloud BYOK."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        vault: TokenVault,
        hardware_provider: HardwareProvider = collect_hardware_telemetry,
        process_factory: ProcessFactory | None = None,
        ollama_transport: httpx.AsyncBaseTransport | None = None,
        download_transport: httpx.AsyncBaseTransport | None = None,
        llama_server_finder: BinaryFinder | None = None,
        status_ttl_sec: float = 15.0,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._vault = vault
        self._hardware_provider = hardware_provider
        self._process_factory: ProcessFactory = process_factory or _default_spawn
        self._ollama_transport = ollama_transport
        self._download_transport = download_transport
        self._llama_server_finder = llama_server_finder
        self._status_ttl_sec = max(0.0, float(status_ttl_sec))

        self._process: ProcessHandle | None = None
        self._server_port: int | None = None
        self._server_model_id: str | None = None

        self._download_jobs: dict[str, DownloadJobView] = {}
        self._download_tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_flags: set[str] = set()

        self._status_cache: ModelHubStatus | None = None
        self._status_cache_at: float = 0.0
        self._ollama_cache: dict[str, tuple[float, tuple[bool, list[str]]]] = {}

        self._ensure_config()

    def invalidate_status_cache(self) -> None:
        """Clear cached ModelHubStatus and Ollama probe results."""
        self._status_cache = None
        self._status_cache_at = 0.0
        self._ollama_cache.clear()

    def _ensure_config(self) -> None:
        with self._session_factory() as session:
            cfg = session.get(LlmConfig, 1)
            if cfg is None:
                session.add(
                    LlmConfig(
                        id=1,
                        active_mode="fallback",
                        active_model_id=None,
                        llama_server_path=(
                            str(self._settings.llama_server_path)
                            if self._settings.llama_server_path
                            else None
                        ),
                        ollama_url=self._settings.ollama_url,
                        ctx_size=8192,
                        n_gpu_layers=24,
                        battery_saver_enabled=False,
                        updated_at=utc_now(),
                    )
                )
                session.commit()

    def _load_config(self, session: Session) -> LlmConfig:
        cfg = session.get(LlmConfig, 1)
        if cfg is None:
            cfg = LlmConfig(
                id=1,
                active_mode="fallback",
                ollama_url=self._settings.ollama_url,
                ctx_size=8192,
                n_gpu_layers=24,
                updated_at=utc_now(),
            )
            session.add(cfg)
            session.flush()
        return cfg

    def _find_llama_server(self, configured_path: str | None) -> str | None:
        if self._llama_server_finder is not None:
            return self._llama_server_finder(configured_path)
        candidates: list[Path] = []
        if configured_path:
            candidates.append(Path(configured_path))
        if self._settings.llama_server_path is not None:
            candidates.append(self._settings.llama_server_path)
        candidates.append(self._settings.resolved_bin_dir / "llama-server.exe")
        candidates.append(self._settings.resolved_bin_dir / "llama-server")
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        found = shutil.which("llama-server") or shutil.which("llama-server.exe")
        return found

    def _is_process_alive(self) -> bool:
        if self._process is None:
            return False
        return self._process.poll() is None

    def _stop_server_process(self) -> None:
        """Guarantee any running llama-server child process exits before starting another."""
        proc = self._process
        self._process = None
        self._server_port = None
        self._server_model_id = None
        self.invalidate_status_cache()
        if proc is None:
            return
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to stop llama-server: %s", redact_secrets(str(exc)))

    def shutdown(self) -> None:
        """Synchronously stop running llama-server and cancel active downloads."""
        for job_id in list(self._download_tasks.keys()):
            self._cancel_flags.add(job_id)
            task = self._download_tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
        self._stop_server_process()

    def register_local_model(
        self,
        *,
        name: str,
        file_path: str,
        lora_path: str | None = None,
        context_length: int = 8192,
        gpu_layers: int = 24,
        supports_vision: bool = False,
        notes: str | None = None,
        source: str = "local",
        download_url: str | None = None,
        sha256: str | None = None,
        params_b: Decimal | None = None,
        quantization: str | None = None,
        model_id: str | None = None,
    ) -> RegisteredModelView:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Название модели не может быть пустым.")
        meta = inspect_gguf_file(Path(file_path.strip()))
        clean_lora: str | None = None
        if lora_path and lora_path.strip():
            lora_meta = inspect_gguf_file(Path(lora_path.strip()))
            clean_lora = lora_meta.path

        now = utc_now()
        new_id = model_id or f"model-{uuid.uuid4().hex[:10]}"
        with self._session_factory() as session:
            existing = session.get(ModelProfile, new_id)
            if existing is not None:
                existing.name = clean_name
                existing.file_path = meta.path
                existing.lora_path = clean_lora
                existing.size_bytes = meta.size_bytes
                existing.context_length = max(512, context_length)
                existing.gpu_layers = max(0, gpu_layers)
                existing.supports_vision = bool(supports_vision)
                existing.notes = notes
                existing.updated_at = now
                session.commit()
                session.refresh(existing)
                self.invalidate_status_cache()
                return _model_to_view(existing)

            row = ModelProfile(
                id=new_id,
                name=clean_name,
                source=source,
                file_path=meta.path,
                lora_path=clean_lora,
                download_url=download_url,
                sha256=sha256,
                size_bytes=meta.size_bytes,
                params_b=params_b,
                quantization=quantization,
                context_length=max(512, context_length),
                gpu_layers=max(0, gpu_layers),
                supports_vision=bool(supports_vision),
                is_active=False,
                notes=notes,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            self.invalidate_status_cache()
            return _model_to_view(row)

    async def start_download(
        self,
        *,
        name: str,
        url: str,
        catalog_id: str | None = None,
        sha256: str | None = None,
        supports_vision: bool = False,
        params_b: str | None = None,
        quantization: str | None = None,
        context_length: int = 8192,
        gpu_layers: int = 24,
    ) -> DownloadJobView:
        clean_url = url.strip()
        if not clean_url.startswith(("https://", "http://")):
            raise ValueError("URL загрузки должен начинаться с https:// или http://.")
        models_dir = self._settings.resolved_models_dir.resolve()
        models_dir.mkdir(parents=True, exist_ok=True)
        filename = _sanitize_filename(clean_url, name)
        target_path = (models_dir / filename).resolve()
        if target_path.parent != models_dir:
            raise ValueError("Небезопасный путь сохранения модели.")

        job_id = f"dl-{uuid.uuid4().hex[:10]}"
        expected_sha = sha256.strip().lower() if sha256 and sha256.strip() else None
        job = DownloadJobView(
            job_id=job_id,
            name=name.strip() or filename,
            url=clean_url,
            target_path=str(target_path),
            status="queued",
            sha256_expected=expected_sha,
        )
        self._download_jobs[job_id] = job
        self.invalidate_status_cache()
        parsed_params = Decimal(params_b) if params_b else None
        task = asyncio.create_task(
            self._run_download(
                job=job,
                target_path=target_path,
                catalog_id=catalog_id,
                supports_vision=supports_vision,
                params_b=parsed_params,
                quantization=quantization,
                context_length=context_length,
                gpu_layers=gpu_layers,
            )
        )
        self._download_tasks[job_id] = task
        return job

    async def _run_download(
        self,
        *,
        job: DownloadJobView,
        target_path: Path,
        catalog_id: str | None,
        supports_vision: bool,
        params_b: Decimal | None,
        quantization: str | None,
        context_length: int,
        gpu_layers: int,
    ) -> None:
        tmp_path = target_path.with_suffix(target_path.suffix + f".{job.job_id}.part")
        hasher = hashlib.sha256()
        started = time.monotonic()
        verify: Any = True if self._download_transport is not None else create_ssl_context()
        try:
            job.status = "downloading"
            async with (
                httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0),
                    follow_redirects=True,
                    transport=self._download_transport,
                    verify=verify,
                ) as client,
                client.stream("GET", job.url) as response,
            ):
                response.raise_for_status()
                content_len = response.headers.get("content-length")
                if content_len and content_len.isdigit():
                    job.total_bytes = int(content_len)
                with tmp_path.open("wb") as fh:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if job.job_id in self._cancel_flags:
                            job.status = "cancelled"
                            tmp_path.unlink(missing_ok=True)
                            return
                        fh.write(chunk)
                        hasher.update(chunk)
                        job.bytes_downloaded += len(chunk)
                        elapsed = max(time.monotonic() - started, 0.001)
                        mbps = (Decimal(job.bytes_downloaded) / Decimal(1024 * 1024)) / Decimal(
                            str(elapsed)
                        )
                        job.speed_mbps = format(mbps.quantize(Decimal("0.1")), "f")
                        if job.total_bytes and job.total_bytes > 0:
                            pct = (Decimal(job.bytes_downloaded) * Decimal(100)) / Decimal(
                                job.total_bytes
                            )
                            job.progress_pct = format(pct.quantize(Decimal("0.1")), "f")

            job.status = "verifying"
            actual_sha = hasher.hexdigest().lower()
            job.sha256_actual = actual_sha
            if job.sha256_expected and actual_sha != job.sha256_expected:
                tmp_path.unlink(missing_ok=True)
                job.status = "failed"
                job.error = (
                    f"Несовпадение SHA-256: ожидалось {job.sha256_expected[:12]}…, "
                    f"получено {actual_sha[:12]}…"
                )
                return

            tmp_path.replace(target_path)
            registered = self.register_local_model(
                name=job.name,
                file_path=str(target_path),
                context_length=context_length,
                gpu_layers=gpu_layers,
                supports_vision=supports_vision,
                source="download",
                download_url=job.url,
                sha256=actual_sha,
                params_b=params_b,
                quantization=quantization,
                model_id=catalog_id,
            )
            job.model_id = registered.id
            job.progress_pct = "100.0"
            job.status = "completed"
        except asyncio.CancelledError:
            tmp_path.unlink(missing_ok=True)
            job.status = "cancelled"
        except Exception as exc:  # noqa: BLE001
            tmp_path.unlink(missing_ok=True)
            job.status = "failed"
            job.error = redact_secrets(str(exc)) or type(exc).__name__
        finally:
            self._cancel_flags.discard(job.job_id)
            self.invalidate_status_cache()

    def get_download_job(self, job_id: str) -> DownloadJobView | None:
        return self._download_jobs.get(job_id)

    def cancel_download(self, job_id: str) -> DownloadJobView:
        job = self._download_jobs.get(job_id)
        if job is None:
            raise KeyError(f"Задача загрузки '{job_id}' не найдена.")
        if job.status in {"queued", "downloading", "verifying"}:
            self._cancel_flags.add(job_id)
            task = self._download_tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
            job.status = "cancelled"
        self.invalidate_status_cache()
        return job

    async def detect_ollama(
        self,
        ollama_url: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> tuple[bool, list[str]]:
        with self._session_factory() as session:
            cfg = self._load_config(session)
            target_url = (ollama_url or cfg.ollama_url or self._settings.ollama_url).rstrip("/")
        now = time.monotonic()
        if not force_refresh:
            cached = self._ollama_cache.get(target_url)
            if cached is not None and (now - cached[0]) < self._status_ttl_sec:
                return cached[1][0], list(cached[1][1])
        try:
            async with httpx.AsyncClient(
                timeout=0.6,
                transport=self._ollama_transport,
            ) as client:
                resp = await client.get(f"{target_url}/api/tags")
                resp.raise_for_status()
                payload = resp.json()
        except Exception:  # noqa: BLE001
            result: tuple[bool, list[str]] = (False, [])
            self._ollama_cache[target_url] = (time.monotonic(), result)
            return result
        raw_models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            result = (True, [])
            self._ollama_cache[target_url] = (time.monotonic(), result)
            return result
        names: list[str] = []
        for entry in raw_models:
            if isinstance(entry, dict) and entry.get("name"):
                names.append(str(entry["name"]))
        result = (True, names)
        self._ollama_cache[target_url] = (time.monotonic(), result)
        return result[0], list(result[1])

    async def select_ollama_model(
        self,
        model: str,
        ollama_url: str | None = None,
    ) -> ModelHubStatus:
        clean_model = model.strip()
        if not clean_model:
            raise ValueError("Укажите имя модели Ollama.")
        # Single-slot policy: always terminate local llama-server first.
        self._stop_server_process()
        with self._session_factory() as session:
            cfg = self._load_config(session)
            cfg.active_mode = "ollama"
            cfg.active_model_id = None
            cfg.ollama_model = clean_model
            if ollama_url and ollama_url.strip():
                cfg.ollama_url = ollama_url.strip().rstrip("/")
            for row in session.execute(select(ModelProfile)).scalars().all():
                row.is_active = False
            cfg.updated_at = utc_now()
            session.commit()
        self.invalidate_status_cache()
        return await self.get_status(force_refresh=True)

    async def load_model(self, model_id: str) -> ModelHubStatus:
        with self._session_factory() as session:
            cfg = self._load_config(session)
            row = session.get(ModelProfile, model_id)
            if row is None:
                raise KeyError(f"Модель '{model_id}' не найдена.")
            if not row.file_path:
                raise ValueError(f"У модели '{row.name}' не задан путь к файлу .gguf.")
            meta = inspect_gguf_file(Path(row.file_path))
            lora_path = row.lora_path
            if lora_path:
                inspect_gguf_file(Path(lora_path))
            executable = self._find_llama_server(cfg.llama_server_path)
            if not executable:
                raise FileNotFoundError(
                    "llama-server.exe не найден. Укажите путь в Model Hub, "
                    "положите бинарник в data/bin/ или используйте Ollama / Cloud BYOK."
                )
            ctx_size = row.context_length or cfg.ctx_size
            gpu_layers = row.gpu_layers if row.gpu_layers >= 0 else cfg.n_gpu_layers

        # Strict single-slot Auto-Swap: stop previous server BEFORE spawning new one.
        self._stop_server_process()
        port = _pick_free_local_port()
        args = build_llama_server_args(
            executable=executable,
            model_path=meta.path,
            port=port,
            ctx_size=ctx_size,
            gpu_layers=gpu_layers,
            lora_path=lora_path,
        )
        logger.info(
            "Starting llama-server on 127.0.0.1:%s (model=%s, gpu_layers=%s)",
            port,
            model_id,
            gpu_layers,
        )
        self._process = self._process_factory(args)
        self._server_port = port
        self._server_model_id = model_id

        with self._session_factory() as session:
            cfg = self._load_config(session)
            cfg.active_mode = "local_gguf"
            cfg.active_model_id = model_id
            cfg.battery_saver_enabled = False
            cfg.ctx_size = ctx_size
            cfg.n_gpu_layers = gpu_layers
            cfg.updated_at = utc_now()
            for m in session.execute(select(ModelProfile)).scalars().all():
                m.is_active = m.id == model_id
            session.commit()
        self.invalidate_status_cache()
        return await self.get_status(force_refresh=True)

    async def unload_model(self) -> ModelHubStatus:
        self._stop_server_process()
        with self._session_factory() as session:
            cfg = self._load_config(session)
            cfg.active_mode = "fallback"
            cfg.active_model_id = None
            cfg.updated_at = utc_now()
            for m in session.execute(select(ModelProfile)).scalars().all():
                m.is_active = False
            session.commit()
        self.invalidate_status_cache()
        return await self.get_status(force_refresh=True)

    async def update_cloud_config(
        self,
        *,
        enabled: bool | None = None,
        battery_saver_enabled: bool | None = None,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        ollama_url: str | None = None,
        ollama_model: str | None = None,
        llama_server_path: str | None = None,
        ctx_size: int | None = None,
        n_gpu_layers: int | None = None,
    ) -> ModelHubStatus:
        vault_key = vault_key_for_llm_cloud()
        if clear_api_key:
            self._vault.delete_token(vault_key)
        elif api_key is not None and api_key.strip():
            self._vault.set_token(vault_key, api_key.strip())

        stop_local = bool(battery_saver_enabled) or bool(enabled)
        if stop_local:
            self._stop_server_process()

        with self._session_factory() as session:
            cfg = self._load_config(session)
            if base_url is not None:
                cfg.cloud_base_url = base_url.strip() or None
            if model is not None:
                cfg.cloud_model = model.strip() or None
            if ollama_url is not None and ollama_url.strip():
                cfg.ollama_url = ollama_url.strip().rstrip("/")
            if ollama_model is not None:
                cfg.ollama_model = ollama_model.strip() or None
            if llama_server_path is not None:
                cfg.llama_server_path = llama_server_path.strip() or None
            if ctx_size is not None:
                cfg.ctx_size = max(512, ctx_size)
            if n_gpu_layers is not None:
                cfg.n_gpu_layers = max(0, n_gpu_layers)
            if battery_saver_enabled is not None:
                cfg.battery_saver_enabled = battery_saver_enabled
            cfg.cloud_api_key_ref = vault_key if self._vault.has_token(vault_key) else None

            if enabled is True:
                cfg.active_mode = "cloud_byok"
                cfg.active_model_id = None
                for m in session.execute(select(ModelProfile)).scalars().all():
                    m.is_active = False
            elif enabled is False and cfg.active_mode == "cloud_byok":
                cfg.active_mode = "fallback"
            elif battery_saver_enabled is True and cfg.active_mode == "local_gguf":
                cfg.active_mode = "cloud_byok" if cfg.cloud_base_url else "fallback"
                cfg.active_model_id = None
                for m in session.execute(select(ModelProfile)).scalars().all():
                    m.is_active = False
            cfg.updated_at = utc_now()
            session.commit()
        self.invalidate_status_cache()
        return await self.get_status(force_refresh=True)

    async def get_status(self, *, force_refresh: bool = False) -> ModelHubStatus:
        alive = self._is_process_alive()
        now = time.monotonic()
        if (
            not force_refresh
            and self._status_cache is not None
            and (now - self._status_cache_at) < self._status_ttl_sec
            and self._status_cache.server_running == alive
        ):
            if any(not task.done() for task in self._download_tasks.values()):
                return self._status_cache.model_copy(
                    update={"download_jobs": list(self._download_jobs.values())}
                )
            return self._status_cache

        hw = await asyncio.to_thread(self._hardware_provider)
        ollama_running, ollama_models = await self.detect_ollama(force_refresh=force_refresh)
        alive = self._is_process_alive()
        with self._session_factory() as session:
            cfg = self._load_config(session)
            models = (
                session.execute(select(ModelProfile).order_by(ModelProfile.created_at.desc()))
                .scalars()
                .all()
            )
            active_name: str | None = None
            if cfg.active_mode == "local_gguf" and cfg.active_model_id:
                match = next((m for m in models if m.id == cfg.active_model_id), None)
                active_name = match.name if match else None
            elif cfg.active_mode == "ollama":
                active_name = cfg.ollama_model
            elif cfg.active_mode == "cloud_byok":
                active_name = cfg.cloud_model

            llama_path = self._find_llama_server(cfg.llama_server_path)
            vault_key = vault_key_for_llm_cloud()
            stored_key = self._vault.get_token(vault_key)
            server_pid = self._process.pid if (alive and self._process is not None) else None
            server_port = self._server_port if alive else None
            server_url = f"http://127.0.0.1:{server_port}" if server_port else None

            status = ModelHubStatus(
                active_mode=cfg.active_mode,  # type: ignore[arg-type]
                active_model_id=cfg.active_model_id,
                active_model_name=active_name,
                server_running=alive,
                server_pid=server_pid,
                server_url=server_url,
                server_port=server_port,
                llama_server_path=llama_path,
                llama_server_found=llama_path is not None,
                ollama_url=cfg.ollama_url,
                ollama_running=ollama_running,
                ollama_models=ollama_models,
                ollama_model=cfg.ollama_model,
                cloud_base_url=cfg.cloud_base_url,
                cloud_model=cfg.cloud_model,
                cloud_key_configured=stored_key is not None,
                cloud_key_masked=mask_token(stored_key),
                battery_saver_enabled=bool(cfg.battery_saver_enabled),
                ctx_size=cfg.ctx_size,
                n_gpu_layers=cfg.n_gpu_layers,
                max_active_slots=1,
                hardware=hw,
                registered_models=[_model_to_view(m) for m in models],
                download_jobs=list(self._download_jobs.values()),
            )
        self._status_cache = status
        self._status_cache_at = time.monotonic()
        return status

    def get_catalog(self) -> list[ModelCatalogItem]:
        hw = self._hardware_provider()
        with self._session_factory() as session:
            models = session.execute(select(ModelProfile)).scalars().all()
        by_id = {m.id: m for m in models}
        by_url = {m.download_url: m for m in models if m.download_url}
        items: list[ModelCatalogItem] = []
        for preset in CATALOG_PRESETS:
            compat = evaluate_model_compatibility(
                Decimal(preset.params_b),
                Decimal(preset.size_gb),
                preset.supports_vision,
                hw,
            )
            match = by_id.get(preset.id) or by_url.get(preset.download_url)
            items.append(
                ModelCatalogItem(
                    **preset.model_dump(),
                    compatibility=compat.compatibility,
                    compatibility_label=compat.compatibility_label,
                    estimated_ram_gb=compat.estimated_ram_gb,
                    recommended_gpu_layers=compat.recommended_gpu_layers,
                    note=compat.note,
                    installed=match is not None,
                    installed_model_id=match.id if match is not None else None,
                )
            )
        return items

    def get_inference_target(self) -> InferenceTarget | None:
        """Return active OpenAI-compatible inference endpoint, or None for fallback."""
        with self._session_factory() as session:
            cfg = self._load_config(session)
            mode = cfg.active_mode
            if mode == "local_gguf" and self._is_process_alive() and self._server_port:
                model_row = (
                    session.get(ModelProfile, cfg.active_model_id) if cfg.active_model_id else None
                )
                return InferenceTarget(
                    provider="local_gguf",
                    base_url=f"http://127.0.0.1:{self._server_port}/v1",
                    model=model_row.name if model_row else "local-gguf",
                    api_key=None,
                    supports_vision=bool(model_row.supports_vision) if model_row else False,
                )
            if mode == "ollama" and cfg.ollama_model:
                return InferenceTarget(
                    provider="ollama",
                    base_url=_normalize_openai_base_url(cfg.ollama_url),
                    model=cfg.ollama_model,
                    api_key=None,
                    supports_vision="vl" in cfg.ollama_model.lower()
                    or "vision" in cfg.ollama_model.lower(),
                )
            if mode == "cloud_byok" and cfg.cloud_base_url and cfg.cloud_model:
                key = self._vault.get_token(vault_key_for_llm_cloud())
                return InferenceTarget(
                    provider="cloud_byok",
                    base_url=_normalize_openai_base_url(cfg.cloud_base_url),
                    model=cfg.cloud_model,
                    api_key=key,
                    supports_vision="vl" in cfg.cloud_model.lower()
                    or "gpt-4o" in cfg.cloud_model.lower()
                    or "gemini" in cfg.cloud_model.lower()
                    or "claude" in cfg.cloud_model.lower(),
                )
        return None
