"""Stage 23-1 domain contracts and strict validator for modular Dockview workspaces."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

WidgetType = Literal[
    "chart",
    "dom_pro",
    "orderbook_tape",
    "watchlist",
    "portfolio",
    "screener",
    "bonds",
    "options",
    "orders_stops",
    "pocket",
    "journal",
    "news",
    "autopilot",
    "copilot",
    "ai_widget",
]
LinkGroup = Literal["none", "blue", "green", "amber", "red"]
WidgetCategory = Literal["trading", "analytics", "portfolio", "ai"]

MAX_WORKSPACE_WIDGETS = 24
MAX_LAYOUT_JSON_BYTES = 256 * 1024
MAX_LAYOUT_JSON_DEPTH = 12
# Dockview v4 split trees add ~2 levels per branch + leaf/data/views wrapper,
# so a realistic 4-split workspace reaches depth 14–18.
MAX_GRID_JSON_DEPTH = 24

_INSTANCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
FORBIDDEN_LAYOUT_KEY_RE = re.compile(
    r"(?:token|secret|password|credential|api[_-]?key|webhook[_-]?url|private[_-]?key)",
    re.IGNORECASE,
)


class WorkspaceLayoutValidationError(ValueError):
    """Raised when a modular workspace layout violates schema, cap, or security rules."""


def reject_forbidden_keys(value: Any, path: str = "layout") -> None:
    """Recursively reject secret-bearing dict keys anywhere inside a JSON structure."""
    if isinstance(value, dict):
        for key, child in value.items():
            if FORBIDDEN_LAYOUT_KEY_RE.search(str(key)):
                raise WorkspaceLayoutValidationError(
                    f"Forbidden secret-bearing key at {path}.{key}."
                )
            reject_forbidden_keys(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            reject_forbidden_keys(child, f"{path}[{index}]")


def check_json_depth(value: Any, *, max_depth: int = MAX_LAYOUT_JSON_DEPTH, depth: int = 1) -> None:
    """Recursively enforce maximum JSON container nesting depth."""
    if depth > max_depth:
        raise WorkspaceLayoutValidationError(
            f"Layout JSON nesting depth exceeds limit of {max_depth}."
        )
    if isinstance(value, dict):
        for child in value.values():
            if isinstance(child, dict | list):
                check_json_depth(child, max_depth=max_depth, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            if isinstance(child, dict | list):
                check_json_depth(child, max_depth=max_depth, depth=depth + 1)


def is_modular_layout_payload(value: Any) -> bool:
    """Return True when ``value`` looks like a Stage 23 ModularWorkspaceLayoutV1 payload."""
    if not isinstance(value, dict):
        return False
    return "schema_version" in value or "widgets" in value or "grid" in value


class WidgetInstanceConfig(BaseModel):
    """Serializable configuration for one widget instance inside a modular workspace."""

    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    widget_type: WidgetType
    title: str | None = Field(default=None, max_length=80)
    link_group: LinkGroup = "none"
    ticker: str | None = Field(default=None, max_length=32)
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_instance(self) -> WidgetInstanceConfig:
        if not _INSTANCE_ID_RE.match(self.instance_id):
            raise ValueError(
                "instance_id must start with alphanumeric and contain only safe ASCII chars."
            )
        if self.ticker is not None:
            cleaned = self.ticker.upper().strip()
            self.ticker = cleaned or None
        if self.title is not None:
            cleaned_title = self.title.strip()
            self.title = cleaned_title or None
        return self


class ModularWorkspaceLayoutV1(BaseModel):
    """Version 1 modular workspace layout storing widget configs and opaque dockview grid."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    widgets: dict[str, WidgetInstanceConfig] = Field(default_factory=dict)
    grid: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_widgets(self) -> ModularWorkspaceLayoutV1:
        if len(self.widgets) > MAX_WORKSPACE_WIDGETS:
            raise ValueError(f"Workspace cannot contain more than {MAX_WORKSPACE_WIDGETS} widgets.")
        for key, cfg in self.widgets.items():
            if key != cfg.instance_id:
                raise ValueError(
                    f"Widget map key {key!r} must match instance_id {cfg.instance_id!r}."
                )
        return self


def validate_modular_workspace_layout(raw: Any) -> ModularWorkspaceLayoutV1:
    """Validate size, nesting depth, forbidden secret keys, and ModularWorkspaceLayoutV1 schema."""
    if not isinstance(raw, dict):
        raise WorkspaceLayoutValidationError("Workspace layout must be a JSON object.")
    if "widgets" in raw:
        check_json_depth(raw["widgets"], max_depth=MAX_LAYOUT_JSON_DEPTH)
    if "grid" in raw:
        check_json_depth(raw["grid"], max_depth=MAX_GRID_JSON_DEPTH)
    try:
        encoded = json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise WorkspaceLayoutValidationError(f"Workspace layout must be valid JSON: {exc}") from exc
    if len(encoded) > MAX_LAYOUT_JSON_BYTES:
        raise WorkspaceLayoutValidationError(
            f"Workspace layout JSON exceeds the {MAX_LAYOUT_JSON_BYTES // 1024} KiB limit."
        )
    reject_forbidden_keys(raw, path="layout")
    try:
        return ModularWorkspaceLayoutV1.model_validate(raw)
    except ValidationError as exc:
        raise WorkspaceLayoutValidationError(str(exc)) from exc


def validate_legacy_workspace_layout(raw: dict[str, Any]) -> dict[str, Any]:
    """Apply basic safety bounds (size, depth, secret keys) to legacy flat workspace dicts."""
    if "widgets" in raw:
        check_json_depth(raw["widgets"], max_depth=MAX_LAYOUT_JSON_DEPTH)
    if "grid" in raw:
        check_json_depth(raw["grid"], max_depth=MAX_GRID_JSON_DEPTH)
    try:
        encoded = json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise WorkspaceLayoutValidationError(f"Workspace layout must be valid JSON: {exc}") from exc
    if len(encoded) > MAX_LAYOUT_JSON_BYTES:
        raise WorkspaceLayoutValidationError(
            f"Workspace layout JSON exceeds the {MAX_LAYOUT_JSON_BYTES // 1024} KiB limit."
        )
    reject_forbidden_keys(raw, path="layout")
    return raw


class WidgetCatalogItem(BaseModel):
    """Metadata describing one allowlisted modular workspace widget."""

    widget_type: WidgetType
    label: str
    description: str
    category: WidgetCategory
    default_width: int
    default_height: int
    supports_ticker: bool
    supports_link_group: bool
    supports_tearoff: bool


WIDGET_CATALOG: tuple[WidgetCatalogItem, ...] = (
    WidgetCatalogItem(
        widget_type="chart",
        label="График",
        description="Свечной график с индикаторами, рисованием и зонами AI",
        category="trading",
        default_width=640,
        default_height=420,
        supports_ticker=True,
        supports_link_group=True,
        supports_tearoff=True,
    ),
    WidgetCatalogItem(
        widget_type="dom_pro",
        label="DOM Pro",
        description="Быстрый стакан с 1R, авто-SL/TP, планками и постановкой в карман",
        category="trading",
        default_width=340,
        default_height=420,
        supports_ticker=True,
        supports_link_group=True,
        supports_tearoff=True,
    ),
    WidgetCatalogItem(
        widget_type="orderbook_tape",
        label="Стакан и лента",
        description="Компактная глубина рынка и живая лента сделок",
        category="trading",
        default_width=360,
        default_height=340,
        supports_ticker=True,
        supports_link_group=True,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="watchlist",
        label="Котировки",
        description="Список наблюдения, фьючерсы FORTS и сканер «В игре»",
        category="portfolio",
        default_width=260,
        default_height=480,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="portfolio",
        label="Портфель",
        description="Позиции, баланс, P&L и маржинальная сводка счёта",
        category="portfolio",
        default_width=280,
        default_height=360,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="screener",
        label="Скринер (QUIK)",
        description="Таблица рынка с формулами, подсветкой и drag-and-drop тикеров",
        category="analytics",
        default_width=760,
        default_height=460,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="bonds",
        label="Облигации",
        description="Скринер ОФЗ/ВДО, кривая G-Curve и калькулятор доходности",
        category="analytics",
        default_width=740,
        default_height=460,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="options",
        label="Опционы (ROPD)",
        description="Доска опционов, Black-76, улыбка IV и конструктор стратегий",
        category="analytics",
        default_width=760,
        default_height=460,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="orders_stops",
        label="Заявки и стопы",
        description="Нижняя панель: стакан, активные/условные заявки, риск-лимиты",
        category="trading",
        default_width=720,
        default_height=280,
        supports_ticker=True,
        supports_link_group=True,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="pocket",
        label="Карман заявок",
        description="Transaction Pocket: пакетная проверка и исполнение DRAFT-заявок",
        category="trading",
        default_width=460,
        default_height=260,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="journal",
        label="Журнал сделок",
        description="История сделок, статистика дисциплины и разбор AI",
        category="portfolio",
        default_width=640,
        default_height=340,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="news",
        label="Новости",
        description="Радар новостей MOEX/ЦБ и шкала шоков",
        category="analytics",
        default_width=520,
        default_height=320,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="autopilot",
        label="Автопилот",
        description="Флот стратегий, риск-профиль портфеля, Basis и IV Radar",
        category="ai",
        default_width=760,
        default_height=480,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="copilot",
        label="AI Copilot",
        description="Контекстный ассистент трейдера (строго за стеной AI-to-Money)",
        category="ai",
        default_width=360,
        default_height=520,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
    WidgetCatalogItem(
        widget_type="ai_widget",
        label="AI-виджет",
        description="Закреплённый read-only ответ AI с обновлением и ссылками-источниками",
        category="ai",
        default_width=340,
        default_height=260,
        supports_ticker=False,
        supports_link_group=False,
        supports_tearoff=False,
    ),
)
