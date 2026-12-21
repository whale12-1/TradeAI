"""Tests for Windows truststore TLS helper, RiskEngine, OrderDiffService, and router."""

from __future__ import annotations

import json
import ssl
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.risk_orders import create_risk_orders_router
from src.brokers.tinvest import TInvestAdapter
from src.core import tls
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import BrokerMode, OrderSide, PortfolioSummary, Position
from src.domain.risk_engine import (
    OrderDiffRequest,
    RiskLimits,
    evaluate_order_diff,
)
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub
from src.services.orders import (
    OrderDiffBlockedError,
    OrderDiffService,
)


def _make_portfolio(
    *,
    broker_mode: BrokerMode = BrokerMode.PAPER,
    cash_rub: str = "500000.00",
    positions: list[Position] | None = None,
    daily_pnl_rub: str = "0.00",
    daily_pnl_pct: str = "0.00",
    trading_halted: bool = False,
    commission_rate_pct: str = "0.05",
) -> PortfolioSummary:
    pos_list = positions or []
    pos_val = sum((p.market_value or Decimal("0.00") for p in pos_list), Decimal("0.00"))
    cash = Decimal(cash_rub)
    return PortfolioSummary(
        broker_mode=broker_mode,
        account_id="test-acc",
        account_name="Test Account",
        cash_rub=cash,
        positions_value_rub=pos_val,
        total_equity_rub=cash + pos_val,
        daily_pnl_rub=Decimal(daily_pnl_rub),
        daily_pnl_pct=Decimal(daily_pnl_pct),
        unrealized_pnl_rub=Decimal("0.00"),
        commission_rate_pct=Decimal(commission_rate_pct),
        trading_halted=trading_halted,
        positions=pos_list,
        updated_at=datetime.now(UTC),
    )


def _make_env(
    tmp_path: Path,
    *,
    tinvest_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[MarketHub, OrderDiffService, TestClient]:
    settings = Settings(
        data_dir=tmp_path / "data",
        market_dir=tmp_path / "data" / "market",
        sqlite_path=tmp_path / "data" / "state.db",
        session_token=None,
    )
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(base_url=settings.moex_base_url, timeout=1.0)
    vault = InMemoryVault()
    hub = MarketHub(
        settings=settings,
        session_factory=session_factory,
        market_store=store,
        moex_client=moex,
        vault=vault,
        tinvest_transport=tinvest_transport,
        allow_live_moex=False,
    )
    order_service = OrderDiffService(hub=hub, session_factory=session_factory)
    app = FastAPI()
    app.include_router(create_risk_orders_router(order_service))
    client = TestClient(app)
    return hub, order_service, client


def test_tls_truststore_helpers_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = tls.create_ssl_context()
    assert ctx is not False
    assert isinstance(ctx, ssl.SSLContext) or ctx is True

    calls = 0

    class _FakeTruststore:
        @staticmethod
        def inject_into_ssl() -> None:
            nonlocal calls
            calls += 1

        @staticmethod
        def SSLContext(protocol: int) -> ssl.SSLContext:
            return ssl.SSLContext(protocol)

    monkeypatch.setattr(tls, "_configured", None)
    monkeypatch.setitem(sys.modules, "truststore", _FakeTruststore())
    assert tls.configure_windows_truststore() is True
    assert tls.configure_windows_truststore() is True
    assert calls == 1

    # Simulate broken import -> graceful fallback to False / True (never verify=False)
    class _BrokenTruststore:
        @staticmethod
        def inject_into_ssl() -> None:
            raise RuntimeError("boom")

        @staticmethod
        def SSLContext(_protocol: int) -> ssl.SSLContext:
            raise RuntimeError("boom")

    monkeypatch.delenv("TRADECURSOR_CA_BUNDLE", raising=False)
    monkeypatch.setattr(tls, "_DEFAULT_RUSSIAN_CA_BUNDLE", Path("__nonexistent_ca_bundle__.pem"))
    monkeypatch.setattr(tls, "_configured", None)
    monkeypatch.setitem(sys.modules, "truststore", _BrokenTruststore())
    assert tls.configure_windows_truststore() is False
    assert tls.create_ssl_context() is True


@pytest.mark.asyncio
async def test_clients_wire_create_ssl_context_without_disabling_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_verify: list[Any] = []
    real_async_client = httpx.AsyncClient

    class _SpyClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured_verify.append(kwargs.get("verify"))
            self._inner = real_async_client(*args, **kwargs)

        async def __aenter__(self) -> httpx.AsyncClient:
            return await self._inner.__aenter__()

        async def __aexit__(self, *exc_info: Any) -> None:
            await self._inner.__aexit__(*exc_info)

        async def aclose(self) -> None:
            await self._inner.aclose()

    sentinel_ctx = ssl.create_default_context()
    monkeypatch.setattr("src.brokers.tinvest.create_ssl_context", lambda: sentinel_ctx)
    monkeypatch.setattr("src.market_data.moex.create_ssl_context", lambda: sentinel_ctx)
    monkeypatch.setattr(httpx, "AsyncClient", _SpyClient)

    adapter = TInvestAdapter(mode=BrokerMode.TINVEST_READONLY, token="t.SECRET_TEST")
    client = adapter._make_client()
    await client.aclose()
    assert captured_verify[-1] is sentinel_ctx

    moex = MoexIssClient()
    async with moex:
        pass
    assert captured_verify[-1] is sentinel_ctx


def test_strict_decimal_validation_rejects_floats_and_non_finite() -> None:
    for bad_value in (285.4, True, "NaN", "Infinity", "-inf", ""):
        with pytest.raises(ValueError):
            OrderDiffRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                entry_price=bad_value,  # type: ignore[arg-type]
                lots=1,
            )

    req = OrderDiffRequest(
        ticker="  sber ",
        side=OrderSide.BUY,
        entry_price="285.40",  # type: ignore[arg-type]
        stop_loss=275,  # type: ignore[arg-type]
        lots=2,
    )
    assert req.ticker == "SBER"
    assert req.entry_price == Decimal("285.40")
    assert req.stop_loss == Decimal("275")


def test_risk_engine_lot_sizing_floor_and_metrics() -> None:
    portfolio = _make_portfolio(cash_rub="1000000.00")
    limits = RiskLimits(
        max_risk_per_trade_pct=Decimal("1.50"),
        max_position_weight_pct=Decimal("25.00"),
    )

    # SBER lot_size=10, entry=285.00, stop=272.00 -> risk/share=13, risk/lot=130.
    # risk_pct=1.00% -> budget=10000 -> 10000/130 = 76.92 -> ROUND_FLOOR = 76 lots (760 shares).
    # notional = 760 * 285 = 216600.00 (21.66% <= 25%)
    req = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        entry_price=Decimal("285.00"),
        stop_loss=Decimal("272.00"),
        take_profit=Decimal("311.00"),
        risk_pct=Decimal("1.00"),
    )
    ev = evaluate_order_diff(req, portfolio, limits)
    assert ev.verdict == "OK"
    assert ev.lots == 76
    assert ev.quantity == 760
    assert ev.notional_rub == Decimal("216600.00")
    assert ev.commission_rub == Decimal("108.30")
    assert ev.total_cash_impact_rub == Decimal("-216708.30")
    assert ev.risk_rub == Decimal("9880.00")
    assert ev.risk_pct == Decimal("0.99")
    assert ev.potential_profit_rub == Decimal("19760.00")
    assert ev.risk_reward_ratio == Decimal("2.00")
    assert ev.stop_distance_pct == Decimal("-4.56")
    assert ev.take_distance_pct == Decimal("9.12")
    assert ev.after.cash_rub == Decimal("783291.70")
    assert ev.after.ticker_weight_pct == Decimal("21.66")
    assert ev.after.sector_weight_pct == Decimal("21.66")
    codes = {c.code: c.severity for c in ev.checks}
    assert codes["KILL_SWITCH"] == "OK"
    assert codes["DAILY_LOSS_LIMIT"] == "OK"
    assert codes["MAX_RISK_PER_TRADE"] == "OK"
    assert codes["MAX_POSITION_WEIGHT"] == "OK"
    assert codes["CASH_CHECK"] == "OK"

    # risk_rub sizing takes precedence when both risk_rub and risk_pct are provided
    req_rub = OrderDiffRequest(
        ticker="LKOH",
        side=OrderSide.BUY,
        entry_price=Decimal("7000.00"),
        stop_loss=Decimal("6800.00"),
        risk_rub=Decimal("1500.00"),
        risk_pct=Decimal("1.00"),
    )
    ev_rub = evaluate_order_diff(req_rub, portfolio, limits)
    assert ev_rub.lots == 7  # floor(1500 / 200) = 7
    assert ev_rub.risk_rub == Decimal("1400.00")

    # notional_rub sizing floors to whole lots
    req_notional = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        entry_price=Decimal("285.00"),
        stop_loss=Decimal("270.00"),
        notional_rub=Decimal("10000.00"),
    )
    ev_notional = evaluate_order_diff(req_notional, portfolio, limits)
    assert ev_notional.lots == 3  # floor(10000 / 2850) = 3
    assert ev_notional.quantity == 30

    # Serialized JSON has strings for decimals, no floats
    dumped = ev.model_dump(mode="json")
    assert isinstance(dumped["entry_price"], str)
    assert isinstance(dumped["commission_rub"], str)


def test_risk_engine_all_block_and_warn_rules() -> None:
    sber_pos = Position(
        ticker="SBER",
        name="Сбербанк",
        quantity=100,
        lots=10,
        lot_size=10,
        avg_price=Decimal("300.00"),
        last_price=Decimal("285.00"),
        market_value=Decimal("28500.00"),
        unrealized_pnl=Decimal("-1500.00"),
        unrealized_pnl_pct=Decimal("-5.00"),
        daily_pnl=Decimal("-1500.00"),
    )
    portfolio = _make_portfolio(
        broker_mode=BrokerMode.TINVEST_READONLY,
        cash_rub="10000.00",
        positions=[sber_pos],
        daily_pnl_rub="-60000.00",
        daily_pnl_pct="-3.50",
        trading_halted=True,
    )
    limits = RiskLimits(
        trading_halted=True,
        reason="Test Halt",
        max_risk_per_trade_pct=Decimal("1.50"),
        max_position_weight_pct=Decimal("25.00"),
        daily_loss_limit_pct=Decimal("3.00"),
        max_daily_loss_rub=Decimal("50000.00"),
    )

    ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("200.00"),
            lots=10,
        ),
        portfolio,
        limits,
    )
    assert ev.verdict == "BLOCK"
    by_code = {c.code: c.severity for c in ev.checks}
    assert by_code["KILL_SWITCH"] == "BLOCK"
    assert by_code["READONLY_BROKER"] == "BLOCK"
    assert by_code["DAILY_LOSS_LIMIT"] == "BLOCK"
    assert by_code["MAX_RISK_PER_TRADE"] == "BLOCK"
    assert by_code["MAX_POSITION_WEIGHT"] == "BLOCK"
    assert by_code["INSUFFICIENT_CASH"] == "BLOCK"
    assert by_code["AVERAGING_DOWN"] == "WARN"
    assert ev.after.cash_rub < Decimal("0")

    # Missing stop-loss triggers WARN (when all else is OK)
    clean_portfolio = _make_portfolio(cash_rub="1000000.00")
    clean_limits = RiskLimits()
    no_stop_ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            lots=2,
        ),
        clean_portfolio,
        clean_limits,
    )
    assert no_stop_ev.verdict == "WARN"
    assert any(c.code == "MISSING_STOP_LOSS" and c.severity == "WARN" for c in no_stop_ev.checks)

    # Averaging down triggers WARN without blocking
    avg_ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("275.00"),
            lots=2,
        ),
        _make_portfolio(cash_rub="1000000.00", positions=[sber_pos]),
        clean_limits,
    )
    assert avg_ev.verdict == "WARN"
    assert any(c.code == "AVERAGING_DOWN" and c.severity == "WARN" for c in avg_ev.checks)

    # Insufficient position on sell triggers BLOCK
    sell_ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.SELL,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("295.00"),
            lots=20,
        ),
        _make_portfolio(cash_rub="100000.00", positions=[sber_pos]),
        clean_limits,
    )
    assert sell_ev.verdict == "BLOCK"
    assert any(c.code == "INSUFFICIENT_POSITION" and c.severity == "BLOCK" for c in sell_ev.checks)

    # Invalid stop direction on buy and sell -> SIZING_INVALID BLOCK
    bad_stop_buy = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("290.00"),
            lots=1,
        ),
        clean_portfolio,
        clean_limits,
    )
    assert any(c.code == "SIZING_INVALID" and c.severity == "BLOCK" for c in bad_stop_buy.checks)

    bad_stop_sell = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.SELL,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("280.00"),
            lots=1,
        ),
        _make_portfolio(cash_rub="100000.00", positions=[sber_pos]),
        clean_limits,
    )
    assert any(c.code == "SIZING_INVALID" and c.severity == "BLOCK" for c in bad_stop_sell.checks)

    # Index ticker and missing sizing -> SIZING_INVALID BLOCK
    idx_ev = evaluate_order_diff(
        OrderDiffRequest(ticker="IMOEX", side=OrderSide.BUY, entry_price=Decimal("2850"), lots=1),
        clean_portfolio,
        clean_limits,
    )
    assert any(c.code == "SIZING_INVALID" and c.severity == "BLOCK" for c in idx_ev.checks)

    no_size_ev = evaluate_order_diff(
        OrderDiffRequest(ticker="SBER", side=OrderSide.BUY, entry_price=Decimal("285")),
        clean_portfolio,
        clean_limits,
    )
    assert any(c.code == "SIZING_INVALID" and c.severity == "BLOCK" for c in no_size_ev.checks)


def test_risk_settings_router_and_sync(tmp_path: Path) -> None:
    _hub, _service, client = _make_env(tmp_path)

    resp = client.get("/api/v1/risk/settings")
    assert resp.status_code == 200
    data = resp.json()
    assert data["max_risk_per_trade_pct"] == "1.50"
    assert data["max_position_weight_pct"] == "25.00"
    assert data["max_position_pct"] == "25.00"
    assert data["daily_loss_limit_pct"] == "3.00"
    assert data["trading_halted"] is False

    upd = client.put(
        "/api/v1/risk/settings",
        json={
            "max_risk_per_trade_pct": "1.25",
            "max_position_weight_pct": "18.00",
            "daily_loss_limit_pct": "2.50",
            "max_daily_loss_rub": "35000.00",
        },
    )
    assert upd.status_code == 200
    u = upd.json()
    assert u["max_risk_per_trade_pct"] == "1.25"
    assert u["max_position_weight_pct"] == "18.00"
    assert u["max_position_pct"] == "18.00"
    assert u["daily_loss_limit_pct"] == "2.50"
    assert u["max_daily_loss_rub"] == "35000.00"

    assert (
        client.put("/api/v1/risk/settings", json={"daily_loss_limit_pct": "0"}).status_code == 400
    )
    assert (
        client.put("/api/v1/risk/settings", json={"max_risk_per_trade_pct": 1.5}).status_code == 422
    )


@pytest.mark.asyncio
async def test_order_diff_lifecycle_revalidation_and_trades(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pin clock to Wednesday 12:00 MSK (MAIN MOEX session) so test never depends on wall clock.
    fixed_main_utc = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    monkeypatch.setattr("src.services.orders.utc_now", lambda: fixed_main_utc)
    hub, service, client = _make_env(tmp_path)

    before_portfolio = await hub.get_portfolio()
    assert service.list_trades() == []

    # Create valid DRAFT via dict (copilot-ai compatibility) without explicit entry_price
    draft_via_service = await service.create_diff(
        {
            "ticker": "GAZP",
            "side": "buy",
            "stop_loss": "130.00",
            "take_profit": "155.00",
            "risk_pct": "0.50",
            "source": "copilot",
            "reason": "test draft",
        }
    )
    assert draft_via_service.status == "DRAFT"
    # Stage 14B: paper portfolio already holds LKOH (same sector "Нефть и газ"),
    # so CORRELATED_EXPOSURE warns while all other risk checks pass as OK.
    assert draft_via_service.verdict == "WARN"
    assert all(
        c.severity == "OK" for c in draft_via_service.checks if c.code != "CORRELATED_EXPOSURE"
    )
    assert any(c.code == "CORRELATED_EXPOSURE" for c in draft_via_service.checks)
    assert draft_via_service.lots > 0
    assert draft_via_service.entry_price == Decimal("138.50")

    # Verify creating DRAFT never executes
    after_draft_portfolio = await hub.get_portfolio()
    assert after_draft_portfolio.cash_rub == before_portfolio.cash_rub
    assert service.list_trades() == []

    # Reject JSON float in REST API
    bad_resp = client.post(
        "/api/v1/orders/diffs",
        json={"ticker": "GAZP", "side": "buy", "entry_price": 138.5, "lots": 1},
    )
    assert bad_resp.status_code == 422

    # 1) Turn on Kill Switch -> approve MUST return 409 and keep status DRAFT
    await hub.set_kill_switch(True, reason="Emergency stop")
    blocked_ks = client.post(f"/api/v1/orders/diffs/{draft_via_service.id}/approve")
    assert blocked_ks.status_code == 409
    body_ks = blocked_ks.json()
    assert body_ks["diff"]["status"] == "DRAFT"
    assert body_ks["diff"]["verdict"] == "BLOCK"
    assert any(
        c["code"] == "KILL_SWITCH" and c["severity"] == "BLOCK" for c in body_ks["diff"]["checks"]
    )
    assert service.list_trades() == []

    # 2) Turn off Kill Switch, lower max_position_weight_pct -> approve MUST block
    await hub.set_kill_switch(False)
    service.update_risk_settings(max_position_weight_pct=Decimal("1.00"))
    with pytest.raises(OrderDiffBlockedError) as exc_info:
        await service.approve_diff(draft_via_service.id)
    assert exc_info.value.diff.status == "DRAFT"
    assert any(
        c.code == "MAX_POSITION_WEIGHT" and c.severity == "BLOCK"
        for c in exc_info.value.diff.checks
    )

    # 3) Restore limit -> approve succeeds, executes, writes paper_trades, updates cash
    service.update_risk_settings(max_position_weight_pct=Decimal("25.00"))
    ok_resp = client.post(f"/api/v1/orders/diffs/{draft_via_service.id}/approve")
    assert ok_resp.status_code == 200
    executed = ok_resp.json()
    assert executed["status"] == "APPROVED_EXECUTED"
    assert executed["execution"]["status"] == "FILLED"
    assert executed["executed_at"] is not None

    after_exec = await hub.get_portfolio()
    assert after_exec.cash_rub < before_portfolio.cash_rub
    gazp_pos = next(p for p in after_exec.positions if p.ticker == "GAZP")
    assert gazp_pos.lots == draft_via_service.lots

    # Double approve -> 409
    assert client.post(f"/api/v1/orders/diffs/{draft_via_service.id}/approve").status_code == 409

    # Trades journal endpoint
    trades_resp = client.get("/api/v1/trades")
    assert trades_resp.status_code == 200
    trades = trades_resp.json()
    assert len(trades) == 1
    assert trades[0]["ticker"] == "GAZP"
    assert trades[0]["lots"] == draft_via_service.lots
    assert trades[0]["lot_size"] == 10
    assert Decimal(trades[0]["notional_rub"]) == draft_via_service.notional_rub
    assert Decimal(trades[0]["commission_rub"]) == draft_via_service.commission_rub

    # Reject flow (with optional body and empty body)
    create_resp = client.post(
        "/api/v1/orders/diffs",
        json={
            "ticker": "ROSN",
            "side": "buy",
            "entry_price": "520.00",
            "stop_loss": "500.00",
            "lots": 5,
        },
    )
    assert create_resp.status_code == 200
    diff2_id = create_resp.json()["id"]
    rej_resp = client.post(
        f"/api/v1/orders/diffs/{diff2_id}/reject",
        json={"reason": "Не хочу входить"},
    )
    assert rej_resp.status_code == 200
    assert rej_resp.json()["status"] == "REJECTED"
    assert rej_resp.json()["reason"] == "Не хочу входить"
    assert client.post(f"/api/v1/orders/diffs/{diff2_id}/approve").status_code == 409

    # Filtering list_diffs
    filtered = client.get("/api/v1/orders/diffs", params={"status": "REJECTED", "ticker": "ROSN"})
    assert filtered.status_code == 200
    assert [d["id"] for d in filtered.json()] == [diff2_id]

    assert client.post("/api/v1/orders/diffs/diff-missing/approve").status_code == 404
    assert client.post("/api/v1/orders/diffs/diff-missing/reject").status_code == 404


@pytest.mark.asyncio
async def test_readonly_mode_blocks_approve_before_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pin clock to Wednesday 12:00 MSK (MAIN MOEX session) so test never depends on wall clock.
    fixed_main_utc = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    monkeypatch.setattr("src.services.orders.utc_now", lambda: fixed_main_utc)
    called_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        called_urls.append(url)
        if url.endswith("UsersService/GetInfo"):
            return httpx.Response(200, json={"premStatus": False})
        if url.endswith("UsersService/GetAccounts"):
            return httpx.Response(
                200,
                json={"accounts": [{"id": "ro-1", "name": "RO", "status": "ACCOUNT_STATUS_OPEN"}]},
            )
        if url.endswith("OperationsService/GetPortfolio"):
            return httpx.Response(
                200,
                json={
                    "totalAmountCurrencies": {"units": "500000", "nano": 0},
                    "totalAmountPortfolio": {"units": "500000", "nano": 0},
                    "positions": [],
                },
            )
        return httpx.Response(500, json={"message": f"Unexpected URL: {url}"})

    hub, service, client = _make_env(tmp_path, tinvest_transport=httpx.MockTransport(_handler))

    # Create valid draft while in paper mode
    draft = await service.create_diff(
        {
            "ticker": "GAZP",
            "side": "buy",
            "entry_price": "138.50",
            "stop_loss": "130.00",
            "lots": 2,
        }
    )
    # Stage 14B: CORRELATED_EXPOSURE warns against pre-seeded LKOH in same sector.
    assert draft.verdict == "WARN"
    assert all(c.severity == "OK" for c in draft.checks if c.code != "CORRELATED_EXPOSURE")

    # Connect read-only broker and attempt approve
    await hub.connect_tinvest(
        "t.READONLY_FAKE_TOKEN_123456", preferred_mode=BrokerMode.TINVEST_READONLY
    )
    called_urls.clear()

    resp = client.post(f"/api/v1/orders/diffs/{draft.id}/approve")
    assert resp.status_code == 409
    data = resp.json()
    assert data["diff"]["status"] == "DRAFT"
    assert any(
        c["code"] == "READONLY_BROKER" and c["severity"] == "BLOCK" for c in data["diff"]["checks"]
    )
    assert not any("PostSandboxOrder" in u or "PostOrder" in u for u in called_urls)
    assert json.dumps(data).find("t.READONLY_FAKE_TOKEN_123456") == -1


def test_moex_session_guards_deterministic() -> None:
    from src.domain.risk_engine import classify_moex_session

    portfolio = _make_portfolio(cash_rub="1000000.00")
    limits = RiskLimits()
    req = OrderDiffRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        entry_price=Decimal("285.00"),
        stop_loss=Decimal("272.00"),
        take_profit=Decimal("311.00"),
        lots=2,
    )

    # Wednesday 12:00 MSK -> MAIN session (clean OK)
    main_utc = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    assert classify_moex_session(main_utc).session == "MAIN"
    ev_main = evaluate_order_diff(req, portfolio, limits, now_utc=main_utc)
    assert ev_main.verdict == "OK"
    assert not any(c.code in ("THIN_SESSION_MARKET", "OVERNIGHT_GAP_RISK") for c in ev_main.checks)

    # Wednesday 20:00 MSK -> EVENING thin session (WARN)
    evening_utc = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)
    assert classify_moex_session(evening_utc).session == "EVENING"
    ev_eve = evaluate_order_diff(req, portfolio, limits, now_utc=evening_utc)
    assert ev_eve.verdict == "WARN"
    assert any(c.code == "THIN_SESSION_MARKET" and c.severity == "WARN" for c in ev_eve.checks)

    # Wednesday 18:30 MSK -> MAIN closing in 20 min (OVERNIGHT_GAP_RISK WARN)
    closing_utc = datetime(2026, 12, 16, 15, 30, tzinfo=UTC)
    ev_close = evaluate_order_diff(req, portfolio, limits, now_utc=closing_utc)
    assert ev_close.verdict == "WARN"
    assert any(c.code == "OVERNIGHT_GAP_RISK" and c.severity == "WARN" for c in ev_close.checks)

    # Saturday 12:00 MSK -> WEEKEND thin session (WARN)
    weekend_utc = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
    assert classify_moex_session(weekend_utc).session == "WEEKEND"
    ev_wknd = evaluate_order_diff(req, portfolio, limits, now_utc=weekend_utc)
    assert ev_wknd.verdict == "WARN"
    assert any(c.code == "THIN_SESSION_MARKET" and c.severity == "WARN" for c in ev_wknd.checks)

    # Sunday 22:00 MSK -> CLOSED
    closed_utc = datetime(2026, 12, 20, 19, 0, tzinfo=UTC)
    st_closed = classify_moex_session(closed_utc)
    assert st_closed.session == "CLOSED"
    assert st_closed.is_open is False
    assert st_closed.is_thin is False
