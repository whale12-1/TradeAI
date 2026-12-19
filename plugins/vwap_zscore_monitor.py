"""Built-in plugin: VWAP and volume-weighted standard deviation Z-score monitor."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from src.plugins.sdk import PluginContext, PluginMeta

META = PluginMeta(
    id="vwap_zscore_monitor",
    name="VWAP Z-Score Monitor",
    version="1.0.0",
    author="TradeCursor",
    description=(
        "Вычисляет VWAP и Z-отклонение цены (±2σ) по свечам 15m/1h, "
        "рисует уровни на графике и добавляет колонку 'VWAP Z' в скринер."
    ),
    target_assets=("stock", "futures"),
    permissions=("read_market", "chart_overlay", "screener_column"),
)

_TWO = Decimal("2")
_THREE = Decimal("3")
_Q2 = Decimal("0.01")


def _dec(raw: Any, default: Decimal = Decimal("0")) -> Decimal:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        value = Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return default
    return value if value.is_finite() else default


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_Q2, rounding=ROUND_HALF_UP)


def run(ctx: PluginContext, ticker: str = "SBER") -> None:
    """Compute VWAP and ±2σ bands, draw overlays, and publish screener badge."""
    candles = ctx.get_candles(ticker, timeframe="15m", limit=60)
    used_tf = "15m"
    if not candles:
        candles = ctx.get_candles(ticker, timeframe="1h", limit=60)
        used_tf = "1h"

    if not candles:
        ctx.log(f"{ticker}: свечи отсутствуют — расчёт VWAP Z-Score пропущен.")
        ctx.set_screener_badge(ticker, "VWAP Z", "—", tone="neutral")
        return

    total_pv = Decimal("0")
    total_vol = Decimal("0")
    typical_points: list[tuple[Decimal, Decimal]] = []

    for bar in candles:
        high = _dec(bar.get("high"))
        low = _dec(bar.get("low"))
        close = _dec(bar.get("close"))
        volume = _dec(bar.get("volume"))
        if close <= 0:
            continue
        if high <= 0:
            high = close
        if low <= 0:
            low = close
        weight = volume if volume > 0 else Decimal("1")
        typical = (high + low + close) / _THREE
        total_pv += typical * weight
        total_vol += weight
        typical_points.append((typical, weight))

    if not typical_points or total_vol <= 0:
        ctx.log(f"{ticker}: недостаточно валидных баров ({used_tf}) для VWAP.")
        ctx.set_screener_badge(ticker, "VWAP Z", "—", tone="neutral")
        return

    vwap = total_pv / total_vol
    variance_num = Decimal("0")
    for typical, weight in typical_points:
        diff = typical - vwap
        variance_num += diff * diff * weight
    variance = variance_num / total_vol
    sigma = variance.sqrt() if variance > 0 else Decimal("0")

    last_close = _dec(candles[-1].get("close"))
    upper = vwap + (_TWO * sigma)
    lower = vwap - (_TWO * sigma)

    ctx.add_overlay("VWAP", _q2(vwap), color="#38bdf8", style="solid", ticker=ticker)
    if sigma > 0:
        ctx.add_overlay("VWAP +2σ", _q2(upper), color="#f43f5e", style="dashed", ticker=ticker)
        ctx.add_overlay("VWAP -2σ", _q2(lower), color="#22c55e", style="dashed", ticker=ticker)
        z_score = (last_close - vwap) / sigma
    else:
        z_score = Decimal("0")

    z_rounded = _q2(z_score)
    if z_rounded >= _TWO:
        label = f"{z_rounded:+.2f} · Перекуплен"
        tone = "negative"
    elif z_rounded <= -_TWO:
        label = f"{z_rounded:+.2f} · Перепродан"
        tone = "positive"
    else:
        label = f"{z_rounded:+.2f} · В норме"
        tone = "neutral"

    ctx.set_screener_badge(ticker, "VWAP Z", label, tone=tone)
    ctx.log(
        f"{ticker} ({used_tf}, {len(typical_points)} баров): "
        f"Close={_q2(last_close)}, VWAP={_q2(vwap)}, σ={_q2(sigma)}, Z={z_rounded:+.2f}."
    )
