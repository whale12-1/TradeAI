"""FastAPI router for Stage 10/11 bots: tournament, replay, Walk-Forward search, guards."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.bots.runner import (
    AutopilotBotCreateRequest,
    AutopilotBotUpdateRequest,
    AutopilotPortfolioRiskUpdateRequest,
    BotBlockedError,
    BotNotFoundError,
    BotReplayRequest,
    CandidateBlockedError,
    CandidateNotFoundError,
    SearchRunNotFoundError,
)
from src.bots.search import BotSearchRequest
from src.core.logging import redact_secrets


class BotModeRequest(BaseModel):
    """Body for ``POST /api/v1/bots/{bot_id}/mode``."""

    mode: str = Field(min_length=1, max_length=16)
    reason: str | None = None
    daily_stop_limit_rub: str | None = None


class CandidateAdoptRequest(BaseModel):
    """Optional body for ``POST /api/v1/bots/candidates/{candidate_id}/adopt``."""

    reason: str | None = None


def create_bots_router(
    bot_runner: Any,
    *,
    forward_telemetry_service: Any | None = None,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing the bot tournament and controls."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/bots/tournament")
    async def get_tournament() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(bot_runner.get_tournament())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/replay")
    async def run_replay(body: BotReplayRequest) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(await asyncio.to_thread(bot_runner.run_replay, body))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/search")
    async def run_search(body: BotSearchRequest) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(await asyncio.to_thread(bot_runner.run_search, body))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/search/portfolio")
    async def run_portfolio_search_endpoint(body: BotSearchRequest) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(await asyncio.to_thread(bot_runner.run_portfolio_search, body))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/bots/signals")
    async def get_live_signals(
        ticker: str | None = Query(default=None, max_length=32),
        bot_id: str | None = Query(default=None, max_length=64),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            signals = bot_runner.list_live_signals(ticker=ticker, bot_id=bot_id, limit=limit)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None
        return {"count": len(signals), "signals": signals}

    @router.get("/bots/search/latest")
    async def get_latest_search() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(bot_runner.latest_search_run())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/bots/search/{run_id}")
    async def get_search_run(run_id: str) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(bot_runner.get_search_run(run_id))
        except SearchRunNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/candidates/{candidate_id}/adopt")
    async def adopt_candidate(
        candidate_id: str,
        body: CandidateAdoptRequest | None = None,
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(
                bot_runner.adopt_candidate(
                    candidate_id,
                    reason=body.reason if body is not None else None,
                )
            )
        except (CandidateNotFoundError, BotNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except (CandidateBlockedError, BotBlockedError) as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/bots/drift")
    async def get_drift_events(
        bot_id: str | None = Query(default=None, max_length=64),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            events = bot_runner.get_drift_events(bot_id=bot_id, limit=limit)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None
        return {"bot_id": bot_id, "count": len(events), "events": events}

    @router.post("/bots/{bot_id}/mode")
    async def set_bot_mode(bot_id: str, body: BotModeRequest) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(
                bot_runner.set_mode(
                    bot_id,
                    body.mode,
                    reason=body.reason,
                    daily_stop_limit_rub=body.daily_stop_limit_rub,
                )
            )
        except BotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/bots/{bot_id}/trades")
    async def list_bot_trades(
        bot_id: str,
        limit: int = Query(default=100, ge=1, le=500),
        gated: bool | None = Query(default=None),
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            trades = bot_runner.list_trades(bot_id, limit=limit, gated=gated)
        except BotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None
        return {"bot_id": bot_id, "count": len(trades), "trades": trades}

    @router.get("/bots/analytics")
    async def get_bots_analytics() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль торговых ботов недоступен.")
        try:
            return dict(bot_runner.get_analytics())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    # -------------------------------------------------------------- Autopilot (Stage 16C)

    @router.get("/autopilot/status")
    async def get_autopilot_status() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.get_autopilot_status())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/autopilot/pause")
    async def pause_autopilot(body: CandidateAdoptRequest | None = None) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.pause_autopilot(body.reason if body is not None else None))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/autopilot/resume")
    async def resume_autopilot(body: CandidateAdoptRequest | None = None) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.resume_autopilot(body.reason if body is not None else None))
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/autopilot/bots")
    async def create_autopilot_bot(body: AutopilotBotCreateRequest) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.create_autopilot_bot(body))
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.patch("/autopilot/bots/{bot_id}")
    async def update_autopilot_bot(
        bot_id: str,
        body: AutopilotBotUpdateRequest,
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.update_autopilot_bot(bot_id, body))
        except BotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.delete("/autopilot/bots/{bot_id}")
    async def delete_autopilot_bot(bot_id: str) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.delete_autopilot_bot(bot_id))
        except BotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-forts")
    async def deploy_sandbox_forts_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_forts_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-neo-intraday")
    async def deploy_sandbox_neo_intraday_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_neo_intraday_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.patch("/autopilot/portfolio-risk")
    async def update_autopilot_portfolio_risk(
        body: AutopilotPortfolioRiskUpdateRequest,
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.update_portfolio_risk_config(body))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-bonds")
    async def deploy_sandbox_bonds_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_bonds_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-equities")
    async def deploy_sandbox_equities_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_equities_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/autopilot/basis-radar")
    async def get_basis_radar(
        limit: int = Query(default=12, ge=1, le=100),
    ) -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.get_basis_radar(history_limit=limit))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-pairs")
    async def deploy_sandbox_pairs_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_pairs_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-commodities")
    async def deploy_sandbox_commodities_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_commodities_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-portable-alpha")
    async def deploy_sandbox_portable_alpha_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_portable_alpha_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-global-macro")
    async def deploy_sandbox_global_macro_preset() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            return dict(bot_runner.deploy_sandbox_global_macro_preset())
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-tactical-near-term")
    async def deploy_sandbox_tactical_near_term_route() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            from src.bots.runner_presets import deploy_sandbox_tactical_near_term_preset

            return dict(deploy_sandbox_tactical_near_term_preset(bot_runner))
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bots/presets/sandbox-structural-alpha")
    async def deploy_sandbox_structural_alpha_route() -> dict[str, Any]:
        if bot_runner is None:
            raise HTTPException(status_code=503, detail="Модуль автопилота недоступен.")
        try:
            from src.bots.runner_presets import deploy_sandbox_structural_alpha_preset

            return dict(deploy_sandbox_structural_alpha_preset(bot_runner))
        except BotBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/autopilot/forward-telemetry")
    async def get_forward_telemetry() -> dict[str, Any]:
        if forward_telemetry_service is None:
            raise HTTPException(status_code=503, detail="Телеметрия форвард-теста недоступна.")
        try:
            return dict(forward_telemetry_service.get_forward_telemetry())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
