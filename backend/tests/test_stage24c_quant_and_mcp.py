"""Stage 24C tests: Iterative Quant Investigator & Local Read-Only MCP Server."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import QuantResearchRunRecord, RiskAuditEvent, prune_telemetry_tables


def _make_app(tmp_path: Path, *, session_token: str | None = None) -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=session_token,
    )
    return create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)


def test_quant_investigator_bounded_run_and_retention(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ai/quant/investigate",
            json={
                "goal": "Тест импульса SBER",
                "tickers": ["SBER"],
                "timeframes": ["1h"],
                "max_iterations": 2,
                "max_trials_per_iter": 4,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["execution_blocked"] is True
        assert body["verdict"] in ("SHADOW_CANDIDATE_FOUND", "WATCH_ONLY", "NO_ROBUST_EDGE")
        assert 1 <= len(body["iterations"]) <= 2
        assert body["pinnable_widget"]["renderer"] == "comparison_table"

        run_id = body["run_id"]
        listed = client.get("/api/v1/ai/quant/runs")
        assert listed.status_code == 200
        assert any(r["run_id"] == run_id for r in listed.json())

        fetched = client.get(f"/api/v1/ai/quant/runs/{run_id}")
        assert fetched.status_code == 200
        assert fetched.json()["run_id"] == run_id

        # Verify prune_telemetry_tables handles quant_research_runs retention
        sf = app.state.session_factory
        old_ts = datetime.now(UTC) - timedelta(days=120)
        with sf() as session:
            session.add(
                QuantResearchRunRecord(
                    id="qrun-old",
                    goal="Old run",
                    status="COMPLETED",
                    verdict="NO_ROBUST_EDGE",
                    iterations_count=1,
                    adopt_shadow_candidate_id=None,
                    payload_json=fetched.text,
                    created_at=old_ts,
                )
            )
            session.commit()
        pruned = prune_telemetry_tables(sf, quant_runs_days=90, quant_runs_max_rows=500)
        assert pruned["quant_research_runs_deleted"] == 1


def test_mcp_protocol_tools_readonly_and_auth(tmp_path: Path) -> None:
    secret_token = "super-secret-session-token-123"
    app = _make_app(tmp_path, session_token=secret_token)
    with TestClient(app) as client:
        # 1. Missing X-Session-Token MUST return 401
        assert client.get("/api/v1/mcp/info").status_code == 401
        assert (
            client.post(
                "/api/v1/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            ).status_code
            == 401
        )

        headers = {"X-Session-Token": secret_token}

        # 2. /info MUST NOT leak session token and exposes exactly 12 RO tools
        info_resp = client.get("/api/v1/mcp/info", headers=headers)
        assert info_resp.status_code == 200
        info = info_resp.json()
        assert secret_token not in info_resp.text
        assert info["read_only"] is True
        assert info["execution_blocked"] is True
        assert info["token_placeholder"] == "<TRADECURSOR_SESSION_TOKEN>"
        assert len(info["tools"]) == 12

        # 3. initialize + ping + tools/list
        init_res = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init_res.status_code == 200
        assert init_res.json()["result"]["serverInfo"]["name"] == "tradecursor-mcp-readonly"

        ping_res = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
        )
        assert ping_res.status_code == 200
        assert ping_res.json()["result"] == {}

        tools_res = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert tools_res.status_code == 200
        tools = tools_res.json()["result"]["tools"]
        assert len(tools) == 12

        # 4. Call safe read-only tools
        for idx, (tool_name, args) in enumerate(
            [
                ("get_market_status", {}),
                ("validate_screener_formula", {"expr": "rvol >= 1.5 AND change_pct > 0"}),
                ("get_portfolio_readonly", {}),
                ("get_trade_journal_summary", {"limit": 10}),
                ("get_news_radar", {"limit": 5}),
                ("run_readonly_backtest_summary", {}),
            ],
            start=10,
        ):
            call_res = client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                },
            )
            assert call_res.status_code == 200
            assert secret_token not in call_res.text
            assert call_res.json()["result"]["isError"] is False

        # 5. resources/list & resources/read
        res_list = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 30, "method": "resources/list"},
        )
        assert res_list.status_code == 200
        assert len(res_list.json()["result"]["resources"]) >= 4

        res_read = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 31,
                "method": "resources/read",
                "params": {"uri": "tradecursor://market/status"},
            },
        )
        assert res_read.status_code == 200
        assert "contents" in res_read.json()["result"]

        # 6. Mutating tool attempt MUST return -32601 AND write ai_to_money_blocked audit
        bad_call = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "place_order", "arguments": {"ticker": "SBER"}},
            },
        )
        assert bad_call.status_code == 200
        assert bad_call.json()["error"]["code"] == -32601
        with app.state.session_factory() as session:
            audits = (
                session.query(RiskAuditEvent)
                .filter(RiskAuditEvent.event_type == "ai_to_money_blocked")
                .all()
            )
            assert any("mcp_mutating_tool_blocked:place_order" in a.reason for a in audits)
