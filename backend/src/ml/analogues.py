"""Historical analogue search ("На что это похоже?") across MOEX windows."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

import numpy as np

from src.domain.models import Candle, DecimalModel
from src.domain.universe import IMOEX_TICKER
from src.ml.encoder import MlIndexBundle, compute_date_ordinals, encode_tensors_cpu
from src.ml.features import (
    EPS,
    WINDOW_SIZE,
    CandleArrays,
    CausalIndicators,
    candles_to_arrays,
    compute_causal_indicators,
    extract_all_windows,
    extract_summary_vector,
    extract_window_tensor,
)

HORIZONS: tuple[int, ...] = (5, 10, 20)
_SELF_MATCH_EXCLUSION_DAYS = 25
_PREVIEW_BEFORE = 15
_PREVIEW_AFTER = 10
_VOL_PENALTY_SCALE = 5.0
_VOL_PENALTY_CAP = 0.35


class AnalogueHorizonStats(DecimalModel):
    """Forward return distribution across matched historical windows."""

    horizon_days: int
    sample_count: int
    positive_pct: float
    p10_pct: float
    p50_pct: float
    p90_pct: float
    median_mae_pct: float


class AnalogueMatchView(DecimalModel):
    """Single historical analogue with normalized price preview trajectory."""

    ticker: str
    date: str
    similarity_pct: float
    outcome_5d_pct: float | None
    outcome_10d_pct: float | None
    outcome_20d_pct: float | None
    max_drawdown_10d_pct: float | None
    preview_series: list[float]
    match_index: int


class AnaloguesReportView(DecimalModel):
    """Aggregated result of historical analogue search."""

    ticker: str
    query_start_date: str
    query_end_date: str
    mode: Literal["cnn_embedding", "feature_fallback"]
    total_candidates: int
    top_k: int
    horizons: list[AnalogueHorizonStats]
    matches: list[AnalogueMatchView]
    summary_ru: str


def _parse_iso_date(value: str) -> date:
    return date.fromisoformat(value[:10])


def _resolve_query_end_idx(
    arrays: CandleArrays,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[int, str, str]:
    """Resolve strictly causal query window end index and display range."""
    n = len(arrays.dates)
    if n < WINDOW_SIZE:
        raise ValueError(f"Need at least {WINDOW_SIZE} daily candles for analogue search, got {n}")

    if end_date is not None:
        end_iso = end_date[:10]
        end_idx = -1
        for idx, d in enumerate(arrays.dates):
            if d <= end_iso:
                end_idx = idx
            else:
                break
        if end_idx < WINDOW_SIZE - 1:
            raise ValueError(
                f"Not enough history ending on or before {end_iso} "
                f"(need >= {WINDOW_SIZE} bars before end date)"
            )
    else:
        end_idx = n - 1

    query_end_date = arrays.dates[end_idx]
    if start_date is not None:
        start_iso = start_date[:10]
        query_start_date = min(start_iso, query_end_date)
    else:
        query_start_date = arrays.dates[end_idx - WINDOW_SIZE + 1]
    return end_idx, query_start_date, query_end_date


def _forward_outcome_and_mae(
    arrays: CandleArrays,
    bar_idx: int,
    horizon: int,
) -> tuple[float | None, float | None]:
    """Return ``(return_pct, worst_mae_pct)`` over next ``horizon`` trading days."""
    if bar_idx + horizon >= len(arrays.closes):
        return None, None
    base = float(arrays.closes[bar_idx])
    if base <= EPS:
        return None, None
    end_close = float(arrays.closes[bar_idx + horizon])
    ret_pct = ((end_close - base) / base) * 100.0
    min_low = float(np.min(arrays.lows[bar_idx + 1 : bar_idx + horizon + 1]))
    mae_pct = min(0.0, ((min_low - base) / base) * 100.0)
    return round(ret_pct, 2), round(mae_pct, 2)


def _build_preview_series(arrays: CandleArrays, bar_idx: int) -> tuple[list[float], int]:
    """Build ``15 before + match + 10 after`` close series normalized to 100.0 at match."""
    start = max(0, bar_idx - _PREVIEW_BEFORE)
    end = min(len(arrays.closes), bar_idx + _PREVIEW_AFTER + 1)
    base = float(arrays.closes[bar_idx])
    if base <= EPS:
        return [100.0], 0
    series = [round((float(val) / base) * 100.0, 2) for val in arrays.closes[start:end]]
    match_offset = bar_idx - start
    return series, match_offset


def _is_self_match(
    cand_ticker: str,
    cand_date_str: str,
    cand_bar_idx: int,
    query_ticker: str,
    query_end_date: date,
    query_end_idx: int,
) -> bool:
    if cand_ticker != query_ticker:
        return False
    if abs(cand_bar_idx - query_end_idx) <= _SELF_MATCH_EXCLUSION_DAYS:
        return True
    try:
        cand_date = _parse_iso_date(cand_date_str)
    except ValueError:
        return False
    return abs((cand_date - query_end_date).days) <= _SELF_MATCH_EXCLUSION_DAYS


def _build_fallback_candidates(
    candles_by_ticker: Mapping[str, Sequence[Candle]],
    arrays_by_ticker: Mapping[str, CandleArrays],
    imoex_candles: Sequence[Candle] | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build L2-normalized feature summaries directly from candles when untrained."""
    tickers: list[str] = []
    dates: list[str] = []
    bar_indices_parts: list[np.ndarray] = []
    summaries_parts: list[np.ndarray] = []
    vol_parts: list[np.ndarray] = []

    for ticker in sorted(candles_by_ticker.keys()):
        arrays = arrays_by_ticker[ticker]
        _tensors, summaries, end_indices, vol_atr = extract_all_windows(
            arrays,
            imoex_candles,
            window_size=WINDOW_SIZE,
            stride=1,
        )
        if len(summaries) == 0:
            continue
        tickers.extend([ticker] * len(summaries))
        dates.extend([arrays.dates[int(idx)] for idx in end_indices])
        bar_indices_parts.append(end_indices)
        summaries_parts.append(summaries)
        vol_parts.append(vol_atr)

    if not summaries_parts:
        return (
            np.empty(0, dtype="<U1"),
            np.empty(0, dtype="<U10"),
            np.empty(0, dtype=np.int32),
            np.empty((0, 0), dtype=np.float32),
            np.empty(0, dtype=np.float32),
        )

    width = max(len(t) for t in tickers)
    return (
        np.asarray(tickers, dtype=f"<U{width}"),
        np.asarray(dates, dtype="<U10"),
        np.concatenate(bar_indices_parts, axis=0),
        np.concatenate(summaries_parts, axis=0),
        np.concatenate(vol_parts, axis=0),
    )


def _format_summary_ru(
    ticker: str,
    mode: str,
    matched_count: int,
    horizons: list[AnalogueHorizonStats],
) -> str:
    if matched_count == 0:
        return (
            f"Для {ticker} не найдено сопоставимых исторических окон с достаточным "
            "горизонтом данных."
        )
    h10 = next((h for h in horizons if h.horizon_days == 10), None)
    mode_label = "1D-CNN эмбеддингам" if mode == "cnn_embedding" else "признакам окна"
    if h10 is None or h10.sample_count == 0:
        return (
            f"Найдено {matched_count} близких исторических окон для {ticker} по {mode_label} "
            "(аналитическая выборка, не рекомендация)."
        )
    return (
        f"По {matched_count} ближайшим окнам ({mode_label}) на горизонте 10 торговых дней "
        f"положительный исход наблюдался в {h10.positive_pct:.1f}% случаев "
        f"(медиана {h10.p50_pct:+.2f}%, P10..P90: {h10.p10_pct:+.2f}%..{h10.p90_pct:+.2f}%, "
        f"медианная просадка MAE {h10.median_mae_pct:.2f}%). "
        "Оценка носит справочный характер."
    )


@dataclass(frozen=True)
class ResolvedIndexCandidates:
    """Pre-resolved candidate bar indices, date ordinals, and horizon eligibility masks."""

    bar_indices: np.ndarray
    date_ordinals: np.ndarray
    has_full_horizon: np.ndarray
    has_short_horizon: np.ndarray


def resolve_index_candidates(
    cand_tickers: np.ndarray,
    cand_dates: np.ndarray,
    cand_bar_indices: np.ndarray,
    arrays_by_ticker: Mapping[str, CandleArrays],
    *,
    date_ordinals: np.ndarray | None = None,
) -> ResolvedIndexCandidates:
    """Align candidate bar indices to ``arrays_by_ticker`` once for vectorized search."""
    n = len(cand_tickers)
    resolved_indices = np.full(n, -1, dtype=np.int32)
    has_full = np.zeros(n, dtype=bool)
    has_short = np.zeros(n, dtype=bool)

    date_lookup_by_ticker: dict[str, dict[str, int]] = {}
    full_h = HORIZONS[-1]
    short_h = HORIZONS[0]

    for idx in range(n):
        ct = str(cand_tickers[idx])
        arr = arrays_by_ticker.get(ct)
        if arr is None:
            continue
        cd = str(cand_dates[idx])
        c_idx = int(cand_bar_indices[idx])
        n_bars = len(arr.dates)
        if c_idx < 0 or c_idx >= n_bars or arr.dates[c_idx] != cd:
            lookup = date_lookup_by_ticker.get(ct)
            if lookup is None:
                lookup = {d: i for i, d in enumerate(arr.dates)}
                date_lookup_by_ticker[ct] = lookup
            found = lookup.get(cd)
            if found is None:
                continue
            c_idx = found
        resolved_indices[idx] = c_idx
        if c_idx + full_h < n_bars:
            has_full[idx] = True
        elif c_idx + short_h < n_bars:
            has_short[idx] = True

    ordinals = (
        date_ordinals
        if date_ordinals is not None and len(date_ordinals) == n
        else compute_date_ordinals(cand_dates)
    )
    return ResolvedIndexCandidates(
        bar_indices=resolved_indices,
        date_ordinals=ordinals,
        has_full_horizon=has_full,
        has_short_horizon=has_short,
    )


def find_analogues(
    ticker: str,
    candles_by_ticker: Mapping[str, Sequence[Candle]],
    *,
    index_bundle: MlIndexBundle | None = None,
    arrays_cache: Mapping[str, CandleArrays] | None = None,
    imoex_arrays: CandleArrays | None = None,
    query_indicators: CausalIndicators | None = None,
    resolved_index: ResolvedIndexCandidates | None = None,
    fallback_candidates: (
        tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None
    ) = None,
    start_date: str | None = None,
    end_date: str | None = None,
    top_k: int = 15,
    preview_count: int = 5,
) -> AnaloguesReportView:
    """Find top-K historical analogues across all MOEX tickers for a query window."""
    norm_ticker = ticker.upper().strip()
    if arrays_cache is not None:
        arrays_by_ticker = dict(arrays_cache)
    else:
        arrays_by_ticker = {t.upper(): candles_to_arrays(c) for t, c in candles_by_ticker.items()}

    if norm_ticker not in arrays_by_ticker:
        raise ValueError(f"Unknown ticker or missing daily candles: {norm_ticker}")

    query_arrays = arrays_by_ticker[norm_ticker]
    query_end_idx, query_start_str, query_end_str = _resolve_query_end_idx(
        query_arrays, start_date=start_date, end_date=end_date
    )
    query_end_date = _parse_iso_date(query_end_str)
    query_end_ordinal = query_end_date.toordinal()

    imoex_candles = candles_by_ticker.get(IMOEX_TICKER)
    resolved_imoex_arrays = (
        imoex_arrays if imoex_arrays is not None else arrays_by_ticker.get(IMOEX_TICKER)
    )
    if query_indicators is not None and len(query_indicators.atr_14_pct) > query_end_idx:
        # CausalIndicators are strictly causal; values at <= query_end_idx have 0 look-ahead.
        indicators = query_indicators
        query_tensor = extract_window_tensor(query_arrays, indicators, query_end_idx)
    else:
        # Strictly truncate query candles at query_end_idx to guarantee 0 look-ahead.
        truncated_query = CandleArrays(
            dates=query_arrays.dates[: query_end_idx + 1],
            opens=query_arrays.opens[: query_end_idx + 1],
            highs=query_arrays.highs[: query_end_idx + 1],
            lows=query_arrays.lows[: query_end_idx + 1],
            closes=query_arrays.closes[: query_end_idx + 1],
            volumes=query_arrays.volumes[: query_end_idx + 1],
        )
        indicators = compute_causal_indicators(
            truncated_query,
            imoex_candles,
            imoex_arrays=resolved_imoex_arrays,
        )
        query_tensor = extract_window_tensor(truncated_query, indicators, query_end_idx)
    query_atr_pct = float(indicators.atr_14_pct[query_end_idx])

    mode: Literal["cnn_embedding", "feature_fallback"]
    if index_bundle is not None:
        mode = "cnn_embedding"
        cand_tickers = index_bundle.tickers
        cand_dates = index_bundle.dates
        cand_bar_indices = index_bundle.bar_indices
        cand_vols = index_bundle.vol_atr_pct
        query_vec = encode_tensors_cpu(index_bundle.model, query_tensor[None, ...])[0]
        raw_sims = index_bundle.embeddings @ query_vec
        resolved = (
            resolved_index
            if resolved_index is not None and len(resolved_index.bar_indices) == len(cand_tickers)
            else resolve_index_candidates(
                cand_tickers,
                cand_dates,
                cand_bar_indices,
                arrays_by_ticker,
                date_ordinals=index_bundle.date_ordinals,
            )
        )
    else:
        mode = "feature_fallback"
        cand_tickers, cand_dates, cand_bar_indices, cand_matrix, cand_vols = (
            fallback_candidates
            if fallback_candidates is not None
            else _build_fallback_candidates(candles_by_ticker, arrays_by_ticker, imoex_candles)
        )
        query_vec = extract_summary_vector(query_tensor)
        raw_sims = (
            cand_matrix @ query_vec if len(cand_matrix) > 0 else np.empty(0, dtype=np.float32)
        )
        resolved = (
            resolved_index
            if resolved_index is not None and len(resolved_index.bar_indices) == len(cand_tickers)
            else resolve_index_candidates(
                cand_tickers,
                cand_dates,
                cand_bar_indices,
                arrays_by_ticker,
            )
        )

    vol_penalties = np.minimum(
        _VOL_PENALTY_CAP,
        np.abs(cand_vols - query_atr_pct) * _VOL_PENALTY_SCALE,
    )
    scores = raw_sims - vol_penalties

    if len(scores) > 0:
        same_ticker = cand_tickers == norm_ticker
        close_bar = np.abs(resolved.bar_indices - query_end_idx) <= _SELF_MATCH_EXCLUSION_DAYS
        valid_ord = resolved.date_ordinals > 0
        close_date = valid_ord & (
            np.abs(resolved.date_ordinals - query_end_ordinal) <= _SELF_MATCH_EXCLUSION_DAYS
        )
        is_self = same_ticker & (close_bar | close_date)

        mask_full = resolved.has_full_horizon & (~is_self)
        full_count = int(np.count_nonzero(mask_full))
        if full_count >= min(top_k, 5):
            eligible_mask = mask_full
        else:
            eligible_mask = (resolved.has_full_horizon | resolved.has_short_horizon) & (~is_self)

        eligible_indices = np.flatnonzero(eligible_mask)
        total_candidates = int(len(eligible_indices))
        k = max(1, top_k)
        if total_candidates > 0:
            order = np.argsort(-scores[eligible_indices], kind="stable")[:k]
            top_indices = eligible_indices[order]
            selected = [(float(scores[int(i)]), int(i)) for i in top_indices]
        else:
            selected = []
    else:
        total_candidates = 0
        selected = []

    outcomes_by_h: dict[int, list[float]] = {h: [] for h in HORIZONS}
    maes_by_h: dict[int, list[float]] = {h: [] for h in HORIZONS}
    matches: list[AnalogueMatchView] = []

    for rank, (score, idx) in enumerate(selected):
        ct = str(cand_tickers[idx])
        cd = str(cand_dates[idx])
        arr = arrays_by_ticker[ct]
        c_idx = int(resolved.bar_indices[idx])

        h_results: dict[int, tuple[float | None, float | None]] = {}
        for h in HORIZONS:
            ret_pct, mae_pct = _forward_outcome_and_mae(arr, c_idx, h)
            h_results[h] = (ret_pct, mae_pct)
            if ret_pct is not None and mae_pct is not None:
                outcomes_by_h[h].append(ret_pct)
                maes_by_h[h].append(mae_pct)

        if rank < max(0, preview_count):
            preview_series, match_offset = _build_preview_series(arr, c_idx)
            sim_pct = round(max(0.0, min(100.0, score * 100.0)), 1)
            matches.append(
                AnalogueMatchView(
                    ticker=ct,
                    date=cd,
                    similarity_pct=sim_pct,
                    outcome_5d_pct=h_results[5][0],
                    outcome_10d_pct=h_results[10][0],
                    outcome_20d_pct=h_results[20][0],
                    max_drawdown_10d_pct=h_results[10][1],
                    preview_series=preview_series,
                    match_index=match_offset,
                )
            )

    horizons: list[AnalogueHorizonStats] = []
    for h in HORIZONS:
        vals = outcomes_by_h[h]
        maes = maes_by_h[h]
        if not vals:
            horizons.append(
                AnalogueHorizonStats(
                    horizon_days=h,
                    sample_count=0,
                    positive_pct=0.0,
                    p10_pct=0.0,
                    p50_pct=0.0,
                    p90_pct=0.0,
                    median_mae_pct=0.0,
                )
            )
            continue
        arr_vals = np.asarray(vals, dtype=np.float64)
        arr_maes = np.asarray(maes, dtype=np.float64)
        horizons.append(
            AnalogueHorizonStats(
                horizon_days=h,
                sample_count=len(vals),
                positive_pct=round(float(np.mean(arr_vals > 0.0) * 100.0), 1),
                p10_pct=round(float(np.percentile(arr_vals, 10)), 2),
                p50_pct=round(float(np.percentile(arr_vals, 50)), 2),
                p90_pct=round(float(np.percentile(arr_vals, 90)), 2),
                median_mae_pct=round(float(np.percentile(arr_maes, 50)), 2),
            )
        )

    return AnaloguesReportView(
        ticker=norm_ticker,
        query_start_date=query_start_str,
        query_end_date=query_end_str,
        mode=mode,
        total_candidates=total_candidates,
        top_k=len(selected),
        horizons=horizons,
        matches=matches,
        summary_ru=_format_summary_ru(norm_ticker, mode, len(selected), horizons),
    )
