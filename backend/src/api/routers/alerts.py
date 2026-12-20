"""FastAPI router for Stage 13A price and indicator alerts."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from src.core.logging import redact_secrets
from src.domain.alerts import (
    AlertCreateRequest,
    AlertEventView,
    AlertUpdateRequest,
    AlertView,
)
from src.services.alerts import AlertNotFoundError, AlertService


def create_alerts_router(alert_service: AlertService) -> APIRouter:
    """Create APIRouter exposing /api/v1/alerts CRUD and /api/v1/alerts/events."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/alerts", response_model=list[AlertView])
    async def list_alerts(
        ticker: Annotated[str | None, Query()] = None,
        status: Annotated[str | None, Query()] = None,
    ) -> list[AlertView]:
        return alert_service.list_alerts(ticker=ticker, status=status)

    @router.post("/alerts", response_model=AlertView, status_code=201)
    async def create_alert(body: AlertCreateRequest) -> AlertView:
        try:
            return alert_service.create_alert(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.get("/alerts/events", response_model=list[AlertEventView])
    async def list_alert_events(
        ticker: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[AlertEventView]:
        return alert_service.list_events(ticker=ticker, limit=limit)

    @router.patch("/alerts/{alert_id}", response_model=AlertView)
    async def update_alert(alert_id: str, body: AlertUpdateRequest) -> AlertView:
        try:
            return alert_service.update_alert(alert_id, body)
        except AlertNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.delete("/alerts/{alert_id}")
    async def delete_alert(alert_id: str) -> dict[str, bool]:
        deleted = alert_service.delete_alert(alert_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Алерт {alert_id} не найден.")
        return {"deleted": True}

    return router
