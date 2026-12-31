"""Stage 25A tests: SSE streaming, 3-tier context, skills, rules, feedback & plugin self-repair."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.domain.ai_widgets import sanitize_secondary_widgets
from src.services.trader_rules import MAX_TRADER_RULES_BYTES


def _make_app(tmp_path: Path) -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=None,
    )
    return create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


@pytest.mark.parametrize("slug", ["утро", "разбор-дня", "скринер", "квант", "тактика", "альфа"])
def test_builtin_slash_streams_read_only_playbook(tmp_path: Path, slug: str) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        response = client.post("/api/v1/ai/stream", json={"message": f"/{slug}"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = _parse_sse_events(response.text)
        event, done = events[-1]
        assert event == "done"
        assert done["status"] == "ok", done
        message = done["assistant_message"]
        assert message["active_skill"] == slug
        assert message["provider"] == "deterministic"
        assert message["order_diff"] is None
        assert "AI-to-Money" in message["content"]
        assert (
            "".join(data["delta"] for name, data in events if name == "message_chunk")
            == (message["content"])
        )


def test_builtin_playbook_history_supports_message_feedback(tmp_path: Path) -> None:
    with TestClient(_make_app(tmp_path)) as client:
        response = client.post("/api/v1/ai/stream", json={"message": "/утро"})
        _, done = _parse_sse_events(response.text)[-1]
        assert done["status"] == "ok", done
        message = done["assistant_message"]
        history = client.get("/api/v1/copilot/history").json()
        assert {row["role"] for row in history} == {"user", "assistant"}
        persisted = next(row for row in history if row["role"] == "assistant")
        for key in ("id", "content", "active_skill", "citations", "pinnable_widget", "order_diff"):
            assert persisted[key] == message[key]
        feedback = client.post(
            f"/api/v1/copilot/messages/{message['id']}/feedback",
            json={"rating": "bad", "corrected_answer": "Include the snapshot timestamp."},
        )
        assert feedback.status_code == 200, feedback.text
        assert feedback.json()["message_id"] == message["id"]
        assert feedback.json()["corrected_answer"] == "Include the snapshot timestamp."
        assert client.delete("/api/v1/copilot/history").is_success
        assert client.get("/api/v1/copilot/history").json() == []


def test_sse_stream_ordering_dynamic_skill_and_3tier_context(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ai/stream",
            json={
                "message": "Собери утренний брифинг перед сессией",
                "active_ticker": "SBER",
                "timeframe": "1d",
                "primary_widgets": [
                    {
                        "instance_id": "dom-1",
                        "widget_type": "dom_pro",
                        "title": "DOM Pro",
                        "ticker": "SBER",
                        "metrics": {"spread_bps": "2.1"},
                    }
                ],
                "secondary_widgets": [
                    {
                        "instance_id": "chart-1",
                        "widget_type": "chart",
                        "title": "График SBER",
                        "ticker": "SBER",
                        "ai_visible": True,
                    },
                    {
                        "instance_id": "port-hidden",
                        "widget_type": "portfolio",
                        "title": "Скрытый портфель",
                        "ai_visible": False,
                    },
                ],
                "global_data_enabled": True,
            },
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        events = _parse_sse_events(resp.text)
        names = [e[0] for e in events]
        assert "reasoning_step" in names
        assert "message_chunk" in names
        assert "citations" in names
        assert names[-1] == "done"

        first_chunk_idx = names.index("message_chunk")
        first_step_idx = names.index("reasoning_step")
        citations_idx = names.index("citations")
        done_idx = names.index("done")
        assert first_step_idx < first_chunk_idx < citations_idx < done_idx

        init_step = events[first_step_idx][1]
        assert init_step["details"]["primary"] == 1
        # ai_visible=False widget MUST be excluded before reaching Copilot context.
        assert init_step["details"]["secondary"] == 1
        assert init_step["details"]["global_data"] is True

        skill_steps = [
            data
            for name, data in events
            if name == "reasoning_step" and "Загружен навык /утро" in str(data.get("message"))
        ]
        assert len(skill_steps) == 1

        done_data = events[done_idx][1]
        assert done_data["status"] == "ok"
        assert done_data["active_skill"] == "утро"
        assert done_data["trace_id"]
        assert done_data["message_id"]

        history = client.get("/api/v1/copilot/history").json()
        assistant = [m for m in history if m["role"] == "assistant"][-1]
        assert assistant["active_skill"] == "утро"
        assert assistant["trace_id"] == done_data["trace_id"]
        assert len(assistant["reasoning_steps"]) >= 2


def test_secondary_widget_sanitizer_excludes_hidden_and_xss() -> None:
    sanitized = sanitize_secondary_widgets(
        [
            {"instance_id": "a", "widget_type": "chart", "title": "Chart", "ai_visible": True},
            {
                "instance_id": "b",
                "widget_type": "portfolio",
                "title": "Hidden",
                "ai_visible": False,
            },
            {"instance_id": "c", "widget_type": "chart", "title": "<script>alert(1)</script>"},
            {"instance_id": "a", "widget_type": "chart", "title": "Duplicate"},
        ]
    )
    assert [w.instance_id for w in sanitized] == ["a"]


def test_trader_rules_crud_security_config_roundtrip_and_coach_checklist(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        rules_md = (
            "# Мои правила\n"
            "- Риск на сделку не более 1%\n"
            "- Всегда ставить стоп-лосс до входа\n"
            "1. Не торговать за 10 минут до закрытия\n"
        )
        put_res = client.put("/api/v1/ai/rules", json={"content_markdown": rules_md})
        assert put_res.status_code == 200
        data = put_res.json()
        assert data["rules_count"] == 3
        assert data["checklist"][0] == "Риск на сделку не более 1%"

        # Reject secrets, XSS, and oversized payloads.
        assert (
            client.put("/api/v1/ai/rules", json={"content_markdown": "api_key=supersecret12345"})
        ).status_code == 422
        assert (
            client.put("/api/v1/ai/rules", json={"content_markdown": "<script>x()</script>"})
        ).status_code == 422
        assert (
            client.put(
                "/api/v1/ai/rules",
                json={"content_markdown": "x" * (MAX_TRADER_RULES_BYTES + 1)},
            )
        ).status_code == 422

        # Pre-Trade Coach exposes deterministic checklist from trader rules.
        coach_res = client.post(
            "/api/v1/ai/pre-trade-coach",
            json={
                "ticker": "SBER",
                "side": "buy",
                "quantity": "1",
                "entry_price": "280.00",
                "stop_price": "275.00",
                "take_profit": "295.00",
            },
        )
        assert coach_res.status_code == 200
        assert coach_res.json()["rule_checklist"] == data["checklist"]

        # ConfigBundleV1 round-trip.
        exported = client.get("/api/v1/config/export").json()
        assert exported["trader_rules"] == rules_md

        # Overwrite rules and restore from exported bundle atomically.
        client.put("/api/v1/ai/rules", json={"content_markdown": "- Временное правило"})
        dry = client.post(
            "/api/v1/config/import",
            json={"mode": "merge", "dry_run": True, "bundle": exported},
        )
        assert dry.status_code == 200
        assert dry.json()["changed"]["trader_rules"]["update"] == 1

        applied = client.post(
            "/api/v1/config/import",
            json={"mode": "merge", "dry_run": False, "bundle": exported},
        )
        assert applied.status_code == 200
        restored = client.get("/api/v1/ai/rules").json()
        assert restored["content_markdown"] == rules_md


def test_structured_feedback_persists_and_mirrors_lora(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        chat_res = client.post(
            "/api/v1/ai/chat",
            json={"message": "Статус @risk", "active_ticker": "SBER", "timeframe": "1d"},
        )
        assert chat_res.status_code == 200
        msg = chat_res.json()["assistant_message"]
        fb_res = client.post(
            "/api/v1/ai/feedback",
            json={
                "trace_id": msg["trace_id"],
                "message_id": msg["id"],
                "vote": "thumbs_down",
                "tags": ["Неточные данные", "Слишком длинно"],
                "comment": "Нужен акцент на лимите дневного убытка.",
                "corrected_answer": "Короткий ответ по лимиту.",
            },
        )
        assert fb_res.status_code == 200
        fb = fb_res.json()
        assert fb["vote"] == "thumbs_down"
        assert fb["tags"] == ["Неточные данные", "Слишком длинно"]

        listed = client.get("/api/v1/ai/feedback").json()
        assert len(listed) == 1
        assert listed[0]["trace_id"] == msg["trace_id"]

        # Mirrored into legacy LoRA CopilotFeedback table.
        legacy = app.state.journal_service.get_feedback(msg["id"])
        assert legacy is not None
        assert legacy.rating == "bad"
        assert legacy.corrected_answer == "Короткий ответ по лимиту."


@pytest.mark.asyncio
async def test_python_plugin_self_repair_succeeds_in_spawn_sandbox(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        op = app.state.ai_operator
        broken_initial = (
            "from src.plugins.sdk import PluginContext, PluginMeta\n"
            'META = PluginMeta(id="rep_test", name="Broken", version="1.0.0")\n'
            "def run(ctx: PluginContext, ticker: str = 'SBER') -> None:\n"
            "    ctx.add_overlay(label='x', price='1', ticker=ticker\n"  # syntax error
        )
        repaired_source: str = op._generate_plugin_source("rep_test", "Repaired", "SBER")
        calls: list[int] = []
        steps: list[dict[str, Any]] = []

        async def _fake_repair(_src: str, err: str, attempt: int) -> str:
            calls.append(attempt)
            assert err
            return repaired_source

        artifact = await op._build_python_plugin_draft(
            "Напиши python плагин для SBER",
            "SBER",
            custom_source=broken_initial,
            custom_plugin_id="rep_test",
            auto_repair=True,
            max_repair_attempts=3,
            on_step=steps.append,
            repair_fn=_fake_repair,
        )
        assert artifact.validation_status == "VALID"
        assert artifact.payload["ast_valid"] is True
        assert artifact.payload["sandbox_status"] == "OK"
        assert artifact.payload["repair_attempts"] == 1
        assert artifact.payload["total_attempts"] == 2
        assert calls == [1]
        assert any(s["event_type"] == "WARNING" for s in steps)
        assert any(s["event_type"] == "SUCCESS" for s in steps)
    finally:
        app.state.plugin_manager.shutdown()
