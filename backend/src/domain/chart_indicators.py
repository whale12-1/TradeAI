"""Pure-Decimal causal chart indicators and range analytics."""

from __future__ import annotations

from decimal import Decimal, localcontext

from src.domain.models import HUNDRED, ZERO, Candle

_TWO = Decimal("2")


def sma(values: list[Decimal], period: int) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(values)
    if period <= 0:
        return out
    running = ZERO
    for idx, value in enumerate(values):
        running += value
        if idx >= period:
            running -= values[idx - period]
        if idx >= period - 1:
            out[idx] = running / Decimal(period)
    return out


def wma(values: list[Decimal], period: int) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(values)
    if period <= 0:
        return out
    denominator = Decimal(period * (period + 1) // 2)
    for idx in range(period - 1, len(values)):
        window = values[idx - period + 1 : idx + 1]
        out[idx] = (
            sum((value * Decimal(weight) for weight, value in enumerate(window, start=1)), ZERO)
            / denominator
        )
    return out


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


def ichimoku(
    candles: list[Candle], tenkan_period: int, kijun_period: int, senkou_b_period: int
) -> list[tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]]:
    def midpoint(idx: int, period: int) -> Decimal | None:
        if period <= 0 or idx < period - 1:
            return None
        window = candles[idx - period + 1 : idx + 1]
        return (max(bar.high for bar in window) + min(bar.low for bar in window)) / _TWO

    out: list[tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]] = []
    for idx in range(len(candles)):
        tenkan = midpoint(idx, tenkan_period)
        kijun = midpoint(idx, kijun_period)
        senkou_a = (tenkan + kijun) / _TWO if tenkan is not None and kijun is not None else None
        senkou_b = midpoint(idx, senkou_b_period)
        out.append((tenkan, kijun, senkou_a, senkou_b))
    return out


def parabolic_sar(
    candles: list[Candle], step: Decimal, max_step: Decimal
) -> list[tuple[Decimal | None, Decimal | None]]:
    out: list[tuple[Decimal | None, Decimal | None]] = [(None, None)] * len(candles)
    if len(candles) < 2 or step <= ZERO or max_step < step:
        return out
    uptrend = candles[1].close >= candles[0].close
    sar = candles[0].low if uptrend else candles[0].high
    extreme = (
        max(candles[0].high, candles[1].high) if uptrend else min(candles[0].low, candles[1].low)
    )
    acceleration = step
    out[1] = (sar, Decimal("1") if uptrend else Decimal("-1"))
    for idx in range(2, len(candles)):
        candidate = sar + acceleration * (extreme - sar)
        if uptrend:
            candidate = min(candidate, candles[idx - 1].low, candles[idx - 2].low)
            if candles[idx].low < candidate:
                uptrend = False
                sar = extreme
                extreme = candles[idx].low
                acceleration = step
            else:
                sar = candidate
                if candles[idx].high > extreme:
                    extreme = candles[idx].high
                    acceleration = min(max_step, acceleration + step)
        else:
            candidate = max(candidate, candles[idx - 1].high, candles[idx - 2].high)
            if candles[idx].high > candidate:
                uptrend = True
                sar = extreme
                extreme = candles[idx].high
                acceleration = step
            else:
                sar = candidate
                if candles[idx].low < extreme:
                    extreme = candles[idx].low
                    acceleration = min(max_step, acceleration + step)
        out[idx] = (sar, Decimal("1") if uptrend else Decimal("-1"))
    return out


def adx(
    candles: list[Candle], period: int
) -> list[tuple[Decimal | None, Decimal | None, Decimal | None]]:
    size = len(candles)
    out: list[tuple[Decimal | None, Decimal | None, Decimal | None]] = [(None, None, None)] * size
    if period <= 0 or size < 2:
        return out
    tr = true_ranges(candles)
    plus_dm = [ZERO] * size
    minus_dm = [ZERO] * size
    for idx in range(1, size):
        up = candles[idx].high - candles[idx - 1].high
        down = candles[idx - 1].low - candles[idx].low
        plus_dm[idx] = up if up > down and up > ZERO else ZERO
        minus_dm[idx] = down if down > up and down > ZERO else ZERO
    atr_values = wilder(tr[1:], period)
    plus_values = wilder(plus_dm[1:], period)
    minus_values = wilder(minus_dm[1:], period)
    dx: list[Decimal] = []
    dx_indices: list[int] = []
    for idx in range(period, size):
        atr_value = atr_values[idx - 1]
        plus_value = plus_values[idx - 1]
        minus_value = minus_values[idx - 1]
        if atr_value is None or plus_value is None or minus_value is None or atr_value == ZERO:
            continue
        plus_di = HUNDRED * plus_value / atr_value
        minus_di = HUNDRED * minus_value / atr_value
        denominator = plus_di + minus_di
        current_dx = HUNDRED * abs(plus_di - minus_di) / denominator if denominator else ZERO
        dx.append(current_dx)
        dx_indices.append(idx)
        out[idx] = (None, plus_di, minus_di)
    adx_values = wilder(dx, period)
    for pos, idx in enumerate(dx_indices):
        _, stored_plus_di, stored_minus_di = out[idx]
        out[idx] = (adx_values[pos], stored_plus_di, stored_minus_di)
    return out


def stochastic(
    candles: list[Candle], k_period: int, d_period: int
) -> list[tuple[Decimal | None, Decimal | None]]:
    k_values: list[Decimal | None] = [None] * len(candles)
    for idx in range(k_period - 1, len(candles)):
        window = candles[idx - k_period + 1 : idx + 1]
        high = max(bar.high for bar in window)
        low = min(bar.low for bar in window)
        k_values[idx] = HUNDRED * (candles[idx].close - low) / (high - low) if high != low else ZERO
    valid_k = [value for value in k_values if value is not None]
    d_valid = sma(valid_k, d_period)
    out: list[tuple[Decimal | None, Decimal | None]] = []
    valid_idx = 0
    for value in k_values:
        if value is None:
            out.append((None, None))
        else:
            out.append((value, d_valid[valid_idx]))
            valid_idx += 1
    return out


def obv(candles: list[Candle]) -> list[Decimal | None]:
    if not candles:
        return []
    result: list[Decimal | None] = [ZERO]
    total = ZERO
    for idx in range(1, len(candles)):
        if candles[idx].close > candles[idx - 1].close:
            total += candles[idx].volume
        elif candles[idx].close < candles[idx - 1].close:
            total -= candles[idx].volume
        result.append(total)
    return result


def donchian(
    candles: list[Candle], period: int
) -> list[tuple[Decimal | None, Decimal | None, Decimal | None]]:
    out: list[tuple[Decimal | None, Decimal | None, Decimal | None]] = [(None, None, None)] * len(
        candles
    )
    for idx in range(period - 1, len(candles)):
        window = candles[idx - period + 1 : idx + 1]
        upper = max(bar.high for bar in window)
        lower = min(bar.low for bar in window)
        out[idx] = (upper, (upper + lower) / _TWO, lower)
    return out
