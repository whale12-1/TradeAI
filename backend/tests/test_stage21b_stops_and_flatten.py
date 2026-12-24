"""Stage 21B-3 backend stop lifecycle, mass-cancel, and Flatten All contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from src.brokers.base import BrokerError, ReadOnlyBrokerError, StopOrderRequest
from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.quik_store import ConditionalOrderRecord, init_quik_db
from src.db.sqlite import RiskAuditEvent, create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.conditional_orders import ConditionalOrderType
from src.domain.models import BrokerMode, OrderSide
from src.services.conditional_orders import (
    ConditionalOrderBlockedError,
    ConditionalOrderConflictError,
    ConditionalOrderService,
)
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffConflictError, OrderDiffService

NOW = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)


def _services(tmp_path: Path) -> tuple[MarketHub, OrderDiffService, ConditionalOrderService, Any]:
    engine = create_sqlite_engine(tmp_path / "stage21b3.db")
    init_sqlite_db(engine)
    init_quik_db(engine)
    factory = make_session_factory(engine)
    settings = Settings(data_dir=tmp_path / "data")
    hub = MarketHub(
        settings=settings,
        session_factory=factory,
        market_store=MarketStore(tmp_path / "market"),
        moex_client=None,  # type: ignore[arg-type]
        vault=InMemoryVault(),
        allow_live_moex=False,
        clock=lambda: NOW,
    )
    orders = OrderDiffService(hub, factory)
    stops = ConditionalOrderService(factory, hub, orders)
    orders.set_conditional_service(stops)
    return hub, orders, stops, factory


@pytest.mark.asyncio
async def test_trailing_take_profit_tinvest_payload_and_paper_causal_execution(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.split(".")[-1]
        payload = dict(__import__("json").loads(request.content.decode()))
        calls.append((endpoint, payload))
        if endpoint == "InstrumentsService/FindInstrument":
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {"uid": "uid-sber", "ticker": "SBER", "classCode": "TQBR", "lot": 10}
                    ]
                },
            )
        if endpoint == "StopOrdersService/PostStopOrder":
            return httpx.Response(200, json={"stopOrderId": "trail-1"})
        return httpx.Response(200, json={})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="test-token",
        account_id="acc-1",
        transport=httpx.MockTransport(handler),
    )
    result = await adapter.post_stop_order(
        StopOrderRequest(
            ticker="SBER",
            side=OrderSide.SELL,
            lots=1,
            stop_order_type="TAKE_PROFIT",
            stop_price=Decimal("285.40"),
            trailing_indent=Decimal("1.5"),
            trailing_spread=Decimal("0"),
            indent_type="PERCENT",
            client_order_id="trail-idem",
        )
    )
    assert result.trailing_indent == Decimal("1.5")
    posted = next(payload for endpoint, payload in calls if endpoint.endswith("PostStopOrder"))
    assert posted["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT"
    assert posted["trailingData"]["indentType"] == "TRAILING_VALUE_TYPE_RELATIVE"

    engine = create_sqlite_engine(tmp_path / "paper-trailing.db")
    init_sqlite_db(engine)
    paper = PaperBrokerAdapter(make_session_factory(engine), seed_starter_positions=True)
    stop = await paper.post_stop_order(
        StopOrderRequest(
            ticker="SBER",
            side=OrderSide.SELL,
            lots=1,
            stop_order_type="TAKE_PROFIT",
            stop_price=Decimal("285.40"),
            trailing_indent=Decimal("5"),
            trailing_spread=Decimal("0"),
            indent_type="PRICE",
            client_order_id="paper-trail",
        )
    )
    assert await paper.evaluate_stop_orders("SBER", Decimal("300"), now_utc=NOW) == []
    active = await paper.get_stop_orders()
    assert active[0].stop_price == Decimal("295.00")
    fills = await paper.evaluate_stop_orders("SBER", Decimal("294"), now_utc=NOW)
    assert len(fills) == 1
    assert fills[0].status == "FILLED"
    assert stop.stop_order_id not in {item.id for item in await paper.get_stop_orders()}


def test_live_local_terminal_and_readonly_mutation_guards(tmp_path: Path) -> None:
    hub, _orders, stops, _factory = _services(tmp_path)
    hub._active_mode = BrokerMode.TINVEST_LIVE
    with pytest.raises(ConditionalOrderBlockedError, match="LOCAL_TERMINAL_FORBIDDEN_IN_LIVE"):
        stops.create_draft(
            ticker="SBER",
            side=OrderSide.SELL,
            order_type=ConditionalOrderType.TRAILING_STOP,
            lots=1,
            trail_offset_pct=Decimal("2"),
            reference_price=Decimal("285"),
            execution_venue="LOCAL_TERMINAL",
        )
    hub._active_mode = BrokerMode.TINVEST_READONLY
    with pytest.raises(ReadOnlyBrokerError):
        import asyncio

        asyncio.run(
            stops.force_execute(
                "missing", confirm=True, idempotency_key="readonly", source="manual"
            )
        )


@pytest.mark.asyncio
async def test_safe_replace_success_and_new_stop_failure_preserves_old(tmp_path: Path) -> None:
    hub, _orders, stops, factory = _services(tmp_path)
    events: list[tuple[str, str]] = []
    paper = hub.paper_broker
    original_post = paper.post_stop_order
    original_cancel = paper.cancel_stop_order

    async def logged_post(request: StopOrderRequest) -> Any:
        events.append(("post", request.client_order_id or ""))
        return await original_post(request)

    async def logged_cancel(stop_id: str) -> bool:
        events.append(("cancel", stop_id))
        return await original_cancel(stop_id)

    paper.post_stop_order = logged_post  # type: ignore[assignment]
    paper.cancel_stop_order = logged_cancel  # type: ignore[assignment]
    draft = stops.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.STOP_LOSS,
        lots=1,
        trigger_price=Decimal("270"),
        execution_venue="LOCAL_TERMINAL",
    )[0]
    with factory() as session:
        row = session.get(ConditionalOrderRecord, draft.id)
        assert row is not None
        row.execution_venue = "BROKER_SERVER"
        row.status = "ACTIVE"
        row.broker_stop_order_id = "old-stop"
        session.commit()
    await original_post(
        StopOrderRequest(
            ticker="SBER",
            side=OrderSide.SELL,
            lots=1,
            stop_order_type="STOP_LOSS",
            stop_price=Decimal("270"),
            client_order_id="old-stop",
        )
    )
    replaced = await stops.replace_stop_safely(
        draft.id,
        target_price=Decimal("275"),
        trailing_indent=None,
        trailing_spread=None,
        indent_type=None,
        confirm=True,
        idempotency_key="replace-ok",
        source="manual",
    )
    assert replaced["status"] == "REPLACED"
    assert [item[0] for item in events] == ["post", "cancel"]

    async def failing_post(_request: StopOrderRequest) -> Any:
        raise BrokerError("placement failed")

    paper.post_stop_order = failing_post  # type: ignore[assignment]
    with pytest.raises(BrokerError, match="OLD_STOP_PRESERVED"):
        await stops.replace_stop_safely(
            draft.id,
            target_price=Decimal("276"),
            trailing_indent=None,
            trailing_spread=None,
            indent_type=None,
            confirm=True,
            idempotency_key="replace-fail",
            source="manual",
        )
    with factory() as session:
        row = session.get(ConditionalOrderRecord, draft.id)
        assert row is not None
        assert row.broker_stop_order_id == replaced["stop"]["broker_stop_order_id"]


@pytest.mark.asyncio
async def test_force_execute_cancel_failure_aborts_and_ai_source_is_audited(tmp_path: Path) -> None:
    hub, _orders, stops, factory = _services(tmp_path)
    draft = stops.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.STOP_LOSS,
        lots=1,
        trigger_price=Decimal("270"),
    )[0]
    with factory() as session:
        row = session.get(ConditionalOrderRecord, draft.id)
        assert row is not None
        row.execution_venue = "BROKER_SERVER"
        row.status = "ACTIVE"
        row.broker_stop_order_id = "uncancellable"
        session.commit()
    placed = 0

    async def cancel_failed(_stop_id: str) -> bool:
        return False

    async def count_place(_request: Any) -> Any:
        nonlocal placed
        placed += 1
        raise AssertionError("must not place")

    hub.paper_broker.cancel_stop_order = cancel_failed  # type: ignore[assignment]
    hub.paper_broker.place_order = count_place  # type: ignore[assignment]
    with pytest.raises(BrokerError, match="CLOSE_NOT_SUBMITTED"):
        await stops.force_execute(
            draft.id, confirm=True, idempotency_key="force-cancel-fail", source="manual"
        )
    assert placed == 0
    with pytest.raises(ConditionalOrderConflictError, match="AI_TO_MONEY_BLOCKED"):
        await stops.force_execute(
            draft.id, confirm=True, idempotency_key="force-ai", source="bot_exit"
        )
    with factory() as session:
        assert (
            session.execute(
                select(RiskAuditEvent).where(RiskAuditEvent.event_type == "ai_to_money_blocked")
            ).scalar_one_or_none()
            is not None
        )


@pytest.mark.asyncio
async def test_filtered_cancel_and_flatten_preview_execution_idempotency_kill_switch(
    tmp_path: Path,
) -> None:
    hub, orders, stops, _factory = _services(tmp_path)
    await hub.paper_broker.place_order(
        __import__("src.brokers.base", fromlist=["OrderRequest"]).OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("200"),
            price=Decimal("200"),
        )
    )
    await hub.paper_broker.place_order(
        __import__("src.brokers.base", fromlist=["OrderRequest"]).OrderRequest(
            ticker="LKOH",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("6000"),
            price=Decimal("6000"),
        )
    )
    filtered = await orders.cancel_filtered(
        ticker="SBER",
        side=OrderSide.BUY,
        include_stops=False,
        confirm=False,
        idempotency_key="filter-one",
        source="manual",
        now_utc=NOW,
    )
    assert len(filtered["cancelled_order_ids"]) == 1
    assert {item.ticker for item in await hub.paper_broker.get_active_orders()} == {"LKOH"}

    local = stops.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.TRAILING_STOP,
        lots=1,
        trail_offset_pct=Decimal("2"),
        reference_price=Decimal("285"),
    )[0]
    preview = await orders.flatten_all(
        preview=True,
        confirm=False,
        confirm_phrase=None,
        idempotency_key=None,
        source="manual",
        now_utc=NOW,
    )
    assert preview["read_only"] is True
    assert preview["summary"]["local_stops"][0]["id"] == local.id
    await hub.set_kill_switch(True, reason="test flatten compatibility")
    result = await orders.flatten_all(
        preview=False,
        confirm=True,
        confirm_phrase=None,
        idempotency_key="flatten-once",
        source="manual",
        now_utc=NOW,
    )
    assert result["status"] in ("COMPLETED", "PARTIAL_FAILURE")
    repeated = await orders.flatten_all(
        preview=False,
        confirm=True,
        confirm_phrase=None,
        idempotency_key="flatten-once",
        source="manual",
        now_utc=NOW,
    )
    assert repeated == result


@pytest.mark.asyncio
async def test_readonly_flatten_preview_allowed_but_execution_blocked(tmp_path: Path) -> None:
    hub, orders, _stops, _factory = _services(tmp_path)
    hub._active_mode = BrokerMode.TINVEST_READONLY
    hub._tinvest_adapters[BrokerMode.TINVEST_READONLY] = hub.paper_broker  # type: ignore[assignment]
    preview = await orders.flatten_all(
        preview=True,
        confirm=False,
        confirm_phrase=None,
        idempotency_key=None,
        source="manual",
        now_utc=NOW,
    )
    assert preview["read_only"] is True
    with pytest.raises(ReadOnlyBrokerError):
        await orders.flatten_all(
            preview=False,
            confirm=True,
            confirm_phrase=None,
            idempotency_key="ro-flatten",
            source="manual",
            now_utc=NOW,
        )


def test_live_flatten_requires_phrase_and_ai_wall(tmp_path: Path) -> None:
    hub, orders, _stops, factory = _services(tmp_path)
    hub._active_mode = BrokerMode.TINVEST_LIVE
    hub._tinvest_adapters[BrokerMode.TINVEST_LIVE] = hub.paper_broker  # type: ignore[assignment]
    import asyncio

    with pytest.raises(OrderDiffConflictError, match="FLATTEN_CONFIRM_PHRASE_REQUIRED"):
        asyncio.run(
            orders.flatten_all(
                preview=False,
                confirm=True,
                confirm_phrase="LIVE",
                idempotency_key="live-wrong-phrase",
                source="manual",
                now_utc=NOW,
            )
        )
    with pytest.raises(OrderDiffConflictError, match="AI_TO_MONEY_BLOCKED"):
        asyncio.run(
            orders.flatten_all(
                preview=False,
                confirm=True,
                confirm_phrase="FLATTEN",
                idempotency_key="live-ai",
                source="copilot-action",
                now_utc=NOW,
            )
        )
    with factory() as session:
        assert (
            session.execute(
                select(RiskAuditEvent).where(RiskAuditEvent.event_type == "ai_to_money_blocked")
            ).scalar_one_or_none()
            is not None
        )
