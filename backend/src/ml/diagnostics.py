"""CPU-only PyTorch ML diagnostic service orchestrating Stage 3 analytics.

Enforces the architectural invariant that ML diagnostics stay on CPU threads
and never compete with the single local LLM slot on 32 GB unified DDR5 hardware.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from src.db.market_store import MarketStore
from src.domain.models import Candle, DecimalModel, Timeframe
from src.ml.analogues import AnaloguesReportView, find_analogues
from src.ml.encoder import (
    MlIndexBundle,
    collect_store_candles,
    configure_cpu_threads,
    get_artifact_mtime_ns,
    load_ml_index,
)
from src.ml.features import candles_to_arrays
from src.ml.portfolio_diag import PortfolioDiagnosticsView
from src.ml.portfolio_diag import (
    analyze_portfolio_correlations as _analyze_portfolio_correlations,
)
from src.ml.regimes import MarketRegimeView, classify_ticker_regime
from src.ml.regimes import get_stress_dates as _compute_stress_dates
from src.ml.stop_noise import StopNoiseView
from src.ml.stop_noise import analyze_stop_noise as _analyze_stop_noise

_DISCLAIMER_RU = (
    "Все ML-оценки носят исключительно справочно-аналитический характер "
    "и не являются индивидуальной инвестиционной рекомендацией."
)


@dataclass(frozen=True)
class MlDiagnosticsStatus:
    stage: int
    device: str
    torch_available: bool
    torch_version: str | None
    ready: bool
    note: str


class TickerDiagnosticsResponse(DecimalModel):
    """Combined ML diagnostics response for a single MOEX ticker."""

    ticker: str
    regime: MarketRegimeView | None
    analogues: AnaloguesReportView | None
    stop_noise: StopNoiseView | None
    ml_status_mode: Literal["cnn_embedding", "feature_fallback"]
    disclaimer_ru: str = _DISCLAIMER_RU


def get_ml_status(*, models_dir: Path | None = None) -> MlDiagnosticsStatus:
    """Inspect PyTorch availability strictly on CPU without initializing CUDA."""
    try:
        import torch

        torch_version = str(torch.__version__)
    except Exception:  # noqa: BLE001
        return MlDiagnosticsStatus(
            stage=3,
            device="cpu",
            torch_available=False,
            torch_version=None,
            ready=False,
            note="PyTorch unavailable in current environment.",
        )

    if models_dir is not None and get_artifact_mtime_ns(models_dir) is not None:
        return MlDiagnosticsStatus(
            stage=3,
            device="cpu",
            torch_available=True,
            torch_version=torch_version,
            ready=True,
            note="CPU 1D-CNN embedding index loaded and ready.",
        )

    return MlDiagnosticsStatus(
        stage=3,
        device="cpu",
        torch_available=True,
        torch_version=torch_version,
        ready=False,
        note=(
            "CPU-only PyTorch ready; embedding index not trained yet "
            "(using feature_fallback for analogues)."
        ),
    )


class MlDiagnosticsService:
    """Thread-safe facade over CPU ML diagnostics backed by ``MarketStore``."""

    def __init__(
        self,
        market_store: MarketStore,
        models_dir: Path | None = None,
    ) -> None:
        self._market_store = market_store
        self._models_dir = models_dir
        self._lock = threading.Lock()
        self._bundle: MlIndexBundle | None = None
        self._bundle_checked_mtime: int | None = None
        configure_cpu_threads(4)

    def _get_bundle(self) -> MlIndexBundle | None:
        if self._models_dir is None:
            return None
        current_mtime = get_artifact_mtime_ns(self._models_dir)
        with self._lock:
            if current_mtime is None:
                self._bundle = None
                self._bundle_checked_mtime = None
                return None
            if self._bundle is not None and self._bundle_checked_mtime == current_mtime:
                return self._bundle
            bundle = load_ml_index(self._models_dir)
            self._bundle = bundle
            self._bundle_checked_mtime = current_mtime if bundle is not None else None
            return bundle

    def get_status(self) -> MlDiagnosticsStatus:
        """Return live CPU PyTorch & index readiness status."""
        base = get_ml_status(models_dir=None)
        if not base.torch_available:
            return base
        bundle = self._get_bundle()
        if bundle is not None:
            samples = bundle.meta.get("samples_count", len(bundle.tickers))
            tickers = bundle.meta.get("tickers_count", "?")
            return MlDiagnosticsStatus(
                stage=3,
                device="cpu",
                torch_available=True,
                torch_version=base.torch_version,
                ready=True,
                note=f"CPU 1D-CNN index ready ({samples} windows, {tickers} tickers).",
            )
        return base

    def _load_ticker_candles(self, ticker: str) -> list[Candle]:
        return self._market_store.get_candles(ticker.upper().strip(), Timeframe.D1, limit=10_000)

    def get_regimes(self) -> list[MarketRegimeView]:
        """Classify current market regime for all tickers stored in ``MarketStore``."""
        candles_by_ticker = collect_store_candles(self._market_store)
        views: list[MarketRegimeView] = []
        for ticker, candles in sorted(candles_by_ticker.items()):
            view = classify_ticker_regime(ticker, candles)
            if view is not None:
                views.append(view)
        return views

    def get_ticker_regime(self, ticker: str) -> MarketRegimeView | None:
        """Return current market regime for a single ticker, or None if unavailable."""
        candles = self._load_ticker_candles(ticker)
        if not candles:
            return None
        return classify_ticker_regime(ticker.upper().strip(), candles)

    def get_stress_dates(self, ticker: str) -> set[str]:
        """Return strictly causal ISO dates flagged as ``high_vol_stress``."""
        candles = self._load_ticker_candles(ticker)
        if not candles:
            return set()
        return _compute_stress_dates(candles)

    def analyze_stop_noise(
        self,
        ticker: str,
        stop_loss: Decimal,
        *,
        entry_price: Decimal | None = None,
        side: Literal["buy", "sell"] = "buy",
    ) -> StopNoiseView:
        """Estimate empirical 1d/3d/5d noise probability around ``stop_loss``."""
        norm_ticker = ticker.upper().strip()
        candles = self._load_ticker_candles(norm_ticker)
        return _analyze_stop_noise(
            norm_ticker,
            candles,
            stop_loss,
            entry_price=entry_price,
            side=side,
        )

    def analyze_analogues(
        self,
        ticker: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        top_k: int = 15,
        preview_count: int = 5,
    ) -> AnaloguesReportView:
        """Find historical analogues across all MOEX tickers (CNN or fallback)."""
        candles_by_ticker = collect_store_candles(self._market_store)
        arrays_cache = {t: candles_to_arrays(c) for t, c in candles_by_ticker.items()}
        bundle = self._get_bundle()
        return find_analogues(
            ticker,
            candles_by_ticker,
            index_bundle=bundle,
            arrays_cache=arrays_cache,
            start_date=start_date,
            end_date=end_date,
            top_k=top_k,
            preview_count=preview_count,
        )

    def analyze_portfolio_correlations(
        self,
        tickers: list[str],
        *,
        weights_by_ticker: dict[str, float] | None = None,
        window_days: int = 60,
    ) -> PortfolioDiagnosticsView:
        """Compute return correlation matrix and sector concentration across tickers."""
        candles_by_ticker: dict[str, list[Candle]] = {}
        for raw in tickers:
            norm = raw.upper().strip()
            if norm and norm not in candles_by_ticker:
                candles_by_ticker[norm] = self._load_ticker_candles(norm)
        return _analyze_portfolio_correlations(
            candles_by_ticker,
            tickers,
            weights_by_ticker=weights_by_ticker,
            window_days=window_days,
        )

    def get_ticker_diagnostics(
        self,
        ticker: str,
        *,
        stop_loss: Decimal | None = None,
        entry_price: Decimal | None = None,
        side: Literal["buy", "sell"] = "buy",
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> TickerDiagnosticsResponse:
        """Return combined regime, analogue, and optional stop-noise diagnostics."""
        norm_ticker = ticker.upper().strip()
        bundle = self._get_bundle()
        mode: Literal["cnn_embedding", "feature_fallback"] = (
            "cnn_embedding" if bundle is not None else "feature_fallback"
        )

        candles_by_ticker = collect_store_candles(self._market_store)
        ticker_candles = candles_by_ticker.get(norm_ticker, [])

        regime: MarketRegimeView | None = None
        if ticker_candles:
            regime = classify_ticker_regime(norm_ticker, ticker_candles)

        analogues: AnaloguesReportView | None = None
        if ticker_candles:
            try:
                arrays_cache = {t: candles_to_arrays(c) for t, c in candles_by_ticker.items()}
                analogues = find_analogues(
                    norm_ticker,
                    candles_by_ticker,
                    index_bundle=bundle,
                    arrays_cache=arrays_cache,
                    start_date=start_date,
                    end_date=end_date,
                )
            except ValueError:
                analogues = None

        stop_noise: StopNoiseView | None = None
        if stop_loss is not None and ticker_candles:
            try:
                stop_noise = _analyze_stop_noise(
                    norm_ticker,
                    ticker_candles,
                    stop_loss,
                    entry_price=entry_price,
                    side=side,
                )
            except ValueError:
                stop_noise = None

        return TickerDiagnosticsResponse(
            ticker=norm_ticker,
            regime=regime,
            analogues=analogues,
            stop_noise=stop_noise,
            ml_status_mode=mode,
            disclaimer_ru=_DISCLAIMER_RU,
        )
