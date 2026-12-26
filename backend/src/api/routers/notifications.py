"""Notification Center, hotkey, and configuration transfer endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from src.core.logging import redact_secrets
from src.services.notifications import (
    Category,
    DeliveryResult,
    NotificationService,
    NotificationSettingsView,
    NotificationView,
    Severity,
)
from src.services.preferences import (
    ConfigBundleV1,
    ConfigImportRequest,
    ConfigImportResult,
    HotkeyBindings,
    PreferencesService,
)


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotificationSettingsUpdate(StrictRequest):
    enabled: bool = True
    telegram_enabled: bool = False
    telegram_chat_id: str | None = Field(default=None, max_length=128)
    telegram_token: str | None = Field(default=None, min_length=1, max_length=512)
    clear_telegram_token: bool = False
    webhook_enabled: bool = False
    webhook_url: str | None = Field(default=None, min_length=1, max_length=2048)
    clear_webhook_url: bool = False
    webhook_secret: str | None = Field(default=None, min_length=1, max_length=1024)
    clear_webhook_secret: bool = False
    categories_enabled: list[Category] = Field(default_factory=list)
    min_severity: Severity = "INFO"
    sound_enabled: bool = True
    desktop_toast_enabled: bool = True
    quiet_mode: bool = False


class DeliveryTestRequest(StrictRequest):
    channels: list[Literal["telegram", "webhook"]] | None = None


class MarkAllReadResponse(StrictRequest):
    updated: int


class MarkInboxReadRequest(StrictRequest):
    ids: list[str] | None = None
    mark_all: bool = False
    category: str | None = None


class UpdateInboxPreferencesRequest(StrictRequest):
    dnd_enabled: bool | None = None
    categories: dict[str, dict[str, Any]] | None = None


def create_notifications_router(
    notifications: NotificationService,
    preferences: PreferencesService,
    *,
    notification_center: Any | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    @router.get("/notifications/inbox")
    def get_notification_inbox(
        category: Annotated[str | None, Query()] = None,
        priority: Annotated[str | None, Query()] = None,
        unread_only: Annotated[bool, Query()] = False,
        only_my_tickers: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, Any]:
        if notification_center is None:
            raise HTTPException(status_code=503, detail="Центр уведомлений недоступен.")
        return dict(
            notification_center.list_inbox(
                category=category,
                priority=priority,
                unread_only=unread_only,
                only_my_tickers=only_my_tickers,
                limit=limit,
                offset=offset,
            )
        )

    @router.post("/notifications/mark-read")
    def mark_inbox_read(body: MarkInboxReadRequest) -> dict[str, Any]:
        if notification_center is None:
            raise HTTPException(status_code=503, detail="Центр уведомлений недоступен.")
        return dict(
            notification_center.mark_read(
                ids=body.ids,
                mark_all=body.mark_all,
                category=body.category,
            )
        )

    @router.get("/notifications/preferences")
    def get_inbox_preferences() -> dict[str, Any]:
        if notification_center is None:
            raise HTTPException(status_code=503, detail="Центр уведомлений недоступен.")
        return dict(notification_center.get_preferences())

    @router.put("/notifications/preferences")
    def update_inbox_preferences(body: UpdateInboxPreferencesRequest) -> dict[str, Any]:
        if notification_center is None:
            raise HTTPException(status_code=503, detail="Центр уведомлений недоступен.")
        try:
            return dict(
                notification_center.update_preferences(
                    dnd_enabled=body.dnd_enabled,
                    categories=body.categories,
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.get("/notifications", response_model=list[NotificationView])
    def list_notifications(
        category: Annotated[str | None, Query()] = None,
        severity: Annotated[str | None, Query()] = None,
        unread_only: Annotated[bool, Query()] = False,
        since: Annotated[datetime | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[NotificationView]:
        return notifications.list_notifications(
            category=category,
            severity=severity,
            unread_only=unread_only,
            since=since,
            limit=limit,
        )

    @router.post("/notifications/{notification_id}/read", response_model=NotificationView)
    def mark_notification_read(notification_id: str) -> NotificationView:
        view = notifications.mark_read(notification_id)
        if view is None:
            raise HTTPException(status_code=404, detail="Notification not found.")
        return view

    @router.post("/notifications/read-all", response_model=MarkAllReadResponse)
    def mark_all_read() -> MarkAllReadResponse:
        return MarkAllReadResponse(updated=notifications.mark_all_read())

    @router.get("/notification-settings", response_model=NotificationSettingsView)
    def get_notification_settings() -> NotificationSettingsView:
        return notifications.get_settings()

    @router.put("/notification-settings", response_model=NotificationSettingsView)
    def update_notification_settings(
        body: NotificationSettingsUpdate,
    ) -> NotificationSettingsView:
        try:
            settings = NotificationSettingsView(
                enabled=body.enabled,
                telegram_enabled=body.telegram_enabled,
                telegram_chat_id=body.telegram_chat_id,
                webhook_enabled=body.webhook_enabled,
                categories_enabled=body.categories_enabled,
                min_severity=body.min_severity,
                sound_enabled=body.sound_enabled,
                desktop_toast_enabled=body.desktop_toast_enabled,
                quiet_mode=body.quiet_mode,
            )
            return notifications.update_settings(
                settings,
                telegram_token=body.telegram_token,
                clear_telegram_token=body.clear_telegram_token,
                webhook_url=body.webhook_url,
                clear_webhook_url=body.clear_webhook_url,
                webhook_secret=body.webhook_secret,
                clear_webhook_secret=body.clear_webhook_secret,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/notification-settings/test", response_model=list[DeliveryResult])
    async def test_notification_delivery(body: DeliveryTestRequest) -> list[DeliveryResult]:
        channels = list(body.channels) if body.channels is not None else None
        return await notifications.test_delivery(channels)

    @router.get("/hotkeys", response_model=HotkeyBindings)
    def get_hotkeys() -> HotkeyBindings:
        return HotkeyBindings(bindings=preferences.get_hotkeys())

    @router.put("/hotkeys", response_model=HotkeyBindings)
    def update_hotkeys(body: HotkeyBindings) -> HotkeyBindings:
        try:
            return HotkeyBindings(bindings=preferences.set_hotkeys(body.bindings))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @router.post("/hotkeys/reset", response_model=HotkeyBindings)
    def reset_hotkeys() -> HotkeyBindings:
        return HotkeyBindings(bindings=preferences.reset_hotkeys())

    @router.get("/config/export", response_model=ConfigBundleV1)
    def export_config() -> ConfigBundleV1:
        return preferences.export_config()

    @router.post("/config/import", response_model=ConfigImportResult)
    def import_config(body: ConfigImportRequest) -> ConfigImportResult:
        try:
            return preferences.import_config(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    return router
