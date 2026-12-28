from collections import Counter

import httpx
import pytest

from src.brokers.base import BrokerError
from src.brokers.tinvest import TInvestAdapter
from src.domain.models import BrokerMode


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
