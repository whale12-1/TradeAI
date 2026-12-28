from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

from src.brokers.base import BrokerError
from src.domain.models import Orderbook


def passive_buy_prices(book: Orderbook, step: Decimal, *, sandbox: bool) -> dict[str, str]:
    bid = max((level.price for level in book.bids if level.quantity > 0), default=Decimal(0))
    ask = min((level.price for level in book.asks if level.quantity > 0), default=Decimal(0))
    lower = book.price_limit_down
    if sandbox:
        ts = book.price_limits_as_of
        if (
            book.source != "tinvest_live"
            or ts is None
            or ts.tzinfo is None
            or not -timedelta(seconds=2) <= datetime.now(UTC) - ts <= timedelta(seconds=5)
            or lower is None
        ):
            raise BrokerError("No fresh sandbox order book with a lower price limit")
    if not 0 < bid < ask or step <= 0:
        raise BrokerError("No valid bid/ask for passive placement")
    # Leave at least 1% and 10 ticks of room below the best bid. If the
    # exchange band cannot fit that buffer and a protective stop, fail closed.
    target = bid - max(bid * Decimal("0.01"), 10 * step)
    entry = (target / step).to_integral_value(rounding=ROUND_FLOOR) * step
    stop = entry - step
    if stop <= (lower or Decimal(0)):
        raise BrokerError("No room above the lower price limit for passive placement")
    return {"entry": format(entry, "f"), "sl": format(stop, "f"), "tp": format(ask, "f")}
