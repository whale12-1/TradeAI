"""Unit and API tests for Stage 4 AI Trade Journal, Copilot Feedback, and LoRA Dataset."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai.dataset import (
    CATEGORY_COPILOT_FEEDBACK,
    CATEGORY_JOURNAL_REVIEW,
    CATEGORY_ORDER_DIFF_CHAIN,
    LoRADatasetBuilder,
    scrub_sensitive_text,
)
from src.api.routers.journal_dataset import create_journal_dataset_router
from src.core.config import Settings
from src.db import journal_models  # noqa: F401
from src.db.sqlite import (
    BrokerProfile,
    CopilotMessage,
    OrderDiffRecord,
    PaperAccount,
    PaperTrade,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.services.journal import (
    CopilotFeedbackRequest,
    CopilotMessageNotFoundError,
    JournalEntryUpsertRequest,
    JournalService,
    TradeNotFoundError,
)


class _FakeMlDiagnostics:
    def __init__(self, *, in_noise: bool = False, regime: str = "calm_trend_up") -> None:
        self._in_noise = in_noise
        self._regime = regime

    def get_ticker_regime(self, ticker: str) -> Any:
        labels = {
            "calm_trend_up": "Спокойный рост",
            "calm_trend_down": "Нисходящий тренд",
            "choppy_range": "Нервный боковик / пила",
            "high_vol_stress": "Высокая волатильность / стресс",
        }
        return SimpleNamespace(
            ticker=ticker,
            regime=self._regime,
            label_ru=labels.get(self._regime, self._regime),
        )

    def analyze_stop_noise(
        self,
        ticker: str,
        stop_loss: Decimal,
        *,
        entry_price: Decimal | None = None,
        side: Literal["buy", "sell"] = "buy",
    ) -> Any:
        del ticker, stop_loss, entry_price, side
        return SimpleNamespace(
            in_noise_zone=self._in_noise,
            noise_hit_prob_pct=72.5 if self._in_noise else 18.0,
            stop_distance_atr=0.6 if self._in_noise else 2.2,
        )


class _FakeModelHub:
    def __init__(self, target: Any | None) -> None:
        self._target = target

    def get_inference_target(self) -> Any | None:
        return self._target


def _make_env(tmp_path: Path) -> tuple[Settings, Any]:
    settings = Settings(data_dir=tmp_path / "data")
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    return settings, session_factory


def _seed_sample_data(session_factory: Any) -> dict[str, Any]:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    with session_factory() as session:
        session.add(
            PaperAccount(
                id="paper-default",
                name="Paper RUB",
                currency="RUB",
                cash_rub=Decimal("900000.00"),
                initial_cash_rub=Decimal("1000000.00"),
                commission_rate_pct=Decimal("0.05"),
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            BrokerProfile(
                mode="tinvest_sandbox",
                label="Sandbox",
                account_id="2009876543",
                token_ref="tradecursor/tinvest_sandbox",
                is_active=False,
                updated_at=now,
            )
        )
        diff_ok = OrderDiffRecord(
            id="diff-exec-1",
            broker_mode="paper",
            source="copilot",
            ticker="SBER",
            side="buy",
            order_type="LIMIT",
            limit_price=Decimal("285.00"),
            lots=10,
            quantity=100,
            lot_size=10,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("276.00"),
            take_profit=Decimal("305.00"),
            risk_pct=Decimal("0.90"),
            risk_rub=Decimal("900.00"),
            status="APPROVED_EXECUTED",
            verdict="OK",
            before_after_json=json.dumps(
                {
                    "before": {"cash_rub": "1000000.00"},
                    "after": {"cash_rub": "971485.75"},
                    "metrics": {"risk_reward_ratio": "2.22"},
                },
                ensure_ascii=False,
            ),
            checks_json="[]",
            execution_json=None,
            reason=None,
            created_at=now,
            updated_at=now,
            executed_at=now,
        )
        diff_draft = OrderDiffRecord(
            id="diff-draft-only",
            broker_mode="paper",
            source="manual",
            ticker="LKOH",
            side="buy",
            order_type="MARKET",
            limit_price=None,
            lots=1,
            quantity=1,
            lot_size=1,
            entry_price=Decimal("7100.00"),
            stop_loss=None,
            take_profit=None,
            risk_pct=None,
            risk_rub=None,
            status="DRAFT",
            verdict="WARN",
            before_after_json=json.dumps({"before": {}, "after": {}, "metrics": {}}),
            checks_json="[]",
            execution_json=None,
            reason=None,
            created_at=now,
            updated_at=now,
            executed_at=None,
        )
        session.add_all([diff_ok, diff_draft])
        session.flush()

        trade_good = PaperTrade(
            account_id="paper-default",
            ticker="SBER",
            side="buy",
            quantity=100,
            price=Decimal("285.00"),
            commission_rub=Decimal("14.25"),
            executed_at=now,
        )
        trade_bad = PaperTrade(
            account_id="paper-default",
            ticker="GAZP",
            side="buy",
            quantity=50,
            price=Decimal("130.00"),
            commission_rub=Decimal("3.25"),
            executed_at=now,
        )
        session.add_all([trade_good, trade_bad])

        msg_user_1 = CopilotMessage(
            id="msg-u-1",
            role="user",
            content=(
                "Проверь @SBER и подготовь лимитку по 285. "
                "Мой токен t.secretToken123 и ключ sk-proj-abc123 "
                "из C:\\Users\\Lenovo\\secret.txt"
            ),
            created_at=now,
        )
        msg_asst_1 = CopilotMessage(
            id="msg-a-1",
            role="assistant",
            content=(
                "Подготовлен черновик DRAFT по SBER. Заголовок Bearer xyz "
                "и счёт 2009876543 не должны попасть в датасет."
            ),
            order_diff_id="diff-exec-1",
            tool_trace_json=json.dumps([{"tool": "propose_order_diff", "status": "ok"}]),
            created_at=now,
        )
        msg_user_2 = CopilotMessage(
            id="msg-u-2",
            role="user",
            content="Оцени риск по GAZP",
            created_at=now,
        )
        msg_asst_2 = CopilotMessage(
            id="msg-a-2",
            role="assistant",
            content="Неудачный ответ с ошибкой и путём /home/alice/secrets.env",
            created_at=now,
        )
        msg_asst_3 = CopilotMessage(
            id="msg-a-3",
            role="assistant",
            content="Плохой ответ без исправления — должен быть пропущен.",
            created_at=now,
        )
        session.add_all([msg_user_1, msg_asst_1, msg_user_2, msg_asst_2, msg_asst_3])
        session.commit()
        return {
            "trade_good_id": trade_good.id,
            "trade_bad_id": trade_bad.id,
            "msg_asst_1": msg_asst_1.id,
            "msg_asst_2": msg_asst_2.id,
            "msg_asst_3": msg_asst_3.id,
        }


@pytest.mark.asyncio
async def test_journal_upsert_and_deterministic_ai_review(tmp_path: Path) -> None:
    _settings, sf = _make_env(tmp_path)
    ids = _seed_sample_data(sf)
    service = JournalService(
        sf, ml_service=_FakeMlDiagnostics(in_noise=False, regime="calm_trend_up")
    )

    # Upsert good trade with disciplined tags.
    updated = service.upsert_entry(
        ids["trade_good_id"],
        JournalEntryUpsertRequest(
            tags=["по плану", "пробой", "По Плану", "   "],
            note="Вход от уровня с лимитной заявкой.",
        ),
    )
    assert updated.tags == ["по плану", "пробой"]
    assert updated.note == "Вход от уровня с лимитной заявкой."
    assert updated.stop_loss == Decimal("276.00")
    assert updated.risk_reward_ratio == Decimal("2.22")

    # Emotional trade without stop-loss.
    service.upsert_entry(
        ids["trade_bad_id"],
        JournalEntryUpsertRequest(
            tags=["FOMO", "усреднение"],
            note="Зашёл на импульсе без стопа.",
        ),
    )

    good_review = await service.generate_ai_review(ids["trade_good_id"])
    bad_review = await service.generate_ai_review(ids["trade_bad_id"])

    assert good_review.provider == "deterministic"
    assert 0 <= good_review.discipline_score <= 100
    assert good_review.ai_review_markdown.strip() != ""
    assert "ИИР" in good_review.ai_review_markdown

    assert 0 <= bad_review.discipline_score <= 100
    assert bad_review.discipline_score < good_review.discipline_score
    assert "Наличие стоп-лосса" in bad_review.ai_review_markdown

    # Persisted on GET list.
    items = service.list_entries()
    by_id = {item.trade_id: item for item in items}
    assert by_id[ids["trade_good_id"]].discipline_score == good_review.discipline_score
    assert by_id[ids["trade_bad_id"]].discipline_score == bad_review.discipline_score

    with pytest.raises(TradeNotFoundError):
        service.upsert_entry(99999, JournalEntryUpsertRequest(tags=["тест"]))


@pytest.mark.asyncio
async def test_journal_ai_review_uses_active_llm_when_available(tmp_path: Path) -> None:
    _settings, sf = _make_env(tmp_path)
    ids = _seed_sample_data(sf)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "### LLM Разбор\nДисциплина соблюдена. Не является ИИР."
                        }
                    }
                ]
            },
        )

    hub = _FakeModelHub(
        SimpleNamespace(
            provider="local_gguf",
            base_url="http://127.0.0.1:9999/v1",
            model="qwen3-8b",
            api_key=None,
        )
    )
    service = JournalService(
        sf,
        model_hub=hub,
        ml_service=_FakeMlDiagnostics(),
        llm_transport=httpx.MockTransport(handler),
    )
    review = await service.generate_ai_review(ids["trade_good_id"])
    assert review.provider == "local_gguf"
    assert "LLM Разбор" in review.ai_review_markdown
    assert 0 <= review.discipline_score <= 100


def test_copilot_feedback_upsert(tmp_path: Path) -> None:
    _settings, sf = _make_env(tmp_path)
    ids = _seed_sample_data(sf)
    service = JournalService(sf)

    fb1 = service.upsert_feedback(
        ids["msg_asst_1"],
        CopilotFeedbackRequest(rating="good", note="Точно и по делу"),
    )
    assert fb1.rating == "good"
    assert fb1.corrected_answer is None

    # Upsert same message_id updates instead of creating duplicate.
    fb2 = service.upsert_feedback(
        ids["msg_asst_1"],
        CopilotFeedbackRequest(
            rating="bad",
            corrected_answer="Исправленный ответ без секретов.",
            note="Уточнение формулировки",
        ),
    )
    assert fb2.id == fb1.id
    assert fb2.rating == "bad"
    assert fb2.corrected_answer == "Исправленный ответ без секретов."

    with pytest.raises(CopilotMessageNotFoundError):
        service.upsert_feedback("missing-msg", CopilotFeedbackRequest(rating="good"))


def test_scrubber_redacts_tokens_bearer_paths_and_ids() -> None:
    raw = (
        "token=t.secretToken123 key=sk-proj-abc123 auth='Bearer xyz' "
        "path=C:\\Users\\Lenovo\\secret.txt unix=/home/alice/.env "
        "uuid=123e4567-e89b-12d3-a456-426614174000 account_id=2009876543"
    )
    cleaned = scrub_sensitive_text(raw, extra_account_ids=["2009876543"])
    assert "t.secretToken123" not in cleaned
    assert "sk-proj-abc123" not in cleaned
    assert "Bearer xyz" not in cleaned
    assert "C:\\Users\\Lenovo\\secret.txt" not in cleaned
    assert "/home/alice/.env" not in cleaned
    assert "123e4567-e89b-12d3-a456-426614174000" not in cleaned
    assert "2009876543" not in cleaned


@pytest.mark.asyncio
async def test_dataset_builder_all_sources_scrubber_and_export(tmp_path: Path) -> None:
    settings, sf = _make_env(tmp_path)
    ids = _seed_sample_data(sf)
    journal_service = JournalService(sf, ml_service=_FakeMlDiagnostics())

    # 1) Feedback sources: one good, one bad WITH correction, one bad WITHOUT correction (skipped).
    journal_service.upsert_feedback(ids["msg_asst_1"], CopilotFeedbackRequest(rating="good"))
    journal_service.upsert_feedback(
        ids["msg_asst_2"],
        CopilotFeedbackRequest(
            rating="bad",
            corrected_answer=(
                "Оценка риска по GAZP без ИИР. Токен t.secretToken123 и "
                "путь C:\\Users\\Lenovo\\secret.txt скрыты."
            ),
        ),
    )
    journal_service.upsert_feedback(ids["msg_asst_3"], CopilotFeedbackRequest(rating="bad"))

    # 3) Completed AI trade review (note contains a Windows path that gets JSON-escaped!).
    journal_service.upsert_entry(
        ids["trade_good_id"],
        JournalEntryUpsertRequest(
            tags=["по плану"],
            note="Лог: C:\\Users\\Lenovo\\secret.txt ключ sk-proj-abc123",
        ),
    )
    await journal_service.generate_ai_review(ids["trade_good_id"])

    builder = LoRADatasetBuilder(sf, settings)
    stats = builder.get_stats()
    assert stats.by_category[CATEGORY_COPILOT_FEEDBACK] == 2
    assert stats.by_category[CATEGORY_ORDER_DIFF_CHAIN] == 1  # only APPROVED_EXECUTED
    assert stats.by_category[CATEGORY_JOURNAL_REVIEW] == 1
    assert stats.total == 4

    preview = builder.preview(limit=10)
    preview_blob = preview.model_dump_json()
    for secret in (
        "t.secretToken123",
        "sk-proj-abc123",
        "Bearer xyz",
        "C:\\Users\\Lenovo\\secret.txt",
        "/home/alice/secrets.env",
        "2009876543",
    ):
        assert secret not in preview_blob

    exported = builder.export()
    assert re.fullmatch(r"tradecursor_lora_\d{8}_\d{6}\.jsonl", exported.filename)
    out_path = Path(exported.path)
    assert out_path.exists()
    assert exported.sample_count == 4
    assert exported.size_bytes == out_path.stat().st_size > 0
    assert exported.by_category == stats.by_category

    raw_jsonl = out_path.read_text(encoding="utf-8")
    for secret in (
        "t.secretToken123",
        "sk-proj-abc123",
        "Bearer xyz",
        "C:\\Users\\Lenovo\\secret.txt",
        "C:\\\\Users\\\\Lenovo\\\\secret.txt",
        "/home/alice/secrets.env",
        "2009876543",
    ):
        assert secret not in raw_jsonl

    parsed_lines = [json.loads(line) for line in raw_jsonl.splitlines() if line.strip()]
    assert len(parsed_lines) == 4
    for record in parsed_lines:
        assert "messages" in record and isinstance(record["messages"], list)
        assert "tools" in record and isinstance(record["tools"], list)
        assert "meta" in record and isinstance(record["meta"], dict)

    # Check tool-calling golden chain structure.
    tool_samples = [r for r in parsed_lines if r["meta"]["category"] == CATEGORY_ORDER_DIFF_CHAIN]
    assert len(tool_samples) == 1
    roles = [m["role"] for m in tool_samples[0]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assert tool_samples[0]["messages"][2]["tool_calls"][0]["function"]["name"] == (
        "propose_order_diff"
    )
    tool_args = json.loads(tool_samples[0]["messages"][2]["tool_calls"][0]["function"]["arguments"])
    assert tool_args["side"] == "buy"
    assert tool_args["order_type"] == "LIMIT"


def test_router_endpoints_end_to_end(tmp_path: Path) -> None:
    settings, sf = _make_env(tmp_path)
    ids = _seed_sample_data(sf)
    journal_service = JournalService(sf, ml_service=_FakeMlDiagnostics())
    dataset_builder = LoRADatasetBuilder(sf, settings)

    app = FastAPI()
    app.include_router(create_journal_dataset_router(journal_service, dataset_builder))
    client = TestClient(app)

    res = client.get("/api/v1/journal")
    assert res.status_code == 200
    assert len(res.json()) == 2

    put_res = client.put(
        f"/api/v1/journal/{ids['trade_good_id']}",
        json={"tags": ["по плану", "откат"], "note": "Чистый вход"},
    )
    assert put_res.status_code == 200
    assert put_res.json()["tags"] == ["по плану", "откат"]

    rev_res = client.post(f"/api/v1/journal/{ids['trade_good_id']}/ai-review")
    assert rev_res.status_code == 200
    assert 0 <= rev_res.json()["discipline_score"] <= 100

    fb_res = client.post(
        f"/api/v1/copilot/messages/{ids['msg_asst_1']}/feedback",
        json={"rating": "good"},
    )
    assert fb_res.status_code == 200
    assert fb_res.json()["rating"] == "good"

    stats_res = client.get("/api/v1/dataset/stats")
    assert stats_res.status_code == 200
    assert stats_res.json()["total"] == 3

    prev_res = client.get("/api/v1/dataset/preview?limit=2")
    assert prev_res.status_code == 200
    assert len(prev_res.json()["samples"]) == 2

    exp_res = client.post("/api/v1/dataset/export")
    assert exp_res.status_code == 200
    assert Path(exp_res.json()["path"]).exists()

    # 404 handling.
    assert client.put("/api/v1/journal/99999", json={"tags": []}).status_code == 404
    assert client.post("/api/v1/journal/99999/ai-review").status_code == 404
    assert (
        client.post(
            "/api/v1/copilot/messages/missing/feedback", json={"rating": "good"}
        ).status_code
        == 404
    )
