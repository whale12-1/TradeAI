"""Service orchestrating QUIK conditional orders (STOP_LIMIT, OCO, TRAILING_STOP)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import BrokerError, OrderRequest, ReadOnlyBrokerError, StopOrderRequest
from src.brokers.paper import FALLBACK_PRICES
from src.core.logging import redact_secrets
from src.db.quik_store import ConditionalOrderRecord, init_quik_db
from src.db.sqlite import utc_now
from src.domain.conditional_orders import (
    DEFAULT_PROTECTIVE_SPREAD_PCT,
    ConditionalOrderStatus,
    ConditionalOrderType,
    ConditionalOrderView,
    ExecutionVenue,
    OcoLeg,
    advance_trailing_stop,
    compute_conditional_estimates,
    compute_protective_limit_price,
    compute_trailing_trigger,
    is_trigger_crossed,
    quantize_price,
)
from src.domain.models import ZERO, BrokerMode, OrderSide
from src.domain.risk_engine import OrderDiffRequest, evaluate_order_diff
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)


class ConditionalOrderNotFoundError(Exception):
    """Raised when a conditional order ID does not exist."""


class ConditionalOrderConflictError(Exception):
    """Raised when a state transition is invalid for a conditional order."""


class ConditionalOrderBlockedError(ConditionalOrderConflictError):
    """Raised when risk guardrails (kill switch / read-only mode) block activation."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _record_to_view(row: ConditionalOrderRecord) -> ConditionalOrderView:
    return ConditionalOrderView(
        id=row.id,
        broker_mode=BrokerMode(row.broker_mode),
        ticker=row.ticker,
        trigger_ticker=row.trigger_ticker or row.ticker,
        ticker_name=row.ticker_name,
        side=OrderSide(row.side),
        order_type=ConditionalOrderType(row.order_type),
        status=ConditionalOrderStatus(row.status),
        lots=int(row.lots),
        quantity=int(row.quantity),
        lot_size=int(row.lot_size),
        trigger_price=row.trigger_price,
        limit_price=row.limit_price,
        protective_spread_pct=row.protective_spread_pct,
        trail_offset_pct=row.trail_offset_pct,
        trailing_indent=row.trailing_indent,
        trailing_spread=row.trailing_spread,
        indent_type=cast(Any, row.indent_type),
        peak_price=row.peak_price,
        oco_group_id=row.oco_group_id,
        linked_order_id=row.linked_order_id,
        oco_leg=cast(OcoLeg | None, row.oco_leg),
        take_profit_price=row.take_profit_price,
        stop_loss_price=row.stop_loss_price,
        estimated_notional_rub=row.estimated_notional_rub,
        estimated_commission_rub=row.estimated_commission_rub,
        max_slippage_rub=row.max_slippage_rub,
        last_seen_price=row.last_seen_price,
        executed_order_id=row.executed_order_id,
        executed_price=row.executed_price,
        reason=row.reason,
        execution_venue=cast(
            ExecutionVenue,
            row.execution_venue
            if row.execution_venue in ("LOCAL_TERMINAL", "BROKER_SERVER")
            else "LOCAL_TERMINAL",
        ),
        broker_stop_order_id=row.broker_stop_order_id,
        created_at=_ensure_utc(row.created_at),
        updated_at=_ensure_utc(row.updated_at),
        triggered_at=_ensure_utc(row.triggered_at) if row.triggered_at else None,
        filled_at=_ensure_utc(row.filled_at) if row.filled_at else None,
        cancelled_at=_ensure_utc(row.cancelled_at) if row.cancelled_at else None,
    )


class ConditionalOrderService:
    """Manages persistent DRAFT/ACTIVE/TRIGGERED conditional and linked OCO orders."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_hub: Any,
        order_service: Any | None = None,
        is_module_enabled: Callable[[str], bool] | None = None,
        notification_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._market_hub = market_hub
        self._order_service = order_service
        self._is_module_enabled = is_module_enabled
        self._notification_service = notification_service
        self._transaction_service: Any | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._operation_results: dict[str, dict[str, Any]] = {}
        self._operation_locks: dict[str, asyncio.Lock] = {}

        bind = session_factory.kw.get("bind")
        if isinstance(bind, Engine):
            init_quik_db(bind)

    def set_transaction_service(self, service: Any | None) -> None:
        self._transaction_service = service

    def _log_tx(self, **kwargs: Any) -> None:
        if self._transaction_service is None:
            return
        fn = getattr(self._transaction_service, "record_transaction", None)
        if callable(fn):
            fn(**kwargs)

    async def start(self, poll_interval_sec: float = 2.0) -> None:
        """Start independent background monitor so conditional orders work without open WS."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(
            self._monitor_loop(max(0.25, poll_interval_sec)),
            name="conditional-orders-monitor",
        )

    async def stop(self) -> None:
        """Stop the background conditional-orders monitor cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run_once(self) -> list[ConditionalOrderView]:
        """Evaluate all ACTIVE conditional orders against current quotes (Paper & Sandbox)."""
        if self._is_module_enabled is not None and not self._is_module_enabled(
            "conditional_orders"
        ):
            return []
        if self._is_halted():
            return []
        mode = self._get_mode()
        if mode == BrokerMode.TINVEST_READONLY:
            return []
        with self._session_factory() as session:
            active_tickers = list(
                session.execute(
                    select(ConditionalOrderRecord.trigger_ticker, ConditionalOrderRecord.ticker)
                    .where(
                        ConditionalOrderRecord.status == ConditionalOrderStatus.ACTIVE.value,
                        ConditionalOrderRecord.execution_venue == "LOCAL_TERMINAL",
                        ConditionalOrderRecord.broker_mode == mode.value,
                    )
                    .distinct()
                ).all()
            )
        if not active_tickers:
            return []

        refresh_fn = getattr(self._market_hub, "refresh_quotes", None)
        if not callable(refresh_fn):
            return []
        try:
            quotes, _source = await refresh_fn()
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Conditional monitor failed to refresh quotes: %s", redact_secrets(str(exc))
            )
            return []

        price_by_ticker = {
            q.ticker.upper(): q.last_price
            for q in quotes
            if q.last_price is not None and q.last_price > ZERO
        }
        updated: list[ConditionalOrderView] = []
        for trigger_sym, target_sym in active_tickers:
            sym = trigger_sym or target_sym
            px = price_by_ticker.get(sym.upper())
            if px is not None and px > ZERO:
                updated.extend(await self.evaluate_conditional_orders(sym, px))
        return updated

    async def _monitor_loop(self, poll_interval_sec: float) -> None:
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("Conditional monitor cycle error: %s", redact_secrets(str(exc)))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_interval_sec)
            except TimeoutError:
                continue

    def _get_broker(self) -> Any:
        broker = getattr(self._market_hub, "active_broker", None)
        if broker is None:
            broker = getattr(self._market_hub, "broker", None)
        return broker

    def _get_mode(self) -> BrokerMode:
        raw_mode = getattr(self._market_hub, "active_mode", None)
        if raw_mode is None:
            broker = self._get_broker()
            raw_mode = getattr(broker, "mode", BrokerMode.PAPER)
        if isinstance(raw_mode, BrokerMode):
            return raw_mode
        try:
            return BrokerMode(str(raw_mode))
        except ValueError:
            return BrokerMode.PAPER

    def _is_halted(self) -> bool:
        fn = getattr(self._market_hub, "is_trading_halted", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:  # noqa: BLE001
                return False
        if self._order_service is not None:
            get_risk = getattr(self._order_service, "get_risk_settings", None)
            if callable(get_risk):
                try:
                    return bool(get_risk().trading_halted)
                except Exception:  # noqa: BLE001
                    return False
        return False

    def _resolve_reference_price(self, ticker: str, override: Decimal | None) -> Decimal:
        if override is not None and override > ZERO:
            return quantize_price(override, override)
        quote_cache = getattr(self._market_hub, "_quote_cache", None)
        if isinstance(quote_cache, dict):
            q = quote_cache.get(ticker)
            if q is not None and getattr(q, "last_price", None) and q.last_price > ZERO:
                return quantize_price(q.last_price, q.last_price)
        return FALLBACK_PRICES.get(ticker, Decimal("100.00"))

    def create_draft(
        self,
        *,
        ticker: str,
        side: OrderSide,
        order_type: ConditionalOrderType,
        lots: int,
        trigger_price: Decimal | None = None,
        protective_spread_pct: Decimal = DEFAULT_PROTECTIVE_SPREAD_PCT,
        trail_offset_pct: Decimal | None = None,
        trailing_indent: Decimal | None = None,
        trailing_spread: Decimal | None = None,
        indent_type: str | None = None,
        reference_price: Decimal | None = None,
        take_profit_price: Decimal | None = None,
        stop_loss_price: Decimal | None = None,
        execution_venue: ExecutionVenue | None = None,
        trigger_ticker: str | None = None,
    ) -> list[ConditionalOrderView]:
        """Validate, compute exact Decimal bounds, and persist DRAFT conditional order(s).

        Returns a 1-element list for ``STOP_LIMIT`` / ``STOP_LOSS`` / ``TAKE_PROFIT`` /
        ``TRAILING_STOP``, or a 2-element linked list ``[take_profit_leg, stop_loss_leg]``
        for ``OCO``.
        """
        symbol = ticker.strip().upper().lstrip("@")
        trigger_symbol = (trigger_ticker or symbol).strip().upper().lstrip("@")
        if not symbol or not trigger_symbol:
            raise ValueError("Тикер не может быть пустым.")
        if isinstance(lots, bool) or lots < 1:
            raise ValueError("Количество лотов должно быть целым числом >= 1.")

        meta = DEFAULT_TICKER_META.get(symbol)
        lot_size = meta.lot_size if meta is not None else 1
        ticker_name = meta.name if meta is not None else symbol
        commission_pct = meta.default_commission_pct if meta is not None else Decimal("0.05")
        quantity = lots * lot_size

        mode = self._get_mode()
        server_eligible = order_type in (
            ConditionalOrderType.STOP_LIMIT,
            ConditionalOrderType.STOP_LOSS,
            ConditionalOrderType.TAKE_PROFIT,
            ConditionalOrderType.TRAILING_TAKE_PROFIT,
        )
        if execution_venue is None:
            resolved_venue: ExecutionVenue = (
                "BROKER_SERVER"
                if (
                    server_eligible
                    and mode in (BrokerMode.TINVEST_SANDBOX, BrokerMode.TINVEST_LIVE)
                )
                else "LOCAL_TERMINAL"
            )
        else:
            resolved_venue = execution_venue
            if resolved_venue == "BROKER_SERVER" and not server_eligible:
                raise ValueError(
                    f"Тип {order_type.value} не поддерживается сервером брокера — "
                    "выберите LOCAL_TERMINAL."
                )
            if resolved_venue == "BROKER_SERVER" and mode == BrokerMode.PAPER:
                raise ValueError(
                    "Серверные стоп-заявки (BROKER_SERVER) доступны только в режимах "
                    "T-Invest Sandbox / LIVE."
                )
        if mode == BrokerMode.TINVEST_LIVE and resolved_venue == "LOCAL_TERMINAL":
            raise ConditionalOrderBlockedError("LOCAL_TERMINAL_FORBIDDEN_IN_LIVE")
        cross_ticker = trigger_symbol != symbol
        if cross_ticker and resolved_venue != "LOCAL_TERMINAL":
            raise ValueError("CROSS_TICKER_REQUIRES_LOCAL_TERMINAL")
        if cross_ticker and mode == BrokerMode.TINVEST_LIVE:
            raise ConditionalOrderBlockedError("CROSS_TICKER_LOCAL_FORBIDDEN_IN_LIVE")
        if cross_ticker and mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Read-Only запрещает cross-ticker local stop.")

        warnings: list[str] = []
        if self._is_halted():
            warnings.append("Kill Switch активен — активация будет заблокирована.")
        if mode == BrokerMode.TINVEST_READONLY:
            warnings.append("Режим T-Invest Read-Only — исполнение заявок запрещено.")
        warning_reason = " ".join(warnings) if warnings else None

        now = utc_now()
        account_id = getattr(self._market_hub.active_broker, "account_id", None)
        records: list[ConditionalOrderRecord] = []

        if order_type in (
            ConditionalOrderType.STOP_LIMIT,
            ConditionalOrderType.STOP_LOSS,
            ConditionalOrderType.TAKE_PROFIT,
            ConditionalOrderType.TRAILING_TAKE_PROFIT,
        ):
            if trigger_price is None or trigger_price <= ZERO:
                raise ValueError(f"Для {order_type.value} требуется положительная trigger_price.")
            norm_trigger = quantize_price(trigger_price, trigger_price)
            if order_type == ConditionalOrderType.TRAILING_TAKE_PROFIT:
                if trailing_indent is None or trailing_indent <= ZERO:
                    raise ValueError("Для TRAILING_TAKE_PROFIT требуется trailing_indent > 0.")
                if trailing_spread is None or trailing_spread < ZERO:
                    raise ValueError("Для TRAILING_TAKE_PROFIT требуется trailing_spread >= 0.")
                if indent_type not in ("PRICE", "PERCENT"):
                    raise ValueError("indent_type должен быть PRICE или PERCENT.")
            if order_type == ConditionalOrderType.STOP_LIMIT:
                limit_price = compute_protective_limit_price(
                    norm_trigger, side, protective_spread_pct
                )
                effective_spread = protective_spread_pct
            else:
                limit_price = norm_trigger
                effective_spread = ZERO
            notional, commission, slippage = compute_conditional_estimates(
                norm_trigger, limit_price, quantity, commission_pct
            )
            records.append(
                ConditionalOrderRecord(
                    id=f"cnd-{uuid.uuid4().hex[:12]}",
                    broker_mode=mode.value,
                    account_id=account_id,
                    ticker=symbol,
                    trigger_ticker=trigger_symbol,
                    ticker_name=ticker_name,
                    side=side.value,
                    order_type=order_type.value,
                    status=ConditionalOrderStatus.DRAFT.value,
                    lots=lots,
                    quantity=quantity,
                    lot_size=lot_size,
                    trigger_price=norm_trigger,
                    limit_price=limit_price,
                    protective_spread_pct=effective_spread,
                    trailing_indent=trailing_indent,
                    trailing_spread=trailing_spread,
                    indent_type=indent_type,
                    estimated_notional_rub=notional,
                    estimated_commission_rub=commission,
                    max_slippage_rub=slippage,
                    reason=warning_reason,
                    execution_venue=resolved_venue,
                    created_at=now,
                    updated_at=now,
                )
            )

        elif order_type == ConditionalOrderType.TRAILING_STOP:
            if trail_offset_pct is None or trail_offset_pct <= ZERO:
                raise ValueError("Для TRAILING_STOP требуется положительный trail_offset_pct.")
            peak = self._resolve_reference_price(trigger_symbol, reference_price or trigger_price)
            norm_trigger = compute_trailing_trigger(peak, side, trail_offset_pct)
            limit_price = compute_protective_limit_price(norm_trigger, side, protective_spread_pct)
            notional, commission, slippage = compute_conditional_estimates(
                norm_trigger, limit_price, quantity, commission_pct
            )
            records.append(
                ConditionalOrderRecord(
                    id=f"cnd-{uuid.uuid4().hex[:12]}",
                    broker_mode=mode.value,
                    account_id=account_id,
                    ticker=symbol,
                    trigger_ticker=trigger_symbol,
                    ticker_name=ticker_name,
                    side=side.value,
                    order_type=order_type.value,
                    status=ConditionalOrderStatus.DRAFT.value,
                    lots=lots,
                    quantity=quantity,
                    lot_size=lot_size,
                    trigger_price=norm_trigger,
                    limit_price=limit_price,
                    protective_spread_pct=protective_spread_pct,
                    trail_offset_pct=trail_offset_pct,
                    peak_price=peak,
                    estimated_notional_rub=notional,
                    estimated_commission_rub=commission,
                    max_slippage_rub=slippage,
                    last_seen_price=peak,
                    reason=warning_reason,
                    execution_venue=resolved_venue,
                    created_at=now,
                    updated_at=now,
                )
            )

        elif order_type == ConditionalOrderType.OCO:
            if take_profit_price is None or take_profit_price <= ZERO:
                raise ValueError("Для OCO требуется положительная take_profit_price.")
            if stop_loss_price is None or stop_loss_price <= ZERO:
                raise ValueError("Для OCO требуется положительная stop_loss_price.")
            if side == OrderSide.SELL and take_profit_price <= stop_loss_price:
                raise ValueError("Для SELL OCO take_profit_price должен быть выше stop_loss_price.")
            if side == OrderSide.BUY and take_profit_price >= stop_loss_price:
                raise ValueError("Для BUY OCO take_profit_price должен быть ниже stop_loss_price.")

            group_id = f"oco-{uuid.uuid4().hex[:10]}"
            tp_id = f"cnd-{uuid.uuid4().hex[:12]}"
            sl_id = f"cnd-{uuid.uuid4().hex[:12]}"
            tp_trigger = quantize_price(take_profit_price, take_profit_price)
            sl_trigger = quantize_price(stop_loss_price, stop_loss_price)

            tp_limit = compute_protective_limit_price(tp_trigger, side, protective_spread_pct)
            sl_limit = compute_protective_limit_price(sl_trigger, side, protective_spread_pct)

            tp_notional, tp_comm, tp_slip = compute_conditional_estimates(
                tp_trigger, tp_limit, quantity, commission_pct
            )
            sl_notional, sl_comm, sl_slip = compute_conditional_estimates(
                sl_trigger, sl_limit, quantity, commission_pct
            )

            records.append(
                ConditionalOrderRecord(
                    id=tp_id,
                    broker_mode=mode.value,
                    account_id=account_id,
                    ticker=symbol,
                    trigger_ticker=trigger_symbol,
                    ticker_name=ticker_name,
                    side=side.value,
                    order_type=order_type.value,
                    status=ConditionalOrderStatus.DRAFT.value,
                    lots=lots,
                    quantity=quantity,
                    lot_size=lot_size,
                    trigger_price=tp_trigger,
                    limit_price=tp_limit,
                    protective_spread_pct=protective_spread_pct,
                    oco_group_id=group_id,
                    linked_order_id=sl_id,
                    oco_leg="TAKE_PROFIT",
                    take_profit_price=tp_trigger,
                    stop_loss_price=sl_trigger,
                    estimated_notional_rub=tp_notional,
                    estimated_commission_rub=tp_comm,
                    max_slippage_rub=tp_slip,
                    reason=warning_reason,
                    execution_venue=resolved_venue,
                    created_at=now,
                    updated_at=now,
                )
            )
            records.append(
                ConditionalOrderRecord(
                    id=sl_id,
                    broker_mode=mode.value,
                    account_id=account_id,
                    ticker=symbol,
                    trigger_ticker=trigger_symbol,
                    ticker_name=ticker_name,
                    side=side.value,
                    order_type=order_type.value,
                    status=ConditionalOrderStatus.DRAFT.value,
                    lots=lots,
                    quantity=quantity,
                    lot_size=lot_size,
                    trigger_price=sl_trigger,
                    limit_price=sl_limit,
                    protective_spread_pct=protective_spread_pct,
                    oco_group_id=group_id,
                    linked_order_id=tp_id,
                    oco_leg="STOP_LOSS",
                    take_profit_price=tp_trigger,
                    stop_loss_price=sl_trigger,
                    estimated_notional_rub=sl_notional,
                    estimated_commission_rub=sl_comm,
                    max_slippage_rub=sl_slip,
                    reason=warning_reason,
                    execution_venue=resolved_venue,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            raise ValueError(f"Неподдерживаемый тип условной заявки: {order_type}")

        with self._session_factory() as session:
            for rec in records:
                session.add(rec)
            session.commit()
            for rec in records:
                session.refresh(rec)
            return [_record_to_view(rec) for rec in records]

    def approve(self, order_id: str) -> list[ConditionalOrderView]:
        """Activate a DRAFT conditional order (and sibling leg if part of an OCO group)."""
        if self._is_halted():
            raise ConditionalOrderBlockedError(
                "Активация заблокирована: включён Kill Switch (торговля остановлена)."
            )
        mode = self._get_mode()
        if mode == BrokerMode.TINVEST_READONLY:
            raise ConditionalOrderBlockedError(
                "Активация заблокирована: режим T-Invest Read-Only запрещает заявки."
            )
        with self._session_factory() as session:
            target_check = session.get(ConditionalOrderRecord, order_id)
            if target_check is not None and mode == BrokerMode.TINVEST_LIVE:
                if target_check.broker_mode != mode.value:
                    raise ConditionalOrderBlockedError(
                        "Активация заблокирована: заявка создана в другом режиме брокера."
                    )
                if (target_check.trigger_ticker or target_check.ticker) != target_check.ticker:
                    raise ConditionalOrderBlockedError("CROSS_TICKER_LOCAL_FORBIDDEN_IN_LIVE")
                if target_check.execution_venue == "LOCAL_TERMINAL":
                    raise ConditionalOrderBlockedError("LOCAL_TERMINAL_FORBIDDEN_IN_LIVE")

        now = utc_now()
        with self._session_factory() as session:
            target = session.get(ConditionalOrderRecord, order_id)
            if target is None:
                raise ConditionalOrderNotFoundError(f"Условная заявка '{order_id}' не найдена.")
            if target.status != ConditionalOrderStatus.DRAFT.value:
                raise ConditionalOrderConflictError(
                    f"Заявка '{order_id}' имеет статус {target.status}; активация невозможна."
                )

            rows = [target]
            if target.oco_group_id:
                siblings = (
                    session.execute(
                        select(ConditionalOrderRecord).where(
                            ConditionalOrderRecord.oco_group_id == target.oco_group_id,
                            ConditionalOrderRecord.id != target.id,
                            ConditionalOrderRecord.status == ConditionalOrderStatus.DRAFT.value,
                        )
                    )
                    .scalars()
                    .all()
                )
                rows.extend(siblings)

            for row in rows:
                row.status = ConditionalOrderStatus.ACTIVE.value
                if mode != BrokerMode.TINVEST_LIVE:
                    row.broker_mode = mode.value
                row.reason = None
                row.updated_at = now

            session.commit()
            for row in rows:
                session.refresh(row)
            return [_record_to_view(row) for row in rows]

    async def approve_async(self, order_id: str) -> list[ConditionalOrderView]:
        """Activate a DRAFT conditional order; post to broker API if ``BROKER_SERVER``."""
        if self._is_halted():
            raise ConditionalOrderBlockedError(
                "Активация заблокирована: включён Kill Switch (торговля остановлена)."
            )
        mode = self._get_mode()
        if mode == BrokerMode.TINVEST_READONLY:
            raise ConditionalOrderBlockedError(
                "Активация заблокирована: режим T-Invest Read-Only запрещает заявки."
            )

        with self._session_factory() as session:
            target = session.get(ConditionalOrderRecord, order_id)
            if target is None:
                raise ConditionalOrderNotFoundError(f"Условная заявка '{order_id}' не найдена.")
            if mode == BrokerMode.TINVEST_LIVE:
                if target.broker_mode != mode.value:
                    raise ConditionalOrderBlockedError(
                        "Активация заблокирована: заявка создана в другом режиме брокера."
                    )
                if target.execution_venue == "LOCAL_TERMINAL":
                    raise ConditionalOrderBlockedError("LOCAL_TERMINAL_FORBIDDEN_IN_LIVE")
            if target.status != ConditionalOrderStatus.DRAFT.value:
                raise ConditionalOrderConflictError(
                    f"Заявка '{order_id}' имеет статус {target.status}; активация невозможна."
                )
            venue = target.execution_venue
            ticker = target.ticker
            side = OrderSide(target.side)
            lots = int(target.lots)
            order_type = target.order_type
            trigger_price = target.trigger_price
            limit_price = target.limit_price
            trailing_indent = target.trailing_indent
            trailing_spread = target.trailing_spread
            indent_type = target.indent_type

        if venue != "BROKER_SERVER":
            return self.approve(order_id)

        broker = self._get_broker()
        post_stop = getattr(broker, "post_stop_order", None)
        if not callable(post_stop):
            raise ConditionalOrderBlockedError(
                "Активный брокер не поддерживает серверные стоп-заявки (BROKER_SERVER)."
            )
        stop_kind = (
            "TAKE_PROFIT"
            if order_type in ("TAKE_PROFIT", "TRAILING_TAKE_PROFIT")
            else ("STOP_LOSS" if order_type == "STOP_LOSS" else "STOP_LIMIT")
        )
        started = time.perf_counter()
        try:
            stop_res = await post_stop(
                StopOrderRequest(
                    ticker=ticker,
                    side=side,
                    lots=lots,
                    stop_order_type=cast(Any, stop_kind),
                    stop_price=trigger_price,
                    price=(limit_price if stop_kind == "STOP_LIMIT" else None),
                    client_order_id=order_id,
                    trailing_indent=trailing_indent,
                    trailing_spread=trailing_spread,
                    indent_type=cast(Any, indent_type),
                )
            )
        except Exception as exc:
            self._log_tx(
                broker_mode=mode.value,
                account_id=getattr(broker, "account_id", None),
                source="manual",
                action="PLACE_STOP",
                ticker=ticker,
                side=side.value,
                lots=lots,
                requested_price=trigger_price,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="REJECTED"
                if isinstance(exc, (ReadOnlyBrokerError, BrokerError))
                else "ERROR",
                error_code=type(exc).__name__,
                error_message=str(exc),
                idempotency_key=order_id,
            )
            raise
        account_id = getattr(broker, "account_id", None)
        self._log_tx(
            broker_mode=mode.value,
            account_id=account_id,
            source="manual",
            action="PLACE_STOP",
            ticker=ticker,
            side=side.value,
            lots=lots,
            requested_price=trigger_price,
            latency_ms=int((time.perf_counter() - started) * 1000),
            status="ACCEPTED",
            broker_order_id=stop_res.stop_order_id,
            idempotency_key=order_id,
        )
        now = utc_now()
        with self._session_factory() as session:
            row = session.get(ConditionalOrderRecord, order_id)
            if row is None:
                raise ConditionalOrderNotFoundError(f"Условная заявка '{order_id}' не найдена.")
            row.status = ConditionalOrderStatus.ACTIVE.value
            row.account_id = account_id
            row.broker_stop_order_id = stop_res.stop_order_id
            row.reason = None
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return [_record_to_view(row)]

    async def cancel_async(self, order_id: str) -> list[ConditionalOrderView]:
        """Cancel a conditional order (cancelling broker server stop order first when present)."""
        with self._session_factory() as session:
            target = session.get(ConditionalOrderRecord, order_id)
            if target is None:
                raise ConditionalOrderNotFoundError(f"Условная заявка '{order_id}' не найдена.")
            venue = target.execution_venue
            broker_stop_id = target.broker_stop_order_id
            status = target.status

        if (
            venue == "BROKER_SERVER"
            and broker_stop_id
            and status == ConditionalOrderStatus.ACTIVE.value
        ):
            broker = self._get_broker()
            cancel_stop = getattr(broker, "cancel_stop_order", None)
            if callable(cancel_stop):
                started = time.perf_counter()
                await cancel_stop(broker_stop_id)
                self._log_tx(
                    broker_mode=self._get_mode().value,
                    account_id=getattr(broker, "account_id", None),
                    source="manual",
                    action="CANCEL_STOP",
                    ticker="—",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="CANCELLED",
                    broker_order_id=broker_stop_id,
                    idempotency_key=order_id,
                )
        return self.cancel(order_id)

    async def replace_stop_safely(
        self,
        stop_id: str,
        *,
        target_price: Decimal | None,
        trailing_indent: Decimal | None,
        trailing_spread: Decimal | None,
        indent_type: str | None,
        confirm: bool,
        idempotency_key: str,
        source: str,
    ) -> dict[str, Any]:
        """Place replacement first, then cancel old stop and persist the accepted new ID."""
        from src.services.orders import is_human_order_source

        clean_key = idempotency_key.strip()
        if not confirm or not clean_key:
            raise ConditionalOrderConflictError("CONFIRMATION_AND_IDEMPOTENCY_REQUIRED")
        if not is_human_order_source(source):
            self._audit("ai_to_money_blocked", f"source={source} stop_replace", stop_id)
            raise ConditionalOrderConflictError("AI_TO_MONEY_BLOCKED")
        mode = self._get_mode()
        if mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает замену стопа.")
        if self._is_halted():
            raise ConditionalOrderBlockedError("KILL_SWITCH_ACTIVE")
        cache_key = f"replace:{stop_id}:{clean_key}"
        lock = self._operation_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            if cache_key in self._operation_results:
                return self._operation_results[cache_key]
            with self._session_factory() as session:
                row = session.get(ConditionalOrderRecord, stop_id)
                if row is None:
                    raise ConditionalOrderNotFoundError(f"Условная заявка '{stop_id}' не найдена.")
                if row.status != ConditionalOrderStatus.ACTIVE.value:
                    raise ConditionalOrderConflictError("STOP_NOT_ACTIVE")
                if mode == BrokerMode.TINVEST_LIVE and row.execution_venue == "LOCAL_TERMINAL":
                    raise ConditionalOrderConflictError("LOCAL_TERMINAL_FORBIDDEN_IN_LIVE")
                old_broker_id = row.broker_stop_order_id
                ticker = row.ticker
                side = OrderSide(row.side)
                lots = int(row.lots)
                order_type = row.order_type
                old_price = row.trigger_price
                old_spread_pct = row.protective_spread_pct
                old_trailing_indent = row.trailing_indent
                old_trailing_spread = row.trailing_spread
                old_indent_type = row.indent_type
                venue = row.execution_venue
            broker = self._get_broker()
            if venue != "BROKER_SERVER" or broker is None:
                raise ConditionalOrderConflictError("BROKER_SERVER_STOP_REQUIRED")
            price = target_price if target_price is not None else old_price
            if price is None or price <= ZERO:
                raise ValueError("Цена замены стопа должна быть положительной.")
            eff_trailing_indent = (
                trailing_indent if trailing_indent is not None else old_trailing_indent
            )
            eff_trailing_spread = (
                trailing_spread if trailing_spread is not None else old_trailing_spread
            )
            eff_indent_type = indent_type if indent_type is not None else old_indent_type
            stop_kind: Any = (
                "TAKE_PROFIT"
                if order_type in ("TAKE_PROFIT", "TRAILING_TAKE_PROFIT")
                else ("STOP_LIMIT" if order_type == "STOP_LIMIT" else "STOP_LOSS")
            )
            protective_limit = (
                compute_protective_limit_price(
                    price, side, old_spread_pct or DEFAULT_PROTECTIVE_SPREAD_PCT
                )
                if order_type == "STOP_LIMIT"
                else None
            )
            started = time.perf_counter()
            try:
                placed = await broker.post_stop_order(
                    StopOrderRequest(
                        ticker=ticker,
                        side=side,
                        lots=lots,
                        stop_order_type=stop_kind,
                        stop_price=price,
                        price=protective_limit,
                        trailing_indent=eff_trailing_indent,
                        trailing_spread=eff_trailing_spread,
                        indent_type=cast(Any, eff_indent_type),
                        client_order_id=f"{clean_key}:replacement",
                    )
                )
            except Exception as exc:
                self._log_tx(
                    broker_mode=mode.value,
                    account_id=getattr(broker, "account_id", None),
                    source=source,
                    action="REPLACE_STOP",
                    ticker=ticker,
                    side=side.value,
                    lots=lots,
                    requested_price=price,
                    reference_price=old_price,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="REJECTED" if isinstance(exc, BrokerError) else "ERROR",
                    broker_order_id=old_broker_id,
                    error_code=type(exc).__name__,
                    error_message=str(exc),
                    idempotency_key=clean_key,
                )
                self._audit("stop_replace_failed", redact_secrets(str(exc)), stop_id)
                raise BrokerError("NEW_STOP_PLACEMENT_FAILED_OLD_STOP_PRESERVED") from exc
            if old_broker_id and not await broker.cancel_stop_order(old_broker_id):
                self._log_tx(
                    broker_mode=mode.value,
                    account_id=getattr(broker, "account_id", None),
                    source=source,
                    action="REPLACE_STOP",
                    ticker=ticker,
                    side=side.value,
                    lots=lots,
                    requested_price=price,
                    reference_price=old_price,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="ERROR",
                    broker_order_id=placed.stop_order_id,
                    error_code="OLD_STOP_CANCEL_FAILED",
                    error_message="new placed; old cancellation failed",
                    idempotency_key=clean_key,
                )
                self._audit("stop_replace_partial", "new placed; old cancellation failed", stop_id)
                raise BrokerError("OLD_STOP_CANCEL_FAILED_NEW_STOP_REMAINS_ACTIVE")
            self._log_tx(
                broker_mode=mode.value,
                account_id=getattr(broker, "account_id", None),
                source=source,
                action="REPLACE_STOP",
                ticker=ticker,
                side=side.value,
                lots=lots,
                requested_price=price,
                reference_price=old_price,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="ACCEPTED",
                broker_order_id=placed.stop_order_id,
                idempotency_key=clean_key,
            )
            now = utc_now()
            with self._session_factory() as session:
                persisted = session.get(ConditionalOrderRecord, stop_id)
                if persisted is None:
                    raise ConditionalOrderNotFoundError(f"Условная заявка '{stop_id}' не найдена.")
                persisted.broker_stop_order_id = placed.stop_order_id
                persisted.trigger_price = price
                if protective_limit is not None:
                    persisted.limit_price = protective_limit
                persisted.trailing_indent = eff_trailing_indent
                persisted.trailing_spread = eff_trailing_spread
                persisted.indent_type = eff_indent_type
                persisted.updated_at = now
                session.commit()
                session.refresh(persisted)
                result = {
                    "status": "REPLACED",
                    "previous_stop_order_id": old_broker_id,
                    "stop": _record_to_view(persisted).model_dump(mode="json"),
                }
            self._audit("stop_replaced", f"{old_broker_id}->{placed.stop_order_id}", stop_id)
            if len(self._operation_results) >= 512:
                self._operation_results.pop(next(iter(self._operation_results)))
            self._operation_results[cache_key] = result
            return result

    async def force_execute(
        self, stop_id: str, *, confirm: bool, idempotency_key: str, source: str
    ) -> dict[str, Any]:
        from src.services.orders import is_human_order_source

        clean_key = idempotency_key.strip()
        if not confirm or not clean_key:
            raise ConditionalOrderConflictError("CONFIRMATION_AND_IDEMPOTENCY_REQUIRED")
        if not is_human_order_source(source):
            self._audit("ai_to_money_blocked", f"source={source} stop_force_execute", stop_id)
            raise ConditionalOrderConflictError("AI_TO_MONEY_BLOCKED")
        if self._get_mode() == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает исполнение стопа.")
        cache_key = f"force:{stop_id}:{clean_key}"
        lock = self._operation_locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            if cache_key in self._operation_results:
                return self._operation_results[cache_key]
            with self._session_factory() as session:
                row = session.get(ConditionalOrderRecord, stop_id)
                if row is None:
                    raise ConditionalOrderNotFoundError(f"Условная заявка '{stop_id}' не найдена.")
                if row.status != ConditionalOrderStatus.ACTIVE.value:
                    raise ConditionalOrderConflictError("STOP_NOT_ACTIVE")
                snapshot = (
                    row.execution_venue,
                    row.broker_stop_order_id,
                    row.ticker,
                    row.side,
                    row.lots,
                )
            broker = self._get_broker()
            venue, broker_stop_id, ticker, side, lots = snapshot
            if venue == "BROKER_SERVER":
                if not broker_stop_id or not await broker.cancel_stop_order(broker_stop_id):
                    raise BrokerError("STOP_CANCEL_FAILED_CLOSE_NOT_SUBMITTED")
                self.cancel(stop_id)
            else:
                self.cancel(stop_id)
            started = time.perf_counter()
            order = await broker.place_order(
                OrderRequest(
                    ticker=ticker,
                    side=OrderSide(side),
                    lots=lots,
                    order_type="MARKET",
                    client_order_id=f"{clean_key}:force-close",
                    reduce_only=True,
                )
            )
            self._log_tx(
                broker_mode=self._get_mode().value,
                account_id=getattr(broker, "account_id", None),
                source=source,
                action="FORCE_STOP",
                ticker=ticker,
                side=side,
                lots=lots,
                filled_price=order.price if str(order.status).upper() == "FILLED" else None,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="FILLED" if str(order.status).upper() == "FILLED" else "ACCEPTED",
                broker_order_id=order.order_id,
                idempotency_key=clean_key,
            )
            result = {"status": "FORCE_EXECUTED", "stop_id": stop_id, "order_id": order.order_id}
            self._audit("stop_force_executed", f"stop={stop_id} order={order.order_id}", clean_key)
            if len(self._operation_results) >= 512:
                self._operation_results.pop(next(iter(self._operation_results)))
            self._operation_results[cache_key] = result
            return result

    def _audit(self, event_type: str, reason: str, previous_value: str | None) -> None:
        from src.db.sqlite import RiskAuditEvent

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

    def mark_missing_from_broker(
        self,
        order_id: str,
        *,
        reason: str,
        now_utc: datetime | None = None,
    ) -> ConditionalOrderView | None:
        """Safely mark an ACTIVE ``BROKER_SERVER`` order as CANCELLED without re-submitting."""
        ts = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        with self._session_factory() as session:
            row = session.get(ConditionalOrderRecord, order_id)
            if row is None or row.status != ConditionalOrderStatus.ACTIVE.value:
                return None
            row.status = ConditionalOrderStatus.CANCELLED.value
            row.cancelled_at = ts
            row.updated_at = ts
            row.reason = reason
            session.commit()
            session.refresh(row)
            return _record_to_view(row)

    def cancel(self, order_id: str) -> list[ConditionalOrderView]:
        """Cancel a DRAFT or ACTIVE order (and mark linked OCO sibling CANCELLED_BY_OCO)."""
        now = utc_now()
        with self._session_factory() as session:
            target = session.get(ConditionalOrderRecord, order_id)
            if target is None:
                raise ConditionalOrderNotFoundError(f"Условная заявка '{order_id}' не найдена.")
            if target.status not in (
                ConditionalOrderStatus.DRAFT.value,
                ConditionalOrderStatus.ACTIVE.value,
            ):
                raise ConditionalOrderConflictError(
                    f"Заявка '{order_id}' уже завершена (статус {target.status})."
                )

            target.status = ConditionalOrderStatus.CANCELLED.value
            target.cancelled_at = now
            target.updated_at = now
            target.reason = "Отменена пользователем."
            updated = [target]

            if target.oco_group_id:
                siblings = (
                    session.execute(
                        select(ConditionalOrderRecord).where(
                            ConditionalOrderRecord.oco_group_id == target.oco_group_id,
                            ConditionalOrderRecord.id != target.id,
                            ConditionalOrderRecord.status.in_(
                                [
                                    ConditionalOrderStatus.DRAFT.value,
                                    ConditionalOrderStatus.ACTIVE.value,
                                ]
                            ),
                        )
                    )
                    .scalars()
                    .all()
                )
                for sib in siblings:
                    sib.status = ConditionalOrderStatus.CANCELLED_BY_OCO.value
                    sib.cancelled_at = now
                    sib.updated_at = now
                    sib.reason = f"Отменена вместе со связанной OCO-заявкой {target.id}."
                    updated.append(sib)

            session.commit()
            for row in updated:
                session.refresh(row)
            return [_record_to_view(row) for row in updated]

    def move_trigger_price(
        self,
        order_id: str,
        new_trigger_price: Decimal,
    ) -> ConditionalOrderView:
        """Safely move trigger price of an ACTIVE or DRAFT conditional order (fail-closed)."""
        if self._is_halted():
            raise ConditionalOrderBlockedError(
                "Kill Switch активен — изменение условных заявок заблокировано."
            )
        mode = self._get_mode()
        if mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError(
                "Режим T-Invest Read-Only — изменение условных заявок запрещено."
            )
        if new_trigger_price <= ZERO:
            raise ValueError("Новая цена активации (trigger_price) должна быть больше нуля.")

        from src.domain.instruments import get_instrument_spec

        now = utc_now()
        with self._session_factory() as session:
            row = session.get(ConditionalOrderRecord, order_id)
            if row is None:
                raise ConditionalOrderNotFoundError(f"Условная заявка {order_id} не найдена.")
            if row.status not in (
                ConditionalOrderStatus.ACTIVE.value,
                ConditionalOrderStatus.DRAFT.value,
            ):
                raise ConditionalOrderConflictError(
                    f"Нельзя изменить цену заявки {order_id} в статусе {row.status}."
                )
            spec = get_instrument_spec(row.ticker)
            step = spec.price_step
            steps = (new_trigger_price / step).quantize(Decimal("1"))
            snapped = max(step, steps * step)
            side = OrderSide(row.side)

            # Validate OCO leg ordering against linked sibling.
            if row.linked_order_id:
                sibling = session.get(ConditionalOrderRecord, row.linked_order_id)
                if sibling is not None and sibling.status in (
                    ConditionalOrderStatus.ACTIVE.value,
                    ConditionalOrderStatus.DRAFT.value,
                ):
                    if row.oco_leg == "TAKE_PROFIT":
                        if side == OrderSide.SELL and snapped <= sibling.trigger_price:
                            raise ValueError("SELL OCO TAKE_PROFIT должен быть выше STOP_LOSS.")
                        if side == OrderSide.BUY and snapped >= sibling.trigger_price:
                            raise ValueError("BUY OCO TAKE_PROFIT должен быть ниже STOP_LOSS.")
                    elif row.oco_leg == "STOP_LOSS":
                        if side == OrderSide.SELL and snapped >= sibling.trigger_price:
                            raise ValueError("SELL OCO STOP_LOSS должен быть ниже TAKE_PROFIT.")
                        if side == OrderSide.BUY and snapped <= sibling.trigger_price:
                            raise ValueError("BUY OCO STOP_LOSS должен быть выше TAKE_PROFIT.")

            meta = DEFAULT_TICKER_META.get(row.ticker.upper())
            comm_pct = meta.default_commission_pct if meta is not None else Decimal("0.05")
            new_limit = compute_protective_limit_price(snapped, side, row.protective_spread_pct)
            notional, comm, slippage = compute_conditional_estimates(
                snapped, new_limit, int(row.quantity), comm_pct
            )
            row.trigger_price = snapped
            row.limit_price = new_limit
            row.estimated_notional_rub = notional
            row.estimated_commission_rub = comm
            row.max_slippage_rub = slippage
            if row.oco_leg == "TAKE_PROFIT":
                row.take_profit_price = snapped
            elif row.oco_leg == "STOP_LOSS":
                row.stop_loss_price = snapped
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return _record_to_view(row)

    def cancel_all(self) -> int:
        """Cancel all DRAFT and ACTIVE conditional orders and return the count cancelled."""
        now = utc_now()
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ConditionalOrderRecord).where(
                        ConditionalOrderRecord.status.in_(
                            [
                                ConditionalOrderStatus.DRAFT.value,
                                ConditionalOrderStatus.ACTIVE.value,
                            ]
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.status = ConditionalOrderStatus.CANCELLED.value
                row.cancelled_at = now
                row.updated_at = now
                row.reason = "Массовая отмена условных заявок."
            session.commit()
            return len(rows)

    def list_orders(
        self,
        *,
        status: str | None = None,
        ticker: str | None = None,
    ) -> list[ConditionalOrderView]:
        """List persisted conditional orders sorted newest-first."""
        with self._session_factory() as session:
            stmt = select(ConditionalOrderRecord).order_by(
                ConditionalOrderRecord.created_at.desc(),
                ConditionalOrderRecord.id.desc(),
            )
            if status and status.strip().lower() != "all":
                stmt = stmt.where(ConditionalOrderRecord.status == status.strip().upper())
            if ticker and ticker.strip():
                stmt = stmt.where(
                    ConditionalOrderRecord.ticker == ticker.strip().upper().lstrip("@")
                )
            rows = session.execute(stmt).scalars().all()
            return [_record_to_view(row) for row in rows]

    async def evaluate_conditional_orders(
        self,
        ticker: str,
        last_price: Decimal,
    ) -> list[ConditionalOrderView]:
        """Evaluate ACTIVE conditional orders for ``ticker`` against ``last_price``.

        Ratchets trailing stops, cancels sibling OCO legs on trigger, and submits
        triggered orders via the active broker adapter without crashing on errors.
        """
        symbol = ticker.strip().upper().lstrip("@")
        if not symbol or last_price <= ZERO:
            return []

        now = utc_now()
        touched_ids: list[str] = []
        orders_to_execute: list[tuple[str, str, str, OrderSide, int, Decimal]] = []
        current_mode = self._get_mode()
        if current_mode == BrokerMode.TINVEST_LIVE:
            return []

        with self._session_factory() as session:
            active_rows = (
                session.execute(
                    select(ConditionalOrderRecord)
                    .where(
                        (ConditionalOrderRecord.trigger_ticker == symbol)
                        | (
                            ConditionalOrderRecord.trigger_ticker.is_(None)
                            & (ConditionalOrderRecord.ticker == symbol)
                        ),
                        ConditionalOrderRecord.status == ConditionalOrderStatus.ACTIVE.value,
                        ConditionalOrderRecord.execution_venue == "LOCAL_TERMINAL",
                        ConditionalOrderRecord.broker_mode == current_mode.value,
                    )
                    .order_by(ConditionalOrderRecord.created_at.asc())
                )
                .scalars()
                .all()
            )
            if not active_rows:
                return []

            cancelled_by_oco_ids: set[str] = set()
            for row in active_rows:
                if row.id in cancelled_by_oco_ids:
                    continue

                row.last_seen_price = last_price
                row.updated_at = now
                touched_ids.append(row.id)

                order_type = ConditionalOrderType(row.order_type)
                side = OrderSide(row.side)

                if order_type == ConditionalOrderType.TRAILING_STOP and row.trail_offset_pct:
                    current_peak = row.peak_price or last_price
                    new_peak, new_trigger, new_limit, ratcheted = advance_trailing_stop(
                        side=side,
                        current_peak=current_peak,
                        last_price=last_price,
                        trail_offset_pct=row.trail_offset_pct,
                        protective_spread_pct=row.protective_spread_pct,
                    )
                    if ratcheted:
                        meta = DEFAULT_TICKER_META.get(row.ticker.upper())
                        comm_pct = meta.default_commission_pct if meta else Decimal("0.05")
                        notional, comm, slippage = compute_conditional_estimates(
                            new_trigger, new_limit, row.quantity, comm_pct
                        )
                        row.peak_price = new_peak
                        row.trigger_price = new_trigger
                        row.limit_price = new_limit
                        row.estimated_notional_rub = notional
                        row.estimated_commission_rub = comm
                        row.max_slippage_rub = slippage

                if is_trigger_crossed(
                    order_type,
                    side,
                    row.trigger_price,
                    last_price,
                    oco_leg=row.oco_leg,
                ):
                    row.status = ConditionalOrderStatus.TRIGGERED.value
                    row.triggered_at = now
                    row.reason = f"Сработало по цене {format(last_price, 'f')} ₽."

                    if row.oco_group_id:
                        siblings = (
                            session.execute(
                                select(ConditionalOrderRecord).where(
                                    ConditionalOrderRecord.oco_group_id == row.oco_group_id,
                                    ConditionalOrderRecord.id != row.id,
                                    ConditionalOrderRecord.status.in_(
                                        [
                                            ConditionalOrderStatus.DRAFT.value,
                                            ConditionalOrderStatus.ACTIVE.value,
                                        ]
                                    ),
                                )
                            )
                            .scalars()
                            .all()
                        )
                        for sib in siblings:
                            sib.status = ConditionalOrderStatus.CANCELLED_BY_OCO.value
                            sib.cancelled_at = now
                            sib.updated_at = now
                            sib.reason = f"Отменена связанной OCO-заявкой {row.id}."
                            cancelled_by_oco_ids.add(sib.id)
                            touched_ids.append(sib.id)

                    orders_to_execute.append(
                        (
                            row.id,
                            row.ticker,
                            (row.trigger_ticker or row.ticker).upper(),
                            side,
                            row.lots,
                            row.limit_price,
                        )
                    )

            session.commit()

        # Execute triggered orders outside the DB transaction.
        broker = self._get_broker()
        mode = self._get_mode()

        for order_id, sym, trig_sym, side, lots, limit_price in orders_to_execute:
            exec_now = utc_now()
            halted = self._is_halted()
            if halted:
                self._mark_rejected(
                    order_id, exec_now, "Kill Switch активен — исполнение отменено."
                )
                continue
            if mode in (BrokerMode.TINVEST_READONLY, BrokerMode.TINVEST_LIVE) or broker is None:
                self._mark_rejected(
                    order_id,
                    exec_now,
                    "Режим Read-Only/LIVE или брокер недоступен — локальная заявка не отправлена.",
                )
                continue
            is_cross_ticker = trig_sym != sym.upper()
            exec_order_type: Any = "LIMIT"
            exec_price: Decimal | None = limit_price
            exec_limit_price: Decimal | None = limit_price
            if is_cross_ticker:
                target_quote = getattr(self._market_hub, "_quote_cache", {}).get(sym.upper())
                target_last = getattr(target_quote, "last_price", None)
                if not isinstance(target_last, Decimal) or target_last <= ZERO:
                    self._mark_rejected(
                        order_id,
                        exec_now,
                        f"Нет актуальной котировки целевого инструмента {sym} для cross-ticker.",
                    )
                    continue
                exec_order_type = "MARKET"
                exec_price = target_last
                exec_limit_price = None
            try:
                # Validate triggered order via RiskEngine so limits are never bypassed.
                if self._order_service is not None and self._market_hub is not None:
                    get_portfolio = getattr(self._market_hub, "get_portfolio", None)
                    get_risk = getattr(self._order_service, "get_risk_settings", None)
                    if callable(get_portfolio) and callable(get_risk):
                        portfolio = await get_portfolio()
                        limits = get_risk()
                        halted = self._is_halted()
                        portfolio.trading_halted = bool(halted or limits.trading_halted)
                        portfolio.broker_mode = mode
                        meta = DEFAULT_TICKER_META.get(sym.upper())
                        evaluation = evaluate_order_diff(
                            OrderDiffRequest(
                                ticker=sym,
                                side=side,
                                order_type=exec_order_type,
                                limit_price=exec_limit_price,
                                entry_price=exec_price,
                                lots=lots,
                                source="conditional_order",
                                reason=f"Условная заявка {order_id}",
                            ),
                            portfolio,
                            limits,
                            resolved_entry_price=exec_price,
                            now_utc=exec_now,
                            short_allowed=meta.short_allowed if meta is not None else False,
                        )
                        if evaluation.verdict == "BLOCK":
                            first_block = next(
                                (c.message for c in evaluation.checks if c.severity == "BLOCK"),
                                "Условная заявка заблокирована риск-контролем.",
                            )
                            self._mark_rejected(order_id, exec_now, first_block)
                            continue

                if self._is_halted():
                    self._mark_rejected(
                        order_id, exec_now, "Kill Switch активен — исполнение отменено."
                    )
                    continue
                req = OrderRequest(
                    ticker=sym,
                    side=side,
                    lots=lots,
                    order_type=exec_order_type,
                    limit_price=exec_limit_price,
                    price=exec_price,
                    client_order_id=f"cond-{order_id}",
                )
                started = time.perf_counter()
                result = await broker.place_order(req)
                res_status = str(result.status or "").upper()
                is_filled = res_status == "FILLED"
                self._log_tx(
                    broker_mode=mode.value,
                    account_id=getattr(broker, "account_id", None),
                    source="manual",
                    action="PLACE_STOP",
                    ticker=sym,
                    side=side.value,
                    lots=lots,
                    requested_price=exec_limit_price or exec_price,
                    reference_price=exec_price,
                    filled_price=result.price if is_filled else None,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    status="FILLED" if is_filled else "ACCEPTED",
                    broker_order_id=result.order_id,
                    idempotency_key=f"cond-{order_id}",
                )
                with self._session_factory() as session:
                    rec = session.get(ConditionalOrderRecord, order_id)
                    if rec is not None:
                        rec.status = (
                            ConditionalOrderStatus.FILLED.value
                            if is_filled
                            else ConditionalOrderStatus.TRIGGERED.value
                        )
                        rec.executed_order_id = result.order_id
                        rec.executed_price = result.price
                        rec.filled_at = (result.executed_at or exec_now) if is_filled else None
                        if not is_filled:
                            rec.reason = (
                                f"Сработало: лимитная заявка {result.order_id} "
                                f"выставлена ({result.status})."
                            )
                        rec.updated_at = exec_now
                        session.commit()
                if self._notification_service is not None:
                    self._notification_service.emit(
                        event_type="CROSS_TICKER_STOP_TRIGGERED"
                        if sym != symbol
                        else "LOCAL_STOP_TRIGGERED",
                        severity="WARN",
                        category="STOPS",
                        title=f"Conditional stop triggered: {sym}",
                        message=f"Trigger {symbol} submitted target order for {sym}.",
                        ticker=sym,
                        payload={
                            "stop_id": order_id,
                            "trigger_ticker": symbol,
                            "target_ticker": sym,
                        },
                        dedup_key=f"conditional:{order_id}",
                        cooldown_sec=0,
                    )
            except (ReadOnlyBrokerError, BrokerError, Exception) as exc:  # noqa: BLE001
                logger.warning(
                    "Conditional order %s execution failed: %s",
                    order_id,
                    redact_secrets(str(exc)),
                )
                self._log_tx(
                    broker_mode=mode.value,
                    account_id=getattr(broker, "account_id", None),
                    source="manual",
                    action="PLACE_STOP",
                    ticker=sym,
                    side=side.value,
                    lots=lots,
                    requested_price=exec_limit_price or exec_price,
                    reference_price=exec_price,
                    status="REJECTED"
                    if isinstance(exc, (ReadOnlyBrokerError, BrokerError))
                    else "ERROR",
                    error_code=type(exc).__name__,
                    error_message=str(exc),
                    idempotency_key=f"cond-{order_id}",
                )
                self._mark_rejected(order_id, exec_now, redact_secrets(str(exc)))

        with self._session_factory() as session:
            unique_ids = list(dict.fromkeys(touched_ids))
            rows = (
                session.execute(
                    select(ConditionalOrderRecord).where(ConditionalOrderRecord.id.in_(unique_ids))
                )
                .scalars()
                .all()
            )
            by_id = {r.id: _record_to_view(r) for r in rows}
            return [by_id[oid] for oid in unique_ids if oid in by_id]

    def _mark_rejected(self, order_id: str, now: datetime, reason: str) -> None:
        with self._session_factory() as session:
            rec = session.get(ConditionalOrderRecord, order_id)
            if rec is not None:
                rec.status = ConditionalOrderStatus.REJECTED.value
                rec.reason = reason
                rec.updated_at = now
                session.commit()
