"""Offline unit tests for the CPU-first PyTorch ML diagnostic engine."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
import torch

from src.db.market_store import MarketStore
from src.domain.models import Candle, Timeframe, q2
from src.ml.analogues import find_analogues
from src.ml.diagnostics import MlDiagnosticsService, get_ml_status
from src.ml.encoder import (
    DEFAULT_EMBEDDING_DIM,
    WindowAutoencoder,
    encode_tensors_cpu,
    load_ml_index,
    train_and_build_index,
    train_encoder,
)
from src.ml.features import (
    FEATURE_CHANNELS,
    WINDOW_SIZE,
    candles_to_arrays,
    compute_causal_indicators,
    extract_all_windows,
    extract_summary_vector,
    extract_window_tensor,
)
from src.ml.portfolio_diag import analyze_portfolio_correlations
from src.ml.regimes import classify_ticker_regime, compute_regime_history, get_stress_dates
from src.ml.stop_noise import analyze_stop_noise

_FORBIDDEN_ADVICE = ("покупай", "продавай", "buy now", "sell now")


def _make_candles(
    ticker: str,
    closes: list[float],
    *,
    start: datetime | None = None,
    spread_pct: float = 0.01,
    volume_base: float = 100_000.0,
) -> list[Candle]:
    base_dt = start or datetime(2024, 1, 1, tzinfo=UTC)
    candles: list[Candle] = []
    dt = base_dt
    for idx, c in enumerate(closes):
        while dt.weekday() >= 5:
            dt += timedelta(days=1)
        prev_c = closes[idx - 1] if idx > 0 else c
        op = prev_c
        hi = max(op, c) * (1.0 + spread_pct)
        lo = min(op, c) * (1.0 - spread_pct)
        vol = volume_base * (1.0 + 0.15 * math.sin(idx * 0.4))
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=dt,
                open=Decimal(f"{op:.4f}"),
                high=Decimal(f"{hi:.4f}"),
                low=Decimal(f"{lo:.4f}"),
                close=Decimal(f"{c:.4f}"),
                volume=Decimal(f"{vol:.2f}"),
            )
        )
        dt += timedelta(days=1)
    return candles


def _assert_no_imperative_advice(text: str) -> None:
    low = text.lower()
    for word in _FORBIDDEN_ADVICE:
        assert word not in low, f"Found forbidden advisory phrase '{word}' in: {text}"


def test_features_strictly_causal_and_imoex_fallback() -> None:
    closes = [100.0 + i * 0.3 + math.sin(i * 0.3) * 2.0 for i in range(90)]
    imoex_closes = [2500.0 + i * 2.0 + math.cos(i * 0.2) * 15.0 for i in range(90)]
    candles = _make_candles("SBER", closes)
    imoex = _make_candles("IMOEX", imoex_closes)

    # Mutate all candles strictly after index k.
    k = 55
    mutated_closes = list(closes)
    mutated_imoex_closes = list(imoex_closes)
    for idx in range(k + 1, len(closes)):
        mutated_closes[idx] = closes[idx] * 2.5
        mutated_imoex_closes[idx] = imoex_closes[idx] * 0.4
    candles_mut = _make_candles("SBER", mutated_closes)
    imoex_mut = _make_candles("IMOEX", mutated_imoex_closes)

    arr_orig = candles_to_arrays(candles)
    arr_mut = candles_to_arrays(candles_mut)
    ind_orig = compute_causal_indicators(arr_orig, imoex)
    ind_mut = compute_causal_indicators(arr_mut, imoex_mut)

    t_orig = extract_window_tensor(arr_orig, ind_orig, k)
    t_mut = extract_window_tensor(arr_mut, ind_mut, k)
    assert t_orig.shape == (FEATURE_CHANNELS, WINDOW_SIZE)
    assert t_orig.dtype == np.float32
    assert np.all(np.isfinite(t_orig))
    np.testing.assert_allclose(t_orig, t_mut, rtol=0.0, atol=1e-7)
    np.testing.assert_allclose(
        extract_summary_vector(t_orig),
        extract_summary_vector(t_mut),
        rtol=0.0,
        atol=1e-7,
    )
    assert ind_orig.atr_14_pct[k] == pytest.approx(ind_mut.atr_14_pct[k], abs=1e-12)

    # Missing IMOEX gracefully zeroes relative strength channel when compared to self-5d.
    ind_no_imoex = compute_causal_indicators(arr_orig, None)
    np.testing.assert_allclose(ind_no_imoex.rs_imoex_5d, ind_no_imoex.ret_5d, atol=1e-12)


def test_regimes_all_four_classes_and_zero_lookahead() -> None:
    # 1. Calm uptrend: smooth upward drift with tight intraday range.
    up_closes = [100.0 * (1.006**i) for i in range(120)]
    up_view = classify_ticker_regime("SBER", _make_candles("SBER", up_closes, spread_pct=0.004))
    assert up_view is not None
    assert up_view.regime == "calm_trend_up"
    assert up_view.label_ru == "Спокойный рост"
    _assert_no_imperative_advice(up_view.strategy_hint_ru)

    # 2. Calm downtrend: smooth downward drift with tight intraday range.
    down_closes = [200.0 * (0.994**i) for i in range(120)]
    down_view = classify_ticker_regime("GAZP", _make_candles("GAZP", down_closes, spread_pct=0.004))
    assert down_view is not None
    assert down_view.regime == "calm_trend_down"
    assert down_view.label_ru == "Нисходящий тренд"
    _assert_no_imperative_advice(down_view.strategy_hint_ru)

    # 3. Choppy range: tight oscillating sawtooth around flat level.
    chop_closes = [100.0 + (1.2 if i % 2 == 0 else -1.2) for i in range(120)]
    chop_view = classify_ticker_regime("MTSS", _make_candles("MTSS", chop_closes, spread_pct=0.004))
    assert chop_view is not None
    assert chop_view.regime == "choppy_range"
    assert chop_view.label_ru == "Нервный боковик / пила"
    _assert_no_imperative_advice(chop_view.strategy_hint_ru)

    # 4. High-vol stress: quiet baseline followed by extreme swings.
    stress_closes = [100.0 + math.sin(i * 0.2) * 0.5 for i in range(90)]
    for i in range(30):
        stress_closes.append(stress_closes[-1] * (1.06 if i % 2 == 0 else 0.92))
    stress_candles = _make_candles("VTBR", stress_closes, spread_pct=0.04)
    stress_view = classify_ticker_regime("VTBR", stress_candles)
    assert stress_view is not None
    assert stress_view.regime == "high_vol_stress"
    assert stress_view.label_ru == "Высокая волатильность / стресс"
    _assert_no_imperative_advice(stress_view.strategy_hint_ru)

    # Zero look-ahead on regime history and stress dates.
    cutoff_idx = 80
    cutoff_date = stress_candles[cutoff_idx].ts.strftime("%Y-%m-%d")
    hist_full = compute_regime_history(stress_candles)
    hist_trunc = compute_regime_history(stress_candles[: cutoff_idx + 1])
    assert hist_full[: cutoff_idx + 1] == hist_trunc

    stress_full = {d for d in get_stress_dates(stress_candles) if d <= cutoff_date}
    stress_trunc = get_stress_dates(stress_candles[: cutoff_idx + 1])
    assert stress_full == stress_trunc


def test_encoder_cpu_determinism_shape_and_store_roundtrip(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    sber_closes = [250.0 * math.exp(float(rng.normal(0.001, 0.015))) for _ in range(1)]
    for _ in range(119):
        sber_closes.append(sber_closes[-1] * math.exp(float(rng.normal(0.001, 0.015))))
    lkoh_closes = [7000.0]
    for _ in range(119):
        lkoh_closes.append(lkoh_closes[-1] * math.exp(float(rng.normal(0.0005, 0.014))))

    sber = _make_candles("SBER", sber_closes)
    lkoh = _make_candles("LKOH", lkoh_closes)

    tensors, _summaries, _idx, _vols = extract_all_windows(candles_to_arrays(sber), None)
    assert tensors.shape[1:] == (FEATURE_CHANNELS, WINDOW_SIZE)

    model_a, loss_a = train_encoder(tensors, epochs=3, batch_size=32, seed=42, num_threads=2)
    model_b, loss_b = train_encoder(tensors, epochs=3, batch_size=32, seed=42, num_threads=2)
    assert loss_a == pytest.approx(loss_b, rel=1e-6)
    assert isinstance(model_a, WindowAutoencoder)
    assert next(model_a.parameters()).device.type == "cpu"

    emb_a = encode_tensors_cpu(model_a, tensors[:10])
    emb_b = encode_tensors_cpu(model_b, tensors[:10])
    assert emb_a.shape == (10, DEFAULT_EMBEDDING_DIM)
    np.testing.assert_allclose(emb_a, emb_b, atol=1e-6)
    norms = np.linalg.norm(emb_a, axis=1)
    np.testing.assert_allclose(norms, np.ones(10), atol=1e-5)

    # Full MarketStore train/save/load + lazy reload in MlDiagnosticsService.
    store = MarketStore(tmp_path / "market")
    store.upsert_candles(Timeframe.D1, sber)
    store.upsert_candles(Timeframe.D1, lkoh)

    models_dir = tmp_path / "models" / "ml"
    service = MlDiagnosticsService(store, models_dir=models_dir)
    status_before = service.get_status()
    assert status_before.device == "cpu"
    assert status_before.ready is False
    assert status_before.torch_available is True
    assert status_before.torch_version == str(torch.__version__)

    # Fallback works before training.
    diag_fallback = service.get_ticker_diagnostics("SBER", stop_loss=Decimal("200.00"))
    assert diag_fallback.ml_status_mode == "feature_fallback"
    assert diag_fallback.analogues is not None
    assert diag_fallback.analogues.mode == "feature_fallback"

    report = train_and_build_index(
        store,
        models_dir,
        epochs=2,
        batch_size=32,
        seed=42,
        num_threads=2,
    )
    assert report.device == "cpu"
    assert report.tickers_count == 2
    assert (models_dir / "encoder.pt").is_file()
    assert (models_dir / "index.npz").is_file()
    assert (models_dir / "meta.json").is_file()

    bundle = load_ml_index(models_dir)
    assert bundle is not None
    assert bundle.embeddings.shape == (report.samples_count, DEFAULT_EMBEDDING_DIM)

    # Lazy reload picks up newly trained artifacts automatically.
    status_after = service.get_status()
    assert status_after.ready is True
    diag_cnn = service.get_ticker_diagnostics("SBER", stop_loss=Decimal("200.00"))
    assert diag_cnn.ml_status_mode == "cnn_embedding"
    assert diag_cnn.analogues is not None
    assert diag_cnn.analogues.mode == "cnn_embedding"
    _assert_no_imperative_advice(diag_cnn.disclaimer_ru)


def test_analogues_tail_range_and_self_match_exclusion() -> None:
    sber_closes = [100.0 + math.sin(i * 0.25) * 8.0 + i * 0.05 for i in range(180)]
    ydex_closes = [3000.0 + math.sin(i * 0.25) * 240.0 + i * 1.5 for i in range(180)]
    imoex_closes = [2700.0 + math.sin(i * 0.2) * 100.0 for i in range(180)]

    candles_by_ticker = {
        "SBER": _make_candles("SBER", sber_closes),
        "YDEX": _make_candles("YDEX", ydex_closes),
        "IMOEX": _make_candles("IMOEX", imoex_closes),
    }

    tail_report = find_analogues("SBER", candles_by_ticker, top_k=15, preview_count=5)
    assert tail_report.ticker == "SBER"
    assert tail_report.mode == "feature_fallback"
    assert len(tail_report.horizons) == 3
    assert [h.horizon_days for h in tail_report.horizons] == [5, 10, 20]
    assert len(tail_report.matches) == 5
    _assert_no_imperative_advice(tail_report.summary_ru)

    query_end = datetime.fromisoformat(tail_report.query_end_date).date()
    for match in tail_report.matches:
        match_dt = datetime.fromisoformat(match.date).date()
        if match.ticker == "SBER":
            assert abs((match_dt - query_end).days) > 25
        assert match.preview_series[match.match_index] == pytest.approx(100.0, abs=0.01)

    # Arbitrary historical user-selected range.
    start_d = candles_by_ticker["SBER"][40].ts.strftime("%Y-%m-%d")
    end_d = candles_by_ticker["SBER"][75].ts.strftime("%Y-%m-%d")
    range_report = find_analogues(
        "SBER",
        candles_by_ticker,
        start_date=start_d,
        end_date=end_d,
        top_k=10,
        preview_count=3,
    )
    assert range_report.query_start_date == start_d
    assert range_report.query_end_date == end_d
    assert len(range_report.matches) == 3
    range_end_dt = datetime.fromisoformat(end_d).date()
    for match in range_report.matches:
        if match.ticker == "SBER":
            match_dt = datetime.fromisoformat(match.date).date()
            assert abs((match_dt - range_end_dt).days) > 25


def test_stop_noise_buy_and_sell_directions_and_decimals() -> None:
    closes = [100.0 + math.sin(i * 0.5) * 3.0 for i in range(120)]
    candles = _make_candles("SBER", closes, spread_pct=0.015)
    entry = Decimal("100.00")

    tight_buy = analyze_stop_noise("SBER", candles, Decimal("99.50"), entry_price=entry, side="buy")
    wide_buy = analyze_stop_noise("SBER", candles, Decimal("85.00"), entry_price=entry, side="buy")

    assert tight_buy.in_noise_zone is True
    assert tight_buy.noise_hit_prob_pct > 55.0
    assert tight_buy.noise_hit_prob_1d_pct <= tight_buy.noise_hit_prob_3d_pct
    assert tight_buy.noise_hit_prob_3d_pct <= tight_buy.noise_hit_prob_5d_pct
    assert tight_buy.safe_stop_price < entry
    assert tight_buy.noise_band_low < entry < tight_buy.noise_band_high
    assert tight_buy.safe_stop_price == q2(tight_buy.safe_stop_price)
    assert tight_buy.atr_14 == q2(tight_buy.atr_14)
    assert wide_buy.in_noise_zone is False
    assert wide_buy.noise_hit_prob_pct < tight_buy.noise_hit_prob_pct
    _assert_no_imperative_advice(tight_buy.comment_ru)
    _assert_no_imperative_advice(wide_buy.comment_ru)

    sell_view = analyze_stop_noise(
        "SBER", candles, Decimal("100.50"), entry_price=entry, side="sell"
    )
    assert sell_view.side == "sell"
    assert sell_view.safe_stop_price > entry
    assert sell_view.noise_hit_prob_pct > 55.0
    assert sell_view.in_noise_zone is True
    _assert_no_imperative_advice(sell_view.comment_ru)


def test_portfolio_correlations_warning_and_sectors() -> None:
    rng = np.random.default_rng(123)
    base_rets = rng.normal(0.001, 0.02, size=80)
    sber_c = [250.0]
    vtbr_c = [90.0]
    phor_c = [6000.0]
    for r in base_rets:
        sber_c.append(sber_c[-1] * (1.0 + float(r)))
        vtbr_c.append(vtbr_c[-1] * (1.0 + float(r) * 0.98 + float(rng.normal(0.0, 0.002))))
        phor_c.append(phor_c[-1] * (1.0 + float(rng.normal(0.0, 0.02))))

    candles_by_ticker = {
        "SBER": _make_candles("SBER", sber_c),
        "VTBR": _make_candles("VTBR", vtbr_c),
        "PHOR": _make_candles("PHOR", phor_c),
    }

    high_corr = analyze_portfolio_correlations(
        candles_by_ticker,
        ["SBER", "VTBR"],
        weights_by_ticker={"SBER": 0.7, "VTBR": 0.3},
        window_days=60,
    )
    assert high_corr.avg_correlation > 0.75
    assert high_corr.diversification_warning is True
    assert high_corr.warning_text_ru is not None
    assert high_corr.matrix[0][0] == 1.0
    assert high_corr.matrix[1][1] == 1.0
    assert high_corr.matrix[0][1] == high_corr.matrix[1][0]
    assert high_corr.sector_concentration[0].sector == "Финансы"
    assert high_corr.sector_concentration[0].weight_pct == pytest.approx(100.0, abs=0.1)

    low_corr = analyze_portfolio_correlations(
        candles_by_ticker,
        ["SBER", "PHOR"],
        window_days=60,
    )
    assert low_corr.diversification_warning is False
    assert low_corr.warning_text_ru is None
    assert sum(item.weight_pct for item in low_corr.sector_concentration) == pytest.approx(
        100.0, abs=0.2
    )

    empty = analyze_portfolio_correlations({}, [])
    assert empty.matrix == []
    assert empty.avg_correlation == 0.0
    assert empty.diversification_warning is False

    single = analyze_portfolio_correlations(candles_by_ticker, ["SBER"])
    assert single.matrix == [[1.0]]
    assert single.avg_correlation == 0.0


def test_get_ml_status_backwards_compatible() -> None:
    status = get_ml_status()
    assert status.stage == 3
    assert status.device == "cpu"
    assert isinstance(status.torch_available, bool)
    assert isinstance(status.ready, bool)
    assert isinstance(status.note, str)
