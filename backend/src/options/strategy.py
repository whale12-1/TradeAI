"""Stage 18B multi-leg option strategy payoff analyzer, 10 presets, and risk checks.

Strictly Decimal for every monetary output, breakeven, margin estimate, and risk limit.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator

from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4
from src.domain.options import OptionType
from src.domain.risk_engine import parse_strict_decimal
from src.options.pricing import PricingModel, days_to_years, price_option

ONE = Decimal("1")

OptionSide = Literal["BUY", "SELL"]
OptionPresetId = Literal[
    "long_call",
    "long_put",
    "covered_call",
    "protective_put",
    "bull_call_spread",
    "bear_put_spread",
    "long_straddle",
    "short_strangle",
    "iron_condor",
    "long_butterfly",
]
RiskVerdict = Literal["ALLOW", "WARN", "BLOCK"]

_HALF = Decimal("0.5")
_TWO = Decimal("2")
_RANGE_PAD = Decimal("0.30")
_DEFAULT_NAKED_MARGIN_RATE = Decimal("0.15")
_DEFAULT_MIN_POINTS = 61


class OptionLeg(DecimalModel):
    """Single option leg inside a multi-leg strategy."""

    option_type: OptionType
    side: OptionSide
    strike: Decimal
    expiry_date: date
    premium: Decimal = ZERO
    iv_pct: Decimal = Decimal("25.00")
    quantity: int = Field(default=1, ge=1, le=100_000)
    point_value: Decimal = Decimal("1")
    ticker: str | None = None

    @field_validator("strike", "premium", "iv_pct", "point_value", mode="before")
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("strike", "point_value")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть > 0.")
        return value

    @field_validator("premium", "iv_pct")
    @classmethod
    def _validate_non_negative(cls, value: Decimal, info: object) -> Decimal:
        if value < ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} не может быть отрицательным.")
        return value

    @property
    def side_sign(self) -> Decimal:
        return ONE if self.side == "BUY" else -ONE


class UnderlyingLeg(DecimalModel):
    """Optional underlying futures/equity leg (for Covered Call / Protective Put)."""

    side: OptionSide = "BUY"
    entry_price: Decimal
    quantity: int = Field(default=1, ge=1, le=100_000)
    point_value: Decimal = Decimal("1")

    @field_validator("entry_price", "point_value", mode="before")
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("entry_price", "point_value")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть > 0.")
        return value

    @property
    def side_sign(self) -> Decimal:
        return ONE if self.side == "BUY" else -ONE


class PayoffPoint(DecimalModel):
    """Single point along the underlying price axis of a strategy P&L profile."""

    underlying_price: Decimal
    expiry_pnl_rub: Decimal
    t0_pnl_rub: Decimal
    half_life_pnl_rub: Decimal


class OptionStrategyAnalysis(DecimalModel):
    """Complete payoff profile, Greeks, breakevens, and conservative margin estimate."""

    underlying_price: Decimal
    iv_shift_pct: Decimal
    model: PricingModel
    nearest_expiry: date | None = None
    dte_days: int = 0
    net_premium_rub: Decimal
    net_delta: Decimal
    net_gamma: Decimal
    net_vega: Decimal
    net_theta: Decimal
    net_rho: Decimal
    max_profit_rub: Decimal | None
    max_loss_rub: Decimal | None
    breakevens: list[Decimal] = Field(default_factory=list)
    margin_estimate_rub: Decimal
    has_uncovered_short: bool = False
    payoff_curve: list[PayoffPoint] = Field(default_factory=list)


class OptionStrategyPresetInfo(DecimalModel):
    """Catalog metadata for one built-in option strategy preset."""

    id: OptionPresetId
    name_ru: str
    category: Literal["directional", "income", "volatility", "hedging"]
    description_ru: str
    risk_profile_ru: str


STRATEGY_PRESETS: tuple[OptionStrategyPresetInfo, ...] = (
    OptionStrategyPresetInfo(
        id="long_call",
        name_ru="Long Call",
        category="directional",
        description_ru="Покупка колл-опциона на рост базового актива.",
        risk_profile_ru="Ограниченный убыток, неограниченная прибыль",
    ),
    OptionStrategyPresetInfo(
        id="long_put",
        name_ru="Long Put",
        category="directional",
        description_ru="Покупка пут-опциона на снижение базового актива.",
        risk_profile_ru="Ограниченный убыток, высокая прибыль вниз",
    ),
    OptionStrategyPresetInfo(
        id="covered_call",
        name_ru="Covered Call",
        category="income",
        description_ru="Лонг базового актива + продажа OTM колла для сбора премии.",
        risk_profile_ru="Прибыль ограничена страйком, премия снижает риск",
    ),
    OptionStrategyPresetInfo(
        id="protective_put",
        name_ru="Protective Put",
        category="hedging",
        description_ru="Лонг базового актива + страховка покупкой OTM пута.",
        risk_profile_ru="Жёсткий пол убытков снизу, рост не ограничен",
    ),
    OptionStrategyPresetInfo(
        id="bull_call_spread",
        name_ru="Bull Call Spread",
        category="directional",
        description_ru="Покупка ATM колла + продажа более дорогого OTM колла.",
        risk_profile_ru="Ограниченный риск и ограниченная прибыль",
    ),
    OptionStrategyPresetInfo(
        id="bear_put_spread",
        name_ru="Bear Put Spread",
        category="directional",
        description_ru="Покупка ATM пута + продажа более низкого OTM пута.",
        risk_profile_ru="Ограниченный риск и ограниченная прибыль",
    ),
    OptionStrategyPresetInfo(
        id="long_straddle",
        name_ru="Long Straddle",
        category="volatility",
        description_ru="Одновременная покупка ATM колла и ATM пута на сильное движение.",
        risk_profile_ru="Убыток ограничен премиями, прибыль в обе стороны",
    ),
    OptionStrategyPresetInfo(
        id="short_strangle",
        name_ru="Short Strangle",
        category="volatility",
        description_ru="Продажа OTM колла и OTM пута при ожидании боковика.",
        risk_profile_ru="Премия ограничена, риск не покрыт",
    ),
    OptionStrategyPresetInfo(
        id="iron_condor",
        name_ru="Iron Condor",
        category="income",
        description_ru="Кредитный пут-спред + кредитный колл-спред (боковик с лимитом риска).",
        risk_profile_ru="Ограниченный риск и ограниченная прибыль",
    ),
    OptionStrategyPresetInfo(
        id="long_butterfly",
        name_ru="Long Butterfly",
        category="volatility",
        description_ru="Покупка крыльев и продажа 2× центрального колла под пиннинг у страйка.",
        risk_profile_ru="Низкий ограниченный риск, пик прибыли у центра",
    ),
)


def _intrinsic(price: Decimal, strike: Decimal, option_type: OptionType) -> Decimal:
    if option_type == "CALL":
        return max(ZERO, price - strike)
    return max(ZERO, strike - price)


def _leg_cashflow_rub(leg: OptionLeg) -> Decimal:
    """Initial cashflow in RUB: negative for BUY (debit), positive for SELL (credit)."""
    return -leg.side_sign * leg.premium * Decimal(leg.quantity) * leg.point_value


def _detect_uncovered_short(
    legs: Sequence[OptionLeg],
    underlying_leg: UnderlyingLeg | None,
) -> bool:
    """Return True if any short call/put lacks sufficient covering long leg(s) or underlying.

    A covering long option must share the exact same ``point_value`` and have an
    expiration on or after the short leg (so smaller-multiplier or earlier-expiring
    legs never falsely mask uncovered risk).
    """
    avail_long_calls: list[list[Any]] = [
        [leg.expiry_date, leg.point_value, leg.quantity]
        for leg in legs
        if leg.option_type == "CALL" and leg.side == "BUY"
    ]
    avail_long_puts: list[list[Any]] = [
        [leg.expiry_date, leg.point_value, leg.quantity]
        for leg in legs
        if leg.option_type == "PUT" and leg.side == "BUY"
    ]
    avail_u_long: list[Any] | None = (
        [underlying_leg.point_value, underlying_leg.quantity]
        if underlying_leg is not None and underlying_leg.side == "BUY"
        else None
    )
    avail_u_short: list[Any] | None = (
        [underlying_leg.point_value, underlying_leg.quantity]
        if underlying_leg is not None and underlying_leg.side == "SELL"
        else None
    )

    for leg in sorted(
        (item for item in legs if item.side == "SELL"),
        key=lambda item: item.expiry_date,
        reverse=True,
    ):
        rem = leg.quantity
        if leg.option_type == "CALL":
            for cov in avail_long_calls:
                if rem <= 0:
                    break
                if cov[2] > 0 and cov[1] == leg.point_value and cov[0] >= leg.expiry_date:
                    take = min(rem, int(cov[2]))
                    cov[2] -= take
                    rem -= take
            if rem > 0 and avail_u_long is not None and avail_u_long[0] == leg.point_value:
                take = min(rem, int(avail_u_long[1]))
                avail_u_long[1] -= take
                rem -= take
        else:
            for cov in avail_long_puts:
                if rem <= 0:
                    break
                if cov[2] > 0 and cov[1] == leg.point_value and cov[0] >= leg.expiry_date:
                    take = min(rem, int(cov[2]))
                    cov[2] -= take
                    rem -= take
            if rem > 0 and avail_u_short is not None and avail_u_short[0] == leg.point_value:
                take = min(rem, int(avail_u_short[1]))
                avail_u_short[1] -= take
                rem -= take
        if rem > 0:
            return True

    return False


def _estimate_margin_rub(
    *,
    legs: Sequence[OptionLeg],
    underlying_leg: UnderlyingLeg | None,
    underlying_price: Decimal,
    max_loss_rub: Decimal | None,
    net_premium_rub: Decimal,
    has_uncovered_short: bool,
) -> Decimal:
    """Conservative GO estimate recognizing defined-risk spreads."""
    if not legs and underlying_leg is None:
        return ZERO
    if not has_uncovered_short:
        # Defined-risk position (long options, spreads, condors, covered call).
        if underlying_leg is None:
            if max_loss_rub is not None and max_loss_rub < ZERO:
                return q2(abs(max_loss_rub))
            return q2(max(ZERO, -net_premium_rub))
        # Covered call / protective put: underlying GO + any option debit.
        u_go = (
            underlying_leg.entry_price
            * Decimal(underlying_leg.quantity)
            * underlying_leg.point_value
            * _DEFAULT_NAKED_MARGIN_RATE
        )
        option_debit = max(ZERO, -net_premium_rub)
        return q2(u_go + option_debit)

    # Uncovered short option(s): conservative 15% notional per uncovered short leg.
    short_calls = [leg for leg in legs if leg.option_type == "CALL" and leg.side == "SELL"]
    short_puts = [leg for leg in legs if leg.option_type == "PUT" and leg.side == "SELL"]
    long_call_qty = sum(
        leg.quantity for leg in legs if leg.option_type == "CALL" and leg.side == "BUY"
    )
    long_put_qty = sum(
        leg.quantity for leg in legs if leg.option_type == "PUT" and leg.side == "BUY"
    )
    if underlying_leg is not None and underlying_leg.side == "BUY":
        long_call_qty += underlying_leg.quantity
    if underlying_leg is not None and underlying_leg.side == "SELL":
        long_put_qty += underlying_leg.quantity

    call_margin = ZERO
    rem_long_c = long_call_qty
    for leg in short_calls:
        covered = min(leg.quantity, rem_long_c)
        rem_long_c -= covered
        uncovered = leg.quantity - covered
        if uncovered > 0:
            notional = underlying_price * Decimal(uncovered) * leg.point_value
            otm = max(ZERO, leg.strike - underlying_price) * Decimal(uncovered) * leg.point_value
            leg_go = (
                max(
                    notional * Decimal("0.10"),
                    notional * _DEFAULT_NAKED_MARGIN_RATE - otm,
                )
                + leg.premium * Decimal(uncovered) * leg.point_value
            )
            call_margin += leg_go

    put_margin = ZERO
    rem_long_p = long_put_qty
    for leg in short_puts:
        covered = min(leg.quantity, rem_long_p)
        rem_long_p -= covered
        uncovered = leg.quantity - covered
        if uncovered > 0:
            notional = leg.strike * Decimal(uncovered) * leg.point_value
            otm = max(ZERO, underlying_price - leg.strike) * Decimal(uncovered) * leg.point_value
            leg_go = (
                max(
                    notional * Decimal("0.10"),
                    notional * _DEFAULT_NAKED_MARGIN_RATE - otm,
                )
                + leg.premium * Decimal(uncovered) * leg.point_value
            )
            put_margin += leg_go

    # Standard SPAN-like approximation for strangles: max(call_go, put_go) + small other premium.
    if call_margin > ZERO and put_margin > ZERO:
        return q2(max(call_margin, put_margin) + min(call_margin, put_margin) * Decimal("0.20"))
    return q2(call_margin + put_margin + max(ZERO, -net_premium_rub))


def _build_price_grid(
    *,
    underlying_price: Decimal,
    legs: Sequence[OptionLeg],
    underlying_leg: UnderlyingLeg | None,
    points_count: int,
) -> list[Decimal]:
    n_points = max(_DEFAULT_MIN_POINTS, int(points_count))
    ref_prices = [underlying_price] + [leg.strike for leg in legs]
    if underlying_leg is not None:
        ref_prices.append(underlying_leg.entry_price)
    lo_ref = min(ref_prices)
    hi_ref = max(ref_prices)
    span = max(hi_ref - lo_ref, underlying_price * _RANGE_PAD)
    lo = max(underlying_price * Decimal("0.05"), lo_ref - span * Decimal("0.65"))
    if hi_ref == lo_ref:
        lo = max(underlying_price * Decimal("0.05"), underlying_price * (ONE - _RANGE_PAD))
        hi = underlying_price * (ONE + _RANGE_PAD)
    else:
        hi = max(underlying_price * (ONE + _RANGE_PAD), hi_ref + span * Decimal("0.65"))
        lo = min(lo, underlying_price * (ONE - _RANGE_PAD))
        lo = max(underlying_price * Decimal("0.05"), lo)

    step = (hi - lo) / Decimal(n_points - 1)
    prices: set[Decimal] = {q4(lo + step * Decimal(i)) for i in range(n_points)}
    # Always include exact underlying price and every strike kink for exact breakevens.
    prices.add(q4(underlying_price))
    for leg in legs:
        prices.add(q4(leg.strike))
    return sorted(p for p in prices if p > ZERO)


def _eval_expiry_pnl(
    price: Decimal,
    legs: Sequence[OptionLeg],
    underlying_leg: UnderlyingLeg | None,
    nearest_expiry: date | None,
    risk_free_rate: Decimal,
    iv_shift_pct: Decimal,
    model: PricingModel,
) -> Decimal:
    total = ZERO
    for leg in legs:
        mult = leg.side_sign * Decimal(leg.quantity) * leg.point_value
        if nearest_expiry is None or leg.expiry_date <= nearest_expiry:
            val = _intrinsic(price, leg.strike, leg.option_type)
        else:
            rem_days = (leg.expiry_date - nearest_expiry).days
            eff_vol = max(Decimal("0.005"), (leg.iv_pct + iv_shift_pct) / HUNDRED)
            res = price_option(
                underlying_price=price,
                strike=leg.strike,
                time_to_expiry_years=days_to_years(rem_days),
                volatility=eff_vol,
                option_type=leg.option_type,
                risk_free_rate=risk_free_rate,
                model=model,
            )
            val = res.theoretical_price
        total += mult * (val - leg.premium)
    if underlying_leg is not None:
        total += (
            underlying_leg.side_sign
            * Decimal(underlying_leg.quantity)
            * underlying_leg.point_value
            * (price - underlying_leg.entry_price)
        )
    return q2(total)


def _eval_dated_pnl(
    price: Decimal,
    legs: Sequence[OptionLeg],
    underlying_leg: UnderlyingLeg | None,
    as_of_date: date,
    time_scale: Decimal,
    risk_free_rate: Decimal,
    iv_shift_pct: Decimal,
    model: PricingModel,
) -> Decimal:
    total = ZERO
    for leg in legs:
        mult = leg.side_sign * Decimal(leg.quantity) * leg.point_value
        raw_dte = max(0, (leg.expiry_date - as_of_date).days)
        t_years = days_to_years(Decimal(raw_dte) * time_scale)
        eff_vol = max(Decimal("0.005"), (leg.iv_pct + iv_shift_pct) / HUNDRED)
        res = price_option(
            underlying_price=price,
            strike=leg.strike,
            time_to_expiry_years=t_years,
            volatility=eff_vol,
            option_type=leg.option_type,
            risk_free_rate=risk_free_rate,
            model=model,
        )
        total += mult * (res.theoretical_price - leg.premium)
    if underlying_leg is not None:
        total += (
            underlying_leg.side_sign
            * Decimal(underlying_leg.quantity)
            * underlying_leg.point_value
            * (price - underlying_leg.entry_price)
        )
    return q2(total)


def _find_breakevens(curve: Sequence[PayoffPoint]) -> list[Decimal]:
    bes: list[Decimal] = []
    for i in range(len(curve) - 1):
        p0, y0 = curve[i].underlying_price, curve[i].expiry_pnl_rub
        p1, y1 = curve[i + 1].underlying_price, curve[i + 1].expiry_pnl_rub
        if y0 == ZERO:
            if not bes or abs(bes[-1] - p0) > Decimal("0.01"):
                bes.append(q2(p0))
            continue
        if (y0 < ZERO < y1) or (y0 > ZERO > y1):
            frac = -y0 / (y1 - y0)
            be = q2(p0 + (p1 - p0) * frac)
            if not bes or abs(bes[-1] - be) > Decimal("0.01"):
                bes.append(be)
    if curve and curve[-1].expiry_pnl_rub == ZERO:
        last_p = q2(curve[-1].underlying_price)
        if not bes or abs(bes[-1] - last_p) > Decimal("0.01"):
            bes.append(last_p)
    return bes


def analyze_option_strategy(
    *,
    underlying_price: Decimal,
    legs: Sequence[OptionLeg],
    underlying_leg: UnderlyingLeg | None = None,
    as_of_date: date | None = None,
    risk_free_rate: Decimal = Decimal("0.14"),
    iv_shift_pct: Decimal = ZERO,
    model: PricingModel = "BLACK_76",
    points_count: int = _DEFAULT_MIN_POINTS,
) -> OptionStrategyAnalysis:
    """Compute Expiry / T+0 / T/2 P&L curves, Greeks, breakevens, and GO estimate."""
    u_px = parse_strict_decimal(underlying_price, field_name="underlying_price")
    r_dec = parse_strict_decimal(risk_free_rate, field_name="risk_free_rate")
    iv_sh = parse_strict_decimal(iv_shift_pct, field_name="iv_shift_pct")
    if u_px is None or r_dec is None or iv_sh is None:
        raise ValueError("underlying_price, risk_free_rate и iv_shift_pct не могут быть пустыми.")
    if u_px <= ZERO:
        raise ValueError("underlying_price должен быть больше нуля.")

    today = as_of_date or date.today()
    nearest_expiry = min((leg.expiry_date for leg in legs), default=None)
    dte_days = max(0, (nearest_expiry - today).days) if nearest_expiry is not None else 0

    net_premium_rub = q2(sum((_leg_cashflow_rub(leg) for leg in legs), ZERO))

    # Portfolio Greeks at current underlying price and shifted IV.
    net_delta = ZERO
    net_gamma = ZERO
    net_vega = ZERO
    net_theta = ZERO
    net_rho = ZERO
    for leg in legs:
        qty_sign = leg.side_sign * Decimal(leg.quantity)
        rub_mult = qty_sign * leg.point_value
        t_years = days_to_years(max(0, (leg.expiry_date - today).days))
        eff_vol = max(Decimal("0.005"), (leg.iv_pct + iv_sh) / HUNDRED)
        res = price_option(
            underlying_price=u_px,
            strike=leg.strike,
            time_to_expiry_years=t_years,
            volatility=eff_vol,
            option_type=leg.option_type,
            risk_free_rate=r_dec,
            model=model,
        )
        net_delta += qty_sign * res.greeks.delta
        net_gamma += rub_mult * res.greeks.gamma
        net_vega += rub_mult * res.greeks.vega
        net_theta += rub_mult * res.greeks.theta
        net_rho += rub_mult * res.greeks.rho
    if underlying_leg is not None:
        net_delta += underlying_leg.side_sign * Decimal(underlying_leg.quantity)

    grid = _build_price_grid(
        underlying_price=u_px,
        legs=legs,
        underlying_leg=underlying_leg,
        points_count=points_count,
    )
    curve: list[PayoffPoint] = [
        PayoffPoint(
            underlying_price=p,
            expiry_pnl_rub=_eval_expiry_pnl(
                p, legs, underlying_leg, nearest_expiry, r_dec, iv_sh, model
            ),
            t0_pnl_rub=_eval_dated_pnl(p, legs, underlying_leg, today, ONE, r_dec, iv_sh, model),
            half_life_pnl_rub=_eval_dated_pnl(
                p, legs, underlying_leg, today, _HALF, r_dec, iv_sh, model
            ),
        )
        for p in grid
    ]

    # Exact asymptotic slope as S -> +infinity determines unlimited profit / loss.
    upside_slope_rub = ZERO
    for leg in legs:
        if leg.option_type == "CALL":
            upside_slope_rub += leg.side_sign * Decimal(leg.quantity) * leg.point_value
    if underlying_leg is not None:
        upside_slope_rub += (
            underlying_leg.side_sign * Decimal(underlying_leg.quantity) * underlying_leg.point_value
        )

    # Downside finite bound at S = 0.
    zero_pnl = _eval_expiry_pnl(
        Decimal("0.0001"), legs, underlying_leg, nearest_expiry, r_dec, iv_sh, model
    )
    expiry_vals = [pt.expiry_pnl_rub for pt in curve] + [zero_pnl]

    max_profit_rub: Decimal | None = None if upside_slope_rub > ZERO else q2(max(expiry_vals))
    max_loss_rub: Decimal | None = None if upside_slope_rub < ZERO else q2(min(expiry_vals))
    breakevens = _find_breakevens(curve)
    has_uncovered_short = _detect_uncovered_short(legs, underlying_leg)
    margin_estimate_rub = _estimate_margin_rub(
        legs=legs,
        underlying_leg=underlying_leg,
        underlying_price=u_px,
        max_loss_rub=max_loss_rub,
        net_premium_rub=net_premium_rub,
        has_uncovered_short=has_uncovered_short,
    )

    return OptionStrategyAnalysis(
        underlying_price=q4(u_px),
        iv_shift_pct=q2(iv_sh),
        model=model,
        nearest_expiry=nearest_expiry,
        dte_days=dte_days,
        net_premium_rub=net_premium_rub,
        net_delta=q4(net_delta),
        net_gamma=net_gamma.quantize(Decimal("0.000001")),
        net_vega=q2(net_vega),
        net_theta=q2(net_theta),
        net_rho=q2(net_rho),
        max_profit_rub=max_profit_rub,
        max_loss_rub=max_loss_rub,
        breakevens=breakevens,
        margin_estimate_rub=margin_estimate_rub,
        has_uncovered_short=has_uncovered_short,
        payoff_curve=curve,
    )


def _pick_strike_row(
    rows: Sequence[dict[str, Any]],
    atm_index: int,
    offset: int,
) -> dict[str, Any]:
    idx = max(0, min(len(rows) - 1, atm_index + offset))
    return rows[idx]


def _make_leg_from_row(
    row: dict[str, Any],
    *,
    option_type: OptionType,
    side: OptionSide,
    expiry_date: date,
    point_value: Decimal,
    quantity: int = 1,
) -> OptionLeg:
    side_data = row.get("call" if option_type == "CALL" else "put") or {}
    strike = Decimal(str(row["strike"]))
    raw_prem = side_data.get("ask") if side == "BUY" else side_data.get("bid")
    if not raw_prem or Decimal(str(raw_prem)) <= ZERO:
        raw_prem = side_data.get("last") or side_data.get("theoretical_price") or "0"
    prem = max(Decimal("0.0001"), Decimal(str(raw_prem)))
    iv_raw = side_data.get("iv_pct") or "25.00"
    return OptionLeg(
        option_type=option_type,
        side=side,
        strike=strike,
        expiry_date=expiry_date,
        premium=q4(prem),
        iv_pct=q2(max(Decimal("1.00"), Decimal(str(iv_raw)))),
        quantity=quantity,
        point_value=point_value,
        ticker=side_data.get("ticker"),
    )


def build_option_strategy_preset(
    *,
    preset_id: OptionPresetId,
    rows: Sequence[dict[str, Any]],
    underlying_price: Decimal,
    expiry_date: date,
    point_value: Decimal = ONE,
) -> tuple[list[OptionLeg], UnderlyingLeg | None]:
    """Build real strategy legs from a live option chain around the ATM strike."""
    if not rows:
        return [], None
    atm_idx = min(
        range(len(rows)),
        key=lambda i: abs(Decimal(str(rows[i]["strike"])) - underlying_price),
    )
    step_w = max(1, min(2, max(1, len(rows) // 8)))

    def row_at(off: int) -> dict[str, Any]:
        return _pick_strike_row(rows, atm_idx, off)

    def leg(
        off: int,
        otype: OptionType,
        side: OptionSide,
        qty: int = 1,
    ) -> OptionLeg:
        return _make_leg_from_row(
            row_at(off),
            option_type=otype,
            side=side,
            expiry_date=expiry_date,
            point_value=point_value,
            quantity=qty,
        )

    if preset_id == "long_call":
        return [leg(0, "CALL", "BUY")], None
    if preset_id == "long_put":
        return [leg(0, "PUT", "BUY")], None
    if preset_id == "covered_call":
        u_leg = UnderlyingLeg(
            side="BUY", entry_price=underlying_price, quantity=1, point_value=point_value
        )
        return [leg(step_w, "CALL", "SELL")], u_leg
    if preset_id == "protective_put":
        u_leg = UnderlyingLeg(
            side="BUY", entry_price=underlying_price, quantity=1, point_value=point_value
        )
        return [leg(-step_w, "PUT", "BUY")], u_leg
    if preset_id == "bull_call_spread":
        return [leg(0, "CALL", "BUY"), leg(step_w, "CALL", "SELL")], None
    if preset_id == "bear_put_spread":
        return [leg(0, "PUT", "BUY"), leg(-step_w, "PUT", "SELL")], None
    if preset_id == "long_straddle":
        return [leg(0, "CALL", "BUY"), leg(0, "PUT", "BUY")], None
    if preset_id == "short_strangle":
        return [leg(-step_w, "PUT", "SELL"), leg(step_w, "CALL", "SELL")], None
    if preset_id == "iron_condor":
        return [
            leg(-2 * step_w, "PUT", "BUY"),
            leg(-step_w, "PUT", "SELL"),
            leg(step_w, "CALL", "SELL"),
            leg(2 * step_w, "CALL", "BUY"),
        ], None
    if preset_id == "long_butterfly":
        return [
            leg(-step_w, "CALL", "BUY"),
            leg(0, "CALL", "SELL", qty=2),
            leg(step_w, "CALL", "BUY"),
        ], None
    raise ValueError(f"Неизвестный пресет опционной стратегии: {preset_id}")


def evaluate_option_strategy_risk(
    *,
    analysis: OptionStrategyAnalysis,
    legs: Sequence[OptionLeg],
    kill_switch_active: bool,
    broker_mode: str,
    account_equity_rub: Decimal,
    free_cash_rub: Decimal,
    max_risk_per_trade_pct: Decimal = Decimal("2.00"),
    allow_uncovered_short: bool = False,
) -> dict[str, Any]:
    """Run conservative RiskEngine checks on an option strategy (never submits orders)."""
    checks: list[dict[str, str]] = []
    verdict: RiskVerdict = "ALLOW"

    def _bump(sev: RiskVerdict) -> None:
        nonlocal verdict
        order = {"ALLOW": 0, "WARN": 1, "BLOCK": 2}
        if order[sev] > order[verdict]:
            verdict = sev

    if kill_switch_active:
        _bump("BLOCK")
        checks.append(
            {
                "code": "KILL_SWITCH_ACTIVE",
                "severity": "BLOCK",
                "message": "Глобальный Kill Switch активен — любые новые позиции заблокированы.",
            }
        )

    if not legs:
        _bump("BLOCK")
        checks.append(
            {
                "code": "EMPTY_STRATEGY",
                "severity": "BLOCK",
                "message": "В конструкции нет ни одной опционной ноги.",
            }
        )

    if broker_mode in ("tinvest_live", "tinvest_readonly"):
        _bump("WARN")
        checks.append(
            {
                "code": "AI_TO_MONEY_WALL",
                "severity": "WARN",
                "message": (
                    f"Режим {broker_mode}: авто-исполнение опционов запрещено; "
                    "возможен только ручной анализ и проверка риска."
                ),
            }
        )

    risk_budget_rub = q2(max(ZERO, account_equity_rub) * max_risk_per_trade_pct / HUNDRED)
    if analysis.has_uncovered_short:
        sev: RiskVerdict = "WARN" if allow_uncovered_short else "BLOCK"
        _bump(sev)
        checks.append(
            {
                "code": "UNCOVERED_SHORT_RISK",
                "severity": sev,
                "message": (
                    "Обнаружена непокрытая продажа опциона (потенциально неограниченный риск "
                    "или повышенное ГО)."
                ),
            }
        )

    if analysis.max_loss_rub is not None and analysis.max_loss_rub < ZERO:
        abs_loss = abs(analysis.max_loss_rub)
        if risk_budget_rub > ZERO and abs_loss > risk_budget_rub * _TWO:
            _bump("BLOCK")
            checks.append(
                {
                    "code": "MAX_LOSS_EXCEEDS_LIMIT",
                    "severity": "BLOCK",
                    "message": (
                        f"Максимальный убыток ({abs_loss:,.2f} ₽) превышает двойной лимит риска "
                        f"на сделку ({risk_budget_rub * _TWO:,.2f} ₽)."
                    ),
                }
            )
        elif risk_budget_rub > ZERO and abs_loss > risk_budget_rub:
            _bump("WARN")
            checks.append(
                {
                    "code": "MAX_LOSS_OVER_BUDGET",
                    "severity": "WARN",
                    "message": (
                        f"Максимальный убыток ({abs_loss:,.2f} ₽) выше целевого риска "
                        f"({risk_budget_rub:,.2f} ₽, {max_risk_per_trade_pct}% капитала)."
                    ),
                }
            )

    if analysis.margin_estimate_rub > free_cash_rub and free_cash_rub >= ZERO:
        _bump("BLOCK")
        checks.append(
            {
                "code": "INSUFFICIENT_MARGIN",
                "severity": "BLOCK",
                "message": (
                    f"Ориентировочное ГО ({analysis.margin_estimate_rub:,.2f} ₽) превышает "
                    f"свободные средства ({free_cash_rub:,.2f} ₽)."
                ),
            }
        )
    elif account_equity_rub > ZERO and analysis.margin_estimate_rub > account_equity_rub * Decimal(
        "0.50"
    ):
        _bump("WARN")
        checks.append(
            {
                "code": "HIGH_MARGIN_UTILIZATION",
                "severity": "WARN",
                "message": (
                    f"ГО ({analysis.margin_estimate_rub:,.2f} ₽) занимает более 50% капитала счёта."
                ),
            }
        )

    if not checks:
        checks.append(
            {
                "code": "RISK_OK",
                "severity": "OK" if verdict == "ALLOW" else verdict,
                "message": "Конструкция укладывается в лимиты риска и свободное ГО.",
            }
        )

    return {
        "verdict": verdict,
        "checks": checks,
        "margin_estimate_rub": format(analysis.margin_estimate_rub, "f"),
        "max_loss_rub": format(analysis.max_loss_rub, "f")
        if analysis.max_loss_rub is not None
        else None,
        "max_profit_rub": (
            format(analysis.max_profit_rub, "f") if analysis.max_profit_rub is not None else None
        ),
        "risk_budget_rub": format(risk_budget_rub, "f"),
        "has_uncovered_short": analysis.has_uncovered_short,
        "execution_blocked": True,
        "note_ru": (
            "Предпросмотр риска выполнен локально; "
            "автоматическая отправка ордеров опционами запрещена."
        ),
    }
