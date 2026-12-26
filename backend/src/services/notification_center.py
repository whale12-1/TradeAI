"""Stage 30B unified actionable Notification Center inbox, routing, and DND preferences."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.db.sqlite import NotificationInboxRecord, NotificationPreferencesRecord, utc_now
from src.news.sources import strip_html

logger = logging.getLogger(__name__)

InboxCategory = Literal["execution", "bots", "alerts", "news", "system"]
InboxPriority = Literal["P0", "P1", "P2"]

ALL_INBOX_CATEGORIES: tuple[InboxCategory, ...] = (
    "execution",
    "bots",
    "alerts",
    "news",
    "system",
)
VALID_INBOX_PRIORITIES: frozenset[str] = frozenset({"P0", "P1", "P2"})
_PRIORITY_RANK: dict[str, int] = {"P0": 3, "P1": 2, "P2": 1}

DEFAULT_CATEGORY_PREFS: dict[str, dict[str, Any]] = {
    "execution": {"in_app": True, "toast": True, "telegram": True, "min_priority": "P2"},
    "bots": {"in_app": True, "toast": True, "telegram": True, "min_priority": "P2"},
    "alerts": {"in_app": True, "toast": True, "telegram": False, "min_priority": "P2"},
    "news": {"in_app": True, "toast": False, "telegram": False, "min_priority": "P1"},
    "system": {"in_app": True, "toast": False, "telegram": False, "min_priority": "P1"},
}

_VERIFIED_NEWS_STATUSES: frozenset[str] = frozenset({"OFFICIAL", "CORROBORATED"})
_NEWS_GLOBAL_MIN_IMPACT = Decimal("65")
_NEWS_MY_TICKER_MIN_IMPACT = Decimal("45")
_NEWS_P0_MIN_IMPACT = Decimal("80")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _clean_text(raw: str | None, max_len: int) -> str:
    if not raw:
        return ""
    return redact_secrets(strip_html(str(raw))).strip()[:max_len]


def _normalize_category_prefs(raw: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    normalized: dict[str, dict[str, Any]] = {
        cat: dict(DEFAULT_CATEGORY_PREFS[cat]) for cat in ALL_INBOX_CATEGORIES
    }
    if not isinstance(raw, Mapping):
        return normalized
    for cat in ALL_INBOX_CATEGORIES:
        entry = raw.get(cat)
        if not isinstance(entry, Mapping):
            continue
        base = normalized[cat]
        if "in_app" in entry:
            base["in_app"] = bool(entry["in_app"])
        if "toast" in entry:
            base["toast"] = bool(entry["toast"])
        if "telegram" in entry:
            base["telegram"] = bool(entry["telegram"])
        min_p = str(entry.get("min_priority") or base["min_priority"]).upper().strip()
        if min_p in VALID_INBOX_PRIORITIES:
            base["min_priority"] = min_p
    return normalized


def _row_to_dict(row: NotificationInboxRecord) -> dict[str, Any]:
    try:
        target = json.loads(row.action_target_json or "{}")
    except json.JSONDecodeError:
        target = {}
    if not isinstance(target, dict):
        target = {}
    return {
        "notif_id": row.notif_id,
        "ts_utc": _ensure_utc(row.ts_utc).isoformat(),
        "category": row.category,
        "priority": row.priority,
        "title": row.title,
        "body": row.body,
        "ticker": row.ticker,
        "source_label": row.source_label,
        "verification_status": row.verification_status,
        "action_target": target,
        "is_read": bool(row.is_read),
    }


class NotificationCenterService:
    """Persistent unified inbox across execution, bots, alerts, verified news, and system."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        market_hub: Any | None = None,
        legacy_notifications: Any | None = None,
        my_tickers_provider: Callable[[], set[str]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._market_hub = market_hub
        self._legacy_notifications = legacy_notifications
        self._my_tickers_provider = my_tickers_provider
        self._clock = clock or utc_now
        self._ensure_prefs_row()

    def _ensure_prefs_row(self) -> None:
        with self._session_factory() as session:
            if session.get(NotificationPreferencesRecord, 1) is None:
                session.add(
                    NotificationPreferencesRecord(
                        id=1,
                        dnd_enabled=False,
                        categories_json=json.dumps(DEFAULT_CATEGORY_PREFS, ensure_ascii=False),
                        updated_at=_ensure_utc(self._clock()),
                    )
                )
                session.commit()

    def get_preferences(self) -> dict[str, Any]:
        """Return persisted DND and per-category routing preferences."""
        self._ensure_prefs_row()
        with self._session_factory() as session:
            row = session.get(NotificationPreferencesRecord, 1)
            if row is None:
                return {
                    "dnd_enabled": False,
                    "categories": _normalize_category_prefs(None),
                }
            try:
                raw_cats = json.loads(row.categories_json or "{}")
            except json.JSONDecodeError:
                raw_cats = {}
            return {
                "dnd_enabled": bool(row.dnd_enabled),
                "categories": _normalize_category_prefs(raw_cats),
                "updated_at": _ensure_utc(row.updated_at).isoformat(),
            }

    def update_preferences(
        self,
        *,
        dnd_enabled: bool | None = None,
        categories: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update DND and/or per-category notification routing preferences."""
        self._ensure_prefs_row()
        with self._session_factory() as session:
            row = session.get(NotificationPreferencesRecord, 1)
            if row is None:
                row = NotificationPreferencesRecord(id=1)
                session.add(row)
            if dnd_enabled is not None:
                row.dnd_enabled = bool(dnd_enabled)
            try:
                current = json.loads(row.categories_json or "{}")
            except json.JSONDecodeError:
                current = {}
            merged_raw = dict(current) if isinstance(current, dict) else {}
            if isinstance(categories, Mapping):
                for cat, entry in categories.items():
                    if cat in ALL_INBOX_CATEGORIES and isinstance(entry, Mapping):
                        existing_cat = merged_raw.get(cat, {})
                        merged_raw[cat] = {
                            **(existing_cat if isinstance(existing_cat, dict) else {}),
                            **dict(entry),
                        }
            row.categories_json = json.dumps(
                _normalize_category_prefs(merged_raw), ensure_ascii=False
            )
            row.updated_at = _ensure_utc(self._clock())
            session.commit()
        return self.get_preferences()

    def _get_unread_summary(self, session: Session) -> tuple[int, dict[str, int]]:
        rows = session.execute(
            select(NotificationInboxRecord.category, func.count(NotificationInboxRecord.notif_id))
            .where(NotificationInboxRecord.is_read.is_(False))
            .group_by(NotificationInboxRecord.category)
        ).all()
        by_cat: dict[str, int] = {cat: 0 for cat in ALL_INBOX_CATEGORIES}
        total = 0
        for cat, cnt in rows:
            val = int(cnt or 0)
            if cat in by_cat:
                by_cat[cat] = val
            total += val
        return total, by_cat

    def publish(
        self,
        *,
        category: InboxCategory,
        priority: InboxPriority,
        title: str,
        body: str,
        ticker: str | None = None,
        source_label: str = "",
        verification_status: str | None = None,
        action_target: Mapping[str, Any] | None = None,
        dedup_key: str | None = None,
        cooldown_sec: int = 60,
        ts_utc: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Persist, deduplicate, broadcast, and optionally route a unified inbox notification."""
        if category not in ALL_INBOX_CATEGORIES:
            raise ValueError(f"Unsupported notification category: {category}")
        if priority not in VALID_INBOX_PRIORITIES:
            raise ValueError(f"Unsupported notification priority: {priority}")

        # HARD INVARIANT: rumor/unverified news MUST NEVER enter the inbox.
        if category == "news" and verification_status not in _VERIFIED_NEWS_STATUSES:
            return None

        prefs = self.get_preferences()
        cat_pref = prefs["categories"].get(category, DEFAULT_CATEGORY_PREFS[category])
        if not cat_pref.get("in_app", True):
            return None

        now = _ensure_utc(ts_utc or self._clock())
        clean_title = _clean_text(title, 240)
        if not clean_title:
            return None
        clean_body = _clean_text(body, 1000)
        clean_ticker = ticker.strip().upper()[:32] if ticker and ticker.strip() else None
        clean_source = _clean_text(source_label, 120)
        clean_dedup = dedup_key.strip()[:160] if dedup_key and dedup_key.strip() else None
        target_dict = dict(action_target or {})
        if clean_ticker and "ticker" not in target_dict:
            target_dict["ticker"] = clean_ticker

        with self._session_factory() as session:
            if clean_dedup:
                q = select(NotificationInboxRecord.notif_id).where(
                    NotificationInboxRecord.dedup_key == clean_dedup
                )
                if cooldown_sec > 0:
                    q = q.where(
                        NotificationInboxRecord.ts_utc >= now - timedelta(seconds=int(cooldown_sec))
                    )
                if session.execute(q.limit(1)).first() is not None:
                    return None

            row = NotificationInboxRecord(
                notif_id=f"inb-{uuid.uuid4().hex[:16]}",
                ts_utc=now,
                category=category,
                priority=priority,
                title=clean_title,
                body=clean_body,
                ticker=clean_ticker,
                source_label=clean_source,
                verification_status=verification_status,
                action_target_json=json.dumps(target_dict, ensure_ascii=False),
                is_read=False,
                dedup_key=clean_dedup,
            )
            session.add(row)
            session.commit()
            payload = _row_to_dict(row)

        dnd = bool(prefs.get("dnd_enabled", False))
        min_prio = str(cat_pref.get("min_priority", "P2"))
        meets_prio = _PRIORITY_RANK[priority] >= _PRIORITY_RANK.get(min_prio, 1)
        suppress_toast = dnd or (not bool(cat_pref.get("toast", False))) or (not meets_prio)
        payload["suppress_toast"] = suppress_toast

        # Real-time WebSocket push (never fails trading flow)
        if self._market_hub is not None:
            pusher = getattr(self._market_hub, "push_notification_inbox_event", None)
            if callable(pusher):
                try:
                    pusher(payload)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("WS inbox push skipped: %s", type(exc).__name__)

        # Forward to external Telegram/webhook queue only when DND is OFF & prefs allow
        if (
            not dnd
            and meets_prio
            and bool(cat_pref.get("telegram", False))
            and self._legacy_notifications is not None
        ):
            self._forward_external_safe(payload)

        return payload

    def _forward_external_safe(self, payload: dict[str, Any]) -> None:
        emit_fn = getattr(self._legacy_notifications, "emit", None)
        if not callable(emit_fn):
            return
        cat_map = {
            "execution": "EXECUTION",
            "bots": "DRIFT_GUARD",
            "alerts": "MARKET_ALERT",
            "news": "MARKET_ALERT",
            "system": "SYSTEM",
        }
        sev_map = {"P0": "CRITICAL", "P1": "WARN", "P2": "INFO"}
        try:
            emit_fn(
                event_type=f"INBOX_{str(payload['category']).upper()}",
                severity=sev_map.get(str(payload["priority"]), "INFO"),
                category=cat_map.get(str(payload["category"]), "SYSTEM"),
                title=str(payload["title"]),
                message=str(payload["body"]),
                ticker=payload.get("ticker"),
                payload={"notif_id": payload["notif_id"], "via_center": True},
                dedup_key=f"center-ext:{payload['notif_id']}",
                cooldown_sec=0,
                enqueue_delivery=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("External notification forward skipped: %s", redact_secrets(str(exc)))

    def publish_verified_news(self, story: Mapping[str, Any]) -> dict[str, Any] | None:
        """Route strictly OFFICIAL / CORROBORATED high-impact stories into the inbox."""
        ver = str(story.get("verification_status") or "").upper()
        if ver not in _VERIFIED_NEWS_STATUSES:
            return None
        try:
            impact = Decimal(str(story.get("impact_score") or "0"))
        except Exception:  # noqa: BLE001
            return None

        tickers = [str(t).upper() for t in (story.get("tickers") or []) if str(t).strip()]
        my_tickers: set[str] = set()
        if self._my_tickers_provider is not None:
            try:
                my_tickers = {t.upper() for t in self._my_tickers_provider() if t}
            except Exception:  # noqa: BLE001
                my_tickers = set()
        is_mine = bool(my_tickers and (set(tickers) & my_tickers))
        threshold = _NEWS_MY_TICKER_MIN_IMPACT if is_mine else _NEWS_GLOBAL_MIN_IMPACT
        if impact < threshold:
            return None

        priority: InboxPriority = "P0" if impact >= _NEWS_P0_MIN_IMPACT else "P1"
        story_id = str(story.get("story_id") or "")
        primary_ticker = next((t for t in tickers if t != "MACRO"), None)
        return self.publish(
            category="news",
            priority=priority,
            title=str(story.get("canonical_title") or "Важная новость"),
            body=str(story.get("sanitized_summary") or f"Влияние: {impact}"),
            ticker=primary_ticker,
            source_label=str(story.get("primary_source_name") or "News Intel"),
            verification_status=ver,
            action_target={
                "workspace_tab": "ws_trading",
                "widget_type": "news",
                "ticker": primary_ticker,
                "entity_id": story_id,
            },
            dedup_key=f"news-story:{story_id}",
            cooldown_sec=3600,
        )

    def bridge_transaction_event(self, tx_payload: Mapping[str, Any]) -> dict[str, Any] | None:
        """Route broker rejections, RiskEngine blocks, OTO triggers, and flatten events."""
        status = str(tx_payload.get("status") or "").upper()
        action = str(tx_payload.get("action") or "").upper()
        ticker = str(tx_payload.get("ticker") or "").upper() or None
        err = str(tx_payload.get("error_message") or tx_payload.get("error_code") or "")

        if status in ("REJECTED", "ERROR"):
            prio: InboxPriority = "P0"
            title = f"Отказ брокера: {ticker or action}"
            body = err or f"Операция {action} отклонена ({status})."
        elif status == "BLOCKED_RISK" or action == "RISK_BLOCK":
            prio = "P1"
            title = f"Блокировка RiskEngine: {ticker or action}"
            body = err or "Заявка отклонена лимитами риска."
        elif action == "OTO_TRIGGER":
            prio = "P1"
            title = f"OTO сработал: {ticker or ''}".strip()
            body = "Выставлены защитные брокерские стоп-заявки по исполнению входа."
        elif action == "FLATTEN":
            prio = "P0" if status in ("REJECTED", "ERROR") else "P1"
            title = f"Экстренное закрытие (Flatten): {ticker or 'Портфель'}"
            body = err or f"Статус: {status}."
        else:
            return None

        tx_id = str(tx_payload.get("tx_id") or "")
        return self.publish(
            category="execution",
            priority=prio,
            title=title,
            body=body,
            ticker=ticker,
            source_label="Execution",
            action_target={
                "workspace_tab": "ws_trading",
                "widget_type": "orders_stops",
                "ticker": ticker,
                "entity_id": tx_id or None,
            },
            dedup_key=f"tx:{tx_id}" if tx_id else f"tx:{action}:{ticker}:{status}",
            cooldown_sec=30 if not tx_id else 0,
        )

    def bridge_alert_event(self, alert_payload: Mapping[str, Any]) -> dict[str, Any] | None:
        """Route triggered price / indicator / IV Radar alerts."""
        ticker = str(alert_payload.get("ticker") or "").upper() or None
        rule_type = str(alert_payload.get("rule_type") or "alert")
        alert_id = str(alert_payload.get("id") or alert_payload.get("alert_id") or "")
        prio: InboxPriority = "P1" if rule_type == "iv_above" else "P2"
        return self.publish(
            category="alerts",
            priority=prio,
            title=f"Алерт сработал: {ticker or rule_type}",
            body=str(alert_payload.get("message") or f"Условие {rule_type} выполнено."),
            ticker=ticker,
            source_label="Alerts",
            action_target={
                "workspace_tab": "ws_trading",
                "widget_type": "chart",
                "ticker": ticker,
                "entity_id": alert_id or None,
            },
            dedup_key=f"alert-inb:{alert_id}" if alert_id else None,
            cooldown_sec=60,
        )

    def bridge_bot_event(
        self,
        *,
        bot_id: str,
        title: str,
        body: str,
        priority: InboxPriority = "P1",
        dedup_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Route Drift Guard pauses/freezes and forward-test drift warnings."""
        return self.publish(
            category="bots",
            priority=priority,
            title=title,
            body=body,
            source_label="Autopilot",
            action_target={
                "workspace_tab": "ws_autopilot",
                "widget_type": "autopilot",
                "entity_id": bot_id,
            },
            dedup_key=dedup_key or f"bot:{bot_id}:{title}",
            cooldown_sec=120,
        )

    def bridge_system_event(
        self,
        *,
        title: str,
        body: str,
        priority: InboxPriority = "P1",
        source_label: str = "System",
        dedup_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Route push stream disconnects, reconciliation drift, and source health errors."""
        return self.publish(
            category="system",
            priority=priority,
            title=title,
            body=body,
            source_label=source_label,
            action_target={"workspace_tab": "ws_trading"},
            dedup_key=dedup_key,
            cooldown_sec=180,
        )

    def list_inbox(
        self,
        *,
        category: str | None = None,
        priority: str | None = None,
        unread_only: bool = False,
        only_my_tickers: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List persistent inbox notifications with unread counters by category."""
        norm_cat = category.strip().lower() if category and category.strip() else None
        if norm_cat == "all":
            norm_cat = None
        norm_prio = priority.strip().upper() if priority and priority.strip() else None
        if norm_prio == "ALL":
            norm_prio = None

        my_tickers: set[str] = set()
        if only_my_tickers and self._my_tickers_provider is not None:
            try:
                my_tickers = {t.upper() for t in self._my_tickers_provider() if t}
            except Exception:  # noqa: BLE001
                my_tickers = set()

        safe_limit = max(1, min(int(limit), 200))
        safe_offset = max(0, int(offset))

        with self._session_factory() as session:
            unread_count, unread_by_category = self._get_unread_summary(session)
            stmt = select(NotificationInboxRecord).order_by(
                desc(NotificationInboxRecord.ts_utc),
                desc(NotificationInboxRecord.notif_id),
            )
            if norm_cat:
                stmt = stmt.where(NotificationInboxRecord.category == norm_cat)
            if norm_prio:
                stmt = stmt.where(NotificationInboxRecord.priority == norm_prio)
            if unread_only:
                stmt = stmt.where(NotificationInboxRecord.is_read.is_(False))
            rows = list(session.execute(stmt).scalars().all())

        if only_my_tickers:
            rows = [r for r in rows if r.ticker and my_tickers and r.ticker.upper() in my_tickers]

        total_count = len(rows)
        page_rows = rows[safe_offset : safe_offset + safe_limit]
        return {
            "items": [_row_to_dict(r) for r in page_rows],
            "total_count": total_count,
            "unread_count": unread_count,
            "unread_by_category": unread_by_category,
        }

    def mark_read(
        self,
        *,
        ids: list[str] | None = None,
        mark_all: bool = False,
        category: str | None = None,
    ) -> dict[str, Any]:
        """Mark individual, category-scoped, or all unread notifications as read."""
        norm_cat = category.strip().lower() if category and category.strip() else None
        if norm_cat == "all":
            norm_cat = None

        with self._session_factory() as session:
            if mark_all:
                stmt = (
                    update(NotificationInboxRecord)
                    .where(NotificationInboxRecord.is_read.is_(False))
                    .values(is_read=True)
                )
                if norm_cat:
                    stmt = stmt.where(NotificationInboxRecord.category == norm_cat)
                res = session.execute(stmt)
                updated = int(getattr(res, "rowcount", 0) or 0)
            elif ids:
                clean_ids = [str(i).strip() for i in ids if str(i).strip()]
                if clean_ids:
                    res = session.execute(
                        update(NotificationInboxRecord)
                        .where(
                            NotificationInboxRecord.notif_id.in_(clean_ids),
                            NotificationInboxRecord.is_read.is_(False),
                        )
                        .values(is_read=True)
                    )
                    updated = int(getattr(res, "rowcount", 0) or 0)
                else:
                    updated = 0
            elif norm_cat:
                res = session.execute(
                    update(NotificationInboxRecord)
                    .where(
                        NotificationInboxRecord.category == norm_cat,
                        NotificationInboxRecord.is_read.is_(False),
                    )
                    .values(is_read=True)
                )
                updated = int(getattr(res, "rowcount", 0) or 0)
            else:
                updated = 0
            session.commit()
            unread_count, unread_by_category = self._get_unread_summary(session)

        return {
            "updated": updated,
            "unread_count": unread_count,
            "unread_by_category": unread_by_category,
        }
