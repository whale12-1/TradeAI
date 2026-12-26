"""Stage 25A personal trader rules (`.traderules`) and structured AI feedback services."""

from __future__ import annotations

import json
import logging
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.db.journal_models import CopilotFeedback
from src.db.sqlite import (
    AiStructuredFeedbackRecord,
    CopilotMessage,
    TraderRulesRecord,
    utc_now,
)

logger = logging.getLogger(__name__)

MAX_TRADER_RULES_BYTES = 16 * 1024
MAX_CHECKLIST_ITEMS = 12
MAX_FEEDBACK_TAGS = 8

_XSS_PATTERN = re.compile(
    r"<\s*/?\s*(?:script|iframe|object|embed|style|link|meta)\b|javascript\s*:",
    re.IGNORECASE,
)
_SECRET_ASSIGN_PATTERN = re.compile(
    r"\b(?:api[_-]?key|secret|password|token|private[_-]?key)\s*[:=]\s*['\"]?([^\s'\"]{4,})",
    re.IGNORECASE,
)
_PRIVATE_KEY_HEADER_PATTERN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_BULLET_LINE_PATTERN = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)\s*$")
_MD_STRIP_PATTERN = re.compile(r"[*_`~]+")


def validate_trader_rules_markdown(content: str) -> str:
    """Validate `.traderules` Markdown for size, XSS markup, and embedded secret patterns."""
    if not isinstance(content, str):
        raise ValueError("Правила трейдера должны быть строкой Markdown.")
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    encoded_len = len(normalized.encode("utf-8"))
    if encoded_len > MAX_TRADER_RULES_BYTES:
        raise ValueError(
            f"Размер правил ({encoded_len} Б) превышает лимит {MAX_TRADER_RULES_BYTES} Б (16 КиБ)."
        )
    if _XSS_PATTERN.search(normalized):
        raise ValueError("HTML-теги script/iframe и javascript: запрещены в правилах трейдера.")
    if _PRIVATE_KEY_HEADER_PATTERN.search(normalized):
        raise ValueError("Обнаружен закрытый ключ — хранение секретов в правилах запрещено.")
    if _SECRET_ASSIGN_PATTERN.search(normalized):
        raise ValueError(
            "Обнаружено похожее на секрет значение (api_key/token/password/secret). "
            "Храните ключи только в DPAPI/keyring."
        )
    if redact_secrets(normalized) != normalized:
        raise ValueError("Обнаружен токен или секрет — сохранение в правилах заблокировано.")
    return normalized


def extract_rules_checklist(markdown: str) -> list[str]:
    """Extract up to 12 concise rule bullets for deterministic Pre-Trade Coach checklist."""
    items: list[str] = []
    for raw_line in (markdown or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _BULLET_LINE_PATTERN.match(raw_line)
        if not match:
            continue
        cleaned = _MD_STRIP_PATTERN.sub("", match.group(1)).strip()
        if not cleaned:
            continue
        items.append(cleaned[:160])
        if len(items) >= MAX_CHECKLIST_ITEMS:
            break
    return items


class TraderRulesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_markdown: str = Field(default="")

    @field_validator("content_markdown")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        return validate_trader_rules_markdown(value)


class TraderRulesView(BaseModel):
    content_markdown: str
    updated_at: str | None = None
    byte_length: int
    max_bytes: int = MAX_TRADER_RULES_BYTES
    rules_count: int
    checklist: list[str] = Field(default_factory=list)


class TraderRulesService:
    """Persists the singleton user-authored `.traderules` Markdown document in SQLite."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def _to_view(self, content: str, updated_at: str | None) -> TraderRulesView:
        checklist = extract_rules_checklist(content)
        return TraderRulesView(
            content_markdown=content,
            updated_at=updated_at,
            byte_length=len(content.encode("utf-8")),
            max_bytes=MAX_TRADER_RULES_BYTES,
            rules_count=len(checklist),
            checklist=checklist,
        )

    def get_rules(self) -> TraderRulesView:
        with self._session_factory() as session:
            row = session.get(TraderRulesRecord, 1)
            if row is None:
                return self._to_view("", None)
            return self._to_view(row.content_markdown, row.updated_at.isoformat())

    def update_rules(self, content_markdown: str) -> TraderRulesView:
        validated = validate_trader_rules_markdown(content_markdown)
        now = utc_now()
        with self._session_factory() as session:
            row = session.get(TraderRulesRecord, 1)
            if row is None:
                row = TraderRulesRecord(id=1, content_markdown=validated, updated_at=now)
                session.add(row)
            else:
                row.content_markdown = validated
                row.updated_at = now
            session.commit()
            return self._to_view(validated, now.isoformat())


class AiStructuredFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: str = Field(min_length=1, max_length=64)
    vote: Literal["thumbs_up", "thumbs_down"]
    tags: list[str] = Field(default_factory=list, max_length=MAX_FEEDBACK_TAGS)
    comment: str = Field(default="", max_length=1000)
    message_id: str | None = Field(default=None, max_length=64)
    corrected_answer: str | None = Field(default=None, max_length=4000)

    @field_validator("trace_id")
    @classmethod
    def _clean_trace_id(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("trace_id обязателен.")
        return clean[:64]

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in value[:MAX_FEEDBACK_TAGS]:
            tag = redact_secrets(str(raw).strip())[:40]
            if tag and tag not in seen:
                seen.add(tag)
                out.append(tag)
        return out


class AiStructuredFeedbackView(BaseModel):
    id: int
    trace_id: str
    message_id: str | None = None
    vote: Literal["thumbs_up", "thumbs_down"]
    tags: list[str] = Field(default_factory=list)
    comment: str = ""
    created_at: str
    updated_at: str


class AiFeedbackService:
    """Stores structured trace feedback in SQLite and mirrors into LoRA CopilotFeedback."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def _to_view(self, row: AiStructuredFeedbackRecord) -> AiStructuredFeedbackView:
        tags: list[str] = []
        try:
            raw = json.loads(row.tags_json) if row.tags_json else []
            if isinstance(raw, list):
                tags = [str(x) for x in raw]
        except Exception:  # noqa: BLE001
            tags = []
        vote: Literal["thumbs_up", "thumbs_down"] = (
            "thumbs_down" if row.vote == "thumbs_down" else "thumbs_up"
        )
        return AiStructuredFeedbackView(
            id=row.id,
            trace_id=row.trace_id,
            message_id=row.message_id,
            vote=vote,
            tags=tags,
            comment=row.comment,
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
        )

    def upsert_feedback(self, req: AiStructuredFeedbackRequest) -> AiStructuredFeedbackView:
        clean_comment = redact_secrets(req.comment.strip())[:1000]
        clean_correction = (
            redact_secrets(req.corrected_answer.strip())[:4000]
            if req.corrected_answer and req.corrected_answer.strip()
            else None
        )
        tags_json = json.dumps(req.tags, ensure_ascii=False)
        now = utc_now()
        with self._session_factory() as session:
            row = session.execute(
                select(AiStructuredFeedbackRecord).where(
                    AiStructuredFeedbackRecord.trace_id == req.trace_id
                )
            ).scalar_one_or_none()
            if row is None:
                row = AiStructuredFeedbackRecord(
                    trace_id=req.trace_id,
                    message_id=req.message_id,
                    vote=req.vote,
                    tags_json=tags_json,
                    comment=clean_comment,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                if req.message_id:
                    row.message_id = req.message_id
                row.vote = req.vote
                row.tags_json = tags_json
                row.comment = clean_comment
                row.updated_at = now

            target_msg_id = req.message_id or row.message_id
            if target_msg_id and session.get(CopilotMessage, target_msg_id) is not None:
                legacy_rating = "good" if req.vote == "thumbs_up" else "bad"
                note_parts = []
                if req.tags:
                    note_parts.append("Теги: " + ", ".join(req.tags))
                if clean_comment:
                    note_parts.append(clean_comment)
                legacy_note = " · ".join(note_parts) or None
                legacy_row = session.execute(
                    select(CopilotFeedback).where(CopilotFeedback.message_id == target_msg_id)
                ).scalar_one_or_none()
                if legacy_row is None:
                    session.add(
                        CopilotFeedback(
                            message_id=target_msg_id,
                            rating=legacy_rating,
                            corrected_answer=clean_correction,
                            note=legacy_note,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                else:
                    legacy_row.rating = legacy_rating
                    legacy_row.corrected_answer = clean_correction or legacy_row.corrected_answer
                    legacy_row.note = legacy_note
                    legacy_row.updated_at = now

            session.commit()
            session.refresh(row)
            return self._to_view(row)

    def list_feedback(self, *, limit: int = 50) -> list[AiStructuredFeedbackView]:
        clamped = min(max(int(limit), 1), 500)
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(AiStructuredFeedbackRecord)
                    .order_by(AiStructuredFeedbackRecord.updated_at.desc())
                    .limit(clamped)
                )
                .scalars()
                .all()
            )
            return [self._to_view(r) for r in rows]
