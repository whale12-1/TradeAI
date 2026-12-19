"""Built-in plugin: Opening Range Breakout (ORB) + Relative Volume (RVOL) alert."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from src.plugins.sdk import PluginContext, PluginMeta

META = PluginMeta(
    id="orb_volume_alert",
    name="ORB + Volume Alert",
    version="1.0.0",
    author="TradeCursor",
    description=(
        "Определяет диапазон открытия (ORB High / Low) и относительный объём RVOL; "
        "при RVOL ≥ 1.5 рисует уровни пробоя и помечает инструмент в скринере."
    ),
    target_assets=("stock", "futures"),
    permissions=("read_market", "chart_overlay", "screener_column"),
)

_RVOL_THRESHOLD = Decimal("1.5")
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
    """Compute Opening Range High/Low and RVOL, emitting alerts on volume expansion."""
    candles = ctx.get_candles(ticker, timeframe="15m", limit=40)
    used_tf = "15m"
    if not candles:
        candles = ctx.get_candles(ticker, timeframe="1h", limit=40)
        used_tf = "1h"

    if len(candles) < 4:
        ctx.log(f"{ticker}: недостаточно свечей ({len(candles)}) для расчёта ORB.")
        ctx.set_screener_badge(ticker, "ORB", "Мало данных", tone="neutral")
        return

    opening_count = 3 if len(candles) >= 6 else 2
    opening_bars = candles[:opening_count]
    history_bars = candles[:-1]
    latest = candles[-1]

    highs = [_dec(b.get("high")) for b in opening_bars if _dec(b.get("high")) > 0]
    lows = [_dec(b.get("low")) for b in opening_bars if _dec(b.get("low")) > 0]
    if not highs or not lows:
        ctx.log(f"{ticker}: некорректные значения high/low в стартовом диапазоне.")
        ctx.set_screener_badge(ticker, "ORB", "—", tone="neutral")
        return

    orb_high = max(highs)
    orb_low = min(lows)

    hist_vols = [_dec(b.get("volume")) for b in history_bars if _dec(b.get("volume")) > 0]
    last_vol = _dec(latest.get("volume"))
    last_close = _dec(latest.get("close"))

    if hist_vols:
        avg_vol = sum(hist_vols, Decimal("0")) / Decimal(len(hist_vols))
        rvol = last_vol / avg_vol if avg_vol > 0 else Decimal("0")
    else:
        rvol = Decimal("0")

    rvol_q = _q2(rvol)
    if rvol >= _RVOL_THRESHOLD:
        ctx.add_overlay("ORB High", _q2(orb_high), color="#22c55e", style="dashed", ticker=ticker)
        ctx.add_overlay("ORB Low", _q2(orb_low), color="#f43f5e", style="dashed", ticker=ticker)
        if last_close > orb_high:
            badge_val = f"Пробой ↑ · RVOL {rvol_q:.2f}"
            tone = "positive"
            state_msg = "пробой вверх"
        elif last_close < orb_low:
            badge_val = f"Пробой ↓ · RVOL {rvol_q:.2f}"
            tone = "negative"
            state_msg = "пробой вниз"
        else:
            badge_val = f"Всплеск · RVOL {rvol_q:.2f}"
            tone = "warning"
            state_msg = "всплеск объёма внутри диапазона"
        ctx.set_screener_badge(ticker, "ORB", badge_val, tone=tone)
        ctx.log(
            f"Алерт ORB {ticker} ({used_tf}): {state_msg}. "
            f"ORB=[{_q2(orb_low)} .. {_q2(orb_high)}], Close={_q2(last_close)}, RVOL={rvol_q:.2f}."
        )
    else:
        badge_val = f"В диапазоне · RVOL {rvol_q:.2f}"
        ctx.set_screener_badge(ticker, "ORB", badge_val, tone="neutral")
        ctx.log(
            f"{ticker} ({used_tf}): тихий объём RVOL={rvol_q:.2f} (< 1.50). "
            f"ORB=[{_q2(orb_low)} .. {_q2(orb_high)}]."
        )
