"""Stage 24C FastAPI router for the iterative Quant Investigator agent."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from src.core.logging import redact_secrets
from src.services.quant_investigator import (
    QuantInvestigateRequest,
    QuantInvestigatorService,
    QuantResearchRunView,
)


def create_quant_router(service: QuantInvestigatorService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/ai/quant", tags=["quant-investigator"])

    @router.post("/investigate", response_model=QuantResearchRunView)
    async def investigate(body: QuantInvestigateRequest) -> QuantResearchRunView:
        try:
            return await service.investigate(body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/runs", response_model=list[QuantResearchRunView])
    async def list_runs(
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> list[QuantResearchRunView]:
        return service.list_runs(limit=limit)

    @router.get("/runs/{run_id}", response_model=QuantResearchRunView)
    async def get_run(run_id: str) -> QuantResearchRunView:
        run = service.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Исследование не найдено.")
        return run

    return router
