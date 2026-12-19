"""Strictly causal market regime classification for MOEX tickers.

Every bar ``i`` is classified using only historical bars ``<= i`` so the backtest
ML stress filter never introduces look-ahead bias.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

import numpy as np

from src.domain.models import Candle, DecimalModel
from src.ml.features import (
    EPS,
    CandleArrays,
    candles_to_arrays,
    compute_causal_atr,
    compute_causal_ema,
)

RegimeId = Literal[
    "calm_trend_up",
    "calm_trend_down",
    "choppy_range",
    "high_vol_stress",
]

REGIME_META: dict[RegimeId, tuple[str, str]] = {
    "calm_trend_up": (
        "Спокойный рост",
        "Трендовые и откатные стратегии обычно стабильнее; имеет смысл сопоставлять "
        "ширину стопа с текущим ATR.",
    ),
    "calm_trend_down": (
        "Нисходящий тренд",
        "Повышенный риск затяжного снижения; важнее строгий контроль размера позиции "
        "и дистанции до стопа.",
    ),
    "choppy_range": (
        "Нервный боковик / пила",
        "Трендовые сигналы чаще дают ложные срабатывания; в истории лучше работают "
        "сценарии возврата к среднему.",
    ),
    "high_vol_stress": (
        "Высокая волатильность / стресс",
        "Расширенный ценовой шум и резкие движения; при тестировании стратегий можно "
        "включить фильтр стрессовых дней.",
    ),
}

_LOOKBACK_TREND = 20
_BASELINE_WINDOW = 120


class MarketRegimeView(DecimalModel):
    """Current market regime snapshot for a single ticker."""

    ticker: str
    regime: RegimeId
    label_ru: str
    confidence_pct: float
    changed_at: str
    strategy_hint_ru: str
    atr_pct: float
    trend_slope_pct: float
    volatility_pct: float


def _compute_causal_metrics(
    closes: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute causal (atr_pct, vol_ann_pct, slope_pct, efficiency_ratio, ema20)."""
    n = len(closes)
    atr_14 = compute_causal_atr(highs, lows, closes, period=14)
    safe_close = np.where(closes > EPS, closes, 1.0)
    atr_pct = np.where(closes > EPS, (atr_14 / safe_close) * 100.0, 0.0)
    ema20 = compute_causal_ema(closes, period=20)

    log_ret = np.zeros(n, dtype=np.float64)
    if n > 1:
        prev = np.where(closes[:-1] > EPS, closes[:-1], 1.0)
        curr = np.where(closes[1:] > EPS, closes[1:], 1.0)
        log_ret[1:] = np.where((closes[:-1] > EPS) & (closes[1:] > EPS), np.log(curr / prev), 0.0)

    vol_ann_pct = np.zeros(n, dtype=np.float64)
    slope_pct = np.zeros(n, dtype=np.float64)
    eff_ratio = np.zeros(n, dtype=np.float64)
    annual_factor = math.sqrt(252.0) * 100.0

    for idx in range(n):
        v_start = max(1, idx - _LOOKBACK_TREND + 1)
        if idx >= 2:
            vol_ann_pct[idx] = float(np.std(log_ret[v_start : idx + 1])) * annual_factor

        lb = min(_LOOKBACK_TREND, idx)
        if lb >= 5:
            base_price = closes[idx - lb]
            if base_price > EPS:
                slope_pct[idx] = ((closes[idx] - base_price) / base_price) * 100.0
            total_move = abs(float(closes[idx] - closes[idx - lb]))
            path_len = float(np.sum(np.abs(np.diff(closes[idx - lb : idx + 1]))))
            eff_ratio[idx] = total_move / path_len if path_len > EPS else 0.0

    return atr_pct, vol_ann_pct, slope_pct, eff_ratio, ema20


def _classify_single_bar(
    idx: int,
    closes: np.ndarray,
    atr_pct: np.ndarray,
    vol_ann_pct: np.ndarray,
    slope_pct: np.ndarray,
    eff_ratio: np.ndarray,
    ema20: np.ndarray,
) -> tuple[RegimeId, float]:
    """Classify bar ``idx`` strictly from metrics at ``<= idx``."""
    b_start = max(0, idx - _BASELINE_WINDOW + 1)
    # Require a minimum causal baseline before trusting relative spike multipliers.
    if idx >= 30:
        base_atr = float(np.median(atr_pct[b_start : idx + 1]))
        base_vol = float(np.median(vol_ann_pct[b_start : idx + 1]))
    else:
        base_atr = 2.5
        base_vol = 30.0

    cur_atr = float(atr_pct[idx])
    cur_vol = float(vol_ann_pct[idx])
    cur_slope = float(slope_pct[idx])
    cur_eff = float(eff_ratio[idx])
    cur_close = float(closes[idx])
    cur_ema = float(ema20[idx])

    stress_atr_thr = max(3.5, base_atr * 1.45)
    stress_vol_thr = max(45.0, base_vol * 1.50)

    is_stress = cur_atr >= stress_atr_thr or cur_vol >= stress_vol_thr
    if is_stress:
        atr_ratio = cur_atr / stress_atr_thr if stress_atr_thr > EPS else 1.0
        vol_ratio = cur_vol / stress_vol_thr if stress_vol_thr > EPS else 1.0
        strength = max(atr_ratio, vol_ratio) - 1.0
        confidence = max(55.0, min(95.0, 62.0 + strength * 45.0))
        return "high_vol_stress", round(confidence, 1)

    if cur_slope >= 2.0 and cur_eff >= 0.30 and cur_close >= cur_ema:
        strength = min(1.0, (cur_slope - 2.0) / 10.0) * 0.6 + min(1.0, (cur_eff - 0.30) / 0.5) * 0.4
        confidence = max(55.0, min(94.0, 58.0 + strength * 36.0))
        return "calm_trend_up", round(confidence, 1)

    if cur_slope <= -2.0 and cur_eff >= 0.30 and cur_close <= cur_ema:
        strength = (
            min(1.0, (-cur_slope - 2.0) / 10.0) * 0.6 + min(1.0, (cur_eff - 0.30) / 0.5) * 0.4
        )
        confidence = max(55.0, min(94.0, 58.0 + strength * 36.0))
        return "calm_trend_down", round(confidence, 1)

    # Choppy / sideways range: higher confidence when efficiency is very low.
    chop_strength = max(0.0, 1.0 - (cur_eff / 0.35))
    confidence = max(52.0, min(90.0, 55.0 + chop_strength * 30.0))
    return "choppy_range", round(confidence, 1)


def compute_regime_history(
    candles: Sequence[Candle],
    *,
    arrays: CandleArrays | None = None,
) -> list[tuple[str, RegimeId]]:
    """Return strictly causal ``(YYYY-MM-DD, regime)`` sequence for all bars."""
    resolved = arrays if arrays is not None else candles_to_arrays(candles)
    n = len(resolved.closes)
    if n == 0:
        return []

    atr_pct, vol_ann_pct, slope_pct, eff_ratio, ema20 = _compute_causal_metrics(
        resolved.closes, resolved.highs, resolved.lows
    )
    history: list[tuple[str, RegimeId]] = []
    for idx in range(n):
        regime, _ = _classify_single_bar(
            idx, resolved.closes, atr_pct, vol_ann_pct, slope_pct, eff_ratio, ema20
        )
        history.append((resolved.dates[idx], regime))
    return history


def get_stress_dates(
    candles: Sequence[Candle],
    *,
    arrays: CandleArrays | None = None,
) -> set[str]:
    """Return ISO dates classified as ``high_vol_stress`` strictly causally."""
    return {
        date_str
        for date_str, regime in compute_regime_history(candles, arrays=arrays)
        if regime == "high_vol_stress"
    }


def classify_ticker_regime(
    ticker: str,
    candles: Sequence[Candle],
    *,
    arrays: CandleArrays | None = None,
) -> MarketRegimeView | None:
    """Classify the latest bar of ``ticker`` with causal history for ``changed_at``."""
    resolved = arrays if arrays is not None else candles_to_arrays(candles)
    n = len(resolved.closes)
    if n < 2:
        return None

    atr_pct, vol_ann_pct, slope_pct, eff_ratio, ema20 = _compute_causal_metrics(
        resolved.closes, resolved.highs, resolved.lows
    )

    last_idx = n - 1
    current_regime, confidence = _classify_single_bar(
        last_idx, resolved.closes, atr_pct, vol_ann_pct, slope_pct, eff_ratio, ema20
    )

    changed_at = resolved.dates[last_idx]
    for idx in range(last_idx - 1, -1, -1):
        prev_regime, _ = _classify_single_bar(
            idx, resolved.closes, atr_pct, vol_ann_pct, slope_pct, eff_ratio, ema20
        )
        if prev_regime == current_regime:
            changed_at = resolved.dates[idx]
        else:
            break

    label_ru, strategy_hint_ru = REGIME_META[current_regime]
    return MarketRegimeView(
        ticker=ticker.upper(),
        regime=current_regime,
        label_ru=label_ru,
        confidence_pct=confidence,
        changed_at=changed_at,
        strategy_hint_ru=strategy_hint_ru,
        atr_pct=round(float(atr_pct[last_idx]), 2),
        trend_slope_pct=round(float(slope_pct[last_idx]), 2),
        volatility_pct=round(float(vol_ann_pct[last_idx]), 2),
    )
