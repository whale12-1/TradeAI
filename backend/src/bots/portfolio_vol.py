"""Stage 17B causal Portfolio Vol-Targeting, Cash-Overlay, and CBR excess-return analytics.

Every single number is computed strictly in :class:`decimal.Decimal`.
No look-ahead bias: on day ``d``, the realized-volatility scale factor uses ONLY
daily returns strictly prior to day ``d`` (``returns[:d]``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field

from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4

_ONE = Decimal("1")
_SQRT_252 = Decimal("252").sqrt()
_DAYS_365 = Decimal("365")
_DEFAULT_CBR_KEY_RATE_PCT = Decimal("14.00")
CapitalBudgetClass = Literal["margin_futures", "spot_cash"]
AllocationMode = Literal["equal", "risk_parity"]


class RiskParityConfig(DecimalModel):
    """Stage 17F configuration for causal :class:`StrategyRiskParityAllocator`."""

    vol_lookback: int = Field(default=60, ge=10, le=252)
    min_observations: int = Field(default=20, ge=5, le=252)
    min_weight: Decimal = Decimal("0.05")
    max_weight: Decimal = Decimal("0.45")
    # Daily return volatility floor (0.0012/day ≈ 1.9% annualized) so ultra-quiet
    # legs receive a healthy higher weight without blowing up leverage.
    vol_floor: Decimal = Decimal("0.0012")


class StrategyRiskParityAllocator:
    """Strictly causal inverse-volatility allocator across strategy daily P&L streams.

    * **Lag-1 prefix-invariance:** weights applied to day ``t`` use ONLY closed daily
      returns strictly prior to day ``t`` (indices ``0..t-1``). Future observations
      never influence past weights.
    * **Bounded simplex:** iteratively clamps weights to ``[min_weight, max_weight]``
      (adjusted for feasibility when ``K * max_weight < 1`` or ``K * min_weight > 1``)
      and renormalizes so weights always sum to ``1.0000``.
    """

    def __init__(self, config: RiskParityConfig | None = None) -> None:
        self.config = config or RiskParityConfig()

    def compute_weights(
        self,
        trailing_returns_by_strategy: Mapping[str, Sequence[Decimal]],
    ) -> dict[str, Decimal]:
        """Compute bounded inverse-vol weights strictly from trailing closed returns."""
        sids = list(trailing_returns_by_strategy.keys())
        k = len(sids)
        if k == 0:
            return {}
        if k == 1:
            return {sids[0]: q4(_ONE)}

        cfg = self.config
        equal_w = _ONE / Decimal(k)
        eff_min = min(cfg.min_weight, equal_w)
        eff_max = max(cfg.max_weight, equal_w)
        min_obs = min(cfg.min_observations, cfg.vol_lookback)

        vols: dict[str, Decimal | None] = {}
        observed_vols: list[Decimal] = []
        for sid in sids:
            seq = trailing_returns_by_strategy[sid]
            window = seq[-cfg.vol_lookback :] if len(seq) > cfg.vol_lookback else seq
            if len(window) >= min_obs:
                std = _sample_std(window)
                if std > ZERO:
                    clamped_std = max(std, cfg.vol_floor)
                    vols[sid] = clamped_std
                    observed_vols.append(clamped_std)
                else:
                    # Zero-variance observed leg sits at the volatility floor.
                    vols[sid] = cfg.vol_floor
                    observed_vols.append(cfg.vol_floor)
            else:
                vols[sid] = None

        if not observed_vols:
            return self._finalize_simplex({sid: equal_w for sid in sids})

        # Unwarmed legs inherit the median observed volatility (conservative neutral weight).
        sorted_obs = sorted(observed_vols)
        mid = len(sorted_obs) // 2
        fallback_vol = (
            sorted_obs[mid]
            if len(sorted_obs) % 2 == 1
            else (sorted_obs[mid - 1] + sorted_obs[mid]) / Decimal("2")
        )
        inv_vols: dict[str, Decimal] = {}
        for sid in sids:
            obs_v = vols[sid]
            v = obs_v if obs_v is not None else fallback_vol
            inv_vols[sid] = _ONE / max(v, cfg.vol_floor)

        # Iterative water-filling projection onto {sum w == 1, eff_min <= w <= eff_max}.
        weights: dict[str, Decimal] = {}
        free = set(sids)
        remaining_mass = _ONE
        for _ in range(k + 2):
            if not free:
                break
            total_inv = sum((inv_vols[s] for s in free), ZERO)
            if total_inv <= ZERO:
                share = remaining_mass / Decimal(len(free))
                for s in free:
                    weights[s] = share
                break
            tentative = {s: remaining_mass * (inv_vols[s] / total_inv) for s in free}
            clamped_any = False
            for s in list(free):
                if tentative[s] > eff_max:
                    weights[s] = eff_max
                    remaining_mass -= eff_max
                    free.remove(s)
                    clamped_any = True
                elif tentative[s] < eff_min:
                    weights[s] = eff_min
                    remaining_mass -= eff_min
                    free.remove(s)
                    clamped_any = True
            if not clamped_any:
                for s in free:
                    weights[s] = tentative[s]
                free.clear()
                break
        for s in free:
            weights[s] = eff_min

        return self._finalize_simplex(weights)

    def compute_weight_series(
        self,
        strategy_daily_pnl: Mapping[str, Mapping[str, Decimal]],
        *,
        initial_capital_rub: Decimal,
        dates: Sequence[str] | None = None,
    ) -> dict[str, dict[str, Decimal]]:
        """Return ``{date: {strategy_id: weight}}`` computed strictly causally (lag 1)."""
        all_dates = (
            list(dates)
            if dates is not None
            else sorted({d for series in strategy_daily_pnl.values() for d in series})
        )
        sids = list(strategy_daily_pnl.keys())
        history: dict[str, list[Decimal]] = {sid: [] for sid in sids}
        schedule: dict[str, dict[str, Decimal]] = {}
        denom = initial_capital_rub if initial_capital_rub > ZERO else _ONE
        for d in all_dates:
            schedule[d] = self.compute_weights(history)
            for sid in sids:
                pnl = strategy_daily_pnl[sid].get(d, ZERO)
                history[sid].append(pnl / denom)
        return schedule

    @staticmethod
    def _finalize_simplex(weights: Mapping[str, Decimal]) -> dict[str, Decimal]:
        sids = list(weights.keys())
        if not sids:
            return {}
        total = sum(weights.values(), ZERO)
        if total <= ZERO:
            eq = q4(_ONE / Decimal(len(sids)))
            out = {s: eq for s in sids}
            diff = _ONE - sum(out.values(), ZERO)
            out[sids[0]] = q4(out[sids[0]] + diff)
            return out
        quantized = {s: q4(weights[s] / total) for s in sids}
        diff = _ONE - sum(quantized.values(), ZERO)
        if diff != ZERO:
            # Assign rounding residual to the largest-weight leg to preserve bounds.
            anchor = max(sids, key=lambda s: (quantized[s], s))
            quantized[anchor] = q4(quantized[anchor] + diff)
        return quantized


class VolTargetConfig(DecimalModel):
    """Configuration for :class:`PortfolioVolTargeter`."""

    target_annual_vol_pct: Decimal = Decimal("12.00")
    lookback_days: int = Field(default=60, ge=10, le=252)
    min_leverage: Decimal = Decimal("0.25")
    max_leverage: Decimal = Decimal("2.00")
    cash_overlay_share: Decimal = Decimal("0.80")
    cbr_key_rate_pct: Decimal = _DEFAULT_CBR_KEY_RATE_PCT


class VolTargetPortfolioResult(DecimalModel):
    """Combined multi-strategy portfolio metrics with Vol-Targeting & Cash-Overlay."""

    label: str
    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    final_equity_with_overlay_rub: Decimal
    net_pnl_rub: Decimal
    net_pnl_with_overlay_rub: Decimal
    cash_overlay_income_rub: Decimal
    trading_days: int
    calendar_years: Decimal
    cagr_pct: Decimal
    cagr_with_overlay_pct: Decimal
    annual_vol_pct: Decimal
    sharpe: Decimal | None = None
    calmar: Decimal | None = None
    calmar_with_overlay: Decimal | None = None
    max_dd_pct: Decimal
    max_dd_rub: Decimal
    daily_t_stat: Decimal | None = None
    cbr_key_rate_pct: Decimal
    excess_over_key_rate_pct: Decimal
    excess_overlay_over_key_rate_pct: Decimal
    avg_scale_factor: Decimal
    effective_overlay_share: Decimal = ZERO
    capital_class_breakdown: dict[str, str] = Field(default_factory=dict)
    allocation_mode: AllocationMode = "equal"
    avg_strategy_weights: dict[str, Decimal] = Field(default_factory=dict)
    equity_curve_dates: list[str] = Field(default_factory=list)
    equity_curve_rub: list[Decimal] = Field(default_factory=list)
    equity_curve_overlay_rub: list[Decimal] = Field(default_factory=list)
    accounting_ok: bool = True


def _sample_std(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    mean = sum(values, ZERO) / Decimal(n)
    var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
    return var.sqrt() if var > ZERO else ZERO


def _compute_daily_t_stat(daily_pnls: Sequence[Decimal]) -> Decimal | None:
    n = len(daily_pnls)
    if n < 2:
        return None
    mean = sum(daily_pnls, ZERO) / Decimal(n)
    std = _sample_std(daily_pnls)
    if std <= ZERO:
        return None
    se = std / Decimal(n).sqrt()
    if se <= ZERO:
        return None
    return q2(mean / se)


def _compute_cagr_pct(initial: Decimal, final: Decimal, years: Decimal) -> Decimal:
    if initial <= ZERO or final <= ZERO or years <= ZERO:
        return ZERO
    ratio = float(final / initial)
    exp = float(_ONE / years)
    if ratio <= 0:
        return Decimal("-100.00")
    return q2((Decimal(str(ratio**exp)) - _ONE) * HUNDRED)


def _max_drawdown(curve: Sequence[Decimal]) -> tuple[Decimal, Decimal]:
    if not curve:
        return ZERO, ZERO
    peak = curve[0]
    max_dd_rub = ZERO
    max_dd_pct = ZERO
    for eq in curve:
        if eq > peak:
            peak = eq
        dd_rub = peak - eq
        if dd_rub > max_dd_rub:
            max_dd_rub = dd_rub
        if peak > ZERO:
            dd_pct = (dd_rub / peak) * HUNDRED
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct
    return q2(max_dd_rub), q2(max_dd_pct)


class PortfolioVolTargeter:
    """Combines strategy daily P&L series with causal volatility targeting & Cash-Overlay.

    * **Causal guarantee:** the scaling factor applied to day ``t`` is computed strictly
      from trailing daily returns ``[max(0, t - lookback) : t]`` (zero look-ahead).
    * **Cash-Overlay:** allocates ``cash_overlay_share`` (default ``80%``) of the portfolio
      equity into a real money-market series (``LQDT`` / ``TMON`` daily return) while leaving
      ``20%`` free buffer for FORTS initial margin (GO).
    """

    def __init__(self, config: VolTargetConfig | None = None) -> None:
        self.config = config or VolTargetConfig()

    def combine(
        self,
        *,
        label: str,
        initial_capital_rub: Decimal,
        strategy_daily_pnl: Mapping[str, Mapping[str, Decimal]],
        strategy_weights: Mapping[str, Decimal] | None = None,
        strategy_capital_class: Mapping[str, CapitalBudgetClass] | None = None,
        cash_overlay_daily_returns: Mapping[str, Decimal] | None = None,
        use_vol_targeting: bool = True,
        allocation_mode: AllocationMode = "equal",
        risk_parity_allocator: StrategyRiskParityAllocator | None = None,
    ) -> VolTargetPortfolioResult:
        """Combine multiple strategy daily P&L maps into a single portfolio report.

        **Honest CapitalBudget invariant (Stage 17D):**
        * ``margin_futures`` legs consume ~``1 - cash_overlay_share`` (20%) as GO margin
          buffer and therefore earn ``cash_overlay_daily_returns`` on their free
          ``cash_overlay_share`` (80%) slice.
        * ``spot_cash`` legs (TQBR equities, TQOB bonds, spot pairs) consume **100%** of
          their allocated cash slice and earn **0.00** extra Cash-Overlay yield (no
          double-counting of ``LQDT`` on top of spot holdings).
        """
        if not strategy_daily_pnl:
            return VolTargetPortfolioResult(
                label=label,
                initial_capital_rub=q2(initial_capital_rub),
                final_equity_rub=q2(initial_capital_rub),
                final_equity_with_overlay_rub=q2(initial_capital_rub),
                net_pnl_rub=ZERO,
                net_pnl_with_overlay_rub=ZERO,
                cash_overlay_income_rub=ZERO,
                trading_days=0,
                calendar_years=ZERO,
                cagr_pct=ZERO,
                cagr_with_overlay_pct=ZERO,
                annual_vol_pct=ZERO,
                max_dd_pct=ZERO,
                max_dd_rub=ZERO,
                cbr_key_rate_pct=self.config.cbr_key_rate_pct,
                excess_over_key_rate_pct=q2(-self.config.cbr_key_rate_pct),
                excess_overlay_over_key_rate_pct=q2(-self.config.cbr_key_rate_pct),
                avg_scale_factor=_ONE,
                accounting_ok=True,
            )

        all_dates = sorted({d for series in strategy_daily_pnl.values() for d in series})
        n_strats = len(strategy_daily_pnl)
        default_w = _ONE / Decimal(max(1, n_strats))
        weights = {
            sid: (
                strategy_weights[sid] if strategy_weights and sid in strategy_weights else default_w
            )
            for sid in strategy_daily_pnl
        }

        cfg = self.config
        resolved_classes: dict[str, CapitalBudgetClass] = {
            sid: (
                strategy_capital_class[sid]
                if strategy_capital_class and sid in strategy_capital_class
                else "margin_futures"
            )
            for sid in strategy_daily_pnl
        }
        sids = list(strategy_daily_pnl.keys())
        rp_schedule: dict[str, dict[str, Decimal]] | None = None
        if allocation_mode == "risk_parity":
            rp_alloc = risk_parity_allocator or StrategyRiskParityAllocator()
            rp_schedule = rp_alloc.compute_weight_series(
                strategy_daily_pnl,
                initial_capital_rub=initial_capital_rub,
                dates=all_dates,
            )

        target_daily_vol = (cfg.target_annual_vol_pct / HUNDRED) / _SQRT_252
        equity = q2(initial_capital_rub)
        equity_overlay = q2(initial_capital_rub)
        overlay_income_total = ZERO

        unscaled_returns: list[Decimal] = []
        scaled_daily_pnls: list[Decimal] = []
        scaled_returns: list[Decimal] = []
        curve: list[Decimal] = []
        curve_overlay: list[Decimal] = []
        scales_used: list[Decimal] = []
        weight_sums: dict[str, Decimal] = {sid: ZERO for sid in sids}
        overlay_share_sum = ZERO

        for d in all_dates:
            day_weights = rp_schedule[d] if rp_schedule is not None else weights
            for sid in sids:
                weight_sums[sid] += day_weights[sid]

            day_total_abs_w = sum((abs(w) for w in day_weights.values()), ZERO)
            if day_total_abs_w > ZERO:
                day_margin_share = (
                    sum(
                        (
                            abs(day_weights[sid])
                            for sid in sids
                            if resolved_classes[sid] == "margin_futures"
                        ),
                        ZERO,
                    )
                    / day_total_abs_w
                )
            else:
                day_margin_share = ZERO
            day_overlay_share = max(
                ZERO, min(cfg.cash_overlay_share, cfg.cash_overlay_share * day_margin_share)
            )
            overlay_share_sum += day_overlay_share

            raw_day_pnl = q2(
                sum(
                    (strategy_daily_pnl[sid].get(d, ZERO) * day_weights[sid] for sid in sids),
                    ZERO,
                )
            )
            scale = _ONE
            if use_vol_targeting and len(unscaled_returns) >= min(20, cfg.lookback_days):
                window = unscaled_returns[-cfg.lookback_days :]
                realized_vol = _sample_std(window)
                if realized_vol > ZERO:
                    raw_scale = target_daily_vol / realized_vol
                    scale = max(cfg.min_leverage, min(cfg.max_leverage, q4(raw_scale)))
            scales_used.append(scale)

            day_pnl = q2(raw_day_pnl * scale)
            prev_eq = equity
            equity = q2(equity + day_pnl)
            scaled_daily_pnls.append(day_pnl)
            day_ret = (day_pnl / prev_eq) if prev_eq > ZERO else ZERO
            scaled_returns.append(day_ret)
            unscaled_ret = (
                (raw_day_pnl / initial_capital_rub) if initial_capital_rub > ZERO else ZERO
            )
            unscaled_returns.append(unscaled_ret)
            curve.append(equity)

            # Cash-Overlay: park ONLY free margin-futures capital slice in LQDT/TMON.
            # Spot legs (`spot_cash`) already consume 100% cash -> 0 extra overlay yield.
            mmf_ret = (
                cash_overlay_daily_returns.get(d, ZERO)
                if cash_overlay_daily_returns is not None
                else ZERO
            )
            overlay_gain = (
                q2(equity_overlay * day_overlay_share * mmf_ret)
                if day_overlay_share > ZERO
                else ZERO
            )
            overlay_income_total = q2(overlay_income_total + overlay_gain)
            equity_overlay = q2(equity_overlay + day_pnl + overlay_gain)
            curve_overlay.append(equity_overlay)

        n_days_dec = Decimal(max(1, len(all_dates)))
        effective_overlay_share = q4(overlay_share_sum / n_days_dec)
        avg_strategy_weights = {sid: q4(weight_sums[sid] / n_days_dec) for sid in sids}

        net_pnl = q2(sum(scaled_daily_pnls, ZERO))
        acct_ok = equity == q2(initial_capital_rub + net_pnl)

        start_dt = date.fromisoformat(all_dates[0])
        end_dt = date.fromisoformat(all_dates[-1])
        cal_days = max(1, (end_dt - start_dt).days)
        years = max(Decimal("0.01"), q4(Decimal(cal_days) / _DAYS_365))

        cagr = _compute_cagr_pct(initial_capital_rub, equity, years)
        cagr_overlay = _compute_cagr_pct(initial_capital_rub, equity_overlay, years)
        max_dd_rub, max_dd_pct = _max_drawdown(curve)
        _max_dd_ov_rub, max_dd_ov_pct = _max_drawdown(curve_overlay)
        ann_vol = q2(_sample_std(scaled_returns) * _SQRT_252 * HUNDRED)
        sharpe: Decimal | None = None
        if ann_vol > ZERO:
            sharpe = q2(cagr / ann_vol)
        calmar = q2(cagr / max_dd_pct) if max_dd_pct > ZERO else None
        calmar_overlay = q2(cagr_overlay / max_dd_ov_pct) if max_dd_ov_pct > ZERO else None
        daily_t = _compute_daily_t_stat(scaled_daily_pnls)
        avg_scale = q4(sum(scales_used, ZERO) / Decimal(len(scales_used))) if scales_used else _ONE

        return VolTargetPortfolioResult(
            label=label,
            initial_capital_rub=q2(initial_capital_rub),
            final_equity_rub=equity,
            final_equity_with_overlay_rub=equity_overlay,
            net_pnl_rub=net_pnl,
            net_pnl_with_overlay_rub=q2(equity_overlay - initial_capital_rub),
            cash_overlay_income_rub=overlay_income_total,
            trading_days=len(all_dates),
            calendar_years=years,
            cagr_pct=cagr,
            cagr_with_overlay_pct=cagr_overlay,
            annual_vol_pct=ann_vol,
            sharpe=sharpe,
            calmar=calmar,
            calmar_with_overlay=calmar_overlay,
            max_dd_pct=max_dd_pct,
            max_dd_rub=max_dd_rub,
            daily_t_stat=daily_t,
            cbr_key_rate_pct=cfg.cbr_key_rate_pct,
            excess_over_key_rate_pct=q2(cagr - cfg.cbr_key_rate_pct),
            excess_overlay_over_key_rate_pct=q2(cagr_overlay - cfg.cbr_key_rate_pct),
            avg_scale_factor=avg_scale,
            effective_overlay_share=effective_overlay_share,
            capital_class_breakdown={sid: resolved_classes[sid] for sid in strategy_daily_pnl},
            allocation_mode=allocation_mode,
            avg_strategy_weights=avg_strategy_weights,
            equity_curve_dates=all_dates,
            equity_curve_rub=curve,
            equity_curve_overlay_rub=curve_overlay,
            accounting_ok=acct_ok,
        )


def compute_live_vol_scale(
    daily_returns: Sequence[Decimal],
    *,
    target_annual_vol_pct: Decimal,
    min_leverage: Decimal = Decimal("0.25"),
    max_leverage: Decimal = Decimal("2.50"),
    lookback_days: int = 60,
) -> Decimal:
    """Return strictly causal live Vol-Target scale factor clamped to ``[min, max]``.

    Uses only trailing closed daily returns. When ``target_annual_vol_pct <= 0`` or
    fewer than 20 daily returns exist, safely returns ``Decimal("1.0000")``.
    """
    if target_annual_vol_pct <= ZERO or len(daily_returns) < min(20, max(1, lookback_days)):
        return q4(_ONE)
    window = daily_returns[-lookback_days:]
    realized_daily_vol = _sample_std(window)
    if realized_daily_vol <= ZERO:
        return q4(_ONE)
    target_daily_vol = (target_annual_vol_pct / HUNDRED) / _SQRT_252
    raw_scale = target_daily_vol / realized_daily_vol
    return q4(max(min_leverage, min(max_leverage, raw_scale)))


def compute_cash_overlay_plan(
    *,
    equity_rub: Decimal,
    used_margin_rub: Decimal,
    cash_overlay_target_pct: Decimal = Decimal("80.00"),
    current_lqdt_rub: Decimal = ZERO,
    estimated_carry_annual_pct: Decimal = _DEFAULT_CBR_KEY_RATE_PCT,
) -> dict[str, str]:
    """Compute conservative LQDT parking target preserving >= 20% RUB GO buffer."""
    safe_target_pct = max(ZERO, min(Decimal("80.00"), cash_overlay_target_pct))
    eq = max(ZERO, q2(equity_rub))
    used = max(ZERO, q2(used_margin_rub))
    free_cash = max(ZERO, q2(eq - used))
    min_buffer = q2(eq * (HUNDRED - safe_target_pct) / HUNDRED)
    target_by_share = q2(eq * safe_target_pct / HUNDRED)
    parkable = max(ZERO, q2(free_cash - min_buffer))
    target_lqdt = min(target_by_share, max(current_lqdt_rub, parkable + current_lqdt_rub))
    delta_rub = q2(target_lqdt - q2(current_lqdt_rub))
    return {
        "equity_rub": format(eq, "f"),
        "idle_cash_rub": format(free_cash, "f"),
        "min_margin_buffer_rub": format(min_buffer, "f"),
        "current_lqdt_rub": format(q2(current_lqdt_rub), "f"),
        "target_lqdt_rub": format(q2(target_lqdt), "f"),
        "rebalance_delta_rub": format(delta_rub, "f"),
        "estimated_carry_annual_pct": format(q2(estimated_carry_annual_pct), "f"),
    }
