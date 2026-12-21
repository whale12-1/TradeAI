"""Non-blocking cached hardware telemetry service with stale-while-revalidate."""

from __future__ import annotations

import asyncio
import logging
import platform
import time
from collections.abc import Callable
from decimal import Decimal

import psutil

from src.core.hardware import (
    HardwareTelemetry,
    _bytes_to_gb,
    _recommend_llm_slot,
    collect_hardware_telemetry,
    get_process_rss_mb,
)
from src.core.logging import redact_secrets

logger = logging.getLogger(__name__)


def _build_fast_fallback_telemetry() -> HardwareTelemetry:
    """Build an instant (< 1 ms) CPU/RAM snapshot with zero subprocess or torch calls."""
    vm = psutil.virtual_memory()
    ram_total_gb = _bytes_to_gb(vm.total) or 0.0
    ram_used_gb = _bytes_to_gb(vm.used) or 0.0
    ram_free_gb = _bytes_to_gb(vm.available) or 0.0
    ram_percent = float(Decimal(str(vm.percent)).quantize(Decimal("0.1")))
    os_name = f"{platform.system()} {platform.release()}".strip()
    cpu_model = platform.processor() or platform.machine() or "CPU"
    return HardwareTelemetry(
        os_name=os_name,
        cpu_model=cpu_model,
        physical_cores=psutil.cpu_count(logical=False),
        logical_cores=psutil.cpu_count(logical=True) or 1,
        ram_total_gb=ram_total_gb,
        ram_used_gb=ram_used_gb,
        ram_free_gb=ram_free_gb,
        ram_percent=ram_percent,
        process_rss_mb=get_process_rss_mb(),
        gpus=[],
        torch_version=None,
        cuda_available=False,
        recommended_llm_slot=_recommend_llm_slot(ram_total_gb, False, None),
        max_active_llm_slots=1,
        ml_device_policy="cpu",
    )


class HardwareTelemetryService:
    """RAM-cached wrapper around ``collect_hardware_telemetry`` that never blocks the loop."""

    def __init__(
        self,
        collector: Callable[[], HardwareTelemetry] = collect_hardware_telemetry,
        *,
        ttl_sec: float = 30.0,
    ) -> None:
        self._collector = collector
        self._ttl_sec = max(0.0, float(ttl_sec))
        self._cached: HardwareTelemetry | None = None
        self._cached_at: float = 0.0
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._refresh_task: asyncio.Task[None] | None = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _is_fresh(self) -> bool:
        return self._cached is not None and (time.monotonic() - self._cached_at) < self._ttl_sec

    @property
    def is_warm(self) -> bool:
        """Return True once the full hardware collector has populated the cache."""
        return self._cached is not None

    def get_cached_sync(self) -> HardwareTelemetry:
        """Return cached telemetry immediately or an instant fallback without subprocess calls."""
        if self._cached is not None:
            return self._cached.model_copy(update={"process_rss_mb": get_process_rss_mb()})
        return _build_fast_fallback_telemetry()

    async def _run_collector_into_cache(self, *, force: bool) -> HardwareTelemetry:
        lock = self._get_lock()
        async with lock:
            if not force and self._is_fresh() and self._cached is not None:
                return self._cached
            telemetry = await asyncio.to_thread(self._collector)
            self._cached = telemetry
            self._cached_at = time.monotonic()
            return telemetry

    async def _background_refresh(self) -> None:
        try:
            await self._run_collector_into_cache(force=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Background hardware telemetry refresh failed: %s",
                redact_secrets(str(exc)),
            )
        finally:
            current = asyncio.current_task()
            if self._refresh_task is current:
                self._refresh_task = None

    def _ensure_refresh_task(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._refresh_task = asyncio.create_task(self._background_refresh())

    async def get_telemetry(self, *, force: bool = False) -> HardwareTelemetry:
        """Return cached telemetry, revalidating in background when stale."""
        if not force and self._cached is not None:
            fresh = self._cached.model_copy(update={"process_rss_mb": get_process_rss_mb()})
            if self._is_fresh():
                return fresh
            self._ensure_refresh_task()
            return fresh
        return await self._run_collector_into_cache(force=force)

    async def warmup(self) -> None:
        """Schedule a non-blocking background hardware telemetry refresh."""
        if self._is_fresh():
            return
        self._ensure_refresh_task()

    async def stop(self) -> None:
        """Cancel and await any in-flight background telemetry refresh task."""
        task = self._refresh_task
        self._refresh_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("Hardware telemetry refresh task failed during stop: %s", exc)
