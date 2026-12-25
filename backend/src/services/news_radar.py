"""Application service for MOEX News Radar ingestion, deduplication, and shock queries."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.db.market_store import MarketStore
from src.db.sqlite import NewsItemRecord, NewsSourceRecord, utc_now
from src.domain.models import Candle, Timeframe
from src.news.classifier import classify_news, classify_with_optional_llm
from src.news.processor import (
    build_dedup_key,
    extract_tickers,
    is_duplicate_news,
    normalize_text,
)
from src.news.sources import (
    BUILTIN_SOURCES,
    RawNewsItem,
    fetch_source,
    validate_news_source_url,
)

logger = logging.getLogger(__name__)

_DEDUP_WINDOW_HOURS = 6.0
_QUANT_PCT = Decimal("0.01")
_QUANT_PRICE = Decimal("0.0001")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _format_decimal_pct(val: Decimal) -> str:
    return format(val.quantize(_QUANT_PCT), "f")


def _format_decimal_price(val: Decimal) -> str:
    normalized = val.quantize(_QUANT_PRICE).normalize()
    if normalized == 0:
        return "0.00"
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return format(val.quantize(_QUANT_PCT), "f")
    return format(normalized, "f")


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _json_loads_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return loaded if isinstance(loaded, list) else []


class NewsSourceRef(BaseModel):
    """Reference to a source that published or reposted a news item."""

    source_name: str
    url: str = ""
    ts_published_utc: datetime


class NewsSourceView(BaseModel):
    """API view of a configured news source."""

    id: str
    name: str
    source_type: str
    url: str
    enabled: bool
    is_builtin: bool
    last_fetched_at: datetime | None = None
    last_error: str | None = None
    items_count: int = 0
    created_at: datetime


class NewsItemView(BaseModel):
    """API view of a deduplicated, classified news item with optional event-study metrics."""

    id: str
    title: str
    summary: str
    url: str
    primary_source: str
    sources_list: list[NewsSourceRef] = Field(default_factory=list)
    repost_count: int = 1
    tickers: list[str] = Field(default_factory=list)
    category: str
    sentiment: str
    impact_score: int
    shock_level: str
    trigger_phrases: list[str] = Field(default_factory=list)
    classified_by: str = "rules"
    ts_published_utc: datetime
    ts_received_utc: datetime
    price_t0: str | None = None
    ret_5m_pct: str | None = None
    ret_15m_pct: str | None = None
    ret_60m_pct: str | None = None
    labeled_status: str | None = None


class ActiveNewsShock(BaseModel):
    """Fresh HIGH-impact news shock impacting a ticker (or MACRO/IMOEXF)."""

    id: str
    title: str
    sentiment: str
    impact_score: int
    shock_level: str
    minutes_ago: int
    category: str
    tickers: list[str] = Field(default_factory=list)
    primary_source: str
    url: str
    ts_published_utc: datetime


class NewsChartMarker(BaseModel):
    """Compact news marker formatted for TradingView lightweight-charts overlays."""

    id: str
    ts: datetime
    time_unix: int
    title: str
    category: str
    sentiment: str
    impact_score: int
    shock_level: str
    repost_count: int
    primary_source: str
    tickers: list[str] = Field(default_factory=list)
    url: str
    ret_5m_pct: str | None = None
    ret_15m_pct: str | None = None


def _source_to_view(row: NewsSourceRecord) -> NewsSourceView:
    return NewsSourceView(
        id=row.id,
        name=row.name,
        source_type=row.source_type,
        url=row.url,
        enabled=bool(row.enabled),
        is_builtin=bool(row.is_builtin),
        last_fetched_at=_ensure_utc(row.last_fetched_at) if row.last_fetched_at else None,
        last_error=row.last_error,
        items_count=int(row.items_count),
        created_at=_ensure_utc(row.created_at),
    )


def _deserialize_sources(raw_json: str | None) -> list[NewsSourceRef]:
    refs: list[NewsSourceRef] = []
    for entry in _json_loads_list(raw_json):
        if not isinstance(entry, dict):
            continue
        source_name = str(entry.get("source_name", "")).strip()
        if not source_name:
            continue
        url = str(entry.get("url", "")).strip()
        ts_raw = str(entry.get("ts_published_utc", "")).strip()
        try:
            iso = ts_raw[:-1] + "+00:00" if ts_raw.endswith("Z") else ts_raw
            ts_dt = _ensure_utc(datetime.fromisoformat(iso))
        except ValueError:
            ts_dt = utc_now()
        refs.append(NewsSourceRef(source_name=source_name, url=url, ts_published_utc=ts_dt))
    return refs


def _serialize_sources(refs: list[NewsSourceRef]) -> str:
    return _json_dumps(
        [
            {
                "source_name": ref.source_name,
                "url": ref.url,
                "ts_published_utc": _ensure_utc(ref.ts_published_utc).isoformat(),
            }
            for ref in refs
        ]
    )


def _record_to_view(row: NewsItemRecord) -> NewsItemView:
    sources = _deserialize_sources(row.sources_json)
    tickers = [str(t).upper() for t in _json_loads_list(row.tickers_json) if str(t).strip()]
    triggers = [str(p) for p in _json_loads_list(row.trigger_phrases_json) if str(p).strip()]
    return NewsItemView(
        id=row.id,
        title=row.title,
        summary=row.summary,
        url=row.url,
        primary_source=row.primary_source,
        sources_list=sources,
        repost_count=int(row.repost_count),
        tickers=tickers,
        category=row.category,
        sentiment=row.sentiment,
        impact_score=int(row.impact_score),
        shock_level=row.shock_level,
        trigger_phrases=triggers,
        classified_by=row.classified_by,
        ts_published_utc=_ensure_utc(row.ts_published_utc),
        ts_received_utc=_ensure_utc(row.ts_received_utc),
    )


class NewsRadarService:
    """Orchestrates news source CRUD, async polling, deduplication, and chart/shock queries."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        market_store: MarketStore | None = None,
        moex_base_url: str | None = None,
        poll_interval_sec: float = 120.0,
        on_new_item: Callable[[NewsItemView], Any] | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        resolve_dns_on_add: bool = True,
        is_enabled_check: Callable[[], bool] | None = None,
        llm_caller_provider: Callable[[], Callable[[str], Awaitable[str]] | None] | None = None,
        llm_timeout_sec: float = 4.0,
    ) -> None:
        self._llm_caller_provider = llm_caller_provider
        self._llm_timeout_sec = max(0.5, float(llm_timeout_sec))
        self._session_factory = session_factory
        self._market_store = market_store
        self._moex_base_url = moex_base_url
        self._poll_interval_sec = max(10.0, float(poll_interval_sec))
        self._on_new_item = on_new_item
        self._http_transport = http_transport
        self._resolve_dns_on_add = resolve_dns_on_add
        self._is_enabled_check = is_enabled_check
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    async def start(self) -> None:
        """Ensure built-in sources exist and start the periodic background polling loop."""
        self.ensure_builtin_sources()
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._poll_loop(), name="news-radar-poller")

    async def stop(self) -> None:
        """Stop the background polling loop cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._stop_event = None

    async def _poll_loop(self) -> None:
        assert self._stop_event is not None
        try:
            # Give FastAPI + desktop shell a brief grace window to render instantly on startup.
            await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
            return
        except TimeoutError:
            pass
        while not self._stop_event.is_set():
            try:
                if self._is_enabled_check is None or self._is_enabled_check():
                    await self.refresh_now()
            except Exception as exc:  # noqa: BLE001
                logger.warning("NewsRadar poll cycle failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval_sec)
                break
            except TimeoutError:
                continue

    def ensure_builtin_sources(self) -> None:
        """Seed built-in Russian official news sources idempotently."""
        with self._session_factory() as session:
            existing_ids = {
                row[0] for row in session.execute(select(NewsSourceRecord.id)).fetchall()
            }
            added = 0
            for spec in BUILTIN_SOURCES:
                if spec.id in existing_ids:
                    continue
                session.add(
                    NewsSourceRecord(
                        id=spec.id,
                        name=spec.name,
                        source_type=spec.source_type,
                        url=spec.url,
                        enabled=True,
                        is_builtin=True,
                        items_count=0,
                        created_at=utc_now(),
                    )
                )
                added += 1
            if added:
                session.commit()

    def list_sources(self) -> list[NewsSourceView]:
        """Return all configured news sources ordered built-in first, then by name."""
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NewsSourceRecord).order_by(
                        NewsSourceRecord.is_builtin.desc(),
                        NewsSourceRecord.name.asc(),
                    )
                )
                .scalars()
                .all()
            )
            return [_source_to_view(row) for row in rows]

    def add_source(
        self,
        *,
        name: str,
        source_type: str,
        url: str,
        enabled: bool = True,
    ) -> NewsSourceView:
        """Validate URL against SSRF and persist a new custom news source."""
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Source name cannot be empty.")
        norm_type = source_type.strip().lower()
        normalized_url = validate_news_source_url(
            url,
            norm_type,
            resolve_dns=self._resolve_dns_on_add,
        )
        source_id = f"src-{uuid4().hex[:12]}"
        with self._session_factory() as session:
            record = NewsSourceRecord(
                id=source_id,
                name=clean_name[:160],
                source_type=norm_type,
                url=normalized_url,
                enabled=bool(enabled),
                is_builtin=False,
                items_count=0,
                created_at=utc_now(),
            )
            session.add(record)
            session.commit()
            session.refresh(record)
            return _source_to_view(record)

    def toggle_source(self, source_id: str, enabled: bool) -> NewsSourceView:
        """Enable or disable a configured news source."""
        with self._session_factory() as session:
            record = session.get(NewsSourceRecord, source_id)
            if record is None:
                raise KeyError(f"News source not found: {source_id}")
            record.enabled = bool(enabled)
            session.commit()
            session.refresh(record)
            return _source_to_view(record)

    def delete_source(self, source_id: str) -> None:
        """Delete a custom news source. Built-in sources cannot be deleted."""
        with self._session_factory() as session:
            record = session.get(NewsSourceRecord, source_id)
            if record is None:
                raise KeyError(f"News source not found: {source_id}")
            if record.is_builtin:
                raise ValueError("Built-in news sources cannot be deleted; disable instead.")
            session.delete(record)
            session.commit()

    def _emit_new_item(self, view: NewsItemView) -> None:
        if self._on_new_item is None:
            return
        try:
            self._on_new_item(view)
        except Exception as exc:  # noqa: BLE001
            logger.warning("NewsRadar on_new_item callback failed: %s", type(exc).__name__)

    def ingest_raw_items(
        self,
        items: list[RawNewsItem],
        *,
        received_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Deduplicate, classify, persist, and broadcast a batch of raw news items."""
        if not items:
            return {
                "ingested": 0,
                "inserted": 0,
                "merged_reposts": 0,
                "skipped_existing": 0,
            }

        now_recv = _ensure_utc(received_at) if received_at is not None else utc_now()
        min_ts = min(_ensure_utc(it.ts_published_utc) for it in items) - timedelta(
            hours=_DEDUP_WINDOW_HOURS
        )
        max_ts = max(_ensure_utc(it.ts_published_utc) for it in items) + timedelta(
            hours=_DEDUP_WINDOW_HOURS
        )

        inserted = 0
        merged_reposts = 0
        skipped_existing = 0
        emitted_views: list[NewsItemView] = []
        inserted_ids: list[str] = []

        with self._session_factory() as session:
            # Load candidate records inside the sliding window spanning this batch.
            candidates: list[NewsItemRecord] = list(
                session.execute(
                    select(NewsItemRecord)
                    .where(
                        NewsItemRecord.ts_published_utc >= min_ts,
                        NewsItemRecord.ts_published_utc <= max_ts,
                    )
                    .order_by(NewsItemRecord.ts_published_utc.asc())
                )
                .scalars()
                .all()
            )

            for raw in items:
                title = raw.title.strip()
                if not title:
                    skipped_existing += 1
                    continue
                summary = raw.summary.strip()
                url = raw.url.strip()
                source_name = raw.source_name.strip() or "Unknown"
                ts_pub = _ensure_utc(raw.ts_published_utc)
                tickers = extract_tickers(title, summary)
                norm = normalize_text(f"{title} {summary}")
                dedup_key = build_dedup_key(norm)

                matched: NewsItemRecord | None = None
                for cand in candidates:
                    cand_tickers = [
                        str(t).upper()
                        for t in _json_loads_list(cand.tickers_json)
                        if str(t).strip()
                    ]
                    cand_ts = _ensure_utc(cand.ts_published_utc)
                    if (
                        cand.dedup_key == dedup_key
                        and abs((ts_pub - cand_ts).total_seconds()) <= _DEDUP_WINDOW_HOURS * 3600.0
                    ):
                        matched = cand
                        break
                    if is_duplicate_news(
                        title,
                        summary,
                        tickers,
                        ts_pub,
                        cand.title,
                        cand.summary,
                        cand_tickers,
                        cand_ts,
                        window_hours=_DEDUP_WINDOW_HOURS,
                    ):
                        matched = cand
                        break

                if matched is not None:
                    existing_refs = _deserialize_sources(matched.sources_json)
                    already_seen = any(
                        ref.source_name.casefold() == source_name.casefold()
                        and (ref.url == url or not url or not ref.url)
                        for ref in existing_refs
                    )
                    if already_seen:
                        skipped_existing += 1
                        continue

                    existing_refs.append(
                        NewsSourceRef(
                            source_name=source_name,
                            url=url,
                            ts_published_utc=ts_pub,
                        )
                    )
                    existing_refs.sort(key=lambda r: _ensure_utc(r.ts_published_utc))
                    matched.sources_json = _serialize_sources(existing_refs)
                    matched.repost_count = len(existing_refs)

                    existing_tickers = [
                        str(t).upper()
                        for t in _json_loads_list(matched.tickers_json)
                        if str(t).strip()
                    ]
                    merged_tickers = list(dict.fromkeys([*existing_tickers, *tickers]))
                    matched.tickers_json = _json_dumps(merged_tickers)

                    matched_ts = _ensure_utc(matched.ts_published_utc)
                    if ts_pub < matched_ts:
                        matched.ts_published_utc = ts_pub
                        matched.primary_source = source_name
                        if url:
                            matched.url = url
                    matched_recv = _ensure_utc(matched.ts_received_utc)
                    if now_recv < matched_recv:
                        matched.ts_received_utc = now_recv
                    if len(summary) > len(matched.summary):
                        matched.summary = summary

                    session.flush()
                    merged_reposts += 1
                    emitted_views.append(_record_to_view(matched))
                    continue

                classification = classify_news(title, summary)
                initial_refs = [
                    NewsSourceRef(
                        source_name=source_name,
                        url=url,
                        ts_published_utc=ts_pub,
                    )
                ]
                record = NewsItemRecord(
                    id=f"news-{uuid4().hex[:16]}",
                    dedup_key=dedup_key,
                    title=title,
                    summary=summary,
                    url=url,
                    primary_source=source_name,
                    sources_json=_serialize_sources(initial_refs),
                    repost_count=1,
                    tickers_json=_json_dumps(tickers),
                    category=classification.category,
                    sentiment=classification.sentiment,
                    impact_score=classification.impact_score,
                    shock_level=classification.shock_level,
                    trigger_phrases_json=_json_dumps(classification.trigger_phrases),
                    classified_by=classification.classified_by,
                    ts_published_utc=ts_pub,
                    ts_received_utc=now_recv,
                )
                session.add(record)
                session.flush()
                candidates.append(record)
                inserted += 1
                inserted_ids.append(record.id)
                emitted_views.append(_record_to_view(record))

            session.commit()

        for view in emitted_views:
            self._emit_new_item(view)

        return {
            "ingested": len(items),
            "inserted": inserted,
            "merged_reposts": merged_reposts,
            "skipped_existing": skipped_existing,
            "inserted_ids": inserted_ids,
        }

    async def refine_with_llm(self, news_ids: list[str]) -> int:
        """Optionally refine rule-based classification via LLM with hard timeout + fallback."""
        if self._llm_caller_provider is None or not news_ids:
            return 0
        try:
            caller = self._llm_caller_provider()
        except Exception:  # noqa: BLE001
            return 0
        if caller is None:
            return 0
        refined = 0
        for news_id in news_ids[:10]:
            with self._session_factory() as session:
                row = session.get(NewsItemRecord, news_id)
                if row is None:
                    continue
                title, summary = row.title, row.summary
            result = await classify_with_optional_llm(
                title, summary, llm_caller=caller, timeout=self._llm_timeout_sec
            )
            if result.classified_by != "llm":
                continue
            with self._session_factory() as session:
                row = session.get(NewsItemRecord, news_id)
                if row is None:
                    continue
                row.category = result.category
                row.sentiment = result.sentiment
                row.impact_score = result.impact_score
                row.shock_level = result.shock_level
                row.trigger_phrases_json = _json_dumps(result.trigger_phrases)
                row.classified_by = "llm"
                session.commit()
                refined += 1
        return refined

    async def refresh_now(self) -> dict[str, Any]:
        """Fetch all enabled sources, update source metadata, and ingest parsed items."""
        self.ensure_builtin_sources()
        with self._session_factory() as session:
            enabled_sources = list(
                session.execute(select(NewsSourceRecord).where(NewsSourceRecord.enabled.is_(True)))
                .scalars()
                .all()
            )
            source_specs = [(row.id, row.name, row.source_type, row.url) for row in enabled_sources]

        total_fetched = 0
        total_inserted = 0
        total_merged = 0
        errors: dict[str, str] = {}

        client_kwargs: dict[str, Any] = {
            "verify": create_ssl_context(),
            "timeout": 8.0,
            "headers": {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36 TradeCursor/1.0"
                ),
                "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
            },
        }
        if self._http_transport is not None:
            client_kwargs["transport"] = self._http_transport
        else:
            probe_url = source_specs[0][3] if source_specs else f"{self._moex_base_url}/iss"
            client_kwargs.update(outbound_proxy_kwargs(probe_url))

        async with httpx.AsyncClient(**client_kwargs) as client:
            for src_id, src_name, src_type, src_url in source_specs:
                fetched_at = utc_now()
                try:
                    raw_items = await fetch_source(
                        src_type,
                        src_url,
                        src_name,
                        client=client,
                        moex_base_url=self._moex_base_url,
                        resolve_dns=self._http_transport is None and self._resolve_dns_on_add,
                    )
                    stats = self.ingest_raw_items(raw_items, received_at=fetched_at)
                    total_fetched += len(raw_items)
                    total_inserted += int(stats["inserted"])
                    total_merged += int(stats["merged_reposts"])
                    await self.refine_with_llm(list(stats.get("inserted_ids") or []))
                    with self._session_factory() as session:
                        row = session.get(NewsSourceRecord, src_id)
                        if row is not None:
                            row.last_fetched_at = fetched_at
                            row.last_error = None
                            row.items_count = len(raw_items)
                            session.commit()
                except Exception as exc:  # noqa: BLE001
                    err_msg = f"{type(exc).__name__}: {str(exc)[:240]}"
                    errors[src_id] = err_msg
                    if "e-disclosure" in src_url.lower() and "403" in err_msg:
                        logger.debug(
                            "News source '%s' returned 403 (bot protection): %s", src_id, err_msg
                        )
                    else:
                        logger.warning("News source '%s' fetch error: %s", src_id, err_msg)
                    with self._session_factory() as session:
                        row = session.get(NewsSourceRecord, src_id)
                        if row is not None:
                            row.last_fetched_at = fetched_at
                            row.last_error = err_msg
                            session.commit()

        return {
            "sources_checked": len(source_specs),
            "fetched": total_fetched,
            "inserted": total_inserted,
            "merged_reposts": total_merged,
            "errors": errors,
        }

    def _pick_historical_anchor(self, ticker: str, offset_from_end: int) -> datetime | None:
        if self._market_store is None:
            return None
        try:
            candles = self._market_store.get_candles(ticker, Timeframe.M1, limit=400)
        except Exception:  # noqa: BLE001
            return None
        if len(candles) >= offset_from_end + 65:
            return _ensure_utc(candles[-(offset_from_end + 65)].ts)
        return None

    def seed_demo_news(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        """Seed realistic MOEX demo news including a 3-source repost and fresh HIGH shock."""
        self.ensure_builtin_sources()
        ref_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()

        # Anchor historical items to real 1m candles so T+5m/15m/60m compute real returns.
        sber_hist = self._pick_historical_anchor("SBER", 30) or (
            ref_now - timedelta(hours=3, minutes=20)
        )
        lkoh_hist = self._pick_historical_anchor("LKOH", 90) or (
            ref_now - timedelta(hours=5, minutes=10)
        )
        plzl_hist = self._pick_historical_anchor("PLZL", 150) or (
            ref_now - timedelta(hours=8, minutes=30)
        )
        gazp_hist = self._pick_historical_anchor("GAZP", 180) or (
            ref_now - timedelta(hours=11, minutes=40)
        )

        # Keep repost timestamps closely clustered within 10 minutes (< 6h window).
        fresh_sber_ts = ref_now - timedelta(minutes=11)
        demo_items: list[RawNewsItem] = [
            # Triple repost across 3 independent channels -> repost_count = 3
            RawNewsItem(
                title="Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию по итогам года",
                summary=(
                    "Наблюдательный совет Сбербанка рекомендовал направить на дивиденды "
                    "35,2 руб. на обыкновенную и привилегированную акцию. Выплата станет "
                    "рекордной в истории банка."
                ),
                url="https://www.moex.com/n900101",
                source_name="MOEX ISS — Новости",
                ts_published_utc=fresh_sber_ts - timedelta(minutes=2),
            ),
            RawNewsItem(
                title="Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию по итогам года",
                summary=(
                    "ЦРКИ раскрытие: Наблюдательный совет Сбербанка рекомендовал направить "
                    "на дивиденды 35,2 руб. на обыкновенную и привилегированную акцию."
                ),
                url="https://www.e-disclosure.ru/portal/event.aspx?EventId=DEMO900101",
                source_name="ЦРКИ e-disclosure.ru",
                ts_published_utc=fresh_sber_ts,
            ),
            RawNewsItem(
                title="Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию по итогам года",
                summary=(
                    "Наблюдательный совет Сбербанка рекомендовал рекордные дивиденды 35,2 руб. "
                    "на акцию по итогам года. #SBER"
                ),
                url="https://t.me/s/market_pulse/10421",
                source_name="t.me/market_pulse",
                ts_published_utc=fresh_sber_ts + timedelta(minutes=1),
            ),
            # Fresh MACRO / IMOEXF news (cbr rate decision)
            RawNewsItem(
                title="ЦБ РФ сохранил жесткий сигнал по ключевой ставке на фоне ускорения инфляции",
                summary=(
                    "Банк России указал на сохранение проинфляционных рисков и допустил "
                    "дополнительное повышение ключевой ставки на ближайшем заседании. "
                    "Заявление влияет на динамику индекса МосБиржи IMOEXF."
                ),
                url="https://www.cbr.ru/press/PR/?file=DEMO_CBR_RATE",
                source_name="ЦБ РФ — Пресс-релизы",
                ts_published_utc=ref_now - timedelta(minutes=26),
            ),
            # T-Technologies (T) earnings
            RawNewsItem(
                title="Т-Технологии увеличили чистую прибыль по МСФО выше ожиданий рынка",
                summary=(
                    "Группа Т-Технологии (Т-Банк) представила финансовые результаты по МСФО: "
                    "рост чистой прибыли и выручки превысил консенсус-прогноз аналитиков."
                ),
                url="https://www.e-disclosure.ru/portal/event.aspx?EventId=DEMO900105",
                source_name="ЦРКИ e-disclosure.ru",
                ts_published_utc=ref_now - timedelta(minutes=75),
            ),
            # Historical candle-anchored items for event-study T+5m / T+15m / T+60m
            RawNewsItem(
                title="Сбербанк опубликовал сильную отчетность РСБУ: рост чистой прибыли",
                summary=(
                    "Сбербанк отчитался по РСБУ за месяц, показав уверенный рост чистого "
                    "процентного дохода и чистой прибыли выше ожиданий."
                ),
                url="https://www.moex.com/n900090",
                source_name="MOEX ISS — Новости",
                ts_published_utc=sber_hist,
            ),
            RawNewsItem(
                title="ЛУКОЙЛ утвердил программу обратного выкупа акций и дивидендные ориентиры",
                summary=(
                    "Совет директоров ЛУКОЙЛа обсудил байбэк акций и подтвердил приверженность "
                    "дивидендной политике при текущей конъюнктуре рынка нефти."
                ),
                url="https://www.e-disclosure.ru/portal/event.aspx?EventId=DEMO900084",
                source_name="ЦРКИ e-disclosure.ru",
                ts_published_utc=lkoh_hist,
            ),
            RawNewsItem(
                title="Полюс обновил рекордную выручку по МСФО на фоне высоких цен на золото",
                summary=(
                    "Золотодобывающая компания Полюс опубликовала отчетность по МСФО: "
                    "выручка и EBITDA обновили исторический максимум."
                ),
                url="https://www.moex.com/n900077",
                source_name="MOEX ISS — Новости",
                ts_published_utc=plzl_hist,
            ),
            RawNewsItem(
                title="Газпром предупредил о росте налоговой нагрузки и экспортных пошлин",
                summary=(
                    "В отчетности Газпрома отмечено давление на свободный денежный поток "
                    "из-за дополнительных налогов и снижения экспортной выручки."
                ),
                url="https://www.e-disclosure.ru/portal/event.aspx?EventId=DEMO900062",
                source_name="ЦРКИ e-disclosure.ru",
                ts_published_utc=gazp_hist,
            ),
        ]

        return self.ingest_raw_items(demo_items, received_at=ref_now)

    def _compute_event_study_metrics(
        self,
        view: NewsItemView,
        candle_cache: dict[str, list[Candle]],
    ) -> None:
        if self._market_store is None:
            return
        primary_ticker = next((t for t in view.tickers if t != "MACRO"), None)
        if not primary_ticker:
            view.labeled_status = "UNLABELED"
            return

        if primary_ticker not in candle_cache:
            try:
                candle_cache[primary_ticker] = self._market_store.get_candles(
                    primary_ticker,
                    Timeframe.M1,
                    limit=500,
                )
            except Exception:  # noqa: BLE001
                candle_cache[primary_ticker] = []

        candles = candle_cache[primary_ticker]
        if not candles:
            view.labeled_status = "UNLABELED"
            return

        t0 = _ensure_utc(view.ts_published_utc)
        # Find nearest candle at or immediately before t0 (within 10 minutes) or right after.
        base_candle: Candle | None = None
        for c in candles:
            cts = _ensure_utc(c.ts)
            if cts <= t0:
                base_candle = c
            else:
                stale_base = base_candle is None or (t0 - _ensure_utc(base_candle.ts)) > timedelta(
                    minutes=10
                )
                if stale_base and (cts - t0) <= timedelta(minutes=10):
                    base_candle = c
                break

        if base_candle is None or (t0 - _ensure_utc(base_candle.ts)) > timedelta(minutes=10):
            view.labeled_status = "UNLABELED"
            return

        p0 = base_candle.close
        if p0 <= 0:
            view.labeled_status = "UNLABELED"
            return

        view.price_t0 = _format_decimal_price(p0)
        base_ts = _ensure_utc(base_candle.ts)

        def _ret_at(minutes: int) -> str | None:
            target_ts = base_ts + timedelta(minutes=minutes)
            for c in candles:
                cts = _ensure_utc(c.ts)
                if cts >= target_ts and (cts - target_ts) <= timedelta(minutes=15):
                    pct = ((c.close - p0) / p0) * Decimal("100")
                    return _format_decimal_pct(pct)
            return None

        view.ret_5m_pct = _ret_at(5)
        view.ret_15m_pct = _ret_at(15)
        view.ret_60m_pct = _ret_at(60)
        view.labeled_status = (
            "LABELED"
            if any(v is not None for v in (view.ret_5m_pct, view.ret_15m_pct, view.ret_60m_pct))
            else "PENDING"
        )

    def list_news(
        self,
        *,
        ticker: str | None = None,
        shock_level: str | None = None,
        category: str | None = None,
        hours: int | None = None,
        limit: int = 100,
    ) -> list[NewsItemView]:
        """List stored news items with optional ticker, shock, category, and time filters."""
        norm_ticker = ticker.upper().strip() if ticker else None
        norm_shock = shock_level.upper().strip() if shock_level else None
        norm_category = category.upper().strip() if category else None
        max_items = max(1, min(limit, 500))

        with self._session_factory() as session:
            stmt = select(NewsItemRecord).order_by(NewsItemRecord.ts_published_utc.desc())
            if norm_shock:
                stmt = stmt.where(NewsItemRecord.shock_level == norm_shock)
            if norm_category:
                stmt = stmt.where(NewsItemRecord.category == norm_category)
            if hours is not None and hours > 0:
                cutoff = utc_now() - timedelta(hours=hours)
                stmt = stmt.where(NewsItemRecord.ts_published_utc >= cutoff)
            rows = session.execute(stmt).scalars().all()

        results: list[NewsItemView] = []
        candle_cache: dict[str, list[Candle]] = {}
        for row in rows:
            view = _record_to_view(row)
            if norm_ticker and norm_ticker not in view.tickers:
                continue
            self._compute_event_study_metrics(view, candle_cache)
            results.append(view)
            if len(results) >= max_items:
                break
        return results

    def get_active_shock(
        self,
        ticker: str,
        *,
        window_minutes: int = 30,
        now_utc: datetime | None = None,
    ) -> ActiveNewsShock | None:
        """Return the highest-impact fresh HIGH shock for ``ticker`` or ``MACRO``."""
        norm_ticker = ticker.upper().strip()
        if not norm_ticker:
            return None
        ref_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        cutoff = ref_now - timedelta(minutes=max(1, window_minutes))
        upper = ref_now + timedelta(minutes=2)

        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NewsItemRecord)
                    .where(
                        NewsItemRecord.shock_level == "HIGH",
                        NewsItemRecord.ts_published_utc >= cutoff,
                        NewsItemRecord.ts_published_utc <= upper,
                    )
                    .order_by(
                        NewsItemRecord.impact_score.desc(),
                        NewsItemRecord.ts_published_utc.desc(),
                    )
                )
                .scalars()
                .all()
            )

        for row in rows:
            view = _record_to_view(row)
            if norm_ticker in view.tickers or "MACRO" in view.tickers:
                delta_sec = max(0.0, (ref_now - view.ts_published_utc).total_seconds())
                return ActiveNewsShock(
                    id=view.id,
                    title=view.title,
                    sentiment=view.sentiment,
                    impact_score=view.impact_score,
                    shock_level=view.shock_level,
                    minutes_ago=int(delta_sec // 60),
                    category=view.category,
                    tickers=view.tickers,
                    primary_source=view.primary_source,
                    url=view.url,
                    ts_published_utc=view.ts_published_utc,
                )
        return None

    def get_news_in_range(
        self,
        ticker: str,
        from_ts: datetime,
        to_ts: datetime,
        *,
        include_macro: bool = True,
        limit: int = 50,
    ) -> list[NewsItemView]:
        """Return news matching ``ticker`` (and optionally ``MACRO``) in ``[from_ts, to_ts]``."""
        norm_ticker = ticker.upper().strip()
        start_utc = _ensure_utc(from_ts)
        end_utc = _ensure_utc(to_ts)
        if end_utc < start_utc:
            start_utc, end_utc = end_utc, start_utc
        max_items = max(1, min(limit, 500))

        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NewsItemRecord)
                    .where(
                        NewsItemRecord.ts_published_utc >= start_utc,
                        NewsItemRecord.ts_published_utc <= end_utc,
                    )
                    .order_by(NewsItemRecord.ts_published_utc.desc())
                )
                .scalars()
                .all()
            )

        results: list[NewsItemView] = []
        candle_cache: dict[str, list[Candle]] = {}
        for row in rows:
            view = _record_to_view(row)
            matches_ticker = norm_ticker in view.tickers
            matches_macro = include_macro and "MACRO" in view.tickers
            if not (matches_ticker or matches_macro):
                continue
            self._compute_event_study_metrics(view, candle_cache)
            results.append(view)
            if len(results) >= max_items:
                break
        return results

    def get_chart_markers(
        self,
        ticker: str,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        *,
        limit: int = 60,
    ) -> list[NewsChartMarker]:
        """Return chronological news markers for chart overlay rendering."""
        norm_ticker = ticker.upper().strip()
        max_items = max(1, min(limit, 500))

        with self._session_factory() as session:
            stmt = select(NewsItemRecord).order_by(NewsItemRecord.ts_published_utc.asc())
            if from_ts is not None:
                stmt = stmt.where(NewsItemRecord.ts_published_utc >= _ensure_utc(from_ts))
            if to_ts is not None:
                stmt = stmt.where(NewsItemRecord.ts_published_utc <= _ensure_utc(to_ts))
            rows = session.execute(stmt).scalars().all()

        markers: list[NewsChartMarker] = []
        candle_cache: dict[str, list[Candle]] = {}
        for row in rows:
            view = _record_to_view(row)
            matches_ticker = norm_ticker in view.tickers
            matches_macro = "MACRO" in view.tickers and view.shock_level in {"HIGH", "MEDIUM"}
            if not (matches_ticker or matches_macro):
                continue
            self._compute_event_study_metrics(view, candle_cache)
            ts_pub = _ensure_utc(view.ts_published_utc)
            markers.append(
                NewsChartMarker(
                    id=view.id,
                    ts=ts_pub,
                    time_unix=int(ts_pub.timestamp()),
                    title=view.title,
                    category=view.category,
                    sentiment=view.sentiment,
                    impact_score=view.impact_score,
                    shock_level=view.shock_level,
                    repost_count=view.repost_count,
                    primary_source=view.primary_source,
                    tickers=view.tickers,
                    url=view.url,
                    ret_5m_pct=view.ret_5m_pct,
                    ret_15m_pct=view.ret_15m_pct,
                )
            )
            if len(markers) >= max_items:
                break
        return markers
