"""Automatic & manual broker state reconciliation service (Stage 14A).

Compares the local view of active orders, server-side stop orders, and positions
against the broker's actual state. Never re-submits orders automatically; safely
marks stale local records and persists a structured ``ReconciliationReport`` to SQLite.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import BrokerAuthError, BrokerError
from src.brokers.tinvest import TInvestAdapter
from src.core.logging import redact_secrets
from src.db.quik_store import ConditionalOrderRecord, ReconciliationReportRecord
from src.db.sqlite import OrderDiffRecord, RiskAuditEvent, utc_now
from src.domain.models import BrokerMode, DecimalModel

logger = logging.getLogger(__name__)

ReconciliationStatusValue = Literal["OK", "DRIFT_DETECTED", "ERROR"]
DiscrepancyKind = Literal["ORPHAN_BROKER_ORDER", "MISSING_LOCAL_ORDER", "POSITION_DRIFT"]


class ReconciliationDiscrepancy(DecimalModel):
    """Single detected discrepancy between local state and broker state."""

    kind: DiscrepancyKind
    ticker: str | None = None
    order_id: str | None = None
    local_value: str | None = None
    broker_value: str | None = None
    message: str


class ReconciliationReport(DecimalModel):
    """Structured reconciliation outcome persisted in SQLite and exposed via REST/WS."""

    id: str
    broker_mode: BrokerMode
    account_id: str | None = None
    trigger: str
    status: ReconciliationStatusValue
    discrepancies_count: int = 0
    discrepancies: list[ReconciliationDiscrepancy] = []
    synced_actions: list[str] = []
    error_message: str | None = None
    reconciled_at: datetime


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _dec_str(val: Decimal | None) -> str:
    return format(val, "f") if val is not None else "0"


class ReconciliationService:
    """Reconciles local orders/stops/positions against the active broker adapter."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_hub: Any,
        conditional_service: Any | None = None,
        oto_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._hub = market_hub
        self._conditional_service = conditional_service
        self._oto_service = oto_service
        self._last_report: ReconciliationReport | None = None
        self._last_positions_by_account: dict[str, dict[str, tuple[int, str]]] = {}
        self._load_last_report_from_db()

    def confirm_sandbox_flatten(
        self, *, account_id: str, ticker: str, lots: int, avg_price: Decimal
    ) -> None:
        """Advance the old snapshot only for the exact position confirmed closed."""
        key = f"{BrokerMode.TINVEST_SANDBOX.value}:{account_id}"
        baseline = self._last_positions_by_account.get(key, {})
        prior = baseline.get(ticker)
        if prior is not None and (prior[0], Decimal(prior[1])) == (lots, avg_price):
            del baseline[ticker]

    def _load_last_report_from_db(self) -> None:
        try:
            with self._session_factory() as session:
                row = (
                    session.execute(
                        select(ReconciliationReportRecord)
                        .order_by(ReconciliationReportRecord.reconciled_at.desc())
                        .limit(1)
                    )
                    .scalars()
                    .first()
                )
                if row is None:
                    return
                raw_disc = json.loads(row.discrepancies_json or "[]")
                raw_actions = json.loads(row.synced_actions_json or "[]")
                raw_pos = json.loads(row.positions_snapshot_json or "[]")
                account_key = f"{row.broker_mode}:{row.account_id or ''}"
                if row.account_id and isinstance(raw_pos, list) and raw_pos:
                    self._last_positions_by_account[account_key] = {
                        str(p.get("ticker", "")).upper(): (
                            int(p.get("lots", 0)),
                            str(p.get("avg_price", "0")),
                        )
                        for p in raw_pos
                        if isinstance(p, dict) and p.get("ticker")
                    }
                self._last_report = ReconciliationReport(
                    id=row.id,
                    broker_mode=BrokerMode(row.broker_mode),
                    account_id=row.account_id,
                    trigger=row.trigger,
                    status=row.status,  # type: ignore[arg-type]
                    discrepancies_count=int(row.discrepancies_count),
                    discrepancies=[ReconciliationDiscrepancy.model_validate(d) for d in raw_disc],
                    synced_actions=[str(a) for a in raw_actions],
                    error_message=row.error_message,
                    reconciled_at=_ensure_utc(row.reconciled_at),
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not load last reconciliation report: %s", redact_secrets(str(exc)))

    def get_status(self) -> dict[str, Any]:
        """Return compact reconciliation status for TopBar and ``/ws/market``."""
        rep = self._last_report
        if rep is None:
            return {
                "status": "OK",
                "last_reconciled_at": None,
                "discrepancies_count": 0,
                "trigger": None,
                "broker_mode": self._hub.active_mode.value,
                "account_id": getattr(self._hub.active_broker, "account_id", None),
                "discrepancies": [],
                "synced_actions": [],
                "error_message": None,
            }
        return {
            "status": rep.status,
            "last_reconciled_at": rep.reconciled_at.isoformat(),
            "discrepancies_count": rep.discrepancies_count,
            "trigger": rep.trigger,
            "broker_mode": rep.broker_mode.value,
            "account_id": rep.account_id,
            "discrepancies": [d.model_dump(mode="json") for d in rep.discrepancies],
            "synced_actions": list(rep.synced_actions),
            "error_message": rep.error_message,
        }

    def list_reports(self, limit: int = 20) -> list[dict[str, Any]]:
        clamped = min(max(int(limit), 1), 100)
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ReconciliationReportRecord)
                    .order_by(ReconciliationReportRecord.reconciled_at.desc())
                    .limit(clamped)
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": r.id,
                    "broker_mode": r.broker_mode,
                    "account_id": r.account_id,
                    "trigger": r.trigger,
                    "status": r.status,
                    "discrepancies_count": int(r.discrepancies_count),
                    "discrepancies": json.loads(r.discrepancies_json or "[]"),
                    "synced_actions": json.loads(r.synced_actions_json or "[]"),
                    "error_message": r.error_message,
                    "reconciled_at": _ensure_utc(r.reconciled_at).isoformat(),
                }
                for r in rows
            ]

    def _collect_local_known_order_ids(
        self, mode: BrokerMode, account_id: str | None
    ) -> dict[str, tuple[str, str]]:
        """Return ``{order_id: (ticker, status)}`` from recent executed OrderDiffs."""
        known: dict[str, tuple[str, str]] = {}
        with self._session_factory() as session:
            diffs = (
                session.execute(
                    select(OrderDiffRecord)
                    .where(
                        OrderDiffRecord.broker_mode == mode.value,
                        OrderDiffRecord.account_id == account_id,
                        OrderDiffRecord.status == "APPROVED_EXECUTED",
                        OrderDiffRecord.execution_json.is_not(None),
                    )
                    .order_by(OrderDiffRecord.executed_at.desc())
                    .limit(200)
                )
                .scalars()
                .all()
            )
            for d in diffs:
                try:
                    exec_payload = json.loads(d.execution_json or "{}")
                except ValueError:
                    continue
                oid = str(exec_payload.get("order_id") or "").strip()
                st = str(exec_payload.get("status") or "").upper()
                if oid:
                    known[oid] = (d.ticker.upper(), st)
        return known

    def _collect_local_active_server_stops(
        self,
        mode: BrokerMode,
        account_id: str | None,
    ) -> list[tuple[str, str, str]]:
        """Return ``[(local_id, broker_stop_order_id, ticker)]`` for active broker stops."""
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ConditionalOrderRecord).where(
                        ConditionalOrderRecord.broker_mode == mode.value,
                        ConditionalOrderRecord.account_id == account_id,
                        ConditionalOrderRecord.execution_venue == "BROKER_SERVER",
                        ConditionalOrderRecord.status == "ACTIVE",
                    )
                )
                .scalars()
                .all()
            )
            return [
                (r.id, str(r.broker_stop_order_id or "").strip(), r.ticker.upper()) for r in rows
            ]

    async def reconcile(
        self,
        *,
        trigger: str = "manual",
        local_positions_override: dict[str, tuple[int, str]] | None = None,
        local_active_order_ids_override: dict[str, str] | None = None,
        mode_override: BrokerMode | None = None,
        broker_override: Any | None = None,
        account_id_override: str | None = None,
    ) -> ReconciliationReport:
        """Run a full reconciliation pass against the active broker.

        Never re-submits any order. Safely syncs stale local ``BROKER_SERVER`` stop rows.
        """
        now = utc_now()
        mode = mode_override or self._hub.active_mode
        broker = broker_override or self._hub.active_broker
        account_id = account_id_override or getattr(broker, "account_id", None)
        account_key = f"{mode.value}:{account_id or ''}"
        report_id = f"rec-{uuid.uuid4().hex[:12]}"
        discrepancies: list[ReconciliationDiscrepancy] = []
        synced_actions: list[str] = []
        positions_snapshot: list[dict[str, Any]] = []
        error_message: str | None = None
        status: ReconciliationStatusValue = "OK"

        try:
            portfolio = (
                await broker.get_portfolio(fresh=True)
                if isinstance(broker, TInvestAdapter)
                else await broker.get_portfolio()
            )
            account_id = account_id or getattr(broker, "account_id", None)
            account_key = f"{mode.value}:{account_id or ''}"
            broker_orders = (
                await broker.get_active_orders(fresh=True)
                if isinstance(broker, TInvestAdapter)
                else await broker.get_active_orders()
            )
            broker_stops = []
            get_stops = getattr(broker, "get_stop_orders", None)
            if callable(get_stops) and mode != BrokerMode.PAPER:
                try:
                    broker_stops = await get_stops()
                except (BrokerError, BrokerAuthError) as stop_exc:
                    logger.debug(
                        "Reconciliation GetStopOrders skipped: %s",
                        redact_secrets(str(stop_exc)),
                    )

            broker_pos_map: dict[str, tuple[int, str]] = {}
            for p in portfolio.positions:
                sym = p.ticker.upper()
                avg_str = _dec_str(p.avg_price)
                broker_pos_map[sym] = (int(p.lots), avg_str)
                positions_snapshot.append(
                    {
                        "ticker": sym,
                        "lots": int(p.lots),
                        "quantity": int(p.quantity),
                        "avg_price": avg_str,
                    }
                )

            if mode != BrokerMode.PAPER:
                # 1) Active broker orders vs local known order IDs.
                local_known = self._collect_local_known_order_ids(mode, account_id)
                broker_order_ids = {o.id for o in broker_orders}
                if local_active_order_ids_override is not None:
                    for oid, sym in local_active_order_ids_override.items():
                        if oid not in broker_order_ids:
                            discrepancies.append(
                                ReconciliationDiscrepancy(
                                    kind="MISSING_LOCAL_ORDER",
                                    ticker=sym.upper(),
                                    order_id=oid,
                                    local_value="ACTIVE",
                                    broker_value="NOT_FOUND",
                                    message=(
                                        f"Заявка {oid} ({sym}) числится активной локально, "
                                        "но отсутствует у брокера (исполнена или отменена)."
                                    ),
                                )
                            )
                            synced_actions.append(
                                f"Снята локальная метка ACTIVE с заявки {oid} (без переотправки)."
                            )
                    local_id_set = set(local_active_order_ids_override.keys()) | set(
                        local_known.keys()
                    )
                else:
                    for oid, (sym, st) in local_known.items():
                        if st == "ACTIVE" and oid not in broker_order_ids:
                            discrepancies.append(
                                ReconciliationDiscrepancy(
                                    kind="MISSING_LOCAL_ORDER",
                                    ticker=sym,
                                    order_id=oid,
                                    local_value="ACTIVE",
                                    broker_value="NOT_FOUND",
                                    message=(
                                        f"Заявка {oid} ({sym}) числится активной локально, "
                                        "но отсутствует у брокера."
                                    ),
                                )
                            )
                            synced_actions.append(
                                f"Локальная заявка {oid} помечена устаревшей (без переотправки)."
                            )
                    local_id_set = set(local_known.keys())

                for bo in broker_orders:
                    if bo.id not in local_id_set:
                        discrepancies.append(
                            ReconciliationDiscrepancy(
                                kind="ORPHAN_BROKER_ORDER",
                                ticker=bo.ticker.upper(),
                                order_id=bo.id,
                                local_value="ABSENT",
                                broker_value=(
                                    f"{bo.side.value.upper()} {bo.lots} л. "
                                    f"@ {_dec_str(bo.limit_price)}"
                                ),
                                message=(
                                    f"Обнаружена заявка у брокера ({bo.ticker} {bo.id}), "
                                    "отсутствующая в локальной БД."
                                ),
                            )
                        )
                        synced_actions.append(
                            f"Зафиксирована внешняя заявка брокера {bo.id} ({bo.ticker})."
                        )

                # 2) Server-side stop orders reconciliation.
                broker_stop_ids = {s.id for s in broker_stops}
                local_stops = self._collect_local_active_server_stops(mode, account_id)
                local_stop_broker_ids = {bsid for _lid, bsid, _sym in local_stops if bsid}

                for local_id, broker_stop_id, sym in local_stops:
                    if broker_stop_id and broker_stop_id not in broker_stop_ids:
                        discrepancies.append(
                            ReconciliationDiscrepancy(
                                kind="MISSING_LOCAL_ORDER",
                                ticker=sym,
                                order_id=broker_stop_id,
                                local_value="ACTIVE",
                                broker_value="NOT_FOUND",
                                message=(
                                    f"Серверный стоп {broker_stop_id} ({sym}) активен локально, "
                                    "но отсутствует у брокера."
                                ),
                            )
                        )
                        if self._conditional_service is not None and hasattr(
                            self._conditional_service, "mark_missing_from_broker"
                        ):
                            self._conditional_service.mark_missing_from_broker(
                                local_id,
                                reason=(
                                    "Сверка: стоп отсутствует у брокера "
                                    "(синхронизировано без переотправки)."
                                ),
                                now_utc=now,
                            )
                        synced_actions.append(
                            f"Серверный стоп {local_id} синхронизирован "
                            "как CANCELLED (без переотправки)."
                        )

                for bs in broker_stops:
                    if bs.id not in local_stop_broker_ids:
                        discrepancies.append(
                            ReconciliationDiscrepancy(
                                kind="ORPHAN_BROKER_ORDER",
                                ticker=bs.ticker.upper(),
                                order_id=bs.id,
                                local_value="ABSENT",
                                broker_value=f"{bs.stop_order_type} @ {_dec_str(bs.stop_price)}",
                                message=(
                                    f"У брокера найден серверный стоп {bs.id} ({bs.ticker}), "
                                    "неизвестный терминалу."
                                ),
                            )
                        )

                # 3) Positions drift check vs previous local snapshot (or explicit override).
                baseline_pos = (
                    local_positions_override
                    if local_positions_override is not None
                    else self._last_positions_by_account.get(account_key)
                )
                if baseline_pos is not None:
                    all_tickers = sorted(set(baseline_pos.keys()) | set(broker_pos_map.keys()))
                    for sym in all_tickers:
                        loc = baseline_pos.get(sym)
                        brk = broker_pos_map.get(sym)
                        local = (loc[0], Decimal(loc[1])) if loc else None
                        actual = (brk[0], Decimal(brk[1])) if brk else None
                        if local != actual:
                            loc_desc = f"{loc[0]} л. @ {loc[1]}" if loc else "0 л."
                            brk_desc = f"{brk[0]} л. @ {brk[1]}" if brk else "0 л."
                            discrepancies.append(
                                ReconciliationDiscrepancy(
                                    kind="POSITION_DRIFT",
                                    ticker=sym,
                                    local_value=loc_desc,
                                    broker_value=brk_desc,
                                    message=(
                                        f"Расхождение позиции {sym}: локально {loc_desc}, "
                                        f"у брокера {brk_desc}."
                                    ),
                                )
                            )
                            synced_actions.append(
                                f"Локальный снимок позиции {sym} обновлён до {brk_desc}."
                            )

            if account_id:
                self._last_positions_by_account[account_key] = broker_pos_map
            if self._oto_service is not None and mode != BrokerMode.PAPER:
                active_ids = {o.id for o in broker_orders}
                for oto in self._oto_service.list_orders(status="ARMED_WAITING_FILL", limit=100):
                    if oto.entry_order_id and oto.entry_order_id not in active_ids:
                        if (
                            oto.ticker.upper() in broker_pos_map
                            and broker_pos_map[oto.ticker.upper()][0] != 0
                        ):
                            await self._oto_service.on_order_update(
                                oto.entry_order_id,
                                status="FILLED",
                                filled_lots=oto.entry_lots,
                            )
                            synced_actions.append(
                                f"OTO {oto.oto_id} ({oto.ticker}): выставлена защита после сверки."
                            )
                        else:
                            await self._oto_service.on_order_update(
                                oto.entry_order_id, status="CANCELLED"
                            )
                            synced_actions.append(
                                f"OTO {oto.oto_id} ({oto.ticker}): "
                                "помечена CANCELLED_ENTRY (нет позиции)."
                            )
            status = "DRIFT_DETECTED" if discrepancies else "OK"

        except (BrokerError, BrokerAuthError, Exception) as exc:  # noqa: BLE001
            status = "ERROR"
            error_message = redact_secrets(str(exc))
            logger.warning(
                "Reconciliation failed (mode=%s, trigger=%s): %s",
                mode.value,
                trigger,
                error_message,
            )

        report = ReconciliationReport(
            id=report_id,
            broker_mode=mode,
            account_id=account_id,
            trigger=trigger,
            status=status,
            discrepancies_count=len(discrepancies),
            discrepancies=discrepancies,
            synced_actions=synced_actions,
            error_message=error_message,
            reconciled_at=now,
        )

        with self._session_factory() as session:
            session.add(
                ReconciliationReportRecord(
                    id=report.id,
                    broker_mode=report.broker_mode.value,
                    account_id=report.account_id,
                    trigger=report.trigger,
                    status=report.status,
                    discrepancies_count=report.discrepancies_count,
                    discrepancies_json=json.dumps(
                        [d.model_dump(mode="json") for d in report.discrepancies],
                        ensure_ascii=False,
                    ),
                    positions_snapshot_json=json.dumps(positions_snapshot, ensure_ascii=False),
                    synced_actions_json=json.dumps(report.synced_actions, ensure_ascii=False),
                    error_message=report.error_message,
                    reconciled_at=now,
                )
            )
            if status in ("DRIFT_DETECTED", "ERROR"):
                audit_reason = (
                    error_message
                    if status == "ERROR" and error_message
                    else f"Сверка ({trigger}): обнаружено расхождений {len(discrepancies)}."
                )
                session.add(
                    RiskAuditEvent(
                        event_type=(
                            "reconciliation_drift"
                            if status == "DRIFT_DETECTED"
                            else "reconciliation_error"
                        ),
                        reason=redact_secrets(audit_reason),
                        previous_value=mode.value,
                        created_at=now,
                    )
                )
            session.commit()

        self._last_report = report
        if hasattr(self._hub, "set_reconciliation_status"):
            self._hub.set_reconciliation_status(self.get_status())
        return report
