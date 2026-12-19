"""FastAPI router for unified `/api/v1/bootstrap` and cached `/api/v1/system/hardware`."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from fastapi import APIRouter

from src.services.bootstrap import BootstrapService
from src.services.hardware import HardwareTelemetryService


def create_bootstrap_router(
    bootstrap_service: BootstrapService,
    hardware_service: HardwareTelemetryService,
    ml_service: Any | None = None,
) -> APIRouter:
    """Create APIRouter exposing `/api/v1/bootstrap` and cached `/api/v1/system/hardware`."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/bootstrap")
    async def get_bootstrap() -> dict[str, Any]:
        return await bootstrap_service.build_bootstrap_payload()

    @router.get("/system/hardware")
    async def get_system_hardware() -> dict[str, Any]:
        telemetry = await hardware_service.get_telemetry()
        payload = telemetry.model_dump(mode="json")
        if ml_service is not None and hasattr(ml_service, "get_status"):
            raw_ml = ml_service.get_status()
            if is_dataclass(raw_ml) and not isinstance(raw_ml, type):
                payload["ml_status"] = asdict(raw_ml)
            elif isinstance(raw_ml, dict):
                payload["ml_status"] = raw_ml
            else:
                payload["ml_status"] = {}
        else:
            payload["ml_status"] = {}
        return payload

    return router
