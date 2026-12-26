"""Saved screener formula filter presets and conditional formatting rules (Stage 22-2A).

All expressions are validated through the safe ``Decimal`` AST engine in
:mod:`src.domain.screener_formula`; conditional formatting resolves to exactly
five Obsidian semantic tones and never raw CSS/hex colors.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.db.sqlite import ScreenerFilterPresetRecord, ScreenerFormatRuleRecord, utc_now
from src.domain.screener_formula import (
    SCREENER_TONES,
    CompiledFormula,
    ScreenerFormulaError,
    ScreenerTone,
    normalize_target_column,
    parse_screener_formula,
)

logger = logging.getLogger(__name__)

MAX_NAME_LENGTH = 120
MAX_PRESETS = 200
MAX_RULES = 200
_ROW_TARGET = "*"


class ScreenerPresetNotFoundError(LookupError):
    """Raised when a saved filter preset or conditional format rule does not exist."""


class StrictScreenerModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def validate_formula_expr(expr: str) -> str:
    """Compile ``expr`` through the safe engine and return its normalized text."""
    try:
        compiled = parse_screener_formula(expr)
    except ScreenerFormulaError as exc:
        raise ValueError(str(exc)) from None
    return compiled.expr


def _clean_name(value: str) -> str:
    clean = value.strip()
    if not clean:
        raise ValueError("Name must not be empty.")
    if len(clean) > MAX_NAME_LENGTH:
        raise ValueError(f"Name exceeds {MAX_NAME_LENGTH} characters.")
    return clean


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ScreenerFilterPresetView(BaseModel):
    """Persisted screener filter preset."""

    id: str
    name: str
    expr: str
    created_at: datetime
    updated_at: datetime


class ScreenerFilterPresetCreate(StrictScreenerModel):
    """Create payload for a saved screener filter preset."""

    id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    expr: str = Field(min_length=1, max_length=512)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("id must not be blank.")
        return cleaned

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_name(value)

    @field_validator("expr")
    @classmethod
    def _validate_expr(cls, value: str) -> str:
        return validate_formula_expr(value)


class ScreenerFilterPresetUpdate(StrictScreenerModel):
    """Partial update payload for a saved screener filter preset."""

    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_LENGTH)
    expr: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _clean_name(value)

    @field_validator("expr")
    @classmethod
    def _validate_expr(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_formula_expr(value)

    @model_validator(mode="after")
    def _require_change(self) -> ScreenerFilterPresetUpdate:
        if self.name is None and self.expr is None:
            raise ValueError("At least one of 'name' or 'expr' must be provided.")
        return self


class ScreenerFormatRuleView(BaseModel):
    """Persisted screener conditional formatting rule."""

    id: str
    name: str
    enabled: bool
    target_column: str
    expr: str
    tone: ScreenerTone
    priority: int
    created_at: datetime
    updated_at: datetime


class ScreenerFormatRuleUpsert(StrictScreenerModel):
    """Create/update payload for a screener conditional formatting rule."""

    id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    enabled: bool = True
    target_column: str = Field(default=_ROW_TARGET, min_length=1, max_length=48)
    expr: str = Field(min_length=1, max_length=512)
    tone: ScreenerTone = "neutral"
    priority: int = Field(default=100, ge=0, le=1000)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("id must not be blank.")
        return cleaned

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_name(value)

    @field_validator("target_column")
    @classmethod
    def _validate_target(cls, value: str) -> str:
        return normalize_target_column(value)

    @field_validator("expr")
    @classmethod
    def _validate_expr(cls, value: str) -> str:
        return validate_formula_expr(value)


class ScreenerPresetService:
    """CRUD and evaluation for screener filter presets and format rules."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock
        self._compiled: dict[str, CompiledFormula] = {}

    def _now(self) -> datetime:
        return _as_utc(self._clock())

    def _compile(self, expr: str) -> CompiledFormula:
        cached = self._compiled.get(expr)
        if cached is not None:
            return cached
        compiled = parse_screener_formula(expr)
        if len(self._compiled) >= 512:
            self._compiled.clear()
        self._compiled[expr] = compiled
        return compiled

    # -- filter presets --------------------------------------------------
    def list_filter_presets(self) -> list[ScreenerFilterPresetView]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ScreenerFilterPresetRecord).order_by(
                        ScreenerFilterPresetRecord.name.asc(),
                        ScreenerFilterPresetRecord.id.asc(),
                    )
                )
                .scalars()
                .all()
            )
            return [_preset_view(row) for row in rows]

    def get_filter_preset(self, preset_id: str) -> ScreenerFilterPresetView | None:
        with self._session_factory() as session:
            row = session.get(ScreenerFilterPresetRecord, preset_id)
            return None if row is None else _preset_view(row)

    def create_filter_preset(self, payload: ScreenerFilterPresetCreate) -> ScreenerFilterPresetView:
        preset_id = (payload.id or "").strip() or uuid.uuid4().hex
        now = self._now()
        with self._session_factory() as session:
            existing = session.get(ScreenerFilterPresetRecord, preset_id)
            if existing is not None:
                raise ValueError(f"Screener filter preset with id {preset_id!r} already exists.")
            count = len(session.execute(select(ScreenerFilterPresetRecord.id)).scalars().all())
            if count >= MAX_PRESETS:
                raise ValueError(f"Screener filter preset limit of {MAX_PRESETS} reached.")
            row = ScreenerFilterPresetRecord(
                id=preset_id,
                name=payload.name,
                expr=payload.expr,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return _preset_view(row)

    def update_filter_preset(
        self, preset_id: str, payload: ScreenerFilterPresetUpdate
    ) -> ScreenerFilterPresetView:
        with self._session_factory() as session:
            row = session.get(ScreenerFilterPresetRecord, preset_id)
            if row is None:
                raise ScreenerPresetNotFoundError(
                    f"Screener filter preset {preset_id!r} not found."
                )
            if payload.name is not None:
                row.name = payload.name
            if payload.expr is not None:
                row.expr = payload.expr
            row.updated_at = self._now()
            session.commit()
            return _preset_view(row)

    def delete_filter_preset(self, preset_id: str) -> None:
        with self._session_factory() as session:
            row = session.get(ScreenerFilterPresetRecord, preset_id)
            if row is None:
                raise ScreenerPresetNotFoundError(
                    f"Screener filter preset {preset_id!r} not found."
                )
            session.delete(row)
            session.commit()

    def resolve_filter_expr(
        self, *, filter_expr: str | None, filter_preset_id: str | None
    ) -> str | None:
        """Validate an inline formula or resolve a saved preset into formula text."""
        if filter_expr is not None and filter_preset_id is not None:
            raise ScreenerFormulaError("Specify either filter_expr or filter_preset_id, not both.")
        if filter_expr is not None:
            return parse_screener_formula(filter_expr).expr
        if filter_preset_id is None:
            return None
        preset = self.get_filter_preset(filter_preset_id)
        if preset is None:
            raise ScreenerPresetNotFoundError(
                f"Screener filter preset {filter_preset_id!r} not found."
            )
        return preset.expr

    def validate_formula(self, expr: str) -> dict[str, Any]:
        """Validate ``expr`` and describe the parsed formula (read-only)."""
        compiled = parse_screener_formula(expr)
        return {
            "valid": True,
            "expr": compiled.expr,
            "fields_used": list(compiled.fields_used),
            "node_count": compiled.node_count,
            "max_depth": compiled.max_depth,
        }

    # -- conditional formatting rules ------------------------------------
    def list_format_rules(self) -> list[ScreenerFormatRuleView]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(ScreenerFormatRuleRecord).order_by(
                        ScreenerFormatRuleRecord.priority.asc(),
                        ScreenerFormatRuleRecord.id.asc(),
                    )
                )
                .scalars()
                .all()
            )
            return [_rule_view(row) for row in rows]

    def get_format_rule(self, rule_id: str) -> ScreenerFormatRuleView | None:
        with self._session_factory() as session:
            row = session.get(ScreenerFormatRuleRecord, rule_id)
            return None if row is None else _rule_view(row)

    def create_format_rule(self, payload: ScreenerFormatRuleUpsert) -> ScreenerFormatRuleView:
        rule_id = (payload.id or "").strip() or uuid.uuid4().hex
        now = self._now()
        with self._session_factory() as session:
            existing = session.get(ScreenerFormatRuleRecord, rule_id)
            if existing is not None:
                raise ValueError(f"Screener format rule with id {rule_id!r} already exists.")
            count = len(session.execute(select(ScreenerFormatRuleRecord.id)).scalars().all())
            if count >= MAX_RULES:
                raise ValueError(f"Screener format rule limit of {MAX_RULES} reached.")
            row = ScreenerFormatRuleRecord(
                id=rule_id,
                name=payload.name,
                enabled=payload.enabled,
                target_column=payload.target_column,
                expr=payload.expr,
                tone=payload.tone,
                priority=payload.priority,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return _rule_view(row)

    def update_format_rule(
        self, rule_id: str, payload: ScreenerFormatRuleUpsert
    ) -> ScreenerFormatRuleView:
        with self._session_factory() as session:
            row = session.get(ScreenerFormatRuleRecord, rule_id)
            if row is None:
                raise ScreenerPresetNotFoundError(f"Screener format rule {rule_id!r} not found.")
            row.name = payload.name
            row.enabled = payload.enabled
            row.target_column = payload.target_column
            row.expr = payload.expr
            row.tone = payload.tone
            row.priority = payload.priority
            row.updated_at = self._now()
            session.commit()
            return _rule_view(row)

    def delete_format_rule(self, rule_id: str) -> None:
        with self._session_factory() as session:
            row = session.get(ScreenerFormatRuleRecord, rule_id)
            if row is None:
                raise ScreenerPresetNotFoundError(f"Screener format rule {rule_id!r} not found.")
            session.delete(row)
            session.commit()

    def evaluate_tones(self, rows: Sequence[object]) -> list[dict[str, Any]]:
        """Evaluate enabled rules in priority order and return tone maps per row.

        Lower ``priority`` values are evaluated first; the first matching rule for
        a target (``"*"`` row tone or a specific column) wins. Rules go through
        the same safe ``Decimal`` formula engine as filters.
        """
        active: list[tuple[ScreenerFormatRuleRecord, CompiledFormula]] = []
        for rule in self._load_enabled_rules():
            if rule.tone not in SCREENER_TONES:
                logger.warning("Skipping screener format rule %s with invalid tone.", rule.id)
                continue
            try:
                compiled = self._compile(rule.expr)
            except ScreenerFormulaError as exc:
                logger.warning(
                    "Skipping screener format rule %s with invalid formula: %s",
                    rule.id,
                    type(exc).__name__,
                )
                continue
            active.append((rule, compiled))
        results: list[dict[str, Any]] = []
        for row in rows:
            row_tone: str | None = None
            row_resolved = False
            cell_tones: dict[str, str] = {}
            for rule, compiled in active:
                if rule.target_column == _ROW_TARGET:
                    if row_resolved:
                        continue
                    if compiled.evaluate(row):
                        row_tone = rule.tone
                        row_resolved = True
                    continue
                if rule.target_column in cell_tones:
                    continue
                if compiled.evaluate(row):
                    cell_tones[rule.target_column] = rule.tone
            results.append({"row_tone": row_tone, "cell_tones": cell_tones})
        return results

    def _load_enabled_rules(self) -> list[ScreenerFormatRuleRecord]:
        with self._session_factory() as session:
            return list(
                session.execute(
                    select(ScreenerFormatRuleRecord)
                    .where(ScreenerFormatRuleRecord.enabled.is_(True))
                    .order_by(
                        ScreenerFormatRuleRecord.priority.asc(),
                        ScreenerFormatRuleRecord.id.asc(),
                    )
                )
                .scalars()
                .all()
            )


def _preset_view(row: ScreenerFilterPresetRecord) -> ScreenerFilterPresetView:
    return ScreenerFilterPresetView(
        id=row.id,
        name=row.name,
        expr=row.expr,
        created_at=_as_utc(row.created_at),
        updated_at=_as_utc(row.updated_at),
    )


def _rule_view(row: ScreenerFormatRuleRecord) -> ScreenerFormatRuleView:
    tone: ScreenerTone = row.tone if row.tone in SCREENER_TONES else "neutral"
    return ScreenerFormatRuleView(
        id=row.id,
        name=row.name,
        enabled=bool(row.enabled),
        target_column=row.target_column,
        expr=row.expr,
        tone=tone,
        priority=int(row.priority),
        created_at=_as_utc(row.created_at),
        updated_at=_as_utc(row.updated_at),
    )
