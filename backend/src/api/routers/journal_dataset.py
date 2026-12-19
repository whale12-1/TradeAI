"""FastAPI router for AI Trade Journal, Copilot Feedback, and LoRA Dataset endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from src.ai.dataset import (
    DatasetExportResponse,
    DatasetPreviewResponse,
    DatasetStats,
    LoRADatasetBuilder,
)
from src.core.logging import redact_secrets
from src.services.journal import (
    CopilotFeedbackRequest,
    CopilotFeedbackView,
    CopilotMessageNotFoundError,
    JournalAiReviewResponse,
    JournalEntryUpsertRequest,
    JournalService,
    JournalTradeView,
    TradeNotFoundError,
)


def create_journal_dataset_router(
    journal_service: JournalService,
    dataset_builder: LoRADatasetBuilder,
) -> APIRouter:
    """Create APIRouter exposing Stage 4 journal, feedback, and LoRA dataset endpoints."""
    router = APIRouter()

    @router.get("/api/v1/journal", response_model=list[JournalTradeView])
    async def list_journal(
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[JournalTradeView]:
        return journal_service.list_entries(limit=limit)

    @router.put("/api/v1/journal/{trade_id}", response_model=JournalTradeView)
    async def upsert_journal_entry(
        trade_id: int,
        body: JournalEntryUpsertRequest,
    ) -> JournalTradeView:
        try:
            return journal_service.upsert_entry(trade_id, body)
        except TradeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/journal/{trade_id}/ai-review", response_model=JournalAiReviewResponse)
    async def generate_journal_ai_review(trade_id: int) -> JournalAiReviewResponse:
        try:
            return await journal_service.generate_ai_review(trade_id)
        except TradeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.post(
        "/api/v1/copilot/messages/{message_id}/feedback",
        response_model=CopilotFeedbackView,
    )
    async def submit_copilot_feedback(
        message_id: str,
        body: CopilotFeedbackRequest,
    ) -> CopilotFeedbackView:
        try:
            return journal_service.upsert_feedback(message_id, body)
        except CopilotMessageNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/dataset/stats", response_model=DatasetStats)
    async def get_dataset_stats() -> DatasetStats:
        return dataset_builder.get_stats()

    @router.get("/api/v1/dataset/preview", response_model=DatasetPreviewResponse)
    async def preview_dataset(
        limit: Annotated[int, Query(ge=1, le=100)] = 10,
    ) -> DatasetPreviewResponse:
        return dataset_builder.preview(limit=limit)

    @router.post("/api/v1/dataset/export", response_model=DatasetExportResponse)
    async def export_dataset() -> DatasetExportResponse:
        return dataset_builder.export()

    return router
