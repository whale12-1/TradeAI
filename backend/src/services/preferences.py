"""Persistent hotkeys and strict schema-v1 user configuration transfer."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.sqlite import (
    AiPlaybookRecord,
    AiWidgetRecord,
    IndicatorPresetRecord,
    ModuleStateRecord,
    NotificationSettingsRecord,
    ScreenerFilterPresetRecord,
    ScreenerFormatRuleRecord,
    TraderRulesRecord,
    UserHotkeyRecord,
    UserWorkspaceRecord,
    utc_now,
)
from src.domain.ai_widgets import AiWidgetSpecV1
from src.domain.screener_formula import ScreenerTone, normalize_target_column
from src.domain.workspace_layout import (
    FORBIDDEN_LAYOUT_KEY_RE,
    WorkspaceLayoutValidationError,
    is_modular_layout_payload,
    reject_forbidden_keys,
    validate_modular_workspace_layout,
)
from src.services.screener_presets import validate_formula_expr
from src.services.trader_rules import validate_trader_rules_markdown

logger = logging.getLogger(__name__)

CONFIG_SCHEMA_VERSION = 1
CONFIG_MAX_BYTES = 1024 * 1024
HOTKEY_DEFAULTS: dict[str, str] = {
    "orderTicket": "KeyO",
    "flatten": "Shift+KeyF",
    "cancelAll": "Shift+KeyX",
    "tf1m": "Digit1",
    "tf5m": "Digit2",
    "tf15m": "Digit3",
    "tf1h": "Digit4",
    "tf1d": "Digit5",
    "focusPanel": "KeyG",
}
_MODIFIER_ORDER = ("Ctrl", "Alt", "Shift")
_ALLOWED_CODE = re.compile(
    r"^(?:Key[A-Z]|Digit[0-9]|F(?:[1-9]|1[0-2])|Arrow(?:Up|Down|Left|Right)|"
    r"Home|End|PageUp|PageDown|Insert|Delete|Space|Enter|Escape|Tab|"
    r"Backquote|Minus|Equal|BracketLeft|BracketRight|Backslash|Semicolon|Quote|"
    r"Comma|Period|Slash)$"
)
_FORBIDDEN_KEY = FORBIDDEN_LAYOUT_KEY_RE


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HotkeyBindings(StrictModel):
    bindings: dict[str, str]

    @field_validator("bindings")
    @classmethod
    def validate_bindings(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_hotkeys(value)


class ModuleConfig(StrictModel):
    id: str = Field(min_length=1, max_length=64)
    enabled: bool
    active_profile_id: str | None = Field(default=None, max_length=64)
    retention_days: int = Field(ge=1, le=3650)


class WorkspaceConfig(StrictModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    view_type: str = Field(min_length=1, max_length=32)
    layout_version: int = Field(default=0, ge=0, le=1)
    layout: dict[str, Any] | None = Field(default=None)
    is_default: bool = False
    sort_order: int = 0

    @model_validator(mode="after")
    def _validate_layout(self) -> WorkspaceConfig:
        if self.layout_version == 1 or is_modular_layout_payload(self.layout):
            try:
                validated = validate_modular_workspace_layout(self.layout)
            except WorkspaceLayoutValidationError as exc:
                raise ValueError(str(exc)) from exc
            self.layout_version = 1
            self.layout = validated.model_dump(mode="json")
        return self


class IndicatorPresetConfig(StrictModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    indicators: list[dict[str, Any]]
    is_default: bool = False


class NotificationConfig(StrictModel):
    enabled: bool = True
    telegram_enabled: bool = False
    telegram_chat_id: str | None = Field(default=None, max_length=128)
    webhook_enabled: bool = False
    categories_enabled: list[str] = Field(default_factory=list)
    min_severity: Literal["INFO", "WARN", "CRITICAL"] = "INFO"
    sound_enabled: bool = True
    desktop_toast_enabled: bool = True
    quiet_mode: bool = False


class ScreenerFilterPresetConfig(StrictModel):
    """Portable saved screener filter preset (formula re-validated on import)."""

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    expr: str = Field(min_length=1, max_length=512)

    @field_validator("expr")
    @classmethod
    def _validate_expr(cls, value: str) -> str:
        return validate_formula_expr(value)


class ScreenerFormatRuleConfig(StrictModel):
    """Portable screener conditional formatting rule (Obsidian semantic tones only)."""

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    target_column: str = Field(default="*", min_length=1, max_length=48)
    expr: str = Field(min_length=1, max_length=512)
    tone: ScreenerTone = "neutral"
    priority: int = Field(default=100, ge=0, le=1000)

    @field_validator("target_column")
    @classmethod
    def _validate_target(cls, value: str) -> str:
        return normalize_target_column(value)

    @field_validator("expr")
    @classmethod
    def _validate_expr(cls, value: str) -> str:
        return validate_formula_expr(value)


class AiPlaybookBundleConfig(StrictModel):
    """Portable AI Playbook (/skills) configuration."""

    slug: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    prompt_template: str = Field(min_length=1, max_length=2000)
    tools: list[str] = Field(default_factory=list, max_length=16)
    is_builtin: bool = False


class ConfigBundleV1(StrictModel):
    schema_version: Literal[1]
    exported_at: datetime
    modules: list[ModuleConfig] = Field(default_factory=list, max_length=100)
    workspaces: list[WorkspaceConfig] = Field(default_factory=list, max_length=100)
    indicator_presets: list[IndicatorPresetConfig] = Field(default_factory=list, max_length=100)
    notifications: NotificationConfig
    hotkeys: dict[str, str]
    screener_filter_presets: list[ScreenerFilterPresetConfig] = Field(
        default_factory=list, max_length=100
    )
    screener_format_rules: list[ScreenerFormatRuleConfig] = Field(
        default_factory=list, max_length=100
    )
    ai_widgets: list[AiWidgetSpecV1] = Field(default_factory=list, max_length=50)
    ai_playbooks: list[AiPlaybookBundleConfig] = Field(default_factory=list, max_length=50)
    trader_rules: str | None = Field(default=None, max_length=16384)

    @field_validator("trader_rules")
    @classmethod
    def _validate_trader_rules(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_trader_rules_markdown(value)

    @field_validator("hotkeys")
    @classmethod
    def validate_hotkeys_field(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_hotkeys(value)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> ConfigBundleV1:
        for name, items in (
            ("modules", self.modules),
            ("workspaces", self.workspaces),
            ("indicator_presets", self.indicator_presets),
            ("screener_filter_presets", self.screener_filter_presets),
            ("screener_format_rules", self.screener_format_rules),
        ):
            ids = [item.id for item in items]
            if len(ids) != len(set(ids)):
                raise ValueError(f"Duplicate ids in {name}.")
        widget_ids = [w.widget_id for w in self.ai_widgets]
        if len(widget_ids) != len(set(widget_ids)):
            raise ValueError("Duplicate widget_ids in ai_widgets.")
        pb_slugs = [p.slug for p in self.ai_playbooks]
        if len(pb_slugs) != len(set(pb_slugs)):
            raise ValueError("Duplicate slugs in ai_playbooks.")
        return self


class ConfigImportRequest(StrictModel):
    mode: Literal["merge", "replace"] = "merge"
    dry_run: bool = True
    bundle: ConfigBundleV1


class ConfigImportResult(StrictModel):
    schema_version: Literal[1] = 1
    mode: Literal["merge", "replace"]
    dry_run: bool
    changed: dict[str, dict[str, int]]


def normalize_hotkey(combo: str) -> str:
    parts = [part.strip() for part in combo.split("+") if part.strip()]
    modifiers: set[str] = set()
    code: str | None = None
    for part in parts:
        folded = part.casefold()
        if folded in {"ctrl", "control", "meta", "cmd", "command"}:
            modifiers.add("Ctrl")
        elif folded == "alt":
            modifiers.add("Alt")
        elif folded == "shift":
            modifiers.add("Shift")
        elif code is None:
            code = part
        else:
            raise ValueError(f"Invalid hotkey combination: {combo}")
    if code is None or not _ALLOWED_CODE.fullmatch(code):
        raise ValueError(f"Unsupported hotkey code: {combo}")
    return "+".join([modifier for modifier in _MODIFIER_ORDER if modifier in modifiers] + [code])


def validate_hotkeys(bindings: dict[str, str]) -> dict[str, str]:
    if set(bindings) != set(HOTKEY_DEFAULTS):
        raise ValueError("Hotkeys must contain exactly the supported action ids.")
    normalized = {action: normalize_hotkey(combo) for action, combo in bindings.items()}
    if len(set(normalized.values())) != len(normalized):
        raise ValueError("Hotkey combinations must be unique.")
    return normalized


def _reject_forbidden_keys(value: Any, path: str = "bundle") -> None:
    try:
        reject_forbidden_keys(value, path)
    except WorkspaceLayoutValidationError as exc:
        raise ValueError(str(exc)) from exc


class PreferencesService:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get_hotkeys(self) -> dict[str, str]:
        with self._session_factory() as session:
            rows = session.execute(select(UserHotkeyRecord)).scalars().all()
        stored = {row.action_id: row.key_combo for row in rows}
        return validate_hotkeys({**HOTKEY_DEFAULTS, **stored})

    def set_hotkeys(self, bindings: dict[str, str]) -> dict[str, str]:
        normalized = validate_hotkeys(bindings)
        now = utc_now()
        with self._session_factory() as session:
            for action, combo in normalized.items():
                row = session.get(UserHotkeyRecord, action)
                if row is None:
                    session.add(UserHotkeyRecord(action_id=action, key_combo=combo, updated_at=now))
                else:
                    row.key_combo = combo
                    row.updated_at = now
            session.commit()
        return normalized

    def reset_hotkeys(self) -> dict[str, str]:
        return self.set_hotkeys(dict(HOTKEY_DEFAULTS))

    def export_config(self) -> ConfigBundleV1:
        with self._session_factory() as session:
            modules = (
                session.execute(select(ModuleStateRecord).order_by(ModuleStateRecord.id.asc()))
                .scalars()
                .all()
            )
            workspaces = (
                session.execute(
                    select(UserWorkspaceRecord).order_by(
                        UserWorkspaceRecord.sort_order.asc(), UserWorkspaceRecord.id.asc()
                    )
                )
                .scalars()
                .all()
            )
            presets = (
                session.execute(
                    select(IndicatorPresetRecord).order_by(IndicatorPresetRecord.id.asc())
                )
                .scalars()
                .all()
            )
            settings = session.get(NotificationSettingsRecord, 1)
            hotkey_rows = session.execute(select(UserHotkeyRecord)).scalars().all()
            screener_filters = (
                session.execute(
                    select(ScreenerFilterPresetRecord).order_by(ScreenerFilterPresetRecord.id.asc())
                )
                .scalars()
                .all()
            )
            screener_rules = (
                session.execute(
                    select(ScreenerFormatRuleRecord).order_by(ScreenerFormatRuleRecord.id.asc())
                )
                .scalars()
                .all()
            )
            ai_widget_rows = (
                session.execute(select(AiWidgetRecord).order_by(AiWidgetRecord.id.asc()))
                .scalars()
                .all()
            )
            ai_playbook_rows = (
                session.execute(select(AiPlaybookRecord).order_by(AiPlaybookRecord.slug.asc()))
                .scalars()
                .all()
            )
            trader_rules_row = session.get(TraderRulesRecord, 1)
            trader_rules_text: str | None = (
                trader_rules_row.content_markdown if trader_rules_row is not None else None
            )
        bundle = ConfigBundleV1(
            schema_version=1,
            exported_at=utc_now(),
            modules=[
                ModuleConfig(
                    id=row.id,
                    enabled=row.enabled,
                    active_profile_id=row.active_profile_id,
                    retention_days=row.retention_days,
                )
                for row in modules
            ],
            workspaces=[
                WorkspaceConfig(
                    id=row.id,
                    name=row.name,
                    description=row.description,
                    view_type=row.view_type,
                    layout_version=int(getattr(row, "layout_version", 0) or 0),
                    layout=(
                        None
                        if (
                            int(getattr(row, "layout_version", 0) or 0) == 0
                            and (row.layout_json or "").strip() in ("", "{}")
                        )
                        else _load_object(row.layout_json)
                    ),
                    is_default=row.is_default,
                    sort_order=row.sort_order,
                )
                for row in workspaces
            ],
            indicator_presets=[
                IndicatorPresetConfig(
                    id=row.id,
                    name=row.name,
                    indicators=_load_list(row.indicators_json),
                    is_default=row.is_default,
                )
                for row in presets
            ],
            notifications=_notification_config(settings),
            hotkeys=validate_hotkeys(
                {**HOTKEY_DEFAULTS, **{row.action_id: row.key_combo for row in hotkey_rows}}
            ),
            screener_filter_presets=_screener_filter_configs(screener_filters),
            screener_format_rules=_screener_rule_configs(screener_rules),
            ai_widgets=_ai_widget_configs(ai_widget_rows),
            ai_playbooks=_ai_playbook_configs(ai_playbook_rows),
            trader_rules=trader_rules_text,
        )
        self._validate_size(bundle)
        return bundle

    def import_config(self, request: ConfigImportRequest) -> ConfigImportResult:
        raw = request.bundle.model_dump(mode="json")
        _reject_forbidden_keys(raw)
        self._validate_size(request.bundle)
        changed = self._diff(request.bundle, request.mode)
        if request.dry_run:
            return ConfigImportResult(mode=request.mode, dry_run=True, changed=changed)
        with self._session_factory() as session:
            try:
                self._apply(session, request.bundle, request.mode)
                session.commit()
            except Exception:
                session.rollback()
                raise
        return ConfigImportResult(mode=request.mode, dry_run=False, changed=changed)

    def _validate_size(self, bundle: ConfigBundleV1) -> None:
        encoded = bundle.model_dump_json().encode("utf-8")
        if len(encoded) > CONFIG_MAX_BYTES:
            raise ValueError("Configuration bundle exceeds the 1 MiB limit.")

    def _diff(
        self, bundle: ConfigBundleV1, mode: Literal["merge", "replace"]
    ) -> dict[str, dict[str, int]]:
        with self._session_factory() as session:
            existing = {
                "modules": set(session.execute(select(ModuleStateRecord.id)).scalars()),
                "workspaces": set(session.execute(select(UserWorkspaceRecord.id)).scalars()),
                "indicator_presets": set(
                    session.execute(select(IndicatorPresetRecord.id)).scalars()
                ),
                "hotkeys": set(session.execute(select(UserHotkeyRecord.action_id)).scalars()),
                "screener_filter_presets": set(
                    session.execute(select(ScreenerFilterPresetRecord.id)).scalars()
                ),
                "screener_format_rules": set(
                    session.execute(select(ScreenerFormatRuleRecord.id)).scalars()
                ),
                "ai_widgets": set(session.execute(select(AiWidgetRecord.id)).scalars()),
                "ai_playbooks": set(session.execute(select(AiPlaybookRecord.slug)).scalars()),
            }
        incoming = {
            "modules": {item.id for item in bundle.modules},
            "workspaces": {item.id for item in bundle.workspaces},
            "indicator_presets": {item.id for item in bundle.indicator_presets},
            "hotkeys": set(bundle.hotkeys),
            "screener_filter_presets": {item.id for item in bundle.screener_filter_presets},
            "screener_format_rules": {item.id for item in bundle.screener_format_rules},
            "ai_widgets": {item.widget_id for item in bundle.ai_widgets},
            "ai_playbooks": {item.slug for item in bundle.ai_playbooks},
        }
        result: dict[str, dict[str, int]] = {}
        for section in incoming:
            result[section] = {
                "create": len(incoming[section] - existing[section]),
                "update": len(incoming[section] & existing[section]),
                "delete": len(existing[section] - incoming[section]) if mode == "replace" else 0,
            }
        result["notifications"] = {"create": 0, "update": 1, "delete": 0}
        with self._session_factory() as session:
            existing_rules = session.get(TraderRulesRecord, 1)
        if bundle.trader_rules is not None:
            result["trader_rules"] = {
                "create": 1 if existing_rules is None else 0,
                "update": 1 if existing_rules is not None else 0,
                "delete": 0,
            }
        elif mode == "replace" and existing_rules is not None:
            result["trader_rules"] = {"create": 0, "update": 0, "delete": 1}
        else:
            result["trader_rules"] = {"create": 0, "update": 0, "delete": 0}
        return result

    def _apply(
        self,
        session: Session,
        bundle: ConfigBundleV1,
        mode: Literal["merge", "replace"],
    ) -> None:
        if mode == "replace":
            session.execute(delete(ModuleStateRecord))
            session.execute(delete(UserWorkspaceRecord))
            session.execute(delete(IndicatorPresetRecord))
            session.execute(delete(UserHotkeyRecord))
            session.execute(delete(ScreenerFilterPresetRecord))
            session.execute(delete(ScreenerFormatRuleRecord))
            session.execute(delete(AiWidgetRecord))
            session.execute(delete(AiPlaybookRecord))
        now = utc_now()
        for module_item in bundle.modules:
            module_row = session.get(ModuleStateRecord, module_item.id)
            if module_row is None:
                module_row = ModuleStateRecord(id=module_item.id)
                session.add(module_row)
            module_row.enabled = module_item.enabled
            module_row.active_profile_id = module_item.active_profile_id
            module_row.retention_days = module_item.retention_days
            module_row.updated_at = now
        for workspace_item in bundle.workspaces:
            workspace_row = session.get(UserWorkspaceRecord, workspace_item.id)
            if workspace_row is None:
                workspace_row = UserWorkspaceRecord(
                    id=workspace_item.id,
                    name=workspace_item.name,
                    created_at=now,
                )
                session.add(workspace_row)
            workspace_row.name = workspace_item.name
            workspace_row.description = workspace_item.description
            workspace_row.view_type = workspace_item.view_type
            workspace_row.layout_version = int(workspace_item.layout_version)
            workspace_row.layout_json = (
                json.dumps(workspace_item.layout, ensure_ascii=False, separators=(",", ":"))
                if workspace_item.layout is not None
                else "{}"
            )
            workspace_row.is_default = workspace_item.is_default
            workspace_row.sort_order = workspace_item.sort_order
            workspace_row.updated_at = now
        for preset_item in bundle.indicator_presets:
            preset_row = session.get(IndicatorPresetRecord, preset_item.id)
            if preset_row is None:
                preset_row = IndicatorPresetRecord(
                    id=preset_item.id,
                    name=preset_item.name,
                    created_at=now,
                )
                session.add(preset_row)
            preset_row.name = preset_item.name
            preset_row.indicators_json = json.dumps(
                preset_item.indicators, ensure_ascii=False, separators=(",", ":")
            )
            preset_row.is_default = preset_item.is_default
            preset_row.updated_at = now
        settings = session.get(NotificationSettingsRecord, 1)
        if settings is None:
            settings = NotificationSettingsRecord(id=1)
            session.add(settings)
        notification = bundle.notifications
        settings.enabled = notification.enabled
        settings.telegram_enabled = notification.telegram_enabled
        settings.telegram_chat_id = notification.telegram_chat_id
        settings.webhook_enabled = notification.webhook_enabled
        settings.categories_enabled_json = json.dumps(notification.categories_enabled)
        settings.min_severity = notification.min_severity
        settings.sound_enabled = notification.sound_enabled
        settings.desktop_toast_enabled = notification.desktop_toast_enabled
        settings.quiet_mode = notification.quiet_mode
        settings.updated_at = now
        for action, combo in bundle.hotkeys.items():
            hotkey_row = session.get(UserHotkeyRecord, action)
            if hotkey_row is None:
                session.add(UserHotkeyRecord(action_id=action, key_combo=combo, updated_at=now))
            else:
                hotkey_row.key_combo = combo
                hotkey_row.updated_at = now
        for filter_item in bundle.screener_filter_presets:
            filter_row = session.get(ScreenerFilterPresetRecord, filter_item.id)
            if filter_row is None:
                filter_row = ScreenerFilterPresetRecord(
                    id=filter_item.id,
                    name=filter_item.name,
                    expr=filter_item.expr,
                    created_at=now,
                    updated_at=now,
                )
                session.add(filter_row)
            else:
                filter_row.name = filter_item.name
                filter_row.expr = filter_item.expr
                filter_row.updated_at = now
        for rule_item in bundle.screener_format_rules:
            rule_row = session.get(ScreenerFormatRuleRecord, rule_item.id)
            if rule_row is None:
                rule_row = ScreenerFormatRuleRecord(
                    id=rule_item.id,
                    name=rule_item.name,
                    enabled=rule_item.enabled,
                    target_column=rule_item.target_column,
                    expr=rule_item.expr,
                    tone=rule_item.tone,
                    priority=rule_item.priority,
                    created_at=now,
                    updated_at=now,
                )
                session.add(rule_row)
            else:
                rule_row.name = rule_item.name
                rule_row.enabled = rule_item.enabled
                rule_row.target_column = rule_item.target_column
                rule_row.expr = rule_item.expr
                rule_row.tone = rule_item.tone
                rule_row.priority = rule_item.priority
                rule_row.updated_at = now
        for widget_item in bundle.ai_widgets:
            w_row = session.get(AiWidgetRecord, widget_item.widget_id)
            if w_row is None:
                w_row = AiWidgetRecord(
                    id=widget_item.widget_id,
                    title=widget_item.title,
                    renderer=widget_item.renderer,
                    subtitle=widget_item.subtitle,
                    spec_json=widget_item.model_dump_json(),
                    refresh_config_json=(
                        json.dumps(widget_item.refresh_descriptor, ensure_ascii=False)
                        if widget_item.refresh_descriptor is not None
                        else None
                    ),
                    created_at=now,
                    updated_at=now,
                )
                session.add(w_row)
            else:
                w_row.title = widget_item.title
                w_row.renderer = widget_item.renderer
                w_row.subtitle = widget_item.subtitle
                w_row.spec_json = widget_item.model_dump_json()
                w_row.refresh_config_json = (
                    json.dumps(widget_item.refresh_descriptor, ensure_ascii=False)
                    if widget_item.refresh_descriptor is not None
                    else None
                )
                w_row.updated_at = now
        for pb_item in bundle.ai_playbooks:
            pb_row = session.get(AiPlaybookRecord, pb_item.slug)
            if pb_row is None:
                pb_row = AiPlaybookRecord(
                    slug=pb_item.slug,
                    title=pb_item.title,
                    description=pb_item.description,
                    prompt_template=pb_item.prompt_template,
                    tools_json=json.dumps(pb_item.tools, ensure_ascii=False),
                    is_builtin=pb_item.is_builtin,
                    created_at=now,
                    updated_at=now,
                )
                session.add(pb_row)
            else:
                pb_row.title = pb_item.title
                pb_row.description = pb_item.description
                pb_row.prompt_template = pb_item.prompt_template
                pb_row.tools_json = json.dumps(pb_item.tools, ensure_ascii=False)
                pb_row.is_builtin = pb_item.is_builtin
                pb_row.updated_at = now
        if bundle.trader_rules is not None:
            tr_row = session.get(TraderRulesRecord, 1)
            if tr_row is None:
                session.add(
                    TraderRulesRecord(id=1, content_markdown=bundle.trader_rules, updated_at=now)
                )
            else:
                tr_row.content_markdown = bundle.trader_rules
                tr_row.updated_at = now
        elif mode == "replace":
            session.execute(delete(TraderRulesRecord))


def _load_object(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _load_list(raw: str) -> list[dict[str, Any]]:
    try:
        value = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        return []
    return value


def _screener_filter_configs(
    rows: Sequence[ScreenerFilterPresetRecord],
) -> list[ScreenerFilterPresetConfig]:
    configs: list[ScreenerFilterPresetConfig] = []
    for row in rows:
        try:
            configs.append(ScreenerFilterPresetConfig(id=row.id, name=row.name, expr=row.expr))
        except ValidationError:
            logger.warning("Skipping invalid screener filter preset %s during export.", row.id)
    return configs


def _screener_rule_configs(
    rows: Sequence[ScreenerFormatRuleRecord],
) -> list[ScreenerFormatRuleConfig]:
    configs: list[ScreenerFormatRuleConfig] = []
    for row in rows:
        try:
            configs.append(
                ScreenerFormatRuleConfig(
                    id=row.id,
                    name=row.name,
                    enabled=bool(row.enabled),
                    target_column=row.target_column,
                    expr=row.expr,
                    tone=_coerce_tone(row.tone),
                    priority=int(row.priority),
                )
            )
        except ValidationError:
            logger.warning("Skipping invalid screener format rule %s during export.", row.id)
    return configs


def _coerce_tone(raw: str) -> ScreenerTone:
    if raw in ("positive", "negative", "warning", "accent", "neutral"):
        return raw  # type: ignore[return-value]
    return "neutral"


def _ai_widget_configs(rows: Sequence[AiWidgetRecord]) -> list[AiWidgetSpecV1]:
    configs: list[AiWidgetSpecV1] = []
    for row in rows:
        try:
            raw = json.loads(row.spec_json)
            if not isinstance(raw, dict):
                continue
            configs.append(AiWidgetSpecV1.model_validate(raw))
        except (ValidationError, ValueError):
            logger.warning("Skipping invalid ai_widget %s during export.", row.id)
    return configs


def _ai_playbook_configs(rows: Sequence[AiPlaybookRecord]) -> list[AiPlaybookBundleConfig]:
    configs: list[AiPlaybookBundleConfig] = []
    for row in rows:
        try:
            raw_tools = json.loads(row.tools_json) if row.tools_json else []
            tools = [str(t) for t in raw_tools] if isinstance(raw_tools, list) else []
            configs.append(
                AiPlaybookBundleConfig(
                    slug=row.slug,
                    title=row.title,
                    description=row.description,
                    prompt_template=row.prompt_template,
                    tools=tools,
                    is_builtin=bool(row.is_builtin),
                )
            )
        except (ValidationError, ValueError):
            logger.warning("Skipping invalid ai_playbook %s during export.", row.slug)
    return configs


def _notification_config(row: NotificationSettingsRecord | None) -> NotificationConfig:
    if row is None:
        return NotificationConfig()
    try:
        categories = json.loads(row.categories_enabled_json)
    except ValueError:
        categories = []
    return NotificationConfig(
        enabled=row.enabled,
        telegram_enabled=row.telegram_enabled,
        telegram_chat_id=row.telegram_chat_id,
        webhook_enabled=row.webhook_enabled,
        categories_enabled=categories if isinstance(categories, list) else [],
        min_severity=row.min_severity,  # type: ignore[arg-type]
        sound_enabled=row.sound_enabled,
        desktop_toast_enabled=row.desktop_toast_enabled,
        quiet_mode=row.quiet_mode,
    )
