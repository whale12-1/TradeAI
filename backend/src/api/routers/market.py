"""FastAPI router for wide MOEX market search and lazy-loaded historical candles."""

from __future__ import annotations

import inspect
from typing import Annotated, Any

from fastapi import APIRouter, Query

from src.domain.models import Candle, Timeframe


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _lookup_instrument_meta(
    wide_feed: Any | None, ticker: str
) -> tuple[str | None, str | None, str | None]:
    if wide_feed is None:
        return None, None, None
    get_inst = getattr(wide_feed, "get_instrument", None)
    if not callable(get_inst):
        return None, None, None
    inst = get_inst(ticker)
    if inst is None:
        return None, None, None
    return (
        getattr(inst, "board", None),
        getattr(inst, "engine", None),
        getattr(inst, "market", None),
    )


def create_market_router(
    market_hub: Any,
    market_store: Any,
    wide_feed: Any | None = None,
) -> APIRouter:
    """Create APIRouter exposing /api/v1/market/search and /api/v1/market/{ticker}/candles."""
    router = APIRouter(prefix="/api/v1")

    # Static route MUST be declared before parameterized /{ticker}/candles.
    @router.get("/market/search")
    async def market_search(
        q: str = Query(default=""),
        asset_class: str = Query(default="all"),
        limit: int = Query(default=30, ge=1, le=200),
    ) -> dict[str, Any]:
        """Search MOEX stocks, FORTS futures, and bonds by ticker or Russian name."""
        if wide_feed is not None and callable(getattr(wide_feed, "search", None)):
            items = list(wide_feed.search(q=q, asset_class=asset_class, limit=limit))
            counts = (
                wide_feed.get_universe_counts()
                if callable(getattr(wide_feed, "get_universe_counts", None))
                else {
                    "stocks": sum(1 for i in items if getattr(i, "asset_class", "") == "stock"),
                    "futures": sum(1 for i in items if getattr(i, "asset_class", "") == "futures"),
                    "bonds": sum(1 for i in items if getattr(i, "asset_class", "") == "bond"),
                }
            )
            return {
                "items": [item.model_dump(mode="json") for item in items],
                "count": len(items),
                "universe_counts": counts,
            }

        # Fallback when wide_feed is not wired: search over market_hub.get_tickers().
        quotes: list[Any] = []
        get_tickers = getattr(market_hub, "get_tickers", None)
        if callable(get_tickers):
            quotes = list(await _maybe_await(get_tickers()))

        norm_class = asset_class.strip().lower()
        needle = q.strip().lower()
        filtered: list[Any] = []
        for quote in quotes:
            q_class = str(getattr(quote, "asset_class", "stock")).lower()
            if norm_class in ("stock", "futures", "bond") and q_class != norm_class:
                continue
            ticker_str = str(getattr(quote, "ticker", ""))
            name_str = str(getattr(quote, "name", ""))
            if needle and needle not in ticker_str.lower() and needle not in name_str.lower():
                continue
            filtered.append(quote)

        counts = {
            "stocks": sum(
                1 for quote in quotes if str(getattr(quote, "asset_class", "")).lower() == "stock"
            ),
            "futures": sum(
                1 for quote in quotes if str(getattr(quote, "asset_class", "")).lower() == "futures"
            ),
            "bonds": sum(
                1 for quote in quotes if str(getattr(quote, "asset_class", "")).lower() == "bond"
            ),
        }
        selected = filtered[:limit]
        return {
            "items": [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
                for item in selected
            ],
            "count": len(selected),
            "universe_counts": counts,
        }

    @router.get("/market/{ticker}/candles", response_model=list[Candle])
    async def market_candles(
        ticker: str,
        timeframe: Annotated[Timeframe, Query()] = Timeframe.D1,
        limit: Annotated[int, Query(ge=1, le=2000)] = 500,
    ) -> list[Candle]:
        """Return historical candles, lazily fetching & caching from MOEX ISS when missing."""
        symbol = ticker.upper().strip()
        if not symbol:
            return []

        ensure_fn = getattr(market_store, "ensure_ticker_candles", None)
        if callable(ensure_fn):
            board, engine, market = _lookup_instrument_meta(wide_feed, symbol)
            allow_live = bool(getattr(market_hub, "_allow_live_moex", True))
            moex_client = getattr(market_hub, "_moex_client", None)
            get_ti_fn = getattr(market_hub, "get_tinvest_candles_client", None)
            tinvest_client = get_ti_fn() if callable(get_ti_fn) else None
            hub_settings = getattr(market_hub, "_settings", None)
            prefer_tinvest = bool(getattr(hub_settings, "prefer_tinvest_candles", False))
            candles = await ensure_fn(
                symbol,
                timeframe,
                moex_client=moex_client,
                tinvest_client=tinvest_client,
                prefer_tinvest=prefer_tinvest,
                board=board,
                engine=engine,
                market=market,
                limit=limit,
                allow_live=allow_live,
            )
            if candles:
                return list(candles)

        get_hub_candles = getattr(market_hub, "get_candles", None)
        if callable(get_hub_candles):
            return list(get_hub_candles(symbol, timeframe, limit=limit))
        return []

    return router
