"""FastAPI router for Stage 8 modular terminal registry, storage manager, and workspaces."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.core.modules import (
    ModuleRegistry,
    UnknownModuleError,
    UnknownProfileError,
    WorkspaceConstraintError,
    WorkspaceNotFoundError,
)
from src.core.storage import StorageManager, UnsafeStoragePathError


class ToggleModuleRequest(BaseModel):
    """Optional request body for POST /api/v1/modules/{module_id}/toggle."""

    enabled: bool | None = None


class SetRetentionRequest(BaseModel):
    """Request body for PUT /api/v1/storage/{module_id}/retention."""

    retention_days: int = Field(ge=1, le=3650)


class CreateWorkspaceRequest(BaseModel):
    """Request body for POST /api/v1/workspaces."""

    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    view_type: str = Field(default="trading", min_length=1, max_length=32)
    layout: dict[str, Any] = Field(default_factory=dict)
    sort_order: int | None = None


class UpdateWorkspaceRequest(BaseModel):
    """Request body for PUT /api/v1/workspaces/{workspace_id}."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    view_type: str | None = Field(default=None, min_length=1, max_length=32)
    layout: dict[str, Any] | None = None
    sort_order: int | None = None


def create_modules_router(
    module_registry: ModuleRegistry,
    storage_manager: StorageManager,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing module, storage, and workspace endpoints."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/modules/status")
    def get_modules_status() -> dict[str, Any]:
        return module_registry.list_status(storage_manager=storage_manager)

    @router.post("/modules/{module_id}/toggle")
    def toggle_module(
        module_id: str,
        body: ToggleModuleRequest | None = None,
    ) -> dict[str, Any]:
        desired = body.enabled if body is not None else None
        try:
            toggled = module_registry.toggle_module(module_id, desired)
        except UnknownModuleError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        status = module_registry.list_status(storage_manager=storage_manager)
        return {**status, "toggled": toggled}

    @router.post("/modules/profile/{profile_id}")
    def apply_profile(profile_id: str) -> dict[str, Any]:
        try:
            return module_registry.apply_profile(profile_id, storage_manager=storage_manager)
        except UnknownProfileError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/modules/preset/{preset_id}")
    def apply_preset(preset_id: str) -> dict[str, Any]:
        try:
            return module_registry.apply_preset(preset_id, storage_manager=storage_manager)
        except UnknownProfileError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/storage/usage")
    def get_storage_usage() -> dict[str, Any]:
        return storage_manager.get_usage()

    @router.post("/storage/{module_id}/purge")
    def purge_module_storage(module_id: str) -> dict[str, Any]:
        try:
            return storage_manager.purge_module_cache(module_id)
        except UnknownModuleError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except UnsafeStoragePathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/storage/{module_id}/retention")
    def set_module_retention(module_id: str, body: SetRetentionRequest) -> dict[str, Any]:
        try:
            return module_registry.set_retention_days(module_id, body.retention_days)
        except UnknownModuleError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/workspaces")
    def list_workspaces() -> dict[str, Any]:
        return {"workspaces": module_registry.list_workspaces()}

    @router.post("/workspaces", status_code=201)
    def create_workspace(body: CreateWorkspaceRequest) -> dict[str, Any]:
        try:
            return module_registry.create_workspace(
                name=body.name,
                description=body.description,
                view_type=body.view_type,
                layout=body.layout,
                sort_order=body.sort_order,
            )
        except WorkspaceConstraintError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/workspaces/{workspace_id}")
    def update_workspace(workspace_id: str, body: UpdateWorkspaceRequest) -> dict[str, Any]:
        try:
            return module_registry.update_workspace(
                workspace_id,
                name=body.name,
                description=body.description,
                view_type=body.view_type,
                layout=body.layout,
                sort_order=body.sort_order,
            )
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceConstraintError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/workspaces/{workspace_id}")
    def delete_workspace(workspace_id: str) -> dict[str, Any]:
        try:
            deleted = module_registry.delete_workspace(workspace_id)
        except WorkspaceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except WorkspaceConstraintError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {**deleted, "workspaces": module_registry.list_workspaces()}

    return router
