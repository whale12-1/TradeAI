"""Stage 19C Native AI Layer safety, Decimal, fallback, and REST coverage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.domain.models import Candle, Timeframe


def _app(tmp_path: Path) -> tuple[Any, dict[str, str]]:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "app.db",
        market_dir=tmp_path / "data" / "market",
        models_dir=tmp_path / "data" / "models",
        session_token="stage19c-token",
        default_broker_mode="paper",
    )
    store = MarketStore(settings.resolved_market_dir)
    start = datetime(2026, 10, 1, tzinfo=UTC)
    candles = []
    for idx in range(30):
        close = Decimal("100") + Decimal(idx)
        candles.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.D1,
                ts=start + timedelta(days=idx),
                open=close - Decimal("1"),
                high=close + Decimal("1"),
                low=close - Decimal("2"),
                close=close,
                volume=Decimal("100000"),
            )
        )
    store.upsert_candles(Timeframe.D1, candles)
    app = create_app(
        settings=settings,
        vault=InMemoryVault(),
        market_store=store,
        allow_live_moex=False,
    )
    return app, {"X-Session-Token": "stage19c-token"}


def test_pre_trade_coach_normalizes_uppercase_side_and_never_executes(tmp_path: Path) -> None:
    app, headers = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/ai/pre-trade-coach",
            headers=headers,
            json={
                "ticker": "SBER",
                "side": "BUY",
                "quantity": "10",
                "entry_price": "129.00",
                "stop_price": "125.00",
                "take_profit": "140.00",
                "workspace": "trading",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["execution_blocked"] is True
        assert body["source"] == "deterministic"
        assert body["verdict"] in {"CLEAR", "CAUTION", "HIGH_RISK"}
        assert isinstance(body["score"], int)


def test_pre_trade_coach_rejects_float_money_but_accepts_lowercase_sell(tmp_path: Path) -> None:
    app, headers = _app(tmp_path)
    with TestClient(app) as client:
        rejected = client.post(
            "/api/v1/ai/pre-trade-coach",
            headers=headers,
            json={"ticker": "SBER", "side": "buy", "quantity": 10.5},
        )
        assert rejected.status_code == 422

        accepted = client.post(
            "/api/v1/ai/pre-trade-coach",
            headers=headers,
            json={
                "ticker": "SBER",
                "side": "sell",
                "quantity": "10",
                "entry_price": "129",
                "stop_price": "132",
                "take_profit": "120",
            },
        )
        assert accepted.status_code == 200
        assert accepted.json()["execution_blocked"] is True


def test_empty_journal_review_is_explicit_and_decimal_safe(tmp_path: Path) -> None:
    app, headers = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/ai/journal-review",
            headers=headers,
            json={"source": "ALL", "days": 30},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["execution_blocked"] is True
        assert body["comparison"]["MANUAL"]["closed_trades"] == 0
        assert body["comparison"]["AUTOPILOT"]["closed_trades"] == 0
        assert body["comparison"]["MANUAL"]["net_pnl_rub"] == "0.00"
        assert body["tag_breakdown"] == []
        assert "нет закрытых сделок" in body["summary"].lower()


def test_daily_brief_contains_terminal_money_and_autopilot_settings(tmp_path: Path) -> None:
    app, headers = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/v1/ai/daily-brief", headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["execution_blocked"] is True
        assert body["terminal"]["mode"] == "paper"
        assert isinstance(body["terminal"]["total_equity_rub"], str)
        assert isinstance(body["terminal"]["daily_pnl_rub"], str)
        assert body["autopilot"]["active_bots_count"] >= 0
        assert body["autopilot"]["allocation_mode"] in {"equal", "risk_parity"}
        assert isinstance(body["autopilot"]["cash_overlay_enabled"], bool)
        assert body["forward_test"]["target_days"] == 20


def test_ai_endpoints_are_read_only_across_calls(tmp_path: Path) -> None:
    app, headers = _app(tmp_path)
    with TestClient(app) as client:
        before = client.get("/api/v1/orders/diffs", headers=headers).json()
        client.get("/api/v1/ai/daily-brief", headers=headers)
        client.post(
            "/api/v1/ai/pre-trade-coach",
            headers=headers,
            json={"ticker": "SBER", "side": "BUY", "quantity": "10"},
        )
        after = client.get("/api/v1/orders/diffs", headers=headers).json()
        assert after == before
