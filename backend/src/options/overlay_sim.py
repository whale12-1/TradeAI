"""Stage 27 strictly read-only Options Causal Vol/IV Filter & Defined-Risk Overlay Simulator.

Enforces ``execution_blocked=True`` on every public result model (zero order submission).
All monetary quantities, premiums, slippage, fees, P&L, drawdowns, and scale factors are
strictly Python :class:`decimal.Decimal` (delegating Black-76 pricing to
:func:`src.options.pricing.price_option`).
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Literal

from pydantic import Field

from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, q2, q4
from src.options.pricing import days_to_years, price_option

OverlayStrategyKind = Literal[
    "protective_put",
    "zero_cost_collar",
    "credit_put_spread",
    "credit_call_spread",
]

_ONE = Decimal("1")
_TWO = Decimal("2")
_SQRT_252 = Decimal("252").sqrt()
_DAYS_365 = Decimal("365")
_MATH_PREC = 34


def _sample_std(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(values, ZERO) / Decimal(n)
        var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
        return var.sqrt() if var > ZERO else ZERO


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


def _cagr_pct(initial: Decimal, final: Decimal, trading_days: int) -> Decimal:
    if initial <= ZERO or final <= ZERO or trading_days <= 0:
        return Decimal("-100.00") if final <= ZERO else ZERO
    years = max(Decimal("0.01"), q4(Decimal(trading_days) / Decimal("252")))
    ratio = float(final / initial)
    exp = float(_ONE / years)
    if ratio <= 0.0:
        return Decimal("-100.00")
    return q2((Decimal(str(ratio**exp)) - _ONE) * HUNDRED)


def _sharpe(daily_rets: Sequence[Decimal]) -> Decimal | None:
    if len(daily_rets) < 5:
        return None
    std = _sample_std(daily_rets)
    if std <= ZERO:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(daily_rets, ZERO) / Decimal(len(daily_rets))
        return q2(mean / std * _SQRT_252)


class CausalVolIvFilterConfig(DecimalModel):
    """Parameters for strictly causal volatility / IV regime exposure scaling."""

    rv_short_window: int = Field(default=10, ge=3, le=60)
    rv_long_window: int = Field(default=60, ge=15, le=252)
    pct_lookback: int = Field(default=120, ge=20, le=504)
    spike_ratio: Decimal = Decimal("1.45")
    elevated_pct: Decimal = Decimal("80.00")
    panic_pct: Decimal = Decimal("95.00")
    elevated_scale: Decimal = Decimal("0.50")
    panic_scale: Decimal = Decimal("0.00")


class CausalVolIvFilterResult(DecimalModel):
    """Result of applying the causal Vol/IV regime scaler to a daily P&L series."""

    execution_blocked: Literal[True] = True
    filtered_daily_pnl: list[Decimal] = Field(default_factory=list)
    scales: list[Decimal] = Field(default_factory=list)
    elevated_days: int = 0
    panic_days: int = 0
    avg_scale: Decimal = _ONE
    base_net_rub: Decimal = ZERO
    filtered_net_rub: Decimal = ZERO
    base_max_dd_pct: Decimal = ZERO
    filtered_max_dd_pct: Decimal = ZERO
    base_sharpe: Decimal | None = None
    filtered_sharpe: Decimal | None = None
    base_calmar: Decimal | None = None
    filtered_calmar: Decimal | None = None


def apply_causal_vol_iv_filter(
    daily_pnls: Sequence[Decimal],
    *,
    initial_capital_rub: Decimal = Decimal("1000000.00"),
    iv_series_pct: Sequence[Decimal | None] | None = None,
    config: CausalVolIvFilterConfig | None = None,
) -> CausalVolIvFilterResult:
    """Apply strictly causal volatility/IV scaling to daily P&L (prefix-invariant).

    On day ``t``, the scale applied to ``daily_pnls[t]`` depends **strictly** on
    ``daily_pnls[:t]`` and ``iv_series_pct[:t]`` — zero look-ahead.
    """
    cfg = config or CausalVolIvFilterConfig()
    n = len(daily_pnls)
    if n == 0 or initial_capital_rub <= ZERO:
        return CausalVolIvFilterResult(execution_blocked=True)

    hist_rets: list[Decimal] = []
    hist_rv_short: list[Decimal] = []
    hist_ivs: list[Decimal] = []

    filtered_pnls: list[Decimal] = []
    scales: list[Decimal] = []
    elevated_days = 0
    panic_days = 0

    base_eq = q2(initial_capital_rub)
    filt_eq = q2(initial_capital_rub)
    base_curve: list[Decimal] = []
    filt_curve: list[Decimal] = []
    base_rets: list[Decimal] = []
    filt_rets: list[Decimal] = []

    for t in range(n):
        scale = _ONE
        if len(hist_rets) >= cfg.rv_short_window:
            rv_s = _sample_std(hist_rets[-cfg.rv_short_window :])
            rv_l = (
                _sample_std(hist_rets[-cfg.rv_long_window :])
                if len(hist_rets) >= min(20, cfg.rv_long_window)
                else rv_s
            )
            ratio = (rv_s / rv_l) if rv_l > ZERO else _ONE

            pct_rv: Decimal | None = None
            if len(hist_rv_short) >= 20:
                window_rv = hist_rv_short[-cfg.pct_lookback :]
                le_cnt = sum(1 for x in window_rv if x <= rv_s)
                pct_rv = q2(Decimal(le_cnt) / Decimal(len(window_rv)) * HUNDRED)

            pct_iv: Decimal | None = None
            if len(hist_ivs) >= 10:
                cur_prev_iv = hist_ivs[-1]
                win_iv = hist_ivs[-cfg.pct_lookback :]
                le_iv = sum(1 for x in win_iv if x <= cur_prev_iv)
                pct_iv = q2(Decimal(le_iv) / Decimal(len(win_iv)) * HUNDRED)

            eff_pct = (
                max(p for p in (pct_rv, pct_iv) if p is not None)
                if (pct_rv is not None or pct_iv is not None)
                else None
            )

            if eff_pct is not None and eff_pct >= cfg.panic_pct:
                scale = cfg.panic_scale
                panic_days += 1
            elif ratio >= cfg.spike_ratio or (eff_pct is not None and eff_pct >= cfg.elevated_pct):
                scale = cfg.elevated_scale
                elevated_days += 1

            hist_rv_short.append(rv_s)

        raw_pnl = q2(daily_pnls[t])
        filt_pnl = q2(raw_pnl * scale)
        scales.append(q4(scale))
        filtered_pnls.append(filt_pnl)

        prev_b = base_eq
        prev_f = filt_eq
        base_eq = q2(base_eq + raw_pnl)
        filt_eq = q2(filt_eq + filt_pnl)
        base_curve.append(base_eq)
        filt_curve.append(filt_eq)
        base_rets.append((raw_pnl / prev_b) if prev_b > ZERO else ZERO)
        filt_rets.append((filt_pnl / prev_f) if prev_f > ZERO else ZERO)

        # Update causal history strictly AFTER computing day-t decision.
        hist_rets.append((raw_pnl / initial_capital_rub) if initial_capital_rub > ZERO else ZERO)
        if iv_series_pct is not None and t < len(iv_series_pct):
            iv_val = iv_series_pct[t]
            if iv_val is not None and iv_val > ZERO:
                hist_ivs.append(iv_val)

    base_net = q2(sum((q2(x) for x in daily_pnls), ZERO))
    filt_net = q2(sum(filtered_pnls, ZERO))
    base_dd = _max_dd_pct(base_curve)
    filt_dd = _max_dd_pct(filt_curve)
    base_cagr = _cagr_pct(initial_capital_rub, base_eq, n)
    filt_cagr = _cagr_pct(initial_capital_rub, filt_eq, n)
    avg_scale = q4(sum(scales, ZERO) / Decimal(len(scales))) if scales else _ONE

    return CausalVolIvFilterResult(
        execution_blocked=True,
        filtered_daily_pnl=filtered_pnls,
        scales=scales,
        elevated_days=elevated_days,
        panic_days=panic_days,
        avg_scale=avg_scale,
        base_net_rub=base_net,
        filtered_net_rub=filt_net,
        base_max_dd_pct=base_dd,
        filtered_max_dd_pct=filt_dd,
        base_sharpe=_sharpe(base_rets),
        filtered_sharpe=_sharpe(filt_rets),
        base_calmar=q2(base_cagr / base_dd) if base_dd > ZERO else None,
        filtered_calmar=q2(filt_cagr / filt_dd) if filt_dd > ZERO else None,
    )


class OptionOverlaySimConfig(DecimalModel):
    """Configuration for read-only rolling Black-76 defined-risk option simulation."""

    strategy_kind: OverlayStrategyKind
    initial_capital_rub: Decimal = Decimal("1000000.00")
    point_value: Decimal = Decimal("1")
    dte_trading_days: int = Field(default=21, ge=5, le=63)
    otm_put_pct: Decimal = Decimal("0.05")
    otm_call_pct: Decimal = Decimal("0.05")
    spread_width_pct: Decimal = Decimal("0.05")
    iv_to_rv_markup: Decimal = Decimal("1.15")
    risk_free_rate: Decimal = Decimal("0.14")
    option_half_spread_pct: Decimal = Decimal("0.08")
    fixed_fee_per_leg_rub: Decimal = Decimal("4.00")
    risk_budget_pct: Decimal = Decimal("0.02")
    friction_mult: Decimal = Decimal("1.0")
    rv_lookback: int = Field(default=20, ge=5, le=60)


class OptionOverlaySimResult(DecimalModel):
    """Result of rolling defined-risk option overlay simulation (read-only)."""

    execution_blocked: Literal[True] = True
    strategy_kind: OverlayStrategyKind
    ticker: str
    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    gross_pnl_rub: Decimal
    fees_rub: Decimal
    slippage_rub: Decimal
    net_pnl_rub: Decimal
    stress_2x_net_pnl_rub: Decimal
    cagr_pct: Decimal
    max_dd_pct: Decimal
    cycles_count: int
    wins_count: int
    win_rate_pct: Decimal | None = None
    avg_cycle_cost_pct: Decimal | None = None
    daily_pnl: dict[str, Decimal] = Field(default_factory=dict)
    accounting_ok: bool = True


def _black76_premium(
    forward: Decimal,
    strike: Decimal,
    dte_cal_days: int,
    sigma: Decimal,
    option_type: Literal["CALL", "PUT"],
    r: Decimal,
) -> Decimal:
    res = price_option(
        underlying_price=forward,
        strike=strike,
        time_to_expiry_years=days_to_years(max(0, dte_cal_days)),
        volatility=max(Decimal("0.05"), sigma),
        option_type=option_type,
        risk_free_rate=r,
        model="BLACK_76",
    )
    return res.theoretical_price


def _intrinsic(price: Decimal, strike: Decimal, option_type: Literal["CALL", "PUT"]) -> Decimal:
    if option_type == "CALL":
        return max(ZERO, price - strike)
    return max(ZERO, strike - price)


def simulate_option_overlay(
    candles: Sequence[Candle],
    config: OptionOverlaySimConfig,
) -> OptionOverlaySimResult:
    """Simulate rolling defined-risk Black-76 option overlay over daily futures candles.

    For ``protective_put`` and ``zero_cost_collar``, the simulator includes a 1× notional
    underlying futures exposure (long hedge overlay) so the report compares hedged vs
    unhedged risk cleanly. For ``credit_put_spread`` and ``credit_call_spread``, it runs
    standalone defined-risk option spreads sized strictly to ``risk_budget_pct``.

    Every monetary figure is pure ``Decimal`` with exact accounting identity:
    ``final_equity_rub == initial_capital_rub + net_pnl_rub`` and
    ``net_pnl_rub == gross_pnl_rub - fees_rub - slippage_rub``.
    """
    ordered = sorted(candles, key=lambda c: c.ts)
    ticker = ordered[0].ticker if ordered else "UNKNOWN"
    init_cap = q2(config.initial_capital_rub)
    if len(ordered) < config.rv_lookback + config.dte_trading_days + 2 or init_cap <= ZERO:
        return OptionOverlaySimResult(
            execution_blocked=True,
            strategy_kind=config.strategy_kind,
            ticker=ticker,
            initial_capital_rub=init_cap,
            final_equity_rub=init_cap,
            gross_pnl_rub=ZERO,
            fees_rub=ZERO,
            slippage_rub=ZERO,
            net_pnl_rub=ZERO,
            stress_2x_net_pnl_rub=ZERO,
            cagr_pct=ZERO,
            max_dd_pct=ZERO,
            cycles_count=0,
            wins_count=0,
            accounting_ok=True,
        )

    # Precompute causal close-to-close returns strictly for realized-vol estimation.
    rets: list[Decimal] = [ZERO]
    for i in range(1, len(ordered)):
        prev_c = ordered[i - 1].close
        cur_c = ordered[i].close
        rets.append((cur_c - prev_c) / prev_c if prev_c > ZERO else ZERO)

    dte_bars = config.dte_trading_days
    dte_cal = max(7, int(dte_bars * 365 // 252))
    half_spread = config.option_half_spread_pct * config.friction_mult
    fee_per_leg = config.fixed_fee_per_leg_rub * config.friction_mult

    gross_total = ZERO
    fees_total = ZERO
    slip_total = ZERO
    cycles = 0
    wins = 0
    cost_pcts: list[Decimal] = []

    equity = init_cap
    curve: list[Decimal] = []
    daily_pnl: dict[str, Decimal] = {}

    idx = config.rv_lookback
    while idx + dte_bars < len(ordered):
        entry_bar = ordered[idx]
        exit_bar = ordered[idx + dte_bars]
        f0 = entry_bar.close
        f1 = exit_bar.close
        if f0 <= ZERO or f1 <= ZERO:
            idx += dte_bars
            continue

        # Causal trailing RV strictly from bars <= idx.
        rv_window = rets[max(1, idx - config.rv_lookback + 1) : idx + 1]
        daily_rv = _sample_std(rv_window)
        ann_rv = daily_rv * _SQRT_252
        sigma = max(Decimal("0.10"), min(Decimal("2.50"), ann_rv * config.iv_to_rv_markup))

        unit_notional = f0 * config.point_value
        if unit_notional <= ZERO:
            idx += dte_bars
            continue

        k_put_long: Decimal
        k_put_short: Decimal
        k_call_short: Decimal
        k_call_long: Decimal
        qty: int
        legs_count: int
        cycle_gross: Decimal
        cycle_slip: Decimal

        if config.strategy_kind == "protective_put":
            # 1x underlying exposure bounded by initial capital, hedged with OTM put.
            qty = max(1, int((init_cap / unit_notional).to_integral_value(rounding=ROUND_FLOOR)))
            mult = Decimal(qty) * config.point_value
            k_put_long = q4(f0 * (_ONE - config.otm_put_pct))
            prem = _black76_premium(f0, k_put_long, dte_cal, sigma, "PUT", config.risk_free_rate)
            payoff = _intrinsic(f1, k_put_long, "PUT")
            u_pnl = (f1 - f0) * mult
            opt_pnl = (payoff - prem) * mult
            cycle_gross = q2(u_pnl + opt_pnl)
            # Entry half-spread on bought put + conservative expiry/roll spread.
            cycle_slip = q2(prem * half_spread * mult)
            legs_count = 2  # underlying + put
            cost_pcts.append(q2((prem * half_spread) / f0 * HUNDRED))

        elif config.strategy_kind == "zero_cost_collar":
            # Long underlying + long OTM put + short OTM call (financed collar).
            qty = max(1, int((init_cap / unit_notional).to_integral_value(rounding=ROUND_FLOOR)))
            mult = Decimal(qty) * config.point_value
            k_put_long = q4(f0 * (_ONE - config.otm_put_pct))
            k_call_short = q4(f0 * (_ONE + config.otm_call_pct))
            p_put = _black76_premium(f0, k_put_long, dte_cal, sigma, "PUT", config.risk_free_rate)
            p_call = _black76_premium(
                f0, k_call_short, dte_cal, sigma, "CALL", config.risk_free_rate
            )
            pay_put = _intrinsic(f1, k_put_long, "PUT")
            pay_call = _intrinsic(f1, k_call_short, "CALL")
            u_pnl = (f1 - f0) * mult
            opt_pnl = ((pay_put - p_put) + (p_call - pay_call)) * mult
            cycle_gross = q2(u_pnl + opt_pnl)
            cycle_slip = q2((p_put + p_call) * half_spread * mult)
            legs_count = 3
            cost_pcts.append(q2(((p_put + p_call) * half_spread) / f0 * HUNDRED))

        elif config.strategy_kind == "credit_put_spread":
            # Defined-risk short OTM put spread sized strictly to risk_budget_pct of equity.
            k_put_short = q4(f0 * (_ONE - config.otm_put_pct))
            k_put_long = q4(max(Decimal("0.01"), k_put_short - f0 * config.spread_width_pct))
            p_short = _black76_premium(
                f0, k_put_short, dte_cal, sigma, "PUT", config.risk_free_rate
            )
            p_long = _black76_premium(f0, k_put_long, dte_cal, sigma, "PUT", config.risk_free_rate)
            width_rub = max(Decimal("1"), (k_put_short - k_put_long) * config.point_value)
            risk_budget = max(ZERO, equity * config.risk_budget_pct)
            qty = max(1, int((risk_budget / width_rub).to_integral_value(rounding=ROUND_FLOOR)))
            mult = Decimal(qty) * config.point_value
            credit = p_short - p_long
            payoff_debit = _intrinsic(f1, k_put_short, "PUT") - _intrinsic(f1, k_put_long, "PUT")
            cycle_gross = q2((credit - payoff_debit) * mult)
            # Conservative: pay half-spread on both legs on entry (and close if ITM).
            itm_close_mult = _TWO if f1 < k_put_short else _ONE
            cycle_slip = q2((p_short + p_long) * half_spread * itm_close_mult * mult)
            legs_count = 2
            if credit > ZERO:
                cost_pcts.append(q2(((p_short + p_long) * half_spread) / credit * HUNDRED))

        else:  # credit_call_spread
            k_call_short = q4(f0 * (_ONE + config.otm_call_pct))
            k_call_long = q4(k_call_short + f0 * config.spread_width_pct)
            p_short = _black76_premium(
                f0, k_call_short, dte_cal, sigma, "CALL", config.risk_free_rate
            )
            p_long = _black76_premium(
                f0, k_call_long, dte_cal, sigma, "CALL", config.risk_free_rate
            )
            width_rub = max(Decimal("1"), (k_call_long - k_call_short) * config.point_value)
            risk_budget = max(ZERO, equity * config.risk_budget_pct)
            qty = max(1, int((risk_budget / width_rub).to_integral_value(rounding=ROUND_FLOOR)))
            mult = Decimal(qty) * config.point_value
            credit = p_short - p_long
            payoff_debit = _intrinsic(f1, k_call_short, "CALL") - _intrinsic(
                f1, k_call_long, "CALL"
            )
            cycle_gross = q2((credit - payoff_debit) * mult)
            itm_close_mult = _TWO if f1 > k_call_short else _ONE
            cycle_slip = q2((p_short + p_long) * half_spread * itm_close_mult * mult)
            legs_count = 2
            if credit > ZERO:
                cost_pcts.append(q2(((p_short + p_long) * half_spread) / credit * HUNDRED))

        cycle_fees = q2(fee_per_leg * Decimal(legs_count) * Decimal(qty))
        cycle_net = q2(cycle_gross - cycle_fees - cycle_slip)

        gross_total = q2(gross_total + cycle_gross)
        fees_total = q2(fees_total + cycle_fees)
        slip_total = q2(slip_total + cycle_slip)
        cycles += 1
        if cycle_net > ZERO:
            wins += 1

        # Record cycle P&L on expiry date (exact accounting, zero phantom daily marks).
        equity = q2(equity + cycle_net)
        day_key = exit_bar.ts.date().isoformat()
        daily_pnl[day_key] = q2(daily_pnl.get(day_key, ZERO) + cycle_net)
        curve.append(equity)
        idx += dte_bars

    net_total = q2(gross_total - fees_total - slip_total)
    acct_ok = equity == q2(init_cap + net_total)
    trading_days = max(1, len(ordered) - config.rv_lookback)
    stress_2x_net = q2(gross_total - _TWO * (fees_total + slip_total))
    win_rate = q2(Decimal(wins) / Decimal(cycles) * HUNDRED) if cycles > 0 else None
    avg_cost = q2(sum(cost_pcts, ZERO) / Decimal(len(cost_pcts))) if cost_pcts else None

    return OptionOverlaySimResult(
        execution_blocked=True,
        strategy_kind=config.strategy_kind,
        ticker=ticker,
        initial_capital_rub=init_cap,
        final_equity_rub=equity,
        gross_pnl_rub=gross_total,
        fees_rub=fees_total,
        slippage_rub=slip_total,
        net_pnl_rub=net_total,
        stress_2x_net_pnl_rub=stress_2x_net,
        cagr_pct=_cagr_pct(init_cap, equity, trading_days),
        max_dd_pct=_max_dd_pct(curve),
        cycles_count=cycles,
        wins_count=wins,
        win_rate_pct=win_rate,
        avg_cycle_cost_pct=avg_cost,
        daily_pnl=daily_pnl,
        accounting_ok=acct_ok,
    )
