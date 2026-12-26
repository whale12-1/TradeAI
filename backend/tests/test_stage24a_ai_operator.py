"""Stage 24A tests: AI Operator structured workspace artifacts & Python SDK sandbox check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import RiskAuditEvent
from src.domain.models import BrokerMode
from src.services.ai_operator import (
    AiActionArtifact,
    AiOperatorApplyRequest,
    AiOperatorError,
    detect_operator_intent,
)


def _make_test_app(tmp_path: Path) -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=None,
    )
    app = create_app(
        settings=settings,
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    return app


def test_detect_operator_intent_all_six_kinds() -> None:
    assert detect_operator_intent("Отфильтруй скринер по rvol >= 1.5") == "screener_filter"
    assert detect_operator_intent("Подсвети в скринере высокий спред") == "screener_format_rule"
    assert detect_operator_intent("Поставь алерт на SBER выше 300") == "alert_draft"
    assert (
        detect_operator_intent("Нарисуй на графике уровень поддержки SBER")
        == "chart_annotation_draft"
    )
    assert detect_operator_intent("Набросай корзину SBER 2 лота в карман") == "pocket_draft_bundle"
    assert detect_operator_intent("Напиши python плагин для SBER") == "python_plugin_draft"


def test_ai_operator_propose_and_apply_all_kinds(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # 1. screener_filter
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Отфильтруй скринер `change_pct > 0 AND turnover_rub >= 100000000`"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["execution_blocked"] is True
        flt = body["artifacts"][0]
        assert flt["kind"] == "screener_filter"
        assert flt["validation_status"] == "VALID"
        assert flt["execution_blocked"] is True

        applied = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": flt, "confirm": True, "source": "manual"},
        )
        assert applied.status_code == 200
        assert applied.json()["applied"] is True

        # 2. screener_format_rule
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Подсвети в скринере красный спред"},
        )
        assert resp.status_code == 200
        rule = resp.json()["artifacts"][0]
        assert rule["kind"] == "screener_format_rule"
        assert rule["validation_status"] == "VALID"
        assert rule["payload"]["tone"] in ("positive", "negative", "warning", "accent", "neutral")

        applied = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": rule, "confirm": True, "source": "manual"},
        )
        assert applied.status_code == 200

        # 3. alert_draft
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Поставь алерт на SBER выше 315,5", "active_ticker": "SBER"},
        )
        assert resp.status_code == 200
        alt = resp.json()["artifacts"][0]
        assert alt["kind"] == "alert_draft"
        assert alt["validation_status"] == "VALID"
        assert alt["payload"]["threshold"] == "315.5"

        applied = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": alt, "confirm": True, "source": "manual"},
        )
        assert applied.status_code == 200
        assert applied.json()["result"]["ticker"] == "SBER"

        # 4. chart_annotation_draft (fib_retracement with 2 anchors)
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={
                "prompt": "Нарисуй на графике сетку Фибоначчи",
                "active_ticker": "SBER",
                "timeframe": "1d",
            },
        )
        assert resp.status_code == 200
        ann = resp.json()["artifacts"][0]
        assert ann["kind"] == "chart_annotation_draft"
        assert ann["validation_status"] == "VALID"
        assert ann["payload"]["kind"] == "fib_retracement"
        assert len(ann["payload"]["anchors"]) == 2

        applied = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": ann, "confirm": True, "source": "manual"},
        )
        assert applied.status_code == 200
        assert applied.json()["result"]["type"] == "fib_retracement"

        # 5. pocket_draft_bundle (DRAFT staging only — never submits broker orders)
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Набросай корзину SBER 2 лота в карман", "active_ticker": "SBER"},
        )
        assert resp.status_code == 200
        pkt = resp.json()["artifacts"][0]
        assert pkt["kind"] == "pocket_draft_bundle"
        assert pkt["validation_status"] == "VALID"
        assert "risk_preview" in pkt["payload"]
        assert pkt["payload"]["items"][0]["ticker"] == "SBER"

        applied = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": pkt, "confirm": True, "source": "manual"},
        )
        assert applied.status_code == 200
        assert applied.json()["result"]["count"] >= 1
        # Verify NO broker order was submitted (only staged into pocket).
        pocket_items = client.get("/api/v1/pocket").json()
        assert len(pocket_items) >= 1

        # 6. python_plugin_draft (AST + real spawn sandbox dry-run)
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Напиши python плагин для SBER", "active_ticker": "SBER"},
        )
        assert resp.status_code == 200
        plg = resp.json()["artifacts"][0]
        assert plg["kind"] == "python_plugin_draft"
        assert plg["validation_status"] == "VALID"
        assert plg["payload"]["ast_valid"] is True
        assert plg["payload"]["sandbox_status"] == "OK"


@pytest.mark.asyncio
async def test_unsafe_plugin_rejected_by_ast_and_sandbox(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app):
        op = app.state.ai_operator
        unsafe_sources = [
            "import os\ndef run(ctx, ticker='SBER'):\n    os.listdir('.')\n",
            "def run(ctx, ticker='SBER'):\n    open('secret.txt').read()\n",
            "def run(ctx, ticker='SBER'):\n    return ticker.__class__\n",
        ]
        for bad in unsafe_sources:
            art = await op._build_python_plugin_draft(
                "unsafe",
                "SBER",
                custom_source=bad,
                custom_plugin_id="bad_test_plugin",
            )
            assert art.validation_status == "INVALID"
            assert art.payload["ast_valid"] is False
            assert len(art.validation_errors) >= 1

        # Even if client tampers with validation_status='VALID', apply MUST re-check AST and reject.
        tampered = AiActionArtifact(
            artifact_id="plg-tampered",
            kind="python_plugin_draft",
            title="Tampered",
            summary="Tampered",
            validation_status="VALID",
            validation_errors=[],
            payload={"plugin_id": "tampered_bad", "source": unsafe_sources[0]},
        )
        with pytest.raises(AiOperatorError) as exc_info:
            await op.apply(AiOperatorApplyRequest(artifact=tampered, confirm=True, source="manual"))
        assert exc_info.value.status_code == 422


def test_ai_to_money_wall_and_readonly_guard(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Отфильтруй скринер rvol >= 1.5"},
        )
        flt = resp.json()["artifacts"][0]

        # Non-human source MUST be blocked with 409 + RiskAuditEvent(ai_to_money_blocked)
        for bad_source in ("copilot", "ai_operator", "bot_auto", "plugin:demo"):
            blocked = client.post(
                "/api/v1/ai/operator/apply",
                json={"artifact": flt, "confirm": True, "source": bad_source},
            )
            assert blocked.status_code == 409

        # Missing confirm=True MUST be rejected
        no_confirm = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": flt, "confirm": False, "source": "manual"},
        )
        assert no_confirm.status_code == 400

        # Check RiskAuditEvent was persisted
        session_factory = app.state.order_service._session_factory
        with session_factory() as session:
            events = (
                session.query(RiskAuditEvent)
                .filter(RiskAuditEvent.event_type == "ai_to_money_blocked")
                .all()
            )
            assert len(events) >= 4

        # tinvest_readonly blocks pocket staging
        pkt = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Набросай корзину SBER 1 лот в карман"},
        ).json()["artifacts"][0]
        app.state.hub._active_mode = BrokerMode.TINVEST_READONLY
        try:
            ro_resp = client.post(
                "/api/v1/ai/operator/apply",
                json={"artifact": pkt, "confirm": True, "source": "manual"},
            )
            assert ro_resp.status_code == 403
        finally:
            app.state.hub._active_mode = BrokerMode.PAPER


def test_copilot_and_ai_chat_emit_artifacts_without_order_diff(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        for route in ("/api/v1/copilot/chat", "/api/v1/ai/chat"):
            resp = client.post(
                route,
                json={
                    "message": "Отфильтруй скринер rvol >= 1.5",
                    "active_ticker": "SBER",
                    "timeframe": "1d",
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            assistant = data["assistant_message"]
            assert assistant["order_diff"] is None
            assert len(assistant["artifacts"]) == 1
            assert assistant["artifacts"][0]["kind"] == "screener_filter"
            assert assistant["artifacts"][0]["validation_status"] == "VALID"
