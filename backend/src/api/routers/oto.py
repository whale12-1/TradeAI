"""FastAPI router for Stage 28B OTO ('По исполнению') linked orders."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from src.brokers.base import BrokerAuthError, BrokerError, ReadOnlyBrokerError
from src.core.logging import redact_secrets
from src.services.oto_orders import (
    OtoConflictError,
    OtoCreateRequest,
    OtoNotFoundError,
    OtoOrderService,
    OtoPreviewRequest,
)


def create_oto_router(oto_service: OtoOrderService) -> APIRouter:
    """Create APIRouter exposing ``/api/v1/orders/oto`` endpoints."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/orders/oto")
    async def list_oto_orders(
        status: Annotated[str | None, Query(max_length=32)] = None,
        ticker: Annotated[str | None, Query(max_length=32)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> dict[str, Any]:
        orders = oto_service.list_orders(status=status, ticker=ticker, limit=limit)
        return {"orders": [o.model_dump(mode="json") for o in orders], "count": len(orders)}

    @router.post("/orders/oto/preview")
    async def preview_oto_order(body: OtoPreviewRequest) -> dict[str, Any]:
        try:
            return await oto_service.preview_oto(body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/oto")
    async def create_oto_order(body: OtoCreateRequest) -> dict[str, Any]:
        try:
            created = await oto_service.create_oto(body)
            return created.model_dump(mode="json")
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except OtoConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.delete("/orders/oto/{oto_id}")
    async def delete_oto_order(
        oto_id: str,
        cancel_entry: Annotated[bool, Query()] = True,
    ) -> dict[str, Any]:
        try:
            cancelled = await oto_service.disarm_oto(oto_id, cancel_entry=cancel_entry)
            return cancelled.model_dump(mode="json")
        except OtoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except OtoConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None

    return router
