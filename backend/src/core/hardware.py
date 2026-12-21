"""Hardware telemetry for CPU, RAM, GPU/VRAM, and PyTorch device budget."""

from __future__ import annotations

import platform
import shutil
import subprocess
from decimal import Decimal
from typing import Any

import psutil
from pydantic import BaseModel

_GIB = Decimal(1024**3)


class GpuInfo(BaseModel):
    name: str
    vram_total_gb: float | None = None
    vram_free_gb: float | None = None
    driver_version: str | None = None
    cuda_available: bool = False
    backend: str = "cpu"


class HardwareTelemetry(BaseModel):
    os_name: str
    cpu_model: str
    physical_cores: int | None
    logical_cores: int
    ram_total_gb: float
    ram_used_gb: float
    ram_free_gb: float
    ram_percent: float
    process_rss_mb: float | None = None
    gpus: list[GpuInfo]
    torch_version: str | None
    cuda_available: bool
    recommended_llm_slot: str
    max_active_llm_slots: int = 1
    ml_device_policy: str = "cpu"


def _bytes_to_gb(value: int | float | None) -> float | None:
    if value is None or value <= 0:
        return None
    return float((Decimal(str(value)) / _GIB).quantize(Decimal("0.1")))


def get_process_rss_mb() -> float | None:
    """Return current TradeCursor backend process RSS memory in MiB."""
    try:
        rss_bytes = psutil.Process().memory_info().rss
        if rss_bytes <= 0:
            return None
        return float((Decimal(str(rss_bytes)) / Decimal(1024**2)).quantize(Decimal("0.1")))
    except (psutil.Error, OSError):
        return None


def _probe_nvidia_smi() -> list[GpuInfo]:
    if shutil.which("nvidia-smi") is None:
        return []
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    gpus: list[GpuInfo] = []
    for line in proc.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            total_mib = float(parts[1])
            free_mib = float(parts[2])
        except ValueError:
            total_mib, free_mib = 0.0, 0.0
        gpus.append(
            GpuInfo(
                name=parts[0],
                vram_total_gb=round(total_mib / 1024, 1) if total_mib > 0 else None,
                vram_free_gb=round(free_mib / 1024, 1) if free_mib > 0 else None,
                driver_version=parts[3] or None,
                cuda_available=True,
                backend="cuda",
            )
        )
    return gpus


def _probe_windows_gpus() -> list[GpuInfo]:
    if platform.system() != "Windows":
        return []
    cmd = (
        "Get-CimInstance Win32_VideoController | "
        "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    import json

    try:
        parsed: Any = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    rows = parsed if isinstance(parsed, list) else [parsed]
    gpus: list[GpuInfo] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "Unknown GPU").strip()
        raw_ram = row.get("AdapterRAM")
        vram_gb = _bytes_to_gb(int(raw_ram)) if isinstance(raw_ram, (int, float)) else None
        gpus.append(
            GpuInfo(
                name=name,
                vram_total_gb=vram_gb,
                vram_free_gb=None,
                driver_version=str(row.get("DriverVersion") or "") or None,
                cuda_available=False,
                backend="vulkan/igpu"
                if "radeon" in name.lower() or "intel" in name.lower()
                else "cpu",
            )
        )
    return gpus


def _probe_cpu_model() -> str:
    if platform.system() == "Windows":
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return platform.processor() or platform.machine()


def _probe_torch() -> tuple[str | None, bool]:
    try:
        import torch

        return str(torch.__version__), bool(torch.cuda.is_available())
    except Exception:  # noqa: BLE001
        return None, False


def _recommend_llm_slot(ram_total_gb: float, has_cuda: bool, max_vram_gb: float | None) -> str:
    if has_cuda and max_vram_gb is not None and max_vram_gb >= 12.0:
        return "1 слот: CUDA GGUF 14B Q4_K_M"
    if has_cuda and max_vram_gb is not None and max_vram_gb >= 6.0:
        return "1 слот: CUDA GGUF 7B Q4_K_M"
    if ram_total_gb >= 24.0:
        return "1 слот: CPU/Vulkan GGUF 7B–8B Q4_K_M (32 ГБ DDR5)"
    return "1 слот: CPU GGUF 3B–4B Q4_K_M"


def collect_hardware_telemetry() -> HardwareTelemetry:
    """Gather live RAM/CPU/GPU telemetry without mutating GPU state."""
    vm = psutil.virtual_memory()
    ram_total_gb = _bytes_to_gb(vm.total) or 0.0
    ram_used_gb = _bytes_to_gb(vm.used) or 0.0
    ram_free_gb = _bytes_to_gb(vm.available) or 0.0

    nvidia_gpus = _probe_nvidia_smi()
    gpus = nvidia_gpus if nvidia_gpus else _probe_windows_gpus()
    torch_version, torch_cuda = _probe_torch()
    has_cuda = torch_cuda or any(g.cuda_available for g in gpus)
    max_vram = max((g.vram_total_gb for g in gpus if g.vram_total_gb), default=None)

    return HardwareTelemetry(
        os_name=f"{platform.system()} {platform.release()}",
        cpu_model=_probe_cpu_model(),
        physical_cores=psutil.cpu_count(logical=False),
        logical_cores=psutil.cpu_count(logical=True) or 1,
        ram_total_gb=ram_total_gb,
        ram_used_gb=ram_used_gb,
        ram_free_gb=ram_free_gb,
        ram_percent=float(Decimal(str(vm.percent)).quantize(Decimal("0.1"))),
        process_rss_mb=get_process_rss_mb(),
        gpus=gpus,
        torch_version=torch_version,
        cuda_available=has_cuda,
        recommended_llm_slot=_recommend_llm_slot(ram_total_gb, has_cuda, max_vram),
        max_active_llm_slots=1,
        ml_device_policy="cpu",
    )
