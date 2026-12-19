"""FastAPI router for Stage 8 QUIK screener, bonds table, and conditional orders."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.core.logging import redact_secrets
from src.domain.bonds import DEFAULT_BOND_COMMISSION_PCT
from src.domain.conditional_orders import (
    DEFAULT_PROTECTIVE_SPREAD_PCT,
    ConditionalOrderType,
)
from src.domain.models import OrderSide
from src.services.conditional_orders import (
    ConditionalOrderBlockedError,
    ConditionalOrderConflictError,
    ConditionalOrderNotFoundError,
)


def _parse_decimal(raw: str | Decimal | None, field_name: str) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return raw
    text = raw.strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Некорректное десятичное значение для {field_name}: {redact_secrets(text)}",
        ) from exc
    if not dec.is_finite():
        raise HTTPException(
            status_code=400,
            detail=f"Недопустимое значение для {field_name}.",
        )
    return dec


class BondCalculateRequest(BaseModel):
    secid: str = Field(min_length=1, max_length=64)
    lots: int = Field(ge=1)
    commission_pct: str | None = None


class ConditionalOrderDraftRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=32)
    side: OrderSide
    order_type: ConditionalOrderType
    lots: int = Field(ge=1)
    trigger_price: str | None = None
    protective_spread_pct: str | None = None
    trail_offset_pct: str | None = None
    reference_price: str | None = None
    take_profit_price: str | None = None
    stop_loss_price: str | None = None


def create_quik_router(
    screener_service: Any,
    bonds_service: Any,
    conditional_service: Any,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing QUIK screener, bonds, and conditional orders."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/quik/screener")
    async def get_screener(
        asset_class: str = Query(default="all"),
        preset: str = Query(default="all"),
        sort_by: str = Query(default="turnover_rub"),
        sort_dir: str = Query(default="desc"),
        search: str | None = Query(default=None),
        min_turnover_rub: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        if screener_service is None:
            raise HTTPException(status_code=503, detail="Модуль скринера недоступен.")
        min_turnover_dec = _parse_decimal(min_turnover_rub, "min_turnover_rub")
        try:
            get_page = getattr(screener_service, "get_screener_page", None)
            if callable(get_page):
                rows, total_count, universe_counts = await get_page(
                    asset_class=asset_class,
                    preset=preset,
                    sort_by=sort_by,
                    sort_dir=sort_dir,
                    search=search,
                    min_turnover_rub=min_turnover_dec,
                    limit=limit,
                    offset=offset,
                )
            else:
                all_rows = await screener_service.get_screener(
                    asset_class=asset_class,
                    preset=preset,
                    sort_by=sort_by,
                    sort_dir=sort_dir,
                    search=search,
                )
                universe_counts = {
                    "stocks": sum(1 for r in all_rows if r.asset_class == "stock"),
                    "futures": sum(1 for r in all_rows if r.asset_class == "futures"),
                    "bonds": sum(1 for r in all_rows if r.asset_class == "bond"),
                }
                total_count = len(all_rows)
                rows = all_rows[offset : offset + limit]
            return {
                "rows": [r.model_dump(mode="json") for r in rows],
                "count": len(rows),
                "total_count": total_count,
                "limit": limit,
                "offset": offset,
                "universe_counts": universe_counts,
                "asset_class": asset_class,
                "preset": preset,
                "sort_by": sort_by,
                "sort_dir": sort_dir,
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/bonds")
    async def list_bonds(
        bond_type: str | None = Query(default=None),
        min_ytm: str | None = Query(default=None),
        max_years: str | None = Query(default=None),
        search: str | None = Query(default=None),
        sort_by: str = Query(default="ytm_pct"),
        sort_dir: str = Query(default="desc"),
    ) -> dict[str, Any]:
        if bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль облигаций недоступен.")
        min_ytm_dec = _parse_decimal(min_ytm, "min_ytm")
        max_years_dec = _parse_decimal(max_years, "max_years")
        try:
            items = bonds_service.list_bonds(
                bond_type=bond_type,
                min_ytm=min_ytm_dec,
                max_years=max_years_dec,
                search=search,
                sort_by=sort_by,
                sort_dir=sort_dir,
            )
            return {
                "bonds": [b.model_dump(mode="json") for b in items],
                "count": len(items),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bonds/refresh")
    async def refresh_bonds() -> dict[str, Any]:
        if bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль облигаций недоступен.")
        try:
            items = await bonds_service.refresh_bonds()
            return {
                "bonds": [b.model_dump(mode="json") for b in items],
                "count": len(items),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bonds/calculate")
    async def calculate_bond(body: BondCalculateRequest) -> dict[str, Any]:
        if bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль облигаций недоступен.")
        comm_pct = _parse_decimal(body.commission_pct, "commission_pct")
        try:
            calc = bonds_service.calculate_purchase(
                body.secid,
                body.lots,
                commission_pct=(comm_pct if comm_pct is not None else DEFAULT_BOND_COMMISSION_PCT),
            )
            return dict(calc.model_dump(mode="json"))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/orders/conditional")
    async def list_conditional_orders(
        status: str | None = Query(default=None),
        ticker: str | None = Query(default=None),
    ) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            orders = conditional_service.list_orders(status=status, ticker=ticker)
            return {
                "orders": [o.model_dump(mode="json") for o in orders],
                "count": len(orders),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/draft")
    async def create_conditional_draft(body: ConditionalOrderDraftRequest) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        trigger_dec = _parse_decimal(body.trigger_price, "trigger_price")
        spread_dec = _parse_decimal(body.protective_spread_pct, "protective_spread_pct")
        trail_dec = _parse_decimal(body.trail_offset_pct, "trail_offset_pct")
        ref_dec = _parse_decimal(body.reference_price, "reference_price")
        tp_dec = _parse_decimal(body.take_profit_price, "take_profit_price")
        sl_dec = _parse_decimal(body.stop_loss_price, "stop_loss_price")
        try:
            created = conditional_service.create_draft(
                ticker=body.ticker,
                side=body.side,
                order_type=body.order_type,
                lots=body.lots,
                trigger_price=trigger_dec,
                protective_spread_pct=(
                    spread_dec if spread_dec is not None else DEFAULT_PROTECTIVE_SPREAD_PCT
                ),
                trail_offset_pct=trail_dec,
                reference_price=ref_dec,
                take_profit_price=tp_dec,
                stop_loss_price=sl_dec,
            )
            serialized = [o.model_dump(mode="json") for o in created]
            return {
                "order": serialized[0],
                "orders": serialized,
                "oco_group_id": created[0].oco_group_id,
                "count": len(serialized),
            }
        except ConditionalOrderBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/{order_id}/approve")
    async def approve_conditional_order(order_id: str) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            activated = conditional_service.approve(order_id)
            serialized = [o.model_dump(mode="json") for o in activated]
            return {
                "order": serialized[0],
                "orders": serialized,
                "count": len(serialized),
            }
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except (ConditionalOrderBlockedError, ConditionalOrderConflictError) as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/{order_id}/cancel")
    async def cancel_conditional_order(order_id: str) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            cancelled = conditional_service.cancel(order_id)
            serialized = [o.model_dump(mode="json") for o in cancelled]
            return {
                "order": serialized[0],
                "orders": serialized,
                "count": len(serialized),
            }
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ConditionalOrderConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/cancel-all")
    async def cancel_all_conditional_orders() -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            cancelled_count = int(conditional_service.cancel_all())
            return {"cancelled_count": cancelled_count}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
