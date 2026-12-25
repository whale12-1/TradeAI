"""Pure Decimal domain models and math for QUIK conditional & linked orders."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from src.domain.models import HUNDRED, ZERO, BrokerMode, DecimalModel, OrderSide, q2, q4

ExecutionVenue = Literal["LOCAL_TERMINAL", "BROKER_SERVER"]


class ConditionalOrderType(StrEnum):
    STOP_LIMIT = "STOP_LIMIT"
    STOP_LOSS = "STOP_LOSS"
    TAKE_PROFIT = "TAKE_PROFIT"
    OCO = "OCO"
    TRAILING_STOP = "TRAILING_STOP"
    TRAILING_TAKE_PROFIT = "TRAILING_TAKE_PROFIT"


class ConditionalOrderStatus(StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    TRIGGERED = "TRIGGERED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    CANCELLED_BY_OCO = "CANCELLED_BY_OCO"
    REJECTED = "REJECTED"


OcoLeg = Literal["TAKE_PROFIT", "STOP_LOSS"]

DEFAULT_PROTECTIVE_SPREAD_PCT = Decimal("0.20")
ONE = Decimal("1")
TEN = Decimal("10")


class ConditionalOrderView(DecimalModel):
    """Public serialized representation of a conditional or OCO order."""

    id: str
    broker_mode: BrokerMode
    ticker: str
    trigger_ticker: str | None = None
    ticker_name: str
    side: OrderSide
    order_type: ConditionalOrderType
    status: ConditionalOrderStatus
    lots: int
    quantity: int
    lot_size: int
    trigger_price: Decimal
    limit_price: Decimal
    protective_spread_pct: Decimal
    trail_offset_pct: Decimal | None = None
    trailing_indent: Decimal | None = None
    trailing_spread: Decimal | None = None
    indent_type: Literal["PRICE", "PERCENT"] | None = None
    peak_price: Decimal | None = None
    oco_group_id: str | None = None
    linked_order_id: str | None = None
    oco_leg: OcoLeg | None = None
    take_profit_price: Decimal | None = None
    stop_loss_price: Decimal | None = None
    estimated_notional_rub: Decimal
    estimated_commission_rub: Decimal
    max_slippage_rub: Decimal
    last_seen_price: Decimal | None = None
    executed_order_id: str | None = None
    executed_price: Decimal | None = None
    reason: str | None = None
    execution_venue: ExecutionVenue = "LOCAL_TERMINAL"
    broker_stop_order_id: str | None = None
    created_at: datetime
    updated_at: datetime
    triggered_at: datetime | None = None
    filled_at: datetime | None = None
    cancelled_at: datetime | None = None


def quantize_price(value: Decimal, reference_price: Decimal | None = None) -> Decimal:
    """Quantize price to 2 decimal places (4 dp for sub-10 RUB instruments)."""
    ref = reference_price if reference_price is not None else value
    if abs(ref) < TEN:
        return q4(value)
    return q2(value)


def compute_protective_limit_price(
    trigger_price: Decimal,
    side: OrderSide,
    protective_spread_pct: Decimal = DEFAULT_PROTECTIVE_SPREAD_PCT,
) -> Decimal:
    """Compute protective execution limit price from trigger price and spread (%).

    - ``BUY``: ``trigger_price * (1 + protective_spread_pct / 100)``
    - ``SELL``: ``trigger_price * (1 - protective_spread_pct / 100)``
    """
    if trigger_price <= ZERO:
        raise ValueError("Цена активации (trigger_price) должна быть > 0.")
    if protective_spread_pct < ZERO or protective_spread_pct >= Decimal("50"):
        raise ValueError("Защитный спред должен быть в диапазоне [0; 50)%.")
    factor = protective_spread_pct / HUNDRED
    raw_limit = (
        trigger_price * (ONE + factor) if side == OrderSide.BUY else trigger_price * (ONE - factor)
    )
    if raw_limit <= ZERO:
        raise ValueError("Расчётная лимитная цена получилась <= 0.")
    return quantize_price(raw_limit, trigger_price)


def compute_trailing_trigger(
    peak_price: Decimal,
    side: OrderSide,
    trail_offset_pct: Decimal,
) -> Decimal:
    """Compute trailing stop trigger price from peak/trough and offset (%).

    - ``SELL`` trailing stop follows price upward: ``peak_price * (1 - trail / 100)``.
    - ``BUY`` trailing stop follows price downward: ``peak_price * (1 + trail / 100)``.
    """
    if peak_price <= ZERO:
        raise ValueError("Опорная цена (peak_price) должна быть > 0.")
    if trail_offset_pct <= ZERO or trail_offset_pct >= Decimal("50"):
        raise ValueError("Отступ трейлинг-стопа должен быть в диапазоне (0; 50)%.")
    factor = trail_offset_pct / HUNDRED
    raw_trigger = (
        peak_price * (ONE - factor) if side == OrderSide.SELL else peak_price * (ONE + factor)
    )
    if raw_trigger <= ZERO:
        raise ValueError("Расчётная цена трейлинг-стопа получилась <= 0.")
    return quantize_price(raw_trigger, peak_price)


def advance_trailing_stop(
    side: OrderSide,
    current_peak: Decimal,
    last_price: Decimal,
    trail_offset_pct: Decimal,
    protective_spread_pct: Decimal,
) -> tuple[Decimal, Decimal, Decimal, bool]:
    """Ratchet trailing stop peak and trigger in the favorable direction only.

    Returns ``(new_peak, new_trigger, new_limit, ratcheted)``.
    """
    if side == OrderSide.SELL:
        should_ratchet = last_price > current_peak
    else:
        should_ratchet = last_price < current_peak

    if should_ratchet:
        new_peak = quantize_price(last_price, last_price)
        new_trigger = compute_trailing_trigger(new_peak, side, trail_offset_pct)
        new_limit = compute_protective_limit_price(new_trigger, side, protective_spread_pct)
        return new_peak, new_trigger, new_limit, True

    current_trigger = compute_trailing_trigger(current_peak, side, trail_offset_pct)
    current_limit = compute_protective_limit_price(current_trigger, side, protective_spread_pct)
    return current_peak, current_trigger, current_limit, False


def is_trigger_crossed(
    order_type: ConditionalOrderType,
    side: OrderSide,
    trigger_price: Decimal,
    last_price: Decimal,
    oco_leg: str | None = None,
) -> bool:
    """Return True when ``last_price`` activates the conditional order trigger."""
    if last_price <= ZERO or trigger_price <= ZERO:
        return False

    if order_type == ConditionalOrderType.OCO and oco_leg == "TAKE_PROFIT":
        if side == OrderSide.SELL:
            return last_price >= trigger_price
        return last_price <= trigger_price

    if order_type in (
        ConditionalOrderType.STOP_LIMIT,
        ConditionalOrderType.STOP_LOSS,
        ConditionalOrderType.TRAILING_STOP,
    ):
        if side == OrderSide.SELL:
            return last_price <= trigger_price
        return last_price >= trigger_price

    if order_type == ConditionalOrderType.TAKE_PROFIT:
        if side == OrderSide.SELL:
            return last_price >= trigger_price
        return last_price <= trigger_price

    # OCO STOP_LOSS leg follows standard stop semantics.
    if side == OrderSide.SELL:
        return last_price <= trigger_price
    return last_price >= trigger_price


def compute_conditional_estimates(
    trigger_price: Decimal,
    limit_price: Decimal,
    quantity: int,
    commission_rate_pct: Decimal = Decimal("0.05"),
) -> tuple[Decimal, Decimal, Decimal]:
    """Compute ``(estimated_notional_rub, estimated_commission_rub, max_slippage_rub)``."""
    qty = Decimal(max(quantity, 0))
    estimated_notional_rub = q2(limit_price * qty)
    estimated_commission_rub = (
        q2(estimated_notional_rub * commission_rate_pct / HUNDRED)
        if estimated_notional_rub > ZERO and commission_rate_pct > ZERO
        else ZERO
    )
    max_slippage_rub = q2(abs(limit_price - trigger_price) * qty)
    return estimated_notional_rub, estimated_commission_rub, max_slippage_rub
