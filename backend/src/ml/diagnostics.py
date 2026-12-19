"""CPU-only PyTorch ML diagnostic service orchestrating Stage 3/4 analytics.

Enforces the architectural invariant that ML diagnostics stay on CPU threads
and never compete with the single local LLM slot on 32 GB unified DDR5 hardware.

Stage 4 adds a thread-safe RAM cache holding the loaded ``encoder.pt`` model,
pre-normalized ``index.npz`` embeddings, daily candles, precomputed NumPy arrays,
causal indicators, regimes, and resolved candidate masks so warm diagnostics
requests complete well under 100 ms without re-reading disk artifacts.
"""

from __future__ import annotations

import logging
import threading
import weakref
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import numpy as np

from src.core.logging import redact_secrets
from src.db.market_store import MarketStore
from src.domain.models import Candle, DecimalModel, Timeframe
from src.domain.universe import IMOEX_TICKER
from src.ml.analogues import (
    AnaloguesReportView,
    ResolvedIndexCandidates,
    _build_fallback_candidates,
    find_analogues,
    resolve_index_candidates,
)
from src.ml.encoder import (
    DEFAULT_EPOCHS,
    MlIndexBundle,
    collect_store_candles,
    configure_cpu_threads,
    get_artifact_mtime_ns,
    load_ml_index,
    train_and_build_index,
)
from src.ml.features import (
    CandleArrays,
    CausalIndicators,
    candles_to_arrays,
    compute_causal_indicators,
)
from src.ml.portfolio_diag import PortfolioDiagnosticsView
from src.ml.portfolio_diag import (
    analyze_portfolio_correlations as _analyze_portfolio_correlations,
)
from src.ml.regimes import MarketRegimeView, classify_ticker_regime
from src.ml.regimes import get_stress_dates as _compute_stress_dates
from src.ml.stop_noise import StopNoiseView
from src.ml.stop_noise import analyze_stop_noise as _analyze_stop_noise

logger = logging.getLogger(__name__)

_ACTIVE_SERVICES_LOCK = threading.Lock()
_ACTIVE_SERVICES: weakref.WeakSet[MlDiagnosticsService] = weakref.WeakSet()

_DISCLAIMER_RU = (
    "Все ML-оценки носят исключительно справочно-аналитический характер "
    "и не являются индивидуальной инвестиционной рекомендацией."
)

FallbackCandidates = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]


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


class ReindexStatus(DecimalModel):
    """Background ML index retraining job status."""

    state: Literal["idle", "running", "completed", "failed"] = "idle"
    stage: str = "idle"
    progress_pct: int = 0
    message: str = "Переиндексация не запускалась."
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    samples_count: int | None = None
    tickers_count: int | None = None
    elapsed_sec: float | None = None


@dataclass
class _MlDataCache:
    """In-memory snapshot of daily candles, arrays, indicators, regimes, and index masks."""

    parquet_mtime_ns: int | None
    candles_by_ticker: dict[str, list[Candle]]
    arrays_by_ticker: dict[str, CandleArrays]
    imoex_arrays: CandleArrays | None
    regimes_by_ticker: dict[str, MarketRegimeView]
    regimes_list: list[MarketRegimeView]
    indicators_by_ticker: dict[str, CausalIndicators] = field(default_factory=dict)
    stress_dates_by_ticker: dict[str, set[str]] = field(default_factory=dict)
    resolved_index: ResolvedIndexCandidates | None = None
    resolved_index_mtime_ns: int | None = None
    fallback_candidates: FallbackCandidates | None = None
    fallback_resolved: ResolvedIndexCandidates | None = None


def invalidate_ml_cache(service: MlDiagnosticsService | None = None) -> None:
    """Invalidate cached ML artifacts and candle features for one or all active services."""
    if service is not None:
        service.invalidate_ml_cache()
        return
    with _ACTIVE_SERVICES_LOCK:
        services = list(_ACTIVE_SERVICES)
    for svc in services:
        svc.invalidate_ml_cache()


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
    """Thread-safe RAM-cached facade over CPU ML diagnostics backed by ``MarketStore``."""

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
        self._data_cache: _MlDataCache | None = None
        self._reindex_lock = threading.Lock()
        self._reindex_status = ReindexStatus()
        self._reindex_thread: threading.Thread | None = None
        configure_cpu_threads(4)
        with _ACTIVE_SERVICES_LOCK:
            _ACTIVE_SERVICES.add(self)

    @property
    def market_store(self) -> MarketStore:
        """Expose the backing ``MarketStore`` instance."""
        return self._market_store

    def invalidate_ml_cache(self) -> None:
        """Clear cached encoder/index bundle, candles, arrays, indicators, and regimes."""
        with self._lock:
            self._bundle = None
            self._bundle_checked_mtime = None
            self._data_cache = None

    def _get_parquet_mtime_ns(self) -> int | None:
        parquet_path_fn = getattr(self._market_store, "parquet_path", None)
        if not callable(parquet_path_fn):
            return None
        try:
            path = parquet_path_fn(Timeframe.D1)
            if isinstance(path, Path) and path.is_file():
                return path.stat().st_mtime_ns
        except OSError:
            return None
        return None

    def _get_bundle_locked(self) -> MlIndexBundle | None:
        if self._models_dir is None:
            return None
        current_mtime = get_artifact_mtime_ns(self._models_dir)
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

    def _get_bundle(self) -> MlIndexBundle | None:
        with self._lock:
            return self._get_bundle_locked()

    def _build_data_cache(self, parquet_mtime: int | None) -> _MlDataCache:
        candles_by_ticker = collect_store_candles(self._market_store)
        arrays_by_ticker: dict[str, CandleArrays] = {}
        regimes_by_ticker: dict[str, MarketRegimeView] = {}
        regimes_list: list[MarketRegimeView] = []

        for ticker in sorted(candles_by_ticker.keys()):
            candles = candles_by_ticker[ticker]
            arr = candles_to_arrays(candles)
            arrays_by_ticker[ticker] = arr
            view = classify_ticker_regime(ticker, candles, arrays=arr)
            if view is not None:
                regimes_by_ticker[ticker] = view
                regimes_list.append(view)

        return _MlDataCache(
            parquet_mtime_ns=parquet_mtime,
            candles_by_ticker=candles_by_ticker,
            arrays_by_ticker=arrays_by_ticker,
            imoex_arrays=arrays_by_ticker.get(IMOEX_TICKER),
            regimes_by_ticker=regimes_by_ticker,
            regimes_list=regimes_list,
        )

    def _get_data_cache(self) -> _MlDataCache:
        parquet_mtime = self._get_parquet_mtime_ns()
        with self._lock:
            cache = self._data_cache
            if cache is not None and cache.parquet_mtime_ns == parquet_mtime:
                return cache
            cache = self._build_data_cache(parquet_mtime)
            self._data_cache = cache
            return cache

    def _get_indicators(self, cache: _MlDataCache, norm_ticker: str) -> CausalIndicators | None:
        with self._lock:
            existing = cache.indicators_by_ticker.get(norm_ticker)
            if existing is not None:
                return existing
            arr = cache.arrays_by_ticker.get(norm_ticker)
            if arr is None:
                return None
            imoex_candles = cache.candles_by_ticker.get(IMOEX_TICKER)
            computed = compute_causal_indicators(
                arr,
                imoex_candles,
                imoex_arrays=cache.imoex_arrays,
            )
            cache.indicators_by_ticker[norm_ticker] = computed
            return computed

    def _get_resolved_index(
        self,
        cache: _MlDataCache,
        bundle: MlIndexBundle,
    ) -> ResolvedIndexCandidates:
        with self._lock:
            if (
                cache.resolved_index is not None
                and cache.resolved_index_mtime_ns == bundle.artifact_mtime_ns
            ):
                return cache.resolved_index
            resolved = resolve_index_candidates(
                bundle.tickers,
                bundle.dates,
                bundle.bar_indices,
                cache.arrays_by_ticker,
                date_ordinals=bundle.date_ordinals,
            )
            cache.resolved_index = resolved
            cache.resolved_index_mtime_ns = bundle.artifact_mtime_ns
            return resolved

    def _get_fallback_cache(
        self,
        cache: _MlDataCache,
    ) -> tuple[FallbackCandidates, ResolvedIndexCandidates]:
        with self._lock:
            if cache.fallback_candidates is not None and cache.fallback_resolved is not None:
                return cache.fallback_candidates, cache.fallback_resolved
            imoex_candles = cache.candles_by_ticker.get(IMOEX_TICKER)
            candidates = _build_fallback_candidates(
                cache.candles_by_ticker,
                cache.arrays_by_ticker,
                imoex_candles,
            )
            resolved = resolve_index_candidates(
                candidates[0],
                candidates[1],
                candidates[2],
                cache.arrays_by_ticker,
            )
            cache.fallback_candidates = candidates
            cache.fallback_resolved = resolved
            return candidates, resolved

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

    def get_regimes(self) -> list[MarketRegimeView]:
        """Classify current market regime for all tickers stored in ``MarketStore``."""
        cache = self._get_data_cache()
        return list(cache.regimes_list)

    def get_ticker_regime(self, ticker: str) -> MarketRegimeView | None:
        """Return current market regime for a single ticker, or None if unavailable."""
        norm_ticker = ticker.upper().strip()
        cache = self._get_data_cache()
        return cache.regimes_by_ticker.get(norm_ticker)

    def get_stress_dates(self, ticker: str) -> set[str]:
        """Return strictly causal ISO dates flagged as ``high_vol_stress``."""
        norm_ticker = ticker.upper().strip()
        cache = self._get_data_cache()
        with self._lock:
            cached_dates = cache.stress_dates_by_ticker.get(norm_ticker)
            if cached_dates is not None:
                return set(cached_dates)
            candles = cache.candles_by_ticker.get(norm_ticker)
            arr = cache.arrays_by_ticker.get(norm_ticker)
            if not candles or arr is None:
                return set()
            computed = _compute_stress_dates(candles, arrays=arr)
            cache.stress_dates_by_ticker[norm_ticker] = computed
            return set(computed)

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
        cache = self._get_data_cache()
        candles = cache.candles_by_ticker.get(norm_ticker, [])
        arr = cache.arrays_by_ticker.get(norm_ticker)
        return _analyze_stop_noise(
            norm_ticker,
            candles,
            stop_loss,
            entry_price=entry_price,
            side=side,
            arrays=arr,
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
        norm_ticker = ticker.upper().strip()
        cache = self._get_data_cache()
        bundle = self._get_bundle()
        query_indicators = self._get_indicators(cache, norm_ticker)
        if bundle is not None:
            resolved_index = self._get_resolved_index(cache, bundle)
            fallback_candidates = None
        else:
            fallback_candidates, resolved_index = self._get_fallback_cache(cache)

        return find_analogues(
            norm_ticker,
            cache.candles_by_ticker,
            index_bundle=bundle,
            arrays_cache=cache.arrays_by_ticker,
            imoex_arrays=cache.imoex_arrays,
            query_indicators=query_indicators,
            resolved_index=resolved_index,
            fallback_candidates=fallback_candidates,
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
        cache = self._get_data_cache()
        candles_by_ticker: dict[str, list[Candle]] = {}
        arrays_by_ticker: dict[str, CandleArrays] = {}
        for raw in tickers:
            norm = raw.upper().strip()
            if norm and norm not in candles_by_ticker:
                candles_by_ticker[norm] = cache.candles_by_ticker.get(norm, [])
                arr = cache.arrays_by_ticker.get(norm)
                if arr is not None:
                    arrays_by_ticker[norm] = arr
        return _analyze_portfolio_correlations(
            candles_by_ticker,
            tickers,
            weights_by_ticker=weights_by_ticker,
            window_days=window_days,
            arrays_by_ticker=arrays_by_ticker,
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

        cache = self._get_data_cache()
        ticker_candles = cache.candles_by_ticker.get(norm_ticker, [])
        ticker_arrays = cache.arrays_by_ticker.get(norm_ticker)
        regime = cache.regimes_by_ticker.get(norm_ticker)

        analogues: AnaloguesReportView | None = None
        if ticker_candles and ticker_arrays is not None:
            try:
                query_indicators = self._get_indicators(cache, norm_ticker)
                if bundle is not None:
                    resolved_index = self._get_resolved_index(cache, bundle)
                    fallback_candidates = None
                else:
                    fallback_candidates, resolved_index = self._get_fallback_cache(cache)

                analogues = find_analogues(
                    norm_ticker,
                    cache.candles_by_ticker,
                    index_bundle=bundle,
                    arrays_cache=cache.arrays_by_ticker,
                    imoex_arrays=cache.imoex_arrays,
                    query_indicators=query_indicators,
                    resolved_index=resolved_index,
                    fallback_candidates=fallback_candidates,
                    start_date=start_date,
                    end_date=end_date,
                )
            except ValueError:
                analogues = None

        stop_noise: StopNoiseView | None = None
        if stop_loss is not None and ticker_candles and ticker_arrays is not None:
            try:
                stop_noise = _analyze_stop_noise(
                    norm_ticker,
                    ticker_candles,
                    stop_loss,
                    entry_price=entry_price,
                    side=side,
                    arrays=ticker_arrays,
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

    def get_reindex_status(self) -> ReindexStatus:
        """Return a thread-safe snapshot of the background ML reindexing job."""
        with self._reindex_lock:
            return self._reindex_status.model_copy()

    def start_reindex(
        self,
        *,
        epochs: int = DEFAULT_EPOCHS,
        stride: int = 1,
        num_threads: int = 4,
    ) -> ReindexStatus:
        """Start background CPU 1D-CNN retraining and invalidate RAM cache on completion."""
        if self._models_dir is None:
            raise ValueError("models_dir is not configured for ML reindexing.")

        models_dir = self._models_dir
        with self._reindex_lock:
            if self._reindex_status.state == "running":
                return self._reindex_status.model_copy()
            started_at = datetime.now(UTC).isoformat()
            self._reindex_status = ReindexStatus(
                state="running",
                stage="starting",
                progress_pct=0,
                message="Запуск фоновой переиндексации ML...",
                started_at=started_at,
                finished_at=None,
                error=None,
                samples_count=None,
                tickers_count=None,
                elapsed_sec=None,
            )
            snapshot = self._reindex_status.model_copy()

        def _on_progress(stage: str, pct: int, message: str) -> None:
            with self._reindex_lock:
                self._reindex_status = self._reindex_status.model_copy(
                    update={
                        "stage": stage,
                        "progress_pct": max(0, min(100, int(pct))),
                        "message": message,
                    }
                )

        def _worker() -> None:
            try:
                report = train_and_build_index(
                    self._market_store,
                    models_dir,
                    epochs=max(1, int(epochs)),
                    stride=max(1, int(stride)),
                    num_threads=max(1, int(num_threads)),
                    progress_callback=_on_progress,
                )
                self.invalidate_ml_cache()
                with self._reindex_lock:
                    self._reindex_status = self._reindex_status.model_copy(
                        update={
                            "state": "completed",
                            "stage": "completed",
                            "progress_pct": 100,
                            "message": (
                                f"Переиндексация завершена: {report.samples_count} окон, "
                                f"{report.tickers_count} тикеров ({report.elapsed_sec:.1f} с)."
                            ),
                            "finished_at": datetime.now(UTC).isoformat(),
                            "error": None,
                            "samples_count": report.samples_count,
                            "tickers_count": report.tickers_count,
                            "elapsed_sec": report.elapsed_sec,
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                safe_err = redact_secrets(str(exc))
                logger.exception("Background ML reindex failed: %s", safe_err)
                with self._reindex_lock:
                    self._reindex_status = self._reindex_status.model_copy(
                        update={
                            "state": "failed",
                            "stage": "failed",
                            "message": f"Ошибка переиндексации: {safe_err}",
                            "finished_at": datetime.now(UTC).isoformat(),
                            "error": safe_err,
                        }
                    )

        thread = threading.Thread(target=_worker, name="ml-reindex", daemon=True)
        with self._reindex_lock:
            self._reindex_thread = thread
        thread.start()
        return snapshot
