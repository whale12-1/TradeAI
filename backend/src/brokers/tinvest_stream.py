"""Strict-TLS T-Invest push streaming transport (Stage 22-1).

Real-time server-push market data (last prices, orderbook depth, trade tape) and
order/trade state streams for the active account. Uses strict TLS via the shared
``create_ssl_context`` stack (OS ``truststore`` / CA bundle, certificate
verification always enabled) and prefers native HTTPS server-side streaming
(``httpx.AsyncClient.stream``) when an ``https://`` endpoint is configured,
alongside the JSON WebSocket gateway (``websockets``) used by ``wss://``
endpoints. No ``grpcio`` C-extensions.

All streamed prices, quantities, orderbook levels and fill amounts are parsed with
``parse_strict_decimal`` into pure ``Decimal`` domain models. Tokens and
authorization headers are never logged, even on disconnect/error paths.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import random
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx
from websockets.asyncio.client import connect

from src.core.logging import redact_secrets
from src.core.proxy import (
    ProxyConfigurationError,
    outbound_proxy_kwargs,
    outbound_websocket_proxy_kwargs,
)
from src.core.tls import create_ssl_context
from src.domain.models import (
    ZERO,
    ActiveOrder,
    BrokerMode,
    Orderbook,
    OrderbookLevel,
    OrderPushEvent,
    OrderPushStatus,
    OrderSide,
    TapePrint,
    compute_spread,
    q2,
)
from src.domain.risk_engine import parse_strict_decimal
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)

ConnectFactory = Callable[..., Any]
SleepFn = Callable[[float], Awaitable[None]]
ClockFn = Callable[[], datetime]
MonotonicFn = Callable[[], float]
JitterFn = Callable[[], float]

StreamKind = Literal["market", "orders"]

_NANO_SCALE = Decimal("1000000000")
_TAPE_MAX_LEN = 30
_MAX_ORDER_CACHE = 256
_MAX_SEEN_ORDER_KEYS = 4096
_MAX_LAST_ORDER_EVENTS = 64

_RESUBSCRIBE_SENTINEL = object()
_EOF_SENTINEL = object()


class _StreamClosedError(RuntimeError):
    """Upstream stream ended or was closed by the server."""


class _StreamStaleError(RuntimeError):
    """Read-idle / heartbeat watchdog detected a stale stream."""


class _ResubscribeReconnect(RuntimeError):
    """HTTPS server-side streaming must reconnect to change its subscription."""


class _StreamProxyUnsupportedError(RuntimeError):
    """Configured outbound proxy cannot be used for a ``wss://`` stream (fail closed)."""


class _InboxError:
    """Sanitized transport error delivered through a bounded stream inbox."""

    __slots__ = ("code",)

    def __init__(self, code: str) -> None:
        self.code = code


def _strict_quotation(value: Any, *, field_name: str = "quotation") -> Decimal | None:
    """Parse a T-Invest ``Quotation``/``MoneyValue`` dict strictly into ``Decimal``."""
    if not isinstance(value, dict):
        return None
    try:
        raw_units = value.get("units")
        raw_nano = value.get("nano")
        units = (
            ZERO
            if raw_units in (None, "")
            else parse_strict_decimal(raw_units, field_name=f"{field_name}.units")
        )
        nano = (
            ZERO
            if raw_nano in (None, "")
            else parse_strict_decimal(raw_nano, field_name=f"{field_name}.nano")
        )
    except ValueError:
        return None
    if units is None or nano is None:
        return None
    return units + nano / _NANO_SCALE


def _quotation(value: Any) -> Decimal | None:
    """Backward-compatible alias for strict quotation parsing."""
    return _strict_quotation(value)


def _strict_int(value: Any) -> int | None:
    """Parse an integral quantity strictly, rejecting floats and booleans."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        dec = parse_strict_decimal(value, field_name="quantity")
    except ValueError:
        return None
    if dec is None or dec != dec.to_integral_value():
        return None
    return int(dec)


def _map_order_status(raw: str) -> OrderPushStatus | None:
    """Map a T-Invest ``ExecutionReportStatus`` string to a canonical push status."""
    upper = raw.strip().upper()
    if not upper:
        return None
    if "REJECT" in upper:
        return "REJECTED"
    if "CANCEL" in upper:
        return "CANCELLED"
    if "PARTIAL" in upper:
        return "PARTIALLY_FILLED"
    if upper.endswith("_FILL") or upper in ("FILL", "FILLED"):
        return "FILLED"
    if "NEW" in upper or "ACTIVE" in upper or "APPROVED" in upper:
        return "ACTIVE"
    return None


def _parse_stream_time(raw: Any, fallback: datetime) -> datetime:
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return fallback
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return fallback


class _StreamChannel(Protocol):
    """Minimal bidirectional text-frame channel used by both transports."""

    needs_initial_subscribe: bool

    async def send_text(self, payload: str) -> None: ...

    def frames(self) -> AsyncIterator[str]: ...

    async def aclose(self) -> None: ...


class _WebSocketChannel:
    """Adapter around the ``websockets`` JSON gateway connection."""

    needs_initial_subscribe: bool = True

    def __init__(self, websocket: Any) -> None:
        self._websocket = websocket

    async def send_text(self, payload: str) -> None:
        await self._websocket.send(payload)

    async def frames(self) -> AsyncIterator[str]:
        async for raw in self._websocket:
            if isinstance(raw, bytes | bytearray):
                try:
                    yield raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
            else:
                yield str(raw)

    async def aclose(self) -> None:
        return None


class _HttpsStreamChannel:
    """Adapter around an ``httpx.AsyncClient.stream`` response body."""

    needs_initial_subscribe: bool = False

    def __init__(
        self,
        client: httpx.AsyncClient,
        response: httpx.Response,
        stream_cm: Any,
    ) -> None:
        self._client = client
        self._response = response
        self._stream_cm = stream_cm

    async def send_text(self, payload: str) -> None:
        raise _ResubscribeReconnect("HTTPS server-side stream re-subscribes by reconnecting.")

    async def frames(self) -> AsyncIterator[str]:
        async for line in self._response.aiter_lines():
            text = line.strip()
            if text:
                yield text

    async def aclose(self) -> None:
        try:
            await self._stream_cm.__aexit__(None, None, None)
        finally:
            await self._client.aclose()


class TInvestPushStream:
    """Supervises upstream market/order push streams with REST fallback telemetry."""

    def __init__(
        self,
        *,
        token: str,
        account_id: str | None,
        market_url: str,
        orders_url: str,
        connect_factory: ConnectFactory | None = None,
        sleep: SleepFn = asyncio.sleep,
        max_tickers: int = 128,
        on_last_price: Callable[[str, Decimal, datetime], Any] | None = None,
        on_orderbook: Callable[[Orderbook], Any] | None = None,
        on_tape: Callable[[str, TapePrint], Any] | None = None,
        on_order_event: Callable[[OrderPushEvent], Any] | None = None,
        on_recovered: Callable[[str], Any] | None = None,
        clock: ClockFn | None = None,
        monotonic: MonotonicFn | None = None,
        market_open: Callable[[], bool] | None = None,
        degrade_after_failures: int = 3,
        heartbeat_check_sec: float = 1.0,
        read_idle_timeout_sec: float = 60.0,
        base_backoff_sec: float = 1.0,
        max_backoff_sec: float = 30.0,
        jitter: JitterFn | None = None,
        inbox_maxsize: int = 256,
        http_timeout_sec: float = 10.0,
        mode: BrokerMode | None = None,
    ) -> None:
        cleaned_market = market_url.strip()
        cleaned_orders = orders_url.strip()
        if not cleaned_market.startswith(("wss://", "https://")) or not cleaned_orders.startswith(
            ("wss://", "https://")
        ):
            raise ValueError("T-Invest stream URLs must use wss:// or https:// (strict TLS).")
        self._token = token.strip()
        self._account_id = account_id
        self._market_url = cleaned_market
        self._orders_url = cleaned_orders
        self._connect: ConnectFactory = connect_factory or connect
        self._sleep = sleep
        self._max_tickers = max(1, int(max_tickers))
        self._clock: ClockFn = clock or (lambda: datetime.now(tz=UTC))
        self._monotonic: MonotonicFn = monotonic or time.monotonic
        self._market_open = market_open
        self._degrade_after_failures = max(1, int(degrade_after_failures))
        self._heartbeat_check_sec = max(0.01, float(heartbeat_check_sec))
        self._read_idle_timeout_sec = max(0.1, float(read_idle_timeout_sec))
        self._base_backoff_sec = max(0.1, float(base_backoff_sec))
        self._max_backoff_sec = max(self._base_backoff_sec, float(max_backoff_sec))
        self._jitter: JitterFn = jitter or random.random
        self._inbox_maxsize = max(8, int(inbox_maxsize))
        self._http_timeout_sec = max(1.0, float(http_timeout_sec))
        self._mode = mode

        self.on_last_price = on_last_price
        self.on_orderbook = on_orderbook
        self.on_tape = on_tape
        self.on_order_event = on_order_event
        self.on_recovered = on_recovered

        self._requested: dict[str, str] = {}
        self._orderbooks: dict[str, Orderbook] = {}
        self._tapes: dict[str, deque[TapePrint]] = {}
        self._last_prices: dict[str, Decimal] = {}
        self._orders: list[ActiveOrder] = []
        self._last_order_events: deque[OrderPushEvent] = deque(maxlen=_MAX_LAST_ORDER_EVENTS)
        self._seen_order_keys: dict[str, None] = {}
        self._seen_order_order: deque[str] = deque()

        self._tasks: list[asyncio.Task[None]] = []
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._stopping = asyncio.Event()
        self._closed = False
        self._subscribed_ids: set[str] = set()
        self._pending_resubscribe = False
        self._market_inbox: asyncio.Queue[object] | None = None
        self._orders_inbox: asyncio.Queue[object] | None = None
        self._market_failures = 0
        self._orders_failures = 0
        self._kind_error: dict[StreamKind, str | None] = {"market": None, "orders": None}
        self._frame_mono: dict[StreamKind, float] = {
            "market": self._monotonic(),
            "orders": self._monotonic(),
        }
        self._needs_recovery = False
        self._recovery_signaled = False

        self.stream_connected = False
        self.market_stream_connected = False
        self.orders_stream_connected = False
        self.last_push_ts_utc: datetime | None = None
        self.reconnect_count = 0
        self._fallback_reason: str | None = "STREAM_NOT_STARTED"
        self._last_error: str | None = None

    # ------------------------------------------------------------------ telemetry

    @property
    def stream_reconnects(self) -> int:
        return self.reconnect_count

    @stream_reconnects.setter
    def stream_reconnects(self, value: int) -> None:
        self.reconnect_count = int(value)

    @property
    def last_fallback_reason(self) -> str | None:
        return self._fallback_reason

    @last_fallback_reason.setter
    def last_fallback_reason(self, value: str | None) -> None:
        self._fallback_reason = value

    @property
    def fallback_reason(self) -> str | None:
        return self._fallback_reason

    @fallback_reason.setter
    def fallback_reason(self, value: str | None) -> None:
        self._fallback_reason = value

    @property
    def degraded(self) -> bool:
        """True when repeated push failures degraded transport to REST polling."""
        return (
            self._market_failures >= self._degrade_after_failures
            or self._orders_failures >= self._degrade_after_failures
        )

    @property
    def is_read_only(self) -> bool:
        return self._mode == BrokerMode.TINVEST_READONLY

    @property
    def account_id(self) -> str | None:
        return self._account_id

    @property
    def last_error(self) -> str | None:
        """Sanitized last transport error (never contains the bearer token)."""
        return self._last_error

    def status(self) -> dict[str, Any]:
        """Stage 20B legacy transport contract (kept verbatim for compatibility)."""
        connected = bool(self.stream_connected or self.market_stream_connected)
        return {
            "transport_mode": "grpc_stream" if connected else "rest_polling",
            "stream_connected": connected,
            "stream_reconnects": self.reconnect_count,
            "last_fallback_reason": self._fallback_reason,
        }

    def telemetry(self) -> dict[str, Any]:
        """Stage 22 truthful push transport telemetry."""
        market_ok = bool(self.market_stream_connected or self.stream_connected)
        orders_ok = bool(self.orders_stream_connected)
        return {
            "transport_mode": "push" if market_ok else "rest",
            "market_stream_connected": market_ok,
            "orders_stream_connected": orders_ok,
            "last_push_ts_utc": (
                self.last_push_ts_utc.isoformat() if self.last_push_ts_utc is not None else None
            ),
            "reconnect_count": self.reconnect_count,
            "fallback_reason": self._fallback_reason,
            "broker_degraded": self.degraded,
            "last_error": self._last_error,
            "read_only": self.is_read_only,
        }

    # ------------------------------------------------------------------ callbacks

    def set_last_price_callback(
        self, callback: Callable[[str, Decimal, datetime], Any] | None
    ) -> None:
        self.on_last_price = callback

    def set_orderbook_callback(self, callback: Callable[[Orderbook], Any] | None) -> None:
        self.on_orderbook = callback

    def set_tape_callback(self, callback: Callable[[str, TapePrint], Any] | None) -> None:
        self.on_tape = callback

    def set_order_event_callback(self, callback: Callable[[OrderPushEvent], Any] | None) -> None:
        self.on_order_event = callback

    def set_recovered_callback(self, callback: Callable[[str], Any] | None) -> None:
        self.on_recovered = callback

    # ------------------------------------------------------------------ subscriptions

    def request_ticker(self, ticker: str, instrument_id: str) -> None:
        """Register a watched/chart/DOM ticker with bounded FIFO eviction."""
        symbol = ticker.upper().strip()
        uid = instrument_id.strip()
        if not symbol or not uid:
            return
        if symbol in self._requested:
            if self._requested[symbol] == uid:
                return
            self._requested[symbol] = uid
            self._mark_resubscribe()
            return
        if len(self._requested) >= self._max_tickers:
            oldest = next(iter(self._requested), None)
            if oldest is not None:
                self._requested.pop(oldest, None)
                self._orderbooks.pop(oldest, None)
                self._tapes.pop(oldest, None)
                self._last_prices.pop(oldest, None)
        self._requested[symbol] = uid
        self._mark_resubscribe()

    def _mark_resubscribe(self) -> None:
        self._pending_resubscribe = True
        inbox = self._market_inbox
        if inbox is None:
            return
        if inbox.full():
            logger.debug("T-Invest market resubscribe signal coalesced (inbox full).")
            return
        inbox.put_nowait(_RESUBSCRIBE_SENTINEL)

    def _market_subscription(self) -> dict[str, Any]:
        ids = list(dict.fromkeys(self._requested.values()))
        return self._subscription_frame("SUBSCRIPTION_ACTION_SUBSCRIBE", ids)

    @staticmethod
    def _subscription_frame(action: str, ids: list[str]) -> dict[str, Any]:
        return {
            "subscribeOrderBookRequest": {
                "subscriptionAction": action,
                "instruments": [{"instrumentId": uid, "depth": 10} for uid in ids],
            },
            "subscribeTradesRequest": {
                "subscriptionAction": action,
                "instruments": [{"instrumentId": uid} for uid in ids],
            },
            "subscribeLastPriceRequest": {
                "subscriptionAction": action,
                "instruments": [{"instrumentId": uid} for uid in ids],
            },
        }

    def _orders_subscription(self) -> dict[str, Any]:
        return {"accounts": [self._account_id]} if self._account_id else {}

    def _symbol_for(self, instrument_id: str) -> str | None:
        return next((sym for sym, uid in self._requested.items() if uid == instrument_id), None)

    # ------------------------------------------------------------------ bounded getters

    def get_orderbook(self, ticker: str) -> Orderbook | None:
        if not (self.stream_connected or self.market_stream_connected):
            return None
        return self._orderbooks.get(ticker.upper().strip())

    def get_tape(self, ticker: str, limit: int) -> list[TapePrint] | None:
        if not (self.stream_connected or self.market_stream_connected):
            return None
        tape = self._tapes.get(ticker.upper().strip())
        return list(tape)[:limit] if tape is not None else None

    def get_last_price(self, ticker: str) -> Decimal | None:
        if not (self.stream_connected or self.market_stream_connected):
            return None
        return self._last_prices.get(ticker.upper().strip())

    def get_last_prices(self, tickers: list[str]) -> dict[str, Decimal]:
        if not (self.stream_connected or self.market_stream_connected):
            return {}
        result: dict[str, Decimal] = {}
        for raw in tickers:
            symbol = raw.upper().strip()
            price = self._last_prices.get(symbol)
            if price is not None and price > ZERO:
                result[symbol] = price
        return result

    def get_orders(self) -> list[ActiveOrder] | None:
        if not self.orders_stream_connected:
            return None
        return list(self._orders)

    def get_last_order_events(self) -> list[OrderPushEvent]:
        return list(self._last_order_events)

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        if self._closed or self._stopping.is_set() or self._tasks:
            return
        self._tasks = [
            asyncio.create_task(self._supervise_market(), name="tinvest-market-stream"),
            asyncio.create_task(self._supervise_orders(), name="tinvest-orders-stream"),
        ]

    def stop_now(self) -> None:
        """Synchronously request cancellation of every stream task (safe on mode switch)."""
        self._closed = True
        self._stopping.set()
        for task in list(self._tasks) + list(self._bg_tasks):
            if not task.done():
                task.cancel()

    async def aclose(self) -> None:
        self.stop_now()
        tasks = list(self._tasks) + list(self._bg_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._bg_tasks.clear()
        self.stream_connected = False
        self.market_stream_connected = False
        self.orders_stream_connected = False
        self._market_inbox = None
        self._orders_inbox = None
        self.on_last_price = None
        self.on_orderbook = None
        self.on_tape = None
        self.on_order_event = None
        self.on_recovered = None

    async def _supervise_market(self) -> None:
        await self._supervise("market", self._market_url, "MARKET_STREAM_UNAVAILABLE")

    async def _supervise_orders(self) -> None:
        await self._supervise("orders", self._orders_url, "ORDERS_STREAM_UNAVAILABLE")

    async def _supervise(
        self,
        kind: StreamKind,
        url: str,
        fallback_code: str,
    ) -> None:
        attempt = 0
        while not self._stopping.is_set():
            try:
                recovered = attempt > 0 or self._needs_recovery or self.degraded
                async with self._open_channel(kind, url) as channel:
                    attempt = 0
                    self._mark_connected(kind)
                    if recovered:
                        await self._signal_recovery(kind)
                    if kind == "market":
                        await self._consume_market(channel)
                    else:
                        await self._consume_orders(channel)
                    raise _StreamClosedError(f"{kind.upper()}_STREAM_CLOSED")
            except asyncio.CancelledError:
                raise
            except _ResubscribeReconnect:
                self._mark_disconnected(kind, None)
                continue
            except _StreamProxyUnsupportedError as exc:
                # Never fall back to a direct socket: stay on proxied HTTPS/REST polling.
                self._mark_disconnected(kind, "WSS_PROXY_UNSUPPORTED")
                attempt += 1
                self.reconnect_count += 1
                self._record_failure(kind, "WSS_PROXY_UNSUPPORTED", exc)
                delay = self._backoff_delay(attempt)
                logger.warning(
                    "T-Invest %s wss stream proxy unsupported (%s, attempt=%d): %s",
                    kind,
                    "WSS_PROXY_UNSUPPORTED",
                    attempt,
                    self._safe_error(exc),
                )
                await self._sleep(delay)
            except Exception as exc:  # noqa: BLE001
                self._mark_disconnected(kind, fallback_code)
                attempt += 1
                self.reconnect_count += 1
                self._record_failure(kind, fallback_code, exc)
                delay = self._backoff_delay(attempt)
                logger.warning(
                    "T-Invest %s stream fallback (%s, attempt=%d, delay=%.2fs): %s",
                    kind,
                    fallback_code,
                    attempt,
                    delay,
                    self._safe_error(exc),
                )
                await self._sleep(delay)

    # ------------------------------------------------------------------ resilience

    def _mark_connected(self, kind: StreamKind) -> None:
        if kind == "market":
            self.market_stream_connected = True
            self.stream_connected = True
            self._market_failures = 0
        else:
            self.orders_stream_connected = True
            self._orders_failures = 0
        self._frame_mono[kind] = self._monotonic()
        self._kind_error[kind] = None
        self._recompute_fallback()

    def _mark_disconnected(self, kind: StreamKind, reason: str | None) -> None:
        if kind == "market":
            self.market_stream_connected = False
            self.stream_connected = False
        else:
            self.orders_stream_connected = False
        if reason is not None:
            self._kind_error[kind] = reason
            self._needs_recovery = True
            self._recovery_signaled = False
        self._recompute_fallback()

    def _record_failure(self, kind: StreamKind, code: str, exc: BaseException) -> None:
        if kind == "market":
            self._market_failures += 1
        else:
            self._orders_failures += 1
        self._kind_error[kind] = code
        self._needs_recovery = True
        self._recovery_signaled = False
        self._last_error = self._safe_error(exc)
        self._recompute_fallback()

    def _recompute_fallback(self) -> None:
        market_error = self._kind_error["market"]
        orders_error = self._kind_error["orders"]
        if market_error is not None and not self.market_stream_connected:
            self._fallback_reason = market_error
            return
        if orders_error is not None and not self.orders_stream_connected:
            self._fallback_reason = orders_error
            return
        if self.market_stream_connected or self.orders_stream_connected or self.stream_connected:
            self._fallback_reason = None

    def _backoff_delay(self, attempt: int) -> float:
        exponent = min(max(attempt - 1, 0), 5)
        base = self._base_backoff_sec * float(2**exponent)
        try:
            factor = 0.85 + 0.30 * float(self._jitter())
        except Exception as exc:  # noqa: BLE001
            logger.debug("T-Invest jitter callback failed: %s", self._safe_error(exc))
            factor = 1.0
        return max(self._base_backoff_sec, min(self._max_backoff_sec, base * factor))

    def _safe_error(self, exc: BaseException) -> str:
        """Render an error string with the bearer token and secrets stripped."""
        raw = f"{type(exc).__name__}: {exc}"
        token = self._token
        if token and token in raw:
            raw = raw.replace(token, "[REDACTED]")
        return redact_secrets(raw)

    async def _signal_recovery(self, kind: str) -> None:
        self._needs_recovery = False
        if self._recovery_signaled:
            return
        self._recovery_signaled = True
        callback = self.on_recovered
        if callback is None:
            return
        try:
            result = callback(kind)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("T-Invest push recovery callback failed: %s", self._safe_error(exc))

    # ------------------------------------------------------------------ callbacks

    def _invoke(self, callback: Callable[..., Any] | None, *args: Any) -> None:
        if callback is None:
            return
        try:
            result = callback(*args)
        except Exception as exc:  # noqa: BLE001
            logger.warning("T-Invest push callback failed: %s", self._safe_error(exc))
            return
        if not inspect.isawaitable(result):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            close = getattr(result, "close", None)
            if callable(close):
                close()
            return
        task = loop.create_task(self._run_awaitable(result), name="tinvest-push-callback")
        self._bg_tasks.add(task)
        task.add_done_callback(self._on_bg_done)

    async def _run_awaitable(self, awaitable: Any) -> None:
        try:
            await awaitable
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("T-Invest push async callback failed: %s", self._safe_error(exc))

    def _on_bg_done(self, task: asyncio.Task[None]) -> None:
        self._bg_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("T-Invest push background task failed: %s", self._safe_error(exc))

    # ------------------------------------------------------------------ channels

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "x-app-name": "tradecursor.desktop",
        }

    @contextlib.asynccontextmanager
    async def _open_channel(self, kind: StreamKind, url: str) -> AsyncIterator[_StreamChannel]:
        initial = self._market_subscription() if kind == "market" else self._orders_subscription()
        if url.startswith("https://"):
            async with self._open_https_channel(url, initial) as channel:
                yield channel
            return
        try:
            proxy_kwargs = outbound_websocket_proxy_kwargs(url)
        except ProxyConfigurationError as exc:
            raise _StreamProxyUnsupportedError(str(exc)) from exc
        ssl_context = create_ssl_context()
        async with self._connect(
            url,
            additional_headers=self._headers(),
            ssl=ssl_context,
            max_queue=32,
            max_size=2**20,
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            **proxy_kwargs,
        ) as websocket:
            yield _WebSocketChannel(websocket)

    @contextlib.asynccontextmanager
    async def _open_https_channel(
        self, url: str, initial_payload: dict[str, Any]
    ) -> AsyncIterator[_StreamChannel]:
        client = httpx.AsyncClient(
            headers=self._headers(),
            verify=create_ssl_context(),
            timeout=httpx.Timeout(self._http_timeout_sec, read=None),
            follow_redirects=False,
            trust_env=False,
            **outbound_proxy_kwargs(url),
        )
        stream_cm: Any = client.stream("POST", url, json=initial_payload)
        try:
            response = await stream_cm.__aenter__()
        except BaseException:
            await client.aclose()
            raise
        if response.status_code >= 400:
            await stream_cm.__aexit__(None, None, None)
            await client.aclose()
            if response.status_code in (401, 403):
                raise _StreamClosedError("STREAM_AUTH_REJECTED")
            raise _StreamClosedError(f"STREAM_HTTP_{response.status_code}")
        channel = _HttpsStreamChannel(client, response, stream_cm)
        try:
            yield channel
        finally:
            await channel.aclose()

    async def _consume_market(self, channel: _StreamChannel) -> None:
        if channel.needs_initial_subscribe:
            await channel.send_text(json.dumps(self._market_subscription()))
        self._subscribed_ids = set(self._requested.values())
        self._pending_resubscribe = False
        inbox: asyncio.Queue[object] = asyncio.Queue(maxsize=self._inbox_maxsize)
        self._market_inbox = inbox
        pump = asyncio.create_task(
            self._pump_frames(channel, inbox, "market"), name="tinvest-market-reader"
        )
        try:
            while not self._stopping.is_set():
                if self._pending_resubscribe:
                    await self._flush_market_subscription(channel)
                try:
                    item = await asyncio.wait_for(inbox.get(), timeout=self._heartbeat_check_sec)
                except TimeoutError:
                    if self._read_idle_exceeded("market"):
                        raise _StreamStaleError("MARKET_STREAM_IDLE_TIMEOUT") from None
                    continue
                if item is _RESUBSCRIBE_SENTINEL:
                    await self._flush_market_subscription(channel)
                    continue
                if item is _EOF_SENTINEL:
                    raise _StreamClosedError("MARKET_STREAM_CLOSED")
                if isinstance(item, _InboxError):
                    raise _StreamClosedError(item.code)
                self._handle_market_text(str(item))
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            if self._market_inbox is inbox:
                self._market_inbox = None

    async def _consume_orders(self, channel: _StreamChannel) -> None:
        if self._account_id and channel.needs_initial_subscribe:
            await channel.send_text(json.dumps(self._orders_subscription()))
        inbox: asyncio.Queue[object] = asyncio.Queue(maxsize=self._inbox_maxsize)
        self._orders_inbox = inbox
        pump = asyncio.create_task(
            self._pump_frames(channel, inbox, "orders"), name="tinvest-orders-reader"
        )
        try:
            while not self._stopping.is_set():
                try:
                    item = await asyncio.wait_for(inbox.get(), timeout=self._heartbeat_check_sec)
                except TimeoutError:
                    if self._read_idle_exceeded("orders"):
                        raise _StreamStaleError("ORDERS_STREAM_IDLE_TIMEOUT") from None
                    continue
                if item is _EOF_SENTINEL:
                    raise _StreamClosedError("ORDERS_STREAM_CLOSED")
                if isinstance(item, _InboxError):
                    raise _StreamClosedError(item.code)
                self._handle_orders_text(str(item))
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            if self._orders_inbox is inbox:
                self._orders_inbox = None

    # ------------------------------------------------------------------ inbox / pump

    async def _pump_frames(
        self, channel: _StreamChannel, inbox: asyncio.Queue[object], kind: StreamKind
    ) -> None:
        try:
            async for text in channel.frames():
                self._touch_frame(kind)
                self._offer(inbox, text, kind)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._offer(inbox, _InboxError(self._safe_error(exc)), kind)
        else:
            self._offer(inbox, _EOF_SENTINEL, kind)

    def _offer(self, inbox: asyncio.Queue[object], item: object, kind: StreamKind) -> None:
        if inbox.full():
            try:
                inbox.get_nowait()
            except asyncio.QueueEmpty:
                logger.debug("T-Invest %s inbox overflow while empty.", kind)
        try:
            inbox.put_nowait(item)
        except asyncio.QueueFull:
            logger.debug("T-Invest %s inbox overflow; dropped stale frame.", kind)

    def _touch_frame(self, kind: StreamKind) -> None:
        self._frame_mono[kind] = self._monotonic()
        self.last_push_ts_utc = self._clock()

    def _read_idle_exceeded(self, kind: StreamKind) -> bool:
        if self._market_open is not None and not self._market_open():
            # Never churn reconnects while the exchange is closed.
            self._frame_mono[kind] = self._monotonic()
            return False
        last = self._frame_mono.get(kind, 0.0)
        return (self._monotonic() - last) >= self._read_idle_timeout_sec

    async def _flush_market_subscription(self, channel: _StreamChannel) -> None:
        self._pending_resubscribe = False
        desired = set(self._requested.values())
        added = sorted(desired - self._subscribed_ids)
        removed = sorted(self._subscribed_ids - desired)
        if not added and not removed:
            return
        for action, ids in (
            ("SUBSCRIPTION_ACTION_SUBSCRIBE", added),
            ("SUBSCRIPTION_ACTION_UNSUBSCRIBE", removed),
        ):
            if not ids:
                continue
            frame = self._subscription_frame(action, ids)
            await channel.send_text(json.dumps(frame))
        self._subscribed_ids = desired
        logger.debug(
            "T-Invest market push subscription updated (+%d / -%d)", len(added), len(removed)
        )

    def _bounded_put(self, cache: dict[str, Any], key: str, value: Any) -> None:
        if key in cache:
            cache[key] = value
            return
        if len(cache) >= self._max_tickers:
            oldest = next(iter(cache), None)
            if oldest is not None:
                cache.pop(oldest, None)
        cache[key] = value

    # ------------------------------------------------------------------ market frames

    def _handle_market_text(self, text: str) -> None:
        payload = self._parse_frame(text, "market")
        if isinstance(payload, dict):
            self._apply_market_payload(payload)

    def _handle_orders_text(self, text: str) -> None:
        payload = self._parse_frame(text, "orders")
        if isinstance(payload, dict):
            self._apply_order_payload(payload)

    def _parse_frame(self, text: str, kind: StreamKind) -> Any:
        if not text.strip():
            return None
        try:
            return json.loads(text)
        except ValueError as exc:
            logger.debug(
                "Ignoring malformed T-Invest %s push frame: %s", kind, self._safe_error(exc)
            )
            return None

    def _event_time(self, payload: dict[str, Any]) -> datetime:
        raw = payload.get("time") or payload.get("orderBookTime") or payload.get("tradeTime")
        return _parse_stream_time(raw, self._clock())

    def _levels(self, value: Any) -> list[OrderbookLevel]:
        rows = value if isinstance(value, list) else []
        result: list[OrderbookLevel] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            price = _strict_quotation(row.get("price"))
            quantity = _strict_int(row.get("quantity"))
            if price is None or price <= ZERO or quantity is None or quantity <= 0:
                continue
            result.append(
                OrderbookLevel(
                    price=q2(price),
                    quantity=quantity,
                    total_rub=q2(price * Decimal(quantity)),
                )
            )
        return result

    def _apply_market_payload(self, payload: dict[str, Any]) -> None:
        if payload.get("ping") is not None:
            self.last_push_ts_utc = self._clock()
            return
        applied = False
        orderbook = payload.get("orderbook") or payload.get("orderBook")
        if isinstance(orderbook, dict):
            self._apply_orderbook_frame(orderbook)
            applied = True
        trade = payload.get("trade")
        if isinstance(trade, dict):
            self._apply_trade_frame(trade)
            applied = True
        trades = payload.get("trades")
        if isinstance(trades, list):
            for entry in trades:
                if isinstance(entry, dict):
                    self._apply_trade_frame(entry)
                    applied = True
        last_price = payload.get("lastPrice") or payload.get("last_price")
        if isinstance(last_price, dict):
            self._apply_last_price_frame(last_price)
            applied = True
        if applied:
            self.last_push_ts_utc = self._clock()

    def _resolve_market_symbol(self, raw: dict[str, Any]) -> str | None:
        uid = str(raw.get("instrumentUid") or raw.get("instrumentId") or raw.get("figi") or "")
        symbol = self._symbol_for(uid) if uid else None
        if symbol is not None:
            return symbol
        explicit = str(raw.get("ticker") or "").upper().strip()
        if explicit and explicit in self._requested:
            return explicit
        return None

    def _apply_orderbook_frame(self, raw: dict[str, Any]) -> None:
        symbol = self._resolve_market_symbol(raw)
        if symbol is None:
            return
        bids = self._levels(raw.get("bids"))
        asks = self._levels(raw.get("asks"))
        spread_abs, spread_pct = compute_spread(bids, asks)
        orderbook = Orderbook(
            ticker=symbol,
            bids=bids,
            asks=asks,
            spread_abs=spread_abs,
            spread_pct=spread_pct,
            updated_at=self._event_time(raw),
            source="tinvest_grpc_stream",
        )
        self._bounded_put(self._orderbooks, symbol, orderbook)
        self._invoke(self.on_orderbook, orderbook)

    def _apply_trade_frame(self, raw: dict[str, Any]) -> None:
        symbol = self._resolve_market_symbol(raw)
        if symbol is None:
            return
        price = _strict_quotation(raw.get("price"))
        quantity = _strict_int(raw.get("quantity"))
        if price is None or price <= ZERO or quantity is None or quantity <= 0:
            return
        direction = str(raw.get("direction") or "").upper()
        side: Literal["BUY", "SELL"] = "SELL" if "SELL" in direction else "BUY"
        print_row = TapePrint(
            ts=self._event_time(raw),
            price=q2(price),
            lots=quantity,
            side=side,
            notional_rub=q2(price * Decimal(quantity)),
        )
        tape = self._tapes.get(symbol)
        if tape is None:
            tape = deque(maxlen=_TAPE_MAX_LEN)
            self._bounded_put(self._tapes, symbol, tape)
        tape.appendleft(print_row)
        self._invoke(self.on_tape, symbol, print_row)

    def _apply_last_price_frame(self, raw: dict[str, Any]) -> None:
        symbol = self._resolve_market_symbol(raw)
        if symbol is None:
            return
        price = _strict_quotation(raw.get("price"))
        if price is None or price <= ZERO:
            return
        self._bounded_put(self._last_prices, symbol, price)
        self._invoke(self.on_last_price, symbol, price, self._event_time(raw))

    # ------------------------------------------------------------------ order/trade frames

    def _apply_order_payload(self, payload: dict[str, Any]) -> list[OrderPushEvent]:
        if payload.get("ping") is not None:
            self.last_push_ts_utc = self._clock()
            return []
        events: list[OrderPushEvent] = []
        state_raw = payload.get("orderState")
        if isinstance(state_raw, dict):
            state_event = self._parse_order_state(state_raw)
            if state_event is not None:
                events.append(state_event)
        trade_raw = payload.get("orderTrade") or payload.get("orderTrades")
        if isinstance(trade_raw, dict):
            events.extend(self._parse_order_trades(trade_raw))
        elif isinstance(trade_raw, list):
            for entry in trade_raw:
                if isinstance(entry, dict):
                    events.extend(self._parse_order_trades(entry))
        if events:
            self.last_push_ts_utc = self._clock()
        for event in events:
            self._emit_order_event(event)
        return events

    def _order_symbol(self, raw: dict[str, Any]) -> str:
        uid = str(raw.get("instrumentUid") or raw.get("instrumentId") or raw.get("figi") or "")
        if uid:
            symbol = self._symbol_for(uid)
            if symbol is not None:
                return symbol
        explicit = str(raw.get("ticker") or "").upper().strip()
        return explicit or uid.upper() or "UNKNOWN"

    @staticmethod
    def _order_side(raw: dict[str, Any]) -> OrderSide:
        direction = str(raw.get("direction") or "").upper()
        return OrderSide.SELL if "SELL" in direction else OrderSide.BUY

    @staticmethod
    def _order_type(raw: dict[str, Any]) -> Literal["MARKET", "LIMIT"]:
        raw_type = str(raw.get("orderType") or "").upper()
        return "MARKET" if "MARKET" in raw_type else "LIMIT"

    def _parse_order_state(self, raw: dict[str, Any]) -> OrderPushEvent | None:
        order_id = str(raw.get("orderId") or raw.get("order_id") or "").strip()
        if not order_id:
            return None
        raw_status = str(raw.get("executionReportStatus") or raw.get("status") or "")
        status = _map_order_status(raw_status)
        if status is None:
            return None
        lots = _strict_int(raw.get("lotsRequested")) or _strict_int(raw.get("quantity")) or 0
        executed_raw = raw.get("lotsExecuted")
        if executed_raw is None:
            lots_executed = lots if status == "FILLED" else 0
        else:
            lots_executed = _strict_int(executed_raw) or 0
        price = (
            _strict_quotation(
                raw.get("initialOrderPrice")
                or raw.get("price")
                or raw.get("executedOrderPrice")
                or raw.get("averagePositionPrice")
            )
            or ZERO
        )
        timestamp = _parse_stream_time(
            raw.get("orderDate") or raw.get("createdAt") or raw.get("time"),
            self._clock(),
        )
        return OrderPushEvent(
            order_id=order_id,
            ticker=self._order_symbol(raw),
            side=self._order_side(raw),
            order_type=self._order_type(raw),
            lots=lots,
            lots_executed=lots_executed,
            price=price,
            status=status,
            ts=timestamp,
            account_id=str(raw.get("accountId") or self._account_id or "") or None,
            execution_status=raw_status.strip().upper() or None,
        )

    def _parse_order_trades(self, raw: dict[str, Any]) -> list[OrderPushEvent]:
        order_id = str(raw.get("orderId") or raw.get("order_id") or "").strip()
        if not order_id:
            return []
        trades = raw.get("trades")
        entries: list[dict[str, Any]]
        if isinstance(trades, list):
            entries = [entry for entry in trades if isinstance(entry, dict)]
        else:
            entries = [raw]
        timestamp_fallback = _parse_stream_time(
            raw.get("tradeTime") or raw.get("time"), self._clock()
        )
        events: list[OrderPushEvent] = []
        for index, entry in enumerate(entries):
            price = _strict_quotation(entry.get("price"))
            quantity = _strict_int(entry.get("quantity"))
            if price is None or price <= ZERO or quantity is None or quantity <= 0:
                continue
            trade_time = _parse_stream_time(
                entry.get("tradeTime") or entry.get("time"), timestamp_fallback
            )
            trade_id = str(
                entry.get("tradeId")
                or entry.get("trade_id")
                or f"{order_id}:{trade_time.isoformat()}:{index}"
            )
            merged = {**raw, **entry}
            events.append(
                OrderPushEvent(
                    order_id=order_id,
                    ticker=self._order_symbol(merged),
                    side=self._order_side(merged),
                    order_type=self._order_type(merged),
                    lots=quantity,
                    lots_executed=quantity,
                    price=price,
                    status="FILLED",
                    ts=trade_time,
                    account_id=str(merged.get("accountId") or self._account_id or "") or None,
                    trade_id=trade_id,
                    execution_status="EXECUTION_REPORT_STATUS_FILL",
                )
            )
        return events

    def _emit_order_event(self, event: OrderPushEvent) -> None:
        key = event.dedup_key()
        if key in self._seen_order_keys:
            return
        self._remember_order_key(key)
        self._update_local_orders(event)
        self._last_order_events.append(event)
        self._invoke(self.on_order_event, event)

    def _remember_order_key(self, key: str) -> None:
        self._seen_order_keys[key] = None
        self._seen_order_order.append(key)
        while len(self._seen_order_order) > _MAX_SEEN_ORDER_KEYS:
            oldest = self._seen_order_order.popleft()
            self._seen_order_keys.pop(oldest, None)

    def _update_local_orders(self, event: OrderPushEvent) -> None:
        if event.status in ("FILLED", "CANCELLED", "REJECTED"):
            self._orders = [order for order in self._orders if order.id != event.order_id]
            return
        meta = DEFAULT_TICKER_META.get(event.ticker)
        lot_size = meta.lot_size if meta is not None else 1
        existing = next((order for order in self._orders if order.id == event.order_id), None)
        lots = max(event.lots, 1)
        updated = ActiveOrder(
            id=event.order_id,
            ticker=event.ticker,
            ticker_name=meta.name if meta is not None else event.ticker,
            side=event.side,
            order_type=event.order_type,
            lots=lots,
            quantity=lots * lot_size,
            lot_size=lot_size,
            limit_price=q2(event.price),
            reserved_cash_rub=ZERO,
            reserved_shares=0,
            status="ACTIVE" if event.status == "ACTIVE" else "PARTIALLY_FILLED",
            created_at=existing.created_at if existing is not None else event.ts,
            updated_at=event.ts,
            diff_id=existing.diff_id if existing is not None else None,
        )
        if existing is not None:
            self._orders = [
                updated if order.id == event.order_id else order for order in self._orders
            ]
            return
        if len(self._orders) >= _MAX_ORDER_CACHE:
            self._orders.pop(0)
        self._orders.append(updated)
