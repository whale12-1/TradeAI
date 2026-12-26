"""Stage 24A FastAPI router for AI Operator artifact proposals and explicit human apply."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from src.brokers.base import ReadOnlyBrokerError
from src.core.logging import redact_secrets
from src.services.ai_operator import (
    AiOperatorApplyRequest,
    AiOperatorApplyResponse,
    AiOperatorError,
    AiOperatorProposeRequest,
    AiOperatorProposeResponse,
    AiOperatorService,
)


def create_ai_operator_router(operator_service: AiOperatorService) -> APIRouter:
    """Create APIRouter exposing ``/api/v1/ai/operator/*`` endpoints."""
    router = APIRouter(prefix="/api/v1/ai/operator", tags=["ai-operator"])

    @router.post("/propose", response_model=AiOperatorProposeResponse)
    async def propose_artifacts(body: AiOperatorProposeRequest) -> AiOperatorProposeResponse:
        try:
            return await operator_service.propose(body)
        except AiOperatorError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=redact_secrets(str(exc)),
            ) from None

    @router.post("/apply", response_model=AiOperatorApplyResponse)
    async def apply_artifact(body: AiOperatorApplyRequest) -> AiOperatorApplyResponse:
        try:
            return await operator_service.apply(body)
        except ReadOnlyBrokerError as exc:
            raise HTTPException(
                status_code=403,
                detail=redact_secrets(str(exc)),
            ) from None
        except AiOperatorError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=redact_secrets(str(exc)),
            ) from None

    return router
