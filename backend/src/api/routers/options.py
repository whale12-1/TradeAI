"""Stage 18B FastAPI router for FORTS ROPD Options Ecosystem (read-only + risk preview)."""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.core.logging import redact_secrets
from src.domain.models import ZERO
from src.domain.risk_engine import parse_strict_decimal
from src.options.chain_service import OptionsChainService
from src.options.iv_collector import OptionsIvCollector
from src.options.pricing import PricingModel
from src.options.strategy import (
    STRATEGY_PRESETS,
    OptionLeg,
    OptionPresetId,
    UnderlyingLeg,
    analyze_option_strategy,
    build_option_strategy_preset,
    evaluate_option_strategy_risk,
)

logger = logging.getLogger(__name__)


class AnalyzeStrategyRequest(BaseModel):
    underlying_price: str | int | Decimal
    legs: list[OptionLeg] = Field(default_factory=list)
    underlying_leg: UnderlyingLeg | None = None
    as_of_date: date | None = None
    risk_free_rate: str | int | Decimal = "0.14"
    iv_shift_pct: str | int | Decimal = "0"
    model: PricingModel = "BLACK_76"
    points_count: int = Field(default=61, ge=61, le=201)


class PreviewRiskRequest(AnalyzeStrategyRequest):
    allow_uncovered_short: bool = False


def create_options_router(
    chain_service: OptionsChainService,
    *,
    iv_collector: OptionsIvCollector | None = None,
    order_service: Any | None = None,
    market_hub: Any | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/options", tags=["options"])

    @router.get("/underlyings")
    async def list_underlyings() -> dict[str, Any]:
        return await asyncio.to_thread(chain_service.list_underlyings)

    @router.get("/chain")
    async def get_chain(
        underlying: str = Query(default="Si"),
        expiry: str | None = Query(default=None),
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                chain_service.get_chain, underlying=underlying, expiry=expiry
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/presets")
    async def get_preset_legs(
        underlying: str = Query(default="Si"),
        expiry: str | None = Query(default=None),
        preset: Annotated[OptionPresetId, Query()] = "iron_condor",
    ) -> dict[str, Any]:
        try:
            chain = await asyncio.to_thread(
                chain_service.get_chain, underlying=underlying, expiry=expiry
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None

        u_px_raw = chain.get("underlying_price")
        exp_raw = chain.get("expiry_date")
        pv_raw = chain.get("point_value") or "1"
        if not u_px_raw or not exp_raw:
            return {
                "preset": preset,
                "underlying": chain.get("underlying"),
                "expiry_date": exp_raw,
                "model": chain.get("model", "BLACK_76"),
                "underlying_price": u_px_raw,
                "legs": [],
                "underlying_leg": None,
                "catalog": [p.model_dump(mode="json") for p in STRATEGY_PRESETS],
            }

        u_px = Decimal(str(u_px_raw))
        exp_date = date.fromisoformat(str(exp_raw)[:10])
        pv = Decimal(str(pv_raw))
        legs, u_leg = build_option_strategy_preset(
            preset_id=preset,
            rows=chain.get("rows") or [],
            underlying_price=u_px,
            expiry_date=exp_date,
            point_value=pv,
        )
        return {
            "preset": preset,
            "underlying": chain.get("underlying"),
            "expiry_date": exp_raw,
            "model": chain.get("model", "BLACK_76"),
            "underlying_price": u_px_raw,
            "legs": [leg.model_dump(mode="json") for leg in legs],
            "underlying_leg": u_leg.model_dump(mode="json") if u_leg is not None else None,
            "catalog": [p.model_dump(mode="json") for p in STRATEGY_PRESETS],
        }

    @router.post("/strategy/analyze")
    async def analyze_strategy(body: AnalyzeStrategyRequest) -> dict[str, Any]:
        try:
            u_px = parse_strict_decimal(body.underlying_price, field_name="underlying_price")
            r_dec = parse_strict_decimal(body.risk_free_rate, field_name="risk_free_rate")
            iv_sh = parse_strict_decimal(body.iv_shift_pct, field_name="iv_shift_pct")
            if u_px is None or r_dec is None or iv_sh is None:
                raise ValueError(
                    "underlying_price, risk_free_rate и iv_shift_pct не могут быть пустыми."
                )
            analysis = analyze_option_strategy(
                underlying_price=u_px,
                legs=body.legs,
                underlying_leg=body.underlying_leg,
                as_of_date=body.as_of_date,
                risk_free_rate=r_dec,
                iv_shift_pct=iv_sh,
                model=body.model,
                points_count=body.points_count,
            )
            return dict(analysis.model_dump(mode="json"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.post("/strategy/preview-risk")
    async def preview_strategy_risk(body: PreviewRiskRequest) -> dict[str, Any]:
        try:
            u_px = parse_strict_decimal(body.underlying_price, field_name="underlying_price")
            r_dec = parse_strict_decimal(body.risk_free_rate, field_name="risk_free_rate")
            iv_sh = parse_strict_decimal(body.iv_shift_pct, field_name="iv_shift_pct")
            if u_px is None or r_dec is None or iv_sh is None:
                raise ValueError(
                    "underlying_price, risk_free_rate и iv_shift_pct не могут быть пустыми."
                )
            analysis = analyze_option_strategy(
                underlying_price=u_px,
                legs=body.legs,
                underlying_leg=body.underlying_leg,
                as_of_date=body.as_of_date,
                risk_free_rate=r_dec,
                iv_shift_pct=iv_sh,
                model=body.model,
                points_count=body.points_count,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

        kill_switch = False
        broker_mode = "paper"
        equity_rub = Decimal("1000000.00")
        free_cash_rub = Decimal("1000000.00")
        max_risk_pct = Decimal("2.00")

        if order_service is not None:
            try:
                settings = order_service.get_risk_settings()
                kill_switch = bool(getattr(settings, "trading_halted", False))
                raw_risk_pct = getattr(settings, "max_risk_per_trade_pct", None)
                if raw_risk_pct is not None:
                    max_risk_pct = Decimal(str(raw_risk_pct))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not read risk settings for option preview (fail-closed): %s", exc
                )
                kill_switch = True

        if market_hub is not None:
            try:
                if hasattr(market_hub, "is_trading_halted"):
                    kill_switch = kill_switch or bool(market_hub.is_trading_halted())
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not probe hub kill-switch for option preview (fail-closed): %s", exc
                )
                kill_switch = True
            try:
                raw_mode = getattr(market_hub, "active_mode", None) or getattr(
                    market_hub, "broker_mode", "paper"
                )
                broker_mode = str(getattr(raw_mode, "value", raw_mode))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not read broker mode for option preview: %s", exc)
            try:
                get_port = getattr(market_hub, "get_portfolio", None) or getattr(
                    market_hub, "get_portfolio_summary", None
                )
                if callable(get_port):
                    summary = await get_port()
                    eq = getattr(summary, "total_equity_rub", None) or getattr(
                        summary, "equity_rub", None
                    )
                    cash = getattr(summary, "cash_rub", None)
                    if eq is not None:
                        eq_dec = Decimal(str(eq))
                        if eq_dec >= ZERO:
                            equity_rub = eq_dec
                    if cash is not None:
                        cash_dec = Decimal(str(cash))
                        if cash_dec >= ZERO:
                            free_cash_rub = cash_dec
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not read portfolio summary for option preview: %s", exc)

        return evaluate_option_strategy_risk(
            analysis=analysis,
            legs=body.legs,
            kill_switch_active=kill_switch,
            broker_mode=broker_mode,
            account_equity_rub=equity_rub,
            free_cash_rub=free_cash_rub,
            max_risk_per_trade_pct=max_risk_pct,
            allow_uncovered_short=body.allow_uncovered_short,
        )

    @router.get("/iv-radar")
    async def get_iv_radar(
        limit: int = Query(default=12, ge=1, le=100),
    ) -> dict[str, Any]:
        if iv_collector is None:
            return {
                "underlyings": [],
                "snapshots_count": 0,
                "recent_snapshots": [],
                "last_collected_at": None,
                "note_ru": "Сборщик IV Radar не инициализирован.",
            }
        return iv_collector.get_iv_radar(history_limit=limit)

    return router
