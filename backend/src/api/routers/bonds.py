"""FastAPI router for Stage 19B interactive OFZ G-Curve analytics."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import field_validator

from src.core.logging import redact_secrets
from src.domain.models import DecimalModel
from src.domain.risk_engine import parse_strict_decimal


class BondPriceFromYtmRequest(DecimalModel):
    target_ytm_pct: Decimal
    lots: int

    @field_validator("target_ytm_pct", mode="before")
    @classmethod
    def _ytm(cls, value: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name="target_ytm_pct")


def create_bonds_router(
    bonds_analytics_service: Any, bonds_service: Any | None = None
) -> APIRouter:
    """Create APIRouter exposing GET /api/v1/bonds/gcurve."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/bonds/gcurve")
    async def get_bonds_gcurve(
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        if bonds_analytics_service is None:
            raise HTTPException(status_code=503, detail="Модуль аналитики облигаций недоступен.")
        try:
            payload = bonds_analytics_service.get_gcurve(force_refresh=refresh)
            return dict(payload.model_dump(mode="json"))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bonds/{ticker}/price-from-ytm")
    async def price_from_ytm(ticker: str, body: BondPriceFromYtmRequest) -> dict[str, Any]:
        if bonds_analytics_service is None or bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль аналитики облигаций недоступен.")
        get_bond = getattr(bonds_service, "get_bond", None)
        bond = get_bond(ticker) if callable(get_bond) else None
        if bond is None:
            raise HTTPException(
                status_code=422, detail=f"{ticker} не является доступной облигацией."
            )
        try:
            result = bonds_analytics_service.price_from_ytm(bond, body.target_ytm_pct, body.lots)
            return dict(result.model_dump(mode="json"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    return router
