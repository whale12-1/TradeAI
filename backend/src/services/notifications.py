"""Unified event-driven notifications, durable history, and isolated external delivery."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

import httpx
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import OrderResult
from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.core.vault import TokenVault, vault_key_for_notification_secret
from src.db.bot_store import BotDriftEventRecord
from src.db.quik_store import ConditionalOrderRecord
from src.db.sqlite import (
    NotificationRecord,
    NotificationSettingsRecord,
    OrderDiffRecord,
    utc_now,
)
from src.domain.models import DecimalModel, OrderPushEvent
from src.news.sources import validate_news_source_url

logger = logging.getLogger(__name__)

Severity = Literal["INFO", "WARN", "CRITICAL"]
Category = Literal["EXECUTION", "STOPS", "MARGIN", "DRIFT_GUARD", "MARKET_ALERT", "SYSTEM"]
_SEVERITY_RANK = {"INFO": 0, "WARN": 1, "CRITICAL": 2}
_ALL_CATEGORIES: tuple[Category, ...] = (
    "EXECUTION",
    "STOPS",
    "MARGIN",
    "DRIFT_GUARD",
    "MARKET_ALERT",
    "SYSTEM",
)


class NotificationView(DecimalModel):
    id: str
    event_type: str
    severity: Severity
    category: Category
    title: str
    message: str
    ticker: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    is_read: bool
    created_at: datetime


class NotificationSettingsView(DecimalModel):
    enabled: bool = True
    telegram_enabled: bool = False
    telegram_chat_id: str | None = None
    webhook_enabled: bool = False
    categories_enabled: list[Category] = Field(default_factory=lambda: list(_ALL_CATEGORIES))
    min_severity: Severity = "INFO"
    sound_enabled: bool = True
    desktop_toast_enabled: bool = True
    quiet_mode: bool = False
    has_telegram_token: bool = False
    has_webhook_url: bool = False
    has_webhook_secret: bool = False


class DeliveryResult(DecimalModel):
    channel: Literal["telegram", "webhook"]
    success: bool
    detail: str


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Notification Decimal payload values must be finite.")
        return format(value, "f")
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    if isinstance(value, float):
        raise TypeError("Notification numeric payloads must use Decimal, never float.")
    return value


def _row_view(row: NotificationRecord) -> NotificationView:
    try:
        payload = json.loads(row.payload_json)
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return NotificationView(
        id=row.id,
        event_type=row.event_type,
        severity=cast(Severity, row.severity),
        category=cast(Category, row.category),
        title=row.title,
        message=row.message,
        ticker=row.ticker,
        payload=payload,
        is_read=bool(row.is_read),
        created_at=_utc(row.created_at),
    )


class NotificationService:
    """Persists notifications and polls durable event sources without touching execution paths."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        vault: TokenVault,
        *,
        market_hub: Any | None = None,
        clock: Callable[[], datetime] | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        queue_maxsize: int = 256,
    ) -> None:
        self._session_factory = session_factory
        self._vault = vault
        self._market_hub = market_hub
        self._clock = clock or utc_now
        self._transport = http_transport
        self._queue: asyncio.Queue[NotificationView] = asyncio.Queue(maxsize=queue_maxsize)
        self._on_drift_event: Callable[[str, str, str, str], Any] | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._dispatch_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._last_order_updated_at = datetime.min.replace(tzinfo=UTC)
        self._last_stop_updated_at = datetime.min.replace(tzinfo=UTC)
        self._last_drift_id = 0
        self._last_margin_status: str | None = None
        bind = session_factory.kw.get("bind")
        if isinstance(bind, Engine):
            from src.db.sqlite import init_sqlite_db

            init_sqlite_db(bind)
        self._ensure_settings()

    def _ensure_settings(self) -> None:
        with self._session_factory() as session:
            if session.get(NotificationSettingsRecord, 1) is None:
                session.add(
                    NotificationSettingsRecord(
                        id=1,
                        categories_enabled_json=json.dumps(list(_ALL_CATEGORIES)),
                    )
                )
                session.commit()

    async def start(self, poll_interval_sec: float = 1.0) -> None:
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._stop_event = asyncio.Event()
        self._poll_task = asyncio.create_task(
            self._poll_loop(max(0.2, poll_interval_sec)), name="notification-event-poller"
        )
        self._dispatch_task = asyncio.create_task(
            self._dispatch_loop(), name="notification-external-dispatch"
        )

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        for task in (self._poll_task, self._dispatch_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._poll_task = None
        self._dispatch_task = None

    def emit(
        self,
        *,
        event_type: str,
        severity: Severity,
        category: Category,
        title: str,
        message: str,
        ticker: str | None = None,
        payload: Mapping[str, Any] | None = None,
        dedup_key: str | None = None,
        cooldown_sec: int = 60,
        created_at: datetime | None = None,
        enqueue_delivery: bool = True,
    ) -> NotificationView | None:
        now = _utc(created_at or self._clock())
        safe_payload = _json_safe(dict(payload or {}))
        clean_dedup = dedup_key.strip()[:160] if dedup_key and dedup_key.strip() else None
        with self._session_factory() as session:
            if clean_dedup:
                duplicate_query = select(NotificationRecord.id).where(
                    NotificationRecord.dedup_key == clean_dedup
                )
                if cooldown_sec > 0:
                    cutoff = now - timedelta(seconds=int(cooldown_sec))
                    duplicate_query = duplicate_query.where(NotificationRecord.created_at >= cutoff)
                duplicate = session.execute(duplicate_query.limit(1)).first()
                if duplicate is not None:
                    return None
            row = NotificationRecord(
                id=f"ntf-{uuid.uuid4().hex[:16]}",
                event_type=event_type.strip().upper()[:48],
                severity=severity,
                category=category,
                title=title.strip()[:200],
                message=redact_secrets(message.strip()),
                ticker=ticker.upper().strip()[:32] if ticker and ticker.strip() else None,
                payload_json=json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":")),
                is_read=False,
                dedup_key=clean_dedup,
                created_at=now,
            )
            session.add(row)
            session.commit()
            view = _row_view(row)
        if self._market_hub is not None:
            push = getattr(self._market_hub, "push_notification", None)
            if callable(push):
                push({"type": "notification", "notification": view.model_dump(mode="json")})
        if enqueue_delivery:
            self._enqueue(view)
        return view

    def bridge_alert(self, event_payload: dict[str, Any]) -> None:
        ticker = str(event_payload.get("ticker") or "").upper() or None
        rule_type = str(event_payload.get("rule_type") or "market_alert").upper()
        self.emit(
            event_type="MARKET_ALERT_TRIGGERED",
            severity="WARN",
            category="MARKET_ALERT",
            title=f"Market alert: {ticker or rule_type}",
            message=str(event_payload.get("message") or "Market alert triggered."),
            ticker=ticker,
            payload=event_payload,
            dedup_key=f"alert:{event_payload.get('id') or event_payload.get('alert_id')}",
            cooldown_sec=0,
        )

    def emit_order_stream_event(self, event: OrderPushEvent) -> NotificationView | None:
        """Emit deduplicated execution notifications for pushed order/trade state."""
        if event.status == "FILLED":
            event_type = "ORDER_FILLED"
            severity: Severity = "INFO"
        elif event.status == "PARTIALLY_FILLED":
            event_type = "ORDER_PARTIAL_FILL"
            severity = "WARN"
        elif event.status == "REJECTED":
            event_type = "ORDER_REJECTED"
            severity = "WARN"
        else:
            return None
        lots_for_dedup = event.lots_executed if event.status == "PARTIALLY_FILLED" else None
        if self._order_already_notified(event.order_id, event_type, lots_executed=lots_for_dedup):
            return None
        if event.status == "PARTIALLY_FILLED":
            dedup_key = f"order-stream:{event.order_id}:PARTIALLY_FILLED:{event.lots_executed}"
        elif event.status == "FILLED":
            dedup_key = f"order-stream:{event.order_id}:FILLED"
        else:
            dedup_key = f"order-stream:{event.order_id}:REJECTED"
        side_label = event.side.value.upper()
        price_text = format(event.price, "f")
        if event_type == "ORDER_FILLED":
            title = f"Order filled: {event.ticker}"
            message = f"{side_label} {event.lots} lot(s) at {price_text}."
        elif event_type == "ORDER_PARTIAL_FILL":
            title = f"Order partially filled: {event.ticker}"
            message = f"{side_label} {event.lots_executed}/{event.lots} lot(s) at {price_text}."
        else:
            title = f"Order rejected: {event.ticker}"
            message = event.message or f"Order {event.order_id} rejected by broker."
        return self.emit(
            event_type=event_type,
            severity=severity,
            category="EXECUTION",
            title=title,
            message=message,
            ticker=event.ticker,
            payload={
                "order_id": event.order_id,
                "ticker": event.ticker,
                "side": event.side.value,
                "order_type": event.order_type,
                "lots": event.lots,
                "lots_executed": event.lots_executed,
                "price": event.price,
                "status": event.status,
                "trade_id": event.trade_id,
                "execution_status": event.execution_status,
            },
            dedup_key=dedup_key,
            cooldown_sec=0,
            created_at=event.ts,
        )

    def _order_already_notified(
        self,
        order_id: str,
        event_type: str,
        *,
        lots_executed: int | None = None,
    ) -> bool:
        """Return True when a matching execution notification already exists."""
        clean_id = order_id.strip()
        if not clean_id:
            return False
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NotificationRecord)
                    .where(
                        NotificationRecord.category == "EXECUTION",
                        NotificationRecord.event_type == event_type,
                    )
                    .order_by(NotificationRecord.created_at.desc())
                    .limit(200)
                )
                .scalars()
                .all()
            )
        for row in rows:
            try:
                payload = json.loads(row.payload_json or "{}")
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if str(payload.get("order_id") or "") != clean_id:
                continue
            if lots_executed is not None:
                raw_lots = payload.get("lots_executed", payload.get("lots"))
                try:
                    existing_lots = int(str(raw_lots))
                except (TypeError, ValueError):
                    existing_lots = 0
                if existing_lots != lots_executed:
                    continue
            return True
        return False

    def _recent_push_notification(
        self,
        event_type: str,
        ticker: str,
        *,
        window_sec: int = 300,
    ) -> bool:
        """Return True when a push-originated notification already covers this ticker."""
        clean_ticker = ticker.upper().strip()
        cutoff = _utc(self._clock()) - timedelta(seconds=window_sec)
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NotificationRecord)
                    .where(
                        NotificationRecord.event_type == event_type,
                        NotificationRecord.ticker == clean_ticker,
                        NotificationRecord.created_at >= cutoff,
                    )
                    .order_by(NotificationRecord.created_at.desc())
                    .limit(20)
                )
                .scalars()
                .all()
            )
        return any(row.dedup_key and row.dedup_key.startswith("order-stream:") for row in rows)

    def _enqueue(self, view: NotificationView) -> None:
        try:
            self._queue.put_nowait(view)
        except asyncio.QueueFull:
            try:
                dropped = self._queue.get_nowait()
                self._queue.task_done()
                logger.warning("Notification delivery queue full; dropped oldest id=%s", dropped.id)
            except asyncio.QueueEmpty:
                logger.warning("Notification delivery queue overflow detected.")
            self._queue.put_nowait(view)

    def list_notifications(
        self,
        *,
        category: str | None = None,
        severity: str | None = None,
        unread_only: bool = False,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[NotificationView]:
        stmt = select(NotificationRecord)
        if category:
            stmt = stmt.where(NotificationRecord.category == category.upper())
        if severity:
            stmt = stmt.where(NotificationRecord.severity == severity.upper())
        if unread_only:
            stmt = stmt.where(NotificationRecord.is_read.is_(False))
        if since is not None:
            stmt = stmt.where(NotificationRecord.created_at >= _utc(since))
        stmt = stmt.order_by(
            NotificationRecord.created_at.desc(), NotificationRecord.id.desc()
        ).limit(min(max(int(limit), 1), 500))
        with self._session_factory() as session:
            return [_row_view(row) for row in session.execute(stmt).scalars().all()]

    def mark_read(self, notification_id: str) -> NotificationView | None:
        with self._session_factory() as session:
            row = session.get(NotificationRecord, notification_id)
            if row is None:
                return None
            row.is_read = True
            session.commit()
            return _row_view(row)

    def mark_all_read(self) -> int:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NotificationRecord).where(NotificationRecord.is_read.is_(False))
                )
                .scalars()
                .all()
            )
            for row in rows:
                row.is_read = True
            session.commit()
            return len(rows)

    def get_settings(self) -> NotificationSettingsView:
        self._ensure_settings()
        with self._session_factory() as session:
            row = session.get(NotificationSettingsRecord, 1)
            if row is None:
                raise RuntimeError("Notification settings unavailable.")
            try:
                categories = json.loads(row.categories_enabled_json)
            except ValueError:
                categories = list(_ALL_CATEGORIES)
            valid_categories = [item for item in categories if item in _ALL_CATEGORIES]
            return NotificationSettingsView(
                enabled=bool(row.enabled),
                telegram_enabled=bool(row.telegram_enabled),
                telegram_chat_id=row.telegram_chat_id,
                webhook_enabled=bool(row.webhook_enabled),
                categories_enabled=valid_categories or list(_ALL_CATEGORIES),
                min_severity=cast(Severity, row.min_severity),
                sound_enabled=bool(row.sound_enabled),
                desktop_toast_enabled=bool(row.desktop_toast_enabled),
                quiet_mode=bool(row.quiet_mode),
                has_telegram_token=self._vault.has_token(
                    vault_key_for_notification_secret("telegram_token")
                ),
                has_webhook_url=self._vault.has_token(
                    vault_key_for_notification_secret("webhook_url")
                ),
                has_webhook_secret=self._vault.has_token(
                    vault_key_for_notification_secret("webhook_secret")
                ),
            )

    def update_settings(
        self,
        settings: NotificationSettingsView,
        *,
        telegram_token: str | None = None,
        clear_telegram_token: bool = False,
        webhook_url: str | None = None,
        clear_webhook_url: bool = False,
        webhook_secret: str | None = None,
        clear_webhook_secret: bool = False,
    ) -> NotificationSettingsView:
        categories = list(dict.fromkeys(settings.categories_enabled))
        with self._session_factory() as session:
            row = session.get(NotificationSettingsRecord, 1)
            if row is None:
                row = NotificationSettingsRecord(id=1)
                session.add(row)
            row.enabled = settings.enabled
            row.telegram_enabled = settings.telegram_enabled
            row.telegram_chat_id = (
                settings.telegram_chat_id.strip() if settings.telegram_chat_id else None
            )
            row.webhook_enabled = settings.webhook_enabled
            row.categories_enabled_json = json.dumps(categories)
            row.min_severity = settings.min_severity
            row.sound_enabled = settings.sound_enabled
            row.desktop_toast_enabled = settings.desktop_toast_enabled
            row.quiet_mode = settings.quiet_mode
            row.updated_at = _utc(self._clock())
            session.commit()
        self._set_or_clear_secret("telegram_token", telegram_token, clear_telegram_token)
        self._set_or_clear_secret("webhook_url", webhook_url, clear_webhook_url)
        self._set_or_clear_secret("webhook_secret", webhook_secret, clear_webhook_secret)
        return self.get_settings()

    def _set_or_clear_secret(self, name: str, value: str | None, clear: bool) -> None:
        key = vault_key_for_notification_secret(name)
        if clear:
            self._vault.delete_token(key)
        elif value is not None:
            self._vault.set_token(key, value)

    async def test_delivery(self, channels: Sequence[str] | None = None) -> list[DeliveryResult]:
        requested = set(channels or ["telegram", "webhook"])
        test_view = NotificationView(
            id="notification-test",
            event_type="NOTIFICATION_TEST",
            severity="INFO",
            category="SYSTEM",
            title="TradeCursor notification test",
            message="External notification delivery test.",
            payload={},
            is_read=True,
            created_at=_utc(self._clock()),
        )
        results: list[DeliveryResult] = []
        if "telegram" in requested:
            results.append(await self._deliver_telegram(test_view))
        if "webhook" in requested:
            results.append(await self._deliver_webhook(test_view))
        return results

    async def _poll_loop(self, interval: float) -> None:
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Notification poll failed: %s", redact_secrets(str(exc)))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except TimeoutError:
                continue

    async def poll_once(self) -> None:
        self._poll_orders()
        self._poll_stops()
        self._poll_drift()
        await self._poll_margin()

    def _poll_orders(self) -> None:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(OrderDiffRecord)
                    .where(
                        OrderDiffRecord.updated_at >= self._last_order_updated_at,
                        OrderDiffRecord.status.in_(["APPROVED_EXECUTED", "REJECTED"]),
                    )
                    .order_by(OrderDiffRecord.updated_at.asc(), OrderDiffRecord.id.asc())
                    .limit(500)
                )
                .scalars()
                .all()
            )
        for row in rows:
            self._last_order_updated_at = max(self._last_order_updated_at, _utc(row.updated_at))
            if row.status == "REJECTED":
                if self._recent_push_notification("ORDER_REJECTED", row.ticker):
                    continue
                self.emit(
                    event_type="ORDER_REJECTED",
                    severity="WARN",
                    category="EXECUTION",
                    title=f"Order rejected: {row.ticker}",
                    message=row.reason or "Order was rejected.",
                    ticker=row.ticker,
                    payload={"diff_id": row.id, "lots": row.lots, "entry_price": row.entry_price},
                    dedup_key=f"order-rejected:{row.id}",
                    cooldown_sec=0,
                )
                continue
            if not row.execution_json:
                continue
            try:
                result = OrderResult.model_validate_json(row.execution_json)
            except ValueError:
                continue
            status = result.status.upper()
            event_type = "ORDER_PARTIAL_FILL" if "PART" in status else "ORDER_FILLED"
            partial_lots = result.lots if event_type == "ORDER_PARTIAL_FILL" else None
            if self._order_already_notified(
                result.order_id, event_type, lots_executed=partial_lots
            ):
                continue
            severity: Severity = "WARN" if event_type == "ORDER_PARTIAL_FILL" else "INFO"
            fill_label = "partially filled" if event_type.endswith("PARTIAL_FILL") else "filled"
            fill_message = (
                f"{result.side.value.upper()} {result.lots} lot(s) at {format(result.price, 'f')}."
            )
            self.emit(
                event_type=event_type,
                severity=severity,
                category="EXECUTION",
                title=f"Order {fill_label}: {row.ticker}",
                message=fill_message,
                ticker=row.ticker,
                payload={
                    "diff_id": row.id,
                    "order_id": result.order_id,
                    "lots": result.lots,
                    "quantity": result.quantity,
                    "price": result.price,
                    "commission_rub": result.commission_rub,
                    "status": result.status,
                },
                dedup_key=f"order-result:{row.id}:{status}",
                cooldown_sec=0,
            )

    def _poll_stops(self) -> None:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ConditionalOrderRecord)
                    .where(
                        ConditionalOrderRecord.updated_at >= self._last_stop_updated_at,
                        ConditionalOrderRecord.status.in_(["TRIGGERED", "FILLED", "REJECTED"]),
                    )
                    .order_by(
                        ConditionalOrderRecord.updated_at.asc(), ConditionalOrderRecord.id.asc()
                    )
                    .limit(500)
                )
                .scalars()
                .all()
            )
        for row in rows:
            self._last_stop_updated_at = max(self._last_stop_updated_at, _utc(row.updated_at))
            event_type = {
                "TRIGGERED": "STOP_TRIGGERED",
                "FILLED": "STOP_EXECUTED",
                "REJECTED": "STOP_FAILED",
            }[row.status]
            severity: Severity = "CRITICAL" if row.status == "REJECTED" else "WARN"
            self.emit(
                event_type=event_type,
                severity=severity,
                category="STOPS",
                title=f"Stop {row.status.lower()}: {row.ticker}",
                message=row.reason or f"Conditional order {row.id} changed to {row.status}.",
                ticker=row.ticker,
                payload={
                    "stop_id": row.id,
                    "status": row.status,
                    "order_type": row.order_type,
                    "trigger_price": row.trigger_price,
                    "limit_price": row.limit_price,
                    "executed_price": row.executed_price,
                    "lots": row.lots,
                },
                dedup_key=f"stop:{row.id}:{row.status}",
                cooldown_sec=0,
            )

    def _poll_drift(self) -> None:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(BotDriftEventRecord)
                    .where(BotDriftEventRecord.id > self._last_drift_id)
                    .order_by(BotDriftEventRecord.id.asc())
                    .limit(500)
                )
                .scalars()
                .all()
            )
        for row in rows:
            self._last_drift_id = max(self._last_drift_id, row.id)
            action = (row.action or "").upper()
            event_name = (row.event_type or "").upper()
            if action not in {"PAUSED", "FROZEN"} and "DAILY_LOSS_LIMIT" not in event_name:
                continue
            payload: dict[str, Any]
            try:
                raw_payload = json.loads(row.metrics_json or "{}")
                payload = raw_payload if isinstance(raw_payload, dict) else {}
            except ValueError:
                payload = {}
            payload.update(
                {
                    "drift_event_id": row.id,
                    "bot_id": row.bot_id,
                    "action": action,
                    "previous_mode": row.previous_mode,
                    "new_mode": row.new_mode,
                }
            )
            self.emit(
                event_type="BOT_DRIFT_GUARD",
                severity="CRITICAL"
                if action == "FROZEN" or "DAILY_LOSS_LIMIT" in event_name
                else "WARN",
                category="DRIFT_GUARD",
                title=f"Drift Guard: {row.bot_id} {action or event_name}",
                message=row.reason_ru or "Drift Guard changed bot state.",
                payload=payload,
                dedup_key=f"drift:{row.id}",
                cooldown_sec=0,
                created_at=row.created_at,
            )
            if self._on_drift_event is not None:
                with contextlib.suppress(Exception):
                    self._on_drift_event(
                        str(row.bot_id),
                        "P0" if action == "FROZEN" or "DAILY_LOSS_LIMIT" in event_name else "P1",
                        f"Drift Guard: {row.bot_id} {action or event_name}",
                        row.reason_ru or "Drift Guard изменил состояние бота.",
                    )

    async def _poll_margin(self) -> None:
        if self._market_hub is None:
            return
        getter = getattr(self._market_hub, "get_margin_limits", None)
        if not callable(getter):
            return
        try:
            limits = await asyncio.wait_for(getter(), timeout=5.0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Margin notification probe unavailable: %s", redact_secrets(str(exc)))
            return
        current = str(limits.margin_status)
        previous = self._last_margin_status
        self._last_margin_status = current
        if previous is None or current == previous or current == "UNAVAILABLE":
            return
        if current not in {"CAUTION", "MARGIN_CALL", "NORMAL"}:
            return
        self.emit(
            event_type="MARGIN_HEALTH_CHANGED",
            severity="CRITICAL"
            if current == "MARGIN_CALL"
            else ("WARN" if current == "CAUTION" else "INFO"),
            category="MARGIN",
            title=f"Margin health: {previous} → {current}",
            message="Margin health recovered."
            if current == "NORMAL"
            else f"Margin status changed to {current}.",
            payload={
                "previous_status": previous,
                "margin_status": current,
                "npr1_rub": limits.npr1_rub,
                "npr2_rub": limits.npr2_rub,
                "uds_pct": limits.uds_pct,
                "margin_sufficiency_ratio": limits.margin_sufficiency_ratio,
                "leverage_ratio": limits.leverage_ratio,
            },
            dedup_key=f"margin:{previous}:{current}",
            cooldown_sec=300,
        )

    async def _dispatch_loop(self) -> None:
        while True:
            view = await self._queue.get()
            try:
                settings = self.get_settings()
                if not settings.enabled or settings.quiet_mode:
                    continue
                if view.category not in settings.categories_enabled:
                    continue
                if _SEVERITY_RANK[view.severity] < _SEVERITY_RANK[settings.min_severity]:
                    continue
                if settings.telegram_enabled:
                    await self._deliver_telegram(view)
                if settings.webhook_enabled:
                    await self._deliver_webhook(view)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Notification dispatch isolated failure: %s", redact_secrets(str(exc))
                )
            finally:
                self._queue.task_done()

    async def _deliver_telegram(self, view: NotificationView) -> DeliveryResult:
        token = self._vault.get_token(vault_key_for_notification_secret("telegram_token"))
        settings = self.get_settings()
        if not token or not settings.telegram_chat_id:
            return DeliveryResult(
                channel="telegram", success=False, detail="Telegram credentials are incomplete."
            )
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            client_kwargs: dict[str, Any] = {
                "verify": create_ssl_context(),
                "timeout": 5.0,
                "trust_env": False,
            }
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            else:
                client_kwargs.update(outbound_proxy_kwargs(url))
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(
                    url,
                    json={
                        "chat_id": settings.telegram_chat_id,
                        "text": f"[{view.severity}] {view.title}\n{view.message}",
                    },
                    follow_redirects=False,
                )
                if response.is_redirect:
                    raise ValueError("Telegram redirects are not allowed.")
                response.raise_for_status()
            return DeliveryResult(channel="telegram", success=True, detail="Delivered.")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram delivery failed: %s", redact_secrets(type(exc).__name__))
            return DeliveryResult(channel="telegram", success=False, detail="Delivery failed.")

    async def _deliver_webhook(self, view: NotificationView) -> DeliveryResult:
        url = self._vault.get_token(vault_key_for_notification_secret("webhook_url"))
        if not url:
            return DeliveryResult(
                channel="webhook", success=False, detail="Webhook URL is not configured."
            )
        try:
            safe_url = await asyncio.to_thread(
                validate_news_source_url, url, "rss", resolve_dns=True
            )
            if not safe_url.lower().startswith("https://"):
                raise ValueError("Webhook URL must use https://.")
        except ValueError:
            return DeliveryResult(
                channel="webhook", success=False, detail="Webhook URL was blocked by SSRF policy."
            )
        secret = self._vault.get_token(vault_key_for_notification_secret("webhook_secret"))
        headers = {"User-Agent": "TradeCursor-Notifications/1.0"}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        try:
            client_kwargs: dict[str, Any] = {
                "verify": create_ssl_context(),
                "timeout": 5.0,
                "trust_env": False,
            }
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            else:
                # SSRF validation already passed above; resolve the proxy only afterwards.
                client_kwargs.update(outbound_proxy_kwargs(safe_url))
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(
                    safe_url,
                    json={"type": "notification", "notification": view.model_dump(mode="json")},
                    headers=headers,
                    follow_redirects=False,
                )
                if response.is_redirect:
                    raise ValueError("Webhook redirects are not allowed.")
                response.raise_for_status()
            return DeliveryResult(channel="webhook", success=True, detail="Delivered.")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Webhook delivery failed: %s", redact_secrets(type(exc).__name__))
            return DeliveryResult(channel="webhook", success=False, detail="Delivery failed.")

    def count(self) -> int:
        with self._session_factory() as session:
            return int(session.scalar(select(func.count(NotificationRecord.id))) or 0)
