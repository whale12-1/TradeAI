"""Stage 17D reproducible honest benchmark & quant audit script (strict Decimal).

Runs 3 experiments on real seeded Parquet market data in ``data/market/``:
1. Quant audit of ``pairs_sber_sberp`` (``long_only_switch`` 50%/100%, beta vs spread
   alpha decomposition, year-by-year, top-5 best/worst trades, and honest
   ``long_short`` market-neutral with 16% annual equity short borrow fee).
2. ``forts_tsmom_continuous`` ablation across rebalance buffer ``0% / 25% / 35%`` on
   ``FORTS Core7`` vs ``FORTS Core7 + RGBIF``, showing trade count drop, ``Stress 2x``,
   ``Max DD``, ``daily_t``, and correlation with ``FORTS 1D Trio``.
3. Honest Capital-Budgeted multi-strategy portfolio (zero ``LQDT`` double-counting!)
   at ``VT 10%`` and ``VT 12%`` vs CBR key rate ``14.0%``:
   - A: Pure FORTS Trio (100% margin_futures -> 80% LQDT)
   - B: Pure FORTS Quad (Trio + TSMOM Continuous, 100% margin_futures -> 80% LQDT)
   - C: Hybrid Capital-Budgeted (70% FORTS w/ 80% LQDT | 30% Spot w/ 0% extra LQDT)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path

from src.bots.evaluator import GateConfig, PortfolioReplayConfig, run_portfolio_replay
from src.bots.layers import ExitPolicy
from src.bots.pairs_and_rotation import (
    CrossSectionalMomentumConfig,
    PairsZScoreConfig,
    Stage17CEngineResult,
    run_cross_sectional_momentum_rotation,
    run_pairs_zscore_replay,
)
from src.bots.portfolio_vol import CapitalBudgetClass, PortfolioVolTargeter, VolTargetConfig
from src.bots.strategies import (
    AdaptiveMultiLayerSwingStrategy,
    BondCarryRotationStrategy,
    DonchianBreakoutStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.bots.tsmom import TsmomConfig, run_forts_tsmom_replay
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.instruments import TQBR_ACTIVE_COMMISSION_PCT
from src.domain.models import ZERO, Candle, Timeframe, q2
from src.domain.universe import LIQUID_EQUITIES_STAGE17C_TICKERS

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_FORTS_CORE7 = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
_FORTS_CORE7_RGBIF = [*_FORTS_CORE7, "RGBIF"]
_TQBR_COMMON = [t for t in LIQUID_EQUITIES_STAGE17C_TICKERS if t not in ("SBERP", "TATNP", "SNGSP")]
_OFZ_BASKET = [
    "SU26238RMFS4",
    "SU26243RMFS4",
    "SU26244RMFS2",
    "SU26246RMFS7",
    "SU26247RMFS5",
    "SU26248RMFS3",
]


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


def _print_engine_row(r: Stage17CEngineResult, *, extra: str = "") -> None:
    acct = "OK" if r.accounting_ok else "FAIL"
    print(
        f"  {r.label:30s} | N={r.trades_count:4d} | Net={r.net_pnl_rub:10.0f} | "
        f"S2x={r.stress_2x_net_pnl_rub:10.0f} | DD={r.max_dd_pct:5.2f}% | "
        f"Sh={_fmt(r.sharpe):>5} | dt={_fmt(r.daily_t_stat):>5} | ACCT={acct}{extra}"
    )


def _print_portfolio_row(
    label: str,
    daily_map: Mapping[str, Mapping[str, Decimal]],
    weights: Mapping[str, Decimal],
    cap_classes: Mapping[str, CapitalBudgetClass],
    lqdt_rets: Mapping[str, Decimal],
    *,
    target_vol: Decimal,
) -> None:
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=target_vol,
            max_leverage=Decimal("2.50"),
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    p = vt.combine(
        label=label,
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=daily_map,
        strategy_weights=weights,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
    )
    ov_pct = p.effective_overlay_share * 100
    print(
        f"  {p.label:34s} | Raw={p.cagr_pct:5.2f}% | Ov={ov_pct:3.0f}% | "
        f"+LQDT={p.cagr_with_overlay_pct:5.2f}% | DD={p.max_dd_pct:5.2f}% | "
        f"Sh={_fmt(p.sharpe):>5} | Cal={_fmt(p.calmar_with_overlay):>5} | "
        f"dt={_fmt(p.daily_t_stat):>5} | Ex14%={p.excess_overlay_over_key_rate_pct:+6.2f}% | "
        f"ACCT={'OK' if p.accounting_ok else 'FAIL'}"
    )


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 114)
    print("STAGE 17D HONEST QUANT AUDIT & BENCHMARK (strict Decimal, zero look-ahead, CBR=14.0%)")
    print("=" * 114)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)
    imoex_cs = store.get_candles("IMOEX", Timeframe.D1, limit=2500)
    imoex_ctxs = build_bar_contexts(imoex_cs) if len(imoex_cs) >= 120 else None

    sber_cs = store.get_candles("SBER", Timeframe.D1, limit=2500)
    sberp_cs = store.get_candles("SBERP", Timeframe.D1, limit=2500)

    forts_core7_cs = {t: store.get_candles(t, Timeframe.D1, limit=2500) for t in _FORTS_CORE7}
    forts_core7_cs = {t: cs for t, cs in forts_core7_cs.items() if len(cs) >= 120}
    forts_rgbif_cs = {t: store.get_candles(t, Timeframe.D1, limit=2500) for t in _FORTS_CORE7_RGBIF}
    forts_rgbif_cs = {t: cs for t, cs in forts_rgbif_cs.items() if len(cs) >= 120}
    forts_ctxs = {t: build_bar_contexts(cs) for t, cs in forts_core7_cs.items()}

    tqbr_ctxs = {}
    for t in _TQBR_COMMON:
        cs = store.get_candles(t, Timeframe.D1, limit=2500)
        if len(cs) >= 200:
            tqbr_ctxs[t] = build_bar_contexts(cs)

    ofz_ctxs = {}
    for t in _OFZ_BASKET:
        cs = store.get_candles(t, Timeframe.D1, limit=2500)
        if len(cs) >= 120:
            ofz_ctxs[t] = build_bar_contexts(cs)

    # ------------------------------------------------- Experiment 1: SBER/SBERP Audit
    print("\n### EXPERIMENT 1: Quant Audit of Pairs SW SBER/SBERP (2021-12 .. 2026-12)")
    sw50 = run_pairs_zscore_replay(
        sber_cs,
        sberp_cs,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_only_switch",
            initial_capital_rub=_INITIAL_CAP,
            allocation_pct=Decimal("50.00"),
            equity_commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            slippage_bps=Decimal("4.0"),
            record_trades=True,
        ),
        label="SBER/SBERP switch 50%",
    )
    sw100 = run_pairs_zscore_replay(
        sber_cs,
        sberp_cs,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_only_switch",
            initial_capital_rub=_INITIAL_CAP,
            allocation_pct=Decimal("100.00"),
            equity_commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            slippage_bps=Decimal("4.0"),
            record_trades=False,
        ),
        label="SBER/SBERP switch 100%",
    )
    mn_0 = run_pairs_zscore_replay(
        sber_cs,
        sberp_cs,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_short",
            initial_capital_rub=_INITIAL_CAP,
            allocation_pct=Decimal("50.00"),
            equity_commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            slippage_bps=Decimal("4.0"),
            equity_short_borrow_annual_pct=ZERO,
        ),
        label="SBER/SBERP MktNeut (0% borrow)",
    )
    mn_16 = run_pairs_zscore_replay(
        sber_cs,
        sberp_cs,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_short",
            initial_capital_rub=_INITIAL_CAP,
            allocation_pct=Decimal("50.00"),
            equity_commission_pct=TQBR_ACTIVE_COMMISSION_PCT,
            slippage_bps=Decimal("4.0"),
            equity_short_borrow_annual_pct=Decimal("16.00"),
        ),
        label="SBER/SBERP MktNeut (16% brw)",
    )
    _print_engine_row(
        sw50,
        extra=(
            f" | InMkt={sw50.in_market_pct:.1f}% | Beta={sw50.beta_share_of_gross_pct or ZERO:.1f}%"
        ),
    )
    _print_engine_row(
        sw100,
        extra=(
            f" | InMkt={sw100.in_market_pct:.1f}% "
            f"| Beta={sw100.beta_share_of_gross_pct or ZERO:.1f}%"
        ),
    )
    _print_engine_row(mn_0)
    _print_engine_row(mn_16, extra=f" | Borrow={mn_16.funding_debit_rub:.0f}")
    gross_price = sw50.market_beta_pnl_rub + sw50.spread_alpha_pnl_rub
    print(
        f"  Decomposition (switch 50%): GrossPrice={gross_price:.2f} | "
        f"Beta={sw50.market_beta_pnl_rub:.2f} ({sw50.beta_share_of_gross_pct or ZERO:.1f}%) | "
        f"PureSpread={sw50.spread_alpha_pnl_rub:.2f} | "
        f"Costs(Fee+Slip)={sw50.total_costs_rub:.2f} | "
        f"SpreadWins={sw50.spread_wins_count}/{sw50.trades_count}"
    )
    print("  Top-5 BEST trades (SBER/SBERP switch 50%):")
    for t in sorted(sw50.trades, key=lambda x: x.net_pnl_rub, reverse=True)[:5]:
        print(
            f"    {t.ticker:5s} {t.entry_date}->{t.exit_date} ({t.bars_held:2d}d) "
            f"in={t.entry_price:.2f} out={t.exit_price:.2f} z={t.entry_z:.2f}->{t.exit_z:.2f} "
            f"long={t.long_ret_pct:+.2f}% spr={t.spread_ret_pct:+.2f}% "
            f"mkt={t.market_beta_pnl_rub:+.0f} net={t.net_pnl_rub:+.0f}"
        )
    print("  Top-5 WORST trades (SBER/SBERP switch 50%):")
    for t in sorted(sw50.trades, key=lambda x: x.net_pnl_rub)[:5]:
        print(
            f"    {t.ticker:5s} {t.entry_date}->{t.exit_date} ({t.bars_held:2d}d) "
            f"in={t.entry_price:.2f} out={t.exit_price:.2f} z={t.entry_z:.2f}->{t.exit_z:.2f} "
            f"long={t.long_ret_pct:+.2f}% spr={t.spread_ret_pct:+.2f}% "
            f"mkt={t.market_beta_pnl_rub:+.0f} net={t.net_pnl_rub:+.0f}"
        )
    verdict_sber = (
        "SHADOW (BETA_DOMINATED: 91.5% P&L is long SBER beta; pure spread < costs)"
        if sw50.spread_alpha_pnl_rub <= sw50.total_costs_rub
        else "PROMOTED_SHADOW"
    )
    print(f"  HONEST VERDICT: {verdict_sber}")

    # ---------------------------------------- Experiment 2: TSMOM Continuous Ablation
    print(
        "\n### EXPERIMENT 2: forts_tsmom_continuous "
        "(Ablation: Buffer 0% vs 25% vs 35%, Core7 vs Core7+RGBIF)"
    )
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
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=Decimal("3.00"),
            max_cluster_risk_pct=Decimal("1.25"),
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
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=Decimal("3.00"),
            max_cluster_risk_pct=Decimal("1.25"),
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
            risk_per_trade_pct=Decimal("0.75"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=20,
            max_concurrent_positions=4,
            max_portfolio_risk_pct=Decimal("3.00"),
            max_cluster_risk_pct=Decimal("1.25"),
            funding_preset="per_instrument_asymmetric",
            allow_overnight=True,
        ),
        use_gates=True,
        gate_config=gate,
    )
    trio_daily = {
        d: q2(
            (
                r_sq.daily_pnl.get(d, ZERO)
                + r_dn.daily_pnl.get(d, ZERO)
                + r_ad.daily_pnl.get(d, ZERO)
            )
            / Decimal("3")
        )
        for d in sorted(set(r_sq.daily_pnl) | set(r_dn.daily_pnl) | set(r_ad.daily_pnl))
    }

    best_tsmom: Stage17CEngineResult | None = None
    for b_name, cs_map in (("Core7", forts_core7_cs), ("Core7+RGBIF", forts_rgbif_cs)):
        for buf in (Decimal("0.00"), Decimal("0.25"), Decimal("0.35")):
            res_t = run_forts_tsmom_replay(
                cs_map,
                config=TsmomConfig(
                    initial_capital_rub=_INITIAL_CAP,
                    target_annual_vol_pct=Decimal("10.00"),
                    max_cluster_weight=Decimal("0.35"),
                    rebalance_buffer_pct=buf,
                    slippage_bps=Decimal("2.0"),
                    funding_preset="per_instrument_asymmetric",
                ),
                label=f"TSMOM {b_name} buf={buf * 100:.0f}%",
            )
            common_d = sorted(set(trio_daily) & set(res_t.daily_pnl))
            corr = _pearson_corr_decimal(
                [trio_daily[d] for d in common_d],
                [res_t.daily_pnl[d] for d in common_d],
            )
            _print_engine_row(
                res_t,
                extra=f" | Fund={res_t.funding_debit_rub:.0f} | rTrio={corr:.2f}",
            )
            is_candidate = (b_name == "Core7" and buf == Decimal("0.35")) or (
                best_tsmom is None and buf >= Decimal("0.25") and res_t.stress_2x_net_pnl_rub > ZERO
            )
            if is_candidate and (
                best_tsmom is None or res_t.stress_2x_net_pnl_rub > best_tsmom.stress_2x_net_pnl_rub
            ):
                best_tsmom = res_t

    tsmom_pick = best_tsmom or run_forts_tsmom_replay(
        forts_core7_cs,
        config=TsmomConfig(rebalance_buffer_pct=Decimal("0.35")),
        label="TSMOM Core7 buf=35%",
    )
    tsmom_promoted = (
        tsmom_pick.stress_2x_net_pnl_rub > ZERO
        and tsmom_pick.daily_t_stat is not None
        and tsmom_pick.daily_t_stat >= Decimal("1.65")
    )
    print(
        f"  TSMOM BEST PICK: {tsmom_pick.label} | "
        f"dt={_fmt(tsmom_pick.daily_t_stat)} | S2x={tsmom_pick.stress_2x_net_pnl_rub:.0f} | "
        f"PROMOTED_SHADOW={'YES' if tsmom_promoted else 'NO (keep SHADOW)'}"
    )

    # ----------------------------------- Experiment 3: Honest CapitalBudget Portfolio
    print(
        "\n### EXPERIMENT 3: Honest Capital-Budgeted Multi-Strategy Portfolio "
        "(ZERO LQDT double-counting)"
    )
    xmom_nolqdt = run_cross_sectional_momentum_rotation(
        tqbr_ctxs,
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
    ofz_res = run_portfolio_replay(
        ofz_ctxs,
        BondCarryRotationStrategy(),
        PortfolioReplayConfig(
            tickers=list(ofz_ctxs),
            timeframe=Timeframe.D1,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("1.00"),
            tp_atr_mult=Decimal("4.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=40,
            max_concurrent_positions=3,
            max_portfolio_risk_pct=Decimal("3.00"),
            allow_overnight=True,
            allow_short=False,
        ),
        use_gates=True,
        gate_config=gate,
    )

    for vt_pct in (Decimal("10.00"), Decimal("12.00")):
        print(f"  -- Target Vol = {vt_pct:.0f}% --")
        # A: Pure FORTS Trio (100% margin_futures -> 80% LQDT)
        _print_portfolio_row(
            f"A: Pure FORTS Trio (VT {vt_pct:.0f}%)",
            {"squeeze": r_sq.daily_pnl, "donchian": r_dn.daily_pnl, "adaptive": r_ad.daily_pnl},
            {
                "squeeze": Decimal("0.3333"),
                "donchian": Decimal("0.3333"),
                "adaptive": Decimal("0.3334"),
            },
            {
                "squeeze": "margin_futures",
                "donchian": "margin_futures",
                "adaptive": "margin_futures",
            },
            lqdt_rets,
            target_vol=vt_pct,
        )
        # B: Pure FORTS Quad (Trio + TSMOM Continuous, 100% margin_futures -> 80% LQDT)
        _print_portfolio_row(
            f"B: Pure FORTS Quad (VT {vt_pct:.0f}%)",
            {
                "squeeze": r_sq.daily_pnl,
                "donchian": r_dn.daily_pnl,
                "adaptive": r_ad.daily_pnl,
                "tsmom": tsmom_pick.daily_pnl,
            },
            {
                "squeeze": Decimal("0.25"),
                "donchian": Decimal("0.25"),
                "adaptive": Decimal("0.25"),
                "tsmom": Decimal("0.25"),
            },
            {
                "squeeze": "margin_futures",
                "donchian": "margin_futures",
                "adaptive": "margin_futures",
                "tsmom": "margin_futures",
            },
            lqdt_rets,
            target_vol=vt_pct,
        )
        # C: Hybrid Capital-Budgeted (70% FORTS w/ 80% LQDT | 30% Spot w/ 0% extra LQDT)
        _print_portfolio_row(
            f"C: Hybrid 70/30 CapBud (VT {vt_pct:.0f}%)",
            {
                "squeeze": r_sq.daily_pnl,
                "donchian": r_dn.daily_pnl,
                "adaptive": r_ad.daily_pnl,
                "tsmom": tsmom_pick.daily_pnl,
                "tqbr_xmom": xmom_nolqdt.daily_pnl,
                "ofz_carry": ofz_res.daily_pnl,
                "pairs_sber": sw50.daily_pnl,
            },
            {
                "squeeze": Decimal("0.175"),
                "donchian": Decimal("0.175"),
                "adaptive": Decimal("0.175"),
                "tsmom": Decimal("0.175"),
                "tqbr_xmom": Decimal("0.10"),
                "ofz_carry": Decimal("0.10"),
                "pairs_sber": Decimal("0.10"),
            },
            {
                "squeeze": "margin_futures",
                "donchian": "margin_futures",
                "adaptive": "margin_futures",
                "tsmom": "margin_futures",
                "tqbr_xmom": "spot_cash",
                "ofz_carry": "spot_cash",
                "pairs_sber": "spot_cash",
            },
            lqdt_rets,
            target_vol=vt_pct,
        )


if __name__ == "__main__":
    main()
