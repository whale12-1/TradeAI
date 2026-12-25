"""REST API for the Transaction Pocket."""

from typing import Any

from fastapi import APIRouter, HTTPException, Response

from src.brokers.base import ReadOnlyBrokerError
from src.core.logging import redact_secrets
from src.services.transaction_pocket import (
    PocketConflictError,
    PocketExecuteRequest,
    PocketItemInput,
    PocketItemPatch,
    PocketItemView,
    PocketValidationReport,
    TransactionPocketService,
)


def create_pocket_router(service: TransactionPocketService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/pocket", tags=["pocket"])

    @router.get("")
    async def list_items() -> dict[str, Any]:
        items = service.list_items()
        return {"items": [item.model_dump(mode="json") for item in items], "count": len(items)}

    @router.post("/items", response_model=PocketItemView, status_code=201)
    async def create_item(body: PocketItemInput) -> PocketItemView:
        return service.create_item(body)

    @router.patch("/items/{item_id}", response_model=PocketItemView)
    async def update_item(item_id: str, body: PocketItemPatch) -> PocketItemView:
        try:
            return service.update_item(item_id, body)
        except KeyError:
            raise HTTPException(status_code=404, detail="Pocket item not found.") from None

    @router.delete("/items/{item_id}", status_code=204)
    async def delete_item(item_id: str) -> Response:
        if not service.delete_item(item_id):
            raise HTTPException(status_code=404, detail="Pocket item not found.")
        return Response(status_code=204)

    @router.delete("")
    async def clear() -> dict[str, int]:
        return {"deleted": service.clear()}

    @router.post("/validate", response_model=PocketValidationReport)
    async def validate() -> PocketValidationReport:
        return await service.validate()

    @router.post("/execute")
    async def execute(body: PocketExecuteRequest) -> dict[str, Any]:
        try:
            return await service.execute(body)
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except PocketConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None

    return router
