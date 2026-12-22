"""Unit tests for Stage 6 Account X-Ray, FIFO matcher, T-Invest ops, and personal Meta-Model."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.xray import create_xray_router
from src.brokers.tinvest import TInvestAdapter
from src.db.market_store import MarketStore
from src.db.sqlite import (
    MetaModelRunRecord,
    PaperAccount,
    PaperTrade,
    XrayTradeRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import BrokerMode
from src.domain.trade_xray import (
    ClosedTrade,
    build_xray_report,
    classify_session_phase,
    fifo_match_executions,
)
from src.ml.meta_model import PersonalMetaModel
from src.services.xray import XrayService

MSK_TZ = timezone(timedelta(hours=3))


class _FakeMarketHub:
    def __init__(self, broker: Any = None) -> None:
        self.active_broker = broker if broker is not None else object()


def _make_service(
    tmp_path: Path,
    *,
    broker: Any = None,
) -> tuple[XrayService, Any, PersonalMetaModel]:
    engine = create_sqlite_engine(tmp_path / "test_xray.db")
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    store = MarketStore(tmp_path / "market")
    meta_model = PersonalMetaModel(models_dir=tmp_path / "models" / "ml")
    service = XrayService(
        session_factory=session_factory,
        market_store=store,
        market_hub=_FakeMarketHub(broker=broker),
        meta_model=meta_model,
    )
    return service, session_factory, meta_model


def test_classify_session_phase_msk() -> None:
    def _msk_utc(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
        return datetime(y, m, d, hh, mm, tzinfo=MSK_TZ).astimezone(UTC)

    # Monday 2026-04-06
    assert classify_session_phase(_msk_utc(2026, 4, 6, 7, 15)) == "MORNING"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 9, 59)) == "MORNING"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 10, 0)) == "MAIN_OPEN_90M"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 11, 29)) == "MAIN_OPEN_90M"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 11, 30)) == "MAIN_MID"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 17, 59)) == "MAIN_MID"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 18, 0)) == "MAIN_CLOSE"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 18, 59)) == "MAIN_CLOSE"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 19, 0)) == "EVENING"
    assert classify_session_phase(_msk_utc(2026, 4, 6, 23, 45)) == "EVENING"
    # Saturday 2026-04-04
    assert classify_session_phase(_msk_utc(2026, 4, 4, 12, 0)) == "WEEKEND"


def test_fifo_long_short_partial_and_commission_conservation() -> None:
    base = datetime(2026, 4, 6, 7, 10, tzinfo=UTC)
    executions = [
        # Buy 30 shares SBER (3 lots of 10) at 300.00, fee 4.50
        {
            "ticker": "SBER",
            "side": "BUY",
            "quantity": 30,
            "lot_size": 10,
            "price": "300.00",
            "commission_rub": "4.50",
            "executed_at": base.isoformat(),
        },
        # Sell 10 shares (partial close) at 310.00, fee 1.55
        {
            "ticker": "SBER",
            "side": "SELL",
            "quantity": 10,
            "lot_size": 10,
            "price": "310.00",
            "commission_rub": "1.55",
            "executed_at": (base + timedelta(minutes=25)).isoformat(),
        },
        # Sell 30 shares at 305.00, fee 4.58 -> closes remaining 20 LONG & flips 10 SHORT!
        {
            "ticker": "SBER",
            "side": "SELL",
            "quantity": 30,
            "lot_size": 10,
            "price": "305.00",
            "commission_rub": "4.58",
            "executed_at": (base + timedelta(minutes=60)).isoformat(),
        },
        # Cover 10 SHORT at 298.00, fee 1.49
        {
            "ticker": "SBER",
            "side": "BUY",
            "quantity": 10,
            "lot_size": 10,
            "price": "298.00",
            "commission_rub": "1.49",
            "executed_at": (base + timedelta(minutes=90)).isoformat(),
        },
    ]

    closed = fifo_match_executions(executions, source="paper")
    assert len(closed) == 3

    # Leg 1: LONG 10 shares (1 lot) 300 -> 310
    assert closed[0].side == "LONG"
    assert closed[0].lots == 1
    assert closed[0].gross_pnl_rub == Decimal("100.00")
    assert closed[0].commission_rub == Decimal("3.05")  # 1.50 + 1.55
    assert closed[0].net_pnl_rub == Decimal("96.95")

    # Leg 2: LONG 20 shares (2 lots) 300 -> 305
    assert closed[1].side == "LONG"
    assert closed[1].lots == 2
    assert closed[1].gross_pnl_rub == Decimal("100.00")
    # open_comm remaining = 3.00; close_comm share = 4.58 * 20/30 = 3.0533
    assert closed[1].commission_rub == Decimal("6.05")
    assert closed[1].net_pnl_rub == Decimal("93.95")

    # Leg 3: SHORT 10 shares (1 lot) 305 -> 298
    assert closed[2].side == "SHORT"
    assert closed[2].lots == 1
    assert closed[2].gross_pnl_rub == Decimal("70.00")
    # open_comm remaining from flip = 1.5267; close_comm = 1.49 -> 3.0167 -> 3.02
    assert closed[2].commission_rub == Decimal("3.02")
    assert closed[2].net_pnl_rub == Decimal("66.98")

    # Exact total commission conservation (4.50 + 1.55 + 4.58 + 1.49 = 12.12)
    total_comm = sum((t.commission_rub for t in closed), Decimal("0"))
    assert total_comm == Decimal("12.12")


def test_meta_model_min_trades_guard(tmp_path: Path) -> None:
    model = PersonalMetaModel(models_dir=tmp_path / "ml")
    base = datetime(2026, 4, 6, 7, 0, tzinfo=UTC)
    few_trades = [
        ClosedTrade(
            ticker="SBER",
            side="LONG",
            entry_ts=base + timedelta(hours=i),
            exit_ts=base + timedelta(hours=i, minutes=20),
            entry_price=Decimal("300"),
            exit_price=Decimal("303"),
            lots=10,
            gross_pnl_rub=Decimal("300"),
            commission_rub=Decimal("30"),
            net_pnl_rub=Decimal("270"),
            net_pnl_pct=Decimal("0.90"),
            hold_minutes=20,
            source="demo",
            features={"session_phase": "MAIN_OPEN_90M"},
        )
        for i in range(15)
    ]
    res = model.train(few_trades)
    assert res["status"] == "not_enough_trades"
    assert res["trades_count"] == 15
    assert res["min_trades"] == 30
    assert model.is_trained is False
    assert model.predict_trade_edge({"session_phase": "MAIN_OPEN_90M"}) is None


def test_demo_xray_leaks_whatif_and_meta_model_pipeline(tmp_path: Path) -> None:
    service, session_factory, meta_model = _make_service(tmp_path)
    summary = service.import_demo_trades(
        count=180,
        now_utc=datetime(2026, 4, 20, 9, 0, tzinfo=UTC),
    )

    assert summary["has_trades"] is True
    assert summary["total_trades"] == 180
    assert summary["source_counts"]["demo"] == 180
    assert len(summary["leaks"]) >= 2

    leak_types = {lk["segment_type"] for lk in summary["leaks"]}
    assert "tilt_reentry" in leak_types or "session" in leak_types

    # Honest What-If equity curve check
    what_if = summary["what_if"]
    assert what_if["excluded_trades_count"] > 0
    assert Decimal(what_if["filtered_net_pnl_rub"]) >= Decimal(what_if["actual_net_pnl_rub"])
    assert Decimal(what_if["saved_rub"]) >= Decimal("0.00")
    assert len(what_if["equity_curve"]) == 180
    last_pt = what_if["equity_curve"][-1]
    assert last_pt["actual_equity_rub"] == what_if["actual_net_pnl_rub"]
    assert last_pt["filtered_equity_rub"] == what_if["filtered_net_pnl_rub"]

    # Train Meta-Model & check chronological 80/20 split
    train_res = service.train_meta_model()
    assert train_res["status"] == "trained"
    assert train_res["train_count"] == 144
    assert train_res["val_count"] == 36
    assert train_res["engine"] in ("catboost", "hist_gradient_boosting")
    assert train_res["split_train_max_entry_ts"] <= train_res["split_val_min_entry_ts"]
    assert train_res["val_auc"] is not None
    assert 0.0 <= float(train_res["val_auc"]) <= 1.0
    assert Decimal(str(train_res["val_pnl_saved_rub"])) == (
        Decimal(str(train_res["val_pnl_filtered_rub"]))
        - Decimal(str(train_res["val_pnl_baseline_rub"]))
    )

    # DB persistence check
    with session_factory() as session:
        assert session.query(XrayTradeRecord).count() == 180
        assert session.query(MetaModelRunRecord).count() == 1

    # Warm inference latency check (< 50 ms)
    good_features = {
        "session_phase": "MAIN_OPEN_90M",
        "hour_msk": 10,
        "weekday": 2,
        "asset_class": "stock",
        "side": "LONG",
        "rvol_at_entry": 2.4,
        "vwap_dist_pct": 0.1,
        "ema20_dist_pct": 0.5,
        "market_regime": "calm_trend_up",
        "minutes_since_prev_trade": 180.0,
        "prev_losses_streak": 0,
        "trades_today_before": 0,
        "commission_to_gross_ratio": 0.08,
    }
    bad_features = {
        "session_phase": "EVENING",
        "hour_msk": 21,
        "weekday": 4,
        "asset_class": "stock",
        "side": "LONG",
        "rvol_at_entry": 0.5,
        "vwap_dist_pct": 1.9,
        "ema20_dist_pct": -2.5,
        "market_regime": "choppy_range",
        "minutes_since_prev_trade": 4.0,
        "prev_losses_streak": 2,
        "trades_today_before": 8,
        "commission_to_gross_ratio": 0.45,
    }

    # Prime once, then time warm call
    good_pred = meta_model.predict_trade_edge(good_features)
    t0 = time.perf_counter()
    bad_pred = meta_model.predict_trade_edge(bad_features)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert good_pred is not None
    assert bad_pred is not None
    assert elapsed_ms < 50.0
    assert good_pred["verdict"] in ("STRONG", "NEUTRAL", "WEAK")
    assert len(good_pred["top_factors"]) == 4
    assert all(
        "key" in f and "label" in f and "contribution_pp" in f for f in good_pred["top_factors"]
    )
    assert good_pred["win_prob_pct"] > bad_pred["win_prob_pct"]


def test_xray_router_endpoints_and_paper_import(tmp_path: Path) -> None:
    service, session_factory, _ = _make_service(tmp_path)

    # Seed paper trades for /import/paper
    with session_factory() as session:
        acc = PaperAccount(
            id="paper-default",
            name="Paper",
            currency="RUB",
            cash_rub=Decimal("1000000.00"),
            initial_cash_rub=Decimal("1000000.00"),
            commission_rate_pct=Decimal("0.05"),
        )
        session.add(acc)
        t0 = datetime(2026, 4, 6, 7, 30, tzinfo=UTC)
        session.add(
            PaperTrade(
                account_id="paper-default",
                ticker="SBER",
                side="buy",
                quantity=20,
                price=Decimal("300.00"),
                commission_rub=Decimal("3.00"),
                executed_at=t0,
            )
        )
        session.add(
            PaperTrade(
                account_id="paper-default",
                ticker="SBER",
                side="sell",
                quantity=20,
                price=Decimal("315.00"),
                commission_rub=Decimal("3.15"),
                realized_pnl_rub=Decimal("293.85"),
                executed_at=t0 + timedelta(minutes=30),
            )
        )
        session.commit()

    app = FastAPI()
    app.include_router(create_xray_router(service))
    client = TestClient(app)

    # Empty state
    r_empty = client.get("/api/v1/xray/summary")
    assert r_empty.status_code == 200
    assert r_empty.json()["has_trades"] is False
    assert r_empty.json()["model_status"]["status"] == "not_trained"

    # Paper import
    r_paper = client.post("/api/v1/xray/import/paper")
    assert r_paper.status_code == 200
    assert r_paper.json()["total_trades"] == 1
    assert r_paper.json()["actual_net_pnl_rub"] == "293.85"

    # Train with < 30 trades returns clean not_enough_trades
    r_short = client.post("/api/v1/xray/train")
    assert r_short.status_code == 200
    assert r_short.json()["status"] == "not_enough_trades"

    # T-Invest not connected -> 400 Russian error
    r_ti = client.post("/api/v1/xray/import/tinvest", json={"days": 90})
    assert r_ti.status_code == 400
    assert "Т-Инвестиции" in r_ti.json()["detail"]

    # Demo import + train
    r_demo = client.post("/api/v1/xray/import/demo", json={"count": 120})
    assert r_demo.status_code == 200
    assert r_demo.json()["total_trades"] == 120

    r_train = client.post("/api/v1/xray/train")
    assert r_train.status_code == 200
    assert r_train.json()["status"] == "trained"

    # Delete trades
    r_del = client.delete("/api/v1/xray/trades")
    assert r_del.status_code == 200
    assert r_del.json()["total_trades"] == 0
    assert r_del.json()["has_trades"] is False


@pytest.mark.asyncio
async def test_tinvest_get_operations_history_cursor_pagination() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append({"url": str(request.url), "body": body})
        if "GetOperationsByCursor" in str(request.url):
            if "cursor" not in body:
                return httpx.Response(
                    200,
                    json={
                        "hasNext": True,
                        "nextCursor": "cur-page-2",
                        "items": [
                            {
                                "id": "op-1",
                                "type": "OPERATION_TYPE_BUY",
                                "state": "OPERATION_STATE_EXECUTED",
                                "figi": "BBG004730N88",
                                "ticker": "SBER",
                                "instrumentType": "share",
                                "quantity": 20,
                                "price": {"units": "300", "nano": 0},
                                "payment": {"units": "-6000", "nano": 0},
                                "commission": {"units": "-3", "nano": 0},
                                "date": "2026-04-06T07:15:00Z",
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "hasNext": False,
                    "nextCursor": "",
                    "items": [
                        {
                            "id": "op-2",
                            "type": "OPERATION_TYPE_SELL",
                            "state": "OPERATION_STATE_EXECUTED",
                            "figi": "BBG004730N88",
                            "ticker": "SBER",
                            "instrumentType": "share",
                            "quantity": 20,
                            "price": {"units": "309", "nano": 0},
                            "payment": {"units": "6180", "nano": 0},
                            "commission": {"units": "-3", "nano": -90000000},
                            "date": "2026-04-06T08:05:00Z",
                        }
                    ],
                },
            )
        return httpx.Response(404, json={"message": "unexpected endpoint"})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="t.test-readonly-token",
        account_id="acc-1",
        transport=httpx.MockTransport(handler),
    )
    ops = await adapter.get_operations_history(days=30, limit_per_page=100)
    assert len(calls) == 2
    assert calls[1]["body"]["cursor"] == "cur-page-2"
    assert len(ops) == 2
    assert ops[0]["side"] == "BUY"
    assert ops[1]["side"] == "SELL"

    closed = fifo_match_executions(ops, source="tinvest")
    assert len(closed) == 1
    assert closed[0].gross_pnl_rub == Decimal("180.00")
    assert closed[0].commission_rub == Decimal("6.09")
    assert closed[0].net_pnl_rub == Decimal("173.91")


def test_build_xray_report_no_double_counting_in_what_if() -> None:
    base = datetime(2026, 4, 6, 17, 0, tzinfo=UTC)  # 20:00 MSK -> EVENING
    trades: list[ClosedTrade] = []
    # 10 trades that are BOTH EVENING AND tilt_reentry -> must be excluded ONCE, not doubled!
    for i in range(10):
        trades.append(
            ClosedTrade(
                ticker="GAZP",
                side="LONG",
                entry_ts=base + timedelta(minutes=i * 10),
                exit_ts=base + timedelta(minutes=i * 10 + 5),
                entry_price=Decimal("160"),
                exit_price=Decimal("158"),
                lots=10,
                gross_pnl_rub=Decimal("-200"),
                commission_rub=Decimal("20"),
                net_pnl_rub=Decimal("-220"),
                net_pnl_pct=Decimal("-1.38"),
                hold_minutes=5,
                source="demo",
                features={
                    "session_phase": "EVENING",
                    "minutes_since_prev_trade": 5.0,
                    "prev_losses_streak": 1,
                    "is_tilt_reentry": True,
                },
            )
        )
    # 5 profitable MAIN_OPEN_90M trades
    open_base = datetime(2026, 4, 7, 7, 15, tzinfo=UTC)  # 10:15 MSK
    for i in range(5):
        trades.append(
            ClosedTrade(
                ticker="SBER",
                side="LONG",
                entry_ts=open_base + timedelta(minutes=i * 20),
                exit_ts=open_base + timedelta(minutes=i * 20 + 15),
                entry_price=Decimal("300"),
                exit_price=Decimal("305"),
                lots=10,
                gross_pnl_rub=Decimal("500"),
                commission_rub=Decimal("30"),
                net_pnl_rub=Decimal("470"),
                net_pnl_pct=Decimal("1.57"),
                hold_minutes=15,
                source="demo",
                features={
                    "session_phase": "MAIN_OPEN_90M",
                    "minutes_since_prev_trade": 60.0,
                    "prev_losses_streak": 0,
                    "is_tilt_reentry": False,
                },
            )
        )

    report = build_xray_report(trades)
    what_if = report["what_if"]
    assert what_if["excluded_trades_count"] == 10
    assert what_if["actual_net_pnl_rub"] == "150.00"  # 2350 - 2200
    assert what_if["filtered_net_pnl_rub"] == "2350.00"
    assert what_if["saved_rub"] == "2200.00"
