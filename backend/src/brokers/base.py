"""Unified broker adapter protocol, exceptions, and masked connection metadata."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Protocol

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


class BrokerAdapter(Protocol):
    """Unified contract implemented by Paper and T-Investments adapters."""

    @property
    def mode(self) -> BrokerMode: ...

    async def get_portfolio(self) -> PortfolioSummary: ...

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook: ...

    async def get_active_orders(self) -> list[ActiveOrder]: ...

    async def cancel_order(self, order_id: str) -> ActiveOrder | None: ...

    async def cancel_all_orders(self) -> int: ...

    async def place_order(self, order: OrderRequest) -> OrderResult: ...
