"""Explicit instrument specifications for MOEX equities and FORTS perpetual futures.

All monetary values, price steps, step prices, and ``point_value = step_price / price_step``
ratios are strictly :class:`decimal.Decimal`.

FORTS perpetual specs (``MINSTEP``, ``STEPPRICE``, ``LOTVOLUME``) are verified directly
against MOEX ISS ``engines/futures/markets/forts/boards/RFUD/securities.json``:

* ``CNYRUBF``: ``MINSTEP=0.001``, ``STEPPRICE=1.0``, ``LOTVOLUME=1000`` → ``point_value=1000``
* ``GLDRUBF``: ``MINSTEP=0.1``, ``STEPPRICE=0.1``, ``LOTVOLUME=1`` → ``point_value=1``
* ``IMOEXF``: ``MINSTEP=0.5``, ``STEPPRICE=5.0``, ``LOTVOLUME=10`` → ``point_value=10``
* ``USDRUBF``: ``MINSTEP=0.01``, ``STEPPRICE=10.0``, ``LOTVOLUME=1000`` → ``point_value=1000``
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator

from src.domain.models import ZERO, DecimalModel, compute_commission, q2
from src.domain.risk_engine import parse_strict_decimal
from src.domain.universe import (
    DEFAULT_TICKER_META,
    EXTENDED_FORTS_PERPETUAL_TICKERS,
    EXTENDED_FORTS_STAGE17A_TICKERS,
    NEO_PERP_META,
    NEO_PERP_TICKERS,
    PREF_EQUITY_META,
    get_ticker_meta,
)

InstrumentAssetClass = Literal[
    "moex_equity", "forts_futures", "neo_perp", "moex_index", "moex_bond", "moex_etf"
]
RiskCluster = Literal[
    "FX_RUB",
    "RU_INDEX",
    "RU_EQUITY",
    "RU_BANKS",
    "RU_OIL",
    "RU_METALS",
    "RU_TECH",
    "RU_TELECOM",
    "RU_FERT",
    "COMMODITIES_ENERGY",
    "COMMODITIES_METALS",
    "COMMODITIES_AGRI",
    "GLOBAL_EQUITY",
    "FX_G10",
    "RU_MACRO",
    "METALS",
    "CRYPTO",
    "US_TECH",
    "RU_BOND",
    "MONEY_MARKET",
]
FeeModel = Literal["percent_notional", "fixed_rub_per_contract"]

_DEFAULT_EQUITY_COMMISSION_PCT = Decimal("0.05")
# Stage 17C realistic TQBR active tariff (4 bps per side, 0 bps daily funding).
TQBR_ACTIVE_COMMISSION_PCT = Decimal("0.04")
TQBR_DEFAULT_SLIPPAGE_BPS = Decimal("4.0")
_DEFAULT_EQUITY_MINSTEP = Decimal("0.01")
FORTS_ASYMMETRIC_LONG_FUNDING_BPS = Decimal("5.00")
FORTS_ASYMMETRIC_SHORT_FUNDING_BPS = Decimal("0.00")
FundingPreset = Literal["zero", "asymmetric", "symmetric", "per_instrument_asymmetric"]
FORTS_FUNDING_PRESETS: dict[FundingPreset, tuple[Decimal, Decimal]] = {
    "zero": (ZERO, ZERO),
    "asymmetric": (FORTS_ASYMMETRIC_LONG_FUNDING_BPS, FORTS_ASYMMETRIC_SHORT_FUNDING_BPS),
    "symmetric": (FORTS_ASYMMETRIC_LONG_FUNDING_BPS, FORTS_ASYMMETRIC_LONG_FUNDING_BPS),
    "per_instrument_asymmetric": (
        FORTS_ASYMMETRIC_LONG_FUNDING_BPS,
        FORTS_ASYMMETRIC_SHORT_FUNDING_BPS,
    ),
}
_DEFAULT_FORTS_CLEARING_MSK: tuple[tuple[str, str], ...] = (
    ("14:00", "14:05"),
    ("18:50", "19:05"),
)


class InstrumentSpec(DecimalModel):
    """Contract, fee, tick-size, and session specification for one tradable instrument."""

    ticker: str
    asset_class: InstrumentAssetClass = "moex_equity"
    board: str = "TQBR"
    fee_model: FeeModel = "percent_notional"
    commission_pct: Decimal = _DEFAULT_EQUITY_COMMISSION_PCT
    fixed_rub_per_contract: Decimal = ZERO
    lot_size: int = Field(default=1, ge=1, le=1_000_000)
    price_step: Decimal = _DEFAULT_EQUITY_MINSTEP
    step_price: Decimal = _DEFAULT_EQUITY_MINSTEP
    overnight_funding_bps_per_day: Decimal = ZERO
    long_funding_bps_per_day: Decimal | None = None
    short_funding_bps_per_day: Decimal | None = None
    default_long_funding_bps_per_day: Decimal = ZERO
    default_short_funding_bps_per_day: Decimal = ZERO
    short_borrow_bps_per_day: Decimal = Decimal("5.00")
    short_allowed: bool = False
    sessions: tuple[str, ...] = ("morning", "main", "evening")
    clearing_windows_msk: tuple[tuple[str, str], ...] = ()
    initial_margin_rub: Decimal | None = None
    lot_volume: int | None = None
    risk_cluster: RiskCluster = "RU_EQUITY"
    intraday_commission_bps: Decimal | None = None
    force_eod_flat: bool = False
    eod_flat_time_msk: str = "23:40"
    # Stage 17B bond & money-market fields (strict Decimal).
    is_bond: bool = False
    quote_is_percent_of_par: bool = False
    face_value: Decimal = Decimal("1000")
    annual_coupon_pct: Decimal = ZERO
    # Stage 17E continuous dated commodity future metadata.
    is_continuous_future: bool = False
    underlying_prefix: str | None = None
    active_front_contract: str | None = None
    front_last_trade_date: str | None = None

    @field_validator(
        "commission_pct",
        "fixed_rub_per_contract",
        "price_step",
        "step_price",
        "overnight_funding_bps_per_day",
        "long_funding_bps_per_day",
        "short_funding_bps_per_day",
        "default_long_funding_bps_per_day",
        "default_short_funding_bps_per_day",
        "short_borrow_bps_per_day",
        "initial_margin_rub",
        "intraday_commission_bps",
        "face_value",
        "annual_coupon_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("price_step", "step_price")
    @classmethod
    def _validate_positive_step(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть больше нуля.")
        return value

    @field_validator(
        "fixed_rub_per_contract",
        "overnight_funding_bps_per_day",
        "short_borrow_bps_per_day",
    )
    @classmethod
    def _validate_non_negative(cls, value: Decimal, info: object) -> Decimal:
        if value < ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} не может быть отрицательным.")
        return value

    @property
    def point_value(self) -> Decimal:
        """Exact RUB value of a 1.0 quote move per unit/contract (``step_price / price_step``)."""
        return self.step_price / self.price_step

    @property
    def unit_multiplier(self) -> Decimal:
        """RUB value of a 1.0 quote move per single lot (``lot_size * point_value``).

        For bonds quoted in percent of par (``quote_is_percent_of_par=True``), a 1.0%
        quote move equals ``face_value / 100`` RUB per bond (e.g. ``10.00 ₽`` for a
        ``1000 ₽`` OFZ), multiplied by ``lot_size``.
        """
        if self.is_bond and self.quote_is_percent_of_par:
            return Decimal(self.lot_size) * (self.face_value / Decimal("100"))
        return Decimal(self.lot_size) * self.point_value

    def quote_to_rub(self, quote_price: Decimal) -> Decimal:
        """Convert a quote price into RUB per single unit/bond."""
        if self.is_bond and self.quote_is_percent_of_par:
            return quote_price * self.face_value / Decimal("100")
        return quote_price

    def daily_coupon_rub(self, qty: int, days_elapsed: int) -> Decimal:
        """Compute honest positive coupon carry for a LONG bond position (strict Decimal)."""
        if not self.is_bond or qty <= 0 or days_elapsed <= 0 or self.annual_coupon_pct <= ZERO:
            return ZERO
        return q2(
            self.face_value
            * (self.annual_coupon_pct / Decimal("100"))
            / Decimal("365")
            * Decimal(days_elapsed)
            * Decimal(qty)
        )

    def leg_commission_rub(
        self,
        notional_rub: Decimal,
        lots: int,
        *,
        is_intraday: bool = False,
    ) -> Decimal:
        """Compute one-leg commission (entry or exit) under the configured fee model."""
        if lots <= 0:
            return ZERO
        if is_intraday and self.intraday_commission_bps is not None:
            return q2(notional_rub * self.intraday_commission_bps / Decimal("10000"))
        if self.fee_model == "fixed_rub_per_contract":
            return q2(self.fixed_rub_per_contract * Decimal(lots))
        return compute_commission(notional_rub, self.commission_pct)

    def effective_funding_bps_per_day(self, direction: Literal["LONG", "SHORT"]) -> Decimal:
        """Return signed funding rate in bps/day (``>0`` = cost paid, ``<0`` = carry credit).

        Honors explicit ``long_funding_bps_per_day`` / ``short_funding_bps_per_day`` overrides
        and falls back to symmetric ``overnight_funding_bps_per_day`` for backward compatibility.
        """
        if direction == "LONG" and self.long_funding_bps_per_day is not None:
            return self.long_funding_bps_per_day
        if direction == "SHORT" and self.short_funding_bps_per_day is not None:
            return self.short_funding_bps_per_day
        return self.overnight_funding_bps_per_day

    def asymmetric_funding_bps(self) -> tuple[Decimal, Decimal]:
        """Return conservative per-instrument asymmetric funding ``(long_bps, short_bps)``.

        Positive carry credits on shorts (values ``< 0``) are floored at ``0.00`` so
        backtests never rely on optimistic short carry income.
        """
        long_rate = self.default_long_funding_bps_per_day
        short_rate = (
            self.default_short_funding_bps_per_day
            if self.default_short_funding_bps_per_day > ZERO
            else ZERO
        )
        return long_rate, short_rate


def resolve_funding_preset_bps(
    preset: FundingPreset,
    spec: InstrumentSpec | None = None,
) -> tuple[Decimal, Decimal]:
    """Resolve ``(long_bps, short_bps)`` for a named funding preset."""
    if preset == "per_instrument_asymmetric":
        if spec is not None and spec.asset_class in ("forts_futures", "neo_perp"):
            return spec.asymmetric_funding_bps()
        if spec is not None:
            return ZERO, ZERO
    return FORTS_FUNDING_PRESETS[preset]


# Verified TQBR MINSTEP values from MOEX ISS (2026-12-20).
EQUITY_PRICE_STEPS: dict[str, Decimal] = {
    "AFLT": Decimal("0.01"),
    "ALRS": Decimal("0.01"),
    "CHMF": Decimal("0.2"),
    "GAZP": Decimal("0.01"),
    "GMKN": Decimal("0.02"),
    "IRAO": Decimal("0.0005"),
    "LKOH": Decimal("0.5"),
    "MOEX": Decimal("0.01"),
    "MTSS": Decimal("0.05"),
    "NLMK": Decimal("0.02"),
    "NVTK": Decimal("0.1"),
    "PHOR": Decimal("1"),
    "PLZL": Decimal("0.2"),
    "ROSN": Decimal("0.05"),
    "SBER": Decimal("0.01"),
    "SBERP": Decimal("0.01"),
    "SNGS": Decimal("0.005"),
    "SNGSP": Decimal("0.005"),
    "T": Decimal("0.02"),
    "TATN": Decimal("0.1"),
    "TATNP": Decimal("0.1"),
    "VTBR": Decimal("0.005"),
    "YDEX": Decimal("0.5"),
}

# Explicit sector risk clusters for TQBR equities & prefs (Stage 17C ClusterCap).
EQUITY_RISK_CLUSTERS: dict[str, RiskCluster] = {
    "SBER": "RU_BANKS",
    "SBERP": "RU_BANKS",
    "T": "RU_BANKS",
    "VTBR": "RU_BANKS",
    "MOEX": "RU_BANKS",
    "LKOH": "RU_OIL",
    "GAZP": "RU_OIL",
    "ROSN": "RU_OIL",
    "NVTK": "RU_OIL",
    "TATN": "RU_OIL",
    "TATNP": "RU_OIL",
    "SNGS": "RU_OIL",
    "SNGSP": "RU_OIL",
    "GMKN": "RU_METALS",
    "PLZL": "RU_METALS",
    "CHMF": "RU_METALS",
    "NLMK": "RU_METALS",
    "ALRS": "RU_METALS",
    "YDEX": "RU_TECH",
    "MTSS": "RU_TELECOM",
    "PHOR": "RU_FERT",
}


# Verified RFUD perpetual specs from MOEX ISS (2026-12-20).
# Fixed RUB fee per contract per side is a conservative MOEX exchange + clearing + broker estimate.
FORTS_INSTRUMENT_SPECS: dict[str, InstrumentSpec] = {
    "CNYRUBF": InstrumentSpec(
        ticker="CNYRUBF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.001"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("4.20"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("995.35"),
        lot_volume=1000,
        risk_cluster="FX_RUB",
    ),
    "GLDRUBF": InstrumentSpec(
        ticker="GLDRUBF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.1"),
        step_price=Decimal("0.1"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.50"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("987.00"),
        lot_volume=1,
        risk_cluster="METALS",
    ),
    "IMOEXF": InstrumentSpec(
        ticker="IMOEXF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("0.5"),
        step_price=Decimal("5.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("3.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("2182.93"),
        lot_volume=10,
        risk_cluster="RU_INDEX",
    ),
    "USDRUBF": InstrumentSpec(
        ticker="USDRUBF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("4.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("10.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("4.50"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("12532.65"),
        lot_volume=1000,
        risk_cluster="FX_RUB",
    ),
    "EURRUBF": InstrumentSpec(
        ticker="EURRUBF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("4.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("10.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("4.80"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("13423.72"),
        lot_volume=1000,
        risk_cluster="FX_RUB",
    ),
    "SBERF": InstrumentSpec(
        ticker="SBERF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("2.50"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("4599.00"),
        lot_volume=100,
        risk_cluster="RU_EQUITY",
    ),
    "GAZPF": InstrumentSpec(
        ticker="GAZPF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("4.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("1534.76"),
        lot_volume=100,
        risk_cluster="RU_EQUITY",
    ),
    # Verified SPBFUT / RFUD Stage 17A perpetuals from T-Invest sandbox (2026-12-21).
    "BTCUSDF": InstrumentSpec(
        ticker="BTCUSDF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("1"),
        step_price=Decimal("0.08345"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("957.65"),
        lot_volume=1,
        risk_cluster="CRYPTO",
    ),
    "ETHUSDF": InstrumentSpec(
        ticker="ETHUSDF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.1"),
        step_price=Decimal("0.08345"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("502.65"),
        lot_volume=1,
        risk_cluster="CRYPTO",
    ),
    "SOLUSDF": InstrumentSpec(
        ticker="SOLUSDF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("2053.17"),
        lot_volume=1,
        risk_cluster="CRYPTO",
    ),
    "AMDF": InstrumentSpec(
        ticker="AMDF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("9180.63"),
        lot_volume=1,
        risk_cluster="US_TECH",
    ),
    "AMZNF": InstrumentSpec(
        ticker="AMZNF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("3310.78"),
        lot_volume=1,
        risk_cluster="US_TECH",
    ),
    "TSLAF": InstrumentSpec(
        ticker="TSLAF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("7455.99"),
        lot_volume=1,
        risk_cluster="US_TECH",
    ),
    "SP500F": InstrumentSpec(
        ticker="SP500F",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.1"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("4.50"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("4879.12"),
        lot_volume=1,
        risk_cluster="US_TECH",
    ),
    "RGBIF": InstrumentSpec(
        ticker="RGBIF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=Decimal("3.00"),
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("974.75"),
        lot_volume=100,
        risk_cluster="RU_INDEX",
    ),
    # Stage 17E dated FORTS commodity futures (BR_CONT / NG_CONT / SV_CONT / GD_CONT).
    # Verified live from MOEX ISS & T-Invest sandbox (2026-12-21, USD/RUB ~83.4458).
    # Dated futures have 0.00 bps/day perpetual funding; rolls incur round-trip costs.
    "BR_CONT": InstrumentSpec(
        ticker="BR_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("5.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("15876.83"),
        lot_volume=10,
        risk_cluster="COMMODITIES_ENERGY",
        is_continuous_future=True,
        underlying_prefix="BR",
        active_front_contract="BRF7",
        front_last_trade_date="2027-01-04",
    ),
    "NG_CONT": InstrumentSpec(
        ticker="NG_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("4.00"),
        lot_size=1,
        price_step=Decimal("0.001"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("7249.98"),
        lot_volume=100,
        risk_cluster="COMMODITIES_ENERGY",
        is_continuous_future=True,
        underlying_prefix="NG",
        active_front_contract="NGF7",
        front_last_trade_date="2027-01-27",
    ),
    "SV_CONT": InstrumentSpec(
        ticker="SV_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("4.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("6226.18"),
        lot_volume=10,
        risk_cluster="COMMODITIES_METALS",
        is_continuous_future=True,
        underlying_prefix="SV",
        active_front_contract="SVH7",
        front_last_trade_date="2027-03-19",
    ),
    "GD_CONT": InstrumentSpec(
        ticker="GD_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("6.00"),
        lot_size=1,
        price_step=Decimal("0.1"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("23492.57"),
        lot_volume=1,
        risk_cluster="COMMODITIES_METALS",
        is_continuous_future=True,
        underlying_prefix="GD",
        active_front_contract="GDH7",
        front_last_trade_date="2027-03-19",
    ),
    # Stage 17F verified liquid FORTS commodity futures (MOEX ISS & T-Invest sandbox).
    "PT_CONT": InstrumentSpec(
        ticker="PT_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("5.00"),
        lot_size=1,
        price_step=Decimal("0.1"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("15526.34"),
        lot_volume=1,
        risk_cluster="COMMODITIES_METALS",
        is_continuous_future=True,
        underlying_prefix="PT",
        active_front_contract="PTH7",
        front_last_trade_date="2027-03-19",
    ),
    "PD_CONT": InstrumentSpec(
        ticker="PD_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("5.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("14828.19"),
        lot_volume=1,
        risk_cluster="COMMODITIES_METALS",
        is_continuous_future=True,
        underlying_prefix="PD",
        active_front_contract="PDH7",
        front_last_trade_date="2027-03-19",
    ),
    "CE_CONT": InstrumentSpec(
        ticker="CE_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("953.50"),
        lot_volume=10,
        risk_cluster="COMMODITIES_METALS",
        is_continuous_future=True,
        underlying_prefix="CE",
        active_front_contract="CEH7",
        front_last_trade_date="2027-03-16",
    ),
    "CC_CONT": InstrumentSpec(
        ticker="CC_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("0.1"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("864.32"),
        lot_volume=10,
        risk_cluster="COMMODITIES_AGRI",
        is_continuous_future=True,
        underlying_prefix="CC",
        active_front_contract="CCG7",
        front_last_trade_date="2027-02-22",
    ),
    # Stage 18A verified global futures (MOEX ISS RFUD, 2026-12-21, 0 bps daily funding).
    "SF_CONT": InstrumentSpec(
        ticker="SF_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("5404.08"),
        lot_volume=1,
        risk_cluster="GLOBAL_EQUITY",
        is_continuous_future=True,
        underlying_prefix="SF",
        active_front_contract="SFH7",
        front_last_trade_date="2027-03-19",
    ),
    "NA_CONT": InstrumentSpec(
        ticker="NA_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("0.83446"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("2323.02"),
        lot_volume=1,
        risk_cluster="GLOBAL_EQUITY",
        is_continuous_future=True,
        underlying_prefix="NA",
        active_front_contract="NAH7",
        front_last_trade_date="2027-03-19",
    ),
    "HS_CONT": InstrumentSpec(
        ticker="HS_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("1.50"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("0.10648"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("239.34"),
        lot_volume=1,
        risk_cluster="GLOBAL_EQUITY",
        is_continuous_future=True,
        underlying_prefix="HS",
        active_front_contract="HSH7",
        front_last_trade_date="2027-03-19",
    ),
    "DX_CONT": InstrumentSpec(
        ticker="DX_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("0.89379"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("1671.39"),
        lot_volume=1,
        risk_cluster="GLOBAL_EQUITY",
        is_continuous_future=True,
        underlying_prefix="DX",
        active_front_contract="DXH7",
        front_last_trade_date="2027-03-19",
    ),
    "N2_CONT": InstrumentSpec(
        ticker="N2_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("1.50"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("0.05173"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("518.25"),
        lot_volume=1,
        risk_cluster="GLOBAL_EQUITY",
        is_continuous_future=True,
        underlying_prefix="N2",
        active_front_contract="N2H7",
        front_last_trade_date="2027-03-19",
    ),
    "ED_CONT": InstrumentSpec(
        ticker="ED_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.0001"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("5952.46"),
        lot_volume=1000,
        risk_cluster="FX_G10",
        is_continuous_future=True,
        underlying_prefix="ED",
        active_front_contract="EDH7",
        front_last_trade_date="2027-03-18",
    ),
    "JP_CONT": InstrumentSpec(
        ticker="JP_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("5.1733"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("9752.42"),
        lot_volume=1000,
        risk_cluster="FX_G10",
        is_continuous_future=True,
        underlying_prefix="JP",
        active_front_contract="JPH7",
        front_last_trade_date="2027-03-18",
    ),
    "GU_CONT": InstrumentSpec(
        ticker="GU_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("0.0001"),
        step_price=Decimal("8.34458"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("13248.97"),
        lot_volume=1000,
        risk_cluster="FX_G10",
        is_continuous_future=True,
        underlying_prefix="GU",
        active_front_contract="GUH7",
        front_last_trade_date="2027-03-18",
    ),
    "UC_CONT": InstrumentSpec(
        ticker="UC_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("0.001"),
        step_price=Decimal("12.3974"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("8423.18"),
        lot_volume=1000,
        risk_cluster="FX_G10",
        is_continuous_future=True,
        underlying_prefix="UC",
        active_front_contract="UCH7",
        front_last_trade_date="2027-03-18",
    ),
    "RB_CONT": InstrumentSpec(
        ticker="RB_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("1.50"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("1095.55"),
        lot_volume=100,
        risk_cluster="RU_MACRO",
        is_continuous_future=True,
        underlying_prefix="RB",
        active_front_contract="RBH7",
        front_last_trade_date="2027-02-26",
    ),
    "MIX_CONT": InstrumentSpec(
        ticker="MIX_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("5.00"),
        lot_size=1,
        price_step=Decimal("25.0"),
        step_price=Decimal("25.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("26656.28"),
        lot_volume=100,
        risk_cluster="RU_MACRO",
        is_continuous_future=True,
        underlying_prefix="MX",
        active_front_contract="MXH7",
        front_last_trade_date="2027-03-18",
    ),
    "RI_CONT": InstrumentSpec(
        ticker="RI_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("5.00"),
        lot_size=1,
        price_step=Decimal("10.0"),
        step_price=Decimal("16.68916"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("22120.97"),
        lot_volume=100,
        risk_cluster="RU_MACRO",
        is_continuous_future=True,
        underlying_prefix="RI",
        active_front_contract="RIH7",
        front_last_trade_date="2027-03-18",
    ),
    "SI_CONT": InstrumentSpec(
        ticker="SI_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("3.00"),
        lot_size=1,
        price_step=Decimal("1.0"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("13286.49"),
        lot_volume=1000,
        risk_cluster="RU_MACRO",
        is_continuous_future=True,
        underlying_prefix="Si",
        active_front_contract="SiH7",
        front_last_trade_date="2027-03-18",
    ),
    "CR_CONT": InstrumentSpec(
        ticker="CR_CONT",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        commission_pct=Decimal("0.01"),
        fixed_rub_per_contract=Decimal("1.50"),
        lot_size=1,
        price_step=Decimal("0.001"),
        step_price=Decimal("1.0"),
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=ZERO,
        default_short_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        initial_margin_rub=Decimal("1260.84"),
        lot_volume=1000,
        risk_cluster="RU_MACRO",
        is_continuous_future=True,
        underlying_prefix="CR",
        active_front_contract="CRH7",
        front_last_trade_date="2027-03-18",
    ),
}

# Verified SPBDMFUT neo-asset perpetual specs from T-Invest sandbox (2026-12-21).
# Quoted in USD, settled in RUB: minPriceIncrement=0.01, minPriceIncrementAmount=0.8317
# => point_value = 0.8317 / 0.01 = 83.17 RUB per $1.00 move.
# Intraday round-trips have 0% commission; overnight carries key-rate + markup funding.
_NEO_PERP_STEP_PRICE_RUB = Decimal("0.8317")
_NEO_PERP_OVERNIGHT_BPS = Decimal("6.50")


def _neo_perp_spec(ticker: str) -> InstrumentSpec:
    return InstrumentSpec(
        ticker=ticker,
        asset_class="neo_perp",
        board="SPBDMFUT",
        fee_model="percent_notional",
        commission_pct=ZERO,
        fixed_rub_per_contract=ZERO,
        intraday_commission_bps=ZERO,
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=_NEO_PERP_STEP_PRICE_RUB,
        overnight_funding_bps_per_day=ZERO,
        default_long_funding_bps_per_day=_NEO_PERP_OVERNIGHT_BPS,
        default_short_funding_bps_per_day=_NEO_PERP_OVERNIGHT_BPS,
        short_borrow_bps_per_day=ZERO,
        short_allowed=True,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=(),
        initial_margin_rub=None,
        lot_volume=1,
        risk_cluster="US_TECH",
        force_eod_flat=True,
        eod_flat_time_msk="23:40",
    )


NEO_PERP_INSTRUMENT_SPECS: dict[str, InstrumentSpec] = {
    t: _neo_perp_spec(t) for t in NEO_PERP_TICKERS
}


def _ofz_spec(ticker: str, annual_coupon_pct: str) -> InstrumentSpec:
    # Verified TQOB OFZ-PD specs from MOEX ISS (2026-12-21):
    # face_value = 1000 RUB, MINSTEP = 0.001% = 0.01 RUB per bond => point_value = 10 RUB per 1%.
    return InstrumentSpec(
        ticker=ticker,
        asset_class="moex_bond",
        board="TQOB",
        fee_model="percent_notional",
        commission_pct=Decimal("0.04"),
        fixed_rub_per_contract=ZERO,
        lot_size=1,
        price_step=Decimal("0.001"),
        step_price=Decimal("0.01"),
        overnight_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=False,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=(),
        initial_margin_rub=None,
        lot_volume=1,
        risk_cluster="RU_BOND",
        is_bond=True,
        quote_is_percent_of_par=True,
        face_value=Decimal("1000"),
        annual_coupon_pct=Decimal(annual_coupon_pct),
    )


def _money_market_spec(ticker: str) -> InstrumentSpec:
    # Price series already embeds accrued money-market yield => annual_coupon_pct = 0.
    return InstrumentSpec(
        ticker=ticker,
        asset_class="moex_etf",
        board="TQTF",
        fee_model="percent_notional",
        commission_pct=ZERO,
        fixed_rub_per_contract=ZERO,
        lot_size=1,
        price_step=Decimal("0.0001"),
        step_price=Decimal("0.0001"),
        overnight_funding_bps_per_day=ZERO,
        short_borrow_bps_per_day=ZERO,
        short_allowed=False,
        sessions=("morning", "main", "evening"),
        clearing_windows_msk=(),
        initial_margin_rub=None,
        lot_volume=1,
        risk_cluster="MONEY_MARKET",
        is_bond=False,
        quote_is_percent_of_par=False,
        face_value=Decimal("1000"),
        annual_coupon_pct=ZERO,
    )


LIQUID_BOND_INSTRUMENT_SPECS: dict[str, InstrumentSpec] = {
    "RU000A107D58": _ofz_spec("RU000A107D58", "13.85").model_copy(update={"board": "TQCB"}),
    "SU26238RMFS4": _ofz_spec("SU26238RMFS4", "7.10"),
    "SU26243RMFS4": _ofz_spec("SU26243RMFS4", "9.80"),
    "SU26244RMFS2": _ofz_spec("SU26244RMFS2", "11.25"),
    "SU26246RMFS7": _ofz_spec("SU26246RMFS7", "12.00"),
    "SU26247RMFS5": _ofz_spec("SU26247RMFS5", "12.25"),
    "SU26248RMFS3": _ofz_spec("SU26248RMFS3", "12.25"),
}

MONEY_MARKET_INSTRUMENT_SPECS: dict[str, InstrumentSpec] = {
    "LQDT": _money_market_spec("LQDT"),
    "TMON": _money_market_spec("TMON"),
}


def get_instrument_spec(
    ticker: str,
    *,
    lot_size_override: int | None = None,
    commission_pct_override: Decimal | None = None,
    fee_model_override: FeeModel | None = None,
    fixed_rub_per_contract_override: Decimal | None = None,
    overnight_funding_bps_override: Decimal | None = None,
    long_funding_bps_override: Decimal | None = None,
    short_funding_bps_override: Decimal | None = None,
    short_borrow_bps_override: Decimal | None = None,
) -> InstrumentSpec:
    """Resolve an :class:`InstrumentSpec` for ``ticker`` with optional caller overrides."""
    symbol = ticker.upper().strip()
    if symbol in FORTS_INSTRUMENT_SPECS:
        base = FORTS_INSTRUMENT_SPECS[symbol]
    elif symbol == FORTS_INSTRUMENT_SPECS["CR_CONT"].active_front_contract:
        base = FORTS_INSTRUMENT_SPECS["CR_CONT"].model_copy(
            update={"ticker": symbol, "is_continuous_future": False}
        )
    elif symbol in NEO_PERP_INSTRUMENT_SPECS:
        base = NEO_PERP_INSTRUMENT_SPECS[symbol]
    elif symbol in LIQUID_BOND_INSTRUMENT_SPECS:
        base = LIQUID_BOND_INSTRUMENT_SPECS[symbol]
    elif symbol in MONEY_MARKET_INSTRUMENT_SPECS:
        base = MONEY_MARKET_INSTRUMENT_SPECS[symbol]
    elif symbol in EXTENDED_FORTS_PERPETUAL_TICKERS or symbol in EXTENDED_FORTS_STAGE17A_TICKERS:
        base = InstrumentSpec(
            ticker=symbol,
            asset_class="forts_futures",
            board="RFUD",
            fee_model="fixed_rub_per_contract",
            commission_pct=Decimal("0.01"),
            fixed_rub_per_contract=Decimal("2.00"),
            lot_size=1,
            price_step=Decimal("0.01"),
            step_price=Decimal("0.01"),
            short_allowed=True,
            clearing_windows_msk=_DEFAULT_FORTS_CLEARING_MSK,
        )
    else:
        meta = get_ticker_meta(symbol)
        if meta is not None and meta.is_index:
            base = InstrumentSpec(
                ticker=symbol,
                asset_class="moex_index",
                board=meta.board,
                fee_model="percent_notional",
                commission_pct=ZERO,
                lot_size=1,
                price_step=Decimal("0.01"),
                step_price=Decimal("0.01"),
                short_allowed=False,
            )
        else:
            step = EQUITY_PRICE_STEPS.get(symbol, _DEFAULT_EQUITY_MINSTEP)
            lot = meta.lot_size if meta is not None else 1
            cluster: RiskCluster = EQUITY_RISK_CLUSTERS.get(symbol, "RU_EQUITY")
            base = InstrumentSpec(
                ticker=symbol,
                asset_class="moex_equity",
                board=meta.board if meta is not None else "TQBR",
                fee_model="percent_notional",
                commission_pct=_DEFAULT_EQUITY_COMMISSION_PCT,
                fixed_rub_per_contract=ZERO,
                lot_size=lot,
                price_step=step,
                step_price=step,
                overnight_funding_bps_per_day=ZERO,
                default_long_funding_bps_per_day=ZERO,
                default_short_funding_bps_per_day=ZERO,
                short_allowed=bool(meta.short_allowed) if meta is not None else False,
                risk_cluster=cluster,
            )

    updates: dict[str, object] = {}
    if lot_size_override is not None and lot_size_override >= 1:
        # Never override FORTS lot_size=1 with equity-style assumptions unless explicitly futures.
        updates["lot_size"] = lot_size_override
    if commission_pct_override is not None:
        updates["commission_pct"] = commission_pct_override
    if fee_model_override is not None:
        updates["fee_model"] = fee_model_override
    if fixed_rub_per_contract_override is not None:
        updates["fixed_rub_per_contract"] = fixed_rub_per_contract_override
    if overnight_funding_bps_override is not None:
        updates["overnight_funding_bps_per_day"] = overnight_funding_bps_override
    if long_funding_bps_override is not None:
        updates["long_funding_bps_per_day"] = long_funding_bps_override
    if short_funding_bps_override is not None:
        updates["short_funding_bps_per_day"] = short_funding_bps_override
    if short_borrow_bps_override is not None:
        updates["short_borrow_bps_per_day"] = short_borrow_bps_override
    return base.model_copy(update=updates) if updates else base


def list_instrument_specs() -> list[InstrumentSpec]:
    """Return specs for all known MOEX equities, prefs, FORTS perpetuals, neo-assets, and bonds."""
    all_tickers = sorted(
        set(DEFAULT_TICKER_META)
        | set(PREF_EQUITY_META)
        | set(FORTS_INSTRUMENT_SPECS)
        | set(NEO_PERP_META)
        | set(LIQUID_BOND_INSTRUMENT_SPECS)
        | set(MONEY_MARKET_INSTRUMENT_SPECS)
    )
    return [get_instrument_spec(ticker) for ticker in all_tickers]
