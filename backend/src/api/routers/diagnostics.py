"""Sanitized diagnostic bundle endpoint (Stage 22-2A)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from src.core.logging import redact_secrets
from src.services.diagnostics_bundle import DiagnosticsBundleService
from src.services.soak_health import SoakHealthService


def create_diagnostics_router(
    bundle_service: DiagnosticsBundleService,
    soak_health: SoakHealthService | None = None,
    *,
    auth_configured: bool = False,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing `GET /diagnostics/bundle.zip`."""
    router = APIRouter(prefix="/api/v1")

    if soak_health is not None:

        @router.get("/diagnostics/soak-health")
        async def get_soak_health() -> dict[str, object]:
            if not auth_configured:
                raise HTTPException(status_code=401, detail="Session authentication required")
            return await asyncio.to_thread(soak_health.snapshot)

    @router.get("/diagnostics/bundle.zip")
    async def download_diagnostics_bundle() -> Response:
        try:
            payload, filename = await asyncio.to_thread(bundle_service.build_bundle)
        except Exception as exc:  # noqa: BLE001 - bundle errors must stay redacted
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None
        return Response(
            content=payload,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Bundle-Bytes": str(len(payload)),
                "Cache-Control": "no-store",
            },
        )

    return router
