"""Stage 18B pure Black-76 & Black-Scholes pricing, Greeks, and IV solver.

Transcendental functions (``exp``, ``log``, ``sqrt``, ``erf``) are strictly isolated
inside private float64 kernels; every public input and output monetary value is a
strict, quantized ``Decimal`` (no ``float`` or ``NaN`` leaks into domain or API layers).
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import field_validator

from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4
from src.domain.options import OptionType
from src.domain.risk_engine import parse_strict_decimal

PricingModel = Literal["BLACK_76", "BLACK_SCHOLES"]

ONE = Decimal("1")

_SQRT_2 = math.sqrt(2.0)
_SQRT_2PI = math.sqrt(2.0 * math.pi)
_DAYS_IN_YEAR = Decimal("365")
_DEFAULT_RISK_FREE_RATE = Decimal("0.14")
_MIN_SIGMA = 1e-6
_MAX_SIGMA = 5.0
_PRICE_TOL = 1e-7
_MAX_IV_ITERS = 64


def _q6(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.000001"))


def _safe_dec(value: float, quant: Decimal) -> Decimal:
    if not math.isfinite(value):
        return Decimal("0").quantize(quant)
    try:
        dec = Decimal(f"{value:.12f}")
    except InvalidOperation:
        return Decimal("0").quantize(quant)
    return dec.quantize(quant)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / _SQRT_2PI


def _bs_kernel(
    forward_or_spot: float,
    strike: float,
    t_years: float,
    r: float,
    q: float,
    sigma: float,
    option_type: OptionType,
    model: PricingModel,
) -> tuple[float, float, float, float, float, float]:
    """Return ``(price, delta, gamma, vega_1pct, theta_1d, rho_1pct)`` in float64."""
    discount = math.exp(-r * t_years)
    q_factor = discount if model == "BLACK_76" else math.exp(-q * t_years)
    sqrt_t = math.sqrt(t_years)
    denom = sigma * sqrt_t

    carry_rate = 0.0 if model == "BLACK_76" else (r - q)
    d1 = (math.log(forward_or_spot / strike) + (carry_rate + 0.5 * sigma * sigma) * t_years) / denom
    d2 = d1 - denom

    pdf_d1 = _norm_pdf(d1)
    if option_type == "CALL":
        nd1 = _norm_cdf(d1)
        nd2 = _norm_cdf(d2)
        price = q_factor * forward_or_spot * nd1 - discount * strike * nd2
        delta = q_factor * nd1
        if model == "BLACK_76":
            theta_annual = -discount * forward_or_spot * pdf_d1 * sigma / (2.0 * sqrt_t) + r * price
            rho_annual = -t_years * price
        else:
            theta_annual = (
                -q_factor * forward_or_spot * pdf_d1 * sigma / (2.0 * sqrt_t)
                - r * discount * strike * nd2
                + q * q_factor * forward_or_spot * nd1
            )
            rho_annual = strike * t_years * discount * nd2
    else:
        n_neg_d1 = _norm_cdf(-d1)
        n_neg_d2 = _norm_cdf(-d2)
        price = discount * strike * n_neg_d2 - q_factor * forward_or_spot * n_neg_d1
        delta = -q_factor * n_neg_d1
        if model == "BLACK_76":
            theta_annual = -discount * forward_or_spot * pdf_d1 * sigma / (2.0 * sqrt_t) + r * price
            rho_annual = -t_years * price
        else:
            theta_annual = (
                -q_factor * forward_or_spot * pdf_d1 * sigma / (2.0 * sqrt_t)
                + r * discount * strike * n_neg_d2
                - q * q_factor * forward_or_spot * n_neg_d1
            )
            rho_annual = -strike * t_years * discount * n_neg_d2

    gamma = q_factor * pdf_d1 / (forward_or_spot * denom)
    vega_1pct = q_factor * forward_or_spot * pdf_d1 * sqrt_t * 0.01
    theta_1d = theta_annual / 365.0
    rho_1pct = rho_annual * 0.01
    return max(0.0, price), delta, gamma, vega_1pct, theta_1d, rho_1pct


def _intrinsic_value_raw(
    underlying_price: Decimal,
    strike: Decimal,
    option_type: OptionType,
) -> Decimal:
    if option_type == "CALL":
        return max(ZERO, underlying_price - strike)
    return max(ZERO, strike - underlying_price)


def _discounted_bounds(
    f_val: float,
    k_val: float,
    t_years: float,
    r: float,
    q: float,
    option_type: OptionType,
    model: PricingModel,
) -> tuple[float, float]:
    disc_r = math.exp(-r * t_years)
    disc_q = disc_r if model == "BLACK_76" else math.exp(-q * t_years)
    if option_type == "CALL":
        lower = max(0.0, disc_q * f_val - disc_r * k_val)
        upper = disc_q * f_val
    else:
        lower = max(0.0, disc_r * k_val - disc_q * f_val)
        upper = disc_r * k_val
    return lower, upper


class OptionGreeks(DecimalModel):
    """Strict Decimal option Greeks per single underlying unit (quote units)."""

    delta: Decimal
    gamma: Decimal
    vega: Decimal
    theta: Decimal
    rho: Decimal

    @field_validator("delta", "gamma", "vega", "theta", "rho", mode="before")
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))


class OptionPricingResult(DecimalModel):
    """Full theoretical option valuation and Greeks in strict Decimal."""

    model: PricingModel
    theoretical_price: Decimal
    intrinsic_value: Decimal
    time_value: Decimal
    greeks: OptionGreeks
    implied_vol_pct: Decimal | None = None

    @field_validator(
        "theoretical_price",
        "intrinsic_value",
        "time_value",
        "implied_vol_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))


def days_to_years(dte_days: int | Decimal) -> Decimal:
    """Convert calendar days to expiry into annualized year fraction (``days / 365``)."""
    days = Decimal(str(dte_days)) if not isinstance(dte_days, Decimal) else dte_days
    if days <= ZERO:
        return ZERO
    return (days / _DAYS_IN_YEAR).quantize(Decimal("0.00000001"))


def price_option(
    *,
    underlying_price: Decimal,
    strike: Decimal,
    time_to_expiry_years: Decimal,
    volatility: Decimal,
    option_type: OptionType,
    risk_free_rate: Decimal = _DEFAULT_RISK_FREE_RATE,
    dividend_yield: Decimal = ZERO,
    model: PricingModel = "BLACK_76",
) -> OptionPricingResult:
    """Price a European/margined option with Black-76 (default) or Black-Scholes."""
    u_px = parse_strict_decimal(underlying_price, field_name="underlying_price")
    k_px = parse_strict_decimal(strike, field_name="strike")
    t_dec = parse_strict_decimal(time_to_expiry_years, field_name="time_to_expiry_years")
    vol_dec = parse_strict_decimal(volatility, field_name="volatility")
    r_dec = parse_strict_decimal(risk_free_rate, field_name="risk_free_rate")
    q_dec = parse_strict_decimal(dividend_yield, field_name="dividend_yield")

    if (
        u_px is None
        or k_px is None
        or t_dec is None
        or vol_dec is None
        or r_dec is None
        or q_dec is None
    ):
        raise ValueError("Параметры расчёта опциона не могут быть пустыми.")
    if u_px <= ZERO or k_px <= ZERO:
        raise ValueError("underlying_price и strike должны быть больше нуля.")

    intrinsic = q4(_intrinsic_value_raw(u_px, k_px, option_type))

    # Degenerate at-expiry or zero-volatility boundary.
    if t_dec <= ZERO or vol_dec <= ZERO:
        if t_dec <= ZERO:
            theo = intrinsic
            if option_type == "CALL":
                delta = ONE if u_px > k_px else ZERO
            else:
                delta = -ONE if u_px < k_px else ZERO
        else:
            f_val = float(u_px)
            k_val = float(k_px)
            t_val = float(t_dec)
            r_val = float(r_dec)
            q_val = float(q_dec)
            disc_r = math.exp(-r_val * t_val)
            disc_q = disc_r if model == "BLACK_76" else math.exp(-q_val * t_val)
            forward_disc = disc_q * f_val - disc_r * k_val
            if option_type == "CALL":
                theo = _safe_dec(max(0.0, forward_disc), Decimal("0.0001"))
                delta = _safe_dec(disc_q if forward_disc > 0 else 0.0, Decimal("0.0001"))
            else:
                theo = _safe_dec(max(0.0, -forward_disc), Decimal("0.0001"))
                delta = _safe_dec(-disc_q if forward_disc < 0 else 0.0, Decimal("0.0001"))
        return OptionPricingResult(
            model=model,
            theoretical_price=theo,
            intrinsic_value=intrinsic,
            time_value=q4(max(ZERO, theo - intrinsic)),
            greeks=OptionGreeks(
                delta=q4(delta),
                gamma=Decimal("0.000000"),
                vega=Decimal("0.0000"),
                theta=Decimal("0.0000"),
                rho=Decimal("0.0000"),
            ),
            implied_vol_pct=q2(max(ZERO, vol_dec * HUNDRED)),
        )

    sigma_f = min(_MAX_SIGMA, max(_MIN_SIGMA, float(vol_dec)))
    p, d, g, v, th, rh = _bs_kernel(
        float(u_px),
        float(k_px),
        float(t_dec),
        float(r_dec),
        float(q_dec),
        sigma_f,
        option_type,
        model,
    )
    theo = _safe_dec(p, Decimal("0.0001"))
    return OptionPricingResult(
        model=model,
        theoretical_price=theo,
        intrinsic_value=intrinsic,
        time_value=q4(max(ZERO, theo - intrinsic)),
        greeks=OptionGreeks(
            delta=_safe_dec(d, Decimal("0.0001")),
            gamma=_safe_dec(g, Decimal("0.000001")),
            vega=_safe_dec(v, Decimal("0.0001")),
            theta=_safe_dec(th, Decimal("0.0001")),
            rho=_safe_dec(rh, Decimal("0.0001")),
        ),
        implied_vol_pct=q2(vol_dec * HUNDRED),
    )


def solve_implied_volatility(
    *,
    market_price: Decimal,
    underlying_price: Decimal,
    strike: Decimal,
    time_to_expiry_years: Decimal,
    option_type: OptionType,
    risk_free_rate: Decimal = _DEFAULT_RISK_FREE_RATE,
    dividend_yield: Decimal = ZERO,
    model: PricingModel = "BLACK_76",
    min_iv: Decimal = Decimal("0.005"),
    max_iv: Decimal = Decimal("5.00"),
) -> Decimal | None:
    """Solve implied volatility via hybrid bisection + Newton-Raphson.

    Returns annualized decimal volatility (e.g. ``Decimal("0.2850")`` for ``28.50%``),
    or ``None`` when no valid solution exists (``T <= 0``, price below discounted
    intrinsic or above upper no-arbitrage bound).
    """
    mkt = parse_strict_decimal(market_price, field_name="market_price")
    u_px = parse_strict_decimal(underlying_price, field_name="underlying_price")
    k_px = parse_strict_decimal(strike, field_name="strike")
    t_dec = parse_strict_decimal(time_to_expiry_years, field_name="time_to_expiry_years")
    r_dec = parse_strict_decimal(risk_free_rate, field_name="risk_free_rate")
    q_dec = parse_strict_decimal(dividend_yield, field_name="dividend_yield")

    if (
        mkt is None
        or u_px is None
        or k_px is None
        or t_dec is None
        or r_dec is None
        or q_dec is None
    ):
        return None
    if mkt <= ZERO or u_px <= ZERO or k_px <= ZERO or t_dec <= ZERO:
        return None

    target = float(mkt)
    f_val = float(u_px)
    k_val = float(k_px)
    t_val = float(t_dec)
    r_val = float(r_dec)
    q_val = float(q_dec)

    if not all(math.isfinite(x) for x in (target, f_val, k_val, t_val, r_val, q_val)):
        return None

    lower, upper = _discounted_bounds(f_val, k_val, t_val, r_val, q_val, option_type, model)
    # Reject prices strictly below intrinsic (no arbitrage) or >= upper bound.
    tol_bound = max(_PRICE_TOL, target * 1e-6)
    if target <= lower - tol_bound or target >= upper + tol_bound:
        return None
    if abs(target - lower) <= tol_bound:
        return None

    lo = max(_MIN_SIGMA, float(min_iv))
    hi = min(_MAX_SIGMA, max(lo + 0.01, float(max_iv)))

    p_lo, *_ = _bs_kernel(f_val, k_val, t_val, r_val, q_val, lo, option_type, model)
    p_hi, *_ = _bs_kernel(f_val, k_val, t_val, r_val, q_val, hi, option_type, model)
    if target < p_lo:
        return None
    if target > p_hi:
        return None

    # Brenner-Subrahmanyam style initial guess clamped to bracket.
    guess = math.sqrt(2.0 * math.pi / max(t_val, 1e-4)) * (target / f_val)
    sigma = min(hi - 1e-5, max(lo + 1e-5, guess if math.isfinite(guess) else 0.30))

    price_tol = max(_PRICE_TOL, target * 1e-7)
    for _ in range(_MAX_IV_ITERS):
        price, _, _, vega_1pct, _, _ = _bs_kernel(
            f_val, k_val, t_val, r_val, q_val, sigma, option_type, model
        )
        diff = price - target
        if abs(diff) <= price_tol:
            return _safe_dec(sigma, Decimal("0.0001"))

        if diff > 0.0:
            hi = sigma
        else:
            lo = sigma

        if hi - lo <= 1e-7:
            return _safe_dec(0.5 * (lo + hi), Decimal("0.0001"))

        vega_abs = vega_1pct * 100.0
        newton_ok = False
        if math.isfinite(vega_abs) and vega_abs > 1e-9:
            candidate = sigma - diff / vega_abs
            if lo < candidate < hi and math.isfinite(candidate):
                sigma = candidate
                newton_ok = True
        if not newton_ok:
            sigma = 0.5 * (lo + hi)

    return _safe_dec(0.5 * (lo + hi), Decimal("0.0001"))
