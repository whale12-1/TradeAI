"""LoRA dataset builder (ChatML / Unsloth JSONL) with mandatory PII & secret scrubbing."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.ai.tools import OPENAI_TOOL_SCHEMAS
from src.core.config import Settings
from src.db.journal_models import CopilotFeedback, JournalEntry
from src.db.sqlite import BrokerProfile, CopilotMessage, OrderDiffRecord, PaperAccount, PaperTrade

CATEGORY_COPILOT_FEEDBACK = "copilot_feedback"
CATEGORY_ORDER_DIFF_CHAIN = "order_diff_tool_chain"
CATEGORY_JOURNAL_REVIEW = "journal_review"

_COPILOT_SYSTEM_PROMPT_RU = (
    "Ты — TradeCursor Copilot, аналитический AI-ассистент терминала MOEX. "
    "Никаких индивидуальных инвестиционных рекомендаций (ИИР). "
    "Для подготовки сделки используй только инструмент propose_order_diff, "
    "создающий черновик DRAFT для ручного подтверждения пользователем."
)
_JOURNAL_SYSTEM_PROMPT_RU = (
    "Ты — аналитический AI-рецензент торгового журнала MOEX (TradeCursor). "
    "Оценивай дисциплину процесса, стоп-лосс, R/R, риск-лимиты и поведенческие теги "
    "строго в образовательном и аналитическом ключе без ИИР."
)

# Strict PII / secret patterns (intentionally stricter than log redaction).
_TINVEST_TOKEN_RE = re.compile(r"\bt\.[A-Za-z0-9_\-\.]+")
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]+")
_BEARER_RE = re.compile(r"\bBearer\s+\S+", re.IGNORECASE)
_SESSION_TOKEN_RE = re.compile(
    r"(X-Session-Token['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9._\-]+",
    re.IGNORECASE,
)
_API_KEY_KV_RE = re.compile(
    r"(api[_-]?key['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9._\-]+",
    re.IGNORECASE,
)
_URL_TOKEN_PARAM_RE = re.compile(r"(token=)[^&\s]+", re.IGNORECASE)
_ACCOUNT_ID_KV_RE = re.compile(
    r"(account[_-]?id['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9_\-]+",
    re.IGNORECASE,
)
_ACCOUNT_LABEL_NUM_RE = re.compile(
    r"((?:сч[её]т|account|брокера)\s*(?:№|#|:)?\s*)\d{6,}",
    re.IGNORECASE,
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_LONG_ACCOUNT_DIGITS_RE = re.compile(r"\b\d{10,16}\b")
_WIN_USER_PATH_RE = re.compile(
    r"[A-Za-z]:\\{1,2}Users\\{1,2}[^\\/\s\"'`,;)]+(?:\\{1,2}[^\s\"'`,;)]*)*",
    re.IGNORECASE,
)
_WIN_USER_PATH_SLASH_RE = re.compile(
    r"[A-Za-z]:/Users/[^\\/\s\"'`,;)]+(?:/[^\s\"'`,;)]*)*",
    re.IGNORECASE,
)
_POSIX_USER_PATH_RE = re.compile(r"/(?:Users|home)/[^\s\"'`,;)]+")


def scrub_sensitive_text(
    text: str,
    *,
    extra_account_ids: Iterable[str] = (),
) -> str:
    """Redact API tokens, bearer headers, account IDs, UUIDs, and local user paths."""
    result = text
    result = _TINVEST_TOKEN_RE.sub("[REDACTED_TOKEN]", result)
    result = _SK_TOKEN_RE.sub("[REDACTED_API_KEY]", result)
    result = _BEARER_RE.sub("Bearer [REDACTED]", result)
    result = _SESSION_TOKEN_RE.sub(r"\1[REDACTED]", result)
    result = _API_KEY_KV_RE.sub(r"\1[REDACTED]", result)
    result = _URL_TOKEN_PARAM_RE.sub(r"\1[REDACTED]", result)
    result = _WIN_USER_PATH_RE.sub("[REDACTED_PATH]", result)
    result = _WIN_USER_PATH_SLASH_RE.sub("[REDACTED_PATH]", result)
    result = _POSIX_USER_PATH_RE.sub("[REDACTED_PATH]", result)
    result = _ACCOUNT_ID_KV_RE.sub(r"\1[REDACTED_ACCOUNT_ID]", result)
    result = _ACCOUNT_LABEL_NUM_RE.sub(r"\1[REDACTED_ACCOUNT_ID]", result)
    result = _UUID_RE.sub("[REDACTED_ID]", result)
    result = _LONG_ACCOUNT_DIGITS_RE.sub("[REDACTED_ACCOUNT_ID]", result)

    for acct_id in sorted(
        {a.strip() for a in extra_account_ids if a and len(a.strip()) >= 4}, key=len, reverse=True
    ):
        result = result.replace(acct_id, "[REDACTED_ACCOUNT_ID]")
    return result


def scrub_value(value: Any, *, extra_account_ids: Iterable[str] = ()) -> Any:
    """Recursively scrub all strings inside nested JSON-serializable structures."""
    acct_tuple = tuple(extra_account_ids)
    if isinstance(value, str):
        return scrub_sensitive_text(value, extra_account_ids=acct_tuple)
    if isinstance(value, list):
        return [scrub_value(item, extra_account_ids=acct_tuple) for item in value]
    if isinstance(value, dict):
        return {str(k): scrub_value(v, extra_account_ids=acct_tuple) for k, v in value.items()}
    return value


class ChatMLSample(BaseModel):
    """Single ChatML / Unsloth JSONL training record."""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class DatasetStats(BaseModel):
    """Aggregated counts of available training samples by source category."""

    total: int
    by_category: dict[str, int]


class DatasetPreviewResponse(BaseModel):
    """Sanitized preview payload returned by GET /api/v1/dataset/preview."""

    total: int
    limit: int
    by_category: dict[str, int]
    samples: list[ChatMLSample]


class DatasetExportResponse(BaseModel):
    """Metadata returned by POST /api/v1/dataset/export."""

    path: str
    filename: str
    size_bytes: int
    sample_count: int
    by_category: dict[str, int]


def _propose_order_diff_schema() -> list[dict[str, Any]]:
    matched = [
        schema
        for schema in OPENAI_TOOL_SCHEMAS
        if (schema.get("function") or {}).get("name") == "propose_order_diff"
    ]
    return matched if matched else list(OPENAI_TOOL_SCHEMAS)


def _find_preceding_user_message(
    ordered_messages: list[CopilotMessage],
    target_id: str,
) -> CopilotMessage | None:
    prev_user: CopilotMessage | None = None
    for msg in ordered_messages:
        if msg.id == target_id:
            return prev_user
        if msg.role == "user":
            prev_user = msg
    return None


def _build_copilot_feedback_samples(
    session: Session,
    ordered_messages: list[CopilotMessage],
) -> list[ChatMLSample]:
    feedback_rows = (
        session.execute(select(CopilotFeedback).order_by(CopilotFeedback.updated_at.desc()))
        .scalars()
        .all()
    )
    msg_by_id = {m.id: m for m in ordered_messages}
    samples: list[ChatMLSample] = []

    for fb in feedback_rows:
        msg = msg_by_id.get(fb.message_id)
        if msg is None:
            continue
        if fb.rating == "good":
            assistant_content = msg.content.strip()
            corrected = False
        elif fb.rating == "bad" and fb.corrected_answer and fb.corrected_answer.strip():
            assistant_content = fb.corrected_answer.strip()
            corrected = True
        else:
            continue

        if not assistant_content:
            continue

        user_msg = _find_preceding_user_message(ordered_messages, msg.id)
        user_content = (
            user_msg.content.strip()
            if user_msg is not None and user_msg.content.strip()
            else "Проанализируй текущую рыночную ситуацию и риски в терминале."
        )

        tools_used: list[dict[str, Any]] = []
        if msg.tool_trace_json:
            try:
                raw_trace = json.loads(msg.tool_trace_json)
                if isinstance(raw_trace, list):
                    tool_names = {
                        str(item.get("tool"))
                        for item in raw_trace
                        if isinstance(item, dict) and item.get("tool")
                    }
                    tools_used = [
                        schema
                        for schema in OPENAI_TOOL_SCHEMAS
                        if (schema.get("function") or {}).get("name") in tool_names
                    ]
            except (ValueError, TypeError):
                tools_used = []

        samples.append(
            ChatMLSample(
                messages=[
                    {"role": "system", "content": _COPILOT_SYSTEM_PROMPT_RU},
                    {"role": "user", "content": user_content},
                    {"role": "assistant", "content": assistant_content},
                ],
                tools=tools_used,
                meta={
                    "category": CATEGORY_COPILOT_FEEDBACK,
                    "source_id": msg.id,
                    "rating": fb.rating,
                    "corrected": corrected,
                },
            )
        )
    return samples


def _build_order_diff_chain_samples(
    session: Session,
    ordered_messages: list[CopilotMessage],
) -> list[ChatMLSample]:
    diffs = (
        session.execute(
            select(OrderDiffRecord)
            .where(OrderDiffRecord.status == "APPROVED_EXECUTED")
            .order_by(OrderDiffRecord.executed_at.desc(), OrderDiffRecord.created_at.desc())
        )
        .scalars()
        .all()
    )
    msg_by_diff: dict[str, CopilotMessage] = {}
    for msg in ordered_messages:
        if msg.order_diff_id and msg.order_diff_id not in msg_by_diff:
            msg_by_diff[msg.order_diff_id] = msg

    tool_schema = _propose_order_diff_schema()
    samples: list[ChatMLSample] = []

    for diff in diffs:
        linked_msg = msg_by_diff.get(diff.id)
        user_msg = (
            _find_preceding_user_message(ordered_messages, linked_msg.id)
            if linked_msg is not None
            else None
        )
        side_ru = "покупки" if diff.side.upper() == "BUY" else "продажи"
        order_type = (diff.order_type or "MARKET").upper()
        if user_msg is not None and user_msg.content.strip():
            user_prompt = user_msg.content.strip()
        else:
            stop_part = (
                f" со стопом {format(diff.stop_loss, 'f')}" if diff.stop_loss is not None else ""
            )
            limit_part = (
                f" лимиткой по {format(diff.limit_price, 'f')}"
                if order_type == "LIMIT" and diff.limit_price is not None
                else ""
            )
            user_prompt = (
                f"Подготовь черновик Order Diff для {side_ru} "
                f"{diff.lots} лот. {diff.ticker}{limit_part}{stop_part}."
            )

        tool_args: dict[str, Any] = {
            "ticker": diff.ticker.upper(),
            "side": diff.side.lower(),
            "lots": diff.lots,
            "order_type": order_type,
        }
        if diff.limit_price is not None:
            tool_args["limit_price"] = format(diff.limit_price, "f")
        if diff.stop_loss is not None:
            tool_args["stop_loss"] = format(diff.stop_loss, "f")
        if diff.take_profit is not None:
            tool_args["take_profit"] = format(diff.take_profit, "f")

        call_id = f"call_{diff.id}"
        tool_result_summary: dict[str, Any] = {
            "status": "DRAFT",
            "verdict": diff.verdict,
            "ticker": diff.ticker.upper(),
            "side": diff.side.lower(),
            "order_type": order_type,
            "lots": diff.lots,
            "quantity": diff.quantity,
            "entry_price": format(diff.entry_price, "f"),
            "stop_loss": format(diff.stop_loss, "f") if diff.stop_loss is not None else None,
            "take_profit": format(diff.take_profit, "f") if diff.take_profit is not None else None,
            "risk_pct": format(diff.risk_pct, "f") if diff.risk_pct is not None else None,
        }

        if linked_msg is not None and linked_msg.content.strip():
            final_reply = linked_msg.content.strip()
        else:
            final_reply = (
                f"Подготовлен черновик Order Diff ({diff.verdict}) для {diff.ticker.upper()}: "
                f"{side_ru} {diff.lots} лот. ({diff.quantity} шт.), тип {order_type}. "
                "Исполнение заявки возможно только после ручного подтверждения "
                "кнопкой «Подтвердить и исполнить»."
            )

        samples.append(
            ChatMLSample(
                messages=[
                    {"role": "system", "content": _COPILOT_SYSTEM_PROMPT_RU},
                    {"role": "user", "content": user_prompt},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": "propose_order_diff",
                                    "arguments": json.dumps(tool_args, ensure_ascii=False),
                                },
                            }
                        ],
                    },
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": "propose_order_diff",
                        "content": json.dumps(tool_result_summary, ensure_ascii=False),
                    },
                    {"role": "assistant", "content": final_reply},
                ],
                tools=tool_schema,
                meta={
                    "category": CATEGORY_ORDER_DIFF_CHAIN,
                    "source_id": diff.id,
                    "ticker": diff.ticker.upper(),
                    "order_type": order_type,
                },
            )
        )
    return samples


def _build_journal_review_samples(session: Session) -> list[ChatMLSample]:
    entries = (
        session.execute(
            select(JournalEntry)
            .where(JournalEntry.ai_review_markdown.is_not(None))
            .order_by(JournalEntry.updated_at.desc())
        )
        .scalars()
        .all()
    )
    samples: list[ChatMLSample] = []
    for entry in entries:
        review = (entry.ai_review_markdown or "").strip()
        if not review:
            continue
        trade = session.get(PaperTrade, entry.trade_id)
        if trade is None:
            continue
        try:
            tags = json.loads(entry.tags_json) if entry.tags_json else []
        except (ValueError, TypeError):
            tags = []

        trade_payload: dict[str, Any] = {
            "ticker": trade.ticker.upper(),
            "side": trade.side.lower(),
            "quantity": trade.quantity,
            "price_rub": format(trade.price, "f"),
            "commission_rub": format(trade.commission_rub, "f"),
            "tags": tags if isinstance(tags, list) else [],
            "note": entry.note,
            "discipline_score": entry.discipline_score,
        }
        user_prompt = (
            "Выполни образовательный аналитический разбор сделки по дисциплине "
            "и риск-менеджменту (без ИИР):\n"
            f"```json\n{json.dumps(trade_payload, ensure_ascii=False, indent=2)}\n```"
        )
        samples.append(
            ChatMLSample(
                messages=[
                    {"role": "system", "content": _JOURNAL_SYSTEM_PROMPT_RU},
                    {"role": "user", "content": user_prompt},
                    {"role": "assistant", "content": review},
                ],
                tools=[],
                meta={
                    "category": CATEGORY_JOURNAL_REVIEW,
                    "source_id": f"trade_{entry.trade_id}",
                    "ticker": trade.ticker.upper(),
                    "discipline_score": entry.discipline_score,
                },
            )
        )
    return samples


def _collect_known_account_ids(session: Session) -> list[str]:
    ids: list[str] = []
    for row in session.execute(select(BrokerProfile.account_id)).scalars().all():
        if row and row.strip():
            ids.append(row.strip())
    for row in session.execute(select(PaperAccount.id)).scalars().all():
        if row and row.strip() and row.strip() != "paper-default":
            ids.append(row.strip())
    return ids


class LoRADatasetBuilder:
    """Assembles sanitized ChatML / Unsloth JSONL training datasets from SQLite."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings

    @property
    def datasets_dir(self) -> Path:
        base_dir = getattr(self._settings, "resolved_data_dir", None)
        if base_dir is None:
            base_dir = self._settings.data_dir
        return Path(base_dir) / "datasets"

    def _build_all_samples(self) -> tuple[list[ChatMLSample], dict[str, int]]:
        with self._session_factory() as session:
            ordered_messages = (
                session.execute(
                    select(CopilotMessage).order_by(
                        CopilotMessage.created_at.asc(),
                        CopilotMessage.id.asc(),
                    )
                )
                .scalars()
                .all()
            )
            extra_accounts = _collect_known_account_ids(session)

            fb_samples = _build_copilot_feedback_samples(session, list(ordered_messages))
            diff_samples = _build_order_diff_chain_samples(session, list(ordered_messages))
            journal_samples = _build_journal_review_samples(session)

        raw_samples = [*fb_samples, *diff_samples, *journal_samples]
        sanitized: list[ChatMLSample] = []
        for sample in raw_samples:
            clean_dict = scrub_value(sample.model_dump(), extra_account_ids=extra_accounts)
            sanitized.append(ChatMLSample.model_validate(clean_dict))

        by_category = {
            CATEGORY_COPILOT_FEEDBACK: len(fb_samples),
            CATEGORY_ORDER_DIFF_CHAIN: len(diff_samples),
            CATEGORY_JOURNAL_REVIEW: len(journal_samples),
        }
        return sanitized, by_category

    def get_stats(self) -> DatasetStats:
        """Return sample counts per source category and total."""
        samples, by_category = self._build_all_samples()
        return DatasetStats(total=len(samples), by_category=by_category)

    def preview(self, *, limit: int = 10) -> DatasetPreviewResponse:
        """Return up to ``limit`` sanitized ChatML training samples."""
        clamped = min(max(limit, 1), 100)
        samples, by_category = self._build_all_samples()
        return DatasetPreviewResponse(
            total=len(samples),
            limit=clamped,
            by_category=by_category,
            samples=samples[:clamped],
        )

    def export(self) -> DatasetExportResponse:
        """Write sanitized ChatML JSONL file to ``data/datasets/`` and return file metadata."""
        samples, by_category = self._build_all_samples()
        out_dir = self.datasets_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        filename = f"tradecursor_lora_{stamp}.jsonl"
        out_path = out_dir / filename

        lines = [json.dumps(sample.model_dump(), ensure_ascii=False) for sample in samples]
        payload = ("\n".join(lines) + "\n") if lines else ""
        out_path.write_text(payload, encoding="utf-8")
        size_bytes = out_path.stat().st_size

        return DatasetExportResponse(
            path=str(out_path),
            filename=filename,
            size_bytes=size_bytes,
            sample_count=len(samples),
            by_category=by_category,
        )
