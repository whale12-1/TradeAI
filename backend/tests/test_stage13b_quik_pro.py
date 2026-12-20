"""Stage 13B tests: DOM drag price move, CVD tape math, audit export, STALE/ping, workspaces."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.domain.microstructure import analyze_microstructure
from src.domain.models import (
    Orderbook,
    OrderbookLevel,
    OrderSide,
    Quote,
    TapePrint,
)
from src.services.market_hub import _make_simulated_print


def test_microstructure_cvd_and_forts_point_value_notional() -> None:
    now = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    ob = Orderbook(
        ticker="SBER",
        bids=[OrderbookLevel(price=Decimal("300.00"), quantity=10, total_rub=Decimal("30000.00"))],
        asks=[OrderbookLevel(price=Decimal("300.10"), quantity=10, total_rub=Decimal("30010.00"))],
        spread_abs=Decimal("0.10"),
        spread_pct=Decimal("0.03"),
        updated_at=now,
        source="paper",
    )
    tape = [
        TapePrint(
            ts=now - timedelta(seconds=2),
            price=Decimal("300.00"),
            lots=5,
            side="BUY",
            notional_rub=Decimal("15000.00"),
        ),
        TapePrint(
            ts=now - timedelta(seconds=1),
            price=Decimal("300.00"),
            lots=2,
            side="SELL",
            notional_rub=Decimal("6000.00"),
        ),
    ]
    snap = analyze_microstructure(ob, tape)
    assert snap.cvd_lots == 3
    assert snap.cvd_rub == Decimal("9000.00")

    # FORTS CNYRUBF simulated print must multiply by point_value=1000
    pr = _make_simulated_print("CNYRUBF", Decimal("13.00"), 1, 7, now)
    assert pr.notional_rub == (pr.price * Decimal(pr.lots) * Decimal("1000")).quantize(
        Decimal("0.01")
    )


def test_order_price_drag_conditional_move_audit_and_export(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path)
    app = create_app(cfg, vault=InMemoryVault(), allow_live_moex=False)
    with TestClient(app) as client:
        # 1) Create & approve a passive BUY LIMIT order for SBER
        diff_resp = client.post(
            "/api/v1/orders/diffs",
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "LIMIT",
                "limit_price": "250.00",
                "lots": 1,
                "source": "manual",
            },
        )
        assert diff_resp.status_code == 200
        diff_id = diff_resp.json()["id"]
        app_resp = client.post(f"/api/v1/orders/diffs/{diff_id}/approve")
        assert app_resp.status_code == 200
        order_id = app_resp.json()["execution"]["order_id"]

        # Move price down safely via PATCH
        move_resp = client.patch(
            f"/api/v1/orders/{order_id}/price",
            json={"new_price": "248.50"},
        )
        assert move_resp.status_code == 200
        assert move_resp.json()["limit_price"] == "248.50"

        # Activate Kill Switch -> move MUST be blocked (fail-closed) & logged to RiskAuditEvent
        client.post("/api/v1/risk/kill-switch", json={"active": True, "reason": "Тест"})
        blocked_move = client.patch(
            f"/api/v1/orders/{order_id}/price",
            json={"new_price": "247.00"},
        )
        assert blocked_move.status_code == 409

        # Block a new diff approve -> must also write BLOCK event to RiskAuditEvent
        b_diff = client.post(
            "/api/v1/orders/diffs",
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "MARKET",
                "lots": 1,
            },
        ).json()
        b_approve = client.post(f"/api/v1/orders/diffs/{b_diff['id']}/approve")
        assert b_approve.status_code == 409

        # Audit log & CSV/JSON export
        audit = client.get("/api/v1/risk/audit")
        assert audit.status_code == 200
        types = {row["event_type"] for row in audit.json()["items"]}
        assert "order_move_blocked" in types
        assert "order_blocked" in types

        csv_resp = client.get("/api/v1/audit/export?kind=risk_audit&format=csv")
        assert csv_resp.status_code == 200
        assert csv_resp.content.startswith(b"\xef\xbb\xbf")
        assert b"order_blocked" in csv_resp.content

        json_resp = client.get("/api/v1/audit/export?kind=orders&format=json")
        assert json_resp.status_code == 200
        assert json_resp.json()["kind"] == "orders"
        assert json_resp.json()["count"] >= 2

        # Deactivate Kill Switch & test conditional order price move
        client.post("/api/v1/risk/kill-switch", json={"active": False})
        cond_svc = app.state.conditional_service
        from src.domain.conditional_orders import ConditionalOrderType

        drafts = cond_svc.create_draft(
            ticker="SBER",
            side=OrderSide.SELL,
            order_type=ConditionalOrderType.STOP_LIMIT,
            lots=1,
            trigger_price=Decimal("240.00"),
        )
        cid = drafts[0].id
        cmove = client.patch(
            f"/api/v1/conditional-orders/{cid}/price",
            json={"trigger_price": "242.00"},
        )
        assert cmove.status_code == 200
        assert cmove.json()["order"]["trigger_price"] == "242.00"

        # Workspace layout persistence via PUT /api/v1/workspaces/{id}
        ws_list = client.get("/api/v1/workspaces").json()["workspaces"]
        ws_id = ws_list[0]["id"]
        put_ws = client.put(
            f"/api/v1/workspaces/{ws_id}",
            json={
                "layout": {
                    "timeframe": "15m",
                    "chartLinkGroup": "green",
                    "companionTicker": "CNY",
                }
            },
        )
        assert put_ws.status_code == 200
        assert put_ws.json()["layout"]["timeframe"] == "15m"
        assert put_ws.json()["layout"]["chartLinkGroup"] == "green"


@pytest.mark.asyncio
async def test_ws_ping_pong_and_stale_feed_status(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path)
    app = create_app(cfg, vault=InMemoryVault(), allow_live_moex=False)

    # Inject stale quote during an open weekday MAIN session (12:00 MSK == 09:00 UTC)
    hub = app.state.hub
    open_now = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    hub._clock = lambda: open_now
    hub._quote_source = "moex_live"
    hub._has_store_quotes = True
    hub._quote_cache["SBER"] = Quote(
        ticker="SBER",
        name="Сбербанк",
        sector="Финансы",
        lot_size=10,
        last_price=Decimal("300.00"),
        prev_close=Decimal("299.00"),
        change_abs=Decimal("1.00"),
        change_pct=Decimal("0.33"),
        volume=Decimal("1000"),
        updated_at=open_now - timedelta(seconds=120),
        is_index=False,
    )
    hub._last_live_fetch_monotonic = 9999999999.0  # keep cache without live fetch
    msg = await hub.build_ws_message("SBER", msg_type="tick")
    assert msg["is_stale"] is True
    assert msg["feed_status"] == "STALE"
    assert msg["quote_age_sec"] >= 120.0
    assert isinstance(msg["server_ts_ms"], int)

    # Test WS ping -> pong RTT frame
    with TestClient(app) as client, client.websocket_connect("/ws/market?ticker=SBER") as ws:
        _snapshot = ws.receive_json()
        ws.send_json({"action": "ping", "client_ts_ms": 1700000000000})
        pong = ws.receive_json()
        assert pong["type"] == "pong"
        assert pong["client_ts_ms"] == 1700000000000
        assert isinstance(pong["server_ts_ms"], int)
