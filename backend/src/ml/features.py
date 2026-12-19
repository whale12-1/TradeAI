"""Strictly causal feature extraction for daily MOEX candle windows.

Every feature at bar index ``i`` is computed solely from candles ``<= i`` so that
altering any future candle never changes earlier feature tensors or summaries.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from src.domain.models import Candle

WINDOW_SIZE = 20
FEATURE_CHANNELS = 11
EPS = 1e-8


@dataclass(frozen=True)
class CandleArrays:
    """Float64 arrays extracted from chronologically sorted candles."""

    dates: list[str]
    opens: np.ndarray
    highs: np.ndarray
    lows: np.ndarray
    closes: np.ndarray
    volumes: np.ndarray


@dataclass(frozen=True)
class CausalIndicators:
    """Strictly causal technical indicators aligned with ``CandleArrays``."""

    ret_5d: np.ndarray
    ret_20d: np.ndarray
    atr_14: np.ndarray
    atr_14_pct: np.ndarray
    rsi_14: np.ndarray
    ema_20: np.ndarray
    ema_50: np.ndarray
    rs_imoex_5d: np.ndarray


def candles_to_arrays(candles: Sequence[Candle]) -> CandleArrays:
    """Convert candles into sorted float64 NumPy arrays (deduped by date)."""
    if not candles:
        empty = np.empty(0, dtype=np.float64)
        return CandleArrays([], empty, empty, empty, empty, empty)

    ordered = sorted(candles, key=lambda c: c.ts)
    dates: list[str] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    volumes: list[float] = []

    for candle in ordered:
        date_str = candle.ts.strftime("%Y-%m-%d")
        if dates and dates[-1] == date_str:
            opens[-1] = float(candle.open)
            highs[-1] = float(candle.high)
            lows[-1] = float(candle.low)
            closes[-1] = float(candle.close)
            volumes[-1] = max(0.0, float(candle.volume))
            continue
        dates.append(date_str)
        opens.append(float(candle.open))
        highs.append(float(candle.high))
        lows.append(float(candle.low))
        closes.append(float(candle.close))
        volumes.append(max(0.0, float(candle.volume)))

    return CandleArrays(
        dates=dates,
        opens=np.asarray(opens, dtype=np.float64),
        highs=np.asarray(highs, dtype=np.float64),
        lows=np.asarray(lows, dtype=np.float64),
        closes=np.asarray(closes, dtype=np.float64),
        volumes=np.asarray(volumes, dtype=np.float64),
    )


def compute_causal_ema(values: np.ndarray, period: int) -> np.ndarray:
    """Compute standard EMA strictly forward from index 0."""
    n = len(values)
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out
    alpha = 2.0 / (period + 1.0)
    out[0] = values[0]
    for idx in range(1, n):
        out[idx] = alpha * values[idx] + (1.0 - alpha) * out[idx - 1]
    return out


def compute_causal_atr(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int = 14,
) -> np.ndarray:
    """Compute Wilder ATR-14 strictly forward from index 0."""
    n = len(closes)
    atr = np.zeros(n, dtype=np.float64)
    if n == 0:
        return atr

    tr = np.empty(n, dtype=np.float64)
    tr[0] = max(0.0, float(highs[0] - lows[0]))
    for idx in range(1, n):
        prev_close = closes[idx - 1]
        tr[idx] = max(
            float(highs[idx] - lows[idx]),
            abs(float(highs[idx] - prev_close)),
            abs(float(lows[idx] - prev_close)),
        )

    if n < period:
        running = 0.0
        for idx in range(n):
            running += tr[idx]
            atr[idx] = running / float(idx + 1)
        return atr

    seed = float(np.mean(tr[:period]))
    for idx in range(period):
        atr[idx] = float(np.mean(tr[: idx + 1]))
    atr[period - 1] = seed
    prev = seed
    for idx in range(period, n):
        prev = (prev * (period - 1) + tr[idx]) / float(period)
        atr[idx] = prev
    return atr


def compute_causal_rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Compute Wilder RSI-14 strictly forward (range 0..100, neutral 50 at start)."""
    n = len(closes)
    rsi = np.full(n, 50.0, dtype=np.float64)
    if n <= 1:
        return rsi

    deltas = np.diff(closes)
    gains = np.maximum(deltas, 0.0)
    losses = np.maximum(-deltas, 0.0)

    if n <= period:
        avg_gain = 0.0
        avg_loss = 0.0
        for idx in range(1, n):
            avg_gain = (avg_gain * (idx - 1) + gains[idx - 1]) / float(idx)
            avg_loss = (avg_loss * (idx - 1) + losses[idx - 1]) / float(idx)
            if avg_loss <= EPS:
                rsi[idx] = 100.0 if avg_gain > EPS else 50.0
            else:
                rs = avg_gain / avg_loss
                rsi[idx] = 100.0 - (100.0 / (1.0 + rs))
        return rsi

    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    for idx in range(1, period):
        g = float(np.mean(gains[:idx]))
        loss_val = float(np.mean(losses[:idx]))
        if loss_val <= EPS:
            rsi[idx] = 100.0 if g > EPS else 50.0
        else:
            rsi[idx] = 100.0 - (100.0 / (1.0 + g / loss_val))

    if avg_loss <= EPS:
        rsi[period] = 100.0 if avg_gain > EPS else 50.0
    else:
        rsi[period] = 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))

    for idx in range(period + 1, n):
        avg_gain = (avg_gain * (period - 1) + gains[idx - 1]) / float(period)
        avg_loss = (avg_loss * (period - 1) + losses[idx - 1]) / float(period)
        if avg_loss <= EPS:
            rsi[idx] = 100.0 if avg_gain > EPS else 50.0
        else:
            rs = avg_gain / avg_loss
            rsi[idx] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def compute_n_day_return(closes: np.ndarray, lookback: int) -> np.ndarray:
    """Compute strictly causal ``lookback``-bar return (0 before warmup)."""
    n = len(closes)
    ret = np.zeros(n, dtype=np.float64)
    if n <= lookback:
        return ret
    prev = closes[:-lookback]
    safe_prev = np.where(prev > EPS, prev, 1.0)
    raw = (closes[lookback:] - prev) / safe_prev
    ret[lookback:] = np.where(prev > EPS, raw, 0.0)
    return ret


def align_imoex_returns(
    dates: Sequence[str],
    imoex_candles: Sequence[Candle] | None,
    lookback: int = 5,
    *,
    imoex_arrays: CandleArrays | None = None,
) -> np.ndarray:
    """Align causal IMOEX returns to ``dates`` without any forward-looking lookup.

    If ``imoex_candles`` (and ``imoex_arrays``) is missing or a date precedes all IMOEX
    history, returns ``0.0``.
    """
    n = len(dates)
    if n == 0 or (imoex_arrays is None and not imoex_candles):
        return np.zeros(n, dtype=np.float64)

    imoex_arr = imoex_arrays if imoex_arrays is not None else candles_to_arrays(imoex_candles or ())
    imoex_n = len(imoex_arr.dates)
    if imoex_n <= lookback:
        return np.zeros(n, dtype=np.float64)

    imoex_ret = compute_n_day_return(imoex_arr.closes, lookback)
    aligned = np.zeros(n, dtype=np.float64)
    imoex_ptr = 0
    last_ret: float | None = None

    for idx, date_str in enumerate(dates):
        while imoex_ptr < imoex_n and imoex_arr.dates[imoex_ptr] <= date_str:
            last_ret = float(imoex_ret[imoex_ptr])
            imoex_ptr += 1
        if last_ret is not None:
            aligned[idx] = last_ret
    return aligned


def compute_causal_indicators(
    arrays: CandleArrays,
    imoex_candles: Sequence[Candle] | None = None,
    *,
    imoex_arrays: CandleArrays | None = None,
) -> CausalIndicators:
    """Compute all strictly causal indicators for a ticker's daily series."""
    closes = arrays.closes
    ret_5d = compute_n_day_return(closes, 5)
    ret_20d = compute_n_day_return(closes, 20)
    atr_14 = compute_causal_atr(arrays.highs, arrays.lows, closes, period=14)
    safe_close = np.where(closes > EPS, closes, 1.0)
    atr_14_pct = np.where(closes > EPS, atr_14 / safe_close, 0.0)
    rsi_14 = compute_causal_rsi(closes, period=14)
    ema_20 = compute_causal_ema(closes, period=20)
    ema_50 = compute_causal_ema(closes, period=50)
    imoex_ret_5d = align_imoex_returns(
        arrays.dates,
        imoex_candles,
        lookback=5,
        imoex_arrays=imoex_arrays,
    )
    rs_imoex_5d = ret_5d - imoex_ret_5d

    return CausalIndicators(
        ret_5d=ret_5d,
        ret_20d=ret_20d,
        atr_14=atr_14,
        atr_14_pct=atr_14_pct,
        rsi_14=rsi_14,
        ema_20=ema_20,
        ema_50=ema_50,
        rs_imoex_5d=rs_imoex_5d,
    )


def extract_window_tensor(
    arrays: CandleArrays,
    indicators: CausalIndicators,
    end_idx: int,
    window_size: int = WINDOW_SIZE,
) -> np.ndarray:
    """Extract a strictly causal ``(FEATURE_CHANNELS, window_size)`` float32 tensor.

    Channels:
      0: z-score Close (relative to window mean/std)
      1: z-score High (relative to window Close mean/std)
      2: z-score Low (relative to window Close mean/std)
      3: 5d return (scaled, clipped)
      4: 20d return (scaled, clipped)
      5: ATR-14 / close (scaled, clipped)
      6: log1p(volume) z-score within window
      7: RSI-14 centered/scaled ``(rsi - 50) / 25``
      8: distance from EMA-20 ``(close - ema20) / ema20`` (scaled, clipped)
      9: distance from EMA-50 ``(close - ema50) / ema50`` (scaled, clipped)
      10: relative strength vs IMOEX 5d (scaled, clipped)
    """
    start_idx = end_idx - window_size + 1
    if start_idx < 0 or end_idx >= len(arrays.closes):
        raise ValueError(
            f"Invalid window end_idx={end_idx} for length={len(arrays.closes)} "
            f"and window_size={window_size}"
        )

    sl = slice(start_idx, end_idx + 1)
    win_close = arrays.closes[sl]
    win_high = arrays.highs[sl]
    win_low = arrays.lows[sl]
    win_vol = np.log1p(np.maximum(arrays.volumes[sl], 0.0))

    c_mean = float(np.mean(win_close))
    c_std = float(np.std(win_close))
    if c_std < EPS:
        c_std = max(abs(c_mean) * 0.01, 1.0)

    z_close = np.clip((win_close - c_mean) / c_std, -5.0, 5.0)
    z_high = np.clip((win_high - c_mean) / c_std, -5.0, 5.0)
    z_low = np.clip((win_low - c_mean) / c_std, -5.0, 5.0)

    v_mean = float(np.mean(win_vol))
    v_std = float(np.std(win_vol))
    z_vol = np.zeros(window_size, dtype=np.float64) if v_std < EPS else (win_vol - v_mean) / v_std
    z_vol = np.clip(z_vol, -4.0, 4.0)

    safe_close = np.where(win_close > EPS, win_close, 1.0)
    ema20 = indicators.ema_20[sl]
    ema50 = indicators.ema_50[sl]
    safe_ema20 = np.where(ema20 > EPS, ema20, safe_close)
    safe_ema50 = np.where(ema50 > EPS, ema50, safe_close)

    dist_ema20 = np.clip(((win_close - ema20) / safe_ema20) * 10.0, -4.0, 4.0)
    dist_ema50 = np.clip(((win_close - ema50) / safe_ema50) * 10.0, -4.0, 4.0)
    ret5 = np.clip(indicators.ret_5d[sl] * 10.0, -4.0, 4.0)
    ret20 = np.clip(indicators.ret_20d[sl] * 5.0, -4.0, 4.0)
    atr_norm = np.clip(indicators.atr_14_pct[sl] * 25.0, 0.0, 5.0)
    rsi_norm = np.clip((indicators.rsi_14[sl] - 50.0) / 25.0, -2.5, 2.5)
    rs_imoex = np.clip(indicators.rs_imoex_5d[sl] * 10.0, -4.0, 4.0)

    tensor = np.stack(
        [
            z_close,
            z_high,
            z_low,
            ret5,
            ret20,
            atr_norm,
            z_vol,
            rsi_norm,
            dist_ema20,
            dist_ema50,
            rs_imoex,
        ],
        axis=0,
    ).astype(np.float32)
    return np.nan_to_num(tensor, nan=0.0, posinf=4.0, neginf=-4.0)


def extract_summary_vector(window_tensor: np.ndarray) -> np.ndarray:
    """Build an L2-normalized flat summary vector from a ``(C, L)`` tensor.

    Combines the normalized close trajectory with per-channel last value, mean,
    std, and linear slope so cosine similarity works cleanly as a fallback when
    the PyTorch encoder index has not been trained yet.
    """
    z_close = window_tensor[0]
    last_vals = window_tensor[:, -1]
    mean_vals = np.mean(window_tensor, axis=1)
    std_vals = np.std(window_tensor, axis=1)
    slope_vals = window_tensor[:, -1] - window_tensor[:, 0]
    vec = np.concatenate([z_close, last_vals, mean_vals, std_vals, slope_vals]).astype(np.float32)
    vec = np.nan_to_num(vec, nan=0.0, posinf=0.0, neginf=0.0)
    norm = float(np.linalg.norm(vec))
    if norm > EPS:
        vec /= norm
    return vec


def extract_all_windows(
    arrays: CandleArrays,
    imoex_candles: Sequence[Candle] | None = None,
    *,
    window_size: int = WINDOW_SIZE,
    stride: int = 1,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Extract all causal rolling windows for a single ticker series.

    Returns ``(tensors, summaries, end_indices, atr_pct)``.
    """
    n = len(arrays.closes)
    if n < window_size:
        empty_t = np.empty((0, FEATURE_CHANNELS, window_size), dtype=np.float32)
        summary_dim = window_size + FEATURE_CHANNELS * 4
        empty_s = np.empty((0, summary_dim), dtype=np.float32)
        empty_i = np.empty(0, dtype=np.int32)
        empty_v = np.empty(0, dtype=np.float32)
        return empty_t, empty_s, empty_i, empty_v

    indicators = compute_causal_indicators(arrays, imoex_candles)
    indices = list(range(window_size - 1, n, max(1, stride)))
    tensors = np.stack(
        [extract_window_tensor(arrays, indicators, idx, window_size) for idx in indices],
        axis=0,
    )
    summaries = np.stack([extract_summary_vector(t) for t in tensors], axis=0)
    end_indices = np.asarray(indices, dtype=np.int32)
    vol_atr = indicators.atr_14_pct[end_indices].astype(np.float32)
    return tensors, summaries, end_indices, vol_atr
