"""Stage 18A/18B option contract domain model foundation (strict Decimal, zero float math)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator

from src.domain.models import ZERO, DecimalModel
from src.domain.risk_engine import parse_strict_decimal

OptionType = Literal["CALL", "PUT"]
OptionSettlementType = Literal["SETTLEMENT", "DELIVERY"]


class OptionContractSpec(DecimalModel):
    """Specification of a single MOEX/FORTS option contract (``board="ROPD"``)."""

    ticker: str
    underlying: str
    strike: Decimal
    expiry_date: date
    option_type: OptionType
    settlement_type: OptionSettlementType = "SETTLEMENT"
    central_strike: Decimal | None = None
    lot: int = Field(default=1, ge=1, le=1_000_000)
    price_step: Decimal = Decimal("1")
    step_price: Decimal = Decimal("1")
    board: str = "ROPD"
    currency: str = "RUB"

    @field_validator(
        "strike",
        "central_strike",
        "price_step",
        "step_price",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("strike", "price_step", "step_price")
    @classmethod
    def _validate_positive(cls, value: Decimal, info: object) -> Decimal:
        if value <= ZERO:
            raise ValueError(f"{getattr(info, 'field_name', 'value')} должен быть больше нуля.")
        return value

    @property
    def point_value(self) -> Decimal:
        """Exact RUB value of a 1.0 quote move per single contract."""
        return self.step_price / self.price_step

    @property
    def unit_multiplier(self) -> Decimal:
        """Exact RUB value of a 1.0 quote move per lot."""
        return Decimal(self.lot) * self.point_value


class OptionChainSnapshot(DecimalModel):
    """Point-in-time option chain snapshot for one underlying and expiration date."""

    underlying: str
    expiry_date: date
    spot_price: Decimal | None = None
    central_strike: Decimal | None = None
    contracts: list[OptionContractSpec] = Field(default_factory=list)
    updated_at: datetime | None = None

    @field_validator("spot_price", "central_strike", mode="before")
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))
