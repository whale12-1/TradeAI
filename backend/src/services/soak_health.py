"""Read-only local telemetry; polling must not depend on broker connectivity."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import monotonic_ns
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from src.core.moex_schedule import moex_session
from src.db.bot_store import BotStateRecord
from src.db.quik_store import ConditionalOrderRecord
from src.db.sqlite import (
    BrokerTransactionRecord,
    NotificationInboxRecord,
    OtoLinkedOrderRecord,
    PaperActiveOrder,
)
from src.services.market_hub import MarketHub
from src.services.reconciliation import ReconciliationService


def _rss_mb() -> str | None:
    try:
        import psutil

        return str(Decimal(psutil.Process().memory_info().rss) / Decimal(1024**2))
    except Exception:  # noqa: BLE001 - optional telemetry, never substitute heap size for RSS
        return None


class SoakHealthService:
    def __init__(
        self,
        hub: MarketHub,
        reconciliation: ReconciliationService,
        sessions: sessionmaker[Session],
        *,
        allow_live_trading: bool,
    ) -> None:
        self.hub = hub
        self.reconciliation = reconciliation
        self.sessions = sessions
        self.allow_live_trading = allow_live_trading
        self.started = monotonic_ns()

    def snapshot(self) -> dict[str, Any]:
        now = datetime.now(UTC)
        mode = self.hub.active_mode.value
        transport = self.hub.get_transport_status()
        portfolio, open_orders, clients = self.hub.soak_observations()
        rec = self.reconciliation.get_status()
        checked = rec["last_reconciled_at"] if rec["broker_mode"] == mode else None
        kinds = [row["kind"] for row in rec["discrepancies"]] if checked else []
        with self.sessions() as session:

            def count(model: type[Any], *filters: Any) -> int:
                return int(
                    session.scalar(select(func.count()).select_from(model).where(*filters)) or 0
                )

            if mode == "paper":
                open_orders = count(PaperActiveOrder, PaperActiveOrder.status == "ACTIVE")
            counts = {
                "open_orders": open_orders,
                "conditional_stops": count(
                    ConditionalOrderRecord,
                    ConditionalOrderRecord.broker_mode == mode,
                    ConditionalOrderRecord.status == "ACTIVE",
                ),
                "armed_oto_orders": count(
                    OtoLinkedOrderRecord,
                    OtoLinkedOrderRecord.broker_mode == mode,
                    OtoLinkedOrderRecord.status.in_(("ARMED_WAITING_FILL", "PARTIAL_PROTECTED")),
                ),
                "active_bots": count(BotStateRecord, BotStateRecord.mode.in_(("SHADOW", "PAPER"))),
                "killed_bots": count(BotStateRecord, BotStateRecord.mode == "KILLED"),
                "unread_notifications": count(
                    NotificationInboxRecord, ~NotificationInboxRecord.is_read
                ),
                "unread_p0_notifications": count(
                    NotificationInboxRecord,
                    ~NotificationInboxRecord.is_read,
                    NotificationInboxRecord.priority == "P0",
                ),
            }
            errors = count(
                BrokerTransactionRecord,
                BrokerTransactionRecord.ts_utc >= now - timedelta(minutes=5),
                BrokerTransactionRecord.ts_utc <= now,
                BrokerTransactionRecord.status.in_(("REJECTED", "ERROR")),
            )

        return {
            "ts_utc": now.isoformat(),
            "uptime_sec": (monotonic_ns() - self.started) // 1_000_000_000,
            "broker_mode": mode,
            "live_trading_enabled": mode == "tinvest_live" or self.allow_live_trading,
            "kill_switch_active": self.hub.is_trading_halted(),
            "moex_session": moex_session(now),
            "process_rss_mb": _rss_mb(),
            "transport": {
                "mode": transport["transport_mode"],
                "market_stream_connected": transport["market_stream_connected"],
                "orders_stream_connected": transport["orders_stream_connected"],
                "ws_clients_count": clients,
            },
            "execution_counts": counts,
            "reconciliation": {
                "last_checked_utc": checked,
                "orphan_orders_count": kinds.count("ORPHAN_BROKER_ORDER") if checked else None,
                "position_drift_count": kinds.count("POSITION_DRIFT") if checked else None,
                "status": rec["status"] if checked else "UNCHECKED",
            },
            "equity_rub": format(portfolio.total_equity_rub, "f") if portfolio else None,
            "cash_rub": format(portfolio.cash_rub, "f") if portfolio else None,
            "recent_errors_5m": errors,
        }
