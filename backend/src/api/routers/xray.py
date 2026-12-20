"""FastAPI router for Account X-Ray analytics, trade imports, and personal Meta-Model."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.brokers.base import BrokerAuthError, BrokerError
from src.core.logging import redact_secrets
from src.services.xray import XrayService


class CoachRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)
    days: int | None = Field(default=None, ge=1, le=1095)


class DemoImportRequest(BaseModel):
    count: int = Field(default=180, ge=40, le=500)


class TInvestImportRequest(BaseModel):
    days: int = Field(default=180, ge=1, le=1095)


def create_xray_router(
    xray_service: XrayService,
    post_trade_service: Any | None = None,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing Account X-Ray & personal Meta-Model endpoints."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/xray/summary")
    async def get_xray_summary() -> dict[str, Any]:
        try:
            return xray_service.get_summary()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/xray/import/demo")
    async def import_demo_trades(
        body: DemoImportRequest | None = None,
    ) -> dict[str, Any]:
        req = body if body is not None else DemoImportRequest()
        try:
            return xray_service.import_demo_trades(count=req.count)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/xray/import/paper")
    async def import_paper_trades() -> dict[str, Any]:
        try:
            return xray_service.import_paper_trades()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/xray/import/tinvest")
    async def import_tinvest_trades(
        body: TInvestImportRequest | None = None,
    ) -> dict[str, Any]:
        req = body if body is not None else TInvestImportRequest()
        try:
            return await xray_service.import_tinvest_trades(days=req.days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/xray/train")
    async def train_meta_model() -> dict[str, Any]:
        try:
            return xray_service.train_meta_model()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.delete("/xray/trades")
    async def clear_xray_trades() -> dict[str, Any]:
        try:
            return xray_service.clear_trades()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/post-trade/trades")
    async def post_trade_trades(limit: int = 100, days: int | None = None) -> dict[str, Any]:
        if post_trade_service is None:
            raise HTTPException(status_code=503, detail="Post-Trade сервис недоступен.")
        try:
            items = post_trade_service.list_metrics(limit=limit, days=days)
            return {"items": [m.model_dump(mode="json") for m in items], "count": len(items)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/post-trade/summary")
    async def post_trade_summary(limit: int = 100, days: int | None = None) -> dict[str, Any]:
        if post_trade_service is None:
            raise HTTPException(status_code=503, detail="Post-Trade сервис недоступен.")
        try:
            summary: dict[str, Any] = post_trade_service.summary(limit=limit, days=days)
            return summary
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/post-trade/coach")
    async def post_trade_coach(body: CoachRequest | None = None) -> dict[str, Any]:
        if post_trade_service is None:
            raise HTTPException(status_code=503, detail="Post-Trade сервис недоступен.")
        req = body if body is not None else CoachRequest()
        try:
            result: dict[str, Any] = await post_trade_service.coach(limit=req.limit, days=req.days)
            return result
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
