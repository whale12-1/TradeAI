"""Stage 17B reproducible honest benchmark script.

Runs 3 experiments on real seeded Parquet market data in ``data/market/``:
1. Liquid OFZ-PD bonds (``bond_carry_rotation`` + ``RGBIF``) vs Buy&Hold and ``LQDT``/``TMON``.
2. Multi-strategy portfolio (FORTS 1D Trio + Vol-Targeting 10%/12% + Cash-Overlay 80% LQDT
   + optional Bond Carry Rotation) with excess return vs CBR Key Rate (14.0%).
3. Passive limit pullback (``passive_pullback_reversion``) on crypto perpetuals and
   ``SPBDMFUT`` neo-assets (``1h`` / ``4h``) — checking if removing spread crossing beats costs.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    run_portfolio_replay,
)
from src.bots.layers import ExitPolicy
from src.bots.portfolio_vol import PortfolioVolTargeter, VolTargetConfig
from src.bots.strategies import (
    AdaptiveMultiLayerSwingStrategy,
    BondCarryRotationStrategy,
    DonchianBreakoutStrategy,
    PassivePullbackReversionStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Candle, Timeframe, q2

_INITIAL_CAP = Decimal("1000000.00")
_FORTS_BASKET = ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "EURRUBF", "SBERF", "GAZPF"]
_OFZ_BASKET = [
    "SU26238RMFS4",
    "SU26243RMFS4",
    "SU26244RMFS2",
    "SU26246RMFS7",
    "SU26247RMFS5",
    "SU26248RMFS3",
]
_CRYPTO_BASKET = ["BTCUSDF", "ETHUSDF", "SOLUSDF"]
_NEO_BASKET = ["TSLAPERPA", "NVDAPERPA", "AMDPERPA", "COINPERPA", "AAPLPERPA", "AMZNPERPA"]


def _aggregate_1h_to_4h(candles: Sequence[Candle]) -> list[Candle]:
    buckets: dict[datetime, list[Candle]] = {}
    for c in sorted(candles, key=lambda x: x.ts):
        ts = c.ts.replace(tzinfo=UTC) if c.ts.tzinfo is None else c.ts.astimezone(UTC)
        b_hour = (ts.hour // 4) * 4
        key = ts.replace(hour=b_hour, minute=0, second=0, microsecond=0)
        buckets.setdefault(key, []).append(c)
    out: list[Candle] = []
    for key in sorted(buckets):
        grp = buckets[key]
        out.append(
            Candle(
                ticker=grp[0].ticker,
                timeframe=Timeframe.H4,
                ts=key,
                open=grp[0].open,
                high=max(x.high for x in grp),
                low=min(x.low for x in grp),
                close=grp[-1].close,
                volume=sum(x.volume for x in grp),
            )
        )
    return out


def _daily_returns_from_candles(candles: Sequence[Candle]) -> dict[str, Decimal]:
    ordered = sorted(candles, key=lambda c: c.ts)
    rets: dict[str, Decimal] = {}
    for i in range(1, len(ordered)):
        prev_c = ordered[i - 1].close
        cur_c = ordered[i].close
        if prev_c > ZERO:
            d_key = ordered[i].ts.date().isoformat()
            rets[d_key] = (cur_c - prev_c) / prev_c
    return rets


def _annualized_return_pct(candles: Sequence[Candle]) -> Decimal:
    ordered = sorted(candles, key=lambda c: c.ts)
    if len(ordered) < 2 or ordered[0].close <= ZERO or ordered[-1].close <= ZERO:
        return ZERO
    days = max(1, (ordered[-1].ts.date() - ordered[0].ts.date()).days)
    ratio = float(ordered[-1].close / ordered[0].close)
    return q2((Decimal(str(ratio ** (365.0 / days))) - Decimal("1")) * Decimal("100"))


def _check_acct(res: object) -> str:
    init = getattr(res, "initial_capital_rub", ZERO)
    final = getattr(res, "final_equity_rub", ZERO)
    net = getattr(res, "net_pnl_rub", ZERO)
    return "OK" if q2(final) == q2(init + net) else "FAIL"


def _fmt(v: Decimal | None) -> str:
    return f"{v:.2f}" if v is not None else "—"


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = Path(__file__).resolve().parents[2] / "data" / "market"
    store = MarketStore(market_dir)
    gate = GateConfig()

    print("=" * 92)
    print("STAGE 17B HONEST BENCHMARK REPORT (strict Decimal, zero look-ahead, Stress 2x)")
    print("=" * 92)

    # ------------------------------------------------------------------ Experiment 1: OFZ Bonds
    print(
        "\n### EXPERIMENT 1: Liquid OFZ-PD Bonds (bond_carry_rotation + RGBIF) vs Buy&Hold / LQDT"
    )
    ofz_ctxs = {}
    for t in _OFZ_BASKET:
        cs = store.get_candles(t, Timeframe.D1, limit=2000)
        if len(cs) >= 80:
            ofz_ctxs[t] = build_bar_contexts(cs)
    rgbif_cs = store.get_candles("RGBIF", Timeframe.D1, limit=2000)
    if len(rgbif_cs) >= 80:
        ofz_ctxs["RGBIF"] = build_bar_contexts(rgbif_cs)

    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2000)
    tmon_cs = store.get_candles("TMON", Timeframe.D1, limit=2000)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)
    print(
        "Benchmark Buy&Hold (price-only ann%): "
        f"LQDT={_annualized_return_pct(lqdt_cs)}% ({len(lqdt_cs)}d), "
        f"TMON={_annualized_return_pct(tmon_cs)}% ({len(tmon_cs)}d)"
    )
    for t in ("SU26238RMFS4", "SU26243RMFS4"):
        cs = store.get_candles(t, Timeframe.D1, limit=2000)
        if cs:
            print(
                f"  {t} price-only ann%={_annualized_return_pct(cs)}% "
                f"({len(cs)}d, last={cs[-1].close})"
            )

    bond_cfg = PortfolioReplayConfig(
        tickers=list(ofz_ctxs.keys()),
        timeframe=Timeframe.D1,
        initial_capital_rub=_INITIAL_CAP,
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=40,
        max_concurrent_positions=3,
        max_portfolio_risk_pct=Decimal("3.00"),
        max_cluster_risk_pct=Decimal("2.50"),
        allow_overnight=True,
        execution_mode="limit_pullback",
        limit_ttl_bars=2,
    )
    bond_res = run_portfolio_replay(
        ofz_ctxs,
        BondCarryRotationStrategy(),
        bond_cfg,
        use_gates=True,
        gate_config=gate,
    )
    print(
        f"bond_carry_rotation (TQOB+RGBIF): trades={bond_res.trades_count} | "
        f"Net={bond_res.net_pnl_rub:.0f} RUB | CarryCredit={bond_res.funding_credit_rub:.0f} RUB | "
        f"Stress2x={bond_res.stress_2x_net_pnl_rub:.0f} RUB | DD={bond_res.max_dd_pct:.2f}% | "
        f"daily_t={_fmt(bond_res.daily_t_stat)} | "
        f"ACCT={_check_acct(bond_res)}"
    )

    # ------------------------------------------------------------------ Experiment 2: Portfolio
    print("\n### EXPERIMENT 2: FORTS 1D Trio + Vol-Targeting + Cash-Overlay (80% LQDT) vs CBR 14%")
    forts_ctxs = {}
    for t in _FORTS_BASKET:
        cs = store.get_candles(t, Timeframe.D1, limit=2500)
        if len(cs) >= 120:
            forts_ctxs[t] = build_bar_contexts(cs)

    squeeze_exit = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
    )
    res_squeeze = run_portfolio_replay(
        forts_ctxs,
        VolatilitySqueezeStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs.keys()),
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
    res_donchian = run_portfolio_replay(
        forts_ctxs,
        DonchianBreakoutStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs.keys()),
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
    res_adaptive = run_portfolio_replay(
        forts_ctxs,
        AdaptiveMultiLayerSwingStrategy(),
        PortfolioReplayConfig(
            tickers=list(forts_ctxs.keys()),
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

    for lbl, r in (
        ("squeeze+SmartExit", res_squeeze),
        ("donchian+Cluster", res_donchian),
        ("adaptive_swing", res_adaptive),
    ):
        print(
            f"  {lbl:20s}: trades={r.trades_count:3d} | Net={r.net_pnl_rub:9.0f} | "
            f"Stress2x={r.stress_2x_net_pnl_rub:8.0f} | DD={r.max_dd_pct:5.2f}% | "
            f"daily_t={_fmt(r.daily_t_stat)} | ACCT={_check_acct(r)}"
        )

    trio_daily = {
        "squeeze": res_squeeze.daily_pnl,
        "donchian": res_donchian.daily_pnl,
        "adaptive": res_adaptive.daily_pnl,
    }
    trio_plus_bonds_daily = {**trio_daily, "bond_carry": bond_res.daily_pnl}

    print("\nPortfolio Combinations (Cash-Overlay = 80% LQDT daily return, CBR = 14.00%):")
    for label, d_map, target_vol, use_vt in (
        ("Trio (Equal, no VT)", trio_daily, Decimal("12.00"), False),
        ("Trio (VT 10%)", trio_daily, Decimal("10.00"), True),
        ("Trio (VT 12%)", trio_daily, Decimal("12.00"), True),
        ("Trio+Bonds (VT 10%)", trio_plus_bonds_daily, Decimal("10.00"), True),
        ("Trio+Bonds (VT 12%)", trio_plus_bonds_daily, Decimal("12.00"), True),
    ):
        vt = PortfolioVolTargeter(
            VolTargetConfig(
                target_annual_vol_pct=target_vol,
                cash_overlay_share=Decimal("0.80"),
                cbr_key_rate_pct=Decimal("14.00"),
            )
        )
        p = vt.combine(
            label=label,
            initial_capital_rub=_INITIAL_CAP,
            strategy_daily_pnl=d_map,
            cash_overlay_daily_returns=lqdt_rets,
            use_vol_targeting=use_vt,
        )
        print(
            f"  {p.label:22s}: CAGR={p.cagr_pct:5.2f}% | "
            f"CAGR+LQDT={p.cagr_with_overlay_pct:5.2f}% | "
            f"DD={p.max_dd_pct:5.2f}% | Calmar={_fmt(p.calmar)} | Sharpe={_fmt(p.sharpe)} | "
            f"daily_t={_fmt(p.daily_t_stat)} | "
            f"Excess(Ov-14%)={p.excess_overlay_over_key_rate_pct:+.2f}% | "
            f"avgScale={p.avg_scale_factor:.2f} | ACCT={'OK' if p.accounting_ok else 'FAIL'}"
        )

    # ------------------------------------------------------------------ Experiment 3: Pullback
    print("\n### EXPERIMENT 3: passive_pullback_reversion (limit_pullback) on Crypto & Neo-Assets")
    for grp_name, tickers, tf in (
        ("Crypto FORTS 1h", _CRYPTO_BASKET, Timeframe.H1),
        ("Crypto FORTS 4h", _CRYPTO_BASKET, Timeframe.H4),
        ("Neo SPBDMFUT 1h", _NEO_BASKET, Timeframe.H1),
        ("Neo SPBDMFUT 4h", _NEO_BASKET, Timeframe.H4),
    ):
        ctxs = {}
        for t in tickers:
            raw_1h = store.get_candles(t, Timeframe.H1, limit=5000)
            cs = raw_1h if tf == Timeframe.H1 else _aggregate_1h_to_4h(raw_1h)
            if len(cs) >= 80:
                ctxs[t] = build_bar_contexts(cs)
        if not ctxs:
            print(f"  {grp_name:18s}: INSUFFICIENT_DATA")
            continue
        p_cfg = PortfolioReplayConfig(
            tickers=list(ctxs.keys()),
            timeframe=tf,
            initial_capital_rub=_INITIAL_CAP,
            risk_per_trade_pct=Decimal("0.50"),
            tp_atr_mult=Decimal("2.5"),
            sl_atr_mult=Decimal("1.5"),
            time_exit_bars=12,
            max_concurrent_positions=3,
            max_portfolio_risk_pct=Decimal("1.50"),
            execution_mode="limit_pullback",
            limit_ttl_bars=2,
            funding_preset="per_instrument_asymmetric",
            allow_overnight=(tf == Timeframe.H4),
        )
        r = run_portfolio_replay(
            ctxs,
            PassivePullbackReversionStrategy(),
            p_cfg,
            use_gates=True,
            gate_config=gate,
        )
        is_cost_dom = r.trades_count > 0 and (
            r.gross_pnl_rub <= ZERO
            or (r.total_costs_rub > (abs(r.gross_pnl_rub) * Decimal("0.80")))
        )
        status = (
            "PROMOTED_CANDIDATE"
            if (
                r.trades_count >= 25
                and r.stress_2x_net_pnl_rub > ZERO
                and (r.daily_t_stat or ZERO) >= Decimal("1.65")
            )
            else (
                "COST_DOMINATED"
                if is_cost_dom
                else ("LOW_SAMPLE" if r.trades_count < 25 else "REJECTED_OOS")
            )
        )
        print(
            f"  {grp_name:18s}: trades={r.trades_count:3d} | Net={r.net_pnl_rub:9.0f} | "
            f"Stress2x={r.stress_2x_net_pnl_rub:9.0f} | DD={r.max_dd_pct:5.2f}% | "
            f"daily_t={_fmt(r.daily_t_stat)} | status={status} | ACCT={_check_acct(r)}"
        )


if __name__ == "__main__":
    main()
