"""FastAPI router for AI Trade Journal, Copilot Feedback, and LoRA Dataset endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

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
from src.services.journal_unified import (
    UnifiedJournalNotePatchRequest,
    UnifiedJournalResponse,
    UnifiedJournalService,
    UnifiedJournalTrade,
)


def create_journal_dataset_router(
    journal_service: JournalService,
    dataset_builder: LoRADatasetBuilder,
    unified_journal_service: UnifiedJournalService | None = None,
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

    @router.get("/api/v1/journal/trades", response_model=UnifiedJournalResponse)
    async def list_unified_journal_trades(
        source: Annotated[str | None, Query()] = None,
        ticker: Annotated[str | None, Query()] = None,
        tag: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> UnifiedJournalResponse:
        if unified_journal_service is None:
            raise HTTPException(status_code=503, detail="Единый журнал сделок недоступен.")
        return unified_journal_service.list_trades(
            source=source, ticker=ticker, tag=tag, limit=limit
        )

    @router.patch(
        "/api/v1/journal/trades/{trade_id}/note",
        response_model=UnifiedJournalTrade,
    )
    async def patch_unified_journal_note(
        trade_id: int,
        body: UnifiedJournalNotePatchRequest,
    ) -> UnifiedJournalTrade:
        if unified_journal_service is None:
            raise HTTPException(status_code=503, detail="Единый журнал сделок недоступен.")
        try:
            return unified_journal_service.patch_trade_note(trade_id, body)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/journal/export.csv")
    async def export_unified_journal_csv(
        source: Annotated[str | None, Query()] = None,
        ticker: Annotated[str | None, Query()] = None,
        tag: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
    ) -> Response:
        if unified_journal_service is None:
            raise HTTPException(status_code=503, detail="Единый журнал сделок недоступен.")
        payload = unified_journal_service.export_csv(
            source=source, ticker=ticker, tag=tag, limit=limit
        )
        return Response(
            content=payload,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="tradecursor_journal.csv"'},
        )

    return router
