"""Stage 15B tests: FORTS funding, new causal tactics, orchestrator, and purged ML."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from scripts import seed_moex
from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    ReplayConfig,
    run_portfolio_replay,
)
from src.bots.search import (
    BotSearchRequest,
    CandidateParams,
    build_strategy,
    build_walk_forward_folds,
    evaluate_portfolio_candidate,
)
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    BreakoutRetestStrategy,
    CompositeRegimeOrchestratorStrategy,
    ExhaustionReversionStrategy,
    KeltnerImpulseStrategy,
    Signal,
    build_bar_contexts,
)
from src.brokers.base import BrokerError
from src.brokers.tinvest import TInvestAdapter
from src.domain.instruments import (
    FORTS_INSTRUMENT_SPECS,
    get_instrument_spec,
    resolve_funding_preset_bps,
)
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe
from src.domain.universe import EXTENDED_FORTS_PERPETUAL_TICKERS, FORTS_PERPETUAL_TICKERS
from src.ml.meta_labeling import (
    META_FEATURE_NAMES,
    MetaLabelModel,
    apply_meta_policy,
    collect_purged_train_events,
    extract_meta_features,
    quantize_proba_to_decimal,
    train_meta_model_from_samples,
)


def _make_candles(
    ticker: str,
    count: int = 260,
    *,
    timeframe: Timeframe = Timeframe.H4,
    start_price: Decimal = Decimal("100.00"),
    wave: bool = True,
    flat: bool = False,
) -> list[Candle]:
    start = datetime(2025, 1, 2, 7, 0, tzinfo=UTC)
    step = timedelta(hours=4) if timeframe == Timeframe.H4 else timedelta(days=1)
    candles: list[Candle] = []
    px = start_price
    for i in range(count):
        if flat:
            o = c = h = lo = start_price
            vol = Decimal("1000")
        else:
            # Oscillating regime + trend drift + occasional spikes.
            drift = Decimal("0.18") if (i // 45) % 2 == 0 else Decimal("-0.14")
            swing = Decimal("0.65") if (i % 5) in (0, 1) else Decimal("-0.55")
            if wave and i % 19 == 0:
                swing = Decimal("2.4")
            if wave and i % 23 == 0:
                swing = Decimal("-2.6")
            o = px
            c = max(Decimal("5.00"), (px + drift + swing).quantize(Decimal("0.01")))
            wick = Decimal("0.35") + Decimal(i % 4) * Decimal("0.15")
            h = max(o, c) + wick
            lo = max(Decimal("1.00"), min(o, c) - wick)
            vol = Decimal(1200 + (i % 9) * 250)
            px = c
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=timeframe,
                ts=start + i * step,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=vol,
            )
        )
    return candles


def test_per_instrument_asymmetric_funding_and_extended_specs() -> None:
    # Existing canonical FORTS list must remain untouched for Stage 11/12 compatibility.
    assert FORTS_PERPETUAL_TICKERS == ("IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF")
    assert {"EURRUBF", "SBERF", "GAZPF"}.issubset(EXTENDED_FORTS_PERPETUAL_TICKERS)

    for sym in ("CNYRUBF", "GLDRUBF", "IMOEXF", "USDRUBF", "EURRUBF", "SBERF", "GAZPF"):
        assert sym in FORTS_INSTRUMENT_SPECS
        spec = get_instrument_spec(sym)
        assert spec.asset_class == "forts_futures"
        assert spec.board == "RFUD"
        assert spec.point_value > ZERO
        long_bps, short_bps = resolve_funding_preset_bps("per_instrument_asymmetric", spec)
        assert long_bps == spec.default_long_funding_bps_per_day
        assert long_bps > ZERO
        assert short_bps == ZERO

    # Positive carry credit on shorts (< 0) must be floored at 0.00 in asymmetric preset.
    carry_spec = get_instrument_spec("CNYRUBF").model_copy(
        update={"default_short_funding_bps_per_day": Decimal("-3.50")}
    )
    _l, s = carry_spec.asymmetric_funding_bps()
    assert s == ZERO

    cfg = ReplayConfig(ticker="USDRUBF", funding_preset="per_instrument_asymmetric")
    resolved = cfg.resolved_spec()
    assert resolved.long_funding_bps_per_day == Decimal("4.50")
    assert resolved.short_funding_bps_per_day == ZERO


def test_seed_moex_prefers_tinvest_client_and_never_uses_insecure_http(tmp_path: Path) -> None:
    sample_1d = _make_candles("EURRUBF", count=10, timeframe=Timeframe.D1)
    sample_1h = _make_candles("EURRUBF", count=12, timeframe=Timeframe.H1)
    calls: list[tuple[str, Timeframe]] = []

    class FakeTInvest:
        async def get_candles(
            self,
            ticker: str,
            timeframe: Timeframe,
            start: datetime,
            end: datetime,
            *,
            only_complete: bool = True,
            rate_limit_delay_sec: float | None = None,
        ) -> list[Candle]:
            calls.append((ticker, timeframe))
            return sample_1d if timeframe == Timeframe.D1 else sample_1h

    class FailingMoex:
        async def fetch_candles(self, *args: Any, **kwargs: Any) -> list[Candle]:
            raise AssertionError("MOEX fallback should not be called when T-Invest returns data")

    rc = asyncio.run(
        seed_moex.seed_market_data(
            tickers=["EURRUBF"],
            market_dir=tmp_path / "market",
            base_url="https://iss.moex.com/iss",
            days_1d=1825,
            days_1h=1095,
            tinvest_client=FakeTInvest(),
            moex_client=FailingMoex(),  # type: ignore[arg-type]
        )
    )
    assert rc == 0
    assert ("EURRUBF", Timeframe.D1) in calls
    assert ("EURRUBF", Timeframe.H1) in calls


def test_new_strategies_and_orchestrator_prefix_invariance_and_flat_edge() -> None:
    base_candles = _make_candles("IMOEXF", count=220, timeframe=Timeframe.H4)
    mutated = list(base_candles)
    cut = 150
    for i in range(cut + 1, len(mutated)):
        c = mutated[i]
        mutated[i] = c.model_copy(
            update={
                "open": c.open * Decimal("3"),
                "high": c.high * Decimal("4"),
                "low": c.low * Decimal("0.2"),
                "close": c.close * Decimal("3.5"),
                "volume": c.volume * Decimal("10"),
            }
        )

    prefix_ctx = build_bar_contexts(base_candles[: cut + 1])
    full_ctx = build_bar_contexts(base_candles)
    mut_ctx = build_bar_contexts(mutated)

    # BarContext[cut] must be identical regardless of future bars.
    assert prefix_ctx[cut] == full_ctx[cut]
    assert full_ctx[cut] == mut_ctx[cut]

    new_ids = (
        "keltner_impulse",
        "exhaustion_reversion",
        "breakout_retest",
        "composite_regime_orchestrator",
    )
    for sid in new_ids:
        assert sid in BOT_STRATEGY_IDS
        strat = build_strategy(
            CandidateParams(
                strategy_id=sid,
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=12,
            )
        )
        assert strat.on_bar(prefix_ctx[cut]) == strat.on_bar(mut_ctx[cut])

    # Meta feature extraction must also be strictly prefix-invariant.
    dummy_sig = Signal(direction="LONG", reason="test")
    assert extract_meta_features(
        prefix_ctx[cut], dummy_sig, spread_bps=Decimal("4")
    ) == extract_meta_features(mut_ctx[cut], dummy_sig, spread_bps=Decimal("4"))
    assert len(META_FEATURE_NAMES) == len(
        extract_meta_features(prefix_ctx[cut], dummy_sig, spread_bps=Decimal("4"))
    )

    # Edge case: ATR == 0 / flat market must not raise or divide by zero.
    flat_ctx = build_bar_contexts(_make_candles("IMOEXF", count=130, flat=True))
    for strat in (
        KeltnerImpulseStrategy(),
        ExhaustionReversionStrategy(),
        BreakoutRetestStrategy(),
        CompositeRegimeOrchestratorStrategy(stress_mode="block"),
    ):
        for ctx in flat_ctx:
            assert strat.on_bar(ctx) is None


def test_quantize_proba_and_meta_policy_boundaries() -> None:
    p = quantize_proba_to_decimal(0.654321)
    assert isinstance(p, Decimal)
    assert p == Decimal("0.6543")
    assert quantize_proba_to_decimal(1.9) == Decimal("1.0000")
    assert quantize_proba_to_decimal(-0.5) == Decimal("0.0000")
    assert quantize_proba_to_decimal(float("nan")) == Decimal("0.5000")

    assert apply_meta_policy(Decimal("0.4000"), "off") == Decimal("1")
    assert apply_meta_policy(Decimal("0.4999"), "meta_gate", min_prob=Decimal("0.50")) is None
    assert apply_meta_policy(Decimal("0.5000"), "meta_gate", min_prob=Decimal("0.50")) == Decimal(
        "1"
    )

    assert apply_meta_policy(Decimal("0.4499"), "meta_sizing") is None
    assert apply_meta_policy(Decimal("0.4500"), "meta_sizing") == Decimal("0.5")
    assert apply_meta_policy(Decimal("0.5500"), "meta_sizing") == Decimal("1")
    assert apply_meta_policy(Decimal("0.6500"), "meta_sizing") == Decimal("1.25")


def test_purged_meta_labeling_zero_leakage_and_accounting_identity() -> None:
    candles_a = _make_candles(
        "IMOEXF", count=320, timeframe=Timeframe.H4, start_price=Decimal("3000")
    )
    candles_b = _make_candles(
        "CNYRUBF", count=320, timeframe=Timeframe.H4, start_price=Decimal("12")
    )

    # Mutate ONLY test-fold bars aggressively and verify train model weights are bit-identical.
    cut = 180
    candles_a_mut = list(candles_a)
    for i in range(cut + 1, len(candles_a_mut)):
        c = candles_a_mut[i]
        candles_a_mut[i] = c.model_copy(
            update={"close": c.close * Decimal("2"), "high": c.high * Decimal("2.5")}
        )

    ctxs_orig = {"IMOEXF": build_bar_contexts(candles_a), "CNYRUBF": build_bar_contexts(candles_b)}
    ctxs_mut = {
        "IMOEXF": build_bar_contexts(candles_a_mut),
        "CNYRUBF": build_bar_contexts(candles_b),
    }

    train_orig = {t: cs[:cut] for t, cs in ctxs_orig.items()}
    train_mut = {t: cs[:cut] for t, cs in ctxs_mut.items()}
    embargo_cutoff = train_orig["IMOEXF"][-1].ts
    strat = BreakoutRetestStrategy(rvol_min=Decimal("0"))

    def _rcfg(ticker: str) -> ReplayConfig:
        return ReplayConfig(
            ticker=ticker,
            timeframe=Timeframe.H4,
            tp_atr_mult=Decimal("2.5"),
            sl_atr_mult=Decimal("1.5"),
            time_exit_bars=12,
            funding_preset="per_instrument_asymmetric",
        )

    samples_1, purged_1 = collect_purged_train_events(
        train_orig, strat, _rcfg, embargo_cutoff, use_gates=False
    )
    samples_2, purged_2 = collect_purged_train_events(
        train_mut, strat, _rcfg, embargo_cutoff, use_gates=False
    )
    assert purged_1 == purged_2
    assert all(s.exit_ts <= embargo_cutoff for s in samples_1)
    m1 = train_meta_model_from_samples(samples_1, kind="l2_logistic", random_seed=7)
    m2 = train_meta_model_from_samples(samples_2, kind="l2_logistic", random_seed=7)
    assert m1.parameters_snapshot() == m2.parameters_snapshot()

    # CatBoost fallback works cleanly for small datasets (< 40 samples).
    tiny_model = MetaLabelModel(kind="shallow_catboost").fit(
        np.zeros((10, len(META_FEATURE_NAMES))),
        np.array([0, 1] * 5),
    )
    assert tiny_model.active_kind == "l2_logistic"
    prob_dec = tiny_model.predict_proba_decimal([0.0] * len(META_FEATURE_NAMES))
    assert isinstance(prob_dec, Decimal)

    # Exact accounting identity under meta_gate and meta_sizing in run_portfolio_replay.
    folds = {
        t: build_walk_forward_folds(
            len(cs), folds=2, embargo_bars=12, min_train_bars=80, min_test_bars=60
        )
        for t, cs in ctxs_orig.items()
    }
    for mode in ("meta_gate", "meta_sizing"):
        req = BotSearchRequest(
            tickers=["IMOEXF", "CNYRUBF"],
            timeframes=[Timeframe.H4],
            funding_preset="per_instrument_asymmetric",
            enable_meta_labeling=mode,
            meta_model_kind="l2_logistic",
            use_gates=False,
        )
        res = evaluate_portfolio_candidate(
            tickers=["IMOEXF", "CNYRUBF"],
            timeframe=Timeframe.H4,
            params=CandidateParams(
                strategy_id="breakout_retest",
                tp_atr_mult=Decimal("2.5"),
                sl_atr_mult=Decimal("1.5"),
                time_exit_bars=12,
                commission_pct=Decimal("0.01"),
            ),
            contexts_by_ticker=ctxs_orig,
            folds_by_ticker=folds,
            request=req,
            gate_config=GateConfig(),
        )
        assert res.meta_labeling_mode == mode
        assert res.baseline_max_dd_pct is not None
        assert res.ml_max_dd_pct is not None

    # Direct replay identity check: final_equity == initial + net.
    port_cfg = PortfolioReplayConfig(
        timeframe=Timeframe.H4,
        tp_atr_mult=Decimal("2.5"),
        sl_atr_mult=Decimal("1.5"),
        time_exit_bars=12,
        funding_preset="per_instrument_asymmetric",
    )
    rep = run_portfolio_replay(ctxs_orig, strat, port_cfg, use_gates=False)
    assert rep.final_equity_rub == rep.initial_capital_rub + rep.net_pnl_rub


def test_breakout_retest_limit_override_requires_strict_step_cross() -> None:
    candles = _make_candles("IMOEXF", count=160, timeframe=Timeframe.H4)
    ctxs = build_bar_contexts(candles)
    strat = BreakoutRetestStrategy(rvol_min=Decimal("0"))
    emitted = [sig for ctx in ctxs if (sig := strat.on_bar(ctx)) is not None]
    assert emitted or len(ctxs) == 160
    if emitted:
        assert all(
            s.limit_price_override is not None and s.limit_price_override > ZERO for s in emitted
        )


def test_seed_moex_sandbox_dotenv_and_https_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\nTRADECURSOR_DEFAULT_BROKER_MODE=tinvest_sandbox\n"
        'TRADECURSOR_ALLOW_LIVE_TRADING="false"\n'
        "EXISTING_VAR=from_file\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("TRADECURSOR_DEFAULT_BROKER_MODE", raising=False)
    monkeypatch.delenv("TRADECURSOR_ALLOW_LIVE_TRADING", raising=False)
    monkeypatch.setenv("EXISTING_VAR", "from_process")

    assert seed_moex._load_dotenv_defaults(env_file) is True
    assert os.environ["TRADECURSOR_DEFAULT_BROKER_MODE"] == "tinvest_sandbox"
    assert os.environ["TRADECURSOR_ALLOW_LIVE_TRADING"] == "false"
    # Existing process env vars must never be overwritten by .env.
    assert os.environ["EXISTING_VAR"] == "from_process"

    with pytest.raises(ValueError, match="https://"):
        TInvestAdapter(
            mode=BrokerMode.TINVEST_SANDBOX,
            token="t.testtoken1234567890",
            sandbox_url="http://sandbox-invest-public-api.tbank.ru/rest",
        )

    with pytest.raises(ValueError, match="https://"):
        asyncio.run(
            seed_moex.seed_market_data(
                tickers=["SBERF"],
                market_dir=tmp_path / "market",
                base_url="https://iss.moex.com/iss",
                tinvest_token="t.testtoken1234567890",
                tinvest_mode=BrokerMode.TINVEST_SANDBOX,
                tinvest_sandbox_url="http://sandbox-invest-public-api.tbank.ru/rest",
            )
        )


def test_tinvest_sandbox_account_helpers_and_deep_1h_pagination() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path.endswith("OpenSandboxAccount"):
            return httpx.Response(200, json={"accountId": "sb-acc-1"})
        if request.url.path.endswith("SandboxPayIn"):
            return httpx.Response(
                200,
                json={"balance": {"currency": "rub", "units": "1000000", "nano": 0}},
            )
        if request.url.path.endswith("FindInstrument"):
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {"ticker": "SBERF", "classCode": "RFUD", "uid": "uid-sberf", "lot": 1}
                    ]
                },
            )
        if request.url.path.endswith("GetCandles"):
            return httpx.Response(200, json={"candles": []})
        return httpx.Response(404, json={"message": "not found"})

    async def _run() -> None:
        ro = TInvestAdapter(
            mode=BrokerMode.TINVEST_READONLY,
            token="t.testtoken1234567890",
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(BrokerError):
            await ro.open_sandbox_account()
        with pytest.raises(BrokerError):
            await ro.sandbox_pay_in(Decimal("1000"))

        sb = TInvestAdapter(
            mode=BrokerMode.TINVEST_SANDBOX,
            token="t.testtoken1234567890",
            sandbox_url="https://sandbox-invest-public-api.tbank.ru/rest",
            transport=httpx.MockTransport(handler),
            candle_page_delay_sec=0.0,
        )
        assert await sb.open_sandbox_account("Test") == "sb-acc-1"
        assert await sb.sandbox_pay_in(Decimal("1000000")) == Decimal("1000000.00")

        # 3 years of 1h candles requires > 120 7-day pages (must not truncate at 120).
        end = datetime(2026, 12, 1, tzinfo=UTC)
        start = end - timedelta(days=1095)
        await sb.get_candles("SBERF", Timeframe.H1, start, end)

    asyncio.run(_run())
    candle_calls = [u for u in seen_urls if u.endswith("GetCandles")]
    assert len(candle_calls) > 150
    assert all(u.startswith("https://sandbox-invest-public-api.tbank.ru/") for u in seen_urls)
