"""FastAPI router for risk limits, Order Diff lifecycle, and executed trade journal."""

from __future__ import annotations

from collections.abc import Awaitable
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from src.brokers.base import (
    BrokerAuthError,
    BrokerError,
    MaxLotsView,
    PositionActionResult,
    ReadOnlyBrokerError,
    ReplaceOrderResult,
)
from src.core.logging import redact_secrets
from src.domain.microstructure import ClusterResponse
from src.domain.models import ActiveOrder, DecimalModel
from src.domain.risk_engine import (
    OrderDiffRequest,
    OrderDiffView,
    RiskLimits,
    RiskSizeRequest,
    RiskSizeResponse,
    TradeRecordView,
    parse_strict_decimal,
)
from src.services.orders import (
    OrderDiffBlockedError,
    OrderDiffConflictError,
    OrderDiffNotFoundError,
    OrderDiffService,
)


class RiskSettingsUpdateRequest(DecimalModel):
    """Partial update payload for RiskEngine limits."""

    max_risk_per_trade_pct: Decimal | None = None
    max_position_weight_pct: Decimal | None = None
    daily_loss_limit_pct: Decimal | None = None
    max_daily_loss_rub: Decimal | None = None
    max_trades_per_day: int | None = None
    cooldown_losses_trigger: int | None = None
    cooldown_minutes: int | None = None
    stock_commission_pct: Decimal | None = None
    futures_commission_pct: Decimal | None = None
    block_overnight_warn: bool | None = None
    antitilt_enabled: bool | None = None
    antitilt_reason: str | None = Field(default=None, max_length=500)

    @field_validator(
        "max_risk_per_trade_pct",
        "max_position_weight_pct",
        "daily_loss_limit_pct",
        "max_daily_loss_rub",
        "stock_commission_pct",
        "futures_commission_pct",
        mode="before",
    )
    @classmethod
    def _validate_decimal_fields(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class RejectDiffRequest(BaseModel):
    """Optional rejection reason for a DRAFT Order Diff."""

    reason: str | None = None


class MoveOrderPriceRequest(DecimalModel):
    """Payload to move an active LIMIT order to a new price (strict Decimal)."""

    new_price: Decimal

    @field_validator("new_price", mode="before")
    @classmethod
    def _validate_new_price(cls, value: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name="new_price")


class ReplaceOrderRequest(DecimalModel):
    new_price: Decimal | None = None
    new_quantity: int | None = None
    idempotency_key: str | None = None
    confirm_live: bool = False

    @field_validator("new_price", mode="before")
    @classmethod
    def _price(cls, value: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name="new_price")

    @field_validator("idempotency_key")
    @classmethod
    def _key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = value.strip()
        if not 1 <= len(clean) <= 64:
            raise ValueError("idempotency_key должен содержать 1..64 символа.")
        return clean


class PositionActionBase(DecimalModel):
    idempotency_key: str | None = None
    confirm_live: bool = False

    @field_validator("idempotency_key")
    @classmethod
    def _key(cls, value: str | None) -> str | None:
        return ReplaceOrderRequest._key(value)


class ClosePositionRequest(PositionActionBase):
    lots: int | None = None
    order_type: Literal["MARKET", "LIMIT"] = "MARKET"
    limit_price: Decimal | None = None

    @field_validator("limit_price", mode="before")
    @classmethod
    def _price(cls, value: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name="limit_price")


class ReversePositionRequest(PositionActionBase):
    target_lots: int | None = None


class BracketPositionRequest(PositionActionBase):
    stop_loss_price: Decimal | None = None
    take_profit_price: Decimal | None = None
    execution_venue: Literal["BROKER_SERVER", "LOCAL_TERMINAL"]

    @field_validator("stop_loss_price", "take_profit_price", mode="before")
    @classmethod
    def _prices(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class CancelFilteredRequest(DecimalModel):
    ticker: str | None = None
    side: Literal["BUY", "SELL"] | None = None
    include_stops: bool = False
    confirm: bool
    idempotency_key: str | None = None
    source: str = "manual"


class FlattenAllRequest(DecimalModel):
    preview: bool = True
    confirm: bool = False
    confirm_phrase: str | None = None
    idempotency_key: str | None = None
    source: str = "manual"


def create_risk_orders_router(order_service: OrderDiffService) -> APIRouter:
    """Create FastAPI router exposing Stage 2 risk limits, Order Diffs, and trades."""
    router = APIRouter()

    @router.get("/api/v1/risk/settings", response_model=RiskLimits)
    async def get_risk_settings() -> RiskLimits:
        return order_service.get_risk_settings()

    @router.put("/api/v1/risk/settings", response_model=RiskLimits)
    async def update_risk_settings(body: RiskSettingsUpdateRequest) -> RiskLimits:
        try:
            return order_service.update_risk_settings(
                max_risk_per_trade_pct=body.max_risk_per_trade_pct,
                max_position_weight_pct=body.max_position_weight_pct,
                daily_loss_limit_pct=body.daily_loss_limit_pct,
                max_daily_loss_rub=body.max_daily_loss_rub,
                max_trades_per_day=body.max_trades_per_day,
                cooldown_losses_trigger=body.cooldown_losses_trigger,
                cooldown_minutes=body.cooldown_minutes,
                stock_commission_pct=body.stock_commission_pct,
                futures_commission_pct=body.futures_commission_pct,
                block_overnight_warn=body.block_overnight_warn,
                antitilt_enabled=body.antitilt_enabled,
                antitilt_reason=body.antitilt_reason,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/risk-size", response_model=RiskSizeResponse)
    async def preview_risk_size(body: RiskSizeRequest) -> RiskSizeResponse:
        try:
            return await order_service.preview_risk_size(body)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/orders/max-lots", response_model=MaxLotsView)
    async def get_max_lots(
        ticker: Annotated[str, Query(min_length=1)],
        price: Annotated[str | None, Query()] = None,
        account_id: Annotated[str | None, Query()] = None,
    ) -> MaxLotsView:
        try:
            parsed_price = (
                parse_strict_decimal(price, field_name="price") if price is not None else None
            )
            if parsed_price is not None and parsed_price <= 0:
                raise ValueError("price должен быть положительным.")
            return await order_service.get_max_lots(ticker, parsed_price, account_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/diffs", response_model=OrderDiffView)
    async def create_order_diff(body: OrderDiffRequest) -> OrderDiffView:
        try:
            return await order_service.create_diff(body)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/orders/diffs", response_model=list[OrderDiffView])
    async def list_order_diffs(
        status: Annotated[str | None, Query()] = None,
        ticker: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[OrderDiffView]:
        return order_service.list_diffs(status=status, ticker=ticker, limit=limit)

    @router.post(
        "/api/v1/orders/diffs/{diff_id}/approve",
        response_model=OrderDiffView,
    )
    async def approve_order_diff(diff_id: str) -> OrderDiffView | JSONResponse:
        try:
            return await order_service.approve_diff(diff_id)
        except OrderDiffNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except OrderDiffBlockedError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": redact_secrets(str(exc)),
                    "diff": exc.diff.model_dump(mode="json"),
                },
            )
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post(
        "/api/v1/orders/diffs/{diff_id}/reject",
        response_model=OrderDiffView,
    )
    async def reject_order_diff(
        diff_id: str,
        body: RejectDiffRequest | None = None,
    ) -> OrderDiffView:
        try:
            reason = body.reason if body is not None else None
            return order_service.reject_diff(diff_id, reason=reason)
        except OrderDiffNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/trades", response_model=list[TradeRecordView])
    async def list_trades(
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[TradeRecordView]:
        return order_service.list_trades(limit=limit)

    @router.get("/api/v1/orders/active", response_model=list[ActiveOrder])
    async def get_active_orders() -> list[ActiveOrder]:
        try:
            return await order_service.get_active_orders()
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/cancel-all")
    async def cancel_all_orders() -> dict[str, int]:
        try:
            breakdown_fn = getattr(order_service, "cancel_all_orders_breakdown", None)
            if callable(breakdown_fn):
                raw_breakdown = await breakdown_fn()
                return {str(k): int(v) for k, v in dict(raw_breakdown).items()}
            cancelled_count = await order_service.cancel_all_orders()
            return {"cancelled_count": cancelled_count}
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/cancel-filtered")
    async def cancel_filtered(body: CancelFilteredRequest) -> dict[str, Any]:
        try:
            from src.domain.models import OrderSide

            return await order_service.cancel_filtered(
                ticker=body.ticker,
                side=OrderSide(body.side) if body.side else None,
                include_stops=body.include_stops,
                confirm=body.confirm,
                idempotency_key=body.idempotency_key,
                source=body.source,
            )
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except (OrderDiffConflictError, BrokerError) as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/flatten/{ticker}", response_model=OrderDiffView)
    async def flatten_position(ticker: str) -> OrderDiffView | JSONResponse:
        try:
            return await order_service.flatten_position(ticker)
        except OrderDiffBlockedError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": redact_secrets(str(exc)),
                    "diff": exc.diff.model_dump(mode="json"),
                },
            )
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/reverse/{ticker}", response_model=OrderDiffView)
    async def reverse_position(ticker: str) -> OrderDiffView | JSONResponse:
        try:
            return await order_service.reverse_position(ticker)
        except OrderDiffBlockedError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": redact_secrets(str(exc)),
                    "diff": exc.diff.model_dump(mode="json"),
                },
            )
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/orders/{order_id}/cancel", response_model=ActiveOrder)
    async def cancel_order(order_id: str) -> ActiveOrder:
        try:
            cancelled = await order_service.cancel_order(order_id)
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        if cancelled is None:
            raise HTTPException(status_code=404, detail=f"Активная заявка {order_id} не найдена.")
        return cancelled

    @router.patch("/api/v1/orders/{order_id}/price", response_model=ActiveOrder)
    async def move_order_price(order_id: str, body: MoveOrderPriceRequest) -> ActiveOrder:
        try:
            moved = await order_service.move_order_price(order_id, body.new_price)
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        if moved is None:
            raise HTTPException(status_code=404, detail=f"Активная заявка {order_id} не найдена.")
        return moved

    @router.post("/api/v1/orders/{order_id}/replace", response_model=ReplaceOrderResult)
    async def replace_order(order_id: str, body: ReplaceOrderRequest) -> ReplaceOrderResult:
        if body.new_price is None and body.new_quantity is None:
            raise HTTPException(status_code=422, detail="Укажите new_price и/или new_quantity.")
        try:
            replaced = await order_service.replace_order(
                order_id,
                new_price=body.new_price,
                new_quantity=body.new_quantity,
                idempotency_key=body.idempotency_key,
                confirm_live=body.confirm_live,
            )
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        if replaced is None:
            raise HTTPException(status_code=404, detail=f"Активная заявка {order_id} не найдена.")
        return replaced

    async def _position_action(call: Awaitable[PositionActionResult]) -> PositionActionResult:
        try:
            return await call
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except OrderDiffConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/positions/{ticker}/close", response_model=PositionActionResult)
    async def close_position(ticker: str, body: ClosePositionRequest) -> PositionActionResult:
        return await _position_action(
            order_service.close_position_action(
                ticker,
                lots=body.lots,
                order_type=body.order_type,
                limit_price=body.limit_price,
                idempotency_key=body.idempotency_key,
                confirm_live=body.confirm_live,
            )
        )

    @router.post("/api/v1/positions/flatten-all")
    async def flatten_all(body: FlattenAllRequest) -> dict[str, Any]:
        try:
            return await order_service.flatten_all(
                preview=body.preview,
                confirm=body.confirm,
                confirm_phrase=body.confirm_phrase,
                idempotency_key=body.idempotency_key,
                source=body.source,
            )
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except (OrderDiffConflictError, BrokerError) as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/positions/{ticker}/reverse", response_model=PositionActionResult)
    async def reverse_position_action(
        ticker: str, body: ReversePositionRequest
    ) -> PositionActionResult:
        return await _position_action(
            order_service.reverse_position_action(
                ticker,
                target_lots=body.target_lots,
                idempotency_key=body.idempotency_key,
                confirm_live=body.confirm_live,
            )
        )

    @router.post("/api/v1/positions/{ticker}/bracket", response_model=PositionActionResult)
    async def bracket_position(ticker: str, body: BracketPositionRequest) -> PositionActionResult:
        return await _position_action(
            order_service.bracket_position_action(
                ticker,
                stop_loss_price=body.stop_loss_price,
                take_profit_price=body.take_profit_price,
                execution_venue=body.execution_venue,
                idempotency_key=body.idempotency_key,
                confirm_live=body.confirm_live,
            )
        )

    @router.get("/api/v1/risk/audit")
    async def list_risk_audit(
        event_type: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> dict[str, Any]:
        items = order_service.list_risk_audit(event_type=event_type, limit=limit)
        return {"items": items, "count": len(items)}

    @router.get("/api/v1/audit/export")
    async def export_audit(
        kind: Annotated[Literal["trades", "orders", "risk_audit"], Query()] = "trades",
        fmt: Annotated[Literal["csv", "json"], Query(alias="format")] = "csv",
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    ) -> Response:
        content, media_type, filename = order_service.export_audit(
            kind=kind,
            fmt=fmt,
            limit=limit,
        )
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.get("/api/v1/market/{ticker}/tape", response_model=None)
    async def get_market_tape(
        ticker: str,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
        min_notional_rub: Annotated[str | None, Query()] = None,
        min_lots: Annotated[int | None, Query(ge=1)] = None,
        side: Annotated[Literal["BUY", "SELL"] | None, Query()] = None,
        include_large_print: Annotated[bool, Query()] = False,
    ) -> list[Any]:
        try:
            extended = (
                min_notional_rub is not None
                or min_lots is not None
                or side is not None
                or include_large_print
            )
            if not extended:
                return await order_service.get_tape(ticker, limit=limit)
            min_notional = (
                parse_strict_decimal(min_notional_rub, field_name="min_notional_rub")
                if min_notional_rub is not None
                else None
            )
            if min_notional is not None and min_notional < 0:
                raise ValueError("min_notional_rub не может быть отрицательным.")
            return await order_service.get_tape_analytics(
                ticker,
                limit=limit,
                min_notional_rub=min_notional,
                min_lots=min_lots,
                side=side,
            )
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/market/{ticker}/clusters", response_model=ClusterResponse)
    async def get_market_clusters(ticker: str) -> ClusterResponse:
        return await order_service.get_clusters(ticker)

    return router
