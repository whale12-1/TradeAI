from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from src.api.routers.notifications import create_notifications_router
from src.core.vault import InMemoryVault, vault_key_for_notification_secret
from src.db.bot_store import init_bot_db
from src.db.sqlite import (
    ModuleStateRecord,
    NotificationRecord,
    UserWorkspaceRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
    prune_telemetry_tables,
)
from src.services.market_hub import MarketHub
from src.services.notifications import NotificationService
from src.services.preferences import (
    CONFIG_MAX_BYTES,
    HOTKEY_DEFAULTS,
    ConfigBundleV1,
    ConfigImportRequest,
    PreferencesService,
    normalize_hotkey,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def push_notification(self, payload: dict[str, Any]) -> None:
        self.events.append(payload)


@pytest.fixture
def services(
    tmp_path: Path,
) -> Generator[
    tuple[NotificationService, PreferencesService, Any, InMemoryVault, _Hub], None, None
]:
    engine = create_sqlite_engine(tmp_path / "stage21c.sqlite3")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    vault = InMemoryVault()
    hub = _Hub()
    notifications = NotificationService(sf, vault, market_hub=hub, clock=lambda: NOW)
    preferences = PreferencesService(sf)
    try:
        yield notifications, preferences, sf, vault, hub
    finally:
        engine.dispose()


def test_notification_decimal_serialization_dedup_and_history(services: Any) -> None:
    notifications, _preferences, _sf, _vault, hub = services
    created = notifications.emit(
        event_type="ORDER_FILLED",
        severity="INFO",
        category="EXECUTION",
        title="Filled",
        message="safe",
        ticker="sber",
        payload={"price": Decimal("123.4500"), "nested": [Decimal("2.00")]},
        dedup_key="fill:one",
        cooldown_sec=0,
        enqueue_delivery=False,
    )
    assert created is not None
    assert created.payload == {"price": "123.4500", "nested": ["2.00"]}
    assert created.ticker == "SBER"
    assert hub.events[0]["type"] == "notification"
    assert (
        notifications.emit(
            event_type="ORDER_FILLED",
            severity="INFO",
            category="EXECUTION",
            title="duplicate",
            message="duplicate",
            dedup_key="fill:one",
            cooldown_sec=0,
            enqueue_delivery=False,
        )
        is None
    )
    with pytest.raises(TypeError, match="Decimal"):
        notifications.emit(
            event_type="BAD",
            severity="WARN",
            category="SYSTEM",
            title="bad",
            message="bad",
            payload={"price": 1.25},
            enqueue_delivery=False,
        )
    rows = notifications.list_notifications(unread_only=True)
    assert [row.id for row in rows] == [created.id]
    assert notifications.mark_read(created.id) is not None
    assert notifications.mark_all_read() == 0


def test_notification_queue_drops_oldest(services: Any) -> None:
    _notifications, _preferences, sf, vault, _hub = services
    service = NotificationService(sf, vault, clock=lambda: NOW, queue_maxsize=2)
    for index in range(3):
        service.emit(
            event_type="SYSTEM",
            severity="INFO",
            category="SYSTEM",
            title=str(index),
            message=str(index),
            enqueue_delivery=True,
        )
    assert service._queue.qsize() == 2  # noqa: SLF001
    assert service._queue.get_nowait().title == "1"  # noqa: SLF001


def test_notification_settings_keep_secrets_in_vault(services: Any) -> None:
    notifications, _preferences, sf, vault, _hub = services
    settings = notifications.get_settings().model_copy(
        update={
            "telegram_enabled": True,
            "telegram_chat_id": "12345",
            "webhook_enabled": True,
        }
    )
    view = notifications.update_settings(
        settings,
        telegram_token="bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        webhook_url="https://example.com/hook",
        webhook_secret="secret-value",
    )
    assert view.has_telegram_token and view.has_webhook_url and view.has_webhook_secret
    assert vault.get_token(vault_key_for_notification_secret("webhook_secret")) == "secret-value"
    with sf() as session:
        raw_rows = session.execute(select(NotificationRecord)).scalars().all()
        assert raw_rows == []
        database_text = " ".join(
            str(value) for row in session.execute(select(ModuleStateRecord)).all() for value in row
        )
    assert "secret-value" not in database_text


@pytest.mark.asyncio
async def test_webhook_ssrf_rejected_before_network(services: Any) -> None:
    notifications, _preferences, _sf, vault, _hub = services
    vault.set_token(vault_key_for_notification_secret("webhook_url"), "http://127.0.0.1/hook")
    result = await notifications.test_delivery(["webhook"])
    assert result[0].success is False
    assert "SSRF" in result[0].detail


def test_hotkeys_normalization_conflicts_and_persistence(services: Any) -> None:
    _notifications, preferences, _sf, _vault, _hub = services
    assert normalize_hotkey("shift+ctrl+KeyA") == "Ctrl+Shift+KeyA"
    updated = dict(HOTKEY_DEFAULTS)
    updated["orderTicket"] = "ctrl+KeyO"
    assert preferences.set_hotkeys(updated)["orderTicket"] == "Ctrl+KeyO"
    assert preferences.get_hotkeys()["orderTicket"] == "Ctrl+KeyO"
    conflict = dict(HOTKEY_DEFAULTS)
    conflict["flatten"] = conflict["orderTicket"]
    with pytest.raises(ValueError, match="unique"):
        preferences.set_hotkeys(conflict)


def test_config_export_dry_run_replace_and_forbidden_key(services: Any) -> None:
    notifications, preferences, sf, vault, _hub = services
    notifications.update_settings(
        notifications.get_settings().model_copy(update={"telegram_chat_id": "chat-1"}),
        telegram_token="bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    )
    with sf() as session:
        session.add(ModuleStateRecord(id="custom", enabled=False, retention_days=7))
        session.add(
            UserWorkspaceRecord(
                id="custom-ws",
                name="Custom",
                view_type="trading",
                layout_json='{"view_type":"trading"}',
            )
        )
        session.commit()
    bundle = preferences.export_config()
    raw = bundle.model_dump(mode="json")
    assert "telegram_token" not in str(raw)
    assert "has_telegram_token" not in str(raw)
    assert len(bundle.model_dump_json().encode()) <= CONFIG_MAX_BYTES

    reduced = bundle.model_copy(
        update={
            "modules": [item for item in bundle.modules if item.id != "custom"],
            "workspaces": [item for item in bundle.workspaces if item.id != "custom-ws"],
        }
    )
    dry_run = preferences.import_config(
        ConfigImportRequest(mode="replace", dry_run=True, bundle=reduced)
    )
    assert dry_run.changed["modules"]["delete"] >= 1
    with sf() as session:
        assert session.get(ModuleStateRecord, "custom") is not None
    applied = preferences.import_config(
        ConfigImportRequest(mode="replace", dry_run=False, bundle=reduced)
    )
    assert applied.dry_run is False
    with sf() as session:
        assert session.get(ModuleStateRecord, "custom") is None
        assert session.get(UserWorkspaceRecord, "custom-ws") is None
    assert vault.has_token(vault_key_for_notification_secret("telegram_token"))

    poisoned = raw | {"api_key": "must-not-import"}
    with pytest.raises(ValidationError):
        ConfigBundleV1.model_validate(poisoned)


def test_router_contracts_and_config_validation(services: Any) -> None:
    notifications, preferences, _sf, _vault, _hub = services
    app = FastAPI()
    app.include_router(create_notifications_router(notifications, preferences))
    client = TestClient(app)
    assert client.get("/api/v1/hotkeys").status_code == 200
    conflict = dict(HOTKEY_DEFAULTS)
    conflict["flatten"] = conflict["orderTicket"]
    assert client.put("/api/v1/hotkeys", json={"bindings": conflict}).status_code == 422
    export = client.get("/api/v1/config/export")
    assert export.status_code == 200
    payload = {"mode": "merge", "dry_run": True, "bundle": export.json()}
    preview = client.post("/api/v1/config/import", json=payload)
    assert preview.status_code == 200
    assert preview.json()["dry_run"] is True


def test_notification_retention_age_and_cap(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "retention.sqlite3")
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        for index in range(8):
            session.add(
                NotificationRecord(
                    id=f"n-{index}",
                    event_type="SYSTEM",
                    severity="INFO",
                    category="SYSTEM",
                    title=str(index),
                    message="m",
                    payload_json="{}",
                    created_at=NOW - timedelta(days=40 if index == 0 else index),
                )
            )
        session.commit()
    stats = prune_telemetry_tables(
        sf,
        now_utc=NOW,
        notification_days=30,
        notification_max_rows=3,
    )
    assert stats["notifications_deleted"] == 5
    with sf() as session:
        remaining = (
            session.execute(
                select(NotificationRecord).order_by(NotificationRecord.created_at.desc())
            )
            .scalars()
            .all()
        )
    assert len(remaining) == 3
    engine.dispose()


def test_market_hub_notification_ring_is_per_client() -> None:
    hub = object.__new__(MarketHub)
    from collections import deque

    hub._notification_log = deque(maxlen=256)  # noqa: SLF001
    hub._notification_seq = 0  # noqa: SLF001
    hub._ws_notification_cursors = {}  # noqa: SLF001
    hub.push_notification({"type": "notification", "notification": {"id": "n1"}})
    assert len(hub._drain_notifications("a")) == 1  # noqa: SLF001
    assert len(hub._drain_notifications("b")) == 1  # noqa: SLF001
    assert hub._drain_notifications("a") == []  # noqa: SLF001
