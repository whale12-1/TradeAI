"""FastAPI router for Stage 28A Broker Transactions & Rejections Ledger."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from src.core.logging import redact_secrets
from src.services.transactions import TransactionLogService


def create_transactions_router(transaction_service: TransactionLogService) -> APIRouter:
    """Create APIRouter exposing ``/api/v1/transactions`` and ``export.csv``."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/transactions")
    async def list_transactions(
        ticker: Annotated[str | None, Query(max_length=32)] = None,
        status: Annotated[str | None, Query(max_length=120)] = None,
        action: Annotated[str | None, Query(max_length=160)] = None,
        source: Annotated[str | None, Query(max_length=32)] = None,
        broker_mode: Annotated[str | None, Query(max_length=32)] = None,
        only_errors: Annotated[bool, Query()] = False,
        since: Annotated[str | None, Query(max_length=64)] = None,
        until: Annotated[str | None, Query(max_length=64)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        try:
            return transaction_service.list_transactions(
                ticker=ticker,
                status=status,
                action=action,
                source=source,
                broker_mode=broker_mode,
                only_errors=only_errors,
                since=since,
                until=until,
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/transactions/export.csv")
    async def export_transactions_csv(
        ticker: Annotated[str | None, Query(max_length=32)] = None,
        status: Annotated[str | None, Query(max_length=120)] = None,
        action: Annotated[str | None, Query(max_length=160)] = None,
        source: Annotated[str | None, Query(max_length=32)] = None,
        broker_mode: Annotated[str | None, Query(max_length=32)] = None,
        only_errors: Annotated[bool, Query()] = False,
        since: Annotated[str | None, Query(max_length=64)] = None,
        until: Annotated[str | None, Query(max_length=64)] = None,
        limit: Annotated[int, Query(ge=1, le=50_000)] = 10_000,
    ) -> Response:
        try:
            payload, media_type, filename = transaction_service.export_csv(
                ticker=ticker,
                status=status,
                action=action,
                source=source,
                broker_mode=broker_mode,
                only_errors=only_errors,
                since=since,
                until=until,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        return Response(
            content=payload,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
