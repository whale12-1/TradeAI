"""Stage 17D continuous multi-horizon CTA / TSMOM engine with rebalance buffer.

Pure :class:`decimal.Decimal`, strictly causal (``prefix-invariance`` guaranteed),
designed for margin-settled FORTS perpetual futures (``80% LQDT`` Cash-Overlay
compatible):

1. **Multi-horizon volatility-normalized trend signal** (``20d / 60d / 120d``):
   combines ``return_L / (ewma_vol_20d * sqrt(L))`` smoothly mapped to ``[-1, +1]``
   via ``z / (1 + |z|)``, with an asymmetric FORTS carry tilt reducing weak longs
   on contracts carrying positive daily funding drag.
2. **Inverse-Volatility sizing + Cluster risk cap**:
   allocates risk inversely to each instrument's causal EWMA volatility while capping
   total weight per ``InstrumentSpec.risk_cluster`` (preventing FX dominance).
3. **Rebalance buffer deadband** (``rebalance_buffer_pct``, default ``0.30``):
   executes delta-lot orders ONLY when the sign flips, target becomes flat, or
   ``|target_lots - current_lots| / max(1, |target_lots|) >= rebalance_buffer_pct``.
   Dramatically cuts turnover and preserves edge under ``Stress 2x``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import TYPE_CHECKING

from pydantic import Field

from src.bots.pairs_and_rotation import Stage17CEngineResult, _sample_std
from src.bots.portfolio_vol import _compute_cagr_pct, _compute_daily_t_stat, _max_drawdown
from src.domain.instruments import (
    FundingPreset,
    get_instrument_spec,
    resolve_funding_preset_bps,
)
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, q2, q4

if TYPE_CHECKING:
    from src.market_data.continuous_futures import ContinuousBar, ContinuousSeriesBundle

_ONE = Decimal("1")
_TWO = Decimal("2")
_TEN_THOUSAND = Decimal("10000")
_DAYS_365 = Decimal("365")
_SQRT_252 = Decimal("252").sqrt()
_MATH_PREC = 34


class TsmomConfig(DecimalModel):
    """Configuration for causal continuous multi-horizon FORTS TSMOM."""

    initial_capital_rub: Decimal = Decimal("1000000.00")
    horizons: tuple[int, ...] = (20, 60, 120)
    horizon_weights: tuple[Decimal, ...] = (Decimal("0.25"), Decimal("0.40"), Decimal("0.35"))
    vol_lookback: int = Field(default=20, ge=5, le=120)
    target_annual_vol_pct: Decimal = Decimal("10.00")
    max_cluster_weight: Decimal = Decimal("0.35")
    rebalance_buffer_pct: Decimal = Decimal("0.30")
    carry_tilt_bps_scale: Decimal = Decimal("0.025")
    max_gross_leverage: Decimal = Decimal("3.00")
    slippage_bps: Decimal = Decimal("2.0")
    funding_preset: FundingPreset = "per_instrument_asymmetric"
    min_abs_signal: Decimal = Decimal("0.05")


def compute_causal_ewma_vol(
    closes: Sequence[Decimal],
    *,
    span: int = 20,
) -> list[Decimal | None]:
    """Return strictly causal EWMA daily return volatility (pure Decimal).

    Index ``i`` depends exclusively on ``closes[:i+1]`` (strict prefix-invariance).
    """
    n = len(closes)
    out: list[Decimal | None] = [None] * n
    if n < span + 1:
        return out

    alpha = _TWO / Decimal(span + 1)
    one_minus = _ONE - alpha
    min_obs = min(10, span)

    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        ewma_var: Decimal | None = None
        count = 0
        for i in range(1, n):
            prev_c = closes[i - 1]
            if prev_c <= ZERO:
                continue
            r = (closes[i] - prev_c) / prev_c
            r_sq = r * r
            ewma_var = r_sq if ewma_var is None else (alpha * r_sq + one_minus * ewma_var)
            count += 1
            if count >= min_obs and ewma_var > ZERO:
                out[i] = ewma_var.sqrt()
    return out


def compute_causal_tsmom_signal_series(
    closes: Sequence[Decimal],
    *,
    horizons: Sequence[int] = (20, 60, 120),
    horizon_weights: Sequence[Decimal] = (Decimal("0.25"), Decimal("0.40"), Decimal("0.35")),
    vol_lookback: int = 20,
    long_funding_bps_per_day: Decimal = ZERO,
    short_funding_bps_per_day: Decimal = ZERO,
    carry_tilt_bps_scale: Decimal = Decimal("0.025"),
) -> tuple[list[Decimal | None], list[Decimal | None]]:
    """Return strictly causal ``(signal_series, ewma_vol_series)`` in pure Decimal.

    * Each horizon ``L`` computes ``z_L = ret_L / (ewma_vol * sqrt(L))`` and maps it
      smoothly into ``(-1, +1)`` via ``z_L / (1 + |z_L|)``.
    * Asymmetric FORTS carry tilt reduces positive signals when daily long funding is
      positive (and negative signals if short funding were positive).
    * Guaranteed strict ``prefix-invariance``.
    """
    n = len(closes)
    signals: list[Decimal | None] = [None] * n
    vols = compute_causal_ewma_vol(closes, span=vol_lookback)
    if not horizons or n == 0:
        return signals, vols

    sqrt_h = [Decimal(h).sqrt() for h in horizons]
    w_sum = sum(horizon_weights, ZERO)
    norm_weights = (
        [w / w_sum for w in horizon_weights]
        if w_sum > ZERO and len(horizon_weights) == len(horizons)
        else [_ONE / Decimal(len(horizons))] * len(horizons)
    )
    long_tilt = max(ZERO, long_funding_bps_per_day) * carry_tilt_bps_scale
    short_tilt = max(ZERO, short_funding_bps_per_day) * carry_tilt_bps_scale

    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        for i in range(n):
            vol = vols[i]
            if vol is None or vol <= ZERO:
                continue
            active_w = ZERO
            weighted_sig = ZERO
            for h_idx, h_len in enumerate(horizons):
                if i < h_len:
                    continue
                base_px = closes[i - h_len]
                if base_px <= ZERO:
                    continue
                ret = (closes[i] - base_px) / base_px
                denom = vol * sqrt_h[h_idx]
                if denom <= ZERO:
                    continue
                z = ret / denom
                squashed = z / (_ONE + abs(z))
                w = norm_weights[h_idx]
                weighted_sig += w * squashed
                active_w += w
            # Require at least the shortest two horizons or >= 50% weight active.
            if active_w < Decimal("0.50"):
                continue
            sig = weighted_sig / active_w
            if sig > ZERO and long_tilt > ZERO:
                sig = max(ZERO, sig - long_tilt)
            elif sig < ZERO and short_tilt > ZERO:
                sig = min(ZERO, sig + short_tilt)
            # Hard clamp to [-1, 1]
            sig = max(-_ONE, min(_ONE, sig))
            signals[i] = q4(sig)
    return signals, vols


def should_rebalance_lots(
    current_lots: int,
    target_lots: int,
    buffer_pct: Decimal,
) -> bool:
    """Return ``True`` when the rebalance buffer deadband permits trading the delta.

    Always rebalances when:
    * sign flips (long <-> short), or
    * target becomes flat (0) while currently holding a position, or
    * relative change ``|target - current| / max(1, |target|) >= buffer_pct``.
    """
    if current_lots == target_lots:
        return False
    if target_lots == 0 and current_lots != 0:
        return True
    if current_lots * target_lots < 0:
        return True
    if buffer_pct <= ZERO:
        return True
    denom = Decimal(max(1, abs(target_lots)))
    rel_delta = Decimal(abs(target_lots - current_lots)) / denom
    return rel_delta >= buffer_pct


def compute_tsmom_target_weights(
    active_signals: Mapping[str, Decimal],
    active_vols: Mapping[str, Decimal],
    *,
    max_cluster_weight: Decimal = Decimal("0.35"),
) -> dict[str, Decimal]:
    """Compute inverse-volatility weights capped per ``InstrumentSpec.risk_cluster``.

    Returns signed weights ``w_i`` such that ``sum(|w_i|) <= 1.0`` and for every
    cluster ``c``, ``sum_{i in c}(|w_i|) <= max_cluster_weight``.
    """
    raw_abs: dict[str, Decimal] = {}
    for ticker in sorted(active_signals):
        vol = active_vols.get(ticker, ZERO)
        if vol <= ZERO:
            continue
        raw_abs[ticker] = _ONE / vol

    total_inv_vol = sum(raw_abs.values(), ZERO)
    if total_inv_vol <= ZERO:
        return {}

    norm_abs = {t: v / total_inv_vol for t, v in raw_abs.items()}

    # Apply per-cluster cap deterministically.
    by_cluster: dict[str, list[str]] = {}
    for ticker in sorted(norm_abs):
        cl = get_instrument_spec(ticker).risk_cluster
        by_cluster.setdefault(cl, []).append(ticker)

    capped_abs: dict[str, Decimal] = {}
    for members in by_cluster.values():
        cl_sum = sum((norm_abs[t] for t in members), ZERO)
        if cl_sum > max_cluster_weight and cl_sum > ZERO:
            scale = max_cluster_weight / cl_sum
            for t in members:
                capped_abs[t] = norm_abs[t] * scale
        else:
            for t in members:
                capped_abs[t] = norm_abs[t]

    # Final safety normalization so gross weight <= 1.
    gross_w = sum(capped_abs.values(), ZERO)
    if gross_w > _ONE and gross_w > ZERO:
        capped_abs = {t: v / gross_w for t, v in capped_abs.items()}

    return {t: q4(capped_abs[t] * active_signals[t]) for t in sorted(capped_abs)}


def run_forts_tsmom_replay(
    candles_by_ticker: Mapping[str, Sequence[Candle]],
    *,
    config: TsmomConfig | None = None,
    label: str = "forts_tsmom_continuous",
    continuous_bundles: Mapping[str, ContinuousSeriesBundle] | None = None,
) -> Stage17CEngineResult:
    """Run strictly causal continuous multi-horizon FORTS TSMOM replay.

    * Signals computed on closed bar ``d`` execute strictly at ``d + 1`` open.
    * Inverse-volatility sizing + cluster cap prevent FX dominance.
    * Rebalance buffer deadband slashes turnover and preserves ``Stress 2x`` edge.
    * When ``continuous_bundles`` is supplied, indicators use causal forward-ratio
      adjusted closes while execution, lot sizing, and MTM use REAL unadjusted
      contract prices and charge honest round-trip roll costs on ``roll_date``
      (zero artificial contango/backwardation P&L).
    * Exact accounting identity: ``final_equity == initial + gross - fees - slip - funding``.
    * Syncs final-bar force-close delta so ``sum(daily_pnl.values()) == net_pnl``.
    """
    cfg = config or TsmomConfig()
    init_eq = q2(cfg.initial_capital_rub)
    slip_rate = cfg.slippage_bps / _TEN_THOUSAND
    target_daily_vol = (cfg.target_annual_vol_pct / HUNDRED) / _SQRT_252

    # Build per-ticker date maps and causal signal/vol series.
    tickers = sorted(t for t, cs in candles_by_ticker.items() if len(cs) >= 30)
    if not tickers:
        return Stage17CEngineResult(
            label=label,
            initial_capital_rub=init_eq,
            final_equity_rub=init_eq,
            gross_pnl_rub=ZERO,
            fees_rub=ZERO,
            slippage_rub=ZERO,
            total_costs_rub=ZERO,
            net_pnl_rub=ZERO,
            stress_2x_net_pnl_rub=ZERO,
            trades_count=0,
            wins_count=0,
            max_dd_pct=ZERO,
            max_dd_rub=ZERO,
            cagr_pct=ZERO,
            annual_vol_pct=ZERO,
        )

    bar_maps: dict[str, dict[str, Candle]] = {}
    cont_maps: dict[str, dict[str, ContinuousBar]] = {}
    sig_maps: dict[str, dict[str, Decimal | None]] = {}
    vol_maps: dict[str, dict[str, Decimal | None]] = {}
    specs = {t: get_instrument_spec(t) for t in tickers}
    funding_rates: dict[str, tuple[Decimal, Decimal]] = {}

    all_days_set: set[str] = set()
    for t in tickers:
        if continuous_bundles is not None and t in continuous_bundles:
            cont_maps[t] = continuous_bundles[t].bar_map_by_date()
        ordered = sorted(candles_by_ticker[t], key=lambda c: c.ts)
        closes = [c.close for c in ordered]
        long_bps, short_bps = resolve_funding_preset_bps(cfg.funding_preset, specs[t])
        # Floor short carry credit at 0.00 (never rely on optimistic carry income).
        long_bps_safe = long_bps if long_bps > ZERO else ZERO
        short_bps_safe = short_bps if short_bps > ZERO else ZERO
        funding_rates[t] = (long_bps_safe / _TEN_THOUSAND, short_bps_safe / _TEN_THOUSAND)

        sigs, vols = compute_causal_tsmom_signal_series(
            closes,
            horizons=cfg.horizons,
            horizon_weights=cfg.horizon_weights,
            vol_lookback=cfg.vol_lookback,
            long_funding_bps_per_day=long_bps_safe,
            short_funding_bps_per_day=short_bps_safe,
            carry_tilt_bps_scale=cfg.carry_tilt_bps_scale,
        )
        bm: dict[str, Candle] = {}
        sm: dict[str, Decimal | None] = {}
        vm: dict[str, Decimal | None] = {}
        for i, c in enumerate(ordered):
            dk = c.ts.date().isoformat()
            bm[dk] = c
            sm[dk] = sigs[i]
            vm[dk] = vols[i]
            all_days_set.add(dk)
        bar_maps[t] = bm
        sig_maps[t] = sm
        vol_maps[t] = vm

    days = sorted(all_days_set)
    if len(days) < 2:
        return Stage17CEngineResult(
            label=label,
            initial_capital_rub=init_eq,
            final_equity_rub=init_eq,
            gross_pnl_rub=ZERO,
            fees_rub=ZERO,
            slippage_rub=ZERO,
            total_costs_rub=ZERO,
            net_pnl_rub=ZERO,
            stress_2x_net_pnl_rub=ZERO,
            trades_count=0,
            wins_count=0,
            max_dd_pct=ZERO,
            max_dd_rub=ZERO,
            cagr_pct=ZERO,
            annual_vol_pct=ZERO,
        )

    # Signed lot positions (positive = LONG, negative = SHORT)
    # Cash-settled perpetual futures: track realised cash + unrealized MTM against last_px.
    cash = init_eq
    positions: dict[str, int] = {t: 0 for t in tickers}
    last_mark_px: dict[str, Decimal] = {}
    avg_entry_px: dict[str, Decimal] = {}
    pending_target_lots: dict[str, int] | None = None

    total_fees = ZERO
    total_slip = ZERO
    total_funding_debit = ZERO
    total_roll_costs = ZERO
    total_roll_count = 0
    trades_count = 0
    wins_count = 0
    days_with_pos = 0
    curve: list[Decimal] = []
    daily_pnl_map: dict[str, Decimal] = {}
    daily_rets: list[Decimal] = []
    prev_eq = init_eq

    def _raw_open(ticker: str, day: str, fallback: Decimal) -> Decimal:
        cb = cont_maps.get(ticker, {}).get(day)
        if cb is not None and cb.raw_open > ZERO:
            return cb.raw_open
        return fallback

    def _raw_close(ticker: str, day: str, fallback: Decimal) -> Decimal:
        cb = cont_maps.get(ticker, {}).get(day)
        if cb is not None and cb.raw_close > ZERO:
            return cb.raw_close
        return fallback

    def _apply_trade(
        ticker: str, delta_lots: int, ref_px: Decimal, *, is_roll: bool = False
    ) -> tuple[Decimal, Decimal]:
        nonlocal cash, total_fees, total_slip, trades_count, wins_count
        if delta_lots == 0 or ref_px <= ZERO:
            return ZERO, ZERO
        spec = specs[ticker]
        side_sign = _ONE if delta_lots > 0 else -_ONE
        abs_delta = abs(delta_lots)
        fill_px = q4(max(ZERO, ref_px * (_ONE + side_sign * slip_rate)))
        mult = spec.unit_multiplier
        cur_lots = positions[ticker]

        # Realise variation margin from previous mark (or entry) before modifying position.
        fee = spec.leg_commission_rub(q2(fill_px * Decimal(abs_delta) * mult), abs_delta)
        slip_rub = q2(abs(fill_px - ref_px) * Decimal(abs_delta) * mult)
        # Immediate slippage impact relative to ref_px on the executed delta.
        # Compute realized PnL on any closed portion vs avg_entry_px.
        new_lots = cur_lots + delta_lots
        if cur_lots != 0 and (cur_lots * delta_lots) < 0:
            closed_qty = min(abs(cur_lots), abs_delta)
            cur_sign = _ONE if cur_lots > 0 else -_ONE
            entry_p = avg_entry_px.get(ticker, ref_px)
            trade_pnl = q2(cur_sign * (fill_px - entry_p) * Decimal(closed_qty) * mult)
            cash = q2(cash + trade_pnl)
            if not is_roll:
                trades_count += 1
                if trade_pnl - fee > ZERO:
                    wins_count += 1
            remaining_open = abs_delta - closed_qty
            if remaining_open > 0:
                avg_entry_px[ticker] = fill_px
            elif new_lots == 0:
                avg_entry_px.pop(ticker, None)
        else:
            # Adding to flat or existing same-direction position.
            if cur_lots == 0:
                avg_entry_px[ticker] = fill_px
            else:
                prev_ep = avg_entry_px.get(ticker, fill_px)
                total_abs = abs(cur_lots) + abs_delta
                avg_entry_px[ticker] = q4(
                    (prev_ep * Decimal(abs(cur_lots)) + fill_px * Decimal(abs_delta))
                    / Decimal(total_abs)
                )

        cash = q2(cash - fee)
        total_fees = q2(total_fees + fee)
        total_slip = q2(total_slip + slip_rub)
        positions[ticker] = new_lots
        last_mark_px[ticker] = ref_px
        return fee, slip_rub

    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        for d_idx, day in enumerate(days):
            # 0. Honest contract roll for open continuous-futures positions (zero fake roll P&L).
            for t in tickers:
                cur_l = positions[t]
                if cur_l == 0:
                    continue
                cb = cont_maps.get(t, {}).get(day)
                if (
                    cb is not None
                    and cb.is_roll_date
                    and cb.exit_old_open is not None
                    and cb.entry_new_open is not None
                    and cb.exit_old_open > ZERO
                    and cb.entry_new_open > ZERO
                ):
                    f_exit, s_exit = _apply_trade(t, -cur_l, cb.exit_old_open, is_roll=True)
                    f_ent, s_ent = _apply_trade(t, cur_l, cb.entry_new_open, is_roll=True)
                    total_roll_costs = q2(total_roll_costs + f_exit + s_exit + f_ent + s_ent)
                    total_roll_count += 1

            # 1. Execute pending delta-lot targets at day open (strictly from prior bar close).
            if pending_target_lots is not None:
                for t in tickers:
                    bar = bar_maps[t].get(day)
                    if bar is None or bar.open <= ZERO:
                        continue
                    cur_l = positions[t]
                    tgt_l = pending_target_lots.get(t, 0)
                    if should_rebalance_lots(cur_l, tgt_l, cfg.rebalance_buffer_pct):
                        _apply_trade(t, tgt_l - cur_l, _raw_open(t, day, bar.open))
                pending_target_lots = None

            # 2. Accrue daily asymmetric FORTS funding on open positions.
            has_open = False
            cal_days = (
                max(1, (date.fromisoformat(day) - date.fromisoformat(days[d_idx - 1])).days)
                if d_idx > 0
                else 1
            )
            for t in tickers:
                lots = positions[t]
                if lots == 0:
                    continue
                has_open = True
                bar = bar_maps[t].get(day)
                px = _raw_close(t, day, bar.close) if bar is not None else last_mark_px.get(t, ZERO)
                if px > ZERO:
                    last_mark_px[t] = px
                    notional = px * Decimal(abs(lots)) * specs[t].unit_multiplier
                    l_rate, s_rate = funding_rates[t]
                    rate = l_rate if lots > 0 else s_rate
                    if rate > ZERO:
                        f_cost = q2(notional * rate * Decimal(cal_days))
                        if f_cost > ZERO:
                            cash = q2(cash - f_cost)
                            total_funding_debit = q2(total_funding_debit + f_cost)
            if has_open:
                days_with_pos += 1

            # 3. Compute end-of-day mark-to-market equity.
            unrealized = ZERO
            for t in tickers:
                lots = positions[t]
                if lots == 0:
                    continue
                px = last_mark_px.get(t, avg_entry_px.get(t, ZERO))
                ep = avg_entry_px.get(t, px)
                sign = _ONE if lots > 0 else -_ONE
                unrealized = q2(
                    unrealized + sign * (px - ep) * Decimal(abs(lots)) * specs[t].unit_multiplier
                )
            eq_now = q2(cash + unrealized)
            curve.append(eq_now)
            daily_pnl_map[day] = q2(eq_now - prev_eq)
            if prev_eq > ZERO:
                daily_rets.append((eq_now - prev_eq) / prev_eq)
            prev_eq = eq_now

            # 4. Compute next-bar target lots strictly from closed bar `d`.
            if d_idx < len(days) - 1:
                active_sigs: dict[str, Decimal] = {}
                active_vols: dict[str, Decimal] = {}
                for t in tickers:
                    sig_opt = sig_maps[t].get(day)
                    vol_opt = vol_maps[t].get(day)
                    if sig_opt is None or vol_opt is None or vol_opt <= ZERO:
                        continue
                    active_sigs[t] = ZERO if abs(sig_opt) < cfg.min_abs_signal else sig_opt
                    active_vols[t] = vol_opt

                signed_weights = compute_tsmom_target_weights(
                    active_sigs,
                    active_vols,
                    max_cluster_weight=cfg.max_cluster_weight,
                )
                # Size each leg to contribute target daily vol weighted by cluster-capped inv-vol.
                next_targets: dict[str, int] = {}
                total_abs_notional = ZERO
                raw_notionals: dict[str, Decimal] = {}
                for t, w_signed in signed_weights.items():
                    vol_t = active_vols.get(t, ZERO)
                    bar = bar_maps[t].get(day)
                    if bar is None or bar.close <= ZERO or vol_t <= ZERO or w_signed == ZERO:
                        next_targets[t] = 0
                        continue
                    # Risk-parity scaling: target_notional = equity * target_daily_vol * w / vol_t
                    raw_n = (eq_now * target_daily_vol * w_signed) / vol_t
                    raw_notionals[t] = raw_n
                    total_abs_notional += abs(raw_n)

                # Enforce gross leverage cap across all futures legs.
                max_gross_notional = max(ZERO, eq_now * cfg.max_gross_leverage)
                lev_scale = (
                    max_gross_notional / total_abs_notional
                    if total_abs_notional > max_gross_notional and total_abs_notional > ZERO
                    else _ONE
                )
                for t in tickers:
                    raw_n = raw_notionals.get(t, ZERO) * lev_scale
                    bar = bar_maps[t].get(day)
                    if bar is None or bar.close <= ZERO or raw_n == ZERO:
                        next_targets[t] = 0
                        continue
                    unit_notional = _raw_close(t, day, bar.close) * specs[t].unit_multiplier
                    if unit_notional <= ZERO:
                        next_targets[t] = 0
                        continue
                    abs_lots = int(
                        (abs(raw_n) / unit_notional).to_integral_value(rounding=ROUND_FLOOR)
                    )
                    next_targets[t] = abs_lots if raw_n > ZERO else -abs_lots
                pending_target_lots = next_targets

        # Force close all open positions on final bar and sync last day's daily_pnl.
        last_day = days[-1]
        prev_final_eq = curve[-1]
        for t in tickers:
            lots = positions[t]
            if lots == 0:
                continue
            bar = bar_maps[t].get(last_day)
            px = (
                _raw_close(t, last_day, bar.close)
                if bar is not None
                else last_mark_px.get(t, avg_entry_px.get(t, ZERO))
            )
            if px > ZERO:
                _apply_trade(t, -lots, px)
        close_delta = q2(cash - prev_final_eq)
        if close_delta != ZERO:
            curve[-1] = q2(cash)
            daily_pnl_map[last_day] = q2(daily_pnl_map[last_day] + close_delta)

    final_eq = q2(cash)
    net_pnl = q2(final_eq - init_eq)
    total_costs = q2(total_fees + total_slip)
    # Gross = Net + Fees + Slippage + Funding Debit (exact accounting identity).
    gross_pnl = q2(net_pnl + total_costs + total_funding_debit)
    stress_2x = q2(net_pnl - total_fees - total_slip - total_funding_debit)

    start_dt = date.fromisoformat(days[0])
    end_dt = date.fromisoformat(days[-1])
    years = max(Decimal("0.01"), q4(Decimal(max(1, (end_dt - start_dt).days)) / _DAYS_365))
    cagr = _compute_cagr_pct(init_eq, final_eq, years)
    max_dd_rub, max_dd_pct = _max_drawdown(curve)
    ann_vol = q2(_sample_std(daily_rets) * _SQRT_252 * HUNDRED)
    sharpe = q2(cagr / ann_vol) if ann_vol > ZERO else None
    calmar = q2(cagr / max_dd_pct) if max_dd_pct > ZERO else None
    daily_t = _compute_daily_t_stat(list(daily_pnl_map.values()))
    in_mkt_pct = q2(Decimal(days_with_pos) / Decimal(len(days)) * HUNDRED) if days else ZERO
    acct_ok = (
        final_eq == q2(init_eq + gross_pnl - total_costs - total_funding_debit)
        and q2(sum(daily_pnl_map.values(), ZERO)) == net_pnl
    )

    return Stage17CEngineResult(
        label=label,
        initial_capital_rub=init_eq,
        final_equity_rub=final_eq,
        gross_pnl_rub=gross_pnl,
        fees_rub=total_fees,
        slippage_rub=total_slip,
        funding_debit_rub=total_funding_debit,
        funding_credit_rub=ZERO,
        total_costs_rub=total_costs,
        net_pnl_rub=net_pnl,
        stress_2x_net_pnl_rub=stress_2x,
        trades_count=trades_count,
        wins_count=wins_count,
        max_dd_pct=max_dd_pct,
        max_dd_rub=max_dd_rub,
        cagr_pct=cagr,
        annual_vol_pct=ann_vol,
        sharpe=sharpe,
        calmar=calmar,
        daily_t_stat=daily_t,
        daily_pnl=daily_pnl_map,
        in_market_pct=in_mkt_pct,
        roll_costs_rub=total_roll_costs,
        roll_count=total_roll_count,
        accounting_ok=acct_ok,
    )
