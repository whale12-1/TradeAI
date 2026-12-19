"""Fast deterministic Russian financial news classifier with optional LLM override."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

VALID_CATEGORIES: frozenset[str] = frozenset(
    {"DIVIDENDS", "EARNINGS", "CBR_MACRO", "SANCTIONS_REG", "CORPORATE", "MARKET"}
)
VALID_SENTIMENTS: frozenset[str] = frozenset({"POSITIVE", "NEGATIVE", "NEUTRAL"})


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    """Factual classification of a financial news item (never trade commands)."""

    category: str
    sentiment: str
    impact_score: int
    shock_level: str
    trigger_phrases: list[str]
    classified_by: str = "rules"


def shock_level_from_score(impact_score: int) -> str:
    """Map numeric impact score ``1..100`` to ``HIGH | MEDIUM | LOW``."""
    if impact_score >= 70:
        return "HIGH"
    if impact_score >= 40:
        return "MEDIUM"
    return "LOW"


_CATEGORY_RULES: tuple[tuple[str, int, tuple[tuple[str, re.Pattern[str], int], ...]], ...] = (
    (
        "CBR_MACRO",
        62,
        (
            ("ключевая ставка", re.compile(r"ключев[а-яё]*\s+ставк[а-яё]*", re.I), 24),
            ("ставка ЦБ", re.compile(r"ставк[а-яё]*\s+цб", re.I), 22),
            ("Банк России", re.compile(r"банк[а-яё]*\s+росси[а-яё]*|цб\s+рф", re.I), 16),
            ("Набиуллина", re.compile(r"набиуллин[а-яё]*", re.I), 14),
            ("инфляция", re.compile(r"инфляци[а-яё]*", re.I), 12),
            ("ДКП", re.compile(r"\bдкп\b|денежн[а-яё]*[\s\-]кредитн[а-яё]*", re.I), 12),
            ("ВВП", re.compile(r"\bввп\b", re.I), 10),
            ("Минфин", re.compile(r"минфин[а-яё]*", re.I), 10),
        ),
    ),
    (
        "SANCTIONS_REG",
        60,
        (
            (
                "санкции SDN/OFAC",
                re.compile(r"\bofac\b|\bsdn\b|блокирующ[а-яё]*\s+санкц", re.I),
                32,
            ),
            ("санкции", re.compile(r"санкци[а-яё]*", re.I), 22),
            ("делистинг", re.compile(r"делистинг[а-яё]*", re.I), 22),
            ("блокировка", re.compile(r"блокировк[а-яё]*|заморозк[а-яё]*", re.I), 16),
            ("ограничения", re.compile(r"ограничени[а-яё]*|запрет[а-яё]*", re.I), 12),
            ("налог/НДПИ", re.compile(r"\bндпи\b|налог[а-яё]*|экспортн[а-яё]*\s+пошлин", re.I), 16),
            ("штраф/предписание", re.compile(r"штраф[а-яё]*|предписани[а-яё]*|\bфас\b", re.I), 12),
        ),
    ),
    (
        "DIVIDENDS",
        58,
        (
            (
                "отмена дивидендов",
                re.compile(r"(отмен|отказ|не\s+выплачива|не\s+платит)[а-яё\s]{0,20}дивиденд", re.I),
                30,
            ),
            (
                "рекомендация по дивидендам",
                re.compile(r"рекомендовал[а-яё\s]{0,35}дивиденд", re.I),
                24,
            ),
            ("утвердил дивиденды", re.compile(r"утвердил[а-яё\s]{0,35}дивиденд", re.I), 22),
            ("дивиденды", re.compile(r"дивиденд[а-яё]*|дивдоходност[а-яё]*|dividend", re.I), 16),
            (
                "отсечка",
                re.compile(r"дивидендн[а-яё]*\s+отсечк|реестр[а-яё]*\s+акционер", re.I),
                10,
            ),
        ),
    ),
    (
        "EARNINGS",
        50,
        (
            ("чистая прибыль", re.compile(r"чист[а-яё]*\s+прибыл[а-яё]*", re.I), 18),
            ("отчетность МСФО", re.compile(r"\bмсфо\b|\bifrs\b", re.I), 16),
            ("отчетность РСБУ", re.compile(r"\bрсбу\b", re.I), 12),
            ("выручка", re.compile(r"выручк[а-яё]*", re.I), 12),
            ("EBITDA", re.compile(r"\bebitda\b", re.I), 14),
            ("убыток", re.compile(r"убыт[а-яё]*", re.I), 18),
            ("отчетность", re.compile(r"отчетност[а-яё]*|финансов[а-яё]*\s+результат", re.I), 10),
        ),
    ),
    (
        "CORPORATE",
        42,
        (
            ("байбэк", re.compile(r"байбэк[а-яё]*|buyback|обратн[а-яё]*\s+выкуп", re.I), 22),
            ("допэмиссия", re.compile(r"допэмисси[а-яё]*|размещени[а-яё]*\s+акций", re.I), 24),
            ("слияние/поглощение", re.compile(r"слияни[а-яё]*|поглощени[а-яё]*|m&a", re.I), 18),
            ("IPO/SPO", re.compile(r"\bipo\b|\bspo\b", re.I), 18),
            ("сплит", re.compile(r"\bсплит[а-яё]*", re.I), 16),
            ("редомициляция", re.compile(r"редомициляци[а-яё]*|реорганизаци[а-яё]*", re.I), 14),
            ("совет директоров", re.compile(r"совет[а-яё]*\s+директор", re.I), 10),
            (
                "контракт/сделка",
                re.compile(r"контракт[а-яё]*|соглашени[а-яё]*|сделк[а-яё]*", re.I),
                8,
            ),
        ),
    ),
)

_HIGH_IMPACT_BOOSTERS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("рекорд", re.compile(r"рекордн[а-яё]*|максимум[а-яё]*\s+за", re.I), 12),
    (
        "экстренно/внеочередно",
        re.compile(r"экстренн[а-яё]*|внеочередн[а-яё]*|срочн[а-яё]*", re.I),
        14,
    ),
    ("впервые", re.compile(r"\bвпервые\b", re.I), 8),
    ("резко/обвал", re.compile(r"обвал[а-яё]*|взлет[а-яё]*|резк[а-яё]*", re.I), 10),
)

# Directional sentiment cues for equities.
_RATE_HIKE_RE = re.compile(
    r"(повыс[а-яё]*|поднял[а-яё]*|повышени[а-яё]*|ужесточени[а-яё]*)"
    r"[\s\w]{0,30}(ключев[а-яё]*\s+ставк|ставк[а-яё]*|дкп)",
    re.I,
)
_RATE_CUT_RE = re.compile(
    r"(сниз[а-яё]*|опустил[а-яё]*|снижени[а-яё]*|смягчени[а-яё]*)"
    r"[\s\w]{0,30}(ключев[а-яё]*\s+ставк|ставк[а-яё]*|дкп)",
    re.I,
)
_HAWKISH_RE = re.compile(r"ястребин[а-яё]*|ускорен[а-яё]*\s+инфляц|рост[а-яё]*\s+инфляц", re.I)
_DOVISH_RE = re.compile(r"голубин[а-яё]*|замедлен[а-яё]*\s+инфляц|снижен[а-яё]*\s+инфляц", re.I)

_DIV_CANCEL_RE = re.compile(
    r"(отмен[а-яё]*|отказ[а-яё]*|не\s+выплачива[а-яё]*|не\s+платит[а-яё]*|отложил[а-яё]*)"
    r"[\s\w]{0,25}дивиденд",
    re.I,
)
_DIV_POSITIVE_RE = re.compile(
    r"(рекомендовал[а-яё]*|утвердил[а-яё]*|одобрил[а-яё]*|выплатит[а-яё]*)"
    r"[\s\w]{0,30}дивиденд",
    re.I,
)

_POSITIVE_TERMS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    (
        "рост прибыли/выручки",
        re.compile(
            r"(рост|вырос|увеличил|прибавил)[а-яё]*\s+(чист[а-яё]*\s+)?(прибыл|выручк|ebitda)", re.I
        ),
        3,
    ),
    ("рекорд", re.compile(r"рекордн[а-яё]*", re.I), 2),
    ("выше ожиданий", re.compile(r"выше\s+ожидани|выше\s+прогноз", re.I), 3),
    ("байбэк", re.compile(r"байбэк|buyback|обратн[а-яё]*\s+выкуп", re.I), 2),
    (
        "рост",
        re.compile(r"\bвырос[а-яё]*\b|\bрост[а-яё]*\b|\bподнялся\b|\bукрепил[а-яё]*\b", re.I),
        1,
    ),
    (
        "одобрение",
        re.compile(r"\bодобрил[а-яё]*\b|\bутвердил[а-яё]*\b|\bповысил[а-яё]*\s+прогноз", re.I),
        2,
    ),
)

_NEGATIVE_TERMS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("санкции", re.compile(r"санкци[а-яё]*|\bofac\b|\bsdn\b|блокирующ", re.I), 4),
    ("убыток", re.compile(r"чист[а-яё]*\s+убыт|убыток\b|убытки\b", re.I), 3),
    (
        "падение прибыли/выручки",
        re.compile(
            r"(сниз|упал|сократ|паден)[а-яё]*\s+(чист[а-яё]*\s+)?(прибыл|выручк|ebitda)", re.I
        ),
        3,
    ),
    ("ниже ожиданий", re.compile(r"ниже\s+ожидани|ниже\s+прогноз", re.I), 3),
    ("допэмиссия", re.compile(r"допэмисси[а-яё]*", re.I), 3),
    ("делистинг", re.compile(r"делистинг[а-яё]*", re.I), 4),
    ("налоги/штрафы", re.compile(r"\bндпи\b|повышени[а-яё]*\s+налог|штраф[а-яё]*", re.I), 2),
    (
        "падение/обвал",
        re.compile(r"\bобвал[а-яё]*\b|\bрухнул[а-яё]*\b|\bснижени[а-яё]*\b|\bупал[а-яё]*\b", re.I),
        1,
    ),
)


def classify_news(title: str, summary: str = "") -> ClassificationResult:
    """Classify a Russian/English financial news item deterministically (< 1 ms)."""
    text = f"{title} {summary}".strip()
    if not text:
        return ClassificationResult(
            category="MARKET",
            sentiment="NEUTRAL",
            impact_score=20,
            shock_level="LOW",
            trigger_phrases=[],
            classified_by="rules",
        )

    best_category = "MARKET"
    best_score = 0
    category_triggers: list[str] = []

    for category, base_score, patterns in _CATEGORY_RULES:
        matched_score = 0
        matched_phrases: list[str] = []
        for label, pattern, weight in patterns:
            if pattern.search(text):
                matched_score += weight
                matched_phrases.append(label)
        if matched_phrases:
            candidate_total = base_score + min(matched_score, 32)
            if candidate_total > best_score:
                best_score = candidate_total
                best_category = category
                category_triggers = matched_phrases

    if best_category == "MARKET":
        best_score = 26

    triggers: list[str] = list(dict.fromkeys(category_triggers))
    for label, pattern, boost in _HIGH_IMPACT_BOOSTERS:
        if pattern.search(text):
            best_score += boost
            if label not in triggers:
                triggers.append(label)

    # Sentiment determination tailored to equity market impact.
    pos_points = 0
    neg_points = 0

    if best_category == "CBR_MACRO" or _RATE_HIKE_RE.search(text) or _RATE_CUT_RE.search(text):
        if _RATE_HIKE_RE.search(text):
            neg_points += 5
            if "повышение ставки" not in triggers:
                triggers.append("повышение ставки")
            best_score = max(best_score, 82)
        elif _RATE_CUT_RE.search(text):
            pos_points += 5
            if "снижение ставки" not in triggers:
                triggers.append("снижение ставки")
            best_score = max(best_score, 78)
        if _HAWKISH_RE.search(text):
            neg_points += 2
        if _DOVISH_RE.search(text):
            pos_points += 2

    if _DIV_CANCEL_RE.search(text):
        neg_points += 5
        best_score = max(best_score, 78)
        if "отмена дивидендов" not in triggers:
            triggers.append("отмена дивидендов")
    elif _DIV_POSITIVE_RE.search(text):
        pos_points += 4

    for label, pattern, weight in _POSITIVE_TERMS:
        if pattern.search(text):
            pos_points += weight
            if label not in triggers and len(triggers) < 6:
                triggers.append(label)

    for label, pattern, weight in _NEGATIVE_TERMS:
        if pattern.search(text):
            neg_points += weight
            if label not in triggers and len(triggers) < 6:
                triggers.append(label)

    if pos_points > neg_points and pos_points >= 2:
        sentiment = "POSITIVE"
    elif neg_points > pos_points and neg_points >= 2:
        sentiment = "NEGATIVE"
    elif pos_points > neg_points:
        sentiment = "POSITIVE"
    elif neg_points > pos_points:
        sentiment = "NEGATIVE"
    else:
        sentiment = "NEUTRAL"

    impact_score = max(1, min(100, best_score))
    return ClassificationResult(
        category=best_category,
        sentiment=sentiment,
        impact_score=impact_score,
        shock_level=shock_level_from_score(impact_score),
        trigger_phrases=triggers[:6],
        classified_by="rules",
    )


def _extract_json_object(raw: str) -> dict[str, object] | None:
    text = raw.strip()
    if not text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def classify_with_optional_llm(
    title: str,
    summary: str = "",
    *,
    llm_caller: Callable[[str], Awaitable[str]] | None = None,
    timeout: float = 4.0,
) -> ClassificationResult:
    """Classify news with optional LLM JSON override, falling back to deterministic rules."""
    fallback = classify_news(title, summary)
    if llm_caller is None:
        return fallback

    prompt = (
        "Классифицируй финансовую новость MOEX строго в JSON без торговых рекомендаций.\n"
        'Формат: {"category": "DIVIDENDS|EARNINGS|CBR_MACRO|SANCTIONS_REG|CORPORATE|MARKET", '
        '"sentiment": "POSITIVE|NEGATIVE|NEUTRAL", "impact_score": 1-100, '
        '"trigger_phrases": ["..."]}\n'
        f"Заголовок: {title}\n"
        f"Текст: {summary[:400]}"
    )

    try:
        raw_reply = await asyncio.wait_for(llm_caller(prompt), timeout=timeout)
    except Exception:  # noqa: BLE001
        return fallback

    payload = _extract_json_object(raw_reply)
    if payload is None:
        return fallback

    category = str(payload.get("category", "")).upper().strip()
    sentiment = str(payload.get("sentiment", "")).upper().strip()
    raw_impact = payload.get("impact_score")
    raw_triggers = payload.get("trigger_phrases")

    if category not in VALID_CATEGORIES or sentiment not in VALID_SENTIMENTS:
        return fallback
    if not isinstance(raw_impact, int | float) or isinstance(raw_impact, bool):
        return fallback

    impact_score = int(round(raw_impact))
    if not 1 <= impact_score <= 100:
        return fallback

    triggers: list[str] = []
    if isinstance(raw_triggers, list):
        triggers = [str(item).strip()[:80] for item in raw_triggers if str(item).strip()][:6]

    return ClassificationResult(
        category=category,
        sentiment=sentiment,
        impact_score=impact_score,
        shock_level=shock_level_from_score(impact_score),
        trigger_phrases=triggers or fallback.trigger_phrases,
        classified_by="llm",
    )
