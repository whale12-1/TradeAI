"""Pure Decimal financial domain models, universe metadata, and calculations."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, field_serializer

TWO_DP = Decimal("0.01")
FOUR_DP = Decimal("0.0001")
ZERO = Decimal("0")
HUNDRED = Decimal("100")


class BrokerMode(StrEnum):
    PAPER = "paper"
    TINVEST_SANDBOX = "tinvest_sandbox"
    TINVEST_READONLY = "tinvest_readonly"
    TINVEST_LIVE = "tinvest_live"


class Timeframe(StrEnum):
    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"
    W1 = "1w"


AssetClass = Literal["stock", "futures", "index", "bond", "etf", "option"]
MoexEngine = Literal["stock", "futures"]
MoexMarket = Literal["shares", "forts", "index", "bonds", "options"]


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


OrderType = Literal["MARKET", "LIMIT"]
ActiveOrderStatus = Literal["ACTIVE", "PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED"]


def _serialize_decimals_plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, list):
        return [_serialize_decimals_plain(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_serialize_decimals_plain(item) for item in value)
    if isinstance(value, dict):
        return {k: _serialize_decimals_plain(v) for k, v in value.items()}
    return value


class DecimalModel(BaseModel):
    """Base Pydantic model that serializes Decimals as plain decimal strings."""

    model_config = ConfigDict(
        frozen=False,
        populate_by_name=True,
    )

    @field_serializer("*", mode="wrap", when_used="json")
    def _serialize_decimal_fields(
        self,
        value: Any,
        nxt: SerializerFunctionWrapHandler,
    ) -> Any:
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, list | tuple) and any(isinstance(v, Decimal) for v in value):
            return [_serialize_decimals_plain(v) for v in value]
        if isinstance(value, dict) and any(isinstance(v, Decimal) for v in value.values()):
            return {k: _serialize_decimals_plain(v) for k, v in value.items()}
        return nxt(value)


class TickerMeta(DecimalModel):
    ticker: str
    name: str
    sector: str
    lot_size: int = 1
    currency: str = "RUB"
    board: str = "TQBR"
    engine: MoexEngine = "stock"
    market: MoexMarket = "shares"
    asset_class: AssetClass = "stock"
    short_allowed: bool = False
    default_commission_pct: Decimal = Decimal("0.05")
    is_index: bool = False


class Candle(DecimalModel):
    ticker: str
    timeframe: Timeframe
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    ema20: Decimal | None = None
    ema50: Decimal | None = None


class Quote(DecimalModel):
    ticker: str
    name: str
    sector: str
    lot_size: int = 1
    last_price: Decimal | None = None
    prev_close: Decimal | None = None
    change_abs: Decimal | None = None
    change_pct: Decimal | None = None
    volume: Decimal | None = None
    updated_at: datetime
    is_index: bool = False
    asset_class: AssetClass = "stock"
    board: str = "TQBR"
    short_allowed: bool = False
    default_commission_pct: Decimal = Decimal("0.05")


class OrderbookLevel(DecimalModel):
    price: Decimal
    quantity: int
    total_rub: Decimal


class Orderbook(DecimalModel):
    ticker: str
    bids: list[OrderbookLevel]
    asks: list[OrderbookLevel]
    spread_abs: Decimal | None = None
    spread_pct: Decimal | None = None
    updated_at: datetime
    source: str = "simulated"
    price_limit_up: Decimal | None = None
    price_limit_down: Decimal | None = None
    price_limits_as_of: datetime | None = None


class TapePrint(DecimalModel):
    """Single anonymized print from the live trade tape (Time & Sales)."""

    ts: datetime
    price: Decimal
    lots: int
    side: Literal["BUY", "SELL"]
    notional_rub: Decimal


class ActiveOrder(DecimalModel):
    """Resting passive LIMIT order tracked by Paper or T-Invest broker."""

    id: str
    ticker: str
    ticker_name: str
    side: OrderSide
    order_type: OrderType = "LIMIT"
    lots: int
    quantity: int
    lot_size: int
    limit_price: Decimal
    reserved_cash_rub: Decimal = ZERO
    reserved_shares: int = 0
    status: ActiveOrderStatus = "ACTIVE"
    created_at: datetime
    updated_at: datetime
    filled_at: datetime | None = None
    cancelled_at: datetime | None = None
    diff_id: str | None = None


class OrderUpdateEvent(DecimalModel):
    """Real-time order lifecycle event broadcast over /ws/market."""

    event: Literal["PLACED", "PARTIAL", "FILLED", "CANCELLED", "REJECTED"]
    order_id: str
    ticker: str
    side: OrderSide
    order_type: OrderType = "LIMIT"
    lots: int
    quantity: int
    price: Decimal
    status: ActiveOrderStatus
    ts: datetime
    message: str | None = None


OrderPushStatus = Literal["ACTIVE", "PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED"]
OrderPushUpdateType = Literal["PLACED", "PARTIAL", "FILLED", "CANCELLED", "REJECTED"]


class OrderPushEvent(DecimalModel):
    """Normalised T-Invest order/trade push event parsed strictly into ``Decimal``."""

    order_id: str
    ticker: str
    side: OrderSide
    order_type: OrderType = "LIMIT"
    lots: int = 0
    lots_executed: int = 0
    price: Decimal = ZERO
    status: OrderPushStatus
    ts: datetime
    account_id: str | None = None
    trade_id: str | None = None
    execution_status: str | None = None
    message: str | None = None

    def dedup_key(self) -> str:
        """Stable dedup key so duplicate push frames and REST polls never re-alert."""
        if self.status == "PARTIALLY_FILLED":
            return f"order:{self.order_id}:{self.status}:{self.lots_executed}"
        return f"order:{self.order_id}:{self.status}"

    @property
    def update_event(self) -> OrderPushUpdateType:
        if self.status == "ACTIVE":
            return "PLACED"
        if self.status == "PARTIALLY_FILLED":
            return "PARTIAL"
        if self.status == "FILLED":
            return "FILLED"
        if self.status == "CANCELLED":
            return "CANCELLED"
        return "REJECTED"

    @property
    def update_status(self) -> ActiveOrderStatus:
        return self.status


class Position(DecimalModel):
    ticker: str
    name: str
    quantity: int
    lots: int
    lot_size: int
    avg_price: Decimal
    last_price: Decimal | None = None
    market_value: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    unrealized_pnl_pct: Decimal | None = None
    daily_pnl: Decimal | None = None


class PortfolioSummary(DecimalModel):
    broker_mode: BrokerMode
    account_id: str
    account_name: str
    cash_rub: Decimal
    positions_value_rub: Decimal
    total_equity_rub: Decimal
    daily_pnl_rub: Decimal
    daily_pnl_pct: Decimal
    unrealized_pnl_rub: Decimal
    commission_rate_pct: Decimal = Decimal("0.05")
    trading_halted: bool = False
    liquid_portfolio_rub: Decimal | None = None
    starting_margin_rub: Decimal = ZERO
    minimal_margin_rub: Decimal = ZERO
    free_margin_rub: Decimal | None = None
    leverage_ratio: Decimal = ZERO
    variation_margin_rub: Decimal = ZERO
    accrued_interest_rub: Decimal = ZERO
    margin_enabled: bool = False
    positions: list[Position] = Field(default_factory=list)
    updated_at: datetime


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def q4(value: Decimal) -> Decimal:
    return value.quantize(FOUR_DP, rounding=ROUND_HALF_UP)


def compute_change(
    last_price: Decimal | None,
    prev_close: Decimal | None,
) -> tuple[Decimal | None, Decimal | None]:
    """Return absolute and percentage price change using strict Decimal."""
    if last_price is None or prev_close is None or prev_close == ZERO:
        return None, None
    abs_chg = q2(last_price - prev_close)
    pct_chg = q2((last_price - prev_close) / prev_close * HUNDRED)
    return abs_chg, pct_chg


def compute_commission(notional: Decimal, rate_pct: Decimal = Decimal("0.05")) -> Decimal:
    """Compute commission for a trade notional using rate in percent (0.05 = 0.05%)."""
    if notional <= ZERO:
        return ZERO
    return q2(notional * rate_pct / HUNDRED)


def compute_position_metrics(
    quantity: int,
    avg_price: Decimal,
    last_price: Decimal | None,
    prev_close: Decimal | None = None,
    *,
    point_value: Decimal = Decimal("1"),
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    """Return (market_value, unrealized_pnl, unrealized_pnl_pct, daily_pnl)."""
    if last_price is None:
        return None, None, None, None
    qty = Decimal(quantity)
    market_value = q2(qty * last_price * point_value)
    cost_basis = qty * avg_price * point_value
    unrealized_pnl = q2(market_value - cost_basis)
    abs_cost_basis = abs(cost_basis)
    unrealized_pct = (
        q2(unrealized_pnl / abs_cost_basis * HUNDRED) if abs_cost_basis > ZERO else None
    )
    daily_pnl = (
        q2(qty * (last_price - prev_close) * point_value) if prev_close is not None else ZERO
    )
    return market_value, unrealized_pnl, unrealized_pct, daily_pnl


def compute_ema_series(values: list[Decimal], period: int) -> list[Decimal | None]:
    """Compute standard exponential moving average in pure Decimal."""
    if period <= 0 or not values:
        return [None] * len(values)
    result: list[Decimal | None] = [None] * len(values)
    if len(values) < period:
        return result
    multiplier = Decimal(2) / Decimal(period + 1)
    one_minus = Decimal(1) - multiplier
    seed = sum(values[:period], ZERO) / Decimal(period)
    result[period - 1] = q4(seed)
    prev = seed
    for idx in range(period, len(values)):
        ema = values[idx] * multiplier + prev * one_minus
        result[idx] = q4(ema)
        prev = ema
    return result


def compute_spread(
    bids: list[OrderbookLevel],
    asks: list[OrderbookLevel],
) -> tuple[Decimal | None, Decimal | None]:
    if not bids or not asks:
        return None, None
    best_bid = bids[0].price
    best_ask = asks[0].price
    spread_abs = q2(best_ask - best_bid)
    if best_bid <= ZERO:
        return spread_abs, None
    mid = (best_bid + best_ask) / Decimal(2)
    spread_pct = q4(spread_abs / mid * HUNDRED) if mid > ZERO else None
    return spread_abs, spread_pct
