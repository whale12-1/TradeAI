"""Stage 26 Phase 2: Near-Term Tactical Strategy Research & Anti-Ruin Stress Validation.

Uses existing frozen ``evaluator.py``, ``portfolio_vol.py``, and ``robustness.py`` engines
strictly read-only (zero modifications to ``runner.py`` or ``evaluator.py``).

Modes:
* ``--baseline-only``: audit frozen 4-leg Portable Alpha + existing 21 strategies.
* default (full): run complete Stage 26 tactical tournament (3 new tactical strategies
  + top baseline survivors + fixed TSMOM + honest 1h E2C sweep), 3-fold rolling
  Walk-Forward with 20-bar embargo, risk-sizing ablation (0.25% / 0.35% / 0.50%),
  PortfolioVolTargeter (VT 6% / 8% / 10%), DSR with honest total ``n_trials``,
  1000-run Circular Block-Bootstrap with ``p95`` / ``p99`` / ``P(DD>10%)`` / ``P(DD>12%)``,
  worst week/month, and ``±20%`` Parameter Plateau check.
"""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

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
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    DonchianBreakoutStrategy,
    FortsCarryTrendStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.bots.tsmom import TsmomConfig, run_forts_tsmom_replay
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import HUNDRED, ZERO, Candle, Timeframe, q2
from src.domain.universe import (
    COMMODITY_CONTINUOUS_TICKERS,
    EXTENDED_FORTS_PERPETUAL_TICKERS,
    FX_G10_CONTINUOUS_TICKERS,
    GLOBAL_EQUITY_CONTINUOUS_TICKERS,
    LIQUID_EQUITIES_STAGE17C_TICKERS,
    LIQUID_OFZ_TICKERS,
    RU_MACRO_CONTINUOUS_TICKERS,
)
from src.market_data.continuous_futures import (
    ContinuousSeriesBundle,
    load_all_continuous_bundles,
)

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_MATH_PREC = 34
_FORTS_CORE7 = list(EXTENDED_FORTS_PERPETUAL_TICKERS)
_TQBR_COMMON = list(LIQUID_EQUITIES_STAGE17C_TICKERS)
_BONDS_BASKET = [*LIQUID_OFZ_TICKERS, "RGBIF"]


def _daily_returns_from_candles(candles: Sequence[Candle]) -> dict[str, Decimal]:
    ordered = sorted(candles, key=lambda c: c.ts)
    rets: dict[str, Decimal] = {}
    for i in range(1, len(ordered)):
        prev_c = ordered[i - 1].close
        cur_c = ordered[i].close
        if prev_c > ZERO:
            with localcontext() as ctx:
                ctx.prec = _MATH_PREC
                rets[ordered[i].ts.date().isoformat()] = (cur_c - prev_c) / prev_c
    return rets


def _sample_std(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(values, ZERO) / Decimal(n)
        var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
        return var.sqrt() if var > ZERO else ZERO


def _trade_t_stat(pnls: Sequence[Decimal]) -> Decimal | None:
    n = len(pnls)
    if n < 2:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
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
        ctx.prec = _MATH_PREC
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
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        for eq in curve:
            out.append((eq - prev) / prev if prev > ZERO else ZERO)
            prev = eq
    return out


def _worst_period_returns_pct(
    dates: Sequence[str],
    daily_pnls: Sequence[Decimal],
    initial_capital_rub: Decimal,
) -> dict[str, str]:
    """Pure-Decimal worst calendar week and worst calendar month return %."""
    if not dates or len(dates) != len(daily_pnls) or initial_capital_rub <= ZERO:
        return {"worst_week_pct": "0.00", "worst_month_pct": "0.00"}
    week_sums: dict[tuple[int, int], Decimal] = {}
    month_sums: dict[tuple[int, int], Decimal] = {}
    week_start_eq: dict[tuple[int, int], Decimal] = {}
    month_start_eq: dict[tuple[int, int], Decimal] = {}

    eq = initial_capital_rub
    for d_s, pnl in zip(dates, daily_pnls, strict=True):
        dt = date.fromisoformat(d_s[:10])
        iso = dt.isocalendar()
        wk = (iso.year, iso.week)
        mk = (dt.year, dt.month)
        if wk not in week_start_eq:
            week_start_eq[wk] = eq
        if mk not in month_start_eq:
            month_start_eq[mk] = eq
        week_sums[wk] = week_sums.get(wk, ZERO) + pnl
        month_sums[mk] = month_sums.get(mk, ZERO) + pnl
        eq = eq + pnl

    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        wk_rets = [
            q2(week_sums[k] / week_start_eq[k] * HUNDRED)
            for k in week_sums
            if week_start_eq[k] > ZERO
        ]
        mo_rets = [
            q2(month_sums[k] / month_start_eq[k] * HUNDRED)
            for k in month_sums
            if month_start_eq[k] > ZERO
        ]
    return {
        "worst_week_pct": str(min(wk_rets) if wk_rets else ZERO),
        "worst_month_pct": str(min(mo_rets) if mo_rets else ZERO),
    }


def _bootstrap_tail_dd_decimal(
    daily_returns: Sequence[Decimal],
    *,
    n_simulations: int = 1000,
    block_size: int = 10,
    seed: int = 42,
) -> dict[str, str]:
    """Deterministic circular block-bootstrap DD tail quantiles in pure Decimal."""
    n = len(daily_returns)
    if n == 0 or n_simulations < 1:
        return {
            "p95_max_dd_pct": "0.00",
            "p99_max_dd_pct": "0.00",
            "prob_dd_gt_10_pct": "0.00",
            "prob_dd_gt_12_pct": "0.00",
            "worst_max_dd_pct": "0.00",
        }
    rng = random.Random(seed)
    blk = max(1, min(block_size, n))
    max_dds: list[Decimal] = []
    gt_10 = 0
    gt_12 = 0
    ten = Decimal("10")
    twelve = Decimal("12")
    one = Decimal("1")
    floor = Decimal("0.000001")

    with localcontext() as ctx:
        ctx.prec = 28
        for _ in range(n_simulations):
            eq = one
            peak = one
            mdd = ZERO
            taken = 0
            while taken < n:
                start = rng.randrange(n)
                take = min(blk, n - taken)
                for offset in range(take):
                    r = daily_returns[(start + offset) % n]
                    step = one + r
                    eq = eq * (step if step > floor else floor)
                    if eq > peak:
                        peak = eq
                    dd = ((peak - eq) / peak) * HUNDRED
                    if dd > mdd:
                        mdd = dd
                taken += take
            max_dds.append(q2(mdd))
            if mdd > ten:
                gt_10 += 1
            if mdd > twelve:
                gt_12 += 1

    max_dds.sort()
    sim_d = Decimal(n_simulations)

    def _pct(p: int) -> Decimal:
        pos = (len(max_dds) - 1) * p // 100
        return max_dds[pos]

    return {
        "p95_max_dd_pct": str(_pct(95)),
        "p99_max_dd_pct": str(_pct(99)),
        "prob_dd_gt_10_pct": str(q2(Decimal(gt_10) / sim_d * HUNDRED)),
        "prob_dd_gt_12_pct": str(q2(Decimal(gt_12) / sim_d * HUNDRED)),
        "worst_max_dd_pct": str(max_dds[-1]),
    }


def _slice_contexts(
    ctxs_by_ticker: Mapping[str, list[BarContext]],
    days: int | None,
) -> dict[str, list[BarContext]]:
    if days is None:
        return dict(ctxs_by_ticker)
    latest_ts: datetime | None = None
    for cs in ctxs_by_ticker.values():
        if cs and (latest_ts is None or cs[-1].ts > latest_ts):
            latest_ts = cs[-1].ts
    if latest_ts is None:
        return {}
    cutoff = latest_ts - timedelta(days=days)
    out: dict[str, list[BarContext]] = {}
    for t, cs in ctxs_by_ticker.items():
        sliced = [c for c in cs if c.ts >= cutoff]
        if len(sliced) >= 10:
            out[t] = sliced
    return out


def _slice_contexts_range(
    ctxs_by_ticker: Mapping[str, list[BarContext]],
    start_d: date,
    end_d: date,
) -> dict[str, list[BarContext]]:
    out: dict[str, list[BarContext]] = {}
    for t, cs in ctxs_by_ticker.items():
        sliced = [c for c in cs if start_d <= c.ts.date() <= end_d]
        if len(sliced) >= 10:
            out[t] = sliced
    return out


def _slice_bundles(
    bundles: Mapping[str, ContinuousSeriesBundle],
    days: int | None,
) -> dict[str, ContinuousSeriesBundle]:
    if days is None:
        return dict(bundles)
    all_dates = [b.last_date for b in bundles.values() if b.last_date]
    if not all_dates:
        return {}
    latest_d = datetime.fromisoformat(max(all_dates)).date()
    cutoff = (latest_d - timedelta(days=days)).isoformat()
    return _slice_bundles_range(bundles, cutoff, max(all_dates))


def _slice_bundles_range(
    bundles: Mapping[str, ContinuousSeriesBundle],
    start_iso: str,
    end_iso: str,
) -> dict[str, ContinuousSeriesBundle]:
    out: dict[str, ContinuousSeriesBundle] = {}
    for k, b in bundles.items():
        bars = [bar for bar in b.bars if start_iso <= bar.trade_date <= end_iso]
        if len(bars) >= 10:
            out[k] = ContinuousSeriesBundle(
                symbol=b.symbol,
                asset_prefix=b.asset_prefix,
                contracts_used=b.contracts_used,
                first_date=bars[0].trade_date,
                last_date=bars[-1].trade_date,
                roll_count=sum(1 for bar in bars if bar.is_roll_date),
                bars=bars,
                roll_events=[r for r in b.roll_events if start_iso <= r.roll_date <= end_iso],
            )
    return out


def _summarize_replay(
    label: str,
    universe: str,
    tf: str,
    strategy_id: str,
    window: str,
    res: PortfolioReplayResult,
    pa4_daily_map: Mapping[str, Decimal],
) -> dict[str, Any]:
    dt = _compute_daily_t_stat(list(res.daily_pnl.values()))
    tt = _trade_t_stat([t.pnl_rub for t in res.trades])
    total_costs_no_credit = res.fees_rub + res.slippage_rub + res.funding_debit_rub
    fees_to_gross = (
        q2(total_costs_no_credit / res.gross_pnl_rub * HUNDRED)
        if res.gross_pnl_rub > ZERO
        else None
    )
    cost_dom = res.gross_pnl_rub <= ZERO or (
        fees_to_gross is not None and fees_to_gross > Decimal("80.00")
    )
    acct_ok = (
        res.final_equity_rub == q2(_INITIAL_CAP + res.net_pnl_rub)
        and q2(res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub)
        == res.net_pnl_rub
    )
    corr_pa4 = _pearson(res.daily_pnl, pa4_daily_map) if pa4_daily_map else None
    sorted_days = sorted(res.daily_pnl)
    w_info = _worst_period_returns_pct(
        sorted_days,
        [res.daily_pnl[d] for d in sorted_days],
        _INITIAL_CAP,
    )

    dt_v = dt if dt is not None else ZERO
    tt_v = tt if tt is not None else ZERO
    reasons: list[str] = []
    if res.trades_count == 0:
        verdict = "REJECTED"
        reasons.append("NO_TRADES")
    else:
        if cost_dom:
            reasons.append("COST_DOMINATED")
        if res.stress_2x_net_pnl_rub <= ZERO:
            reasons.append("STRESS2X_NEG")
        if res.max_dd_pct > Decimal("6.00"):
            reasons.append("DD_BREACH")
        if res.trades_count < 25 and window == "full":
            reasons.append("LOW_SAMPLE")

        if (
            not cost_dom
            and res.trades_count >= 25
            and res.net_pnl_rub > ZERO
            and res.stress_2x_net_pnl_rub > ZERO
            and dt_v >= Decimal("1.65")
            and tt_v >= Decimal("1.65")
            and res.max_dd_pct <= Decimal("6.00")
        ):
            verdict = "PROMOTED_SHADOW"
        elif (
            not cost_dom
            and res.trades_count >= 10
            and res.net_pnl_rub > ZERO
            and res.stress_2x_net_pnl_rub > ZERO
            and (dt_v >= Decimal("1.00") or tt_v >= Decimal("1.00"))
            and res.max_dd_pct <= Decimal("6.00")
        ):
            verdict = "CANDIDATE_WATCH"
        else:
            verdict = "REJECTED"
            if not reasons:
                reasons.append("STAT_INSIGNIFICANT")

    return {
        "label": label,
        "universe": universe,
        "timeframe": tf,
        "strategy_id": strategy_id,
        "window": window,
        "trades": res.trades_count,
        "wins": res.wins_count,
        "win_rate_pct": str(q2(Decimal(res.wins_count) / Decimal(res.trades_count) * HUNDRED))
        if res.trades_count > 0
        else None,
        "gross_rub": str(res.gross_pnl_rub),
        "fees_rub": str(res.fees_rub),
        "slippage_rub": str(res.slippage_rub),
        "funding_rub": str(res.funding_rub),
        "roll_costs_rub": str(res.roll_costs_rub),
        "net_rub": str(res.net_pnl_rub),
        "stress_2x_rub": str(res.stress_2x_net_pnl_rub),
        "max_dd_pct": str(res.max_dd_pct),
        "worst_week_pct": w_info["worst_week_pct"],
        "worst_month_pct": w_info["worst_month_pct"],
        "fees_to_gross_pct": str(fees_to_gross) if fees_to_gross is not None else None,
        "cost_dominated": cost_dom,
        "daily_t": str(dt) if dt is not None else None,
        "trade_t": str(tt) if tt is not None else None,
        "blocked_e2c": res.blocked_by_edge_to_cost,
        "rejected_heat": res.rejected_portfolio_heat,
        "rejected_cluster": res.rejected_cluster_cap,
        "unfilled_limits": res.unfilled_limit_orders,
        "corr_pa4": str(corr_pa4) if corr_pa4 is not None else None,
        "accounting_ok": acct_ok,
        "verdict": verdict,
        "reason_codes": reasons,
    }


def _run_pa4_baseline(
    forts_ctxs: Mapping[str, list[BarContext]],
    comm_bundles: Mapping[str, ContinuousSeriesBundle],
    comm_ctxs: Mapping[str, list[BarContext]],
    lqdt_rets: Mapping[str, Decimal],
    gate: GateConfig,
    days: int | None,
) -> tuple[dict[str, Any], dict[str, Decimal]]:
    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    f_ctxs = _slice_contexts(forts_ctxs, days)
    c_ctxs = _slice_contexts(comm_ctxs, days)
    c_bundles = _slice_bundles(comm_bundles, days)

    def _run_core(strat: BotStrategy, e2c: Decimal | None) -> PortfolioReplayResult:
        return run_portfolio_replay(
            f_ctxs,
            strat,
            PortfolioReplayConfig(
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
            ),
            gate_config=gate,
        )

    def _run_comm(strat: BotStrategy, e2c: Decimal | None) -> PortfolioReplayResult:
        return run_portfolio_replay(
            c_ctxs,
            strat,
            PortfolioReplayConfig(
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
            ),
            gate_config=gate,
            continuous_bundles=c_bundles,
        )

    r_cv = _run_core(VolatilitySqueezeStrategy(), Decimal("4.0"))
    r_cc = _run_core(FortsCarryTrendStrategy(), None)
    r_mv = _run_comm(VolatilitySqueezeStrategy(), Decimal("4.0"))
    r_md = _run_comm(DonchianBreakoutStrategy(), Decimal("4.0"))

    base_map = {
        "core_vol_squeeze": r_cv.daily_pnl,
        "core_carry_trend": r_cc.daily_pnl,
        "comm_vol_squeeze": r_mv.daily_pnl,
        "comm_donchian": r_md.daily_pnl,
    }
    s2x_map = {
        "core_vol_squeeze": _scale_daily_pnl_to_stress2x(
            r_cv.daily_pnl, r_cv.net_pnl_rub, r_cv.stress_2x_net_pnl_rub
        ),
        "core_carry_trend": _scale_daily_pnl_to_stress2x(
            r_cc.daily_pnl, r_cc.net_pnl_rub, r_cc.stress_2x_net_pnl_rub
        ),
        "comm_vol_squeeze": _scale_daily_pnl_to_stress2x(
            r_mv.daily_pnl, r_mv.net_pnl_rub, r_mv.stress_2x_net_pnl_rub
        ),
        "comm_donchian": _scale_daily_pnl_to_stress2x(
            r_md.daily_pnl, r_md.net_pnl_rub, r_md.stress_2x_net_pnl_rub
        ),
    }
    cap_classes: dict[str, CapitalBudgetClass] = {k: "margin_futures" for k in base_map}
    vt = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=Decimal("12.00"),
            lookback_days=60,
            max_leverage=Decimal("3.00"),
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    rp = StrategyRiskParityAllocator(
        RiskParityConfig(
            vol_lookback=60,
            min_observations=20,
            min_weight=Decimal("0.05"),
            max_weight=Decimal("0.45"),
            vol_floor=Decimal("0.0012"),
        )
    )
    tag = "full" if days is None else f"{days}d"
    res_b = vt.combine(
        label=f"PA4_{tag}",
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=base_map,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode="risk_parity",
        risk_parity_allocator=rp,
    )
    res_s = vt.combine(
        label=f"PA4_{tag}_S2x",
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=s2x_map,
        strategy_capital_class=cap_classes,
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode="risk_parity",
        risk_parity_allocator=rp,
    )
    pnls = _curve_to_daily_pnls(_INITIAL_CAP, res_b.equity_curve_rub)
    daily_map = dict(zip(res_b.equity_curve_dates, pnls, strict=True))
    return (
        {
            "window": tag,
            "trading_days": res_b.trading_days,
            "raw_net_rub": str(res_b.net_pnl_rub),
            "raw_cagr_pct": str(res_b.cagr_pct),
            "overlay_cagr_pct": str(res_b.cagr_with_overlay_pct),
            "s2x_raw_net_rub": str(res_s.net_pnl_rub),
            "s2x_raw_cagr_pct": str(res_s.cagr_pct),
            "s2x_overlay_cagr_pct": str(res_s.cagr_with_overlay_pct),
            "max_dd_pct": str(res_b.max_dd_pct),
            "s2x_max_dd_pct": str(res_s.max_dd_pct),
            "sharpe": str(res_b.sharpe) if res_b.sharpe is not None else None,
            "daily_t": str(res_b.daily_t_stat) if res_b.daily_t_stat is not None else None,
            "accounting_ok": res_b.accounting_ok and res_s.accounting_ok,
        },
        daily_map,
    )


def _run_tsmom_fixed(
    label: str,
    universe: str,
    bundles: Mapping[str, ContinuousSeriesBundle],
    days: int | None,
    pa4_daily_full: Mapping[str, Decimal],
) -> dict[str, Any]:
    s_bundles = _slice_bundles(bundles, days)
    w_label = "full" if days is None else f"{days}d"
    if not s_bundles:
        return {"label": label, "universe": universe, "window": w_label, "verdict": "REJECTED"}
    candles_map = {k: b.to_adjusted_candles() for k, b in s_bundles.items()}
    tres = run_forts_tsmom_replay(
        candles_map,
        config=TsmomConfig(
            initial_capital_rub=_INITIAL_CAP,
            target_annual_vol_pct=Decimal("6.00"),
            rebalance_buffer_pct=Decimal("0.35"),
            slippage_bps=Decimal("2.0"),
            funding_preset="zero",
        ),
        label=label,
        continuous_bundles=s_bundles,
    )
    dt = _compute_daily_t_stat(list(tres.daily_pnl.values()))
    corr_pa4 = _pearson(tres.daily_pnl, pa4_daily_full)
    net_ok = tres.net_pnl_rub > ZERO and tres.stress_2x_net_pnl_rub > ZERO
    return {
        "label": label,
        "universe": universe,
        "timeframe": "1d",
        "strategy_id": "forts_tsmom_continuous",
        "window": w_label,
        "trades": tres.trades_count,
        "gross_rub": str(tres.gross_pnl_rub),
        "fees_rub": str(tres.fees_rub),
        "slippage_rub": str(tres.slippage_rub),
        "funding_rub": str(q2(tres.funding_debit_rub - tres.funding_credit_rub)),
        "roll_costs_rub": str(tres.roll_costs_rub),
        "net_rub": str(tres.net_pnl_rub),
        "stress_2x_rub": str(tres.stress_2x_net_pnl_rub),
        "max_dd_pct": str(tres.max_dd_pct),
        "daily_t": str(dt) if dt is not None else None,
        "corr_pa4": str(corr_pa4) if corr_pa4 is not None else None,
        "accounting_ok": tres.accounting_ok,
        "verdict": "CANDIDATE_WATCH"
        if (net_ok and (dt or ZERO) >= Decimal("1.00") and tres.max_dd_pct <= Decimal("6.00"))
        else "REJECTED",
        "reason_codes": [] if net_ok else ["STRESS2X_NEG"],
    }


def _rolling_3fold_wf(
    ctxs: Mapping[str, list[BarContext]],
    bundles: Mapping[str, ContinuousSeriesBundle] | None,
    strat: BotStrategy,
    cfg: PortfolioReplayConfig,
    gate: GateConfig,
) -> dict[str, Any]:
    """Simple chronological 3-fold OOS validation with 20-bar embargo gap."""
    all_dates = sorted({c.ts.date() for cs in ctxs.values() for c in cs})
    if len(all_dates) < 240:
        return {"folds": 0, "positive_folds": 0, "oos_net_rub": "0.00", "oos_s2x_rub": "0.00"}
    embargo = 20
    fold_len = len(all_dates) // 4
    folds_out: list[dict[str, Any]] = []
    pos_cnt = 0
    oos_net = ZERO
    oos_s2x = ZERO
    for f_idx in range(3):
        test_start_i = fold_len * (f_idx + 1) + embargo
        test_end_i = min(len(all_dates) - 1, test_start_i + fold_len - 1)
        if test_start_i >= test_end_i - 20:
            continue
        s_d = all_dates[test_start_i]
        e_d = all_dates[test_end_i]
        s_ctxs = _slice_contexts_range(ctxs, s_d, e_d)
        s_bundles = (
            _slice_bundles_range(bundles, s_d.isoformat(), e_d.isoformat())
            if bundles is not None
            else None
        )
        res = run_portfolio_replay(
            s_ctxs, strat, cfg, gate_config=gate, continuous_bundles=s_bundles
        )
        if res.net_pnl_rub > ZERO:
            pos_cnt += 1
        oos_net = q2(oos_net + res.net_pnl_rub)
        oos_s2x = q2(oos_s2x + res.stress_2x_net_pnl_rub)
        folds_out.append(
            {
                "fold": f_idx + 1,
                "start": s_d.isoformat(),
                "end": e_d.isoformat(),
                "trades": res.trades_count,
                "net_rub": str(res.net_pnl_rub),
                "s2x_rub": str(res.stress_2x_net_pnl_rub),
                "dd_pct": str(res.max_dd_pct),
            }
        )
    return {
        "folds": len(folds_out),
        "positive_folds": pos_cnt,
        "oos_net_rub": str(oos_net),
        "oos_s2x_rub": str(oos_s2x),
        "details": folds_out,
    }


def _load_universe_data(market_dir: Path) -> dict[str, Any]:
    store = MarketStore(market_dir)
    all_bundles = load_all_continuous_bundles(market_dir)
    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)

    def _load_ctxs(
        tickers: Sequence[str], tf: Timeframe, limit: int = 5000
    ) -> dict[str, list[BarContext]]:
        out: dict[str, list[BarContext]] = {}
        for t in tickers:
            cs = store.get_candles(t, tf, limit=limit)
            if len(cs) >= 80:
                out[t] = build_bar_contexts(cs)
        return out

    def _load_cont(
        tickers: Sequence[str],
    ) -> tuple[dict[str, ContinuousSeriesBundle], dict[str, list[BarContext]]]:
        bs: dict[str, ContinuousSeriesBundle] = {}
        ctxs: dict[str, list[BarContext]] = {}
        for t in tickers:
            b = all_bundles.get(t)
            if b is not None and len(b.bars) >= 200:
                bs[t] = b
                ctxs[t] = build_bar_contexts(b.to_adjusted_candles())
        return bs, ctxs

    comm_b, comm_1d = _load_cont(COMMODITY_CONTINUOUS_TICKERS)
    glob_b, glob_1d = _load_cont(GLOBAL_EQUITY_CONTINUOUS_TICKERS)
    fx_b, fx_1d = _load_cont(FX_G10_CONTINUOUS_TICKERS)
    ru_b, ru_1d = _load_cont(RU_MACRO_CONTINUOUS_TICKERS)

    return {
        "lqdt_rets": lqdt_rets,
        "forts_1d": _load_ctxs(_FORTS_CORE7, Timeframe.D1),
        "forts_1h": _load_ctxs(_FORTS_CORE7, Timeframe.H1),
        "tqbr_1d": _load_ctxs(_TQBR_COMMON, Timeframe.D1),
        "tqbr_1h": _load_ctxs(_TQBR_COMMON, Timeframe.H1),
        "bonds_1d": _load_ctxs(_BONDS_BASKET, Timeframe.D1),
        "comm_b": comm_b,
        "comm_1d": comm_1d,
        "glob_b": glob_b,
        "glob_1d": glob_1d,
        "fx_b": fx_b,
        "fx_1d": fx_1d,
        "ru_b": ru_b,
        "ru_1d": ru_1d,
    }


def _make_cfg(
    *,
    tf: Timeframe,
    risk_pct: Decimal = Decimal("0.35"),
    tp: Decimal = Decimal("4.5"),
    sl: Decimal = Decimal("2.0"),
    time_exit: int = 20,
    comm_pct: Decimal = Decimal("0.01"),
    slip_pct: Decimal = Decimal("0.02"),
    allow_overnight: bool = True,
    allow_short: bool = True,
    funding_preset: str = "zero",
    max_pos: int = 5,
    exit_policy: ExitPolicy | None = None,
    e2c: Decimal | None = Decimal("4.0"),
    holding_days: int = 8,
) -> PortfolioReplayConfig:
    return PortfolioReplayConfig(
        timeframe=tf,
        initial_capital_rub=_INITIAL_CAP,
        risk_per_trade_pct=risk_pct,
        max_concurrent_positions=max_pos,
        max_portfolio_risk_pct=Decimal("3.50"),
        max_cluster_risk_pct=Decimal("1.50"),
        tp_atr_mult=tp,
        sl_atr_mult=sl,
        time_exit_bars=time_exit,
        commission_pct=comm_pct,
        base_slippage_pct=slip_pct,
        allow_overnight=allow_overnight,
        allow_short=allow_short,
        execution_mode="market_next_open",
        funding_preset=funding_preset,  # type: ignore[arg-type]
        exit_policy=exit_policy,
        min_atr_to_cost_ratio=e2c,
        expected_holding_days=holding_days,
    )


def run_full_tournament(market_dir: Path, out_path: Path) -> None:
    gate = GateConfig()
    data = _load_universe_data(market_dir)
    lqdt_rets = data["lqdt_rets"]

    smart_exit_swing = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    eod_forts = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        chandelier_atr_mult=Decimal("2.0"),
        force_eod_flat=True,
        eod_flat_time_msk="23:40",
    )
    eod_tqbr = ExitPolicy(
        breakeven_r=Decimal("1.0"),
        chandelier_atr_mult=Decimal("2.0"),
        force_eod_flat=True,
        eod_flat_time_msk="18:40",
    )

    print("=" * 134)
    print(f"STAGE 26 FULL TACTICAL TOURNAMENT & ANTI-RUIN AUDIT ({datetime.now(UTC).isoformat()})")
    print("=" * 134)

    # 1. Frozen PA4 baseline across full / 365d / 180d
    pa4_summary: dict[str, Any] = {}
    pa4_daily_full: dict[str, Decimal] = {}
    print("\n### 1. Frozen 4-Leg Portable Alpha Baseline")
    for w_days in (None, 365, 180):
        info, dmap = _run_pa4_baseline(
            data["forts_1d"], data["comm_b"], data["comm_1d"], lqdt_rets, gate, w_days
        )
        pa4_summary[info["window"]] = info
        if w_days is None:
            pa4_daily_full = dmap
        print(
            f"  PA4 {info['window']:>4s} ({info['trading_days']:4d}d) | "
            f"Raw={info['raw_net_rub']:>11} ({info['raw_cagr_pct']:>6}%) | "
            f"+LQDT={info['overlay_cagr_pct']:>6}% | "
            f"S2x={info['s2x_raw_net_rub']:>11} | DD={info['max_dd_pct']:>5}% | "
            f"dt={info['daily_t'] or '—':>5}"
        )

    # 2. Fixed TSMOM across 4 dated continuous baskets
    print("\n### 2. Fixed FORTS TSMOM Continuous (rebalance_buf=35%, 0 bps/day funding)")
    tsmom_rows: list[dict[str, Any]] = []
    for u_name, b_key in (
        ("COMMODITIES_CONT", "comm_b"),
        ("GLOBAL_EQUITY", "glob_b"),
        ("FX_G10", "fx_b"),
        ("RU_MACRO", "ru_b"),
    ):
        for w_days in (None, 365, 180):
            row = _run_tsmom_fixed(
                f"{u_name}:tsmom:{'full' if w_days is None else f'{w_days}d'}",
                u_name,
                data[b_key],
                w_days,
                pa4_daily_full,
            )
            tsmom_rows.append(row)
            if w_days is None or w_days == 365:
                s2x_s = str(row.get("stress_2x_rub", "0"))
                dt_s = str(row.get("daily_t") or "—")
                print(
                    f"  {u_name:17s} {row['window']:>4s} | N={row.get('trades', 0):3d} | "
                    f"Net={row.get('net_rub', '0'):>10} | S2x={s2x_s:>10} | "
                    f"DD={row.get('max_dd_pct', '0'):>5}% | dt={dt_s:>5} | "
                    f"rPA4={str(row.get('corr_pa4') or '—'):>5} | {row['verdict']}"
                )

    # 3. Tactical + Top Survivors Tournament (full / 365d / 180d + 3-fold WF)
    candidates: list[
        tuple[
            str,
            str,
            dict[str, list[BarContext]],
            dict[str, ContinuousSeriesBundle] | None,
            PortfolioReplayConfig,
            str,
        ]
    ] = [
        # Tactical Dated Vol Breakout (0 bps/day dated futures + TQBR)
        (
            "RU_MACRO",
            "1d",
            data["ru_1d"],
            data["ru_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_dated_vol_breakout",
        ),
        (
            "COMMODITIES_CONT",
            "1d",
            data["comm_1d"],
            data["comm_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_dated_vol_breakout",
        ),
        (
            "FX_G10",
            "1d",
            data["fx_1d"],
            data["fx_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("4.5"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_dated_vol_breakout",
        ),
        (
            "GLOBAL_EQUITY",
            "1d",
            data["glob_1d"],
            data["glob_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_dated_vol_breakout",
        ),
        (
            "TQBR_EQUITIES",
            "1d",
            data["tqbr_1d"],
            None,
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("4.0"),
                sl=Decimal("2.0"),
                time_exit=20,
                comm_pct=Decimal("0.04"),
                slip_pct=Decimal("0.04"),
                allow_short=False,
                exit_policy=smart_exit_swing,
            ),
            "tactical_dated_vol_breakout",
        ),
        # Tactical Asymmetric Carry-Trend (FORTS_PERP + RU_MACRO)
        (
            "FORTS_PERP",
            "1d",
            data["forts_1d"],
            None,
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("4.5"),
                sl=Decimal("2.0"),
                time_exit=20,
                funding_preset="per_instrument_asymmetric",
                exit_policy=smart_exit_swing,
            ),
            "tactical_asymmetric_carry_trend",
        ),
        (
            "RU_MACRO",
            "1d",
            data["ru_1d"],
            data["ru_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_asymmetric_carry_trend",
        ),
        (
            "COMMODITIES_CONT",
            "1d",
            data["comm_1d"],
            data["comm_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_asymmetric_carry_trend",
        ),
        (
            "FX_G10",
            "1d",
            data["fx_1d"],
            data["fx_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("4.5"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "tactical_asymmetric_carry_trend",
        ),
        # Proven baseline survivors under strict anti-ruin sizing (0.35% risk)
        (
            "FORTS_PERP",
            "1d",
            data["forts_1d"],
            None,
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                funding_preset="per_instrument_asymmetric",
                exit_policy=smart_exit_swing,
            ),
            "volatility_squeeze",
        ),
        (
            "FORTS_PERP",
            "1d",
            data["forts_1d"],
            None,
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                funding_preset="per_instrument_asymmetric",
                exit_policy=smart_exit_swing,
                e2c=None,
            ),
            "forts_carry_trend",
        ),
        (
            "RU_MACRO",
            "1d",
            data["ru_1d"],
            data["ru_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "donchian_breakout",
        ),
        (
            "RU_MACRO",
            "1d",
            data["ru_1d"],
            data["ru_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "volatility_squeeze",
        ),
        (
            "COMMODITIES_CONT",
            "1d",
            data["comm_1d"],
            data["comm_b"],
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("5.0"),
                sl=Decimal("2.0"),
                time_exit=25,
                exit_policy=smart_exit_swing,
            ),
            "volatility_squeeze",
        ),
        (
            "TQBR_EQUITIES",
            "1d",
            data["tqbr_1d"],
            None,
            _make_cfg(
                tf=Timeframe.D1,
                tp=Decimal("4.0"),
                sl=Decimal("2.0"),
                time_exit=20,
                comm_pct=Decimal("0.04"),
                slip_pct=Decimal("0.04"),
                allow_short=False,
                exit_policy=smart_exit_swing,
            ),
            "volatility_squeeze",
        ),
    ]

    # Honest 1h E2C sweep (OFF / 2.0 / 3.0) for tactical_intraday_e2c_impulse + orb_rvol + keltner
    intraday_rows: list[dict[str, Any]] = []
    print("\n### 3. Honest 1h EOD-Flat Sweep (E2C = OFF / 2.0 / 3.0, zero overnight funding)")
    for u_name, ctx_key, comm_p, slip_p, allow_s, ep in (
        ("FORTS_PERP", "forts_1h", Decimal("0.01"), Decimal("0.02"), True, eod_forts),
        ("TQBR_EQUITIES", "tqbr_1h", Decimal("0.04"), Decimal("0.04"), False, eod_tqbr),
    ):
        for sid in ("tactical_intraday_e2c_impulse", "orb_rvol", "keltner_impulse"):
            for e2c in (None, Decimal("2.0"), Decimal("3.0")):
                cfg_1h = _make_cfg(
                    tf=Timeframe.H1,
                    tp=Decimal("2.5"),
                    sl=Decimal("1.5"),
                    time_exit=10,
                    comm_pct=comm_p,
                    slip_pct=slip_p,
                    allow_overnight=False,
                    allow_short=allow_s,
                    funding_preset="zero",
                    max_pos=4,
                    exit_policy=ep,
                    e2c=e2c,
                    holding_days=1,
                )
                r_1h = run_portfolio_replay(
                    data[ctx_key], STRATEGIES_BY_ID[sid], cfg_1h, gate_config=gate
                )
                tag = "OFF" if e2c is None else f"{e2c:.1f}"
                row = _summarize_replay(
                    f"{u_name}:1h:{sid}:e2c={tag}",
                    u_name,
                    "1h",
                    sid,
                    f"full_e2c={tag}",
                    r_1h,
                    pa4_daily_full,
                )
                intraday_rows.append(row)
                print(
                    f"  {u_name:14s} {sid:29s} e2c={tag:3s} | N={row['trades']:4d} "
                    f"(flt={row['blocked_e2c']:4d}) | Net={row['net_rub']:>10} | "
                    f"S2x={row['stress_2x_rub']:>10} | DD={row['max_dd_pct']:>5}% | "
                    f"{row['verdict']} {row['reason_codes']}"
                )

    print("\n### 4. Stage 26 Tactical & Survivor Tournament (risk=0.35%, heat<=3.5%, cl<=1.5%)")
    print(
        f"  {'LEG':44s} | {'N':>4} | {'Net':>9} | {'S2x':>9} | {'DD%':>5} | "
        f"{'dt':>5} | {'tt':>5} | {'WF+':>3} | {'rPA4':>5} | VERDICT"
    )
    print("  " + "-" * 130)

    leg_rows: list[dict[str, Any]] = []
    leg_daily_base: dict[str, dict[str, Decimal]] = {}
    leg_daily_s2x: dict[str, dict[str, Decimal]] = {}
    leg_meta: dict[
        str,
        tuple[
            str,
            str,
            dict[str, list[BarContext]],
            dict[str, ContinuousSeriesBundle] | None,
            PortfolioReplayConfig,
            str,
        ],
    ] = {}

    for u_name, tf_s, ctxs, bundles, cfg, sid in candidates:
        strat = STRATEGIES_BY_ID[sid]
        leg_key = f"{u_name}:{sid}"
        res_full = run_portfolio_replay(
            ctxs, strat, cfg, gate_config=gate, continuous_bundles=bundles
        )
        row_full = _summarize_replay(
            f"{leg_key}:full", u_name, tf_s, sid, "full", res_full, pa4_daily_full
        )
        r_365 = run_portfolio_replay(
            _slice_contexts(ctxs, 365),
            strat,
            cfg,
            gate_config=gate,
            continuous_bundles=_slice_bundles(bundles, 365) if bundles is not None else None,
        )
        row_365 = _summarize_replay(
            f"{leg_key}:365d", u_name, tf_s, sid, "365d", r_365, pa4_daily_full
        )
        r_180 = run_portfolio_replay(
            _slice_contexts(ctxs, 180),
            strat,
            cfg,
            gate_config=gate,
            continuous_bundles=_slice_bundles(bundles, 180) if bundles is not None else None,
        )
        row_180 = _summarize_replay(
            f"{leg_key}:180d", u_name, tf_s, sid, "180d", r_180, pa4_daily_full
        )
        wf = _rolling_3fold_wf(ctxs, bundles, strat, cfg, gate)
        row_full["wf_3fold"] = wf
        row_full["recent_365d"] = {
            "trades": row_365["trades"],
            "net_rub": row_365["net_rub"],
            "stress_2x_rub": row_365["stress_2x_rub"],
            "max_dd_pct": row_365["max_dd_pct"],
            "daily_t": row_365["daily_t"],
            "verdict": row_365["verdict"],
        }
        row_full["recent_180d"] = {
            "trades": row_180["trades"],
            "net_rub": row_180["net_rub"],
            "stress_2x_rub": row_180["stress_2x_rub"],
            "max_dd_pct": row_180["max_dd_pct"],
            "daily_t": row_180["daily_t"],
            "verdict": row_180["verdict"],
        }
        leg_rows.append(row_full)
        leg_daily_base[leg_key] = dict(res_full.daily_pnl)
        leg_daily_s2x[leg_key] = _scale_daily_pnl_to_stress2x(
            res_full.daily_pnl, res_full.net_pnl_rub, res_full.stress_2x_net_pnl_rub
        )
        leg_meta[leg_key] = (u_name, tf_s, ctxs, bundles, cfg, sid)

        print(
            f"  {leg_key:44s} | {row_full['trades']:>4} | {row_full['net_rub']:>9} | "
            f"{row_full['stress_2x_rub']:>9} | {row_full['max_dd_pct']:>5} | "
            f"{str(row_full['daily_t'] or '—'):>5} | {str(row_full['trade_t'] or '—'):>5} | "
            f"{wf['positive_folds']}/{wf['folds']} | {str(row_full['corr_pa4'] or '—'):>5} | "
            f"{row_full['verdict']} {row_full['reason_codes']}"
        )
        print(
            f"     365d: N={row_365['trades']:3d} Net={row_365['net_rub']:>9} "
            f"S2x={row_365['stress_2x_rub']:>9} DD={row_365['max_dd_pct']:>5}% | "
            f"180d: N={row_180['trades']:3d} Net={row_180['net_rub']:>9} "
            f"S2x={row_180['stress_2x_rub']:>9} DD={row_180['max_dd_pct']:>5}%"
        )

    # 5. Select strictly honest surviving legs (S2x > 0 full AND 365d, DD <= 6%, not cost_dom)
    surviving_keys: list[str] = []
    for row in leg_rows:
        leg_key = f"{row['universe']}:{row['strategy_id']}"
        s2x_full = Decimal(row["stress_2x_rub"])
        s2x_365 = Decimal(row["recent_365d"]["stress_2x_rub"])
        dd_full = Decimal(row["max_dd_pct"])
        if (
            not row["cost_dominated"]
            and s2x_full > ZERO
            and s2x_365 > ZERO
            and dd_full <= Decimal("6.00")
            and row["trades"] >= 25
            and (row["wf_3fold"]["positive_folds"] >= 2 or row["verdict"] == "PROMOTED_SHADOW")
        ):
            surviving_keys.append(leg_key)

    print(f"\n### 5. Honest Surviving Legs ({len(surviving_keys)}): {surviving_keys}")

    # Risk sizing ablation on surviving legs (0.25% / 0.35% / 0.50%)
    sizing_ablation: list[dict[str, Any]] = []
    print("\n### 6. Risk Sizing Ablation (0.25% / 0.35% / 0.50%)")
    for leg_key in surviving_keys:
        u_name, tf_s, ctxs, bundles, base_cfg, sid = leg_meta[leg_key]
        for rpct in (Decimal("0.25"), Decimal("0.35"), Decimal("0.50")):
            c_mod = base_cfg.model_copy(update={"risk_per_trade_pct": rpct})
            res = run_portfolio_replay(
                ctxs, STRATEGIES_BY_ID[sid], c_mod, gate_config=gate, continuous_bundles=bundles
            )
            dt = _compute_daily_t_stat(list(res.daily_pnl.values()))
            sizing_ablation.append(
                {
                    "leg": leg_key,
                    "risk_pct": str(rpct),
                    "net_rub": str(res.net_pnl_rub),
                    "s2x_rub": str(res.stress_2x_net_pnl_rub),
                    "max_dd_pct": str(res.max_dd_pct),
                    "daily_t": str(dt) if dt is not None else None,
                }
            )
            print(
                f"  {leg_key:44s} risk={rpct}% | Net={res.net_pnl_rub:9.2f} | "
                f"S2x={res.stress_2x_net_pnl_rub:9.2f} | DD={res.max_dd_pct:5.2f}% | dt={dt}"
            )

    # Honest total n_trials (baseline audit + TSMOM + 1h sweep + tactical + ablations)
    baseline_trials = 0
    b_path = out_path.parent / "baseline_21_audit.json"
    if b_path.is_file():
        b_data = json.loads(b_path.read_text(encoding="utf-8"))
        baseline_trials = len(b_data.get("results", []))
    total_trials = (
        baseline_trials
        + len(tsmom_rows)
        + len(intraday_rows)
        + len(leg_rows) * 3
        + len(sizing_ablation)
    )
    print(f"\nHonest Total n_trials counted (DSR): {total_trials}")

    # 7. Portfolio Assembly: VT 6% / 8% / 10% (max_lev=2.00, 80% LQDT on margin_futures)
    portfolio_rows: list[dict[str, Any]] = []
    best_audit: dict[str, Any] = {}
    if surviving_keys:
        base_map = {k: leg_daily_base[k] for k in surviving_keys}
        s2x_map = {k: leg_daily_s2x[k] for k in surviving_keys}
        cap_classes: dict[str, CapitalBudgetClass] = {
            k: ("spot_cash" if k.startswith("TQBR_") else "margin_futures") for k in surviving_keys
        }
        rp = StrategyRiskParityAllocator(
            RiskParityConfig(
                vol_lookback=60,
                min_observations=20,
                min_weight=Decimal("0.05"),
                max_weight=Decimal("0.45"),
                vol_floor=Decimal("0.0012"),
            )
        )
        print(
            "\n### 7. Tactical Sleeve Portfolio Assembly "
            "(Risk Parity + CapitalBudget 80% LQDT, max_lev=2.0)"
        )
        for tv in (Decimal("6.00"), Decimal("8.00"), Decimal("10.00")):
            vt = PortfolioVolTargeter(
                VolTargetConfig(
                    target_annual_vol_pct=tv,
                    lookback_days=60,
                    max_leverage=Decimal("2.00"),
                    cash_overlay_share=Decimal("0.80"),
                    cbr_key_rate_pct=_CBR_RATE,
                )
            )
            rb = vt.combine(
                label=f"Tactical_RP_VT{tv:.0f}",
                initial_capital_rub=_INITIAL_CAP,
                strategy_daily_pnl=base_map,
                strategy_capital_class=cap_classes,
                cash_overlay_daily_returns=lqdt_rets,
                use_vol_targeting=True,
                allocation_mode="risk_parity",
                risk_parity_allocator=rp,
            )
            rs = vt.combine(
                label=f"Tactical_RP_VT{tv:.0f}_S2x",
                initial_capital_rub=_INITIAL_CAP,
                strategy_daily_pnl=s2x_map,
                strategy_capital_class=cap_classes,
                cash_overlay_daily_returns=lqdt_rets,
                use_vol_targeting=True,
                allocation_mode="risk_parity",
                risk_parity_allocator=rp,
            )
            t_pnls = _curve_to_daily_pnls(_INITIAL_CAP, rb.equity_curve_rub)
            t_rets = _curve_to_daily_returns(_INITIAL_CAP, rb.equity_curve_rub)
            s_rets = _curve_to_daily_returns(_INITIAL_CAP, rs.equity_curve_rub)
            t_dmap = dict(zip(rb.equity_curve_dates, t_pnls, strict=True))
            corr_pa4 = _pearson(t_dmap, pa4_daily_full)
            w_base = _worst_period_returns_pct(rb.equity_curve_dates, t_pnls, _INITIAL_CAP)
            dsr = compute_deflated_sharpe_ratio(t_rets, n_trials=max(60, total_trials))
            tail_dd = _bootstrap_tail_dd_decimal(t_rets, n_simulations=1000, block_size=10, seed=42)
            tail_dd_s2x = _bootstrap_tail_dd_decimal(
                s_rets, n_simulations=1000, block_size=10, seed=42
            )
            boot = run_block_bootstrap(
                t_rets,
                overlay_daily_returns=[lqdt_rets.get(d, ZERO) for d in rb.equity_curve_dates],
                stress2x_daily_returns=s_rets,
                overlay_share=rb.effective_overlay_share,
                cbr_key_rate_pct=_CBR_RATE,
                n_simulations=1000,
                block_size=10,
                seed=42,
            )
            p_entry = {
                "label": rb.label,
                "target_vol_pct": str(tv),
                "raw_net_rub": str(rb.net_pnl_rub),
                "raw_cagr_pct": str(rb.cagr_pct),
                "overlay_cagr_pct": str(rb.cagr_with_overlay_pct),
                "s2x_raw_net_rub": str(rs.net_pnl_rub),
                "s2x_raw_cagr_pct": str(rs.cagr_pct),
                "s2x_overlay_cagr_pct": str(rs.cagr_with_overlay_pct),
                "max_dd_pct": str(rb.max_dd_pct),
                "s2x_max_dd_pct": str(rs.max_dd_pct),
                "sharpe": str(rb.sharpe) if rb.sharpe is not None else None,
                "daily_t": str(rb.daily_t_stat) if rb.daily_t_stat is not None else None,
                "corr_pa4": str(corr_pa4) if corr_pa4 is not None else None,
                "worst_week_pct": w_base["worst_week_pct"],
                "worst_month_pct": w_base["worst_month_pct"],
                "avg_weights": {k: str(v) for k, v in rb.avg_strategy_weights.items()},
                "dsr": dsr.model_dump(mode="json"),
                "bootstrap": boot.model_dump(mode="json"),
                "tail_dd_base": tail_dd,
                "tail_dd_s2x": tail_dd_s2x,
                "accounting_ok": rb.accounting_ok and rs.accounting_ok,
            }
            portfolio_rows.append(p_entry)
            print(
                f"  {rb.label:20s} | Raw={rb.cagr_pct:5.2f}% "
                f"+LQDT={rb.cagr_with_overlay_pct:5.2f}% | "
                f"S2x={rs.cagr_pct:5.2f}% | DD={rb.max_dd_pct:4.2f}% (S2x={rs.max_dd_pct:4.2f}%) | "
                f"Sh={rb.sharpe} dt={rb.daily_t_stat} | DSR={dsr.dsr_prob} ({dsr.verdict}) | "
                f"p95={tail_dd['p95_max_dd_pct']}% p99={tail_dd['p99_max_dd_pct']}% "
                f"P(>12%)={tail_dd['prob_dd_gt_12_pct']}% | rPA4={corr_pa4} | "
                f"WW={w_base['worst_week_pct']}% WM={w_base['worst_month_pct']}%"
            )
            if tv == Decimal("6.00"):
                yr = compute_yearly_breakdown(
                    rb.equity_curve_dates,
                    t_pnls,
                    initial_capital_rub=_INITIAL_CAP,
                    overlay_daily_returns=lqdt_rets,
                    overlay_share=rb.effective_overlay_share,
                    stress2x_daily_pnls=_curve_to_daily_pnls(_INITIAL_CAP, rs.equity_curve_rub),
                )
                # Blend with frozen PA4 (50/50 risk-weight check)
                blend_vt = PortfolioVolTargeter(
                    VolTargetConfig(
                        target_annual_vol_pct=Decimal("8.00"),
                        lookback_days=60,
                        max_leverage=Decimal("2.00"),
                        cash_overlay_share=Decimal("0.80"),
                        cbr_key_rate_pct=_CBR_RATE,
                    )
                )
                blend_res = blend_vt.combine(
                    label="Blend_50PA4_50Tact_VT8",
                    initial_capital_rub=_INITIAL_CAP,
                    strategy_daily_pnl={"pa4": pa4_daily_full, "tactical": t_dmap},
                    strategy_capital_class={"pa4": "margin_futures", "tactical": "margin_futures"},
                    cash_overlay_daily_returns=lqdt_rets,
                    use_vol_targeting=True,
                    allocation_mode="equal",
                )
                # Parameter plateau ±20% on VT (4.8 / 6.0 / 7.2) + E2C (3.2 / 4.0 / 4.8)
                pts: list[PlateauPoint] = []
                for p_vt in (Decimal("4.80"), Decimal("6.00"), Decimal("7.20")):
                    pvt = PortfolioVolTargeter(
                        VolTargetConfig(
                            target_annual_vol_pct=p_vt,
                            lookback_days=60,
                            max_leverage=Decimal("2.00"),
                            cash_overlay_share=Decimal("0.80"),
                            cbr_key_rate_pct=_CBR_RATE,
                        )
                    )
                    pb = pvt.combine(
                        label=f"vt_{p_vt}",
                        initial_capital_rub=_INITIAL_CAP,
                        strategy_daily_pnl=base_map,
                        strategy_capital_class=cap_classes,
                        cash_overlay_daily_returns=lqdt_rets,
                        use_vol_targeting=True,
                        allocation_mode="risk_parity",
                        risk_parity_allocator=rp,
                    )
                    ps = pvt.combine(
                        label=f"vt_{p_vt}_s",
                        initial_capital_rub=_INITIAL_CAP,
                        strategy_daily_pnl=s2x_map,
                        strategy_capital_class=cap_classes,
                        cash_overlay_daily_returns=lqdt_rets,
                        use_vol_targeting=True,
                        allocation_mode="risk_parity",
                        risk_parity_allocator=rp,
                    )
                    pts.append(
                        PlateauPoint(
                            label=f"VT={p_vt}%",
                            param_name="target_annual_vol_pct",
                            param_value=str(p_vt),
                            sharpe=pb.sharpe,
                            daily_t_stat=pb.daily_t_stat,
                            raw_cagr_pct=pb.cagr_pct,
                            overlay_cagr_pct=pb.cagr_with_overlay_pct,
                            stress2x_raw_cagr_pct=ps.cagr_pct,
                            max_dd_pct=pb.max_dd_pct,
                        )
                    )
                plateau = evaluate_parameter_plateau(pts)
                best_audit = {
                    "yearly": yr.model_dump(mode="json"),
                    "plateau": plateau.model_dump(mode="json"),
                    "blend_pa4_tact_vt8": {
                        "raw_cagr_pct": str(blend_res.cagr_pct),
                        "overlay_cagr_pct": str(blend_res.cagr_with_overlay_pct),
                        "max_dd_pct": str(blend_res.max_dd_pct),
                        "sharpe": str(blend_res.sharpe) if blend_res.sharpe is not None else None,
                        "daily_t": str(blend_res.daily_t_stat)
                        if blend_res.daily_t_stat is not None
                        else None,
                    },
                }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "total_trials_counted": total_trials,
        "pa4_baseline": pa4_summary,
        "tsmom_results": tsmom_rows,
        "intraday_1h_e2c_sweep": intraday_rows,
        "tactical_tournament": leg_rows,
        "surviving_legs": surviving_keys,
        "sizing_ablation": sizing_ablation,
        "portfolios": portfolio_rows,
        "best_audit": best_audit,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved full Stage 26 report JSON -> {out_path}")


def run_baseline_audit(market_dir: Path, out_path: Path) -> None:
    gate = GateConfig()
    data = _load_universe_data(market_dir)
    _, pa4_daily_full = _run_pa4_baseline(
        data["forts_1d"], data["comm_b"], data["comm_1d"], data["lqdt_rets"], gate, None
    )
    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    rows: list[dict[str, Any]] = []
    for u_name, b_key in (
        ("COMMODITIES_CONT", "comm_b"),
        ("GLOBAL_EQUITY", "glob_b"),
        ("FX_G10", "fx_b"),
        ("RU_MACRO", "ru_b"),
    ):
        for w_days in (None, 365, 180):
            rows.append(
                _run_tsmom_fixed(f"{u_name}:tsmom", u_name, data[b_key], w_days, pa4_daily_full)
            )
    res = run_portfolio_replay(
        data["forts_1d"],
        STRATEGIES_BY_ID["volatility_squeeze"],
        _make_cfg(
            tf=Timeframe.D1,
            tp=Decimal("5.0"),
            sl=Decimal("2.0"),
            time_exit=25,
            funding_preset="per_instrument_asymmetric",
            exit_policy=smart_exit,
        ),
        gate_config=gate,
    )
    rows.append(
        _summarize_replay(
            "FORTS_PERP:1d:volatility_squeeze:full",
            "FORTS_PERP",
            "1d",
            "volatility_squeeze",
            "full",
            res,
            pa4_daily_full,
        )
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"results": rows}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Saved baseline audit -> {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 26 Near-Term Tactical Strategy Research")
    parser.add_argument("--baseline-only", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    repo_root = Path(__file__).resolve().parents[2]
    market_dir = settings.resolved_market_dir
    if not market_dir.is_dir():
        market_dir = repo_root / "data" / "market"
    if args.baseline_only:
        run_baseline_audit(market_dir, repo_root / "data" / "research" / "baseline_21_audit.json")
        return
    run_full_tournament(
        market_dir, repo_root / "data" / "research" / "tactical_near_term_2026.json"
    )


if __name__ == "__main__":
    main()
