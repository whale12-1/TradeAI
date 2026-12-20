"""FastAPI router for Stage 15A isolated Bar Replay Simulator endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from src.brokers.base import BrokerError
from src.core.logging import redact_secrets
from src.services.replay import (
    BarReplayService,
    ReplayCreateRequest,
    ReplayFinishReport,
    ReplayNotFoundError,
    ReplayOrderRequest,
    ReplayOrderResponse,
    ReplayRiskBlockedError,
    ReplaySessionState,
    ReplayStateError,
    ReplayStepRequest,
)


def create_replay_router(replay_service: BarReplayService) -> APIRouter:
    """Create APIRouter under /api/v1/replay exposing Bar Replay endpoints."""
    router = APIRouter(prefix="/api/v1/replay")

    @router.post("/sessions", response_model=ReplaySessionState, status_code=201)
    async def create_replay_session(body: ReplayCreateRequest) -> ReplaySessionState:
        try:
            return await replay_service.create_session(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/sessions/{session_id}", response_model=ReplaySessionState)
    async def get_replay_session(session_id: str) -> ReplaySessionState:
        try:
            return await replay_service.get_session_state(session_id)
        except ReplayNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.post("/sessions/{session_id}/step", response_model=ReplaySessionState)
    async def step_replay_session(
        session_id: str,
        body: ReplayStepRequest | None = None,
    ) -> ReplaySessionState:
        steps = body.steps if body is not None else 1
        try:
            return await replay_service.step_session(session_id, steps=steps)
        except ReplayNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ReplayStateError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None

    @router.post("/sessions/{session_id}/orders", response_model=ReplayOrderResponse)
    async def place_replay_order(
        session_id: str,
        body: ReplayOrderRequest,
    ) -> ReplayOrderResponse:
        try:
            return await replay_service.place_order(session_id, body)
        except ReplayNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ReplayStateError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ReplayRiskBlockedError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": redact_secrets(str(exc)),
                    "verdict": exc.verdict,
                    "checks": [c.model_dump(mode="json") for c in exc.checks],
                },
            ) from None
        except BrokerError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/sessions/{session_id}/flatten", response_model=ReplaySessionState)
    async def flatten_replay_session(session_id: str) -> ReplaySessionState:
        try:
            return await replay_service.flatten_session(session_id)
        except ReplayNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ReplayStateError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/sessions/{session_id}/finish", response_model=ReplayFinishReport)
    async def finish_replay_session(session_id: str) -> ReplayFinishReport:
        try:
            return await replay_service.finish_session(session_id)
        except ReplayNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ReplayStateError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None

    @router.delete("/sessions/{session_id}")
    async def delete_replay_session(session_id: str) -> dict[str, Any]:
        try:
            return replay_service.delete_session(session_id)
        except ReplayNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    return router
