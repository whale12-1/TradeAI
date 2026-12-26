"""FastAPI router for AI Copilot chat, history hydration, and clearing."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from src.ai.copilot import (
    CopilotChatRequest,
    CopilotChatResponse,
    CopilotMessageView,
    CopilotService,
)
from src.core.logging import redact_secrets


def create_copilot_router(copilot_service: CopilotService) -> APIRouter:
    """Create APIRouter exposing Stage 2 AI Copilot endpoints."""
    router = APIRouter()

    @router.post("/api/v1/copilot/chat", response_model=CopilotChatResponse)
    async def copilot_chat(body: CopilotChatRequest) -> CopilotChatResponse:
        try:
            return await copilot_service.chat(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/ai/chat", response_model=CopilotChatResponse)
    async def ai_chat_alias(body: CopilotChatRequest) -> CopilotChatResponse:
        """Stage 24A alias exposing Copilot chat with artifacts under /api/v1/ai/chat."""
        try:
            return await copilot_service.chat(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/api/v1/ai/stream")
    async def ai_stream(body: CopilotChatRequest) -> StreamingResponse:
        """Stage 25A SSE stream for reasoning steps, chunks, artifacts, citations, and done."""
        return StreamingResponse(
            copilot_service.stream_chat(body),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/api/v1/copilot/history", response_model=list[CopilotMessageView])
    async def copilot_history(
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[CopilotMessageView]:
        return copilot_service.get_history(limit=limit)

    @router.delete("/api/v1/copilot/history")
    async def copilot_clear_history() -> dict[str, int]:
        deleted = copilot_service.clear_history()
        return {"deleted": deleted}

    return router
