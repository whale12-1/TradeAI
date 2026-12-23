"""Bounded T-Invest JSON WebSocket stream with strict TLS and REST fallback telemetry."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, Literal

from websockets.asyncio.client import connect

from src.core.logging import redact_secrets
from src.core.tls import create_ssl_context
from src.domain.models import ActiveOrder, Orderbook, OrderbookLevel, TapePrint, q2

logger = logging.getLogger(__name__)

ConnectFactory = Callable[..., Any]
SleepFn = Callable[[float], Awaitable[None]]


def _quotation(value: Any) -> Decimal | None:
    if not isinstance(value, dict):
        return None
    try:
        return Decimal(str(value.get("units", 0))) + Decimal(str(value.get("nano", 0))) / Decimal(
            "1000000000"
        )
    except Exception:  # noqa: BLE001
        return None


class TInvestPushStream:
    """Supervises upstream market/order streams while exposing bounded latest-value caches."""

    def __init__(
        self,
        *,
        token: str,
        account_id: str | None,
        market_url: str,
        orders_url: str,
        connect_factory: ConnectFactory = connect,
        sleep: SleepFn = asyncio.sleep,
        max_tickers: int = 128,
    ) -> None:
        if not market_url.startswith("wss://") or not orders_url.startswith("wss://"):
            raise ValueError("T-Invest stream URLs must use wss://")
        self._token = token
        self._account_id = account_id
        self._market_url = market_url
        self._orders_url = orders_url
        self._connect = connect_factory
        self._sleep = sleep
        self._max_tickers = max(1, max_tickers)
        self._requested: dict[str, str] = {}
        self._orderbooks: dict[str, Orderbook] = {}
        self._tapes: dict[str, deque[TapePrint]] = {}
        self._orders: list[ActiveOrder] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = asyncio.Event()
        self.stream_connected = False
        self.stream_reconnects = 0
        self.last_fallback_reason: str | None = "STREAM_NOT_STARTED"

    def status(self) -> dict[str, Any]:
        return {
            "transport_mode": "grpc_stream" if self.stream_connected else "rest_polling",
            "stream_connected": self.stream_connected,
            "stream_reconnects": self.stream_reconnects,
            "last_fallback_reason": self.last_fallback_reason,
        }

    def request_ticker(self, ticker: str, instrument_id: str) -> None:
        symbol = ticker.upper().strip()
        if not symbol or not instrument_id:
            return
        if symbol not in self._requested and len(self._requested) >= self._max_tickers:
            oldest = next(iter(self._requested))
            self._requested.pop(oldest, None)
            self._orderbooks.pop(oldest, None)
            self._tapes.pop(oldest, None)
        self._requested[symbol] = instrument_id

    def get_orderbook(self, ticker: str) -> Orderbook | None:
        return self._orderbooks.get(ticker.upper().strip()) if self.stream_connected else None

    def get_tape(self, ticker: str, limit: int) -> list[TapePrint] | None:
        if not self.stream_connected:
            return None
        tape = self._tapes.get(ticker.upper().strip())
        return list(tape)[:limit] if tape is not None else None

    def get_orders(self) -> list[ActiveOrder] | None:
        return list(self._orders) if self.stream_connected else None

    async def start(self) -> None:
        if self._tasks:
            return
        self._stopping.clear()
        self._tasks = [
            asyncio.create_task(self._supervise_market(), name="tinvest-market-stream"),
            asyncio.create_task(self._supervise_orders(), name="tinvest-orders-stream"),
        ]

    async def aclose(self) -> None:
        self._stopping.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self.stream_connected = False

    async def _supervise_market(self) -> None:
        await self._supervise(self._market_url, self._consume_market, "MARKET_STREAM_UNAVAILABLE")

    async def _supervise_orders(self) -> None:
        await self._supervise(self._orders_url, self._consume_orders, "ORDERS_STREAM_UNAVAILABLE")

    async def _supervise(
        self,
        url: str,
        consumer: Callable[[Any], Awaitable[None]],
        fallback_code: str,
    ) -> None:
        attempt = 0
        while not self._stopping.is_set():
            try:
                ssl_context = create_ssl_context()
                async with self._connect(
                    url,
                    additional_headers={"Authorization": f"Bearer {self._token}"},
                    ssl=ssl_context,
                    max_queue=32,
                    max_size=2**20,
                    open_timeout=10,
                    ping_interval=20,
                    ping_timeout=20,
                ) as websocket:
                    attempt = 0
                    self.stream_connected = True
                    self.last_fallback_reason = None
                    await consumer(websocket)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.stream_connected = False
                self.last_fallback_reason = fallback_code
                self.stream_reconnects += 1
                attempt += 1
                logger.warning(
                    "T-Invest stream fallback (%s, %s)",
                    fallback_code,
                    redact_secrets(type(exc).__name__),
                )
                await self._sleep(min(30.0, float(2 ** min(attempt - 1, 5))))

    async def _consume_market(self, websocket: Any) -> None:
        await websocket.send(json.dumps(self._market_subscription()))
        async for raw in websocket:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                self._apply_market_payload(payload)

    async def _consume_orders(self, websocket: Any) -> None:
        if self._account_id:
            await websocket.send(json.dumps({"accounts": [self._account_id]}))
        async for raw in websocket:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                self._apply_order_payload(payload)

    def _market_subscription(self) -> dict[str, Any]:
        instruments = [
            {"instrumentId": instrument_id, "depth": 10}
            for instrument_id in self._requested.values()
        ]
        return {
            "subscribeOrderBookRequest": {
                "subscriptionAction": "SUBSCRIPTION_ACTION_SUBSCRIBE",
                "instruments": instruments,
            },
            "subscribeTradesRequest": {
                "subscriptionAction": "SUBSCRIPTION_ACTION_SUBSCRIBE",
                "instruments": [{"instrumentId": item["instrumentId"]} for item in instruments],
            },
        }

    def _symbol_for(self, instrument_id: str) -> str | None:
        return next((sym for sym, uid in self._requested.items() if uid == instrument_id), None)

    def _apply_market_payload(self, payload: dict[str, Any]) -> None:
        orderbook = payload.get("orderbook") or payload.get("orderBook")
        if isinstance(orderbook, dict):
            instrument_id = str(orderbook.get("instrumentUid") or orderbook.get("figi") or "")
            symbol = self._symbol_for(instrument_id)
            if symbol:
                bids = self._levels(orderbook.get("bids"))
                asks = self._levels(orderbook.get("asks"))
                self._orderbooks[symbol] = Orderbook(
                    ticker=symbol,
                    bids=bids,
                    asks=asks,
                    updated_at=self._event_time(orderbook),
                    source="tinvest_grpc_stream",
                )
        trade = payload.get("trade")
        if isinstance(trade, dict):
            instrument_id = str(trade.get("instrumentUid") or trade.get("figi") or "")
            symbol = self._symbol_for(instrument_id)
            price = _quotation(trade.get("price"))
            quantity = int(trade.get("quantity") or 0)
            if symbol and price is not None and quantity > 0:
                side: Literal["BUY", "SELL"] = (
                    "BUY" if str(trade.get("direction") or "").endswith("BUY") else "SELL"
                )
                tape = self._tapes.setdefault(symbol, deque(maxlen=30))
                tape.appendleft(
                    TapePrint(
                        ts=self._event_time(trade),
                        price=q2(price),
                        lots=quantity,
                        side=side,
                        notional_rub=q2(price * Decimal(quantity)),
                    )
                )

    @staticmethod
    def _event_time(payload: dict[str, Any]) -> Any:
        from datetime import UTC, datetime

        raw = payload.get("time") or payload.get("orderBookTime")
        if isinstance(raw, str):
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                pass
        return datetime.now(tz=UTC)

    @staticmethod
    def _levels(value: Any) -> list[OrderbookLevel]:
        rows = value if isinstance(value, list) else []
        result: list[OrderbookLevel] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            price = _quotation(row.get("price"))
            quantity = int(row.get("quantity") or 0)
            if price is not None and quantity > 0:
                result.append(
                    OrderbookLevel(
                        price=q2(price),
                        quantity=quantity,
                        total_rub=q2(price * Decimal(quantity)),
                    )
                )
        return result

    def _apply_order_payload(self, payload: dict[str, Any]) -> None:
        # Full order snapshots continue to come from REST. The stream is consumed to detect
        # connectivity and executions; unknown schema revisions intentionally trigger no mutation.
        if payload.get("ping") is not None or payload.get("orderTrades") is not None:
            return
