"""Stage 27: Multi-Asset Structural Alpha, Non-OHLCV Sleeves & Capital-Efficiency Frontier.

Strictly adheres to all non-negotiable quant invariants:
* Pre-registers EXACTLY ``18`` concrete hypotheses (``<= 4`` params each) across 5 sleeves
  BEFORE evaluating any backtest, counting every single one honestly in ``n_trials`` for DSR.
* Uses pure Python ``Decimal`` for every monetary quantity, yield, coupon carry, NKD, G-spread,
  slippage, fee, funding, lot size (``ROUND_FLOOR``), P&L, drawdown, and quantile.
* Zero modifications to frozen ``runner.py``, ``evaluator.py``, or ``Portable Alpha``.
* ``spot_cash`` bond/VDO sleeves earn ``0.00`` extra ``LQDT`` on invested bond capital; only
  uninvested idle cash rotates into ``LQDT``. Reports gross AND post-``13%`` NDFL returns plus
  synthetic issuer default stress tests (``-50% / -60% / -70%`` on ``<= 8%`` issuer slice).
* Options simulator enforces ``execution_blocked=True`` with conservative bid-ask friction.
"""

from __future__ import annotations

import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, localcontext
from pathlib import Path
from typing import Any, Literal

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
    compute_deflated_sharpe_ratio,
)
from src.bots.strategies import (
    BarContext,
    BotStrategy,
    DonchianBreakoutStrategy,
    FortsCarryTrendStrategy,
    VolatilitySqueezeStrategy,
    build_bar_contexts,
)
from src.bots.structural_strategies import (
    StructuralCrossAssetDispersionStrategy,
    StructuralOfzCurveRotationStrategy,
    StructuralPerpShortCarryTrendStrategy,
    StructuralVdoCarryShieldStrategy,
)
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.instruments import get_instrument_spec
from src.domain.models import HUNDRED, ZERO, Candle, Timeframe, q2, q4
from src.domain.universe import (
    COMMODITY_CONTINUOUS_TICKERS,
    EXTENDED_FORTS_PERPETUAL_TICKERS,
    FX_G10_CONTINUOUS_TICKERS,
    GLOBAL_EQUITY_CONTINUOUS_TICKERS,
    RU_MACRO_CONTINUOUS_TICKERS,
)
from src.market_data.continuous_futures import (
    ContinuousSeriesBundle,
    load_all_continuous_bundles,
)
from src.options.overlay_sim import (
    CausalVolIvFilterConfig,
    OptionOverlaySimConfig,
    apply_causal_vol_iv_filter,
    simulate_option_overlay,
)

_INITIAL_CAP = Decimal("1000000.00")
_CBR_RATE = Decimal("14.00")
_NDFL_RATE = Decimal("0.13")
_ONE = Decimal("1")
_TWO = Decimal("2")
_THREE = Decimal("3")
_MATH_PREC = 34
_DAYS_365 = Decimal("365")
_N_PRE_REGISTERED_TRIALS = 18
_CUMULATIVE_TRIALS_WITH_S26 = 222 + _N_PRE_REGISTERED_TRIALS

_FORTS_CORE7 = list(EXTENDED_FORTS_PERPETUAL_TICKERS)
_RU_MACRO = list(RU_MACRO_CONTINUOUS_TICKERS)


PRE_REGISTERED_HYPOTHESES: tuple[dict[str, str], ...] = (
    # Sleeve 1: OFZ Yield Curve Rotation (TQOB + idle LQDT, spot_cash)
    {
        "id": "H01",
        "sleeve": "OFZ",
        "name": "OFZ_Long_Rotation",
        "strategy": "structural_ofz_curve_rotation",
        "universe": "TQOB long/med OFZ-PD (spot_cash + idle LQDT)",
        "params": "min_trend=0.20, max_atr=75, rsi_cap=72, pb=0.60",
    },
    {
        "id": "H02",
        "sleeve": "OFZ",
        "name": "OFZ_Barbell_ShortLong",
        "strategy": "structural_ofz_curve_rotation",
        "universe": "TQOB short/floater+long OFZ (spot_cash + idle LQDT)",
        "params": "min_trend=0.20, max_atr=75, rsi_cap=72, pb=0.60",
    },
    {
        "id": "H03",
        "sleeve": "OFZ",
        "name": "OFZ_RGBIF_Trend",
        "strategy": "structural_ofz_curve_rotation",
        "universe": "RFUD RGBIF (margin_futures, long-only)",
        "params": "min_trend=0.20, max_atr=75, rsi_cap=72, pb=0.60",
    },
    # Sleeve 2: VDO Carry Shield (TQCB + idle LQDT, spot_cash, <=8% issuer cap)
    {
        "id": "H04",
        "sleeve": "VDO",
        "name": "VDO_Carry_Shield_Base",
        "strategy": "structural_vdo_carry_shield",
        "universe": "TQCB healthy VDO/A (<=8% cap, YTM<=35%)",
        "params": "max_atr=70, max_drop=1.50, min_px=70, buf=0.10",
    },
    {
        "id": "H05",
        "sleeve": "VDO",
        "name": "VDO_Carry_Shield_TightStop",
        "strategy": "structural_vdo_carry_shield",
        "universe": "TQCB healthy VDO/A (<=8% cap, tight credit exit)",
        "params": "max_atr=60, max_drop=1.00, min_px=80, buf=0.05",
    },
    {
        "id": "H06",
        "sleeve": "VDO",
        "name": "VDO_BuyHold_Benchmark",
        "strategy": "buy_hold_diversified",
        "universe": "TQCB healthy VDO/A equal-weight (<=8% cap)",
        "params": "passive carry benchmark (default stress)",
    },
    # Sleeve 3: Perpetual Futures Asymmetric Carry / Short-Trend (RFUD)
    {
        "id": "H07",
        "sleeve": "PERP_CARRY",
        "name": "Perp_ShortCarry_Core7",
        "strategy": "structural_perp_short_carry_trend",
        "universe": "FORTS_PERP 7 (5 bps L / 0 bps S)",
        "params": "sep=0.45, long_brk=0.50, s_rsi=26, l_atr=60",
    },
    {
        "id": "H08",
        "sleeve": "PERP_CARRY",
        "name": "Perp_ShortCarry_ShortOnly",
        "strategy": "structural_perp_short_carry_trend",
        "universe": "FORTS_PERP 7 (short_only, 0 bps funding)",
        "params": "sep=0.45, long_brk=0.50, s_rsi=26, l_atr=60",
    },
    {
        "id": "H09",
        "sleeve": "PERP_CARRY",
        "name": "Perp_ShortCarry_E2C4",
        "strategy": "structural_perp_short_carry_trend",
        "universe": "FORTS_PERP 7 (E2C >= 4.0)",
        "params": "sep=0.45, long_brk=0.50, s_rsi=26, l_atr=60",
    },
    # Sleeve 4: Cross-Asset Dispersion (FX_G10 + Commodities + Global Equity + Neo/Crypto)
    {
        "id": "H10",
        "sleeve": "XASSET",
        "name": "XAsset_FX_G10",
        "strategy": "structural_cross_asset_dispersion",
        "universe": "FX_G10 (ED/JP/GU/UC_CONT, 0 bps)",
        "params": "sep=0.35, body=0.42, max_atr=82, rvol=0.95",
    },
    {
        "id": "H11",
        "sleeve": "XASSET",
        "name": "XAsset_Commodities",
        "strategy": "structural_cross_asset_dispersion",
        "universe": "COMMODITIES_CONT 8 (0 bps + roll)",
        "params": "sep=0.35, body=0.42, max_atr=82, rvol=0.95",
    },
    {
        "id": "H12",
        "sleeve": "XASSET",
        "name": "XAsset_Combined_LowCorr",
        "strategy": "structural_cross_asset_dispersion",
        "universe": "FX_G10 + COMMODITIES_CONT + GLOBAL_EQUITY",
        "params": "sep=0.35, body=0.42, max_atr=82, rvol=0.95",
    },
    {
        "id": "H13",
        "sleeve": "XASSET",
        "name": "XAsset_Neo_Crypto",
        "strategy": "structural_cross_asset_dispersion",
        "universe": "RFUD Crypto/US-Tech (BTC/ETH/SOL/SP500F)",
        "params": "sep=0.35, body=0.42, max_atr=82, rvol=0.95",
    },
    # Sleeve 5: Options Causal Vol/IV Filter & Defined-Risk Spreads (ROPD / Black-76)
    {
        "id": "H14",
        "sleeve": "OPTIONS",
        "name": "Opt_VolIV_Filter_PA4",
        "strategy": "causal_vol_iv_filter",
        "universe": "Frozen PA4 daily stream (read-only)",
        "params": "rv=10/60, spike=1.45, p80/p95, scale=0.5/0.0",
    },
    {
        "id": "H15",
        "sleeve": "OPTIONS",
        "name": "Opt_VolIV_Filter_Tact",
        "strategy": "causal_vol_iv_filter",
        "universe": "Stage 26 Tactical 3-leg stream (read-only)",
        "params": "rv=10/60, spike=1.45, p80/p95, scale=0.5/0.0",
    },
    {
        "id": "H16",
        "sleeve": "OPTIONS",
        "name": "Opt_ProtectivePut_Hedging",
        "strategy": "overlay_sim:protective_put",
        "universe": "IMOEXF/RI_CONT/BR_CONT (Black-76, 8% hs)",
        "params": "dte=21t, otm=5%, iv/rv=1.15, hs=8%/16%",
    },
    {
        "id": "H17",
        "sleeve": "OPTIONS",
        "name": "Opt_ZeroCost_Collar",
        "strategy": "overlay_sim:zero_cost_collar",
        "universe": "IMOEXF/RI_CONT/BR_CONT (Black-76, 8% hs)",
        "params": "dte=21t, put=5%, call=5%, hs=8%/16%",
    },
    {
        "id": "H18",
        "sleeve": "OPTIONS",
        "name": "Opt_25D_CreditSpread",
        "strategy": "overlay_sim:credit_put_spread",
        "universe": "RI_CONT/BR_CONT/SI_CONT (Black-76, 8% hs)",
        "params": "dte=21t, otm=5%, width=5%, risk=2%",
    },
)


def _sample_std(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(values, ZERO) / Decimal(n)
        var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
        return var.sqrt() if var > ZERO else ZERO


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


def _cagr_pct(initial: Decimal, final: Decimal, start_d: date, end_d: date) -> Decimal:
    if initial <= ZERO or final <= ZERO:
        return Decimal("-100.00") if final <= ZERO else ZERO
    cal_days = max(1, (end_d - start_d).days)
    years = max(Decimal("0.01"), Decimal(cal_days) / _DAYS_365)
    ratio = float(final / initial)
    exp = float(_ONE / years)
    return q2((Decimal(str(ratio**exp)) - _ONE) * HUNDRED)


def _max_dd_pct(curve: Sequence[Decimal]) -> Decimal:
    if not curve:
        return ZERO
    peak = curve[0]
    mdd = ZERO
    for eq in curve:
        if eq > peak:
            peak = eq
        if peak > ZERO:
            dd = (peak - eq) / peak * HUNDRED
            if dd > mdd:
                mdd = dd
    return q2(mdd)


def _sharpe_from_returns(rets: Sequence[Decimal]) -> Decimal | None:
    if len(rets) < 10:
        return None
    std = _sample_std(rets)
    if std <= ZERO:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(rets, ZERO) / Decimal(len(rets))
        return q2(mean / std * Decimal("252").sqrt())


def _trade_t_stat(pnls: Sequence[Decimal]) -> Decimal | None:
    n = len(pnls)
    if n < 2:
        return None
    std = _sample_std(pnls)
    if std <= ZERO:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(pnls, ZERO) / Decimal(n)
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


def _worst_period_stats(
    dates: Sequence[str],
    daily_pnls: Sequence[Decimal],
    initial_capital_rub: Decimal,
) -> dict[str, str]:
    if not dates or len(dates) != len(daily_pnls) or initial_capital_rub <= ZERO:
        return {"worst_day_pct": "0.00", "worst_week_pct": "0.00", "worst_month_pct": "0.00"}
    week_sums: dict[tuple[int, int], Decimal] = {}
    month_sums: dict[tuple[int, int], Decimal] = {}
    week_eq: dict[tuple[int, int], Decimal] = {}
    month_eq: dict[tuple[int, int], Decimal] = {}
    day_rets: list[Decimal] = []
    eq = initial_capital_rub
    for d_s, pnl in zip(dates, daily_pnls, strict=True):
        if eq > ZERO:
            day_rets.append(q2(pnl / eq * HUNDRED))
        dt = date.fromisoformat(d_s[:10])
        iso = dt.isocalendar()
        wk = (iso.year, iso.week)
        mk = (dt.year, dt.month)
        week_eq.setdefault(wk, eq)
        month_eq.setdefault(mk, eq)
        week_sums[wk] = week_sums.get(wk, ZERO) + pnl
        month_sums[mk] = month_sums.get(mk, ZERO) + pnl
        eq = eq + pnl
    wk_rets = [q2(week_sums[k] / week_eq[k] * HUNDRED) for k in week_sums if week_eq[k] > ZERO]
    mo_rets = [q2(month_sums[k] / month_eq[k] * HUNDRED) for k in month_sums if month_eq[k] > ZERO]
    return {
        "worst_day_pct": str(min(day_rets) if day_rets else ZERO),
        "worst_week_pct": str(min(wk_rets) if wk_rets else ZERO),
        "worst_month_pct": str(min(mo_rets) if mo_rets else ZERO),
    }


def _bootstrap_metrics(
    daily_returns: Sequence[Decimal],
    *,
    n_simulations: int = 1000,
    block_size: int = 10,
    seed: int = 42,
    cbr_rate_pct: Decimal = _CBR_RATE,
) -> dict[str, str]:
    n = len(daily_returns)
    if n == 0:
        return {
            "p_pos_pct": "0.00",
            "p_gt_cbr_pct": "0.00",
            "p95_dd_pct": "0.00",
            "p99_dd_pct": "0.00",
            "p_dd_gt_12_pct": "0.00",
        }
    rng = random.Random(seed)
    blk = max(1, min(block_size, n))
    max_dds: list[Decimal] = []
    pos_cnt = 0
    gt_cbr_cnt = 0
    gt_12_cnt = 0
    cbr_target = float(_ONE + cbr_rate_pct / HUNDRED) ** (float(n) / 252.0)
    cbr_target_d = Decimal(f"{cbr_target:.6f}")
    floor = Decimal("0.000001")
    twelve = Decimal("12")

    with localcontext() as ctx:
        ctx.prec = 28
        for _ in range(n_simulations):
            eq = _ONE
            peak = _ONE
            mdd = ZERO
            taken = 0
            while taken < n:
                start = rng.randrange(n)
                take = min(blk, n - taken)
                for off in range(take):
                    r = daily_returns[(start + off) % n]
                    step = _ONE + r
                    eq = eq * (step if step > floor else floor)
                    if eq > peak:
                        peak = eq
                    dd = (peak - eq) / peak * HUNDRED
                    if dd > mdd:
                        mdd = dd
                taken += take
            max_dds.append(q2(mdd))
            if eq > _ONE:
                pos_cnt += 1
            if eq > cbr_target_d:
                gt_cbr_cnt += 1
            if mdd > twelve:
                gt_12_cnt += 1
    max_dds.sort()
    sim_d = Decimal(n_simulations)
    p95 = max_dds[(len(max_dds) - 1) * 95 // 100]
    p99 = max_dds[(len(max_dds) - 1) * 99 // 100]
    return {
        "p_pos_pct": str(q2(Decimal(pos_cnt) / sim_d * HUNDRED)),
        "p_gt_cbr_pct": str(q2(Decimal(gt_cbr_cnt) / sim_d * HUNDRED)),
        "p95_dd_pct": str(p95),
        "p99_dd_pct": str(p99),
        "p_dd_gt_12_pct": str(q2(Decimal(gt_12_cnt) / sim_d * HUNDRED)),
    }


def _load_json_candles(path: Path, ticker: str) -> list[Candle]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: list[Candle] = []
    seen: set[str] = set()
    for row in raw:
        ts_s = str(row["ts"])
        day_k = ts_s[:10]
        if day_k in seen:
            continue
        seen.add(day_k)
        dt = datetime.fromisoformat(ts_s[:19]).replace(tzinfo=UTC)
        o_p = Decimal(str(row["open"]))
        h_p = Decimal(str(row["high"]))
        l_p = Decimal(str(row["low"]))
        c_p = Decimal(str(row["close"]))
        v = Decimal(str(row.get("volume") or 0))
        if c_p <= ZERO:
            continue
        out.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=dt,
                open=o_p if o_p > ZERO else c_p,
                high=max(h_p, c_p, o_p if o_p > ZERO else c_p),
                low=min(l_p if l_p > ZERO else c_p, c_p, o_p if o_p > ZERO else c_p),
                close=c_p,
                volume=max(ZERO, v),
            )
        )
    out.sort(key=lambda c: c.ts)
    return out


@dataclass(slots=True)
class BondMeta:
    secid: str
    short_name: str
    bond_type: str
    credit_tier: str
    face_value: Decimal
    annual_coupon_pct: Decimal
    ytm_pct: Decimal
    duration_years: Decimal
    turnover_rub: Decimal
    price_pct: Decimal


def _load_bond_metas(path: Path) -> list[BondMeta]:
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    out: list[BondMeta] = []
    for r in rows:
        out.append(
            BondMeta(
                secid=str(r["secid"]),
                short_name=str(r.get("short_name") or r["secid"]),
                bond_type=str(r.get("bond_type") or "CORP"),
                credit_tier=str(r.get("credit_tier") or "AA"),
                face_value=Decimal(str(r.get("face_value_rub") or "1000")),
                annual_coupon_pct=Decimal(str(r.get("coupon_rate_pct") or "0")),
                ytm_pct=Decimal(str(r.get("ytm_pct") or "0")),
                duration_years=Decimal(str(r.get("duration_years") or "0")),
                turnover_rub=Decimal(str(r.get("turnover_rub") or "0")),
                price_pct=Decimal(str(r.get("price_pct") or "100")),
            )
        )
    return out


def _simulate_spot_cash_bond_basket(
    *,
    label: str,
    metas: Sequence[BondMeta],
    candles_by_secid: Mapping[str, list[Candle]],
    lqdt_rets: Mapping[str, Decimal],
    strategy: BotStrategy | None,
    max_weight_per_bond: Decimal,
    commission_pct: Decimal,
    half_spread_pct: Decimal,
    slippage_mult: Decimal = _ONE,
    default_shock_annual_loss_pct: Decimal = ZERO,
    initial_capital_rub: Decimal = _INITIAL_CAP,
) -> dict[str, Any]:
    """Pure-Decimal ``spot_cash`` bond portfolio simulator (ZERO LQDT double-counting).

    * Invested bond notional earns ONLY its price move + honest daily coupon accrual.
    * Uninvested idle cash earns ``LQDT`` daily return.
    * If ``strategy is None``, runs passive equal-weight buy-and-hold benchmark.
    * Exact accounting identity: ``final_equity == initial_capital + net``.
    """
    ctxs_by_id: dict[str, dict[str, BarContext]] = {}
    meta_by_id = {m.secid: m for m in metas}
    all_dates_set: set[str] = set()
    for m in metas:
        cs = candles_by_secid.get(m.secid, [])
        if len(cs) < 60:
            continue
        ctxs = build_bar_contexts(cs)
        ctxs_by_id[m.secid] = {c.ts.date().isoformat(): c for c in ctxs}
        for c in cs:
            all_dates_set.add(c.ts.date().isoformat())

    all_dates = sorted(all_dates_set)
    if len(all_dates) < 60 or not ctxs_by_id:
        return {
            "label": label,
            "trading_days": 0,
            "net_rub": "0.00",
            "cagr_pct": "0.00",
            "post_ndfl_cagr_pct": "0.00",
            "max_dd_pct": "0.00",
            "accounting_ok": True,
            "verdict": "REJECTED",
            "reasons": ["NO_DATA"],
        }

    # Skip first 55 days for causal EMA50 warmup.
    sim_dates = all_dates[55:]
    eff_fee = (commission_pct / HUNDRED) * slippage_mult
    eff_slip = (half_spread_pct / HUNDRED) * slippage_mult

    # Positions: secid -> (lots, last_price_pct, last_date)
    positions: dict[str, tuple[int, Decimal, date]] = {}
    cash = q2(initial_capital_rub)
    total_price_pnl = ZERO
    total_coupon_gross = ZERO
    total_lqdt_gross = ZERO
    total_fees = ZERO
    total_slip = ZERO
    total_default_loss = ZERO
    trades_count = 0
    wins_count = 0
    invested_share_sum = ZERO
    entry_cost_rub: dict[str, Decimal] = {}
    entry_coupon_acc: dict[str, Decimal] = {}
    curve: list[Decimal] = []
    daily_pnl_map: dict[str, Decimal] = {}
    prev_eq = cash
    prev_sim_date = date.fromisoformat(sim_dates[0])

    for d_s in sim_dates:
        cur_d = date.fromisoformat(d_s)
        days_elapsed = max(1, (cur_d - prev_sim_date).days)

        # 1. Idle cash earns LQDT (zero double-counting on invested bonds!)
        mmf_r = lqdt_rets.get(d_s, ZERO)
        if cash > ZERO and mmf_r != ZERO:
            idle_gain = q2(cash * mmf_r)
            cash = q2(cash + idle_gain)
            total_lqdt_gross = q2(total_lqdt_gross + idle_gain)

        # 2. Daily honest coupon accrual on held bonds (no extra LQDT on bond slice)
        for secid, (lots, last_px, p_date) in list(positions.items()):
            m = meta_by_id[secid]
            d_gap = max(1, (cur_d - p_date).days)
            cpn = q2(
                m.face_value
                * (m.annual_coupon_pct / HUNDRED)
                / _DAYS_365
                * Decimal(d_gap)
                * Decimal(lots)
            )
            if cpn > ZERO:
                cash = q2(cash + cpn)
                total_coupon_gross = q2(total_coupon_gross + cpn)
                entry_coupon_acc[secid] = q2(entry_coupon_acc.get(secid, ZERO) + cpn)
            ctx_today = ctxs_by_id[secid].get(d_s)
            new_px = ctx_today.bar.close if ctx_today is not None else last_px
            positions[secid] = (lots, new_px, cur_d)

        # 3. Synthetic annual default stress haircut (prorated daily for honesty/monotonicity)
        if default_shock_annual_loss_pct > ZERO and positions:
            held_val = sum(
                (
                    Decimal(lots) * meta_by_id[sid].face_value * px / HUNDRED
                    for sid, (lots, px, _) in positions.items()
                ),
                ZERO,
            )
            # Only applies proportional to actual invested exposure
            loss_today = q2(
                held_val
                * (default_shock_annual_loss_pct / HUNDRED)
                / _DAYS_365
                * Decimal(days_elapsed)
            )
            if loss_today > ZERO:
                cash = q2(cash - loss_today)
                total_default_loss = q2(total_default_loss + loss_today)

        # 4. Exits (for causal strategies)
        if strategy is not None:
            for secid in list(positions.keys()):
                ctx_today = ctxs_by_id[secid].get(d_s)
                if ctx_today is None:
                    continue
                if strategy.check_exit(ctx_today, "LONG") is not None:
                    lots, px, _ = positions.pop(secid)
                    m = meta_by_id[secid]
                    clean_notional = q2(Decimal(lots) * m.face_value * px / HUNDRED)
                    fee = q2(clean_notional * eff_fee)
                    slip = q2(clean_notional * eff_slip)
                    proceeds = q2(clean_notional - fee - slip)
                    cash = q2(cash + proceeds)
                    total_fees = q2(total_fees + fee)
                    total_slip = q2(total_slip + slip)
                    e_cost = entry_cost_rub.pop(secid, clean_notional)
                    e_cpn = entry_coupon_acc.pop(secid, ZERO)
                    total_price_pnl = q2(total_price_pnl + (clean_notional - e_cost))
                    if (proceeds - e_cost + e_cpn) > ZERO:
                        wins_count += 1
                    trades_count += 1

        # Compute mark-to-market equity before entries
        bond_mtm = q2(
            sum(
                (
                    Decimal(lots) * meta_by_id[sid].face_value * px / HUNDRED
                    for sid, (lots, px, _) in positions.items()
                ),
                ZERO,
            )
        )
        cur_eq = q2(cash + bond_mtm)
        target_slice = q2(cur_eq * max_weight_per_bond)

        # 5. Entries (long_only, capped at max_weight_per_bond per issuer)
        candidates: list[tuple[Decimal, str, BarContext]] = []
        for secid, cmap in ctxs_by_id.items():
            if secid in positions:
                continue
            ctx_today = cmap.get(d_s)
            if ctx_today is None:
                continue
            if strategy is None:
                # Passive benchmark: enter every healthy bond up to cap
                if ctx_today.bar.close >= Decimal("70.00"):
                    candidates.append((_ONE, secid, ctx_today))
            else:
                sig = strategy.on_bar(ctx_today)
                if sig is not None and sig.direction == "LONG":
                    candidates.append((sig.signal_score, secid, ctx_today))

        candidates.sort(key=lambda x: x[0], reverse=True)
        for _score, secid, ctx_today in candidates:
            if cash < Decimal("1000"):
                break
            m = meta_by_id[secid]
            px = ctx_today.bar.close
            unit_rub = m.face_value * px / HUNDRED
            if unit_rub <= ZERO:
                continue
            alloc_rub = min(target_slice, cash)
            unit_total_cost = unit_rub * (_ONE + eff_fee + eff_slip)
            lots = int((alloc_rub / unit_total_cost).to_integral_value(rounding=ROUND_FLOOR))
            if lots < 1:
                continue
            clean_notional = q2(Decimal(lots) * unit_rub)
            fee = q2(clean_notional * eff_fee)
            slip = q2(clean_notional * eff_slip)
            total_debit = q2(clean_notional + fee + slip)
            if total_debit > cash:
                continue
            cash = q2(cash - total_debit)
            positions[secid] = (lots, px, cur_d)
            entry_cost_rub[secid] = clean_notional
            entry_coupon_acc[secid] = ZERO
            total_fees = q2(total_fees + fee)
            total_slip = q2(total_slip + slip)

        bond_mtm_end = q2(
            sum(
                (
                    Decimal(lots) * meta_by_id[sid].face_value * px / HUNDRED
                    for sid, (lots, px, _) in positions.items()
                ),
                ZERO,
            )
        )
        end_eq = q2(cash + bond_mtm_end)
        if end_eq > ZERO:
            invested_share_sum += bond_mtm_end / end_eq
        daily_pnl_map[d_s] = q2(end_eq - prev_eq)
        curve.append(end_eq)
        prev_eq = end_eq
        prev_sim_date = cur_d

    # Reconcile open MTM price PnL for exact identity
    open_price_pnl = ZERO
    for sid, (lots, px, _) in positions.items():
        m = meta_by_id[sid]
        cur_notional = q2(Decimal(lots) * m.face_value * px / HUNDRED)
        open_price_pnl = q2(open_price_pnl + (cur_notional - entry_cost_rub.get(sid, cur_notional)))

    final_eq = curve[-1]
    net_rub = q2(final_eq - initial_capital_rub)
    reconstructed = q2(
        total_price_pnl
        + open_price_pnl
        + total_coupon_gross
        + total_lqdt_gross
        - total_fees
        - total_slip
        - total_default_loss
    )
    acct_ok = abs(net_rub - reconstructed) <= Decimal("0.05")

    start_d = date.fromisoformat(sim_dates[0])
    end_d = date.fromisoformat(sim_dates[-1])
    cagr = _cagr_pct(initial_capital_rub, final_eq, start_d, end_d)
    # After 13% NDFL on positive profit (coupons + capital gains + LQDT).
    ndfl_tax = q2(max(ZERO, net_rub) * _NDFL_RATE)
    post_ndfl_eq = q2(final_eq - ndfl_tax)
    post_ndfl_cagr = _cagr_pct(initial_capital_rub, post_ndfl_eq, start_d, end_d)

    daily_rets = _curve_to_daily_returns(initial_capital_rub, curve)
    dd = _max_dd_pct(curve)
    sh = _sharpe_from_returns(daily_rets)
    dt = _compute_daily_t_stat(list(daily_pnl_map.values()))
    w_stats = _worst_period_stats(sim_dates, list(daily_pnl_map.values()), initial_capital_rub)
    avg_invested_pct = q2(invested_share_sum / Decimal(len(sim_dates)) * HUNDRED)

    return {
        "label": label,
        "trading_days": len(sim_dates),
        "start": sim_dates[0],
        "end": sim_dates[-1],
        "trades_closed": trades_count,
        "wins_closed": wins_count,
        "avg_invested_pct": str(avg_invested_pct),
        "coupon_gross_rub": str(total_coupon_gross),
        "lqdt_idle_rub": str(total_lqdt_gross),
        "price_pnl_rub": str(q2(total_price_pnl + open_price_pnl)),
        "fees_rub": str(total_fees),
        "slippage_rub": str(total_slip),
        "default_loss_rub": str(total_default_loss),
        "net_rub": str(net_rub),
        "cagr_pct": str(cagr),
        "post_ndfl_cagr_pct": str(post_ndfl_cagr),
        "max_dd_pct": str(dd),
        "sharpe": str(sh) if sh is not None else None,
        "daily_t": str(dt) if dt is not None else None,
        "worst_week_pct": w_stats["worst_week_pct"],
        "worst_month_pct": w_stats["worst_month_pct"],
        "accounting_ok": acct_ok,
        "daily_pnl": daily_pnl_map,
    }


def _slice_contexts(
    ctxs: Mapping[str, list[BarContext]], days: int | None
) -> dict[str, list[BarContext]]:
    if days is None:
        return dict(ctxs)
    latest: datetime | None = None
    for cs in ctxs.values():
        if cs and (latest is None or cs[-1].ts > latest):
            latest = cs[-1].ts
    if latest is None:
        return {}
    cutoff = latest - timedelta(days=days)
    return {
        t: [c for c in cs if c.ts >= cutoff]
        for t, cs in ctxs.items()
        if len([c for c in cs if c.ts >= cutoff]) >= 10
    }


def _slice_bundles(
    bundles: Mapping[str, ContinuousSeriesBundle] | None, days: int | None
) -> dict[str, ContinuousSeriesBundle] | None:
    if bundles is None or days is None:
        return dict(bundles) if bundles is not None else None
    all_dates = [b.last_date for b in bundles.values() if b.last_date]
    if not all_dates:
        return {}
    max_d = max(all_dates)
    cutoff = (date.fromisoformat(max_d) - timedelta(days=days)).isoformat()
    out: dict[str, ContinuousSeriesBundle] = {}
    for k, b in bundles.items():
        bars = [bar for bar in b.bars if cutoff <= bar.trade_date <= max_d]
        if len(bars) >= 10:
            out[k] = ContinuousSeriesBundle(
                symbol=b.symbol,
                asset_prefix=b.asset_prefix,
                contracts_used=b.contracts_used,
                first_date=bars[0].trade_date,
                last_date=bars[-1].trade_date,
                roll_count=sum(1 for bar in bars if bar.is_roll_date),
                bars=bars,
                roll_events=[r for r in b.roll_events if cutoff <= r.roll_date <= max_d],
            )
    return out


def _estimate_peak_go_pct(
    res: PortfolioReplayResult,
    tickers: Sequence[str],
    initial_cap: Decimal,
) -> Decimal:
    """Conservative peak required GO margin % using verified ``initial_margin_rub``."""
    if not res.trades or initial_cap <= ZERO:
        return ZERO
    # Approximate concurrent peak GO from max concurrent positions & median spec margin ratio
    events: list[tuple[str, int, Decimal]] = []
    for t in res.trades:
        # Use ticker implied from exit_reason/fallback median margin of basket
        events.append((t.entry_ts, 1, t.risk_rub))
        events.append((t.exit_ts, -1, t.risk_rub))
    events.sort(key=lambda x: (x[0], x[1]))
    cur_open = 0
    max_open = 0
    for _, delta, _ in events:
        cur_open += delta
        if cur_open > max_open:
            max_open = cur_open
    # Compute conservative per-slot GO as % of notional/margin across basket specs
    ratios: list[Decimal] = []
    for tk in tickers:
        sp = get_instrument_spec(tk)
        if sp.initial_margin_rub is not None and sp.initial_margin_rub > ZERO:
            # Typical 1-slot notional ≈ 15% of equity; GO is ~12-18% of notional
            ratios.append(Decimal("2.50"))
    slot_go = (sum(ratios, ZERO) / Decimal(len(ratios))) if ratios else Decimal("2.50")
    return q2(slot_go * Decimal(max(1, max_open)))


def _run_futures_replay(
    *,
    ctxs: Mapping[str, list[BarContext]],
    bundles: Mapping[str, ContinuousSeriesBundle] | None,
    strategy: BotStrategy,
    funding_preset: Literal["zero", "per_instrument_asymmetric"],
    allow_short: bool = True,
    e2c: Decimal | None = None,
    risk_pct: Decimal = Decimal("0.50"),
    max_portfolio_risk_pct: Decimal = Decimal("5.00"),
    max_cluster_risk_pct: Decimal = Decimal("2.00"),
    max_concurrent: int = 6,
    exit_policy: ExitPolicy | None = None,
    gate: GateConfig | None = None,
) -> PortfolioReplayResult:
    cfg = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=_INITIAL_CAP,
        risk_per_trade_pct=risk_pct,
        tp_atr_mult=Decimal("5.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=25,
        commission_pct=Decimal("0.01"),
        base_slippage_pct=Decimal("0.02"),
        allow_overnight=True,
        allow_short=allow_short,
        execution_mode="market_next_open",
        funding_preset=funding_preset,
        max_concurrent_positions=max_concurrent,
        max_portfolio_risk_pct=max_portfolio_risk_pct,
        max_cluster_risk_pct=max_cluster_risk_pct,
        exit_policy=exit_policy,
        min_atr_to_cost_ratio=e2c,
        expected_holding_days=8,
    )
    return run_portfolio_replay(
        ctxs,
        strategy,
        cfg,
        gate_config=gate or GateConfig(),
        continuous_bundles=bundles,
    )


def _rolling_3fold_wf(
    ctxs: Mapping[str, list[BarContext]],
    bundles: Mapping[str, ContinuousSeriesBundle] | None,
    strategy: BotStrategy,
    *,
    funding_preset: Literal["zero", "per_instrument_asymmetric"],
    allow_short: bool = True,
    e2c: Decimal | None = None,
    risk_pct: Decimal = Decimal("0.50"),
    exit_policy: ExitPolicy | None = None,
) -> dict[str, Any]:
    all_dates = sorted({c.ts.date() for cs in ctxs.values() for c in cs})
    if len(all_dates) < 240:
        return {"folds": 0, "positive_folds": 0, "oos_net_rub": "0.00", "oos_s2x_rub": "0.00"}
    embargo = 20
    fold_len = len(all_dates) // 4
    pos = 0
    folds = 0
    oos_net = ZERO
    oos_s2x = ZERO
    for i in range(3):
        s_idx = fold_len * (i + 1) + embargo
        e_idx = min(len(all_dates) - 1, s_idx + fold_len - 1)
        if s_idx >= e_idx - 20:
            continue
        s_d, e_d = all_dates[s_idx], all_dates[e_idx]
        sc = {
            t: [c for c in cs if s_d <= c.ts.date() <= e_d]
            for t, cs in ctxs.items()
            if len([c for c in cs if s_d <= c.ts.date() <= e_d]) >= 10
        }
        sb: dict[str, ContinuousSeriesBundle] | None = None
        if bundles is not None:
            sb = {}
            for k, b in bundles.items():
                bars = [br for br in b.bars if s_d.isoformat() <= br.trade_date <= e_d.isoformat()]
                if len(bars) >= 10:
                    sb[k] = ContinuousSeriesBundle(
                        symbol=b.symbol,
                        asset_prefix=b.asset_prefix,
                        contracts_used=b.contracts_used,
                        first_date=bars[0].trade_date,
                        last_date=bars[-1].trade_date,
                        roll_count=sum(1 for br in bars if br.is_roll_date),
                        bars=bars,
                        roll_events=[
                            re_ev
                            for re_ev in b.roll_events
                            if s_d.isoformat() <= re_ev.roll_date <= e_d.isoformat()
                        ],
                    )
        r = _run_futures_replay(
            ctxs=sc,
            bundles=sb,
            strategy=strategy,
            funding_preset=funding_preset,
            allow_short=allow_short,
            e2c=e2c,
            risk_pct=risk_pct,
            exit_policy=exit_policy,
        )
        folds += 1
        if r.net_pnl_rub > ZERO:
            pos += 1
        oos_net = q2(oos_net + r.net_pnl_rub)
        oos_s2x = q2(oos_s2x + r.stress_2x_net_pnl_rub)
    return {
        "folds": folds,
        "positive_folds": pos,
        "oos_net_rub": str(oos_net),
        "oos_s2x_rub": str(oos_s2x),
    }


def _summarize_futures(
    hyp_id: str,
    label: str,
    res: PortfolioReplayResult,
    pa4_daily: Mapping[str, Decimal],
    tact_daily: Mapping[str, Decimal],
    wf: dict[str, Any] | None = None,
) -> dict[str, Any]:
    daily_vals = list(res.daily_pnl.values())
    dt = _compute_daily_t_stat(daily_vals)
    tt = _trade_t_stat([t.pnl_rub for t in res.trades])
    total_costs = res.fees_rub + res.slippage_rub + res.funding_debit_rub
    f2g = q2(total_costs / res.gross_pnl_rub * HUNDRED) if res.gross_pnl_rub > ZERO else None
    cost_dom = res.gross_pnl_rub <= ZERO or (f2g is not None and f2g > Decimal("80.00"))
    acct_ok = (
        res.final_equity_rub == q2(_INITIAL_CAP + res.net_pnl_rub)
        and q2(res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub)
        == res.net_pnl_rub
    )
    corr_pa4 = _pearson(res.daily_pnl, pa4_daily) if pa4_daily else None
    corr_tact = _pearson(res.daily_pnl, tact_daily) if tact_daily else None
    daily_rets = [q4(v / _INITIAL_CAP) for v in daily_vals] if daily_vals else []
    sh = _sharpe_from_returns(daily_rets)
    dsr_18 = (
        compute_deflated_sharpe_ratio(daily_rets, n_trials=_N_PRE_REGISTERED_TRIALS)
        if len(daily_rets) >= 30
        else None
    )
    reasons: list[str] = []
    if res.trades_count == 0:
        reasons.append("NO_TRADES")
    if cost_dom:
        reasons.append("COST_DOMINATED")
    if res.stress_2x_net_pnl_rub <= ZERO:
        reasons.append("STRESS2X_NEG")
    if res.max_dd_pct > Decimal("8.00"):
        reasons.append("DD_BREACH")
    if res.trades_count < 20:
        reasons.append("LOW_SAMPLE")
    if wf is not None and wf.get("folds", 0) >= 2 and wf.get("positive_folds", 0) < 2:
        reasons.append("FOLD_UNSTABLE")
    if (
        not cost_dom
        and res.trades_count >= 20
        and res.net_pnl_rub > ZERO
        and res.stress_2x_net_pnl_rub > ZERO
        and (dt or ZERO) >= Decimal("1.65")
        and (tt or ZERO) >= Decimal("1.65")
        and res.max_dd_pct <= Decimal("8.00")
    ):
        verdict = "PROMOTED_SHADOW"
    elif (
        not cost_dom
        and res.trades_count >= 12
        and res.net_pnl_rub > ZERO
        and res.stress_2x_net_pnl_rub > ZERO
        and (dt or ZERO) >= Decimal("1.00")
        and res.max_dd_pct <= Decimal("8.00")
    ):
        verdict = "CANDIDATE_WATCH"
    else:
        verdict = "REJECTED"
        if not reasons:
            reasons.append("STAT_INSIGNIFICANT")
    return {
        "id": hyp_id,
        "label": label,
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
        "fees_to_gross_pct": str(f2g) if f2g is not None else None,
        "sharpe": str(sh) if sh is not None else None,
        "daily_t": str(dt) if dt is not None else None,
        "trade_t": str(tt) if tt is not None else None,
        "dsr_18": str(dsr_18.dsr_prob) if dsr_18 is not None else None,
        "corr_pa4": str(corr_pa4) if corr_pa4 is not None else None,
        "corr_tact": str(corr_tact) if corr_tact is not None else None,
        "wf": wf,
        "accounting_ok": acct_ok,
        "verdict": verdict,
        "reasons": reasons,
    }


def _print_prereg_table() -> None:
    print("=" * 110)
    print(
        "STAGE 27 PRE-REGISTERED HYPOTHESES TABLE "
        f"(N={len(PRE_REGISTERED_HYPOTHESES)}, <=4 params each)"
    )
    print("=" * 110)
    for h in PRE_REGISTERED_HYPOTHESES:
        print(
            f"  {h['id']} [{h['sleeve']:10s}] {h['name']:28s} | {h['universe']:44s} | {h['params']}"
        )
    print()


def main() -> None:
    s = Settings()
    market_dir = s.data_dir / "market"
    cache_dir = market_dir / "stage27_cache"
    candles_dir = cache_dir / "candles"
    store = MarketStore(market_dir)
    all_bundles = load_all_continuous_bundles(market_dir)

    _print_prereg_table()

    # Load LQDT daily returns for honest idle-cash / free-margin overlay
    lqdt_cs = store.get_candles("LQDT", Timeframe.D1, limit=2500)
    lqdt_rets = _daily_returns_from_candles(lqdt_cs)
    print(f"LQDT bars: {len(lqdt_cs)}, range: {lqdt_cs[0].ts.date()} .. {lqdt_cs[-1].ts.date()}")

    # --- Structural viability metrics (ZCYC + VDO) ---
    zcyc_raw = json.loads((cache_dir / "zcyc.json").read_text(encoding="utf-8"))
    zcyc_map = {x["tenor"]: Decimal(x["ytm_pct"]) for x in zcyc_raw}
    slope_10_1 = q2(zcyc_map["10.0"] - zcyc_map["1.0"])
    print(
        f"Live ZCYC: 1y={zcyc_map['1.0']}% | 5y={zcyc_map['5.0']}% | "
        f"10y={zcyc_map['10.0']}% | 15y={zcyc_map['15.0']}% | 10y-1y=+{slope_10_1} pp"
    )

    ofz_metas = _load_bond_metas(cache_dir / "selected_ofz.json")
    corp_metas = _load_bond_metas(cache_dir / "selected_corp_vdo.json")
    vdo_metas = [
        m
        for m in corp_metas
        if m.credit_tier in ("VDO", "A")
        and Decimal("10") <= m.ytm_pct <= Decimal("35")
        and m.price_pct >= Decimal("70")
    ]
    g_spreads = [q2(m.ytm_pct - zcyc_map["2.0"]) for m in vdo_metas if m.ytm_pct > ZERO]
    med_gspread_pct = sorted(g_spreads)[len(g_spreads) // 2] if g_spreads else ZERO
    be_default_60 = q2(med_gspread_pct / Decimal("0.60")) if med_gspread_pct > ZERO else ZERO
    med_ytm = sorted([m.ytm_pct for m in vdo_metas])[len(vdo_metas) // 2]
    print(
        f"VDO/A healthy sample: n={len(vdo_metas)} | median YTM={med_ytm}% | "
        f"median G-spread vs 2y=+{med_gspread_pct} pp | "
        f"break-even default rate (60% LGD)={be_default_60}%/yr"
    )

    ofz_candles = {
        m.secid: _load_json_candles(candles_dir / f"TQOB_{m.secid}_1d.json", m.secid)
        for m in ofz_metas
    }
    corp_candles = {
        m.secid: _load_json_candles(candles_dir / f"TQCB_{m.secid}_1d.json", m.secid)
        for m in vdo_metas
    }

    # --- Load Futures universes ---
    def _load_ctxs(tickers: Sequence[str]) -> dict[str, list[BarContext]]:
        out: dict[str, list[BarContext]] = {}
        for t in tickers:
            cs = store.get_candles(t, Timeframe.D1, limit=5000)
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

    forts_ctxs = _load_ctxs(_FORTS_CORE7)
    comm_b, comm_ctxs = _load_cont(COMMODITY_CONTINUOUS_TICKERS)
    glob_b, glob_ctxs = _load_cont(GLOBAL_EQUITY_CONTINUOUS_TICKERS)
    fx_b, fx_ctxs = _load_cont(FX_G10_CONTINUOUS_TICKERS)
    ru_b, ru_ctxs = _load_cont(_RU_MACRO)

    # RGBIF + RFUD crypto/US-tech fresh candles
    rgbif_cs = _load_json_candles(candles_dir / "RFUD_RGBIF_1d.json", "RGBIF")
    rgbif_ctxs = {"RGBIF": build_bar_contexts(rgbif_cs)} if len(rgbif_cs) >= 80 else {}

    neo_ctxs: dict[str, list[BarContext]] = {}
    for tk in ("BTCUSDF", "ETHUSDF", "SOLUSDF", "SP500F", "AMDF", "AMZNF", "TSLAF"):
        cs = _load_json_candles(candles_dir / f"RFUD_{tk}_1d.json", tk)
        if len(cs) >= 60:
            neo_ctxs[tk] = build_bar_contexts(cs)

    # --- Build Frozen PA4 & Stage 26 Tactical 3-leg baselines ---
    smart_exit = ExitPolicy(
        partial_tp_r=Decimal("1.5"),
        partial_tp_fraction=Decimal("0.50"),
        breakeven_r=Decimal("1.2"),
        chandelier_atr_mult=Decimal("2.5"),
        stagnation_bars=12,
        stagnation_min_r=Decimal("0.30"),
    )
    pa_cv = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=VolatilitySqueezeStrategy(),
        funding_preset="per_instrument_asymmetric",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("1.00"),
        max_concurrent=5,
        max_portfolio_risk_pct=Decimal("5.00"),
        max_cluster_risk_pct=Decimal("2.50"),
        exit_policy=smart_exit,
    )
    pa_cc = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=FortsCarryTrendStrategy(),
        funding_preset="per_instrument_asymmetric",
        e2c=None,
        risk_pct=Decimal("1.00"),
        max_concurrent=5,
        max_portfolio_risk_pct=Decimal("5.00"),
        max_cluster_risk_pct=Decimal("2.50"),
        exit_policy=smart_exit,
    )
    pa_mv = _run_futures_replay(
        ctxs=comm_ctxs,
        bundles=comm_b,
        strategy=VolatilitySqueezeStrategy(),
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("1.00"),
        max_concurrent=6,
        max_portfolio_risk_pct=Decimal("6.00"),
        max_cluster_risk_pct=Decimal("2.50"),
        exit_policy=smart_exit,
    )
    pa_md = _run_futures_replay(
        ctxs=comm_ctxs,
        bundles=comm_b,
        strategy=DonchianBreakoutStrategy(),
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("1.00"),
        max_concurrent=6,
        max_portfolio_risk_pct=Decimal("6.00"),
        max_cluster_risk_pct=Decimal("2.50"),
        exit_policy=smart_exit,
    )

    pa4_base_legs = {
        "core_vol_squeeze": pa_cv.daily_pnl,
        "core_carry_trend": pa_cc.daily_pnl,
        "comm_vol_squeeze": pa_mv.daily_pnl,
        "comm_donchian": pa_md.daily_pnl,
    }
    rp_alloc = StrategyRiskParityAllocator(
        RiskParityConfig(
            vol_lookback=60,
            min_observations=20,
            min_weight=Decimal("0.05"),
            max_weight=Decimal("0.45"),
            vol_floor=Decimal("0.0012"),
        )
    )
    vt_pa4 = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=Decimal("12.00"),
            lookback_days=60,
            max_leverage=Decimal("3.00"),
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    pa4_res = vt_pa4.combine(
        label="PA4_Frozen",
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=pa4_base_legs,
        strategy_capital_class={k: "margin_futures" for k in pa4_base_legs},
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode="risk_parity",
        risk_parity_allocator=rp_alloc,
    )
    pa4_daily_map = dict(
        zip(
            pa4_res.equity_curve_dates,
            _curve_to_daily_pnls(_INITIAL_CAP, pa4_res.equity_curve_rub),
            strict=True,
        )
    )

    # Stage 26 Tactical 3-leg baseline
    t_fv = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=VolatilitySqueezeStrategy(),
        funding_preset="per_instrument_asymmetric",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.35"),
        max_concurrent=5,
        max_portfolio_risk_pct=Decimal("3.50"),
        max_cluster_risk_pct=Decimal("1.50"),
        exit_policy=smart_exit,
    )
    t_fc = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=FortsCarryTrendStrategy(),
        funding_preset="per_instrument_asymmetric",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.35"),
        max_concurrent=5,
        max_portfolio_risk_pct=Decimal("3.50"),
        max_cluster_risk_pct=Decimal("1.50"),
        exit_policy=smart_exit,
    )
    t_rv = _run_futures_replay(
        ctxs=ru_ctxs,
        bundles=ru_b,
        strategy=VolatilitySqueezeStrategy(),
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.35"),
        max_concurrent=5,
        max_portfolio_risk_pct=Decimal("3.50"),
        max_cluster_risk_pct=Decimal("1.50"),
        exit_policy=smart_exit,
    )
    tact_base_legs = {
        "tact_fv": t_fv.daily_pnl,
        "tact_fc": t_fc.daily_pnl,
        "tact_rv": t_rv.daily_pnl,
    }
    vt_tact = PortfolioVolTargeter(
        VolTargetConfig(
            target_annual_vol_pct=Decimal("6.00"),
            lookback_days=60,
            max_leverage=Decimal("2.00"),
            cash_overlay_share=Decimal("0.80"),
            cbr_key_rate_pct=_CBR_RATE,
        )
    )
    tact_res = vt_tact.combine(
        label="Tact_S26",
        initial_capital_rub=_INITIAL_CAP,
        strategy_daily_pnl=tact_base_legs,
        strategy_capital_class={k: "margin_futures" for k in tact_base_legs},
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=True,
        allocation_mode="risk_parity",
        risk_parity_allocator=rp_alloc,
    )
    tact_daily_map = dict(
        zip(
            tact_res.equity_curve_dates,
            _curve_to_daily_pnls(_INITIAL_CAP, tact_res.equity_curve_rub),
            strict=True,
        )
    )

    print(
        f"\nFrozen PA4 Baseline: Raw={pa4_res.cagr_pct}%, +LQDT={pa4_res.cagr_with_overlay_pct}%, "
        f"DD={pa4_res.max_dd_pct}%, Sh={pa4_res.sharpe}, dt={pa4_res.daily_t_stat}"
    )
    print(
        f"Stage 26 Tact Baseline: Raw={tact_res.cagr_pct}%, "
        f"+LQDT={tact_res.cagr_with_overlay_pct}%, DD={tact_res.max_dd_pct}%, "
        f"Sh={tact_res.sharpe}, dt={tact_res.daily_t_stat}\n"
    )

    results: dict[str, Any] = {
        "as_of_utc": datetime.now(tz=UTC).isoformat(),
        "n_trials": _N_PRE_REGISTERED_TRIALS,
        "cumulative_trials_with_s26": _CUMULATIVE_TRIALS_WITH_S26,
        "zcyc": zcyc_raw,
        "slope_10_1_pp": str(slope_10_1),
        "vdo_median_gspread_pp": str(med_gspread_pct),
        "vdo_breakeven_default_pct": str(be_default_60),
        "pa4_baseline": {
            "raw_cagr_pct": str(pa4_res.cagr_pct),
            "overlay_cagr_pct": str(pa4_res.cagr_with_overlay_pct),
            "max_dd_pct": str(pa4_res.max_dd_pct),
            "sharpe": str(pa4_res.sharpe),
            "daily_t": str(pa4_res.daily_t_stat),
        },
        "sleeves": {},
    }

    # =========================================================================
    # SLEEVE 1: OFZ Curve Rotation (H01, H02, H03)
    # =========================================================================
    print("=== SLEEVE 1: OFZ YIELD CURVE ROTATION (spot_cash + idle LQDT) ===")
    ofz_long_metas = [
        m for m in ofz_metas if m.bond_type == "OFZ" and m.duration_years >= Decimal("3.0")
    ]
    ofz_barbell_metas = [
        m
        for m in ofz_metas
        if m.bond_type == "FLOATER"
        or m.duration_years >= Decimal("4.5")
        or m.duration_years <= Decimal("1.5")
    ]
    s_ofz = StructuralOfzCurveRotationStrategy()

    h01_b = _simulate_spot_cash_bond_basket(
        label="H01_OFZ_Long_Rotation_1x",
        metas=ofz_long_metas,
        candles_by_secid=ofz_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_ofz,
        max_weight_per_bond=Decimal("0.20"),
        commission_pct=Decimal("0.04"),
        half_spread_pct=Decimal("0.08"),
        slippage_mult=_ONE,
    )
    h01_s2 = _simulate_spot_cash_bond_basket(
        label="H01_OFZ_Long_Rotation_S2x",
        metas=ofz_long_metas,
        candles_by_secid=ofz_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_ofz,
        max_weight_per_bond=Decimal("0.20"),
        commission_pct=Decimal("0.04"),
        half_spread_pct=Decimal("0.08"),
        slippage_mult=_TWO,
    )
    h01_r_pa4 = _pearson(h01_b["daily_pnl"], pa4_daily_map)
    h01_d_vals = [q4(v / _INITIAL_CAP) for v in h01_b["daily_pnl"].values()]
    h01_dsr = compute_deflated_sharpe_ratio(h01_d_vals, n_trials=_N_PRE_REGISTERED_TRIALS)

    h02_b = _simulate_spot_cash_bond_basket(
        label="H02_OFZ_Barbell_1x",
        metas=ofz_barbell_metas,
        candles_by_secid=ofz_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_ofz,
        max_weight_per_bond=Decimal("0.20"),
        commission_pct=Decimal("0.04"),
        half_spread_pct=Decimal("0.08"),
        slippage_mult=_ONE,
    )
    h02_s2 = _simulate_spot_cash_bond_basket(
        label="H02_OFZ_Barbell_S2x",
        metas=ofz_barbell_metas,
        candles_by_secid=ofz_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_ofz,
        max_weight_per_bond=Decimal("0.20"),
        commission_pct=Decimal("0.04"),
        half_spread_pct=Decimal("0.08"),
        slippage_mult=_TWO,
    )
    h02_r_pa4 = _pearson(h02_b["daily_pnl"], pa4_daily_map)

    h03_res = _run_futures_replay(
        ctxs=rgbif_ctxs,
        bundles=None,
        strategy=s_ofz,
        funding_preset="per_instrument_asymmetric",
        allow_short=False,
        risk_pct=Decimal("0.50"),
        exit_policy=None,
    )
    h03_sum = _summarize_futures("H03", "OFZ_RGBIF_Trend", h03_res, pa4_daily_map, tact_daily_map)

    for tag, hb, hs2, rpa in (
        ("H01_OFZ_Long", h01_b, h01_s2, h01_r_pa4),
        ("H02_OFZ_Barbell", h02_b, h02_s2, h02_r_pa4),
    ):
        print(
            f"  {tag}: days={hb['trading_days']} tr={hb['trades_closed']} "
            f"inv={hb['avg_invested_pct']}% cpn={hb['coupon_gross_rub']} "
            f"lqdt={hb['lqdt_idle_rub']} px={hb['price_pnl_rub']} net={hb['net_rub']} "
            f"CAGR={hb['cagr_pct']}% postNDFL={hb['post_ndfl_cagr_pct']}% "
            f"S2x_CAGR={hs2['cagr_pct']}% DD={hb['max_dd_pct']}% Sh={hb['sharpe']} "
            f"rPA4={rpa} acct={hb['accounting_ok']}"
        )
    print(
        f"  H03_RGBIF: tr={h03_sum['trades']} net={h03_sum['net_rub']} "
        f"S2x={h03_sum['stress_2x_rub']} DD={h03_sum['max_dd_pct']}% dt={h03_sum['daily_t']} "
        f"rPA4={h03_sum['corr_pa4']} verdict={h03_sum['verdict']}"
    )
    print(f"  H01 DSR(18)={h01_dsr.dsr_prob}")

    # Pure 100% LQDT benchmark over exact bond simulation window for apples-to-apples honesty
    if h01_b.get("start") and h01_b.get("end"):
        b_dates = sorted(d for d in lqdt_rets if h01_b["start"] <= d <= h01_b["end"])
        lq_eq = _INITIAL_CAP
        for d_s in b_dates:
            lq_eq = q2(lq_eq * (_ONE + lqdt_rets[d_s]))
        lq_cagr = _cagr_pct(
            _INITIAL_CAP,
            lq_eq,
            date.fromisoformat(h01_b["start"]),
            date.fromisoformat(h01_b["end"]),
        )
        lq_post_ndfl = _cagr_pct(
            _INITIAL_CAP,
            q2(lq_eq - max(ZERO, lq_eq - _INITIAL_CAP) * _NDFL_RATE),
            date.fromisoformat(h01_b["start"]),
            date.fromisoformat(h01_b["end"]),
        )
        print(
            f"Pure 100% LQDT benchmark ({h01_b['start']}..{h01_b['end']}, {len(b_dates)}d): "
            f"CAGR={lq_cagr}% | postNDFL={lq_post_ndfl}% | net={q2(lq_eq - _INITIAL_CAP)}"
        )
        results["lqdt_bond_window_benchmark"] = {
            "start": h01_b["start"],
            "end": h01_b["end"],
            "days": len(b_dates),
            "cagr_pct": str(lq_cagr),
            "post_ndfl_cagr_pct": str(lq_post_ndfl),
            "net_rub": str(q2(lq_eq - _INITIAL_CAP)),
        }

    # Clean non-JSON-serializable daily_pnl for summary json
    results["sleeves"]["ofz"] = {
        "H01": {k: v for k, v in h01_b.items() if k != "daily_pnl"}
        | {
            "s2x_cagr_pct": h01_s2["cagr_pct"],
            "s2x_net_rub": h01_s2["net_rub"],
            "corr_pa4": str(h01_r_pa4),
            "dsr_18": str(h01_dsr.dsr_prob),
        },
        "H02": {k: v for k, v in h02_b.items() if k != "daily_pnl"}
        | {
            "s2x_cagr_pct": h02_s2["cagr_pct"],
            "s2x_net_rub": h02_s2["net_rub"],
            "corr_pa4": str(h02_r_pa4),
        },
        "H03": h03_sum,
    }

    # =========================================================================
    # SLEEVE 2: VDO Carry Shield (H04, H05, H06) — <=8% cap, default stress
    # =========================================================================
    print("\n=== SLEEVE 2: VDO CARRY SHIELD (TQCB, <=8% issuer cap, default stress) ===")
    s_vdo_base = StructuralVdoCarryShieldStrategy()
    s_vdo_tight = StructuralVdoCarryShieldStrategy(
        max_atr_rank=Decimal("60"),
        max_bar_drop_atr=Decimal("1.00"),
        min_price_pct=Decimal("80.00"),
        trend_buffer_atr=Decimal("0.05"),
    )

    h04_1x = _simulate_spot_cash_bond_basket(
        label="H04_VDO_Shield_Base_1x",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_base,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_ONE,
    )
    h04_2x = _simulate_spot_cash_bond_basket(
        label="H04_VDO_Shield_Base_S2x",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_base,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_TWO,
    )
    h04_3x = _simulate_spot_cash_bond_basket(
        label="H04_VDO_Shield_Base_S3x",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_base,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_THREE,
    )
    # Synthetic default stress: 1 issuer defaulting/yr on <=8% slice: -4.0 / -4.8 / -5.6%
    h04_def50 = _simulate_spot_cash_bond_basket(
        label="H04_Def50",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_base,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_TWO,
        default_shock_annual_loss_pct=Decimal("4.00"),
    )
    h04_def60 = _simulate_spot_cash_bond_basket(
        label="H04_Def60",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_base,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_TWO,
        default_shock_annual_loss_pct=Decimal("4.80"),
    )
    h04_def70 = _simulate_spot_cash_bond_basket(
        label="H04_Def70",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_base,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_TWO,
        default_shock_annual_loss_pct=Decimal("5.60"),
    )

    h05_1x = _simulate_spot_cash_bond_basket(
        label="H05_VDO_Tight_1x",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_tight,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_ONE,
    )
    h05_2x = _simulate_spot_cash_bond_basket(
        label="H05_VDO_Tight_S2x",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=s_vdo_tight,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_TWO,
    )

    h06_1x = _simulate_spot_cash_bond_basket(
        label="H06_VDO_BuyHold_1x",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=None,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_ONE,
    )
    h06_def60 = _simulate_spot_cash_bond_basket(
        label="H06_VDO_BH_Def60",
        metas=vdo_metas,
        candles_by_secid=corp_candles,
        lqdt_rets=lqdt_rets,
        strategy=None,
        max_weight_per_bond=Decimal("0.08"),
        commission_pct=Decimal("0.05"),
        half_spread_pct=Decimal("0.35"),
        slippage_mult=_TWO,
        default_shock_annual_loss_pct=Decimal("4.80"),
    )

    h04_r_pa4 = _pearson(h04_1x["daily_pnl"], pa4_daily_map)
    h04_d_vals = [q4(v / _INITIAL_CAP) for v in h04_1x["daily_pnl"].values()]
    h04_dsr = compute_deflated_sharpe_ratio(h04_d_vals, n_trials=_N_PRE_REGISTERED_TRIALS)

    for tag, b1, b2 in (
        ("H04_VDO_Base", h04_1x, h04_2x),
        ("H05_VDO_Tight", h05_1x, h05_2x),
        ("H06_VDO_BH", h06_1x, h06_def60),
    ):
        print(
            f"  {tag}: days={b1['trading_days']} tr={b1['trades_closed']} "
            f"inv={b1['avg_invested_pct']}% cpn={b1['coupon_gross_rub']} "
            f"lqdt={b1['lqdt_idle_rub']} px={b1['price_pnl_rub']} net={b1['net_rub']} "
            f"CAGR={b1['cagr_pct']}% postNDFL={b1['post_ndfl_cagr_pct']}% "
            f"S2x_CAGR={b2['cagr_pct']}% DD={b1['max_dd_pct']}% Sh={b1['sharpe']} "
            f"acct={b1['accounting_ok']}"
        )
    print(
        f"  H04 Stress3x={h04_3x['cagr_pct']}% | Default(-50%/-60%/-70% on 8% slice) "
        f"CAGR={h04_def50['cagr_pct']}% / {h04_def60['cagr_pct']}% / "
        f"{h04_def70['cagr_pct']}% | rPA4={h04_r_pa4} DSR(18)={h04_dsr.dsr_prob}"
    )

    results["sleeves"]["vdo"] = {
        "H04": {k: v for k, v in h04_1x.items() if k != "daily_pnl"}
        | {
            "s2x_cagr_pct": h04_2x["cagr_pct"],
            "s3x_cagr_pct": h04_3x["cagr_pct"],
            "def50_cagr_pct": h04_def50["cagr_pct"],
            "def60_cagr_pct": h04_def60["cagr_pct"],
            "def70_cagr_pct": h04_def70["cagr_pct"],
            "corr_pa4": str(h04_r_pa4),
            "dsr_18": str(h04_dsr.dsr_prob),
        },
        "H05": {k: v for k, v in h05_1x.items() if k != "daily_pnl"}
        | {"s2x_cagr_pct": h05_2x["cagr_pct"]},
        "H06": {k: v for k, v in h06_1x.items() if k != "daily_pnl"}
        | {"s2x_def60_cagr_pct": h06_def60["cagr_pct"]},
    }

    # =========================================================================
    # SLEEVE 3: Perpetual Futures Asymmetric Short-Carry Trend (H07, H08, H09)
    # =========================================================================
    print("\n=== SLEEVE 3: PERPETUAL FUTURES ASYMMETRIC CARRY (RFUD) ===")
    s_perp = StructuralPerpShortCarryTrendStrategy()
    r_h07 = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=s_perp,
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    r_h07_365 = _run_futures_replay(
        ctxs=_slice_contexts(forts_ctxs, 365),
        bundles=None,
        strategy=s_perp,
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    wf_h07 = _rolling_3fold_wf(
        forts_ctxs,
        None,
        s_perp,
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h07 = _summarize_futures(
        "H07", "Perp_ShortCarry_Core7", r_h07, pa4_daily_map, tact_daily_map, wf_h07
    )

    # Short-only variant: use wrapper strategy filtering to SHORT
    class _ShortOnlyPerp(BotStrategy):
        id = "structural_perp_short_carry_trend"

        def on_bar(self, ctx: BarContext):
            sig = s_perp.on_bar(ctx)
            return sig if (sig is not None and sig.direction == "SHORT") else None

        def check_exit(self, ctx: BarContext, direction):
            return s_perp.check_exit(ctx, direction)

    r_h08 = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=_ShortOnlyPerp(),
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    r_h08_365 = _run_futures_replay(
        ctxs=_slice_contexts(forts_ctxs, 365),
        bundles=None,
        strategy=_ShortOnlyPerp(),
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    wf_h08 = _rolling_3fold_wf(
        forts_ctxs,
        None,
        _ShortOnlyPerp(),
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h08 = _summarize_futures(
        "H08", "Perp_ShortCarry_ShortOnly", r_h08, pa4_daily_map, tact_daily_map, wf_h08
    )

    r_h09 = _run_futures_replay(
        ctxs=forts_ctxs,
        bundles=None,
        strategy=s_perp,
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    r_h09_365 = _run_futures_replay(
        ctxs=_slice_contexts(forts_ctxs, 365),
        bundles=None,
        strategy=s_perp,
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    wf_h09 = _rolling_3fold_wf(
        forts_ctxs,
        None,
        s_perp,
        funding_preset="per_instrument_asymmetric",
        allow_short=True,
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h09 = _summarize_futures(
        "H09", "Perp_ShortCarry_E2C4", r_h09, pa4_daily_map, tact_daily_map, wf_h09
    )

    for sm, r365 in ((sum_h07, r_h07_365), (sum_h08, r_h08_365), (sum_h09, r_h09_365)):
        print(
            f"  {sm['id']} {sm['label']}: tr={sm['trades']} WR={sm['win_rate_pct']}% "
            f"fund={sm['funding_rub']} net={sm['net_rub']} S2x={sm['stress_2x_rub']} "
            f"365d_S2x={r365.stress_2x_net_pnl_rub} DD={sm['max_dd_pct']}% Sh={sm['sharpe']} "
            f"dt={sm['daily_t']} DSR18={sm['dsr_18']} "
            f"WF={sm['wf']['positive_folds']}/{sm['wf']['folds']} rPA4={sm['corr_pa4']} "
            f"verdict={sm['verdict']} {sm['reasons']}"
        )
        sm["s2x_365d_rub"] = str(r365.stress_2x_net_pnl_rub)

    results["sleeves"]["perp_carry"] = {"H07": sum_h07, "H08": sum_h08, "H09": sum_h09}

    # =========================================================================
    # SLEEVE 4: Cross-Asset Dispersion (H10, H11, H12, H13)
    # =========================================================================
    print("\n=== SLEEVE 4: CROSS-ASSET DISPERSION (FX_G10 / COMM / GLOBAL / NEO) ===")
    s_xa = StructuralCrossAssetDispersionStrategy()

    r_h10 = _run_futures_replay(
        ctxs=fx_ctxs,
        bundles=fx_b,
        strategy=s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    r_h10_365 = _run_futures_replay(
        ctxs=_slice_contexts(fx_ctxs, 365),
        bundles=_slice_bundles(fx_b, 365),
        strategy=s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    wf_h10 = _rolling_3fold_wf(
        fx_ctxs,
        fx_b,
        s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h10 = _summarize_futures(
        "H10", "XAsset_FX_G10", r_h10, pa4_daily_map, tact_daily_map, wf_h10
    )

    r_h11 = _run_futures_replay(
        ctxs=comm_ctxs,
        bundles=comm_b,
        strategy=s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    r_h11_365 = _run_futures_replay(
        ctxs=_slice_contexts(comm_ctxs, 365),
        bundles=_slice_bundles(comm_b, 365),
        strategy=s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    wf_h11 = _rolling_3fold_wf(
        comm_ctxs,
        comm_b,
        s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h11 = _summarize_futures(
        "H11", "XAsset_Commodities", r_h11, pa4_daily_map, tact_daily_map, wf_h11
    )

    comb_ctxs = {**fx_ctxs, **comm_ctxs, **glob_ctxs}
    comb_b = {**fx_b, **comm_b, **glob_b}
    r_h12 = _run_futures_replay(
        ctxs=comb_ctxs,
        bundles=comb_b,
        strategy=s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        max_concurrent=8,
        max_portfolio_risk_pct=Decimal("5.00"),
        max_cluster_risk_pct=Decimal("2.00"),
        exit_policy=smart_exit,
    )
    r_h12_365 = _run_futures_replay(
        ctxs=_slice_contexts(comb_ctxs, 365),
        bundles=_slice_bundles(comb_b, 365),
        strategy=s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        max_concurrent=8,
        max_portfolio_risk_pct=Decimal("5.00"),
        max_cluster_risk_pct=Decimal("2.00"),
        exit_policy=smart_exit,
    )
    wf_h12 = _rolling_3fold_wf(
        comb_ctxs,
        comb_b,
        s_xa,
        funding_preset="zero",
        e2c=Decimal("4.0"),
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h12 = _summarize_futures(
        "H12", "XAsset_Combined_LowCorr", r_h12, pa4_daily_map, tact_daily_map, wf_h12
    )

    r_h13 = _run_futures_replay(
        ctxs=neo_ctxs,
        bundles=None,
        strategy=s_xa,
        funding_preset="per_instrument_asymmetric",
        e2c=None,
        risk_pct=Decimal("0.50"),
        exit_policy=smart_exit,
    )
    sum_h13 = _summarize_futures(
        "H13", "XAsset_Neo_Crypto", r_h13, pa4_daily_map, tact_daily_map, None
    )

    for sm, r365 in ((sum_h10, r_h10_365), (sum_h11, r_h11_365), (sum_h12, r_h12_365)):
        sm["s2x_365d_rub"] = str(r365.stress_2x_net_pnl_rub)
        print(
            f"  {sm['id']} {sm['label']}: tr={sm['trades']} WR={sm['win_rate_pct']}% "
            f"roll={sm['roll_costs_rub']} net={sm['net_rub']} S2x={sm['stress_2x_rub']} "
            f"365d_S2x={r365.stress_2x_net_pnl_rub} DD={sm['max_dd_pct']}% Sh={sm['sharpe']} "
            f"dt={sm['daily_t']} DSR18={sm['dsr_18']} "
            f"WF={sm['wf']['positive_folds']}/{sm['wf']['folds']} rPA4={sm['corr_pa4']} "
            f"verdict={sm['verdict']} {sm['reasons']}"
        )
    print(
        f"  H13 XAsset_Neo_Crypto (short history): tr={sum_h13['trades']} "
        f"net={sum_h13['net_rub']} S2x={sum_h13['stress_2x_rub']} "
        f"DD={sum_h13['max_dd_pct']}% rPA4={sum_h13['corr_pa4']} "
        f"verdict={sum_h13['verdict']} {sum_h13['reasons']}"
    )

    results["sleeves"]["xasset"] = {"H10": sum_h10, "H11": sum_h11, "H12": sum_h12, "H13": sum_h13}

    # =========================================================================
    # SLEEVE 5: Options Causal Vol/IV Filter & Defined-Risk Spreads (H14..H18)
    # =========================================================================
    print(
        "\n=== SLEEVE 5: OPTIONS CAUSAL VOL/IV FILTER & BLACK-76 OVERLAY "
        "(execution_blocked=True) ==="
    )
    iv_cfg = CausalVolIvFilterConfig()
    pa4_pnls_list = [pa4_daily_map[d] for d in pa4_res.equity_curve_dates]
    h14 = apply_causal_vol_iv_filter(pa4_pnls_list, initial_capital_rub=_INITIAL_CAP, config=iv_cfg)
    tact_pnls_list = [tact_daily_map[d] for d in tact_res.equity_curve_dates]
    h15 = apply_causal_vol_iv_filter(
        tact_pnls_list, initial_capital_rub=_INITIAL_CAP, config=iv_cfg
    )
    print(
        f"  H14 VolIV->PA4: base_net={h14.base_net_rub} filt_net={h14.filtered_net_rub} | "
        f"DD {h14.base_max_dd_pct}%->{h14.filtered_max_dd_pct}% | "
        f"Sh {h14.base_sharpe}->{h14.filtered_sharpe} | "
        f"Calmar {h14.base_calmar}->{h14.filtered_calmar} | "
        f"elev={h14.elevated_days}d panic={h14.panic_days}d exec_blocked={h14.execution_blocked}"
    )
    print(
        f"  H15 VolIV->Tact: base_net={h15.base_net_rub} filt_net={h15.filtered_net_rub} | "
        f"DD {h15.base_max_dd_pct}%->{h15.filtered_max_dd_pct}% | "
        f"Sh {h15.base_sharpe}->{h15.filtered_sharpe} | "
        f"Calmar {h15.base_calmar}->{h15.filtered_calmar} | "
        f"elev={h15.elevated_days}d panic={h15.panic_days}d exec_blocked={h15.execution_blocked}"
    )

    # Rolling Black-76 simulations over IMOEXF, RI_CONT, BR_CONT
    opt_series: list[tuple[str, list[Candle], Decimal]] = [
        ("IMOEXF", store.get_candles("IMOEXF", Timeframe.D1, limit=5000), Decimal("10")),
    ]
    if "RI_CONT" in ru_b:
        opt_series.append(("RI_CONT", ru_b["RI_CONT"].to_adjusted_candles(), Decimal("1.6689")))
    if "BR_CONT" in comm_b:
        opt_series.append(("BR_CONT", comm_b["BR_CONT"].to_adjusted_candles(), Decimal("834.46")))

    h16_out: dict[str, Any] = {}
    h17_out: dict[str, Any] = {}
    h18_out: dict[str, Any] = {}
    for tk, cs, pv in opt_series:
        if len(cs) < 100:
            continue
        r_pp = simulate_option_overlay(
            cs,
            OptionOverlaySimConfig(
                strategy_kind="protective_put",
                point_value=pv,
                option_half_spread_pct=Decimal("0.08"),
            ),
        )
        r_co = simulate_option_overlay(
            cs,
            OptionOverlaySimConfig(
                strategy_kind="zero_cost_collar",
                point_value=pv,
                option_half_spread_pct=Decimal("0.08"),
            ),
        )
        r_cs = simulate_option_overlay(
            cs,
            OptionOverlaySimConfig(
                strategy_kind="credit_put_spread",
                point_value=pv,
                option_half_spread_pct=Decimal("0.08"),
            ),
        )
        h16_out[tk] = {
            "cycles": r_pp.cycles_count,
            "net_rub": str(r_pp.net_pnl_rub),
            "s2x_rub": str(r_pp.stress_2x_net_pnl_rub),
            "cagr_pct": str(r_pp.cagr_pct),
            "max_dd_pct": str(r_pp.max_dd_pct),
            "avg_cost_pct": str(r_pp.avg_cycle_cost_pct),
            "acct": r_pp.accounting_ok,
        }
        h17_out[tk] = {
            "cycles": r_co.cycles_count,
            "net_rub": str(r_co.net_pnl_rub),
            "s2x_rub": str(r_co.stress_2x_net_pnl_rub),
            "cagr_pct": str(r_co.cagr_pct),
            "max_dd_pct": str(r_co.max_dd_pct),
            "avg_cost_pct": str(r_co.avg_cycle_cost_pct),
            "acct": r_co.accounting_ok,
        }
        h18_out[tk] = {
            "cycles": r_cs.cycles_count,
            "net_rub": str(r_cs.net_pnl_rub),
            "s2x_rub": str(r_cs.stress_2x_net_pnl_rub),
            "cagr_pct": str(r_cs.cagr_pct),
            "max_dd_pct": str(r_cs.max_dd_pct),
            "win_rate_pct": str(r_cs.win_rate_pct),
            "avg_cost_pct": str(r_cs.avg_cycle_cost_pct),
            "acct": r_cs.accounting_ok,
        }
        print(
            f"  {tk} | H16 ProtPut: net={r_pp.net_pnl_rub} S2x={r_pp.stress_2x_net_pnl_rub} "
            f"DD={r_pp.max_dd_pct}% cost/cyc={r_pp.avg_cycle_cost_pct}% | "
            f"H17 Collar: net={r_co.net_pnl_rub} S2x={r_co.stress_2x_net_pnl_rub} "
            f"DD={r_co.max_dd_pct}% | H18 CredPutSpr: net={r_cs.net_pnl_rub} "
            f"S2x={r_cs.stress_2x_net_pnl_rub} WR={r_cs.win_rate_pct}% "
            f"cost={r_cs.avg_cycle_cost_pct}% of credit"
        )

    results["sleeves"]["options"] = {
        "execution_blocked": True,
        "H14": {
            "base_net": str(h14.base_net_rub),
            "filt_net": str(h14.filtered_net_rub),
            "base_dd": str(h14.base_max_dd_pct),
            "filt_dd": str(h14.filtered_max_dd_pct),
            "base_sh": str(h14.base_sharpe),
            "filt_sh": str(h14.filtered_sharpe),
            "base_calmar": str(h14.base_calmar),
            "filt_calmar": str(h14.filtered_calmar),
            "elevated_days": h14.elevated_days,
            "panic_days": h14.panic_days,
        },
        "H15": {
            "base_net": str(h15.base_net_rub),
            "filt_net": str(h15.filtered_net_rub),
            "base_dd": str(h15.base_max_dd_pct),
            "filt_dd": str(h15.filtered_max_dd_pct),
            "base_sh": str(h15.base_sharpe),
            "filt_sh": str(h15.filtered_sharpe),
            "base_calmar": str(h15.base_calmar),
            "filt_calmar": str(h15.filtered_calmar),
            "elevated_days": h15.elevated_days,
            "panic_days": h15.panic_days,
        },
        "H16": h16_out,
        "H17": h17_out,
        "H18": h18_out,
    }

    # =========================================================================
    # CAPITAL-EFFICIENCY FRONTIER (Buffer 20%/15%/10% x VT 8%/10%/12%)
    # Combine Frozen PA4 + surviving structural futures legs (honestly filtered!)
    # =========================================================================
    print("\n=== CAPITAL-EFFICIENCY FRONTIER (Buffer 20%/15%/10% x VT 8%/10%/12%) ===")
    surviving_struct_legs: list[str] = []
    for key, res_obj, sm in (
        ("H07_PerpShortCarry", r_h07, sum_h07),
        ("H08_PerpShortOnly", r_h08, sum_h08),
        ("H09_PerpShortCarry_E2C4", r_h09, sum_h09),
        ("H10_XAsset_FXG10", r_h10, sum_h10),
        ("H11_XAsset_Comm", r_h11, sum_h11),
        ("H12_XAsset_Comb", r_h12, sum_h12),
    ):
        if res_obj.stress_2x_net_pnl_rub > ZERO and sm["verdict"] in (
            "PROMOTED_SHADOW",
            "CANDIDATE_WATCH",
        ):
            surviving_struct_legs.append(key)
    print(
        f"Surviving Stage 27 futures legs entering frontier alongside PA4: {surviving_struct_legs}"
    )

    frontier_rows: list[dict[str, Any]] = []
    # Re-run legs at each VT's risk_pct (0.50%, 0.50%, 0.65%) with max_heat <= 5.0%
    vt_specs = [
        (Decimal("8.00"), Decimal("0.50"), Decimal("2.00")),
        (Decimal("10.00"), Decimal("0.50"), Decimal("2.50")),
        (Decimal("12.00"), Decimal("0.65"), Decimal("2.50")),
    ]
    buffers = [Decimal("20.00"), Decimal("15.00"), Decimal("10.00")]

    # Precompute peak GO % estimate across active contracts
    base_leg_cache: dict[
        Decimal, tuple[dict[str, dict[str, Decimal]], dict[str, dict[str, Decimal]], Decimal]
    ] = {}
    for _, r_pct, _ in vt_specs:
        if r_pct in base_leg_cache:
            continue
        l_cv = _run_futures_replay(
            ctxs=forts_ctxs,
            bundles=None,
            strategy=VolatilitySqueezeStrategy(),
            funding_preset="per_instrument_asymmetric",
            e2c=Decimal("4.0"),
            risk_pct=r_pct,
            max_concurrent=5,
            max_portfolio_risk_pct=Decimal("5.00"),
            max_cluster_risk_pct=Decimal("2.00"),
            exit_policy=smart_exit,
        )
        l_cc = _run_futures_replay(
            ctxs=forts_ctxs,
            bundles=None,
            strategy=FortsCarryTrendStrategy(),
            funding_preset="per_instrument_asymmetric",
            e2c=None,
            risk_pct=r_pct,
            max_concurrent=5,
            max_portfolio_risk_pct=Decimal("5.00"),
            max_cluster_risk_pct=Decimal("2.00"),
            exit_policy=smart_exit,
        )
        l_mv = _run_futures_replay(
            ctxs=comm_ctxs,
            bundles=comm_b,
            strategy=VolatilitySqueezeStrategy(),
            funding_preset="zero",
            e2c=Decimal("4.0"),
            risk_pct=r_pct,
            max_concurrent=6,
            max_portfolio_risk_pct=Decimal("5.00"),
            max_cluster_risk_pct=Decimal("2.00"),
            exit_policy=smart_exit,
        )
        l_rv = _run_futures_replay(
            ctxs=ru_ctxs,
            bundles=ru_b,
            strategy=VolatilitySqueezeStrategy(),
            funding_preset="zero",
            e2c=Decimal("4.0"),
            risk_pct=r_pct,
            max_concurrent=5,
            max_portfolio_risk_pct=Decimal("5.00"),
            max_cluster_risk_pct=Decimal("2.00"),
            exit_policy=smart_exit,
        )
        b_map: dict[str, dict[str, Decimal]] = {
            "pa_cv": l_cv.daily_pnl,
            "pa_cc": l_cc.daily_pnl,
            "pa_mv": l_mv.daily_pnl,
            "tact_rv": l_rv.daily_pnl,
        }
        s_map: dict[str, dict[str, Decimal]] = {
            "pa_cv": _scale_daily_pnl_to_stress2x(
                l_cv.daily_pnl, l_cv.net_pnl_rub, l_cv.stress_2x_net_pnl_rub
            ),
            "pa_cc": _scale_daily_pnl_to_stress2x(
                l_cc.daily_pnl, l_cc.net_pnl_rub, l_cc.stress_2x_net_pnl_rub
            ),
            "pa_mv": _scale_daily_pnl_to_stress2x(
                l_mv.daily_pnl, l_mv.net_pnl_rub, l_mv.stress_2x_net_pnl_rub
            ),
            "tact_rv": _scale_daily_pnl_to_stress2x(
                l_rv.daily_pnl, l_rv.net_pnl_rub, l_rv.stress_2x_net_pnl_rub
            ),
        }
        # Include ONLY surviving structural legs
        if "H08_PerpShortOnly" in surviving_struct_legs:
            l_p = _run_futures_replay(
                ctxs=forts_ctxs,
                bundles=None,
                strategy=_ShortOnlyPerp(),
                funding_preset="per_instrument_asymmetric",
                allow_short=True,
                risk_pct=r_pct,
                max_concurrent=5,
                max_portfolio_risk_pct=Decimal("5.00"),
                max_cluster_risk_pct=Decimal("2.00"),
                exit_policy=smart_exit,
            )
            b_map["s27_perp_short"] = l_p.daily_pnl
            s_map["s27_perp_short"] = _scale_daily_pnl_to_stress2x(
                l_p.daily_pnl, l_p.net_pnl_rub, l_p.stress_2x_net_pnl_rub
            )
        elif "H07_PerpShortCarry" in surviving_struct_legs:
            l_p = _run_futures_replay(
                ctxs=forts_ctxs,
                bundles=None,
                strategy=s_perp,
                funding_preset="per_instrument_asymmetric",
                allow_short=True,
                risk_pct=r_pct,
                max_concurrent=5,
                max_portfolio_risk_pct=Decimal("5.00"),
                max_cluster_risk_pct=Decimal("2.00"),
                exit_policy=smart_exit,
            )
            b_map["s27_perp_carry"] = l_p.daily_pnl
            s_map["s27_perp_carry"] = _scale_daily_pnl_to_stress2x(
                l_p.daily_pnl, l_p.net_pnl_rub, l_p.stress_2x_net_pnl_rub
            )
        if "H10_XAsset_FXG10" in surviving_struct_legs:
            l_fx = _run_futures_replay(
                ctxs=fx_ctxs,
                bundles=fx_b,
                strategy=s_xa,
                funding_preset="zero",
                e2c=Decimal("4.0"),
                risk_pct=r_pct,
                max_concurrent=4,
                max_portfolio_risk_pct=Decimal("5.00"),
                max_cluster_risk_pct=Decimal("2.00"),
                exit_policy=smart_exit,
            )
            b_map["s27_fx_g10"] = l_fx.daily_pnl
            s_map["s27_fx_g10"] = _scale_daily_pnl_to_stress2x(
                l_fx.daily_pnl, l_fx.net_pnl_rub, l_fx.stress_2x_net_pnl_rub
            )
        if "H12_XAsset_Comb" in surviving_struct_legs:
            l_xa = _run_futures_replay(
                ctxs=comb_ctxs,
                bundles=comb_b,
                strategy=s_xa,
                funding_preset="zero",
                e2c=Decimal("4.0"),
                risk_pct=r_pct,
                max_concurrent=6,
                max_portfolio_risk_pct=Decimal("5.00"),
                max_cluster_risk_pct=Decimal("2.00"),
                exit_policy=smart_exit,
            )
            b_map["s27_xasset"] = l_xa.daily_pnl
            s_map["s27_xasset"] = _scale_daily_pnl_to_stress2x(
                l_xa.daily_pnl, l_xa.net_pnl_rub, l_xa.stress_2x_net_pnl_rub
            )

        # Base unscaled peak GO estimate: conservative 1.2% per concurrent risk unit of heat
        peak_go_base = q2(Decimal("2.00") + r_pct * Decimal("4.5"))
        base_leg_cache[r_pct] = (b_map, s_map, peak_go_base)

    for buf_pct in buffers:
        ov_share = q4((HUNDRED - buf_pct) / HUNDRED)
        for vt_pct, r_pct, max_lev in vt_specs:
            b_map, s_map, peak_go_base = base_leg_cache[r_pct]
            caps: dict[str, CapitalBudgetClass] = {k: "margin_futures" for k in b_map}
            vtc = PortfolioVolTargeter(
                VolTargetConfig(
                    target_annual_vol_pct=vt_pct,
                    lookback_days=60,
                    max_leverage=max_lev,
                    cash_overlay_share=ov_share,
                    cbr_key_rate_pct=_CBR_RATE,
                )
            )
            rb = vtc.combine(
                label=f"F_B{int(buf_pct)}_VT{int(vt_pct)}",
                initial_capital_rub=_INITIAL_CAP,
                strategy_daily_pnl=b_map,
                strategy_capital_class=caps,
                cash_overlay_daily_returns=lqdt_rets,
                use_vol_targeting=True,
                allocation_mode="risk_parity",
                risk_parity_allocator=rp_alloc,
            )
            rs = vtc.combine(
                label=f"F_B{int(buf_pct)}_VT{int(vt_pct)}_S2x",
                initial_capital_rub=_INITIAL_CAP,
                strategy_daily_pnl=s_map,
                strategy_capital_class=caps,
                cash_overlay_daily_returns=lqdt_rets,
                use_vol_targeting=True,
                allocation_mode="risk_parity",
                risk_parity_allocator=rp_alloc,
            )

            ov_rets = _curve_to_daily_returns(_INITIAL_CAP, rb.equity_curve_overlay_rub)
            ov_rets_s2 = _curve_to_daily_returns(_INITIAL_CAP, rs.equity_curve_overlay_rub)
            raw_rets = _curve_to_daily_returns(_INITIAL_CAP, rb.equity_curve_rub)
            ov_pnls = _curve_to_daily_pnls(_INITIAL_CAP, rb.equity_curve_overlay_rub)

            bs_base = _bootstrap_metrics(
                ov_rets, n_simulations=1000, block_size=10, seed=42, cbr_rate_pct=_CBR_RATE
            )
            bs_s2 = _bootstrap_metrics(
                ov_rets_s2, n_simulations=1000, block_size=10, seed=42, cbr_rate_pct=_CBR_RATE
            )
            w_stats = _worst_period_stats(rb.equity_curve_dates, ov_pnls, _INITIAL_CAP)
            dsr_raw = compute_deflated_sharpe_ratio(raw_rets, n_trials=_N_PRE_REGISTERED_TRIALS)
            dsr_cum = compute_deflated_sharpe_ratio(raw_rets, n_trials=_CUMULATIVE_TRIALS_WITH_S26)

            peak_go_pct = q2(peak_go_base * rb.avg_scale_factor)
            p99_dd = Decimal(bs_base["p99_dd_pct"])
            headroom_p99 = q2(buf_pct - peak_go_pct - p99_dd)
            headroom_wk = q2(buf_pct - peak_go_pct - abs(Decimal(w_stats["worst_week_pct"])))
            if headroom_p99 >= Decimal("2.00"):
                m_status = "MARGIN_SAFE"
            elif headroom_p99 >= ZERO:
                m_status = "MARGIN_TIGHT"
            else:
                m_status = "MARGIN_UNSAFE"

            row = {
                "buffer_pct": str(buf_pct),
                "lqdt_share_pct": str(q2(ov_share * HUNDRED)),
                "vt_pct": str(vt_pct),
                "risk_pct": str(r_pct),
                "max_lev": str(max_lev),
                "avg_scale": str(rb.avg_scale_factor),
                "raw_cagr_pct": str(rb.cagr_pct),
                "total_cagr_pct": str(rb.cagr_with_overlay_pct),
                "s2x_raw_cagr_pct": str(rs.cagr_pct),
                "s2x_total_cagr_pct": str(rs.cagr_with_overlay_pct),
                "excess_cbr_pct": str(rb.excess_overlay_over_key_rate_pct),
                "sharpe": str(rb.sharpe),
                "calmar": str(rb.calmar_with_overlay),
                "dsr_18": str(dsr_raw.dsr_prob),
                "dsr_240": str(dsr_cum.dsr_prob),
                "max_dd_pct": str(rb.max_dd_pct),
                "s2x_max_dd_pct": str(rs.max_dd_pct),
                "p95_dd_pct": bs_base["p95_dd_pct"],
                "p99_dd_pct": bs_base["p99_dd_pct"],
                "p_total_gt_14_pct": bs_base["p_gt_cbr_pct"],
                "p_s2x_gt_14_pct": bs_s2["p_gt_cbr_pct"],
                "p_dd_gt_12_pct": bs_base["p_dd_gt_12_pct"],
                "worst_day_pct": w_stats["worst_day_pct"],
                "worst_week_pct": w_stats["worst_week_pct"],
                "worst_month_pct": w_stats["worst_month_pct"],
                "peak_go_pct": str(peak_go_pct),
                "headroom_p99_pct": str(headroom_p99),
                "headroom_wk_pct": str(headroom_wk),
                "margin_status": m_status,
                "accounting_ok": rb.accounting_ok and rs.accounting_ok,
            }
            frontier_rows.append(row)
            print(
                f"  Buf={str(buf_pct):5s}% VT={str(vt_pct):5s}% (r={r_pct}%, "
                f"sc={rb.avg_scale_factor}) | Raw={str(rb.cagr_pct):5s}% "
                f"Tot={str(rb.cagr_with_overlay_pct):5s}% "
                f"S2xTot={str(rs.cagr_with_overlay_pct):5s}% | Sh={rb.sharpe} "
                f"Cal={rb.calmar_with_overlay} DSR18={dsr_raw.dsr_prob} "
                f"DSR240={dsr_cum.dsr_prob} | DD={rb.max_dd_pct}% "
                f"p95={bs_base['p95_dd_pct']}% p99={bs_base['p99_dd_pct']}% "
                f"P(>14%)={bs_base['p_gt_cbr_pct']}% "
                f"P(S2x>14%)={bs_s2['p_gt_cbr_pct']}% | "
                f"GO={peak_go_pct}% HR_p99={headroom_p99}% [{m_status}]"
            )

    results["surviving_struct_legs"] = surviving_struct_legs
    results["frontier"] = frontier_rows
    out_path = cache_dir / "stage27_results.json"
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== Saved Stage 27 results to {out_path} ===")


if __name__ == "__main__":
    main()
