"""Reproducible Stage 15B R&D benchmark over local FORTS perpetual candle cache.

Runs honest shared-equity Walk-Forward evaluations (strict Decimal, embargo, 2x stress,
no gate weakening) across:
  * timeframes: 4h and 1d
  * execution modes: market_next_open and limit_pullback
  * funding presets: zero and per_instrument_asymmetric
  * strategies: swing baseline + 3 new Stage 15B tactics + composite_regime_orchestrator
  * ML Meta-Labeling A/B: off vs meta_gate vs meta_sizing (l2_logistic)
  * pairwise daily return correlation matrix + combined multi-strategy equity curve
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    compute_daily_equity_stats,
    run_portfolio_replay,
)
from src.bots.search import (
    BotSearchRequest,
    CandidateParams,
    build_strategy,
    build_walk_forward_folds,
    evaluate_portfolio_candidate,
)
from src.bots.strategies import build_bar_contexts
from src.db.market_store import MarketStore
from src.domain.models import ZERO, Timeframe, q2, q4
from src.domain.universe import EXTENDED_FORTS_PERPETUAL_TICKERS

MARKET_DIR = Path(__file__).resolve().parents[2] / "data" / "market"

BENCH_STRATEGIES: tuple[str, ...] = (
    "donchian_breakout",
    "volatility_squeeze",
    "regime_swing_pullback",
    "vwap_pullback",
    "mean_reversion_zscore",
    "keltner_impulse",
    "exhaustion_reversion",
    "breakout_retest",
    "composite_regime_orchestrator",
)


def _fmt(val: Decimal | None) -> str:
    if val is None:
        return "—"
    return format(val, "f")


def _pearson_corr_decimal(xs: list[Decimal], ys: list[Decimal]) -> Decimal | None:
    if len(xs) != len(ys) or len(xs) < 10:
        return None
    n = Decimal(len(xs))
    mx = sum(xs, ZERO) / n
    my = sum(ys, ZERO) / n
    cov = sum(((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)), ZERO)
    vx = sum(((x - mx) * (x - mx) for x in xs), ZERO)
    vy = sum(((y - my) * (y - my) for y in ys), ZERO)
    if vx <= ZERO or vy <= ZERO:
        return None
    return q4(cov / (vx.sqrt() * vy.sqrt()))


def _print_inventory(store: MarketStore) -> list[str]:
    print("=== FORTS Cache Inventory ===")
    available_forts: list[str] = []
    for ticker in EXTENDED_FORTS_PERPETUAL_TICKERS:
        c1d = store.get_candles(ticker, Timeframe.D1, limit=5000)
        c1h = store.get_candles(ticker, Timeframe.H1, limit=20000)
        c4h = store.get_candles(ticker, Timeframe.H4, limit=10000)
        if c1d or c1h or c4h:
            available_forts.append(ticker)
        d_span = f"{c1d[0].ts.date()}..{c1d[-1].ts.date()}" if c1d else "—"
        h_span = f"{c1h[0].ts.date()}..{c1h[-1].ts.date()}" if c1h else "—"
        print(
            f"  {ticker:<8} 1d={len(c1d):>5} ({d_span}) | "
            f"1h={len(c1h):>6} ({h_span}) | 4h={len(c4h):>5}"
        )
    print()
    return available_forts


def _default_params(strategy_id: str, tf: Timeframe) -> CandidateParams:
    if strategy_id == "exhaustion_reversion":
        te = 8 if tf == Timeframe.H4 else 6
        return CandidateParams(
            strategy_id=strategy_id,
            tp_atr_mult=Decimal("2.5"),
            sl_atr_mult=Decimal("1.8"),
            time_exit_bars=te,
            session_filter="all",
            commission_pct=Decimal("0.01"),
        )
    if strategy_id == "breakout_retest":
        te = 16 if tf == Timeframe.H4 else 12
        return CandidateParams(
            strategy_id=strategy_id,
            tp_atr_mult=Decimal("3.5"),
            sl_atr_mult=Decimal("1.8"),
            time_exit_bars=te,
            session_filter="all",
            commission_pct=Decimal("0.01"),
        )
    te = 24 if tf == Timeframe.H4 else 18
    return CandidateParams(
        strategy_id=strategy_id,
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=te,
        session_filter="all",
        commission_pct=Decimal("0.01"),
    )


def main() -> int:
    store = MarketStore(MARKET_DIR)
    tickers = _print_inventory(store)
    if not tickers:
        print("No FORTS perpetual candles found in local cache.")
        return 1

    print(f"Benchmark started at {datetime.now(UTC).isoformat()} | basket={tickers}\n")
    gate_cfg = GateConfig()

    # Load contexts once per timeframe.
    ctxs_by_tf: dict[Timeframe, dict[str, list[Any]]] = {}
    folds_by_tf: dict[Timeframe, dict[str, list[Any]]] = {}
    for tf in (Timeframe.H4, Timeframe.D1):
        c_map: dict[str, list[Any]] = {}
        f_map: dict[str, list[Any]] = {}
        limit = 8000 if tf == Timeframe.H4 else 3000
        min_train = 220 if tf == Timeframe.H4 else 120
        min_test = 120 if tf == Timeframe.H4 else 60
        embargo = 24 if tf == Timeframe.H4 else 18
        for t in tickers:
            candles = store.get_candles(t, tf, limit=limit)
            if len(candles) < (min_train + min_test + embargo):
                continue
            ctxs = build_bar_contexts(candles)
            folds = build_walk_forward_folds(
                len(ctxs),
                folds=3,
                embargo_bars=embargo,
                min_train_bars=min_train,
                min_test_bars=min_test,
            )
            c_map[t] = ctxs
            f_map[t] = folds
        ctxs_by_tf[tf] = c_map
        folds_by_tf[tf] = f_map

    # 1. Main strategy comparison across (4h/1d, market/limit, zero/per_instrument_asymmetric).
    print("=== Strategy Shared-Equity OOS Comparison (No ML) ===")
    header = (
        f"{'TF':<3} {'MODE':<16} {'FUND':<10} {'STRATEGY':<30} "
        f"{'TRD':>4} {'NET ₽':>11} {'STRESS2×':>11} {'DD%':>6} {'day_t':>7} {'trd_t':>7} VERDICT"
    )
    print(header)
    print("-" * len(header))

    daily_series_by_strat: dict[str, dict[str, Decimal]] = {}
    best_by_strat: dict[str, tuple[Decimal, Timeframe, str, str]] = {}

    for tf in (Timeframe.H4, Timeframe.D1):
        c_map = ctxs_by_tf[tf]
        f_map = folds_by_tf[tf]
        if not c_map:
            continue
        for exec_mode in ("market_next_open", "limit_pullback"):
            for funding in ("zero", "per_instrument_asymmetric"):
                req = BotSearchRequest(
                    tickers=list(c_map.keys()),
                    timeframes=[tf],
                    execution_mode=exec_mode,  # type: ignore[arg-type]
                    limit_offset_atr=Decimal("0.20") if exec_mode == "limit_pullback" else ZERO,
                    limit_ttl_bars=3 if exec_mode == "limit_pullback" else 1,
                    funding_preset=funding,  # type: ignore[arg-type]
                    preset="conservative_shadow",
                    enable_meta_labeling="off",
                )
                for sid in BENCH_STRATEGIES:
                    params = _default_params(sid, tf)
                    res = evaluate_portfolio_candidate(
                        tickers=list(c_map.keys()),
                        timeframe=tf,
                        params=params,
                        contexts_by_ticker=c_map,
                        folds_by_ticker=f_map,
                        request=req,
                        gate_config=gate_cfg,
                    )
                    if (
                        exec_mode in ("market_next_open", "limit_pullback")
                        and funding == "per_instrument_asymmetric"
                    ):
                        short_fund = "per_asym"
                        print(
                            f"{tf.value:<3} {exec_mode:<16} {short_fund:<10} {sid:<30} "
                            f"{res.oos_trades:>4} {_fmt(res.oos_net_pnl_rub):>11} "
                            f"{_fmt(res.stress_2x_net_pnl_rub):>11} "
                            f"{_fmt(res.portfolio_max_dd_pct):>6} "
                            f"{_fmt(res.daily_t_stat):>7} {_fmt(res.oos_t_stat):>7} "
                            f"{res.verdict}"
                        )
                    elif funding == "zero" and exec_mode == "market_next_open":
                        print(
                            f"{tf.value:<3} {exec_mode:<16} {'zero':<10} {sid:<30} "
                            f"{res.oos_trades:>4} {_fmt(res.oos_net_pnl_rub):>11} "
                            f"{_fmt(res.stress_2x_net_pnl_rub):>11} "
                            f"{_fmt(res.portfolio_max_dd_pct):>6} "
                            f"{_fmt(res.daily_t_stat):>7} {_fmt(res.oos_t_stat):>7} "
                            f"{res.verdict}"
                        )
                    if funding == "per_instrument_asymmetric" and res.oos_trades > 0:
                        score = res.daily_t_stat if res.daily_t_stat is not None else Decimal("-99")
                        prev = best_by_strat.get(sid)
                        if prev is None or score > prev[0]:
                            best_by_strat[sid] = (score, tf, exec_mode, funding)

    # 2. Honest A/B: No-ML vs ML Meta-Labeling (meta_gate & meta_sizing) on 4h & 1d.
    print("\n=== Purged Walk-Forward ML Meta-Labeling A/B (per_instrument_asymmetric) ===")
    ab_hdr = (
        f"{'TF':<3} {'MODE':<11} {'STRATEGY':<30} "
        f"{'base_t':>7} {'ml_t':>7} {'Δt':>8} {'base_DD':>7} {'ml_DD':>7} "
        f"{'FILT':>4} {'PURG':>4} {'TRD':>4} IMPROVED"
    )
    print(ab_hdr)
    print("-" * len(ab_hdr))
    ab_strats = (
        "keltner_impulse",
        "exhaustion_reversion",
        "breakout_retest",
        "composite_regime_orchestrator",
        "donchian_breakout",
        "volatility_squeeze",
    )
    for tf in (Timeframe.H4, Timeframe.D1):
        c_map = ctxs_by_tf[tf]
        f_map = folds_by_tf[tf]
        if not c_map:
            continue
        for ml_mode in ("meta_gate", "meta_sizing"):
            req = BotSearchRequest(
                tickers=list(c_map.keys()),
                timeframes=[tf],
                execution_mode="market_next_open",
                funding_preset="per_instrument_asymmetric",
                preset="conservative_shadow",
                enable_meta_labeling=ml_mode,  # type: ignore[arg-type]
                meta_model_kind="l2_logistic",
                meta_min_prob=Decimal("0.50"),
            )
            for sid in ab_strats:
                params = _default_params(sid, tf)
                res = evaluate_portfolio_candidate(
                    tickers=list(c_map.keys()),
                    timeframe=tf,
                    params=params,
                    contexts_by_ticker=c_map,
                    folds_by_ticker=f_map,
                    request=req,
                    gate_config=gate_cfg,
                )
                print(
                    f"{tf.value:<3} {ml_mode:<11} {sid:<30} "
                    f"{_fmt(res.baseline_daily_t_stat):>7} {_fmt(res.ml_daily_t_stat):>7} "
                    f"{_fmt(res.delta_daily_t_stat):>8} "
                    f"{_fmt(res.baseline_max_dd_pct):>7} {_fmt(res.ml_max_dd_pct):>7} "
                    f"{res.ml_filtered_signals_count:>4} {res.ml_purged_train_events:>4} "
                    f"{res.oos_trades:>4} {'YES' if res.ml_improved_oos else 'NO'}"
                )

    # 3. Pairwise daily return correlation matrix on 4h OOS folds (per_instrument_asymmetric).
    tf_corr = Timeframe.H4 if ctxs_by_tf[Timeframe.H4] else Timeframe.D1
    c_map = ctxs_by_tf[tf_corr]
    f_map = folds_by_tf[tf_corr]
    all_fidx = sorted({f.fold_index for fs in f_map.values() for f in fs})
    corr_sids = (
        "donchian_breakout",
        "volatility_squeeze",
        "keltner_impulse",
        "exhaustion_reversion",
        "breakout_retest",
        "composite_regime_orchestrator",
    )
    for sid in corr_sids:
        params = _default_params(sid, tf_corr)
        strat = build_strategy(params)
        cfg = PortfolioReplayConfig(
            timeframe=tf_corr,
            tp_atr_mult=params.tp_atr_mult,
            sl_atr_mult=params.sl_atr_mult,
            time_exit_bars=params.time_exit_bars,
            funding_preset="per_instrument_asymmetric",
        )
        day_map: dict[str, Decimal] = {}
        for fidx in all_fidx:
            fold_ctxs = {
                t: c_map[t][match.test_start : match.test_end]
                for t in c_map
                if (match := next((f for f in f_map[t] if f.fold_index == fidx), None)) is not None
            }
            if not fold_ctxs:
                continue
            r = run_portfolio_replay(fold_ctxs, strat, cfg, use_gates=True, gate_config=gate_cfg)
            for day, pnl in r.daily_pnl.items():
                day_map[day] = day_map.get(day, ZERO) + pnl
        daily_series_by_strat[sid] = day_map

    print(f"\n=== Pairwise Daily P&L Correlation Matrix ({tf_corr.value} OOS) ===")
    short_names = {s: s[:10] for s in corr_sids}
    print(f"{'':<12}" + "".join(f"{short_names[s]:>11}" for s in corr_sids))
    for s1 in corr_sids:
        row_vals: list[str] = []
        for s2 in corr_sids:
            common = sorted(set(daily_series_by_strat[s1]) & set(daily_series_by_strat[s2]))
            xs = [daily_series_by_strat[s1][d] for d in common]
            ys = [daily_series_by_strat[s2][d] for d in common]
            corr = _pearson_corr_decimal(xs, ys)
            row_vals.append(f"{_fmt(corr):>11}")
        print(f"{short_names[s1]:<12}" + "".join(row_vals))

    # 4. Combined equal-weight multi-strategy portfolio over 3 diverse strategies.
    combo_candidates = list(itertools.combinations(corr_sids, 3))
    best_combo: tuple[Decimal, tuple[str, str, str], Decimal, Decimal] | None = None
    capital = Decimal("1000000.00")
    for trio in combo_candidates:
        all_days = sorted(
            set(daily_series_by_strat[trio[0]])
            | set(daily_series_by_strat[trio[1]])
            | set(daily_series_by_strat[trio[2]])
        )
        if not all_days:
            continue
        eq = capital
        peak = capital
        max_dd = ZERO
        rets: list[Decimal] = []
        for d in all_days:
            day_pnl = (
                daily_series_by_strat[trio[0]].get(d, ZERO)
                + daily_series_by_strat[trio[1]].get(d, ZERO)
                + daily_series_by_strat[trio[2]].get(d, ZERO)
            ) / Decimal("3")
            new_eq = q2(eq + day_pnl)
            if eq > ZERO:
                rets.append((new_eq - eq) / eq)
            eq = new_eq
            if eq > peak:
                peak = eq
            if peak > ZERO:
                dd = q2((peak - eq) / peak * Decimal("100"))
                if dd > max_dd:
                    max_dd = dd
        _sharpe, d_t = compute_daily_equity_stats(rets)
        score = d_t if d_t is not None else Decimal("-99")
        net = q2(eq - capital)
        if best_combo is None or score > best_combo[0]:
            best_combo = (score, trio, net, max_dd)

    print(f"\n=== Best 3-Strategy Equal-Weight Portfolio ({tf_corr.value} OOS) ===")
    if best_combo is not None:
        print(
            f"  Trio: {', '.join(best_combo[1])} | "
            f"daily_t={_fmt(best_combo[0])} | Net={_fmt(best_combo[2])} ₽ | "
            f"Max DD={_fmt(best_combo[3])}%"
        )

    # 5. Stage 16C check: 2-strategy 1d portfolio (volatility_squeeze + donchian_breakout)
    #    with limit_pullback and per_instrument_asymmetric funding.
    if ctxs_by_tf.get(Timeframe.D1):
        c1d = ctxs_by_tf[Timeframe.D1]
        f1d = folds_by_tf[Timeframe.D1]
        fidxs_1d = sorted({f.fold_index for fs in f1d.values() for f in fs})
        duo = ("volatility_squeeze", "donchian_breakout")
        duo_daily: dict[str, dict[str, Decimal]] = {}
        duo_daily_2x: dict[str, dict[str, Decimal]] = {}
        duo_cfg = PortfolioReplayConfig(
            timeframe=Timeframe.D1,
            tp_atr_mult=Decimal("4.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=18,
            execution_mode="limit_pullback",
            limit_offset_atr=Decimal("0.20"),
            limit_ttl_bars=3,
            funding_preset="per_instrument_asymmetric",
        )
        duo_cfg_2x = duo_cfg.model_copy(
            update={
                "commission_pct": duo_cfg.commission_pct * Decimal("2"),
                "base_slippage_pct": duo_cfg.base_slippage_pct * Decimal("2"),
            }
        )
        for sid in duo:
            strat = build_strategy(_default_params(sid, Timeframe.D1))
            dm: dict[str, Decimal] = {}
            dm2: dict[str, Decimal] = {}
            for fidx in fidxs_1d:
                fold_ctxs = {
                    t: c1d[t][match.test_start : match.test_end]
                    for t in c1d
                    if (match := next((f for f in f1d[t] if f.fold_index == fidx), None))
                    is not None
                }
                if not fold_ctxs:
                    continue
                r1 = run_portfolio_replay(
                    fold_ctxs, strat, duo_cfg, use_gates=True, gate_config=gate_cfg
                )
                for day, pnl in r1.daily_pnl.items():
                    dm[day] = dm.get(day, ZERO) + pnl
                r2 = run_portfolio_replay(
                    fold_ctxs, strat, duo_cfg_2x, use_gates=True, gate_config=gate_cfg
                )
                for day, pnl in r2.daily_pnl.items():
                    dm2[day] = dm2.get(day, ZERO) + pnl
            duo_daily[sid] = dm
            duo_daily_2x[sid] = dm2

        def _eval_duo(
            series_map: dict[str, dict[str, Decimal]],
        ) -> tuple[Decimal, Decimal, Decimal | None]:
            all_d = sorted(set(series_map[duo[0]]) | set(series_map[duo[1]]))
            eq_val = capital
            pk = capital
            mdd = ZERO
            rets_list: list[Decimal] = []
            for d in all_d:
                dpnl = (
                    series_map[duo[0]].get(d, ZERO) + series_map[duo[1]].get(d, ZERO)
                ) / Decimal("2")
                neq = q2(eq_val + dpnl)
                if eq_val > ZERO:
                    rets_list.append((neq - eq_val) / eq_val)
                eq_val = neq
                if eq_val > pk:
                    pk = eq_val
                if pk > ZERO:
                    dd_v = q2((pk - eq_val) / pk * Decimal("100"))
                    if dd_v > mdd:
                        mdd = dd_v
            _sh, dt_stat = compute_daily_equity_stats(rets_list)
            return q2(eq_val - capital), mdd, dt_stat

        net_1d, dd_1d, dt_1d = _eval_duo(duo_daily)
        net_2x_1d, _dd2x, _dt2x = _eval_duo(duo_daily_2x)
        common_d = sorted(set(duo_daily[duo[0]]) & set(duo_daily[duo[1]]))
        pair_corr = _pearson_corr_decimal(
            [duo_daily[duo[0]][d] for d in common_d],
            [duo_daily[duo[1]][d] for d in common_d],
        )
        print(
            "\n=== Stage 16C 2-Strategy 1D Portfolio "
            "(limit_pullback + per_instrument_asymmetric) ==="
        )
        print(
            f"  Duo: volatility_squeeze + donchian_breakout | "
            f"Net={_fmt(net_1d)} ₽ | Stress 2×={_fmt(net_2x_1d)} ₽ | "
            f"Max DD={_fmt(dd_1d)}% | daily_t={_fmt(dt_1d)} | "
            f"avg_pairwise_corr={_fmt(pair_corr)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
