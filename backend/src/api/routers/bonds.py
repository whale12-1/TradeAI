"""FastAPI router for Stage 19B interactive OFZ G-Curve analytics."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from src.core.logging import redact_secrets


def create_bonds_router(bonds_analytics_service: Any) -> APIRouter:
    """Create APIRouter exposing GET /api/v1/bonds/gcurve."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/bonds/gcurve")
    async def get_bonds_gcurve(
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        if bonds_analytics_service is None:
            raise HTTPException(status_code=503, detail="Модуль аналитики облигаций недоступен.")
        try:
            payload = bonds_analytics_service.get_gcurve(force_refresh=refresh)
            return dict(payload.model_dump(mode="json"))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
