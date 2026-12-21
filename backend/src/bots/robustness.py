"""Stage 17G anti-overfitting validation engine (strict Decimal financial outputs).

Provides deterministic, reproducible statistical robustness checks for trading
portfolios without introducing heavy runtime dependencies:

1. :func:`compute_yearly_breakdown` — calendar-year performance, Stress 2x,
   Max DD, Sharpe, and profit concentration (``max_year_share_pct > 60%`` risk).
2. :func:`compute_deflated_sharpe_ratio` — Bailey & Lopez de Prado (2014)
   Deflated Sharpe Ratio accounting for skewness, kurtosis, sample length, and
   multiple testing across ``n_trials``.
3. :func:`run_block_bootstrap` — deterministic circular block-bootstrap Monte
   Carlo (default ``1 000`` runs, block size ``10``, ``seed=42``) preserving
   volatility clustering and autocorrelation.
4. :func:`evaluate_parameter_plateau` — summary diagnostics for ``±20%``
   parameter neighborhood stability checks.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field

from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4

_ONE = Decimal("1")
_DAYS_252 = Decimal("252")
_SQRT_252 = _DAYS_252.sqrt()
_EULER_GAMMA = 0.5772156649015329
_DEFAULT_CBR_KEY_RATE_PCT = Decimal("14.00")

DsrVerdict = Literal["ROBUST", "MODERATE", "OVERFIT_RISK"]
PlateauVerdict = Literal["ROBUST_PLATEAU", "MODERATE_PLATEAU", "FRAGILE_PEAK"]


def _norm_cdf(x: float) -> float:
    """Standard normal CDF via ``math.erfc``."""
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF (Peter Acklam rational approximation, err < 1.15e-9)."""
    if p <= 0.0:
        return -10.0
    if p >= 1.0:
        return 10.0

    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low

    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
            * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(
        (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
        / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    )


def _sample_std_dec(values: Sequence[Decimal]) -> Decimal:
    n = len(values)
    if n < 2:
        return ZERO
    mean = sum(values, ZERO) / Decimal(n)
    var = sum(((x - mean) * (x - mean) for x in values), ZERO) / Decimal(n - 1)
    return var.sqrt() if var > ZERO else ZERO


def _max_dd_pct_dec(curve: Sequence[Decimal]) -> Decimal:
    if not curve:
        return ZERO
    peak = curve[0]
    max_dd = ZERO
    for eq in curve:
        if eq > peak:
            peak = eq
        if peak > ZERO:
            dd = ((peak - eq) / peak) * HUNDRED
            if dd > max_dd:
                max_dd = dd
    return q2(max_dd)


def _percentile_sorted(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


# ---------------------------------------------------------------------------
# 1. Calendar-Year Breakdown
# ---------------------------------------------------------------------------


class YearlyMetrics(DecimalModel):
    """Per-calendar-year performance metrics for a daily portfolio stream."""

    year: int
    trading_days: int
    raw_pnl_rub: Decimal
    raw_return_pct: Decimal
    overlay_return_pct: Decimal
    stress2x_raw_return_pct: Decimal | None = None
    max_dd_pct: Decimal
    sharpe: Decimal | None = None
    share_of_total_profit_pct: Decimal | None = None


class YearlyBreakdownReport(DecimalModel):
    """Aggregate calendar-year breakdown with single-year concentration check."""

    years: list[YearlyMetrics] = Field(default_factory=list)
    total_years: int = 0
    positive_years_count: int = 0
    max_year_share_pct: Decimal | None = None
    concentration_risk: bool = False


def compute_yearly_breakdown(
    dates: Sequence[str],
    daily_pnls: Sequence[Decimal],
    *,
    initial_capital_rub: Decimal,
    overlay_daily_returns: Mapping[str, Decimal] | None = None,
    overlay_share: Decimal = Decimal("0.80"),
    stress2x_daily_pnls: Sequence[Decimal] | None = None,
    concentration_threshold_pct: Decimal = Decimal("60.00"),
) -> YearlyBreakdownReport:
    """Compute honest calendar-year return, Stress 2x, DD, Sharpe, and profit share."""
    n = len(dates)
    if n == 0 or len(daily_pnls) != n or initial_capital_rub <= ZERO:
        return YearlyBreakdownReport()
    if stress2x_daily_pnls is not None and len(stress2x_daily_pnls) != n:
        raise ValueError("stress2x_daily_pnls должен совпадать по длине с dates.")

    # Maintain running equity curves across year boundaries (continuous compounding).
    raw_eq = q2(initial_capital_rub)
    ov_eq = q2(initial_capital_rub)
    s2x_eq = q2(initial_capital_rub)

    grouped: dict[int, list[int]] = {}
    for idx, d_str in enumerate(dates):
        yr = date.fromisoformat(d_str[:10]).year
        grouped.setdefault(yr, []).append(idx)

    total_raw_pnl = sum(daily_pnls, ZERO)
    yearly_rows: list[YearlyMetrics] = []

    for yr in sorted(grouped):
        idxs = grouped[yr]
        yr_raw_start = raw_eq
        yr_ov_start = ov_eq
        yr_s2x_start = s2x_eq

        yr_curve = [yr_raw_start]
        yr_rets: list[Decimal] = []
        yr_pnl = ZERO

        for i in idxs:
            d_str = dates[i]
            pnl = q2(daily_pnls[i])
            prev_raw = raw_eq
            raw_eq = q2(raw_eq + pnl)
            yr_pnl = q2(yr_pnl + pnl)
            yr_curve.append(raw_eq)
            yr_rets.append((pnl / prev_raw) if prev_raw > ZERO else ZERO)

            mmf_r = overlay_daily_returns.get(d_str, ZERO) if overlay_daily_returns else ZERO
            ov_gain = q2(ov_eq * overlay_share * mmf_r) if overlay_share > ZERO else ZERO
            ov_eq = q2(ov_eq + pnl + ov_gain)

            if stress2x_daily_pnls is not None:
                s2x_eq = q2(s2x_eq + q2(stress2x_daily_pnls[i]))

        raw_ret_pct = (
            q2(((raw_eq - yr_raw_start) / yr_raw_start) * HUNDRED) if yr_raw_start > ZERO else ZERO
        )
        ov_ret_pct = (
            q2(((ov_eq - yr_ov_start) / yr_ov_start) * HUNDRED) if yr_ov_start > ZERO else ZERO
        )
        s2x_ret_pct: Decimal | None = None
        if stress2x_daily_pnls is not None:
            s2x_ret_pct = (
                q2(((s2x_eq - yr_s2x_start) / yr_s2x_start) * HUNDRED)
                if yr_s2x_start > ZERO
                else ZERO
            )
        yr_dd = _max_dd_pct_dec(yr_curve)
        std = _sample_std_dec(yr_rets)
        sharpe: Decimal | None = None
        if std > ZERO and len(yr_rets) >= 2:
            mean = sum(yr_rets, ZERO) / Decimal(len(yr_rets))
            sharpe = q2((mean / std) * _SQRT_252)

        share_pct: Decimal | None = None
        if total_raw_pnl > ZERO:
            share_pct = q2((yr_pnl / total_raw_pnl) * HUNDRED)

        yearly_rows.append(
            YearlyMetrics(
                year=yr,
                trading_days=len(idxs),
                raw_pnl_rub=yr_pnl,
                raw_return_pct=raw_ret_pct,
                overlay_return_pct=ov_ret_pct,
                stress2x_raw_return_pct=s2x_ret_pct,
                max_dd_pct=yr_dd,
                sharpe=sharpe,
                share_of_total_profit_pct=share_pct,
            )
        )

    shares = [
        y.share_of_total_profit_pct for y in yearly_rows if y.share_of_total_profit_pct is not None
    ]
    max_share = max(shares) if shares else None
    concentration_risk = max_share is not None and max_share > concentration_threshold_pct
    positive_years = sum(1 for y in yearly_rows if y.raw_return_pct > ZERO)

    return YearlyBreakdownReport(
        years=yearly_rows,
        total_years=len(yearly_rows),
        positive_years_count=positive_years,
        max_year_share_pct=max_share,
        concentration_risk=concentration_risk,
    )


# ---------------------------------------------------------------------------
# 2. Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014)
# ---------------------------------------------------------------------------


class DeflatedSharpeResult(DecimalModel):
    """Deflated Sharpe Ratio adjusted for non-normality and multiple testing."""

    n_trials: int
    observations: int
    daily_sharpe: Decimal
    annualized_sharpe: Decimal
    skewness: Decimal
    kurtosis: Decimal
    expected_max_daily_sharpe: Decimal
    expected_max_annual_sharpe: Decimal
    z_stat: Decimal
    dsr_prob: Decimal
    verdict: DsrVerdict


def _sample_moments(returns: Sequence[float]) -> tuple[float, float, float, float]:
    """Return ``(mean, std, skewness, pearson_kurtosis)`` for a return stream."""
    n = len(returns)
    if n < 2:
        return 0.0, 0.0, 0.0, 3.0
    mean = sum(returns) / n
    var = sum((r - mean) ** 2 for r in returns) / (n - 1)
    std = math.sqrt(var) if var > 0.0 else 0.0
    if std <= 0.0:
        return mean, 0.0, 0.0, 3.0
    m3 = sum(((r - mean) / std) ** 3 for r in returns) / n
    m4 = sum(((r - mean) / std) ** 4 for r in returns) / n
    return mean, std, m3, m4


def compute_deflated_sharpe_ratio(
    daily_returns: Sequence[Decimal],
    *,
    n_trials: int = 60,
    skewness: Decimal | None = None,
    kurtosis: Decimal | None = None,
    trial_sharpe_std: Decimal | None = None,
) -> DeflatedSharpeResult:
    """Compute Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio (DSR).

    Parameters
    ----------
    daily_returns:
        Daily simple returns as ``Decimal`` values (e.g. ``Decimal("0.005")``).
    n_trials:
        Honest count of tested strategies/parameter variants (default ``60``).
        Increasing ``n_trials`` strictly increases ``expected_max_daily_sharpe``
        and strictly lowers ``dsr_prob``.
    skewness / kurtosis:
        Optional sample skewness and Pearson kurtosis (normal = ``3.0``). When
        omitted, computed directly from ``daily_returns``.
    trial_sharpe_std:
        Optional cross-trial standard deviation of *daily* Sharpe ratios. When
        omitted, uses the conservative null sampling std ``1 / sqrt(T - 1)``.
    """
    n_obs = len(daily_returns)
    trials = max(1, int(n_trials))
    if n_obs < 3:
        return DeflatedSharpeResult(
            n_trials=trials,
            observations=n_obs,
            daily_sharpe=ZERO,
            annualized_sharpe=ZERO,
            skewness=ZERO,
            kurtosis=Decimal("3.00"),
            expected_max_daily_sharpe=ZERO,
            expected_max_annual_sharpe=ZERO,
            z_stat=ZERO,
            dsr_prob=Decimal("0.5000"),
            verdict="OVERFIT_RISK",
        )

    floats = [float(r) for r in daily_returns]
    mean, std, auto_skew, auto_kurt = _sample_moments(floats)
    sr_daily = (mean / std) if std > 0.0 else 0.0
    sr_ann = sr_daily * math.sqrt(252.0)

    sk = float(skewness) if skewness is not None else auto_skew
    kt = float(kurtosis) if kurtosis is not None else auto_kurt

    # Expected maximum Sharpe across `n_trials` independent zero-edge trials.
    std_sr = (
        float(trial_sharpe_std)
        if trial_sharpe_std is not None and trial_sharpe_std > ZERO
        else (1.0 / math.sqrt(n_obs - 1))
    )
    if trials <= 1:
        sr_star = 0.0
    else:
        z1 = _norm_ppf(1.0 - 1.0 / trials)
        z2 = _norm_ppf(1.0 - 1.0 / (trials * math.e))
        sr_star = std_sr * ((1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2)

    denom_var = 1.0 - sk * sr_daily + ((kt - 1.0) / 4.0) * (sr_daily * sr_daily)
    denom_var = max(1e-6, denom_var)
    z_stat = ((sr_daily - sr_star) * math.sqrt(n_obs - 1)) / math.sqrt(denom_var)
    prob = _norm_cdf(z_stat)
    prob_dec = q4(Decimal(f"{prob:.8f}"))

    if prob_dec >= Decimal("0.90"):
        verdict: DsrVerdict = "ROBUST"
    elif prob_dec >= Decimal("0.75"):
        verdict = "MODERATE"
    else:
        verdict = "OVERFIT_RISK"

    return DeflatedSharpeResult(
        n_trials=trials,
        observations=n_obs,
        daily_sharpe=q4(Decimal(f"{sr_daily:.8f}")),
        annualized_sharpe=q2(Decimal(f"{sr_ann:.8f}")),
        skewness=q2(Decimal(f"{sk:.6f}")),
        kurtosis=q2(Decimal(f"{kt:.6f}")),
        expected_max_daily_sharpe=q4(Decimal(f"{sr_star:.8f}")),
        expected_max_annual_sharpe=q2(Decimal(f"{sr_star * math.sqrt(252.0):.8f}")),
        z_stat=q2(Decimal(f"{z_stat:.6f}")),
        dsr_prob=prob_dec,
        verdict=verdict,
    )


# ---------------------------------------------------------------------------
# 3. Deterministic Circular Block-Bootstrap Monte Carlo
# ---------------------------------------------------------------------------


class BlockBootstrapResult(DecimalModel):
    """Summary distribution from circular block-bootstrap Monte Carlo."""

    n_simulations: int
    block_size: int
    seed: int
    observations: int
    cbr_key_rate_pct: Decimal
    prob_raw_cagr_pos_pct: Decimal
    prob_overlay_gt_cbr_pct: Decimal
    prob_stress2x_pos_pct: Decimal | None = None
    median_raw_cagr_pct: Decimal
    p05_raw_cagr_pct: Decimal
    median_overlay_cagr_pct: Decimal
    median_stress2x_cagr_pct: Decimal | None = None
    median_max_dd_pct: Decimal
    p95_max_dd_pct: Decimal
    worst_max_dd_pct: Decimal


def run_block_bootstrap(
    daily_returns: Sequence[Decimal],
    *,
    overlay_daily_returns: Sequence[Decimal] | None = None,
    stress2x_daily_returns: Sequence[Decimal] | None = None,
    overlay_share: Decimal = Decimal("0.80"),
    cbr_key_rate_pct: Decimal = _DEFAULT_CBR_KEY_RATE_PCT,
    n_simulations: int = 1000,
    block_size: int = 10,
    seed: int = 42,
) -> BlockBootstrapResult:
    """Run deterministic circular block-bootstrap preserving volatility clustering.

    Co-samples ``daily_returns``, ``overlay_daily_returns``, and
    ``stress2x_daily_returns`` using identical block indices so cross-series
    alignment and autocorrelation are preserved on every simulated path.
    """
    n = len(daily_returns)
    if n == 0 or n_simulations < 1:
        return BlockBootstrapResult(
            n_simulations=max(0, n_simulations),
            block_size=max(1, block_size),
            seed=seed,
            observations=n,
            cbr_key_rate_pct=q2(cbr_key_rate_pct),
            prob_raw_cagr_pos_pct=ZERO,
            prob_overlay_gt_cbr_pct=ZERO,
            prob_stress2x_pos_pct=ZERO if stress2x_daily_returns is not None else None,
            median_raw_cagr_pct=ZERO,
            p05_raw_cagr_pct=ZERO,
            median_overlay_cagr_pct=ZERO,
            median_stress2x_cagr_pct=ZERO if stress2x_daily_returns is not None else None,
            median_max_dd_pct=ZERO,
            p95_max_dd_pct=ZERO,
            worst_max_dd_pct=ZERO,
        )

    if overlay_daily_returns is not None and len(overlay_daily_returns) != n:
        raise ValueError("overlay_daily_returns должен совпадать по длине с daily_returns.")
    if stress2x_daily_returns is not None and len(stress2x_daily_returns) != n:
        raise ValueError("stress2x_daily_returns должен совпадать по длине с daily_returns.")

    rng = random.Random(seed)
    blk = max(1, min(block_size, n))
    raw_f = [float(r) for r in daily_returns]
    ov_f = (
        [float(r) for r in overlay_daily_returns]
        if overlay_daily_returns is not None
        else [0.0] * n
    )
    ov_share_f = float(overlay_share)
    s2x_f = (
        [float(r) for r in stress2x_daily_returns] if stress2x_daily_returns is not None else None
    )
    cbr_f = float(cbr_key_rate_pct)
    years = max(0.01, n / 252.0)

    raw_cagrs: list[float] = []
    ov_cagrs: list[float] = []
    s2x_cagrs: list[float] = []
    max_dds: list[float] = []

    raw_pos_count = 0
    ov_gt_cbr_count = 0
    s2x_pos_count = 0

    for _ in range(n_simulations):
        eq_raw = 1.0
        eq_ov = 1.0
        eq_s2x = 1.0
        peak_raw = 1.0
        max_dd = 0.0
        taken = 0

        while taken < n:
            start = rng.randrange(n)
            take = min(blk, n - taken)
            for offset in range(take):
                idx = (start + offset) % n
                r = raw_f[idx]
                eq_raw *= max(1e-6, 1.0 + r)
                if eq_raw > peak_raw:
                    peak_raw = eq_raw
                dd = (peak_raw - eq_raw) / peak_raw
                if dd > max_dd:
                    max_dd = dd

                r_ov = r + ov_share_f * ov_f[idx]
                eq_ov *= max(1e-6, 1.0 + r_ov)

                if s2x_f is not None:
                    eq_s2x *= max(1e-6, 1.0 + s2x_f[idx])
            taken += take

        raw_cagr = (eq_raw ** (1.0 / years) - 1.0) * 100.0
        ov_cagr = (eq_ov ** (1.0 / years) - 1.0) * 100.0
        raw_cagrs.append(raw_cagr)
        ov_cagrs.append(ov_cagr)
        max_dds.append(max_dd * 100.0)

        if raw_cagr > 0.0:
            raw_pos_count += 1
        if ov_cagr > cbr_f:
            ov_gt_cbr_count += 1

        if s2x_f is not None:
            s2x_cagr = (eq_s2x ** (1.0 / years) - 1.0) * 100.0
            s2x_cagrs.append(s2x_cagr)
            if s2x_cagr > 0.0:
                s2x_pos_count += 1

    raw_cagrs.sort()
    ov_cagrs.sort()
    max_dds.sort()
    s2x_cagrs.sort()

    sim_dec = Decimal(n_simulations)
    return BlockBootstrapResult(
        n_simulations=n_simulations,
        block_size=blk,
        seed=seed,
        observations=n,
        cbr_key_rate_pct=q2(cbr_key_rate_pct),
        prob_raw_cagr_pos_pct=q2((Decimal(raw_pos_count) / sim_dec) * HUNDRED),
        prob_overlay_gt_cbr_pct=q2((Decimal(ov_gt_cbr_count) / sim_dec) * HUNDRED),
        prob_stress2x_pos_pct=(
            q2((Decimal(s2x_pos_count) / sim_dec) * HUNDRED) if s2x_f is not None else None
        ),
        median_raw_cagr_pct=q2(Decimal(f"{_percentile_sorted(raw_cagrs, 50.0):.6f}")),
        p05_raw_cagr_pct=q2(Decimal(f"{_percentile_sorted(raw_cagrs, 5.0):.6f}")),
        median_overlay_cagr_pct=q2(Decimal(f"{_percentile_sorted(ov_cagrs, 50.0):.6f}")),
        median_stress2x_cagr_pct=(
            q2(Decimal(f"{_percentile_sorted(s2x_cagrs, 50.0):.6f}")) if s2x_f is not None else None
        ),
        median_max_dd_pct=q2(Decimal(f"{_percentile_sorted(max_dds, 50.0):.6f}")),
        p95_max_dd_pct=q2(Decimal(f"{_percentile_sorted(max_dds, 95.0):.6f}")),
        worst_max_dd_pct=q2(Decimal(f"{max_dds[-1]:.6f}")),
    )


# ---------------------------------------------------------------------------
# 4. Parameter Plateau Stability Check (±20%)
# ---------------------------------------------------------------------------


class PlateauPoint(DecimalModel):
    """One point in a ±20% parameter plateau stability sweep."""

    label: str
    param_name: str
    param_value: str
    sharpe: Decimal | None = None
    daily_t_stat: Decimal | None = None
    raw_cagr_pct: Decimal
    overlay_cagr_pct: Decimal
    stress2x_raw_cagr_pct: Decimal
    max_dd_pct: Decimal


class ParameterPlateauReport(DecimalModel):
    """Summary stability diagnostics across ``±20%`` parameter neighbors."""

    points: list[PlateauPoint] = Field(default_factory=list)
    total_points: int = 0
    profitable_stress2x_count: int = 0
    min_sharpe: Decimal | None = None
    max_sharpe: Decimal | None = None
    sharpe_spread: Decimal | None = None
    min_daily_t: Decimal | None = None
    max_daily_t: Decimal | None = None
    min_stress2x_cagr_pct: Decimal = ZERO
    max_stress2x_cagr_pct: Decimal = ZERO
    all_stress2x_positive: bool = False
    plateau_verdict: PlateauVerdict = "FRAGILE_PEAK"


def evaluate_parameter_plateau(points: Sequence[PlateauPoint]) -> ParameterPlateauReport:
    """Summarize parameter plateau robustness across a grid of ±20% neighbors."""
    if not points:
        return ParameterPlateauReport()

    sharpes = [p.sharpe for p in points if p.sharpe is not None]
    dts = [p.daily_t_stat for p in points if p.daily_t_stat is not None]
    s2x_vals = [p.stress2x_raw_cagr_pct for p in points]
    prof_s2x = sum(1 for v in s2x_vals if v > ZERO)
    strong_dt = sum(1 for t in dts if t >= Decimal("1.50"))
    all_pos = prof_s2x == len(points)
    min_sh = min(sharpes) if sharpes else None
    max_sh = max(sharpes) if sharpes else None
    spread = q2(max_sh - min_sh) if (min_sh is not None and max_sh is not None) else None

    if all_pos and len(dts) > 0 and (strong_dt / len(dts)) >= 0.75:
        verdict: PlateauVerdict = "ROBUST_PLATEAU"
    elif (prof_s2x / len(points)) >= 0.75:
        verdict = "MODERATE_PLATEAU"
    else:
        verdict = "FRAGILE_PEAK"

    return ParameterPlateauReport(
        points=list(points),
        total_points=len(points),
        profitable_stress2x_count=prof_s2x,
        min_sharpe=min_sh,
        max_sharpe=max_sh,
        sharpe_spread=spread,
        min_daily_t=min(dts) if dts else None,
        max_daily_t=max(dts) if dts else None,
        min_stress2x_cagr_pct=min(s2x_vals),
        max_stress2x_cagr_pct=max(s2x_vals),
        all_stress2x_positive=all_pos,
        plateau_verdict=verdict,
    )
