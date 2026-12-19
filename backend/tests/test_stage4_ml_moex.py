"""Unit tests for Stage 4 ML RAM cache, incremental MOEX refresh, and reindexing."""

from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.ml import create_ml_router
from src.db.market_store import MarketStore
from src.domain.models import BrokerMode, Candle, PortfolioSummary, Timeframe
from src.ml.diagnostics import MlDiagnosticsService, invalidate_ml_cache
from src.ml.encoder import MlTrainingReport, train_and_build_index


def _make_daily_series(
    ticker: str,
    count: int = 80,
    start_price: Decimal = Decimal("250.00"),
    start_date: date = date(2026, 1, 2),
) -> list[Candle]:
    candles: list[Candle] = []
    price = start_price
    cur = start_date
    produced = 0
    while produced < count:
        if cur.weekday() < 5:
            drift = Decimal("0.80") if (produced % 5) < 3 else Decimal("-0.55")
            close_px = max(Decimal("10.00"), price + drift)
            candles.append(
                Candle(
                    ticker=ticker,
                    timeframe=Timeframe.D1,
                    ts=datetime(cur.year, cur.month, cur.day, tzinfo=UTC),
                    open=price,
                    high=max(price, close_px) + Decimal("1.50"),
                    low=min(price, close_px) - Decimal("1.50"),
                    close=close_px,
                    volume=Decimal("1000000"),
                )
            )
            price = close_px
            produced += 1
        cur += timedelta(days=1)
    return candles


def _make_hourly_series(
    ticker: str,
    start_dt: datetime,
    hours: int,
    base_price: Decimal = Decimal("280.00"),
) -> list[Candle]:
    candles: list[Candle] = []
    for idx in range(hours):
        ts = start_dt + timedelta(hours=idx)
        px = base_price + Decimal(idx) * Decimal("0.25")
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.H1,
                ts=ts,
                open=px,
                high=px + Decimal("0.50"),
                low=px - Decimal("0.50"),
                close=px + Decimal("0.10"),
                volume=Decimal("50000"),
            )
        )
    return candles


class _FakeHub:
    async def get_portfolio(self) -> PortfolioSummary:
        return PortfolioSummary(
            broker_mode=BrokerMode.PAPER,
            account_id="paper-test",
            account_name="Test Paper",
            cash_rub=Decimal("1000000.00"),
            positions_value_rub=Decimal("0.00"),
            total_equity_rub=Decimal("1000000.00"),
            daily_pnl_rub=Decimal("0.00"),
            daily_pnl_pct=Decimal("0.00"),
            unrealized_pnl_rub=Decimal("0.00"),
            commission_rate_pct=Decimal("0.05"),
            trading_halted=False,
            positions=[],
            updated_at=datetime.now(UTC),
        )


class _FakeMoexClient:
    def __init__(
        self,
        candles_by_key: dict[tuple[str, Timeframe], list[Candle]],
        errors_by_ticker: dict[str, Exception] | None = None,
    ) -> None:
        self._candles_by_key = candles_by_key
        self._errors_by_ticker = errors_by_ticker or {}
        self.calls: list[tuple[str, Timeframe, date, date]] = []

    async def fetch_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        start_date: date,
        end_date: date,
    ) -> list[Candle]:
        norm = ticker.upper()
        self.calls.append((norm, timeframe, start_date, end_date))
        if norm in self._errors_by_ticker:
            raise self._errors_by_ticker[norm]
        rows = self._candles_by_key.get((norm, timeframe), [])
        return [c for c in rows if start_date <= c.ts.astimezone(UTC).date() <= end_date]


@pytest.fixture()
def seeded_ml_env(tmp_path: Path) -> tuple[MarketStore, Path]:
    market_dir = tmp_path / "market"
    models_dir = tmp_path / "models" / "ml"
    store = MarketStore(market_dir)
    sber = _make_daily_series("SBER", count=90, start_price=Decimal("260.00"))
    gazp = _make_daily_series("GAZP", count=90, start_price=Decimal("130.00"))
    imoex = _make_daily_series("IMOEX", count=90, start_price=Decimal("2800.00"))
    store.upsert_candles(Timeframe.D1, sber + gazp + imoex)

    train_and_build_index(
        store,
        models_dir,
        epochs=2,
        batch_size=32,
        embedding_dim=16,
        stride=2,
        num_threads=2,
    )
    return store, models_dir


def test_ml_cache_hit_avoids_disk_reread_and_invalidate_reloads(
    seeded_ml_env: tuple[MarketStore, Path],
) -> None:
    store, models_dir = seeded_ml_env
    svc = MlDiagnosticsService(store, models_dir=models_dir)

    bundle_loads = 0
    parquet_loads = 0

    real_load_ml_index = __import__("src.ml.diagnostics", fromlist=["load_ml_index"]).load_ml_index
    real_get_all = store.get_all_candles

    def counting_load(path: Path) -> Any:
        nonlocal bundle_loads
        bundle_loads += 1
        return real_load_ml_index(path)

    def counting_get_all(
        timeframe: Timeframe,
        *,
        include_ema: bool = True,
    ) -> dict[str, list[Candle]]:
        nonlocal parquet_loads
        parquet_loads += 1
        return real_get_all(timeframe, include_ema=include_ema)

    with (
        patch("src.ml.diagnostics.load_ml_index", side_effect=counting_load),
        patch.object(store, "get_all_candles", side_effect=counting_get_all),
        patch.object(
            store,
            "get_candles",
            side_effect=AssertionError("get_candles should not be called on ML path"),
        ),
    ):
        first = svc.get_ticker_diagnostics("SBER", stop_loss=Decimal("265.00"))
        assert first.ml_status_mode == "cnn_embedding"
        assert first.regime is not None
        assert first.analogues is not None
        assert first.stop_noise is not None
        assert bundle_loads == 1
        assert parquet_loads == 1

        # Repeated warm calls across diagnostics/regimes/analogues must hit RAM cache.
        second = svc.get_ticker_diagnostics("SBER", stop_loss=Decimal("260.00"))
        regimes = svc.get_regimes()
        sber_regime = svc.get_ticker_regime("SBER")
        analogues = svc.analyze_analogues("GAZP", top_k=5)
        stress = svc.get_stress_dates("SBER")

        assert second.ml_status_mode == "cnn_embedding"
        assert len(regimes) == 3
        assert sber_regime is not None
        assert analogues.mode == "cnn_embedding"
        assert isinstance(stress, set)
        assert bundle_loads == 1
        assert parquet_loads == 1

        # Explicit invalidation must force reload of both model bundle and Parquet cache.
        svc.invalidate_ml_cache()
        third = svc.get_ticker_diagnostics("SBER", stop_loss=Decimal("265.00"))
        assert third.ml_status_mode == "cnn_embedding"
        assert bundle_loads == 2
        assert parquet_loads == 2

        # Module-level helper also invalidates active service instances.
        invalidate_ml_cache()
        fourth = svc.get_ticker_diagnostics("SBER")
        assert fourth.ml_status_mode == "cnn_embedding"
        assert bundle_loads == 3
        assert parquet_loads == 3


def test_ml_cache_embeddings_are_prenormalized_and_thread_safe(
    seeded_ml_env: tuple[MarketStore, Path],
) -> None:
    store, models_dir = seeded_ml_env
    svc = MlDiagnosticsService(store, models_dir=models_dir)
    bundle = svc._get_bundle()
    assert bundle is not None
    assert bundle.embeddings.dtype == np.float32
    assert bundle.embeddings.flags["C_CONTIGUOUS"]
    norms = np.linalg.norm(bundle.embeddings, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-4)

    errors: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(5):
                resp = svc.get_ticker_diagnostics("SBER", stop_loss=Decimal("265.00"))
                assert resp.ml_status_mode == "cnn_embedding"
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors


def test_incremental_moex_refresh_fetches_only_from_last_ts_and_deduplicates(
    tmp_path: Path,
) -> None:
    store = MarketStore(tmp_path / "market")
    d1_seed = _make_daily_series("SBER", count=10, start_date=date(2026, 11, 2))
    last_d1_date = d1_seed[-1].ts.date()
    h1_start = datetime(last_d1_date.year, last_d1_date.month, last_d1_date.day, 7, 0, tzinfo=UTC)
    h1_seed = _make_hourly_series("SBER", start_dt=h1_start, hours=4)
    last_h1_ts = h1_seed[-1].ts

    store.upsert_candles(Timeframe.D1, d1_seed)
    store.upsert_candles(Timeframe.H1, h1_seed)

    # Last 1d bar is returned again (overlapping) with revised close, plus 2 brand-new bars.
    revised_last_d1 = d1_seed[-1].model_copy(update={"close": Decimal("299.50")})
    new_d1_1 = d1_seed[-1].model_copy(
        update={
            "ts": d1_seed[-1].ts + timedelta(days=1),
            "open": Decimal("299.50"),
            "high": Decimal("302.00"),
            "low": Decimal("298.00"),
            "close": Decimal("301.25"),
        }
    )
    new_d1_2 = new_d1_1.model_copy(
        update={
            "ts": d1_seed[-1].ts + timedelta(days=2),
            "open": Decimal("301.25"),
            "high": Decimal("304.00"),
            "low": Decimal("300.00"),
            "close": Decimal("303.75"),
        }
    )

    # Overlapping last 1h bar + 2 new hourly bars.
    overlap_h1 = h1_seed[-1].model_copy(update={"close": Decimal("281.99")})
    new_h1_1 = h1_seed[-1].model_copy(update={"ts": last_h1_ts + timedelta(hours=1)})
    new_h1_2 = h1_seed[-1].model_copy(update={"ts": last_h1_ts + timedelta(hours=2)})

    fake_client = _FakeMoexClient(
        candles_by_key={
            ("SBER", Timeframe.D1): [revised_last_d1, new_d1_1, new_d1_2],
            ("SBER", Timeframe.H1): [overlap_h1, new_h1_1, new_h1_2],
        },
        errors_by_ticker={"GAZP": RuntimeError("temporary MOEX timeout")},
    )

    svc = MlDiagnosticsService(store)
    app = FastAPI()
    app.include_router(create_ml_router(svc, _FakeHub(), moex_client=fake_client))  # type: ignore[arg-type]

    # Warm the cache before refresh and confirm refresh invalidates it.
    svc.get_regimes()
    invalidate_calls = 0
    real_invalidate = svc.invalidate_ml_cache

    def _counting_invalidate() -> None:
        nonlocal invalidate_calls
        invalidate_calls += 1
        real_invalidate()

    with (
        patch.object(svc, "invalidate_ml_cache", side_effect=_counting_invalidate),
        patch(
            "src.api.routers.ml.refresh_market_candles",
            wraps=__import__(
                "src.market_data.moex", fromlist=["refresh_market_candles"]
            ).refresh_market_candles,
        ),
    ):
        client = TestClient(app)
        resp = client.post("/api/v1/market/refresh", json={"tickers": ["SBER", "GAZP"]})

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["updated_tickers"] == ["SBER"]
    assert payload["new_bars_1d"] == 2
    assert payload["new_bars_1h"] == 2
    assert payload["last_bar_ts"] == new_d1_2.ts.isoformat()
    assert "GAZP" in payload["errors"]
    assert invalidate_calls == 1

    # Verify incremental start dates were used (NOT 3-year lookback) for SBER.
    sber_calls = {tf: (start, end) for t, tf, start, end in fake_client.calls if t == "SBER"}
    assert sber_calls[Timeframe.D1][0] == last_d1_date
    assert sber_calls[Timeframe.H1][0] == last_h1_ts.astimezone(UTC).date()

    # Verify deduplication and exact Decimal revision update.
    stored_d1 = store.get_candles("SBER", Timeframe.D1, limit=50)
    assert len(stored_d1) == len(d1_seed) + 2
    by_ts = {c.ts: c for c in stored_d1}
    assert by_ts[d1_seed[-1].ts].close == Decimal("299.50")
    assert by_ts[new_d1_2.ts].close == Decimal("303.75")

    stored_h1 = store.get_candles("SBER", Timeframe.H1, limit=50)
    assert len(stored_h1) == len(h1_seed) + 2


def test_ml_router_backwards_compat_and_background_reindex(
    seeded_ml_env: tuple[MarketStore, Path],
) -> None:
    store, models_dir = seeded_ml_env
    svc = MlDiagnosticsService(store, models_dir=models_dir)

    # Confirm original 2-argument factory signature still works cleanly.
    app = FastAPI()
    app.include_router(create_ml_router(svc, _FakeHub()))  # type: ignore[arg-type]
    client = TestClient(app)

    status_idle = client.get("/api/v1/ml/reindex/status")
    assert status_idle.status_code == 200
    assert status_idle.json()["state"] == "idle"

    def _fake_train(
        market_store: MarketStore,
        target_models_dir: Path,
        *,
        progress_callback: Any = None,
        **_kwargs: Any,
    ) -> MlTrainingReport:
        if progress_callback is not None:
            progress_callback("training", 50, "mock training")
            progress_callback("completed", 100, "mock done")
        return MlTrainingReport(
            models_dir=target_models_dir,
            samples_count=120,
            tickers_count=3,
            epochs=1,
            embedding_dim=16,
            final_loss=0.01,
            elapsed_sec=0.1,
            device="cpu",
        )

    invalidated = False
    real_invalidate = svc.invalidate_ml_cache

    def _track_invalidate() -> None:
        nonlocal invalidated
        invalidated = True
        real_invalidate()

    with (
        patch("src.ml.diagnostics.train_and_build_index", side_effect=_fake_train),
        patch.object(svc, "invalidate_ml_cache", side_effect=_track_invalidate),
    ):
        start_resp = client.post("/api/v1/ml/reindex", json={"epochs": 1, "stride": 2})
        assert start_resp.status_code == 202
        assert start_resp.json()["state"] == "running"

        deadline = time.monotonic() + 5.0
        final_payload: dict[str, Any] = {}
        while time.monotonic() < deadline:
            st = client.get("/api/v1/ml/reindex/status")
            assert st.status_code == 200
            final_payload = st.json()
            if final_payload["state"] in ("completed", "failed"):
                break
            time.sleep(0.05)

    assert final_payload["state"] == "completed"
    assert final_payload["progress_pct"] == 100
    assert final_payload["samples_count"] == 120
    assert final_payload["tickers_count"] == 3
    assert invalidated is True
