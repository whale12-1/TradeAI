"""Stage 30A tiered multi-source news registry, HTTPS/SSRF guards, and fault-isolated fetcher."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.db.sqlite import NewsSourceConfigRecord, utc_now
from src.news.sources import (
    RawNewsItem,
    _check_host_safe,
    parse_moex_sitenews_json,
    parse_rss_or_atom,
    parse_telegram_web_html,
    strip_html,
)

logger = logging.getLogger(__name__)

TIER_WEIGHTS: dict[int, Decimal] = {
    1: Decimal("1.00"),
    2: Decimal("0.80"),
    3: Decimal("0.45"),
}

MAX_TELEGRAM_CHANNELS = 15
MAX_SOURCE_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB hard cap
DEFAULT_SOURCE_TIMEOUT_SEC = 8.0
_MAX_REDIRECTS = 3

_TELEGRAM_SLUG_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+|previous\s+|prior\s+)*instructions?", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+|previous\s+|prior\s+)*instructions?", re.IGNORECASE),
    re.compile(r"игнорируй[а-яё]*\s+(?:все\s+|предыдущ[а-яё]*\s+)*инструкц[а-яё]*", re.IGNORECASE),
    re.compile(r"забудь[а-яё]*\s+(?:все\s+|предыдущ[а-яё]*\s+)*инструкц[а-яё]*", re.IGNORECASE),
    re.compile(r"\bsystem\s*:\s*", re.IGNORECASE),
    re.compile(r"\bassistant\s*:\s*", re.IGNORECASE),
    re.compile(r"\bdeveloper\s*:\s*", re.IGNORECASE),
    re.compile(r"<\s*/?\s*(?:system|prompt|tool_call|instructions?)\s*>", re.IGNORECASE),
    re.compile(r"\b(?:place|execute|submit|cancel)\s+(?:an?\s+)?order\b", re.IGNORECASE),
    re.compile(r"(?:выставь|открой|купи|продай|отмени)\s+(?:заявк|ордер)", re.IGNORECASE),
)


@dataclass(frozen=True, slots=True)
class BuiltinTieredSource:
    """Immutable specification of a built-in zero-API-key news source."""

    source_id: str
    name: str
    tier: int
    source_type: str
    url: str
    enabled_default: bool = True


BUILTIN_NEWS_SOURCES: tuple[BuiltinTieredSource, ...] = (
    # Tier 1 — Official Primary Disclosures (weight = 1.00)
    BuiltinTieredSource(
        source_id="moex_iss",
        name="MOEX ISS — Новости",
        tier=1,
        source_type="moex_iss",
        url="https://iss.moex.com/iss/sitenews.json",
    ),
    BuiltinTieredSource(
        source_id="cbr_official",
        name="ЦБ РФ — Пресс-релизы",
        tier=1,
        source_type="rss",
        url="https://www.cbr.ru/rss/RssPress",
    ),
    BuiltinTieredSource(
        source_id="edisclosure_crki",
        name="ЦРКИ e-disclosure.ru",
        tier=1,
        source_type="rss",
        url="https://www.e-disclosure.ru/rss",
    ),
    BuiltinTieredSource(
        source_id="minfin_ofz",
        name="Минфин РФ — Пресс-центр / ОФЗ",
        tier=1,
        source_type="rss",
        url="https://minfin.gov.ru/ru/press-center/rss/",
    ),
    # Tier 2 — Business Agencies & Global Macro (weight = 0.80)
    BuiltinTieredSource(
        source_id="interfax_fin",
        name="Интерфакс — Финансы",
        tier=2,
        source_type="rss",
        url="https://www.interfax.ru/rss.asp",
    ),
    BuiltinTieredSource(
        source_id="tass_econ",
        name="ТАСС — Экономика",
        tier=2,
        source_type="rss",
        url="https://tass.ru/rss/v2.xml",
    ),
    BuiltinTieredSource(
        source_id="rbc_fin",
        name="РБК — Новости",
        tier=2,
        source_type="rss",
        url="https://rssexport.rbc.ru/rbcnews/news/30/full.rss",
    ),
    BuiltinTieredSource(
        source_id="prime_fin",
        name="ПРАЙМ — Экономика",
        tier=2,
        source_type="rss",
        url="https://1prime.ru/export/rss2/index.xml",
    ),
    BuiltinTieredSource(
        source_id="kommersant_fin",
        name="Коммерсантъ — Экономика",
        tier=2,
        source_type="rss",
        url="https://www.kommersant.ru/RSS/section-economics.xml",
    ),
    BuiltinTieredSource(
        source_id="vedomosti_fin",
        name="Ведомости — Новости",
        tier=2,
        source_type="rss",
        url="https://www.vedomosti.ru/rss/news",
    ),
    BuiltinTieredSource(
        source_id="global_commodities_fx",
        name="Global Commodities & FX",
        tier=2,
        source_type="rss",
        url="https://www.investing.com/rss/news_11.rss",
    ),
    # Tier 3 — Community & Opt-In Public Telegram (weight = 0.45)
    BuiltinTieredSource(
        source_id="smartlab_news",
        name="Smart-Lab — Лента",
        tier=3,
        source_type="rss",
        url="https://smart-lab.ru/news/rss/",
    ),
)

BUILTIN_SOURCE_MAP: dict[str, BuiltinTieredSource] = {s.source_id: s for s in BUILTIN_NEWS_SOURCES}


@dataclass(frozen=True, slots=True)
class FetchedSourceBatch:
    """Items and health telemetry returned by fetching one configured source."""

    source_id: str
    source_name: str
    tier: int
    trust_weight: Decimal
    ok: bool
    items: list[RawNewsItem]
    latency_ms: int
    error: str | None = None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def sanitize_untrusted_text(raw: str, max_len: int = 800) -> str:
    """Strip HTML/scripts, remove control chars, and collapse whitespace safely."""
    if not raw:
        return ""
    stripped = strip_html(str(raw))
    no_ctrl = _CONTROL_CHARS_RE.sub(" ", stripped)
    collapsed = _WHITESPACE_RE.sub(" ", no_ctrl).strip()
    if len(collapsed) > max_len:
        return collapsed[:max_len].rstrip()
    return collapsed


def sanitize_for_llm_context(raw: str, max_len: int = 600) -> str:
    """Sanitize untrusted news text before injecting into AI Copilot context."""
    cleaned = sanitize_untrusted_text(raw, max_len=max_len * 2)
    for pattern in _PROMPT_INJECTION_PATTERNS:
        cleaned = pattern.sub("[отфильтровано]", cleaned)
    collapsed = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return collapsed[:max_len].rstrip()


def validate_telegram_slug(raw: str) -> tuple[str, str]:
    """Validate public Telegram channel slug (5..32 [A-Za-z0-9_]) -> (slug, https_url)."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Telegram channel slug cannot be empty.")

    slug = ""
    if cleaned.startswith("@"):
        slug = cleaned[1:]
    elif "://" in cleaned:
        parsed = urlsplit(cleaned)
        if parsed.scheme.lower() != "https":
            raise ValueError("Telegram channel URL must use HTTPS.")
        if parsed.username or parsed.password:
            raise ValueError("URL credentials are not allowed.")
        if parsed.query or parsed.fragment:
            raise ValueError("Telegram channel URL must not contain query or fragment.")
        host = (parsed.hostname or "").lower()
        if host != "t.me":
            raise ValueError("Only https://t.me/s/<slug> URLs are allowed.")
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 2 and parts[0] == "s":
            slug = parts[1]
        elif len(parts) == 1:
            slug = parts[0]
        else:
            raise ValueError("Invalid Telegram channel path.")
    elif cleaned.lower().startswith("t.me/"):
        parts = [p for p in cleaned.split("/") if p]
        if len(parts) == 3 and parts[1] == "s":
            slug = parts[2]
        elif len(parts) == 2:
            slug = parts[1]
        else:
            raise ValueError("Invalid Telegram channel reference.")
    else:
        slug = cleaned

    if not _TELEGRAM_SLUG_RE.fullmatch(slug):
        raise ValueError(
            f"Некорректный slug Telegram-канала '{redact_secrets(slug)}'. "
            "Ожидается 5-32 символа [A-Za-z0-9_]."
        )
    return slug, f"https://t.me/s/{slug}"


def validate_https_source_url(
    url: str,
    source_type: str = "rss",
    *,
    resolve_dns: bool = True,
) -> str:
    """Enforce HTTPS-only URLs and SSRF host/IP restrictions."""
    norm_type = source_type.strip().lower()
    raw_url = url.strip()
    if not raw_url:
        raise ValueError("Source URL cannot be empty.")

    if norm_type == "telegram_web":
        _slug, normalized = validate_telegram_slug(raw_url)
        _check_host_safe("t.me", 443, resolve_dns=resolve_dns)
        return normalized

    parsed = urlsplit(raw_url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Only HTTPS news URLs are allowed, got: {parsed.scheme or 'none'}")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials are not allowed.")
    host = parsed.hostname
    if not host:
        raise ValueError("URL must include a hostname.")
    try:
        port = parsed.port if parsed.port is not None else 443
    except ValueError as exc:
        raise ValueError("Invalid URL port.") from exc
    _check_host_safe(host, port, resolve_dns=resolve_dns)
    return raw_url


def _source_row_to_dict(row: NewsSourceConfigRecord) -> dict[str, Any]:
    last_ok = _ensure_utc(row.last_ok_utc).isoformat() if row.last_ok_utc else None
    updated = _ensure_utc(row.updated_at).isoformat() if row.updated_at else None
    return {
        "id": row.source_id,
        "source_id": row.source_id,
        "name": row.name,
        "tier": int(row.tier),
        "trust_weight": format(row.trust_weight, "f"),
        "source_type": row.source_type,
        "url": row.url,
        "enabled": bool(row.enabled),
        "is_builtin": bool(row.is_builtin),
        "telegram_slug": row.telegram_slug,
        "last_ok_utc": last_ok,
        "last_fetched_at": last_ok,
        "last_error": row.last_error,
        "items_fetched": int(row.items_fetched),
        "items_count": int(row.items_fetched),
        "latency_ms": int(row.latency_ms) if row.latency_ms is not None else None,
        "created_at": updated,
    }


async def _fetch_bounded_https(
    client: httpx.AsyncClient,
    url: str,
    *,
    resolve_dns: bool,
) -> bytes:
    current_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        current_url = await asyncio.to_thread(
            validate_https_source_url,
            current_url,
            "rss",
            resolve_dns=resolve_dns,
        )
        async with client.stream("GET", current_url, follow_redirects=False) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    response.raise_for_status()
                current_url = urljoin(current_url, location)
                continue
            response.raise_for_status()
            declared_len = response.headers.get("content-length")
            if (
                declared_len
                and declared_len.isdigit()
                and int(declared_len) > MAX_SOURCE_RESPONSE_BYTES
            ):
                raise ValueError("News feed response exceeded 2 MiB size limit.")
            buf = bytearray()
            async for chunk in response.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > MAX_SOURCE_RESPONSE_BYTES:
                    raise ValueError("News feed response exceeded 2 MiB size limit.")
            return bytes(buf)
    raise ValueError("Too many redirects while fetching news source.")


class NewsSourceRegistryService:
    """Manages persisted Tier 1-3 news source configs and fault-isolated HTTPS fetching."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        resolve_dns: bool = True,
        http_transport: httpx.AsyncBaseTransport | None = None,
        timeout_sec: float = DEFAULT_SOURCE_TIMEOUT_SEC,
    ) -> None:
        self._session_factory = session_factory
        self._resolve_dns = resolve_dns
        self._http_transport = http_transport
        self._timeout_sec = min(float(timeout_sec), DEFAULT_SOURCE_TIMEOUT_SEC)

    def ensure_builtin_sources(self) -> None:
        """Seed Tier 1-3 built-in sources idempotently."""
        with self._session_factory() as session:
            existing = {
                row[0] for row in session.execute(select(NewsSourceConfigRecord.source_id)).all()
            }
            added = 0
            for spec in BUILTIN_NEWS_SOURCES:
                if spec.source_id in existing:
                    continue
                session.add(
                    NewsSourceConfigRecord(
                        source_id=spec.source_id,
                        name=spec.name,
                        tier=spec.tier,
                        trust_weight=TIER_WEIGHTS[spec.tier],
                        source_type=spec.source_type,
                        url=spec.url,
                        enabled=spec.enabled_default,
                        is_builtin=True,
                        telegram_slug=None,
                        items_fetched=0,
                        updated_at=utc_now(),
                    )
                )
                added += 1
            if added:
                session.commit()

    def list_sources(self) -> list[dict[str, Any]]:
        """List all configured sources sorted by tier asc, builtin desc, name asc."""
        self.ensure_builtin_sources()
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NewsSourceConfigRecord).order_by(
                        NewsSourceConfigRecord.tier.asc(),
                        NewsSourceConfigRecord.is_builtin.desc(),
                        NewsSourceConfigRecord.name.asc(),
                    )
                )
                .scalars()
                .all()
            )
            return [_source_row_to_dict(row) for row in rows]

    def get_source_tier_map(self) -> dict[str, tuple[int, Decimal, str]]:
        """Return mapping source_id -> (tier, trust_weight, name)."""
        self.ensure_builtin_sources()
        with self._session_factory() as session:
            rows = session.execute(select(NewsSourceConfigRecord)).scalars().all()
            return {row.source_id: (int(row.tier), row.trust_weight, row.name) for row in rows}

    def update_sources(
        self,
        *,
        toggles: dict[str, bool] | None = None,
        add_telegram_slugs: list[str] | None = None,
        remove_telegram_slugs: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Toggle built-in/custom sources and manage opt-in public Telegram channels."""
        self.ensure_builtin_sources()
        toggles = toggles or {}
        add_slugs = add_telegram_slugs or []
        remove_slugs = remove_telegram_slugs or []

        validated_adds: list[tuple[str, str]] = []
        for raw_slug in add_slugs:
            slug, url = validate_telegram_slug(raw_slug)
            if self._resolve_dns:
                _check_host_safe("t.me", 443, resolve_dns=True)
            validated_adds.append((slug, url))

        normalized_removes: set[str] = set()
        for raw_rem in remove_slugs:
            cleaned = raw_rem.strip().lstrip("@")
            if cleaned.lower().startswith("tg_"):
                cleaned = cleaned[3:]
            if cleaned:
                normalized_removes.add(cleaned.lower())

        with self._session_factory() as session:
            for src_id, enabled in toggles.items():
                row = session.get(NewsSourceConfigRecord, src_id.strip())
                if row is not None:
                    row.enabled = bool(enabled)
                    row.updated_at = utc_now()

            if normalized_removes:
                tg_rows = (
                    session.execute(
                        select(NewsSourceConfigRecord).where(
                            NewsSourceConfigRecord.source_type == "telegram_web",
                            NewsSourceConfigRecord.is_builtin.is_(False),
                        )
                    )
                    .scalars()
                    .all()
                )
                for row in tg_rows:
                    if row.telegram_slug and row.telegram_slug.lower() in normalized_removes:
                        session.delete(row)

            session.flush()
            existing_tg = (
                session.execute(
                    select(NewsSourceConfigRecord).where(
                        NewsSourceConfigRecord.source_type == "telegram_web"
                    )
                )
                .scalars()
                .all()
            )
            existing_slugs_lower = {
                (r.telegram_slug or "").lower() for r in existing_tg if r.telegram_slug
            }
            tg_count = len(existing_tg)

            for slug, url in validated_adds:
                if slug.lower() in existing_slugs_lower:
                    continue
                if tg_count >= MAX_TELEGRAM_CHANNELS:
                    raise ValueError(f"Достигнут лимит Telegram-каналов ({MAX_TELEGRAM_CHANNELS}).")
                src_id = f"tg_{slug.lower()}"
                session.add(
                    NewsSourceConfigRecord(
                        source_id=src_id,
                        name=f"t.me/{slug}",
                        tier=3,
                        trust_weight=TIER_WEIGHTS[3],
                        source_type="telegram_web",
                        url=url,
                        enabled=True,
                        is_builtin=False,
                        telegram_slug=slug,
                        items_fetched=0,
                        updated_at=utc_now(),
                    )
                )
                existing_slugs_lower.add(slug.lower())
                tg_count += 1

            session.commit()

        return self.list_sources()

    def record_source_health(
        self,
        source_id: str,
        *,
        ok: bool,
        items_fetched: int,
        latency_ms: int,
        error: str | None = None,
    ) -> None:
        """Persist redacted runtime health metrics for one source."""
        now = utc_now()
        with self._session_factory() as session:
            row = session.get(NewsSourceConfigRecord, source_id)
            if row is None:
                return
            row.latency_ms = max(0, int(latency_ms))
            row.updated_at = now
            if ok:
                row.last_ok_utc = now
                row.last_error = None
                row.items_fetched = max(0, int(items_fetched))
            else:
                row.last_error = redact_secrets(error or "fetch_failed")[:300]
            session.commit()

    async def fetch_enabled_sources(self) -> list[FetchedSourceBatch]:
        """Fetch all enabled sources concurrently with strict fault isolation."""
        self.ensure_builtin_sources()
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(NewsSourceConfigRecord).where(NewsSourceConfigRecord.enabled.is_(True))
                )
                .scalars()
                .all()
            )
            specs = [
                (
                    r.source_id,
                    r.name,
                    int(r.tier),
                    r.trust_weight,
                    r.source_type,
                    r.url,
                    r.telegram_slug,
                )
                for r in rows
            ]

        if not specs:
            return []

        sem = asyncio.Semaphore(6)

        async def _fetch_one(
            spec: tuple[str, str, int, Decimal, str, str, str | None],
        ) -> FetchedSourceBatch:
            src_id, src_name, tier, weight, src_type, src_url, tg_slug = spec
            t0 = time.monotonic()
            async with sem:
                try:
                    safe_url = await asyncio.to_thread(
                        validate_https_source_url,
                        src_url,
                        src_type,
                        resolve_dns=self._http_transport is None and self._resolve_dns,
                    )
                    client_kwargs: dict[str, Any] = {
                        "verify": create_ssl_context(),
                        "timeout": self._timeout_sec,
                        "trust_env": False,
                        "headers": {
                            "User-Agent": "TradeCursor-NewsIntel/1.0",
                            "Accept": (
                                "application/rss+xml, application/xml, "
                                "application/json, text/html;q=0.8"
                            ),
                        },
                    }
                    if self._http_transport is not None:
                        client_kwargs["transport"] = self._http_transport
                    else:
                        client_kwargs.update(outbound_proxy_kwargs(safe_url))

                    async with httpx.AsyncClient(**client_kwargs) as client:
                        body_bytes = await _fetch_bounded_https(
                            client,
                            safe_url,
                            resolve_dns=self._http_transport is None and self._resolve_dns,
                        )
                    body_text = body_bytes.decode("utf-8", errors="replace")

                    if src_type == "moex_iss":
                        import json as _json

                        payload = _json.loads(body_text)
                        if not isinstance(payload, dict):
                            raise ValueError("Unexpected MOEX ISS sitenews payload.")
                        raw_items = parse_moex_sitenews_json(payload, source_name=src_name)
                    elif src_type == "telegram_web":
                        slug = tg_slug or validate_telegram_slug(src_url)[0]
                        raw_items = parse_telegram_web_html(
                            body_text, channel=slug, source_name=src_name
                        )
                    else:
                        raw_items = parse_rss_or_atom(body_text, source_name=src_name)

                    sanitized_items = [
                        RawNewsItem(
                            title=sanitize_untrusted_text(it.title, max_len=280),
                            summary=sanitize_untrusted_text(it.summary, max_len=600),
                            url=it.url,
                            source_name=src_name,
                            ts_published_utc=_ensure_utc(it.ts_published_utc),
                        )
                        for it in raw_items
                        if it.title and it.title.strip()
                    ]
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    self.record_source_health(
                        src_id, ok=True, items_fetched=len(sanitized_items), latency_ms=latency_ms
                    )
                    return FetchedSourceBatch(
                        source_id=src_id,
                        source_name=src_name,
                        tier=tier,
                        trust_weight=weight,
                        ok=True,
                        items=sanitized_items,
                        latency_ms=latency_ms,
                    )
                except Exception as exc:  # noqa: BLE001
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    err_msg = redact_secrets(f"{type(exc).__name__}: {str(exc)[:220]}")
                    logger.debug("NewsIntel source '%s' isolated error: %s", src_id, err_msg)
                    self.record_source_health(
                        src_id, ok=False, items_fetched=0, latency_ms=latency_ms, error=err_msg
                    )
                    return FetchedSourceBatch(
                        source_id=src_id,
                        source_name=src_name,
                        tier=tier,
                        trust_weight=weight,
                        ok=False,
                        items=[],
                        latency_ms=latency_ms,
                        error=err_msg,
                    )

        return list(await asyncio.gather(*(_fetch_one(s) for s in specs)))
