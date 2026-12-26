"""Stage 24B declarative AI widget specs, source citations, and attached widget context.

Zero raw floats, zero raw HTML/JS, strict size caps, and recursive forbidden-key rejection.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.domain.risk_engine import parse_strict_decimal
from src.domain.workspace_layout import (
    WidgetType,
    WorkspaceLayoutValidationError,
    reject_forbidden_keys,
)

AiWidgetRenderer = Literal[
    "kpi_grid",
    "data_table",
    "comparison_table",
    "brief_card",
    "chart_spec",
    "note_card",
]
AiTone = Literal["positive", "negative", "warning", "accent", "neutral"]

MAX_AI_WIDGET_JSON_BYTES = 64 * 1024
MAX_ATTACHED_WIDGETS = 6
MAX_ATTACHED_WIDGETS_BYTES = 8 * 1024
MAX_ATTACHED_METRICS = 12
MAX_SECONDARY_WIDGETS = 24

_HTML_TAG_RE = re.compile(
    r"<\s*/?\s*(?:script|iframe|object|embed|svg|img|style|link|meta|form|input|a)\b"
    r"|javascript\s*:"
    r"|on[a-z]+\s*=",
    re.IGNORECASE,
)


def _reject_html_and_floats(value: Any, path: str = "spec") -> None:
    if isinstance(value, float):
        raise ValueError(f"Raw float is forbidden at {path}; serialize Decimals as strings.")
    if isinstance(value, str):
        if _HTML_TAG_RE.search(value):
            raise ValueError(f"HTML/script markup is forbidden at {path}.")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and _HTML_TAG_RE.search(key):
                raise ValueError(f"HTML/script markup is forbidden in key at {path}.")
            _reject_html_and_floats(item, f"{path}.{key}")
        return
    if isinstance(value, list | tuple):
        for idx, item in enumerate(value):
            _reject_html_and_floats(item, f"{path}[{idx}]")


def _check_safe_payload(value: Any, path: str = "spec") -> None:
    try:
        reject_forbidden_keys(value, path)
    except WorkspaceLayoutValidationError as exc:
        raise ValueError(str(exc)) from exc
    _reject_html_and_floats(value, path)


class AiCitation(BaseModel):
    """Clickable source citation linking an AI statement to a widget or research document page."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)
    citation_kind: Literal["widget", "document"] = "widget"
    widget_type: WidgetType | None = None
    ticker: str | None = Field(default=None, max_length=32)
    metric_hint: str | None = Field(default=None, max_length=120)
    as_of_utc: str | None = Field(default=None, max_length=48)
    doc_id: str | None = Field(default=None, max_length=64)
    filename: str | None = Field(default=None, max_length=255)
    page: int | None = Field(default=None, ge=1)
    excerpt: str | None = Field(default=None, max_length=600)
    bbox: dict[str, str] | None = None

    @field_validator("label", "metric_hint", "filename", "excerpt", mode="before")
    @classmethod
    def _no_html(cls, value: Any) -> Any:
        if isinstance(value, str) and _HTML_TAG_RE.search(value):
            raise ValueError("HTML/script markup is forbidden in citations.")
        return value

    @model_validator(mode="after")
    def _validate_kind(self) -> AiCitation:
        if self.citation_kind == "widget" and self.widget_type is None:
            raise ValueError("widget_type is required when citation_kind='widget'.")
        if self.citation_kind == "document" and not self.doc_id:
            raise ValueError("doc_id is required when citation_kind='document'.")
        if self.bbox is not None:
            _check_safe_payload(self.bbox, path="citation.bbox")
        return self


class AttachedWidgetContext(BaseModel):
    """Bounded read-only snapshot attached to Copilot via `+ В ИИ`."""

    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    widget_type: WidgetType
    title: str = Field(min_length=1, max_length=80)
    ticker: str | None = Field(default=None, max_length=32)
    metrics: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_safe(self) -> AttachedWidgetContext:
        if len(self.metrics) > MAX_ATTACHED_METRICS:
            raise ValueError(f"At most {MAX_ATTACHED_METRICS} metric keys allowed.")
        clean: dict[str, str] = {}
        for k, v in self.metrics.items():
            key_s = str(k)[:48]
            val_s = str(v)[:120]
            _check_safe_payload({key_s: val_s}, path="attached_widget.metrics")
            clean[key_s] = val_s
        self.metrics = clean
        _check_safe_payload(self.title, path="attached_widget.title")
        if self.ticker:
            self.ticker = self.ticker.strip().upper()[:32]
        return self


def sanitize_attached_widgets(raw: Any) -> list[AttachedWidgetContext]:
    """Validate and cap incoming `attached_widgets` list strictly as read-only data."""
    if not isinstance(raw, list):
        return []
    result: list[AttachedWidgetContext] = []
    for item in raw[:MAX_ATTACHED_WIDGETS]:
        if isinstance(item, AttachedWidgetContext):
            result.append(item)
            continue
        if isinstance(item, dict):
            try:
                result.append(AttachedWidgetContext.model_validate(item))
            except Exception:  # noqa: BLE001
                continue
    encoded = json.dumps(
        [w.model_dump(mode="json") for w in result], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    if len(encoded) > MAX_ATTACHED_WIDGETS_BYTES:
        trimmed: list[AttachedWidgetContext] = []
        size = 2
        for w in result:
            chunk = len(json.dumps(w.model_dump(mode="json"), ensure_ascii=False).encode("utf-8"))
            if size + chunk + 1 > MAX_ATTACHED_WIDGETS_BYTES:
                break
            trimmed.append(w)
            size += chunk + 1
        return trimmed
    return result


class SecondaryWidgetContext(BaseModel):
    """Stage 25A lightweight inventory entry for a mounted Dockview widget (Tier 2 context)."""

    model_config = ConfigDict(extra="forbid")

    instance_id: str = Field(min_length=1, max_length=64)
    widget_type: WidgetType
    title: str = Field(min_length=1, max_length=80)
    ticker: str | None = Field(default=None, max_length=32)
    ai_visible: bool = True

    @model_validator(mode="after")
    def _validate_safe(self) -> SecondaryWidgetContext:
        _check_safe_payload(self.title, path="secondary_widget.title")
        if self.ticker:
            self.ticker = self.ticker.strip().upper()[:32]
        return self


def sanitize_secondary_widgets(raw: Any) -> list[SecondaryWidgetContext]:
    """Validate Tier-2 mounted widget inventory and strictly exclude `ai_visible=False` items."""
    if not isinstance(raw, list):
        return []
    result: list[SecondaryWidgetContext] = []
    seen: set[str] = set()
    for item in raw[:MAX_SECONDARY_WIDGETS]:
        ctx: SecondaryWidgetContext | None = None
        if isinstance(item, SecondaryWidgetContext):
            ctx = item
        elif isinstance(item, dict):
            try:
                ctx = SecondaryWidgetContext.model_validate(item)
            except Exception:  # noqa: BLE001
                continue
        if ctx is None:
            continue
        if not ctx.ai_visible:
            continue
        if ctx.instance_id in seen:
            continue
        seen.add(ctx.instance_id)
        result.append(ctx)
    return result


class KpiGridItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=60)
    value: str | None = Field(default=None, max_length=64)
    unit: str | None = Field(default=None, max_length=24)
    tone: AiTone = "neutral"
    subtitle: str | None = Field(default=None, max_length=80)


class KpiGridPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[KpiGridItem] = Field(default_factory=list, max_length=16)


class DataTableColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=48)
    label: str = Field(min_length=1, max_length=64)
    align: Literal["left", "right", "center"] = "left"
    format: Literal["text", "price", "rub", "percent", "number"] = "text"


class DataTableRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(min_length=1, max_length=64)
    cells: dict[str, str | None] = Field(default_factory=dict)
    tone: AiTone | None = None


class DataTablePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    columns: list[DataTableColumn] = Field(default_factory=list, max_length=12)
    rows: list[DataTableRow] = Field(default_factory=list, max_length=50)


class ComparisonTablePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    columns: list[DataTableColumn] = Field(default_factory=list, max_length=12)
    rows: list[DataTableRow] = Field(default_factory=list, max_length=50)
    highlight_key: str | None = Field(default=None, max_length=64)


class BriefCardPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(min_length=1, max_length=160)
    bullets: list[str] = Field(default_factory=list, max_length=12)
    tags: list[str] = Field(default_factory=list, max_length=8)
    status_tone: AiTone = "neutral"


class ChartPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: str = Field(min_length=1, max_length=64)
    y: str = Field(min_length=1, max_length=48)

    @field_validator("y", mode="before")
    @classmethod
    def _strict_decimal_y(cls, value: Any) -> str:
        if isinstance(value, float | bool):
            raise ValueError("Chart point y must be a Decimal string, never float/bool.")
        dec = parse_strict_decimal(value, field_name="chart_point.y")
        if dec is None:
            raise ValueError("Chart point y must be a finite Decimal string.")
        return format(dec, "f")


class ChartSeries(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    tone: AiTone = "accent"
    points: list[ChartPoint] = Field(default_factory=list, max_length=500)


class ChartSpecPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chart_type: Literal["line", "bar", "area", "scatter"] = "line"
    x_label: str = Field(default="", max_length=48)
    y_label: str = Field(default="", max_length=48)
    series: list[ChartSeries] = Field(min_length=1, max_length=6)


class NoteCardPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown_body: str = Field(default="", max_length=16384)
    tags: list[str] = Field(default_factory=list, max_length=8)


class AiWidgetSpecV1(BaseModel):
    """Strictly validated declarative read-only AI widget specification."""

    model_config = ConfigDict(extra="forbid")

    widget_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=80)
    renderer: AiWidgetRenderer
    subtitle: str | None = Field(default=None, max_length=160)
    updated_at_utc: str = Field(min_length=1, max_length=48)
    source_citations: list[AiCitation] = Field(default_factory=list, max_length=12)
    payload: dict[str, Any] = Field(default_factory=dict)
    refresh_descriptor: dict[str, str] | None = None

    @model_validator(mode="after")
    def _validate_spec(self) -> AiWidgetSpecV1:
        raw_dump = self.model_dump(mode="json")
        _check_safe_payload(raw_dump, path="ai_widget")
        encoded = json.dumps(raw_dump, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_AI_WIDGET_JSON_BYTES:
            raise ValueError(
                f"AI widget JSON exceeds {MAX_AI_WIDGET_JSON_BYTES // 1024} KiB limit."
            )
        if self.renderer == "kpi_grid":
            KpiGridPayload.model_validate(self.payload)
        elif self.renderer == "data_table":
            DataTablePayload.model_validate(self.payload)
        elif self.renderer == "comparison_table":
            ComparisonTablePayload.model_validate(self.payload)
        elif self.renderer == "brief_card":
            BriefCardPayload.model_validate(self.payload)
        elif self.renderer == "chart_spec":
            ChartSpecPayload.model_validate(self.payload)
        elif self.renderer == "note_card":
            NoteCardPayload.model_validate(self.payload)
        if self.refresh_descriptor is not None:
            allowed_kinds = {
                "daily_brief",
                "screener_top",
                "screener_filter",
                "journal_summary",
                "quant_summary",
            }
            kind = self.refresh_descriptor.get("kind", "")
            if kind not in allowed_kinds:
                raise ValueError(f"Unsupported refresh_descriptor.kind: {kind}")
            if len(self.refresh_descriptor) > 6:
                raise ValueError("refresh_descriptor has too many keys.")
        return self
