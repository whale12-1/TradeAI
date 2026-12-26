"""OTO ('По исполнению') linked orders service (Stage 28B).

Arms a human-only LIMIT entry order paired with protective ``BROKER_SERVER``
SL/TP stop orders that are submitted automatically on entry fill via the
terminal-side ``OrdersStream`` / reconciliation watcher (honestly badged
``LOCAL_TERMINAL_ON_FILL -> BROKER_SERVER``).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import (
    BrokerError,
    OrderRequest,
    ReadOnlyBrokerError,
    StopOrderRequest,
    TimeInForce,
)
from src.core.logging import redact_secrets
from src.db.sqlite import OtoLinkedOrderRecord, RiskAuditEvent, utc_now
from src.domain.conditional_orders import compute_protective_limit_price
from src.domain.instruments import get_instrument_spec
from src.domain.models import ZERO, BrokerMode, DecimalModel, OrderSide, q2
from src.domain.risk_engine import OrderDiffRequest, evaluate_order_diff, parse_strict_decimal
from src.domain.universe import DEFAULT_TICKER_META
from src.services.orders import is_human_order_source

logger = logging.getLogger(__name__)

OtoStatus = Literal[
    "ARMED_WAITING_FILL",
    "TRIGGERED_PROTECTED",
    "PARTIAL_PROTECTED",
    "CANCELLED_ENTRY",
    "DISARMED_KILL_SWITCH",
    "FAILED_PROTECTION",
]


class OtoNotFoundError(Exception):
    """Raised when an OTO record does not exist."""


class OtoConflictError(Exception):
    """Raised when an OTO action is blocked by state, live guard, or AI-to-Money wall."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _fmt_dec(val: Decimal | None) -> str | None:
    if val is None:
        return None
    if val == ZERO:
        return "0"
    return format(val, "f")


class OtoPreviewRequest(DecimalModel):
    ticker: str = Field(min_length=1, max_length=32)
    entry_side: OrderSide
    entry_lots: int
    entry_price: Decimal
    time_in_force: TimeInForce = "DAY"
    sl_price: Decimal | None = None
    tp_price: Decimal | None = None
    protective_spread_pct: Decimal = Decimal("0.20")

    @field_validator("entry_price", "sl_price", "tp_price", "protective_spread_pct", mode="before")
    @classmethod
    def _dec(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class OtoCreateRequest(OtoPreviewRequest):
    idempotency_key: str = Field(min_length=1, max_length=128)
    source: str = "manual"
    confirm: bool = True
    confirm_live: bool = False
    confirm_phrase: str | None = None

    @field_validator("idempotency_key")
    @classmethod
    def _key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("idempotency_key must not be blank.")
        return cleaned


class OtoOrderView(DecimalModel):
    oto_id: str
    created_at_utc: datetime
    updated_at_utc: datetime
    broker_mode: str
    account_id: str | None = None
    ticker: str
    entry_side: str
    entry_lots: int
    entry_price: str
    time_in_force: str
    entry_order_id: str
    sl_price: str | None = None
    tp_price: str | None = None
    protective_spread_pct: str
    trigger_venue: str = "LOCAL_TERMINAL_ON_FILL"
    protection_venue: str = "BROKER_SERVER"
    status: OtoStatus
    filled_lots: int = 0
    sl_order_id: str | None = None
    tp_order_id: str | None = None
    idempotency_key: str
    last_error: str | None = None


def _record_to_view(row: OtoLinkedOrderRecord) -> OtoOrderView:
    return OtoOrderView(
        oto_id=row.oto_id,
        created_at_utc=_ensure_utc(row.created_at_utc),
        updated_at_utc=_ensure_utc(row.updated_at_utc),
        broker_mode=row.broker_mode,
        account_id=row.account_id,
        ticker=row.ticker,
        entry_side=row.entry_side,
        entry_lots=int(row.entry_lots),
        entry_price=format(row.entry_price, "f"),
        time_in_force=row.time_in_force,
        entry_order_id=row.entry_order_id,
        sl_price=_fmt_dec(row.sl_price),
        tp_price=_fmt_dec(row.tp_price),
        protective_spread_pct=format(row.protective_spread_pct, "f"),
        trigger_venue=row.trigger_venue,
        protection_venue=row.protection_venue,
        status=cast(OtoStatus, row.status),
        filled_lots=int(row.filled_lots),
        sl_order_id=row.sl_order_id,
        tp_order_id=row.tp_order_id,
        idempotency_key=row.idempotency_key,
        last_error=row.last_error,
    )


def _validate_oto_geometry(req: OtoPreviewRequest) -> tuple[str, Decimal | None, Decimal | None]:
    symbol = req.ticker.strip().upper().lstrip("@")
    if not symbol:
        raise ValueError("Тикер не может быть пустым.")
    if isinstance(req.entry_lots, bool) or req.entry_lots < 1:
        raise ValueError("entry_lots должен быть целым числом >= 1.")
    if req.entry_price <= ZERO:
        raise ValueError("entry_price должен быть > 0.")
    if req.protective_spread_pct < ZERO:
        raise ValueError("protective_spread_pct не может быть отрицательным.")
    if req.sl_price is None and req.tp_price is None:
        raise ValueError("Для OTO требуется указать хотя бы sl_price или tp_price.")
    if req.sl_price is not None and req.sl_price <= ZERO:
        raise ValueError("sl_price должен быть > 0.")
    if req.tp_price is not None and req.tp_price <= ZERO:
        raise ValueError("tp_price должен быть > 0.")

    if req.entry_side == OrderSide.BUY:
        if req.sl_price is not None and req.sl_price >= req.entry_price:
            raise ValueError("Для BUY OTO требуется sl_price < entry_price.")
        if req.tp_price is not None and req.tp_price <= req.entry_price:
            raise ValueError("Для BUY OTO требуется tp_price > entry_price.")
    else:
        if req.sl_price is not None and req.sl_price <= req.entry_price:
            raise ValueError("Для SELL OTO требуется sl_price > entry_price.")
        if req.tp_price is not None and req.tp_price >= req.entry_price:
            raise ValueError("Для SELL OTO требуется tp_price < entry_price.")

    return symbol, req.sl_price, req.tp_price


class OtoOrderService:
    """Manages OTO linked orders with strict idempotency, locking, and kill-switch wiring."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_hub: Any,
        order_service: Any,
        *,
        transaction_service: Any | None = None,
        notification_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._hub = market_hub
        self._order_service = order_service
        self._transaction_service = transaction_service
        self._notification_service = notification_service
        self._create_locks: dict[str, asyncio.Lock] = {}
        self._trigger_locks: dict[str, asyncio.Lock] = {}

    def set_transaction_service(self, service: Any | None) -> None:
        self._transaction_service = service

    def _log_tx(self, **kwargs: Any) -> None:
        if self._transaction_service is None:
            return
        fn = getattr(self._transaction_service, "record_transaction", None)
        if callable(fn):
            fn(**kwargs)

    def _audit(self, event_type: str, reason: str, previous_value: str | None = None) -> None:
        with self._session_factory() as session:
            session.add(
                RiskAuditEvent(
                    event_type=event_type,
                    reason=redact_secrets(reason),
                    previous_value=previous_value,
                    created_at=utc_now(),
                )
            )
            session.commit()

    def _notify(
        self,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        *,
        ticker: str | None = None,
        dedup_key: str | None = None,
    ) -> None:
        if self._notification_service is None:
            return
        emit = getattr(self._notification_service, "emit", None)
        if not callable(emit):
            return
        try:
            emit(
                event_type=event_type,
                severity=severity,
                category="STOPS",
                title=title,
                message=message,
                ticker=ticker,
                dedup_key=dedup_key,
                cooldown_sec=0,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("OTO notification skipped: %s", redact_secrets(str(exc)))

    def _get_mode(self) -> BrokerMode:
        raw = getattr(self._hub, "active_mode", BrokerMode.PAPER)
        if isinstance(raw, BrokerMode):
            return raw
        return BrokerMode(str(raw))

    def _is_halted(self) -> bool:
        fn = getattr(self._hub, "is_trading_halted", None)
        return bool(fn()) if callable(fn) else False

    async def preview_oto(
        self,
        req: OtoPreviewRequest,
        *,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Read-only RiskEngine + R/R preview for an OTO order."""
        symbol, sl_px, tp_px = _validate_oto_geometry(req)
        portfolio = await self._hub.get_portfolio()
        limits = self._order_service.get_risk_settings()
        portfolio.trading_halted = bool(self._is_halted() or limits.trading_halted)
        mode = self._get_mode()
        portfolio.broker_mode = mode
        meta = DEFAULT_TICKER_META.get(symbol)
        evaluation = evaluate_order_diff(
            OrderDiffRequest(
                ticker=symbol,
                side=req.entry_side,
                order_type="LIMIT",
                limit_price=req.entry_price,
                entry_price=req.entry_price,
                stop_loss=sl_px,
                take_profit=tp_px,
                lots=req.entry_lots,
                source="manual",
                time_in_force=req.time_in_force,
            ),
            portfolio,
            limits,
            resolved_entry_price=req.entry_price,
            now_utc=now_utc or utc_now(),
            short_allowed=meta.short_allowed if meta is not None else False,
        )
        checks = list(evaluation.checks)
        verdict = evaluation.verdict
        if hasattr(self._order_service, "_apply_tif_checks"):
            checks, verdict = self._order_service._apply_tif_checks(evaluation, checks)
        if hasattr(self._order_service, "_apply_exchange_checks"):
            checks, verdict, _ex = self._order_service._apply_exchange_checks(evaluation, checks)

        spec = get_instrument_spec(symbol)
        unit_mult = spec.unit_multiplier
        risk_rub = (
            q2(abs(req.entry_price - sl_px) * unit_mult * Decimal(req.entry_lots))
            if sl_px is not None
            else None
        )
        reward_rub = (
            q2(abs(tp_px - req.entry_price) * unit_mult * Decimal(req.entry_lots))
            if tp_px is not None
            else None
        )
        rr_ratio = (
            q2(reward_rub / risk_rub)
            if risk_rub is not None and reward_rub is not None and risk_rub > ZERO
            else None
        )
        return {
            "ticker": symbol,
            "entry_side": req.entry_side.value,
            "entry_lots": req.entry_lots,
            "entry_price": format(req.entry_price, "f"),
            "sl_price": _fmt_dec(sl_px),
            "tp_price": _fmt_dec(tp_px),
            "protective_spread_pct": format(req.protective_spread_pct, "f"),
            "time_in_force": req.time_in_force,
            "trigger_venue": "LOCAL_TERMINAL_ON_FILL",
            "protection_venue": "BROKER_SERVER",
            "broker_mode": mode.value,
            "verdict": verdict,
            "checks": [c.model_dump(mode="json") for c in checks],
            "risk_rub": _fmt_dec(risk_rub),
            "reward_rub": _fmt_dec(reward_rub),
            "rr_ratio": _fmt_dec(rr_ratio),
        }

    async def create_oto(
        self,
        req: OtoCreateRequest,
        *,
        now_utc: datetime | None = None,
    ) -> OtoOrderView:
        """Validate, arm a LIMIT entry order, and link protective BROKER_SERVER SL/TP."""
        symbol, sl_px, tp_px = _validate_oto_geometry(req)
        mode = self._get_mode()
        broker = self._hub.active_broker
        account_id = getattr(broker, "account_id", None)

        if not is_human_order_source(req.source):
            msg = f"AI-to-Money: source='{req.source}' cannot create OTO order."
            self._audit("ai_to_money_blocked", msg, previous_value=req.idempotency_key)
            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="oto",
                action="RISK_BLOCK",
                ticker=symbol,
                side=req.entry_side.value,
                lots=req.entry_lots,
                requested_price=req.entry_price,
                status="BLOCKED_RISK",
                error_code="AI_TO_MONEY_BLOCKED",
                error_message=msg,
                idempotency_key=req.idempotency_key,
            )
            raise OtoConflictError("AI_TO_MONEY_BLOCKED")

        if not req.confirm:
            raise OtoConflictError("CONFIRMATION_REQUIRED")

        if mode == BrokerMode.TINVEST_READONLY:
            msg = "Режим T-Invest Read-Only запрещает выставление OTO-заявок."
            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="oto",
                action="OTO_ARM",
                ticker=symbol,
                side=req.entry_side.value,
                lots=req.entry_lots,
                requested_price=req.entry_price,
                status="REJECTED",
                error_code="READONLY_BROKER",
                error_message=msg,
                idempotency_key=req.idempotency_key,
            )
            raise ReadOnlyBrokerError(msg)

        if mode == BrokerMode.TINVEST_LIVE and (
            not req.confirm_live or (req.confirm_phrase or "").strip() != "LIVE"
        ):
            msg = "В tinvest_live для OTO требуются confirm_live=true и confirm_phrase='LIVE'."
            self._audit("oto_live_blocked", msg, previous_value=req.idempotency_key)
            raise OtoConflictError("LIVE_CONFIRMATION_REQUIRED")

        lock = self._create_locks.setdefault(req.idempotency_key, asyncio.Lock())
        async with lock:
            with self._session_factory() as session:
                existing = (
                    session.execute(
                        select(OtoLinkedOrderRecord).where(
                            OtoLinkedOrderRecord.idempotency_key == req.idempotency_key
                        )
                    )
                    .scalars()
                    .first()
                )
                if existing is not None:
                    return _record_to_view(existing)

            preview = await self.preview_oto(req, now_utc=now_utc)
            if preview["verdict"] == "BLOCK":
                block_checks = [c for c in preview["checks"] if c.get("severity") == "BLOCK"]
                first_msg = (
                    str(block_checks[0].get("message") or "Заблокировано RiskEngine")
                    if block_checks
                    else "Заблокировано RiskEngine"
                )
                first_code = (
                    str(block_checks[0].get("code") or "RISK_BLOCK")
                    if block_checks
                    else "RISK_BLOCK"
                )
                self._log_tx(
                    broker_mode=mode.value,
                    account_id=account_id,
                    source="oto",
                    action="RISK_BLOCK",
                    ticker=symbol,
                    side=req.entry_side.value,
                    lots=req.entry_lots,
                    requested_price=req.entry_price,
                    status="BLOCKED_RISK",
                    error_code=first_code,
                    error_message=first_msg,
                    idempotency_key=req.idempotency_key,
                )
                raise OtoConflictError(first_msg)

            if self._is_halted():
                raise OtoConflictError("Kill Switch активен — выставление OTO заблокировано.")

            started = time.perf_counter()
            try:
                order_res = await broker.place_order(
                    OrderRequest(
                        ticker=symbol,
                        side=req.entry_side,
                        lots=req.entry_lots,
                        order_type="LIMIT",
                        limit_price=req.entry_price,
                        price=req.entry_price,
                        client_order_id=f"oto-entry-{req.idempotency_key}",
                        reference_price=req.entry_price,
                        time_in_force=req.time_in_force,
                    )
                )
            except Exception as exc:
                self._log_tx(
                    broker_mode=mode.value,
                    account_id=account_id,
                    source="oto",
                    action="OTO_ARM",
                    ticker=symbol,
                    side=req.entry_side.value,
                    lots=req.entry_lots,
                    requested_price=req.entry_price,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="REJECTED"
                    if isinstance(exc, (ReadOnlyBrokerError, BrokerError))
                    else "ERROR",
                    error_code=type(exc).__name__,
                    error_message=str(exc),
                    idempotency_key=req.idempotency_key,
                )
                raise

            latency_ms = int((time.perf_counter() - started) * 1000)
            now = now_utc or utc_now()
            oto_id = f"oto-{uuid.uuid4().hex[:12]}"
            record = OtoLinkedOrderRecord(
                oto_id=oto_id,
                created_at_utc=_ensure_utc(now),
                updated_at_utc=_ensure_utc(now),
                broker_mode=mode.value,
                account_id=account_id,
                ticker=symbol,
                entry_side=req.entry_side.value,
                entry_lots=req.entry_lots,
                entry_price=req.entry_price,
                time_in_force=req.time_in_force,
                entry_order_id=order_res.order_id,
                sl_price=sl_px,
                tp_price=tp_px,
                protective_spread_pct=req.protective_spread_pct,
                trigger_venue="LOCAL_TERMINAL_ON_FILL",
                protection_venue="BROKER_SERVER",
                status="ARMED_WAITING_FILL",
                filled_lots=0,
                idempotency_key=req.idempotency_key,
            )
            with self._session_factory() as session:
                session.add(record)
                session.commit()
                session.refresh(record)
                view = _record_to_view(record)

            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="oto",
                action="OTO_ARM",
                ticker=symbol,
                side=req.entry_side.value,
                lots=req.entry_lots,
                requested_price=req.entry_price,
                reference_price=req.entry_price,
                filled_price=order_res.price if str(order_res.status).upper() == "FILLED" else None,
                latency_ms=latency_ms,
                status="ACCEPTED" if str(order_res.status).upper() != "FILLED" else "FILLED",
                broker_order_id=order_res.order_id,
                idempotency_key=req.idempotency_key,
            )

            # Immediate fill (rare for passive LIMIT, handle gracefully)
            if str(order_res.status or "").upper() == "FILLED":
                triggered = await self.on_order_update(
                    order_res.order_id,
                    status="FILLED",
                    filled_lots=req.entry_lots,
                    fill_price=order_res.price,
                )
                if triggered is not None:
                    return triggered
            return view

    async def on_order_update(
        self,
        order_id: str,
        *,
        status: str,
        filled_lots: int | None = None,
        fill_price: Decimal | None = None,
    ) -> OtoOrderView | None:
        """Handle entry order state updates safely and idempotently."""
        oid = (order_id or "").strip()
        if not oid:
            return None
        with self._session_factory() as session:
            row = (
                session.execute(
                    select(OtoLinkedOrderRecord).where(
                        OtoLinkedOrderRecord.entry_order_id == oid,
                        OtoLinkedOrderRecord.status.in_(
                            ("ARMED_WAITING_FILL", "PARTIAL_PROTECTED")
                        ),
                    )
                )
                .scalars()
                .first()
            )
            if row is None:
                return None
            oto_id = row.oto_id

        lock = self._trigger_locks.setdefault(oto_id, asyncio.Lock())
        async with lock:
            with self._session_factory() as session:
                row = session.get(OtoLinkedOrderRecord, oto_id)
                if row is None or row.status not in ("ARMED_WAITING_FILL", "PARTIAL_PROTECTED"):
                    return _record_to_view(row) if row is not None else None
                norm_status = status.strip().upper()
                now = utc_now()
                if norm_status in ("CANCELLED", "REJECTED") and int(row.filled_lots) == 0:
                    row.status = "CANCELLED_ENTRY"
                    row.updated_at_utc = now
                    session.commit()
                    session.refresh(row)
                    view = _record_to_view(row)
                    self._notify(
                        "OTO_ENTRY_CANCELLED",
                        "INFO",
                        f"OTO снята: {row.ticker}",
                        f"Входная заявка {oid} отменена/отклонена — защитные стопы не выставлены.",
                        ticker=row.ticker,
                        dedup_key=f"oto-cancel:{oto_id}",
                    )
                    return view

                if norm_status not in ("FILLED", "PARTIAL"):
                    return _record_to_view(row)

                target_filled = (
                    int(row.entry_lots)
                    if norm_status == "FILLED"
                    else min(int(row.entry_lots), max(0, int(filled_lots or 0)))
                )
                delta = target_filled - int(row.filled_lots)
                if delta <= 0:
                    return _record_to_view(row)

                mode = self._get_mode()
                if self._is_halted():
                    row.status = "DISARMED_KILL_SWITCH"
                    row.last_error = "Kill Switch активен — защитные стопы не выставлены."
                    row.updated_at_utc = now
                    session.commit()
                    session.refresh(row)
                    self._log_tx(
                        broker_mode=mode.value,
                        account_id=row.account_id,
                        source="oto",
                        action="RISK_BLOCK",
                        ticker=row.ticker,
                        side=row.entry_side,
                        lots=delta,
                        status="BLOCKED_RISK",
                        error_code="KILL_SWITCH",
                        error_message=row.last_error,
                        idempotency_key=row.idempotency_key,
                    )
                    return _record_to_view(row)

                if mode == BrokerMode.TINVEST_READONLY:
                    row.status = "FAILED_PROTECTION"
                    row.last_error = "Режим T-Invest Read-Only запрещает защитные стопы."
                    row.updated_at_utc = now
                    session.commit()
                    session.refresh(row)
                    return _record_to_view(row)

                ticker = row.ticker
                protect_side = (
                    OrderSide.SELL if row.entry_side == OrderSide.BUY.value else OrderSide.BUY
                )
                sl_px = row.sl_price
                tp_px = row.tp_price
                spread_pct = row.protective_spread_pct
                prev_sl_id = row.sl_order_id
                prev_tp_id = row.tp_order_id
                acct = row.account_id
                idem_key = row.idempotency_key

            broker = self._hub.active_broker
            post_stop = getattr(broker, "post_stop_order", None)
            if not callable(post_stop):
                with self._session_factory() as session:
                    rec = session.get(OtoLinkedOrderRecord, oto_id)
                    if rec is not None:
                        rec.status = "FAILED_PROTECTION"
                        rec.last_error = "Брокер не поддерживает BROKER_SERVER стоп-заявки."
                        rec.updated_at_utc = utc_now()
                        session.commit()
                        session.refresh(rec)
                        return _record_to_view(rec)
                return None

            sl_order_id = prev_sl_id
            tp_order_id = prev_tp_id
            errors: list[str] = []
            started = time.perf_counter()

            if sl_px is not None:
                try:
                    limit_px = compute_protective_limit_price(sl_px, protect_side, spread_pct)
                    res_sl = await post_stop(
                        StopOrderRequest(
                            ticker=ticker,
                            side=protect_side,
                            lots=delta,
                            stop_order_type="STOP_LIMIT",
                            stop_price=sl_px,
                            price=limit_px,
                            client_order_id=f"oto:{oto_id}:sl:{target_filled}",
                        )
                    )
                    sl_order_id = res_sl.stop_order_id
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"SL: {redact_secrets(str(exc))}")

            if tp_px is not None:
                try:
                    res_tp = await post_stop(
                        StopOrderRequest(
                            ticker=ticker,
                            side=protect_side,
                            lots=delta,
                            stop_order_type="TAKE_PROFIT",
                            stop_price=tp_px,
                            client_order_id=f"oto:{oto_id}:tp:{target_filled}",
                        )
                    )
                    tp_order_id = res_tp.stop_order_id
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"TP: {redact_secrets(str(exc))}")

            latency_ms = int((time.perf_counter() - started) * 1000)
            if errors:
                final_status: OtoStatus = "FAILED_PROTECTION"
                err_text = redact_secrets("; ".join(errors))
            elif target_filled >= row.entry_lots:
                final_status = "TRIGGERED_PROTECTED"
                err_text = None
            else:
                final_status = "PARTIAL_PROTECTED"
                err_text = None

            with self._session_factory() as session:
                rec = session.get(OtoLinkedOrderRecord, oto_id)
                if rec is None:
                    return None
                rec.filled_lots = target_filled
                rec.sl_order_id = sl_order_id
                rec.tp_order_id = tp_order_id
                rec.status = final_status
                rec.last_error = err_text
                rec.updated_at_utc = utc_now()
                session.commit()
                session.refresh(rec)
                view = _record_to_view(rec)

            self._log_tx(
                broker_mode=mode.value,
                account_id=acct,
                source="oto",
                action="OTO_TRIGGER",
                ticker=ticker,
                side=protect_side.value,
                lots=delta,
                requested_price=sl_px or tp_px,
                filled_price=fill_price,
                latency_ms=latency_ms,
                status="ACCEPTED" if not errors else "ERROR",
                broker_order_id=sl_order_id or tp_order_id,
                error_code="OTO_PROTECTION_ERROR" if errors else None,
                error_message=err_text,
                idempotency_key=idem_key,
            )
            self._notify(
                "OTO_TRIGGERED" if not errors else "OTO_PROTECTION_FAILED",
                "INFO" if not errors else "CRITICAL",
                f"OTO защита {'выставлена' if not errors else 'ошибка'}: {ticker}",
                (
                    f"Исполнено {delta} л. → BROKER_SERVER SL={_fmt_dec(sl_px) or '—'} "
                    f"TP={_fmt_dec(tp_px) or '—'}."
                    if not errors
                    else f"Ошибка выставления защиты: {err_text}"
                ),
                ticker=ticker,
                dedup_key=f"oto-trig:{oto_id}:{target_filled}",
            )
            return view

    def list_orders(
        self,
        *,
        status: str | None = None,
        ticker: str | None = None,
        limit: int = 100,
    ) -> list[OtoOrderView]:
        clamped = min(max(int(limit), 1), 200)
        stmt = select(OtoLinkedOrderRecord)
        if status and status.strip().lower() != "all":
            stmt = stmt.where(OtoLinkedOrderRecord.status == status.strip().upper())
        if ticker and ticker.strip():
            stmt = stmt.where(OtoLinkedOrderRecord.ticker == ticker.strip().upper().lstrip("@"))
        stmt = stmt.order_by(
            OtoLinkedOrderRecord.created_at_utc.desc(),
            OtoLinkedOrderRecord.oto_id.desc(),
        ).limit(clamped)
        with self._session_factory() as session:
            return [_record_to_view(r) for r in session.execute(stmt).scalars().all()]

    async def disarm_oto(self, oto_id: str, *, cancel_entry: bool = True) -> OtoOrderView:
        lock = self._trigger_locks.setdefault(oto_id, asyncio.Lock())
        async with lock:
            with self._session_factory() as session:
                row = session.get(OtoLinkedOrderRecord, oto_id)
                if row is None:
                    raise OtoNotFoundError(f"OTO-заявка '{oto_id}' не найдена.")
                if row.status != "ARMED_WAITING_FILL":
                    raise OtoConflictError(
                        f"OTO-заявка '{oto_id}' уже в статусе {row.status}; снятие невозможно."
                    )
                entry_order_id = row.entry_order_id
                ticker = row.ticker
                side = row.entry_side
                lots = int(row.entry_lots)
                account_id = row.account_id
                idem_key = row.idempotency_key

            mode = self._get_mode()
            if cancel_entry and mode == BrokerMode.TINVEST_READONLY:
                raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает отмену OTO-заявки.")

        # Cancel entry order OUTSIDE trigger lock because MarketHub.cancel_order
        # calls back into on_order_update(status="CANCELLED") which acquires the same lock.
        if cancel_entry and entry_order_id:
            try:
                await self._hub.cancel_order(entry_order_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "OTO cancel_entry for %s skipped/failed: %s",
                    entry_order_id,
                    redact_secrets(str(exc)),
                )

        async with lock:
            with self._session_factory() as session:
                rec = session.get(OtoLinkedOrderRecord, oto_id)
                if rec is None:
                    raise OtoNotFoundError(f"OTO-заявка '{oto_id}' не найдена.")
                if rec.status == "ARMED_WAITING_FILL":
                    rec.status = "CANCELLED_ENTRY"
                    rec.updated_at_utc = utc_now()
                    session.commit()
                    session.refresh(rec)
                view = _record_to_view(rec)

        self._log_tx(
            broker_mode=mode.value,
            account_id=account_id,
            source="oto",
            action="CANCEL_ORDER",
            ticker=ticker,
            side=side,
            lots=lots,
            status="CANCELLED",
            broker_order_id=entry_order_id,
            idempotency_key=idem_key,
        )
        return view

    def disarm_all(self, *, reason: str = "cancel_all", kill_switch: bool = False) -> int:
        """Disarm all ARMED_WAITING_FILL OTO records (Kill Switch / cancel-all / flatten)."""
        target_status: OtoStatus = "DISARMED_KILL_SWITCH" if kill_switch else "CANCELLED_ENTRY"
        now = utc_now()
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(OtoLinkedOrderRecord).where(
                        OtoLinkedOrderRecord.status == "ARMED_WAITING_FILL"
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.status = target_status
                row.last_error = redact_secrets(reason)[:500]
                row.updated_at_utc = now
            session.commit()
            return len(rows)
