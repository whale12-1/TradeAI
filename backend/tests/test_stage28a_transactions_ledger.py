"""Stage 28A tests: unified broker transactions & rejections ledger."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.bot_store import init_bot_db
from src.db.sqlite import (
    BrokerTransactionRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
    prune_telemetry_tables,
)
from src.services.transactions import TransactionLogService, compute_slippage_bps


def _make_app(tmp_path: Path) -> Any:
    cfg = Settings(
        data_dir=tmp_path / "data",
        session_token="test-token-28a",
    )
    return create_app(cfg, vault=InMemoryVault(), allow_live_moex=False)


def test_decimal_slippage_bps_buy_and_sell() -> None:
    # Buy worse than reference (+10 bps) and better (-10 bps)
    assert compute_slippage_bps("buy", Decimal("100.00"), Decimal("100.10")) == Decimal("10.00")
    assert compute_slippage_bps("buy", Decimal("100.00"), Decimal("99.90")) == Decimal("-10.00")
    assert compute_slippage_bps("buy", Decimal("100.00"), Decimal("100.00")) == Decimal("0.00")
    # Sell worse than reference (filled lower = positive adverse slippage)
    assert compute_slippage_bps("sell", Decimal("100.00"), Decimal("99.85")) == Decimal("15.00")
    assert compute_slippage_bps("sell", Decimal("100.00"), Decimal("100.25")) == Decimal("-25.00")
    # Missing/invalid values stay None
    assert compute_slippage_bps("buy", Decimal("0"), Decimal("100")) is None
    assert compute_slippage_bps("buy", None, Decimal("100")) is None
    assert compute_slippage_bps(None, Decimal("100"), Decimal("100")) is None


def test_ledger_recording_redaction_summary_and_fill_update(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    broadcasts: list[dict[str, Any]] = []
    svc = TransactionLogService(sf, broadcast_callback=broadcasts.append)

    secret_token = "t.SECRET_TOKEN_XYZ_1234567890"
    tx1 = svc.record_transaction(
        broker_mode="paper",
        source="manual",
        action="PLACE_LIMIT",
        ticker="SBER",
        side="buy",
        lots=2,
        requested_price=Decimal("280.00"),
        reference_price=Decimal("280.00"),
        latency_ms=12,
        status="ACCEPTED",
        broker_order_id="ord-1",
    )
    assert tx1 is not None
    assert tx1["slippage_bps"] is None
    assert len(broadcasts) == 1

    # Fill arrives later -> slippage recomputed in Decimal
    updated = svc.update_transaction_fill("ord-1", Decimal("280.28"), status="FILLED")
    assert updated is not None
    assert updated["status"] == "FILLED"
    assert updated["slippage_bps"] == "10.00"
    assert len(broadcasts) == 2

    svc.record_transaction(
        broker_mode="paper",
        source="dom_pro",
        action="PLACE_MARKET",
        ticker="GAZP",
        side="sell",
        lots=1,
        reference_price=Decimal("100.00"),
        filled_price=Decimal("99.96"),
        latency_ms=20,
        status="FILLED",
    )
    svc.record_transaction(
        broker_mode="tinvest_sandbox",
        source="pocket",
        action="RISK_BLOCK",
        ticker="LKOH",
        side="buy",
        lots=999,
        latency_ms=4,
        status="BLOCKED_RISK",
        error_code="INSUFFICIENT_CASH",
        error_message=f"=CMD('calc') token={secret_token} Bearer {secret_token}",
    )

    all_res = svc.list_transactions(limit=10, offset=0)
    assert all_res["total_count"] == 3
    summary = all_res["summary"]
    assert summary["accepted_or_filled"] == 2
    assert summary["rejected_or_blocked"] == 1
    assert summary["avg_latency_ms"] == "12.00"
    # Median of [4.00, 10.00] = 7.00
    assert summary["median_slippage_bps"] == "7.00"

    errors_res = svc.list_transactions(only_errors=True)
    assert errors_res["total_count"] == 1
    err_msg = errors_res["items"][0]["error_message"]
    assert err_msg is not None
    assert secret_token not in err_msg

    # Pagination
    paged = svc.list_transactions(limit=1, offset=1)
    assert paged["total_count"] == 3
    assert len(paged["items"]) == 1

    # Formula-safe CSV export with UTF-8 BOM and semicolon delimiter
    csv_bytes, media_type, filename = svc.export_csv(only_errors=True)
    assert media_type.startswith("text/csv")
    assert filename.startswith("tradecursor-transactions-")
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    text = csv_bytes.decode("utf-8-sig")
    lines = [line for line in text.splitlines() if line]
    assert ";" in lines[0]
    assert "'=CMD(" in lines[1]
    assert secret_token not in text

    engine.dispose()


def test_ledger_rest_endpoints_and_execution_wiring(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    headers = {"X-Session-Token": "test-token-28a"}
    with TestClient(app) as client:
        # Place a normal paper LIMIT order via OrderDiff
        diff_res = client.post(
            "/api/v1/orders/diffs",
            headers=headers,
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "LIMIT",
                "limit_price": "250.00",
                "lots": 1,
                "source": "manual_ticket",
            },
        )
        assert diff_res.status_code == 200
        diff_id = diff_res.json()["id"]
        approve_res = client.post(f"/api/v1/orders/diffs/{diff_id}/approve", headers=headers)
        assert approve_res.status_code == 200
        order_id = approve_res.json()["execution"]["order_id"]

        # Cancel it
        cancel_res = client.post(f"/api/v1/orders/{order_id}/cancel", headers=headers)
        assert cancel_res.status_code == 200

        # Deliberate RiskEngine block (Kill Switch)
        ks_res = client.post(
            "/api/v1/risk/kill-switch", headers=headers, json={"active": True, "reason": "test"}
        )
        assert ks_res.status_code == 200
        blk_diff = client.post(
            "/api/v1/orders/diffs",
            headers=headers,
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "LIMIT",
                "limit_price": "250.00",
                "lots": 1,
                "source": "manual_ticket",
            },
        )
        assert blk_diff.status_code == 200
        blk_approve = client.post(
            f"/api/v1/orders/diffs/{blk_diff.json()['id']}/approve", headers=headers
        )
        assert blk_approve.status_code == 409

        # Query ledger
        tx_res = client.get("/api/v1/transactions", headers=headers)
        assert tx_res.status_code == 200
        body = tx_res.json()
        assert body["total_count"] >= 3
        actions = {item["action"] for item in body["items"]}
        assert "PLACE_LIMIT" in actions
        assert "CANCEL_ORDER" in actions
        assert "RISK_BLOCK" in actions

        err_res = client.get("/api/v1/transactions?only_errors=true", headers=headers)
        assert err_res.status_code == 200
        assert err_res.json()["total_count"] >= 1

        csv_res = client.get("/api/v1/transactions/export.csv?ticker=SBER", headers=headers)
        assert csv_res.status_code == 200
        assert csv_res.content.startswith(b"\xef\xbb\xbf")
        assert "attachment;" in csv_res.headers.get("content-disposition", "")


def test_ledger_retention_pruning(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "prune.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    with sf() as session:
        rows = [
            BrokerTransactionRecord(
                tx_id="tx-old",
                ts_utc=now - timedelta(days=120),
                broker_mode="paper",
                source="manual",
                action="PLACE_LIMIT",
                ticker="SBER",
                status="ACCEPTED",
            ),
            BrokerTransactionRecord(
                tx_id="tx-fresh-1",
                ts_utc=now - timedelta(days=3),
                broker_mode="paper",
                source="manual",
                action="PLACE_LIMIT",
                ticker="SBER",
                status="ACCEPTED",
            ),
            BrokerTransactionRecord(
                tx_id="tx-fresh-2",
                ts_utc=now - timedelta(days=2),
                broker_mode="paper",
                source="manual",
                action="PLACE_LIMIT",
                ticker="GAZP",
                status="ACCEPTED",
            ),
            BrokerTransactionRecord(
                tx_id="tx-fresh-3",
                ts_utc=now - timedelta(days=1),
                broker_mode="paper",
                source="manual",
                action="PLACE_LIMIT",
                ticker="LKOH",
                status="ACCEPTED",
            ),
        ]
        session.add_all(rows)
        session.commit()

    stats = prune_telemetry_tables(
        sf,
        transaction_days=90,
        transaction_max_rows=2,
        now_utc=now,
    )
    assert stats["broker_transactions_deleted"] == 2  # 1 old + 1 over cap=2
    stats2 = prune_telemetry_tables(
        sf,
        transaction_days=90,
        transaction_max_rows=2,
        now_utc=now,
    )
    assert stats2["broker_transactions_deleted"] == 0
    engine.dispose()
