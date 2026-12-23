"""Pure-Decimal causal chart indicators and range analytics."""

from __future__ import annotations

from decimal import Decimal, localcontext

from src.domain.models import HUNDRED, ZERO, Candle

_TWO = Decimal("2")


def ema(values: list[Decimal], period: int) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    seed = sum(values[:period], ZERO) / Decimal(period)
    out[period - 1] = seed
    alpha = _TWO / Decimal(period + 1)
    prev = seed
    for idx in range(period, len(values)):
        prev = values[idx] * alpha + prev * (Decimal("1") - alpha)
        out[idx] = prev
    return out


def bollinger(
    values: list[Decimal], period: int, stddev: Decimal
) -> list[tuple[Decimal | None, Decimal | None, Decimal | None]]:
    out: list[tuple[Decimal | None, Decimal | None, Decimal | None]] = [(None, None, None)] * len(
        values
    )
    for idx in range(period - 1, len(values)):
        window = values[idx - period + 1 : idx + 1]
        mean = sum(window, ZERO) / Decimal(period)
        variance = sum(((value - mean) ** 2 for value in window), ZERO) / Decimal(period)
        with localcontext() as ctx:
            ctx.prec = 34
            width = variance.sqrt() * stddev
        out[idx] = (mean + width, mean, mean - width)
    return out


def true_ranges(candles: list[Candle]) -> list[Decimal]:
    result: list[Decimal] = []
    for idx, bar in enumerate(candles):
        if idx == 0:
            result.append(bar.high - bar.low)
        else:
            prev_close = candles[idx - 1].close
            result.append(
                max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))
            )
    return result


def wilder(values: list[Decimal], period: int) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    prev = sum(values[:period], ZERO) / Decimal(period)
    out[period - 1] = prev
    for idx in range(period, len(values)):
        prev = (prev * Decimal(period - 1) + values[idx]) / Decimal(period)
        out[idx] = prev
    return out


def atr(candles: list[Candle], period: int) -> list[Decimal | None]:
    return wilder(true_ranges(candles), period)


def rsi(values: list[Decimal], period: int) -> list[Decimal | None]:
    if len(values) < 2:
        return [None] * len(values)
    gains = [ZERO]
    losses = [ZERO]
    for idx in range(1, len(values)):
        change = values[idx] - values[idx - 1]
        gains.append(max(change, ZERO))
        losses.append(max(-change, ZERO))
    avg_gains = wilder(gains[1:], period)
    avg_losses = wilder(losses[1:], period)
    out: list[Decimal | None] = [None] * len(values)
    for idx in range(period, len(values)):
        gain = avg_gains[idx - 1]
        loss = avg_losses[idx - 1]
        if gain is None or loss is None:
            continue
        if loss == ZERO:
            out[idx] = HUNDRED if gain > ZERO else Decimal("50")
        else:
            out[idx] = HUNDRED - HUNDRED / (Decimal("1") + gain / loss)
    return out


def macd(
    values: list[Decimal], fast: int, slow: int, signal: int
) -> list[tuple[Decimal | None, Decimal | None, Decimal | None]]:
    fast_values = ema(values, fast)
    slow_values = ema(values, slow)
    macd_values: list[Decimal | None] = [
        f - s if f is not None and s is not None else None
        for f, s in zip(fast_values, slow_values, strict=True)
    ]
    valid = [value for value in macd_values if value is not None]
    signal_valid = ema(valid, signal)
    out: list[tuple[Decimal | None, Decimal | None, Decimal | None]] = []
    valid_idx = 0
    for value in macd_values:
        if value is None:
            out.append((None, None, None))
            continue
        sig = signal_valid[valid_idx]
        valid_idx += 1
        out.append((value, sig, value - sig if sig is not None else None))
    return out


def vwap(candles: list[Candle]) -> list[Decimal | None]:
    out: list[Decimal | None] = []
    current_day = None
    pv = ZERO
    volume = ZERO
    for bar in candles:
        day = (bar.ts.timestamp() + 10_800) // 86_400
        if day != current_day:
            current_day = day
            pv = ZERO
            volume = ZERO
        typical = (bar.high + bar.low + bar.close) / Decimal("3")
        pv += typical * bar.volume
        volume += bar.volume
        out.append(pv / volume if volume > ZERO else None)
    return out
