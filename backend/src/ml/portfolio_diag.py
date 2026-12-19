"""Portfolio return correlation and sector concentration diagnostics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from src.domain.models import Candle, DecimalModel
from src.domain.universe import DEFAULT_TICKER_META
from src.ml.features import EPS, CandleArrays, candles_to_arrays

_HIGH_CORR_THRESHOLD = 0.75


class SectorConcentrationItem(DecimalModel):
    """Portfolio weight share grouped by MOEX sector."""

    sector: str
    tickers: list[str]
    weight_pct: float


class PortfolioDiagnosticsView(DecimalModel):
    """Correlation matrix and sector concentration snapshot for open positions."""

    tickers: list[str]
    window_days: int
    matrix: list[list[float]]
    avg_correlation: float
    diversification_warning: bool
    warning_text_ru: str | None
    sector_concentration: list[SectorConcentrationItem]


def _compute_sector_concentration(
    tickers: Sequence[str],
    weights_by_ticker: Mapping[str, float] | None,
) -> list[SectorConcentrationItem]:
    if not tickers:
        return []

    raw_weights: dict[str, float] = {}
    if weights_by_ticker:
        for ticker in tickers:
            raw_weights[ticker] = max(0.0, float(weights_by_ticker.get(ticker, 0.0)))
    total = sum(raw_weights.values())
    if total <= EPS:
        equal = 1.0 / float(len(tickers))
        raw_weights = {t: equal for t in tickers}
        total = 1.0

    sector_tickers: dict[str, list[str]] = {}
    sector_weight: dict[str, float] = {}
    for ticker in tickers:
        meta = DEFAULT_TICKER_META.get(ticker)
        sector = meta.sector if meta is not None else "Прочее"
        sector_tickers.setdefault(sector, []).append(ticker)
        sector_weight[sector] = sector_weight.get(sector, 0.0) + (raw_weights[ticker] / total)

    items = [
        SectorConcentrationItem(
            sector=sector,
            tickers=sorted(t_list),
            weight_pct=round(sector_weight[sector] * 100.0, 1),
        )
        for sector, t_list in sector_tickers.items()
    ]
    items.sort(key=lambda item: (-item.weight_pct, item.sector))
    return items


def analyze_portfolio_correlations(
    candles_by_ticker: Mapping[str, Sequence[Candle]],
    tickers: Sequence[str],
    *,
    weights_by_ticker: Mapping[str, float] | None = None,
    window_days: int = 60,
    arrays_by_ticker: Mapping[str, CandleArrays] | None = None,
) -> PortfolioDiagnosticsView:
    """Compute trailing return correlation matrix and sector concentration."""
    norm_tickers: list[str] = []
    seen: set[str] = set()
    for raw in tickers:
        t = raw.upper().strip()
        if t and t not in seen:
            seen.add(t)
            norm_tickers.append(t)

    eff_window = max(5, int(window_days))
    sectors = _compute_sector_concentration(norm_tickers, weights_by_ticker)

    if not norm_tickers:
        return PortfolioDiagnosticsView(
            tickers=[],
            window_days=eff_window,
            matrix=[],
            avg_correlation=0.0,
            diversification_warning=False,
            warning_text_ru=None,
            sector_concentration=[],
        )

    if len(norm_tickers) == 1:
        return PortfolioDiagnosticsView(
            tickers=norm_tickers,
            window_days=eff_window,
            matrix=[[1.0]],
            avg_correlation=0.0,
            diversification_warning=False,
            warning_text_ru=None,
            sector_concentration=sectors,
        )

    returns_by_ticker: dict[str, dict[str, float]] = {}
    for ticker in norm_tickers:
        cached_arr = arrays_by_ticker.get(ticker) if arrays_by_ticker is not None else None
        arrays = (
            cached_arr
            if cached_arr is not None
            else candles_to_arrays(candles_by_ticker.get(ticker, ()))
        )
        ret_map: dict[str, float] = {}
        for idx in range(1, len(arrays.closes)):
            prev = arrays.closes[idx - 1]
            curr = arrays.closes[idx]
            if prev > EPS:
                ret_map[arrays.dates[idx]] = float((curr - prev) / prev)
        returns_by_ticker[ticker] = ret_map

    active_tickers = [t for t in norm_tickers if returns_by_ticker[t]]
    common_dates: list[str] = []
    if len(active_tickers) == len(norm_tickers):
        date_set = set(returns_by_ticker[active_tickers[0]].keys())
        for t in active_tickers[1:]:
            date_set &= set(returns_by_ticker[t].keys())
        common_dates = sorted(date_set)[-eff_window:]

    n = len(norm_tickers)
    corr_mat = np.eye(n, dtype=np.float64)

    if len(common_dates) >= 2:
        data = np.asarray(
            [[returns_by_ticker[t][d] for d in common_dates] for t in norm_tickers],
            dtype=np.float64,
        )
        stds = np.std(data, axis=1)
        for i in range(n):
            for j in range(i + 1, n):
                if stds[i] <= EPS or stds[j] <= EPS:
                    val = 0.0
                else:
                    raw_corr = float(np.corrcoef(data[i], data[j])[0, 1])
                    val = 0.0 if not np.isfinite(raw_corr) else max(-1.0, min(1.0, raw_corr))
                corr_mat[i, j] = val
                corr_mat[j, i] = val

    off_diag: list[float] = []
    for i in range(n):
        for j in range(i + 1, n):
            off_diag.append(float(corr_mat[i, j]))
    avg_corr = round(sum(off_diag) / float(len(off_diag)), 3) if off_diag else 0.0

    diversification_warning = avg_corr > _HIGH_CORR_THRESHOLD
    warning_text_ru: str | None = None
    if diversification_warning:
        warning_text_ru = (
            f"Средняя корреляция между позициями составляет {avg_corr:.2f} "
            f"(выше порога {_HIGH_CORR_THRESHOLD:.2f}). Бумаги часто движутся синхронно — "
            "эффект диверсификации снижен."
        )

    matrix_list = [[round(float(corr_mat[i, j]), 3) for j in range(n)] for i in range(n)]
    return PortfolioDiagnosticsView(
        tickers=norm_tickers,
        window_days=eff_window,
        matrix=matrix_list,
        avg_correlation=avg_corr,
        diversification_warning=diversification_warning,
        warning_text_ru=warning_text_ru,
        sector_concentration=sectors,
    )
