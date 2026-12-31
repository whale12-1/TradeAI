"""Stage 4 unit tests: LIMIT orders, Decimal reservations, live tape, and T-Invest stream."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from src.ai.copilot import _extract_order_intent, parse_mentions
from src.api.app import create_app
from src.brokers.base import OrderRequest, ReadOnlyBrokerError
from src.brokers.paper import FALLBACK_PRICES, PaperBrokerAdapter
from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import BrokerMode, OrderSide, compute_commission, q2
from src.domain.risk_engine import OrderDiffRequest, RiskLimits, evaluate_order_diff
from src.services.market_hub import TInvestAdaptiveStreamProvider


def _make_paper_adapter(tmp_path: Path) -> PaperBrokerAdapter:
    engine = create_sqlite_engine(tmp_path / "paper_stage4.db")
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    return PaperBrokerAdapter(session_factory, market_store=None)


def _make_test_app(
    tmp_path: Path,
    *,
    tinvest_transport: httpx.AsyncBaseTransport | None = None,
) -> TestClient:
    cfg = Settings(
        data_dir=tmp_path / "data",
        session_token="test-stage4-token",
        ws_tick_interval_sec=0.05,
    )
    app = create_app(
        cfg,
        vault=InMemoryVault(),
        market_store=MarketStore(tmp_path / "market"),
        tinvest_transport=tinvest_transport,
        allow_live_moex=False,
    )
    return TestClient(app)


def test_offline_spbdmfut_and_sndx_quotes_and_specs(tmp_path: Path) -> None:
    with _make_test_app(tmp_path) as client:
        headers = {"X-Session-Token": "test-stage4-token"}
        response = client.get("/api/v1/market/tickers", headers=headers)
        assert response.status_code == 200
        quotes = {q["ticker"]: q for q in response.json()}
        assert quotes["TSLAPERPA"]["board"] == "SPBDMFUT"
        assert quotes["TSLAPERPA"]["last_price"] == "425.25"
        assert quotes["IMOEX"]["board"] == "SNDX"
        assert quotes["IMOEX"]["last_price"] == "2850.00"
        neo = client.get("/api/v1/market/TSLAPERPA/exchange-spec", headers=headers).json()
        assert neo["step_price"] == "0.8317"
        assert neo["default_long_funding_bps_per_day"] == "6.50"
        assert neo["default_short_funding_bps_per_day"] == "6.50"
        index = client.get("/api/v1/market/IMOEX/exchange-spec", headers=headers).json()
        assert index["execution_blocked"] is True
        assert index["supported_time_in_force"] == []


def test_risk_engine_limit_order_validation(tmp_path: Path) -> None:
    adapter = _make_paper_adapter(tmp_path)
    portfolio = adapter.build_portfolio_summary()
    limits = RiskLimits()

    # Missing limit_price for LIMIT order must BLOCK.
    bad_req = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        order_type="LIMIT",
        limit_price=None,
        lots=2,
    )
    bad_eval = evaluate_order_diff(bad_req, portfolio, limits)
    assert bad_eval.verdict == "BLOCK"
    assert any(c.code == "SIZING_INVALID" for c in bad_eval.checks)

    # Zero/negative limit_price must BLOCK.
    zero_req = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        order_type="LIMIT",
        limit_price=Decimal("0"),
        lots=2,
    )
    zero_eval = evaluate_order_diff(zero_req, portfolio, limits)
    assert zero_eval.verdict == "BLOCK"

    # Valid LIMIT order uses limit_price as entry_price.
    good_req = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        order_type="LIMIT",
        limit_price=Decimal("270.00"),
        stop_loss=Decimal("260.00"),
        lots=2,
    )
    good_eval = evaluate_order_diff(good_req, portfolio, limits)
    assert good_eval.order_type == "LIMIT"
    assert good_eval.limit_price == Decimal("270.00")
    assert good_eval.entry_price == Decimal("270.00")
    assert good_eval.notional_rub == Decimal("5400.00")


@pytest.mark.asyncio
async def test_paper_passive_buy_and_sell_limit_reservation_and_cancel(tmp_path: Path) -> None:
    adapter = _make_paper_adapter(tmp_path)
    before = adapter.build_portfolio_summary()
    initial_cash = before.cash_rub
    sber_pos = next(p for p in before.positions if p.ticker == "SBER")
    initial_sber_qty = sber_pos.quantity
    sber_market = FALLBACK_PRICES["SBER"]

    # 1. Passive BUY limit below market price -> reserves notional + commission in Decimal.
    buy_limit_px = q2(sber_market - Decimal("15.00"))
    buy_lots = 3
    buy_qty = buy_lots * 10  # SBER lot_size == 10
    expected_notional = q2(buy_limit_px * Decimal(buy_qty))
    expected_comm = compute_commission(expected_notional, Decimal("0.05"))
    expected_reserve = q2(expected_notional + expected_comm)

    buy_res = await adapter.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=buy_lots,
            order_type="LIMIT",
            limit_price=buy_limit_px,
        )
    )
    assert buy_res.status == "ACTIVE"
    after_buy_place = adapter.build_portfolio_summary()
    assert after_buy_place.cash_rub == q2(initial_cash - expected_reserve)

    # 2. Passive SELL limit above market price -> reserves shares, prevents double-selling.
    sell_limit_px = q2(sber_market + Decimal("20.00"))
    sell_lots = 2
    sell_qty = sell_lots * 10
    sell_res = await adapter.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.SELL,
            lots=sell_lots,
            order_type="LIMIT",
            limit_price=sell_limit_px,
        )
    )
    assert sell_res.status == "ACTIVE"
    assert adapter.get_available_shares("SBER") == initial_sber_qty - sell_qty

    active = await adapter.get_active_orders()
    assert len(active) == 2

    # 3. Cancel BUY limit -> exact reserved cash restored.
    cancelled_buy = await adapter.cancel_order(buy_res.order_id)
    assert cancelled_buy is not None
    assert cancelled_buy.status == "CANCELLED"
    after_cancel_buy = adapter.build_portfolio_summary()
    assert after_cancel_buy.cash_rub == initial_cash

    # 4. Cancel all remaining -> SELL reserved shares restored.
    cancelled_count = await adapter.cancel_all_orders()
    assert cancelled_count == 1
    assert adapter.get_available_shares("SBER") == initial_sber_qty
    assert await adapter.get_active_orders() == []


@pytest.mark.asyncio
async def test_paper_limit_autofill_and_crossing_spread(tmp_path: Path) -> None:
    adapter = _make_paper_adapter(tmp_path)
    sber_market = FALLBACK_PRICES["SBER"]

    # Crossing BUY limit (>= market price) executes immediately.
    cross_res = await adapter.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=q2(sber_market + Decimal("5.00")),
        )
    )
    assert cross_res.status == "FILLED"
    assert cross_res.price == sber_market

    # Passive BUY limit below market price -> auto-fills when tick price touches limit_price.
    limit_px = q2(sber_market - Decimal("10.00"))
    passive_res = await adapter.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=2,
            order_type="LIMIT",
            limit_price=limit_px,
        )
    )
    assert passive_res.status == "ACTIVE"
    qty_before = next(
        p.quantity for p in adapter.build_portfolio_summary().positions if p.ticker == "SBER"
    )

    # Price still above or barely touching limit -> no fill (conservative >= 1 price_step cross).
    assert adapter.check_and_fill_limit_orders("SBER", q2(limit_px + Decimal("0.50"))) == []
    assert adapter.check_and_fill_limit_orders("SBER", limit_px) == []

    # Price crosses strictly through limit by 1 price_step (0.01 for SBER) -> auto-fill + event.
    events = adapter.check_and_fill_limit_orders("SBER", q2(limit_px - Decimal("0.01")))
    assert len(events) == 1
    assert events[0].event == "FILLED"
    assert events[0].order_id == passive_res.order_id
    assert events[0].price == limit_px

    qty_after = next(
        p.quantity for p in adapter.build_portfolio_summary().positions if p.ticker == "SBER"
    )
    assert qty_after == qty_before + 20
    assert await adapter.get_active_orders() == []


@pytest.mark.asyncio
async def test_tinvest_readonly_blocks_place_and_cancel_before_http() -> None:
    http_called = False

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal http_called
        http_called = True
        return httpx.Response(200, json={})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="t.readonly_test_token_1234567890",
        account_id="acc-ro-1",
        transport=httpx.MockTransport(_handler),
    )

    with pytest.raises(ReadOnlyBrokerError):
        await adapter.place_order(
            OrderRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                lots=1,
                order_type="LIMIT",
                limit_price=Decimal("280.00"),
            )
        )
    with pytest.raises(ReadOnlyBrokerError):
        await adapter.cancel_order("ord-123")
    with pytest.raises(ReadOnlyBrokerError):
        await adapter.cancel_all_orders()

    assert http_called is False


@pytest.mark.asyncio
async def test_tinvest_sandbox_active_orders_cancel_and_tape_stream() -> None:
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path.endswith("InstrumentsService/FindInstrument"):
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "ticker": "SBER",
                            "classCode": "TQBR",
                            "uid": "uid-sber-1",
                            "lot": 10,
                        }
                    ]
                },
            )
        if path.endswith("SandboxService/GetSandboxOrders"):
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {
                            "orderId": "sbx-ord-1",
                            "ticker": "SBER",
                            "direction": "ORDER_DIRECTION_BUY",
                            "orderType": "ORDER_TYPE_LIMIT",
                            "lotsRequested": 2,
                            "initialSecurityPrice": {"units": "280", "nano": 500000000},
                            "orderDate": "2026-04-01T10:00:00Z",
                        }
                    ]
                },
            )
        if path.endswith("SandboxService/CancelSandboxOrder"):
            return httpx.Response(200, json={"time": "2026-04-01T10:01:00Z"})
        if path.endswith("MarketDataService/GetLastTrades"):
            return httpx.Response(
                200,
                json={
                    "trades": [
                        {
                            "time": "2026-04-01T10:00:05Z",
                            "price": {"units": "285", "nano": 200000000},
                            "quantity": 5,
                            "direction": "TRADE_DIRECTION_BUY",
                        },
                        {
                            "time": "2026-04-01T10:00:04Z",
                            "price": {"units": "285", "nano": 100000000},
                            "quantity": 3,
                            "direction": "TRADE_DIRECTION_SELL",
                        },
                    ]
                },
            )
        if path.endswith("MarketDataService/GetLastPrices"):
            return httpx.Response(
                200,
                json={
                    "lastPrices": [
                        {
                            "instrumentUid": "uid-sber-1",
                            "price": {"units": "285", "nano": 400000000},
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"message": f"unexpected path {path}"})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="t.sandbox_test_token_1234567890",
        account_id="sbx-acc-1",
        transport=httpx.MockTransport(_handler),
    )

    orders = await adapter.get_active_orders()
    assert len(orders) == 1
    assert orders[0].id == "sbx-ord-1"
    assert orders[0].limit_price == Decimal("280.50")

    cancelled = await adapter.cancel_order("sbx-ord-1")
    assert cancelled is not None
    assert cancelled.status == "CANCELLED"

    stream = TInvestAdaptiveStreamProvider(adapter, min_interval_sec=0.01)
    tape = await stream.fetch_tape("SBER", limit=30)
    assert len(tape) == 2
    assert tape[0].price == Decimal("285.20")
    assert tape[0].side == "BUY"
    assert tape[0].notional_rub == Decimal("14260.00")

    prices = await stream.fetch_last_prices(["SBER"])
    assert prices["SBER"] == Decimal("285.40")


def test_rest_endpoints_and_ws_tape_and_order_update(tmp_path: Path) -> None:
    headers = {"X-Session-Token": "test-stage4-token"}
    with _make_test_app(tmp_path) as client:
        # Ensure deterministic tape prints even when tests run outside MOEX trading hours.
        sim_resp = client.post(
            "/api/v1/market/simulator",
            json={"enabled": True},
            headers=headers,
        )
        assert sim_resp.status_code == 200
        assert sim_resp.json()["simulator_enabled"] is True

        # 1. GET /api/v1/market/SBER/tape returns realistic prints.
        tape_resp = client.get("/api/v1/market/SBER/tape?limit=30", headers=headers)
        assert tape_resp.status_code == 200
        tape_data = tape_resp.json()
        assert 1 <= len(tape_data) <= 30
        assert set(tape_data[0].keys()) == {"ts", "price", "lots", "side", "notional_rub"}
        assert tape_data[0]["side"] in ("BUY", "SELL")

        # 2. Create and approve a passive LIMIT BUY OrderDiff.
        sber_px = FALLBACK_PRICES["SBER"]
        passive_px = format(q2(sber_px - Decimal("20.00")), "f")
        diff_resp = client.post(
            "/api/v1/orders/diffs",
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "LIMIT",
                "limit_price": passive_px,
                "lots": 2,
            },
            headers=headers,
        )
        assert diff_resp.status_code == 200
        diff_json = diff_resp.json()
        assert diff_json["order_type"] == "LIMIT"
        assert diff_json["limit_price"] == passive_px

        approve_resp = client.post(
            f"/api/v1/orders/diffs/{diff_json['id']}/approve",
            headers=headers,
        )
        assert approve_resp.status_code == 200
        approved = approve_resp.json()
        assert approved["execution"]["status"] == "ACTIVE"
        order_id = approved["execution"]["order_id"]

        # 3. GET /api/v1/orders/active lists the resting order.
        active_resp = client.get("/api/v1/orders/active", headers=headers)
        assert active_resp.status_code == 200
        active_list = active_resp.json()
        assert len(active_list) == 1
        assert active_list[0]["id"] == order_id

        # 4. Cancel the order via POST /api/v1/orders/{order_id}/cancel.
        cancel_resp = client.post(f"/api/v1/orders/{order_id}/cancel", headers=headers)
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "CANCELLED"

        # 5. WebSocket /ws/market delivers tape and order_update event.
        with client.websocket_connect("/ws/market?ticker=SBER&token=test-stage4-token") as ws:
            snapshot = ws.receive_json()
            assert "tape" in snapshot
            assert 1 <= len(snapshot["tape"]) <= 30
            assert snapshot["order_update"] is not None
            assert snapshot["order_update"]["event"] == "CANCELLED"
            assert snapshot["order_update"]["order_id"] == order_id

            tick = ws.receive_json()
            assert tick["type"] == "tick"
            assert "tape" in tick
            assert len(tick["tape"]) <= 30

        # 6. POST /api/v1/orders/cancel-all returns cancelled_count.
        cancel_all_resp = client.post("/api/v1/orders/cancel-all", headers=headers)
        assert cancel_all_resp.status_code == 200
        assert cancel_all_resp.json()["cancelled_count"] == 0


def test_copilot_fallback_recognizes_limit_order_phrases() -> None:
    msg1 = "Купи @SBER 5 лотов лимиткой по 285"
    intent1 = _extract_order_intent(msg1, parse_mentions(msg1), "SBER")
    assert intent1 is not None
    assert intent1["order_type"] == "LIMIT"
    assert intent1["limit_price"] == "285"
    assert intent1["lots"] == 5

    msg2 = "Лимитная покупка @LKOH 2 лота по 6900"
    intent2 = _extract_order_intent(msg2, parse_mentions(msg2), "LKOH")
    assert intent2 is not None
    assert intent2["order_type"] == "LIMIT"
    assert intent2["limit_price"] == "6900"
    assert intent2["lots"] == 2
