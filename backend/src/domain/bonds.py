"""Pure Decimal Russian bond (OFZ / corporate / floater) domain models and yield math."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Literal

from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4

KEY_RATE_PCT = Decimal("14.00")
NKD_TAX_RATE = Decimal("0.13")
DAYS_IN_YEAR = Decimal("365")
DEFAULT_BOND_COMMISSION_PCT = Decimal("0.05")
ONE = Decimal("1")

BondType = Literal["OFZ", "CORP", "FLOATER"]
CreditTier = Literal["AAA", "AA", "A", "VDO"]
BondBoard = Literal["TQOB", "TQCB"]


class BondSnapshot(DecimalModel):
    """Point-in-time snapshot of a Russian bond (OFZ, corporate, or floater)."""

    secid: str
    isin: str
    name: str
    short_name: str
    bond_type: BondType
    credit_tier: CreditTier
    board: BondBoard
    price_pct: Decimal
    face_value_rub: Decimal
    accrued_interest_rub: Decimal
    dirty_price_rub: Decimal
    coupon_value_rub: Decimal
    coupon_rate_pct: Decimal
    coupon_period_days: int
    next_coupon_date: date | None = None
    maturity_date: date | None = None
    years_to_maturity: Decimal
    ytm_pct: Decimal
    duration_years: Decimal
    spread_to_key_rate_bps: int
    turnover_rub: Decimal
    updated_at: datetime


class BondPurchaseCalc(DecimalModel):
    """Exact Decimal cost, coupon tax, and yield breakdown for buying bond lots."""

    secid: str
    name: str
    lots: int
    face_value_rub: Decimal
    price_pct: Decimal
    clean_price_rub: Decimal
    accrued_interest_rub: Decimal
    commission_pct: Decimal
    clean_cost_rub: Decimal
    accrued_interest_total_rub: Decimal
    commission_rub: Decimal
    total_debit_rub: Decimal
    annual_coupon_rub: Decimal
    tax_13_rub: Decimal
    net_annual_coupon_rub: Decimal
    current_yield_pct: Decimal
    ytm_pct: Decimal
    years_to_maturity: Decimal


def parse_decimal_safe(value: object, default: Decimal = ZERO) -> Decimal:
    """Convert raw numeric/string input to a finite Decimal, returning ``default`` on failure."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, Decimal):
        return value if value.is_finite() else default
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return default
    return dec if dec.is_finite() else default


def _dec_pow(base: Decimal, exp: Decimal) -> Decimal:
    """Compute ``base ** exp`` accurately for positive Decimal values."""
    if base <= ZERO:
        return ZERO
    if exp == ZERO:
        return ONE
    with localcontext() as ctx:
        ctx.prec = 28
        return (exp * base.ln()).exp()


def compute_clean_price_rub(price_pct: Decimal, face_value_rub: Decimal) -> Decimal:
    """Compute clean bond price in RUB from percent of face value."""
    return q2(face_value_rub * price_pct / HUNDRED)


def compute_dirty_price_rub(
    price_pct: Decimal,
    face_value_rub: Decimal,
    accrued_interest_rub: Decimal,
) -> Decimal:
    """Compute dirty bond price in RUB (clean price + accrued interest / НКД)."""
    return q2(compute_clean_price_rub(price_pct, face_value_rub) + accrued_interest_rub)


def compute_years_to_maturity(
    maturity_date: date | None,
    as_of: date | None = None,
) -> Decimal:
    """Compute remaining years to maturity using ACT/365 in strict Decimal."""
    if maturity_date is None:
        return ZERO
    ref_date = as_of or date.today()
    days = (maturity_date - ref_date).days
    if days <= 0:
        return ZERO
    return q4(Decimal(days) / DAYS_IN_YEAR)


def compute_spread_to_key_rate_bps(
    ytm_pct: Decimal,
    key_rate_pct: Decimal = KEY_RATE_PCT,
) -> int:
    """Return YTM spread over the CBR key rate in integer basis points."""
    spread_bps = ((ytm_pct - key_rate_pct) * HUNDRED).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_UP,
    )
    return int(spread_bps)


def _effective_coupon_value(
    face_value_rub: Decimal,
    coupon_rate_pct: Decimal,
    coupon_period_days: int,
    coupon_value_rub: Decimal,
) -> Decimal:
    if coupon_value_rub > ZERO:
        return coupon_value_rub
    if face_value_rub <= ZERO or coupon_rate_pct <= ZERO or coupon_period_days <= 0:
        return ZERO
    return q2(
        face_value_rub * coupon_rate_pct / HUNDRED * Decimal(coupon_period_days) / DAYS_IN_YEAR
    )


def _build_cashflows(
    face_value_rub: Decimal,
    coupon_value_rub: Decimal,
    coupon_period_days: int,
    years_to_maturity: Decimal,
) -> list[tuple[Decimal, Decimal]]:
    """Generate ``(time_in_years, cashflow_rub)`` schedule up to maturity."""
    if years_to_maturity <= ZERO or face_value_rub <= ZERO:
        return []
    period_years = (
        Decimal(coupon_period_days) / DAYS_IN_YEAR if coupon_period_days > 0 else Decimal("0.5")
    )
    if period_years <= ZERO:
        period_years = Decimal("0.5")

    flows: list[tuple[Decimal, Decimal]] = []
    # Cap iteration count for ultra-long or perpetual bonds to keep math bounded.
    max_periods = 160
    t = years_to_maturity
    count = 0
    while t > ZERO and count < max_periods:
        cf = coupon_value_rub + (face_value_rub if count == 0 else ZERO)
        flows.append((t, cf))
        t -= period_years
        count += 1
    flows.reverse()
    return flows


def compute_approx_ytm_pct(
    price_pct: Decimal,
    face_value_rub: Decimal,
    coupon_rate_pct: Decimal,
    years_to_maturity: Decimal,
    accrued_interest_rub: Decimal = ZERO,
    coupon_period_days: int = 182,
    coupon_value_rub: Decimal = ZERO,
) -> Decimal:
    """Compute effective annual YTM (%) via pure Decimal Newton-Raphson over cashflows."""
    clean_rub = compute_clean_price_rub(price_pct, face_value_rub)
    dirty_rub = clean_rub + accrued_interest_rub
    if dirty_rub <= ZERO or face_value_rub <= ZERO:
        return ZERO
    if years_to_maturity <= Decimal("0.01"):
        return q2(coupon_rate_pct) if coupon_rate_pct > ZERO else ZERO

    eff_coupon = _effective_coupon_value(
        face_value_rub,
        coupon_rate_pct,
        coupon_period_days,
        coupon_value_rub,
    )
    flows = _build_cashflows(face_value_rub, eff_coupon, coupon_period_days, years_to_maturity)
    if not flows:
        annual_coupon = face_value_rub * coupon_rate_pct / HUNDRED
        avg_price = (face_value_rub + dirty_rub) / Decimal("2")
        approx = (annual_coupon + (face_value_rub - dirty_rub) / years_to_maturity) / avg_price
        return q2(approx * HUNDRED)

    with localcontext() as ctx:
        ctx.prec = 28
        annual_coupon = (
            eff_coupon * DAYS_IN_YEAR / Decimal(coupon_period_days)
            if coupon_period_days > 0
            else face_value_rub * coupon_rate_pct / HUNDRED
        )
        avg_price = (face_value_rub + dirty_rub) / Decimal("2")
        y = (annual_coupon + (face_value_rub - dirty_rub) / years_to_maturity) / avg_price
        if y <= Decimal("-0.5"):
            y = Decimal("0.05")
        elif y > Decimal("2.0"):
            y = Decimal("0.30")

        for _ in range(30):
            one_plus_y = ONE + y
            if one_plus_y <= Decimal("0.05"):
                break
            pv = ZERO
            dpv = ZERO
            for t_yr, cf in flows:
                discount = _dec_pow(one_plus_y, t_yr)
                if discount <= ZERO:
                    continue
                pv_i = cf / discount
                pv += pv_i
                dpv -= t_yr * pv_i / one_plus_y
            diff = pv - dirty_rub
            if abs(diff) < Decimal("0.0001") or dpv == ZERO:
                break
            step = diff / dpv
            # Dampen large steps to prevent oscillation on deep-discount VDO bonds.
            if step > Decimal("0.20"):
                step = Decimal("0.20")
            elif step < Decimal("-0.20"):
                step = Decimal("-0.20")
            y -= step
            if y < Decimal("-0.50"):
                y = Decimal("-0.50")
            elif y > Decimal("3.00"):
                y = Decimal("3.00")

        return q2(y * HUNDRED)


def compute_macaulay_duration_years(
    price_pct: Decimal,
    face_value_rub: Decimal,
    coupon_value_rub: Decimal,
    coupon_period_days: int,
    ytm_pct: Decimal,
    years_to_maturity: Decimal,
    accrued_interest_rub: Decimal = ZERO,
    coupon_rate_pct: Decimal = ZERO,
) -> Decimal:
    """Compute Macaulay duration in years using strict Decimal discounted cashflows."""
    if years_to_maturity <= ZERO or face_value_rub <= ZERO:
        return ZERO
    eff_coupon = _effective_coupon_value(
        face_value_rub,
        coupon_rate_pct,
        coupon_period_days,
        coupon_value_rub,
    )
    flows = _build_cashflows(face_value_rub, eff_coupon, coupon_period_days, years_to_maturity)
    if not flows:
        return q2(years_to_maturity)

    rate = ytm_pct / HUNDRED
    if rate <= Decimal("-0.90"):
        rate = ZERO

    with localcontext() as ctx:
        ctx.prec = 28
        one_plus_y = ONE + rate
        weighted_sum = ZERO
        total_pv = ZERO
        for t_yr, cf in flows:
            discount = _dec_pow(one_plus_y, t_yr)
            if discount <= ZERO:
                continue
            pv_i = cf / discount
            total_pv += pv_i
            weighted_sum += t_yr * pv_i
        if total_pv <= ZERO:
            dirty_rub = compute_dirty_price_rub(price_pct, face_value_rub, accrued_interest_rub)
            return q2(years_to_maturity) if dirty_rub > ZERO else ZERO
        return q2(weighted_sum / total_pv)


def calculate_bond_purchase(
    bond: BondSnapshot,
    lots: int,
    commission_pct: Decimal = DEFAULT_BOND_COMMISSION_PCT,
) -> BondPurchaseCalc:
    """Calculate exact Decimal purchase cost, annual coupon, 13% tax, and yields."""
    if isinstance(lots, bool) or lots < 1:
        raise ValueError("Количество лотов должно быть целым числом >= 1.")
    if commission_pct < ZERO or commission_pct >= Decimal("10"):
        raise ValueError("Комиссия должна быть в диапазоне [0; 10)%.")

    lots_dec = Decimal(lots)
    clean_price_rub = compute_clean_price_rub(bond.price_pct, bond.face_value_rub)
    clean_cost_rub = q2(clean_price_rub * lots_dec)
    accrued_interest_total_rub = q2(bond.accrued_interest_rub * lots_dec)
    gross_cost_rub = clean_cost_rub + accrued_interest_total_rub
    commission_rub = q2(gross_cost_rub * commission_pct / HUNDRED)
    total_debit_rub = q2(gross_cost_rub + commission_rub)

    if bond.coupon_value_rub > ZERO and bond.coupon_period_days > 0:
        annual_coupon_per_bond = (
            bond.coupon_value_rub * DAYS_IN_YEAR / Decimal(bond.coupon_period_days)
        )
    else:
        annual_coupon_per_bond = bond.face_value_rub * bond.coupon_rate_pct / HUNDRED

    annual_coupon_rub = q2(annual_coupon_per_bond * lots_dec)
    tax_13_rub = q2(annual_coupon_rub * NKD_TAX_RATE)
    net_annual_coupon_rub = q2(annual_coupon_rub - tax_13_rub)
    current_yield_pct = (
        q2(annual_coupon_rub / clean_cost_rub * HUNDRED) if clean_cost_rub > ZERO else ZERO
    )

    return BondPurchaseCalc(
        secid=bond.secid,
        name=bond.name,
        lots=lots,
        face_value_rub=q2(bond.face_value_rub),
        price_pct=q2(bond.price_pct),
        clean_price_rub=clean_price_rub,
        accrued_interest_rub=q2(bond.accrued_interest_rub),
        commission_pct=q4(commission_pct)
        if commission_pct != q2(commission_pct)
        else q2(commission_pct),
        clean_cost_rub=clean_cost_rub,
        accrued_interest_total_rub=accrued_interest_total_rub,
        commission_rub=commission_rub,
        total_debit_rub=total_debit_rub,
        annual_coupon_rub=annual_coupon_rub,
        tax_13_rub=tax_13_rub,
        net_annual_coupon_rub=net_annual_coupon_rub,
        current_yield_pct=current_yield_pct,
        ytm_pct=q2(bond.ytm_pct),
        years_to_maturity=q2(bond.years_to_maturity),
    )
