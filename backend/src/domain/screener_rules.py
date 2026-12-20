"""Structured screener rule schema and deterministic NL parsers (no eval, strict Decimal)."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator

from src.domain.alerts import AlertCreateRequest
from src.domain.models import ZERO, DecimalModel
from src.domain.risk_engine import parse_strict_decimal
from src.domain.universe import ALL_UNIVERSE_TICKERS

VALID_REGIMES: frozenset[str] = frozenset(
    {"calm_trend_up", "calm_trend_down", "choppy_range", "high_vol_stress"}
)
LIQUID_TURNOVER_RUB = Decimal("100000000")
_FORTS_EXTRA = frozenset({"IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF"})
_KNOWN_TICKERS = frozenset(ALL_UNIVERSE_TICKERS) | _FORTS_EXTRA

_NUM = r"(\d+(?:[.,]\d+)?)"


class ScreenerRuleQuery(DecimalModel):
    """Validated declarative screener filter (pure data, never evaluated as code)."""

    asset_class: Literal["all", "stock", "futures", "bond"] = "all"
    min_rvol: Decimal | None = None
    max_rvol: Decimal | None = None
    min_spread_bps: Decimal | None = None
    max_spread_bps: Decimal | None = None
    min_change_pct: Decimal | None = None
    max_change_pct: Decimal | None = None
    min_turnover_rub: Decimal | None = None
    regimes: list[str] | None = None
    vwap_position: Literal["above", "below"] | None = None
    orb_position: Literal["above", "below", "inside"] | None = None
    only_news_shock: bool = False
    search: str | None = Field(default=None, max_length=64)
    sort_by: Literal["turnover_rub", "rvol", "change_pct", "spread_bps", "vwap_dist_pct"] = (
        "turnover_rub"
    )
    sort_dir: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator(
        "min_rvol",
        "max_rvol",
        "min_spread_bps",
        "max_spread_bps",
        "min_change_pct",
        "max_change_pct",
        "min_turnover_rub",
        mode="before",
    )
    @classmethod
    def _decimals(cls, value: Any, info: Any) -> Decimal | None:
        if isinstance(value, str):
            value = value.replace(",", ".")
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("regimes", mode="before")
    @classmethod
    def _regimes(cls, value: Any) -> list[str] | None:
        if value is None:
            return None
        items = [value] if isinstance(value, str) else list(value)
        clean = [str(v).strip() for v in items if str(v).strip()]
        bad = [v for v in clean if v not in VALID_REGIMES]
        if bad:
            raise ValueError(f"Неизвестный RegimeId: {', '.join(bad)}")
        return clean or None


def _dec(raw: str) -> Decimal:
    return Decimal(raw.replace(",", "."))


def parse_nl_screener_query(text: str) -> ScreenerRuleQuery:
    """Deterministically translate a Russian/English screener request into a rule schema."""
    low = text.lower().replace("≥", ">=").replace("≤", "<=")
    data: dict[str, Any] = {}
    if re.search(r"облигац|офз|bond", low):
        data["asset_class"] = "bond"
    elif re.search(r"фьючерс|futures|forts", low):
        data["asset_class"] = "futures"
    elif re.search(r"акци|stock|equit", low):
        data["asset_class"] = "stock"
    if "ликвидн" in low:
        data["min_turnover_rub"] = LIQUID_TURNOVER_RUB

    if re.search(r"calm_trend_up|спокойн\w*\s+восходящ|спокойн\w*\s+рост", low):
        data["regimes"] = ["calm_trend_up"]
    elif re.search(r"calm_trend_down|спокойн\w*\s+нисходящ|спокойн\w*\s+паден", low):
        data["regimes"] = ["calm_trend_down"]
    elif re.search(r"choppy_range|боков|флэт|флет", low):
        data["regimes"] = ["choppy_range"]
    elif re.search(r"high_vol_stress|стресс|высок\w*\s+волатильн", low):
        data["regimes"] = ["high_vol_stress"]

    m = re.search(rf"rvol\s*(>=|<=|>|<)\s*{_NUM}", low)
    if m:
        data["min_rvol" if m.group(1).startswith(">") else "max_rvol"] = _dec(m.group(2))
    else:
        m = re.search(rf"rvol\s*(?:выше|больше|более|от)\s*{_NUM}", low)
        if m:
            data["min_rvol"] = _dec(m.group(1))
        m = re.search(rf"rvol\s*(?:ниже|меньше|менее|до)\s*{_NUM}", low)
        if m:
            data["max_rvol"] = _dec(m.group(1))

    m = re.search(rf"спред\w*\s*(?:до|<=|<|менее|меньше)\s*{_NUM}", low)
    if m:
        data["max_spread_bps"] = _dec(m.group(1))
    m = re.search(rf"спред\w*\s*(?:от|>=|>|более|больше)\s*{_NUM}", low)
    if m:
        data["min_spread_bps"] = _dec(m.group(1))

    m = re.search(r"%\s*дня\s*(>=|<=|>|<)\s*(-?\s*\d+(?:[.,]\d+)?)", low)
    if m:
        val = _dec(m.group(2).replace(" ", ""))
        data["min_change_pct" if m.group(1).startswith(">") else "max_change_pct"] = val
    m = re.search(rf"рост\w*\s*(?:более|больше|>|от)\s*{_NUM}", low)
    if m:
        data["min_change_pct"] = _dec(m.group(1))
    m = re.search(rf"падени\w*\s*(?:более|больше|>|от)\s*{_NUM}", low)
    if m:
        data["max_change_pct"] = -_dec(m.group(1))

    if re.search(r"выше\s+vwap|над\s+vwap|above\s+vwap", low):
        data["vwap_position"] = "above"
    elif re.search(r"ниже\s+vwap|под\s+vwap|below\s+vwap", low):
        data["vwap_position"] = "below"
    if re.search(r"внутри\s+(?:orb|орб)", low):
        data["orb_position"] = "inside"
    elif re.search(r"(?:выше|пробой\s+вверх|вверх)\s*(?:orb|орб)|(?:orb|орб)\s+вверх", low):
        data["orb_position"] = "above"
    elif re.search(r"(?:ниже|пробой\s+вниз|вниз)\s*(?:orb|орб)|(?:orb|орб)\s+вниз", low):
        data["orb_position"] = "below"
    if re.search(r"шок|новост", low):
        data["only_news_shock"] = True
    return ScreenerRuleQuery.model_validate(data)


def _find_ticker(text: str) -> str | None:
    for token in re.findall(r"@?([A-Za-z][A-Za-z0-9]{1,11})", text):
        up = str(token).upper()
        if up in _KNOWN_TICKERS:
            return up
    return None


def parse_nl_alert_specs(text: str) -> list[AlertCreateRequest]:
    """Translate a Russian alert request into 1-2 valid ``AlertCreateRequest`` specs."""
    ticker = _find_ticker(text)
    if ticker is None:
        raise ValueError("Не удалось определить тикер для алерта.")
    low = text.lower().replace("≥", ">=").replace("≤", "<=")
    note = f"AI Copilot: {text.strip()[:160]}"
    specs: list[AlertCreateRequest] = []
    repeatable = bool(re.search(r"повторя|каждый раз|repeat", low))
    mode: Literal["one_shot", "repeatable"] = "repeatable" if repeatable else "one_shot"

    if re.search(r"vwap", low):
        specs.append(
            AlertCreateRequest(ticker=ticker, rule_type="vwap_cross", mode=mode, note=note)
        )
    m = re.search(rf"rvol\s*(?:>=|>|выше|больше|более)\s*{_NUM}", low)
    if m:
        specs.append(
            AlertCreateRequest(
                ticker=ticker,
                rule_type="rvol_above",
                threshold=_dec(m.group(1)),
                mode=mode,
                note=note,
            )
        )
    m = re.search(
        rf"(?:цен\w*|price)?\s*(?:выше|>=|>|пробой\s+вверх)\s*{_NUM}(?!\s*(?:bps|%))", low
    )
    if m and not specs:
        specs.append(
            AlertCreateRequest(
                ticker=ticker,
                rule_type="price_above",
                threshold=_dec(m.group(1)),
                mode=mode,
                note=note,
            )
        )
    m = re.search(rf"(?:цен\w*|price)?\s*(?:ниже|<=|<|пробой\s+вниз)\s*{_NUM}", low)
    if m and not specs:
        specs.append(
            AlertCreateRequest(
                ticker=ticker,
                rule_type="price_below",
                threshold=_dec(m.group(1)),
                mode=mode,
                note=note,
            )
        )
    if not specs:
        raise ValueError(
            "Не удалось распознать условие алерта (price_above/price_below/vwap_cross/rvol_above)."
        )
    for spec in specs:
        if spec.threshold is not None and spec.threshold <= ZERO:
            raise ValueError("Порог алерта должен быть положительным.")
    return specs
