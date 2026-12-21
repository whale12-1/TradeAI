"""Pure Decimal domain models and rule evaluator for price and indicator alerts."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator

from src.domain.models import ZERO, DecimalModel
from src.domain.risk_engine import parse_strict_decimal

AlertRuleType = Literal[
    "price_above",
    "price_below",
    "change_pct_above",
    "iv_above",
    "vwap_cross",
    "rvol_above",
]
AlertTriggerMode = Literal["one_shot", "repeatable"]
AlertStatus = Literal["ACTIVE", "TRIGGERED", "DISABLED"]

VALID_RULE_TYPES: frozenset[str] = frozenset(
    {
        "price_above",
        "price_below",
        "change_pct_above",
        "iv_above",
        "vwap_cross",
        "rvol_above",
    }
)
VALID_TRIGGER_MODES: frozenset[str] = frozenset({"one_shot", "repeatable"})
VALID_ALERT_STATUSES: frozenset[str] = frozenset({"ACTIVE", "TRIGGERED", "DISABLED"})


class AlertCreateRequest(DecimalModel):
    """Payload to create a persistent price or indicator alert."""

    ticker: str
    rule_type: AlertRuleType
    threshold: Decimal | None = None
    mode: AlertTriggerMode = "one_shot"
    cooldown_sec: int = Field(default=300, ge=1, le=86400)
    note: str | None = None

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Тикер алерта не может быть пустым.")
        return value.strip().upper().lstrip("@")

    @field_validator("rule_type", mode="before")
    @classmethod
    def _normalize_rule_type(cls, value: Any) -> str:
        if isinstance(value, str):
            norm = value.strip().lower()
            if norm in VALID_RULE_TYPES:
                return norm
        return str(value)

    @field_validator("threshold", mode="before")
    @classmethod
    def _validate_threshold(cls, value: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name="threshold")


class AlertUpdateRequest(DecimalModel):
    """Partial update payload for an existing alert."""

    threshold: Decimal | None = None
    mode: AlertTriggerMode | None = None
    status: AlertStatus | None = None
    cooldown_sec: int | None = Field(default=None, ge=1, le=86400)
    note: str | None = None

    @field_validator("threshold", mode="before")
    @classmethod
    def _validate_threshold(cls, value: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name="threshold")


class AlertView(DecimalModel):
    """Persisted alert rule returned over REST."""

    id: str
    ticker: str
    rule_type: AlertRuleType
    threshold: Decimal | None = None
    mode: AlertTriggerMode
    status: AlertStatus
    cooldown_sec: int
    note: str | None = None
    trigger_count: int = 0
    last_triggered_at: datetime | None = None
    triggered_value: Decimal | None = None
    created_at: datetime
    updated_at: datetime


class AlertEventView(DecimalModel):
    """Triggered alert event emitted to SQLite history and WebSocket clients."""

    id: str
    alert_id: str
    ticker: str
    rule_type: AlertRuleType
    threshold: Decimal | None = None
    trigger_value: Decimal
    message: str
    triggered_at: datetime


def _fmt_plain(value: Decimal) -> str:
    return format(value.normalize() if value != ZERO else ZERO, "f")


def evaluate_alert_rule(
    rule_type: AlertRuleType,
    threshold: Decimal | None,
    *,
    ticker: str,
    last_price: Decimal | None,
    prev_price: Decimal | None = None,
    change_pct: Decimal | None = None,
    atm_iv_pct: Decimal | None = None,
    vwap: Decimal | None = None,
    rvol: Decimal | None = None,
) -> tuple[bool, Decimal | None, str]:
    """Evaluate a single alert condition strictly in ``Decimal``.

    Returns ``(triggered, trigger_value, message_ru)``.
    """
    sym = ticker.upper()
    if rule_type == "price_above":
        if last_price is None or threshold is None or last_price <= ZERO:
            return False, None, ""
        if last_price >= threshold:
            return (
                True,
                last_price,
                f"Алерт {sym}: цена {_fmt_plain(last_price)} ≥ {_fmt_plain(threshold)}",
            )
        return False, None, ""

    if rule_type == "price_below":
        if last_price is None or threshold is None or last_price <= ZERO:
            return False, None, ""
        if last_price <= threshold:
            return (
                True,
                last_price,
                f"Алерт {sym}: цена {_fmt_plain(last_price)} ≤ {_fmt_plain(threshold)}",
            )
        return False, None, ""

    if rule_type == "change_pct_above":
        if change_pct is None or threshold is None:
            return False, None, ""
        if change_pct >= threshold:
            return (
                True,
                change_pct,
                f"Алерт {sym}: изменение {_fmt_plain(change_pct)}% ≥ {_fmt_plain(threshold)}%",
            )
        return False, None, ""

    if rule_type == "iv_above":
        if atm_iv_pct is None or threshold is None or atm_iv_pct <= ZERO:
            return False, None, ""
        if atm_iv_pct >= threshold:
            return (
                True,
                atm_iv_pct,
                f"Алерт {sym}: ATM IV {_fmt_plain(atm_iv_pct)}% ≥ {_fmt_plain(threshold)}%",
            )
        return False, None, ""

    if rule_type == "vwap_cross":
        if last_price is None or vwap is None or last_price <= ZERO or vwap <= ZERO:
            return False, None, ""
        if prev_price is not None and prev_price > ZERO:
            crossed_up = prev_price < vwap <= last_price
            crossed_down = prev_price > vwap >= last_price
            if crossed_up:
                return (
                    True,
                    last_price,
                    f"Алерт {sym}: пересечение VWAP ({_fmt_plain(vwap)}) "
                    f"снизу вверх → {_fmt_plain(last_price)}",
                )
            if crossed_down:
                return (
                    True,
                    last_price,
                    f"Алерт {sym}: пересечение VWAP ({_fmt_plain(vwap)}) "
                    f"сверху вниз → {_fmt_plain(last_price)}",
                )
        return False, None, ""

    if rule_type == "rvol_above":
        if rvol is None or threshold is None:
            return False, None, ""
        if rvol >= threshold:
            return (
                True,
                rvol,
                f"Алерт {sym}: RVOL {_fmt_plain(rvol)}x ≥ {_fmt_plain(threshold)}x",
            )
        return False, None, ""

    return False, None, ""
