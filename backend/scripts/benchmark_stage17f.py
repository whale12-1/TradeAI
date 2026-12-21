"""Stage 17F honest benchmark: 17D-vs-17E audit, Edge-to-Cost, commodities & Risk Parity.

Strict ``Decimal``, zero look-ahead (lag-1 ``StrategyRiskParityAllocator``), honest
``Stress 2x`` on every leg and every portfolio, exact ``final_equity == initial + net``,
and honest ``CapitalBudget`` (``100% margin_futures -> 80% LQDT`` vs CBR ``14.00%``).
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
    _compute_daily_t_stat,
)
from src.bots.strategies import (
    AdaptiveMultiLayerSwingStrategy,
    DonchianBreakoutStrategy,
    FortsCarryTrendStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.bots.tsmom import TsmomConfig, run_forts_tsmom_replay
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Candle, Timeframe, q2
from src.market_data.continuous_futures import (
    COMMODITY_CONTINUOUS_TICKERS,
    ContinuousSeriesBundle,
    load_all_continuous_bundles,
)

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_FORTS_CORE7 = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
_COMM_BASE4 = ["BR_CONT", "NG_CONT", "SV_CONT", "GD_CONT"]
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


def _pearson_corr_decimal(x: Sequence[Decimal], y: Sequence[Decimal]) -> Decimal:
    n = len(x)
    if n < 5:
        return ZERO
    mx = sum(x, ZERO) / Decimal(n)
    my = sum(y, ZERO) / Decimal(n)
    num = sum(((x[i] - mx) * (y[i] - my) for i in range(n)), ZERO)
    dx = sum(((x[i] - mx) * (x[i] - mx) for i in range(n)), ZERO)
    dy = sum(((y[i] - my) * (y[i] - my) for i in range(n)), ZERO)
    den = (dx * dy).sqrt()
    return q2(num / den) if den > ZERO else ZERO


def _aligned_corr(a: Mapping[str, Decimal], b: Mapping[str, Decimal]) -> Decimal:
    days = sorted(set(a) | set(b))
    return _pearson_corr_decimal([a.get(d, ZERO) for d in days], [b.get(d, ZERO) for d in days])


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
    """Conservatively distribute extra 2x cost drag uniformly across active days."""
    if not daily_pnl:
        return {}
    extra_drag = q2(net_pnl - stress_2x_net)
    if extra_drag <= ZERO:
        return dict(daily_pnl)
    days = sorted(daily_pnl)
    per_day = extra_drag / Decimal(len(days))
    return {d: q2(daily_pnl[d] - per_day) for d in days}


def _combine_portfolio(
    *,
    label: str,
    base_map: Mapping[str, Mapping[str, Decimal]],
    stress_map: Mapping[str, Mapping[str, Decimal]],
    lqdt_rets: Mapping[str, Decimal],
    target_vol: Decimal,
    allocation_mode: AllocationMode,
    rp_config: RiskParityConfig | None = None,
) -> dict[str, Decimal]:
    cap_classes: dict[str, CapitalBudgetClass] = {k: "margin_futures" for k in base_map}
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=target_vol,
            max_leverage=Decimal("2.50"),
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    rp_alloc = StrategyRiskParityAllocator(rp_config or RiskParityConfig())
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
    acct = "OK" if (res_base.accounting_ok and res_s2x.accounting_ok) else "FAIL"
    print(
        f"  {label:38s} | Raw={res_base.cagr_pct:5.2f}% | "
        f"+LQDT={res_base.cagr_with_overlay_pct:5.2f}% | "
        f"DD={res_base.max_dd_pct:5.2f}% | Sh={_fmt(res_base.sharpe):>5} | "
        f"Cal={_fmt(res_base.calmar_with_overlay):>5} | dt={_fmt(res_base.daily_t_stat):>5} | "
        f"Ex14={res_base.excess_overlay_over_key_rate_pct:+6.2f}% | ACCT={acct}"
    )
    print(
        f"    -> S2x:                              | Raw={res_s2x.cagr_pct:5.2f}% | "
        f"+LQDT={res_s2x.cagr_with_overlay_pct:5.2f}% | DD={res_s2x.max_dd_pct:5.2f}% | "
        f"Sh={_fmt(res_s2x.sharpe):>5} | Cal={_fmt(res_s2x.calmar_with_overlay):>5} | "
        f"dt={_fmt(res_s2x.daily_t_stat):>5} | "
        f"Ex14={res_s2x.excess_overlay_over_key_rate_pct:+6.2f}%"
    )
    return res_base.avg_strategy_weights


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 126)
    print(
        "STAGE 17F BENCHMARK: 17D-vs-17E AUDIT, EDGE-TO-COST FILTER, "
        "EXPANDED COMMODITIES & CAUSAL STRATEGY RISK PARITY"
    )
    print("=" * 126)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)

    forts_core7_cs = {t: store.get_candles(t, Timeframe.D1, limit=2500) for t in _FORTS_CORE7}
    forts_core7_cs = {t: cs for t, cs in forts_core7_cs.items() if len(cs) >= 120}
    forts_ctxs = {t: build_bar_contexts(cs) for t, cs in forts_core7_cs.items()}

    all_bundles: dict[str, ContinuousSeriesBundle] = load_all_continuous_bundles(market_dir)
    print("\nLoaded continuous commodity series:")
    for sym in COMMODITY_CONTINUOUS_TICKERS:
        b = all_bundles.get(sym)
        if b is None:
            continue
        print(
            f"  {sym:8s} | bars={len(b.bars):4d} | contracts={len(b.contracts_used):2d} | "
            f"rolls={b.roll_count:2d} | {b.first_date}..{b.last_date} | "
            f"raw={b.bars[-1].raw_close} | adj={b.bars[-1].adj_close}"
        )

    smart_exit_17e = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    smart_exit_17d = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
    )

    # Core7 Trio 17D control
    def _core_17d_leg(strat: object, ex: ExitPolicy | None) -> PortfolioReplayResult:
        cfg = PortfolioReplayConfig(
            tickers=list(forts_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=Decimal("3.00"),
            max_cluster_risk_pct=Decimal("1.25"),
            funding_preset="per_instrument_asymmetric",
            allow_overnight=True,
            exit_policy=ex,
        )
        return run_portfolio_replay(forts_ctxs, strat, cfg, use_gates=True, gate_config=gate)  # type: ignore[arg-type]

    d17_sq = _core_17d_leg(VolatilitySqueezeStrategy(), smart_exit_17d)
    d17_dn = _core_17d_leg(DonchianBreakoutStrategy(), None)
    d17_ad = _core_17d_leg(AdaptiveMultiLayerSwingStrategy(), None)
    trio_17d_daily = {
        d: q2(
            (
                d17_sq.daily_pnl.get(d, ZERO)
                + d17_dn.daily_pnl.get(d, ZERO)
                + d17_ad.daily_pnl.get(d, ZERO)
            )
            / Decimal("3")
        )
        for d in sorted(set(d17_sq.daily_pnl) | set(d17_dn.daily_pnl) | set(d17_ad.daily_pnl))
    }

    # ------------------------------------------ Experiment 1: Expanded Commodity Basket
    print(
        "\n### EXPERIMENT 1: Expanded FORTS Dated Commodity Basket "
        "(0 bps funding + honest RollCosts, Base & Stress 2x)"
    )
    b4_bundles = {k: all_bundles[k] for k in _COMM_BASE4 if k in all_bundles}
    b4_candles = {k: b.to_adjusted_candles() for k, b in b4_bundles.items()}
    b4_ctxs = {k: build_bar_contexts(cs) for k, cs in b4_candles.items()}

    b8_bundles = {k: v for k, v in all_bundles.items() if len(v.bars) >= 500}
    b8_candles = {k: b.to_adjusted_candles() for k, b in b8_bundles.items()}
    b8_ctxs = {k: build_bar_contexts(cs) for k, cs in b8_candles.items()}

    comm_best: dict[str, tuple[dict[str, Decimal], dict[str, Decimal], Decimal, str]] = {}

    for basket_tag, c_bundles, c_candles, c_ctxs, max_pos, max_port, max_cl in (
        ("4B", b4_bundles, b4_candles, b4_ctxs, 4, Decimal("4.00"), Decimal("2.00")),
        (
            f"{len(b8_bundles)}B",
            b8_bundles,
            b8_candles,
            b8_ctxs,
            6,
            Decimal("6.00"),
            Decimal("2.50"),
        ),
    ):
        print(f"  -- Basket {basket_tag}: {list(c_bundles.keys())} --")
        comm_cfg = PortfolioReplayConfig(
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
            max_concurrent_positions=max_pos,
            max_portfolio_risk_pct=max_port,
            max_cluster_risk_pct=max_cl,
            exit_policy=smart_exit_17e,
        )
        for name, strat in (
            ("comm_donchian+ClusterCap", DonchianBreakoutStrategy()),
            ("comm_vol_squeeze+SmartExit", VolatilitySqueezeStrategy()),
        ):
            res = run_portfolio_replay(
                c_ctxs, strat, comm_cfg, gate_config=gate, continuous_bundles=c_bundles
            )
            dt, tt, ok, v = _portfolio_stats(res)
            corr = _aligned_corr(res.daily_pnl, trio_17d_daily)
            lbl = f"{name} [{basket_tag}]"
            print(
                f"  {lbl:34s} | N={res.trades_count:3d} | Net={res.net_pnl_rub:9.0f} | "
                f"Roll={res.roll_costs_rub:6.0f} ({res.roll_count:2d}) | "
                f"S2x={res.stress_2x_net_pnl_rub:9.0f} | DD={res.max_dd_pct:5.2f}% | "
                f"dt={_fmt(dt):>5} | tt={_fmt(tt):>5} | r={corr:+5.2f} | "
                f"ACCT={'OK' if ok else 'FAIL'} | {v}"
            )
            if basket_tag != "4B":
                comm_best[name] = (
                    dict(res.daily_pnl),
                    _scale_daily_pnl_to_stress2x(
                        res.daily_pnl, res.net_pnl_rub, res.stress_2x_net_pnl_rub
                    ),
                    res.stress_2x_net_pnl_rub,
                    v,
                )

        tsmom_res = run_forts_tsmom_replay(
            c_candles,
            config=TsmomConfig(
                initial_capital_rub=_INITIAL_CAP,
                target_annual_vol_pct=Decimal("10.00"),
                max_cluster_weight=Decimal("0.45"),
                rebalance_buffer_pct=Decimal("0.35"),
                funding_preset="zero",
            ),
            label=f"comm_tsmom_cont (buf=35%) [{basket_tag}]",
            continuous_bundles=c_bundles,
        )
        t_corr = _aligned_corr(tsmom_res.daily_pnl, trio_17d_daily)
        t_v = _verdict(
            trades_count=tsmom_res.trades_count,
            net_pnl=tsmom_res.net_pnl_rub,
            stress_2x=tsmom_res.stress_2x_net_pnl_rub,
            daily_t=tsmom_res.daily_t_stat,
            trade_t=tsmom_res.daily_t_stat,
        )
        print(
            f"  {tsmom_res.label:34s} | N={tsmom_res.trades_count:3d} | "
            f"Net={tsmom_res.net_pnl_rub:9.0f} | "
            f"Roll={tsmom_res.roll_costs_rub:6.0f} ({tsmom_res.roll_count:2d}) | "
            f"S2x={tsmom_res.stress_2x_net_pnl_rub:9.0f} | DD={tsmom_res.max_dd_pct:5.2f}% | "
            f"dt={_fmt(tsmom_res.daily_t_stat):>5} | tt=  —   | r={t_corr:+5.2f} | "
            f"ACCT={'OK' if tsmom_res.accounting_ok else 'FAIL'} | {t_v}"
        )
        if basket_tag != "4B":
            comm_best["comm_tsmom_cont"] = (
                dict(tsmom_res.daily_pnl),
                _scale_daily_pnl_to_stress2x(
                    tsmom_res.daily_pnl, tsmom_res.net_pnl_rub, tsmom_res.stress_2x_net_pnl_rub
                ),
                tsmom_res.stress_2x_net_pnl_rub,
                t_v,
            )

    # ------------------------------------------ Experiment 2: Edge-to-Cost Ablation
    print(
        "\n### EXPERIMENT 2: Edge-to-Cost Filter Ablation on FORTS Core7 "
        "(min_atr_to_cost_ratio: None vs 3.0 vs 4.0 vs 6.0)"
    )
    e2c_results: dict[str, PortfolioReplayResult] = {}
    for s_name, strat_cls, ex_pol in (
        ("vol_squeeze+SmartExit", VolatilitySqueezeStrategy, smart_exit_17e),
        ("donchian+ClusterCap", DonchianBreakoutStrategy, smart_exit_17e),
        ("adaptive_swing", AdaptiveMultiLayerSwingStrategy, smart_exit_17e),
        ("forts_carry_trend", FortsCarryTrendStrategy, smart_exit_17e),
    ):
        for ratio in (None, Decimal("3.0"), Decimal("4.0"), Decimal("6.0")):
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
                exit_policy=ex_pol,
                min_atr_to_cost_ratio=ratio,
                expected_holding_days=8,
            )
            res = run_portfolio_replay(forts_ctxs, strat_cls(), cfg, gate_config=gate)
            dt, tt, ok, v = _portfolio_stats(res)
            r_tag = "OFF" if ratio is None else f">={ratio:.1f}"
            print(
                f"  {s_name:22s} e2c={r_tag:5s} | N={res.trades_count:3d} "
                f"(flt={res.blocked_by_edge_to_cost:3d}) | Net={res.net_pnl_rub:9.0f} | "
                f"S2x={res.stress_2x_net_pnl_rub:9.0f} | DD={res.max_dd_pct:5.2f}% | "
                f"dt={_fmt(dt):>5} | tt={_fmt(tt):>5} | ACCT={'OK' if ok else 'FAIL'} | {v}"
            )
            if ratio is None:
                e2c_results[f"{s_name}_base"] = res
            elif ratio == Decimal("3.0"):
                e2c_results[f"{s_name}_e2c3"] = res

    # Pick Stress-Hardened Pure-Margin legs strictly with Stress 2x > 0
    hardened_base: dict[str, Mapping[str, Decimal]] = {}
    hardened_s2x: dict[str, Mapping[str, Decimal]] = {}

    for key, label_leg in (
        ("vol_squeeze+SmartExit_base", "core_vol_squeeze"),
        ("forts_carry_trend_base", "core_carry_trend"),
    ):
        r = e2c_results.get(key)
        if r is not None and r.stress_2x_net_pnl_rub > ZERO:
            hardened_base[label_leg] = r.daily_pnl
            hardened_s2x[label_leg] = _scale_daily_pnl_to_stress2x(
                r.daily_pnl, r.net_pnl_rub, r.stress_2x_net_pnl_rub
            )

    for cname, (dm, sdm, s2x, _cv) in comm_best.items():
        if s2x > ZERO:
            hardened_base[cname] = dm
            hardened_s2x[cname] = sdm

    # ------------------------------------------ Experiment 3: Portfolio Battle
    print(
        "\n### EXPERIMENT 3: Portfolio Battle — Equal-Weight vs Causal Strategy Risk Parity "
        "(100% margin_futures -> 80% LQDT, CBR=14.00%)"
    )
    print(f"  Stress-Hardened legs (all Stress 2x > 0): {list(hardened_base.keys())}")

    trio_base_map = {
        "squeeze": d17_sq.daily_pnl,
        "donchian": d17_dn.daily_pnl,
        "adaptive": d17_ad.daily_pnl,
    }
    trio_s2x_map = {
        "squeeze": _scale_daily_pnl_to_stress2x(
            d17_sq.daily_pnl, d17_sq.net_pnl_rub, d17_sq.stress_2x_net_pnl_rub
        ),
        "donchian": _scale_daily_pnl_to_stress2x(
            d17_dn.daily_pnl, d17_dn.net_pnl_rub, d17_dn.stress_2x_net_pnl_rub
        ),
        "adaptive": _scale_daily_pnl_to_stress2x(
            d17_ad.daily_pnl, d17_ad.net_pnl_rub, d17_ad.stress_2x_net_pnl_rub
        ),
    }

    rp_cfg = RiskParityConfig(
        vol_lookback=60,
        min_observations=20,
        min_weight=Decimal("0.05"),
        max_weight=Decimal("0.45"),
        vol_floor=Decimal("0.0012"),
    )
    last_rp_weights: dict[str, Decimal] = {}
    for vt_pct in (Decimal("10.00"), Decimal("12.00"), Decimal("15.00")):
        print(f"\n  --- Target Vol = {vt_pct:.0f}% (max_lev=2.50, 80% LQDT) ---")
        _combine_portfolio(
            label=f"A: Core7 Trio 17D Equal (VT {vt_pct:.0f}%)",
            base_map=trio_base_map,
            stress_map=trio_s2x_map,
            lqdt_rets=lqdt_rets,
            target_vol=vt_pct,
            allocation_mode="equal",
        )
        if hardened_base:
            _combine_portfolio(
                label=f"B: Stress-Hardened Equal (VT {vt_pct:.0f}%)",
                base_map=hardened_base,
                stress_map=hardened_s2x,
                lqdt_rets=lqdt_rets,
                target_vol=vt_pct,
                allocation_mode="equal",
            )
            last_rp_weights = _combine_portfolio(
                label=f"C: Stress-Hardened RP (VT {vt_pct:.0f}%)",
                base_map=hardened_base,
                stress_map=hardened_s2x,
                lqdt_rets=lqdt_rets,
                target_vol=vt_pct,
                allocation_mode="risk_parity",
                rp_config=rp_cfg,
            )

    if last_rp_weights:
        print("\n  Average Causal Strategy Risk Parity Weights (lag-1 60d inverse-vol):")
        for sid, w in last_rp_weights.items():
            print(f"    {sid:28s}: {w * Decimal('100'):5.2f}%")

    print("=" * 126)


if __name__ == "__main__":
    main()
