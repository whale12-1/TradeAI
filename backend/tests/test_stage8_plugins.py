"""Unit and API tests for Stage 8 Safe Python Plugin SDK."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.plugins import create_plugins_router
from src.core.config import REPO_ROOT
from src.plugins.manager import (
    PluginManager,
    PluginValidationError,
    validate_plugin_source,
)
from src.plugins.sdk import PluginContext


def _sample_candles(count: int = 20, *, volume_spike: bool = False) -> list[dict[str, Any]]:
    candles: list[dict[str, Any]] = []
    base = Decimal("280.00")
    for idx in range(count):
        open_p = base + Decimal(idx) * Decimal("0.40")
        high_p = open_p + Decimal("1.10")
        low_p = open_p - Decimal("0.60")
        close_p = open_p + Decimal("0.55")
        volume = 10000
        if volume_spike and idx == count - 1:
            high_p = open_p + Decimal("4.00")
            close_p = open_p + Decimal("3.50")
            volume = 35000
        candles.append(
            {
                "time": f"2026-12-19T10:{idx:02d}:00+00:00",
                "open": str(open_p),
                "high": str(high_p),
                "low": str(low_p),
                "close": str(close_p),
                "volume": volume,
            }
        )
    return candles


def _sample_bonds() -> list[dict[str, Any]]:
    return [
        {
            "secid": "SU26238RMFS4",
            "short_name": "ОФЗ 26238",
            "ytm_pct": "15.20",
            "spread_to_key_rate_bps": 120,
            "turnover_rub": "550000000",
        },
        {
            "secid": "RU000A107AA1",
            "short_name": "ВДО Тест-1",
            "ytm_pct": "18.80",
            "spread_to_key_rate_bps": 480,
            "turnover_rub": "25000000",
        },
        {
            "secid": "RU000A107BB2",
            "short_name": "Корп Тест-2",
            "ytm_pct": "17.10",
            "spread_to_key_rate_bps": 310,
            "turnover_rub": "4500000",
        },
        {
            "secid": "RU000A107CC3",
            "short_name": "Неликвид ВДО",
            "ytm_pct": "21.00",
            "spread_to_key_rate_bps": 700,
            "turnover_rub": "150000",
        },
    ]


@pytest.mark.parametrize(
    ("snippet", "expected_fragment"),
    [
        ("import subprocess\nsubprocess.run(['dir'])", "subprocess"),
        ("import os\nos.system('whoami')", "os"),
        ("from os import system\nsystem('echo hi')", "os"),
        ("x = eval('1 + 1')", "eval"),
        ("exec('a = 1')", "exec"),
        ("f = open('secret.txt', 'r')", "open"),
        ("import shutil\nshutil.rmtree('/tmp/x')", "shutil"),
        ("import socket\ns = socket.socket()", "socket"),
        ("import httpx\nhttpx.get('https://example.com')", "httpx"),
        ("import keyring\nkeyring.get_password('a', 'b')", "keyring"),
        ("def f(x):\n    return getattr(x, '__subclasses__')()", "getattr"),
        ("def f(x):\n    return x.__globals__", "__globals__"),
        ("p = '../.env'", ".env"),
        ("tok = 'TRADECURSOR_SESSION_TOKEN'", "tradecursor_session_token"),
        ("from . import helper", "Относительные импорты"),
        ("from src.core.vault import Vault", "src.core.vault"),
        ("def broken(:", "Синтаксическая ошибка"),
    ],
)
def test_ast_validator_blocks_unsafe_code(snippet: str, expected_fragment: str) -> None:
    errors = validate_plugin_source(snippet)
    assert errors, f"Expected AST validator to block: {snippet}"
    joined = " | ".join(errors).lower()
    assert expected_fragment.lower() in joined


def test_ast_validator_allows_safe_sdk_code() -> None:
    source = """
from __future__ import annotations
from decimal import Decimal
import math
import statistics
from src.plugins.sdk import PluginContext, PluginMeta

META = PluginMeta(id="safe_test", name="Safe", version="1.0.0", author="qa", description="ok")

def run(ctx: PluginContext, ticker: str = "SBER") -> None:
    avg = statistics.mean([1.0, 2.0, 3.0])
    ctx.add_overlay("Test", Decimal(str(round(avg + math.sqrt(4), 2))), ticker=ticker)
    ctx.set_screener_badge(ticker, "Test", "OK", tone="positive")
"""
    assert validate_plugin_source(source) == []


@pytest.mark.parametrize(
    "bad_id",
    [
        "../evil.py",
        "..\\evil.py",
        "sub/evil.py",
        "UpperCase.py",
        "has space.py",
        "two.dots.py",
        "has-dash",
        "_private.py",
        "",
    ],
)
def test_path_traversal_and_bad_filenames_rejected(tmp_path: Path, bad_id: str) -> None:
    manager = PluginManager(plugins_dir=tmp_path / "plugins", data_dir=tmp_path / "data")
    valid_source = "def run(ctx, ticker='SBER'):\n    ctx.log('ok')\n"
    with pytest.raises(ValueError):
        manager.create_plugin(bad_id, valid_source)


def test_builtin_plugins_pass_ast_and_run_cleanly(tmp_path: Path) -> None:
    builtin_dir = REPO_ROOT / "plugins"
    manager = PluginManager(
        plugins_dir=builtin_dir,
        data_dir=tmp_path / "data",
        candles_provider=lambda ticker, tf, limit: _sample_candles(24, volume_spike=True),
        bonds_provider=_sample_bonds,
    )

    listed = manager.list_plugins()
    by_id = {item["id"]: item for item in listed}
    expected_ids = {"vwap_zscore_monitor", "orb_volume_alert", "bond_keyrate_spread"}
    assert expected_ids.issubset(by_id.keys())

    for pid in expected_ids:
        assert by_id[pid]["ast_valid"] is True
        assert by_id[pid]["validation_errors"] == []

    vwap_res = manager.run_plugin("vwap_zscore_monitor", ticker="SBER")
    assert vwap_res.status == "OK"
    assert len(vwap_res.overlays) == 3
    overlay_labels = {o.label for o in vwap_res.overlays}
    assert {"VWAP", "VWAP +2σ", "VWAP -2σ"}.issubset(overlay_labels)
    assert any(b.column == "VWAP Z" and b.ticker == "SBER" for b in vwap_res.badges)

    orb_res = manager.run_plugin("orb_volume_alert", ticker="SBER")
    assert orb_res.status == "OK"
    assert {o.label for o in orb_res.overlays} == {"ORB High", "ORB Low"}
    assert any(b.column == "ORB" and "RVOL" in b.value for b in orb_res.badges)

    bond_res = manager.run_plugin("bond_keyrate_spread", ticker="SBER")
    assert bond_res.status == "OK"
    badges = manager.get_screener_badges()
    assert badges["RU000A107AA1"]["Спред КС"]["tone"] == "positive"
    assert badges["RU000A107BB2"]["Спред КС"]["tone"] == "info"
    # Illiquid bond (>250 bps but < 1M turnover) must not be marked positive/info.
    assert badges["RU000A107CC3"]["Спред КС"]["tone"] == "neutral"

    # Toggle off removes plugin's overlays and screener badges immediately.
    manager.toggle_plugin("vwap_zscore_monitor", enabled=False)
    labels_after_disable = {o["label"] for o in manager.get_overlays("SBER")}
    assert "VWAP" not in labels_after_disable
    assert "ORB High" in labels_after_disable


def test_builtin_plugins_handle_empty_market_data(tmp_path: Path) -> None:
    manager = PluginManager(
        plugins_dir=REPO_ROOT / "plugins",
        data_dir=tmp_path / "data",
        candles_provider=lambda ticker, tf, limit: [],
        bonds_provider=list,
    )
    for pid in ("vwap_zscore_monitor", "orb_volume_alert", "bond_keyrate_spread"):
        res = manager.run_plugin(pid, ticker="GAZP")
        assert res.status == "OK"
        assert res.logs


def test_crash_and_timeout_isolation(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins"
    manager = PluginManager(
        plugins_dir=plugins_dir,
        data_dir=tmp_path / "data",
        timeout_sec=0.15,
    )

    manager.create_plugin(
        "crash_plugin",
        """
def run(ctx, ticker="SBER"):
    ctx.log("before crash")
    return 1 / 0
""",
    )
    manager.create_plugin(
        "slow_plugin",
        """
def run(ctx, ticker="SBER"):
    total = 0
    for i in range(40_000_000):
        total += i
    ctx.log(str(total))
""",
    )
    manager.create_plugin(
        "healthy_plugin",
        """
def run(ctx, ticker="SBER"):
    ctx.log("still healthy")
    ctx.set_screener_badge(ticker, "Health", "OK", tone="positive")
""",
    )

    crash_res = manager.run_plugin("crash_plugin", ticker="SBER")
    assert crash_res.status == "ERROR"
    assert crash_res.error is not None
    assert "ZeroDivisionError" in crash_res.error

    slow_res = manager.run_plugin("slow_plugin", ticker="SBER")
    assert slow_res.status == "TIMEOUT"
    assert slow_res.error is not None

    ok_res = manager.run_plugin("healthy_plugin", ticker="SBER")
    assert ok_res.status == "OK"
    assert manager.get_screener_badges()["SBER"]["Health"]["value"] == "OK"


def test_propose_order_draft_wall() -> None:
    captured_drafts: list[dict[str, Any]] = []

    def draft_cb(payload: dict[str, Any]) -> dict[str, Any]:
        captured_drafts.append(payload)
        # Even if a buggy callback tries to return ACTIVE/FILLED, SDK forces DRAFT.
        return {"draft_id": "draft-123", "status": "FILLED"}

    ctx = PluginContext("signal_bot", "SBER", draft_proposer=draft_cb)
    result = ctx.propose_order_draft(
        ticker="sber",
        side="buy",
        quantity_lots=3,
        entry_price=Decimal("285.50"),
        stop_loss="280.00",
        take_profit="298.00",
        thesis="VWAP rebound",
    )

    assert len(captured_drafts) == 1
    assert captured_drafts[0]["status"] == "DRAFT"
    assert captured_drafts[0]["ticker"] == "SBER"
    assert captured_drafts[0]["side"] == "BUY"
    assert captured_drafts[0]["quantity_lots"] == 3
    assert result["status"] == "DRAFT"
    assert result["draft_id"] == "draft-123"
    assert len(ctx.draft_proposals) == 1


def test_blocked_plugin_cannot_execute(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    evil_path = plugins_dir / "evil_injected.py"
    evil_path.write_text("import subprocess\ndef run(ctx, ticker='SBER'):\n    pass\n", "utf-8")

    manager = PluginManager(plugins_dir=plugins_dir, data_dir=tmp_path / "data")
    res = manager.run_plugin("evil_injected", ticker="SBER")
    assert res.status == "BLOCKED"
    assert res.error is not None and "subprocess" in res.error

    with pytest.raises(PluginValidationError):
        manager.update_source("evil_injected", "import os\nos.system('id')\n")


def test_delete_plugin_removes_source_and_persisted_state(tmp_path: Path) -> None:
    manager = PluginManager(plugins_dir=tmp_path / "plugins", data_dir=tmp_path / "data")
    app = FastAPI()
    app.include_router(create_plugins_router(manager))
    client = TestClient(app)
    path = "/api/v1/plugins/temporary"
    source = 'def run(ctx, ticker="SBER"):\n    ctx.log("read only")\n'
    for plugin_id in ("temporary", "keep"):
        assert client.post(
            "/api/v1/plugins/create", json={"id": plugin_id, "source": source}
        ).is_success
    assert client.post(f"{path}/toggle", json={"enabled": False}).is_success

    assert client.delete(path).status_code == 204
    assert not (manager.plugins_dir / "temporary.py").exists()
    state = json.loads((tmp_path / "data" / "plugins_state.json").read_text(encoding="utf-8"))
    assert state["enabled"] == {"keep": True}
    assert [p["id"] for p in client.get("/api/v1/plugins").json()["plugins"]] == ["keep"]
    assert client.get(f"{path}/source").status_code == 404
    assert client.delete(path).status_code == 404


def test_plugins_fastapi_router(tmp_path: Path) -> None:
    manager = PluginManager(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
        candles_provider=lambda ticker, tf, limit: _sample_candles(12),
    )
    app = FastAPI()
    app.include_router(create_plugins_router(manager))
    client = TestClient(app)

    good_source = """
from src.plugins.sdk import PluginContext, PluginMeta
META = PluginMeta(
    id="my_ema",
    name="My EMA",
    version="1.0.0",
    author="user",
    description="Demo plugin",
)
def run(ctx: PluginContext, ticker: str = "SBER") -> None:
    ctx.add_overlay("Custom Level", "285.25", color="#38bdf8", style="dotted", ticker=ticker)
    ctx.set_screener_badge(ticker, "Custom", "Bull", tone="positive")
    ctx.log("done")
"""
    # Create valid plugin.
    r_create = client.post("/api/v1/plugins/create", json={"id": "my_ema", "source": good_source})
    assert r_create.status_code == 200
    assert r_create.json()["id"] == "my_ema"

    # Duplicate creation returns 409.
    r_dup = client.post("/api/v1/plugins/create", json={"id": "my_ema", "source": good_source})
    assert r_dup.status_code == 409

    # Unsafe creation returns 400 and does not write file.
    r_bad = client.post(
        "/api/v1/plugins/create",
        json={"id": "evil_plug", "source": "import os\nos.system('ls')\n"},
    )
    assert r_bad.status_code == 400
    assert not (tmp_path / "plugins" / "evil_plug.py").exists()

    # Path traversal returns 400.
    r_trav = client.post(
        "/api/v1/plugins/create",
        json={"id": "../evil.py", "source": good_source},
    )
    assert r_trav.status_code == 400

    # List plugins.
    r_list = client.get("/api/v1/plugins")
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 1

    # Run plugin and verify overlays endpoint.
    r_run = client.post("/api/v1/plugins/my_ema/run?ticker=SBER")
    assert r_run.status_code == 200
    assert r_run.json()["status"] == "OK"

    r_ov = client.get("/api/v1/plugins/overlays/sber")
    assert r_ov.status_code == 200
    assert r_ov.json()["count"] == 1
    assert r_ov.json()["overlays"][0]["label"] == "Custom Level"

    # Read and update source.
    r_src = client.get("/api/v1/plugins/my_ema/source")
    assert r_src.status_code == 200
    assert "Custom Level" in r_src.json()["source"]

    r_upd_bad = client.put("/api/v1/plugins/my_ema/source", json={"source": "exec('1+1')"})
    assert r_upd_bad.status_code == 400

    updated_src = good_source.replace("Custom Level", "Updated Level")
    r_upd_ok = client.put("/api/v1/plugins/my_ema/source", json={"source": updated_src})
    assert r_upd_ok.status_code == 200

    # Toggle off removes overlays.
    r_tog = client.post("/api/v1/plugins/my_ema/toggle", json={"enabled": False})
    assert r_tog.status_code == 200
    assert r_tog.json()["enabled"] is False
    r_ov_after = client.get("/api/v1/plugins/overlays/SBER")
    assert r_ov_after.json()["count"] == 0
