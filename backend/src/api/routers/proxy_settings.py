"""Outbound proxy settings and bounded connectivity probe endpoints (Stage 22-2A)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from src.core.logging import redact_secrets
from src.core.proxy import ProxyConfigurationError
from src.core.vault import VaultError
from src.services.proxy_settings import (
    ProxySettingsService,
    ProxySettingsUpdate,
    ProxySettingsView,
    ProxyTestResult,
)


def create_proxy_settings_router(proxy_service: ProxySettingsService) -> APIRouter:
    """Create APIRouter under /api/v1 exposing `/settings/proxy` GET/PUT/test."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/settings/proxy", response_model=ProxySettingsView)
    def get_proxy_settings() -> ProxySettingsView:
        return proxy_service.get_settings()

    @router.put("/settings/proxy", response_model=ProxySettingsView)
    def update_proxy_settings(body: ProxySettingsUpdate) -> ProxySettingsView:
        try:
            return proxy_service.update_settings(body)
        except ProxyConfigurationError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        except VaultError as exc:
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/settings/proxy/test", response_model=ProxyTestResult)
    async def test_proxy_connection() -> ProxyTestResult:
        return await proxy_service.test_connection()

    return router
