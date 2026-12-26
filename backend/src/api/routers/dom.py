"""FastAPI router for Stage 19B DOM Pro 1-Click, Auto SL/TP brackets, and 1R sizing."""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import field_validator

from src.bots.runner import compute_one_r_lots
from src.brokers.base import BrokerAuthError, BrokerError, ReadOnlyBrokerError
from src.core.logging import redact_secrets
from src.db.sqlite import RiskAuditEvent, utc_now
from src.domain.instruments import get_instrument_spec
from src.domain.models import HUNDRED, ZERO, BrokerMode, DecimalModel, OrderSide, Timeframe, q2
from src.domain.risk_engine import OrderDiffRequest, parse_strict_decimal
from src.services.orders import (
    OrderDiffBlockedError,
    OrderDiffConflictError,
    OrderDiffService,
)

logger = logging.getLogger(__name__)


class DomClickRequest(DecimalModel):
    """DOM Pro order click request with optional 1R sizing, Auto SL/TP, and 1-Click guard."""

    ticker: str
    side: OrderSide
    price: Decimal
    sizing_mode: Literal["fixed", "one_r"] = "fixed"
    lots: int = 1
    auto_bracket: bool = False
    bracket_mode: Literal["pct", "atr"] = "pct"
    sl_value: Decimal | None = None
    tp_value: Decimal | None = None
    one_click: bool = False
    armed: bool = False

    @field_validator("price", "sl_value", "tp_value", mode="before")
    @classmethod
    def _validate_dec(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class DomBracketPreviewRequest(DecimalModel):
    """Pure Decimal preview of risk, reward, R/R, and 1R lots for DOM hover tooltips."""

    ticker: str
    side: OrderSide
    price: Decimal
    sizing_mode: Literal["fixed", "one_r"] = "fixed"
    lots: int = 1
    bracket_mode: Literal["pct", "atr"] = "pct"
    sl_value: Decimal | None = Decimal("1.0")
    tp_value: Decimal | None = Decimal("2.5")

    @field_validator("price", "sl_value", "tp_value", mode="before")
    @classmethod
    def _validate_dec(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


def _round_to_step(price: Decimal, step: Decimal) -> Decimal:
    if step <= ZERO:
        return q2(price)
    steps = (price / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    result = steps * step
    return result if result > ZERO else step


def _compute_atr_decimal(market_store: Any, ticker: str, period: int = 14) -> Decimal | None:
    if market_store is None:
        return None
    get_candles = getattr(market_store, "get_candles", None)
    if not callable(get_candles):
        return None
    try:
        candles = list(get_candles(ticker.upper(), Timeframe.D1, limit=period + 5))
        if len(candles) < 2:
            candles = list(get_candles(ticker.upper(), Timeframe.H1, limit=period + 5))
    except Exception as exc:  # noqa: BLE001
        logger.debug("DOM ATR lookup failed for %s: %s", ticker, redact_secrets(str(exc)))
        return None
    if len(candles) < 2:
        return None
    trs: list[Decimal] = []
    for idx in range(1, len(candles)):
        cur = candles[idx]
        prev = candles[idx - 1]
        tr = max(
            cur.high - cur.low,
            abs(cur.high - prev.close),
            abs(cur.low - prev.close),
        )
        if tr > ZERO:
            trs.append(tr)
    if not trs:
        return None
    window = trs[-period:]
    return sum(window, ZERO) / Decimal(len(window))


def _compute_bracket_prices(
    *,
    side: OrderSide,
    entry_price: Decimal,
    bracket_mode: Literal["pct", "atr"],
    sl_value: Decimal | None,
    tp_value: Decimal | None,
    price_step: Decimal,
    atr: Decimal | None,
) -> tuple[Decimal | None, Decimal | None]:
    sl_price: Decimal | None = None
    tp_price: Decimal | None = None
    direction = Decimal("1") if side == OrderSide.BUY else Decimal("-1")

    if sl_value is not None and sl_value > ZERO:
        dist = (
            (entry_price * sl_value / HUNDRED)
            if bracket_mode == "pct"
            else (
                (atr * sl_value)
                if atr is not None and atr > ZERO
                else (entry_price * Decimal("0.01"))
            )
        )
        candidate = entry_price - direction * dist
        if candidate > ZERO:
            sl_price = _round_to_step(candidate, price_step)

    if tp_value is not None and tp_value > ZERO:
        dist = (
            (entry_price * tp_value / HUNDRED)
            if bracket_mode == "pct"
            else (
                (atr * tp_value)
                if atr is not None and atr > ZERO
                else (entry_price * Decimal("0.025"))
            )
        )
        candidate = entry_price + direction * dist
        if candidate > ZERO:
            tp_price = _round_to_step(candidate, price_step)

    return sl_price, tp_price


def create_dom_router(
    order_service: OrderDiffService,
    market_hub: Any,
    *,
    market_store: Any | None = None,
    session_factory: Any | None = None,
    transaction_service: Any | None = None,
) -> APIRouter:
    """Create APIRouter exposing DOM Pro 1-Click (sandbox/paper only) and bracket preview."""
    router = APIRouter(prefix="/api/v1")

    def _audit_live_block(ticker: str, message: str) -> None:
        if session_factory is None:
            return
        try:
            with session_factory() as session:
                session.add(
                    RiskAuditEvent(
                        event_type="live_one_click_blocked",
                        reason=redact_secrets(message),
                        previous_value=ticker.upper(),
                        created_at=utc_now(),
                    )
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to persist live_one_click_blocked audit: %s", exc)

    @router.post("/orders/dom-preview-bracket")
    async def dom_preview_bracket(body: DomBracketPreviewRequest) -> dict[str, Any]:
        ticker = body.ticker.upper().strip()
        if body.price <= ZERO:
            raise HTTPException(status_code=400, detail="Цена должна быть положительной.")
        spec = get_instrument_spec(ticker)
        atr = _compute_atr_decimal(market_store, ticker) if body.bracket_mode == "atr" else None
        sl_price, tp_price = _compute_bracket_prices(
            side=body.side,
            entry_price=body.price,
            bracket_mode=body.bracket_mode,
            sl_value=body.sl_value,
            tp_value=body.tp_value,
            price_step=spec.price_step,
            atr=atr,
        )

        equity_rub = Decimal("1000000.00")
        try:
            portfolio = await market_hub.get_portfolio()
            eq = getattr(portfolio, "total_equity_rub", None)
            if eq is not None and eq > ZERO:
                equity_rub = eq
        except Exception as exc:  # noqa: BLE001
            logger.debug("DOM bracket preview portfolio fallback: %s", redact_secrets(str(exc)))

        limits = order_service.get_risk_settings()
        lots = max(1, int(body.lots))
        if body.sizing_mode == "one_r" and sl_price is not None:
            lots = compute_one_r_lots(
                equity_rub=equity_rub,
                risk_pct=limits.max_risk_per_trade_pct,
                entry_price=body.price,
                stop_loss=sl_price,
                spec=spec,
                min_lots=1,
            )

        unit_mult = spec.unit_multiplier
        risk_rub: Decimal | None = None
        reward_rub: Decimal | None = None
        rr_ratio: Decimal | None = None
        if sl_price is not None:
            risk_rub = q2(abs(body.price - sl_price) * unit_mult * Decimal(lots))
        if tp_price is not None:
            reward_rub = q2(abs(tp_price - body.price) * unit_mult * Decimal(lots))
        if risk_rub is not None and reward_rub is not None and risk_rub > ZERO:
            rr_ratio = q2(reward_rub / risk_rub)

        return {
            "ticker": ticker,
            "lots": lots,
            "entry_price": format(body.price, "f"),
            "stop_loss": format(sl_price, "f") if sl_price is not None else None,
            "take_profit": format(tp_price, "f") if tp_price is not None else None,
            "stop_venue": "BROKER_SERVER",
            "atr": format(q2(atr), "f") if atr is not None else None,
            "risk_rub": format(risk_rub, "f") if risk_rub is not None else None,
            "reward_rub": format(reward_rub, "f") if reward_rub is not None else None,
            "rr_ratio": format(rr_ratio, "f") if rr_ratio is not None else None,
        }

    @router.post("/orders/dom-click")
    async def dom_click(body: DomClickRequest) -> JSONResponse:
        ticker = body.ticker.upper().strip()
        if body.price <= ZERO:
            raise HTTPException(status_code=400, detail="Цена клика должна быть положительной.")
        active_mode = getattr(market_hub, "active_mode", BrokerMode.PAPER)

        # AI-to-Money / Live Safety Wall: 1-Click auto execution is HARD BLOCKED in live/readonly.
        if body.one_click and active_mode in (BrokerMode.TINVEST_LIVE, BrokerMode.TINVEST_READONLY):
            msg = (
                "В боевом контуре подтверждение Order Diff обязательно — "
                "режим 1-Click заблокирован."
            )
            _audit_live_block(ticker, msg)
            if transaction_service is not None:
                rec_fn = getattr(transaction_service, "record_transaction", None)
                if callable(rec_fn):
                    rec_fn(
                        broker_mode=active_mode.value,
                        account_id=getattr(market_hub.active_broker, "account_id", None),
                        source="dom_pro",
                        action="RISK_BLOCK",
                        ticker=ticker,
                        side=body.side.value,
                        lots=body.lots,
                        requested_price=body.price,
                        status="BLOCKED_RISK",
                        error_code="LIVE_CONFIRMATION_REQUIRED",
                        error_message=msg,
                    )
            return JSONResponse(
                status_code=409,
                content={
                    "detail": msg,
                    "blocked_reason": "LIVE_CONFIRMATION_REQUIRED",
                    "executed": False,
                    "stop_venue": "BROKER_SERVER",
                },
            )

        spec = get_instrument_spec(ticker)
        atr = (
            _compute_atr_decimal(market_store, ticker)
            if (body.auto_bracket and body.bracket_mode == "atr")
            else None
        )
        sl_price: Decimal | None = None
        tp_price: Decimal | None = None
        if body.auto_bracket:
            sl_price, tp_price = _compute_bracket_prices(
                side=body.side,
                entry_price=body.price,
                bracket_mode=body.bracket_mode,
                sl_value=body.sl_value,
                tp_value=body.tp_value,
                price_step=spec.price_step,
                atr=atr,
            )

        lots = max(1, int(body.lots))
        if body.sizing_mode == "one_r" and sl_price is not None:
            equity_rub = Decimal("1000000.00")
            try:
                portfolio = await market_hub.get_portfolio()
                eq = getattr(portfolio, "total_equity_rub", None)
                if eq is not None and eq > ZERO:
                    equity_rub = eq
            except Exception as exc:  # noqa: BLE001
                logger.debug("DOM click portfolio fallback: %s", redact_secrets(str(exc)))
            limits = order_service.get_risk_settings()
            lots = compute_one_r_lots(
                equity_rub=equity_rub,
                risk_pct=limits.max_risk_per_trade_pct,
                entry_price=body.price,
                stop_loss=sl_price,
                spec=spec,
                min_lots=1,
            )

        diff_req = OrderDiffRequest(
            ticker=ticker,
            side=body.side,
            order_type="LIMIT",
            lots=lots,
            limit_price=body.price,
            stop_loss=sl_price,
            take_profit=tp_price,
            source="dom_pro",
            reason=(
                f"DOM Pro {'1-Click' if body.one_click else 'Предпросмотр'} "
                f"{body.side.value.upper()} {lots} л. @ {format(body.price, 'f')}"
                + (" [Auto SL/TP · BROKER_SERVER]" if body.auto_bracket else "")
            ),
        )
        try:
            draft = await order_service.create_diff(diff_req)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

        executed = False
        result_diff = draft
        if (
            body.one_click
            and body.armed
            and active_mode in (BrokerMode.PAPER, BrokerMode.TINVEST_SANDBOX)
            and draft.verdict == "OK"
            and not market_hub.is_trading_halted()
        ):
            try:
                result_diff = await order_service.approve_diff(draft.id)
                executed = True
            except (OrderDiffBlockedError, OrderDiffConflictError) as exc:
                result_diff = getattr(exc, "diff", draft)
                executed = False
            except ReadOnlyBrokerError as exc:
                raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
            except BrokerAuthError as exc:
                raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
            except BrokerError as exc:
                raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

        return JSONResponse(
            status_code=200,
            content={
                "executed": executed,
                "stop_venue": "BROKER_SERVER",
                "diff": result_diff.model_dump(mode="json"),
            },
        )

    return router
