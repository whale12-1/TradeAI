"""Unified Broker Transactions & Rejections Ledger service (Stage 28A).

Persists every order/stop/cancel/flatten/OTO/risk-block execution attempt in SQLite
with strict ``Decimal`` slippage math (bps), redacted error messages, bounded WS
broadcasting, summary aggregates, and formula-injection-safe CSV export.
"""

from __future__ import annotations

import csv
import io
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.db.sqlite import BrokerTransactionRecord, utc_now
from src.domain.models import ZERO, q2
from src.domain.risk_engine import MSK_TZ

logger = logging.getLogger(__name__)

_BPS_FACTOR = Decimal("10000")
_TWO = Decimal("2")
_ERROR_STATUSES = ("REJECTED", "BLOCKED_RISK", "ERROR")
_OK_STATUSES = ("ACCEPTED", "FILLED", "PARTIAL")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

VALID_SOURCES = frozenset(
    {"manual", "dom_pro", "pocket", "oto", "flatten", "bot_paper", "reconcile"}
)
VALID_ACTIONS = frozenset(
    {
        "PLACE_LIMIT",
        "PLACE_MARKET",
        "REPLACE_LIMIT",
        "CANCEL_ORDER",
        "PLACE_STOP",
        "REPLACE_STOP",
        "CANCEL_STOP",
        "FORCE_STOP",
        "FLATTEN",
        "OTO_ARM",
        "OTO_TRIGGER",
        "RISK_BLOCK",
    }
)
VALID_STATUSES = frozenset(
    {"ACCEPTED", "FILLED", "PARTIAL", "REJECTED", "BLOCKED_RISK", "CANCELLED", "ERROR"}
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _fmt_dec(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == ZERO:
        return "0"
    return format(value, "f")


def normalize_tx_source(raw: str | None) -> str:
    """Map legacy/detailed order source labels onto canonical ledger source tags."""
    norm = (raw or "").strip().lower()
    if norm in VALID_SOURCES:
        return norm
    if norm.startswith("bot_paper") or norm.startswith("bot_"):
        return "bot_paper"
    if norm.startswith("dom"):
        return "dom_pro"
    if norm.startswith("pocket"):
        return "pocket"
    if norm.startswith("oto"):
        return "oto"
    if "flatten" in norm:
        return "flatten"
    if "reconcil" in norm:
        return "reconcile"
    return "manual"


def compute_slippage_bps(
    side: str | None,
    reference_price: Decimal | None,
    filled_price: Decimal | None,
) -> Decimal | None:
    """Compute signed adverse slippage in basis points (pure ``Decimal``).

    Positive values mean worse-than-reference execution (adverse slippage):
    - ``buy``:  ``(filled - reference) / reference * 10000``
    - ``sell``: ``(reference - filled) / reference * 10000``
    """
    if (
        not side
        or reference_price is None
        or filled_price is None
        or reference_price <= ZERO
        or filled_price <= ZERO
    ):
        return None
    norm_side = side.strip().lower()
    if norm_side == "buy":
        return q2((filled_price - reference_price) / reference_price * _BPS_FACTOR)
    if norm_side == "sell":
        return q2((reference_price - filled_price) / reference_price * _BPS_FACTOR)
    return None


def _decimal_median(values: list[Decimal]) -> Decimal | None:
    """Compute exact ``Decimal`` median without floats."""
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return q2(ordered[mid])
    return q2((ordered[mid - 1] + ordered[mid]) / _TWO)


def _safe_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection and flatten delimiters/newlines."""
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").replace(";", ",")
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def _record_to_dict(row: BrokerTransactionRecord) -> dict[str, Any]:
    return {
        "tx_id": row.tx_id,
        "ts_utc": _ensure_utc(row.ts_utc).isoformat(),
        "broker_mode": row.broker_mode,
        "account_id": row.account_id,
        "source": row.source,
        "action": row.action,
        "ticker": row.ticker,
        "side": row.side,
        "lots": int(row.lots) if row.lots is not None else None,
        "requested_price": _fmt_dec(row.requested_price),
        "reference_price": _fmt_dec(row.reference_price),
        "filled_price": _fmt_dec(row.filled_price),
        "slippage_bps": _fmt_dec(row.slippage_bps),
        "latency_ms": int(row.latency_ms) if row.latency_ms is not None else None,
        "status": row.status,
        "broker_order_id": row.broker_order_id,
        "error_code": row.error_code,
        "error_message": row.error_message,
        "idempotency_key": row.idempotency_key,
    }


def _parse_iso_datetime(raw: str | datetime | None) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return _ensure_utc(raw)
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    return _ensure_utc(datetime.fromisoformat(cleaned))


def _coerce_opt_decimal(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    if not value.is_finite():
        return None
    return value


class TransactionLogService:
    """Non-crashing, transactionally isolated execution ledger backed by SQLite."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        broadcast_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._broadcast_callback = broadcast_callback

    def set_broadcast_callback(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        self._broadcast_callback = callback

    def record_transaction(
        self,
        *,
        broker_mode: str,
        action: str,
        ticker: str,
        status: str,
        source: str = "manual",
        account_id: str | None = None,
        side: str | None = None,
        lots: int | None = None,
        requested_price: Decimal | None = None,
        reference_price: Decimal | None = None,
        filled_price: Decimal | None = None,
        slippage_bps: Decimal | None = None,
        latency_ms: int | None = None,
        broker_order_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        idempotency_key: str | None = None,
        ts_utc: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Persist a ledger row safely without ever raising into execution paths."""
        try:
            norm_source = normalize_tx_source(source)
            norm_action = action.strip().upper()
            if norm_action not in VALID_ACTIONS:
                norm_action = "RISK_BLOCK" if status.upper() == "BLOCKED_RISK" else norm_action[:32]
            norm_status = status.strip().upper()
            if norm_status not in VALID_STATUSES:
                norm_status = "ERROR"
            norm_side = side.strip().lower() if side else None
            if norm_side not in ("buy", "sell"):
                norm_side = None
            req_px = _coerce_opt_decimal(requested_price)
            ref_px = _coerce_opt_decimal(reference_price)
            fill_px = _coerce_opt_decimal(filled_price)
            eff_slip = _coerce_opt_decimal(slippage_bps)
            if eff_slip is None and ref_px is not None and fill_px is not None:
                eff_slip = compute_slippage_bps(norm_side, ref_px, fill_px)
            safe_error = (
                redact_secrets(str(error_message)).strip()[:1000]
                if error_message is not None and str(error_message).strip()
                else None
            )
            safe_code = (
                redact_secrets(str(error_code)).strip()[:64]
                if error_code is not None and str(error_code).strip()
                else None
            )
            safe_latency = max(0, int(latency_ms)) if latency_ms is not None else None
            record = BrokerTransactionRecord(
                tx_id=f"tx-{uuid.uuid4().hex[:16]}",
                ts_utc=_ensure_utc(ts_utc) if ts_utc is not None else utc_now(),
                broker_mode=str(broker_mode).strip() or "paper",
                account_id=str(account_id).strip()[:128] if account_id else None,
                source=norm_source,
                action=norm_action,
                ticker=(ticker or "—").strip().upper().lstrip("@")[:32] or "—",
                side=norm_side,
                lots=int(lots) if lots is not None else None,
                requested_price=req_px,
                reference_price=ref_px,
                filled_price=fill_px,
                slippage_bps=eff_slip,
                latency_ms=safe_latency,
                status=norm_status,
                broker_order_id=str(broker_order_id).strip()[:128] if broker_order_id else None,
                error_code=safe_code,
                error_message=safe_error,
                idempotency_key=str(idempotency_key).strip()[:128] if idempotency_key else None,
            )
            with self._session_factory() as session:
                session.add(record)
                session.commit()
                session.refresh(record)
                payload = _record_to_dict(record)
            self._emit(payload)
            return payload
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Transaction ledger write skipped (non-fatal): %s",
                redact_secrets(str(exc)),
            )
            return None

    def update_transaction_fill(
        self,
        broker_order_id: str,
        filled_price: Decimal,
        *,
        status: str = "FILLED",
    ) -> dict[str, Any] | None:
        """Update the latest ledger row for ``broker_order_id`` with fill price & slippage."""
        order_id = (broker_order_id or "").strip()
        if (
            not order_id
            or filled_price is None
            or not filled_price.is_finite()
            or filled_price <= ZERO
        ):
            return None
        try:
            norm_status = status.strip().upper()
            if norm_status not in VALID_STATUSES:
                norm_status = "FILLED"
            with self._session_factory() as session:
                row = (
                    session.execute(
                        select(BrokerTransactionRecord)
                        .where(BrokerTransactionRecord.broker_order_id == order_id)
                        .order_by(
                            BrokerTransactionRecord.ts_utc.desc(),
                            BrokerTransactionRecord.tx_id.desc(),
                        )
                        .limit(1)
                    )
                    .scalars()
                    .first()
                )
                if row is None:
                    return None
                row.filled_price = filled_price
                row.status = norm_status
                row.slippage_bps = compute_slippage_bps(row.side, row.reference_price, filled_price)
                session.commit()
                session.refresh(row)
                payload = _record_to_dict(row)
            self._emit(payload)
            return payload
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Transaction ledger fill update skipped (non-fatal): %s",
                redact_secrets(str(exc)),
            )
            return None

    def _emit(self, payload: dict[str, Any]) -> None:
        cb = self._broadcast_callback
        if cb is None:
            return
        try:
            cb(payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Transaction ledger broadcast skipped: %s", redact_secrets(str(exc)))

    def _build_filters(
        self,
        *,
        ticker: str | None = None,
        status: str | None = None,
        action: str | None = None,
        source: str | None = None,
        broker_mode: str | None = None,
        only_errors: bool = False,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
    ) -> list[Any]:
        clauses: list[Any] = []
        if ticker and ticker.strip():
            clauses.append(BrokerTransactionRecord.ticker == ticker.strip().upper().lstrip("@"))
        if status and status.strip():
            raw_statuses = [s.strip().upper() for s in status.split(",") if s.strip()]
            if len(raw_statuses) == 1:
                clauses.append(BrokerTransactionRecord.status == raw_statuses[0])
            elif raw_statuses:
                clauses.append(BrokerTransactionRecord.status.in_(raw_statuses))
        if action and action.strip():
            raw_actions = [a.strip().upper() for a in action.split(",") if a.strip()]
            if len(raw_actions) == 1:
                clauses.append(BrokerTransactionRecord.action == raw_actions[0])
            elif raw_actions:
                clauses.append(BrokerTransactionRecord.action.in_(raw_actions))
        if source and source.strip():
            clauses.append(BrokerTransactionRecord.source == source.strip().lower())
        if broker_mode and broker_mode.strip():
            clauses.append(BrokerTransactionRecord.broker_mode == broker_mode.strip())
        if only_errors:
            clauses.append(BrokerTransactionRecord.status.in_(_ERROR_STATUSES))
        since_dt = _parse_iso_datetime(since)
        if since_dt is not None:
            clauses.append(BrokerTransactionRecord.ts_utc >= since_dt)
        until_dt = _parse_iso_datetime(until)
        if until_dt is not None:
            clauses.append(BrokerTransactionRecord.ts_utc <= until_dt)
        return clauses

    def list_transactions(
        self,
        *,
        ticker: str | None = None,
        status: str | None = None,
        action: str | None = None,
        source: str | None = None,
        broker_mode: str | None = None,
        only_errors: bool = False,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return paginated ledger rows plus pure-``Decimal`` summary aggregates."""
        clamped_limit = min(max(int(limit), 1), 200)
        clamped_offset = max(int(offset), 0)
        clauses = self._build_filters(
            ticker=ticker,
            status=status,
            action=action,
            source=source,
            broker_mode=broker_mode,
            only_errors=only_errors,
            since=since,
            until=until,
        )
        with self._session_factory() as session:
            count_stmt = select(func.count(BrokerTransactionRecord.tx_id))
            summary_stmt = select(
                BrokerTransactionRecord.status,
                BrokerTransactionRecord.latency_ms,
                BrokerTransactionRecord.slippage_bps,
            )
            page_stmt = select(BrokerTransactionRecord)
            if clauses:
                count_stmt = count_stmt.where(*clauses)
                summary_stmt = summary_stmt.where(*clauses)
                page_stmt = page_stmt.where(*clauses)

            total_count = int(session.execute(count_stmt).scalar() or 0)
            summary_rows = session.execute(summary_stmt).all()
            page_rows = (
                session.execute(
                    page_stmt.order_by(
                        BrokerTransactionRecord.ts_utc.desc(),
                        BrokerTransactionRecord.tx_id.desc(),
                    )
                    .offset(clamped_offset)
                    .limit(clamped_limit)
                )
                .scalars()
                .all()
            )

        accepted_or_filled = 0
        rejected_or_blocked = 0
        latencies: list[Decimal] = []
        slippages: list[Decimal] = []
        for row_status, row_lat, row_slip in summary_rows:
            if row_status in _OK_STATUSES:
                accepted_or_filled += 1
            elif row_status in _ERROR_STATUSES:
                rejected_or_blocked += 1
            if row_lat is not None:
                latencies.append(Decimal(int(row_lat)))
            if row_slip is not None:
                slippages.append(row_slip)

        avg_latency = q2(sum(latencies, ZERO) / Decimal(len(latencies))) if latencies else None
        median_slip = _decimal_median(slippages)

        return {
            "items": [_record_to_dict(r) for r in page_rows],
            "total_count": total_count,
            "summary": {
                "total": total_count,
                "accepted_or_filled": accepted_or_filled,
                "rejected_or_blocked": rejected_or_blocked,
                "avg_latency_ms": _fmt_dec(avg_latency),
                "median_slippage_bps": _fmt_dec(median_slip),
            },
        }

    def export_csv(
        self,
        *,
        ticker: str | None = None,
        status: str | None = None,
        action: str | None = None,
        source: str | None = None,
        broker_mode: str | None = None,
        only_errors: bool = False,
        since: str | datetime | None = None,
        until: str | datetime | None = None,
        limit: int = 10_000,
    ) -> tuple[bytes, str, str]:
        """Export filtered ledger rows as UTF-8 BOM, ``;``-delimited, formula-safe CSV."""
        clamped_limit = min(max(int(limit), 1), 50_000)
        clauses = self._build_filters(
            ticker=ticker,
            status=status,
            action=action,
            source=source,
            broker_mode=broker_mode,
            only_errors=only_errors,
            since=since,
            until=until,
        )
        with self._session_factory() as session:
            stmt = select(BrokerTransactionRecord)
            if clauses:
                stmt = stmt.where(*clauses)
            rows = (
                session.execute(
                    stmt.order_by(
                        BrokerTransactionRecord.ts_utc.desc(),
                        BrokerTransactionRecord.tx_id.desc(),
                    ).limit(clamped_limit)
                )
                .scalars()
                .all()
            )

        columns = [
            "tx_id",
            "ts_utc",
            "broker_mode",
            "account_id",
            "source",
            "action",
            "ticker",
            "side",
            "lots",
            "requested_price",
            "reference_price",
            "filled_price",
            "slippage_bps",
            "latency_ms",
            "status",
            "broker_order_id",
            "error_code",
            "error_message",
            "idempotency_key",
        ]
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(columns)
        for row in rows:
            data = _record_to_dict(row)
            if data["error_message"]:
                data["error_message"] = redact_secrets(str(data["error_message"]))
            writer.writerow([_safe_csv_cell(data.get(col)) for col in columns])

        date_stamp = utc_now().astimezone(MSK_TZ).strftime("%Y-%m-%d")
        filename = f"tradecursor-transactions-{date_stamp}.csv"
        payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return payload, "text/csv; charset=utf-8", filename
