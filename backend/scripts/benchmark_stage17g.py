"""Stage 17G honest benchmark: Clean 4-leg Portable Alpha & Anti-Overfitting Audit.

Experiments:
1. Fine Edge-to-Cost (``e2c = OFF / 3.0 / 4.0``) ablation on the 4 heavyweights
   (NO ``comm_tsmom_cont`` anchor): ``core_vol_squeeze``, ``core_carry_trend``,
   ``comm_vol_squeeze [8B]``, and ``comm_donchian [8B]``.
2. Clean 4-leg ``Portable Alpha`` battle: ``Equal`` vs ``Causal Risk Parity``,
   ``VT = 10% / 12%``, ``max_lev = 2.50 / 3.00`` (Base & ``Stress 2x``, ``80% LQDT``).
3. Full Anti-Overfitting Audit on the best 4-leg portfolio:
   - Calendar-year breakdown (``2022-2026``)
   - Deflated Sharpe Ratio (``n_trials = 60`` and ``100``)
   - Block-Bootstrap Monte Carlo (``1 000`` sims, block ``10``, ``seed=42``)
   - Parameter Plateau Check (``±20%``: ``e2c``, ``VT``, ``vol_lookback``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    PortfolioReplayResult,
    run_portfolio_replay,
)
from src.bots.layers import ExitPolicy
from src.bots.portfolio_vol import (
    AllocationMode,
    CapitalBudgetClass,
    PortfolioVolTargeter,
    RiskParityConfig,
    StrategyRiskParityAllocator,
    VolTargetConfig,
    VolTargetPortfolioResult,
    _compute_daily_t_stat,
)
from src.bots.robustness import (
    PlateauPoint,
    compute_deflated_sharpe_ratio,
    compute_yearly_breakdown,
    evaluate_parameter_plateau,
    run_block_bootstrap,
)
from src.bots.strategies import (
    DonchianBreakoutStrategy,
    FortsCarryTrendStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Candle, Timeframe, q2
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


def _verdict(
    *,
    trades_count: int,
    net_pnl: Decimal,
    stress_2x: Decimal,
    daily_t: Decimal | None,
    trade_t: Decimal | None,
) -> str:
    dt = daily_t if daily_t is not None else ZERO
    tt = trade_t if trade_t is not None else ZERO
    if (
        trades_count >= _MIN_TRADES
        and net_pnl > ZERO
        and stress_2x > ZERO
        and dt >= _MIN_T_STAT
        and tt >= _MIN_T_STAT
    ):
        return "PROMOTED_SHADOW"
    if net_pnl > ZERO and stress_2x > ZERO and (dt >= Decimal("1.00") or tt >= Decimal("1.00")):
        return "CANDIDATE_WATCH"
    return "REJECT"


def _portfolio_stats(
    res: PortfolioReplayResult,
) -> tuple[Decimal | None, Decimal | None, bool, str]:
    dt = _compute_daily_t_stat(list(res.daily_pnl.values()))
    tt = _trade_t_stat([t.pnl_rub for t in res.trades])
    acct_ok = (
        res.final_equity_rub == q2(_INITIAL_CAP + res.net_pnl_rub)
        and q2(res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub)
        == res.net_pnl_rub
    )
    v = _verdict(
        trades_count=res.trades_count,
        net_pnl=res.net_pnl_rub,
        stress_2x=res.stress_2x_net_pnl_rub,
        daily_t=dt,
        trade_t=tt,
    )
    return dt, tt, acct_ok, v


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
    target_vol: Decimal,
    max_lev: Decimal,
    allocation_mode: AllocationMode,
    vol_lookback: int = 60,
) -> tuple[VolTargetPortfolioResult, VolTargetPortfolioResult]:
    cap_classes: dict[str, CapitalBudgetClass] = {k: "margin_futures" for k in base_map}
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=target_vol,
            lookback_days=vol_lookback,
            max_leverage=max_lev,
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    rp_alloc = StrategyRiskParityAllocator(
        RiskParityConfig(
            vol_lookback=vol_lookback,
            min_observations=min(20, vol_lookback),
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
        allocation_mode=allocation_mode,
        risk_parity_allocator=rp_alloc,
    )
    res_s2x = vt.combine(
        label=f"{label} [S2x]",
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=stress_map,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode=allocation_mode,
        risk_parity_allocator=rp_alloc,
    )
    return res_base, res_s2x


def _print_portfolio_pair(
    res_base: VolTargetPortfolioResult,
    res_s2x: VolTargetPortfolioResult,
) -> None:
    acct = "OK" if (res_base.accounting_ok and res_s2x.accounting_ok) else "FAIL"
    print(
        f"  {res_base.label:40s} | Raw={res_base.cagr_pct:6.2f}% | "
        f"+LQDT={res_base.cagr_with_overlay_pct:6.2f}% | "
        f"DD={res_base.max_dd_pct:5.2f}% | Sh={_fmt(res_base.sharpe):>5} | "
        f"Cal={_fmt(res_base.calmar_with_overlay):>5} | dt={_fmt(res_base.daily_t_stat):>5} | "
        f"Ex14={res_base.excess_overlay_over_key_rate_pct:+6.2f}% | ACCT={acct}"
    )
    print(
        f"    -> S2x:                                | Raw={res_s2x.cagr_pct:6.2f}% | "
        f"+LQDT={res_s2x.cagr_with_overlay_pct:6.2f}% | DD={res_s2x.max_dd_pct:5.2f}% | "
        f"Sh={_fmt(res_s2x.sharpe):>5} | Cal={_fmt(res_s2x.calmar_with_overlay):>5} | "
        f"dt={_fmt(res_s2x.daily_t_stat):>5} | "
        f"Ex14={res_s2x.excess_overlay_over_key_rate_pct:+6.2f}%"
    )


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 130)
    print(
        "STAGE 17G BENCHMARK: CLEAN 4-LEG STRESS-HARDENED PORTABLE ALPHA & "
        "ANTI-OVERFITTING AUDIT (DSR / YEARLY / MONTE CARLO / PLATEAU)"
    )
    print("=" * 130)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)

    forts_core7_cs = {t: store.get_candles(t, Timeframe.D1, limit=2500) for t in _FORTS_CORE7}
    forts_core7_cs = {t: cs for t, cs in forts_core7_cs.items() if len(cs) >= 120}
    forts_ctxs = {t: build_bar_contexts(cs) for t, cs in forts_core7_cs.items()}

    all_bundles: dict[str, ContinuousSeriesBundle] = load_all_continuous_bundles(market_dir)
    b8_bundles = {k: v for k, v in all_bundles.items() if len(v.bars) >= 500}
    b8_candles = {k: b.to_adjusted_candles() for k, b in b8_bundles.items()}
    b8_ctxs = {k: build_bar_contexts(cs) for k, cs in b8_candles.items()}

    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )

    def _run_core_leg(strat: object, e2c: Decimal | None) -> PortfolioReplayResult:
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

    def _run_comm_leg(strat: object, e2c: Decimal | None) -> PortfolioReplayResult:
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
        return run_portfolio_replay(
            b8_ctxs,
            strat,  # type: ignore[arg-type]
            cfg,
            gate_config=gate,
            continuous_bundles=b8_bundles,
        )

    # -------------------------------- Experiment 1: Fine E2C check on 4 heavyweights
    print(
        "\n### EXPERIMENT 1: Fine Edge-to-Cost Ablation (OFF / 3.0 / 4.0) "
        "on 4 Heavyweights (NO comm_tsmom_cont)"
    )
    leg_runs: dict[tuple[str, str], PortfolioReplayResult] = {}
    leg_defs = [
        ("core_vol_squeeze", "core", VolatilitySqueezeStrategy),
        ("core_carry_trend", "core", FortsCarryTrendStrategy),
        ("comm_vol_squeeze", "comm", VolatilitySqueezeStrategy),
        ("comm_donchian", "comm", DonchianBreakoutStrategy),
    ]
    for leg_name, domain, strat_cls in leg_defs:
        for ratio in (None, Decimal("3.0"), Decimal("4.0")):
            r_tag = "OFF" if ratio is None else f"{ratio:.1f}"
            res = (
                _run_core_leg(strat_cls(), ratio)
                if domain == "core"
                else _run_comm_leg(strat_cls(), ratio)
            )
            dt, tt, ok, v = _portfolio_stats(res)
            leg_runs[(leg_name, r_tag)] = res
            print(
                f"  {leg_name:20s} e2c={r_tag:3s} | N={res.trades_count:3d} "
                f"(flt={res.blocked_by_edge_to_cost:3d}) | Net={res.net_pnl_rub:9.0f} | "
                f"S2x={res.stress_2x_net_pnl_rub:9.0f} | DD={res.max_dd_pct:5.2f}% | "
                f"dt={_fmt(dt):>5} | tt={_fmt(tt):>5} | ACCT={'OK' if ok else 'FAIL'} | {v}"
            )

    def _build_4leg_maps(
        e2c_tag: str,
    ) -> tuple[dict[str, Mapping[str, Decimal]], dict[str, Mapping[str, Decimal]]]:
        base_m: dict[str, Mapping[str, Decimal]] = {}
        s2x_m: dict[str, Mapping[str, Decimal]] = {}
        for leg_name, _, _ in leg_defs:
            r = leg_runs[(leg_name, e2c_tag)]
            base_m[leg_name] = r.daily_pnl
            s2x_m[leg_name] = _scale_daily_pnl_to_stress2x(
                r.daily_pnl, r.net_pnl_rub, r.stress_2x_net_pnl_rub
            )
        return base_m, s2x_m

    # Also build exact E2C=4.0 vs 3.2 vs 4.8 maps for Plateau Check
    e2c_plateau_maps: dict[
        str, tuple[dict[str, Mapping[str, Decimal]], dict[str, Mapping[str, Decimal]]]
    ] = {}
    for p_ratio in (Decimal("3.2"), Decimal("4.0"), Decimal("4.8")):
        p_tag = f"{p_ratio:.1f}"
        bm: dict[str, Mapping[str, Decimal]] = {}
        sm: dict[str, Mapping[str, Decimal]] = {}
        for leg_name, domain, strat_cls in leg_defs:
            res = (
                leg_runs[(leg_name, p_tag)]
                if (leg_name, p_tag) in leg_runs
                else (
                    _run_core_leg(strat_cls(), p_ratio)
                    if domain == "core"
                    else _run_comm_leg(strat_cls(), p_ratio)
                )
            )
            bm[leg_name] = res.daily_pnl
            sm[leg_name] = _scale_daily_pnl_to_stress2x(
                res.daily_pnl, res.net_pnl_rub, res.stress_2x_net_pnl_rub
            )
        e2c_plateau_maps[p_tag] = (bm, sm)

    # -------------------------------- Experiment 2: Clean 4-leg Portable Alpha
    print(
        "\n### EXPERIMENT 2: Clean 4-Leg Portable Alpha — Equal vs Causal Risk Parity "
        "(100% margin_futures -> 80% LQDT, CBR=14.00%)"
    )
    # Use clean E2C=OFF (no cherry-picked threshold) and E2C=4.0 comparison
    base_off, s2x_off = _build_4leg_maps("OFF")
    base_40, s2x_40 = e2c_plateau_maps["4.0"]

    candidates: list[
        tuple[
            str,
            VolTargetPortfolioResult,
            VolTargetPortfolioResult,
            AllocationMode,
            Decimal,
            Decimal,
            str,
        ]
    ] = []
    for e2c_label, bm, sm in (("E2C=OFF", base_off, s2x_off), ("E2C=4.0", base_40, s2x_40)):
        print(f"\n  --- Signal Set: {e2c_label} ---")
        for vt_pct in (Decimal("10.00"), Decimal("12.00")):
            for max_lev in (Decimal("2.50"), Decimal("3.00")):
                for mode in ("equal", "risk_parity"):
                    alloc_mode: AllocationMode = mode  # type: ignore[assignment]
                    m_tag = "EQ" if mode == "equal" else "RP"
                    lbl = f"4L {e2c_label} {m_tag} VT{vt_pct:.0f}% L{max_lev:.1f}"
                    rb, rs = _run_portfolio(
                        label=lbl,
                        base_map=bm,
                        stress_map=sm,
                        lqdt_rets=lqdt_rets,
                        target_vol=vt_pct,
                        max_lev=max_lev,
                        allocation_mode=alloc_mode,
                    )
                    _print_portfolio_pair(rb, rs)
                    candidates.append((lbl, rb, rs, alloc_mode, vt_pct, max_lev, e2c_label))

    # Pick best 4-leg portfolio by Stress 2x Sharpe / Calmar (requiring positive S2x Raw)
    best_lbl, best_base, best_s2x, best_mode, best_vt, best_lev, best_e2c = max(
        candidates,
        key=lambda item: (
            1 if item[2].cagr_pct > ZERO else 0,
            item[2].daily_t_stat or ZERO,
            item[2].cagr_with_overlay_pct,
        ),
    )

    print(f"\n  >>> BEST 4-LEG PORTFOLIO: {best_lbl} <<<")
    print("  Average leg weights (4-leg):")
    for sid, w in best_base.avg_strategy_weights.items():
        print(f"    {sid:22s}: {w * Decimal('100'):5.2f}%")

    # Also show RP weights for the exact same VT/lev/e2c if best was Equal (or vice versa)
    alt_mode: AllocationMode = "risk_parity" if best_mode == "equal" else "equal"
    best_bm, best_sm = (base_off, s2x_off) if best_e2c == "E2C=OFF" else (base_40, s2x_40)
    alt_base, _alt_s2x = _run_portfolio(
        label=f"Alt {alt_mode}",
        base_map=best_bm,
        stress_map=best_sm,
        lqdt_rets=lqdt_rets,
        target_vol=best_vt,
        max_lev=best_lev,
        allocation_mode=alt_mode,
    )
    if best_mode == "equal":
        print("  (For reference) Causal Risk Parity average weights:")
        for sid, w in alt_base.avg_strategy_weights.items():
            print(f"    {sid:22s}: {w * Decimal('100'):5.2f}%")

    # -------------------------------- Experiment 3: Anti-Overfitting Audit
    print("\n" + "=" * 130)
    print(f"### EXPERIMENT 3: FULL ANTI-OVERFITTING AUDIT — {best_lbl}")
    print("=" * 130)

    dates = best_base.equity_curve_dates
    raw_daily_pnls = _curve_to_daily_pnls(_INITIAL_CAP, best_base.equity_curve_rub)
    s2x_daily_pnls = _curve_to_daily_pnls(_INITIAL_CAP, best_s2x.equity_curve_rub)
    raw_daily_rets = _curve_to_daily_returns(_INITIAL_CAP, best_base.equity_curve_rub)
    s2x_daily_rets = _curve_to_daily_returns(_INITIAL_CAP, best_s2x.equity_curve_rub)
    aligned_ov_rets = [lqdt_rets.get(d, ZERO) for d in dates]

    # 3A. Yearly Breakdown
    yr_report = compute_yearly_breakdown(
        dates,
        raw_daily_pnls,
        initial_capital_rub=_INITIAL_CAP,
        overlay_daily_returns=lqdt_rets,
        overlay_share=Decimal("0.80"),
        stress2x_daily_pnls=s2x_daily_pnls,
    )
    print("\n  3A. Calendar-Year Breakdown (Base & Stress 2x):")
    print(
        f"  {'Year':>4s} | {'Days':>4s} | {'Raw %':>8s} | {'+80% LQDT':>9s} | "
        f"{'S2x Raw %':>9s} | {'Max DD %':>8s} | {'Sharpe':>6s} | {'Profit Share':>12s}"
    )
    for y in yr_report.years:
        print(
            f"  {y.year:4d} | {y.trading_days:4d} | {y.raw_return_pct:+7.2f}% | "
            f"{y.overlay_return_pct:+8.2f}% | {_fmt(y.stress2x_raw_return_pct):>8s}% | "
            f"{y.max_dd_pct:7.2f}% | {_fmt(y.sharpe):>6s} | "
            f"{_fmt(y.share_of_total_profit_pct):>11s}%"
        )
    print(
        f"  Positive years: {yr_report.positive_years_count}/{yr_report.total_years} | "
        f"Max year share: {_fmt(yr_report.max_year_share_pct)}% | "
        f"Concentration risk (>60%): {'YES' if yr_report.concentration_risk else 'NO'}"
    )

    # 3B. Deflated Sharpe Ratio (n_trials = 60 and 100)
    print("\n  3B. Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014):")
    for trials in (60, 100):
        dsr = compute_deflated_sharpe_ratio(raw_daily_rets, n_trials=trials)
        print(
            f"  n_trials={dsr.n_trials:3d} | T={dsr.observations:4d} | "
            f"SR_ann={dsr.annualized_sharpe:5.2f} | "
            f"SR*_ann={dsr.expected_max_annual_sharpe:5.2f} | "
            f"skew={dsr.skewness:+5.2f} | kurt={dsr.kurtosis:5.2f} | "
            f"z={dsr.z_stat:+5.2f} | DSR={dsr.dsr_prob * Decimal('100'):5.2f}% | {dsr.verdict}"
        )

    # 3C. Block-Bootstrap Monte Carlo (1 000 sims, block=10, seed=42)
    mc = run_block_bootstrap(
        raw_daily_rets,
        overlay_daily_returns=aligned_ov_rets,
        stress2x_daily_returns=s2x_daily_rets,
        overlay_share=Decimal("0.80"),
        cbr_key_rate_pct=_CBR_RATE,
        n_simulations=1000,
        block_size=10,
        seed=42,
    )
    print("\n  3C. Circular Block-Bootstrap Monte Carlo (N=1000, block=10d, seed=42):")
    print(f"    P(Raw CAGR > 0%)            = {mc.prob_raw_cagr_pos_pct:6.2f}%")
    print(f"    P(Base + 80% LQDT > 14.0%)  = {mc.prob_overlay_gt_cbr_pct:6.2f}%")
    print(f"    P(Stress 2x Raw CAGR > 0%)  = {_fmt(mc.prob_stress2x_pos_pct):>6s}%")
    print(
        f"    Median Raw CAGR             = {mc.median_raw_cagr_pct:+6.2f}% "
        f"(p05 = {mc.p05_raw_cagr_pct:+6.2f}%)"
    )
    print(f"    Median +80% LQDT CAGR       = {mc.median_overlay_cagr_pct:+6.2f}%")
    print(f"    Median Stress 2x Raw CAGR   = {_fmt(mc.median_stress2x_cagr_pct):>6s}%")
    print(
        f"    Max DD: median={mc.median_max_dd_pct:5.2f}% | "
        f"p95={mc.p95_max_dd_pct:5.2f}% | worst={mc.worst_max_dd_pct:5.2f}%"
    )

    # 3D. Parameter Plateau Check (±20%)
    plateau_points: list[PlateauPoint] = []
    # 1) e2c: 3.2 / 4.0 / 4.8
    for p_tag in ("3.2", "4.0", "4.8"):
        bm_p, sm_p = e2c_plateau_maps[p_tag]
        rb_p, rs_p = _run_portfolio(
            label=f"e2c={p_tag}",
            base_map=bm_p,
            stress_map=sm_p,
            lqdt_rets=lqdt_rets,
            target_vol=best_vt,
            max_lev=best_lev,
            allocation_mode=best_mode,
        )
        plateau_points.append(
            PlateauPoint(
                label=f"e2c={p_tag}",
                param_name="min_atr_to_cost_ratio",
                param_value=p_tag,
                sharpe=rb_p.sharpe,
                daily_t_stat=rb_p.daily_t_stat,
                raw_cagr_pct=rb_p.cagr_pct,
                overlay_cagr_pct=rb_p.cagr_with_overlay_pct,
                stress2x_raw_cagr_pct=rs_p.cagr_pct,
                max_dd_pct=rb_p.max_dd_pct,
            )
        )
    # 2) VT: 8% / 10% / 12%
    for vt_p in (Decimal("8.00"), Decimal("10.00"), Decimal("12.00")):
        rb_p, rs_p = _run_portfolio(
            label=f"VT={vt_p:.0f}%",
            base_map=best_bm,
            stress_map=best_sm,
            lqdt_rets=lqdt_rets,
            target_vol=vt_p,
            max_lev=best_lev,
            allocation_mode=best_mode,
        )
        plateau_points.append(
            PlateauPoint(
                label=f"VT={vt_p:.0f}%",
                param_name="target_annual_vol_pct",
                param_value=f"{vt_p:.0f}",
                sharpe=rb_p.sharpe,
                daily_t_stat=rb_p.daily_t_stat,
                raw_cagr_pct=rb_p.cagr_pct,
                overlay_cagr_pct=rb_p.cagr_with_overlay_pct,
                stress2x_raw_cagr_pct=rs_p.cagr_pct,
                max_dd_pct=rb_p.max_dd_pct,
            )
        )
    # 3) vol_lookback: 48 / 60 / 72
    for lb_p in (48, 60, 72):
        rb_p, rs_p = _run_portfolio(
            label=f"lb={lb_p}",
            base_map=best_bm,
            stress_map=best_sm,
            lqdt_rets=lqdt_rets,
            target_vol=best_vt,
            max_lev=best_lev,
            allocation_mode=best_mode,
            vol_lookback=lb_p,
        )
        plateau_points.append(
            PlateauPoint(
                label=f"lb={lb_p}",
                param_name="vol_lookback",
                param_value=str(lb_p),
                sharpe=rb_p.sharpe,
                daily_t_stat=rb_p.daily_t_stat,
                raw_cagr_pct=rb_p.cagr_pct,
                overlay_cagr_pct=rb_p.cagr_with_overlay_pct,
                stress2x_raw_cagr_pct=rs_p.cagr_pct,
                max_dd_pct=rb_p.max_dd_pct,
            )
        )

    plateau = evaluate_parameter_plateau(plateau_points)
    print("\n  3D. Parameter Plateau Check (±20%):")
    print(
        f"  {'Neighbor':12s} | {'Raw %':>7s} | {'+LQDT %':>7s} | "
        f"{'S2x Raw %':>9s} | {'DD %':>6s} | {'Sharpe':>6s} | {'dt':>5s}"
    )
    for pt in plateau.points:
        print(
            f"  {pt.label:12s} | {pt.raw_cagr_pct:+6.2f}% | {pt.overlay_cagr_pct:+6.2f}% | "
            f"{pt.stress2x_raw_cagr_pct:+8.2f}% | {pt.max_dd_pct:5.2f}% | "
            f"{_fmt(pt.sharpe):>6s} | {_fmt(pt.daily_t_stat):>5s}"
        )
    print(
        f"  Summary: S2x>0 = {plateau.profitable_stress2x_count}/{plateau.total_points} | "
        f"Sharpe=[{_fmt(plateau.min_sharpe)}, {_fmt(plateau.max_sharpe)}] "
        f"(spread={_fmt(plateau.sharpe_spread)}) | "
        f"dt=[{_fmt(plateau.min_daily_t)}, {_fmt(plateau.max_daily_t)}] | "
        f"S2x Raw=[{plateau.min_stress2x_cagr_pct:+.2f}%, {plateau.max_stress2x_cagr_pct:+.2f}%] | "
        f"{plateau.plateau_verdict}"
    )
    print("=" * 130)


if __name__ == "__main__":
    main()
