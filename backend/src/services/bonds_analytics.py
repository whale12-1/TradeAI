"""Pure Decimal OFZ G-Curve (ZCYC) builder, G-spread, duration/convexity, and rate shock math."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Literal

import httpx

from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.domain.bonds import (
    DAYS_IN_YEAR,
    DEFAULT_BOND_COMMISSION_PCT,
    KEY_RATE_PCT,
    NKD_TAX_RATE,
    ONE,
    BondPurchaseCalc,
    BondSnapshot,
    _build_cashflows,
    _dec_pow,
    _effective_coupon_value,
    compute_approx_ytm_pct,
    compute_clean_price_rub,
    compute_dirty_price_rub,
    compute_macaulay_duration_years,
    parse_decimal_safe,
)
from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4

logger = logging.getLogger(__name__)

STANDARD_TENORS: tuple[Decimal, ...] = (
    Decimal("0.5"),
    Decimal("1.0"),
    Decimal("2.0"),
    Decimal("3.0"),
    Decimal("5.0"),
    Decimal("7.0"),
    Decimal("10.0"),
    Decimal("12.0"),
    Decimal("15.0"),
)
RATE_SHOCK_BPS: tuple[int, ...] = (-200, -100, 100, 200)
_GCURVE_TTL_SEC = 300.0
_GCURVE_CACHE_MAX = 32
_MOEX_ZCYC_URL_TEMPLATE = "{base}/engines/stock/zcyc.json"


class GCurvePoint(DecimalModel):
    """Single point on the OFZ zero-coupon yield curve (G-Curve)."""

    tenor_years: Decimal
    ytm_pct: Decimal


class GCurveBondPoint(DecimalModel):
    """Screener bond plotted against the G-Curve with spread in bps."""

    secid: str
    short_name: str
    bond_type: Literal["OFZ", "CORP", "FLOATER"]
    credit_tier: str
    duration_years: Decimal
    ytm_pct: Decimal
    g_spread_bps: int


class GCurveResponse(DecimalModel):
    """Response payload for GET /api/v1/bonds/gcurve."""

    source: Literal["moex_zcyc", "ofz_fit_fallback", "static_fallback"]
    as_of: datetime
    key_rate_pct: Decimal
    points: list[GCurvePoint]
    bonds: list[GCurveBondPoint]


class BondRateShock(DecimalModel):
    """Bond price and P&L sensitivity for a parallel CBR key-rate shift."""

    shift_bps: int
    shift_label: str
    new_ytm_pct: Decimal
    new_price_pct: Decimal
    price_change_pct: Decimal
    pnl_rub: Decimal


class BondCouponEvent(DecimalModel):
    """Upcoming coupon payment schedule row."""

    payment_date: date
    coupon_per_bond_rub: Decimal
    total_coupon_rub: Decimal
    net_coupon_rub: Decimal


class BondAnalyticsCalc(BondPurchaseCalc):
    """Extended pure Decimal bond analytics calculation for Stage 19B."""

    dirty_price_rub: Decimal
    dirty_cost_rub: Decimal
    macaulay_duration_years: Decimal
    modified_duration_years: Decimal
    convexity: Decimal
    g_spread_bps: int | None = None
    g_curve_ytm_pct: Decimal | None = None
    rate_shocks: list[BondRateShock]
    upcoming_coupons: list[BondCouponEvent]


class BondPriceFromYtmResult(DecimalModel):
    price_pct: Decimal
    clean_price_rub: Decimal
    nkd_rub: Decimal
    dirty_price_rub: Decimal
    total_cost_rub: Decimal
    estimated_fee_rub: Decimal


def _dec_exp(value: Decimal) -> Decimal:
    """Compute e^value safely in high-precision Decimal context."""
    with localcontext() as ctx:
        ctx.prec = 28
        if value > Decimal("20"):
            return Decimal("20").exp()
        if value < Decimal("-20"):
            return Decimal("-20").exp()
        return value.exp()


def _nelson_siegel_ytm(
    tenor: Decimal,
    *,
    beta0: Decimal,
    beta1: Decimal,
    beta2: Decimal,
    tau: Decimal,
) -> Decimal:
    """Evaluate Nelson-Siegel spot yield (%) at ``tenor`` years strictly in Decimal."""
    if tenor <= ZERO or tau <= ZERO:
        return q2(beta0 + beta1)
    with localcontext() as ctx:
        ctx.prec = 28
        x = tenor / tau
        if x < Decimal("0.0001"):
            factor1 = ONE
            factor2 = ZERO
        else:
            ex = _dec_exp(-x)
            factor1 = (ONE - ex) / x
            factor2 = factor1 - ex
        y = beta0 + beta1 * factor1 + beta2 * factor2
        # Clamp unrealistic outliers
        if y < ZERO:
            y = ZERO
        elif y > Decimal("40"):
            y = Decimal("40")
        return q2(y)


def _static_fallback_curve(key_rate_pct: Decimal = KEY_RATE_PCT) -> list[GCurvePoint]:
    """Conservative offline OFZ zero-coupon curve anchored to the CBR key rate."""
    beta0 = key_rate_pct + Decimal("0.85")
    beta1 = Decimal("-0.35")
    beta2 = Decimal("1.10")
    tau = Decimal("2.40")
    return [
        GCurvePoint(
            tenor_years=t,
            ytm_pct=_nelson_siegel_ytm(t, beta0=beta0, beta1=beta1, beta2=beta2, tau=tau),
        )
        for t in STANDARD_TENORS
    ]


def fit_curve_from_ofz_bonds(
    bonds: list[BondSnapshot],
    key_rate_pct: Decimal = KEY_RATE_PCT,
) -> list[GCurvePoint]:
    """Build a smooth G-Curve via binned/interpolated OFZ-PD snapshots."""
    ofz = [
        b
        for b in bonds
        if b.bond_type == "OFZ" and b.duration_years > Decimal("0.10") and b.ytm_pct > ZERO
    ]
    if len(ofz) < 2:
        return _static_fallback_curve(key_rate_pct)

    ofz.sort(key=lambda b: b.duration_years)
    anchors: list[tuple[Decimal, Decimal]] = []
    for b in ofz:
        if anchors and abs(b.duration_years - anchors[-1][0]) < Decimal("0.15"):
            prev_t, prev_y = anchors[-1]
            anchors[-1] = (
                (prev_t + b.duration_years) / Decimal("2"),
                (prev_y + b.ytm_pct) / Decimal("2"),
            )
        else:
            anchors.append((b.duration_years, b.ytm_pct))

    if len(anchors) < 2:
        base_y = anchors[0][1]
        return [GCurvePoint(tenor_years=t, ytm_pct=q2(base_y)) for t in STANDARD_TENORS]

    points: list[GCurvePoint] = []
    for tenor in STANDARD_TENORS:
        y = interpolate_gcurve_yield_pairs(tenor, anchors)
        points.append(GCurvePoint(tenor_years=tenor, ytm_pct=q2(y)))
    return points


def interpolate_gcurve_yield_pairs(
    duration_years: Decimal,
    pairs: list[tuple[Decimal, Decimal]],
) -> Decimal:
    """Linearly interpolate yield (%) from sorted ``(tenor_years, ytm_pct)`` pairs."""
    if not pairs:
        return ZERO
    if duration_years <= pairs[0][0]:
        return q2(pairs[0][1])
    if duration_years >= pairs[-1][0]:
        return q2(pairs[-1][1])
    for idx in range(len(pairs) - 1):
        t0, y0 = pairs[idx]
        t1, y1 = pairs[idx + 1]
        if t0 <= duration_years <= t1:
            span = t1 - t0
            if span <= ZERO:
                return q2(y0)
            frac = (duration_years - t0) / span
            return q2(y0 + (y1 - y0) * frac)
    return q2(pairs[-1][1])


def interpolate_gcurve_yield(duration_years: Decimal, curve: list[GCurvePoint]) -> Decimal:
    """Interpolate G-Curve benchmark yield (%) at ``duration_years`` in strict Decimal."""
    sorted_pairs = sorted(
        [(pt.tenor_years, pt.ytm_pct) for pt in curve],
        key=lambda item: item[0],
    )
    return interpolate_gcurve_yield_pairs(duration_years, sorted_pairs)


def compute_g_spread_bps(
    bond_ytm_pct: Decimal,
    duration_years: Decimal,
    curve: list[GCurvePoint],
) -> int:
    """Return G-spread in integer bps: positive means higher yield than G-Curve (cheaper)."""
    if not curve:
        return 0
    bench = interpolate_gcurve_yield(duration_years, curve)
    diff_bps = ((bond_ytm_pct - bench) * HUNDRED).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_UP,
    )
    return int(diff_bps)


def _dirty_price_from_ytm(
    flows: list[tuple[Decimal, Decimal]],
    ytm_pct: Decimal,
) -> Decimal:
    rate = ytm_pct / HUNDRED
    if rate <= Decimal("-0.90"):
        return ZERO
    with localcontext() as ctx:
        ctx.prec = 28
        one_plus_y = ONE + rate
        pv = ZERO
        for t_yr, cf in flows:
            disc = _dec_pow(one_plus_y, t_yr)
            if disc > ZERO:
                pv += cf / disc
        return pv


def compute_modified_duration_and_convexity(
    *,
    face_value_rub: Decimal,
    coupon_value_rub: Decimal,
    coupon_rate_pct: Decimal,
    coupon_period_days: int,
    ytm_pct: Decimal,
    years_to_maturity: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    """Return ``(macaulay_duration, modified_duration, convexity)`` in strict Decimal."""
    if years_to_maturity <= ZERO or face_value_rub <= ZERO:
        return ZERO, ZERO, ZERO
    eff_coupon = _effective_coupon_value(
        face_value_rub,
        coupon_rate_pct,
        coupon_period_days,
        coupon_value_rub,
    )
    flows = _build_cashflows(face_value_rub, eff_coupon, coupon_period_days, years_to_maturity)
    if not flows:
        return q2(years_to_maturity), q2(years_to_maturity), ZERO

    rate = ytm_pct / HUNDRED
    if rate <= Decimal("-0.90"):
        rate = ZERO
    with localcontext() as ctx:
        ctx.prec = 28
        one_plus_y = ONE + rate
        total_pv = ZERO
        mac_sum = ZERO
        conv_sum = ZERO
        for t_yr, cf in flows:
            disc = _dec_pow(one_plus_y, t_yr)
            if disc <= ZERO:
                continue
            pv_i = cf / disc
            total_pv += pv_i
            mac_sum += t_yr * pv_i
            conv_sum += t_yr * (t_yr + ONE) * pv_i
        if total_pv <= ZERO:
            return q2(years_to_maturity), q2(years_to_maturity), ZERO
        mac_dur = mac_sum / total_pv
        mod_dur = mac_dur / one_plus_y
        convexity = conv_sum / (total_pv * one_plus_y * one_plus_y)
        return q2(mac_dur), q2(mod_dur), q2(convexity)


def compute_rate_shocks(
    *,
    face_value_rub: Decimal,
    coupon_value_rub: Decimal,
    coupon_rate_pct: Decimal,
    coupon_period_days: int,
    accrued_interest_rub: Decimal,
    base_price_pct: Decimal,
    base_ytm_pct: Decimal,
    years_to_maturity: Decimal,
    lots: int,
    shifts_bps: tuple[int, ...] = RATE_SHOCK_BPS,
) -> list[BondRateShock]:
    """Reprice bond strictly via discounted cashflows for parallel yield shifts."""
    eff_coupon = _effective_coupon_value(
        face_value_rub,
        coupon_rate_pct,
        coupon_period_days,
        coupon_value_rub,
    )
    flows = _build_cashflows(face_value_rub, eff_coupon, coupon_period_days, years_to_maturity)
    base_clean_rub = compute_clean_price_rub(base_price_pct, face_value_rub)
    base_dirty_rub = base_clean_rub + accrued_interest_rub
    lots_dec = Decimal(lots)
    results: list[BondRateShock] = []

    for shift in shifts_bps:
        shift_pct = Decimal(shift) / HUNDRED
        new_ytm = base_ytm_pct + shift_pct
        if new_ytm < Decimal("0.10"):
            new_ytm = Decimal("0.10")
        label = (
            f"+{format(shift_pct.normalize(), 'f')}%"
            if shift > 0
            else (f"{format(shift_pct.normalize(), 'f')}%")
        )
        if flows and base_dirty_rub > ZERO and face_value_rub > ZERO:
            shocked_dirty = _dirty_price_from_ytm(flows, new_ytm)
            shocked_clean = shocked_dirty - accrued_interest_rub
            if shocked_clean < ZERO:
                shocked_clean = ZERO
            new_price_pct = q2(shocked_clean / face_value_rub * HUNDRED)
            price_change_pct = (
                q2((shocked_clean - base_clean_rub) / base_clean_rub * HUNDRED)
                if base_clean_rub > ZERO
                else ZERO
            )
            pnl_rub = q2((shocked_clean - base_clean_rub) * lots_dec)
        else:
            new_price_pct = q2(base_price_pct)
            price_change_pct = ZERO
            pnl_rub = ZERO
        results.append(
            BondRateShock(
                shift_bps=shift,
                shift_label=label,
                new_ytm_pct=q2(new_ytm),
                new_price_pct=new_price_pct,
                price_change_pct=price_change_pct,
                pnl_rub=pnl_rub,
            )
        )
    return results


def build_upcoming_coupons(
    bond: BondSnapshot,
    lots: int,
    *,
    max_events: int = 6,
    as_of: date | None = None,
) -> list[BondCouponEvent]:
    """Build schedule of next upcoming coupon payments for ``lots`` bonds."""
    eff_coupon = _effective_coupon_value(
        bond.face_value_rub,
        bond.coupon_rate_pct,
        bond.coupon_period_days,
        bond.coupon_value_rub,
    )
    if eff_coupon <= ZERO or bond.coupon_period_days <= 0:
        return []

    ref_date = as_of or date.today()
    cur_date = bond.next_coupon_date
    if cur_date is None or cur_date < ref_date:
        cur_date = ref_date + timedelta(days=bond.coupon_period_days)

    lots_dec = Decimal(lots)
    events: list[BondCouponEvent] = []
    for _ in range(max_events):
        if bond.maturity_date is not None and cur_date > bond.maturity_date:
            break
        total = q2(eff_coupon * lots_dec)
        tax = q2(total * NKD_TAX_RATE)
        net = q2(total - tax)
        events.append(
            BondCouponEvent(
                payment_date=cur_date,
                coupon_per_bond_rub=q2(eff_coupon),
                total_coupon_rub=total,
                net_coupon_rub=net,
            )
        )
        cur_date = cur_date + timedelta(days=bond.coupon_period_days)
    return events


def parse_moex_zcyc_payload(payload: dict[str, Any]) -> list[GCurvePoint]:
    """Extract standard tenor yields (%) from MOEX ISS ``zcyc.json`` payload."""
    yearyields = payload.get("yearyields")
    if isinstance(yearyields, dict):
        cols = yearyields.get("columns") or []
        rows = yearyields.get("data") or []
        if "period" in cols and "value" in cols and rows:
            p_idx = cols.index("period")
            v_idx = cols.index("value")
            pairs: list[tuple[Decimal, Decimal]] = []
            for row in rows:
                try:
                    t = parse_decimal_safe(row[p_idx], default=ZERO)
                    y = parse_decimal_safe(row[v_idx], default=ZERO)
                except (IndexError, TypeError):
                    continue
                if t > ZERO and y > ZERO:
                    pairs.append((t, q2(y)))
            if len(pairs) >= 2:
                pairs.sort(key=lambda item: item[0])
                return [
                    GCurvePoint(
                        tenor_years=t,
                        ytm_pct=interpolate_gcurve_yield_pairs(t, pairs),
                    )
                    for t in STANDARD_TENORS
                ]

    params_block = payload.get("params")
    if isinstance(params_block, dict):
        cols = params_block.get("columns") or []
        rows = params_block.get("data") or []
        if rows and all(k in cols for k in ("B1", "B2", "B3", "T1")):
            row = rows[-1]
            try:
                # MOEX ZCYC publishes B1/B2/B3 in basis points (divide by 100 -> %)
                b1 = parse_decimal_safe(row[cols.index("B1")], default=ZERO) / HUNDRED
                b2 = parse_decimal_safe(row[cols.index("B2")], default=ZERO) / HUNDRED
                b3 = parse_decimal_safe(row[cols.index("B3")], default=ZERO) / HUNDRED
                t1 = parse_decimal_safe(row[cols.index("T1")], default=Decimal("2.0"))
            except (IndexError, TypeError):
                return []
            if b1 > ZERO and t1 > ZERO:
                return [
                    GCurvePoint(
                        tenor_years=t,
                        ytm_pct=_nelson_siegel_ytm(t, beta0=b1, beta1=b2, beta2=b3, tau=t1),
                    )
                    for t in STANDARD_TENORS
                ]
    return []


class BondsAnalyticsService:
    """Strict-TLS G-Curve cache and pure Decimal bond analytics engine."""

    def __init__(
        self,
        bonds_service: Any,
        *,
        moex_base_url: str = "https://iss.moex.com/iss",
        ttl_sec: float = _GCURVE_TTL_SEC,
        allow_live_fetch: bool = True,
        timeout_sec: float = 4.0,
    ) -> None:
        self._bonds_service = bonds_service
        self._moex_base_url = moex_base_url.rstrip("/")
        self._ttl_sec = max(1.0, ttl_sec)
        self._allow_live_fetch = allow_live_fetch
        self._timeout_sec = timeout_sec
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, tuple[float, GCurveResponse]] = OrderedDict()
        self._client: httpx.Client | None = None
        self._client_proxy_kwargs: dict[str, Any] = {}

    def _get_client(self) -> httpx.Client:
        """Return a strict-TLS client, rebuilding it when the proxy config changed."""
        url = _MOEX_ZCYC_URL_TEMPLATE.format(base=self._moex_base_url)
        proxy_kwargs = outbound_proxy_kwargs(url)
        with self._lock:
            client = self._client
            if client is None or client.is_closed or self._client_proxy_kwargs != proxy_kwargs:
                if client is not None and not client.is_closed:
                    try:
                        client.close()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "BondsAnalyticsService stale client close error: %s",
                            redact_secrets(str(exc)),
                        )
                client = httpx.Client(
                    timeout=self._timeout_sec,
                    verify=create_ssl_context(),
                    headers={"Accept": "application/json", "User-Agent": "TradeCursor/1.0"},
                    **proxy_kwargs,
                )
                self._client = client
                self._client_proxy_kwargs = dict(proxy_kwargs)
            return client

    def close(self) -> None:
        """Close persistent HTTP client cleanly on app shutdown."""
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("BondsAnalyticsService close error: %s", redact_secrets(str(exc)))
                self._client = None
                self._client_proxy_kwargs = {}

    def _cache_put(self, key: str, value: GCurveResponse) -> None:
        self._cache[key] = (time.monotonic(), value)
        self._cache.move_to_end(key)
        while len(self._cache) > _GCURVE_CACHE_MAX:
            self._cache.popitem(last=False)

    def _fetch_moex_zcyc(self) -> list[GCurvePoint]:
        if not self._allow_live_fetch:
            return []
        url = _MOEX_ZCYC_URL_TEMPLATE.format(base=self._moex_base_url)
        try:
            resp = self._get_client().get(url)
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict):
                return parse_moex_zcyc_payload(payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug("MOEX ZCYC fetch fallback: %s", redact_secrets(str(exc)))
        return []

    def get_gcurve(self, *, force_refresh: bool = False) -> GCurveResponse:
        """Return cached or freshly built OFZ G-Curve plus screener G-spreads."""
        cache_key = "default"
        now_mono = time.monotonic()
        if not force_refresh:
            with self._lock:
                entry = self._cache.get(cache_key)
                if entry is not None and (now_mono - entry[0]) < self._ttl_sec:
                    self._cache.move_to_end(cache_key)
                    return entry[1]

        all_bonds: list[BondSnapshot] = []
        if self._bonds_service is not None:
            list_fn = getattr(self._bonds_service, "list_bonds", None)
            if callable(list_fn):
                try:
                    all_bonds = list(list_fn())
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Bonds list error during G-Curve: %s", redact_secrets(str(exc)))

        points = self._fetch_moex_zcyc()
        source: Literal["moex_zcyc", "ofz_fit_fallback", "static_fallback"]
        if points:
            source = "moex_zcyc"
        elif any(b.bond_type == "OFZ" and b.ytm_pct > ZERO for b in all_bonds):
            points = fit_curve_from_ofz_bonds(all_bonds, key_rate_pct=KEY_RATE_PCT)
            source = "ofz_fit_fallback"
        else:
            points = _static_fallback_curve(KEY_RATE_PCT)
            source = "static_fallback"

        bond_points: list[GCurveBondPoint] = []
        for b in all_bonds:
            if b.duration_years <= ZERO or b.ytm_pct <= ZERO:
                continue
            spread = compute_g_spread_bps(b.ytm_pct, b.duration_years, points)
            bond_points.append(
                GCurveBondPoint(
                    secid=b.secid,
                    short_name=b.short_name,
                    bond_type=b.bond_type,
                    credit_tier=b.credit_tier,
                    duration_years=q2(b.duration_years),
                    ytm_pct=q2(b.ytm_pct),
                    g_spread_bps=spread,
                )
            )

        response = GCurveResponse(
            source=source,
            as_of=datetime.now(tz=UTC),
            key_rate_pct=KEY_RATE_PCT,
            points=points,
            bonds=bond_points,
        )
        with self._lock:
            self._cache_put(cache_key, response)
        return response

    def enrich_bonds_with_gspread(self, bonds: list[BondSnapshot]) -> list[dict[str, Any]]:
        """Serialize bonds adding ``g_spread_bps`` and ``g_curve_ytm_pct``."""
        curve = self.get_gcurve().points
        enriched: list[dict[str, Any]] = []
        for b in bonds:
            payload = b.model_dump(mode="json")
            if b.duration_years > ZERO and b.ytm_pct > ZERO and curve:
                bench = interpolate_gcurve_yield(b.duration_years, curve)
                payload["g_curve_ytm_pct"] = format(bench, "f")
                payload["g_spread_bps"] = compute_g_spread_bps(b.ytm_pct, b.duration_years, curve)
            else:
                payload["g_curve_ytm_pct"] = None
                payload["g_spread_bps"] = None
            enriched.append(payload)
        return enriched

    def calculate_analytics(
        self,
        bond: BondSnapshot,
        lots: int,
        *,
        commission_pct: Decimal = DEFAULT_BOND_COMMISSION_PCT,
        price_pct_override: Decimal | None = None,
        as_of: date | None = None,
    ) -> BondAnalyticsCalc:
        """Compute full pure Decimal bond calculator payload with rate shocks & coupons."""
        if isinstance(lots, bool) or lots < 1:
            raise ValueError("Количество лотов должно быть целым числом >= 1.")
        if commission_pct < ZERO or commission_pct >= Decimal("10"):
            raise ValueError("Комиссия должна быть в диапазоне [0; 10)%.")

        effective_price_pct = (
            q2(price_pct_override) if price_pct_override is not None else q2(bond.price_pct)
        )
        if effective_price_pct <= ZERO or effective_price_pct > Decimal("500"):
            raise ValueError("Цена облигации (%) должна быть в диапазоне (0; 500].")

        effective_ytm = (
            compute_approx_ytm_pct(
                effective_price_pct,
                bond.face_value_rub,
                bond.coupon_rate_pct,
                bond.years_to_maturity,
                accrued_interest_rub=bond.accrued_interest_rub,
                coupon_period_days=bond.coupon_period_days,
                coupon_value_rub=bond.coupon_value_rub,
            )
            if price_pct_override is not None
            else q2(bond.ytm_pct)
        )

        lots_dec = Decimal(lots)
        clean_price_rub = compute_clean_price_rub(effective_price_pct, bond.face_value_rub)
        dirty_price_rub = compute_dirty_price_rub(
            effective_price_pct, bond.face_value_rub, bond.accrued_interest_rub
        )
        clean_cost_rub = q2(clean_price_rub * lots_dec)
        accrued_interest_total_rub = q2(bond.accrued_interest_rub * lots_dec)
        dirty_cost_rub = q2(clean_cost_rub + accrued_interest_total_rub)
        commission_rub = q2(dirty_cost_rub * commission_pct / HUNDRED)
        total_debit_rub = q2(dirty_cost_rub + commission_rub)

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

        mac_dur, mod_dur, convexity = compute_modified_duration_and_convexity(
            face_value_rub=bond.face_value_rub,
            coupon_value_rub=bond.coupon_value_rub,
            coupon_rate_pct=bond.coupon_rate_pct,
            coupon_period_days=bond.coupon_period_days,
            ytm_pct=effective_ytm,
            years_to_maturity=bond.years_to_maturity,
        )
        if mac_dur <= ZERO and bond.duration_years > ZERO:
            mac_dur = compute_macaulay_duration_years(
                effective_price_pct,
                bond.face_value_rub,
                bond.coupon_value_rub,
                bond.coupon_period_days,
                effective_ytm,
                bond.years_to_maturity,
                accrued_interest_rub=bond.accrued_interest_rub,
                coupon_rate_pct=bond.coupon_rate_pct,
            )
            mod_dur = (
                q2(mac_dur / (ONE + effective_ytm / HUNDRED))
                if effective_ytm > Decimal("-90")
                else mac_dur
            )

        curve = self.get_gcurve().points
        g_curve_ytm: Decimal | None = None
        g_spread_bps: int | None = None
        if curve and mac_dur > ZERO and effective_ytm > ZERO:
            g_curve_ytm = interpolate_gcurve_yield(mac_dur, curve)
            g_spread_bps = compute_g_spread_bps(effective_ytm, mac_dur, curve)

        rate_shocks = compute_rate_shocks(
            face_value_rub=bond.face_value_rub,
            coupon_value_rub=bond.coupon_value_rub,
            coupon_rate_pct=bond.coupon_rate_pct,
            coupon_period_days=bond.coupon_period_days,
            accrued_interest_rub=bond.accrued_interest_rub,
            base_price_pct=effective_price_pct,
            base_ytm_pct=effective_ytm,
            years_to_maturity=bond.years_to_maturity,
            lots=lots,
        )
        upcoming_coupons = build_upcoming_coupons(bond, lots, as_of=as_of)

        return BondAnalyticsCalc(
            secid=bond.secid,
            name=bond.name,
            lots=lots,
            face_value_rub=q2(bond.face_value_rub),
            price_pct=effective_price_pct,
            clean_price_rub=clean_price_rub,
            dirty_price_rub=dirty_price_rub,
            accrued_interest_rub=q2(bond.accrued_interest_rub),
            commission_pct=(
                q4(commission_pct) if commission_pct != q2(commission_pct) else q2(commission_pct)
            ),
            clean_cost_rub=clean_cost_rub,
            accrued_interest_total_rub=accrued_interest_total_rub,
            dirty_cost_rub=dirty_cost_rub,
            commission_rub=commission_rub,
            total_debit_rub=total_debit_rub,
            annual_coupon_rub=annual_coupon_rub,
            tax_13_rub=tax_13_rub,
            net_annual_coupon_rub=net_annual_coupon_rub,
            current_yield_pct=current_yield_pct,
            ytm_pct=effective_ytm,
            years_to_maturity=q2(bond.years_to_maturity),
            macaulay_duration_years=mac_dur,
            modified_duration_years=mod_dur,
            convexity=convexity,
            g_spread_bps=g_spread_bps,
            g_curve_ytm_pct=g_curve_ytm,
            rate_shocks=rate_shocks,
            upcoming_coupons=upcoming_coupons,
        )

    def price_from_ytm(
        self,
        bond: BondSnapshot,
        target_ytm_pct: Decimal,
        lots: int,
        *,
        commission_pct: Decimal = DEFAULT_BOND_COMMISSION_PCT,
    ) -> BondPriceFromYtmResult:
        if isinstance(lots, bool) or lots < 1:
            raise ValueError("lots должен быть целым числом >= 1.")
        if not target_ytm_pct.is_finite() or target_ytm_pct <= Decimal("-90"):
            raise ValueError("target_ytm_pct должен быть конечным и больше -90.")
        coupon = _effective_coupon_value(
            bond.face_value_rub,
            bond.coupon_rate_pct,
            bond.coupon_period_days,
            bond.coupon_value_rub,
        )
        flows = _build_cashflows(
            bond.face_value_rub, coupon, bond.coupon_period_days, bond.years_to_maturity
        )
        dirty = _dirty_price_from_ytm(flows, target_ytm_pct)
        clean = dirty - bond.accrued_interest_rub
        if clean <= ZERO:
            raise ValueError("Заданная доходность даёт неположительную чистую цену.")
        price_pct = q4(clean / bond.face_value_rub * HUNDRED)
        clean_price = q2(clean)
        nkd = q2(bond.accrued_interest_rub)
        dirty_price = q2(clean_price + nkd)
        total_before_fee = q2(dirty_price * Decimal(lots))
        fee = q2(total_before_fee * commission_pct / HUNDRED)
        return BondPriceFromYtmResult(
            price_pct=price_pct,
            clean_price_rub=clean_price,
            nkd_rub=nkd,
            dirty_price_rub=dirty_price,
            total_cost_rub=q2(total_before_fee + fee),
            estimated_fee_rub=fee,
        )
