"""Stage 25C tests: dual-era MCP 2026-07-28 compliance, security headers & stdio bridge."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import RiskAuditEvent
from src.mcp.stdio_bridge import run_stdio_bridge


def _make_app(tmp_path: Path, token: str = "tok-stage25c-secret") -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=token,
    )
    return create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)


def test_mcp_modern_2026_07_28_discover_headers_origin_and_errors(tmp_path: Path) -> None:
    token = "tok-stage25c-secret"
    app = _make_app(tmp_path, token=token)
    with TestClient(app) as client:
        headers = {"X-Session-Token": token}

        # 1. DNS rebinding Origin rejection (403) vs loopback Origin allowed
        evil_origin = client.post(
            "/api/v1/mcp",
            headers={**headers, "Origin": "https://evil.example"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert evil_origin.status_code == 403

        good_origin = client.post(
            "/api/v1/mcp",
            headers={**headers, "Origin": "http://127.0.0.1:1420"},
            json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
        )
        assert good_origin.status_code == 200

        # 2. server/discover returns modern versions, capabilities, instructions & cache _meta
        disc = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 3, "method": "server/discover"},
        )
        assert disc.status_code == 200
        dres = disc.json()["result"]
        assert dres["protocolVersions"] == ["2026-07-28", "2025-11-25"]
        assert dres["serverInfo"]["name"] == "TradeCursor"
        assert dres["resultType"] == "complete"
        assert dres["_meta"]["cacheScope"] == "private"
        assert "prompts" in dres["capabilities"]

        # 3. UnsupportedProtocolVersion -> -32022 with data.supported
        bad_ver = client.post(
            "/api/v1/mcp",
            headers={**headers, "MCP-Protocol-Version": "1999-01-01"},
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
        )
        assert bad_ver.status_code == 200
        assert bad_ver.json()["error"]["code"] == -32022
        assert "2026-07-28" in bad_ver.json()["error"]["data"]["supported"]

        # 4. HeaderMismatch -> -32020
        mismatch = client.post(
            "/api/v1/mcp",
            headers={**headers, "Mcp-Method": "resources/list"},
            json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
        )
        assert mismatch.status_code == 200
        assert mismatch.json()["error"]["code"] == -32020

        # 5. Deterministic alphabetical 13 RO tools with full ToolAnnotations
        tools_res = client.post(
            "/api/v1/mcp",
            headers={**headers, "MCP-Protocol-Version": "2026-07-28"},
            json={"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
        )
        assert tools_res.status_code == 200
        tools_payload = tools_res.json()["result"]
        assert tools_payload["resultType"] == "complete"
        tools = tools_payload["tools"]
        assert len(tools) == 13
        names = [t["name"] for t in tools]
        assert names == sorted(names)
        assert "search_research_documents" in names
        for t in tools:
            ann = t["annotations"]
            assert ann["readOnlyHint"] is True
            assert ann["destructiveHint"] is False
            assert ann["idempotentHint"] is True
            assert ann["openWorldHint"] is False

        # 6. Recoverable execution error returns isError=True (not protocol error)
        bad_tf = client.post(
            "/api/v1/mcp",
            headers={**headers, "MCP-Protocol-Version": "2026-07-28"},
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "get_candles",
                    "arguments": {"ticker": "SBER", "timeframe": "99h"},
                },
            },
        )
        assert bad_tf.status_code == 200
        assert bad_tf.json()["result"]["isError"] is True
        assert "error" in bad_tf.json()["result"]["structuredContent"]

        # 7. Mutating tool name -> -32601 + ai_to_money_blocked audit
        blocked = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "place_order", "arguments": {"ticker": "SBER"}},
            },
        )
        assert blocked.status_code == 200
        assert blocked.json()["error"]["code"] == -32601
        with app.state.session_factory() as session:
            events = session.query(RiskAuditEvent).all()
            assert any(e.event_type == "ai_to_money_blocked" for e in events)

        # 8. prompts/list + prompts/get
        p_list = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 9, "method": "prompts/list"},
        )
        assert p_list.status_code == 200
        prompts = p_list.json()["result"]["prompts"]
        assert any(p["name"] == "утро" for p in prompts)

        p_get = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "prompts/get",
                "params": {"name": "утро", "arguments": {"ticker": "SBER"}},
            },
        )
        assert p_get.status_code == 200
        assert "SBER" in p_get.json()["result"]["messages"][0]["content"]["text"]

        # 9. resources/templates/list + trader rules + research doc tool
        tpl_res = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 11, "method": "resources/templates/list"},
        )
        assert tpl_res.status_code == 200
        tpls = tpl_res.json()["result"]["resourceTemplates"]
        assert any("candles" in t["uriTemplate"] for t in tpls)
        assert any("rules/trader" in t["uriTemplate"] for t in tpls)

        client.put(
            "/api/v1/ai/rules",
            headers=headers,
            json={"content_markdown": "- Стоп обязателен"},
        )
        rules_res = client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 12,
                "method": "resources/read",
                "params": {"uri": "tradecursor://rules/trader"},
            },
        )
        assert rules_res.status_code == 200
        assert "Стоп обязателен" in rules_res.json()["result"]["contents"][0]["text"]

        app.state.research_docs_service.upload_document(
            "macro.md",
            b"Key rate outlook and OFZ duration strategy.",
        )
        doc_call = client.post(
            "/api/v1/mcp",
            headers={**headers, "MCP-Protocol-Version": "2026-07-28"},
            json={
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "search_research_documents",
                    "arguments": {"query": "OFZ duration"},
                },
            },
        )
        assert doc_call.status_code == 200
        assert doc_call.json()["result"]["structuredContent"]["count"] == 1


def test_stdio_bridge_roundtrip_clean_json_stdout(tmp_path: Path) -> None:
    token = "tok-bridge-test"
    app = _make_app(tmp_path, token=token)

    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    with TestClient(app) as client:

        def _handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("X-Session-Token") == token
            r = client.post(
                request.url.path,
                headers={"X-Session-Token": token, "Content-Type": "application/json"},
                content=request.content,
            )
            return httpx.Response(r.status_code, content=r.content, headers=r.headers)

        rc = run_stdio_bridge(
            stdin,
            stdout,
            stderr,
            base_url="http://127.0.0.1:8765",
            session_token=token,
            transport=httpx.MockTransport(_handler),
        )
    assert rc == 0
    assert stderr.getvalue() == ""
    lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    # Notification returned 202 -> zero stdout line for notification.
    assert len(lines) == 2
    parsed = [json.loads(ln) for ln in lines]
    assert parsed[0]["id"] == 1
    assert parsed[0]["result"]["serverInfo"]["name"] == "TradeCursor"
    assert parsed[1]["id"] == 2
    assert len(parsed[1]["result"]["tools"]) == 13
