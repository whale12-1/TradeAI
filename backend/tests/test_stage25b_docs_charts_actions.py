"""Stage 25B tests: Document/PDF vault, BM25 RAG, chart_spec/note_card widgets & actions."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.domain.ai_widgets import AiWidgetSpecV1
from src.services.research_docs import MAX_DOC_BYTES


def _make_app(tmp_path: Path) -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=None,
    )
    return create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)


def test_research_docs_upload_bm25_search_and_security_guards(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        # Reject disallowed extensions and path traversal.
        bad_ext = client.post(
            "/api/v1/ai/documents/upload",
            files={"file": ("malware.exe", b"MZ1234", "application/octet-stream")},
        )
        assert bad_ext.status_code == 422

        bad_html = client.post(
            "/api/v1/ai/documents/upload",
            files={"file": ("page.html", b"<script>alert(1)</script>", "text/html")},
        )
        assert bad_html.status_code == 422

        bad_path = client.post(
            "/api/v1/ai/documents/upload",
            files={"file": ("../../etc/passwd.txt", b"secret", "text/plain")},
        )
        assert bad_path.status_code == 422

        # Upload valid Markdown & CSV research documents.
        md_content = (
            "# Отчёт SBER за 2026 год\n"
            "Чистая прибыль Сбербанка выросла, дивиденды прогнозируются стабильными.\n"
            "Коэффициент ROE выше целевого ориентира."
        ).encode()
        up_md = client.post(
            "/api/v1/ai/documents/upload",
            files={"file": ("sber_report.md", md_content, "text/markdown")},
        )
        assert up_md.status_code == 201
        doc_md = up_md.json()
        assert doc_md["extension"] == ".md"
        assert doc_md["chunk_count"] >= 1

        csv_content = b"ticker;ytm_pct\nSU26254RMFS1;14.25\nSU26238RMFS4;13.80\n"
        up_csv = client.post(
            "/api/v1/ai/documents/upload",
            files={"file": ("bonds.csv", csv_content, "text/csv")},
        )
        assert up_csv.status_code == 201

        # Minimal valid PDF upload (uses fallback or pdfplumber cleanly).
        pdf_bytes = (
            b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
            b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
            b"4 0 obj << /Length 44 >> stream\nBT (Gazprom dividend review) Tj ET\n"
            b"endstream endobj\n%%EOF\n"
        )
        up_pdf = client.post(
            "/api/v1/ai/documents/upload",
            files={"file": ("gazp_note.pdf", pdf_bytes, "application/pdf")},
        )
        assert up_pdf.status_code == 201

        # Reject oversized file (>25 MiB) directly via service to avoid huge HTTP body.
        with pytest.raises(ValueError, match="25"):
            app.state.research_docs_service.upload_document("huge.txt", b"a" * (MAX_DOC_BYTES + 1))

        # BM25 page-cited search returns exact Decimal string scores.
        search_res = client.post(
            "/api/v1/ai/documents/search",
            json={"query": "дивиденды Сбербанка ROE", "doc_ids": [doc_md["doc_id"]], "limit": 3},
        )
        assert search_res.status_code == 200
        hits = search_res.json()
        assert len(hits) >= 1
        assert hits[0]["doc_id"] == doc_md["doc_id"]
        assert hits[0]["page"] == 1
        assert isinstance(hits[0]["score"], str)
        assert Decimal(hits[0]["score"]) > 0

        # Copilot chat with attached document_ids emits document citation.
        chat_res = client.post(
            "/api/v1/ai/chat",
            json={
                "message": "Что в отчёте про дивиденды и ROE?",
                "active_ticker": "SBER",
                "timeframe": "1d",
                "document_ids": [doc_md["doc_id"]],
            },
        )
        assert chat_res.status_code == 200
        cits = chat_res.json()["assistant_message"]["citations"]
        doc_cits = [c for c in cits if c.get("citation_kind") == "document"]
        assert len(doc_cits) >= 1
        assert doc_cits[0]["doc_id"] == doc_md["doc_id"]
        assert doc_cits[0]["page"] == 1

        # Detail & delete cleanup.
        detail = client.get(f"/api/v1/ai/documents/{doc_md['doc_id']}")
        assert detail.status_code == 200
        assert len(detail.json()["chunks"]) >= 1
        del_res = client.delete(f"/api/v1/ai/documents/{doc_md['doc_id']}")
        assert del_res.status_code == 204
        assert client.get(f"/api/v1/ai/documents/{doc_md['doc_id']}").status_code == 404


def test_ai_widget_v2_chart_spec_and_note_card_validation_and_roundtrip(tmp_path: Path) -> None:
    # Raw float in chart_spec MUST be rejected.
    with pytest.raises(ValidationError):
        AiWidgetSpecV1(
            widget_id="aiw-bad-chart",
            title="Bad Chart",
            renderer="chart_spec",
            updated_at_utc="2026-12-26T10:00:00Z",
            payload={
                "chart_type": "line",
                "x_label": "Дата",
                "y_label": "Цена",
                "series": [
                    {
                        "name": "SBER",
                        "tone": "accent",
                        "points": [{"x": "D1", "y": 280.5}],
                    }
                ],
            },
        )

    # Raw script/HTML in note_card MUST be rejected.
    with pytest.raises(ValidationError):
        AiWidgetSpecV1(
            widget_id="aiw-bad-note",
            title="Bad Note",
            renderer="note_card",
            updated_at_utc="2026-12-26T10:00:00Z",
            payload={"markdown_body": "<script>alert(1)</script>", "tags": []},
        )

    app = _make_app(tmp_path)
    with TestClient(app) as client:
        chart_spec = {
            "widget_id": "aiw-chart-sber",
            "title": "Кривая SBER",
            "renderer": "chart_spec",
            "updated_at_utc": "2026-12-26T10:00:00Z",
            "source_citations": [],
            "payload": {
                "chart_type": "line",
                "x_label": "День",
                "y_label": "₽",
                "series": [
                    {
                        "name": "Close",
                        "tone": "accent",
                        "points": [
                            {"x": "Пн", "y": "280.10"},
                            {"x": "Вт", "y": "282.45"},
                            {"x": "Ср", "y": "281.00"},
                        ],
                    }
                ],
            },
        }
        note_spec = {
            "widget_id": "aiw-note-1",
            "title": "План недели",
            "renderer": "note_card",
            "updated_at_utc": "2026-12-26T10:00:00Z",
            "source_citations": [],
            "payload": {
                "markdown_body": "# Фокус\n- Следить за объёмом SBER",
                "tags": ["sber", "plan"],
            },
        }
        assert client.post("/api/v1/ai/widgets", json=chart_spec).status_code == 201
        assert client.post("/api/v1/ai/widgets", json=note_spec).status_code == 201

        exported = client.get("/api/v1/config/export").json()
        ids = {w["widget_id"] for w in exported["ai_widgets"]}
        assert "aiw-chart-sber" in ids
        assert "aiw-note-1" in ids


def test_workspace_action_artifact_allowlist_and_ai_to_money_wall(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        prop = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Открой виджет скринер", "active_ticker": "SBER"},
        )
        assert prop.status_code == 200
        artifacts = prop.json()["artifacts"]
        assert artifacts[0]["kind"] == "workspace_action"
        assert artifacts[0]["validation_status"] == "VALID"
        assert artifacts[0]["payload"]["widget_type"] == "screener"

        # Non-human source blocked with 409 AI-to-Money wall.
        blocked = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": artifacts[0], "confirm": True, "source": "bot_auto"},
        )
        assert blocked.status_code == 409

        # Valid manual apply returns action descriptor.
        ok = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": artifacts[0], "confirm": True, "source": "manual"},
        )
        assert ok.status_code == 200
        assert ok.json()["applied"] is True
        assert ok.json()["result"]["widget_type"] == "screener"

        # Disallowed widget_type rejected at apply.
        bad_art = dict(artifacts[0])
        bad_art["payload"] = {"action": "open_widget", "widget_type": "shell_exec"}
        bad = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": bad_art, "confirm": True, "source": "manual"},
        )
        assert bad.status_code == 422

        # pin_note_widget persists a real note_card ai_widget.
        note_prop = client.post(
            "/api/v1/ai/operator/propose",
            json={"prompt": "Закрепи заметку по SBER: пробой 285", "active_ticker": "SBER"},
        )
        assert note_prop.status_code == 200
        note_art = note_prop.json()["artifacts"][0]
        assert note_art["payload"]["action"] == "pin_note_widget"
        note_apply = client.post(
            "/api/v1/ai/operator/apply",
            json={"artifact": note_art, "confirm": True, "source": "manual"},
        )
        assert note_apply.status_code == 200
        spec = note_apply.json()["result"]["widget_spec"]
        assert spec["renderer"] == "note_card"
        assert client.get(f"/api/v1/ai/widgets/{spec['widget_id']}").status_code == 200
