"""Stage 24B tests: AI widgets, citations, attached context, playbooks, ConfigBundleV1."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.domain.ai_widgets import AiWidgetSpecV1, AttachedWidgetContext, sanitize_attached_widgets


def _make_app(tmp_path: Path) -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=None,
    )
    return create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)


def test_ai_widget_schema_rejects_floats_html_and_secrets() -> None:
    # Reject raw float inside payload
    with pytest.raises(ValidationError):
        AiWidgetSpecV1(
            widget_id="bad-float",
            title="Float widget",
            renderer="kpi_grid",
            updated_at_utc="2026-12-26T10:00:00Z",
            payload={"items": [{"label": "Price", "value": 123.45}]},
        )

    # Reject HTML/script markup
    with pytest.raises(ValidationError):
        AiWidgetSpecV1(
            widget_id="bad-html",
            title="HTML widget",
            renderer="brief_card",
            updated_at_utc="2026-12-26T10:00:00Z",
            payload={
                "headline": "<script>alert(1)</script>",
                "bullets": ["safe"],
            },
        )

    # Reject forbidden secret keys recursively
    with pytest.raises(ValidationError):
        AiWidgetSpecV1(
            widget_id="bad-secret",
            title="Secret widget",
            renderer="kpi_grid",
            updated_at_utc="2026-12-26T10:00:00Z",
            payload={"items": [{"label": "x", "api_key": "nope"}]},
        )

    # Sanitize attached widgets drops invalid/secret items cleanly
    clean = sanitize_attached_widgets(
        [
            {
                "instance_id": "dom-1",
                "widget_type": "dom_pro",
                "title": "DOM Pro",
                "ticker": "sber",
                "metrics": {"spread_bps": "3.2"},
            },
            {
                "instance_id": "bad-1",
                "widget_type": "dom_pro",
                "title": "Bad",
                "metrics": {"api_token": "leak"},
            },
        ]
    )
    assert len(clean) == 1
    assert isinstance(clean[0], AttachedWidgetContext)
    assert clean[0].ticker == "SBER"


def test_ai_widget_crud_and_refresh(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        spec = {
            "widget_id": "aiw-test-1",
            "title": "Сводка дня",
            "renderer": "brief_card",
            "subtitle": "Read-only",
            "updated_at_utc": "2026-12-26T10:00:00Z",
            "source_citations": [
                {
                    "id": "cit-1",
                    "label": "Портфель",
                    "widget_type": "portfolio",
                }
            ],
            "payload": {
                "headline": "Заголовок",
                "bullets": ["Пункт 1"],
                "tags": ["paper"],
                "status_tone": "positive",
            },
            "refresh_descriptor": {"kind": "daily_brief"},
        }
        created = client.post("/api/v1/ai/widgets", json=spec)
        assert created.status_code == 201
        wid = created.json()["widget_id"]

        listed = client.get("/api/v1/ai/widgets")
        assert listed.status_code == 200
        assert any(w["widget_id"] == wid for w in listed.json())

        fetched = client.get(f"/api/v1/ai/widgets/{wid}")
        assert fetched.status_code == 200
        assert fetched.json()["title"] == "Сводка дня"

        patched = client.patch(f"/api/v1/ai/widgets/{wid}", json={"title": "Обновлённый заголовок"})
        assert patched.status_code == 200
        assert patched.json()["title"] == "Обновлённый заголовок"

        refreshed = client.post(f"/api/v1/ai/widgets/{wid}/refresh")
        assert refreshed.status_code == 200
        assert refreshed.json()["renderer"] == "brief_card"

        deleted = client.delete(f"/api/v1/ai/widgets/{wid}")
        assert deleted.status_code == 204
        assert client.get(f"/api/v1/ai/widgets/{wid}").status_code == 404


def test_playbooks_builtins_custom_crud_and_run(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        pbs = client.get("/api/v1/ai/playbooks").json()
        slugs = {p["slug"] for p in pbs}
        assert {"утро", "разбор-дня", "скринер", "квант"}.issubset(slugs)

        # Run all 4 built-in playbooks deterministically offline
        for slug in ("утро", "разбор-дня", "скринер", "квант"):
            res = client.post(
                f"/api/v1/ai/playbooks/{slug}/run",
                json={"active_ticker": "SBER", "timeframe": "1d"},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["execution_blocked"] is True
            assert body["slug"] == slug
            assert len(body["citations"]) >= 1
            assert body["pinnable_widget"] is not None

        # Cannot delete built-in playbook
        del_builtin = client.delete("/api/v1/ai/playbooks/утро")
        assert del_builtin.status_code == 400

        # Custom playbook CRUD
        custom = client.post(
            "/api/v1/ai/playbooks",
            json={
                "slug": "мой-фильтр",
                "title": "Мой фильтр",
                "description": "Тест",
                "prompt_template": "Отфильтруй скринер rvol >= 1.5",
                "tools": ["screener"],
            },
        )
        assert custom.status_code == 201

        run_custom = client.post(
            "/api/v1/ai/playbooks/мой-фильтр/run",
            json={"active_ticker": "SBER", "timeframe": "1d"},
        )
        assert run_custom.status_code == 200
        assert len(run_custom.json()["artifacts"]) == 1

        assert client.delete("/api/v1/ai/playbooks/мой-фильтр").status_code == 204


def test_copilot_citations_and_config_bundle_roundtrip(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        # Chat with attached widget context
        chat_res = client.post(
            "/api/v1/copilot/chat",
            json={
                "message": "Покажи @portfolio и разбери @SBER",
                "active_ticker": "SBER",
                "timeframe": "1d",
                "attached_widgets": [
                    {
                        "instance_id": "dom-pro-1",
                        "widget_type": "dom_pro",
                        "title": "DOM Pro",
                        "ticker": "SBER",
                        "metrics": {"spread_bps": "2.1"},
                    }
                ],
            },
        )
        assert chat_res.status_code == 200
        asst = chat_res.json()["assistant_message"]
        assert len(asst["citations"]) >= 1
        assert asst["pinnable_widget"] is not None

        # Pin widget then round-trip through ConfigBundleV1
        pin_res = client.post("/api/v1/ai/widgets", json=asst["pinnable_widget"])
        assert pin_res.status_code == 201
        wid = pin_res.json()["widget_id"]

        exported = client.get("/api/v1/config/export")
        assert exported.status_code == 200
        bundle = exported.json()
        assert any(w["widget_id"] == wid for w in bundle["ai_widgets"])
        assert len(bundle["ai_playbooks"]) >= 4

        # Backwards compatibility: old bundle without ai_widgets / ai_playbooks
        legacy_bundle = {k: v for k, v in bundle.items() if k not in ("ai_widgets", "ai_playbooks")}
        dry = client.post(
            "/api/v1/config/import",
            json={"mode": "merge", "dry_run": True, "bundle": legacy_bundle},
        )
        assert dry.status_code == 200
        assert dry.json()["dry_run"] is True
