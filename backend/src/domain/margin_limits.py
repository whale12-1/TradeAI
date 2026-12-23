"""Exact Decimal broker margin-health response models."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from src.domain.models import BrokerMode, DecimalModel


class MarginLimitsView(DecimalModel):
    account_id: str | None
    mode: BrokerMode
    as_of: datetime | None
    source: Literal["tinvest", "paper", "unavailable"]
    npr1_rub: Decimal | None = None
    npr2_rub: Decimal | None = None
    uds_pct: Decimal | None = None
    margin_sufficiency_ratio: Decimal | None = None
    margin_status: Literal["NORMAL", "CAUTION", "MARGIN_CALL", "UNAVAILABLE"]
    leverage_ratio: Decimal | None = None
    cash_t0_rub: Decimal | None = None
    cash_t1_rub: Decimal | None = None
    free_cash_rub: Decimal | None = None
    blocked_go_rub: Decimal | None = None
    blocked_orders_rub: Decimal | None = None
    variation_margin_rub: Decimal | None = None
    data_issues: list[str] = []
