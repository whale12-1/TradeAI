"""FastAPI router for wide MOEX market search and lazy-loaded historical candles."""

from __future__ import annotations

import csv
import inspect
import io
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from src.domain.exchange_spec import ExchangeSpecView, build_exchange_spec
from src.domain.models import Candle, Timeframe
from src.domain.universe import (
    ALL_GLOBAL_CONTINUOUS_TICKERS,
    COMMODITY_CONTINUOUS_TICKERS,
    EXTENDED_FORTS_STAGE17A_TICKERS,
    LIQUID_BONDS_UNIVERSE_TICKERS,
    LIQUID_EQUITIES_STAGE17C_TICKERS,
    MONEY_MARKET_TICKERS,
    NEO_PERP_TICKERS,
)
from src.services.chart import ChartService, IndicatorComputeRequest, IndicatorSpec


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _csv_text(value: str) -> str:
    """Prevent spreadsheet formula interpretation for exported text cells."""
    return f"'{value}" if value.startswith(("=", "+", "-", "@")) else value


def _safe_filename_token(value: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in ("-", "_") else "_" for char in value)
    return cleaned[:64] or "market"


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
    chart_service: ChartService | None = None,
) -> APIRouter:
    """Create APIRouter exposing /api/v1/market/search and /api/v1/market/{ticker}/candles."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/market/status")
    async def market_status() -> dict[str, Any]:
        raw = market_hub.get_feed_status_payload()
        return dict(raw) if isinstance(raw, dict) else {"feed_status": str(raw)}

    @router.get("/market/{ticker}/exchange-spec", response_model=ExchangeSpecView)
    async def exchange_spec(ticker: str) -> ExchangeSpecView:
        get_instrument = getattr(wide_feed, "get_instrument", None)
        instrument = get_instrument(ticker) if callable(get_instrument) else None
        result = build_exchange_spec(ticker, instrument)
        broker = getattr(market_hub, "active_broker", None)
        mode = getattr(market_hub, "active_mode", None)
        supported = list(result.supported_time_in_force)
        if not result.execution_blocked and str(getattr(mode, "value", mode)) == "paper":
            supported.append("POST_ONLY")
        get_max_lots = getattr(broker, "get_max_lots", None)
        if callable(get_max_lots):
            risk = await get_max_lots(ticker, None, getattr(broker, "account_id", None))
            return result.model_copy(
                update={
                    "supported_time_in_force": tuple(supported),
                    "dlong": getattr(risk, "dlong", None),
                    "dshort": getattr(risk, "dshort", None),
                }
            )
        return result.model_copy(update={"supported_time_in_force": tuple(supported)})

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

    @router.get("/market/asset-classes")
    async def market_asset_classes() -> dict[str, Any]:
        """Return summary of all supported MOEX/FORTS/SPB asset classes and cache status."""
        cached_fn = getattr(market_store, "list_cached_tickers", None)
        cached_set: set[str] = set()
        if callable(cached_fn):
            try:
                cached_set = {str(t).upper() for t in cached_fn(Timeframe.D1)}
            except Exception:  # noqa: BLE001
                cached_set = set()
        else:
            candles_fn = getattr(market_store, "load_candles", None)
            if callable(candles_fn):
                probe_list = (
                    list(LIQUID_EQUITIES_STAGE17C_TICKERS)
                    + list(EXTENDED_FORTS_STAGE17A_TICKERS)
                    + list(ALL_GLOBAL_CONTINUOUS_TICKERS)
                    + list(LIQUID_BONDS_UNIVERSE_TICKERS)
                    + list(NEO_PERP_TICKERS)
                )
                for sym in probe_list:
                    try:
                        if candles_fn(sym, Timeframe.D1, limit=1):
                            cached_set.add(sym.upper())
                    except Exception:  # noqa: BLE001
                        continue

        def _row(
            asset_class_id: str,
            label_ru: str,
            board: str,
            tickers: tuple[str, ...] | list[str],
        ) -> dict[str, Any]:
            uniq = {t.upper() for t in tickers}
            cached_cnt = sum(1 for t in uniq if t in cached_set)
            return {
                "asset_class": asset_class_id,
                "label_ru": label_ru,
                "board": board,
                "instruments_count": len(uniq),
                "cached_candles_count": cached_cnt,
                "cache_ready": cached_cnt > 0,
            }

        etf_tickers = [*MONEY_MARKET_TICKERS, "TMOS", "SBMX", "SBGB", "GOLD"]
        bond_tickers = [t for t in LIQUID_BONDS_UNIVERSE_TICKERS if t not in MONEY_MARKET_TICKERS]
        classes = [
            _row("stock", "Акции MOEX", "TQBR", LIQUID_EQUITIES_STAGE17C_TICKERS),
            _row("bond", "Облигации ОФЗ / ВДО", "TQOB", bond_tickers),
            _row("etf", "БПИФы / ETF", "TQTF", etf_tickers),
            _row("futures_perp", "Вечные фьючерсы FORTS", "RFUD", EXTENDED_FORTS_STAGE17A_TICKERS),
            _row("futures_commodity", "Срочные товары FORTS", "RFUD", COMMODITY_CONTINUOUS_TICKERS),
            _row(
                "futures_global",
                "Глобальные и макро FORTS",
                "RFUD",
                [t for t in ALL_GLOBAL_CONTINUOUS_TICKERS if t not in COMMODITY_CONTINUOUS_TICKERS],
            ),
            _row("neo_perp", "Неоактивы СПБ", "SPBDMFUT", NEO_PERP_TICKERS),
            _row("option", "Опционы FORTS (фундамент 18B)", "ROPD", []),
        ]
        return {
            "total_instruments": sum(int(c["instruments_count"]) for c in classes),
            "classes": classes,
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

    @router.get("/market/{ticker}/candles/export.csv")
    async def export_candles_csv(
        ticker: str,
        timeframe: Annotated[Timeframe, Query()] = Timeframe.D1,
        limit: Annotated[int, Query(ge=1, le=5000)] = 500,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        indicators: str | None = None,
    ) -> Response:
        symbol = ticker.upper().strip()
        if from_ts and to_ts and from_ts > to_ts:
            raise HTTPException(status_code=422, detail="from_ts must not be after to_ts.")
        rows = list(market_store.get_candles(symbol, timeframe, limit=limit, end=to_ts))
        rows = [row for row in rows if from_ts is None or row.ts >= from_ts]
        specs: list[IndicatorSpec] = []
        if indicators:
            try:
                for raw in indicators.split(","):
                    token = raw.strip()
                    if not token:
                        continue
                    kind, _, raw_params = token.partition(":")
                    params: dict[str, int | Decimal | str] = {}
                    if raw_params:
                        for pair in raw_params.split("|"):
                            key, sep, value = pair.partition("=")
                            if not sep:
                                raise ValueError(f"Invalid indicator parameter: {pair}")
                            params[key.strip()] = value.strip()
                    specs.append(IndicatorSpec(kind=kind.upper(), params=params))  # type: ignore[arg-type]
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None
        indicator_columns: list[str] = []
        indicator_values: dict[datetime, dict[str, Decimal | None]] = {}
        if specs:
            if chart_service is None:
                raise HTTPException(status_code=503, detail="Chart indicator service unavailable.")
            computed = chart_service.compute_indicators(
                IndicatorComputeRequest(
                    ticker=symbol,
                    timeframe=timeframe,
                    from_ts=from_ts,
                    to_ts=to_ts,
                    indicators=specs,
                )
            )
            for series in computed.series:
                outputs = next(
                    (
                        meta.outputs
                        for meta in chart_service.indicator_metadata()
                        if meta.kind == series.kind
                    ),
                    [],
                )
                columns = [f"{series.id}.{output}" for output in outputs]
                indicator_columns.extend(columns)
                for point in series.points:
                    values = indicator_values.setdefault(point.ts, {})
                    for output, column in zip(outputs, columns, strict=True):
                        values[column] = point.values.get(output)
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
        writer.writerow(
            [
                "ticker",
                "timeframe",
                "ts",
                "open",
                "high",
                "low",
                "close",
                "volume",
                *indicator_columns,
            ]
        )
        for row in rows:
            extra = indicator_values.get(row.ts, {})
            writer.writerow(
                [
                    _csv_text(symbol),
                    timeframe.value,
                    row.ts.isoformat(),
                    format(row.open, "f"),
                    format(row.high, "f"),
                    format(row.low, "f"),
                    format(row.close, "f"),
                    format(row.volume, "f"),
                    *[
                        "" if extra.get(column) is None else format(extra[column], "f")
                        for column in indicator_columns
                    ],
                ]
            )
        payload = ("\ufeff" + buffer.getvalue()).encode("utf-8")
        filename = f"{_safe_filename_token(symbol)}_{timeframe.value}_candles.csv"
        return Response(
            content=payload,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Export-Rows": str(len(rows)),
            },
        )

    return router
