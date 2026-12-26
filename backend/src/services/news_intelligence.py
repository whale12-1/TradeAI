"""Stage 30A story clustering, cross-source verification, rumor guard, and market reaction check."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.market_store import MarketStore
from src.db.sqlite import NewsStoryRecord, NewsStorySourceRecord, utc_now
from src.domain.models import HUNDRED, ZERO, Candle, Timeframe, q2
from src.news.classifier import classify_news
from src.news.processor import _content_tokens, extract_tickers, normalize_text
from src.news.sources import RawNewsItem
from src.services.news_sources import (
    NewsSourceRegistryService,
    sanitize_for_llm_context,
    sanitize_untrusted_text,
)

logger = logging.getLogger(__name__)

_CLUSTER_WINDOW = timedelta(hours=6)
_JACCARD_TICKER_THRESHOLD = Decimal("0.45")
_JACCARD_GLOBAL_THRESHOLD = Decimal("0.65")

_CREDIBILITY_MULTIPLIERS: dict[str, Decimal] = {
    "OFFICIAL": Decimal("1.00"),
    "CORROBORATED": Decimal("0.90"),
    "SINGLE_SOURCE": Decimal("0.60"),
    "RUMOR_OR_OPINION": Decimal("0.25"),
}

_NOVELTY_FRESH = Decimal("1.00")
_NOVELTY_60M = Decimal("0.55")
_NOVELTY_180M = Decimal("0.35")

_REACTION_MULTIPLIERS: dict[str, Decimal] = {
    "MARKET_MOVING": Decimal("1.25"),
    "PRICED_IN": Decimal("0.65"),
    "PENDING": Decimal("1.00"),
}

TAXONOMY_BASE_SCORES: dict[str, Decimal] = {
    "BOND_DEFAULT_OR_RESTRUCTURING": Decimal("92.00"),
    "SPO_OR_DILUTION": Decimal("85.00"),
    "CBR_RATE_OR_MACRO": Decimal("82.00"),
    "SANCTIONS_OR_REGULATORY": Decimal("80.00"),
    "DIVIDENDS": Decimal("74.00"),
    "COMMODITY_FX_SHOCK": Decimal("72.00"),
    "MNA_BUYBACK": Decimal("70.00"),
    "EARNINGS_IFRS_RAS": Decimal("68.00"),
    "ANALYST_OPINION_OR_NOISE": Decimal("30.00"),
}

_ATR_MOVING_THRESHOLD = Decimal("1.50")
_VOL_MOVING_THRESHOLD = Decimal("2.50")
_ATR_PRICED_IN_THRESHOLD = Decimal("0.40")
_VOL_PRICED_IN_THRESHOLD = Decimal("1.30")

_EXTRA_TICKER_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "BR": (
        re.compile(r"(?<![a-zа-яё0-9])brent(?![a-zа-яё0-9])", re.I),
        re.compile(r"(?<![a-zа-яё0-9])нефт[а-яё]*(?![a-zа-яё0-9])", re.I),
    ),
    "NG": (
        re.compile(r"(?<![a-zа-яё0-9])natural\s+gas(?![a-zа-яё0-9])", re.I),
        re.compile(r"(?<![a-zа-яё0-9])газ[а-яё]*\s+(?:в\s+европе|фьючерс|henry\s+hub)", re.I),
    ),
    "GD": (
        re.compile(r"(?<![a-zа-яё0-9])gold(?![a-zа-яё0-9])", re.I),
        re.compile(r"(?<![a-zа-яё0-9])золот[а-яё]*(?![a-zа-яё0-9])", re.I),
    ),
    "FX_G10": (
        re.compile(
            r"(?<![a-zа-яё0-9])(?:eur/usd|usd/jpy|gbp/usd|dxy|федрезерв|фрс|ецб)(?![a-zа-яё0-9])",
            re.I,
        ),
    ),
    "OFZ": (
        re.compile(r"(?<![a-zа-яё0-9])офз(?![a-zа-яё0-9])", re.I),
        re.compile(r"(?<![a-zа-яё0-9])rgb[i|f]?(?![a-zа-яё0-9])", re.I),
    ),
    "VDO": (
        re.compile(r"(?<![a-zа-яё0-9])вдо(?![a-zа-яё0-9])", re.I),
        re.compile(r"(?<![a-zа-яё0-9])высокодоходн[а-яё]*\s+облигац", re.I),
    ),
}

_RUMOR_MARKERS: tuple[re.Pattern[str], ...] = (
    re.compile(r"по\s+слухам", re.I),
    re.compile(r"источники\s+утверждают", re.I),
    re.compile(r"по\s+данным\s+источников", re.I),
    re.compile(r"(?<![a-zа-яё])может(?![a-zа-яё])", re.I),
    re.compile(r"прогноз\s+аналитик", re.I),
    re.compile(r"целев[а-яё]*\s+цен[а-яё]*", re.I),
    re.compile(r"якобы", re.I),
    re.compile(r"слухи", re.I),
    re.compile(r"\brumors?\b", re.I),
    re.compile(r"\ballegedly\b", re.I),
    re.compile(r"\bprice\s+target\b", re.I),
    re.compile(r"\banalysts?\s+(?:say|expect|see|forecast)", re.I),
)

_TAXONOMY_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    (
        "BOND_DEFAULT_OR_RESTRUCTURING",
        (
            re.compile(r"техдефолт|техническ[а-яё]*\s+дефолт", re.I),
            re.compile(r"дефолт[а-яё]*", re.I),
            re.compile(r"реструктуризаци[а-яё]*\s+(?:долг|облигац|купон)", re.I),
            re.compile(r"не\s+выплат[а-яё]*\s+купон|задержк[а-яё]*\s+купон", re.I),
            re.compile(r"банкротств[а-яё]*|bond\s+default", re.I),
        ),
    ),
    (
        "SPO_OR_DILUTION",
        (
            re.compile(r"допэмисси[а-яё]*", re.I),
            re.compile(r"\bspo\b", re.I),
            re.compile(r"размыт[а-яё]*\s+дол[а-яё]*|dilution", re.I),
            re.compile(r"дополнительн[а-яё]*\s+размещени[а-яё]*\s+акций", re.I),
        ),
    ),
    (
        "CBR_RATE_OR_MACRO",
        (
            re.compile(
                r"ключев[а-яё]*\s+ставк|ставк[а-яё]*\s+цб|банк[а-яё]*\s+росси|цб\s+рф", re.I
            ),
            re.compile(r"инфляци[а-яё]*|\bдкп\b|\bввп\b|минфин[а-яё]*|аукцион[а-яё]*\s+офз", re.I),
            re.compile(r"\bkey\s+rate\b|\bcbr\b|\bfed\b|\becb\b", re.I),
        ),
    ),
    (
        "SANCTIONS_OR_REGULATORY",
        (
            re.compile(r"санкци[а-яё]*|\bofac\b|\bsdn\b|блокировк[а-яё]*|делистинг", re.I),
            re.compile(r"\bндпи\b|повышени[а-яё]*\s+налог|экспортн[а-яё]*\s+пошлин|\bфас\b", re.I),
        ),
    ),
    (
        "DIVIDENDS",
        (re.compile(r"дивиденд[а-яё]*|дивдоходност|отсечк[а-яё]*|\bdividend", re.I),),
    ),
    (
        "COMMODITY_FX_SHOCK",
        (
            re.compile(
                r"\bbrent\b|\bopec\b|опек\+?|нефт[а-яё]*|золот[а-яё]*|обвал\s+рубл|резк[а-яё]*\s+ослаблен",
                re.I,
            ),
            re.compile(r"курс[а-яё]*\s+(?:доллар|юан|евро)|usd/rub|cny/rub|eur/usd", re.I),
        ),
    ),
    (
        "MNA_BUYBACK",
        (
            re.compile(
                r"байбэк|buyback|обратн[а-яё]*\s+выкуп|слияни[а-яё]*|поглощени[а-яё]*|m&a", re.I
            ),
            re.compile(r"реорганизаци[а-яё]*|редомициляци[а-яё]*", re.I),
        ),
    ),
    (
        "EARNINGS_IFRS_RAS",
        (
            re.compile(
                r"\bмсфо\b|\bрсбу\b|\bifrs\b|\bebitda\b|чист[а-яё]*\s+прибыл|выручк[а-яё]*|убыт[а-яё]*",
                re.I,
            ),
            re.compile(r"отчетност[а-яё]*|финансов[а-яё]*\s+результат", re.I),
        ),
    ),
)

_OPINION_NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"целев[а-яё]*\s+цен[а-яё]*|target\s+price", re.I),
    re.compile(r"прогноз\s+аналитик|мнение\s+аналитик|обзор\s+рынк", re.I),
    re.compile(r"по\s+слухам|источники\s+утверждают|якобы", re.I),
    re.compile(r"топ-\d+\s+акц|иде[яи]\s+недели|во\s+что\s+инвестир", re.I),
)


@dataclass(frozen=True, slots=True)
class MarketReactionResult:
    """Strictly causal Decimal market reaction metrics for a story."""

    reaction_status: str
    reaction_multiplier: Decimal
    reaction_ticker: str | None
    price_delta_pct: Decimal | None
    price_delta_atr: Decimal | None
    volume_spike_ratio: Decimal | None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _fmt_dec(val: Decimal | None) -> str | None:
    if val is None:
        return None
    if val == ZERO:
        return "0"
    return format(q2(val), "f")


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    return [str(x).strip() for x in loaded if str(x).strip()]


def extract_story_tickers(title: str, summary: str = "") -> list[str]:
    """Extract MOEX and global commodity/FX/bond tickers from text."""
    found = list(extract_tickers(title, summary))
    combined = f"{title} {summary}".strip()
    if combined:
        for symbol, patterns in _EXTRA_TICKER_PATTERNS.items():
            if symbol not in found and any(p.search(combined) for p in patterns):
                found.append(symbol)
    return found


def compute_token_jaccard_decimal(text_a: str, text_b: str) -> Decimal:
    """Compute Russian/English content-token Jaccard similarity in pure Decimal."""
    norm_a = normalize_text(text_a)
    norm_b = normalize_text(text_b)
    if not norm_a or not norm_b:
        return ZERO
    if norm_a == norm_b:
        return Decimal("1.0000")
    set_a = set(_content_tokens(norm_a))
    set_b = set(_content_tokens(norm_b))
    if not set_a or not set_b:
        return ZERO
    inter = len(set_a & set_b)
    if inter == 0:
        return ZERO
    union = len(set_a | set_b)
    return (Decimal(inter) / Decimal(union)).quantize(Decimal("0.0001"))


def _dedup_signature(text: str) -> str:
    tokens = _content_tokens(normalize_text(text))
    top = sorted(set(tokens), key=lambda t: (-len(t), t))[:10]
    base = " ".join(sorted(top)) if top else "empty"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]


def has_rumor_marker(title: str, summary: str = "") -> bool:
    """Return True if text contains explicit speculation, rumor, or analyst-opinion markers."""
    combined = f"{title} {summary}".strip()
    return any(p.search(combined) for p in _RUMOR_MARKERS)


def classify_event_type(title: str, summary: str = "") -> str:
    """Classify a story into the Stage 30A deterministic event taxonomy."""
    combined = f"{title} {summary}".strip()
    if not combined:
        return "ANALYST_OPINION_OR_NOISE"
    for pat in _OPINION_NOISE_PATTERNS:
        if pat.search(combined):
            return "ANALYST_OPINION_OR_NOISE"
    for event_type, patterns in _TAXONOMY_PATTERNS:
        if any(p.search(combined) for p in patterns):
            return event_type
    return "ANALYST_OPINION_OR_NOISE"


def determine_verification_status(
    *,
    source_tiers: list[int],
    event_type: str,
    title: str,
    summary: str,
) -> tuple[str, Decimal]:
    """Deterministically assign verification tier without any LLM guesswork."""
    if any(t == 1 for t in source_tiers):
        return "OFFICIAL", _CREDIBILITY_MULTIPLIERS["OFFICIAL"]
    tier2_count = sum(1 for t in source_tiers if t == 2)
    if tier2_count >= 2:
        return "CORROBORATED", _CREDIBILITY_MULTIPLIERS["CORROBORATED"]
    if (
        tier2_count == 0
        or has_rumor_marker(title, summary)
        or event_type == "ANALYST_OPINION_OR_NOISE"
    ):
        return "RUMOR_OR_OPINION", _CREDIBILITY_MULTIPLIERS["RUMOR_OR_OPINION"]
    return "SINGLE_SOURCE", _CREDIBILITY_MULTIPLIERS["SINGLE_SOURCE"]


def compute_novelty_multiplier(first_seen_utc: datetime, observed_utc: datetime) -> Decimal:
    """Compute Decimal novelty decay multiplier based on story age."""
    age_sec = max(0.0, (_ensure_utc(observed_utc) - _ensure_utc(first_seen_utc)).total_seconds())
    age_min = age_sec / 60.0
    if age_min >= 180.0:
        return _NOVELTY_180M
    if age_min >= 60.0:
        return _NOVELTY_60M
    return _NOVELTY_FRESH


def compute_impact_score(
    *,
    taxonomy_base: Decimal,
    credibility_multiplier: Decimal,
    novelty_multiplier: Decimal,
    reaction_multiplier: Decimal,
) -> Decimal:
    """Compute clamped 0.00..100.00 pure Decimal impact score."""
    raw = taxonomy_base * credibility_multiplier * novelty_multiplier * reaction_multiplier
    if raw < ZERO:
        return ZERO
    if raw > HUNDRED:
        return q2(HUNDRED)
    return q2(raw)


def _compute_atr14_decimal(bars: list[Candle]) -> Decimal | None:
    if len(bars) < 5:
        return None
    window = bars[-15:]
    trs: list[Decimal] = []
    for idx in range(1, len(window)):
        cur = window[idx]
        prev_close = window[idx - 1].close
        tr = max(
            cur.high - cur.low,
            abs(cur.high - prev_close),
            abs(cur.low - prev_close),
        )
        trs.append(tr)
    if not trs:
        return None
    return sum(trs, ZERO) / Decimal(len(trs))


def evaluate_market_reaction(
    market_store: MarketStore | None,
    tickers: list[str],
    first_seen_utc: datetime,
    *,
    now_utc: datetime | None = None,
) -> MarketReactionResult:
    """Run strictly causal pure-Decimal Market Reaction Check against local bars."""
    primary_ticker = next((t for t in tickers if t not in {"MACRO", "FX_G10", "OFZ", "VDO"}), None)
    if market_store is None or not primary_ticker:
        return MarketReactionResult(
            reaction_status="PENDING",
            reaction_multiplier=_REACTION_MULTIPLIERS["PENDING"],
            reaction_ticker=primary_ticker,
            price_delta_pct=None,
            price_delta_atr=None,
            volume_spike_ratio=None,
        )

    ref_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
    t0 = _ensure_utc(first_seen_utc)
    elapsed_min = max(0.0, (ref_now - t0).total_seconds() / 60.0)

    selected_bars: list[Candle] = []
    selected_tf: Timeframe | None = None
    for tf in (Timeframe.M15, Timeframe.H1, Timeframe.D1):
        try:
            bars = market_store.get_candles(primary_ticker, tf, limit=120)
        except Exception:  # noqa: BLE001
            bars = []
        causal = [b for b in bars if _ensure_utc(b.ts) <= ref_now]
        prior = [b for b in causal if _ensure_utc(b.ts) <= t0]
        if len(prior) >= 5:
            selected_bars = causal
            selected_tf = tf
            break

    if not selected_bars or selected_tf is None:
        return MarketReactionResult(
            reaction_status="PENDING",
            reaction_multiplier=_REACTION_MULTIPLIERS["PENDING"],
            reaction_ticker=primary_ticker,
            price_delta_pct=None,
            price_delta_atr=None,
            volume_spike_ratio=None,
        )

    prior_bars = [b for b in selected_bars if _ensure_utc(b.ts) <= t0]
    post_bars = [b for b in selected_bars if _ensure_utc(b.ts) > t0]
    base_bar = prior_bars[-1]
    base_close = base_bar.close
    if base_close <= ZERO:
        return MarketReactionResult(
            reaction_status="PENDING",
            reaction_multiplier=_REACTION_MULTIPLIERS["PENDING"],
            reaction_ticker=primary_ticker,
            price_delta_pct=None,
            price_delta_atr=None,
            volume_spike_ratio=None,
        )

    # No post-event bars yet (e.g. market closed or < 1 bar elapsed).
    if not post_bars:
        return MarketReactionResult(
            reaction_status="PENDING",
            reaction_multiplier=_REACTION_MULTIPLIERS["PENDING"],
            reaction_ticker=primary_ticker,
            price_delta_pct=None,
            price_delta_atr=None,
            volume_spike_ratio=None,
        )

    if selected_tf in (Timeframe.M15, Timeframe.H1):
        window_end = t0 + timedelta(minutes=120)
        eval_post = [b for b in post_bars if _ensure_utc(b.ts) <= window_end] or post_bars[:2]
    else:
        eval_post = post_bars[:2]

    atr_14 = _compute_atr14_decimal(prior_bars)
    latest_close = eval_post[-1].close
    delta_price = latest_close - base_close
    price_delta_pct = q2((delta_price / base_close) * HUNDRED)
    price_delta_atr = (
        q2(abs(delta_price) / atr_14) if atr_14 is not None and atr_14 > ZERO else None
    )

    vol_window = prior_bars[-20:]
    vol_vals = [Decimal(int(b.volume)) for b in vol_window if int(b.volume) > 0]
    baseline_vol = (sum(vol_vals, ZERO) / Decimal(len(vol_vals))) if vol_vals else ZERO
    max_post_vol = max((Decimal(int(b.volume)) for b in eval_post), default=ZERO)
    volume_spike_ratio = q2(max_post_vol / baseline_vol) if baseline_vol > ZERO else None

    is_moving = (price_delta_atr is not None and price_delta_atr >= _ATR_MOVING_THRESHOLD) or (
        volume_spike_ratio is not None and volume_spike_ratio >= _VOL_MOVING_THRESHOLD
    )
    is_priced_in = (
        elapsed_min >= 15.0
        and price_delta_atr is not None
        and price_delta_atr < _ATR_PRICED_IN_THRESHOLD
        and (volume_spike_ratio is None or volume_spike_ratio < _VOL_PRICED_IN_THRESHOLD)
    )

    if is_moving:
        status = "MARKET_MOVING"
    elif is_priced_in:
        status = "PRICED_IN"
    else:
        status = "PENDING"

    return MarketReactionResult(
        reaction_status=status,
        reaction_multiplier=_REACTION_MULTIPLIERS[status],
        reaction_ticker=primary_ticker,
        price_delta_pct=price_delta_pct,
        price_delta_atr=price_delta_atr,
        volume_spike_ratio=volume_spike_ratio,
    )


def _story_to_dict(
    row: NewsStoryRecord,
    sources: list[NewsStorySourceRecord],
) -> dict[str, Any]:
    tickers = _parse_json_list(row.tickers_json)
    ordered_sources = sorted(sources, key=lambda s: (s.tier, _ensure_utc(s.ts_published_utc)))
    return {
        "story_id": row.story_id,
        "canonical_title": row.canonical_title,
        "sanitized_summary": row.sanitized_summary,
        "llm_context_summary": sanitize_for_llm_context(
            f"{row.canonical_title}. {row.sanitized_summary}"
        ),
        "primary_url": row.primary_url,
        "primary_source_id": row.primary_source_id,
        "primary_source_name": row.primary_source_name,
        "tickers": tickers,
        "event_type": row.event_type,
        "sentiment": row.sentiment,
        "verification_status": row.verification_status,
        "credibility_multiplier": _fmt_dec(row.credibility_multiplier),
        "novelty_multiplier": _fmt_dec(row.novelty_multiplier),
        "reaction_multiplier": _fmt_dec(row.reaction_multiplier),
        "taxonomy_base_score": _fmt_dec(row.taxonomy_base_score),
        "impact_score": _fmt_dec(row.impact_score),
        "reaction_status": row.reaction_status,
        "reaction_ticker": row.reaction_ticker,
        "price_delta_pct": _fmt_dec(row.price_delta_pct),
        "price_delta_atr": _fmt_dec(row.price_delta_atr),
        "volume_spike_ratio": _fmt_dec(row.volume_spike_ratio),
        "sources_count": int(row.sources_count),
        "first_seen_utc": _ensure_utc(row.first_seen_utc).isoformat(),
        "last_seen_utc": _ensure_utc(row.last_seen_utc).isoformat(),
        "sources": [
            {
                "source_id": s.source_id,
                "source_name": s.source_name,
                "tier": int(s.tier),
                "url": s.url,
                "title": s.title,
                "ts_published_utc": _ensure_utc(s.ts_published_utc).isoformat(),
            }
            for s in ordered_sources
        ],
    }


class NewsIntelligenceService:
    """Clusters, verifies, scores, and enriches multi-source financial news stories."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        source_registry: NewsSourceRegistryService,
        *,
        market_store: MarketStore | None = None,
        my_tickers_provider: Callable[[], set[str]] | None = None,
        on_verified_story: Callable[[dict[str, Any]], Any] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._registry = source_registry
        self._market_store = market_store
        self._my_tickers_provider = my_tickers_provider
        self._on_verified_story = on_verified_story
        self._clock = clock or utc_now

    def set_on_verified_story(self, callback: Callable[[dict[str, Any]], Any] | None) -> None:
        """Bind callback invoked strictly for OFFICIAL / CORROBORATED stories."""
        self._on_verified_story = callback

    def set_my_tickers_provider(self, provider: Callable[[], set[str]] | None) -> None:
        """Bind provider returning uppercase tickers from portfolio + active watchlist."""
        self._my_tickers_provider = provider

    def ingest_items(
        self,
        items: list[tuple[str, str, int, RawNewsItem]],
        *,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Cluster and persist (source_id, source_name, tier, RawNewsItem) tuples."""
        if not items:
            return {
                "ingested": 0,
                "created_stories": 0,
                "merged_sources": 0,
                "skipped": 0,
                "story_ids": [],
            }

        ref_now = _ensure_utc(now_utc) if now_utc is not None else _ensure_utc(self._clock())
        min_ts = min(_ensure_utc(it[3].ts_published_utc) for it in items) - _CLUSTER_WINDOW
        max_ts = max(_ensure_utc(it[3].ts_published_utc) for it in items) + _CLUSTER_WINDOW

        created_stories = 0
        merged_sources = 0
        skipped = 0
        touched_story_ids: list[str] = []

        with self._session_factory() as session:
            candidates = list(
                session.execute(
                    select(NewsStoryRecord)
                    .where(
                        NewsStoryRecord.first_seen_utc >= min_ts,
                        NewsStoryRecord.first_seen_utc <= max_ts,
                    )
                    .order_by(NewsStoryRecord.first_seen_utc.asc())
                )
                .scalars()
                .all()
            )
            sources_by_story: dict[str, list[NewsStorySourceRecord]] = {}
            if candidates:
                cand_ids = [c.story_id for c in candidates]
                existing_src_rows = (
                    session.execute(
                        select(NewsStorySourceRecord).where(
                            NewsStorySourceRecord.story_id.in_(cand_ids)
                        )
                    )
                    .scalars()
                    .all()
                )
                for sr in existing_src_rows:
                    sources_by_story.setdefault(sr.story_id, []).append(sr)

            for source_id, source_name, tier, raw in items:
                title = sanitize_untrusted_text(raw.title, max_len=280)
                if not title:
                    skipped += 1
                    continue
                summary = sanitize_untrusted_text(raw.summary, max_len=600)
                url = (raw.url or "").strip()[:1024]
                if url and not (url.startswith("https://") or url.startswith("http://")):
                    url = ""
                ts_pub = _ensure_utc(raw.ts_published_utc)
                tickers = extract_story_tickers(title, summary)
                signature = _dedup_signature(f"{title} {summary}")

                matched: NewsStoryRecord | None = None
                for cand in candidates:
                    cand_ts = _ensure_utc(cand.first_seen_utc)
                    if abs((ts_pub - cand_ts).total_seconds()) > _CLUSTER_WINDOW.total_seconds():
                        continue
                    if cand.dedup_signature == signature:
                        matched = cand
                        break
                    cand_tickers = set(_parse_json_list(cand.tickers_json))
                    overlap = bool(cand_tickers & set(tickers))
                    jaccard = compute_token_jaccard_decimal(title, cand.canonical_title)
                    if (overlap and jaccard >= _JACCARD_TICKER_THRESHOLD) or (
                        jaccard >= _JACCARD_GLOBAL_THRESHOLD
                    ):
                        matched = cand
                        break

                if matched is not None:
                    story_sources = sources_by_story.setdefault(matched.story_id, [])
                    if any(s.source_id == source_id for s in story_sources):
                        skipped += 1
                        continue
                    new_src = NewsStorySourceRecord(
                        story_id=matched.story_id,
                        source_id=source_id,
                        source_name=source_name[:160],
                        tier=int(tier),
                        url=url,
                        title=title,
                        ts_published_utc=ts_pub,
                    )
                    session.add(new_src)
                    story_sources.append(new_src)

                    # Merge tickers and keep highest-tier canonical headline/summary.
                    merged_tickers = list(
                        dict.fromkeys([*_parse_json_list(matched.tickers_json), *tickers])
                    )
                    matched.tickers_json = json.dumps(merged_tickers, ensure_ascii=False)
                    matched.sources_count = len(story_sources)
                    if ts_pub < _ensure_utc(matched.first_seen_utc):
                        matched.first_seen_utc = ts_pub
                    if ts_pub > _ensure_utc(matched.last_seen_utc):
                        matched.last_seen_utc = ts_pub
                    prev_best_tier = min((s.tier for s in story_sources[:-1]), default=9)
                    if tier < prev_best_tier:
                        matched.canonical_title = title
                        if summary:
                            matched.sanitized_summary = summary
                        matched.primary_source_id = source_id
                        matched.primary_source_name = source_name[:160]
                        if url:
                            matched.primary_url = url
                    elif len(summary) > len(matched.sanitized_summary):
                        matched.sanitized_summary = summary

                    self._rescore_story(matched, story_sources, now_utc=ref_now)
                    session.flush()
                    merged_sources += 1
                    if matched.story_id not in touched_story_ids:
                        touched_story_ids.append(matched.story_id)
                    continue

                event_type = classify_event_type(title, summary)
                sentiment = classify_news(title, summary).sentiment
                story_id = f"sty-{uuid4().hex[:16]}"
                record = NewsStoryRecord(
                    story_id=story_id,
                    dedup_signature=signature,
                    canonical_title=title,
                    sanitized_summary=summary,
                    primary_url=url,
                    primary_source_id=source_id,
                    primary_source_name=source_name[:160],
                    tickers_json=json.dumps(tickers, ensure_ascii=False),
                    event_type=event_type,
                    sentiment=sentiment,
                    verification_status="SINGLE_SOURCE",
                    credibility_multiplier=Decimal("0.60"),
                    novelty_multiplier=Decimal("1.00"),
                    reaction_multiplier=Decimal("1.00"),
                    taxonomy_base_score=TAXONOMY_BASE_SCORES[event_type],
                    impact_score=ZERO,
                    reaction_status="PENDING",
                    sources_count=1,
                    first_seen_utc=ts_pub,
                    last_seen_utc=ts_pub,
                )
                src_row = NewsStorySourceRecord(
                    story_id=story_id,
                    source_id=source_id,
                    source_name=source_name[:160],
                    tier=int(tier),
                    url=url,
                    title=title,
                    ts_published_utc=ts_pub,
                )
                session.add(record)
                session.flush()
                session.add(src_row)
                session.flush()
                sources_by_story[story_id] = [src_row]
                self._rescore_story(record, [src_row], now_utc=ref_now)
                candidates.append(record)
                created_stories += 1
                touched_story_ids.append(story_id)

            session.commit()

        # Hard rumor guard: emit callback strictly for OFFICIAL / CORROBORATED stories.
        if self._on_verified_story is not None and touched_story_ids:
            with self._session_factory() as session:
                for sid in touched_story_ids:
                    story_row = session.get(NewsStoryRecord, sid)
                    if story_row is None:
                        continue
                    if story_row.verification_status not in ("OFFICIAL", "CORROBORATED"):
                        continue
                    src_rows = list(
                        session.execute(
                            select(NewsStorySourceRecord).where(
                                NewsStorySourceRecord.story_id == sid
                            )
                        )
                        .scalars()
                        .all()
                    )
                    payload = _story_to_dict(story_row, src_rows)
                    try:
                        self._on_verified_story(payload)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("on_verified_story callback failed: %s", type(exc).__name__)

        return {
            "ingested": len(items),
            "created_stories": created_stories,
            "merged_sources": merged_sources,
            "skipped": skipped,
            "story_ids": touched_story_ids,
        }

    def _rescore_story(
        self,
        story: NewsStoryRecord,
        sources: list[NewsStorySourceRecord],
        *,
        now_utc: datetime,
    ) -> None:
        tickers = _parse_json_list(story.tickers_json)
        event_type = classify_event_type(story.canonical_title, story.sanitized_summary)
        # Keep non-noise taxonomy if a Tier-1 source reports factual content without rumor markers.
        if (
            event_type == "ANALYST_OPINION_OR_NOISE"
            and any(s.tier == 1 for s in sources)
            and story.event_type != "ANALYST_OPINION_OR_NOISE"
        ):
            event_type = story.event_type
        story.event_type = event_type
        taxonomy_base = TAXONOMY_BASE_SCORES.get(event_type, Decimal("30.00"))
        story.taxonomy_base_score = taxonomy_base

        ver_status, cred_mult = determine_verification_status(
            source_tiers=[int(s.tier) for s in sources],
            event_type=event_type,
            title=story.canonical_title,
            summary=story.sanitized_summary,
        )
        story.verification_status = ver_status
        story.credibility_multiplier = cred_mult

        novelty_mult = compute_novelty_multiplier(
            _ensure_utc(story.first_seen_utc),
            _ensure_utc(story.last_seen_utc),
        )
        story.novelty_multiplier = novelty_mult

        reaction = evaluate_market_reaction(
            self._market_store,
            tickers,
            _ensure_utc(story.first_seen_utc),
            now_utc=now_utc,
        )
        story.reaction_status = reaction.reaction_status
        story.reaction_multiplier = reaction.reaction_multiplier
        story.reaction_ticker = reaction.reaction_ticker
        story.price_delta_pct = reaction.price_delta_pct
        story.price_delta_atr = reaction.price_delta_atr
        story.volume_spike_ratio = reaction.volume_spike_ratio

        story.impact_score = compute_impact_score(
            taxonomy_base=taxonomy_base,
            credibility_multiplier=cred_mult,
            novelty_multiplier=novelty_mult,
            reaction_multiplier=reaction.reaction_multiplier,
        )

    async def refresh_now(self) -> dict[str, Any]:
        """Fetch all enabled Tier 1-3 sources with fault isolation and cluster stories."""
        batches = await self._registry.fetch_enabled_sources()
        combined: list[tuple[str, str, int, RawNewsItem]] = []
        source_statuses: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        for batch in batches:
            source_statuses.append(
                {
                    "source_id": batch.source_id,
                    "source_name": batch.source_name,
                    "tier": batch.tier,
                    "ok": batch.ok,
                    "items_fetched": len(batch.items),
                    "latency_ms": batch.latency_ms,
                    "error": batch.error,
                }
            )
            if not batch.ok and batch.error:
                errors[batch.source_id] = batch.error
            for item in batch.items:
                combined.append((batch.source_id, batch.source_name, batch.tier, item))

        stats = self.ingest_items(combined)
        return {
            "sources_checked": len(batches),
            "fetched": len(combined),
            "created_stories": stats["created_stories"],
            "merged_sources": stats["merged_sources"],
            "skipped": stats["skipped"],
            "errors": errors,
            "source_statuses": source_statuses,
        }

    def list_stories(
        self,
        *,
        ticker: str | None = None,
        only_my_tickers: bool = False,
        verification_status: str | None = None,
        hide_rumors: bool = False,
        event_type: str | None = None,
        min_impact: Decimal | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Query clustered stories with deterministic filters and pagination."""
        norm_ticker = ticker.strip().upper().lstrip("@") if ticker and ticker.strip() else None
        norm_ver = (
            verification_status.strip().upper()
            if verification_status and verification_status.strip()
            else None
        )
        norm_event = event_type.strip().upper() if event_type and event_type.strip() else None
        my_tickers: set[str] = set()
        if only_my_tickers and self._my_tickers_provider is not None:
            try:
                my_tickers = {t.upper() for t in self._my_tickers_provider() if t}
            except Exception:  # noqa: BLE001
                my_tickers = set()

        safe_limit = max(1, min(int(limit), 200))
        safe_offset = max(0, int(offset))

        with self._session_factory() as session:
            stmt = select(NewsStoryRecord).order_by(
                desc(NewsStoryRecord.first_seen_utc),
                desc(NewsStoryRecord.impact_score),
            )
            if norm_ver:
                statuses = [s.strip() for s in norm_ver.split(",") if s.strip()]
                if len(statuses) == 1:
                    stmt = stmt.where(NewsStoryRecord.verification_status == statuses[0])
                elif statuses:
                    stmt = stmt.where(NewsStoryRecord.verification_status.in_(statuses))
            if hide_rumors:
                stmt = stmt.where(NewsStoryRecord.verification_status != "RUMOR_OR_OPINION")
            if norm_event:
                stmt = stmt.where(NewsStoryRecord.event_type == norm_event)
            rows = list(session.execute(stmt).scalars().all())

            filtered: list[NewsStoryRecord] = []
            for row in rows:
                row_tickers = {t.upper() for t in _parse_json_list(row.tickers_json)}
                if norm_ticker and norm_ticker not in row_tickers:
                    continue
                if only_my_tickers and (not my_tickers or not (row_tickers & my_tickers)):
                    continue
                if min_impact is not None and row.impact_score < min_impact:
                    continue
                filtered.append(row)

            total_count = len(filtered)
            page_rows = filtered[safe_offset : safe_offset + safe_limit]
            page_ids = [r.story_id for r in page_rows]
            src_map: dict[str, list[NewsStorySourceRecord]] = {}
            if page_ids:
                src_rows = (
                    session.execute(
                        select(NewsStorySourceRecord).where(
                            NewsStorySourceRecord.story_id.in_(page_ids)
                        )
                    )
                    .scalars()
                    .all()
                )
                for sr in src_rows:
                    src_map.setdefault(sr.story_id, []).append(sr)

            items = [_story_to_dict(r, src_map.get(r.story_id, [])) for r in page_rows]

        return {
            "items": items,
            "total_count": total_count,
            "limit": safe_limit,
            "offset": safe_offset,
        }

    def seed_demo_stories(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        """Seed realistic multi-tier demo stories (OFFICIAL, CORROBORATED, SINGLE_SOURCE, RUMOR)."""
        self._registry.ensure_builtin_sources()
        ref_now = _ensure_utc(now_utc) if now_utc is not None else _ensure_utc(self._clock())

        demo_batch: list[tuple[str, str, int, RawNewsItem]] = [
            # OFFICIAL (Tier 1 + Tier 2 + Tier 3 clustered into 1 canonical story)
            (
                "moex_iss",
                "MOEX ISS — Новости",
                1,
                RawNewsItem(
                    title=(
                        "Сбербанк рекомендовал рекордные дивиденды 35,2 руб. "
                        "на акцию по итогам года"
                    ),
                    summary=(
                        "Наблюдательный совет Сбербанка рекомендовал направить на дивиденды "
                        "35,2 руб. на обыкновенную и привилегированную акцию."
                    ),
                    url="https://www.moex.com/n900101",
                    source_name="MOEX ISS — Новости",
                    ts_published_utc=ref_now - timedelta(minutes=12),
                ),
            ),
            (
                "interfax_fin",
                "Интерфакс — Финансы",
                2,
                RawNewsItem(
                    title="Сбербанк рекомендовал рекордные дивиденды 35,2 руб. на акцию",
                    summary=(
                        "Интерфакс: совет директоров Сбербанка рекомендовал дивиденды "
                        "35,2 руб. на акцию."
                    ),
                    url="https://www.interfax.ru/business/900101",
                    source_name="Интерфакс — Финансы",
                    ts_published_utc=ref_now - timedelta(minutes=10),
                ),
            ),
            (
                "smartlab_news",
                "Smart-Lab — Лента",
                3,
                RawNewsItem(
                    title=(
                        "Сбербанк рекомендовал рекордные дивиденды 35,2 руб. "
                        "на акцию по итогам года"
                    ),
                    summary="Обсуждение рекомендации Сбербанка по дивидендам 35,2 руб. на акцию.",
                    url="https://smart-lab.ru/blog/900101.php",
                    source_name="Smart-Lab — Лента",
                    ts_published_utc=ref_now - timedelta(minutes=8),
                ),
            ),
            # OFFICIAL CBR macro release
            (
                "cbr_official",
                "ЦБ РФ — Пресс-релизы",
                1,
                RawNewsItem(
                    title="Банк России сохранил жесткий сигнал по ключевой ставке 14,00%",
                    summary=(
                        "ЦБ РФ указал на сохранение проинфляционных рисков и оценил динамику "
                        "кредитования и рынка ОФЗ."
                    ),
                    url="https://www.cbr.ru/press/PR/?file=DEMO_CBR_30",
                    source_name="ЦБ РФ — Пресс-релизы",
                    ts_published_utc=ref_now - timedelta(minutes=25),
                ),
            ),
            # CORROBORATED (2 distinct Tier-2 agencies)
            (
                "tass_econ",
                "ТАСС — Экономика",
                2,
                RawNewsItem(
                    title="ЛУКОЙЛ утвердил программу обратного выкупа акций на рынке",
                    summary="Совет директоров ЛУКОЙЛа утвердил параметры байбэка акций компании.",
                    url="https://tass.ru/ekonomika/900202",
                    source_name="ТАСС — Экономика",
                    ts_published_utc=ref_now - timedelta(minutes=40),
                ),
            ),
            (
                "rbc_fin",
                "РБК — Новости",
                2,
                RawNewsItem(
                    title="ЛУКОЙЛ утвердил программу обратного выкупа акций",
                    summary="РБК подтверждает решение ЛУКОЙЛа о проведении программы buyback.",
                    url="https://www.rbc.ru/finances/900202",
                    source_name="РБК — Новости",
                    ts_published_utc=ref_now - timedelta(minutes=36),
                ),
            ),
            # SINGLE_SOURCE (1 Tier-2 agency, factual)
            (
                "prime_fin",
                "ПРАЙМ — Экономика",
                2,
                RawNewsItem(
                    title="Полюс опубликовал финансовые результаты по МСФО за полугодие",
                    summary="Выручка и EBITDA Полюса выросли на фоне высоких цен на золото.",
                    url="https://1prime.ru/900303.html",
                    source_name="ПРАЙМ — Экономика",
                    ts_published_utc=ref_now - timedelta(minutes=55),
                ),
            ),
            # RUMOR_OR_OPINION (Tier 3 + explicit rumor markers -> MUST NOT alert P0/P1 or shock)
            (
                "smartlab_news",
                "Smart-Lab — Лента",
                3,
                RawNewsItem(
                    title="По слухам Газпром может пересмотреть прогноз аналитиков по выплатам",
                    summary=(
                        "Источники утверждают, что целевая цена акций Газпрома якобы может "
                        "измениться в ближайший квартал."
                    ),
                    url="https://smart-lab.ru/blog/900404.php",
                    source_name="Smart-Lab — Лента",
                    ts_published_utc=ref_now - timedelta(minutes=15),
                ),
            ),
        ]
        return self.ingest_items(demo_batch, now_utc=ref_now)
