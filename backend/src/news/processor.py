"""Ticker extraction, text normalization, similarity scoring, and 6-hour deduplication."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

_URL_RE = re.compile(r"https?://\S+|www\.\S+|t\.me/\S+", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"#[a-zA-Zа-яА-ЯёЁ0-9_]+")
_NON_WORD_RE = re.compile(r"[^a-zа-я0-9\s]+")
_WHITESPACE_RE = re.compile(r"\s+")

_RUSSIAN_STOPWORDS: frozenset[str] = frozenset(
    {
        "в",
        "во",
        "на",
        "с",
        "со",
        "по",
        "за",
        "о",
        "об",
        "от",
        "до",
        "для",
        "из",
        "к",
        "ко",
        "у",
        "и",
        "а",
        "но",
        "или",
        "что",
        "как",
        "это",
        "так",
        "же",
        "не",
        "ни",
        "бы",
        "то",
        "при",
        "его",
        "ее",
        "их",
        "они",
        "мы",
        "вы",
        "он",
        "она",
        "все",
        "уже",
        "еще",
        "был",
        "была",
        "были",
        "будет",
        "года",
        "году",
        "год",
        "гг",
        "млн",
        "млрд",
        "трлн",
        "руб",
        "рублей",
        "тыс",
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "will",
        "into",
    }
)

# Word-boundary helper that works cleanly for Cyrillic/Latin/digits.
_B_START = r"(?<![a-zа-яё0-9])"
_B_END = r"(?![a-zа-яё0-9])"


def _compile_patterns(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


# Covers all 25 instruments from src/domain/universe.py plus MACRO.
TICKER_ALIAS_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "SBER": _compile_patterns(
        (
            r"\$sber\b",
            r"#sber\b",
            rf"{_B_START}sber{_B_END}",
            rf"{_B_START}sberp{_B_END}",
            rf"{_B_START}сбербанк[а-яё]*{_B_END}",
            rf"{_B_START}сбера?{_B_END}",
            rf"{_B_START}сберу{_B_END}",
            rf"{_B_START}сбером{_B_END}",
            rf"{_B_START}сбере{_B_END}",
            rf"{_B_START}sberbank{_B_END}",
        )
    ),
    "T": _compile_patterns(
        (
            # Strictly avoid matching standalone letter "T"/"Т"!
            r"\$t(?![a-zа-яё0-9])",
            r"#t(?![a-zа-яё0-9])",
            rf"{_B_START}тикер\s+t{_B_END}",
            rf"{_B_START}т[\s\-]банк[а-яё]*{_B_END}",
            rf"{_B_START}т[\s\-]технологи[а-яё]*{_B_END}",
            rf"{_B_START}тинькофф?[а-яё]*{_B_END}",
            rf"{_B_START}t[\s\-]bank{_B_END}",
            rf"{_B_START}t[\s\-]technolog[a-z]*{_B_END}",
            rf"{_B_START}tcs\s+group{_B_END}",
            rf"{_B_START}tcsg{_B_END}",
        )
    ),
    "LKOH": _compile_patterns(
        (
            r"\$lkoh\b",
            r"#lkoh\b",
            rf"{_B_START}lkoh{_B_END}",
            rf"{_B_START}лукойл[а-яё]*{_B_END}",
            rf"{_B_START}lukoil{_B_END}",
        )
    ),
    "GAZP": _compile_patterns(
        (
            r"\$gazp\b",
            r"#gazp\b",
            rf"{_B_START}gazp{_B_END}",
            rf"{_B_START}газпром[а-яё]*{_B_END}",
            rf"{_B_START}gazprom{_B_END}",
        )
    ),
    "ROSN": _compile_patterns(
        (
            r"\$rosn\b",
            r"#rosn\b",
            rf"{_B_START}rosn{_B_END}",
            rf"{_B_START}роснефт[а-яё]*{_B_END}",
            rf"{_B_START}rosneft{_B_END}",
        )
    ),
    "NVTK": _compile_patterns(
        (
            r"\$nvtk\b",
            r"#nvtk\b",
            rf"{_B_START}nvtk{_B_END}",
            rf"{_B_START}новатэк[а-яё]*{_B_END}",
            rf"{_B_START}novatek{_B_END}",
        )
    ),
    "YDEX": _compile_patterns(
        (
            r"\$ydex\b",
            r"#ydex\b",
            rf"{_B_START}ydex{_B_END}",
            rf"{_B_START}яндекс[а-яё]*{_B_END}",
            rf"{_B_START}yandex{_B_END}",
        )
    ),
    "GMKN": _compile_patterns(
        (
            r"\$gmkn\b",
            r"#gmkn\b",
            rf"{_B_START}gmkn{_B_END}",
            rf"{_B_START}норникел[а-яё]*{_B_END}",
            rf"{_B_START}норильск[а-яё]*\s+никел[а-яё]*{_B_END}",
            rf"{_B_START}nornickel{_B_END}",
        )
    ),
    "PLZL": _compile_patterns(
        (
            r"\$plzl\b",
            r"#plzl\b",
            rf"{_B_START}plzl{_B_END}",
            rf"{_B_START}полюс[а-яё]*{_B_END}",
            rf"{_B_START}polyus{_B_END}",
        )
    ),
    "IMOEXF": _compile_patterns(
        (
            r"\$imoexf\b",
            r"#imoexf\b",
            rf"{_B_START}imoexf{_B_END}",
            rf"{_B_START}вечн[а-яё]*\s+фьючерс[а-яё]*\s+на\s+индекс\s+мосбиржи{_B_END}",
        )
    ),
    "IMOEX": _compile_patterns(
        (
            r"\$imoex\b",
            r"#imoex\b",
            rf"{_B_START}imoex{_B_END}",
            rf"{_B_START}индекс[а-яё]*\s+мосбиржи{_B_END}",
            rf"{_B_START}индекс[а-яё]*\s+московск[а-яё]*\s+биржи{_B_END}",
        )
    ),
    "MOEX": _compile_patterns(
        (
            r"\$moex\b",
            r"#moex\b",
            rf"{_B_START}moex{_B_END}",
            rf"(?<!индекс\s)(?<!индекса\s)(?<!индексу\s){_B_START}мосбирж[а-яё]*{_B_END}",
            rf"(?<!индекс\s)(?<!индекса\s)(?<!индексу\s){_B_START}московск[а-яё]*\s+бирж[а-яё]*{_B_END}",
        )
    ),
    "VTBR": _compile_patterns(
        (
            r"\$vtbr\b",
            r"#vtbr\b",
            rf"{_B_START}vtbr{_B_END}",
            rf"{_B_START}втб{_B_END}",
            rf"{_B_START}vtb{_B_END}",
        )
    ),
    "TATN": _compile_patterns(
        (
            r"\$tatn\b",
            r"#tatn\b",
            rf"{_B_START}tatn{_B_END}",
            rf"{_B_START}tatnp{_B_END}",
            rf"{_B_START}татнефт[а-яё]*{_B_END}",
            rf"{_B_START}tatneft{_B_END}",
        )
    ),
    "CHMF": _compile_patterns(
        (
            r"\$chmf\b",
            r"#chmf\b",
            rf"{_B_START}chmf{_B_END}",
            rf"{_B_START}северстал[а-яё]*{_B_END}",
            rf"{_B_START}severstal{_B_END}",
        )
    ),
    "NLMK": _compile_patterns(
        (
            r"\$nlmk\b",
            r"#nlmk\b",
            rf"{_B_START}nlmk{_B_END}",
            rf"{_B_START}нлмк{_B_END}",
            rf"{_B_START}новолипецк[а-яё]*\s+металлург[а-яё]*{_B_END}",
        )
    ),
    "MTSS": _compile_patterns(
        (
            r"\$mtss\b",
            r"#mtss\b",
            rf"{_B_START}mtss{_B_END}",
            rf"{_B_START}мтс{_B_END}",
            rf"{_B_START}mts{_B_END}",
        )
    ),
    "ALRS": _compile_patterns(
        (
            r"\$alrs\b",
            r"#alrs\b",
            rf"{_B_START}alrs{_B_END}",
            rf"{_B_START}алрос[а-яё]*{_B_END}",
            rf"{_B_START}alrosa{_B_END}",
        )
    ),
    "AFLT": _compile_patterns(
        (
            r"\$aflt\b",
            r"#aflt\b",
            rf"{_B_START}aflt{_B_END}",
            rf"{_B_START}аэрофлот[а-яё]*{_B_END}",
            rf"{_B_START}aeroflot{_B_END}",
        )
    ),
    "PHOR": _compile_patterns(
        (
            r"\$phor\b",
            r"#phor\b",
            rf"{_B_START}phor{_B_END}",
            rf"{_B_START}фосагро{_B_END}",
            rf"{_B_START}phosagro{_B_END}",
        )
    ),
    "IRAO": _compile_patterns(
        (
            r"\$irao\b",
            r"#irao\b",
            rf"{_B_START}irao{_B_END}",
            rf"{_B_START}интер\s+рао{_B_END}",
            rf"{_B_START}inter\s+rao{_B_END}",
        )
    ),
    "SNGS": _compile_patterns(
        (
            r"\$sngs\b",
            r"#sngs\b",
            rf"{_B_START}sngs{_B_END}",
            rf"{_B_START}sngsp{_B_END}",
            rf"{_B_START}сургутнефтегаз[а-яё]*{_B_END}",
            rf"{_B_START}surgutneftegaz{_B_END}",
        )
    ),
    "CNYRUBF": _compile_patterns(
        (
            r"\$cnyrubf\b",
            r"#cnyrubf\b",
            rf"{_B_START}cnyrubf{_B_END}",
            rf"{_B_START}cny/rub{_B_END}",
            rf"{_B_START}юан[а-яё]*/рубл[а-яё]*{_B_END}",
            rf"{_B_START}курс[а-яё]*\s+юан[а-яё]*{_B_END}",
        )
    ),
    "USDRUBF": _compile_patterns(
        (
            r"\$usdrubf\b",
            r"#usdrubf\b",
            rf"{_B_START}usdrubf{_B_END}",
            rf"{_B_START}usd/rub{_B_END}",
            rf"{_B_START}доллар[а-яё]*/рубл[а-яё]*{_B_END}",
            rf"{_B_START}курс[а-яё]*\s+доллар[а-яё]*{_B_END}",
        )
    ),
    "GLDRUBF": _compile_patterns(
        (
            r"\$gldrubf\b",
            r"#gldrubf\b",
            rf"{_B_START}gldrubf{_B_END}",
            rf"{_B_START}золот[а-яё]*/рубл[а-яё]*{_B_END}",
            rf"{_B_START}вечн[а-яё]*\s+фьючерс[а-яё]*\s+на\s+золот[а-яё]*{_B_END}",
        )
    ),
    "MACRO": _compile_patterns(
        (
            rf"{_B_START}цб\s+рф{_B_END}",
            rf"{_B_START}банк[а-яё]*\s+росси[а-яё]*{_B_END}",
            rf"{_B_START}ключев[а-яё]*\s+ставк[а-яё]*{_B_END}",
            rf"{_B_START}ставк[а-яё]*\s+цб{_B_END}",
            rf"{_B_START}набиуллин[а-яё]*{_B_END}",
            rf"{_B_START}заботкин[а-яё]*{_B_END}",
            rf"{_B_START}инфляци[а-яё]*{_B_END}",
            rf"{_B_START}ввп{_B_END}",
            rf"{_B_START}минфин[а-яё]*{_B_END}",
            rf"{_B_START}денежн[а-яё]*[\s\-]кредитн[а-яё]*{_B_END}",
            rf"{_B_START}дкп{_B_END}",
            rf"{_B_START}офз{_B_END}",
            rf"{_B_START}росстат[а-яё]*{_B_END}",
            rf"{_B_START}cb\s+of\s+russia{_B_END}",
            rf"{_B_START}central\s+bank\s+of\s+russia{_B_END}",
            rf"{_B_START}key\s+rate{_B_END}",
        )
    ),
}


def extract_tickers(title: str, summary: str = "") -> list[str]:
    """Extract matched MOEX universe tickers and ``MACRO`` tag from news text."""
    text = f"{title} {summary}".strip()
    if not text:
        return []

    found: list[str] = []
    for ticker, patterns in TICKER_ALIAS_PATTERNS.items():
        if any(p.search(text) for p in patterns):
            found.append(ticker)

    # Central bank / macro events also impact the broad index perpetual future.
    if "MACRO" in found and "IMOEXF" not in found:
        found.append("IMOEXF")

    return found


def normalize_text(text: str) -> str:
    """Lowercase text and strip URLs, hashtags, emojis, punctuation, and extra spaces."""
    if not text:
        return ""
    lowered = text.lower().replace("ё", "е")
    no_urls = _URL_RE.sub(" ", lowered)
    no_tags = _HASHTAG_RE.sub(" ", no_urls)
    alnum = _NON_WORD_RE.sub(" ", no_tags)
    return _WHITESPACE_RE.sub(" ", alnum).strip()


def _content_tokens(normalized_text: str) -> list[str]:
    return [
        tok for tok in normalized_text.split() if len(tok) >= 2 and tok not in _RUSSIAN_STOPWORDS
    ]


def _bigrams(tokens: list[str]) -> set[tuple[str, str]]:
    if len(tokens) < 2:
        return set()
    return {(tokens[i], tokens[i + 1]) for i in range(len(tokens) - 1)}


def _jaccard(set_a: set[object], set_b: set[object]) -> float:
    if not set_a or not set_b:
        return 0.0
    inter = len(set_a & set_b)
    if inter == 0:
        return 0.0
    union = len(set_a | set_b)
    return inter / union


def compute_similarity(text_a: str, text_b: str) -> float:
    """Compute combined token Jaccard + bigram Jaccard similarity in ``[0.0, 1.0]``."""
    norm_a = normalize_text(text_a)
    norm_b = normalize_text(text_b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0

    toks_a = _content_tokens(norm_a)
    toks_b = _content_tokens(norm_b)
    set_a: set[object] = set(toks_a)
    set_b: set[object] = set(toks_b)
    token_sim = _jaccard(set_a, set_b)

    bi_a: set[object] = set(_bigrams(toks_a))
    bi_b: set[object] = set(_bigrams(toks_b))
    if bi_a and bi_b:
        bigram_sim = _jaccard(bi_a, bi_b)
        return 0.6 * token_sim + 0.4 * bigram_sim
    return token_sim


def build_dedup_key(normalized_text: str) -> str:
    """Build a stable SHA-256 prefix from the sorted top meaningful tokens."""
    tokens = _content_tokens(normalized_text)
    if not tokens:
        base = normalized_text or "empty"
    else:
        # Sort unique tokens by length desc then alphabetically to focus on key entities/terms.
        unique_tokens = sorted(set(tokens), key=lambda t: (-len(t), t))[:12]
        base = " ".join(sorted(unique_tokens))
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]


def is_duplicate_news(
    title_a: str,
    summary_a: str,
    tickers_a: list[str] | set[str],
    ts_a: datetime,
    title_b: str,
    summary_b: str,
    tickers_b: list[str] | set[str],
    ts_b: datetime,
    *,
    window_hours: float = 6.0,
) -> bool:
    """Return True if two news items are reposts within the sliding window."""
    if abs((ts_a - ts_b).total_seconds()) > window_hours * 3600.0:
        return False

    full_sim = compute_similarity(f"{title_a} {summary_a}", f"{title_b} {summary_b}")
    title_sim = compute_similarity(title_a, title_b)

    # Global threshold catches near-identical reposts even if tickers differed slightly.
    if full_sim >= 0.72:
        return True

    overlap = set(tickers_a) & set(tickers_b)
    if overlap:
        if full_sim >= 0.55:
            return True
        if title_sim >= 0.65 and len(_content_tokens(normalize_text(title_a))) >= 3:
            return True

    return False
