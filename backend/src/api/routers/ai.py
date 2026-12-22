"""Read-only Stage 19C Native AI Layer endpoints."""

from fastapi import APIRouter

from src.services.ai_advisor import (
    AiAdvisor,
    DailyBriefResponse,
    JournalReviewRequest,
    JournalReviewResponse,
    PreTradeCoachRequest,
    PreTradeCoachResponse,
)


def create_ai_router(advisor: AiAdvisor) -> APIRouter:
    router = APIRouter(prefix="/api/v1/ai", tags=["ai-advisor"])

    @router.post("/pre-trade-coach", response_model=PreTradeCoachResponse)
    async def pre_trade_coach(body: PreTradeCoachRequest) -> PreTradeCoachResponse:
        return await advisor.pre_trade_coach(body)

    @router.post("/journal-review", response_model=JournalReviewResponse)
    async def journal_review(body: JournalReviewRequest) -> JournalReviewResponse:
        return await advisor.journal_review(body)

    @router.get("/daily-brief", response_model=DailyBriefResponse)
    async def daily_brief() -> DailyBriefResponse:
        return await advisor.daily_brief()

    return router
