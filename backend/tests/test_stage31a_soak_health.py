from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.moex_schedule import moex_session
from src.core.vault import InMemoryVault


@pytest.mark.parametrize(
    ("instant", "phase", "boundary"),
    [
        ("28T03:49", "CLOSED_OVERNIGHT", "28T06:50"),
        ("28T03:50", "PRE_OPEN_MORNING", "28T09:50"),
        ("28T06:50", "OPEN_AUCTION", "28T10:00"),
        ("28T07:00", "MAIN_SESSION", "28T14:00"),
        ("28T11:00", "CLEARING_INTRADAY", "28T14:05"),
        ("28T11:05", "MAIN_SESSION", "28T18:40"),
        ("28T15:40", "CLOSE_AUCTION", "28T18:50"),
        ("28T15:50", "CLEARING_EVENING", "28T19:05"),
        ("28T16:05", "EVENING_SESSION", "28T23:50"),
        ("28T20:50", "CLOSED_OVERNIGHT", "29T06:50"),
        ("25T21:00", "CLOSED_WEEKEND", "28T00:00"),
        ("27T09:00", "CLOSED_WEEKEND", "28T00:00"),
    ],
)
def test_schedule(instant: str, phase: str, boundary: str) -> None:
    result = moex_session(datetime.fromisoformat(f"2026-12-{instant}").replace(tzinfo=UTC))
    assert result["phase"] == phase
    assert result["next_transition_msk"] == f"2026-12-{boundary}:00+03:00"
    assert result["is_clearing"] == phase.startswith("CLEARING_")
    assert result["is_trading_open"] == (phase in {"MAIN_SESSION", "EVENING_SESSION"})


@pytest.mark.parametrize("allow_live", [False, True])
def test_soak_health(tmp_path: Path, allow_live: bool) -> None:
    token = "synthetic-fixture-token"
    cfg = Settings(data_dir=tmp_path, session_token=token, allow_live_trading=allow_live)
    app = create_app(settings=cfg, vault=InMemoryVault(), allow_live_moex=False)
    path = "/api/v1/diagnostics/soak-health"
    headers = {"X-Session-Token": token}
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-Session-Token": "wrong"}).status_code == 401
        assert client.get("/api/v1/portfolio", headers=headers).status_code == 200
        response = client.get(path, headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {
        "ts_utc",
        "uptime_sec",
        "broker_mode",
        "live_trading_enabled",
        "kill_switch_active",
        "moex_session",
        "process_rss_mb",
        "transport",
        "execution_counts",
        "reconciliation",
        "equity_rub",
        "cash_rub",
        "recent_errors_5m",
    }
    assert data["broker_mode"] == "paper"
    assert data["live_trading_enabled"] is allow_live
    assert data["execution_counts"]["open_orders"] == 0
    assert data["transport"]["mode"] == "paper_sim"
    for field in ("equity_rub", "cash_rub", "process_rss_mb"):
        assert isinstance(data[field], str)
        assert Decimal(data[field]).is_finite()
    assert token not in response.text
    assert "account_id" not in response.text
