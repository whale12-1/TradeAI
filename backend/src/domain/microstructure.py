"""Pure Decimal orderbook and trade-tape microstructure analysis."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field

from src.domain.models import HUNDRED, ZERO, DecimalModel, Orderbook, TapePrint, q2, q4

_TEN_THOUSAND = Decimal("10000")
_TWO = Decimal("2")
_SIXTY = Decimal("60")
_ONE = Decimal("1")
_MICROSECOND_SCALE = Decimal("1000000")


class OrderbookWall(DecimalModel):
    """Detected resting liquidity wall exceeding a multiple of median level volume."""

    side: Literal["BID", "ASK"]
    price: Decimal
    lots: int
    notional_rub: Decimal
    multiple_of_median: Decimal
    distance_bps: Decimal


class MicrostructureSnapshot(DecimalModel):
    """Real-time pure-Decimal orderbook & tape microstructure snapshot."""

    ticker: str
    spread_bps: Decimal | None = None
    imbalance_ratio: Decimal | None = None
    bid_volume: int = 0
    ask_volume: int = 0
    tape_buy_pressure_pct: Decimal | None = None
    tape_prints_per_min: Decimal | None = None
    cvd_lots: int = 0
    cvd_rub: Decimal = ZERO
    median_level_volume: Decimal | None = None
    wall_threshold_multiple: Decimal = Decimal("2.8")
    walls: list[OrderbookWall] = Field(default_factory=list)
    updated_at: datetime


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _decimal_median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / _TWO


def analyze_microstructure(
    orderbook: Orderbook,
    tape: list[TapePrint],
    *,
    wall_multiple: Decimal = Decimal("2.8"),
) -> MicrostructureSnapshot:
    """Compute spread, imbalance, tape pressure/speed, and orderbook walls in pure Decimal."""
    mid_price: Decimal | None = None
    spread_bps: Decimal | None = None
    if orderbook.bids and orderbook.asks:
        best_bid = orderbook.bids[0].price
        best_ask = orderbook.asks[0].price
        if best_bid > ZERO and best_ask > ZERO:
            mid_price = (best_bid + best_ask) / _TWO
            if mid_price > ZERO:
                spread_bps = q2((best_ask - best_bid) / mid_price * _TEN_THOUSAND)

    bid_volume = sum(max(lvl.quantity, 0) for lvl in orderbook.bids)
    ask_volume = sum(max(lvl.quantity, 0) for lvl in orderbook.asks)
    total_book_volume = bid_volume + ask_volume
    imbalance_ratio: Decimal | None = None
    if total_book_volume > 0:
        imbalance_ratio = q4(Decimal(bid_volume - ask_volume) / Decimal(total_book_volume))

    # Trade tape pressure, CVD, & arrival rate (clamped >= 1s window to avoid div-by-zero).
    tape_buy_pressure_pct: Decimal | None = None
    tape_prints_per_min: Decimal | None = None
    cvd_lots = 0
    cvd_rub = ZERO
    if tape:
        total_tape_lots = sum(p.lots for p in tape if p.lots > 0)
        buy_tape_lots = sum(p.lots for p in tape if p.lots > 0 and p.side == "BUY")
        if total_tape_lots > 0:
            tape_buy_pressure_pct = q2(Decimal(buy_tape_lots) / Decimal(total_tape_lots) * HUNDRED)
        for p in tape:
            if p.lots <= 0:
                continue
            if p.side == "BUY":
                cvd_lots += p.lots
                cvd_rub += p.notional_rub
            else:
                cvd_lots -= p.lots
                cvd_rub -= p.notional_rub
        cvd_rub = q2(cvd_rub)

        timestamps = [_ensure_utc(p.ts) for p in tape]
        span = max(timestamps) - min(timestamps)
        elapsed_us = span.days * 86_400_000_000 + span.seconds * 1_000_000 + span.microseconds
        elapsed_sec = max(Decimal(elapsed_us) / _MICROSECOND_SCALE, _ONE)
        elapsed_min = elapsed_sec / _SIXTY
        tape_prints_per_min = q2(Decimal(len(tape)) / elapsed_min)

    # Wall detection across both sides of the orderbook.
    level_volumes = [
        Decimal(lvl.quantity) for lvl in (*orderbook.bids, *orderbook.asks) if lvl.quantity > 0
    ]
    median_level_volume = _decimal_median(level_volumes)
    walls: list[OrderbookWall] = []
    if median_level_volume is not None and median_level_volume > ZERO and wall_multiple > ZERO:
        threshold = wall_multiple * median_level_volume
        for side, levels in (("BID", orderbook.bids), ("ASK", orderbook.asks)):
            side_lit: Literal["BID", "ASK"] = side  # type: ignore[assignment]
            for lvl in levels:
                if lvl.quantity <= 0:
                    continue
                qty_dec = Decimal(lvl.quantity)
                if qty_dec >= threshold:
                    multiple = q2(qty_dec / median_level_volume)
                    if mid_price is not None and mid_price > ZERO:
                        distance_bps = q2(abs(lvl.price - mid_price) / mid_price * _TEN_THOUSAND)
                    else:
                        distance_bps = ZERO
                    walls.append(
                        OrderbookWall(
                            side=side_lit,
                            price=q2(lvl.price),
                            lots=lvl.quantity,
                            notional_rub=q2(lvl.total_rub),
                            multiple_of_median=multiple,
                            distance_bps=distance_bps,
                        )
                    )
        walls.sort(key=lambda w: (-w.multiple_of_median, w.distance_bps, w.price))

    return MicrostructureSnapshot(
        ticker=orderbook.ticker.upper(),
        spread_bps=spread_bps,
        imbalance_ratio=imbalance_ratio,
        bid_volume=bid_volume,
        ask_volume=ask_volume,
        tape_buy_pressure_pct=tape_buy_pressure_pct,
        tape_prints_per_min=tape_prints_per_min,
        cvd_lots=cvd_lots,
        cvd_rub=cvd_rub,
        median_level_volume=q2(median_level_volume) if median_level_volume is not None else None,
        wall_threshold_multiple=q2(wall_multiple),
        walls=walls,
        updated_at=_ensure_utc(orderbook.updated_at),
    )
