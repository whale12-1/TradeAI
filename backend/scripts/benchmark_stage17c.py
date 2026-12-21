"""Stage 17C reproducible honest benchmark script (strict Decimal, zero look-ahead).

Runs 3 experiments on real seeded Parquet market data in ``data/market/``:
1. Risk Scaling Frontier on ``FORTS 1D Trio``:
   ``risk=0.75%`` -> ``1.25%`` -> ``1.50%`` -> ``VT 10%`` -> ``VT 12%`` -> ``VT 15%``
   (both standalone and stacked with ``80% LQDT Cash-Overlay`` vs CBR ``14.0%``).
2. Solo evaluation of the 4 new orthogonal strategy engines (``Stress 2x``, ``daily_t``,
   ``trade_t``, ``Max DD``, ``ACCT=OK``):
   - ``tqbr_ibs_mean_reversion`` (``TQBR 1d``, ``long_only``, ``0 bps`` funding)
   - ``tqbr_cross_sectional_momentum`` (``TQBR 1d + LQDT``, ``long_only``)
   - ``forts_carry_trend`` (``FORTS Core7 1d``, ``per_instrument_asymmetric``)
   - ``pairs_zscore_reversion`` (``FORTS FX long/short`` and ``TQBR Pref/Common switch``)
3. Grand Multi-Asset Portfolio combining ``FORTS 1D Trio`` + surviving orthogonal engines,
   pairwise daily return correlation matrix, and ``VT 10% / 12% / 15%`` + ``LQDT Overlay``.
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
from src.bots.pairs_and_rotation import (
    CrossSectionalMomentumConfig,
    PairsZScoreConfig,
    Stage17CEngineResult,
    run_cross_sectional_momentum_rotation,
    run_pairs_zscore_replay,
)
from src.bots.portfolio_vol import PortfolioVolTargeter, VolTargetConfig
from src.bots.strategies import (
    AdaptiveMultiLayerSwingStrategy,
    DonchianBreakoutStrategy,
    FortsCarryTrendStrategy,
    TqbrIbsMeanReversionStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.instruments import TQBR_ACTIVE_COMMISSION_PCT
from src.domain.models import ZERO, Candle, Timeframe, q2
from src.domain.universe import LIQUID_EQUITIES_STAGE17C_TICKERS

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_FORTS_CORE7 = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
_TQBR_COMMON = [t for t in LIQUID_EQUITIES_STAGE17C_TICKERS if t not in ("SBERP", "TATNP", "SNGSP")]
_FX_PAIRS = [("USDRUBF", "CNYRUBF"), ("EURRUBF", "USDRUBF")]
_PREF_PAIRS = [("SBER", "SBERP"), ("TATN", "TATNP"), ("SNGS", "SNGSP")]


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


def _acct_ok(init: Decimal, final: Decimal, net: Decimal) -> str:
    return "OK" if q2(final) == q2(init + net) else "FAIL"


def _trade_t_stat(res: PortfolioReplayResult) -> Decimal | None:
    vals = [t.pnl_rub for t in res.trades]
    n = len(vals)
    if n < 2:
        return None
    mean = sum(vals, ZERO) / Decimal(n)
    var = sum(((x - mean) * (x - mean) for x in vals), ZERO) / Decimal(n - 1)
    if var <= ZERO:
        return None
    se = var.sqrt() / Decimal(n).sqrt()
    return q2(mean / se) if se > ZERO else None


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
    if den <= ZERO:
        return ZERO
    return q2(num / den)


def _merge_daily_pnl(results: Sequence[Stage17CEngineResult]) -> dict[str, Decimal]:
    if not results:
        return {}
    all_days = sorted({d for r in results for d in r.daily_pnl})
    n_dec = Decimal(len(results))
    return {d: q2(sum((r.daily_pnl.get(d, ZERO) for r in results), ZERO) / n_dec) for d in all_days}


def _run_trio(
    forts_ctxs: dict[str, list],
    *,
    risk_pct: Decimal,
    max_port_risk_pct: Decimal,
    max_cluster_risk_pct: Decimal,
    gate: GateConfig,
) -> tuple[PortfolioReplayResult, PortfolioReplayResult, PortfolioReplayResult]:
    squeeze_exit = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
    )
    r_sq = run_portfolio_replay(
        forts_ctxs,
        VolatilitySqueezeStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=risk_pct,
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=max_port_risk_pct,
            max_cluster_risk_pct=max_cluster_risk_pct,
            funding_preset="per_instrument_asymmetric",
            allow_overnight=True,
            exit_policy=squeeze_exit,
        ),
        use_gates=True,
        gate_config=gate,
    )
    r_dn = run_portfolio_replay(
        forts_ctxs,
        DonchianBreakoutStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=risk_pct,
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=max_port_risk_pct,
            max_cluster_risk_pct=max_cluster_risk_pct,
            funding_preset="per_instrument_asymmetric",
            allow_overnight=True,
        ),
        use_gates=True,
        gate_config=gate,
    )
    r_ad = run_portfolio_replay(
        forts_ctxs,
        AdaptiveMultiLayerSwingStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=risk_pct,
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=max_port_risk_pct,
            max_cluster_risk_pct=max_cluster_risk_pct,
            funding_preset="per_instrument_asymmetric",
            allow_overnight=True,
        ),
        use_gates=True,
        gate_config=gate,
    )
    return r_sq, r_dn, r_ad


def _verdict_label(
    *,
    trades: int,
    gross: Decimal,
    costs: Decimal,
    stress_2x: Decimal,
    daily_t: Decimal | None,
    max_dd_pct: Decimal,
    trade_t: Decimal | None = None,
) -> str:
    if trades > 0 and (gross <= ZERO or costs > abs(gross) * Decimal("0.80")):
        return "COST_DOMINATED"
    if stress_2x <= ZERO:
        return "REJECT (Stress2x<=0)"
    if max_dd_pct > Decimal("15.00"):
        return "SHADOW (DD>15%)"
    if trades < 25:
        return "SHADOW (LOW_SAMPLE)"
    dt_ok = daily_t is not None and daily_t >= Decimal("1.65")
    tt_ok = True if trade_t is None else trade_t >= Decimal("1.65")
    if dt_ok and tt_ok:
        return "PROMOTED_SHADOW"
    return "SHADOW (STAT_INSIG)"


def _print_vt_row(
    label: str,
    daily_map: Mapping[str, Mapping[str, Decimal]],
    lqdt_rets: Mapping[str, Decimal],
    *,
    target_vol: Decimal,
    max_lev: Decimal,
    use_vt: bool,
) -> Decimal:
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=target_vol,
            max_leverage=max_lev,
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    p = vt.combine(
        label=label,
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=daily_map,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=use_vt,
    )
    print(
        f"  {p.label:28s} | CAGR={p.cagr_pct:5.2f}% | +LQDT={p.cagr_with_overlay_pct:5.2f}% | "
        f"DD={p.max_dd_pct:5.2f}% | Sh={_fmt(p.sharpe):>5} | "
        f"Cal={_fmt(p.calmar_with_overlay):>5} | "
        f"dt={_fmt(p.daily_t_stat):>5} | Ex-14%={p.excess_overlay_over_key_rate_pct:+6.2f}% | "
        f"Sc={p.avg_scale_factor:.2f} | ACCT={'OK' if p.accounting_ok else 'FAIL'}"
    )
    return p.cagr_with_overlay_pct


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 106)
    print(
        "STAGE 17C HONEST BENCHMARK REPORT (strict Decimal, zero look-ahead, Stress 2x, CBR=14.0%)"
    )
    print("=" * 106)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)
    imoex_cs = store.get_candles("IMOEX", Timeframe.D1, limit=2500)
    imoex_ctxs = build_bar_contexts(imoex_cs) if len(imoex_cs) >= 120 else None

    forts_ctxs = {}
    for t in _FORTS_CORE7:
        cs = store.get_candles(t, Timeframe.D1, limit=2500)
        if len(cs) >= 120:
            forts_ctxs[t] = build_bar_contexts(cs)

    tqbr_common_ctxs = {}
    for t in _TQBR_COMMON:
        cs = store.get_candles(t, Timeframe.D1, limit=2500)
        if len(cs) >= 200:
            tqbr_common_ctxs[t] = build_bar_contexts(cs)

    print(
        f"Loaded data: FORTS={len(forts_ctxs)} tickers | "
        f"TQBR_common={len(tqbr_common_ctxs)} tickers (~5y) | "
        f"LQDT={len(lqdt_cs)}d | IMOEX={len(imoex_cs)}d"
    )

    # ---------------------------------------------------------------- Experiment 1: Frontier
    print("\n### EXPERIMENT 1: Risk Scaling Frontier — FORTS 1D Trio (Cash-Overlay = 80% LQDT)")
    base_sq, base_dn, base_ad = _run_trio(
        forts_ctxs,
        risk_pct=Decimal("0.75"),
        max_port_risk_pct=Decimal("3.00"),
        max_cluster_risk_pct=Decimal("1.25"),
        gate=gate,
    )
    trio_base_map = {
        "squeeze": base_sq.daily_pnl,
        "donchian": base_dn.daily_pnl,
        "adaptive": base_ad.daily_pnl,
    }
    _print_vt_row(
        "risk=0.75% (base, no VT)",
        trio_base_map,
        lqdt_rets,
        target_vol=Decimal("10.00"),
        max_lev=Decimal("2.50"),
        use_vt=False,
    )

    for r_pct, p_cap, c_cap in (
        (Decimal("1.25"), Decimal("5.00"), Decimal("2.00")),
        (Decimal("1.50"), Decimal("6.00"), Decimal("2.50")),
    ):
        rsq, rdn, rad = _run_trio(
            forts_ctxs,
            risk_pct=r_pct,
            max_port_risk_pct=p_cap,
            max_cluster_risk_pct=c_cap,
            gate=gate,
        )
        _print_vt_row(
            f"risk={r_pct:.2f}% (no VT)",
            {"squeeze": rsq.daily_pnl, "donchian": rdn.daily_pnl, "adaptive": rad.daily_pnl},
            lqdt_rets,
            target_vol=Decimal("10.00"),
            max_lev=Decimal("2.50"),
            use_vt=False,
        )

    for vt_pct in (Decimal("10.00"), Decimal("12.00"), Decimal("15.00")):
        _print_vt_row(
            f"Trio + VT {vt_pct:.0f}% (cap 2.5x)",
            trio_base_map,
            lqdt_rets,
            target_vol=vt_pct,
            max_lev=Decimal("2.50"),
            use_vt=True,
        )

    # ---------------------------------------------------------------- Experiment 2: 4 Engines
    print("\n### EXPERIMENT 2: Solo Evaluation of 4 New Orthogonal Engines (Zero Look-Ahead)")
    # 2A: tqbr_ibs_mean_reversion (long_only, 4 bps fee + 4 bps base slippage, 0 funding)
    ibs_res = run_portfolio_replay(
        tqbr_common_ctxs,
        TqbrIbsMeanReversionStrategy(),
        PortfolioReplayConfig(
            tickers=list(tqbr_common_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=7,
            commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            base_slippage_pct=Decimal("0.04"),
            max_concurrent_positions=5,
            max_portfolio_risk_pct=Decimal("3.75"),
            max_cluster_risk_pct=Decimal("1.50"),
            allow_overnight=True,
            allow_short=False,
            execution_mode="limit_pullback",
            limit_ttl_bars=1,
        ),
        use_gates=True,
        gate_config=gate,
    )
    ibs_tt = _trade_t_stat(ibs_res)
    ibs_v = _verdict_label(
        trades=ibs_res.trades_count,
        gross=ibs_res.gross_pnl_rub,
        costs=ibs_res.total_costs_rub,
        stress_2x=ibs_res.stress_2x_net_pnl_rub,
        daily_t=ibs_res.daily_t_stat,
        max_dd_pct=ibs_res.max_dd_pct,
        trade_t=ibs_tt,
    )
    ibs_acct = _acct_ok(ibs_res.initial_capital_rub, ibs_res.final_equity_rub, ibs_res.net_pnl_rub)
    print(
        f"  tqbr_ibs_mean_rev (lim) | N={ibs_res.trades_count:3d} | "
        f"Net={ibs_res.net_pnl_rub:9.0f} | "
        f"S2x={ibs_res.stress_2x_net_pnl_rub:9.0f} | DD={ibs_res.max_dd_pct:5.2f}% | "
        f"dt={_fmt(ibs_res.daily_t_stat):>5} | tt={_fmt(ibs_tt):>5} | "
        f"ACCT={ibs_acct} | {ibs_v}"
    )

    ibs_mkt = run_portfolio_replay(
        tqbr_common_ctxs,
        TqbrIbsMeanReversionStrategy(),
        PortfolioReplayConfig(
            tickers=list(tqbr_common_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=7,
            commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            base_slippage_pct=Decimal("0.04"),
            max_concurrent_positions=5,
            max_portfolio_risk_pct=Decimal("3.75"),
            max_cluster_risk_pct=Decimal("1.50"),
            allow_overnight=True,
            allow_short=False,
            execution_mode="market_next_open",
        ),
        use_gates=True,
        gate_config=gate,
    )
    ibs_mkt_tt = _trade_t_stat(ibs_mkt)
    ibs_mkt_v = _verdict_label(
        trades=ibs_mkt.trades_count,
        gross=ibs_mkt.gross_pnl_rub,
        costs=ibs_mkt.total_costs_rub,
        stress_2x=ibs_mkt.stress_2x_net_pnl_rub,
        daily_t=ibs_mkt.daily_t_stat,
        max_dd_pct=ibs_mkt.max_dd_pct,
        trade_t=ibs_mkt_tt,
    )
    ibs_m_acct = _acct_ok(
        ibs_mkt.initial_capital_rub, ibs_mkt.final_equity_rub, ibs_mkt.net_pnl_rub
    )
    print(
        f"  tqbr_ibs_mean_rev (mkt) | N={ibs_mkt.trades_count:3d} | "
        f"Net={ibs_mkt.net_pnl_rub:9.0f} | "
        f"S2x={ibs_mkt.stress_2x_net_pnl_rub:9.0f} | DD={ibs_mkt.max_dd_pct:5.2f}% | "
        f"dt={_fmt(ibs_mkt.daily_t_stat):>5} | tt={_fmt(ibs_mkt_tt):>5} | "
        f"ACCT={ibs_m_acct} | {ibs_mkt_v}"
    )

    # 2B: tqbr_cross_sectional_momentum (+ LQDT parking)
    xmom_res = run_cross_sectional_momentum_rotation(
        tqbr_common_ctxs,
        label="tqbr_xmom_lqdt",
        config=CrossSectionalMomentumConfig(
            initial_capital_rub=_INITIAL_CAP,
            rebalance_every_days=10,
            top_k=3,
            max_per_cluster=1,
            min_qualifying_for_equity=2,
            park_free_cash_in_lqdt=True,
            use_market_trend_filter=True,
        ),
        lqdt_daily_returns=lqdt_rets,
        benchmark_contexts=imoex_ctxs,
    )
    xmom_nolqdt = run_cross_sectional_momentum_rotation(
        tqbr_common_ctxs,
        label="tqbr_xmom_nolqdt",
        config=CrossSectionalMomentumConfig(
            initial_capital_rub=_INITIAL_CAP,
            rebalance_every_days=10,
            top_k=3,
            max_per_cluster=1,
            min_qualifying_for_equity=2,
            park_free_cash_in_lqdt=False,
            use_market_trend_filter=True,
        ),
        lqdt_daily_returns=None,
        benchmark_contexts=imoex_ctxs,
    )
    xmom_v = _verdict_label(
        trades=xmom_nolqdt.trades_count,
        gross=xmom_nolqdt.gross_pnl_rub,
        costs=xmom_nolqdt.total_costs_rub,
        stress_2x=xmom_nolqdt.stress_2x_net_pnl_rub,
        daily_t=xmom_nolqdt.daily_t_stat,
        max_dd_pct=xmom_nolqdt.max_dd_pct,
    )
    xm_nl_acct = "OK" if xmom_nolqdt.accounting_ok else "FAIL"
    print(
        f"  tqbr_xmom (equity only) | N={xmom_nolqdt.trades_count:3d} | "
        f"Net={xmom_nolqdt.net_pnl_rub:9.0f} | S2x={xmom_nolqdt.stress_2x_net_pnl_rub:9.0f} | "
        f"DD={xmom_nolqdt.max_dd_pct:5.2f}% | dt={_fmt(xmom_nolqdt.daily_t_stat):>5} | "
        f"CAGR={xmom_nolqdt.cagr_pct:5.2f}% | ACCT={xm_nl_acct} | {xmom_v}"
    )
    xm_acct = "OK" if xmom_res.accounting_ok else "FAIL"
    print(
        f"  tqbr_xmom (+LQDT park)  | N={xmom_res.trades_count:3d} | "
        f"Net={xmom_res.net_pnl_rub:9.0f} | S2x={xmom_res.stress_2x_net_pnl_rub:9.0f} | "
        f"DD={xmom_res.max_dd_pct:5.2f}% | dt={_fmt(xmom_res.daily_t_stat):>5} | "
        f"CAGR={xmom_res.cagr_pct:5.2f}% | Cash={xmom_res.avg_cash_parked_pct:4.1f}% | "
        f"Park={xmom_res.cash_parking_income_rub:.0f} | ACCT={xm_acct}"
    )

    # 2C: forts_carry_trend (per_instrument_asymmetric)
    ct_res = run_portfolio_replay(
        forts_ctxs,
        FortsCarryTrendStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.5"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=25,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=Decimal("3.00"),
            max_cluster_risk_pct=Decimal("1.25"),
            funding_preset="per_instrument_asymmetric",
            allow_overnight=True,
        ),
        use_gates=True,
        gate_config=gate,
    )
    ct_tt = _trade_t_stat(ct_res)
    ct_v = _verdict_label(
        trades=ct_res.trades_count,
        gross=ct_res.gross_pnl_rub,
        costs=ct_res.total_costs_rub,
        stress_2x=ct_res.stress_2x_net_pnl_rub,
        daily_t=ct_res.daily_t_stat,
        max_dd_pct=ct_res.max_dd_pct,
        trade_t=ct_tt,
    )
    ct_acct = _acct_ok(ct_res.initial_capital_rub, ct_res.final_equity_rub, ct_res.net_pnl_rub)
    print(
        f"  forts_carry_trend (1d)  | N={ct_res.trades_count:3d} | Net={ct_res.net_pnl_rub:9.0f} | "
        f"S2x={ct_res.stress_2x_net_pnl_rub:9.0f} | DD={ct_res.max_dd_pct:5.2f}% | "
        f"dt={_fmt(ct_res.daily_t_stat):>5} | tt={_fmt(ct_tt):>5} | "
        f"ACCT={ct_acct} | {ct_v}"
    )

    # 2D: pairs_zscore_reversion (FORTS FX long/short + TQBR pref/common long_only_switch)
    fx_results: list[Stage17CEngineResult] = []
    for a, b in _FX_PAIRS:
        ca = store.get_candles(a, Timeframe.D1, limit=2500)
        cb = store.get_candles(b, Timeframe.D1, limit=2500)
        r = run_pairs_zscore_replay(
            ca,
            cb,
            PairsZScoreConfig(
                ticker_a=a,
                ticker_b=b,
                mode="long_short",
                initial_capital_rub=_INITIAL_CAP,
                allocation_pct=Decimal("40.00"),
                lookback=60,
                entry_z=Decimal("2.00"),
                exit_z=Decimal("0.30"),
                max_hold_bars=25,
                slippage_bps=Decimal("3.0"),
            ),
        )
        fx_results.append(r)
        rv = _verdict_label(
            trades=r.trades_count,
            gross=r.gross_pnl_rub,
            costs=r.total_costs_rub,
            stress_2x=r.stress_2x_net_pnl_rub,
            daily_t=r.daily_t_stat,
            max_dd_pct=r.max_dd_pct,
        )
        print(
            f"  pairs FX {a}/{b:7s} | N={r.trades_count:3d} | Net={r.net_pnl_rub:9.0f} | "
            f"S2x={r.stress_2x_net_pnl_rub:9.0f} | DD={r.max_dd_pct:5.2f}% | "
            f"dt={_fmt(r.daily_t_stat):>5} | ACCT={'OK' if r.accounting_ok else 'FAIL'} | {rv}"
        )

    pref_results: list[Stage17CEngineResult] = []
    for a, b in _PREF_PAIRS:
        ca = store.get_candles(a, Timeframe.D1, limit=2500)
        cb = store.get_candles(b, Timeframe.D1, limit=2500)
        r = run_pairs_zscore_replay(
            ca,
            cb,
            PairsZScoreConfig(
                ticker_a=a,
                ticker_b=b,
                mode="long_only_switch",
                initial_capital_rub=_INITIAL_CAP,
                allocation_pct=Decimal("50.00"),
                lookback=60,
                entry_z=Decimal("2.00"),
                exit_z=Decimal("0.30"),
                max_hold_bars=25,
                equity_commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
                slippage_bps=Decimal("4.0"),
            ),
        )
        pref_results.append(r)
        rv = _verdict_label(
            trades=r.trades_count,
            gross=r.gross_pnl_rub,
            costs=r.total_costs_rub,
            stress_2x=r.stress_2x_net_pnl_rub,
            daily_t=r.daily_t_stat,
            max_dd_pct=r.max_dd_pct,
        )
        print(
            f"  pairs SW {a}/{b:5s}   | N={r.trades_count:3d} | Net={r.net_pnl_rub:9.0f} | "
            f"S2x={r.stress_2x_net_pnl_rub:9.0f} | DD={r.max_dd_pct:5.2f}% | "
            f"dt={_fmt(r.daily_t_stat):>5} | ACCT={'OK' if r.accounting_ok else 'FAIL'} | {rv}"
        )

    # ---------------------------------------------------------------- Experiment 3: Grand Portfolio
    print("\n### EXPERIMENT 3: Correlation Matrix & Grand Multi-Asset Portfolio")
    all_engines: dict[str, dict[str, Decimal]] = {
        "FORTS_Trio": {
            d: q2(
                (
                    base_sq.daily_pnl.get(d, ZERO)
                    + base_dn.daily_pnl.get(d, ZERO)
                    + base_ad.daily_pnl.get(d, ZERO)
                )
                / Decimal("3")
            )
            for d in sorted(
                set(base_sq.daily_pnl) | set(base_dn.daily_pnl) | set(base_ad.daily_pnl)
            )
        },
        "TQBR_IBS": ibs_res.daily_pnl,
        "TQBR_XMom": xmom_nolqdt.daily_pnl,
        "FORTS_Carry": ct_res.daily_pnl,
        "Pairs_FX": _merge_daily_pnl(fx_results),
        "Pairs_Pref": _merge_daily_pnl(pref_results),
    }

    names = list(all_engines)
    common_days = sorted(set.intersection(*(set(all_engines[n]) for n in names)))
    print(f"Pairwise daily P&L Pearson correlations ({len(common_days)} common days):")
    header = " " * 13 + "".join(f"{n:>13s}" for n in names)
    print(header)
    for n1 in names:
        v1 = [all_engines[n1][d] for d in common_days]
        row_s = f"{n1:13s}"
        for n2 in names:
            v2 = [all_engines[n2][d] for d in common_days]
            row_s += f"{_pearson_corr_decimal(v1, v2):>13.2f}"
        print(row_s)

    # Only include new engines whose Stress 2x > 0 (honest anti-overfitting gate!).
    grand_map: dict[str, dict[str, Decimal]] = {
        "squeeze": base_sq.daily_pnl,
        "donchian": base_dn.daily_pnl,
        "adaptive": base_ad.daily_pnl,
    }
    included: list[str] = ["FORTS_Trio"]
    best_ibs = (
        ibs_res if ibs_res.stress_2x_net_pnl_rub >= ibs_mkt.stress_2x_net_pnl_rub else ibs_mkt
    )
    if best_ibs.stress_2x_net_pnl_rub > ZERO:
        grand_map["tqbr_ibs"] = best_ibs.daily_pnl
        included.append("TQBR_IBS")
    if xmom_nolqdt.stress_2x_net_pnl_rub > ZERO:
        grand_map["tqbr_xmom"] = xmom_nolqdt.daily_pnl
        included.append("TQBR_XMom")
    if ct_res.stress_2x_net_pnl_rub > ZERO:
        grand_map["forts_carry"] = ct_res.daily_pnl
        included.append("FORTS_Carry")
    fx_s2x = sum((r.stress_2x_net_pnl_rub for r in fx_results), ZERO)
    if fx_s2x > ZERO:
        grand_map["pairs_fx"] = _merge_daily_pnl(fx_results)
        included.append("Pairs_FX")
    pref_s2x = sum((r.stress_2x_net_pnl_rub for r in pref_results), ZERO)
    if pref_s2x > ZERO:
        grand_map["pairs_pref"] = _merge_daily_pnl(pref_results)
        included.append("Pairs_Pref")

    print(f"\nGrand Portfolio survivors (Stress 2x > 0): {included}")
    for vt_pct in (Decimal("10.00"), Decimal("12.00"), Decimal("15.00")):
        _print_vt_row(
            f"Grand + VT {vt_pct:.0f}% (cap 2.5x)",
            grand_map,
            lqdt_rets,
            target_vol=vt_pct,
            max_lev=Decimal("2.50"),
            use_vt=True,
        )


if __name__ == "__main__":
    main()
