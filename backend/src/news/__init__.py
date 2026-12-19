"""Stage 7 MOEX News Radar engine: sources, dedup processor, and classifier."""

from src.news.classifier import (
    ClassificationResult,
    classify_news,
    classify_with_optional_llm,
)
from src.news.processor import (
    build_dedup_key,
    compute_similarity,
    extract_tickers,
    is_duplicate_news,
    normalize_text,
)
from src.news.sources import (
    BUILTIN_SOURCES,
    VALID_SOURCE_TYPES,
    BuiltinSourceSpec,
    RawNewsItem,
    fetch_source,
    normalize_telegram_channel,
    parse_moex_sitenews_json,
    parse_rss_or_atom,
    parse_telegram_web_html,
    validate_news_source_url,
)

__all__ = [
    "BUILTIN_SOURCES",
    "VALID_SOURCE_TYPES",
    "BuiltinSourceSpec",
    "ClassificationResult",
    "RawNewsItem",
    "build_dedup_key",
    "classify_news",
    "classify_with_optional_llm",
    "compute_similarity",
    "extract_tickers",
    "fetch_source",
    "is_duplicate_news",
    "normalize_telegram_channel",
    "normalize_text",
    "parse_moex_sitenews_json",
    "parse_rss_or_atom",
    "parse_telegram_web_html",
    "validate_news_source_url",
]
