"""Stage 18A blind Out-of-Universe exam for frozen Stage 17G Portable Alpha.

STRICT ANTI-OVERFITTING RULE: ZERO parameter tuning. Every strategy runs with the EXACT
frozen Stage 17G configuration:
- ``volatility_squeeze + SmartExit`` (``E2C=4.0``, ``risk=1.00%``, ``tp=5.0``, ``sl=2.0``, ``t=25``)
- ``donchian_breakout + ClusterCap`` (``E2C=4.0``, ``risk=1.00%``, ``tp=5.0``, ``sl=2.0``, ``t=25``)
- ``forts_tsmom_continuous`` (``rebalance_buffer_pct=0.35``, ``funding_preset="zero"``)

New unseen Out-of-Universe baskets (0 bps/day funding + honest roll costs):
1. ``GLOBAL_EQUITY``: SF_CONT, NA_CONT, HS_CONT, DX_CONT, N2_CONT
2. ``FX_G10``: ED_CONT, JP_CONT, GU_CONT, UC_CONT
3. ``RU_MACRO``: RB_CONT, MIX_CONT, RI_CONT, SI_CONT, CR_CONT
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, localcontext
from pathlib import Path

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    PortfolioReplayResult,
    run_portfolio_replay,
)
from src.bots.layers import ExitPolicy
from src.bots.portfolio_vol import (
    CapitalBudgetClass,
    PortfolioVolTargeter,
    RiskParityConfig,
    StrategyRiskParityAllocator,
    VolTargetConfig,
    VolTargetPortfolioResult,
    _compute_daily_t_stat,
)
from src.bots.robustness import (
    compute_deflated_sharpe_ratio,
    compute_yearly_breakdown,
    run_block_bootstrap,
)
from src.bots.strategies import (
    DonchianBreakoutStrategy,
    FortsCarryTrendStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.bots.tsmom import TsmomConfig, run_forts_tsmom_replay
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Candle, Timeframe, q2
from src.domain.universe import (
    COMMODITY_CONTINUOUS_TICKERS,
    FX_G10_CONTINUOUS_TICKERS,
    GLOBAL_EQUITY_CONTINUOUS_TICKERS,
    RU_MACRO_CONTINUOUS_TICKERS,
)
from src.market_data.continuous_futures import (
    ContinuousSeriesBundle,
    load_all_continuous_bundles,
)

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_FORTS_CORE7 = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
_MIN_TRADES = 25
_MIN_T_STAT = Decimal("1.65")


def _daily_returns_from_candles(candles: Sequence[Candle]) -> dict[str, Decimal]:
    ordered = sorted(candles, key=lambda c: c.ts)
    rets: dict[str, Decimal] = {}
    for i in range(1, len(ordered)):
        prev_c = ordered[i - 1].close
        cur_c = ordered[i].close
        if prev_c > ZERO:
            rets[ordered[i].ts.date().isoformat()] = (cur_c - prev_c) / prev_c
    return rets


def _fmt(v: Decimal | None) -> str:
    return f"{v:.2f}" if v is not None else "—"


def _sample_std(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    mean = sum(values, ZERO) / Decimal(n)
    var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
    return var.sqrt() if var > ZERO else ZERO


def _trade_t_stat(pnls: Sequence[Decimal]) -> Decimal | None:
    n = len(pnls)
    if n < 2:
        return None
    mean = sum(pnls, ZERO) / Decimal(n)
    std = _sample_std(pnls)
    if std <= ZERO:
        return None
    return q2(mean / (std / Decimal(n).sqrt()))


def _pearson(a: Mapping[str, Decimal], b: Mapping[str, Decimal]) -> Decimal | None:
    common = sorted(set(a) & set(b))
    if len(common) < 20:
        return None
    xs = [a[d] for d in common]
    ys = [b[d] for d in common]
    with localcontext() as ctx:
        ctx.prec = 34
        n_d = Decimal(len(common))
        mx = sum(xs, ZERO) / n_d
        my = sum(ys, ZERO) / n_d
        cov = sum(((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)), ZERO)
        vx = sum(((x - mx) * (x - mx) for x in xs), ZERO)
        vy = sum(((y - my) * (y - my) for y in ys), ZERO)
        if vx <= ZERO or vy <= ZERO:
            return None
        return q2(cov / (vx * vy).sqrt())


def _scale_daily_pnl_to_stress2x(
    daily_pnl: Mapping[str, Decimal],
    net_pnl: Decimal,
    stress_2x_net: Decimal,
) -> dict[str, Decimal]:
    if not daily_pnl:
        return {}
    extra_drag = q2(net_pnl - stress_2x_net)
    if extra_drag <= ZERO:
        return dict(daily_pnl)
    days = sorted(daily_pnl)
    per_day = extra_drag / Decimal(len(days))
    return {d: q2(daily_pnl[d] - per_day) for d in days}


def _curve_to_daily_pnls(initial: Decimal, curve: Sequence[Decimal]) -> list[Decimal]:
    out: list[Decimal] = []
    prev = initial
    for eq in curve:
        out.append(q2(eq - prev))
        prev = eq
    return out


def _curve_to_daily_returns(initial: Decimal, curve: Sequence[Decimal]) -> list[Decimal]:
    out: list[Decimal] = []
    prev = initial
    for eq in curve:
        out.append((eq - prev) / prev if prev > ZERO else ZERO)
        prev = eq
    return out


def _run_portfolio(
    *,
    label: str,
    base_map: Mapping[str, Mapping[str, Decimal]],
    stress_map: Mapping[str, Mapping[str, Decimal]],
    lqdt_rets: Mapping[str, Decimal],
    target_vol: Decimal = Decimal("12.00"),
    max_lev: Decimal = Decimal("3.00"),
) -> tuple[VolTargetPortfolioResult, VolTargetPortfolioResult]:
    cap_classes: dict[str, CapitalBudgetClass] = {k: "margin_futures" for k in base_map}
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=target_vol,
            lookback_days=60,
            max_leverage=max_lev,
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    rp_alloc = StrategyRiskParityAllocator(
        RiskParityConfig(
            vol_lookback=60,
            min_observations=20,
            min_weight=Decimal("0.05"),
            max_weight=Decimal("0.45"),
            vol_floor=Decimal("0.0012"),
        )
    )
    res_base = vt.combine(
        label=label,
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=base_map,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode="risk_parity",
        risk_parity_allocator=rp_alloc,
    )
    res_s2x = vt.combine(
        label=f"{label} [S2x]",
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=stress_map,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode="risk_parity",
        risk_parity_allocator=rp_alloc,
    )
    return res_base, res_s2x


def _print_portfolio_pair(
    res_base: VolTargetPortfolioResult,
    res_s2x: VolTargetPortfolioResult,
) -> None:
    acct = "OK" if (res_base.accounting_ok and res_s2x.accounting_ok) else "FAIL"
    print(
        f"  {res_base.label:42s} | Raw={res_base.cagr_pct:6.2f}% | "
        f"+LQDT={res_base.cagr_with_overlay_pct:6.2f}% | "
        f"DD={res_base.max_dd_pct:5.2f}% | Sh={_fmt(res_base.sharpe):>5} | "
        f"Cal={_fmt(res_base.calmar_with_overlay):>5} | dt={_fmt(res_base.daily_t_stat):>5} | "
        f"Ex14={res_base.excess_overlay_over_key_rate_pct:+6.2f}% | ACCT={acct}"
    )
    print(
        f"    -> S2x:                                  | Raw={res_s2x.cagr_pct:6.2f}% | "
        f"+LQDT={res_s2x.cagr_with_overlay_pct:6.2f}% | DD={res_s2x.max_dd_pct:5.2f}% | "
        f"Sh={_fmt(res_s2x.sharpe):>5} | Cal={_fmt(res_s2x.calmar_with_overlay):>5} | "
        f"dt={_fmt(res_s2x.daily_t_stat):>5} | "
        f"Ex14={res_s2x.excess_overlay_over_key_rate_pct:+6.2f}%"
    )


def _verdict(n: int, net: Decimal, s2x: Decimal, dt: Decimal | None, tt: Decimal | None) -> str:
    dt_v = dt if dt is not None else ZERO
    tt_v = tt if tt is not None else ZERO
    if (
        n >= _MIN_TRADES
        and net > ZERO
        and s2x > ZERO
        and dt_v >= _MIN_T_STAT
        and tt_v >= _MIN_T_STAT
    ):
        return "PROMOTED_SHADOW"
    if net > ZERO and s2x > ZERO and (dt_v >= Decimal("1.00") or tt_v >= Decimal("1.00")):
        return "CANDIDATE_WATCH"
    if net > ZERO and s2x > ZERO:
        return "POSITIVE_WEAK"
    return "REJECT"


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 134)
    print(
        "STAGE 18A BLIND OUT-OF-UNIVERSE EXAM — FROZEN STAGE 17G PARAMETERS "
        "(ZERO TUNING, STRICT DECIMAL, 80% LQDT, CBR=14.00%)"
    )
    print("=" * 134)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)

    forts_core7_cs = {t: store.get_candles(t, Timeframe.D1, limit=2500) for t in _FORTS_CORE7}
    forts_core7_cs = {t: cs for t, cs in forts_core7_cs.items() if len(cs) >= 120}
    forts_ctxs = {t: build_bar_contexts(cs) for t, cs in forts_core7_cs.items()}

    all_bundles: dict[str, ContinuousSeriesBundle] = load_all_continuous_bundles(market_dir)
    print(f"Loaded continuous bundles: {len(all_bundles)} -> {sorted(all_bundles.keys())}")

    def _subset_bundles(tickers: Sequence[str]) -> dict[str, ContinuousSeriesBundle]:
        return {
            t: all_bundles[t]
            for t in tickers
            if t in all_bundles and len(all_bundles[t].bars) >= 500
        }

    comm_b = _subset_bundles(COMMODITY_CONTINUOUS_TICKERS)
    glob_eq_b = _subset_bundles(GLOBAL_EQUITY_CONTINUOUS_TICKERS)
    fx_g10_b = _subset_bundles(FX_G10_CONTINUOUS_TICKERS)
    ru_mac_b = _subset_bundles(RU_MACRO_CONTINUOUS_TICKERS)

    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )

    # ---- Frozen 4-Leg Portable Alpha baseline (Stage 17G, untouched) ----
    def _run_core(strat: object, e2c: Decimal | None) -> PortfolioReplayResult:
        cfg = PortfolioReplayConfig(
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            commission_pct=Decimal("0.01"),
            base_slippage_pct=Decimal("0.02"),
            allow_overnight=True,
            allow_short=True,
            execution_mode="market_next_open",
            funding_preset="per_instrument_asymmetric",
            max_concurrent_positions=5,
            max_portfolio_risk_pct=Decimal("5.00"),
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=e2c,
            expected_holding_days=8,
        )
        return run_portfolio_replay(forts_ctxs, strat, cfg, gate_config=gate)  # type: ignore[arg-type]

    def _run_cont(
        bundles: dict[str, ContinuousSeriesBundle],
        strat: object,
        e2c: Decimal | None,
    ) -> PortfolioReplayResult:
        ctxs = {k: build_bar_contexts(b.to_adjusted_candles()) for k, b in bundles.items()}
        cfg = PortfolioReplayConfig(
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("5.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            commission_pct=Decimal("0.01"),
            base_slippage_pct=Decimal("0.02"),
            allow_overnight=True,
            allow_short=True,
            execution_mode="market_next_open",
            funding_preset="zero",
            max_concurrent_positions=6,
            max_portfolio_risk_pct=Decimal("6.00"),
            max_cluster_risk_pct=Decimal("2.50"),
            exit_policy=smart_exit,
            min_atr_to_cost_ratio=e2c,
            expected_holding_days=8,
        )
        return run_portfolio_replay(ctxs, strat, cfg, gate_config=gate, continuous_bundles=bundles)  # type: ignore[arg-type]

    pa_core_vs = _run_core(VolatilitySqueezeStrategy(), Decimal("4.0"))
    pa_core_ct = _run_core(FortsCarryTrendStrategy(), None)
    pa_comm_vs = _run_cont(comm_b, VolatilitySqueezeStrategy(), Decimal("4.0"))
    pa_comm_do = _run_cont(comm_b, DonchianBreakoutStrategy(), Decimal("4.0"))

    base_4l: dict[str, Mapping[str, Decimal]] = {
        "core_vol_squeeze": pa_core_vs.daily_pnl,
        "core_carry_trend": pa_core_ct.daily_pnl,
        "comm_vol_squeeze": pa_comm_vs.daily_pnl,
        "comm_donchian": pa_comm_do.daily_pnl,
    }
    s2x_4l: dict[str, Mapping[str, Decimal]] = {
        "core_vol_squeeze": _scale_daily_pnl_to_stress2x(
            pa_core_vs.daily_pnl, pa_core_vs.net_pnl_rub, pa_core_vs.stress_2x_net_pnl_rub
        ),
        "core_carry_trend": _scale_daily_pnl_to_stress2x(
            pa_core_ct.daily_pnl, pa_core_ct.net_pnl_rub, pa_core_ct.stress_2x_net_pnl_rub
        ),
        "comm_vol_squeeze": _scale_daily_pnl_to_stress2x(
            pa_comm_vs.daily_pnl, pa_comm_vs.net_pnl_rub, pa_comm_vs.stress_2x_net_pnl_rub
        ),
        "comm_donchian": _scale_daily_pnl_to_stress2x(
            pa_comm_do.daily_pnl, pa_comm_do.net_pnl_rub, pa_comm_do.stress_2x_net_pnl_rub
        ),
    }

    pa4_base, pa4_s2x = _run_portfolio(
        label="Frozen 4L Portable Alpha (RP VT12% L3.0)",
        base_map=base_4l,
        stress_map=s2x_4l,
        lqdt_rets=lqdt_rets,
    )
    pa4_pnls = _curve_to_daily_pnls(_INITIAL_CAP, pa4_base.equity_curve_rub)
    pa4_daily_map = dict(zip(pa4_base.equity_curve_dates, pa4_pnls, strict=True))

    # ---- EXPERIMENT 1: Blind Out-of-Universe Solo Tests ----
    print("\n### EXPERIMENT 1: Blind Out-of-Universe Solo Results (Frozen Params, Zero Tuning)")
    print(
        f"  {'BASKET / STRATEGY':32s} | {'N':>4} | {'Net RUB':>10} | {'Roll RUB':>8} | "
        f"{'S2x RUB':>10} | {'DD%':>6} | {'dt':>5} | {'tt':>5} | {'r(PA4)':>6} | "
        f"{'ACCT':>4} | VERDICT"
    )
    print("  " + "-" * 126)

    baskets = [
        ("GLOBAL_EQUITY", glob_eq_b),
        ("FX_G10", fx_g10_b),
        ("RU_MACRO", ru_mac_b),
    ]
    passing_legs_base: dict[str, Mapping[str, Decimal]] = {}
    passing_legs_s2x: dict[str, Mapping[str, Decimal]] = {}

    for b_name, b_dict in baskets:
        if not b_dict:
            print(f"  {b_name:32s} | NO DATA")
            continue
        # 1) volatility_squeeze + SmartExit (E2C=4.0)
        # 2) donchian_breakout + ClusterCap (E2C=4.0)
        for s_label, strat_obj in (
            ("vol_squeeze_e2c4", VolatilitySqueezeStrategy()),
            ("donchian_e2c4", DonchianBreakoutStrategy()),
        ):
            res = _run_cont(b_dict, strat_obj, Decimal("4.0"))
            dt = _compute_daily_t_stat(list(res.daily_pnl.values()))
            tt = _trade_t_stat([t.pnl_rub for t in res.trades])
            acct_ok = res.final_equity_rub == q2(_INITIAL_CAP + res.net_pnl_rub)
            corr = _pearson(res.daily_pnl, pa4_daily_map)
            v = _verdict(res.trades_count, res.net_pnl_rub, res.stress_2x_net_pnl_rub, dt, tt)
            key = f"{b_name.lower()}_{s_label}"
            print(
                f"  {key:32s} | {res.trades_count:4d} | {res.net_pnl_rub:10.0f} | "
                f"{res.roll_costs_rub:8.0f} | {res.stress_2x_net_pnl_rub:10.0f} | "
                f"{res.max_dd_pct:5.2f}% | {_fmt(dt):>5} | {_fmt(tt):>5} | "
                f"{_fmt(corr):>6} | {'OK' if acct_ok else 'FAIL':>4} | {v}"
            )
            if res.stress_2x_net_pnl_rub > ZERO:
                passing_legs_base[key] = res.daily_pnl
                passing_legs_s2x[key] = _scale_daily_pnl_to_stress2x(
                    res.daily_pnl, res.net_pnl_rub, res.stress_2x_net_pnl_rub
                )

        # 3) forts_tsmom_continuous (buf=35%, funding=zero)
        tsmom_cs = {k: b.to_adjusted_candles() for k, b in b_dict.items()}
        ts_cfg = TsmomConfig(
            initial_capital_rub=_INITIAL_CAP,
            rebalance_buffer_pct=Decimal("0.35"),
            funding_preset="zero",
        )
        ts_res = run_forts_tsmom_replay(tsmom_cs, config=ts_cfg, continuous_bundles=b_dict)
        dt_ts = ts_res.daily_t_stat
        tt_ts = _trade_t_stat([t.net_pnl_rub for t in ts_res.trades]) if ts_res.trades else None
        acct_ts = ts_res.final_equity_rub == q2(_INITIAL_CAP + ts_res.net_pnl_rub)
        corr_ts = _pearson(ts_res.daily_pnl, pa4_daily_map)
        v_ts = _verdict(
            ts_res.trades_count, ts_res.net_pnl_rub, ts_res.stress_2x_net_pnl_rub, dt_ts, tt_ts
        )
        key_ts = f"{b_name.lower()}_tsmom_b35"
        print(
            f"  {key_ts:32s} | {ts_res.trades_count:4d} | {ts_res.net_pnl_rub:10.0f} | "
            f"{ts_res.roll_costs_rub:8.0f} | {ts_res.stress_2x_net_pnl_rub:10.0f} | "
            f"{ts_res.max_dd_pct:5.2f}% | {_fmt(dt_ts):>5} | {_fmt(tt_ts):>5} | "
            f"{_fmt(corr_ts):>6} | {'OK' if acct_ts else 'FAIL':>4} | {v_ts}"
        )
        if ts_res.stress_2x_net_pnl_rub > ZERO:
            passing_legs_base[key_ts] = ts_res.daily_pnl
            passing_legs_s2x[key_ts] = _scale_daily_pnl_to_stress2x(
                ts_res.daily_pnl, ts_res.net_pnl_rub, ts_res.stress_2x_net_pnl_rub
            )

    # ---- EXPERIMENT 2: Frozen 4L vs Expanded Global Portable Alpha ----
    print("\n### EXPERIMENT 2: Frozen 4L Portable Alpha vs Expanded Global Portable Alpha")
    _print_portfolio_pair(pa4_base, pa4_s2x)

    target_base, target_s2x = pa4_base, pa4_s2x
    if passing_legs_base:
        glob_base_map = {**base_4l, **passing_legs_base}
        glob_s2x_map = {**s2x_4l, **passing_legs_s2x}
        g_base, g_s2x = _run_portfolio(
            label=f"Global Portable Alpha ({len(glob_base_map)}L RP VT12% L3.0)",
            base_map=glob_base_map,
            stress_map=glob_s2x_map,
            lqdt_rets=lqdt_rets,
        )
        _print_portfolio_pair(g_base, g_s2x)
        target_base, target_s2x = g_base, g_s2x
    else:
        print("  No new Out-of-Universe legs cleared Stress 2x > 0 — keeping Frozen 4L only.")

    # Yearly breakdown + DSR + Block-Bootstrap for BOTH Frozen 4L and Global (if created)
    def _audit_portfolio(
        name: str,
        b_res: VolTargetPortfolioResult,
        s_res: VolTargetPortfolioResult,
        n_trials: int,
    ) -> None:
        dates = b_res.equity_curve_dates
        raw_r = _curve_to_daily_returns(_INITIAL_CAP, b_res.equity_curve_rub)
        s2x_r = _curve_to_daily_returns(_INITIAL_CAP, s_res.equity_curve_rub)
        ov_r = [lqdt_rets.get(d, ZERO) for d in dates]
        raw_p = _curve_to_daily_pnls(_INITIAL_CAP, b_res.equity_curve_rub)
        s2x_p = _curve_to_daily_pnls(_INITIAL_CAP, s_res.equity_curve_rub)
        yearly = compute_yearly_breakdown(
            dates,
            raw_p,
            initial_capital_rub=_INITIAL_CAP,
            overlay_daily_returns=lqdt_rets,
            overlay_share=Decimal("0.80"),
            stress2x_daily_pnls=s2x_p,
        )
        print(f"\n  --- Audit: {name} ---")
        for y in yearly.years:
            print(
                f"    {y.year} ({y.trading_days:3d}d): Raw={y.raw_return_pct:+6.2f}% | "
                f"+LQDT={y.overlay_return_pct:+6.2f}% | "
                f"S2x={_fmt(y.stress2x_raw_return_pct):>6}% | "
                f"DD={y.max_dd_pct:5.2f}% | Sh={_fmt(y.sharpe):>5} | "
                f"Share={_fmt(y.share_of_total_profit_pct):>5}%"
            )
        print(
            f"    Positive years: {yearly.positive_years_count}/{yearly.total_years} | "
            f"Max share: {_fmt(yearly.max_year_share_pct)}% | "
            f"Concentration risk (>60%): {yearly.concentration_risk}"
        )
        dsr = compute_deflated_sharpe_ratio(raw_r, n_trials=n_trials)
        print(
            f"    DSR (n_trials={n_trials}): SR_ann={dsr.annualized_sharpe:.2f} vs "
            f"SR*_ann={dsr.expected_max_annual_sharpe:.2f} | "
            f"P(DSR)={dsr.dsr_prob * Decimal('100'):.2f}% | Verdict={dsr.verdict}"
        )
        bs = run_block_bootstrap(
            raw_r,
            overlay_daily_returns=ov_r,
            stress2x_daily_returns=s2x_r,
            overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
            n_simulations=1000,
            block_size=10,
            seed=42,
        )
        print(
            f"    Bootstrap (1000x b10): P(Raw>0)={bs.prob_raw_cagr_pos_pct:.2f}% | "
            f"P(+LQDT>14%)={bs.prob_overlay_gt_cbr_pct:.2f}% | "
            f"P(S2x>0)={_fmt(bs.prob_stress2x_pos_pct)}% | "
            f"p95 MaxDD={bs.p95_max_dd_pct:.2f}%"
        )

    _audit_portfolio("Frozen 4L Portable Alpha", pa4_base, pa4_s2x, 60)
    if target_base is not pa4_base:
        _audit_portfolio(target_base.label, target_base, target_s2x, 69)

    print("\n" + "=" * 134)


if __name__ == "__main__":
    main()
