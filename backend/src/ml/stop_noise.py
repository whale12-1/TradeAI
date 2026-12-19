"""Empirical stop-loss noise analysis over historical daily adverse excursions.

Provides non-advisory probabilistic context showing how frequently normal market
noise over 1, 3, and 5 trading days reaches a specified stop-loss distance.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

import numpy as np

from src.domain.models import Candle, DecimalModel, q2
from src.ml.features import EPS, CandleArrays, candles_to_arrays, compute_causal_atr

Side = Literal["buy", "sell"]
_MAX_LOOKBACK_BARS = 250
_NOISE_ZONE_THRESHOLD_PCT = 55.0


class StopNoiseView(DecimalModel):
    """Stop-loss proximity assessment against empirical daily price noise."""

    ticker: str
    entry_price: Decimal
    stop_loss: Decimal
    side: Side
    atr_14: Decimal
    atr_14_pct: float
    stop_distance_atr: float
    noise_hit_prob_pct: float
    noise_hit_prob_1d_pct: float
    noise_hit_prob_3d_pct: float
    noise_hit_prob_5d_pct: float
    safe_stop_price: Decimal
    noise_band_low: Decimal
    noise_band_high: Decimal
    in_noise_zone: bool
    comment_ru: str


def _adverse_excursions(
    closes: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    horizon: int,
    direction: Literal["down", "up"],
) -> np.ndarray:
    """Compute relative adverse excursion over the next ``horizon`` bars."""
    n = len(closes)
    if n <= horizon:
        return np.empty(0, dtype=np.float64)

    count = n - horizon
    excursions = np.zeros(count, dtype=np.float64)
    for idx in range(count):
        base = closes[idx]
        if base <= EPS:
            continue
        if direction == "down":
            worst = float(np.min(lows[idx + 1 : idx + horizon + 1]))
            excursions[idx] = max(0.0, (base - worst) / base)
        else:
            worst = float(np.max(highs[idx + 1 : idx + horizon + 1]))
            excursions[idx] = max(0.0, (worst - base) / base)
    return excursions


def _hit_probability_pct(excursions: np.ndarray, stop_dist_rel: float) -> float:
    if stop_dist_rel <= 0.0:
        return 100.0
    if len(excursions) == 0:
        return 0.0
    return round(float(np.mean(excursions >= stop_dist_rel) * 100.0), 1)


def analyze_stop_noise(
    ticker: str,
    candles: Sequence[Candle],
    stop_loss: Decimal,
    *,
    entry_price: Decimal | None = None,
    side: Side = "buy",
    arrays: CandleArrays | None = None,
) -> StopNoiseView:
    """Estimate empirical probability that normal noise triggers ``stop_loss``."""
    resolved = arrays if arrays is not None else candles_to_arrays(candles)
    if len(resolved.closes) < 2:
        raise ValueError(f"Insufficient daily candles for stop-noise analysis: {ticker}")

    if len(resolved.closes) > _MAX_LOOKBACK_BARS:
        closes = resolved.closes[-_MAX_LOOKBACK_BARS:]
        highs = resolved.highs[-_MAX_LOOKBACK_BARS:]
        lows = resolved.lows[-_MAX_LOOKBACK_BARS:]
    else:
        closes = resolved.closes
        highs = resolved.highs
        lows = resolved.lows

    entry_dec = q2(entry_price) if entry_price is not None else q2(Decimal(str(closes[-1])))
    stop_dec = q2(stop_loss)
    entry_f = float(entry_dec)
    if entry_f <= EPS:
        raise ValueError("entry_price must be positive")

    atr_series = compute_causal_atr(highs, lows, closes, period=14)
    atr_14_f = max(0.0, float(atr_series[-1]))
    atr_14_dec = q2(Decimal(str(atr_14_f)))
    atr_14_rel = atr_14_f / entry_f
    atr_14_pct = round(atr_14_rel * 100.0, 2)

    adverse_dir: Literal["down", "up"] = "down" if side == "buy" else "up"
    exc_1d = _adverse_excursions(closes, highs, lows, 1, adverse_dir)
    exc_3d = _adverse_excursions(closes, highs, lows, 3, adverse_dir)
    exc_5d = _adverse_excursions(closes, highs, lows, 5, adverse_dir)

    exc_down_3d = _adverse_excursions(closes, highs, lows, 3, "down")
    exc_up_3d = _adverse_excursions(closes, highs, lows, 3, "up")

    stop_dist_abs = entry_dec - stop_dec if side == "buy" else stop_dec - entry_dec
    stop_dist_rel = float(stop_dist_abs) / entry_f
    stop_distance_atr = round(float(stop_dist_abs) / atr_14_f, 2) if atr_14_f > EPS else 0.0

    prob_1d = _hit_probability_pct(exc_1d, stop_dist_rel)
    prob_3d = _hit_probability_pct(exc_3d, stop_dist_rel)
    prob_5d = _hit_probability_pct(exc_5d, stop_dist_rel)

    # 85th percentile empirical 3-day noise, floored slightly to avoid zero width.
    noise_floor = max(atr_14_rel * 0.5, 0.002)
    p85_down = float(np.percentile(exc_down_3d, 85)) if len(exc_down_3d) > 0 else atr_14_rel
    p85_up = float(np.percentile(exc_up_3d, 85)) if len(exc_up_3d) > 0 else atr_14_rel
    p85_adverse = max(noise_floor, p85_down if side == "buy" else p85_up)

    if side == "buy":
        safe_stop_price = q2(Decimal(str(max(0.01, entry_f * (1.0 - p85_adverse)))))
    else:
        safe_stop_price = q2(Decimal(str(entry_f * (1.0 + p85_adverse))))

    band_down = max(noise_floor, p85_down)
    band_up = max(noise_floor, p85_up)
    noise_band_low = q2(Decimal(str(max(0.01, entry_f * (1.0 - band_down)))))
    noise_band_high = q2(Decimal(str(entry_f * (1.0 + band_up))))

    in_noise_zone = prob_3d > _NOISE_ZONE_THRESHOLD_PCT
    if stop_dist_rel <= 0.0:
        comment_ru = (
            "Уровень стопа расположен на цене входа или за ней с неблагоприятной стороны; "
            "расчёт носит справочный характер."
        )
    elif in_noise_zone:
        comment_ru = (
            f"Уровень стопа попадает в зону обычного рыночного шума: за 3 торговых дня "
            f"цена в истории касалась такой дистанции примерно в {prob_3d:.1f}% случаев. "
            f"Ориентир за пределами 85-го перцентиля шума: {safe_stop_price} ₽ "
            "(аналитическая оценка, не рекомендация)."
        )
    else:
        comment_ru = (
            f"Уровень стопа расположен за основной зоной 3-дневного шума "
            f"(вероятность касания по истории: {prob_3d:.1f}%). "
            f"Дистанция составляет {stop_distance_atr:.2f} ATR-14."
        )

    return StopNoiseView(
        ticker=ticker.upper(),
        entry_price=entry_dec,
        stop_loss=stop_dec,
        side=side,
        atr_14=atr_14_dec,
        atr_14_pct=atr_14_pct,
        stop_distance_atr=stop_distance_atr,
        noise_hit_prob_pct=prob_3d,
        noise_hit_prob_1d_pct=prob_1d,
        noise_hit_prob_3d_pct=prob_3d,
        noise_hit_prob_5d_pct=prob_5d,
        safe_stop_price=safe_stop_price,
        noise_band_low=noise_band_low,
        noise_band_high=noise_band_high,
        in_noise_zone=in_noise_zone,
        comment_ru=comment_ru,
    )
