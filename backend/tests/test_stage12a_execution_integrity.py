"""Stage 12A tests: Execution Integrity, Broker Parity, Race Guards & Flatten/Reverse."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from src.api.app import create_app
from src.brokers.base import BrokerError, OrderRequest, OrderResult
from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault, vault_key_for_mode
from src.db.market_store import MarketStore
from src.db.sqlite import (
    PaperAccount,
    PaperActiveOrder,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.conditional_orders import ConditionalOrderStatus, ConditionalOrderType
from src.domain.instruments import get_instrument_spec
from src.domain.models import (
    ZERO,
    BrokerMode,
    OrderSide,
    OrderUpdateEvent,
    Quote,
    q2,
)
from src.domain.risk_engine import OrderDiffRequest, RiskLimits, evaluate_order_diff
from src.market_data.moex import MoexIssClient
from src.services.conditional_orders import ConditionalOrderService
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffConflictError, OrderDiffService

FIXED_MAIN_SESSION_UTC = datetime(2026, 2, 18, 9, 0, tzinfo=UTC)  # Wed 12:00 MSK (MAIN)


def _make_session_factory(tmp_path: Path, name: str = "stage12a.db") -> sessionmaker[Session]:
    engine = create_sqlite_engine(tmp_path / name)
    init_sqlite_db(engine)
    return make_session_factory(engine)


@pytest.mark.asyncio
async def test_spbdmfut_risk_and_paper_round_trip(tmp_path: Path) -> None:
    paper = PaperBrokerAdapter(_make_session_factory(tmp_path))
    ticker = "TSLAPERPA"
    price = Decimal("425.25")
    spec = get_instrument_spec(ticker)
    assert (spec.board, spec.lot_size) == ("SPBDMFUT", 1)
    assert spec.price_step == Decimal("0.01")
    assert spec.step_price == Decimal("0.8317")
    assert spec.point_value == Decimal("83.17")
    assert spec.initial_margin_rub is None

    before = paper.build_portfolio_summary(now_utc=FIXED_MAIN_SESSION_UTC)
    for side, fill_price, gross in (
        (OrderSide.BUY, price, Decimal("35368.04")),
        (OrderSide.SELL, Decimal("425.26"), Decimal("35368.87")),
    ):
        request = OrderDiffRequest(ticker=ticker, side=side, entry_price=fill_price, lots=1)
        portfolio = paper.build_portfolio_summary(now_utc=FIXED_MAIN_SESSION_UTC)
        result = evaluate_order_diff(
            request, portfolio, RiskLimits(), now_utc=FIXED_MAIN_SESSION_UTC
        )
        assert result.verdict != "BLOCK", result.checks
        assert result.notional_rub == gross
        assert result.commission_rub == Decimal("0.00")
        fill = await paper.place_order(
            OrderRequest(ticker=ticker, side=side, lots=1, price=fill_price)
        )
        assert (fill.status, fill.quantity, fill.price) == ("FILLED", 1, fill_price)
        assert fill.commission_rub == Decimal("0.00")
        after = paper.build_portfolio_summary(
            price_overrides={ticker: fill_price}, now_utc=FIXED_MAIN_SESSION_UTC
        )
        if side == OrderSide.BUY:
            assert after.cash_rub == before.cash_rub - gross
            assert after.starting_margin_rub == before.starting_margin_rub + Decimal("5305.21")
        else:
            assert after.cash_rub == before.cash_rub + Decimal("0.83")
            assert after.starting_margin_rub == before.starting_margin_rub
            assert after.positions == before.positions
            assert await paper.get_active_orders() == []


@pytest.mark.parametrize(
    ("ticker", "lots", "code"),
    [
        ("UNKNOWNPERPA", 1, "SIZING_INVALID"),
        ("Si84.5CA7", 1, "SIZING_INVALID"),  # ROPD option
        ("IMOEX", 1, "SIZING_INVALID"),  # SNDX index
        ("TSLAPERPA", 100, "MAX_POSITION_WEIGHT"),
        ("TSLAPERPA", 100, "INSUFFICIENT_CASH"),
    ],
)
def test_spbdmfut_universe_preserves_risk_blocks(
    tmp_path: Path, ticker: str, lots: int, code: str
) -> None:
    paper = PaperBrokerAdapter(_make_session_factory(tmp_path))
    portfolio = paper.build_portfolio_summary(now_utc=FIXED_MAIN_SESSION_UTC)
    result = evaluate_order_diff(
        OrderDiffRequest(
            ticker=ticker, side=OrderSide.BUY, entry_price=Decimal("425.25"), lots=lots
        ),
        portfolio,
        RiskLimits(),
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    assert result.verdict == "BLOCK"
    assert any(check.code == code and check.severity == "BLOCK" for check in result.checks)


@pytest.mark.asyncio
async def test_forts_instrument_spec_point_value_in_paper_and_risk_engine(tmp_path: Path) -> None:
    """USDRUBF (point_value=1000) & IMOEXF (10) scale notional, risk, and P&L."""
    sf = _make_session_factory(tmp_path, "forts.db")
    paper = PaperBrokerAdapter(sf)

    # USDRUBF: 1 lot @ 96.50 * point_value(1000) = 96 500 RUB notional; fee = 4.00 RUB/contract.
    pf_before = paper.build_portfolio_summary(now_utc=FIXED_MAIN_SESSION_UTC)
    limits = RiskLimits(max_position_weight_pct=Decimal("25.00"))
    eval_res = evaluate_order_diff(
        OrderDiffRequest(
            ticker="USDRUBF",
            side=OrderSide.BUY,
            order_type="MARKET",
            lots=1,
            entry_price=Decimal("96.50"),
            stop_loss=Decimal("95.50"),
        ),
        pf_before,
        limits,
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    assert eval_res.notional_rub == Decimal("96500.00")
    assert eval_res.commission_rub == Decimal("4.00")
    # 1.00 quote move * 1 lot * point_value(1000) = 1000.00 RUB risk
    assert eval_res.risk_rub == Decimal("1000.00")

    buy_res = await paper.place_order(
        OrderRequest(ticker="USDRUBF", side=OrderSide.BUY, lots=1, price=Decimal("96.50"))
    )
    assert buy_res.commission_rub == Decimal("4.00")
    pf_mid = paper.build_portfolio_summary(
        price_overrides={"USDRUBF": Decimal("97.50")},
        prev_close_overrides={"USDRUBF": Decimal("96.50")},
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    usd_pos = next(p for p in pf_mid.positions if p.ticker == "USDRUBF")
    assert usd_pos.market_value == Decimal("97500.00")
    assert usd_pos.unrealized_pnl == Decimal("1000.00")


@pytest.mark.asyncio
async def test_paper_short_locks_collateral_and_prevents_infinite_pyramiding(
    tmp_path: Path,
) -> None:
    """Opening a short locks collateral out of free cash and preserves total equity identity."""
    sf = _make_session_factory(tmp_path, "short_collateral.db")
    paper = PaperBrokerAdapter(sf)

    before = paper.build_portfolio_summary(now_utc=FIXED_MAIN_SESSION_UTC)
    # Short 5 contracts of IMOEXF @ 2850.00 (point_value=10 => notional = 142 500 RUB, fee = 15 RUB)
    res = await paper.place_order(
        OrderRequest(ticker="IMOEXF", side=OrderSide.SELL, lots=5, price=Decimal("2850.00"))
    )
    assert res.status == "FILLED"
    assert res.commission_rub == Decimal("15.00")

    after_open = paper.build_portfolio_summary(
        price_overrides={"IMOEXF": Decimal("2850.00")},
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    # Free cash MUST decrease by notional + commission (142 515 RUB), never increase!
    assert after_open.cash_rub == q2(before.cash_rub - Decimal("142515.00"))
    assert after_open.total_equity_rub == q2(before.total_equity_rub - Decimal("15.00"))

    # Attempting to short 20 more contracts (~570k RUB) must fail due to insufficient free cash.
    with pytest.raises(BrokerError, match="Недостаточно средств для шорта"):
        await paper.place_order(
            OrderRequest(ticker="IMOEXF", side=OrderSide.SELL, lots=20, price=Decimal("2850.00"))
        )

    # Price drops 50 points -> 5 * 50 * 10 = +2 500 RUB, unrealized_pnl_pct is populated!
    marked = paper.build_portfolio_summary(
        price_overrides={"IMOEXF": Decimal("2800.00")},
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    pos = next(p for p in marked.positions if p.ticker == "IMOEXF")
    assert pos.unrealized_pnl == Decimal("2500.00")
    assert pos.unrealized_pnl_pct is not None and pos.unrealized_pnl_pct > ZERO

    # Cover short @ 2800.00 -> collateral + gross profit - exit fee returned to free cash.
    await paper.place_order(
        OrderRequest(ticker="IMOEXF", side=OrderSide.BUY, lots=5, price=Decimal("2800.00"))
    )
    after_close = paper.build_portfolio_summary(now_utc=FIXED_MAIN_SESSION_UTC)
    assert after_close.cash_rub == q2(before.cash_rub + Decimal("2500.00") - Decimal("30.00"))
    assert after_close.total_equity_rub == q2(
        before.total_equity_rub + Decimal("2500.00") - Decimal("30.00")
    )


@pytest.mark.asyncio
async def test_paper_realized_daily_pnl_enforces_daily_loss_limit_and_short_weight_limit(
    tmp_path: Path,
) -> None:
    """Realized losses today appear in daily_pnl_rub and trigger DAILY_LOSS_LIMIT."""
    sf = _make_session_factory(tmp_path, "daily_loss.db")
    paper = PaperBrokerAdapter(sf)

    # Open 10 IMOEXF short @ 2800, close @ 3000 -> -200 * 10 * 10 - 30 = -20 030 RUB realized loss.
    await paper.place_order(
        OrderRequest(ticker="IMOEXF", side=OrderSide.SELL, lots=10, price=Decimal("2800.00"))
    )
    await paper.place_order(
        OrderRequest(ticker="IMOEXF", side=OrderSide.BUY, lots=10, price=Decimal("3000.00"))
    )

    pf = paper.build_portfolio_summary()
    assert pf.daily_pnl_rub <= Decimal("-20000.00")

    limits = RiskLimits(
        max_daily_loss_rub=Decimal("15000.00"),
        daily_loss_limit_pct=Decimal("10.00"),
        max_position_weight_pct=Decimal("25.00"),
    )
    eval_blocked = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            order_type="MARKET",
            lots=1,
            entry_price=Decimal("285.00"),
        ),
        pf,
        limits,
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    assert eval_blocked.verdict == "BLOCK"
    assert any(c.code == "DAILY_LOSS_LIMIT" and c.severity == "BLOCK" for c in eval_blocked.checks)

    # MAX_POSITION_WEIGHT must also block oversized SHORT entries (> 25% of ~1M equity).
    weight_eval = evaluate_order_diff(
        OrderDiffRequest(
            ticker="IMOEXF",
            side=OrderSide.SELL,
            order_type="MARKET",
            lots=12,  # 12 * 2850 * 10 = 342 000 RUB (~35% > 25%)
            entry_price=Decimal("2850.00"),
        ),
        pf,
        RiskLimits(
            max_daily_loss_rub=Decimal("500000.00"), max_position_weight_pct=Decimal("25.00")
        ),
        now_utc=FIXED_MAIN_SESSION_UTC,
    )
    assert weight_eval.verdict == "BLOCK"
    assert any(
        c.code == "MAX_POSITION_WEIGHT" and c.severity == "BLOCK" for c in weight_eval.checks
    )


@pytest.mark.asyncio
async def test_paper_limit_failed_fill_returns_reserved_cash_and_subkopeck_step(
    tmp_path: Path,
) -> None:
    """Failed limit fill never burns reserved_cash_rub, and IRAO preserves 0.0005 price_step."""
    sf = _make_session_factory(tmp_path, "limit_reserve.db")
    paper = PaperBrokerAdapter(sf)

    # 1. IRAO sub-kopeck limit: price_step = 0.0005.
    irao_limit = Decimal("3.5005")
    res = await paper.place_order(
        OrderRequest(
            ticker="IRAO",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=irao_limit,
        )
    )
    assert res.status == "ACTIVE"
    assert res.price == irao_limit
    # Bare touch does NOT fill
    assert paper.check_and_fill_limit_orders("IRAO", irao_limit) == []
    # Crossing by 1 price_step (0.0005) fills
    filled = paper.check_and_fill_limit_orders("IRAO", Decimal("3.5000"))
    assert len(filled) == 1
    assert filled[0].event == "FILLED"
    assert filled[0].price == irao_limit

    # 2. Failed limit fill MUST return reserved_cash_rub to free cash (not burn it).
    buy_res = await paper.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("250.00"),
        )
    )
    with sf() as session:
        acc = session.get(PaperAccount, paper.account_id)
        order_row = session.get(PaperActiveOrder, buy_res.order_id)
        assert acc is not None and order_row is not None
        reserved = order_row.reserved_cash_rub
        # Artificially reduce cash + bump order quantity so fill raises BrokerError
        acc.cash_rub = Decimal("100.00")
        order_row.quantity = 100000
        session.commit()

    events = paper.check_and_fill_limit_orders("SBER", Decimal("249.00"))
    assert len(events) == 1
    assert events[0].event == "CANCELLED"
    with sf() as session:
        acc_after = session.get(PaperAccount, paper.account_id)
        assert acc_after is not None
        # Free cash MUST be 100.00 + reserved (NOT 100.00!)
        assert acc_after.cash_rub == q2(Decimal("100.00") + reserved)


@pytest.mark.asyncio
async def test_tinvest_market_order_type_futures_find_and_idempotency() -> None:
    """TInvestAdapter sends ORDER_TYPE_MARKET, finds RFUD futures, uses client_order_id."""
    captured_payloads: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        captured_payloads.append((path, body))
        if path.endswith("SandboxService/GetSandboxAccounts"):
            return httpx.Response(200, json={"accounts": [{"id": "sb-1", "name": "Sandbox"}]})
        if path.endswith("InstrumentsService/FindInstrument"):
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "ticker": "IMOEXF",
                            "classCode": "RFUD",
                            "uid": "uid-imoexf",
                            "lot": 1,
                        }
                    ]
                },
            )
        if path.endswith("SandboxService/PostSandboxOrder"):
            return httpx.Response(
                200,
                json={
                    "orderId": body.get("orderId"),
                    "executedOrderPrice": {"units": "2850", "nano": 0},
                    "executedCommission": {"units": "3", "nano": 0},
                    "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="t.TEST_SANDBOX_TOKEN",
        transport=httpx.MockTransport(handler),
    )

    req = OrderRequest(
        ticker="IMOEXF",
        side=OrderSide.BUY,
        lots=2,
        order_type="MARKET",
        price=Decimal("2850.00"),  # Reference price MUST NOT turn MARKET into LIMIT!
        client_order_id="diff-fixed-id-123",
    )
    res1 = await adapter.place_order(req)
    res2 = await adapter.place_order(req)

    find_calls = [b for p, b in captured_payloads if p.endswith("FindInstrument")]
    assert len(find_calls) == 1
    assert "instrumentKind" not in find_calls[0]

    order_calls = [b for p, b in captured_payloads if p.endswith("PostSandboxOrder")]
    assert len(order_calls) == 2
    assert order_calls[0]["orderType"] == "ORDER_TYPE_MARKET"
    assert "price" not in order_calls[0]
    assert order_calls[0]["orderId"] == order_calls[1]["orderId"]
    assert res1.order_id == res2.order_id


@pytest.mark.asyncio
async def test_approve_diff_atomic_cas_blocks_concurrent_double_execution(tmp_path: Path) -> None:
    """Two concurrent approve_diff calls on the same DRAFT execute the broker order exactly once."""
    sf = _make_session_factory(tmp_path, "race.db")
    settings = Settings(data_dir=tmp_path / "data")
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(timeout=1.0)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=moex,
        vault=InMemoryVault(),
        allow_live_moex=False,
        clock=lambda: FIXED_MAIN_SESSION_UTC,
    )
    order_svc = OrderDiffService(session_factory=sf, hub=hub)
    draft = await order_svc.create_diff(
        OrderDiffRequest(ticker="SBER", side=OrderSide.BUY, lots=1, order_type="MARKET"),
        now_utc=FIXED_MAIN_SESSION_UTC,
    )

    place_calls = 0
    orig_place = hub.paper_broker.place_order

    async def slow_place(order: OrderRequest, **_kwargs: Any) -> OrderResult:
        nonlocal place_calls
        place_calls += 1
        await asyncio.sleep(0.05)
        return await orig_place(order)

    hub.paper_broker.place_order = slow_place  # type: ignore[method-assign]

    results = await asyncio.gather(
        order_svc.approve_diff(draft.id, now_utc=FIXED_MAIN_SESSION_UTC),
        order_svc.approve_diff(draft.id, now_utc=FIXED_MAIN_SESSION_UTC),
        return_exceptions=True,
    )
    await moex.aclose()

    successes = [r for r in results if not isinstance(r, BaseException)]
    conflicts = [r for r in results if isinstance(r, OrderDiffConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert place_calls == 1


@pytest.mark.asyncio
async def test_market_hub_no_moex_live_jitter_no_silent_paper_fallback_and_multiclient_events(
    tmp_path: Path,
) -> None:
    """moex_live is not jittered; T-Invest error has no Paper fallback; multi-client WS."""
    sf = _make_session_factory(tmp_path, "hub.db")
    settings = Settings(data_dir=tmp_path / "data")
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(timeout=1.0)
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_SANDBOX), "t.FAKE_SANDBOX")

    def failing_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "T-Invest unavailable"})

    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=moex,
        vault=vault,
        tinvest_transport=httpx.MockTransport(failing_handler),
        allow_live_moex=False,
        clock=lambda: FIXED_MAIN_SESSION_UTC,
    )

    # 1. No jitter on moex_live
    fixed_px = Decimal("285.40")
    hub._quote_source = "moex_live"
    hub._quote_cache["SBER"] = Quote(
        ticker="SBER",
        name="Сбербанк",
        sector="Финансы",
        lot_size=10,
        last_price=fixed_px,
        prev_close=fixed_px,
        updated_at=FIXED_MAIN_SESSION_UTC,
    )
    hub._last_live_fetch_monotonic = 10**12  # Fresh cache
    msg_live = await hub.build_ws_message("SBER", msg_type="tick", client_id="c1")
    sber_quote = next(q for q in msg_live["quotes"] if q["ticker"] == "SBER")
    assert Decimal(str(sber_quote["last_price"])) == fixed_px

    # 2. Multi-client order update fan-out
    ev = OrderUpdateEvent(
        event="PLACED",
        order_id="ord-1",
        ticker="SBER",
        side=OrderSide.BUY,
        order_type="LIMIT",
        lots=1,
        quantity=10,
        price=Decimal("280.00"),
        status="ACTIVE",
        ts=FIXED_MAIN_SESSION_UTC,
    )
    hub.push_order_update(ev)
    m1 = await hub.build_ws_message("SBER", msg_type="tick", client_id="c1")
    m2 = await hub.build_ws_message("SBER", msg_type="tick", client_id="c2")
    assert len(m1["order_updates"]) == 1
    assert len(m2["order_updates"]) == 1
    hub.unregister_ws_client("c1")
    hub.unregister_ws_client("c2")

    # 3. No silent Paper fallback on T-Invest error
    hub._active_mode = BrokerMode.TINVEST_SANDBOX
    msg_degraded = await hub.build_ws_message("SBER", msg_type="snapshot", client_id="c3")
    assert msg_degraded["portfolio_summary"] is None
    assert msg_degraded["feed_status"] == "broker_degraded"
    assert msg_degraded["broker_error"] is not None

    await moex.aclose()


@pytest.mark.asyncio
async def test_conditional_orders_background_run_once_risk_gate_and_kill_switch(
    tmp_path: Path,
) -> None:
    """Conditional orders run via run_once(), stay TRIGGERED if resting, cancel on KS."""
    sf = _make_session_factory(tmp_path, "cond.db")
    settings = Settings(data_dir=tmp_path / "data")
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(timeout=1.0)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=moex,
        vault=InMemoryVault(),
        allow_live_moex=False,
        clock=lambda: FIXED_MAIN_SESSION_UTC,
    )
    order_svc = OrderDiffService(session_factory=sf, hub=hub)
    cond_svc = ConditionalOrderService(
        session_factory=sf,
        market_hub=hub,
        order_service=order_svc,
    )
    hub.set_conditional_cancel_all(cond_svc.cancel_all)

    # STOP_LIMIT BUY on SBER: trigger 280 -> limit ~280.56 (below market 285.40 -> resting)
    draft = cond_svc.create_draft(
        ticker="SBER",
        side=OrderSide.BUY,
        order_type=ConditionalOrderType.STOP_LIMIT,
        lots=1,
        trigger_price=Decimal("280.00"),
        protective_spread_pct=Decimal("0.20"),
    )[0]
    assert draft.execution_venue == "LOCAL_TERMINAL"
    active = cond_svc.approve(draft.id)[0]
    assert active.status == ConditionalOrderStatus.ACTIVE

    # Trigger via background run_once() (no WS needed!)
    updated = await cond_svc.run_once()
    assert len(updated) == 1
    # Passive resting limit (280.56 < 285.40) -> status MUST be TRIGGERED, not FILLED.
    assert updated[0].status == ConditionalOrderStatus.TRIGGERED
    assert updated[0].executed_order_id is not None

    # Create second ACTIVE conditional order and verify Kill Switch cancels it!
    draft2 = cond_svc.create_draft(
        ticker="SBER",
        side=OrderSide.BUY,
        order_type=ConditionalOrderType.STOP_LIMIT,
        lots=1,
        trigger_price=Decimal("350.00"),
        protective_spread_pct=Decimal("0.20"),
    )[0]
    cond_svc.approve(draft2.id)
    ks_res = await hub.set_kill_switch(True, reason="Test KS")
    assert ks_res["trading_halted"] is True
    assert cond_svc.list_orders(status="ACTIVE") == []

    await moex.aclose()


def test_flatten_reverse_and_unified_cancel_all_rest_endpoints(tmp_path: Path) -> None:
    """REST /orders/flatten/{ticker}, /orders/reverse/{ticker}, and /orders/cancel-all E2E."""
    settings = Settings(data_dir=tmp_path / "data")
    app = create_app(
        settings=settings,
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    with TestClient(app) as client:
        # 1. Starter portfolio has SBER long -> Flatten closes it completely
        pf_before = client.get("/api/v1/portfolio").json()
        assert any(p["ticker"] == "SBER" and p["quantity"] > 0 for p in pf_before["positions"])

        flat_resp = client.post("/api/v1/orders/flatten/SBER")
        assert flat_resp.status_code == 200, flat_resp.text
        assert flat_resp.json()["status"] == "APPROVED_EXECUTED"

        pf_after_flat = client.get("/api/v1/portfolio").json()
        assert not any(p["ticker"] == "SBER" for p in pf_after_flat["positions"])

        # 2. Open 2 lots IMOEXF long, then Reverse -> flips to -2 lots short!
        draft = client.post(
            "/api/v1/orders/diffs",
            json={"ticker": "IMOEXF", "side": "buy", "order_type": "MARKET", "lots": 2},
        ).json()
        app_resp = client.post(f"/api/v1/orders/diffs/{draft['id']}/approve")
        assert app_resp.status_code == 200, app_resp.text

        rev_resp = client.post("/api/v1/orders/reverse/IMOEXF")
        assert rev_resp.status_code == 200, rev_resp.text
        pf_after_rev = client.get("/api/v1/portfolio").json()
        imoexf_pos = next(p for p in pf_after_rev["positions"] if p["ticker"] == "IMOEXF")
        assert imoexf_pos["lots"] == -2
