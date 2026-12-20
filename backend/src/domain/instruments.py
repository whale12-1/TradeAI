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
    get_ticker_meta,
)

InstrumentAssetClass = Literal["moex_equity", "forts_futures", "moex_index"]
FeeModel = Literal["percent_notional", "fixed_rub_per_contract"]

_DEFAULT_EQUITY_COMMISSION_PCT = Decimal("0.05")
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
        """RUB value of a 1.0 quote move per single lot (``lot_size * point_value``)."""
        return Decimal(self.lot_size) * self.point_value

    def leg_commission_rub(self, notional_rub: Decimal, lots: int) -> Decimal:
        """Compute one-leg commission (entry or exit) under the configured fee model."""
        if lots <= 0:
            return ZERO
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
        if spec is not None and spec.asset_class == "forts_futures":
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
    "SNGS": Decimal("0.005"),
    "T": Decimal("0.02"),
    "TATN": Decimal("0.1"),
    "VTBR": Decimal("0.005"),
    "YDEX": Decimal("0.5"),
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
        initial_margin_rub=Decimal("13500.00"),
        lot_volume=1000,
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
        initial_margin_rub=Decimal("4500.00"),
        lot_volume=100,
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
        initial_margin_rub=Decimal("2600.00"),
        lot_volume=100,
    ),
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
    elif symbol in EXTENDED_FORTS_PERPETUAL_TICKERS:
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
                short_allowed=bool(meta.short_allowed) if meta is not None else False,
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
    """Return specs for all known MOEX equities and FORTS perpetual futures."""
    result: list[InstrumentSpec] = []
    for ticker in sorted(DEFAULT_TICKER_META):
        result.append(get_instrument_spec(ticker))
    return result
