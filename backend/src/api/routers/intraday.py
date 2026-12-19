"""FastAPI router for Stage 5 intraday scanner, overlays, microstructure, and session guard."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from src.core.logging import redact_secrets
from src.domain.models import Timeframe
from src.domain.universe import ALL_UNIVERSE_TICKERS
from src.domain.zone_analyzer import analyze_zone

_FORTS_PERPETUAL_FALLBACK: frozenset[str] = frozenset({"IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF"})

_TIMEFRAME_MAP: dict[str, Timeframe] = {
    "1m": Timeframe.M1,
    "5m": Timeframe.M5,
    "15m": Timeframe.M15,
    "1h": Timeframe.H1,
    "1d": Timeframe.D1,
}

_TIMEFRAME_LIMITS: dict[Timeframe, int] = {
    Timeframe.M1: 1500,
    Timeframe.M5: 1000,
    Timeframe.M15: 600,
    Timeframe.H1: 500,
    Timeframe.D1: 250,
}


class CooldownResetRequest(BaseModel):
    """Explicit manual override request to clear the anti-tilt trading cooldown."""

    reason: str = Field(min_length=3, description="Причина ручного сброса анти-тильт паузы.")

    @field_validator("reason")
    @classmethod
    def _validate_non_blank_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Причина сброса паузы должна содержать минимум 3 символа.")
        return cleaned


class AnalyzeZoneRequest(BaseModel):
    """Request body for Cursor Zone AI chart-zone geometry & pattern analysis."""

    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1d"
    from_ts: str | None = None
    to_ts: str | None = None


class SimulatorToggleRequest(BaseModel):
    """Request body to toggle closed-market micro-tick simulator."""

    enabled: bool


def _known_universe() -> frozenset[str]:
    return frozenset(ALL_UNIVERSE_TICKERS) | _FORTS_PERPETUAL_FALLBACK


def _serialize_json_safe(value: Any) -> Any:
    """Recursively convert Decimals to plain strings and models to JSON-safe dicts."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "model_dump"):
        return _serialize_json_safe(value.model_dump(mode="json"))
    if is_dataclass(value) and not isinstance(value, type):
        return _serialize_json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(k): _serialize_json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_serialize_json_safe(item) for item in value]
    return value


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _validate_ticker(ticker: str, *, wide_feed: Any | None = None) -> str:
    symbol = ticker.upper().strip().lstrip("@")
    if not symbol:
        raise HTTPException(status_code=400, detail="Тикер не может быть пустым.")
    if symbol in _known_universe():
        return symbol
    if wide_feed is not None:
        get_inst = getattr(wide_feed, "get_instrument", None)
        if callable(get_inst) and get_inst(symbol) is not None:
            return symbol
    raise HTTPException(
        status_code=404,
        detail=f"Тикер '{symbol}' не входит в поддерживаемую вселенную.",
    )


def _load_candles(
    market_store: Any,
    market_hub: Any,
    ticker: str,
    timeframe: Timeframe,
    limit: int,
) -> list[Any]:
    if market_store is not None and hasattr(market_store, "get_candles"):
        candles = market_store.get_candles(ticker, timeframe, limit=limit)
        if candles:
            return list(candles)
    if market_hub is not None and hasattr(market_hub, "get_candles"):
        return list(market_hub.get_candles(ticker, timeframe, limit=limit))
    return []


async def _load_candles_async(
    market_store: Any,
    market_hub: Any,
    ticker: str,
    timeframe: Timeframe,
    limit: int,
    *,
    wide_feed: Any | None = None,
) -> list[Any]:
    candles = _load_candles(market_store, market_hub, ticker, timeframe, limit)
    if candles:
        return candles
    ensure_fn = getattr(market_store, "ensure_ticker_candles", None)
    if callable(ensure_fn):
        board: str | None = None
        engine: str | None = None
        market: str | None = None
        if wide_feed is not None:
            get_inst = getattr(wide_feed, "get_instrument", None)
            if callable(get_inst):
                inst = get_inst(ticker)
                if inst is not None:
                    board = getattr(inst, "board", None)
                    engine = getattr(inst, "engine", None)
                    market = getattr(inst, "market", None)
        allow_live = bool(getattr(market_hub, "_allow_live_moex", True))
        moex_client = getattr(market_hub, "_moex_client", None)
        ensured = await ensure_fn(
            ticker,
            timeframe,
            moex_client=moex_client,
            board=board,
            engine=engine,
            market=market,
            limit=limit,
            allow_live=allow_live,
        )
        if ensured:
            return list(ensured)
    return []


def create_intraday_router(
    market_hub: Any,
    market_store: Any,
    order_service: Any,
    *,
    ml_service: Any | None = None,
    wide_feed: Any | None = None,
) -> APIRouter:
    """Create APIRouter exposing intraday scanner, overlays, microstructure, zones, and feed."""
    router = APIRouter(prefix="/api/v1")

    # Static routes MUST be declared before parameterized routes.
    @router.get("/market/feed-status")
    async def get_market_feed_status() -> dict[str, Any]:
        """Return honest market feed status, simulator flag, and MOEX session classification."""
        if market_hub is None:
            raise HTTPException(status_code=501, detail="MarketHub недоступен.")
        if hasattr(market_hub, "get_feed_status_payload"):
            data = _serialize_json_safe(market_hub.get_feed_status_payload())
            return data if isinstance(data, dict) else {"result": data}
        sim_enabled = bool(getattr(market_hub, "simulator_enabled", False))
        feed_status = str(getattr(market_hub, "feed_status", "market_closed"))
        session_obj = market_hub.get_session_status()
        return {
            "simulator_enabled": sim_enabled,
            "feed_status": feed_status,
            "session": session_obj.session,
            "label_ru": session_obj.label_ru,
            "is_open": session_obj.is_open,
        }

    @router.post("/market/simulator")
    async def set_market_simulator(body: SimulatorToggleRequest) -> dict[str, Any]:
        """Enable or disable closed-market micro-tick simulation explicitly."""
        if market_hub is None or not hasattr(market_hub, "set_simulator_enabled"):
            raise HTTPException(
                status_code=501,
                detail="Управление симулятором недоступно в текущей конфигурации.",
            )
        result = market_hub.set_simulator_enabled(body.enabled)
        data = _serialize_json_safe(result)
        return data if isinstance(data, dict) else {"result": data}

    @router.post("/market/{ticker}/analyze-zone")
    async def analyze_market_zone(ticker: str, body: AnalyzeZoneRequest) -> dict[str, Any]:
        """Analyze geometry, pattern, volume profile, POC, and indicators inside a chart zone."""
        symbol = _validate_ticker(ticker, wide_feed=wide_feed)
        tf = _TIMEFRAME_MAP[body.timeframe]
        try:
            candles = await _load_candles_async(
                market_store,
                market_hub,
                symbol,
                tf,
                2000,
                wide_feed=wide_feed,
            )
            analysis = analyze_zone(
                symbol,
                tf,
                body.from_ts,
                body.to_ts,
                market_store=market_store,
                candles=candles,
                ml_service=ml_service,
            )
            data = _serialize_json_safe(analysis)
            return data if isinstance(data, dict) else {"result": data}
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/intraday/scanner")
    async def get_intraday_scanner(
        asset_class: Annotated[Literal["all", "stock", "futures"], Query()] = "all",
    ) -> list[dict[str, Any]]:
        """Return ranked «В игре» intraday scanner rows (empty list if 1m data not seeded)."""
        try:
            from src.domain.intraday import build_intraday_scanner
        except ImportError:
            return []

        asset_filter: str | None = None if asset_class == "all" else asset_class
        quotes_map: dict[str, Any] | None = None
        if market_hub is not None and hasattr(market_hub, "get_tickers"):
            try:
                quotes = await _maybe_await(market_hub.get_tickers())
                if quotes:
                    quotes_map = {str(q.ticker).upper(): q for q in quotes}
            except Exception:  # noqa: BLE001
                quotes_map = None

        wide_instruments: list[Any] | None = None
        if wide_feed is not None and callable(getattr(wide_feed, "list_instruments", None)):
            try:
                raw_wide = list(wide_feed.list_instruments("all"))
                wide_instruments = [
                    item
                    for item in raw_wide
                    if str(getattr(item, "asset_class", "")).lower() in ("stock", "futures")
                ]
            except Exception:  # noqa: BLE001
                wide_instruments = None

        try:
            if wide_instruments:
                rows = await asyncio.to_thread(
                    build_intraday_scanner,
                    market_store,
                    quotes_map,
                    asset_filter=asset_filter,
                    wide_instruments=wide_instruments,
                )
            else:
                rows = await asyncio.to_thread(
                    build_intraday_scanner,
                    market_store,
                    quotes_map,
                    asset_filter=asset_filter,
                )
        except FileNotFoundError:
            return []
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

        return [_serialize_json_safe(row) for row in rows]

    @router.get("/intraday/session-status")
    async def get_session_status() -> dict[str, Any]:
        """Return MSK session guard state, trade counters, anti-tilt cooldown, and cash hint."""
        try:
            if not hasattr(order_service, "get_session_status"):
                raise HTTPException(
                    status_code=501,
                    detail="Модуль session guard недоступен в текущей конфигурации.",
                )
            status_obj = await _maybe_await(order_service.get_session_status())
            data = _serialize_json_safe(status_obj)
            return data if isinstance(data, dict) else {"status": data}
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/intraday/{ticker}/overlays")
    async def get_intraday_overlays(
        ticker: str,
        timeframe: Annotated[Literal["1m", "5m", "15m", "1h", "1d"], Query()] = "5m",
    ) -> dict[str, Any]:
        """Compute and return VWAP ±1σ/±2σ, ORH/ORL, RVOL, intraday ATR, and overlay points."""
        symbol = _validate_ticker(ticker, wide_feed=wide_feed)
        tf = _TIMEFRAME_MAP[timeframe]
        limit = _TIMEFRAME_LIMITS[tf]

        try:
            from src.domain.intraday import build_intraday_overlays
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=f"Модуль расчёта интрадей-уровней недоступен: {redact_secrets(str(exc))}",
            ) from None

        try:
            candles = await _load_candles_async(
                market_store,
                market_hub,
                symbol,
                tf,
                limit,
                wide_feed=wide_feed,
            )
            overlays = build_intraday_overlays(symbol, tf, candles)
            data = _serialize_json_safe(overlays)
            return data if isinstance(data, dict) else {"result": data}
        except FileNotFoundError:
            empty = build_intraday_overlays(symbol, tf, [])
            data = _serialize_json_safe(empty)
            return data if isinstance(data, dict) else {"result": data}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/intraday/{ticker}/microstructure")
    async def get_intraday_microstructure(ticker: str) -> dict[str, Any]:
        """Return spread bps, orderbook imbalance, tape buy pressure, and detected walls."""
        symbol = _validate_ticker(ticker, wide_feed=wide_feed)

        try:
            snapshot: Any = None
            if market_hub is not None and hasattr(market_hub, "get_microstructure"):
                try:
                    snapshot = await _maybe_await(market_hub.get_microstructure(symbol))
                except NotImplementedError:
                    snapshot = None

            if snapshot is None:
                from src.domain.microstructure import analyze_microstructure

                orderbook = await _maybe_await(market_hub.get_orderbook(symbol, depth=15))
                tape: list[Any] = []
                if hasattr(market_hub, "get_tape"):
                    raw_tape = await _maybe_await(market_hub.get_tape(symbol))
                    tape = list(raw_tape) if raw_tape else []
                snapshot = analyze_microstructure(orderbook, tape)

            data = _serialize_json_safe(snapshot)
            return data if isinstance(data, dict) else {"result": data}
        except HTTPException:
            raise
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail=f"Модуль микроструктуры недоступен: {redact_secrets(str(exc))}",
            ) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/risk/cooldown/reset")
    async def reset_anti_tilt_cooldown(body: CooldownResetRequest) -> dict[str, Any]:
        """Manually clear the anti-tilt cooldown with a mandatory audit reason."""
        reason = body.reason.strip()
        if len(reason) < 3:
            raise HTTPException(
                status_code=400,
                detail="Причина сброса паузы должна содержать минимум 3 символа.",
            )
        try:
            if not hasattr(order_service, "reset_cooldown"):
                raise HTTPException(
                    status_code=501,
                    detail="Функция сброса анти-тильт паузы недоступна.",
                )
            reset_result = await _maybe_await(order_service.reset_cooldown(reason))
            payload = _serialize_json_safe(reset_result)
            if not isinstance(payload, dict):
                payload = {}
            if "cooldown_active" not in payload and hasattr(order_service, "get_session_status"):
                status_obj = await _maybe_await(order_service.get_session_status())
                status_data = _serialize_json_safe(status_obj)
                if isinstance(status_data, dict):
                    payload = {**status_data, **payload}
            payload.setdefault(
                "audit_message",
                f"Анти-тильт пауза сброшена вручную. Причина: {reason}",
            )
            payload.setdefault("reset_reason", reason)
            return payload
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
