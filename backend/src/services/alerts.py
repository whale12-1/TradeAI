"""Persistent background Alerts engine supporting price, VWAP cross, and RVOL rules."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.db.quik_store import AlertEventRecord, AlertRecord, init_quik_db
from src.domain.alerts import (
    AlertCreateRequest,
    AlertEventView,
    AlertRuleType,
    AlertStatus,
    AlertTriggerMode,
    AlertUpdateRequest,
    AlertView,
    evaluate_alert_rule,
)
from src.domain.models import ZERO, Timeframe

logger = logging.getLogger(__name__)


class AlertNotFoundError(Exception):
    """Raised when an alert ID does not exist."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _record_to_view(row: AlertRecord) -> AlertView:
    return AlertView(
        id=row.id,
        ticker=row.ticker,
        rule_type=cast(AlertRuleType, row.rule_type),
        threshold=row.threshold,
        mode=cast(AlertTriggerMode, row.mode),
        status=cast(AlertStatus, row.status),
        cooldown_sec=int(row.cooldown_sec),
        note=row.note,
        trigger_count=int(row.trigger_count),
        triggered_value=row.triggered_value,
        last_triggered_at=_ensure_utc(row.last_triggered_at) if row.last_triggered_at else None,
        created_at=_ensure_utc(row.created_at),
        updated_at=_ensure_utc(row.updated_at),
    )


def _event_to_view(row: AlertEventRecord) -> AlertEventView:
    return AlertEventView(
        id=row.id,
        alert_id=row.alert_id,
        ticker=row.ticker,
        rule_type=cast(AlertRuleType, row.rule_type),
        threshold=row.threshold,
        trigger_value=row.trigger_value,
        message=row.message,
        triggered_at=_ensure_utc(row.triggered_at),
    )


def _compute_vwap_and_rvol(candles: list[Any]) -> tuple[Decimal | None, Decimal | None]:
    """Compute pure Decimal VWAP and RVOL from recent intraday candles."""
    if not candles:
        return None, None
    total_pv = ZERO
    total_v = ZERO
    for c in candles[-48:]:
        vol = getattr(c, "volume", ZERO)
        if vol <= ZERO:
            continue
        typical = (c.high + c.low + c.close) / Decimal("3")
        total_pv += typical * vol
        total_v += vol
    vwap = (total_pv / total_v) if total_v > ZERO else None

    volumes = [getattr(c, "volume", ZERO) for c in candles if getattr(c, "volume", ZERO) > ZERO]
    rvol: Decimal | None = None
    if len(volumes) >= 2:
        latest_vol = volumes[-1]
        history = volumes[-21:-1]
        if history:
            avg_vol = sum(history, ZERO) / Decimal(len(history))
            if avg_vol > ZERO:
                rvol = (latest_vol / avg_vol).quantize(Decimal("0.01"))
    return vwap, rvol


class AlertService:
    """Manages SQLite-persisted alerts and runs an independent background evaluation loop."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_hub: Any,
        *,
        market_store: Any | None = None,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        iv_provider: Callable[[str], Decimal | None] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._market_hub = market_hub
        self._market_store = market_store
        self._event_callback = event_callback
        self._iv_provider = iv_provider
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(tz=UTC))
        self._last_prices: dict[str, Decimal] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

        bind = session_factory.kw.get("bind")
        if isinstance(bind, Engine):
            init_quik_db(bind)

    async def start(self, poll_interval_sec: float = 2.0) -> None:
        """Start independent background alert monitor (runs even when WS is closed)."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(
            self._monitor_loop(max(0.2, poll_interval_sec)),
            name="price-alerts-monitor",
        )

    async def stop(self) -> None:
        """Stop background alert monitor cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _monitor_loop(self, poll_interval_sec: float) -> None:
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("Alert monitor cycle error: %s", redact_secrets(str(exc)))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_interval_sec)
            except TimeoutError:
                continue

    def create_alert(self, req: AlertCreateRequest) -> AlertView:
        """Validate and persist a new ACTIVE alert rule."""
        if req.rule_type in (
            "price_above",
            "price_below",
            "change_pct_above",
            "iv_above",
            "rvol_above",
        ) and (req.threshold is None or req.threshold <= ZERO):
            raise ValueError("Для этого типа алерта требуется положительный порог threshold.")
        now = _ensure_utc(self._clock())
        alert_id = f"alrt-{uuid.uuid4().hex[:12]}"
        record = AlertRecord(
            id=alert_id,
            ticker=req.ticker.upper().strip(),
            rule_type=req.rule_type,
            threshold=req.threshold,
            mode=req.mode,
            status="ACTIVE",
            cooldown_sec=int(req.cooldown_sec),
            note=(req.note.strip() if req.note else None),
            trigger_count=0,
            last_triggered_at=None,
            created_at=now,
            updated_at=now,
        )
        with self._session_factory() as session:
            session.add(record)
            session.commit()
            session.refresh(record)
            return _record_to_view(record)

    def list_alerts(
        self,
        *,
        ticker: str | None = None,
        status: str | None = None,
    ) -> list[AlertView]:
        """List persisted alert rules newest first."""
        stmt = select(AlertRecord)
        if ticker and ticker.strip():
            stmt = stmt.where(AlertRecord.ticker == ticker.upper().strip())
        if status and status.strip():
            stmt = stmt.where(AlertRecord.status == status.upper().strip())
        stmt = stmt.order_by(AlertRecord.created_at.desc(), AlertRecord.id.desc())
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
            return [_record_to_view(row) for row in rows]

    def update_alert(self, alert_id: str, req: AlertUpdateRequest) -> AlertView:
        """Update alert threshold, mode, cooldown, note, or status."""
        now = _ensure_utc(self._clock())
        with self._session_factory() as session:
            row = session.get(AlertRecord, alert_id)
            if row is None:
                raise AlertNotFoundError(f"Алерт {alert_id} не найден.")
            if req.threshold is not None:
                if req.threshold <= ZERO:
                    raise ValueError("Порог threshold должен быть положительным.")
                row.threshold = req.threshold
            if req.mode is not None:
                row.mode = req.mode
            if req.status is not None:
                row.status = req.status
            if req.cooldown_sec is not None:
                row.cooldown_sec = int(req.cooldown_sec)
            if req.note is not None:
                row.note = req.note.strip() or None
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return _record_to_view(row)

    def delete_alert(self, alert_id: str) -> bool:
        """Delete an alert rule. Returns ``True`` if deleted, ``False`` if not found."""
        with self._session_factory() as session:
            row = session.get(AlertRecord, alert_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def list_events(
        self,
        *,
        ticker: str | None = None,
        limit: int = 50,
        since: datetime | None = None,
    ) -> list[AlertEventView]:
        """Return triggered alert history newest first."""
        clamped = min(max(int(limit), 1), 500)
        stmt = select(AlertEventRecord)
        if ticker and ticker.strip():
            stmt = stmt.where(AlertEventRecord.ticker == ticker.upper().strip())
        if since is not None:
            stmt = stmt.where(AlertEventRecord.triggered_at >= _ensure_utc(since))
        stmt = stmt.order_by(
            AlertEventRecord.triggered_at.desc(), AlertEventRecord.id.desc()
        ).limit(clamped)
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
            return [_event_to_view(row) for row in rows]

    def _lookup_indicators(self, ticker: str) -> tuple[Decimal | None, Decimal | None]:
        store = self._market_store or getattr(self._market_hub, "market_store", None)
        if store is None:
            return None, None
        get_candles = getattr(store, "get_candles", None)
        if not callable(get_candles):
            return None, None
        try:
            candles = list(get_candles(ticker, Timeframe.M5, limit=60))
            if not candles:
                candles = list(get_candles(ticker, Timeframe.M1, limit=60))
            if not candles:
                candles = list(get_candles(ticker, Timeframe.H1, limit=60))
        except Exception:  # noqa: BLE001
            return None, None
        return _compute_vwap_and_rvol(candles)

    def evaluate_prices(
        self,
        prices: dict[str, Decimal],
        *,
        changes_pct: dict[str, Decimal] | None = None,
        iv_map: dict[str, Decimal] | None = None,
        indicators: dict[str, tuple[Decimal | None, Decimal | None]] | None = None,
        now_utc: datetime | None = None,
    ) -> list[AlertEventView]:
        """Evaluate ACTIVE alerts against prices, change %, IV map, and indicators."""
        effective_now = _ensure_utc(now_utc) if now_utc is not None else _ensure_utc(self._clock())
        norm_prices = {k.upper(): v for k, v in prices.items() if v is not None and v > ZERO}
        norm_changes = (
            {k.upper(): v for k, v in changes_pct.items() if v is not None} if changes_pct else {}
        )
        norm_iv = (
            {k.upper(): v for k, v in iv_map.items() if v is not None and v > ZERO}
            if iv_map
            else {}
        )
        if not norm_prices and not norm_changes and not norm_iv:
            return []

        candidate_tickers = sorted(set(norm_prices) | set(norm_changes) | set(norm_iv))
        emitted: list[AlertEventView] = []
        with self._session_factory() as session:
            active_rows = (
                session.execute(
                    select(AlertRecord).where(
                        AlertRecord.status == "ACTIVE",
                        AlertRecord.ticker.in_(candidate_tickers),
                    )
                )
                .scalars()
                .all()
            )
            ind_cache: dict[str, tuple[Decimal | None, Decimal | None]] = {}
            for row in active_rows:
                sym = row.ticker.upper()
                cur_price = norm_prices.get(sym)
                cur_change = norm_changes.get(sym)
                cur_iv = norm_iv.get(sym)
                if cur_iv is None and row.rule_type == "iv_above" and self._iv_provider is not None:
                    with contextlib.suppress(Exception):
                        cur_iv = self._iv_provider(sym)
                prev_price = self._last_prices.get(sym)

                # Enforce cooldown for repeatable alerts.
                if (
                    row.mode == "repeatable"
                    and row.last_triggered_at is not None
                    and int(row.cooldown_sec) > 0
                ):
                    elapsed = (effective_now - _ensure_utc(row.last_triggered_at)).total_seconds()
                    if elapsed < int(row.cooldown_sec):
                        continue

                vwap: Decimal | None = None
                rvol: Decimal | None = None
                if row.rule_type in ("vwap_cross", "rvol_above"):
                    if indicators is not None and sym in indicators:
                        vwap, rvol = indicators[sym]
                    else:
                        if sym not in ind_cache:
                            ind_cache[sym] = self._lookup_indicators(sym)
                        vwap, rvol = ind_cache[sym]

                triggered, trigger_value, msg = evaluate_alert_rule(
                    cast(AlertRuleType, row.rule_type),
                    row.threshold,
                    ticker=sym,
                    last_price=cur_price,
                    prev_price=prev_price,
                    change_pct=cur_change,
                    atm_iv_pct=cur_iv,
                    vwap=vwap,
                    rvol=rvol,
                )
                if not triggered or trigger_value is None:
                    continue

                ev_id = f"aev-{uuid.uuid4().hex[:12]}"
                ev_record = AlertEventRecord(
                    id=ev_id,
                    alert_id=row.id,
                    ticker=sym,
                    rule_type=row.rule_type,
                    threshold=row.threshold,
                    trigger_value=trigger_value,
                    message=msg,
                    triggered_at=effective_now,
                )
                session.add(ev_record)
                row.trigger_count = int(row.trigger_count) + 1
                row.triggered_value = trigger_value
                row.last_triggered_at = effective_now
                row.updated_at = effective_now
                if row.mode == "one_shot":
                    row.status = "TRIGGERED"
                emitted.append(_event_to_view(ev_record))

            if emitted:
                session.commit()

        # Advance previous price snapshot after evaluating all rules for this tick.
        for sym, px in norm_prices.items():
            self._last_prices[sym] = px

        if self._event_callback is not None:
            for ev in emitted:
                try:
                    self._event_callback(ev.model_dump(mode="json"))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Alert callback error: %s", redact_secrets(str(exc)))

        return emitted

    async def run_once(self) -> list[AlertEventView]:
        """Refresh quotes for tickers with ACTIVE alerts and evaluate them."""
        with self._session_factory() as session:
            active_tickers = list(
                session.execute(
                    select(AlertRecord.ticker).where(AlertRecord.status == "ACTIVE").distinct()
                )
                .scalars()
                .all()
            )
        if not active_tickers:
            return []

        refresh_fn = getattr(self._market_hub, "refresh_quotes", None)
        if not callable(refresh_fn):
            return []
        try:
            quotes, _source = await refresh_fn()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Alert monitor failed to refresh quotes: %s", redact_secrets(str(exc)))
            return []

        prices = {
            q.ticker.upper(): q.last_price
            for q in quotes
            if q.last_price is not None and q.last_price > ZERO
        }
        changes_pct = {
            q.ticker.upper(): q.change_pct
            for q in quotes
            if getattr(q, "change_pct", None) is not None
        }
        iv_map: dict[str, Decimal] = {}
        if self._iv_provider is not None:
            for sym in active_tickers:
                with contextlib.suppress(Exception):
                    val = self._iv_provider(sym.upper())
                    if val is not None and val > ZERO:
                        iv_map[sym.upper()] = val
        return self.evaluate_prices(prices, changes_pct=changes_pct, iv_map=iv_map)
