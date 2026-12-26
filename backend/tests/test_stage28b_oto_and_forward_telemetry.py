"""Stage 28B tests: OTO linked orders & read-only Forward-Test vs Model telemetry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.bot_store import (
    BotConfigRecord,
    BotDriftEventRecord,
    BotStateRecord,
    BotTradeRecord,
    PerpetualBasisSnapshotRecord,
    init_bot_db,
)
from src.db.sqlite import (
    BrokerTransactionRecord,
    RiskAuditEvent,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import BrokerMode
from src.services.forward_telemetry import ForwardTestTelemetryService


def _make_app(tmp_path: Path) -> Any:
    cfg = Settings(
        data_dir=tmp_path / "data",
        session_token="test-token-28b",
    )
    return create_app(cfg, vault=InMemoryVault(), allow_live_moex=False)


def test_oto_preview_arm_fill_idempotency_and_cancel_cleanup(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    headers = {"X-Session-Token": "test-token-28b"}
    with TestClient(app) as client:
        # Preview
        prev_res = client.post(
            "/api/v1/orders/oto/preview",
            headers=headers,
            json={
                "ticker": "SBER",
                "entry_side": "buy",
                "entry_lots": 2,
                "entry_price": "250.00",
                "sl_price": "240.00",
                "tp_price": "270.00",
                "protective_spread_pct": "0.20",
            },
        )
        assert prev_res.status_code == 200
        prev = prev_res.json()
        assert prev["trigger_venue"] == "LOCAL_TERMINAL_ON_FILL"
        assert prev["protection_venue"] == "BROKER_SERVER"
        assert prev["rr_ratio"] == "2.00"

        # AI-to-Money wall blocks non-human source
        ai_res = client.post(
            "/api/v1/orders/oto",
            headers=headers,
            json={
                "ticker": "SBER",
                "entry_side": "buy",
                "entry_lots": 1,
                "entry_price": "250.00",
                "sl_price": "240.00",
                "idempotency_key": "oto-ai-blocked",
                "source": "ai_operator",
                "confirm": True,
            },
        )
        assert ai_res.status_code == 409
        with app.state.session_factory() as session:
            audits = (
                session.query(RiskAuditEvent)
                .filter(RiskAuditEvent.event_type == "ai_to_money_blocked")
                .all()
            )
            assert len(audits) >= 1

        # Arm valid OTO order
        arm_payload = {
            "ticker": "SBER",
            "entry_side": "buy",
            "entry_lots": 1,
            "entry_price": "250.00",
            "sl_price": "240.00",
            "tp_price": "270.00",
            "protective_spread_pct": "0.20",
            "idempotency_key": "oto-key-1",
            "source": "manual",
            "confirm": True,
        }
        arm_res = client.post("/api/v1/orders/oto", headers=headers, json=arm_payload)
        assert arm_res.status_code == 200
        oto = arm_res.json()
        assert oto["status"] == "ARMED_WAITING_FILL"
        assert oto["protection_venue"] == "BROKER_SERVER"
        oto_id = oto["oto_id"]
        entry_order_id = oto["entry_order_id"]

        # Duplicate create with same idempotency_key returns same record
        dup_res = client.post("/api/v1/orders/oto", headers=headers, json=arm_payload)
        assert dup_res.status_code == 200
        assert dup_res.json()["oto_id"] == oto_id

        # Simulate entry fill -> triggers BROKER_SERVER SL and TP stops once
        import asyncio

        loop_res = asyncio.run(
            app.state.oto_service.on_order_update(
                entry_order_id,
                status="FILLED",
                filled_lots=1,
                fill_price=Decimal("250.00"),
            )
        )
        assert loop_res is not None
        assert loop_res.status == "TRIGGERED_PROTECTED"
        assert loop_res.sl_order_id is not None
        assert loop_res.tp_order_id is not None
        sl_id_1 = loop_res.sl_order_id
        tp_id_1 = loop_res.tp_order_id

        # Duplicate fill event MUST be idempotent (zero duplicate stops)
        loop_res_dup = asyncio.run(
            app.state.oto_service.on_order_update(
                entry_order_id,
                status="FILLED",
                filled_lots=1,
                fill_price=Decimal("250.00"),
            )
        )
        assert loop_res_dup is None
        stops = asyncio.run(app.state.hub.paper_broker.get_stop_orders())
        assert len(stops) == 2
        persisted = next(
            o
            for o in client.get("/api/v1/orders/oto", headers=headers).json()["orders"]
            if o["oto_id"] == oto_id
        )
        assert persisted["sl_order_id"] == sl_id_1
        assert persisted["tp_order_id"] == tp_id_1

        # Arm a second OTO and cancel entry -> zero orphan stops
        arm2 = client.post(
            "/api/v1/orders/oto",
            headers=headers,
            json={**arm_payload, "idempotency_key": "oto-key-2"},
        )
        assert arm2.status_code == 200
        oto2 = arm2.json()
        del_res = client.delete(f"/api/v1/orders/oto/{oto2['oto_id']}", headers=headers)
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "CANCELLED_ENTRY"
        stops_after = asyncio.run(app.state.hub.paper_broker.get_stop_orders())
        assert len(stops_after) == 2  # unchanged, zero orphan stops

        # Arm a third OTO and test cancel-all disarms it
        arm3 = client.post(
            "/api/v1/orders/oto",
            headers=headers,
            json={**arm_payload, "idempotency_key": "oto-key-3"},
        )
        assert arm3.status_code == 200
        oto3_id = arm3.json()["oto_id"]
        ca_res = client.post("/api/v1/orders/cancel-all", headers=headers)
        assert ca_res.status_code == 200
        assert ca_res.json()["oto_orders_disarmed"] >= 1
        oto_list = client.get("/api/v1/orders/oto", headers=headers).json()["orders"]
        oto3_row = next(o for o in oto_list if o["oto_id"] == oto3_id)
        assert oto3_row["status"] == "CANCELLED_ENTRY"

        # Arm a fourth OTO and test Kill Switch disarms it
        arm4 = client.post(
            "/api/v1/orders/oto",
            headers=headers,
            json={**arm_payload, "idempotency_key": "oto-key-4"},
        )
        assert arm4.status_code == 200
        oto4_id = arm4.json()["oto_id"]
        ks_res = client.post(
            "/api/v1/risk/kill-switch", headers=headers, json={"active": True, "reason": "test"}
        )
        assert ks_res.status_code == 200
        oto_list2 = client.get("/api/v1/orders/oto", headers=headers).json()["orders"]
        oto4_row = next(o for o in oto_list2 if o["oto_id"] == oto4_id)
        assert oto4_row["status"] == "DISARMED_KILL_SWITCH"


def test_oto_readonly_and_live_guards(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    headers = {"X-Session-Token": "test-token-28b"}
    with TestClient(app) as client:
        # Bad geometry rejected (422)
        bad = client.post(
            "/api/v1/orders/oto/preview",
            headers=headers,
            json={
                "ticker": "SBER",
                "entry_side": "buy",
                "entry_lots": 1,
                "entry_price": "250.00",
                "sl_price": "260.00",  # invalid for BUY
            },
        )
        assert bad.status_code == 422

        # Force tinvest_readonly mode pre-network block
        app.state.hub._active_mode = BrokerMode.TINVEST_READONLY
        ro_res = client.post(
            "/api/v1/orders/oto",
            headers=headers,
            json={
                "ticker": "SBER",
                "entry_side": "buy",
                "entry_lots": 1,
                "entry_price": "250.00",
                "sl_price": "240.00",
                "idempotency_key": "oto-ro-1",
                "source": "manual",
                "confirm": True,
            },
        )
        assert ro_res.status_code == 403

        # Force tinvest_live without LIVE phrase -> 409
        app.state.hub._active_mode = BrokerMode.TINVEST_LIVE
        live_res = client.post(
            "/api/v1/orders/oto",
            headers=headers,
            json={
                "ticker": "SBER",
                "entry_side": "buy",
                "entry_lots": 1,
                "entry_price": "250.00",
                "sl_price": "240.00",
                "idempotency_key": "oto-live-1",
                "source": "manual",
                "confirm": True,
                "confirm_live": False,
                "confirm_phrase": "",
            },
        )
        assert live_res.status_code == 409


@pytest.mark.parametrize("tac_prefix", ["tact_", "tac_"])
def test_forward_telemetry_empty_and_populated(tmp_path: Path, tac_prefix: str) -> None:
    engine = create_sqlite_engine(tmp_path / f"ft-{tac_prefix}.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    svc = ForwardTestTelemetryService(sf)

    # Empty DB: never fabricates zeros
    empty = svc.get_forward_telemetry()
    assert empty["read_only"] is True
    assert len(empty["sleeves"]) == 3
    for s in empty["sleeves"]:
        assert s["corridor_status"] == "INSUFFICIENT_SAMPLE"
        assert s["observed"]["observed_trades_count"] == 0
        assert s["observed"]["realized_net_pnl_rub"] is None
        assert s["observed"]["observed_median_slippage_bps"] is None
        assert s["observed"]["observed_perp_basis_ann_pct"] is None

    # Populate bots, trades, transactions (high slippage -> SLIPPAGE_DRIFT), basis snapshots
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    with sf() as session:
        session.add_all(
            [
                BotStateRecord(
                    id="pa_core_vol_squeeze_1d",
                    strategy_id="volatility_squeeze",
                    name_ru="PA Core",
                    mode="PAPER",
                ),
                BotStateRecord(
                    id=f"{tac_prefix}forts_vol_squeeze_1d",
                    strategy_id="volatility_squeeze",
                    name_ru="Tactical",
                    mode="SHADOW",
                ),
                BotStateRecord(
                    id="struct_perp_short_carry_1d",
                    strategy_id="structural_perp_short_carry_trend",
                    name_ru="Struct H07",
                    mode="SHADOW",
                ),
                BotConfigRecord(
                    bot_id="pa_core_vol_squeeze_1d",
                    strategy_id="volatility_squeeze",
                    ticker="SBERF",
                    timeframe="1d",
                    tp_atr_mult=Decimal("3.0"),
                    sl_atr_mult=Decimal("1.5"),
                    time_exit_bars=20,
                    commission_pct=Decimal("0.01"),
                ),
            ]
        )
        # 5 trades for PA (small positive -> ON_TRACK except slippage drift)
        for i in range(5):
            session.add(
                BotTradeRecord(
                    run_id="r1",
                    group_id="g1",
                    bot_id="pa_core_vol_squeeze_1d",
                    ticker="SBERF",
                    timeframe="1d",
                    direction="LONG",
                    is_gated=True,
                    entry_ts=(now - timedelta(days=6 - i)).isoformat(),
                    exit_ts=(now - timedelta(days=5 - i)).isoformat(),
                    entry_price=Decimal("280.00"),
                    exit_price=Decimal("282.00"),
                    lots=1,
                    quantity=1,
                    exit_reason="TP",
                    pnl_rub=Decimal("2500.00") if i % 2 == 0 else Decimal("-500.00"),
                    pnl_r=Decimal("1.00") if i % 2 == 0 else Decimal("-0.20"),
                    commission_rub=Decimal("10.00"),
                    slippage_cost_rub=Decimal("5.00"),
                )
            )
        # 5 losing trades for tactical -> DD_WARNING or OUT_OF_CORRIDOR
        for i in range(5):
            session.add(
                BotTradeRecord(
                    run_id="r2",
                    group_id="g2",
                    bot_id=f"{tac_prefix}forts_vol_squeeze_1d",
                    ticker="IMOEXF",
                    timeframe="1d",
                    direction="LONG",
                    is_gated=True,
                    entry_ts=(now - timedelta(days=6 - i)).isoformat(),
                    exit_ts=(now - timedelta(days=5 - i)).isoformat(),
                    entry_price=Decimal("2850.00"),
                    exit_price=Decimal("2800.00"),
                    lots=1,
                    quantity=1,
                    exit_reason="SL",
                    pnl_rub=Decimal("-10000.00"),
                    pnl_r=Decimal("-1.00"),
                    commission_rub=Decimal("10.00"),
                    slippage_cost_rub=Decimal("5.00"),
                )
            )
        # Slippage 8.00 bps (> 1.5 * 4.00 = 6.00 -> SLIPPAGE_DRIFT)
        session.add(
            BrokerTransactionRecord(
                tx_id="tx-slip-1",
                ts_utc=now - timedelta(days=1),
                broker_mode="paper",
                source="manual",
                action="PLACE_MARKET",
                ticker="SBERF",
                side="buy",
                lots=1,
                slippage_bps=Decimal("8.00"),
                latency_ms=42,
                status="FILLED",
            )
        )
        session.add(
            PerpetualBasisSnapshotRecord(
                ts_utc=now,
                perp_ticker="SBERF",
                spot_ticker="SBER",
                perp_price=Decimal("285.00"),
                spot_price=Decimal("280.00"),
                basis_pct=Decimal("1.7857"),
                annualized_basis_pct=Decimal("18.25"),
            )
        )
        session.add(
            BotDriftEventRecord(
                bot_id="pa_core_vol_squeeze_1d",
                event_type="DD_BREACH",
                severity="CRITICAL",
                action="FREEZE",
                reason_ru="Тестовый сбой",
                created_at=now,
            )
        )
        session.commit()

    report = svc.get_forward_telemetry(now_utc=now)
    by_id = {s["sleeve_id"]: s for s in report["sleeves"]}
    assert by_id["portable_alpha"]["corridor_status"] == "SLIPPAGE_DRIFT"
    assert by_id["portable_alpha"]["observed"]["slippage_delta_bps"] == "4.00"
    assert by_id["portable_alpha"]["observed"]["observed_avg_latency_ms"] == "42.00"
    assert by_id["portable_alpha"]["observed"]["implied_daily_funding_bps"] == "5.00"
    assert by_id["portable_alpha"]["observed"]["funding_delta_bps"] == "0"
    assert by_id["tactical_near_term"]["corridor_status"] == "OUT_OF_CORRIDOR"
    assert by_id["structural_alpha"]["corridor_status"] == "INSUFFICIENT_SAMPLE"
    assert report["readiness"]["drift_guard_clean"] is False
    assert report["readiness"]["slippage_ok"] is False
    assert report["readiness"]["ready_for_paper_review"] is False
    engine.dispose()
