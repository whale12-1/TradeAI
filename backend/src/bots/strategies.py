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
_RVOL_MIN = Decimal("1.5")
_VOLUME_SPIKE_MULT = Decimal("1.5")
_TWO = Decimal("2")
_WICK_DOMINANCE = Decimal("0.5")
_MIN_BARS_IN_SESSION = 5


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
        "Откат к VWAP или EMA20 по восходящему тренду (EMA20 > EMA50, цена выше VWAP) "
        "с возвратом закрытия выше EMA20."
    )
    default_params = {"ema_fast": "20", "ema_slow": "50", "min_bars_in_session": "5"}

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.bars_in_session < _MIN_BARS_IN_SESSION:
            return None
        if ctx.vwap is None or ctx.ema20 is None or ctx.ema50 is None:
            return None
        bar = ctx.bar
        if not (ctx.ema20 > ctx.ema50 and bar.close > ctx.vwap):
            return None
        if bar.low > ctx.ema20:
            return None
        if bar.close < ctx.ema20:
            return None
        if bar.close < bar.open:
            return None
        return Signal(
            direction="LONG",
            reason=f"Откат к EMA20 {_fmt(ctx.ema20)} выше VWAP {_fmt(ctx.vwap)}",
            meta={"ema20": _fmt(ctx.ema20) or "", "vwap": _fmt(ctx.vwap) or ""},
        )


class MeanReversionZScoreStrategy(BotStrategy):
    """VWAP mean reversion from ±2σ standard deviation bands."""

    id = "mean_reversion_zscore"
    name_ru = "Mean Reversion ±2σ"
    description_ru = (
        "Возврат к сессионному VWAP от ±2σ: LONG при закрытии ниже VWAP − 2σ "
        "с бычьей разворотной свечой, SHORT — зеркально выше VWAP + 2σ."
    )
    default_params = {"std_mult": "2.0", "min_bars_in_session": "5"}

    def __init__(self, *, std_mult: Decimal = _TWO) -> None:
        if std_mult <= ZERO:
            raise ValueError("std_mult должен быть больше нуля.")
        self._std_mult = std_mult

    def _bands(self, ctx: BarContext) -> tuple[Decimal | None, Decimal | None]:
        """Return ``(lower, upper)`` z-score bands for the configured σ multiplier."""
        if (
            self._std_mult == _TWO
            and ctx.vwap_lower_2s is not None
            and ctx.vwap_upper_2s is not None
        ):
            return ctx.vwap_lower_2s, ctx.vwap_upper_2s
        if ctx.vwap is not None and ctx.vwap_std is not None and ctx.vwap_std > ZERO:
            delta = q4(self._std_mult * ctx.vwap_std)
            return q4(ctx.vwap - delta), q4(ctx.vwap + delta)
        return ctx.vwap_lower_2s, ctx.vwap_upper_2s

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.bars_in_session < _MIN_BARS_IN_SESSION:
            return None
        if ctx.vwap is None:
            return None
        lower, upper = self._bands(ctx)
        bar = ctx.bar
        mult_label = _fmt(self._std_mult) or "2"
        if lower is not None and bar.close <= lower:
            if bar.close > bar.open:
                return Signal(
                    direction="LONG",
                    reason=f"Возврат к VWAP {_fmt(ctx.vwap)} от −{mult_label}σ {_fmt(lower)}",
                    meta={"vwap": _fmt(ctx.vwap) or "", "zscore": f"-{mult_label}"},
                )
            return None
        if upper is not None and bar.close >= upper and bar.close < bar.open:
            return Signal(
                direction="SHORT",
                reason=f"Возврат к VWAP {_fmt(ctx.vwap)} от +{mult_label}σ {_fmt(upper)}",
                meta={"vwap": _fmt(ctx.vwap) or "", "zscore": mult_label},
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

    def __init__(self, *, volume_spike_mult: Decimal = _VOLUME_SPIKE_MULT) -> None:
        if volume_spike_mult <= ZERO:
            raise ValueError("volume_spike_mult должен быть больше нуля.")
        self._volume_spike_mult = volume_spike_mult

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.bar
        bar_range = bar.high - bar.low
        if bar_range <= ZERO:
            return None
        lower_wick = min(bar.open, bar.close) - bar.low
        if lower_wick < _WICK_DOMINANCE * bar_range:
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


STRATEGIES: tuple[BotStrategy, ...] = (
    OrbRvolStrategy(),
    VwapPullbackStrategy(),
    MeanReversionZScoreStrategy(),
    DipBuySweepStrategy(),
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


def build_bar_contexts(candles: Sequence[Candle]) -> list[BarContext]:
    """Build causal :class:`BarContext` snapshots for every bar in ``candles``."""
    ordered = _prepare_ordered(candles)
    n = len(ordered)
    if n == 0:
        return []

    vwap_series = compute_session_vwap_series(ordered)
    vwap_std_series = compute_session_vwap_std_series(ordered)
    atr_series = compute_intraday_atr(ordered, period=_ATR_PERIOD)
    ema20_series = compute_ema_series([c.close for c in ordered], _EMA_FAST)
    ema50_series = compute_ema_series([c.close for c in ordered], _EMA_SLOW)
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
        for pos, idx in enumerate(idxs):
            bars_in_session_by_idx[idx] = pos + 1
        window_pos = [
            pos
            for pos, candle in enumerate(day_candles)
            if ORB_START_MSK <= _to_msk(candle.ts).time() < ORB_END_MSK
        ]
        if not window_pos:
            fallback = min(_fallback_or_bars(day_candles[0].timeframe), len(day_candles))
            window_pos = list(range(fallback))
        if not window_pos:
            continue
        orh = q4(max(day_candles[p].high for p in window_pos))
        orl = q4(min(day_candles[p].low for p in window_pos))
        ready_pos = window_pos[-1]
        for pos in range(ready_pos + 1, len(day_candles)):
            idx = idxs[pos]
            or_high_by_idx[idx] = orh
            or_low_by_idx[idx] = orl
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
            )
        )
    return contexts
