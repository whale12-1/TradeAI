"""Application service orchestrating DuckDB backtests with optional ML stress filter."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from src.db.market_store import MarketStore
from src.domain.backtest import (
    BacktestRequest,
    BacktestResult,
    StrategyMeta,
    get_strategy_warmup_bars,
    list_strategies,
    run_backtest,
)
from src.domain.models import Timeframe
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)


def _subtract_years(anchor: date, years: int) -> date:
    """Subtract calendar years safely, clamping Feb 29 to Feb 28."""
    target_year = anchor.year - years
    day = min(anchor.day, 28) if anchor.month == 2 and anchor.day == 29 else anchor.day
    return date(target_year, anchor.month, day)


class BacktestService:
    """Executes declarative daily backtests using MarketStore and optional ML stress dates."""

    def __init__(
        self,
        *,
        market_store: MarketStore,
        ml_service: Any | None = None,
    ) -> None:
        self._market_store = market_store
        self._ml_service = ml_service

    def list_strategies(self) -> list[StrategyMeta]:
        """Return metadata for all supported backtest strategies."""
        return list_strategies()

    def run(self, request: BacktestRequest) -> BacktestResult:
        """Load 1d candles with indicator warmup, apply optional ML filter, and run backtest."""
        ticker = request.ticker.upper().strip()
        all_candles = self._market_store.get_candles(ticker, Timeframe.D1, limit=5000)

        meta = DEFAULT_TICKER_META.get(ticker)
        lot_size = meta.lot_size if meta is not None else 1

        stress_dates: set[str] | None = None
        if request.skip_high_vol_stress and self._ml_service is not None:
            try:
                raw_dates = self._ml_service.get_stress_dates(ticker)
                stress_dates = {str(d) for d in raw_dates}
            except Exception as exc:  # pragma: no cover - defensive integration guard
                logger.warning("Failed to fetch ML stress dates for %s: %s", ticker, exc)
                stress_dates = None

        if not all_candles:
            return run_backtest(
                [],
                request,
                lot_size=lot_size,
                stress_dates=stress_dates,
            )

        ordered = sorted(all_candles, key=lambda c: c.ts)
        latest_date = ordered[-1].ts.date()
        eval_start_date = _subtract_years(latest_date, request.period_years).isoformat()
        warmup_bars = get_strategy_warmup_bars(request.strategy, request.params)

        eval_idx = next(
            (i for i, c in enumerate(ordered) if c.ts.date().isoformat() >= eval_start_date),
            0,
        )
        slice_start = max(0, eval_idx - warmup_bars)
        sliced_candles = ordered[slice_start:]

        return run_backtest(
            sliced_candles,
            request,
            lot_size=lot_size,
            stress_dates=stress_dates,
            eval_start_date=eval_start_date,
        )
