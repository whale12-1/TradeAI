"""MOEX exchange-specific instrument state exposed to API and risk checks."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from src.brokers.base import TimeInForce
from src.domain.instruments import get_instrument_spec
from src.domain.models import DecimalModel


class ExchangeSpecView(DecimalModel):
    ticker: str
    board: str
    asset_class: str
    lot_size: int
    price_step: Decimal
    step_price: Decimal
    point_value: Decimal
    initial_margin_rub: Decimal | None = None
    default_long_funding_bps_per_day: Decimal | None = None
    default_short_funding_bps_per_day: Decimal | None = None
    execution_blocked: bool = False
    clearing_windows_msk: tuple[tuple[str, str], ...] = ()
    price_limit_up: Decimal | None = None
    price_limit_down: Decimal | None = None
    open_interest: int | None = None
    open_interest_delta: int | None = None
    trading_status: str | None = None
    is_discrete_auction: bool | None = None
    market_data_updated_at: datetime | None = None
    market_data_stale: bool = True
    supported_time_in_force: tuple[TimeInForce, ...] = ("DAY", "IOC", "FOK")
    dlong: Decimal | None = None
    dshort: Decimal | None = None


def build_exchange_spec(ticker: str, wide_instrument: object | None) -> ExchangeSpecView:
    symbol = ticker.upper().strip()
    spec = get_instrument_spec(symbol)
    updated = getattr(wide_instrument, "updated_at", None)
    stale = True
    if isinstance(updated, datetime):
        normalized = updated if updated.tzinfo is not None else updated.replace(tzinfo=UTC)
        stale = (datetime.now(tz=UTC) - normalized.astimezone(UTC)).total_seconds() > 120
    supported_tif: tuple[TimeInForce, ...] = (
        ()
        if spec.asset_class == "moex_index"
        else ("DAY", "IOC")
        if spec.board in ("RFUD", "SPBFUT", "SPBDMFUT")
        else ("DAY", "IOC", "FOK")
    )
    return ExchangeSpecView(
        ticker=symbol,
        board=str(getattr(wide_instrument, "board", spec.board)),
        asset_class=spec.asset_class,
        lot_size=spec.lot_size,
        price_step=spec.price_step,
        step_price=spec.step_price,
        point_value=spec.point_value,
        initial_margin_rub=spec.initial_margin_rub,
        default_long_funding_bps_per_day=spec.default_long_funding_bps_per_day,
        default_short_funding_bps_per_day=spec.default_short_funding_bps_per_day,
        execution_blocked=spec.asset_class == "moex_index",
        clearing_windows_msk=spec.clearing_windows_msk,
        price_limit_up=getattr(wide_instrument, "price_limit_up", None),
        price_limit_down=getattr(wide_instrument, "price_limit_down", None),
        open_interest=getattr(wide_instrument, "open_interest", None),
        open_interest_delta=getattr(wide_instrument, "open_interest_delta", None),
        trading_status=getattr(wide_instrument, "trading_status", None),
        is_discrete_auction=getattr(wide_instrument, "is_discrete_auction", None),
        market_data_updated_at=updated if isinstance(updated, datetime) else None,
        market_data_stale=stale,
        supported_time_in_force=supported_tif,
    )
