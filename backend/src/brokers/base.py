"""Unified broker adapter protocol, exceptions, and masked connection metadata."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from src.domain.margin_limits import MarginLimitsView
from src.domain.models import (
    ActiveOrder,
    BrokerMode,
    DecimalModel,
    Orderbook,
    OrderSide,
    OrderType,
    PortfolioSummary,
)


class BrokerError(Exception):
    """Base error raised by broker adapters."""


class ReadOnlyBrokerError(BrokerError):
    """Raised whenever a mutating trading action is attempted in read-only mode."""


class BrokerAuthError(BrokerError):
    """Raised when broker credentials are missing, invalid, or rejected."""


class FatFingerError(BrokerError):
    """Raised when an order violates pre-flight Fat-Finger price/notional limits."""

    code: str = "FAT_FINGER_REJECTED"


class BrokerConnectionInfo(DecimalModel):
    """Safe, non-secret broker connection metadata exposed to UI and SQLite."""

    mode: BrokerMode
    connected: bool = False
    account_id: str | None = None
    account_name: str | None = None
    token_masked: str = "не задан"
    is_sandbox: bool = False
    verified_at: datetime | None = None
    message: str | None = None


TimeInForce = Literal["DAY", "IOC", "FOK", "POST_ONLY"]
MaxLotsDataStatus = Literal["ok", "unavailable", "stale"]


class MaxLotsView(DecimalModel):
    """Broker-reported or exactly calculated order capacity and risk rates."""

    ticker: str
    account_id: str | None = None
    max_buy_lots: int | None = None
    max_sell_lots: int | None = None
    max_buy_margin_lots: int | None = None
    max_sell_margin_lots: int | None = None
    dlong: Decimal | None = None
    dshort: Decimal | None = None
    dlong_min: Decimal | None = None
    dshort_min: Decimal | None = None
    data_status: MaxLotsDataStatus = "unavailable"


AccountType = Literal["BROKER", "IIS", "SANDBOX", "PAPER", "OTHER"]
AccountStatus = Literal["OPEN", "CLOSED", "NEW", "UNKNOWN"]
AccountAccessLevel = Literal["FULL_ACCESS", "READ_ONLY", "NO_ACCESS", "UNKNOWN"]


class BrokerAccount(DecimalModel):
    """Safe broker account metadata exposed by the unified adapter contract."""

    account_id: str
    name: str
    account_type: AccountType = "OTHER"
    status: AccountStatus = "UNKNOWN"
    access_level: AccountAccessLevel = "UNKNOWN"
    is_active: bool = False
    opened_at: datetime | None = None


class OrderRequest(DecimalModel):
    """Validated order placement request passed to broker adapters."""

    ticker: str
    side: OrderSide
    lots: int
    order_type: OrderType = "MARKET"
    limit_price: Decimal | None = None
    price: Decimal | None = None
    diff_id: str | None = None
    client_order_id: str | None = None
    reduce_only: bool = False
    reference_price: Decimal | None = None
    time_in_force: TimeInForce = "DAY"


class OrderResult(DecimalModel):
    """Execution result returned by a broker adapter."""

    order_id: str
    ticker: str
    side: OrderSide
    lots: int
    quantity: int
    price: Decimal
    commission_rub: Decimal
    status: str
    executed_at: datetime


class ReplaceOrderResult(DecimalModel):
    """Result of atomically replacing one active LIMIT order."""

    previous_order_id: str
    order: ActiveOrder


class PositionActionLeg(DecimalModel):
    role: Literal["CLOSE", "OPEN", "STOP_LOSS", "TAKE_PROFIT"]
    order_id: str | None = None
    requested_lots: int
    filled_lots: int | None = None
    status: str
    reason_code: str | None = None


class PositionActionResult(DecimalModel):
    action_id: str
    action: Literal["CLOSE", "REVERSE", "BRACKET"]
    ticker: str
    mode: BrokerMode
    account_id: str | None = None
    status: str
    legs: list[PositionActionLeg]
    remaining_position_lots: int | None = None
    reason_code: str | None = None


StopOrderKind = Literal["STOP_LIMIT", "STOP_LOSS", "TAKE_PROFIT"]
TrailingIndentType = Literal["PRICE", "PERCENT"]


class StopOrderRequest(DecimalModel):
    """Validated server-side stop order request passed to broker adapters."""

    ticker: str
    side: OrderSide
    lots: int
    stop_order_type: StopOrderKind = "STOP_LIMIT"
    stop_price: Decimal
    price: Decimal | None = None
    trailing_indent: Decimal | None = None
    trailing_spread: Decimal | None = None
    indent_type: TrailingIndentType | None = None
    client_order_id: str | None = None
    expiration_type: str = "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL"


class StopOrderResult(DecimalModel):
    """Creation result returned after posting a broker server-side stop order."""

    stop_order_id: str
    ticker: str
    side: OrderSide
    stop_order_type: StopOrderKind
    lots: int
    quantity: int
    stop_price: Decimal
    limit_price: Decimal | None = None
    trailing_indent: Decimal | None = None
    trailing_spread: Decimal | None = None
    indent_type: TrailingIndentType | None = None
    status: str = "ACTIVE"
    execution_venue: Literal["BROKER_SERVER"] = "BROKER_SERVER"
    created_at: datetime


class BrokerStopOrder(DecimalModel):
    """Active server-side stop order reported by the broker."""

    id: str
    ticker: str
    side: OrderSide
    stop_order_type: StopOrderKind
    lots: int
    quantity: int
    lot_size: int = 1
    stop_price: Decimal
    limit_price: Decimal | None = None
    trailing_indent: Decimal | None = None
    trailing_spread: Decimal | None = None
    indent_type: TrailingIndentType | None = None
    status: str = "ACTIVE"
    execution_venue: Literal["BROKER_SERVER"] = "BROKER_SERVER"
    created_at: datetime


class BrokerAdapter(Protocol):
    """Unified contract implemented by Paper and T-Investments adapters."""

    @property
    def mode(self) -> BrokerMode: ...

    async def get_accounts(self) -> list[BrokerAccount]: ...

    async def select_account(self, account_id: str) -> BrokerAccount: ...

    async def get_margin_limits(self) -> MarginLimitsView: ...

    async def get_max_lots(
        self,
        ticker: str,
        price: Decimal | None,
        account_id: str | None = None,
    ) -> MaxLotsView: ...

    async def get_portfolio(self) -> PortfolioSummary: ...

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook: ...

    async def get_active_orders(self) -> list[ActiveOrder]: ...

    async def cancel_order(self, order_id: str) -> ActiveOrder | None: ...

    async def replace_order(
        self,
        order_id: str,
        *,
        new_price: Decimal,
        new_quantity: int,
        idempotency_key: str,
    ) -> ReplaceOrderResult | None: ...

    async def cancel_all_orders(self) -> int: ...

    async def get_stop_orders(self) -> list[BrokerStopOrder]: ...

    async def post_stop_order(self, order: StopOrderRequest) -> StopOrderResult: ...

    async def cancel_stop_order(self, stop_order_id: str) -> bool: ...

    async def cancel_all_stop_orders(self) -> int: ...

    async def place_order(self, order: OrderRequest) -> OrderResult: ...
