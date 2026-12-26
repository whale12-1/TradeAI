"""Phase 2 tests: trendline, parallel_channel, rectangle, fib_retracement annotations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from src.api.routers.chart import create_chart_router
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.services.chart import ChartService

T1 = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
T2 = T1 + timedelta(days=5)
T3 = T1 + timedelta(days=2)


def _client(tmp_path: Path) -> TestClient:
    engine = create_sqlite_engine(tmp_path / "drawings.sqlite3")
    init_sqlite_db(engine)
    service = ChartService(make_session_factory(engine), MarketStore(tmp_path / "market"))
    app = FastAPI()
    app.include_router(create_chart_router(service))
    return TestClient(app)


def test_legacy_chart_annotations_migration_adds_channel_columns(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "legacy.sqlite3")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE chart_annotations (
                    id VARCHAR(64) PRIMARY KEY,
                    ticker VARCHAR(32) NOT NULL,
                    timeframe VARCHAR(16),
                    shape_type VARCHAR(32) NOT NULL,
                    price VARCHAR(40) NOT NULL,
                    price_end VARCHAR(40),
                    ts_start DATETIME,
                    ts_end DATETIME,
                    label VARCHAR(120),
                    style VARCHAR(32) NOT NULL,
                    color VARCHAR(32) NOT NULL,
                    locked BOOLEAN NOT NULL,
                    created_at DATETIME,
                    updated_at DATETIME
                )
                """
            )
        )
    init_sqlite_db(engine)
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(chart_annotations)"))}
    assert "price_channel" in cols
    assert "ts_channel" in cols


def test_crud_all_four_new_drawing_types_and_exact_decimal_fib(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # Trendline (reverse timestamps canonicalized automatically)
    r_trend = client.post(
        "/api/v1/chart/annotations",
        json={
            "ticker": "sber",
            "timeframe": "1h",
            "type": "trendline",
            "price": "310.00",
            "price_end": "290.00",
            "ts_start": T2.isoformat(),
            "ts_end": T1.isoformat(),
            "label": "Trend",
        },
    )
    assert r_trend.status_code == 201
    trend = r_trend.json()
    assert trend["ticker"] == "SBER"
    assert trend["price"] == "290.00"
    assert trend["price_end"] == "310.00"

    # Parallel channel with server-computed rail prices
    r_chan = client.post(
        "/api/v1/chart/annotations",
        json={
            "ticker": "SBER",
            "timeframe": "1h",
            "type": "parallel_channel",
            "price": "280.00",
            "price_end": "290.00",
            "price_channel": "294.00",
            "ts_start": int(T1.timestamp()),
            "ts_end": int(T2.timestamp()),
            "ts_channel": int(T3.timestamp()),
        },
    )
    assert r_chan.status_code == 201
    chan = r_chan.json()
    # Baseline at T3 (2/5 of span): 280 + 10*0.4 = 284 -> offset = +10 -> rails 290 and 300.
    assert Decimal(chan["channel_price_start"]) == Decimal("290")
    assert Decimal(chan["channel_price_end"]) == Decimal("300")

    # Rectangle (canonicalizes corners)
    r_rect = client.post(
        "/api/v1/chart/annotations",
        json={
            "ticker": "SBER",
            "timeframe": "1h",
            "type": "rectangle",
            "price": "305.00",
            "price_end": "295.00",
            "ts_start": T2.isoformat(),
            "ts_end": T1.isoformat(),
        },
    )
    assert r_rect.status_code == 201
    rect = r_rect.json()
    assert rect["price"] == "295.00"
    assert rect["price_end"] == "305.00"

    # Fibonacci retracement (preserves anchor direction & returns exact Decimal levels)
    r_fib = client.post(
        "/api/v1/chart/annotations",
        json={
            "ticker": "SBER",
            "timeframe": "1h",
            "type": "fib_retracement",
            "price": "200.00",
            "price_end": "100.00",
            "ts_start": T1.isoformat(),
            "ts_end": T2.isoformat(),
        },
    )
    assert r_fib.status_code == 201
    fib = r_fib.json()
    assert [lvl["ratio"] for lvl in fib["levels"]] == [
        "0",
        "0.236",
        "0.382",
        "0.5",
        "0.618",
        "0.786",
        "1",
    ]
    by_ratio = {lvl["ratio"]: lvl["price"] for lvl in fib["levels"]}
    assert by_ratio["0"] == "100"
    assert by_ratio["0.5"] == "150"
    assert by_ratio["0.618"] == "161.8"
    assert by_ratio["1"] == "200"

    # List returns all 4
    listed = client.get("/api/v1/chart/annotations?ticker=SBER&timeframe=1h").json()
    assert len(listed) == 4

    # Lock / unlock patch
    patched = client.patch(f"/api/v1/chart/annotations/{fib['id']}", json={"locked": True})
    assert patched.status_code == 200
    assert patched.json()["locked"] is True

    # Invalid geometry patch returns HTTP 422 (not 500)
    bad_patch = client.patch(f"/api/v1/chart/annotations/{fib['id']}", json={"price": "100.00"})
    assert bad_patch.status_code == 422

    # Delete
    assert client.delete(f"/api/v1/chart/annotations/{trend['id']}").status_code == 204
    assert client.delete(f"/api/v1/chart/annotations/{chan['id']}").status_code == 204
    assert client.delete(f"/api/v1/chart/annotations/{rect['id']}").status_code == 204
    assert client.delete(f"/api/v1/chart/annotations/{fib['id']}").status_code == 204


def test_drawing_validation_rejects_malformed_payloads_with_422(tmp_path: Path) -> None:
    client = _client(tmp_path)

    # Rejects float price
    assert (
        client.post(
            "/api/v1/chart/annotations",
            json={
                "ticker": "SBER",
                "type": "trendline",
                "price": 300.5,
                "price_end": "310",
                "ts_start": T1.isoformat(),
                "ts_end": T2.isoformat(),
            },
        ).status_code
        == 422
    )
    # Rejects parallel_channel without 3rd anchor
    assert (
        client.post(
            "/api/v1/chart/annotations",
            json={
                "ticker": "SBER",
                "type": "parallel_channel",
                "price": "300",
                "price_end": "310",
                "ts_start": T1.isoformat(),
                "ts_end": T2.isoformat(),
            },
        ).status_code
        == 422
    )
    # Rejects identical timestamps
    assert (
        client.post(
            "/api/v1/chart/annotations",
            json={
                "ticker": "SBER",
                "type": "rectangle",
                "price": "300",
                "price_end": "310",
                "ts_start": T1.isoformat(),
                "ts_end": T1.isoformat(),
            },
        ).status_code
        == 422
    )
    # Rejects fib with equal prices
    assert (
        client.post(
            "/api/v1/chart/annotations",
            json={
                "ticker": "SBER",
                "type": "fib_retracement",
                "price": "300",
                "price_end": "300",
                "ts_start": T1.isoformat(),
                "ts_end": T2.isoformat(),
            },
        ).status_code
        == 422
    )
    # Existing horizontal_level still works cleanly
    assert (
        client.post(
            "/api/v1/chart/annotations",
            json={"ticker": "SBER", "type": "horizontal_level", "price": "300.00"},
        ).status_code
        == 201
    )
