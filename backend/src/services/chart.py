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

from src.db.market_store import MarketStore
from src.db.sqlite import ChartAnnotationRecord, IndicatorPresetRecord, utc_now
from src.domain.chart_indicators import (
    adx,
    atr,
    bollinger,
    donchian,
    ema,
    ichimoku,
    macd,
    obv,
    parabolic_sar,
    rsi,
    sma,
    stochastic,
    vwap,
    wma,
)
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, Timeframe
from src.domain.risk_engine import parse_strict_decimal

ShapeType = Literal[
    "horizontal_level",
    "trendline",
    "ray",
    "price_zone",
    "parallel_channel",
    "rectangle",
    "fib_retracement",
]
StyleToken = Literal["solid", "dashed", "dotted"]
ColorToken = Literal["accent", "positive", "negative", "warning", "muted"]
FIB_RATIOS: tuple[tuple[str, Decimal], ...] = (
    ("0", Decimal("0")),
    ("0.236", Decimal("0.236")),
    ("0.382", Decimal("0.382")),
    ("0.5", Decimal("0.5")),
    ("0.618", Decimal("0.618")),
    ("0.786", Decimal("0.786")),
    ("1", Decimal("1")),
)
_PRICE_QUANT = Decimal("0.000001")


def _clean_decimal_price(value: Decimal) -> Decimal:
    quantized = value.quantize(_PRICE_QUANT)
    text = format(quantized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return Decimal(text or "0")


def _parse_anchor_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Timestamp must not be boolean.")
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, int):
        return datetime.fromtimestamp(value, tz=UTC)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    raise ValueError("Invalid timestamp format.")


def _compute_fib_levels(price_start: Decimal, price_end: Decimal) -> list[FibLevelView]:
    span = price_start - price_end
    return [
        FibLevelView(ratio=label, price=_clean_decimal_price(price_end + span * ratio))
        for label, ratio in FIB_RATIOS
    ]


def _compute_channel_rails(
    *,
    ts_start: datetime,
    ts_end: datetime,
    price_start: Decimal,
    price_end: Decimal,
    ts_channel: datetime | None,
    price_channel: Decimal,
) -> tuple[Decimal, Decimal]:
    t1 = Decimal(int(ts_start.timestamp()))
    t2 = Decimal(int(ts_end.timestamp()))
    if t2 == t1:
        raise ValueError("ts_end должна отличаться от ts_start.")
    t3 = Decimal(int((ts_channel or ts_start).timestamp()))
    baseline_at_t3 = price_start + (price_end - price_start) * (t3 - t1) / (t2 - t1)
    delta = price_channel - baseline_at_t3
    rail_start = _clean_decimal_price(price_start + delta)
    rail_end = _clean_decimal_price(price_end + delta)
    if rail_start <= ZERO or rail_end <= ZERO:
        raise ValueError("Границы параллельного канала должны быть положительными.")
    return rail_start, rail_end


class FibLevelView(DecimalModel):
    ratio: str
    price: Decimal


IndicatorKind = Literal[
    "SMA",
    "EMA",
    "WMA",
    "VWAP",
    "ATR",
    "BB",
    "RSI",
    "MACD",
    "ICHIMOKU",
    "PSAR",
    "ADX",
    "STOCHASTIC",
    "OBV",
    "DONCHIAN",
    "CVD",
    "OI",
]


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
    price_channel: Decimal | None = None
    ts_start: datetime | None = None
    ts_end: datetime | None = None
    ts_channel: datetime | None = None
    label: Annotated[str | None, Field(max_length=120)] = None
    style: StyleToken = "solid"
    color: ColorToken = "accent"
    locked: bool = False

    @field_validator("price", "price_end", "price_channel", mode="before")
    @classmethod
    def _decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("ts_start", "ts_end", "ts_channel", mode="before")
    @classmethod
    def _timestamp(cls, value: Any) -> datetime | None:
        return _parse_anchor_ts(value)

    @model_validator(mode="after")
    def _geometry(self) -> ChartAnnotationInput:
        self.ticker = self.ticker.upper().strip()
        self.timeframe = self.timeframe.strip() if self.timeframe else None
        if not self.ticker or self.price <= 0:
            raise ValueError("ticker и положительная price обязательны.")
        two_price_types = (
            "trendline",
            "ray",
            "price_zone",
            "parallel_channel",
            "rectangle",
            "fib_retracement",
        )
        if self.type in two_price_types and self.price_end is None:
            raise ValueError("Для фигуры требуется price_end.")
        if self.price_end is not None and self.price_end <= 0:
            raise ValueError("price_end должна быть больше нуля.")
        if self.price_channel is not None and self.price_channel <= 0:
            raise ValueError("price_channel должна быть больше нуля.")
        timed_types = ("trendline", "ray", "parallel_channel", "rectangle", "fib_retracement")
        if self.type in timed_types and (self.ts_start is None or self.ts_end is None):
            raise ValueError("Для фигуры требуются ts_start и ts_end.")
        if self.ts_start and self.ts_end and self.ts_start == self.ts_end:
            raise ValueError("ts_end должна отличаться от ts_start.")
        if self.type == "ray" and self.ts_start and self.ts_end and self.ts_end <= self.ts_start:
            raise ValueError("ts_end должна быть позже ts_start.")
        if (
            self.type in ("trendline", "parallel_channel")
            and self.ts_start
            and self.ts_end
            and self.ts_end < self.ts_start
            and self.price_end is not None
        ):
            self.ts_start, self.ts_end = self.ts_end, self.ts_start
            self.price, self.price_end = self.price_end, self.price
        if self.type == "price_zone" and self.price_end is not None and self.price_end < self.price:
            self.price, self.price_end = self.price_end, self.price
        if (
            self.type == "rectangle"
            and self.ts_start
            and self.ts_end
            and self.price_end is not None
        ):
            if self.ts_end < self.ts_start:
                self.ts_start, self.ts_end = self.ts_end, self.ts_start
            if self.price_end < self.price:
                self.price, self.price_end = self.price_end, self.price
        if self.type == "parallel_channel":
            if self.price_channel is None:
                raise ValueError("Для parallel_channel требуется price_channel.")
            assert (
                self.ts_start is not None and self.ts_end is not None and self.price_end is not None
            )
            _compute_channel_rails(
                ts_start=self.ts_start,
                ts_end=self.ts_end,
                price_start=self.price,
                price_end=self.price_end,
                ts_channel=self.ts_channel,
                price_channel=self.price_channel,
            )
        if (
            self.type == "fib_retracement"
            and self.price_end is not None
            and self.price == self.price_end
        ):
            raise ValueError("Для fib_retracement требуется price != price_end.")
        return self


class ChartAnnotationPatch(DecimalModel):
    timeframe: str | None = None
    price: Decimal | None = None
    price_end: Decimal | None = None
    price_channel: Decimal | None = None
    ts_start: datetime | None = None
    ts_end: datetime | None = None
    ts_channel: datetime | None = None
    label: Annotated[str | None, Field(max_length=120)] = None
    style: StyleToken | None = None
    color: ColorToken | None = None
    locked: bool | None = None

    @field_validator("price", "price_end", "price_channel", mode="before")
    @classmethod
    def _decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("ts_start", "ts_end", "ts_channel", mode="before")
    @classmethod
    def _timestamp(cls, value: Any) -> datetime | None:
        return _parse_anchor_ts(value)


class ChartAnnotationView(ChartAnnotationInput):
    id: str
    levels: list[FibLevelView] = Field(default_factory=list)
    channel_price_start: Decimal | None = None
    channel_price_end: Decimal | None = None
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


class IndicatorComputeRequest(DecimalModel):
    ticker: str
    timeframe: Timeframe
    from_ts: datetime | None = None
    to_ts: datetime | None = None
    indicators: list[IndicatorSpec] | None = None
    preset_id: str | None = None


class ChartDataIssue(DecimalModel):
    code: str
    series_id: str | None = None


class IndicatorPoint(DecimalModel):
    ts: datetime
    values: dict[str, Decimal | None]


class IndicatorSeries(DecimalModel):
    id: str
    kind: IndicatorKind
    pane: Literal["overlay", "subpane"]
    points: list[IndicatorPoint]


class IndicatorParameterSpec(DecimalModel):
    name: str
    type: Literal["int", "decimal", "string"]
    default: int | Decimal | str
    minimum: int | Decimal | None = None
    maximum: int | Decimal | None = None


class IndicatorMetadata(DecimalModel):
    kind: IndicatorKind
    label: str
    pane: Literal["overlay", "subpane"]
    outputs: list[str]
    parameters: list[IndicatorParameterSpec]


class IndicatorComputeResponse(DecimalModel):
    ticker: str
    timeframe: Timeframe
    series: list[IndicatorSeries]
    data_issues: list[ChartDataIssue]


class VpvrBin(DecimalModel):
    price_low: Decimal
    price_high: Decimal
    price_mid: Decimal
    volume: Decimal
    buy_volume_est: Decimal
    sell_volume_est: Decimal
    share_pct: Decimal


class VpvrResponse(DecimalModel):
    bins: list[VpvrBin]
    poc_price: Decimal | None = None
    vah_price: Decimal | None = None
    val_price: Decimal | None = None
    total_volume: Decimal = ZERO
    data_issues: list[ChartDataIssue] = Field(default_factory=list)


class ComparePoint(DecimalModel):
    ts: datetime
    value: Decimal | None


class CompareResponse(DecimalModel):
    ticker: str
    benchmark: str
    timeframe: Timeframe
    mode: Literal["normalized_pct", "ratio"]
    points: list[ComparePoint]
    data_issues: list[ChartDataIssue]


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


INDICATOR_METADATA: tuple[IndicatorMetadata, ...] = (
    IndicatorMetadata(
        kind="SMA",
        label="Simple Moving Average",
        pane="overlay",
        outputs=["value"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=20, minimum=1, maximum=2000)
        ],
    ),
    IndicatorMetadata(
        kind="EMA",
        label="Exponential Moving Average",
        pane="overlay",
        outputs=["value"],
        parameters=[IndicatorParameterSpec(name="periods", type="string", default="20")],
    ),
    IndicatorMetadata(
        kind="WMA",
        label="Weighted Moving Average",
        pane="overlay",
        outputs=["value"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=20, minimum=1, maximum=2000)
        ],
    ),
    IndicatorMetadata(
        kind="BB",
        label="Bollinger Bands",
        pane="overlay",
        outputs=["upper", "middle", "lower"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=20, minimum=1, maximum=2000),
            IndicatorParameterSpec(
                name="stddev",
                type="decimal",
                default=Decimal("2"),
                minimum=Decimal("0"),
                maximum=Decimal("20"),
            ),
        ],
    ),
    IndicatorMetadata(
        kind="ICHIMOKU",
        label="Ichimoku",
        pane="overlay",
        outputs=["tenkan", "kijun", "senkou_a", "senkou_b"],
        parameters=[
            IndicatorParameterSpec(name="tenkan", type="int", default=9, minimum=1, maximum=2000),
            IndicatorParameterSpec(name="kijun", type="int", default=26, minimum=1, maximum=2000),
            IndicatorParameterSpec(
                name="senkou_b", type="int", default=52, minimum=1, maximum=2000
            ),
        ],
    ),
    IndicatorMetadata(
        kind="PSAR",
        label="Parabolic SAR",
        pane="overlay",
        outputs=["sar", "trend_dir"],
        parameters=[
            IndicatorParameterSpec(
                name="step",
                type="decimal",
                default=Decimal("0.02"),
                minimum=Decimal("0.0001"),
                maximum=Decimal("1"),
            ),
            IndicatorParameterSpec(
                name="max_step",
                type="decimal",
                default=Decimal("0.2"),
                minimum=Decimal("0.0001"),
                maximum=Decimal("1"),
            ),
        ],
    ),
    IndicatorMetadata(
        kind="DONCHIAN",
        label="Donchian Channel",
        pane="overlay",
        outputs=["upper", "middle", "lower"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=20, minimum=1, maximum=2000)
        ],
    ),
    IndicatorMetadata(kind="VWAP", label="VWAP", pane="overlay", outputs=["value"], parameters=[]),
    IndicatorMetadata(
        kind="ATR",
        label="Average True Range",
        pane="subpane",
        outputs=["value"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=14, minimum=1, maximum=2000)
        ],
    ),
    IndicatorMetadata(
        kind="RSI",
        label="Relative Strength Index",
        pane="subpane",
        outputs=["value"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=14, minimum=1, maximum=2000)
        ],
    ),
    IndicatorMetadata(
        kind="MACD",
        label="MACD",
        pane="subpane",
        outputs=["macd", "signal", "histogram"],
        parameters=[
            IndicatorParameterSpec(name="fast", type="int", default=12, minimum=1, maximum=2000),
            IndicatorParameterSpec(name="slow", type="int", default=26, minimum=2, maximum=2000),
            IndicatorParameterSpec(name="signal", type="int", default=9, minimum=1, maximum=2000),
        ],
    ),
    IndicatorMetadata(
        kind="ADX",
        label="ADX",
        pane="subpane",
        outputs=["adx", "plus_di", "minus_di"],
        parameters=[
            IndicatorParameterSpec(name="period", type="int", default=14, minimum=1, maximum=2000)
        ],
    ),
    IndicatorMetadata(
        kind="STOCHASTIC",
        label="Stochastic",
        pane="subpane",
        outputs=["k", "d"],
        parameters=[
            IndicatorParameterSpec(
                name="k_period", type="int", default=14, minimum=1, maximum=2000
            ),
            IndicatorParameterSpec(name="d_period", type="int", default=3, minimum=1, maximum=2000),
        ],
    ),
    IndicatorMetadata(
        kind="OBV", label="On-Balance Volume", pane="subpane", outputs=["obv"], parameters=[]
    ),
    IndicatorMetadata(
        kind="CVD",
        label="Cumulative Volume Delta",
        pane="subpane",
        outputs=["value"],
        parameters=[],
    ),
    IndicatorMetadata(
        kind="OI", label="Open Interest", pane="subpane", outputs=["value"], parameters=[]
    ),
)

_METADATA_BY_KIND = {item.kind: item for item in INDICATOR_METADATA}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class ChartService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_store: MarketStore | None = None,
        *,
        max_annotations: int = 100,
    ) -> None:
        self._session_factory = session_factory
        self._max_annotations = max_annotations
        self._market_store = market_store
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
    def indicator_metadata() -> list[IndicatorMetadata]:
        return list(INDICATOR_METADATA)

    @staticmethod
    def _positive_period(params: dict[str, int | Decimal | str], name: str, default: int) -> int:
        value = int(params.get(name, default))
        if not 1 <= value <= 2000:
            raise ValueError(f"{name} должен быть в диапазоне 1..2000.")
        return value

    @staticmethod
    def _decimal_param(params: dict[str, int | Decimal | str], name: str, default: str) -> Decimal:
        parsed = parse_strict_decimal(params.get(name, default), field_name=name)
        assert parsed is not None
        return parsed

    @classmethod
    def _validate_specs(cls, specs: list[IndicatorSpec]) -> None:
        for spec in specs:
            params = spec.params
            if spec.kind == "EMA":
                raw = str(params.get("periods", params.get("period", 20)))
                periods = [int(item.strip()) for item in raw.split(",") if item.strip()]
                if not periods or any(not 1 <= period <= 2000 for period in periods):
                    raise ValueError("EMA periods должны быть в диапазоне 1..2000.")
            elif spec.kind in ("SMA", "WMA", "BB", "ATR", "RSI", "ADX", "DONCHIAN"):
                cls._positive_period(
                    params, "period", 20 if spec.kind in ("SMA", "WMA", "BB", "DONCHIAN") else 14
                )
            elif spec.kind == "MACD":
                fast = cls._positive_period(params, "fast", 12)
                slow = cls._positive_period(params, "slow", 26)
                cls._positive_period(params, "signal", 9)
                if fast >= slow:
                    raise ValueError("MACD требует fast < slow.")
            elif spec.kind == "ICHIMOKU":
                cls._positive_period(params, "tenkan", 9)
                cls._positive_period(params, "kijun", 26)
                cls._positive_period(params, "senkou_b", 52)
            elif spec.kind == "STOCHASTIC":
                cls._positive_period(params, "k_period", 14)
                cls._positive_period(params, "d_period", 3)
            elif spec.kind == "PSAR":
                step = cls._decimal_param(params, "step", "0.02")
                max_step = cls._decimal_param(params, "max_step", "0.2")
                if step <= ZERO or max_step < step or max_step > Decimal("1"):
                    raise ValueError("PSAR требует 0 < step <= max_step <= 1.")
            if spec.kind == "BB":
                deviation = cls._decimal_param(params, "stddev", "2")
                if deviation < ZERO or deviation > Decimal("20"):
                    raise ValueError("BB stddev должен быть в диапазоне 0..20.")

    @staticmethod
    def _annotation(row: ChartAnnotationRecord) -> ChartAnnotationView:
        shape_type = cast(ShapeType, row.shape_type)
        ts_start = _utc(row.ts_start) if row.ts_start else None
        ts_end = _utc(row.ts_end) if row.ts_end else None
        ts_channel = _utc(row.ts_channel) if row.ts_channel else None
        levels: list[FibLevelView] = []
        channel_start: Decimal | None = None
        channel_end: Decimal | None = None
        if shape_type == "fib_retracement" and row.price_end is not None:
            levels = _compute_fib_levels(row.price, row.price_end)
        elif (
            shape_type == "parallel_channel"
            and row.price_end is not None
            and row.price_channel is not None
            and ts_start is not None
            and ts_end is not None
        ):
            channel_start, channel_end = _compute_channel_rails(
                ts_start=ts_start,
                ts_end=ts_end,
                price_start=row.price,
                price_end=row.price_end,
                ts_channel=ts_channel,
                price_channel=row.price_channel,
            )
        return ChartAnnotationView(
            id=row.id,
            ticker=row.ticker,
            timeframe=row.timeframe,
            type=shape_type,
            price=row.price,
            price_end=row.price_end,
            price_channel=row.price_channel,
            ts_start=ts_start,
            ts_end=ts_end,
            ts_channel=ts_channel,
            label=row.label,
            style=cast(StyleToken, row.style),
            color=cast(ColorToken, row.color),
            locked=row.locked,
            levels=levels,
            channel_price_start=channel_start,
            channel_price_end=channel_end,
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
        stmt = stmt.order_by(
            ChartAnnotationRecord.timeframe.is_not(None),
            ChartAnnotationRecord.created_at,
            ChartAnnotationRecord.id,
        )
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
                price_channel=body.price_channel,
                ts_start=body.ts_start,
                ts_end=body.ts_end,
                ts_channel=body.ts_channel,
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
            existing = self._annotation(row)
            data = existing.model_dump(
                exclude={
                    "id",
                    "levels",
                    "channel_price_start",
                    "channel_price_end",
                    "created_at",
                    "updated_at",
                }
            )
            data.update(patch.model_dump(exclude_unset=True))
            validated = ChartAnnotationInput.model_validate(data)
            for field in (
                "timeframe",
                "price",
                "price_end",
                "price_channel",
                "ts_start",
                "ts_end",
                "ts_channel",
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
        self._validate_specs(body.indicators)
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
                self._validate_specs(patch.indicators)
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

    def _candles(
        self, ticker: str, timeframe: Timeframe, from_ts: datetime | None, to_ts: datetime | None
    ) -> list[Candle]:
        if self._market_store is None:
            return []
        rows = self._market_store.get_candles(ticker, timeframe, limit=2000, end=to_ts)
        return [row for row in rows if from_ts is None or _utc(row.ts) >= _utc(from_ts)]

    def compute_indicators(self, body: IndicatorComputeRequest) -> IndicatorComputeResponse:
        if body.from_ts and body.to_ts and _utc(body.from_ts) > _utc(body.to_ts):
            raise ValueError("from_ts должен быть не позже to_ts.")
        specs = body.indicators
        if body.preset_id:
            preset = next((item for item in self.list_presets() if item.id == body.preset_id), None)
            if preset is None:
                raise ChartNotFoundError(body.preset_id)
            specs = preset.indicators
        if not specs or (body.preset_id and body.indicators):
            raise ValueError("Укажите indicators или preset_id.")
        self._validate_specs(specs)
        all_rows = (
            self._market_store.get_candles(body.ticker, body.timeframe, limit=2000, end=body.to_ts)
            if self._market_store
            else []
        )
        closes = [row.close for row in all_rows]
        series: list[IndicatorSeries] = []
        issues: list[ChartDataIssue] = []

        def points(values: list[dict[str, Decimal | None]]) -> list[IndicatorPoint]:
            return [
                IndicatorPoint(ts=row.ts, values=value)
                for row, value in zip(all_rows, values, strict=True)
                if body.from_ts is None or _utc(row.ts) >= _utc(body.from_ts)
            ]

        for index, spec in enumerate(specs):
            sid = f"{spec.kind.lower()}-{index}"
            params = spec.params
            if spec.kind in ("SMA", "EMA", "WMA"):
                raw_periods = str(params.get("periods", params.get("period", 20)))
                for period in [int(item.strip()) for item in raw_periods.split(",")]:
                    scalar_values = {"SMA": sma, "EMA": ema, "WMA": wma}[spec.kind](closes, period)
                    series.append(
                        IndicatorSeries(
                            id=f"{spec.kind.lower()}-{period}",
                            kind=spec.kind,
                            pane="overlay",
                            points=points([{"value": value} for value in scalar_values]),
                        )
                    )
            elif spec.kind == "BB":
                period = self._positive_period(params, "period", 20)
                deviation = self._decimal_param(params, "stddev", "2")
                band_values = bollinger(closes, period, deviation)
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind="BB",
                        pane="overlay",
                        points=points(
                            [{"upper": a, "middle": b, "lower": c} for a, b, c in band_values]
                        ),
                    )
                )
            elif spec.kind == "VWAP":
                scalar_values = vwap(all_rows)
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind="VWAP",
                        pane="overlay",
                        points=points([{"value": value} for value in scalar_values]),
                    )
                )
            elif spec.kind == "RSI":
                scalar_values = rsi(closes, self._positive_period(params, "period", 14))
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind="RSI",
                        pane="subpane",
                        points=points([{"value": value} for value in scalar_values]),
                    )
                )
            elif spec.kind == "ATR":
                scalar_values = atr(all_rows, self._positive_period(params, "period", 14))
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind="ATR",
                        pane="subpane",
                        points=points([{"value": value} for value in scalar_values]),
                    )
                )
            elif spec.kind == "MACD":
                fast = self._positive_period(params, "fast", 12)
                slow = self._positive_period(params, "slow", 26)
                signal = self._positive_period(params, "signal", 9)
                macd_values = macd(closes, fast, slow, signal)
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind="MACD",
                        pane="subpane",
                        points=points(
                            [{"macd": a, "signal": b, "histogram": c} for a, b, c in macd_values]
                        ),
                    )
                )
            elif spec.kind == "ICHIMOKU":
                ichimoku_values = ichimoku(
                    all_rows,
                    self._positive_period(params, "tenkan", 9),
                    self._positive_period(params, "kijun", 26),
                    self._positive_period(params, "senkou_b", 52),
                )
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="overlay",
                        points=points(
                            [
                                {"tenkan": a, "kijun": b, "senkou_a": c, "senkou_b": d}
                                for a, b, c, d in ichimoku_values
                            ]
                        ),
                    )
                )
            elif spec.kind == "PSAR":
                psar_values = parabolic_sar(
                    all_rows,
                    self._decimal_param(params, "step", "0.02"),
                    self._decimal_param(params, "max_step", "0.2"),
                )
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="overlay",
                        points=points([{"sar": a, "trend_dir": b} for a, b in psar_values]),
                    )
                )
            elif spec.kind == "ADX":
                adx_values = adx(all_rows, self._positive_period(params, "period", 14))
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="subpane",
                        points=points(
                            [{"adx": a, "plus_di": b, "minus_di": c} for a, b, c in adx_values]
                        ),
                    )
                )
            elif spec.kind == "STOCHASTIC":
                stochastic_values = stochastic(
                    all_rows,
                    self._positive_period(params, "k_period", 14),
                    self._positive_period(params, "d_period", 3),
                )
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="subpane",
                        points=points([{"k": a, "d": b} for a, b in stochastic_values]),
                    )
                )
            elif spec.kind == "OBV":
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="subpane",
                        points=points([{"obv": value} for value in obv(all_rows)]),
                    )
                )
            elif spec.kind == "DONCHIAN":
                donchian_values = donchian(all_rows, self._positive_period(params, "period", 20))
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="overlay",
                        points=points(
                            [{"upper": a, "middle": b, "lower": c} for a, b, c in donchian_values]
                        ),
                    )
                )
            else:
                issues.append(ChartDataIssue(code=f"{spec.kind}_UNAVAILABLE", series_id=sid))
                series.append(
                    IndicatorSeries(
                        id=sid,
                        kind=spec.kind,
                        pane="subpane",
                        points=points([{"value": None} for _ in all_rows]),
                    )
                )
        return IndicatorComputeResponse(
            ticker=body.ticker.upper(), timeframe=body.timeframe, series=series, data_issues=issues
        )

    def compare(
        self,
        ticker: str,
        benchmark: str,
        timeframe: Timeframe,
        mode: Literal["normalized_pct", "ratio"],
    ) -> CompareResponse:
        left = {row.ts: row.close for row in self._candles(ticker, timeframe, None, None)}
        right = {row.ts: row.close for row in self._candles(benchmark, timeframe, None, None)}
        common = sorted(left.keys() & right.keys())
        ratios = [left[ts] / right[ts] if right[ts] != ZERO else None for ts in common]
        first = next((value for value in ratios if value is not None and value != ZERO), None)
        values = (
            ratios
            if mode == "ratio"
            else [
                (value / first - Decimal("1")) * HUNDRED if value is not None and first else None
                for value in ratios
            ]
        )
        issues = [] if common else [ChartDataIssue(code="NO_COMMON_BARS")]
        return CompareResponse(
            ticker=ticker.upper(),
            benchmark=benchmark.upper(),
            timeframe=timeframe,
            mode=mode,
            points=[
                ComparePoint(ts=ts, value=value) for ts, value in zip(common, values, strict=True)
            ],
            data_issues=issues,
        )

    def vpvr(
        self,
        ticker: str,
        timeframe: Timeframe,
        from_ts: datetime | None,
        to_ts: datetime | None,
        bins: int,
    ) -> VpvrResponse:
        rows = self._candles(ticker, timeframe, from_ts, to_ts)
        total = sum((row.volume for row in rows), ZERO)
        if not rows or total <= ZERO:
            return VpvrResponse(
                bins=[],
                total_volume=max(total, ZERO),
                data_issues=[ChartDataIssue(code="NO_VOLUME")],
            )
        low, high = min(row.low for row in rows), max(row.high for row in rows)
        width = (high - low) / Decimal(bins) if high > low else Decimal("1")
        volumes = [ZERO] * bins
        buys = [ZERO] * bins
        for row in rows:
            idx = min(int((row.close - low) / width), bins - 1)
            volumes[idx] += row.volume
            span = row.high - row.low
            buy_share = (row.close - row.low) / span if span > ZERO else Decimal("0.5")
            buys[idx] += row.volume * buy_share
        poc = min((idx for idx, value in enumerate(volumes) if value == max(volumes)))
        selected = {poc}
        covered = volumes[poc]
        lo = hi = poc
        while covered / total < Decimal("0.70") and (lo > 0 or hi < bins - 1):
            lower = volumes[lo - 1] if lo > 0 else Decimal("-1")
            upper = volumes[hi + 1] if hi < bins - 1 else Decimal("-1")
            if lower >= upper:
                lo -= 1
                selected.add(lo)
                covered += volumes[lo]
            else:
                hi += 1
                selected.add(hi)
                covered += volumes[hi]
        result = []
        for idx in range(bins):
            pl = low + width * Decimal(idx)
            ph = pl + width
            result.append(
                VpvrBin(
                    price_low=pl,
                    price_high=ph,
                    price_mid=(pl + ph) / Decimal("2"),
                    volume=volumes[idx],
                    buy_volume_est=buys[idx],
                    sell_volume_est=volumes[idx] - buys[idx],
                    share_pct=volumes[idx] / total * HUNDRED,
                )
            )
        return VpvrResponse(
            bins=result,
            poc_price=result[poc].price_mid,
            val_price=result[min(selected)].price_low,
            vah_price=result[max(selected)].price_high,
            total_volume=total,
        )
