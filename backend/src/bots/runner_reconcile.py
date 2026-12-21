"""Boot reconciliation and live-mode PAPER->SHADOW demotion helpers for BotRunnerService.

Extracted from :mod:`src.bots.runner` in Stage 18A.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select

from src.db.bot_store import BotConfigRecord, BotDriftEventRecord, BotStateRecord
from src.db.sqlite import utc_now

logger = logging.getLogger(__name__)


async def reconcile_positions_on_boot(self: Any) -> dict[str, Any]:
    """Reconcile SQLite ``open_position_json`` and ``broker_stop_order_id`` on boot.

    Never re-submits orders. Clears phantom positions closed while offline and
    logs a ``BOOT_RECONCILE_CLOSED`` drift event for operator visibility.
    """
    broker = self._get_broker_adapter()
    if broker is None:
        self._last_reconcile_status = "SKIPPED_NO_BROKER"
        return {"status": self._last_reconcile_status, "cleared": 0}
    try:
        portfolio = await broker.get_portfolio()
        open_pos_by_ticker = {
            str(p.ticker).upper(): p for p in getattr(portfolio, "positions", []) if p.lots > 0
        }
        active_stop_ids: set[str] = set()
        get_stops = getattr(broker, "get_stop_orders", None)
        if callable(get_stops):
            stops = await get_stops()
            active_stop_ids = {
                str(s.stop_order_id) for s in stops if getattr(s, "stop_order_id", None)
            }
    except Exception as exc:  # noqa: BLE001
        self._last_reconcile_status = "ERROR"
        logger.warning("BotRunner boot reconciliation failed: %s", exc)
        return {"status": "ERROR", "error": str(exc), "cleared": 0}

    now = utc_now()
    cleared = 0
    stops_cleared = 0
    with self._session_factory() as session:
        cfgs = session.execute(select(BotConfigRecord)).scalars().all()
        for cfg in cfgs:
            changed = False
            pos_data: dict[str, Any] | None = None
            if cfg.open_position_json:
                try:
                    loaded = json.loads(cfg.open_position_json)
                    if isinstance(loaded, dict):
                        pos_data = loaded
                except ValueError:
                    pos_data = None
            if pos_data is not None and pos_data.get("status") != "PENDING_LIMIT":
                ticker = str(pos_data.get("ticker") or "").upper()
                if ticker and ticker not in open_pos_by_ticker:
                    cfg.open_position_json = None
                    cfg.broker_stop_order_id = None
                    cfg.updated_at = now
                    changed = True
                    cleared += 1
                    self._log_drift_event(
                        session,
                        bot_id=cfg.bot_id,
                        event_type="BOOT_RECONCILE_CLOSED",
                        severity="INFO",
                        action="CLEARED_STALE_POSITION",
                        previous_mode=None,
                        new_mode=None,
                        reason_ru=(
                            f"Boot reconciliation: позиция {ticker} отсутствует у брокера "
                            "(закрыта по стопу/вручную во время простоя) — состояние очищено."
                        ),
                        metrics={"ticker": ticker},
                        now=now,
                    )
            if (
                cfg.broker_stop_order_id
                and not changed
                and cfg.broker_stop_order_id not in active_stop_ids
            ):
                stale_stop = cfg.broker_stop_order_id
                cfg.broker_stop_order_id = None
                if pos_data is not None:
                    pos_data["broker_stop_order_id"] = None
                    cfg.open_position_json = json.dumps(pos_data, ensure_ascii=False)
                cfg.updated_at = now
                stops_cleared += 1
                self._log_drift_event(
                    session,
                    bot_id=cfg.bot_id,
                    event_type="BOOT_RECONCILE_STOP_MISSING",
                    severity="WARN",
                    action="CLEARED_STALE_STOP",
                    previous_mode=None,
                    new_mode=None,
                    reason_ru=(
                        f"Boot reconciliation: серверный стоп {stale_stop} не найден у брокера."
                    ),
                    metrics={"broker_stop_order_id": stale_stop},
                    now=now,
                )
        session.commit()
    self._last_reconcile_status = "OK"
    return {"status": "OK", "cleared": cleared, "stops_cleared": stops_cleared}


def demote_paper_bots_for_live(self: Any, reason: str | None = None) -> int:
    """AI-to-Money Wall: force all PAPER bots to SHADOW when terminal enters tinvest_live."""
    self._ensure_seeded()
    now = utc_now()
    msg = (
        str(reason).strip()
        if reason
        else "AI-to-Money: автоматический перевод в SHADOW при входе в tinvest_live."
    )
    demoted = 0
    with self._session_factory() as session:
        rows = (
            session.execute(select(BotStateRecord).where(BotStateRecord.mode == "PAPER"))
            .scalars()
            .all()
        )
        for row in rows:
            row.mode = "SHADOW"
            row.note = msg
            row.updated_at = now
            session.add(
                BotDriftEventRecord(
                    bot_id=row.id,
                    event_type="AUTO_DEMOTE_LIVE_WALL",
                    severity="WARN",
                    action="DEMOTED",
                    previous_mode="PAPER",
                    new_mode="SHADOW",
                    reason_ru=msg,
                    metrics_json="{}",
                    created_at=now,
                )
            )
            demoted += 1
        if demoted > 0:
            session.commit()
    return demoted
