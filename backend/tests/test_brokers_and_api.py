"""Tests for DPAPI vault abstraction, brokers, MarketHub, FastAPI auth, REST, and WS."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from src.api.app import create_app
from src.brokers.base import BrokerError, OrderRequest, ReadOnlyBrokerError
from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest import TInvestAdapter, parse_quotation
from src.core.config import Settings
from src.core.vault import InMemoryVault, vault_key_for_mode
from src.db.market_store import MarketStore
from src.db.sqlite import (
    BrokerProfile,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import BrokerMode, Candle, OrderSide, Timeframe
from src.market_data.moex import MoexIssClient
from src.options.chain_service import OptionsChainService

FAKE_PROD_TOKEN = "t.PROD_SECRET_TOKEN_1234567890_ABCDEF"
FAKE_SANDBOX_TOKEN = "t.SANDBOX_SECRET_TOKEN_9876543210_ZYXWV"


def _seed_sample_store(market_dir: Path) -> MarketStore:
    store = MarketStore(market_dir)
    base_ts = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    candles_1d: list[Candle] = []
    candles_1h: list[Candle] = []
    for idx in range(60):
        price = Decimal("280.00") + Decimal(idx) * Decimal("0.20")
        candles_1d.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.D1,
                ts=base_ts + timedelta(days=idx),
                open=price - Decimal("0.50"),
                high=price + Decimal("1.00"),
                low=price - Decimal("1.00"),
                close=price,
                volume=Decimal("1000000"),
            )
        )
        candles_1h.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.H1,
                ts=base_ts + timedelta(hours=idx),
                open=price - Decimal("0.20"),
                high=price + Decimal("0.40"),
                low=price - Decimal("0.40"),
                close=price,
                volume=Decimal("50000"),
            )
        )
    candles_1d.append(
        Candle(
            ticker="LKOH",
            timeframe=Timeframe.D1,
            ts=base_ts + timedelta(days=59),
            open=Decimal("7000.00"),
            high=Decimal("7100.00"),
            low=Decimal("6980.00"),
            close=Decimal("7060.00"),
            volume=Decimal("250000"),
        )
    )
    store.upsert_candles(Timeframe.D1, candles_1d)
    store.upsert_candles(Timeframe.H1, candles_1h)
    return store


def _make_tinvest_transport(
    *,
    prod_ok: bool = True,
    sandbox_ok: bool = True,
    recorded_urls: list[str] | None = None,
    sandbox_inventory: tuple[str, str, str] | None = None,
    sandbox_orders: list[dict[str, Any]] | None = None,
    sandbox_lookup_lot: int = 10,
    sandbox_recheck_inventory: tuple[str, str, str] | None = None,
) -> httpx.MockTransport:
    inventory = sandbox_inventory

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal inventory
        url = str(request.url)
        if recorded_urls is not None:
            recorded_urls.append(url)
        body: dict[str, Any] = json.loads(request.content.decode("utf-8") or "{}")

        if url.endswith("UsersService/GetInfo"):
            if not prod_ok:
                return httpx.Response(401, json={"message": "Unauthorized"})
            return httpx.Response(200, json={"premStatus": False, "qualStatus": False})

        if url.endswith("UsersService/GetAccounts"):
            if not prod_ok:
                return httpx.Response(401, json={"message": "Unauthorized"})
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "id": "prod-acc-1",
                            "name": "Основной счёт",
                            "type": "ACCOUNT_TYPE_TINKOFF",
                            "status": "ACCOUNT_STATUS_OPEN",
                            "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
                        },
                        {
                            "id": "prod-acc-iis",
                            "name": "ИИС",
                            "type": "ACCOUNT_TYPE_TINKOFF_IIS",
                            "status": "ACCOUNT_STATUS_OPEN",
                            "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
                        },
                    ]
                },
            )

        if url.endswith("SandboxService/GetSandboxAccounts"):
            if not sandbox_ok:
                return httpx.Response(401, json={"message": "Unauthorized"})
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "id": "sb-acc-1",
                            "name": "Песочница",
                            "status": "ACCOUNT_STATUS_OPEN",
                        }
                    ]
                },
            )

        if sandbox_inventory is not None and url.endswith("SandboxService/GetSandboxPortfolio"):
            positions = []
            if inventory is not None:
                units, lot_units, lot_nano = inventory
                positions.append(
                    {
                        "ticker": "SBER",
                        "figi": "figi-SBER",
                        "instrumentType": "share",
                        "quantity": {"units": units},
                        "quantityLots": {"units": lot_units, "nano": lot_nano},
                        "averagePositionPrice": {"units": "280"},
                        "currentPrice": {"units": "292"},
                    }
                )
            return httpx.Response(
                200, json={"positions": positions, "totalAmountCurrencies": {"units": "250000"}}
            )
        if sandbox_inventory is not None and url.endswith("SandboxService/PostSandboxOrder"):
            assert sandbox_orders is not None
            sandbox_orders.append(body)
            inventory = None
            return httpx.Response(
                200,
                json={
                    "orderId": "flatten-sber",
                    "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
                    "executedOrderPrice": {"units": "292"},
                },
            )
        if url.endswith("OperationsService/GetPortfolio") or url.endswith(
            "SandboxService/GetSandboxPortfolio"
        ):
            return httpx.Response(
                200,
                json={
                    "totalAmountCurrencies": {"units": "250000", "nano": 500000000},
                    "totalAmountPortfolio": {"units": "279200", "nano": 500000000},
                    "positions": [
                        {
                            "ticker": "SBER",
                            "instrumentType": "share",
                            "quantity": {"units": "100", "nano": 0},
                            "quantityLots": {"units": "10", "nano": 0},
                            "averagePositionPrice": {"units": "280", "nano": 0},
                            "currentPrice": {"units": "292", "nano": 0},
                            "expectedYield": {"units": "1200", "nano": 0},
                            "dailyYield": {"units": "300", "nano": 0},
                        }
                    ],
                },
            )

        if url.endswith("InstrumentsService/FindInstrument"):
            query = str(body.get("query") or "SBER").upper()
            if query == "SBER" and sandbox_recheck_inventory is not None:
                inventory = sandbox_recheck_inventory
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "uid": f"uid-{query}",
                            "figi": f"figi-{query}",
                            "ticker": query,
                            "classCode": "TQBR",
                            "lot": sandbox_lookup_lot if query == "SBER" else 1,
                        }
                    ]
                },
            )

        if url.endswith("MarketDataService/GetOrderBook"):
            return httpx.Response(
                200,
                json={
                    "limitUp": {"units": "330", "nano": 10000000},
                    "limitDown": {"units": "270", "nano": 10000000},
                    "orderbookTs": datetime.now(UTC).isoformat(),
                    "bids": [
                        {"price": {"units": "291", "nano": 900000000}, "quantity": 15},
                        {"price": {"units": "291", "nano": 800000000}, "quantity": 30},
                    ],
                    "asks": [
                        {"price": {"units": "292", "nano": 100000000}, "quantity": 12},
                        {"price": {"units": "292", "nano": 200000000}, "quantity": 25},
                    ],
                },
            )

        if url.endswith("SandboxService/GetSandboxOrders"):
            return httpx.Response(200, json={"orders": [{"orderId": "ord-1"}]})

        if url.endswith("OrdersService/GetOrders"):
            return httpx.Response(200, json={"orders": []})

        if url.endswith("StopOrdersService/GetStopOrders"):
            return httpx.Response(200, json={"stopOrders": []})

        if url.endswith("UsersService/GetMarginAttributes"):
            return httpx.Response(400, json={"message": "Margin is not enabled"})

        if url.endswith(("OperationsService/GetPositions", "SandboxService/GetSandboxPositions")):
            return httpx.Response(
                200,
                json={
                    "money": [{"currency": "rub", "units": "250000", "nano": 500000000}],
                    "blocked": [{"currency": "rub", "units": "1250", "nano": 0}],
                    # Free balance does not include securities reserved by resting orders.
                    "securities": [{"figi": "figi-SBER", "balance": "1", "blocked": "0"}],
                },
            )

        if url.endswith("SandboxService/CancelSandboxOrder"):
            return httpx.Response(200, json={"time": "2026-12-19T14:00:00Z"})

        return httpx.Response(404, json={"message": f"Unhandled mock url: {url}"})

    return httpx.MockTransport(_handler)


@pytest.mark.parametrize(
    ("inventory", "shares", "lookup_lot", "recheck_inventory", "expected_status"),
    [
        (("1", "1", "0"), 10, 10, None, 200),
        (("1", "1", "0"), 10, 1, None, 200),
        (("10", "1", "0"), 10, 10, None, 200),
        (("5", "0", "500000000"), 5, 10, None, 409),
        (("1", "1", "0"), 10, 10, ("5", "0", "500000000"), 409),
    ],
)
def test_sandbox_sber_portfolio_and_flatten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inventory: tuple[str, str, str],
    shares: int,
    lookup_lot: int,
    recheck_inventory: tuple[str, str, str] | None,
    expected_status: int,
) -> None:
    # The app's background IV collector otherwise fetches MOEX even in offline tests.
    monkeypatch.setattr(OptionsChainService, "_fetch_live_payload", lambda self: {})
    settings = Settings(data_dir=tmp_path, default_broker_mode="tinvest_sandbox")
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_SANDBOX), FAKE_SANDBOX_TOKEN)
    orders: list[dict[str, Any]] = []
    app = create_app(
        settings,
        vault=vault,
        tinvest_transport=_make_tinvest_transport(
            sandbox_inventory=inventory,
            sandbox_orders=orders,
            sandbox_lookup_lot=lookup_lot,
            sandbox_recheck_inventory=recheck_inventory,
        ),
        allow_live_moex=False,
    )
    with TestClient(app) as client:
        portfolio = client.get("/api/v1/portfolio")
        assert portfolio.status_code == 200, portfolio.text
        assert portfolio.json()["broker_mode"] == "tinvest_sandbox"
        [position] = portfolio.json()["positions"]
        assert (
            position["ticker"],
            position["quantity"],
            position["lots"],
            position["lot_size"],
        ) == ("SBER", shares, shares // 10, 10)
        assert Decimal(position["avg_price"]) == Decimal("280")
        assert Decimal(position["market_value"]) == Decimal("292") * shares
        assert Decimal(position["unrealized_pnl"]) == Decimal("12") * shares
        margin = client.get("/api/v1/broker/margin-limits")
        assert margin.status_code == 200, margin.text
        assert margin.json()["cash_t0_rub"] == "250000.50"

        response = client.post("/api/v1/orders/flatten/SBER")
        assert response.status_code == expected_status, response.text
        if expected_status == 200:
            assert response.json()["status"] == "APPROVED_EXECUTED"
            [order] = orders
            assert order["quantity"] == "1"
            assert order["direction"] == "ORDER_DIRECTION_SELL"
            assert client.get("/api/v1/portfolio").json()["positions"] == []
        elif recheck_inventory is not None:
            detail = response.json()["detail"]
            assert "Недостаточно бумаг SBER: к продаже 10 шт., в наличии 5 шт." in detail
            assert orders == []
        else:
            assert "(5 шт.)" in response.json()["detail"]
            assert orders == []


@pytest.mark.parametrize(("price", "breach"), [("0.01", True), ("330.02", True), ("270.01", False)])
def test_sandbox_draft_uses_broker_price_limits_without_moex_iss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, price: str, breach: bool
) -> None:
    monkeypatch.setattr(OptionsChainService, "_fetch_live_payload", lambda self: {})
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_SANDBOX), FAKE_SANDBOX_TOKEN)
    transport = _make_tinvest_transport()
    fail_book = False

    def handler(request: httpx.Request) -> httpx.Response:
        if fail_book and request.url.path.endswith("/GetOrderBook"):
            return httpx.Response(503)
        return transport.handle_request(request)

    app = create_app(
        Settings(data_dir=tmp_path, default_broker_mode="tinvest_sandbox"),
        vault=vault,
        tinvest_transport=httpx.MockTransport(handler),
        allow_live_moex=False,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/orders/diffs",
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "LIMIT",
                "lots": 1,
                "limit_price": price,
                "source": "manual_ticket",
            },
        )
        assert response.status_code in (200, 201), response.text
        view = response.json()
        codes = {item["code"] for item in view["checks"] if item["severity"] == "BLOCK"}
        assert ("PRICE_LIMIT_BREACH" in codes) is breach
        if breach:
            assert view["verdict"] == "BLOCK"
            fail_book = True
            # Outlast the short book cache so the approval really sees the outage.
            import time

            time.sleep(0.3)
            response = client.post(f"/api/v1/orders/diffs/{view['id']}/approve")
            assert response.status_code == 409, response.text
            blocked = response.json()["diff"]
            assert blocked["execution"] is None
            assert any(item["code"] == "PRICE_LIMIT_BREACH" for item in blocked["checks"])


def test_in_memory_vault_lifecycle() -> None:
    vault = InMemoryVault()
    key = vault_key_for_mode(BrokerMode.TINVEST_SANDBOX)
    assert key != vault_key_for_mode(BrokerMode.TINVEST_READONLY)
    assert not vault.has_token(key)
    assert vault.get_token(key) is None

    vault.set_token(key, f"  {FAKE_SANDBOX_TOKEN}  ")
    assert vault.has_token(key)
    assert vault.get_token(key) == FAKE_SANDBOX_TOKEN

    with pytest.raises(ValueError, match="empty"):
        vault.set_token(key, "   ")

    vault.delete_token(key)
    assert not vault.has_token(key)
    vault.delete_token(key)  # Idempotent delete.


async def test_paper_broker_equity_commission_and_reset(tmp_path: Path) -> None:
    store = _seed_sample_store(tmp_path / "market")
    engine = create_sqlite_engine(tmp_path / "paper.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)

    try:
        adapter = PaperBrokerAdapter(sf, store)
        initial = await adapter.get_portfolio()
        assert initial.total_equity_rub == Decimal("1000000.00")
        assert initial.commission_rate_pct == Decimal("0.05")
        tickers = {p.ticker for p in initial.positions}
        assert {"SBER", "LKOH", "T", "YDEX"} <= tickers

        ob = await adapter.get_orderbook("SBER", depth=10)
        assert len(ob.bids) == 10
        assert len(ob.asks) == 10
        assert ob.asks[0].price > ob.bids[0].price
        assert ob.spread_abs is not None and ob.spread_abs > Decimal("0")

        # Buy 1 lot of SBER (10 shares * 280.00 = 2800.00; 0.05% commission = 1.40).
        buy_res = await adapter.place_order(
            OrderRequest(ticker="SBER", side=OrderSide.BUY, lots=1, price=Decimal("280.00"))
        )
        assert buy_res.quantity == 10
        assert buy_res.commission_rub == Decimal("1.40")
        after_buy = await adapter.get_portfolio()
        assert after_buy.cash_rub == initial.cash_rub - Decimal("2801.40")

        # Sell 1 lot back at 280.00 -> another 1.40 commission.
        sell_res = await adapter.place_order(
            OrderRequest(ticker="SBER", side=OrderSide.SELL, lots=1, price=Decimal("280.00"))
        )
        assert sell_res.commission_rub == Decimal("1.40")
        after_sell = await adapter.get_portfolio()
        assert after_sell.cash_rub == initial.cash_rub - Decimal("2.80")

        # Cancel pending orders works.
        adapter.register_pending_order(OrderRequest(ticker="T", side=OrderSide.BUY, lots=1))
        assert adapter.pending_order_count == 1
        assert await adapter.cancel_all_orders() == 1
        assert adapter.pending_order_count == 0

        # Reset restores exact 1 000 000 RUB equity.
        reset_summary = await adapter.reset_account()
        assert reset_summary.total_equity_rub == Decimal("1000000.00")
    finally:
        engine.dispose()


def test_parse_quotation() -> None:
    assert parse_quotation({"units": "285", "nano": 450000000}) == Decimal("285.45")
    assert parse_quotation({"units": "-1", "nano": -500000000}) == Decimal("-1.5")
    assert parse_quotation({"units": 0, "nano": 0}) == Decimal("0")
    assert parse_quotation(None) is None
    assert parse_quotation({}) is None
    assert parse_quotation({"units": "bad", "nano": 0}) is None


async def test_tinvest_detect_and_readonly_blocks_orders() -> None:
    prod_transport = _make_tinvest_transport(prod_ok=True, sandbox_ok=False)
    prod_info = await TInvestAdapter.verify_and_detect(
        FAKE_PROD_TOKEN,
        transport=prod_transport,
    )
    assert prod_info.mode == BrokerMode.TINVEST_READONLY
    assert prod_info.is_sandbox is False
    assert prod_info.account_id == "prod-acc-1"
    assert FAKE_PROD_TOKEN not in prod_info.model_dump_json()

    sb_transport = _make_tinvest_transport(prod_ok=False, sandbox_ok=True)
    sb_info = await TInvestAdapter.verify_and_detect(
        FAKE_SANDBOX_TOKEN,
        transport=sb_transport,
    )
    assert sb_info.mode == BrokerMode.TINVEST_SANDBOX
    assert sb_info.is_sandbox is True
    assert sb_info.account_id == "sb-acc-1"

    recorded: list[str] = []
    ro_transport = _make_tinvest_transport(prod_ok=True, recorded_urls=recorded)
    ro_adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token=FAKE_PROD_TOKEN,
        account_id="prod-acc-1",
        transport=ro_transport,
    )
    # Physical guard: ZERO HTTP requests issued when mutating in readonly mode!
    with pytest.raises(ReadOnlyBrokerError):
        await ro_adapter.place_order(
            OrderRequest(ticker="SBER", side=OrderSide.BUY, lots=1, price=Decimal("280.00"))
        )
    with pytest.raises(ReadOnlyBrokerError):
        await ro_adapter.cancel_all_orders()
    assert recorded == []

    # Reads still succeed with exact Decimal conversion.
    portfolio = await ro_adapter.get_portfolio()
    assert portfolio.broker_mode == BrokerMode.TINVEST_READONLY
    assert portfolio.cash_rub == Decimal("250000.50")
    assert portfolio.total_equity_rub == Decimal("279200.50")
    assert len(portfolio.positions) == 1
    assert portfolio.positions[0].ticker == "SBER"
    assert portfolio.positions[0].unrealized_pnl == Decimal("1200.00")

    orderbook = await ro_adapter.get_orderbook("SBER", depth=2)
    assert orderbook.source == "tinvest_live"
    assert orderbook.bids[0].price == Decimal("291.90")
    assert orderbook.bids[0].total_rub == Decimal("43785.00")  # 291.90 * 15 lots * 10 shares
    assert orderbook.spread_abs == Decimal("0.20")

    accounts = await ro_adapter.get_accounts()
    assert [item.account_id for item in accounts] == ["prod-acc-1", "prod-acc-iis"]
    assert accounts[1].account_type == "IIS"
    selected = await ro_adapter.select_account("prod-acc-iis")
    assert selected.is_active is True
    assert ro_adapter.account_id == "prod-acc-iis"


def test_api_auth_rest_and_broker_connect(tmp_path: Path) -> None:
    session_token = "local-session-secret-xyz"
    settings = Settings(
        data_dir=tmp_path,
        session_token=session_token,
        ws_tick_interval_sec=0.05,
    )
    store = _seed_sample_store(settings.resolved_market_dir)
    vault = InMemoryVault()
    transport = _make_tinvest_transport(prod_ok=True, sandbox_ok=True)
    app = create_app(
        settings,
        vault=vault,
        market_store=store,
        moex_client=MoexIssClient(timeout=1.0),
        tinvest_transport=transport,
        allow_live_moex=False,
    )
    headers = {"X-Session-Token": session_token}

    with TestClient(app) as client:
        # Health is exempt from X-Session-Token.
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["auth_required"] is True
        assert health.json()["market_stats"]["rows_1d"] == 61

        # Protected endpoints return 401 without or with bad token.
        assert client.get("/api/v1/portfolio").status_code == 401
        assert (
            client.get("/api/v1/portfolio", headers={"X-Session-Token": "wrong"}).status_code == 401
        )

        # Authenticated endpoints succeed.
        hw = client.get("/api/v1/system/hardware", headers=headers)
        assert hw.status_code == 200
        assert "ram_total_gb" in hw.json()
        assert hw.json()["ml_status"]["device"] == "cpu"

        tickers = client.get("/api/v1/market/tickers", headers=headers)
        assert tickers.status_code == 200
        assert len(tickers.json()) >= 20

        market_status = client.get("/api/v1/market/status", headers=headers)
        assert market_status.status_code == 200
        assert market_status.json()["transport_mode"] == "paper_sim"

        candles = client.get("/api/v1/market/SBER/candles?timeframe=1d&limit=100", headers=headers)
        assert candles.status_code == 200
        assert len(candles.json()) == 60
        assert candles.json()[-1]["ema20"] is not None

        ob = client.get("/api/v1/market/SBER/orderbook?depth=10", headers=headers)
        assert ob.status_code == 200
        assert len(ob.json()["bids"]) == 10

        # Connect T-Invest token -> stored strictly in vault, masked everywhere else.
        conn = client.post(
            "/api/v1/broker/connect",
            headers=headers,
            json={"token": FAKE_PROD_TOKEN},
        )
        assert conn.status_code == 200
        conn_body = conn.json()
        assert conn_body["mode"] == "tinvest_readonly"
        assert FAKE_PROD_TOKEN not in json.dumps(conn_body)
        assert vault.get_token(vault_key_for_mode(BrokerMode.TINVEST_READONLY)) == FAKE_PROD_TOKEN

        accounts = client.get("/api/v1/broker/accounts", headers=headers)
        assert accounts.status_code == 200
        assert {row["account_id"] for row in accounts.json()} == {
            "prod-acc-1",
            "prod-acc-iis",
        }

        selected = client.post(
            "/api/v1/broker/accounts/select",
            headers=headers,
            json={"account_id": "prod-acc-iis"},
        )
        assert selected.status_code == 200
        assert selected.json()["account_id"] == "prod-acc-iis"

        margin = client.get("/api/v1/broker/margin-limits", headers=headers)
        assert margin.status_code == 200
        margin_body = margin.json()
        assert margin_body["source"] == "tinvest"
        assert margin_body["margin_status"] == "UNAVAILABLE"
        assert margin_body["cash_t0_rub"] == "250000.50"
        assert margin_body["blocked_orders_rub"] == "1250.00"
        assert margin_body["cash_t1_rub"] is None

        # Confirm SQLite broker_profiles never stores the raw token.
        engine = create_sqlite_engine(settings.resolved_sqlite_path)
        try:
            sf = make_session_factory(engine)
            with sf() as session:
                profiles = session.execute(select(BrokerProfile)).scalars().all()
                for profile in profiles:
                    assert profile.token_ref != FAKE_PROD_TOKEN
                    assert profile.label != FAKE_PROD_TOKEN
        finally:
            engine.dispose()

        # Kill-switch in read-only mode halts locally with graceful notice.
        ks_ro = client.post(
            "/api/v1/risk/kill-switch",
            headers=headers,
            json={"active": True, "reason": "Тест остановки"},
        )
        assert ks_ro.status_code == 200
        assert ks_ro.json()["trading_halted"] is True
        assert ks_ro.json()["cancelled_orders_count"] == 0
        assert "Read-Only" in (ks_ro.json()["notice"] or "")

        # Switch back to paper and verify blocked order + resume + reset.
        sw = client.post("/api/v1/broker/mode", headers=headers, json={"mode": "paper"})
        assert sw.status_code == 200
        assert sw.json()["mode"] == "paper"

        hub = app.state.hub
        with pytest.raises(BrokerError, match="Kill Switch"):
            import asyncio

            asyncio.run(
                hub.paper_broker.place_order(
                    OrderRequest(ticker="SBER", side=OrderSide.BUY, lots=1)
                )
            )

        ks_off = client.post("/api/v1/risk/kill-switch", headers=headers, json={"active": False})
        assert ks_off.status_code == 200
        assert ks_off.json()["trading_halted"] is False

        reset = client.post("/api/v1/paper/reset", headers=headers)
        assert reset.status_code == 200
        assert Decimal(reset.json()["total_equity_rub"]) == Decimal("1000000.00")


def test_websocket_auth_snapshot_and_subscribe(tmp_path: Path) -> None:
    session_token = "ws-secret-token-456"
    settings = Settings(
        data_dir=tmp_path,
        session_token=session_token,
        ws_tick_interval_sec=0.05,
    )
    store = _seed_sample_store(settings.resolved_market_dir)
    app = create_app(
        settings,
        vault=InMemoryVault(),
        market_store=store,
        moex_client=MoexIssClient(timeout=1.0),
        allow_live_moex=False,
    )

    with TestClient(app) as client:
        # Missing token must be rejected with close code 1008.
        with (
            pytest.raises(WebSocketDisconnect) as exc_info,
            client.websocket_connect("/ws/market?ticker=SBER"),
        ):
            pass
        assert exc_info.value.code == 1008

        # Valid token receives initial snapshot, handles subscribe, then receives periodic tick.
        with client.websocket_connect(f"/ws/market?ticker=SBER&token={session_token}") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"
            assert snap["ticker"] == "SBER"
            assert snap["source"] == "moex_replay"
            assert "quotes" in snap and len(snap["quotes"]) >= 20
            assert "orderbook" in snap and len(snap["orderbook"]["bids"]) == 10
            assert "portfolio_summary" in snap

            ws.send_json({"action": "subscribe", "ticker": "LKOH"})
            sub_snap = ws.receive_json()
            assert sub_snap["type"] == "snapshot"
            assert sub_snap["ticker"] == "LKOH"
            assert sub_snap["orderbook"]["ticker"] == "LKOH"

            tick = ws.receive_json()
            assert tick["type"] == "tick"
            assert tick["ticker"] == "LKOH"
