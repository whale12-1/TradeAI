"""Pure Decimal correlation and ATR helpers for pre-trade risk context."""

from __future__ import annotations

from decimal import Decimal

from src.domain.models import ZERO, Candle, q2

MIN_CORR_OBSERVATIONS = 10


def daily_returns(candles: list[Candle]) -> dict[str, Decimal]:
    """Close-to-close returns keyed by ISO date (sorted by candle ts)."""
    ordered = sorted(candles, key=lambda c: c.ts)
    out: dict[str, Decimal] = {}
    for prev, cur in zip(ordered, ordered[1:], strict=False):
        if prev.close <= ZERO:
            continue
        out[cur.ts.date().isoformat()] = (cur.close - prev.close) / prev.close
    return out


def pearson_decimal(xs: list[Decimal], ys: list[Decimal]) -> Decimal | None:
    """Exact Decimal Pearson correlation; ``None`` for degenerate series."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    dn = Decimal(n)
    mx = sum(xs, ZERO) / dn
    my = sum(ys, ZERO) / dn
    cov = sum(((a - mx) * (b - my) for a, b in zip(xs, ys, strict=True)), ZERO)
    vx = sum(((a - mx) * (a - mx) for a in xs), ZERO)
    vy = sum(((b - my) * (b - my) for b in ys), ZERO)
    if vx <= ZERO or vy <= ZERO:
        return None
    return q2(cov / (vx.sqrt() * vy.sqrt()))


def candle_correlation(a: list[Candle], b: list[Candle]) -> Decimal | None:
    """Correlation of aligned daily returns; ``None`` if too few overlapping days."""
    ra, rb = daily_returns(a), daily_returns(b)
    keys = sorted(set(ra) & set(rb))
    if len(keys) < MIN_CORR_OBSERVATIONS:
        return None
    return pearson_decimal([ra[k] for k in keys], [rb[k] for k in keys])


def average_true_range(candles: list[Candle], period: int = 14) -> Decimal | None:
    """Simple-average ATR over the last ``period`` bars in Decimal."""
    ordered = sorted(candles, key=lambda c: c.ts)
    if len(ordered) < 2:
        return None
    trs: list[Decimal] = []
    for prev, cur in zip(ordered, ordered[1:], strict=False):
        trs.append(max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close)))
    window = trs[-period:]
    if not window:
        return None
    return sum(window, ZERO) / Decimal(len(window))
