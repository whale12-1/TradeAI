"""Stage 10 unified bot strategies with causal ``on_bar(ctx) -> Signal | None`` signals.

The module is intentionally pure and side-effect free: it is shared by the offline
tournament replay and by the future ``SHADOW`` / ``PAPER`` live loops. Every
indicator is computed causally (only bars ``<= idx`` contribute), so replay and
live trading see exactly the same signal stream.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import Field

from src.domain.intraday import (
    ORB_END_MSK,
    ORB_START_MSK,
    compute_intraday_atr,
    compute_session_vwap_series,
    compute_session_vwap_std_series,
)
from src.domain.models import (
    ZERO,
    Candle,
    DecimalModel,
    Timeframe,
    compute_ema_series,
    q4,
)

MSK_TZ = timezone(timedelta(hours=3))

SignalDirection = Literal["LONG", "SHORT"]
SessionBucket = Literal["morning", "main", "evening"]
SessionFilter = Literal["all", "main_only", "no_evening"]

BOT_STRATEGY_IDS: tuple[str, ...] = (
    "orb_rvol",
    "vwap_pullback",
    "mean_reversion_zscore",
    "dip_buy_sweep",
    "donchian_breakout",
    "volatility_squeeze",
    "regime_swing_pullback",
)

SESSION_BUCKETS: tuple[SessionBucket, ...] = ("morning", "main", "evening")
SESSION_FILTERS: tuple[str, ...] = ("all", "main_only", "no_evening")


def session_allowed(session_filter: SessionFilter, bucket: SessionBucket) -> bool:
    """Return ``True`` when a signal in ``bucket`` is allowed by ``session_filter``."""
    if session_filter == "main_only":
        return bucket == "main"
    if session_filter == "no_evening":
        return bucket != "evening"
    return True


_MAIN_START_MIN = 9 * 60
_MAIN_END_MIN = 18 * 60 + 50
_RVOL_LOOKBACK = 20
_ATR_PERIOD = 14
_EMA_FAST = 20
_EMA_SLOW = 50
_EMA_REGIME = 100
_DONCHIAN_PERIOD = 20
_BB_PERIOD = 20
_RSI_PERIOD = 14
_KC_ATR_MULT = Decimal("1.5")
_BB_STD_MULT = Decimal("2")
_PULLBACK_ATR_ZONE = Decimal("0.25")
_ATR_REGIME_MULT = Decimal("0.9")
_SQUEEZE_RVOL_MIN = Decimal("1.1")
_RSI_LONG_CAP = Decimal("68")
_RSI_SHORT_FLOOR = Decimal("32")
_RVOL_MIN = Decimal("1.5")
_VOLUME_SPIKE_MULT = Decimal("1.5")
_TWO = Decimal("2")
_WICK_DOMINANCE = Decimal("0.5")
_MIN_BARS_IN_SESSION = 5
_HUNDRED = Decimal("100")


def _ensure_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _to_msk(ts: datetime) -> datetime:
    return _ensure_utc(ts).astimezone(MSK_TZ)


def classify_session_bucket(ts: datetime) -> SessionBucket:
    """Map a UTC/MSK timestamp into the MOEX session bucket (Moscow time)."""
    msk = _to_msk(ts)
    minutes = msk.hour * 60 + msk.minute
    if minutes < _MAIN_START_MIN:
        return "morning"
    if minutes < _MAIN_END_MIN:
        return "main"
    return "evening"


def _fallback_or_bars(timeframe: Timeframe) -> int:
    if timeframe == Timeframe.M1:
        return 30
    if timeframe == Timeframe.M5:
        return 6
    if timeframe == Timeframe.M15:
        return 2
    if timeframe in (Timeframe.H1, Timeframe.H4, Timeframe.D1):
        return 1
    return 6


def _fmt(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


@dataclass(frozen=True, slots=True)
class Signal:
    """Single trading signal emitted by a strategy on a closed bar."""

    direction: SignalDirection
    reason: str
    meta: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BarContext:
    """Causal per-bar indicator snapshot handed to ``strategy.on_bar(ctx)``."""

    ticker: str
    timeframe: Timeframe
    idx: int
    ts: datetime
    bar: Candle
    session: SessionBucket
    bars_in_session: int
    vwap: Decimal | None = None
    vwap_upper_1s: Decimal | None = None
    vwap_lower_1s: Decimal | None = None
    vwap_upper_2s: Decimal | None = None
    vwap_lower_2s: Decimal | None = None
    vwap_std: Decimal | None = None
    ema20: Decimal | None = None
    ema50: Decimal | None = None
    atr: Decimal | None = None
    rvol: Decimal | None = None
    avg_volume: Decimal | None = None
    or_high: Decimal | None = None
    or_low: Decimal | None = None
    orb_ready: bool = False
    prev_close: Decimal | None = None
    prev_low: Decimal | None = None
    # Causal swing indicators (Phase 3): strictly computed from bars <= idx.
    ema100: Decimal | None = None
    atr_sma20: Decimal | None = None
    rsi14: Decimal | None = None
    donchian_high_20: Decimal | None = None
    donchian_low_20: Decimal | None = None
    bb_mid_20: Decimal | None = None
    bb_std_20: Decimal | None = None
    bb_upper_20: Decimal | None = None
    bb_lower_20: Decimal | None = None
    kc_upper_20: Decimal | None = None
    kc_lower_20: Decimal | None = None
    bb_squeeze: bool = False
    prev_bb_squeeze: bool = False


class BotStrategyMeta(DecimalModel):
    """Declarative metadata for a Stage 10 trading-bot strategy."""

    id: str
    name_ru: str
    description_ru: str
    default_params: dict[str, str] = Field(default_factory=dict)


class BotStrategy:
    """Base class for unified ``on_bar`` strategies."""

    id: str = ""
    name_ru: str = ""
    description_ru: str = ""
    default_params: dict[str, str] = {}

    def meta(self) -> BotStrategyMeta:
        """Return immutable metadata for API / UI / registry payloads."""
        return BotStrategyMeta(
            id=self.id,
            name_ru=self.name_ru,
            description_ru=self.description_ru,
            default_params=dict(self.default_params),
        )

    def on_bar(self, ctx: BarContext) -> Signal | None:  # pragma: no cover - interface
        raise NotImplementedError


class OrbRvolStrategy(BotStrategy):
    """Opening Range breakout confirmed by an RVOL >= 1.5 volume expansion."""

    id = "orb_rvol"
    name_ru = "ORB + RVOL"
    description_ru = (
        "Пробой Opening Range (09:00–09:30 МСК) на относительном объёме RVOL ≥ 1.5 "
        "(вверх — LONG, вниз — SHORT)."
    )
    default_params = {"rvol_min": "1.5", "atr_period": "14"}

    def __init__(self, *, rvol_min: Decimal = _RVOL_MIN) -> None:
        if rvol_min <= ZERO:
            raise ValueError("rvol_min должен быть больше нуля.")
        self._rvol_min = rvol_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if not ctx.orb_ready or ctx.or_high is None or ctx.or_low is None:
            return None
        if ctx.rvol is None or ctx.rvol < self._rvol_min or ctx.prev_close is None:
            return None
        close = ctx.bar.close
        if ctx.prev_close <= ctx.or_high < close:
            return Signal(
                direction="LONG",
                reason=f"Пробой ORH {_fmt(ctx.or_high)} на RVOL {_fmt(ctx.rvol)}",
                meta={"rvol": _fmt(ctx.rvol) or "", "or_high": _fmt(ctx.or_high) or ""},
            )
        if close < ctx.or_low <= ctx.prev_close:
            return Signal(
                direction="SHORT",
                reason=f"Пробой ORL {_fmt(ctx.or_low)} на RVOL {_fmt(ctx.rvol)}",
                meta={"rvol": _fmt(ctx.rvol) or "", "or_low": _fmt(ctx.or_low) or ""},
            )
        return None


class VwapPullbackStrategy(BotStrategy):
    """Trend-following pullback to VWAP / EMA20 with a bullish bounce close."""

    id = "vwap_pullback"
    name_ru = "VWAP/EMA20 Pullback"
    description_ru = (
        "Откат к VWAP или EMA20 по восходящему тренду (EMA20 > EMA50) "
        "с возвратом закрытия выше EMA20 (на 4h/1d — без внутридневного VWAP-гейта)."
    )
    default_params = {"ema_fast": "20", "ema_slow": "50", "min_bars_in_session": "5"}

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.ema20 is None or ctx.ema50 is None:
            return None
        bar = ctx.bar
        is_swing = ctx.timeframe in (Timeframe.H4, Timeframe.D1)
        if not is_swing:
            if ctx.bars_in_session < _MIN_BARS_IN_SESSION or ctx.vwap is None:
                return None
            if not (ctx.ema20 > ctx.ema50 and bar.close > ctx.vwap):
                return None
        elif not (ctx.ema20 > ctx.ema50):
            return None
        if bar.low > ctx.ema20 or bar.close < ctx.ema20 or bar.close < bar.open:
            return None
        reason = (
            f"Откат к EMA20 {_fmt(ctx.ema20)} по тренду EMA20>EMA50"
            if is_swing
            else f"Откат к EMA20 {_fmt(ctx.ema20)} выше VWAP {_fmt(ctx.vwap)}"
        )
        return Signal(
            direction="LONG",
            reason=reason,
            meta={"ema20": _fmt(ctx.ema20) or "", "vwap": _fmt(ctx.vwap) or ""},
        )


class MeanReversionZScoreStrategy(BotStrategy):
    """VWAP mean reversion from ±2σ bands (intraday) or rolling BB ±zσ (4h/1d swing)."""

    id = "mean_reversion_zscore"
    name_ru = "Mean Reversion ±2σ"
    description_ru = (
        "Возврат к сессионному VWAP от ±2σ (внутри дня) или к 20-барной средней "
        "от ±zσ (на свинг-ТФ 4h/1d) с разворотной свечой."
    )
    default_params = {"std_mult": "2.0", "min_bars_in_session": "5"}

    def __init__(self, *, std_mult: Decimal = _TWO) -> None:
        if std_mult <= ZERO:
            raise ValueError("std_mult должен быть больше нуля.")
        self._std_mult = std_mult

    def _bands(self, ctx: BarContext) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
        """Return ``(anchor, lower, upper)`` bands for intraday VWAP or swing rolling mean."""
        if ctx.timeframe in (Timeframe.H4, Timeframe.D1):
            if ctx.bb_mid_20 is not None and ctx.bb_std_20 is not None and ctx.bb_std_20 > ZERO:
                delta = q4(self._std_mult * ctx.bb_std_20)
                return ctx.bb_mid_20, q4(ctx.bb_mid_20 - delta), q4(ctx.bb_mid_20 + delta)
            return None, None, None
        if (
            self._std_mult == _TWO
            and ctx.vwap_lower_2s is not None
            and ctx.vwap_upper_2s is not None
        ):
            return ctx.vwap, ctx.vwap_lower_2s, ctx.vwap_upper_2s
        if ctx.vwap is not None and ctx.vwap_std is not None and ctx.vwap_std > ZERO:
            delta = q4(self._std_mult * ctx.vwap_std)
            return ctx.vwap, q4(ctx.vwap - delta), q4(ctx.vwap + delta)
        return ctx.vwap, ctx.vwap_lower_2s, ctx.vwap_upper_2s

    def on_bar(self, ctx: BarContext) -> Signal | None:
        is_swing = ctx.timeframe in (Timeframe.H4, Timeframe.D1)
        if not is_swing and (ctx.bars_in_session < _MIN_BARS_IN_SESSION or ctx.vwap is None):
            return None
        anchor, lower, upper = self._bands(ctx)
        if anchor is None:
            return None
        bar = ctx.bar
        mult_label = _fmt(self._std_mult) or "2"
        anchor_label = "SMA20" if is_swing else "VWAP"
        if lower is not None and bar.close <= lower:
            if bar.close > bar.open:
                return Signal(
                    direction="LONG",
                    reason=(
                        f"Возврат к {anchor_label} {_fmt(anchor)} от −{mult_label}σ {_fmt(lower)}"
                    ),
                    meta={"anchor": _fmt(anchor) or "", "zscore": f"-{mult_label}"},
                )
            return None
        if upper is not None and bar.close >= upper and bar.close < bar.open:
            return Signal(
                direction="SHORT",
                reason=f"Возврат к {anchor_label} {_fmt(anchor)} от +{mult_label}σ {_fmt(upper)}",
                meta={"anchor": _fmt(anchor) or "", "zscore": mult_label},
            )
        return None


class DipBuySweepStrategy(BotStrategy):
    """Buy the sweep of a prior low: long lower wick plus a volume spike."""

    id = "dip_buy_sweep"
    name_ru = "Dip Buy Sweep"
    description_ru = (
        "Выкуп пролива: свеча снимает минимум предыдущей свечи, оставляет длинную "
        "нижнюю тень (≥ 50% диапазона) и закрывается не ниже открытия на всплеске объёма."
    )
    default_params = {"volume_spike_mult": "1.5", "wick_dominance": "0.5"}

    def __init__(
        self,
        *,
        volume_spike_mult: Decimal = _VOLUME_SPIKE_MULT,
        wick_dominance: Decimal = _WICK_DOMINANCE,
    ) -> None:
        if volume_spike_mult <= ZERO:
            raise ValueError("volume_spike_mult должен быть больше нуля.")
        if wick_dominance <= ZERO or wick_dominance >= Decimal("1"):
            raise ValueError("wick_dominance должен быть в (0, 1).")
        self._volume_spike_mult = volume_spike_mult
        self._wick_dominance = wick_dominance

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.bar
        bar_range = bar.high - bar.low
        if bar_range <= ZERO:
            return None
        lower_wick = min(bar.open, bar.close) - bar.low
        if lower_wick < self._wick_dominance * bar_range:
            return None
        if bar.close < bar.open:
            return None
        if ctx.avg_volume is None or ctx.avg_volume <= ZERO:
            return None
        if bar.volume < self._volume_spike_mult * ctx.avg_volume:
            return None
        if ctx.prev_low is None or bar.low >= ctx.prev_low:
            return None
        return Signal(
            direction="LONG",
            reason=(
                f"Выкуп пролива ниже {_fmt(ctx.prev_low)}: нижняя тень "
                f"{_fmt(q4(lower_wick))} при объёме ×{_fmt(q4(bar.volume / ctx.avg_volume))}"
            ),
            meta={
                "prev_low": _fmt(ctx.prev_low) or "",
                "volume_ratio": _fmt(q4(bar.volume / ctx.avg_volume)) or "",
            },
        )


class DonchianBreakoutStrategy(BotStrategy):
    """Low-turnover Trend Breakout over causal 20-bar Donchian Channel + ATR regime filter."""

    id = "donchian_breakout"
    name_ru = "Trend Breakout (Donchian/ATR)"
    description_ru = (
        "Пробой 20-барного канала Дончиана с фильтром тренда (EMA20/EMA50) и режима "
        "волатильности (ATR vs SMA20(ATR)) под свинг 1h/4h/1d и FORTS."
    )
    default_params = {"donchian_period": "20", "atr_regime_mult": "0.9"}

    def __init__(self, *, atr_regime_mult: Decimal = _ATR_REGIME_MULT) -> None:
        if atr_regime_mult < ZERO:
            raise ValueError("atr_regime_mult не может быть отрицательным.")
        self._atr_regime_mult = atr_regime_mult

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if (
            ctx.donchian_high_20 is None
            or ctx.donchian_low_20 is None
            or ctx.prev_close is None
            or ctx.ema20 is None
            or ctx.ema50 is None
        ):
            return None
        if (
            self._atr_regime_mult > ZERO
            and ctx.atr is not None
            and ctx.atr_sma20 is not None
            and ctx.atr_sma20 > ZERO
            and ctx.atr < ctx.atr_sma20 * self._atr_regime_mult
        ):
            return None
        close = ctx.bar.close
        if ctx.prev_close <= ctx.donchian_high_20 < close and ctx.ema20 >= ctx.ema50:
            return Signal(
                direction="LONG",
                reason=f"Пробой Donchian20 High {_fmt(ctx.donchian_high_20)} по тренду",
                meta={"donchian_high": _fmt(ctx.donchian_high_20) or ""},
            )
        if close < ctx.donchian_low_20 <= ctx.prev_close and ctx.ema20 <= ctx.ema50:
            return Signal(
                direction="SHORT",
                reason=f"Пробой Donchian20 Low {_fmt(ctx.donchian_low_20)} по тренду",
                meta={"donchian_low": _fmt(ctx.donchian_low_20) or ""},
            )
        return None


class VolatilitySqueezeStrategy(BotStrategy):
    """Bollinger-inside-Keltner squeeze release breakout with volume confirmation."""

    id = "volatility_squeeze"
    name_ru = "Volatility Squeeze (BB/KC)"
    description_ru = (
        "Выход из сжатия волатильности (Bollinger 20 внутри Keltner 20) с закрытием "
        "за границей полос и подтверждением относительного объёма."
    )
    default_params = {"bb_period": "20", "kc_atr_mult": "1.5", "rvol_min": "1.1"}

    def __init__(self, *, rvol_min: Decimal = _SQUEEZE_RVOL_MIN) -> None:
        if rvol_min <= ZERO:
            raise ValueError("rvol_min должен быть больше нуля.")
        self._rvol_min = rvol_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if not ctx.prev_bb_squeeze or ctx.bb_upper_20 is None or ctx.bb_lower_20 is None:
            return None
        if ctx.rvol is not None and ctx.rvol < self._rvol_min:
            return None
        close = ctx.bar.close
        if close > ctx.bb_upper_20 and close > ctx.bar.open:
            return Signal(
                direction="LONG",
                reason=f"Выход вверх из BB/KC сжатия выше {_fmt(ctx.bb_upper_20)}",
                meta={"bb_upper": _fmt(ctx.bb_upper_20) or "", "rvol": _fmt(ctx.rvol) or ""},
            )
        if close < ctx.bb_lower_20 and close < ctx.bar.open:
            return Signal(
                direction="SHORT",
                reason=f"Выход вниз из BB/KC сжатия ниже {_fmt(ctx.bb_lower_20)}",
                meta={"bb_lower": _fmt(ctx.bb_lower_20) or "", "rvol": _fmt(ctx.rvol) or ""},
            )
        return None


class RegimeSwingPullbackStrategy(BotStrategy):
    """Low-turnover swing pullback along the slow EMA50/EMA100 regime with RSI filter."""

    id = "regime_swing_pullback"
    name_ru = "Regime Swing Pullback"
    description_ru = (
        "Вход по тренду старшего режима (EMA20/EMA50/EMA100) на откате к зоне EMA20±0.25·ATR "
        "с фильтром перекупленности/перепроданности RSI(14)."
    )
    default_params = {
        "ema_fast": "20",
        "ema_slow": "50",
        "ema_regime": "100",
        "pullback_atr": "0.25",
    }

    def __init__(self, *, pullback_atr_zone: Decimal = _PULLBACK_ATR_ZONE) -> None:
        if pullback_atr_zone < ZERO:
            raise ValueError("pullback_atr_zone не может быть отрицательным.")
        self._zone = pullback_atr_zone

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.ema20 is None or ctx.ema50 is None or ctx.atr is None or ctx.atr <= ZERO:
            return None
        bar = ctx.bar
        zone_pad = q4(self._zone * ctx.atr)
        uptrend = ctx.ema20 > ctx.ema50 and (ctx.ema100 is None or ctx.ema50 > ctx.ema100)
        downtrend = ctx.ema20 < ctx.ema50 and (ctx.ema100 is None or ctx.ema50 < ctx.ema100)
        if (
            uptrend
            and bar.low <= ctx.ema20 + zone_pad
            and bar.close >= ctx.ema20
            and bar.close > bar.open
            and (ctx.rsi14 is None or ctx.rsi14 <= _RSI_LONG_CAP)
        ):
            return Signal(
                direction="LONG",
                reason=f"Свинг-откат к EMA20 {_fmt(ctx.ema20)} в аптренде (RSI {_fmt(ctx.rsi14)})",
                meta={"ema20": _fmt(ctx.ema20) or "", "rsi14": _fmt(ctx.rsi14) or ""},
            )
        if (
            downtrend
            and bar.high >= ctx.ema20 - zone_pad
            and bar.close <= ctx.ema20
            and bar.close < bar.open
            and (ctx.rsi14 is None or ctx.rsi14 >= _RSI_SHORT_FLOOR)
        ):
            return Signal(
                direction="SHORT",
                reason=(
                    f"Свинг-откат к EMA20 {_fmt(ctx.ema20)} в даунтренде (RSI {_fmt(ctx.rsi14)})"
                ),
                meta={"ema20": _fmt(ctx.ema20) or "", "rsi14": _fmt(ctx.rsi14) or ""},
            )
        return None


STRATEGIES: tuple[BotStrategy, ...] = (
    OrbRvolStrategy(),
    VwapPullbackStrategy(),
    MeanReversionZScoreStrategy(),
    DipBuySweepStrategy(),
    DonchianBreakoutStrategy(),
    VolatilitySqueezeStrategy(),
    RegimeSwingPullbackStrategy(),
)

STRATEGIES_BY_ID: dict[str, BotStrategy] = {s.id: s for s in STRATEGIES}


def list_bot_strategies() -> list[BotStrategyMeta]:
    """Return ordered metadata for all Stage 10 bot strategies."""
    return [s.meta() for s in STRATEGIES]


def _prepare_ordered(candles: Sequence[Candle]) -> list[Candle]:
    """Sort chronologically and drop duplicate timestamps (last wins)."""
    by_ts: dict[datetime, Candle] = {}
    for candle in sorted(candles, key=lambda c: _ensure_utc(c.ts)):
        by_ts[_ensure_utc(candle.ts)] = candle
    return list(by_ts.values())


def _rolling_volume_stats(
    volumes: list[Decimal],
) -> tuple[list[Decimal | None], list[Decimal | None]]:
    """Return causal (avg_volume, rvol) series over the prior ``_RVOL_LOOKBACK`` bars."""
    n = len(volumes)
    avg_series: list[Decimal | None] = [None] * n
    rvol_series: list[Decimal | None] = [None] * n
    lookback_dec = Decimal(_RVOL_LOOKBACK)
    window_sum = sum(volumes[:_RVOL_LOOKBACK], ZERO) if n >= _RVOL_LOOKBACK else ZERO
    for idx in range(_RVOL_LOOKBACK, n):
        avg = window_sum / lookback_dec
        avg_series[idx] = q4(avg)
        if avg > ZERO:
            rvol_series[idx] = q4(volumes[idx] / avg)
        window_sum += volumes[idx] - volumes[idx - _RVOL_LOOKBACK]
    return avg_series, rvol_series


def _compute_donchian_series(
    highs: list[Decimal],
    lows: list[Decimal],
    period: int = _DONCHIAN_PERIOD,
) -> tuple[list[Decimal | None], list[Decimal | None]]:
    """Causal Donchian channel over the strictly prior ``period`` bars (no look-ahead)."""
    n = len(highs)
    dh: list[Decimal | None] = [None] * n
    dl: list[Decimal | None] = [None] * n
    for idx in range(period, n):
        dh[idx] = q4(max(highs[idx - period : idx]))
        dl[idx] = q4(min(lows[idx - period : idx]))
    return dh, dl


def _compute_bb_series(
    closes: list[Decimal],
    period: int = _BB_PERIOD,
) -> tuple[
    list[Decimal | None],
    list[Decimal | None],
    list[Decimal | None],
    list[Decimal | None],
]:
    """Causal rolling SMA, std, upper (+2σ), and lower (-2σ) Bollinger bands."""
    n = len(closes)
    mids: list[Decimal | None] = [None] * n
    stds: list[Decimal | None] = [None] * n
    uppers: list[Decimal | None] = [None] * n
    lowers: list[Decimal | None] = [None] * n
    period_dec = Decimal(period)
    for idx in range(period - 1, n):
        window = closes[idx - period + 1 : idx + 1]
        mean = sum(window, ZERO) / period_dec
        var = sum(((px - mean) * (px - mean) for px in window), ZERO) / period_dec
        std = var.sqrt() if var > ZERO else ZERO
        mids[idx] = q4(mean)
        stds[idx] = q4(std)
        uppers[idx] = q4(mean + _BB_STD_MULT * std)
        lowers[idx] = q4(mean - _BB_STD_MULT * std)
    return mids, stds, uppers, lowers


def _compute_atr_sma_series(
    atr_series: list[Decimal | None],
    period: int = _BB_PERIOD,
) -> list[Decimal | None]:
    """Causal SMA of ATR over the last ``period`` non-null ATR bars."""
    n = len(atr_series)
    result: list[Decimal | None] = [None] * n
    buf: list[Decimal] = []
    for idx, val in enumerate(atr_series):
        if val is None:
            continue
        buf.append(val)
        if len(buf) > period:
            buf.pop(0)
        if len(buf) == period:
            result[idx] = q4(sum(buf, ZERO) / Decimal(period))
    return result


def _compute_rsi_series(closes: list[Decimal], period: int = _RSI_PERIOD) -> list[Decimal | None]:
    """Causal simple-average RSI(period) in pure Decimal."""
    n = len(closes)
    result: list[Decimal | None] = [None] * n
    if n <= period:
        return result
    gains: list[Decimal] = []
    losses: list[Decimal] = []
    for idx in range(1, n):
        diff = closes[idx] - closes[idx - 1]
        gains.append(diff if diff > ZERO else ZERO)
        losses.append(-diff if diff < ZERO else ZERO)
        if len(gains) > period:
            gains.pop(0)
            losses.pop(0)
        if len(gains) == period:
            avg_gain = sum(gains, ZERO) / Decimal(period)
            avg_loss = sum(losses, ZERO) / Decimal(period)
            if avg_loss == ZERO:
                result[idx] = Decimal("100") if avg_gain > ZERO else Decimal("50")
            else:
                rs = avg_gain / avg_loss
                result[idx] = q4(_HUNDRED - _HUNDRED / (Decimal("1") + rs))
    return result


def build_bar_contexts(candles: Sequence[Candle]) -> list[BarContext]:
    """Build causal :class:`BarContext` snapshots for every bar in ``candles``."""
    ordered = _prepare_ordered(candles)
    n = len(ordered)
    if n == 0:
        return []

    closes = [c.close for c in ordered]
    highs = [c.high for c in ordered]
    lows = [c.low for c in ordered]
    vwap_series = compute_session_vwap_series(ordered)
    vwap_std_series = compute_session_vwap_std_series(ordered)
    atr_series = compute_intraday_atr(ordered, period=_ATR_PERIOD)
    ema20_series = compute_ema_series(closes, _EMA_FAST)
    ema50_series = compute_ema_series(closes, _EMA_SLOW)
    ema100_series = compute_ema_series(closes, _EMA_REGIME)
    atr_sma20_series = _compute_atr_sma_series(atr_series, period=_BB_PERIOD)
    rsi14_series = _compute_rsi_series(closes, period=_RSI_PERIOD)
    donchian_high, donchian_low = _compute_donchian_series(highs, lows, period=_DONCHIAN_PERIOD)
    bb_mid, bb_std, bb_upper, bb_lower = _compute_bb_series(closes, period=_BB_PERIOD)
    kc_upper: list[Decimal | None] = [None] * n
    kc_lower: list[Decimal | None] = [None] * n
    squeeze_flags: list[bool] = [False] * n
    for idx in range(n):
        e20 = ema20_series[idx]
        atr = atr_series[idx]
        if e20 is not None and atr is not None and atr > ZERO:
            kc_u = q4(e20 + _KC_ATR_MULT * atr)
            kc_l = q4(e20 - _KC_ATR_MULT * atr)
            kc_upper[idx] = kc_u
            kc_lower[idx] = kc_l
            bu = bb_upper[idx]
            bl = bb_lower[idx]
            if bu is not None and bl is not None and bu < kc_u and bl > kc_l:
                squeeze_flags[idx] = True
    volumes = [c.volume if c.volume > ZERO else ZERO for c in ordered]
    avg_volumes, rvols = _rolling_volume_stats(volumes)

    day_groups: dict[date, list[int]] = {}
    for idx, candle in enumerate(ordered):
        day_groups.setdefault(_to_msk(candle.ts).date(), []).append(idx)

    bars_in_session_by_idx: list[int] = [0] * n
    or_high_by_idx: list[Decimal | None] = [None] * n
    or_low_by_idx: list[Decimal | None] = [None] * n
    orb_ready_by_idx: list[bool] = [False] * n

    for idxs in day_groups.values():
        day_candles = [ordered[i] for i in idxs]
        fallback_count = _fallback_or_bars(day_candles[0].timeframe)
        orb_window_highs: list[Decimal] = []
        orb_window_lows: list[Decimal] = []
        fallback_highs: list[Decimal] = []
        fallback_lows: list[Decimal] = []
        for pos, idx in enumerate(idxs):
            bars_in_session_by_idx[idx] = pos + 1
            bar_time = _to_msk(day_candles[pos].ts).time()
            if ORB_START_MSK <= bar_time < ORB_END_MSK:
                orb_window_highs.append(day_candles[pos].high)
                orb_window_lows.append(day_candles[pos].low)
                continue
            if bar_time < ORB_START_MSK:
                # Strictly causal: morning bars before 09:00 MSK never know whether
                # 09:00–09:30 MSK bars will arrive later, so ORB cannot be ready yet.
                continue
            # bar_time >= ORB_END_MSK (09:30 MSK): if we observed [09:00, 09:30) bars,
            # ORB is locked and ready; otherwise fall back to the first N bars >= 09:30 MSK.
            if orb_window_highs:
                or_high_by_idx[idx] = q4(max(orb_window_highs))
                or_low_by_idx[idx] = q4(min(orb_window_lows))
                orb_ready_by_idx[idx] = True
            elif len(fallback_highs) < fallback_count:
                fallback_highs.append(day_candles[pos].high)
                fallback_lows.append(day_candles[pos].low)
            else:
                or_high_by_idx[idx] = q4(max(fallback_highs))
                or_low_by_idx[idx] = q4(min(fallback_lows))
                orb_ready_by_idx[idx] = True

    contexts: list[BarContext] = []
    for idx, candle in enumerate(ordered):
        vwap, upper_1s, lower_1s, upper_2s, lower_2s = vwap_series[idx]
        prev = ordered[idx - 1] if idx > 0 else None
        contexts.append(
            BarContext(
                ticker=candle.ticker,
                timeframe=candle.timeframe,
                idx=idx,
                ts=_ensure_utc(candle.ts),
                bar=candle,
                session=classify_session_bucket(candle.ts),
                bars_in_session=bars_in_session_by_idx[idx],
                vwap=vwap,
                vwap_upper_1s=upper_1s,
                vwap_lower_1s=lower_1s,
                vwap_upper_2s=upper_2s,
                vwap_lower_2s=lower_2s,
                vwap_std=vwap_std_series[idx],
                ema20=ema20_series[idx],
                ema50=ema50_series[idx],
                atr=atr_series[idx],
                rvol=rvols[idx],
                avg_volume=avg_volumes[idx],
                or_high=or_high_by_idx[idx],
                or_low=or_low_by_idx[idx],
                orb_ready=orb_ready_by_idx[idx],
                prev_close=prev.close if prev is not None else None,
                prev_low=prev.low if prev is not None else None,
                ema100=ema100_series[idx],
                atr_sma20=atr_sma20_series[idx],
                rsi14=rsi14_series[idx],
                donchian_high_20=donchian_high[idx],
                donchian_low_20=donchian_low[idx],
                bb_mid_20=bb_mid[idx],
                bb_std_20=bb_std[idx],
                bb_upper_20=bb_upper[idx],
                bb_lower_20=bb_lower[idx],
                kc_upper_20=kc_upper[idx],
                kc_lower_20=kc_lower[idx],
                bb_squeeze=squeeze_flags[idx],
                prev_bb_squeeze=squeeze_flags[idx - 1] if idx > 0 else False,
            )
        )
    return contexts
