"""Stage 22-1 deterministic push transport tests (zero live network calls)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from src.brokers.base import BrokerError, OrderResult
from src.brokers.tinvest_stream import TInvestPushStream
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.quik_store import init_quik_db
from src.db.sqlite import (
    OrderDiffRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import (
    BrokerMode,
    Orderbook,
    OrderSide,
    PortfolioSummary,
)
from src.services.market_hub import MarketHub, TInvestAdaptiveStreamProvider
from src.services.notifications import NotificationService
from src.services.reconciliation import ReconciliationService

FIXED_NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
MARKET_URL = "wss://example.test/market"
ORDERS_URL = "wss://example.test/orders"
TEST_TOKEN = "t.SUPER_SECRET_TOKEN_987654321"


class FakeWebSocket:
    """Deterministic async-iterable socket with scripted frames."""

    def __init__(self, frames: list[str] | None = None, *, hang: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self._frames: list[str] = list(frames or [])
        self._hang = hang
        self._wake = asyncio.Event()
        self.closed = False

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    def feed(self, frame: str) -> None:
        self._frames.append(frame)
        self._wake.set()

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> str:
        while True:
            if self._frames:
                return self._frames.pop(0)
            if not self._hang or self.closed:
                raise StopAsyncIteration
            self._wake.clear()
            await self._wake.wait()

    async def close(self) -> None:
        self.closed = True
        self._wake.set()


class FakeConnectFactory:
    """Per-URL scripts of sockets or failures, deterministic and offline."""

    def __init__(self, scripts: dict[str, list[Any]]) -> None:
        self._scripts = {url: list(items) for url, items in scripts.items()}
        self.calls: list[str] = []
        self.web_sockets: list[FakeWebSocket] = []

    def __call__(self, url: str, **kwargs: Any) -> _FakeConnectCM:
        return _FakeConnectCM(self, url, kwargs)

    def _next(self, url: str) -> tuple[str, Any]:
        script = self._scripts.get(url)
        if script:
            item: tuple[str, Any] = script.pop(0)
            return item
        return ("hang", None)


class _FakeConnectCM:
    def __init__(self, factory: FakeConnectFactory, url: str, kwargs: dict[str, Any]) -> None:
        self._factory = factory
        self._url = url
        self.kwargs = kwargs
        self._websocket: FakeWebSocket | None = None

    async def __aenter__(self) -> FakeWebSocket:
        self._factory.calls.append(self._url)
        kind, payload = self._factory._next(self._url)
        if kind == "raise":
            raise payload
        if kind == "ws":
            self._websocket = payload
        else:
            self._websocket = FakeWebSocket(hang=True)
        self._factory.web_sockets.append(self._websocket)
        return self._websocket

    async def __aexit__(self, *exc: Any) -> bool:
        if self._websocket is not None:
            await self._websocket.close()
        return False


async def _wait_for(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.005)


def _make_stream(
    factory: FakeConnectFactory,
    *,
    delays: list[float] | None = None,
    sleep_sec: float = 0.0,
    token: str = TEST_TOKEN,
    max_tickers: int = 8,
    on_last_price: Callable[..., Any] | None = None,
    on_orderbook: Callable[..., Any] | None = None,
    on_tape: Callable[..., Any] | None = None,
    on_order_event: Callable[..., Any] | None = None,
    on_recovered: Callable[..., Any] | None = None,
    mode: BrokerMode | None = None,
    market_open: bool = True,
    monotonic_value: list[float] | None = None,
    read_idle_timeout_sec: float = 60.0,
) -> TInvestPushStream:
    recorded: list[float] = delays if delays is not None else []
    clock_source = monotonic_value if monotonic_value is not None else [100.0]

    async def _fake_sleep(delay: float) -> None:
        recorded.append(delay)
        if sleep_sec > 0:
            await asyncio.sleep(sleep_sec)
        else:
            await asyncio.sleep(0)

    return TInvestPushStream(
        token=token,
        account_id="acc-1",
        market_url=MARKET_URL,
        orders_url=ORDERS_URL,
        connect_factory=factory,
        sleep=_fake_sleep,
        max_tickers=max_tickers,
        on_last_price=on_last_price,
        on_orderbook=on_orderbook,
        on_tape=on_tape,
        on_order_event=on_order_event,
        on_recovered=on_recovered,
        clock=lambda: FIXED_NOW,
        monotonic=lambda: clock_source[0],
        market_open=lambda: market_open,
        heartbeat_check_sec=0.02,
        read_idle_timeout_sec=read_idle_timeout_sec,
        jitter=lambda: 0.5,
        inbox_maxsize=32,
        mode=mode,
    )


def _hub_and_notifications(tmp_path: Path) -> tuple[MarketHub, NotificationService, Any]:
    engine = create_sqlite_engine(tmp_path / "stage22.db")
    init_sqlite_db(engine)
    init_quik_db(engine)
    init_bot_db(engine)
    session_factory = make_session_factory(engine)
    settings = Settings(data_dir=tmp_path / "data")
    hub = MarketHub(
        settings=settings,
        session_factory=session_factory,
        market_store=MarketStore(tmp_path / "market"),
        moex_client=None,  # type: ignore[arg-type]
        vault=InMemoryVault(),
        allow_live_moex=False,
        clock=lambda: FIXED_NOW,
    )
    notifications = NotificationService(
        session_factory,
        InMemoryVault(),
        market_hub=hub,
        clock=lambda: FIXED_NOW,
    )
    hub.set_notification_service(notifications)
    return hub, notifications, session_factory


class _FakeRestAdapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def find_instrument(self, symbol: str) -> tuple[str, int]:
        self.calls.append(("find", symbol))
        return ("uid-sber", 10)

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        self.calls.append(("orderbook", ticker))
        return Orderbook(
            ticker=ticker,
            bids=[],
            asks=[],
            updated_at=FIXED_NOW,
            source="tinvest_live",
        )

    async def get_last_trades(self, ticker: str, *, limit: int = 30) -> list[Any]:
        self.calls.append(("trades", ticker))
        return []

    async def get_active_orders(self) -> list[Any]:
        self.calls.append(("orders", ""))
        return []

    async def get_last_prices(self, tickers: list[str]) -> dict[str, Decimal]:
        self.calls.append(("prices", ",".join(tickers)))
        return {ticker: Decimal("300.00") for ticker in tickers}


class _ReadOnlyFakeBroker:
    """Read-only broker double proving reconciliation never re-submits orders."""

    mode = BrokerMode.TINVEST_READONLY
    account_id = "acc-ro"
    account_name = "Read-Only"

    def __init__(self) -> None:
        self.place_calls = 0
        self.cancel_calls = 0

    async def get_portfolio(self) -> PortfolioSummary:
        return PortfolioSummary(
            broker_mode=BrokerMode.TINVEST_READONLY,
            account_id="acc-ro",
            account_name="Read-Only",
            cash_rub=Decimal("100000.00"),
            positions_value_rub=Decimal("0.00"),
            total_equity_rub=Decimal("100000.00"),
            daily_pnl_rub=Decimal("0.00"),
            daily_pnl_pct=Decimal("0.00"),
            unrealized_pnl_rub=Decimal("0.00"),
            updated_at=FIXED_NOW,
        )

    async def get_active_orders(self) -> list[Any]:
        return []

    async def get_stop_orders(self) -> list[Any]:
        return []

    async def place_order(self, *args: Any, **kwargs: Any) -> Any:
        self.place_calls += 1
        raise BrokerError("Reconciliation must never re-submit orders")

    async def cancel_order(self, *args: Any, **kwargs: Any) -> Any:
        self.cancel_calls += 1
        raise BrokerError("Reconciliation must never cancel orders")


@pytest.mark.asyncio
async def test_market_push_frames_parse_decimal_and_resubscribe_dynamically() -> None:
    prices: list[tuple[str, Decimal, datetime]] = []
    orderbooks: list[Orderbook] = []
    tapes: list[tuple[str, str, str]] = []
    frames = [
        json.dumps(
            {
                "lastPrice": {
                    "instrumentUid": "uid-sber",
                    "price": {"units": "300", "nano": 250000000},
                    "time": "2026-12-24T11:59:59Z",
                }
            }
        ),
        json.dumps(
            {
                "orderbook": {
                    "instrumentUid": "uid-sber",
                    "bids": [
                        {"price": {"units": "300", "nano": 0}, "quantity": "2"},
                        {"price": {"units": "299", "nano": 500000000}, "quantity": "4"},
                    ],
                    "asks": [{"price": {"units": "301", "nano": 0}, "quantity": "3"}],
                    "orderBookTime": "2026-12-24T11:59:59Z",
                }
            }
        ),
        json.dumps(
            {
                "trade": {
                    "instrumentUid": "uid-sber",
                    "price": {"units": "300", "nano": 500000000},
                    "quantity": "4",
                    "direction": "TRADE_DIRECTION_BUY",
                    "time": "2026-12-24T11:59:59Z",
                }
            }
        ),
        # Zero price/quantity and float quotations must be ignored without crashing.
        json.dumps(
            {
                "trade": {
                    "instrumentUid": "uid-sber",
                    "price": {"units": "0", "nano": 0},
                    "quantity": "5",
                    "direction": "TRADE_DIRECTION_SELL",
                }
            }
        ),
        json.dumps(
            {
                "lastPrice": {
                    "instrumentUid": "uid-sber",
                    "price": {"units": 300.5, "nano": 0},
                }
            }
        ),
        json.dumps({"ping": 1}),
        json.dumps(
            {
                "lastPrice": {
                    "instrumentUid": "uid-sber",
                    "price": {"units": "300", "nano": 750000000},
                    "time": "2026-12-24T12:00:00Z",
                }
            }
        ),
    ]
    market_ws = FakeWebSocket(frames, hang=True)
    orders_ws = FakeWebSocket([], hang=True)
    factory = FakeConnectFactory({MARKET_URL: [("ws", market_ws)], ORDERS_URL: [("ws", orders_ws)]})
    stream = _make_stream(
        factory,
        max_tickers=2,
        on_last_price=lambda *args: prices.append(args),
        on_orderbook=orderbooks.append,
        on_tape=lambda symbol, row: tapes.append(
            (symbol, format(row.price, "f"), format(row.notional_rub, "f"))
        ),
    )
    stream.request_ticker("SBER", "uid-sber")
    await stream.start()
    try:
        await _wait_for(lambda: stream.get_last_price("SBER") == Decimal("300.75"))
        telemetry = stream.telemetry()
        assert telemetry["transport_mode"] == "push"
        assert telemetry["market_stream_connected"] is True
        assert telemetry["orders_stream_connected"] is True
        assert telemetry["last_push_ts_utc"] == FIXED_NOW.isoformat()
        assert stream.last_push_ts_utc == FIXED_NOW
        assert [format(price, "f") for _sym, price, _ts in prices] == ["300.25", "300.75"]

        orderbook = stream.get_orderbook("SBER")
        assert orderbook is not None
        assert orderbook.source == "tinvest_grpc_stream"
        assert orderbook.bids[0].price == Decimal("300.00")
        assert orderbook.bids[0].total_rub == Decimal("600.00")
        assert orderbook.bids[1].price == Decimal("299.50")
        assert orderbook.spread_abs == Decimal("1.00")
        assert orderbook.model_dump(mode="json")["bids"][0]["total_rub"] == "600.00"

        tape = stream.get_tape("SBER", 30)
        assert tape is not None and len(tape) == 1
        assert tape[0].price == Decimal("300.50")
        assert tape[0].notional_rub == Decimal("1202.00")
        assert tapes == [("SBER", "300.50", "1202.00")]

        initial = market_ws.sent[0]
        assert initial["subscribeLastPriceRequest"]["instruments"] == [{"instrumentId": "uid-sber"}]
        assert initial["subscribeOrderBookRequest"]["subscriptionAction"] == (
            "SUBSCRIPTION_ACTION_SUBSCRIBE"
        )

        # Dynamic re-subscription without leaking old streams.
        stream.request_ticker("GAZP", "uid-gazp")
        await _wait_for(
            lambda: any(
                frame.get("subscribeOrderBookRequest", {}).get("subscriptionAction")
                == "SUBSCRIPTION_ACTION_SUBSCRIBE"
                and [
                    item["instrumentId"]
                    for item in frame["subscribeOrderBookRequest"]["instruments"]
                ]
                == ["uid-gazp"]
                for frame in market_ws.sent[1:]
            )
        )
        stream.request_ticker("LKOH", "uid-lkoh")
        await _wait_for(
            lambda: any(
                frame.get("subscribeOrderBookRequest", {}).get("subscriptionAction")
                == "SUBSCRIPTION_ACTION_UNSUBSCRIBE"
                and [
                    item["instrumentId"]
                    for item in frame["subscribeOrderBookRequest"]["instruments"]
                ]
                == ["uid-sber"]
                for frame in market_ws.sent[1:]
            )
        )
        assert set(stream._requested) == {"GAZP", "LKOH"}  # noqa: SLF001
        assert stream.get_orderbook("SBER") is None
        assert stream.get_last_price("SBER") is None
    finally:
        await stream.aclose()
    assert stream._tasks == []  # noqa: SLF001
    assert stream.market_stream_connected is False
    assert stream.orders_stream_connected is False


def _order_state(
    *,
    order_id: str,
    status: str,
    lots: str,
    executed: str,
    price: str,
    timestamp: str,
    side: str = "ORDER_DIRECTION_BUY",
) -> dict[str, Any]:
    return {
        "orderState": {
            "orderId": order_id,
            "executionReportStatus": status,
            "lotsRequested": lots,
            "lotsExecuted": executed,
            "initialOrderPrice": {"units": price, "nano": 0},
            "direction": side,
            "orderType": "ORDER_TYPE_LIMIT",
            "instrumentUid": "uid-sber",
            "orderDate": timestamp,
            "accountId": "acc-1",
        }
    }


@pytest.mark.asyncio
async def test_order_and_trade_push_delivery_notifications_and_dedup(tmp_path: Path) -> None:
    hub, notifications, session_factory = _hub_and_notifications(tmp_path)
    stream = TInvestPushStream(
        token=TEST_TOKEN,
        account_id="acc-1",
        market_url=MARKET_URL,
        orders_url=ORDERS_URL,
        clock=lambda: FIXED_NOW,
        on_order_event=hub.handle_push_order_event,
    )
    stream.request_ticker("SBER", "uid-sber")

    fill_frame = _order_state(
        order_id="ord-fill-1",
        status="EXECUTION_REPORT_STATUS_FILL",
        lots="2",
        executed="2",
        price="300",
        timestamp="2026-12-24T11:59:58Z",
    )
    assert len(stream._apply_order_payload(fill_frame)) == 1  # noqa: SLF001
    stream._apply_order_payload(fill_frame)  # noqa: SLF001 - duplicate frame is ignored
    assert stream.last_push_ts_utc == FIXED_NOW

    message = await hub.build_ws_message("SBER", msg_type="snapshot", client_id="ws-22")
    updates = message["order_updates"]
    assert len(updates) == 1
    assert updates[0]["event"] == "FILLED"
    assert updates[0]["status"] == "FILLED"
    assert updates[0]["order_id"] == "ord-fill-1"
    assert updates[0]["ticker"] == "SBER"
    assert updates[0]["price"] == "300"
    assert isinstance(updates[0]["price"], str)
    hub.unregister_ws_client("ws-22")

    execution = notifications.list_notifications(category="EXECUTION")
    assert [row.event_type for row in execution] == ["ORDER_FILLED"]
    assert execution[0].payload["order_id"] == "ord-fill-1"
    assert execution[0].payload["price"] == "300"
    assert execution[0].payload["lots_executed"] == 2

    partial_frame = _order_state(
        order_id="ord-part-2",
        status="EXECUTION_REPORT_STATUS_PARTIALLYFILL",
        lots="4",
        executed="1",
        price="300",
        timestamp="2026-12-24T11:59:59Z",
    )
    stream._apply_order_payload(partial_frame)  # noqa: SLF001
    stream._apply_order_payload(partial_frame)  # noqa: SLF001
    reject_frame = _order_state(
        order_id="ord-rej-3",
        status="EXECUTION_REPORT_STATUS_REJECTED",
        lots="1",
        executed="0",
        price="299",
        timestamp="2026-12-24T12:00:00Z",
        side="ORDER_DIRECTION_SELL",
    )
    stream._apply_order_payload(reject_frame)  # noqa: SLF001
    stream._apply_order_payload(reject_frame)  # noqa: SLF001

    execution = notifications.list_notifications(category="EXECUTION")
    assert sorted(row.event_type for row in execution) == [
        "ORDER_FILLED",
        "ORDER_PARTIAL_FILL",
        "ORDER_REJECTED",
    ]
    partial_row = next(row for row in execution if row.event_type == "ORDER_PARTIAL_FILL")
    assert partial_row.payload["lots_executed"] == 1
    assert partial_row.payload["lots"] == 4
    reject_row = next(row for row in execution if row.event_type == "ORDER_REJECTED")
    assert reject_row.payload["order_id"] == "ord-rej-3"

    # A trade-print frame for an already notified fill must not re-alert.
    trade_frame = {
        "orderTrade": {
            "orderId": "ord-fill-1",
            "instrumentUid": "uid-sber",
            "direction": "ORDER_DIRECTION_BUY",
            "trades": [
                {
                    "price": {"units": "300", "nano": 0},
                    "quantity": "2",
                    "tradeTime": "2026-12-24T11:59:58Z",
                    "tradeId": "trade-1",
                }
            ],
        }
    }
    stream._apply_order_payload(trade_frame)  # noqa: SLF001
    assert len(notifications.list_notifications(category="EXECUTION")) == 3

    # REST polling of the same executed diff must not re-emit a push-notified fill.
    result = OrderResult(
        order_id="ord-fill-1",
        ticker="SBER",
        side=OrderSide.BUY,
        lots=2,
        quantity=20,
        price=Decimal("300.00"),
        commission_rub=Decimal("0.30"),
        status="FILLED",
        executed_at=FIXED_NOW,
    )
    with session_factory() as session:
        session.add(
            OrderDiffRecord(
                id="diff-22-fill",
                broker_mode=BrokerMode.TINVEST_READONLY.value,
                source="manual",
                ticker="SBER",
                side="buy",
                order_type="LIMIT",
                limit_price=Decimal("300.00"),
                lots=2,
                quantity=20,
                lot_size=10,
                entry_price=Decimal("300.00"),
                status="APPROVED_EXECUTED",
                verdict="OK",
                before_after_json="{}",
                checks_json="[]",
                execution_json=result.model_dump_json(),
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
                executed_at=FIXED_NOW,
            )
        )
        session.commit()
    await notifications.poll_once()
    assert len(notifications.list_notifications(category="EXECUTION")) == 3


@pytest.mark.asyncio
async def test_disconnect_backoff_rest_fallback_recovery_reconciles(tmp_path: Path) -> None:
    hub, _notifications, session_factory = _hub_and_notifications(tmp_path)
    broker = _ReadOnlyFakeBroker()
    hub._active_mode = BrokerMode.TINVEST_READONLY  # noqa: SLF001
    hub._tinvest_adapters[BrokerMode.TINVEST_READONLY] = broker  # type: ignore[assignment]  # noqa: SLF001
    reconciliation = ReconciliationService(session_factory, hub)
    reconciled: list[str] = []

    async def _on_recovered() -> None:
        report = await reconciliation.reconcile(trigger="broker_recovered")
        reconciled.append(report.trigger)

    hub.set_on_broker_recovered(_on_recovered)

    recovered_ws = FakeWebSocket(hang=True)
    orders_ws = FakeWebSocket(hang=True)
    factory = FakeConnectFactory(
        {
            MARKET_URL: [
                ("ws", FakeWebSocket([], hang=False)),  # immediate disconnect
                ("raise", RuntimeError("connect refused 1")),
                ("raise", RuntimeError("connect refused 2")),
                ("raise", RuntimeError("connect refused 3")),
                ("ws", recovered_ws),
            ],
            ORDERS_URL: [("ws", orders_ws)],
        }
    )
    delays: list[float] = []
    stream = _make_stream(
        factory,
        delays=delays,
        sleep_sec=0.05,
        on_recovered=hub.handle_push_recovered,
    )
    stream.request_ticker("SBER", "uid-sber")
    hub._tinvest_push_streams[BrokerMode.TINVEST_READONLY] = stream  # noqa: SLF001
    await stream.start()
    rest_adapter = _FakeRestAdapter()
    provider = TInvestAdaptiveStreamProvider(
        rest_adapter,  # type: ignore[arg-type]
        push_stream=stream,
        min_interval_sec=0.01,
        max_interval_sec=1.0,
    )
    try:
        # Repeated failures degrade to adaptive REST polling with truthful telemetry.
        await _wait_for(lambda: stream.degraded, timeout=3.0)
        assert stream.market_stream_connected is False
        degraded_status = hub.get_transport_status()
        assert degraded_status["transport_mode"] == "rest"
        assert degraded_status["market_stream_connected"] is False
        assert degraded_status["broker_degraded"] is True
        assert degraded_status["fallback_reason"] == "MARKET_STREAM_UNAVAILABLE"
        assert degraded_status["last_fallback_reason"] == "MARKET_STREAM_UNAVAILABLE"

        rest_prices = await provider.fetch_last_prices(["SBER"])
        assert rest_prices == {"SBER": Decimal("300.00")}
        assert ("prices", "SBER") in rest_adapter.calls

        # Recovery fires reconciliation exactly once and restores push transport.
        await _wait_for(lambda: bool(reconciled), timeout=3.0)
        assert reconciled == ["broker_recovered"]
        assert broker.place_calls == 0
        assert broker.cancel_calls == 0
        reports = reconciliation.list_reports(limit=5)
        assert reports[0]["trigger"] == "broker_recovered"

        healthy = hub.get_transport_status()
        assert healthy["transport_mode"] == "push"
        assert healthy["market_stream_connected"] is True
        assert healthy["orders_stream_connected"] is True
        assert healthy["broker_degraded"] is False
        assert healthy["fallback_reason"] is None
        assert healthy["reconnect_count"] == 4
        assert healthy["stream_reconnects"] == 4
        assert healthy["reconnect_count"] == stream.reconnect_count
        assert len(delays) == 4
        assert delays == [1.0, 2.0, 4.0, 8.0]
        assert all(1.0 <= delay <= 30.0 for delay in delays)

        # Push stream resumes delivering live prices without REST polling.
        rest_calls_after_recovery = len(rest_adapter.calls)
        recovered_ws.feed(
            json.dumps(
                {
                    "lastPrice": {
                        "instrumentUid": "uid-sber",
                        "price": {"units": "300", "nano": 500000000},
                        "time": "2026-12-24T12:00:01Z",
                    }
                }
            )
        )
        await _wait_for(lambda: stream.get_last_price("SBER") == Decimal("300.500"))
        assert await provider.fetch_last_prices(["SBER"]) == {"SBER": Decimal("300.500")}
        assert len(rest_adapter.calls) == rest_calls_after_recovery
    finally:
        await stream.aclose()
        hub._tinvest_push_streams.pop(BrokerMode.TINVEST_READONLY, None)  # noqa: SLF001
    assert broker.place_calls == 0


@pytest.mark.asyncio
async def test_readonly_isolation_token_redaction_mode_switch_and_shutdown(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="src.brokers.tinvest_stream")
    # Strict TLS is mandatory for every stream endpoint scheme.
    with pytest.raises(ValueError):
        TInvestPushStream(
            token=TEST_TOKEN,
            account_id="acc-1",
            market_url="ws://insecure.test/market",
            orders_url=ORDERS_URL,
        )
    with pytest.raises(ValueError):
        TInvestPushStream(
            token=TEST_TOKEN,
            account_id="acc-1",
            market_url=MARKET_URL,
            orders_url="http://insecure.test/orders",
        )

    hub, _notifications, _session_factory = _hub_and_notifications(tmp_path)
    broker = _ReadOnlyFakeBroker()
    assert hub._stream_urls_for_mode(BrokerMode.PAPER) is None  # noqa: SLF001
    assert hub._stream_urls_for_mode(BrokerMode.TINVEST_SANDBOX) is None  # noqa: SLF001
    assert hub._ensure_push_stream(BrokerMode.PAPER, broker) is None  # type: ignore[arg-type]  # noqa: SLF001
    readonly_urls = hub._stream_urls_for_mode(BrokerMode.TINVEST_READONLY)  # noqa: SLF001
    live_urls = hub._stream_urls_for_mode(BrokerMode.TINVEST_LIVE)  # noqa: SLF001
    assert readonly_urls is not None and readonly_urls == live_urls
    assert all(url.startswith(("wss://", "https://")) for url in readonly_urls)

    sandbox_settings = Settings(
        data_dir=tmp_path / "sandbox-data",
        tinvest_sandbox_market_stream_url="wss://sandbox.test/market",
        tinvest_sandbox_orders_stream_url="wss://sandbox.test/orders",
    )
    sandbox_hub = MarketHub(
        settings=sandbox_settings,
        session_factory=_session_factory,
        market_store=MarketStore(tmp_path / "sandbox-market"),
        moex_client=None,  # type: ignore[arg-type]
        vault=InMemoryVault(),
        allow_live_moex=False,
        clock=lambda: FIXED_NOW,
    )
    assert sandbox_hub._stream_urls_for_mode(BrokerMode.TINVEST_SANDBOX) == (  # noqa: SLF001
        "wss://sandbox.test/market",
        "wss://sandbox.test/orders",
    )
    assert sandbox_hub._stream_urls_for_mode(BrokerMode.TINVEST_LIVE) == (  # noqa: SLF001
        sandbox_settings.tinvest_market_stream_url,
        sandbox_settings.tinvest_orders_stream_url,
    )

    # Token must never surface in logs or telemetry, even on failing handshakes.
    failing_factory = FakeConnectFactory(
        {
            MARKET_URL: [
                ("raise", RuntimeError(f"upgrade failed Authorization: Bearer {TEST_TOKEN}"))
                for _ in range(3)
            ],
            ORDERS_URL: [
                ("raise", ConnectionError(f"orders denied for {TEST_TOKEN}")) for _ in range(3)
            ],
        }
    )
    ro_stream = _make_stream(
        failing_factory,
        token=TEST_TOKEN,
        sleep_sec=0.01,
        mode=BrokerMode.TINVEST_READONLY,
    )
    assert ro_stream.is_read_only is True
    assert not hasattr(ro_stream, "place_order")
    await ro_stream.start()
    try:
        await _wait_for(lambda: ro_stream.last_error is not None and ro_stream.reconnect_count >= 1)
        last_error = ro_stream.last_error or ""
        assert TEST_TOKEN not in last_error
        assert "Bearer " not in last_error
        assert TEST_TOKEN not in json.dumps(ro_stream.telemetry())
        assert TEST_TOKEN not in json.dumps(ro_stream.status())
        assert TEST_TOKEN not in caplog.text
        assert ro_stream._token == TEST_TOKEN  # noqa: SLF001 - auth header only
    finally:
        await ro_stream.aclose()

    # Mode switch cancels the previous mode's stream tasks cleanly.
    switch_stream = _make_stream(FakeConnectFactory({}))
    await switch_stream.start()
    await _wait_for(
        lambda: switch_stream.market_stream_connected and switch_stream.orders_stream_connected
    )
    switch_tasks = list(switch_stream._tasks)  # noqa: SLF001
    hub._active_mode = BrokerMode.TINVEST_READONLY  # noqa: SLF001
    hub._tinvest_push_streams[BrokerMode.TINVEST_READONLY] = switch_stream  # noqa: SLF001
    hub.switch_mode(BrokerMode.PAPER)
    await _wait_for(lambda: all(task.done() for task in switch_tasks))
    assert BrokerMode.TINVEST_READONLY not in hub._tinvest_push_streams  # noqa: SLF001
    assert hub.active_mode == BrokerMode.PAPER

    # Lifespan shutdown cancels every background stream task (zero leaks).
    shutdown_stream = _make_stream(FakeConnectFactory({}))
    await shutdown_stream.start()
    await _wait_for(
        lambda: shutdown_stream.market_stream_connected and shutdown_stream.orders_stream_connected
    )
    shutdown_tasks = list(shutdown_stream._tasks)  # noqa: SLF001
    assert len(shutdown_tasks) == 2
    assert all(not task.done() for task in shutdown_tasks)
    await shutdown_stream.aclose()
    assert shutdown_stream._tasks == []  # noqa: SLF001
    assert shutdown_stream._bg_tasks == set()  # noqa: SLF001
    assert all(task.done() for task in shutdown_tasks)
    assert shutdown_stream.market_stream_connected is False
    assert shutdown_stream.orders_stream_connected is False
    leaked = [task for task in asyncio.all_tasks() if task.get_name().startswith("tinvest-")]
    assert leaked == []


@pytest.mark.asyncio
async def test_read_idle_heartbeat_detects_stale_stream_and_reconnects() -> None:
    monotonic_holder = [100.0]
    first_ws = FakeWebSocket(hang=True)
    second_ws = FakeWebSocket(hang=True)
    factory = FakeConnectFactory(
        {
            MARKET_URL: [("ws", first_ws), ("ws", second_ws)],
            ORDERS_URL: [("ws", FakeWebSocket(hang=True))],
        }
    )
    stream = _make_stream(
        factory,
        monotonic_value=monotonic_holder,
        read_idle_timeout_sec=5.0,
        sleep_sec=0.05,
        max_tickers=4,
    )
    stream.request_ticker("SBER", "uid-sber")
    await stream.start()
    try:
        await _wait_for(
            lambda: stream.market_stream_connected and stream.orders_stream_connected,
            timeout=2.0,
        )
        # Exchange open but silent beyond the read-idle threshold => stale reconnect.
        monotonic_holder[0] = 200.0
        await _wait_for(lambda: stream.reconnect_count >= 1, timeout=2.0)
        assert stream.fallback_reason == "MARKET_STREAM_UNAVAILABLE"
        await _wait_for(lambda: stream.market_stream_connected, timeout=2.0)
        assert stream.get_last_price("SBER") is None
    finally:
        await stream.aclose()

    # Closed-market silence never triggers reconnect churn.
    closed_holder = [100.0]
    closed_factory = FakeConnectFactory(
        {
            MARKET_URL: [("ws", FakeWebSocket(hang=True))],
            ORDERS_URL: [("ws", FakeWebSocket(hang=True))],
        }
    )
    closed_stream = _make_stream(
        closed_factory,
        monotonic_value=closed_holder,
        read_idle_timeout_sec=5.0,
        market_open=False,
    )
    await closed_stream.start()
    try:
        await _wait_for(
            lambda: closed_stream.market_stream_connected and closed_stream.orders_stream_connected,
            timeout=2.0,
        )
        closed_holder[0] = 500.0
        await asyncio.sleep(0.08)
        assert closed_stream.reconnect_count == 0
        assert closed_stream.telemetry()["transport_mode"] == "push"
    finally:
        await closed_stream.aclose()
