"""FastAPI router for Stage 8 Safe Python Plugin SDK endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from src.core.logging import redact_secrets
from src.plugins.manager import PluginManager, PluginNotFoundError, PluginValidationError


class TogglePluginBody(BaseModel):
    """Optional request body for toggling a plugin."""

    enabled: bool | None = None


class PluginSourceBody(BaseModel):
    """Request body for updating an existing plugin's source code."""

    source: str = Field(min_length=1, max_length=200_000)


class CreatePluginBody(BaseModel):
    """Request body for creating a new AST-validated plugin."""

    id: str = Field(min_length=1, max_length=80)
    source: str = Field(min_length=1, max_length=200_000)


def create_plugins_router(plugin_manager: PluginManager) -> APIRouter:
    """Create APIRouter under /api/v1 exposing Safe Python Plugin SDK endpoints."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/plugins")
    async def list_plugins() -> dict[str, Any]:
        try:
            plugins = plugin_manager.list_plugins()
            return {
                "plugins": plugins,
                "count": len(plugins),
                "screener_badges": plugin_manager.get_screener_badges(),
                "incidents": plugin_manager.get_incidents(),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/plugins/create")
    async def create_plugin(body: CreatePluginBody) -> dict[str, Any]:
        try:
            return plugin_manager.create_plugin(body.id, body.source)
        except PluginValidationError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Плагин заблокирован проверкой безопасности AST.",
                    "errors": exc.errors,
                },
            ) from None
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/plugins/overlays/{ticker}")
    async def get_plugin_overlays(ticker: str) -> dict[str, Any]:
        clean = ticker.strip().upper().lstrip("@")
        if not clean:
            raise HTTPException(status_code=400, detail="Тикер не может быть пустым.")
        try:
            overlays = plugin_manager.get_overlays(clean)
            return {"ticker": clean, "overlays": overlays, "count": len(overlays)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/plugins/{plugin_id}/toggle")
    async def toggle_plugin(
        plugin_id: str,
        body: TogglePluginBody | None = None,
    ) -> dict[str, Any]:
        desired = body.enabled if body is not None else None
        try:
            return plugin_manager.toggle_plugin(plugin_id, enabled=desired)
        except PluginNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/plugins/{plugin_id}/run")
    async def run_plugin(
        plugin_id: str,
        ticker: str = Query(default="SBER", min_length=1, max_length=32),
    ) -> dict[str, Any]:
        try:
            result = await plugin_manager.run_plugin_async(plugin_id, ticker=ticker)
            return result.to_dict()
        except PluginNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/plugins/{plugin_id}/source")
    async def get_plugin_source(plugin_id: str) -> dict[str, Any]:
        try:
            return plugin_manager.get_source(plugin_id)
        except PluginNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.delete("/plugins/{plugin_id}", status_code=204)
    async def delete_plugin(plugin_id: str) -> None:
        try:
            await run_in_threadpool(plugin_manager.delete_plugin, plugin_id)
        except PluginNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.put("/plugins/{plugin_id}/source")
    async def update_plugin_source(plugin_id: str, body: PluginSourceBody) -> dict[str, Any]:
        try:
            return plugin_manager.update_source(plugin_id, body.source)
        except PluginValidationError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Плагин заблокирован проверкой безопасности AST.",
                    "errors": exc.errors,
                },
            ) from None
        except PluginNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
