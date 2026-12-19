"""FastAPI router for Stage 3 Backtest Lab endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from src.core.logging import redact_secrets
from src.domain.backtest import BacktestRequest, BacktestResult, StrategyMeta
from src.services.backtest import BacktestService


def create_backtest_router(backtest_service: BacktestService) -> APIRouter:
    """Create APIRouter exposing strategy catalog and deterministic backtest runner."""
    router = APIRouter()

    @router.get("/api/v1/backtest/strategies", response_model=list[StrategyMeta])
    async def list_backtest_strategies() -> list[StrategyMeta]:
        return backtest_service.list_strategies()

    @router.post("/api/v1/backtest/run", response_model=BacktestResult)
    async def run_backtest(body: BacktestRequest) -> BacktestResult:
        try:
            return backtest_service.run(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
