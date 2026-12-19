"""FastAPI router for Stage 3 CPU-first ML diagnostics endpoints."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query

from src.core.logging import redact_secrets
from src.domain.models import ZERO
from src.domain.risk_engine import parse_strict_decimal
from src.ml.diagnostics import (
    MlDiagnosticsService,
    TickerDiagnosticsResponse,
)
from src.ml.portfolio_diag import PortfolioDiagnosticsView
from src.ml.regimes import MarketRegimeView
from src.services.market_hub import MarketHub


def _parse_optional_query_decimal(value: str | None, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    cleaned = value.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    return parse_strict_decimal(cleaned, field_name=field_name)


def create_ml_router(
    ml_service: MlDiagnosticsService,
    hub: MarketHub,
) -> APIRouter:
    """Create APIRouter exposing Stage 3 ML regimes, portfolio and ticker diagnostics."""
    router = APIRouter()

    # Register static routes BEFORE /{ticker}/diagnostics so FastAPI matches them cleanly.
    @router.get("/api/v1/ml/regimes", response_model=list[MarketRegimeView])
    async def ml_regimes() -> list[MarketRegimeView]:
        try:
            return ml_service.get_regimes()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/ml/portfolio-diagnostics", response_model=PortfolioDiagnosticsView)
    async def ml_portfolio_diagnostics(
        window_days: Annotated[int, Query(ge=10, le=500)] = 60,
    ) -> PortfolioDiagnosticsView:
        try:
            portfolio = await hub.get_portfolio()
            equity = portfolio.total_equity_rub
            tickers: list[str] = []
            weights: dict[str, float] = {}
            for pos in portfolio.positions:
                symbol = pos.ticker.upper().strip()
                if not symbol:
                    continue
                if symbol not in tickers:
                    tickers.append(symbol)
                mv = pos.market_value
                if mv is None:
                    price = (
                        pos.last_price
                        if pos.last_price is not None and pos.last_price > ZERO
                        else pos.avg_price
                    )
                    mv = Decimal(pos.quantity) * price
                if equity > ZERO and mv > ZERO:
                    weights[symbol] = float(mv / equity)
            return ml_service.analyze_portfolio_correlations(
                tickers,
                weights_by_ticker=weights or None,
                window_days=window_days,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/api/v1/ml/{ticker}/diagnostics", response_model=TickerDiagnosticsResponse)
    async def ml_ticker_diagnostics(
        ticker: str,
        stop_loss: Annotated[str | None, Query()] = None,
        entry_price: Annotated[str | None, Query()] = None,
        side: Annotated[Literal["buy", "sell"], Query()] = "buy",
        start_date: Annotated[str | None, Query()] = None,
        end_date: Annotated[str | None, Query()] = None,
    ) -> TickerDiagnosticsResponse:
        symbol = ticker.upper().strip()
        if not symbol:
            raise HTTPException(status_code=400, detail="Тикер не может быть пустым.")
        try:
            parsed_stop = _parse_optional_query_decimal(stop_loss, field_name="stop_loss")
            parsed_entry = _parse_optional_query_decimal(entry_price, field_name="entry_price")
            return ml_service.get_ticker_diagnostics(
                symbol,
                stop_loss=parsed_stop,
                entry_price=parsed_entry,
                side=side,
                start_date=start_date,
                end_date=end_date,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
