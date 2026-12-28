from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from src.brokers.base import BrokerError
from src.brokers.tinvest import TInvestAdapter
from src.domain.models import BrokerMode, Orderbook, OrderbookLevel
from src.services.soak_passive import passive_buy_prices


@pytest.mark.asyncio
async def test_retry_allowlist_and_cancel_all_invalidation() -> None:
    calls: Counter[str] = Counter()
    open_order = True

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal open_order
        method = request.url.path.rsplit("/", 1)[-1]
        calls[method] += 1
        if method == "GetSandboxPortfolio":
            if calls[method] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            if calls[method] == 2:
                return httpx.Response(503)
            return httpx.Response(
                200, json={"totalAmountCurrencies": {"units": "1" if open_order else "2"}}
            )
        if method == "GetSandboxOrders":
            if calls[method] == 1:
                return httpx.Response(429)
            return httpx.Response(200, json={"orders": [{"orderId": "a"}] if open_order else []})
        if method == "CancelSandboxOrder":
            if calls[method] == 1:
                return httpx.Response(503)
            open_order = False
        if method == "PostSandboxOrder":
            return httpx.Response(503)
        return httpx.Response(200, json={})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="test",
        account_id="test",
        transport=httpx.MockTransport(handle),
    )
    assert (await adapter.get_portfolio()).cash_rub == 1
    assert (await adapter.get_portfolio()).cash_rub == 1
    assert calls["GetSandboxPortfolio"] == 3
    assert await adapter.cancel_all_orders() == 1
    assert calls["GetSandboxOrders"] == calls["CancelSandboxOrder"] == 2
    assert (await adapter.get_portfolio()).cash_rub == 2
    assert await adapter.get_active_orders() == []
    with pytest.raises(BrokerError, match="503"):
        await adapter._post_json("SandboxService/PostSandboxOrder", {}, mutating=True)
    assert calls["PostSandboxOrder"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("still_active", [False, True])
async def test_sandbox_cancel_404_refreshes_active_orders(still_active: bool) -> None:
    calls: Counter[str] = Counter()

    def handle(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls[method] += 1
        if method == "CancelSandboxOrder":
            return httpx.Response(404, json={"message": "Order not found"})
        assert method == "GetSandboxOrders"
        orders = [{"orderId": "a", "lotsRequested": "1", "ticker": "SBER"}]
        return httpx.Response(
            200, json={"orders": orders if calls[method] == 1 or still_active else []}
        )

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="test",
        account_id="test",
        transport=httpx.MockTransport(handle),
    )
    assert [order.id for order in await adapter.get_active_orders()] == ["a"]
    if still_active:
        with pytest.raises(BrokerError, match="404"):
            await adapter.cancel_order("a")
    else:
        assert await adapter.cancel_order("a") is None
        assert await adapter.get_active_orders() == []
    assert calls["GetSandboxOrders"] == (2 if still_active else 3)
    assert calls["CancelSandboxOrder"] == 1


@pytest.mark.asyncio
async def test_fresh_orderbook_bypasses_short_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def find(_ticker: str) -> tuple[str, int]:
        return "instrument", 10

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        assert request.url.path.endswith("/GetOrderBook")
        calls += 1
        return httpx.Response(200, json={"limitDown": {"units": str(200 + calls), "nano": 0}})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="test",
        transport=httpx.MockTransport(handle),
    )
    monkeypatch.setattr(adapter, "find_instrument", find)
    assert (await adapter.get_orderbook("SBER")).price_limit_down == 201
    assert (await adapter.get_orderbook("SBER")).price_limit_down == 201
    assert (await adapter.get_orderbook("SBER", fresh=True)).price_limit_down == 202
    assert calls == 2


def test_passive_buy_price_is_buffered_rounded_and_above_limit() -> None:
    now = datetime.now(UTC)
    book = Orderbook(
        ticker="SBER",
        bids=[OrderbookLevel(price=Decimal("300.25"), quantity=10, total_rub=Decimal(3000))],
        asks=[OrderbookLevel(price=Decimal("300.50"), quantity=10, total_rub=Decimal(3000))],
        updated_at=now,
        source="tinvest_live",
        price_limit_down=Decimal(290),
        price_limits_as_of=now,
    )
    step = Decimal("0.25")
    assert passive_buy_prices(book, step, sandbox=True) == {
        "entry": "297.00",
        "sl": "296.75",
        "tp": "300.50",
    }
    book.price_limit_down = Decimal("296.75")
    with pytest.raises(BrokerError, match="No room"):
        passive_buy_prices(book, step, sandbox=True)
    book.price_limits_as_of = now - timedelta(seconds=30)
    with pytest.raises(BrokerError, match="No fresh"):
        passive_buy_prices(book, step, sandbox=True)
