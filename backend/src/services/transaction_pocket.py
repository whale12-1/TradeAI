"""Persistent Transaction Pocket with read-only risk validation and guarded execution."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

from pydantic import Field, field_validator, model_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import OrderRequest, ReadOnlyBrokerError, TimeInForce
from src.core.logging import redact_secrets
from src.db.sqlite import PaperTrade, RiskAuditEvent, TransactionPocketItemRecord, utc_now
from src.domain.exchange_spec import build_exchange_spec
from src.domain.models import ZERO, BrokerMode, DecimalModel, OrderSide, compute_commission, q2
from src.domain.risk_engine import OrderDiffRequest, evaluate_order_diff, parse_strict_decimal
from src.domain.universe import DEFAULT_TICKER_META
from src.services.orders import is_human_order_source


class PocketConflictError(Exception):
    pass


class PocketItemInput(DecimalModel):
    ticker: str = Field(min_length=1, max_length=32)
    side: OrderSide
    order_type: Literal["MARKET", "LIMIT"] = "LIMIT"
    lots: Decimal
    price: Decimal | None = None
    time_in_force: TimeInForce = "DAY"
    note: str | None = Field(default=None, max_length=500)

    @field_validator("lots", "price", mode="before")
    @classmethod
    def _decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _validate(self) -> PocketItemInput:
        self.ticker = self.ticker.upper().strip().lstrip("@")
        if self.lots <= ZERO or self.lots != self.lots.to_integral_value():
            raise ValueError("lots должно быть положительным целым Decimal.")
        if self.order_type == "LIMIT" and (self.price is None or self.price <= ZERO):
            raise ValueError("Для LIMIT требуется price > 0.")
        if self.price is not None and self.price <= ZERO:
            raise ValueError("price должно быть > 0.")
        return self


class PocketItemPatch(DecimalModel):
    ticker: str | None = Field(default=None, min_length=1, max_length=32)
    side: OrderSide | None = None
    order_type: Literal["MARKET", "LIMIT"] | None = None
    lots: Decimal | None = None
    price: Decimal | None = None
    time_in_force: TimeInForce | None = None
    note: str | None = Field(default=None, max_length=500)

    @field_validator("lots", "price", mode="before")
    @classmethod
    def _decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class PocketItemView(PocketItemInput):
    id: str
    created_at: datetime
    updated_at: datetime


class PocketVerdict(DecimalModel):
    item_id: str
    verdict: Literal["ALLOW", "WARN", "BLOCK"]
    risk_codes: list[str]
    estimated_notional_rub: Decimal
    estimated_fees_rub: Decimal


class PocketValidationReport(DecimalModel):
    broker_mode: BrokerMode
    account_id: str
    items: list[PocketVerdict]
    total_estimated_notional_rub: Decimal
    total_estimated_fees_rub: Decimal
    aggregate_risk_codes: list[str]


class PocketExecuteRequest(DecimalModel):
    confirm: bool
    idempotency_key: str = Field(min_length=1, max_length=128)
    source: str = "manual"
    confirm_phrase: str | None = None
    remove_submitted: bool = False

    @field_validator("idempotency_key")
    @classmethod
    def _validate_idempotency_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("idempotency_key must not be blank.")
        return cleaned


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class TransactionPocketService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        hub: Any,
        order_service: Any,
        notification_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._hub = hub
        self._orders = order_service
        self._notifications = notification_service
        self._transaction_service: Any | None = None
        self._exec_locks: dict[str, asyncio.Lock] = {}

    def set_transaction_service(self, service: Any | None) -> None:
        self._transaction_service = service

    def _log_tx(self, **kwargs: Any) -> None:
        if self._transaction_service is None:
            return
        fn = getattr(self._transaction_service, "record_transaction", None)
        if callable(fn):
            fn(**kwargs)

    @staticmethod
    def _view(row: TransactionPocketItemRecord) -> PocketItemView:
        return PocketItemView(
            id=row.id,
            ticker=row.ticker,
            side=OrderSide(row.side),
            order_type=cast(Literal["MARKET", "LIMIT"], row.order_type),
            lots=row.lots,
            price=row.price,
            time_in_force=cast(TimeInForce, row.time_in_force),
            note=row.note,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
        )

    def list_items(self) -> list[PocketItemView]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(TransactionPocketItemRecord).order_by(
                        TransactionPocketItemRecord.created_at, TransactionPocketItemRecord.id
                    )
                )
                .scalars()
                .all()
            )
            return [self._view(row) for row in rows]

    def create_item(self, body: PocketItemInput) -> PocketItemView:
        now = utc_now()
        row = TransactionPocketItemRecord(
            id=f"pocket-{uuid.uuid4().hex[:12]}",
            ticker=body.ticker,
            side=body.side.value,
            order_type=body.order_type,
            lots=body.lots,
            price=body.price,
            time_in_force=body.time_in_force,
            note=body.note,
            created_at=now,
            updated_at=now,
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            return self._view(row)

    def update_item(self, item_id: str, patch: PocketItemPatch) -> PocketItemView:
        with self._session_factory() as session:
            row = session.get(TransactionPocketItemRecord, item_id)
            if row is None:
                raise KeyError(item_id)
            data = self._view(row).model_dump()
            data.update(patch.model_dump(exclude_unset=True))
            validated = PocketItemInput.model_validate(data)
            for name in ("ticker", "side", "order_type", "lots", "price", "time_in_force", "note"):
                value = getattr(validated, name)
                setattr(row, name, value.value if isinstance(value, OrderSide) else value)
            row.updated_at = utc_now()
            session.commit()
            return self._view(row)

    def delete_item(self, item_id: str) -> bool:
        with self._session_factory() as session:
            row = session.get(TransactionPocketItemRecord, item_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def clear(self) -> int:
        with self._session_factory() as session:
            count = len(session.execute(select(TransactionPocketItemRecord.id)).scalars().all())
            session.execute(delete(TransactionPocketItemRecord))
            session.commit()
            return count

    def _price(self, item: PocketItemView) -> Decimal:
        if item.price is not None:
            return item.price
        quote = getattr(self._hub, "_quote_cache", {}).get(item.ticker)
        value = getattr(quote, "last_price", None)
        if isinstance(value, Decimal) and value > ZERO:
            return value
        raise ValueError("MARKET_PRICE_UNAVAILABLE")

    async def validate(
        self,
        *,
        now_utc: datetime | None = None,
        items_snapshot: list[PocketItemView] | None = None,
    ) -> PocketValidationReport:
        now = now_utc or utc_now()
        portfolio = await self._hub.get_portfolio()
        limits = self._orders.get_risk_settings()
        verdicts: list[PocketVerdict] = []
        total_notional = ZERO
        total_fees = ZERO
        aggregate_cash_required = ZERO
        aggregate_codes: list[str] = []
        items = list(items_snapshot) if items_snapshot is not None else self.list_items()
        item_by_id = {item.id: item for item in items}
        trades_today = 0
        count_trades_fn = getattr(self._orders, "_count_trades_today_msk", None)
        if callable(count_trades_fn):
            with self._session_factory() as session:
                trades_today = int(count_trades_fn(session, now))
        else:
            with self._session_factory() as session:
                trades_today = len(session.execute(select(PaperTrade.id)).scalars().all())
        projected_value_by_ticker = {
            position.ticker.upper(): (
                position.market_value
                if position.market_value is not None
                else (position.last_price or position.avg_price) * Decimal(position.quantity)
            )
            for position in portfolio.positions
        }
        wide_feed = getattr(self._hub, "_wide_feed", None)
        get_instrument = getattr(wide_feed, "get_instrument", None)
        for item in items:
            try:
                price = self._price(item)
                lots = int(item.lots)
                meta = DEFAULT_TICKER_META.get(item.ticker)
                lot_size = meta.lot_size if meta is not None else 1
                notional = q2(price * Decimal(lots * lot_size))
                fee_rate = (
                    meta.default_commission_pct
                    if meta is not None
                    else portfolio.commission_rate_pct
                )
                fees = compute_commission(notional, fee_rate)
                evaluation = evaluate_order_diff(
                    OrderDiffRequest(
                        ticker=item.ticker,
                        side=item.side,
                        order_type=item.order_type,
                        limit_price=item.price,
                        entry_price=price,
                        lots=lots,
                        source="manual",
                        time_in_force=item.time_in_force,
                    ),
                    portfolio,
                    limits,
                    resolved_entry_price=price,
                    now_utc=now,
                    short_allowed=meta.short_allowed if meta else False,
                    trades_today_count=trades_today,
                )
                codes = [
                    check.code for check in evaluation.checks if check.severity in ("WARN", "BLOCK")
                ]
                has_block = evaluation.verdict == "BLOCK"
                wide = get_instrument(item.ticker) if callable(get_instrument) else None
                exchange = build_exchange_spec(item.ticker, wide)
                supported_tif = list(exchange.supported_time_in_force)
                if self._hub.active_mode == BrokerMode.PAPER and "POST_ONLY" not in supported_tif:
                    supported_tif.append("POST_ONLY")
                if item.time_in_force not in supported_tif or (
                    item.order_type == "MARKET" and item.time_in_force != "DAY"
                ):
                    codes.append("UNSUPPORTED_TIF")
                    has_block = True
                if not exchange.market_data_stale:
                    above = exchange.price_limit_up is not None and price > exchange.price_limit_up
                    below = (
                        exchange.price_limit_down is not None and price < exchange.price_limit_down
                    )
                    if above or below:
                        codes.append("PRICE_LIMIT_BREACH")
                        has_block = True
                    if exchange.is_discrete_auction is True:
                        codes.append("DISCRETE_AUCTION")
                pocket_verdict: Literal["ALLOW", "WARN", "BLOCK"] = (
                    "BLOCK" if has_block else ("WARN" if codes else "ALLOW")
                )
            except (ValueError, TypeError) as exc:
                notional = ZERO
                fees = ZERO
                codes = [redact_secrets(str(exc))]
                pocket_verdict = "BLOCK"
            total_notional += notional
            total_fees += fees
            aggregate_cash_required += fees
            current_value = projected_value_by_ticker.get(item.ticker, ZERO)
            if item.side == OrderSide.BUY:
                aggregate_cash_required += notional
                projected_value_by_ticker[item.ticker] = current_value + notional
            else:
                projected_value_by_ticker[item.ticker] = current_value - notional
            verdicts.append(
                PocketVerdict(
                    item_id=item.id,
                    verdict=pocket_verdict,
                    risk_codes=codes,
                    estimated_notional_rub=notional,
                    estimated_fees_rub=fees,
                )
            )
        if aggregate_cash_required > portfolio.cash_rub:
            aggregate_codes.append("AGGREGATE_CASH_EXCEEDED")
            for item_verdict in verdicts:
                if item_verdict.verdict != "BLOCK":
                    item_verdict.verdict = "BLOCK"
                    item_verdict.risk_codes.append("AGGREGATE_CASH_EXCEEDED")
        if portfolio.total_equity_rub > ZERO:
            max_weight = limits.max_position_weight_pct
            breached_tickers = {
                ticker
                for ticker, projected_value in projected_value_by_ticker.items()
                if abs(projected_value) / portfolio.total_equity_rub * Decimal("100") > max_weight
            }
            if breached_tickers:
                aggregate_codes.append("AGGREGATE_POSITION_WEIGHT_EXCEEDED")
                for item_verdict in verdicts:
                    item = item_by_id[item_verdict.item_id]
                    if item.ticker in breached_tickers and item_verdict.verdict != "BLOCK":
                        item_verdict.verdict = "BLOCK"
                        item_verdict.risk_codes.append("AGGREGATE_POSITION_WEIGHT_EXCEEDED")
        return PocketValidationReport(
            broker_mode=self._hub.active_mode,
            account_id=portfolio.account_id,
            items=verdicts,
            total_estimated_notional_rub=q2(total_notional),
            total_estimated_fees_rub=q2(total_fees),
            aggregate_risk_codes=aggregate_codes,
        )

    async def execute(
        self, body: PocketExecuteRequest, *, now_utc: datetime | None = None
    ) -> dict[str, Any]:
        key = body.idempotency_key.strip()
        if not key:
            raise PocketConflictError("IDEMPOTENCY_KEY_REQUIRED")
        if not body.confirm:
            raise PocketConflictError("CONFIRMATION_REQUIRED")
        if not is_human_order_source(body.source):
            self._audit("ai_to_money_blocked", f"source={body.source} pocket_execute", key)
            raise PocketConflictError("AI_TO_MONEY_BLOCKED")
        mode = self._hub.active_mode
        if mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает исполнение кармана.")
        if mode == BrokerMode.TINVEST_LIVE and body.confirm_phrase != "EXECUTE_POCKET":
            raise PocketConflictError("EXECUTE_POCKET_CONFIRM_PHRASE_REQUIRED")
        lock = self._exec_locks.setdefault(key, asyncio.Lock())
        async with lock:
            with self._session_factory() as session:
                prior = (
                    session.execute(
                        select(RiskAuditEvent)
                        .where(
                            RiskAuditEvent.event_type == "pocket_execution_completed",
                            RiskAuditEvent.previous_value == key,
                        )
                        .order_by(RiskAuditEvent.id.desc())
                    )
                    .scalars()
                    .first()
                )
            if prior is not None:
                try:
                    replay = json.loads(prior.reason)
                except (TypeError, ValueError, json.JSONDecodeError):
                    replay = None
                if isinstance(replay, dict):
                    replay["replayed"] = True
                    return replay
                return {
                    "status": "IDEMPOTENT_REPLAY",
                    "idempotency_key": key,
                    "submitted": [],
                    "skipped_blocked": [],
                    "failed": [],
                    "replayed": True,
                }
            items_snapshot = self.list_items()
            report = await self.validate(now_utc=now_utc, items_snapshot=items_snapshot)
            verdict_by_id = {item.item_id: item for item in report.items}
            submitted: list[dict[str, Any]] = []
            skipped: list[dict[str, Any]] = []
            failed: list[dict[str, Any]] = []
            for item in items_snapshot:
                verdict = verdict_by_id.get(item.id)
                if verdict is None:
                    skipped.append({"item_id": item.id, "risk_codes": ["SNAPSHOT_MISMATCH"]})
                    continue
                if verdict.verdict == "BLOCK":
                    self._log_tx(
                        broker_mode=mode.value,
                        account_id=getattr(self._hub.active_broker, "account_id", None),
                        source="pocket",
                        action="RISK_BLOCK",
                        ticker=item.ticker,
                        side=item.side.value,
                        lots=int(item.lots),
                        requested_price=item.price,
                        status="BLOCKED_RISK",
                        error_code=verdict.risk_codes[0] if verdict.risk_codes else "RISK_BLOCK",
                        error_message=", ".join(verdict.risk_codes),
                        idempotency_key=f"{key}:{item.id}",
                    )
                    skipped.append({"item_id": item.id, "risk_codes": verdict.risk_codes})
                    continue
                try:
                    if self._hub.is_trading_halted():
                        self._log_tx(
                            broker_mode=mode.value,
                            account_id=getattr(self._hub.active_broker, "account_id", None),
                            source="pocket",
                            action="RISK_BLOCK",
                            ticker=item.ticker,
                            side=item.side.value,
                            lots=int(item.lots),
                            requested_price=item.price,
                            status="BLOCKED_RISK",
                            error_code="KILL_SWITCH",
                            error_message="Kill Switch активен",
                            idempotency_key=f"{key}:{item.id}",
                        )
                        skipped.append({"item_id": item.id, "risk_codes": ["KILL_SWITCH"]})
                        continue
                    price = self._price(item)
                    started = time.perf_counter()
                    result = await self._hub.active_broker.place_order(
                        OrderRequest(
                            ticker=item.ticker,
                            side=item.side,
                            lots=int(item.lots),
                            order_type=item.order_type,
                            limit_price=item.price,
                            price=price,
                            client_order_id=f"{key}:{item.id}",
                            time_in_force=item.time_in_force,
                        )
                    )
                    res_status = str(result.status or "").upper()
                    self._log_tx(
                        broker_mode=mode.value,
                        account_id=getattr(self._hub.active_broker, "account_id", None),
                        source="pocket",
                        action="PLACE_LIMIT" if item.order_type == "LIMIT" else "PLACE_MARKET",
                        ticker=item.ticker,
                        side=item.side.value,
                        lots=int(item.lots),
                        requested_price=item.price or price,
                        reference_price=price,
                        filled_price=result.price if res_status == "FILLED" else None,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        status="FILLED" if res_status == "FILLED" else "ACCEPTED",
                        broker_order_id=result.order_id,
                        idempotency_key=f"{key}:{item.id}",
                    )
                    submitted.append(
                        {"item_id": item.id, "order_id": result.order_id, "status": result.status}
                    )
                    if body.remove_submitted:
                        self.delete_item(item.id)
                except Exception as exc:  # noqa: BLE001
                    self._log_tx(
                        broker_mode=mode.value,
                        account_id=getattr(self._hub.active_broker, "account_id", None),
                        source="pocket",
                        action="PLACE_LIMIT" if item.order_type == "LIMIT" else "PLACE_MARKET",
                        ticker=item.ticker,
                        side=item.side.value,
                        lots=int(item.lots),
                        requested_price=item.price,
                        status="REJECTED" if isinstance(exc, ReadOnlyBrokerError) else "ERROR",
                        error_code=type(exc).__name__,
                        error_message=str(exc),
                        idempotency_key=f"{key}:{item.id}",
                    )
                    failed.append({"item_id": item.id, "error": redact_secrets(str(exc))})
            result = {
                "status": "COMPLETED" if not failed else "PARTIAL_FAILURE",
                "idempotency_key": key,
                "submitted": submitted,
                "skipped_blocked": skipped,
                "failed": failed,
            }
            self._audit(
                "pocket_execution_completed",
                json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str),
                key,
            )
            if self._notifications is not None:
                self._notifications.emit(
                    event_type="POCKET_EXECUTED",
                    severity="WARN" if failed or skipped else "INFO",
                    category="EXECUTION",
                    title="Transaction Pocket executed",
                    message=(
                        f"Submitted {len(submitted)}, blocked {len(skipped)}, failed {len(failed)}."
                    ),
                    payload={
                        "submitted": len(submitted),
                        "skipped": len(skipped),
                        "failed": len(failed),
                    },
                    dedup_key=f"pocket:{key}",
                    cooldown_sec=0,
                )
            return result

    def _audit(self, event_type: str, reason: str, key: str | None) -> None:
        with self._session_factory() as session:
            session.add(
                RiskAuditEvent(
                    event_type=event_type,
                    reason=redact_secrets(reason),
                    previous_value=key,
                    created_at=utc_now(),
                )
            )
            session.commit()
