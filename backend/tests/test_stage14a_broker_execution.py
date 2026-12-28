"""Stage 14A tests: server-side stops, margin/GO/NKD, reconciliation, and tinvest_live wall."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.api.app import create_app
from src.bots.runner import BotBlockedError, BotRunnerService
from src.brokers.base import (
    BrokerError,
    ReadOnlyBrokerError,
    StopOrderRequest,
)
from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest import TInvestAdapter, _decimal_to_quotation, _snap_to_price_step
from src.core.config import Settings
from src.core.vault import InMemoryVault, vault_key_for_mode
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.quik_store import ReconciliationReportRecord, init_quik_db
from src.db.sqlite import (
    PaperPosition,
    RiskAuditEvent,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.conditional_orders import ConditionalOrderType
from src.domain.models import BrokerMode, Candle, OrderSide, Timeframe
from src.domain.risk_engine import OrderDiffRequest
from src.services.conditional_orders import ConditionalOrderService
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffBlockedError, OrderDiffService
from src.services.reconciliation import ReconciliationService


def _make_settings(tmp_path: Path, *, allow_live: bool = False) -> Settings:
    return Settings(
        data_dir=tmp_path,
        sqlite_path=tmp_path / "test.db",
        market_dir=tmp_path / "market",
        models_dir=tmp_path / "models",
        blackbox_dir=tmp_path / "blackbox",
        allow_live_trading=allow_live,
    )


def _mock_tinvest_transport(
    calls: list[tuple[str, dict[str, Any]]],
    *,
    margin_error: bool = False,
    active_orders: list[dict[str, Any]] | None = None,
    stop_orders: list[dict[str, Any]] | None = None,
    positions: list[dict[str, Any]] | None = None,
) -> httpx.MockTransport:
    active_list = list(active_orders or [])
    stop_list = list(stop_orders or [])

    def handler(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.split(".")[-1]
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((endpoint, payload))

        if endpoint in ("UsersService/GetAccounts", "SandboxService/GetSandboxAccounts"):
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {"id": "acc-1", "name": "Test Acc", "status": "ACCOUNT_STATUS_OPEN"}
                    ]
                },
            )
        if endpoint == "InstrumentsService/FindInstrument":
            query = str(payload.get("query") or "").upper()
            if query == "CNYRUBF":
                return httpx.Response(
                    200,
                    json={
                        "instruments": [
                            {"ticker": "CNYRUBF", "classCode": "RFUD", "uid": "uid-cny", "lot": 1}
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "ticker": query or "SBER",
                            "classCode": "TQBR",
                            "uid": "uid-sber",
                            "lot": 10,
                        }
                    ]
                },
            )
        if endpoint == "StopOrdersService/PostStopOrder":
            return httpx.Response(200, json={"stopOrderId": "stop-srv-001"})
        if endpoint == "StopOrdersService/GetStopOrders":
            return httpx.Response(200, json={"stopOrders": stop_list})
        if endpoint == "StopOrdersService/CancelStopOrder":
            return httpx.Response(200, json={"time": "2026-12-20T10:00:00Z"})
        if endpoint in ("OrdersService/GetOrders", "SandboxService/GetSandboxOrders"):
            return httpx.Response(200, json={"orders": active_list})
        if endpoint in ("OrdersService/CancelOrder", "SandboxService/CancelSandboxOrder"):
            return httpx.Response(200, json={"time": "2026-12-20T10:00:00Z"})
        if endpoint in ("OrdersService/PostOrder", "SandboxService/PostSandboxOrder"):
            return httpx.Response(
                200,
                json={
                    "orderId": "ord-live-001",
                    "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
                    "executedOrderPrice": {"units": "285", "nano": 400000000},
                    "executedCommission": {"units": "1", "nano": 420000000},
                },
            )
        if endpoint in ("OperationsService/GetPortfolio", "SandboxService/GetSandboxPortfolio"):
            pos_payload = (
                positions
                if positions is not None
                else [
                    {
                        "ticker": "CNYRUBF",
                        "instrumentType": "futures",
                        "quantity": {"units": "2", "nano": 0},
                        "quantityLots": {"units": "2", "nano": 0},
                        "averagePositionPrice": {"units": "13", "nano": 200000000},
                        "currentPrice": {"units": "13", "nano": 500000000},
                        "varMargin": {"units": "600", "nano": 0},
                        "dailyYield": {"units": "200", "nano": 0},
                    },
                    {
                        "ticker": "SU26238RMFS4",
                        "instrumentType": "bond",
                        "quantity": {"units": "10", "nano": 0},
                        "quantityLots": {"units": "10", "nano": 0},
                        "averagePositionPrice": {"units": "550", "nano": 0},
                        "currentPrice": {"units": "560", "nano": 0},
                        "currentNkd": {"units": "12", "nano": 500000000},
                        "dailyYield": {"units": "50", "nano": 0},
                    },
                ]
            )
            return httpx.Response(
                200,
                json={
                    "totalAmountCurrencies": {"units": "250000", "nano": 0},
                    "totalAmountPortfolio": {"units": "300000", "nano": 0},
                    "positions": pos_payload,
                },
            )
        if endpoint == "UsersService/GetMarginAttributes":
            if margin_error:
                return httpx.Response(400, json={"message": "Margin trading disabled"})
            return httpx.Response(
                200,
                json={
                    "liquidPortfolio": {"units": "295000", "nano": 0},
                    "startingMargin": {"units": "45000", "nano": 0},
                    "minimalMargin": {"units": "22500", "nano": 0},
                },
            )
        return httpx.Response(200, json={})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_tinvest_server_stop_orders_decimal_and_idempotency() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_LIVE,
        token="t.secret-live-token",
        account_id="acc-1",
        transport=_mock_tinvest_transport(
            calls,
            stop_orders=[
                {
                    "stopOrderId": "stop-srv-001",
                    "ticker": "CNYRUBF",
                    "direction": "STOP_ORDER_DIRECTION_SELL",
                    "orderType": "STOP_ORDER_TYPE_STOP_LIMIT",
                    "lotsRequested": 2,
                    "stopPrice": {"units": "13", "nano": 100000000},
                    "price": {"units": "13", "nano": 50000000},
                    "status": "ACTIVE",
                }
            ],
        ),
    )

    # Check exact Decimal snapping and Quotation encoding for FORTS (0.001 step).
    assert _snap_to_price_step(Decimal("13.1234"), Decimal("0.001")) == Decimal("13.123")
    assert _decimal_to_quotation(Decimal("13.123")) == {"units": "13", "nano": 123000000}

    req = StopOrderRequest(
        ticker="CNYRUBF",
        side=OrderSide.SELL,
        lots=2,
        stop_order_type="STOP_LIMIT",
        stop_price=Decimal("13.1234"),
        price=Decimal("13.0996"),
        client_order_id="cnd-abc123",
    )
    res = await adapter.post_stop_order(req)
    assert res.stop_order_id == "stop-srv-001"
    assert res.execution_venue == "BROKER_SERVER"
    assert res.stop_price == Decimal("13.123")
    assert res.limit_price == Decimal("13.100")

    post_call = next(payload for ep, payload in calls if ep == "StopOrdersService/PostStopOrder")
    expected_uid = str(uuid.uuid5(uuid.NAMESPACE_URL, "tradecursor:stop:cnd-abc123"))
    assert post_call["orderId"] == expected_uid
    assert post_call["stopPrice"] == {"units": "13", "nano": 123000000}
    assert post_call["price"] == {"units": "13", "nano": 100000000}
    assert post_call["stopOrderType"] == "STOP_ORDER_TYPE_STOP_LIMIT"

    stops = await adapter.get_stop_orders()
    assert len(stops) == 1
    assert stops[0].id == "stop-srv-001"
    assert stops[0].execution_venue == "BROKER_SERVER"

    cancelled = await adapter.cancel_stop_order("stop-srv-001")
    assert cancelled is True
    assert any(ep == "StopOrdersService/CancelStopOrder" for ep, _ in calls)


@pytest.mark.asyncio
async def test_tinvest_readonly_blocks_server_stops_before_http() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="t.readonly-token",
        account_id="acc-1",
        transport=_mock_tinvest_transport(calls),
    )
    with pytest.raises(ReadOnlyBrokerError):
        await adapter.post_stop_order(
            StopOrderRequest(
                ticker="SBER",
                side=OrderSide.SELL,
                lots=1,
                stop_order_type="STOP_LOSS",
                stop_price=Decimal("280.00"),
            )
        )
    with pytest.raises(ReadOnlyBrokerError):
        await adapter.cancel_stop_order("stop-1")
    assert calls == []


@pytest.mark.asyncio
async def test_tinvest_portfolio_margin_var_margin_and_nkd() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="t.ro-token",
        account_id="acc-1",
        transport=_mock_tinvest_transport(calls, margin_error=False),
    )
    portfolio = await adapter.get_portfolio()
    assert portfolio.margin_enabled is True
    assert portfolio.liquid_portfolio_rub == Decimal("295000.00")
    assert portfolio.starting_margin_rub == Decimal("45000.00")
    assert portfolio.minimal_margin_rub == Decimal("22500.00")
    assert portfolio.free_margin_rub == Decimal("250000.00")
    assert portfolio.variation_margin_rub == Decimal("600.00")
    # 10 bonds * 12.50 NKD = 125.00 RUB
    assert portfolio.accrued_interest_rub == Decimal("125.00")

    # Margin disabled fallback must not crash.
    adapter_nomargin = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="t.ro-token",
        account_id="acc-1",
        transport=_mock_tinvest_transport([], margin_error=True),
    )
    p2 = await adapter_nomargin.get_portfolio()
    assert p2.margin_enabled is False
    assert p2.free_margin_rub == Decimal("250000.00")


def test_paper_portfolio_forts_go_and_variation_margin(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "paper.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    paper = PaperBrokerAdapter(sf)
    with sf() as session:
        session.add(
            PaperPosition(
                account_id=paper.account_id,
                ticker="CNYRUBF",
                quantity=2,
                lot_size=1,
                avg_price=Decimal("13.000"),
                updated_at=datetime.now(tz=UTC),
            )
        )
        session.commit()

    summary = paper.build_portfolio_summary(price_overrides={"CNYRUBF": Decimal("13.200")})
    assert summary.margin_enabled is True
    # CNYRUBF initial_margin_rub = 995.35 * 2 = 1990.70
    assert summary.starting_margin_rub == Decimal("1990.70")
    # Variation margin: 2 * (13.200 - 13.000) * 1000 = 400.00 RUB
    assert summary.variation_margin_rub == Decimal("400.00")
    assert summary.free_margin_rub == summary.total_equity_rub - summary.starting_margin_rub
    assert summary.leverage_ratio > Decimal("0")
    assert summary.accrued_interest_rub == Decimal("0")
    engine.dispose()


@pytest.mark.asyncio
async def test_kill_switch_and_cancel_all_cancel_all_three_classes(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, allow_live=True)
    engine = create_sqlite_engine(cfg.resolved_sqlite_path)
    init_sqlite_db(engine)
    init_quik_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_LIVE), "t.live-key")
    calls: list[tuple[str, dict[str, Any]]] = []
    transport = _mock_tinvest_transport(
        calls,
        active_orders=[{"orderId": "lim-1", "ticker": "SBER", "lotsRequested": 1}],
        stop_orders=[
            {
                "stopOrderId": "stop-srv-001",
                "ticker": "SBER",
                "direction": "STOP_ORDER_DIRECTION_SELL",
                "orderType": "STOP_ORDER_TYPE_STOP_LIMIT",
                "lotsRequested": 1,
                "stopPrice": {"units": "280", "nano": 0},
            }
        ],
    )
    hub = MarketHub(
        settings=cfg,
        session_factory=sf,
        market_store=MarketStore(cfg.resolved_market_dir),
        moex_client=None,  # type: ignore[arg-type]
        vault=vault,
        tinvest_transport=transport,
        allow_live_moex=False,
    )
    hub.switch_mode(BrokerMode.TINVEST_LIVE, confirm_phrase="LIVE", reconciliation_ok=True)
    cond = ConditionalOrderService(sf, hub)
    hub.set_conditional_cancel_all(cond.cancel_all)

    # Creating new LOCAL_TERMINAL conditional orders in LIVE is blocked (Stage 21B-3 / Phase 1).
    # Simulate a legacy ACTIVE local order in SQLite so cancel-all still sweeps all 3 classes.
    from src.db.quik_store import ConditionalOrderRecord
    from src.services.conditional_orders import ConditionalOrderBlockedError

    with pytest.raises(ConditionalOrderBlockedError, match="LOCAL_TERMINAL_FORBIDDEN_IN_LIVE"):
        cond.create_draft(
            ticker="SBER",
            side=OrderSide.SELL,
            order_type=ConditionalOrderType.TRAILING_STOP,
            lots=1,
            trail_offset_pct=Decimal("2.0"),
            reference_price=Decimal("285.00"),
        )

    def _seed_legacy_local(order_id: str) -> None:
        now_ts = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
        with sf() as session:
            session.add(
                ConditionalOrderRecord(
                    id=order_id,
                    broker_mode=BrokerMode.PAPER.value,
                    ticker="SBER",
                    trigger_ticker="SBER",
                    ticker_name="Сбербанк",
                    side=OrderSide.SELL.value,
                    order_type=ConditionalOrderType.TRAILING_STOP.value,
                    status="ACTIVE",
                    lots=1,
                    quantity=10,
                    lot_size=10,
                    trigger_price=Decimal("279.30"),
                    limit_price=Decimal("278.00"),
                    protective_spread_pct=Decimal("0.30"),
                    estimated_notional_rub=Decimal("2780.00"),
                    estimated_commission_rub=Decimal("1.39"),
                    max_slippage_rub=Decimal("13.00"),
                    execution_venue="LOCAL_TERMINAL",
                    created_at=now_ts,
                    updated_at=now_ts,
                )
            )
            session.commit()

    _seed_legacy_local("legacy-local-1")

    breakdown = await hub.cancel_all_orders_breakdown(include_conditional=True)
    assert breakdown["active_orders_cancelled"] == 1
    assert breakdown["broker_stops_cancelled"] == 1
    assert breakdown["conditional_orders_cancelled"] == 1
    assert breakdown["cancelled_count"] == 3
    assert any(ep == "OrdersService/CancelOrder" for ep, _ in calls)
    assert any(ep == "StopOrdersService/CancelStopOrder" for ep, _ in calls)

    # Re-seed a legacy local order and test Kill Switch
    _seed_legacy_local("legacy-local-2")
    calls.clear()
    ks = await hub.set_kill_switch(True, reason="test")
    assert ks["trading_halted"] is True
    assert ks["cancelled_orders_count"] == 3
    assert any(ep == "OrdersService/CancelOrder" for ep, _ in calls)
    assert any(ep == "StopOrdersService/CancelStopOrder" for ep, _ in calls)
    engine.dispose()


@pytest.mark.asyncio
async def test_reconciliation_detects_drift_without_resubmitting(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, allow_live=True)
    engine = create_sqlite_engine(cfg.resolved_sqlite_path)
    init_sqlite_db(engine)
    init_quik_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_SANDBOX), "t.sbx-key")
    calls: list[tuple[str, dict[str, Any]]] = []
    transport = _mock_tinvest_transport(
        calls,
        active_orders=[{"orderId": "orphan-99", "ticker": "SBER", "lotsRequested": 2}],
        stop_orders=[],
        positions=[
            {
                "ticker": "SBER",
                "instrumentType": "share",
                "quantity": {"units": "30", "nano": 0},
                "quantityLots": {"units": "3", "nano": 0},
                "averagePositionPrice": {"units": "290", "nano": 0},
                "currentPrice": {"units": "295", "nano": 0},
            }
        ],
    )
    hub = MarketHub(
        settings=cfg,
        session_factory=sf,
        market_store=MarketStore(cfg.resolved_market_dir),
        moex_client=None,  # type: ignore[arg-type]
        vault=vault,
        tinvest_transport=transport,
        allow_live_moex=False,
    )
    hub.switch_mode(BrokerMode.TINVEST_SANDBOX)
    cond = ConditionalOrderService(sf, hub)
    # Create server-side stop draft and activate it (broker_stop_order_id='stop-srv-001')
    draft = cond.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.STOP_LIMIT,
        lots=1,
        trigger_price=Decimal("280.00"),
    )[0]
    assert draft.execution_venue == "BROKER_SERVER"
    await cond.approve_async(draft.id)

    rec = ReconciliationService(sf, hub, conditional_service=cond)
    calls.clear()
    report = await rec.reconcile(
        trigger="reconnect",
        local_positions_override={"SBER": (1, "285.00")},
        local_active_order_ids_override={"missing-1": "SBER"},
    )
    assert report.status == "DRIFT_DETECTED"
    kinds = {d.kind for d in report.discrepancies}
    assert "ORPHAN_BROKER_ORDER" in kinds
    assert "MISSING_LOCAL_ORDER" in kinds
    assert "POSITION_DRIFT" in kinds

    # Must NEVER re-submit any order during reconciliation!
    forbidden = (
        "OrdersService/PostOrder",
        "SandboxService/PostSandboxOrder",
        "StopOrdersService/PostStopOrder",
    )
    assert not any(ep in forbidden for ep, _ in calls)

    # Server stop missing at broker was safely transitioned to CANCELLED
    refreshed = cond.list_orders(ticker="SBER")
    assert refreshed[0].status.value == "CANCELLED"

    # Report persisted in SQLite
    with sf() as session:
        rows = session.execute(select(ReconciliationReportRecord)).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == "DRIFT_DETECTED"
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [False, True])
async def test_reconciliation_after_sandbox_flatten(tmp_path: Path, confirmed: bool) -> None:
    cfg = _make_settings(tmp_path)
    engine = create_sqlite_engine(cfg.resolved_sqlite_path)
    init_sqlite_db(engine)
    init_quik_db(engine)
    sf = make_session_factory(engine)
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_SANDBOX), "t.sbx-key")
    positions = [
        {
            "ticker": "SBER",
            "instrumentType": "share",
            "quantity": {"units": "10", "nano": 0},
            "quantityLots": {"units": "1", "nano": 0},
            "averagePositionPrice": {"units": "290", "nano": 0},
        }
    ]
    hub = MarketHub(
        settings=cfg,
        session_factory=sf,
        market_store=MarketStore(cfg.resolved_market_dir),
        moex_client=None,  # type: ignore[arg-type]
        vault=vault,
        tinvest_transport=_mock_tinvest_transport([], positions=positions),
        allow_live_moex=False,
    )
    hub.switch_mode(BrokerMode.TINVEST_SANDBOX)
    rec = ReconciliationService(sf, hub)
    initial = await rec.reconcile()
    assert initial.status == "OK"
    assert initial.account_id
    if confirmed:
        rec.confirm_sandbox_flatten(
            account_id=initial.account_id, ticker="SBER", lots=1, avg_price=Decimal("290.00")
        )
    positions.clear()
    report = await rec.reconcile()
    assert report.status == ("OK" if confirmed else "DRIFT_DETECTED")
    assert [d.kind for d in report.discrepancies] == ([] if confirmed else ["POSITION_DRIFT"])
    engine.dispose()


@pytest.mark.asyncio
async def test_tinvest_live_wall_blocks_bots_and_non_human_orders(tmp_path: Path) -> None:
    cfg_denied = _make_settings(tmp_path / "denied", allow_live=False)
    e1 = create_sqlite_engine(cfg_denied.resolved_sqlite_path)
    init_sqlite_db(e1)
    init_quik_db(e1)
    sf1 = make_session_factory(e1)
    vault1 = InMemoryVault()
    vault1.set_token(vault_key_for_mode(BrokerMode.TINVEST_LIVE), "t.live-token")
    hub_denied = MarketHub(
        settings=cfg_denied,
        session_factory=sf1,
        market_store=MarketStore(cfg_denied.resolved_market_dir),
        moex_client=None,  # type: ignore[arg-type]
        vault=vault1,
        tinvest_transport=_mock_tinvest_transport([]),
        allow_live_moex=False,
    )
    with pytest.raises(BrokerError, match="ALLOW_LIVE_TRADING"):
        hub_denied.switch_mode(
            BrokerMode.TINVEST_LIVE, confirm_phrase="LIVE", reconciliation_ok=True
        )
    e1.dispose()

    # Now enable live flag and verify confirm_phrase + reconciliation_ok + AI-to-Money wall
    cfg = _make_settings(tmp_path / "live", allow_live=True)
    engine = create_sqlite_engine(cfg.resolved_sqlite_path)
    init_sqlite_db(engine)
    init_quik_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    store = MarketStore(cfg.resolved_market_dir)
    # Seed minimal bars so BotRunnerService can run a live cycle
    base_ts = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    store.upsert_candles(
        Timeframe.H1,
        [
            Candle(
                ticker="SBER",
                timeframe=Timeframe.H1,
                ts=base_ts,
                open=Decimal("285"),
                high=Decimal("286"),
                low=Decimal("284"),
                close=Decimal("285.5"),
                volume=Decimal("1000"),
            )
        ],
    )
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_LIVE), "t.live-token")
    calls: list[tuple[str, dict[str, Any]]] = []
    hub = MarketHub(
        settings=cfg,
        session_factory=sf,
        market_store=store,
        moex_client=None,  # type: ignore[arg-type]
        vault=vault,
        tinvest_transport=_mock_tinvest_transport(calls),
        allow_live_moex=False,
    )
    bot_handler_calls = 0

    def _paper_handler(_sig: dict[str, Any]) -> dict[str, Any]:
        nonlocal bot_handler_calls
        bot_handler_calls += 1
        return {"status": "PAPER_SUBMITTED"}

    bot_runner = BotRunnerService(
        session_factory=sf,
        market_store=store,
        kill_switch_provider=hub.is_trading_halted,
        broker_mode_provider=lambda: hub.active_mode,
        paper_order_handler=_paper_handler,
    )
    hub.set_on_enter_live_mode(bot_runner.demote_paper_bots_for_live)

    # Put a bot in PAPER while in paper mode
    bots = bot_runner.get_tournament()["bots"]
    bot_id = str(bots[0]["bot_id"])
    bot_runner.set_mode(bot_id, "PAPER")

    with pytest.raises(BrokerError, match="confirm_phrase"):
        hub.switch_mode(BrokerMode.TINVEST_LIVE, confirm_phrase="YES", reconciliation_ok=True)
    with pytest.raises(BrokerError, match="ReconciliationService"):
        hub.switch_mode(BrokerMode.TINVEST_LIVE, confirm_phrase="LIVE", reconciliation_ok=False)

    # Valid switch into tinvest_live auto-demotes PAPER bot -> SHADOW
    hub.switch_mode(BrokerMode.TINVEST_LIVE, confirm_phrase="LIVE", reconciliation_ok=True)
    assert hub.active_mode == BrokerMode.TINVEST_LIVE
    after_bots = {str(b["bot_id"]): b for b in bot_runner.get_tournament()["bots"]}
    assert after_bots[bot_id]["mode"] == "SHADOW"

    # Attempting to re-enable PAPER bot while in tinvest_live is hard-blocked
    with pytest.raises(BotBlockedError, match="AI-to-Money"):
        bot_runner.set_mode(bot_id, "PAPER")
    assert bot_handler_calls == 0

    # OrderDiffService blocks non-human sources in tinvest_live
    order_svc = OrderDiffService(hub, sf)
    for bad_source in ("bot_paper:ema", "ai_copilot", "copilot", "plugin:alpha"):
        draft = await order_svc.create_diff(
            OrderDiffRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                order_type="LIMIT",
                limit_price=Decimal("285.00"),
                entry_price=Decimal("285.00"),
                stop_loss=Decimal("280.00"),
                lots=1,
                source=bad_source,
            ),
            now_utc=datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
        )
        with pytest.raises(OrderDiffBlockedError, match="AI-to-Money"):
            await order_svc.approve_diff(
                draft.id,
                now_utc=datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
            )
    assert not any(ep == "OrdersService/PostOrder" for ep, _ in calls)

    with sf() as session:
        audit_events = (
            session.execute(
                select(RiskAuditEvent).where(RiskAuditEvent.event_type == "ai_to_money_blocked")
            )
            .scalars()
            .all()
        )
        assert len(audit_events) == 4
    engine.dispose()


def test_reconcile_and_live_mode_api_endpoints(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, allow_live=False)
    vault = InMemoryVault()
    app = create_app(
        settings=cfg,
        vault=vault,
        tinvest_transport=_mock_tinvest_transport([]),
        allow_live_moex=False,
    )
    with TestClient(app) as client:
        st = client.get("/api/v1/broker/reconcile/status")
        assert st.status_code == 200
        assert st.json()["status"] == "OK"

        rec = client.post("/api/v1/broker/reconcile")
        assert rec.status_code == 200
        assert rec.json()["status"] == "OK"

        denied = client.post(
            "/api/v1/broker/mode",
            json={"mode": "tinvest_live", "confirm_phrase": "LIVE"},
        )
        assert denied.status_code == 400
        assert "ALLOW_LIVE_TRADING" in denied.json()["detail"]

        cancel_res = client.post("/api/v1/orders/cancel-all")
        assert cancel_res.status_code == 200
        body = cancel_res.json()
        assert "cancelled_count" in body
        assert "broker_stops_cancelled" in body
        assert "conditional_orders_cancelled" in body
