"""Persistent chart drawings and validated indicator presets."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

from pydantic import Field, field_validator, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.sqlite import ChartAnnotationRecord, IndicatorPresetRecord, utc_now
from src.domain.models import DecimalModel
from src.domain.risk_engine import parse_strict_decimal

ShapeType = Literal["horizontal_level", "trendline", "ray", "price_zone"]
StyleToken = Literal["solid", "dashed", "dotted"]
ColorToken = Literal["accent", "positive", "negative", "warning", "muted"]
IndicatorKind = Literal["EMA", "VWAP", "ATR", "BB", "RSI"]


class ChartNotFoundError(Exception):
    pass


class ChartConflictError(Exception):
    pass


class ChartAnnotationInput(DecimalModel):
    ticker: str
    timeframe: str | None = None
    type: ShapeType
    price: Decimal
    price_end: Decimal | None = None
    ts_start: datetime | None = None
    ts_end: datetime | None = None
    label: Annotated[str | None, Field(max_length=120)] = None
    style: StyleToken = "solid"
    color: ColorToken = "accent"
    locked: bool = False

    @field_validator("price", "price_end", mode="before")
    @classmethod
    def _decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _geometry(self) -> ChartAnnotationInput:
        self.ticker = self.ticker.upper().strip()
        self.timeframe = self.timeframe.strip() if self.timeframe else None
        if not self.ticker or self.price <= 0:
            raise ValueError("ticker и положительная price обязательны.")
        if self.type in ("trendline", "ray", "price_zone") and self.price_end is None:
            raise ValueError("Для фигуры требуется price_end.")
        if self.price_end is not None and self.price_end <= 0:
            raise ValueError("price_end должна быть больше нуля.")
        if self.type in ("trendline", "ray") and (self.ts_start is None or self.ts_end is None):
            raise ValueError("Для линии требуются ts_start и ts_end.")
        if self.ts_start and self.ts_end and self.ts_end <= self.ts_start:
            raise ValueError("ts_end должна быть позже ts_start.")
        if self.type == "price_zone" and self.price_end is not None and self.price_end < self.price:
            self.price, self.price_end = self.price_end, self.price
        return self


class ChartAnnotationPatch(DecimalModel):
    timeframe: str | None = None
    price: Decimal | None = None
    price_end: Decimal | None = None
    ts_start: datetime | None = None
    ts_end: datetime | None = None
    label: Annotated[str | None, Field(max_length=120)] = None
    style: StyleToken | None = None
    color: ColorToken | None = None
    locked: bool | None = None

    @field_validator("price", "price_end", mode="before")
    @classmethod
    def _decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class ChartAnnotationView(ChartAnnotationInput):
    id: str
    created_at: datetime
    updated_at: datetime


class IndicatorSpec(DecimalModel):
    kind: IndicatorKind
    params: dict[str, int | Decimal | str] = Field(default_factory=dict)


class IndicatorPresetInput(DecimalModel):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    indicators: Annotated[list[IndicatorSpec], Field(min_length=1, max_length=12)]


class IndicatorPresetPatch(DecimalModel):
    name: Annotated[str | None, Field(min_length=1, max_length=80)] = None
    indicators: Annotated[list[IndicatorSpec] | None, Field(min_length=1, max_length=12)] = None


class IndicatorPresetView(IndicatorPresetInput):
    id: str
    is_default: bool
    created_at: datetime
    updated_at: datetime


DEFAULT_PRESETS = (
    ("default-ema", "Базовый EMA 20/50/200", [{"kind": "EMA", "params": {"periods": "20,50,200"}}]),
    (
        "default-vwap-atr",
        "Интрадей VWAP + ATR",
        [{"kind": "VWAP", "params": {}}, {"kind": "ATR", "params": {"period": 14}}],
    ),
    (
        "default-bb-rsi",
        "Волатильность BB + RSI",
        [
            {"kind": "BB", "params": {"period": 20, "stddev": "2"}},
            {"kind": "RSI", "params": {"period": 14}},
        ],
    ),
)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class ChartService:
    def __init__(
        self, session_factory: sessionmaker[Session], *, max_annotations: int = 100
    ) -> None:
        self._session_factory = session_factory
        self._max_annotations = max_annotations
        self._seed_defaults()

    def _seed_defaults(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            for preset_id, name, indicators in DEFAULT_PRESETS:
                if session.get(IndicatorPresetRecord, preset_id) is None:
                    session.add(
                        IndicatorPresetRecord(
                            id=preset_id,
                            name=name,
                            indicators_json=json.dumps(indicators),
                            is_default=True,
                            created_at=now,
                            updated_at=now,
                        )
                    )
            session.commit()

    @staticmethod
    def _annotation(row: ChartAnnotationRecord) -> ChartAnnotationView:
        return ChartAnnotationView(
            id=row.id,
            ticker=row.ticker,
            timeframe=row.timeframe,
            type=cast(ShapeType, row.shape_type),
            price=row.price,
            price_end=row.price_end,
            ts_start=_utc(row.ts_start) if row.ts_start else None,
            ts_end=_utc(row.ts_end) if row.ts_end else None,
            label=row.label,
            style=cast(StyleToken, row.style),
            color=cast(ColorToken, row.color),
            locked=row.locked,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
        )

    def list_annotations(
        self, ticker: str, timeframe: str | None = None, *, include_global: bool = True
    ) -> list[ChartAnnotationView]:
        symbol = ticker.upper().strip()
        stmt = select(ChartAnnotationRecord).where(ChartAnnotationRecord.ticker == symbol)
        if timeframe:
            stmt = stmt.where(
                or_(
                    ChartAnnotationRecord.timeframe == timeframe,
                    ChartAnnotationRecord.timeframe.is_(None),
                )
                if include_global
                else ChartAnnotationRecord.timeframe == timeframe
            )
        stmt = stmt.order_by(ChartAnnotationRecord.created_at, ChartAnnotationRecord.id)
        with self._session_factory() as session:
            return [self._annotation(row) for row in session.execute(stmt).scalars()]

    def create_annotation(self, body: ChartAnnotationInput) -> ChartAnnotationView:
        now = utc_now()
        with self._session_factory() as session:
            count = (
                session.scalar(
                    select(func.count())
                    .select_from(ChartAnnotationRecord)
                    .where(ChartAnnotationRecord.ticker == body.ticker)
                )
                or 0
            )
            if count >= self._max_annotations:
                raise ChartConflictError("Достигнут лимит 100 аннотаций на тикер.")
            row = ChartAnnotationRecord(
                id=f"ann-{uuid.uuid4().hex[:12]}",
                ticker=body.ticker,
                timeframe=body.timeframe,
                shape_type=body.type,
                price=body.price,
                price_end=body.price_end,
                ts_start=body.ts_start,
                ts_end=body.ts_end,
                label=body.label,
                style=body.style,
                color=body.color,
                locked=body.locked,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return self._annotation(row)

    def update_annotation(
        self, annotation_id: str, patch: ChartAnnotationPatch
    ) -> ChartAnnotationView:
        with self._session_factory() as session:
            row = session.get(ChartAnnotationRecord, annotation_id)
            if row is None:
                raise ChartNotFoundError(annotation_id)
            data = self._annotation(row).model_dump()
            data.update(patch.model_dump(exclude_unset=True))
            validated = ChartAnnotationInput.model_validate(data)
            for field in (
                "timeframe",
                "price",
                "price_end",
                "ts_start",
                "ts_end",
                "label",
                "style",
                "color",
                "locked",
            ):
                setattr(row, field, getattr(validated, field))
            row.updated_at = utc_now()
            session.commit()
            return self._annotation(row)

    def delete_annotation(self, annotation_id: str) -> bool:
        with self._session_factory() as session:
            row = session.get(ChartAnnotationRecord, annotation_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    @staticmethod
    def _preset(row: IndicatorPresetRecord) -> IndicatorPresetView:
        return IndicatorPresetView(
            id=row.id,
            name=row.name,
            indicators=[
                IndicatorSpec.model_validate(item) for item in json.loads(row.indicators_json)
            ],
            is_default=row.is_default,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
        )

    def list_presets(self) -> list[IndicatorPresetView]:
        with self._session_factory() as session:
            rows = session.execute(
                select(IndicatorPresetRecord).order_by(
                    IndicatorPresetRecord.is_default.desc(), IndicatorPresetRecord.name
                )
            ).scalars()
            return [self._preset(row) for row in rows]

    def create_preset(self, body: IndicatorPresetInput) -> IndicatorPresetView:
        now = utc_now()
        row = IndicatorPresetRecord(
            id=f"preset-{uuid.uuid4().hex[:12]}",
            name=body.name.strip(),
            indicators_json=json.dumps(
                [item.model_dump(mode="json") for item in body.indicators], ensure_ascii=False
            ),
            is_default=False,
            created_at=now,
            updated_at=now,
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            return self._preset(row)

    def update_preset(self, preset_id: str, patch: IndicatorPresetPatch) -> IndicatorPresetView:
        with self._session_factory() as session:
            row = session.get(IndicatorPresetRecord, preset_id)
            if row is None:
                raise ChartNotFoundError(preset_id)
            if row.is_default:
                raise ChartConflictError("Дефолтный пресет нельзя изменять.")
            if patch.name is not None:
                row.name = patch.name.strip()
            if patch.indicators is not None:
                row.indicators_json = json.dumps(
                    [item.model_dump(mode="json") for item in patch.indicators], ensure_ascii=False
                )
            row.updated_at = utc_now()
            session.commit()
            return self._preset(row)

    def delete_preset(self, preset_id: str) -> bool:
        with self._session_factory() as session:
            row = session.get(IndicatorPresetRecord, preset_id)
            if row is None:
                return False
            if row.is_default:
                raise ChartConflictError("Дефолтный пресет нельзя удалить.")
            session.delete(row)
            session.commit()
            return True
