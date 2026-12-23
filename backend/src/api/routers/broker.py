"""Broker account and margin routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.brokers.base import BrokerAccount, BrokerAuthError, BrokerError
from src.core.logging import redact_secrets
from src.domain.margin_limits import MarginLimitsView
from src.domain.models import BrokerMode
from src.services.market_hub import MarketHub
from src.services.reconciliation import ReconciliationService


class SelectAccountRequest(BaseModel):
    account_id: str = Field(min_length=1, max_length=128)


def create_broker_router(
    hub: MarketHub, reconciliation: ReconciliationService
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/broker", tags=["broker"])

    @router.get("/accounts", response_model=list[BrokerAccount])
    async def list_accounts() -> list[BrokerAccount]:
        try:
            return await hub.get_accounts()
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=503, detail=redact_secrets(str(exc))) from None

    @router.post("/accounts/select", response_model=BrokerAccount)
    async def select_account(body: SelectAccountRequest) -> BrokerAccount:
        if hub.active_mode == BrokerMode.PAPER:
            return await hub.paper_broker.select_account(body.account_id)
        mode = hub.active_mode
        candidate = hub.build_tinvest_adapter_for_account(mode)
        try:
            selected = await candidate.select_account(body.account_id)
            report = await reconciliation.reconcile(
                trigger="account_switch",
                mode_override=mode,
                broker_override=candidate,
                account_id_override=selected.account_id,
            )
            if report.status == "ERROR":
                raise HTTPException(
                    status_code=409,
                    detail="Сверка выбранного счёта завершилась ошибкой.",
                )
            hub.commit_selected_account(candidate, selected)
            return selected
        except HTTPException:
            raise
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            message = redact_secrets(str(exc))
            status = 404 if "отсутствует" in message else 409
            raise HTTPException(status_code=status, detail=message) from None

    @router.get("/margin-limits", response_model=MarginLimitsView)
    async def margin_limits() -> MarginLimitsView:
        try:
            return await hub.get_margin_limits()
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=503, detail=redact_secrets(str(exc))) from None

    return router