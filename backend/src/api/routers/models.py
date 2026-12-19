"""FastAPI router for Model Hub (catalog, local GGUF/LoRA, downloads, Auto-Swap, BYOK)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.ai.model_hub import (
    DownloadJobView,
    ModelCatalogItem,
    ModelHub,
    ModelHubStatus,
    RegisteredModelView,
)
from src.core.logging import redact_secrets


class RegisterLocalModelRequest(BaseModel):
    name: str = Field(min_length=1)
    file_path: str = Field(min_length=1)
    lora_path: str | None = None
    context_length: int = Field(default=8192, ge=512, le=131072)
    gpu_layers: int = Field(default=24, ge=0, le=200)
    supports_vision: bool = False
    notes: str | None = None


class StartDownloadRequest(BaseModel):
    catalog_id: str | None = None
    name: str = Field(min_length=1)
    url: str = Field(min_length=1)
    sha256: str | None = None
    supports_vision: bool = False
    params_b: str | None = None
    quantization: str | None = None
    context_length: int = Field(default=8192, ge=512, le=131072)
    gpu_layers: int = Field(default=24, ge=0, le=200)


class CloudConfigRequest(BaseModel):
    enabled: bool | None = None
    battery_saver_enabled: bool | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    ollama_url: str | None = None
    ollama_model: str | None = None
    llama_server_path: str | None = None
    ctx_size: int | None = Field(default=None, ge=512, le=131072)
    n_gpu_layers: int | None = Field(default=None, ge=0, le=200)


class SelectOllamaRequest(BaseModel):
    model: str = Field(min_length=1)
    ollama_url: str | None = None


def create_models_router(model_hub: ModelHub) -> APIRouter:
    """Create APIRouter exposing Stage 2 Model Hub endpoints."""
    router = APIRouter()

    @router.get("/api/v1/models/status", response_model=ModelHubStatus)
    async def models_status() -> ModelHubStatus:
        return await model_hub.get_status()

    @router.get("/api/v1/models/catalog", response_model=list[ModelCatalogItem])
    async def models_catalog() -> list[ModelCatalogItem]:
        return model_hub.get_catalog()

    @router.post("/api/v1/models/register-local", response_model=RegisteredModelView)
    async def register_local(body: RegisterLocalModelRequest) -> RegisteredModelView:
        try:
            return model_hub.register_local_model(
                name=body.name,
                file_path=body.file_path,
                lora_path=body.lora_path,
                context_length=body.context_length,
                gpu_layers=body.gpu_layers,
                supports_vision=body.supports_vision,
                notes=body.notes,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/models/download", response_model=DownloadJobView)
    async def start_download(body: StartDownloadRequest) -> DownloadJobView:
        try:
            if body.params_b is not None:
                Decimal(body.params_b)
            return await model_hub.start_download(
                catalog_id=body.catalog_id,
                name=body.name,
                url=body.url,
                sha256=body.sha256,
                supports_vision=body.supports_vision,
                params_b=body.params_b,
                quantization=body.quantization,
                context_length=body.context_length,
                gpu_layers=body.gpu_layers,
            )
        except (ValueError, InvalidOperation) as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/models/downloads/{job_id}", response_model=DownloadJobView)
    async def get_download(job_id: str) -> DownloadJobView:
        job = model_hub.get_download_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Задача загрузки '{job_id}' не найдена.")
        return job

    @router.post("/api/v1/models/downloads/{job_id}/cancel", response_model=DownloadJobView)
    async def cancel_download(job_id: str) -> DownloadJobView:
        try:
            return model_hub.cancel_download(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/models/{model_id}/load", response_model=ModelHubStatus)
    async def load_model(model_id: str) -> ModelHubStatus:
        try:
            return await model_hub.load_model(model_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/models/unload", response_model=ModelHubStatus)
    async def unload_model() -> ModelHubStatus:
        return await model_hub.unload_model()

    @router.put("/api/v1/models/cloud-config", response_model=ModelHubStatus)
    async def update_cloud_config(body: CloudConfigRequest) -> ModelHubStatus:
        try:
            return await model_hub.update_cloud_config(
                enabled=body.enabled,
                battery_saver_enabled=body.battery_saver_enabled,
                base_url=body.base_url,
                model=body.model,
                api_key=body.api_key,
                clear_api_key=body.clear_api_key,
                ollama_url=body.ollama_url,
                ollama_model=body.ollama_model,
                llama_server_path=body.llama_server_path,
                ctx_size=body.ctx_size,
                n_gpu_layers=body.n_gpu_layers,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/models/ollama/select", response_model=ModelHubStatus)
    async def select_ollama(body: SelectOllamaRequest) -> ModelHubStatus:
        try:
            return await model_hub.select_ollama_model(
                model=body.model,
                ollama_url=body.ollama_url,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    return router
