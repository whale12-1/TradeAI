"""Pure Decimal chart-zone geometry, pattern classification, and volume-profile analyzer."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from src.domain.models import (
    HUNDRED,
    ZERO,
    Candle,
    DecimalModel,
    Timeframe,
    compute_ema_series,
    q2,
    q4,
)

PatternType = Literal[
    "downtrend",
    "impulse_up",
    "consolidation",
    "dip_buy",
    "distribution",
    "sharp_gap",
]
VolumeTrend = Literal["rising", "fading", "flat"]
AnnotationKind = Literal["level", "poc", "support", "resistance"]

PATTERN_LABELS_RU: dict[PatternType, str] = {
    "downtrend": "Направленный слив / даунтренд",
    "impulse_up": "Ускорение вверх / импульс",
    "consolidation": "Консолидация / набор позиции",
    "dip_buy": "Выкуп пролива (длинные нижние тени)",
    "distribution": "Ложный пробой / распределение",
    "sharp_gap": "Резкий гэп",
}

VOLUME_TREND_LABELS_RU: dict[VolumeTrend, str] = {
    "rising": "Растущий объём",
    "fading": "Затухающий объём",
    "flat": "Стабильный объём",
}

_TWO = Decimal("2")
_THREE = Decimal("3")
_TEN = Decimal("10")
_GAP_THRESHOLD_PCT = Decimal("1.5")
_POC_BINS_DEFAULT = 16
_INTRADAY_TIMEFRAMES: frozenset[Timeframe] = frozenset({Timeframe.M1, Timeframe.M5, Timeframe.M15})
_TIMEFRAME_MINUTES: dict[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.M5: 5,
    Timeframe.M15: 15,
    Timeframe.H1: 60,
    Timeframe.D1: 1440,
}


class ZoneAnnotation(DecimalModel):
    """Horizontal level annotation returned for direct chart overlay."""

    price: str
    label: str
    kind: AnnotationKind
    color: str


class ZoneAnalysis(DecimalModel):
    """Full Decimal analysis of a user-selected chart zone."""

    ticker: str
    timeframe: Timeframe
    from_ts: str | None = None
    to_ts: str | None = None
    bars_count: int = 0
    duration_label_ru: str = "—"

    # Geometry
    open: Decimal | None = None
    close: Decimal | None = None
    change_rub: Decimal | None = None
    change_pct: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    range_pct: Decimal | None = None
    close_position_pct: Decimal | None = None

    # Pattern classification
    pattern_type: PatternType = "consolidation"
    pattern_label_ru: str = PATTERN_LABELS_RU["consolidation"]
    pattern_facts: list[str] = Field(default_factory=list)

    # Volume profile
    total_volume: Decimal = ZERO
    avg_volume: Decimal = ZERO
    baseline_volume: Decimal | None = None
    vol_ratio: Decimal | None = None
    volume_poc_price: Decimal | None = None
    volume_trend: VolumeTrend = "flat"
    volume_trend_label_ru: str = VOLUME_TREND_LABELS_RU["flat"]
    volume_bins: list[dict[str, str]] = Field(default_factory=list)

    # Key levels & context
    support_level: Decimal | None = None
    resistance_level: Decimal | None = None
    ema20: Decimal | None = None
    ema50: Decimal | None = None
    ema_context_ru: str = "Недостаточно истории для EMA."
    vwap: Decimal | None = None
    vwap_dist_pct: Decimal | None = None
    rsi14_start: Decimal | None = None
    rsi14_end: Decimal | None = None
    atr14: Decimal | None = None
    move_in_atr: Decimal | None = None

    # Overlay annotations, optional CNN summary & related news context
    chart_annotations: list[ZoneAnnotation] = Field(default_factory=list)
    cnn_analogues_summary: str | None = None
    related_news: list[dict[str, Any]] = Field(default_factory=list)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _round_price(value: Decimal) -> Decimal:
    """Use 2 decimals for standard RUB prices, 4 decimals for small quotes (< 10)."""
    return q4(value) if abs(value) < _TEN else q2(value)


def _parse_ts(value: datetime | str | None, *, is_end: bool = False) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ensure_utc(value)
    raw = str(value).strip()
    if not raw:
        return None
    # Date-only string YYYY-MM-DD -> inclusive full UTC day bounds.
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        time_part = "T23:59:59.999999+00:00" if is_end else "T00:00:00+00:00"
        return datetime.fromisoformat(raw + time_part)
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    parsed = datetime.fromisoformat(normalized)
    return _ensure_utc(parsed)


def _format_duration_ru(candles: list[Candle], timeframe: Timeframe) -> str:
    count = len(candles)
    if count == 0:
        return "—"
    if timeframe == Timeframe.D1:
        return f"{count} торг. дн."
    total_minutes = count * _TIMEFRAME_MINUTES[timeframe]
    if total_minutes < 60:
        return f"{total_minutes} мин"
    hours, rem_min = divmod(total_minutes, 60)
    if hours < 24:
        return f"{hours} ч {rem_min} мин" if rem_min > 0 else f"{hours} ч"
    days, rem_hours = divmod(hours, 24)
    return f"{days} дн. {rem_hours} ч" if rem_hours > 0 else f"{days} дн."


def _compute_rsi_series(closes: list[Decimal], period: int = 14) -> list[Decimal | None]:
    """Compute Wilder's RSI(period) strictly in Decimal."""
    n = len(closes)
    result: list[Decimal | None] = [None] * n
    if period <= 0 or n <= period:
        return result

    gains: list[Decimal] = []
    losses: list[Decimal] = []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(diff if diff > ZERO else ZERO)
        losses.append(-diff if diff < ZERO else ZERO)

    p_dec = Decimal(period)
    p_minus_1 = Decimal(period - 1)
    avg_gain = sum(gains, ZERO) / p_dec
    avg_loss = sum(losses, ZERO) / p_dec

    def _rsi_from_avgs(ag: Decimal, al: Decimal) -> Decimal:
        if al == ZERO:
            return HUNDRED if ag > ZERO else Decimal("50.00")
        rs = ag / al
        return q2(HUNDRED - (HUNDRED / (Decimal(1) + rs)))

    result[period] = _rsi_from_avgs(avg_gain, avg_loss)
    for i in range(period + 1, n):
        diff = closes[i] - closes[i - 1]
        gain = diff if diff > ZERO else ZERO
        loss = -diff if diff < ZERO else ZERO
        avg_gain = (avg_gain * p_minus_1 + gain) / p_dec
        avg_loss = (avg_loss * p_minus_1 + loss) / p_dec
        result[i] = _rsi_from_avgs(avg_gain, avg_loss)

    return result


def _compute_atr_series(candles: list[Candle], period: int = 14) -> list[Decimal | None]:
    """Compute Wilder's ATR(period) strictly in Decimal."""
    n = len(candles)
    result: list[Decimal | None] = [None] * n
    if period <= 0 or n < period:
        return result

    true_ranges: list[Decimal] = []
    for i, bar in enumerate(candles):
        if i == 0:
            tr = bar.high - bar.low
        else:
            prev_close = candles[i - 1].close
            tr = max(
                bar.high - bar.low,
                abs(bar.high - prev_close),
                abs(bar.low - prev_close),
            )
        true_ranges.append(tr if tr > ZERO else ZERO)

    p_dec = Decimal(period)
    p_minus_1 = Decimal(period - 1)
    atr = sum(true_ranges[:period], ZERO) / p_dec
    result[period - 1] = q4(atr)
    for i in range(period, n):
        atr = (atr * p_minus_1 + true_ranges[i]) / p_dec
        result[i] = q4(atr)

    return result


def _compute_volume_profile(
    zone: list[Candle],
    zone_low: Decimal,
    zone_high: Decimal,
    *,
    num_bins: int = _POC_BINS_DEFAULT,
) -> tuple[Decimal, list[dict[str, str]]]:
    """Build deterministic price-volume histogram across [zone_low, zone_high] and return POC."""
    if zone_high <= zone_low:
        total_vol = sum((c.volume for c in zone), ZERO)
        poc = _round_price(zone_high)
        return poc, [
            {
                "price_low": format(poc, "f"),
                "price_high": format(poc, "f"),
                "price_center": format(poc, "f"),
                "volume": format(q2(total_vol), "f"),
                "share_pct": "100.00" if total_vol > ZERO else "0.00",
            }
        ]

    step = (zone_high - zone_low) / Decimal(num_bins)
    bin_lows = [zone_low + step * Decimal(i) for i in range(num_bins)]
    bin_highs = [
        zone_high if i == num_bins - 1 else zone_low + step * Decimal(i + 1)
        for i in range(num_bins)
    ]
    bin_vols: list[Decimal] = [ZERO] * num_bins

    for bar in zone:
        vol = bar.volume if bar.volume > ZERO else ZERO
        if vol == ZERO:
            continue
        bar_span = bar.high - bar.low
        if bar_span <= ZERO:
            # Assign entire bar volume to the single bin containing close.
            idx = int((bar.close - zone_low) / step)
            idx = max(0, min(num_bins - 1, idx))
            bin_vols[idx] += vol
            continue
        for i in range(num_bins):
            ov_low = max(bar.low, bin_lows[i])
            ov_high = min(bar.high, bin_highs[i])
            if ov_high > ov_low:
                weight = (ov_high - ov_low) / bar_span
                bin_vols[i] += vol * weight

    total_vol = sum(bin_vols, ZERO)
    poc_idx = 0
    best_vol = bin_vols[0]
    for i in range(1, num_bins):
        if bin_vols[i] > best_vol:
            best_vol = bin_vols[i]
            poc_idx = i

    poc_center = (bin_lows[poc_idx] + bin_highs[poc_idx]) / _TWO
    poc_price = _round_price(poc_center)

    bins_out: list[dict[str, str]] = []
    for i in range(num_bins):
        center = _round_price((bin_lows[i] + bin_highs[i]) / _TWO)
        share = q2(bin_vols[i] / total_vol * HUNDRED) if total_vol > ZERO else ZERO
        bins_out.append(
            {
                "price_low": format(_round_price(bin_lows[i]), "f"),
                "price_high": format(_round_price(bin_highs[i]), "f"),
                "price_center": format(center, "f"),
                "volume": format(q2(bin_vols[i]), "f"),
                "share_pct": format(share, "f"),
            }
        )

    return poc_price, bins_out


def _classify_volume_trend(zone: list[Candle]) -> tuple[VolumeTrend, str]:
    n = len(zone)
    if n < 2:
        return "flat", VOLUME_TREND_LABELS_RU["flat"]
    mid = n // 2
    first_half = zone[:mid]
    second_half = zone[mid:]
    avg1 = sum((c.volume for c in first_half), ZERO) / Decimal(len(first_half))
    avg2 = sum((c.volume for c in second_half), ZERO) / Decimal(len(second_half))
    if avg1 <= ZERO:
        return "flat", VOLUME_TREND_LABELS_RU["flat"]
    ratio = avg2 / avg1
    if ratio >= Decimal("1.15"):
        return "rising", VOLUME_TREND_LABELS_RU["rising"]
    if ratio <= Decimal("0.85"):
        return "fading", VOLUME_TREND_LABELS_RU["fading"]
    return "flat", VOLUME_TREND_LABELS_RU["flat"]


def _classify_pattern(
    zone: list[Candle],
    *,
    prev_bar: Candle | None,
    change_pct: Decimal,
    range_pct: Decimal,
    close_position_pct: Decimal,
) -> tuple[PatternType, str, list[str]]:
    n = len(zone)
    bull_count = sum(1 for c in zone if c.close > c.open)
    bear_count = sum(1 for c in zone if c.close < c.open)
    bull_share = q2(Decimal(bull_count) / Decimal(n) * HUNDRED)
    bear_share = q2(Decimal(bear_count) / Decimal(n) * HUNDRED)

    total_upper = ZERO
    total_lower = ZERO
    total_span = ZERO
    for c in zone:
        span = c.high - c.low
        if span > ZERO:
            total_span += span
            total_upper += c.high - max(c.open, c.close)
            total_lower += min(c.open, c.close) - c.low

    upper_wick_ratio = (total_upper / total_span) if total_span > ZERO else ZERO
    lower_wick_ratio = (total_lower / total_span) if total_span > ZERO else ZERO
    upper_wick_pct = q2(upper_wick_ratio * HUNDRED)
    lower_wick_pct = q2(lower_wick_ratio * HUNDRED)

    # Detect gaps > 1.5% (both entry gap into the zone and internal bar-to-bar gaps).
    max_gap_pct = ZERO
    gap_count = 0
    if prev_bar is not None and prev_bar.close > ZERO:
        entry_gap = abs(zone[0].open - prev_bar.close) / prev_bar.close * HUNDRED
        if entry_gap > _GAP_THRESHOLD_PCT:
            gap_count += 1
        if entry_gap > max_gap_pct:
            max_gap_pct = entry_gap
    for i in range(1, n):
        p_close = zone[i - 1].close
        if p_close > ZERO:
            gap = abs(zone[i].open - p_close) / p_close * HUNDRED
            if gap > _GAP_THRESHOLD_PCT:
                gap_count += 1
            if gap > max_gap_pct:
                max_gap_pct = gap

    # Second-half acceleration comparison.
    half_fact: str | None = None
    if n >= 4:
        mid = n // 2
        h1_open = zone[0].open
        h1_close = zone[mid - 1].close
        h2_open = zone[mid].open
        h2_close = zone[-1].close
        if h1_open > ZERO and h2_open > ZERO:
            h1_pct = q2((h1_close - h1_open) / h1_open * HUNDRED)
            h2_pct = q2((h2_close - h2_open) / h2_open * HUNDRED)
            if abs(h2_pct) > abs(h1_pct) * Decimal("1.3") and (
                (h1_pct >= ZERO and h2_pct > ZERO) or (h1_pct <= ZERO and h2_pct < ZERO)
            ):
                half_fact = f"Ускорение во 2-й половине зоны: {h2_pct:+}% против {h1_pct:+}% в 1-й."
            else:
                half_fact = f"Динамика половин: 1-я {h1_pct:+}%, 2-я {h2_pct:+}%."

    facts: list[str] = [
        f"Бычьих свечей: {bull_count}/{n} ({bull_share}%), "
        f"медвежьих: {bear_count}/{n} ({bear_share}%).",
        f"Доля теней: верхние {upper_wick_pct}%, нижние {lower_wick_pct}%.",
    ]
    if half_fact is not None:
        facts.append(half_fact)
    if gap_count > 0:
        facts.append(f"Обнаружены гэпы > 1.5%: {gap_count} шт. (максимальный {q2(max_gap_pct)}%).")

    # Deterministic priority classification.
    is_sharp_gap = gap_count >= 1 and (
        max_gap_pct >= Decimal("3.0")
        or range_pct <= ZERO
        or max_gap_pct >= range_pct * Decimal("0.25")
    )
    if is_sharp_gap:
        ptype: PatternType = "sharp_gap"
    elif (
        lower_wick_ratio >= Decimal("0.42")
        and lower_wick_ratio >= upper_wick_ratio * Decimal("1.4")
        and close_position_pct >= Decimal("45")
    ):
        ptype = "dip_buy"
    elif (
        upper_wick_ratio >= Decimal("0.42")
        and upper_wick_ratio >= lower_wick_ratio * Decimal("1.4")
        and close_position_pct <= Decimal("55")
    ):
        ptype = "distribution"
    elif (
        change_pct <= Decimal("-1.0")
        and close_position_pct <= Decimal("40")
        and bear_share >= Decimal("55")
    ) or change_pct <= Decimal("-2.0"):
        ptype = "downtrend"
    elif (
        change_pct >= Decimal("1.0")
        and close_position_pct >= Decimal("60")
        and bull_share >= Decimal("55")
    ) or change_pct >= Decimal("2.0"):
        ptype = "impulse_up"
    else:
        ptype = "consolidation"

    return ptype, PATTERN_LABELS_RU[ptype], facts


def _format_ema_context_ru(
    close: Decimal,
    ema20: Decimal | None,
    ema50: Decimal | None,
) -> str:
    if ema20 is None and ema50 is None:
        return "Недостаточно истории для EMA20/EMA50."
    if ema20 is not None and ema50 is None:
        pos = "выше" if close >= ema20 else "ниже"
        return f"Закрытие {pos} EMA20 ({_round_price(ema20)})."
    assert ema20 is not None and ema50 is not None
    if close >= ema20 and close >= ema50:
        return "Цена выше EMA20 и EMA50 (бычий контекст)."
    if close <= ema20 and close <= ema50:
        return "Цена ниже EMA20 и EMA50 (медвежий контекст)."
    return "Цена между EMA20 и EMA50 (смешанный контекст)."


def _fetch_cnn_summary(
    ticker: str,
    start_ts: datetime,
    end_ts: datetime,
    *,
    ml_service: Any | None,
) -> str | None:
    if ml_service is None or not hasattr(ml_service, "analyze_analogues"):
        return None
    try:
        report = ml_service.analyze_analogues(
            ticker,
            start_date=start_ts.date().isoformat(),
            end_date=end_ts.date().isoformat(),
            top_k=5,
        )
        summary = getattr(report, "summary_ru", None)
        return str(summary) if summary else None
    except Exception:  # noqa: BLE001
        return None


def analyze_zone(
    ticker: str,
    timeframe: Timeframe,
    from_ts: datetime | str | None,
    to_ts: datetime | str | None,
    *,
    market_store: Any | None = None,
    candles: list[Candle] | None = None,
    ml_service: Any | None = None,
    related_news: list[dict[str, Any]] | None = None,
) -> ZoneAnalysis:
    """Analyze a chart zone [from_ts, to_ts] using strict Decimal calculations."""
    symbol = ticker.upper().strip().lstrip("@")
    parsed_from = _parse_ts(from_ts, is_end=False)
    parsed_to = _parse_ts(to_ts, is_end=True)

    # Swap inverted bounds defensively.
    if parsed_from is not None and parsed_to is not None and parsed_from > parsed_to:
        parsed_from, parsed_to = parsed_to, parsed_from

    all_candles: list[Candle]
    if candles is not None:
        all_candles = list(candles)
    elif market_store is not None and hasattr(market_store, "get_candles"):
        all_candles = list(market_store.get_candles(symbol, timeframe, limit=2000))
    else:
        all_candles = []

    all_candles.sort(key=lambda c: _ensure_utc(c.ts))

    matched_indices: list[int] = []
    for idx, bar in enumerate(all_candles):
        bar_ts = _ensure_utc(bar.ts)
        if parsed_from is not None and bar_ts < parsed_from:
            continue
        if parsed_to is not None and bar_ts > parsed_to:
            continue
        matched_indices.append(idx)

    if not matched_indices:
        return ZoneAnalysis(
            ticker=symbol,
            timeframe=timeframe,
            from_ts=parsed_from.isoformat() if parsed_from else None,
            to_ts=parsed_to.isoformat() if parsed_to else None,
            bars_count=0,
            duration_label_ru="—",
            pattern_type="consolidation",
            pattern_label_ru=PATTERN_LABELS_RU["consolidation"],
            pattern_facts=["В выбранном диапазоне нет свечей."],
            volume_trend="flat",
            volume_trend_label_ru="Нет данных",
            ema_context_ru="Недостаточно истории для EMA.",
            chart_annotations=[],
            related_news=list(related_news) if related_news else [],
        )

    start_idx = matched_indices[0]
    end_idx = matched_indices[-1]
    zone = [all_candles[i] for i in matched_indices]
    prev_bar = all_candles[start_idx - 1] if start_idx > 0 else None

    zone_open = _round_price(zone[0].open)
    zone_close = _round_price(zone[-1].close)
    zone_high = _round_price(max(c.high for c in zone))
    zone_low = _round_price(min(c.low for c in zone))
    change_rub = _round_price(zone_close - zone_open)
    change_pct = (
        q2((zone[-1].close - zone[0].open) / zone[0].open * HUNDRED)
        if zone[0].open > ZERO
        else ZERO
    )
    raw_low = min(c.low for c in zone)
    raw_high = max(c.high for c in zone)
    range_pct = q2((raw_high - raw_low) / raw_low * HUNDRED) if raw_low > ZERO else ZERO
    span = raw_high - raw_low
    close_position_pct = (
        q2((zone[-1].close - raw_low) / span * HUNDRED) if span > ZERO else Decimal("50.00")
    )

    pattern_type, pattern_label_ru, pattern_facts = _classify_pattern(
        zone,
        prev_bar=prev_bar,
        change_pct=change_pct,
        range_pct=range_pct,
        close_position_pct=close_position_pct,
    )

    # Volume metrics
    total_volume = q2(sum((c.volume for c in zone), ZERO))
    avg_volume = q2(total_volume / Decimal(len(zone)))
    prior_window_size = max(len(zone), 20)
    prior_start = max(0, start_idx - prior_window_size)
    prior_bars = all_candles[prior_start:start_idx]
    if prior_bars:
        baseline_volume: Decimal | None = q2(
            sum((c.volume for c in prior_bars), ZERO) / Decimal(len(prior_bars))
        )
        vol_ratio: Decimal | None = (
            q2(avg_volume / baseline_volume)
            if baseline_volume is not None and baseline_volume > ZERO
            else None
        )
    else:
        baseline_volume = None
        vol_ratio = None

    poc_price, volume_bins = _compute_volume_profile(zone, raw_low, raw_high)
    volume_trend, volume_trend_label_ru = _classify_volume_trend(zone)

    # Levels & indicators across full history up to end_idx
    closes = [c.close for c in all_candles[: end_idx + 1]]
    ema20_series = compute_ema_series(closes, 20)
    ema50_series = compute_ema_series(closes, 50)
    raw_ema20 = ema20_series[end_idx]
    raw_ema50 = ema50_series[end_idx]
    ema20 = _round_price(raw_ema20) if raw_ema20 is not None else None
    ema50 = _round_price(raw_ema50) if raw_ema50 is not None else None
    ema_context_ru = _format_ema_context_ru(zone[-1].close, ema20, ema50)

    # Intraday VWAP strictly for 1m / 5m / 15m
    vwap: Decimal | None = None
    vwap_dist_pct: Decimal | None = None
    if timeframe in _INTRADAY_TIMEFRAMES:
        tp_vol_sum = ZERO
        vol_sum = ZERO
        for bar in zone:
            if bar.volume > ZERO:
                tp = (bar.high + bar.low + bar.close) / _THREE
                tp_vol_sum += tp * bar.volume
                vol_sum += bar.volume
        if vol_sum > ZERO:
            raw_vwap = tp_vol_sum / vol_sum
            vwap = _round_price(raw_vwap)
            if raw_vwap > ZERO:
                vwap_dist_pct = q2((zone[-1].close - raw_vwap) / raw_vwap * HUNDRED)

    # Wilder RSI(14) & ATR(14)
    rsi_series = _compute_rsi_series(closes, 14)
    rsi14_start = rsi_series[start_idx]
    rsi14_end = rsi_series[end_idx]

    atr_series = _compute_atr_series(all_candles[: end_idx + 1], 14)
    raw_atr = atr_series[end_idx]
    atr14 = _round_price(raw_atr) if raw_atr is not None else None
    move_in_atr = (
        q2(abs(zone[-1].close - zone[0].open) / raw_atr)
        if raw_atr is not None and raw_atr > ZERO
        else None
    )

    support_level = zone_low
    resistance_level = zone_high
    chart_annotations = [
        ZoneAnnotation(
            price=format(poc_price, "f"),
            label="Volume POC",
            kind="poc",
            color="#f59e0b",
        ),
        ZoneAnnotation(
            price=format(support_level, "f"),
            label="Поддержка зоны",
            kind="support",
            color="#10b981",
        ),
        ZoneAnnotation(
            price=format(resistance_level, "f"),
            label="Сопротивление зоны",
            kind="resistance",
            color="#f43f5e",
        ),
    ]

    actual_from = _ensure_utc(zone[0].ts)
    actual_to = _ensure_utc(zone[-1].ts)
    cnn_summary = _fetch_cnn_summary(
        symbol,
        actual_from,
        actual_to,
        ml_service=ml_service,
    )

    return ZoneAnalysis(
        ticker=symbol,
        timeframe=timeframe,
        from_ts=actual_from.isoformat(),
        to_ts=actual_to.isoformat(),
        bars_count=len(zone),
        duration_label_ru=_format_duration_ru(zone, timeframe),
        open=zone_open,
        close=zone_close,
        change_rub=change_rub,
        change_pct=change_pct,
        high=zone_high,
        low=zone_low,
        range_pct=range_pct,
        close_position_pct=close_position_pct,
        pattern_type=pattern_type,
        pattern_label_ru=pattern_label_ru,
        pattern_facts=pattern_facts,
        total_volume=total_volume,
        avg_volume=avg_volume,
        baseline_volume=baseline_volume,
        vol_ratio=vol_ratio,
        volume_poc_price=poc_price,
        volume_trend=volume_trend,
        volume_trend_label_ru=volume_trend_label_ru,
        volume_bins=volume_bins,
        support_level=support_level,
        resistance_level=resistance_level,
        ema20=ema20,
        ema50=ema50,
        ema_context_ru=ema_context_ru,
        vwap=vwap,
        vwap_dist_pct=vwap_dist_pct,
        rsi14_start=rsi14_start,
        rsi14_end=rsi14_end,
        atr14=atr14,
        move_in_atr=move_in_atr,
        chart_annotations=chart_annotations,
        cnn_analogues_summary=cnn_summary,
        related_news=list(related_news) if related_news else [],
    )
