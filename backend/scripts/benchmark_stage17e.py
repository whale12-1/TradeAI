"""Stage 17E honest benchmark: Commodity Futures, Parabolic Short-Carry & Portable Alpha.

Strict ``Decimal``, zero look-ahead, zero fake roll P&L, honest ``Stress 2x``,
exact ``final_equity == initial + net`` accounting identity, and honest
``CapitalBudget`` (``100% margin_futures -> 80% LQDT`` vs CBR ``14.00%``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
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
    CapitalBudgetClass,
    PortfolioVolTargeter,
    VolTargetConfig,
    _compute_cagr_pct,
    _compute_daily_t_stat,
)
from src.bots.strategies import (
    AdaptiveMultiLayerSwingStrategy,
    DonchianBreakoutStrategy,
    FortsParabolicShortCarryStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.bots.tsmom import TsmomConfig, run_forts_tsmom_replay
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Candle, Timeframe, q2, q4
from src.market_data.continuous_futures import (
    COMMODITY_CONTINUOUS_TICKERS,
    ContinuousSeriesBundle,
    load_all_continuous_bundles,
)

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_FORTS_CORE7 = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
_MIN_TRADES = 25
_MIN_T_STAT = Decimal("1.65")
_DAYS_365 = Decimal("365")
_SQRT_252 = Decimal("252").sqrt()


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
    xs = [a.get(d, ZERO) for d in days]
    ys = [b.get(d, ZERO) for d in days]
    return _pearson_corr_decimal(xs, ys)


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


def _portfolio_verdict(
    res: PortfolioReplayResult,
) -> tuple[Decimal | None, Decimal | None, bool, str]:
    daily_t = _compute_daily_t_stat(list(res.daily_pnl.values()))
    trade_t = _trade_t_stat([t.pnl_rub for t in res.trades])
    acct_ok = (
        res.final_equity_rub == q2(_INITIAL_CAP + res.net_pnl_rub)
        and q2(res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub)
        == res.net_pnl_rub
    )
    v = _verdict(
        trades_count=res.trades_count,
        net_pnl=res.net_pnl_rub,
        stress_2x=res.stress_2x_net_pnl_rub,
        daily_t=daily_t,
        trade_t=trade_t,
    )
    return daily_t, trade_t, acct_ok, v


def _combine_daily_pnls(
    pnl_maps: Sequence[Mapping[str, Decimal]],
    weights: Sequence[Decimal],
) -> dict[str, Decimal]:
    days = sorted(set().union(*(m.keys() for m in pnl_maps)))
    out: dict[str, Decimal] = {}
    for d in days:
        out[d] = q2(sum((m.get(d, ZERO) * w for m, w in zip(pnl_maps, weights, strict=True)), ZERO))
    return out


def _print_portfolio_combo(
    label: str,
    daily_map: Mapping[str, Mapping[str, Decimal]],
    weights: Mapping[str, Decimal],
    lqdt_rets: Mapping[str, Decimal],
    *,
    target_vol: Decimal,
    stress_factor: Decimal = Decimal("1.00"),
) -> None:
    cap_classes: dict[str, CapitalBudgetClass] = {k: "margin_futures" for k in weights}
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=target_vol,
            max_leverage=Decimal("2.50"),
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    # Apply conservative cost stress directly to daily PnL when stress_factor != 1.
    eff_map = (
        daily_map
        if stress_factor == Decimal("1.00")
        else {k: {d: q2(v * stress_factor) for d, v in m.items()} for k, m in daily_map.items()}
    )
    p = vt.combine(
        label=label,
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=eff_map,
        strategy_weights=weights,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
    )
    print(
        f"  {p.label:42s} | Raw={p.cagr_pct:5.2f}% | +LQDT={p.cagr_with_overlay_pct:5.2f}% | "
        f"DD={p.max_dd_pct:5.2f}% | Sh={_fmt(p.sharpe):>5} | "
        f"Cal={_fmt(p.calmar_with_overlay):>5} | "
        f"dt={_fmt(p.daily_t_stat):>5} | Ex14%={p.excess_overlay_over_key_rate_pct:+6.2f}% | "
        f"ACCT={'OK' if p.accounting_ok else 'FAIL'}"
    )


def _scale_daily_pnl_to_stress2x(
    daily_pnl: Mapping[str, Decimal],
    net_pnl: Decimal,
    stress_2x_net: Decimal,
) -> dict[str, Decimal]:
    """Scale daily PnL stream proportionally to match exact Stress 2x net total (conservative)."""
    if not daily_pnl:
        return {}
    extra_drag = q2(net_pnl - stress_2x_net)
    if extra_drag <= ZERO:
        return dict(daily_pnl)
    days = sorted(daily_pnl)
    per_day = extra_drag / Decimal(len(days))
    return {d: q2(daily_pnl[d] - per_day) for d in days}


def _cagr_from_daily(daily_pnl: Mapping[str, Decimal]) -> Decimal:
    days = sorted(daily_pnl)
    if len(days) < 2:
        return ZERO
    eq = _INITIAL_CAP
    for d in days:
        eq = q2(eq + daily_pnl[d])
    years = max(
        Decimal("0.01"),
        q4(
            Decimal(max(1, (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days))
            / _DAYS_365
        ),
    )
    return _compute_cagr_pct(_INITIAL_CAP, eq, years)


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 124)
    print(
        "STAGE 17E HONEST BENCHMARK: COMMODITY FUTURES (BR/NG/SV/GD), "
        "PARABOLIC SHORT-CARRY & PURE-MARGIN PORTABLE ALPHA"
    )
    print("=" * 124)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)

    # Load Core7 perpetual futures.
    forts_core7_cs = {t: store.get_candles(t, Timeframe.D1, limit=2500) for t in _FORTS_CORE7}
    forts_core7_cs = {t: cs for t, cs in forts_core7_cs.items() if len(cs) >= 120}
    forts_ctxs = {t: build_bar_contexts(cs) for t, cs in forts_core7_cs.items()}

    # Load continuous commodity bundles (BR_CONT, NG_CONT, SV_CONT, GD_CONT).
    bundles: dict[str, ContinuousSeriesBundle] = load_all_continuous_bundles(market_dir)
    if len(bundles) < len(COMMODITY_CONTINUOUS_TICKERS):
        print(
            f"WARNING: Only loaded {list(bundles.keys())}; run seed_moex --commodity-futures first."
        )
    comm_candles = {sym: b.to_adjusted_candles() for sym, b in bundles.items()}
    comm_ctxs = {sym: build_bar_contexts(cs) for sym, cs in comm_candles.items()}

    print("\nLoaded continuous commodity series:")
    for sym in COMMODITY_CONTINUOUS_TICKERS:
        b = bundles.get(sym)
        if b is None:
            continue
        print(
            f"  {sym:8s} | bars={len(b.bars):4d} | contracts={len(b.contracts_used):2d} | "
            f"rolls={b.roll_count:2d} | {b.first_date}..{b.last_date} | "
            f"raw={b.bars[-1].raw_close} | adj={b.bars[-1].adj_close}"
        )

    # Build Baseline FORTS Core7 Trio (Stage 17D leader).
    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    core_cfg = PortfolioReplayConfig(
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
    )
    core_vs = run_portfolio_replay(
        forts_ctxs, VolatilitySqueezeStrategy(), core_cfg, gate_config=gate
    )
    core_don = run_portfolio_replay(
        forts_ctxs, DonchianBreakoutStrategy(), core_cfg, gate_config=gate
    )
    core_adp = run_portfolio_replay(
        forts_ctxs, AdaptiveMultiLayerSwingStrategy(), core_cfg, gate_config=gate
    )
    trio_daily = _combine_daily_pnls(
        [core_vs.daily_pnl, core_don.daily_pnl, core_adp.daily_pnl],
        [Decimal("0.34"), Decimal("0.33"), Decimal("0.33")],
    )
    trio_stress_daily = _combine_daily_pnls(
        [
            _scale_daily_pnl_to_stress2x(
                core_vs.daily_pnl, core_vs.net_pnl_rub, core_vs.stress_2x_net_pnl_rub
            ),
            _scale_daily_pnl_to_stress2x(
                core_don.daily_pnl, core_don.net_pnl_rub, core_don.stress_2x_net_pnl_rub
            ),
            _scale_daily_pnl_to_stress2x(
                core_adp.daily_pnl, core_adp.net_pnl_rub, core_adp.stress_2x_net_pnl_rub
            ),
        ],
        [Decimal("0.34"), Decimal("0.33"), Decimal("0.33")],
    )

    # -------------------------------- Experiment 1: Commodity Futures (0 bps funding + roll costs)
    print(
        "\n### EXPERIMENT 1: FORTS Dated Commodity Futures "
        "(BR/NG/SV/GD, 0 bps funding + honest RollCosts)"
    )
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
        max_concurrent_positions=4,
        max_portfolio_risk_pct=Decimal("4.00"),
        max_cluster_risk_pct=Decimal("2.00"),
        exit_policy=smart_exit,
    )
    comm_results: list[
        tuple[str, dict[str, Decimal], dict[str, Decimal], Decimal, str, Decimal]
    ] = []

    for name, strat in (
        ("comm_vol_squeeze+SmartExit", VolatilitySqueezeStrategy()),
        ("comm_donchian+ClusterCap", DonchianBreakoutStrategy()),
        ("comm_adaptive_swing", AdaptiveMultiLayerSwingStrategy()),
    ):
        res = run_portfolio_replay(
            comm_ctxs,
            strat,
            comm_cfg,
            gate_config=gate,
            continuous_bundles=bundles,
        )
        dt, tt, ok, v = _portfolio_verdict(res)
        corr = _aligned_corr(res.daily_pnl, trio_daily)
        print(
            f"  {name:30s} | N={res.trades_count:4d} | Net={res.net_pnl_rub:10.0f} | "
            f"Roll={res.roll_costs_rub:7.0f} ({res.roll_count:2d}) | "
            f"S2x={res.stress_2x_net_pnl_rub:10.0f} | DD={res.max_dd_pct:5.2f}% | "
            f"dt={_fmt(dt):>5} | tt={_fmt(tt):>5} | r={corr:+5.2f} | "
            f"ACCT={'OK' if ok else 'FAIL'} | {v}"
        )
        s_daily = _scale_daily_pnl_to_stress2x(
            res.daily_pnl, res.net_pnl_rub, res.stress_2x_net_pnl_rub
        )
        comm_results.append(
            (name, dict(res.daily_pnl), s_daily, res.stress_2x_net_pnl_rub, v, corr)
        )

    tsmom_comm = run_forts_tsmom_replay(
        comm_candles,
        config=TsmomConfig(
            initial_capital_rub=_INITIAL_CAP,
            target_annual_vol_pct=Decimal("10.00"),
            max_cluster_weight=Decimal("0.55"),
            rebalance_buffer_pct=Decimal("0.35"),
            funding_preset="zero",
        ),
        label="comm_tsmom_cont (buf=35%)",
        continuous_bundles=bundles,
    )
    tsmom_corr = _aligned_corr(tsmom_comm.daily_pnl, trio_daily)
    tsmom_v = _verdict(
        trades_count=tsmom_comm.trades_count,
        net_pnl=tsmom_comm.net_pnl_rub,
        stress_2x=tsmom_comm.stress_2x_net_pnl_rub,
        daily_t=tsmom_comm.daily_t_stat,
        trade_t=tsmom_comm.daily_t_stat,
    )
    print(
        f"  {tsmom_comm.label:30s} | N={tsmom_comm.trades_count:4d} | "
        f"Net={tsmom_comm.net_pnl_rub:10.0f} | "
        f"Roll={tsmom_comm.roll_costs_rub:7.0f} ({tsmom_comm.roll_count:2d}) | "
        f"S2x={tsmom_comm.stress_2x_net_pnl_rub:10.0f} | DD={tsmom_comm.max_dd_pct:5.2f}% | "
        f"dt={_fmt(tsmom_comm.daily_t_stat):>5} | tt=  —   | r={tsmom_corr:+5.2f} | "
        f"ACCT={'OK' if tsmom_comm.accounting_ok else 'FAIL'} | {tsmom_v}"
    )
    tsmom_s_daily = _scale_daily_pnl_to_stress2x(
        tsmom_comm.daily_pnl, tsmom_comm.net_pnl_rub, tsmom_comm.stress_2x_net_pnl_rub
    )
    comm_results.append(
        (
            tsmom_comm.label,
            dict(tsmom_comm.daily_pnl),
            tsmom_s_daily,
            tsmom_comm.stress_2x_net_pnl_rub,
            tsmom_v,
            tsmom_corr,
        )
    )

    # -------------------------------- Experiment 2: Parabolic Short-Carry on FORTS Core7
    print(
        "\n### EXPERIMENT 2: forts_parabolic_short_carry on FORTS Core7 "
        "(short_only, per_instrument_asymmetric)"
    )
    sc_cfg = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=_INITIAL_CAP,
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("3.0"),
        sl_atr_mult=Decimal("1.5"),
        time_exit_bars=8,
        commission_pct=Decimal("0.01"),
        base_slippage_pct=Decimal("0.02"),
        allow_overnight=True,
        allow_short=True,
        execution_mode="market_next_open",
        funding_preset="per_instrument_asymmetric",
        max_concurrent_positions=5,
        max_portfolio_risk_pct=Decimal("5.00"),
        max_cluster_risk_pct=Decimal("2.50"),
    )
    sc_res = run_portfolio_replay(
        forts_ctxs,
        FortsParabolicShortCarryStrategy(),
        sc_cfg,
        gate_config=gate,
    )
    sc_dt, sc_tt, sc_ok, sc_v = _portfolio_verdict(sc_res)
    sc_corr = _aligned_corr(sc_res.daily_pnl, trio_daily)
    sc_carry = q2(sc_res.funding_credit_rub - sc_res.funding_debit_rub)
    print(
        f"  {'forts_parabolic_short_carry':30s} | N={sc_res.trades_count:4d} | "
        f"Net={sc_res.net_pnl_rub:10.0f} | Carry={sc_carry:7.0f} | "
        f"S2x={sc_res.stress_2x_net_pnl_rub:10.0f} | DD={sc_res.max_dd_pct:5.2f}% | "
        f"dt={_fmt(sc_dt):>5} | tt={_fmt(sc_tt):>5} | r={sc_corr:+5.2f} | "
        f"ACCT={'OK' if sc_ok else 'FAIL'} | {sc_v}"
    )
    sc_s_daily = _scale_daily_pnl_to_stress2x(
        sc_res.daily_pnl, sc_res.net_pnl_rub, sc_res.stress_2x_net_pnl_rub
    )

    # Also test limit_pullback variant (0.25 ATR) for full transparency.
    sc_lim_cfg = sc_cfg.model_copy(
        update={
            "execution_mode": "limit_pullback",
            "limit_offset_atr": Decimal("0.25"),
            "limit_ttl_bars": 2,
        }
    )
    sc_lim = run_portfolio_replay(
        forts_ctxs,
        FortsParabolicShortCarryStrategy(),
        sc_lim_cfg,
        gate_config=gate,
    )
    scl_dt, scl_tt, scl_ok, scl_v = _portfolio_verdict(sc_lim)
    scl_corr = _aligned_corr(sc_lim.daily_pnl, trio_daily)
    scl_carry = q2(sc_lim.funding_credit_rub - sc_lim.funding_debit_rub)
    print(
        f"  {'parabolic_short (limit 0.25)':30s} | N={sc_lim.trades_count:4d} | "
        f"Net={sc_lim.net_pnl_rub:10.0f} | Carry={scl_carry:7.0f} | "
        f"S2x={sc_lim.stress_2x_net_pnl_rub:10.0f} | DD={sc_lim.max_dd_pct:5.2f}% | "
        f"dt={_fmt(scl_dt):>5} | tt={_fmt(scl_tt):>5} | r={scl_corr:+5.2f} | "
        f"ACCT={'OK' if scl_ok else 'FAIL'} | {scl_v}"
    )

    # -------------------------------- Experiment 3: Pure-Margin Portable Alpha Portfolio
    print(
        "\n### EXPERIMENT 3: Pure-Margin Multi-Asset Portable Alpha "
        "(100% margin_futures -> 80% LQDT vs CBR=14.0%)"
    )

    passed_comm = [row for row in comm_results if row[3] > ZERO]
    best_sc = sc_res if sc_res.stress_2x_net_pnl_rub >= sc_lim.stress_2x_net_pnl_rub else sc_lim
    best_sc_name = "short_carry_mkt" if best_sc is sc_res else "short_carry_lim"
    best_sc_daily = dict(best_sc.daily_pnl)
    best_sc_s_daily = (
        sc_s_daily
        if best_sc is sc_res
        else _scale_daily_pnl_to_stress2x(
            sc_lim.daily_pnl, sc_lim.net_pnl_rub, sc_lim.stress_2x_net_pnl_rub
        )
    )

    # Correlation matrix
    corr_items: list[tuple[str, Mapping[str, Decimal]]] = [("Core7_Trio", trio_daily)]
    for name, dm, _sdm, _s2x, _v, _r in comm_results:
        corr_items.append((name[:18], dm))
    corr_items.append(("ShortCarry", best_sc_daily))

    print("\n  Pairwise Daily P&L Correlation Matrix:")
    header = "  " + " " * 20 + "".join(f"{lbl[:10]:>11s}" for lbl, _ in corr_items)
    print(header)
    for l1, m1 in corr_items:
        row_s = f"  {l1:20s}" + "".join(f"{_aligned_corr(m1, m2):>11.2f}" for _, m2 in corr_items)
        print(row_s)

    print("\n  Portfolio Comparison (Nominal | Stress 2x shown directly below each):")
    for vt_pct in (Decimal("10.00"), Decimal("12.00"), Decimal("15.00")):
        print(f"\n  --- Target Vol = {vt_pct:.0f}% (max_lev=2.50, 80% LQDT) ---")
        _print_portfolio_combo(
            f"A: Core7 Trio (VT {vt_pct:.0f}%)",
            {"trio": trio_daily},
            {"trio": Decimal("1.00")},
            lqdt_rets,
            target_vol=vt_pct,
        )
        _print_portfolio_combo(
            f"A [S2x]: Core7 Trio (VT {vt_pct:.0f}%)",
            {"trio": trio_stress_daily},
            {"trio": Decimal("1.00")},
            lqdt_rets,
            target_vol=vt_pct,
        )
        if passed_comm:
            comm_basket_daily = _combine_daily_pnls(
                [r[1] for r in passed_comm],
                [Decimal("1") / Decimal(len(passed_comm))] * len(passed_comm),
            )
            comm_basket_s_daily = _combine_daily_pnls(
                [r[2] for r in passed_comm],
                [Decimal("1") / Decimal(len(passed_comm))] * len(passed_comm),
            )
            _print_portfolio_combo(
                f"B: Trio + Comm({len(passed_comm)}) (VT {vt_pct:.0f}%)",
                {"trio": trio_daily, "comm": comm_basket_daily},
                {"trio": Decimal("0.55"), "comm": Decimal("0.45")},
                lqdt_rets,
                target_vol=vt_pct,
            )
            _print_portfolio_combo(
                f"B [S2x]: Trio + Comm({len(passed_comm)}) (VT {vt_pct:.0f}%)",
                {"trio": trio_stress_daily, "comm": comm_basket_s_daily},
                {"trio": Decimal("0.55"), "comm": Decimal("0.45")},
                lqdt_rets,
                target_vol=vt_pct,
            )
            if best_sc.stress_2x_net_pnl_rub > ZERO:
                _print_portfolio_combo(
                    f"C: Trio+Comm+{best_sc_name[:5]} (VT {vt_pct:.0f}%)",
                    {"trio": trio_daily, "comm": comm_basket_daily, "sc": best_sc_daily},
                    {"trio": Decimal("0.45"), "comm": Decimal("0.40"), "sc": Decimal("0.15")},
                    lqdt_rets,
                    target_vol=vt_pct,
                )
                _print_portfolio_combo(
                    f"C [S2x]: Trio+Comm+SC (VT {vt_pct:.0f}%)",
                    {"trio": trio_stress_daily, "comm": comm_basket_s_daily, "sc": best_sc_s_daily},
                    {"trio": Decimal("0.45"), "comm": Decimal("0.40"), "sc": Decimal("0.15")},
                    lqdt_rets,
                    target_vol=vt_pct,
                )
        else:
            print("  (No commodity engines passed Stress 2x > 0; Portfolio B/C omitted.)")

    # Summary of per-strategy standalone CAGRs
    print("\n  Standalone reference:")
    for name, dm, _sdm, s2x, v, _r in comm_results:
        print(f"    {name:30s} | Raw CAGR={_cagr_from_daily(dm):5.2f}% | S2x={s2x:9.0f} | {v}")
    sc_label = f"ShortCarry ({best_sc_name})"
    sc_verdict = sc_v if best_sc is sc_res else scl_v
    print(
        f"    {sc_label:30s} | Raw CAGR={_cagr_from_daily(best_sc_daily):5.2f}% | "
        f"S2x={best_sc.stress_2x_net_pnl_rub:9.0f} | {sc_verdict}"
    )
    print("=" * 124)


if __name__ == "__main__":
    main()
