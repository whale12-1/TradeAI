"""Stage 17C comprehensive tests: 4 new engines, prefix-invariance, accounting, live Vol-Target."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from src.bots.evaluator import PortfolioReplayConfig, run_portfolio_replay
from src.bots.pairs_and_rotation import (
    CrossSectionalMomentumConfig,
    PairsZScoreConfig,
    compute_causal_pair_spread_series,
    run_cross_sectional_momentum_rotation,
    run_pairs_zscore_replay,
)
from src.bots.portfolio_vol import compute_cash_overlay_plan, compute_live_vol_scale
from src.bots.runner import (
    AutopilotPortfolioRiskUpdateRequest,
    BotBlockedError,
    BotRunnerService,
    compute_one_r_lots,
)
from src.bots.strategies import (
    FortsCarryTrendStrategy,
    TqbrCrossSectionalMomentumStrategy,
    TqbrIbsMeanReversionStrategy,
    build_bar_contexts,
)
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.instruments import TQBR_ACTIVE_COMMISSION_PCT, get_instrument_spec
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe, q2
from src.domain.universe import LIQUID_EQUITIES_STAGE17C_TICKERS, PREF_EQUITY_TICKERS


def _make_daily_series(
    ticker: str,
    closes: list[str],
    *,
    spread_pct: Decimal = Decimal("0.015"),
) -> list[Candle]:
    start = datetime(2024, 1, 1, 7, 0, tzinfo=UTC)
    out: list[Candle] = []
    for i, c_str in enumerate(closes):
        close = Decimal(c_str)
        open_px = Decimal(closes[i - 1]) if i > 0 else close
        high = max(open_px, close) * (Decimal("1") + spread_pct)
        low = min(open_px, close) * (Decimal("1") - spread_pct)
        out.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=start + timedelta(days=i),
                open=q2(open_px),
                high=q2(high),
                low=q2(low),
                close=q2(close),
                volume=Decimal("10000"),
            )
        )
    return out


def test_stage17c_universe_prefs_and_sector_clusters() -> None:
    for p in PREF_EQUITY_TICKERS:
        assert p in LIQUID_EQUITIES_STAGE17C_TICKERS
        spec = get_instrument_spec(p)
        assert spec.asset_class == "moex_equity"
        assert spec.overnight_funding_bps_per_day == ZERO
        assert spec.default_long_funding_bps_per_day == ZERO
        assert spec.default_short_funding_bps_per_day == ZERO
        assert spec.short_allowed is False
    assert get_instrument_spec("SBER").risk_cluster == "RU_BANKS"
    assert get_instrument_spec("SBERP").risk_cluster == "RU_BANKS"
    assert get_instrument_spec("LKOH").risk_cluster == "RU_OIL"
    assert get_instrument_spec("TATNP").risk_cluster == "RU_OIL"
    assert get_instrument_spec("GMKN").risk_cluster == "RU_METALS"
    assert get_instrument_spec("YDEX").risk_cluster == "RU_TECH"
    assert get_instrument_spec("MTSS").risk_cluster == "RU_TELECOM"
    assert get_instrument_spec("PHOR").risk_cluster == "RU_FERT"


def test_prefix_invariance_stage17c_indicators_and_strategies() -> None:
    # Build deterministic trending series with sharp pullbacks.
    base_closes = [
        str(Decimal("100") + Decimal(i) * Decimal("0.5") - (Decimal("4") if i % 9 == 0 else ZERO))
        for i in range(230)
    ]
    mutated_closes = list(base_closes)
    for i in range(181, 230):
        mutated_closes[i] = str(Decimal(base_closes[i]) * Decimal("2.5"))

    c_base = _make_daily_series("SBER", base_closes)
    c_mut = _make_daily_series("SBER", mutated_closes)
    ctx_base = build_bar_contexts(c_base)
    ctx_mut = build_bar_contexts(c_mut)

    ibs_s = TqbrIbsMeanReversionStrategy()
    xmom_s = TqbrCrossSectionalMomentumStrategy()
    carry_s = FortsCarryTrendStrategy()

    for i in range(181):
        a, b = ctx_base[i], ctx_mut[i]
        assert a.ema150 == b.ema150
        assert a.ema200 == b.ema200
        assert a.rsi2 == b.rsi2
        assert a.ibs == b.ibs
        assert a.high_10 == b.high_10
        assert a.mom_60_skip5 == b.mom_60_skip5
        assert ibs_s.on_bar(a) == ibs_s.on_bar(b)
        assert xmom_s.on_bar(a) == xmom_s.on_bar(b)
        assert carry_s.on_bar(a) == carry_s.on_bar(b)


def test_prefix_invariance_pairs_rolling_ols_spread() -> None:
    pa = [Decimal("200") + Decimal(i) * Decimal("0.2") + Decimal(i % 7 - 3) for i in range(120)]
    pb = [
        Decimal("198") + Decimal(i) * Decimal("0.2") + Decimal((i + 2) % 7 - 3) for i in range(120)
    ]
    pa_mut = list(pa)
    pb_mut = list(pb)
    for i in range(91, 120):
        pa_mut[i] = pa[i] * Decimal("3")
        pb_mut[i] = pb[i] * Decimal("0.4")

    s1 = compute_causal_pair_spread_series(pa, pb, lookback=40)
    s2 = compute_causal_pair_spread_series(pa_mut, pb_mut, lookback=40)
    assert s1[:91] == s2[:91]


def test_tqbr_ibs_zero_funding_and_exact_accounting() -> None:
    closes: list[str] = []
    px = Decimal("100")
    for i in range(210):
        px += Decimal("0.40")
        dip = Decimal("-5.00") if (i > 160 and i % 11 == 0) else ZERO
        closes.append(str(q2(px + dip)))
    candles = _make_daily_series("SBER", closes, spread_pct=Decimal("0.005"))
    res = run_portfolio_replay(
        {"SBER": build_bar_contexts(candles)},
        TqbrIbsMeanReversionStrategy(),
        PortfolioReplayConfig(
            timeframe=Timeframe.D1,
            initial_capital_rub=Decimal("1000000.00"),
            risk_per_trade_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=7,
            commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            base_slippage_pct=Decimal("0.04"),
            allow_overnight=True,
            allow_short=False,
        ),
        use_gates=False,
    )
    assert res.funding_debit_rub == ZERO
    assert res.funding_credit_rub == ZERO
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)


def test_cross_sectional_momentum_lqdt_parking_accounting() -> None:
    c_a = _make_daily_series(
        "SBER", [str(q2(Decimal("100") + Decimal(i) * Decimal("0.8"))) for i in range(140)]
    )
    c_b = _make_daily_series(
        "LKOH", [str(q2(Decimal("1000") + Decimal(i) * Decimal("4.0"))) for i in range(140)]
    )
    c_c = _make_daily_series(
        "GAZP", [str(q2(Decimal("200") - Decimal(i) * Decimal("0.4"))) for i in range(140)]
    )
    lqdt_rets = {c.ts.date().isoformat(): Decimal("0.0005") for c in c_a}
    res = run_cross_sectional_momentum_rotation(
        {
            "SBER": build_bar_contexts(c_a),
            "LKOH": build_bar_contexts(c_b),
            "GAZP": build_bar_contexts(c_c),
        },
        config=CrossSectionalMomentumConfig(
            initial_capital_rub=Decimal("1000000.00"),
            rebalance_every_days=10,
            top_k=2,
            max_per_cluster=1,
            min_qualifying_for_equity=2,
            park_free_cash_in_lqdt=True,
        ),
        lqdt_daily_returns=lqdt_rets,
    )
    assert res.accounting_ok is True
    assert res.cash_parking_income_rub > ZERO
    assert res.funding_debit_rub == ZERO


def test_pairs_zscore_long_short_and_switch_exact_accounting() -> None:
    # Oscillating spread around parity.
    pa_vals = [
        q2(Decimal("300") + (Decimal("6") if (i % 16 in (4, 5)) else ZERO)) for i in range(130)
    ]
    pb_vals = [
        q2(Decimal("300") + (Decimal("6") if (i % 16 in (12, 13)) else ZERO)) for i in range(130)
    ]
    ca = _make_daily_series("SBER", [str(x) for x in pa_vals], spread_pct=Decimal("0.002"))
    cb = _make_daily_series("SBERP", [str(x) for x in pb_vals], spread_pct=Decimal("0.002"))
    res_sw = run_pairs_zscore_replay(
        ca,
        cb,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_only_switch",
            lookback=30,
            entry_z=Decimal("1.50"),
            exit_z=Decimal("0.20"),
            max_hold_bars=15,
        ),
    )
    assert res_sw.accounting_ok is True
    assert res_sw.trades_count > 0

    fx_a = _make_daily_series(
        "USDRUBF",
        [str(q2(Decimal("90") + (Decimal("2") if i % 14 == 5 else ZERO))) for i in range(130)],
        spread_pct=Decimal("0.002"),
    )
    fx_b = _make_daily_series(
        "CNYRUBF",
        [str(q2(Decimal("12") + (Decimal("0.3") if i % 14 == 11 else ZERO))) for i in range(130)],
        spread_pct=Decimal("0.002"),
    )
    res_fx = run_pairs_zscore_replay(
        fx_a,
        fx_b,
        PairsZScoreConfig(
            ticker_a="USDRUBF",
            ticker_b="CNYRUBF",
            mode="long_short",
            lookback=30,
            entry_z=Decimal("1.50"),
            exit_z=Decimal("0.20"),
            max_hold_bars=15,
        ),
    )
    assert res_fx.accounting_ok is True


def test_live_vol_targeter_scaling_clamping_and_live_block(tmp_path: Path) -> None:
    # Causal vol scale clamping check.
    calm_rets = [Decimal("0.001") if i % 2 == 0 else Decimal("-0.001") for i in range(60)]
    scale = compute_live_vol_scale(
        calm_rets, target_annual_vol_pct=Decimal("15.00"), max_leverage=Decimal("2.50")
    )
    assert scale == Decimal("2.5000")

    spec = get_instrument_spec("SBER")
    lots_1x = compute_one_r_lots(
        Decimal("1000000.00"),
        Decimal("0.75"),
        Decimal("300.00"),
        Decimal("290.00"),
        spec,
        vol_scale=Decimal("1.00"),
        max_vol_scale=Decimal("2.50"),
    )
    lots_2x = compute_one_r_lots(
        Decimal("1000000.00"),
        Decimal("0.75"),
        Decimal("300.00"),
        Decimal("290.00"),
        spec,
        vol_scale=Decimal("2.00"),
        max_vol_scale=Decimal("2.50"),
    )
    lots_clamped = compute_one_r_lots(
        Decimal("1000000.00"),
        Decimal("0.75"),
        Decimal("300.00"),
        Decimal("290.00"),
        spec,
        vol_scale=Decimal("5.00"),
        max_vol_scale=Decimal("2.50"),
    )
    assert lots_2x > lots_1x
    assert lots_clamped <= compute_one_r_lots(
        Decimal("1000000.00"),
        Decimal("0.75"),
        Decimal("300.00"),
        Decimal("290.00"),
        spec,
        vol_scale=Decimal("2.50"),
        max_vol_scale=Decimal("2.50"),
    )

    plan = compute_cash_overlay_plan(
        equity_rub=Decimal("1000000.00"),
        used_margin_rub=Decimal("100000.00"),
        cash_overlay_target_pct=Decimal("80.00"),
    )
    assert Decimal(plan["min_margin_buffer_rub"]) >= Decimal("200000.00")
    assert Decimal(plan["target_lqdt_rub"]) <= Decimal("800000.00")

    # Runner persistence + live AI-to-Money block on LQDT overlay & presets.
    engine = create_sqlite_engine(tmp_path / "state.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    current_mode = BrokerMode.TINVEST_SANDBOX
    runner = BotRunnerService(
        session_factory=make_session_factory(engine),
        market_store=MarketStore(tmp_path / "market"),
        broker_mode_provider=lambda: current_mode,
    )
    status = runner.update_portfolio_risk_config(
        AutopilotPortfolioRiskUpdateRequest(
            vol_target_enabled=True,
            target_annual_vol_pct=Decimal("12"),
            cash_overlay_enabled=True,
        )
    )
    assert status["portfolio_risk"]["vol_target_enabled"] is True
    assert status["portfolio_risk"]["target_annual_vol_pct"] == "12.00"
    assert status["portfolio_risk"]["cash_overlay_enabled"] is True

    eq_preset = runner.deploy_sandbox_equities_preset()
    by_id_eq = {b["bot_id"]: b["mode"] for b in eq_preset["bots"]}
    assert by_id_eq["forts_1d_carry_trend"] == "PAPER"
    assert by_id_eq["tqbr_1d_xmom"] == "SHADOW"
    assert by_id_eq["tqbr_1d_ibs_mr"] == "SHADOW"

    pairs_preset = runner.deploy_sandbox_pairs_preset()
    by_id_pairs = {b["bot_id"]: b["mode"] for b in pairs_preset["bots"]}
    # Stage 17D honest quant audit demoted SBER/SBERP to SHADOW (91.5% beta, spread < costs).
    assert by_id_pairs["pairs_sber_sberp"] == "SHADOW"
    assert by_id_pairs["pairs_sngs_sngsp"] == "SHADOW"
    assert by_id_pairs["pairs_fx_usdrubf_cnyrubf"] == "SHADOW"

    # Switch to tinvest_live: cash-overlay rebalance MUST be hard-blocked!
    current_mode = BrokerMode.TINVEST_LIVE
    with pytest.raises(BotBlockedError):
        runner.rebalance_sandbox_cash_overlay(
            equity_rub=Decimal("1000000.00"),
            used_margin_rub=Decimal("50000.00"),
        )
