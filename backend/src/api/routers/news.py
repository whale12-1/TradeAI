"""FastAPI router for Stage 7 News Radar and Black-Box Recorder / Event-Study endpoints."""

from __future__ import annotations

import inspect
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from src.core.logging import redact_secrets


class UpdateNewsSourcesBatchRequest(BaseModel):
    """Request payload for Stage 30A batch source toggle and Telegram slug management."""

    toggles: dict[str, bool] = Field(default_factory=dict)
    add_telegram_slugs: list[str] = Field(default_factory=list)
    remove_telegram_slugs: list[str] = Field(default_factory=list)


class AddNewsSourceRequest(BaseModel):
    """Request payload for adding a custom RSS or Telegram web news source."""

    name: str = Field(min_length=1, max_length=160)
    source_type: str = Field(min_length=1, max_length=32)
    url: str = Field(min_length=1, max_length=1024)
    enabled: bool = True


class ToggleNewsSourceRequest(BaseModel):
    """Request payload for enabling or disabling a news source."""

    enabled: bool


class ToggleRecorderRequest(BaseModel):
    """Request payload for enabling or disabling Black-Box background recording."""

    enabled: bool


def _serialize_json_safe(value: Any) -> Any:
    """Recursively convert Decimals to strings and models/dataclasses to JSON-safe values."""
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


def _to_dict(obj: Any) -> dict[str, Any]:
    converted = _serialize_json_safe(obj)
    if isinstance(converted, dict):
        return converted
    return {"value": converted}


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _parse_iso_utc(raw: str | None, *, field_name: str, is_end: bool = False) -> datetime | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            suffix = "T23:59:59.999999+00:00" if is_end else "T00:00:00+00:00"
            return datetime.fromisoformat(text + suffix)
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Некорректный формат даты/времени для {field_name}: {redact_secrets(text)}",
        ) from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _get_labels_map(recorder: Any | None) -> dict[str, dict[str, Any]]:
    if recorder is None:
        return {}
    fn = getattr(recorder, "get_labels_map", None)
    if not callable(fn):
        return {}
    raw = fn()
    if not isinstance(raw, dict):
        return {}
    return {str(k): _to_dict(v) for k, v in raw.items() if isinstance(v, dict)}


def _enrich_news_items(
    raw_items: list[Any],
    labels_map: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in raw_items:
        data = _to_dict(item)
        item_id = str(data.get("id") or "")
        label = labels_map.get(item_id)
        if label:
            for key in (
                "price_t0",
                "ret_5m_pct",
                "ret_15m_pct",
                "ret_60m_pct",
                "vol_spike_15m",
                "labeled_status",
            ):
                if key in label:
                    data[key] = label[key]
        result.append(data)
    return result


def _enrich_markers(
    raw_markers: list[Any],
    labels_map: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for marker in raw_markers:
        data = _to_dict(marker)
        marker_id = str(data.get("id") or "")
        label = labels_map.get(marker_id)
        if label:
            if "ret_5m_pct" in label:
                data["ret_5m_pct"] = label["ret_5m_pct"]
            if "ret_15m_pct" in label:
                data["ret_15m_pct"] = label["ret_15m_pct"]
        result.append(data)
    return result


def create_news_router(
    news_radar: Any,
    recorder: Any,
    *,
    news_intelligence: Any | None = None,
    news_source_registry: Any | None = None,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing News Radar, Intelligence, and Black-Box APIs."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/news/stories")
    async def list_news_stories(
        ticker: str | None = Query(default=None),
        only_my_tickers: bool = Query(default=False),
        verification_status: str | None = Query(default=None),
        hide_rumors: bool = Query(default=False),
        event_type: str | None = Query(default=None),
        min_impact: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        if news_intelligence is None:
            raise HTTPException(status_code=503, detail="Модуль News Intelligence недоступен.")
        parsed_min_impact: Decimal | None = None
        if min_impact is not None and min_impact.strip():
            try:
                parsed_min_impact = Decimal(min_impact.strip().replace(",", "."))
                if not parsed_min_impact.is_finite():
                    raise ValueError("min_impact must be finite")
            except (InvalidOperation, ValueError):
                raise HTTPException(
                    status_code=422, detail="Некорректное значение min_impact."
                ) from None
        try:
            result = news_intelligence.list_stories(
                ticker=ticker,
                only_my_tickers=only_my_tickers,
                verification_status=verification_status,
                hide_rumors=hide_rumors,
                event_type=event_type,
                min_impact=parsed_min_impact,
                limit=limit,
                offset=offset,
            )
            return _to_dict(result)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/news")
    async def list_news(
        ticker: str | None = Query(default=None),
        shock_level: str | None = Query(default=None),
        category: str | None = Query(default=None),
        hours: int | None = Query(default=None, ge=1, le=24 * 365),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        if news_radar is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        clean_ticker = ticker.strip().upper().lstrip("@") if ticker and ticker.strip() else None
        clean_shock = shock_level.strip().upper() if shock_level and shock_level.strip() else None
        clean_cat = category.strip().lower() if category and category.strip() else None
        try:
            raw_items = list(
                news_radar.list_news(
                    ticker=clean_ticker,
                    shock_level=clean_shock,
                    category=clean_cat,
                    hours=hours,
                    limit=limit,
                )
            )
            labels_map = _get_labels_map(recorder)
            items = _enrich_news_items(raw_items, labels_map)
            return {"items": items, "count": len(items)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/news/chart-markers/{ticker}")
    async def get_chart_markers(
        ticker: str,
        from_ts: str | None = Query(default=None),
        to_ts: str | None = Query(default=None),
        limit: int = Query(default=60, ge=1, le=500),
    ) -> dict[str, Any]:
        if news_radar is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        clean_ticker = ticker.strip().upper().lstrip("@")
        if not clean_ticker:
            raise HTTPException(status_code=400, detail="Тикер не может быть пустым.")
        from_dt = _parse_iso_utc(from_ts, field_name="from_ts", is_end=False)
        to_dt = _parse_iso_utc(to_ts, field_name="to_ts", is_end=True)
        try:
            raw_markers = list(
                news_radar.get_chart_markers(
                    clean_ticker,
                    from_ts=from_dt,
                    to_ts=to_dt,
                    limit=limit,
                )
            )
            labels_map = _get_labels_map(recorder)
            markers = _enrich_markers(raw_markers, labels_map)
            return {"ticker": clean_ticker, "markers": markers, "count": len(markers)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/news/refresh")
    async def refresh_news() -> dict[str, Any]:
        if news_radar is None and news_intelligence is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        try:
            refresh_result: Any = {}
            if news_radar is not None:
                refresh_result = _serialize_json_safe(await _maybe_await(news_radar.refresh_now()))
            intel_result: Any = None
            if news_intelligence is not None:
                intel_result = _serialize_json_safe(
                    await _maybe_await(news_intelligence.refresh_now())
                )
            recorded = 0
            labeling: dict[str, Any] | None = None
            if recorder is not None and news_radar is not None:
                recent_items = list(news_radar.list_news(limit=200))
                record_fn = getattr(recorder, "record_news_events_batch", None)
                if callable(record_fn) and recent_items:
                    recorded = int(record_fn(recent_items) or 0)
                label_fn = getattr(recorder, "run_event_study_labeler", None)
                if callable(label_fn):
                    raw_label = label_fn()
                    labeling = _to_dict(raw_label) if raw_label is not None else None
            payload: dict[str, Any] = {}
            if isinstance(refresh_result, dict):
                payload.update(refresh_result)
            payload["refresh"] = refresh_result
            if intel_result is not None:
                payload["intelligence"] = intel_result
                if isinstance(intel_result, dict) and "source_statuses" in intel_result:
                    payload["source_statuses"] = intel_result["source_statuses"]
            payload["recorded"] = recorded
            payload["labeling"] = labeling
            return payload
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/news/seed-demo")
    async def seed_demo_news() -> dict[str, Any]:
        if news_radar is None and news_intelligence is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        try:
            seed_result: Any = {}
            items: list[Any] = []
            if news_radar is not None:
                seed_result = _serialize_json_safe(news_radar.seed_demo_news())
                items = list(news_radar.list_news(limit=200))
            intel_seed: Any = None
            if news_intelligence is not None:
                intel_seed = _serialize_json_safe(news_intelligence.seed_demo_stories())
            recorded = 0
            labeling: dict[str, Any] | None = None
            stats: dict[str, Any] | None = None
            if recorder is not None:
                record_fn = getattr(recorder, "record_news_events_batch", None)
                if callable(record_fn) and items:
                    recorded = int(record_fn(items) or 0)
                label_fn = getattr(recorder, "run_event_study_labeler", None)
                if callable(label_fn):
                    raw_label = label_fn()
                    labeling = _to_dict(raw_label) if raw_label is not None else None
                stats_fn = getattr(recorder, "get_stats", None)
                if callable(stats_fn):
                    stats = _to_dict(stats_fn())
            payload: dict[str, Any] = {}
            if isinstance(seed_result, dict):
                payload.update(seed_result)
            payload["seed"] = seed_result
            if intel_seed is not None:
                payload["intelligence_seed"] = intel_seed
            payload["recorded"] = recorded
            payload["labeling"] = labeling
            payload["stats"] = stats
            payload["items_count"] = len(items)
            return payload
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/news/sources")
    async def list_sources() -> dict[str, Any]:
        if news_source_registry is not None:
            try:
                sources = [_to_dict(src) for src in news_source_registry.list_sources()]
                return {"sources": sources, "count": len(sources)}
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None
        if news_radar is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        try:
            sources = [_to_dict(src) for src in news_radar.list_sources()]
            return {"sources": sources, "count": len(sources)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.put("/news/sources")
    async def update_sources_batch(body: UpdateNewsSourcesBatchRequest) -> dict[str, Any]:
        if news_source_registry is None:
            raise HTTPException(status_code=503, detail="Модуль News Intelligence недоступен.")
        try:
            updated = news_source_registry.update_sources(
                toggles=body.toggles,
                add_telegram_slugs=body.add_telegram_slugs,
                remove_telegram_slugs=body.remove_telegram_slugs,
            )
            sources = [_to_dict(src) for src in updated]
            return {"sources": sources, "count": len(sources)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/news/sources")
    async def add_source(body: AddNewsSourceRequest) -> dict[str, Any]:
        if news_radar is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        try:
            created = news_radar.add_source(
                name=body.name.strip(),
                source_type=body.source_type.strip(),
                url=body.url.strip(),
                enabled=body.enabled,
            )
            return _to_dict(created)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.put("/news/sources/{source_id}")
    async def toggle_source(source_id: str, body: ToggleNewsSourceRequest) -> dict[str, Any]:
        if news_radar is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        try:
            updated = news_radar.toggle_source(source_id, body.enabled)
            return _to_dict(updated)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Источник новостей '{redact_secrets(source_id)}' не найден.",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.delete("/news/sources/{source_id}")
    async def delete_source(source_id: str) -> dict[str, Any]:
        if news_radar is None:
            raise HTTPException(status_code=503, detail="Модуль News Radar недоступен.")
        try:
            news_radar.delete_source(source_id)
            return {"deleted": True, "id": source_id}
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Источник новостей '{redact_secrets(source_id)}' не найден.",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/recorder/status")
    async def get_recorder_status() -> dict[str, Any]:
        if recorder is None:
            raise HTTPException(status_code=503, detail="Модуль Black-Box Recorder недоступен.")
        try:
            return _to_dict(recorder.get_stats())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/recorder/toggle")
    async def toggle_recorder(body: ToggleRecorderRequest) -> dict[str, Any]:
        if recorder is None:
            raise HTTPException(status_code=503, detail="Модуль Black-Box Recorder недоступен.")
        try:
            result = recorder.set_enabled(body.enabled)
            return _to_dict(result)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/recorder/label-now")
    async def label_now() -> dict[str, Any]:
        if recorder is None:
            raise HTTPException(status_code=503, detail="Модуль Black-Box Recorder недоступен.")
        try:
            label_result = _to_dict(recorder.run_event_study_labeler())
            stats = _to_dict(recorder.get_stats())
            return {**label_result, "result": label_result, "stats": stats}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
