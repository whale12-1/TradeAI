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

from src.bots.layers import HtfBiasSnapshot, is_at_or_after_eod_msk, project_htf_context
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
    q2,
    q4,
)

MSK_TZ = timezone(timedelta(hours=3))

SignalDirection = Literal["LONG", "SHORT"]
SessionBucket = Literal["morning", "main", "evening"]
SessionFilter = Literal["all", "main_only", "no_evening"]
CausalRegimeId = Literal[
    "calm_trend_up",
    "calm_trend_down",
    "choppy_range",
    "high_vol_stress",
]
OrchestratorStressMode = Literal["block", "half_risk"]

BOT_STRATEGY_IDS: tuple[str, ...] = (
    "orb_rvol",
    "vwap_pullback",
    "mean_reversion_zscore",
    "dip_buy_sweep",
    "donchian_breakout",
    "volatility_squeeze",
    "regime_swing_pullback",
    "keltner_impulse",
    "exhaustion_reversion",
    "breakout_retest",
    "composite_regime_orchestrator",
    "adaptive_multi_layer_swing",
    "neo_intraday_momentum",
    "bond_carry_rotation",
    "passive_pullback_reversion",
    "tqbr_ibs_mean_reversion",
    "tqbr_cross_sectional_momentum",
    "forts_carry_trend",
    "pairs_zscore_reversion",
    "forts_tsmom_continuous",
    "forts_parabolic_short_carry",
    "tactical_dated_vol_breakout",
    "tactical_asymmetric_carry_trend",
    "tactical_intraday_e2c_impulse",
    "structural_ofz_curve_rotation",
    "structural_vdo_carry_shield",
    "structural_perp_short_carry_trend",
    "structural_cross_asset_dispersion",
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
_DONCHIAN_FAST_PERIOD = 10
_BB_PERIOD = 20
_RSI_PERIOD = 14
_RSI_FAST_PERIOD = 3
_ATR_RANK_WINDOW = 60
_LOCAL_VOL_WINDOW = 20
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
_HALF = Decimal("0.5")
_WICK_DOMINANCE = Decimal("0.5")
_MIN_BARS_IN_SESSION = 5
_HUNDRED = Decimal("100")
_ONE = Decimal("1")
_ATR_RANK_LOW_DEFAULT = Decimal("40")
_IMPULSE_BODY_RATIO_DEFAULT = Decimal("0.45")
_EXHAUSTION_ATR_MULT_DEFAULT = Decimal("1.8")
_EXHAUSTION_RSI_LOW_DEFAULT = Decimal("20")
_EXHAUSTION_RSI_HIGH_DEFAULT = Decimal("80")
_HIGH_VOL_RANK_THRESHOLD = Decimal("85")
_HIGH_VOL_ATR_RATIO = Decimal("1.5")
_STRESS_RISK_MULTIPLIER = Decimal("0.5")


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
    risk_multiplier: Decimal = _ONE
    limit_price_override: Decimal | None = None
    signal_score: Decimal = ZERO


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
    prev_high: Decimal | None = None
    # Causal swing indicators (Phase 3): strictly computed from bars <= idx.
    ema100: Decimal | None = None
    atr_sma20: Decimal | None = None
    rsi14: Decimal | None = None
    rsi3: Decimal | None = None
    atr_pct_rank_60: Decimal | None = None
    donchian_high_20: Decimal | None = None
    donchian_low_20: Decimal | None = None
    donchian_high_10: Decimal | None = None
    donchian_low_10: Decimal | None = None
    bb_mid_20: Decimal | None = None
    bb_std_20: Decimal | None = None
    bb_upper_20: Decimal | None = None
    bb_lower_20: Decimal | None = None
    kc_upper_20: Decimal | None = None
    kc_lower_20: Decimal | None = None
    bb_kc_ratio: Decimal | None = None
    local_vol_20: Decimal | None = None
    regime_id: CausalRegimeId = "choppy_range"
    bb_squeeze: bool = False
    prev_bb_squeeze: bool = False
    # Stage 17A Layer 1: strictly causal higher-timeframe bias.
    htf_trend_dir: int = 0
    htf_regime_id: CausalRegimeId = "choppy_range"
    htf_atr_pct_rank: Decimal | None = None
    # Stage 17C strictly causal equity mean-reversion & cross-sectional momentum indicators.
    ema150: Decimal | None = None
    ema200: Decimal | None = None
    rsi2: Decimal | None = None
    ibs: Decimal | None = None
    high_10: Decimal | None = None
    mom_60_skip5: Decimal | None = None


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

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        """Optional causal strategy-specific exit trigger checked on closed bar."""
        _ = (ctx, direction)
        return None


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


class KeltnerImpulseStrategy(BotStrategy):
    """4h-adapted volatility compression release aligned with EMA100 trend and body impulse."""

    id = "keltner_impulse"
    name_ru = "Keltner Impulse (4h)"
    description_ru = (
        "Выход из сжатия волатильности (BB/KC или низкий перцентиль ATR) по тренду "
        "EMA100 с подтверждением импульсного тела свечи."
    )
    default_params = {
        "atr_rank_max": "40",
        "body_ratio_min": "0.45",
        "ema_regime": "100",
    }

    def __init__(
        self,
        *,
        atr_rank_max: Decimal = _ATR_RANK_LOW_DEFAULT,
        body_ratio_min: Decimal = _IMPULSE_BODY_RATIO_DEFAULT,
    ) -> None:
        if atr_rank_max <= ZERO or atr_rank_max > _HUNDRED:
            raise ValueError("atr_rank_max должен быть в (0, 100].")
        if body_ratio_min <= ZERO or body_ratio_min >= _ONE:
            raise ValueError("body_ratio_min должен быть в (0, 1).")
        self._atr_rank_max = atr_rank_max
        self._body_ratio_min = body_ratio_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if (
            ctx.atr is None
            or ctx.atr <= ZERO
            or ctx.ema20 is None
            or ctx.ema100 is None
            or ctx.kc_upper_20 is None
            or ctx.kc_lower_20 is None
        ):
            return None
        bar = ctx.bar
        bar_range = bar.high - bar.low
        if bar_range <= ZERO:
            return None
        body_ratio = abs(bar.close - bar.open) / bar_range
        if body_ratio < self._body_ratio_min:
            return None
        compressed = (
            ctx.prev_bb_squeeze
            or (ctx.bb_kc_ratio is not None and ctx.bb_kc_ratio <= _ONE)
            or (ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 <= self._atr_rank_max)
        )
        if not compressed:
            return None
        # Trend alignment with EMA100 + momentum break beyond KC or EMA20 + 0.5*ATR.
        long_trigger = (
            bar.close > bar.open
            and bar.close >= ctx.ema100
            and (bar.close > ctx.kc_upper_20 or bar.close >= ctx.ema20 + _HALF * ctx.atr)
        )
        short_trigger = (
            bar.close < bar.open
            and bar.close <= ctx.ema100
            and (bar.close < ctx.kc_lower_20 or bar.close <= ctx.ema20 - _HALF * ctx.atr)
        )
        if long_trigger and ctx.ema20 >= ctx.ema100:
            return Signal(
                direction="LONG",
                reason=(
                    f"Импульс вверх из сжатия Keltner (body={_fmt(q2(body_ratio))}, "
                    f"ATR%={_fmt(ctx.atr_pct_rank_60)})"
                ),
                meta={
                    "body_ratio": _fmt(q4(body_ratio)) or "",
                    "atr_rank": _fmt(ctx.atr_pct_rank_60) or "",
                    "bb_kc_ratio": _fmt(ctx.bb_kc_ratio) or "",
                },
            )
        if short_trigger and ctx.ema20 <= ctx.ema100:
            return Signal(
                direction="SHORT",
                reason=(
                    f"Импульс вниз из сжатия Keltner (body={_fmt(q2(body_ratio))}, "
                    f"ATR%={_fmt(ctx.atr_pct_rank_60)})"
                ),
                meta={
                    "body_ratio": _fmt(q4(body_ratio)) or "",
                    "atr_rank": _fmt(ctx.atr_pct_rank_60) or "",
                    "bb_kc_ratio": _fmt(ctx.bb_kc_ratio) or "",
                },
            )
        return None


class ExhaustionReversionStrategy(BotStrategy):
    """Short-horizon counter-trend mean reversion designed for limit_pullback execution."""

    id = "exhaustion_reversion"
    name_ru = "Exhaustion Reversion (RSI3/ATR)"
    description_ru = (
        "Короткий контртрендовый возврат к EMA20 после перегиба RSI(3) и отклонения "
        "> k·ATR от EMA20 с коротким time_exit (4–12 баров)."
    )
    default_params = {
        "atr_stretch_mult": "1.8",
        "rsi3_low": "20",
        "rsi3_high": "80",
    }

    def __init__(
        self,
        *,
        atr_stretch_mult: Decimal = _EXHAUSTION_ATR_MULT_DEFAULT,
        rsi3_low: Decimal = _EXHAUSTION_RSI_LOW_DEFAULT,
        rsi3_high: Decimal = _EXHAUSTION_RSI_HIGH_DEFAULT,
    ) -> None:
        if atr_stretch_mult <= ZERO:
            raise ValueError("atr_stretch_mult должен быть больше нуля.")
        if rsi3_low <= ZERO or rsi3_high >= _HUNDRED or rsi3_low >= rsi3_high:
            raise ValueError("Некорректные пороги rsi3_low / rsi3_high.")
        self._atr_stretch = atr_stretch_mult
        self._rsi3_low = rsi3_low
        self._rsi3_high = rsi3_high

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if (
            ctx.atr is None
            or ctx.atr <= ZERO
            or ctx.ema20 is None
            or ctx.rsi3 is None
            or ctx.prev_close is None
        ):
            return None
        bar = ctx.bar
        stretch = q4(self._atr_stretch * ctx.atr)
        dist_from_ema = bar.close - ctx.ema20
        if dist_from_ema <= -stretch and ctx.rsi3 <= self._rsi3_low and bar.close >= bar.open:
            # Optional conservative pullback limit near the bar midpoint/low cushion.
            limit_px = q4(bar.close - Decimal("0.15") * ctx.atr)
            return Signal(
                direction="LONG",
                reason=(
                    f"Истощение продаж: RSI(3)={_fmt(ctx.rsi3)}, "
                    f"отклонение {_fmt(q2(dist_from_ema / ctx.atr))}·ATR"
                ),
                meta={
                    "rsi3": _fmt(ctx.rsi3) or "",
                    "dist_atr": _fmt(q4(dist_from_ema / ctx.atr)) or "",
                },
                limit_price_override=limit_px if limit_px > ZERO else None,
            )
        if dist_from_ema >= stretch and ctx.rsi3 >= self._rsi3_high and bar.close <= bar.open:
            limit_px = q4(bar.close + Decimal("0.15") * ctx.atr)
            return Signal(
                direction="SHORT",
                reason=(
                    f"Истощение покупок: RSI(3)={_fmt(ctx.rsi3)}, "
                    f"отклонение +{_fmt(q2(dist_from_ema / ctx.atr))}·ATR"
                ),
                meta={
                    "rsi3": _fmt(ctx.rsi3) or "",
                    "dist_atr": _fmt(q4(dist_from_ema / ctx.atr)) or "",
                },
                limit_price_override=limit_px if limit_px > ZERO else None,
            )
        return None


class BreakoutRetestStrategy(BotStrategy):
    """Breakout of a causal N-bar extreme with deferred limit entry at the broken level."""

    id = "breakout_retest"
    name_ru = "Breakout Retest (Limit)"
    description_ru = (
        "Пробой 10-барного экстремума с отложенным лимитным входом на ретесте "
        "пробитого уровня (улучшает Gross/Slippage и R:R)."
    )
    default_params = {"donchian_period": "10", "rvol_min": "1.0"}

    def __init__(self, *, rvol_min: Decimal = _ONE) -> None:
        if rvol_min < ZERO:
            raise ValueError("rvol_min не может быть отрицательным.")
        self._rvol_min = rvol_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if (
            ctx.donchian_high_10 is None
            or ctx.donchian_low_10 is None
            or ctx.prev_close is None
            or ctx.atr is None
            or ctx.atr <= ZERO
        ):
            return None
        if self._rvol_min > ZERO and ctx.rvol is not None and ctx.rvol < self._rvol_min:
            return None
        close = ctx.bar.close
        if ctx.prev_close <= ctx.donchian_high_10 < close and close > ctx.bar.open:
            level = q4(ctx.donchian_high_10)
            return Signal(
                direction="LONG",
                reason=f"Пробой High10 {_fmt(level)} с лимитным ретестом уровня",
                meta={"retest_level": _fmt(level) or "", "rvol": _fmt(ctx.rvol) or ""},
                limit_price_override=level,
            )
        if close < ctx.donchian_low_10 <= ctx.prev_close and close < ctx.bar.open:
            level = q4(ctx.donchian_low_10)
            return Signal(
                direction="SHORT",
                reason=f"Пробой Low10 {_fmt(level)} с лимитным ретестом уровня",
                meta={"retest_level": _fmt(level) or "", "rvol": _fmt(ctx.rvol) or ""},
                limit_price_override=level,
            )
        return None


class CompositeRegimeOrchestratorStrategy(BotStrategy):
    """Multi-tactic causal regime router combining trend, reversion, and stress defense."""

    id = "composite_regime_orchestrator"
    name_ru = "Composite Regime Orchestrator"
    description_ru = (
        "Композитный роутер по каузальному режиму рынка: трендовая ветка "
        "(Keltner/Donchian/Pullback) в спокойном тренде, возвратная "
        "(Exhaustion/MeanReversion) в боковике, блокировка или 0.5× риск в стрессе."
    )
    default_params = {"stress_mode": "half_risk"}

    def __init__(self, *, stress_mode: OrchestratorStressMode = "half_risk") -> None:
        self._stress_mode: OrchestratorStressMode = stress_mode
        self._keltner = KeltnerImpulseStrategy()
        self._donchian = DonchianBreakoutStrategy()
        self._swing_pullback = RegimeSwingPullbackStrategy()
        self._exhaustion = ExhaustionReversionStrategy()
        self._mean_rev = MeanReversionZScoreStrategy()

    def on_bar(self, ctx: BarContext) -> Signal | None:
        regime = ctx.regime_id
        if regime == "high_vol_stress":
            if self._stress_mode == "block":
                return None
            # In stress with half_risk: allow only high-conviction exhaustion reversion at 0.5x.
            rev = self._exhaustion.on_bar(ctx)
            if rev is None:
                return None
            return Signal(
                direction=rev.direction,
                reason=f"[Regime:stress 0.5×] {rev.reason}",
                meta={**rev.meta, "regime": regime, "branch": "stress_exhaustion"},
                risk_multiplier=_STRESS_RISK_MULTIPLIER,
                limit_price_override=rev.limit_price_override,
            )

        if regime in ("calm_trend_up", "calm_trend_down"):
            expected_dir: SignalDirection = "LONG" if regime == "calm_trend_up" else "SHORT"
            for branch_name, strat in (
                ("keltner_impulse", self._keltner),
                ("donchian_breakout", self._donchian),
                ("regime_swing_pullback", self._swing_pullback),
            ):
                sig = strat.on_bar(ctx)
                if sig is not None and sig.direction == expected_dir:
                    return Signal(
                        direction=sig.direction,
                        reason=f"[Regime:{regime}] {sig.reason}",
                        meta={**sig.meta, "regime": regime, "branch": branch_name},
                        risk_multiplier=sig.risk_multiplier,
                        limit_price_override=sig.limit_price_override,
                    )
            return None

        # choppy_range -> mean reversion branch
        rev_branches: tuple[tuple[str, BotStrategy], ...] = (
            ("exhaustion_reversion", self._exhaustion),
            ("mean_reversion_zscore", self._mean_rev),
        )
        for branch_name, rev_strat in rev_branches:
            sig = rev_strat.on_bar(ctx)
            if sig is not None:
                return Signal(
                    direction=sig.direction,
                    reason=f"[Regime:choppy_range] {sig.reason}",
                    meta={**sig.meta, "regime": regime, "branch": branch_name},
                    risk_multiplier=sig.risk_multiplier,
                    limit_price_override=sig.limit_price_override,
                )
        return None


class AdaptiveMultiLayerSwingStrategy(BotStrategy):
    """Stage 17A multi-layer swing strategy for FORTS 1D + BTCUSDF perpetuals.

    Combines volatility squeeze release and Donchian-20 breakout with causal
    HTF/slow-trend bias, regime-aware risk throttling (``0.5x`` in
    ``high_vol_stress``), and a causal ``signal_score`` for cross-sectional
    portfolio ranking.
    """

    id = "adaptive_multi_layer_swing"
    name_ru = "Adaptive Multi-Layer Swing"
    description_ru = (
        "Многослойная свинг-стратегия для FORTS 1D / BTCUSDF: сжатие волатильности "
        "(BB/KC) и пробой Donchian-20 с каузальным HTF-фильтром, снижением риска "
        "0.5× в режиме high_vol_stress и ранжированием по signal_score."
    )
    default_params = {
        "squeeze_rvol_min": "1.0",
        "stress_risk_mult": "0.5",
        "use_htf_filter": "true",
    }

    def __init__(
        self,
        *,
        squeeze_rvol_min: Decimal = _ONE,
        stress_risk_mult: Decimal = _STRESS_RISK_MULTIPLIER,
        use_htf_filter: bool = True,
    ) -> None:
        self._squeeze = VolatilitySqueezeStrategy(rvol_min=squeeze_rvol_min)
        self._donchian = DonchianBreakoutStrategy()
        self._stress_risk_mult = stress_risk_mult
        self._use_htf_filter = use_htf_filter

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.atr is None or ctx.atr <= ZERO:
            return None

        sq_sig = self._squeeze.on_bar(ctx)
        don_sig = self._donchian.on_bar(ctx) if sq_sig is None else None
        base_sig = sq_sig or don_sig
        if base_sig is None:
            return None

        sig_dir_num = 1 if base_sig.direction == "LONG" else -1
        if self._use_htf_filter and ctx.htf_trend_dir != 0 and ctx.htf_trend_dir != sig_dir_num:
            return None

        # Causal signal_score: normalized breakout strength + squeeze boost + trend bonus
        score = _ONE
        if sq_sig is not None:
            score += Decimal("1.0")
            if ctx.bb_kc_ratio is not None and ctx.bb_kc_ratio > ZERO:
                score += max(ZERO, _ONE - ctx.bb_kc_ratio)
        if don_sig is not None:
            if base_sig.direction == "LONG" and ctx.donchian_high_20 is not None:
                score += max(ZERO, (ctx.bar.close - ctx.donchian_high_20) / ctx.atr)
            elif base_sig.direction == "SHORT" and ctx.donchian_low_20 is not None:
                score += max(ZERO, (ctx.donchian_low_20 - ctx.bar.close) / ctx.atr)
        if ctx.htf_trend_dir == sig_dir_num:
            score += Decimal("0.5")
        if ctx.rvol is not None and ctx.rvol > _ONE:
            score += min(Decimal("1.5"), (ctx.rvol - _ONE) * Decimal("0.5"))

        risk_mult = base_sig.risk_multiplier
        if ctx.regime_id == "high_vol_stress":
            risk_mult = q4(risk_mult * self._stress_risk_mult)

        branch = "volatility_squeeze" if sq_sig is not None else "donchian_breakout"
        return Signal(
            direction=base_sig.direction,
            reason=f"[Adaptive:{branch}] {base_sig.reason}",
            meta={
                **base_sig.meta,
                "branch": branch,
                "regime": ctx.regime_id,
                "htf_trend_dir": str(ctx.htf_trend_dir),
                "signal_score": format(q4(score), "f"),
            },
            risk_multiplier=risk_mult,
            limit_price_override=base_sig.limit_price_override,
            signal_score=q4(score),
        )


class NeoIntradayMomentumStrategy(BotStrategy):
    """Stage 17A intraday momentum strategy for SPBDMFUT neo-assets (15m / 1h).

    Trades causal Donchian-10 breakouts confirmed by RVOL >= ``rvol_min``,
    filtered by causal ``1d`` HTF bias (``htf_trend_dir``), and blocks new
    entries within 30 minutes of the ``23:40 MSK`` EOD flat cutoff so positions
    stay strictly intraday (0% commission, zero overnight funding).
    """

    id = "neo_intraday_momentum"
    name_ru = "Neo Intraday Momentum"
    description_ru = (
        "Внутридневной импульс для неоактивов СПБ (15m/1h): пробой Donchian-10 "
        "с подтверждением RVOL, каузальным фильтром дневного тренда (1d) "
        "и запретом новых входов перед принудительным EOD-выходом (23:40 МСК)."
    )
    default_params = {
        "rvol_min": "1.2",
        "entry_cutoff_msk": "23:10",
    }

    def __init__(
        self,
        *,
        rvol_min: Decimal = Decimal("1.2"),
        entry_cutoff_msk: str = "23:10",
        use_htf_filter: bool = True,
    ) -> None:
        self._rvol_min = rvol_min
        self._entry_cutoff_msk = entry_cutoff_msk
        self._use_htf_filter = use_htf_filter

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if (
            ctx.donchian_high_10 is None
            or ctx.donchian_low_10 is None
            or ctx.prev_close is None
            or ctx.atr is None
            or ctx.atr <= ZERO
        ):
            return None
        # Do not open new intraday positions close to EOD flat cutoff
        if is_at_or_after_eod_msk(ctx.ts, self._entry_cutoff_msk):
            return None
        # Require at least 2 bars in the session before firing momentum entries
        if ctx.bars_in_session < 2:
            return None
        if self._rvol_min > ZERO and ctx.rvol is not None and ctx.rvol < self._rvol_min:
            return None

        close = ctx.bar.close
        rvol_val = ctx.rvol if ctx.rvol is not None else _ONE
        if (
            close > ctx.donchian_high_10
            and ctx.prev_close <= ctx.donchian_high_10
            and close > ctx.bar.open
        ):
            if self._use_htf_filter and ctx.htf_trend_dir == -1:
                return None
            strength = (close - ctx.donchian_high_10) / ctx.atr
            score = q4(
                max(Decimal("0.1"), strength) * rvol_val
                + (Decimal("0.5") if ctx.htf_trend_dir == 1 else ZERO)
            )
            return Signal(
                direction="LONG",
                reason=(
                    f"Neo пробой High10 {_fmt(ctx.donchian_high_10)} "
                    f"(RVOL {_fmt(rvol_val)}, HTF {ctx.htf_trend_dir:+d})"
                ),
                meta={
                    "rvol": _fmt(rvol_val) or "",
                    "htf_trend_dir": str(ctx.htf_trend_dir),
                    "signal_score": format(score, "f"),
                },
                signal_score=score,
            )
        if (
            close < ctx.donchian_low_10
            and ctx.prev_close >= ctx.donchian_low_10
            and close < ctx.bar.open
        ):
            if self._use_htf_filter and ctx.htf_trend_dir == 1:
                return None
            strength = (ctx.donchian_low_10 - close) / ctx.atr
            score = q4(
                max(Decimal("0.1"), strength) * rvol_val
                + (Decimal("0.5") if ctx.htf_trend_dir == -1 else ZERO)
            )
            return Signal(
                direction="SHORT",
                reason=(
                    f"Neo пробой Low10 {_fmt(ctx.donchian_low_10)} "
                    f"(RVOL {_fmt(rvol_val)}, HTF {ctx.htf_trend_dir:+d})"
                ),
                meta={
                    "rvol": _fmt(rvol_val) or "",
                    "htf_trend_dir": str(ctx.htf_trend_dir),
                    "signal_score": format(score, "f"),
                },
                signal_score=score,
            )
        return None


class BondCarryRotationStrategy(BotStrategy):
    """Causal long-only OFZ-PD trend + coupon carry strategy (Stage 17B).

    Emits ``LONG`` only when a bond / ``RGBIF`` shows confirmed upward momentum
    above ``EMA50`` with ``EMA20 >= EMA50`` and non-stress regime. Ranks candidates
    by causal trend strength ``(close - ema50) / atr`` so the allocator picks the
    strongest duration issues during rate-cutting cycles and steps aside during
    rate-hiking drawdowns (capital rotates into ``LQDT`` / ``TMON`` in the portfolio
    cash-overlay layer). Strictly ``long_only`` — never emits ``SHORT``.
    """

    id = "bond_carry_rotation"
    name_ru = "Ротация ОФЗ (Carry + Trend)"
    description_ru = (
        "Каузальная long-only стратегия по длинным ОФЗ-ПД и RGBIF: держит сильнейшие "
        "выпуски в восходящем тренде (рост тела + купонный кэри) и выходит в защитный "
        "LQDT/TMON при сломе тренда."
    )
    default_params = {
        "ema_fast": "20",
        "ema_slow": "50",
        "min_trend_atr": "0.15",
    }

    def __init__(self, *, min_trend_atr: Decimal = Decimal("0.15")) -> None:
        self.min_trend_atr = min_trend_atr

    def on_bar(self, ctx: BarContext) -> Signal | None:
        e20 = ctx.ema20
        e50 = ctx.ema50
        atr = ctx.atr
        if e20 is None or e50 is None or atr is None or atr <= ZERO:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        if ctx.bar.close <= e50 or e20 < e50:
            return None
        trend_strength = q4((ctx.bar.close - e50) / atr)
        if trend_strength < self.min_trend_atr:
            return None
        # Only enter on fresh alignment or constructive pullback near EMA20.
        near_ema20 = ctx.bar.low <= e20 + atr * Decimal("0.50")
        fresh_cross = ctx.prev_close is not None and ctx.prev_close <= e50
        if not (near_ema20 or fresh_cross):
            return None
        score = q4(max(_ONE, trend_strength))
        return Signal(
            direction="LONG",
            reason=(
                f"ОФЗ Carry+Trend LONG: close {q2(ctx.bar.close)} > EMA50 {q2(e50)}, "
                f"EMA20 {q2(e20)} >= EMA50, сила {q2(trend_strength)} ATR"
            ),
            meta={
                "strategy": self.id,
                "trend_strength_atr": format(trend_strength, "f"),
                "regime": ctx.regime_id,
            },
            signal_score=score,
        )


class PassivePullbackReversionStrategy(BotStrategy):
    """Causal passive limit-pullback entry inside trend (Stage 17B).

    Designed to test whether avoiding spread-crossing on volatile crypto perpetuals
    (``BTCUSDF``/``ETHUSDF``/``SOLUSDF``) and neo-assets (``SPBDMFUT`` ``1h``/``4h``)
    can eliminate ``COST_DOMINATED`` drag. Sets ``limit_price_override`` strictly
    from the closed bar (``close - pullback_atr * atr`` for LONG, ``+`` for SHORT).
    """

    id = "passive_pullback_reversion"
    name_ru = "Пассивный откат (Limit Pullback)"
    description_ru = (
        "Каузальный пассивный лимитный вход на откате внутри тренда без пересечения "
        "спреда (для волатильных крипто-перпов и неоактивов 1h/4h)."
    )
    default_params = {
        "pullback_atr": "0.35",
        "rsi3_long_max": "32",
        "rsi3_short_min": "68",
    }

    def __init__(
        self,
        *,
        pullback_atr: Decimal = Decimal("0.35"),
        rsi3_long_max: Decimal = Decimal("32"),
        rsi3_short_min: Decimal = Decimal("68"),
    ) -> None:
        self.pullback_atr = pullback_atr
        self.rsi3_long_max = rsi3_long_max
        self.rsi3_short_min = rsi3_short_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        e20 = ctx.ema20
        e50 = ctx.ema50
        atr = ctx.atr
        rsi3 = ctx.rsi3
        if e20 is None or e50 is None or atr is None or atr <= ZERO or rsi3 is None:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        offset = atr * self.pullback_atr
        if e20 > e50 and ctx.bar.close >= e50 and rsi3 <= self.rsi3_long_max:
            limit_px = q4(max(Decimal("0.0001"), ctx.bar.close - offset))
            score = q4((self.rsi3_long_max - rsi3) / Decimal("10") + _ONE)
            return Signal(
                direction="LONG",
                reason=(
                    f"Passive pullback LONG: EMA20>EMA50, RSI3={q2(rsi3)}, limit={q4(limit_px)}"
                ),
                meta={
                    "strategy": self.id,
                    "rsi3": format(rsi3, "f"),
                    "limit_px": format(limit_px, "f"),
                },
                limit_price_override=limit_px,
                signal_score=score,
            )
        if e20 < e50 and ctx.bar.close <= e50 and rsi3 >= self.rsi3_short_min:
            limit_px = q4(ctx.bar.close + offset)
            score = q4((rsi3 - self.rsi3_short_min) / Decimal("10") + _ONE)
            return Signal(
                direction="SHORT",
                reason=(
                    f"Passive pullback SHORT: EMA20<EMA50, RSI3={q2(rsi3)}, limit={q4(limit_px)}"
                ),
                meta={
                    "strategy": self.id,
                    "rsi3": format(rsi3, "f"),
                    "limit_px": format(limit_px, "f"),
                },
                limit_price_override=limit_px,
                signal_score=score,
            )
        return None


class TqbrIbsMeanReversionStrategy(BotStrategy):
    """Stage 17C causal short-term panic buy on TQBR blue-chips (``1d``, ``long_only``).

    Buys sharp oversold pullbacks inside a macro uptrend (``close > ema150/ema200``)
    when ``IBS < 0.22`` and either ``RSI(2) < 20`` or pullback from 10-bar high
    is ``>= 1.5 * ATR``. Exits quickly on rebound (``close > prev_high`` or ``IBS > 0.78``)
    via :meth:`check_exit`, zero TQBR daily funding.
    """

    id = "tqbr_ibs_mean_reversion"
    name_ru = "TQBR IBS Выкуп паники (1D)"
    description_ru = (
        "Краткосрочный mean-reversion на ликвидных акциях TQBR (long_only, 0 фандинг): "
        "покупает пролив (IBS < 0.22 и RSI2 < 20 или откат >= 1.5×ATR) в макро-аптренде "
        "и быстро фиксирует отскок (close > prev_high или IBS > 0.78)."
    )
    default_params = {
        "ibs_entry_max": "0.22",
        "rsi2_entry_max": "20",
        "pullback_atr_min": "1.5",
        "ibs_exit_min": "0.78",
        "limit_offset_atr": "0.15",
    }

    def __init__(
        self,
        *,
        ibs_entry_max: Decimal = Decimal("0.22"),
        rsi2_entry_max: Decimal = Decimal("20"),
        pullback_atr_min: Decimal = Decimal("1.5"),
        ibs_exit_min: Decimal = Decimal("0.78"),
        limit_offset_atr: Decimal = Decimal("0.15"),
    ) -> None:
        self.ibs_entry_max = ibs_entry_max
        self.rsi2_entry_max = rsi2_entry_max
        self.pullback_atr_min = pullback_atr_min
        self.ibs_exit_min = ibs_exit_min
        self.limit_offset_atr = limit_offset_atr

    def on_bar(self, ctx: BarContext) -> Signal | None:
        ibs = ctx.ibs
        rsi2 = ctx.rsi2
        atr = ctx.atr
        trend_ema = (
            ctx.ema200
            if ctx.ema200 is not None
            else (ctx.ema150 if ctx.ema150 is not None else ctx.ema100)
        )
        if ibs is None or atr is None or atr <= ZERO or trend_ema is None:
            return None
        if ctx.bar.close <= trend_ema:
            return None
        if ibs >= self.ibs_entry_max:
            return None
        rsi_ok = rsi2 is not None and rsi2 < self.rsi2_entry_max
        pullback_atr = (
            ((ctx.high_10 - ctx.bar.close) / atr)
            if ctx.high_10 is not None and atr > ZERO
            else ZERO
        )
        pb_ok = pullback_atr >= self.pullback_atr_min
        if not (rsi_ok or pb_ok):
            return None
        limit_px = q4(max(Decimal("0.0001"), ctx.bar.close - self.limit_offset_atr * atr))
        rsi_bonus = (
            max(ZERO, (self.rsi2_entry_max - rsi2) / Decimal("20")) if rsi2 is not None else ZERO
        )
        score = q4((self.ibs_entry_max - ibs) * Decimal("5") + rsi_bonus + _ONE)
        return Signal(
            direction="LONG",
            reason=(
                f"TQBR IBS MR LONG: IBS={q2(ibs)}, RSI2={_fmt(rsi2) or '—'}, "
                f"откат={q2(pullback_atr)} ATR, > EMA"
            ),
            meta={
                "strategy": self.id,
                "ibs": format(ibs, "f"),
                "rsi2": _fmt(rsi2) or "",
                "pullback_atr": format(q2(pullback_atr), "f"),
            },
            limit_price_override=limit_px,
            signal_score=score,
        )

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if direction != "LONG":
            return None
        if ctx.prev_high is not None and ctx.bar.close > ctx.prev_high:
            return "STRATEGY_EXIT"
        if ctx.ibs is not None and ctx.ibs > self.ibs_exit_min:
            return "STRATEGY_EXIT"
        return None


class TqbrCrossSectionalMomentumStrategy(BotStrategy):
    """Stage 17C causal cross-sectional risk-adjusted momentum for TQBR equities (``long_only``).

    Ranks equities by ``mom_60_skip5 / local_vol_20`` (60d return skipping the last 5
    bars to avoid short-term overheating, normalized by 20d realized volatility) on
    periodic rebalance bars (every ``rebalance_bars`` bars). Strictly ``long_only``.
    """

    id = "tqbr_cross_sectional_momentum"
    name_ru = "TQBR Кросс-секционный моментум (1D)"
    description_ru = (
        "Ротация лидеров TQBR по риск-скорректированному моментуму "
        "(ret_60d с пропуском 5 дней / vol_20d) с фильтром тренда и парковкой свободного "
        "капитала в LQDT."
    )
    default_params = {
        "rebalance_bars": "10",
        "min_mom_pct": "2.0",
    }

    def __init__(
        self,
        *,
        rebalance_bars: int = 10,
        min_mom: Decimal = Decimal("0.02"),
    ) -> None:
        self.rebalance_bars = max(1, int(rebalance_bars))
        self.min_mom = min_mom

    def on_bar(self, ctx: BarContext) -> Signal | None:
        mom = ctx.mom_60_skip5
        vol = ctx.local_vol_20
        e50 = ctx.ema50
        e100 = ctx.ema100
        if mom is None or vol is None or vol <= ZERO or e50 is None:
            return None
        if ctx.idx % self.rebalance_bars != 0:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        if ctx.bar.close <= e50 or (e100 is not None and ctx.bar.close <= e100):
            return None
        if mom < self.min_mom:
            return None
        score = q4(mom / vol)
        return Signal(
            direction="LONG",
            reason=(
                f"TQBR X-Mom LONG: mom60s5={q2(mom * _HUNDRED)}%, "
                f"vol20={q2(vol * _HUNDRED)}%, score={q2(score)}"
            ),
            meta={
                "strategy": self.id,
                "mom_60_skip5": format(mom, "f"),
                "local_vol_20": format(vol, "f"),
                "signal_score": format(score, "f"),
            },
            signal_score=score,
        )


class FortsCarryTrendStrategy(BotStrategy):
    """Stage 17C funding-aware asymmetric trend + carry strategy for FORTS perpetuals (``1d``).

    Explicitly reads ``default_long_funding_bps_per_day`` / ``short`` from
    :func:`src.domain.instruments.get_instrument_spec`:
    * expensive ``LONG``s (positive daily funding drag) demand a stricter breakout
      and trend-strength threshold and tag a tighter ``stagnation_bars=8``;
    * favorable ``SHORT``s (zero/negative funding) accept an earlier trend entry
      and allow longer holding (``stagnation_bars=18``) to harvest trend + carry.
    """

    id = "forts_carry_trend"
    name_ru = "FORTS Carry-Trend (асимметр.)"
    description_ru = (
        "Учитывает асимметричный фандинг FORTS: жёсткий фильтр и быстрый stagnation-выход "
        "для дорогих лонгов, мягче вход и длиннее удержание для шортов с благоприятным кэри."
    )
    default_params = {
        "long_stagnation_bars": "8",
        "short_stagnation_bars": "18",
        "long_min_trend_atr": "0.80",
        "short_min_trend_atr": "0.35",
    }

    def __init__(
        self,
        *,
        long_stagnation_bars: int = 8,
        short_stagnation_bars: int = 18,
        long_min_trend_atr: Decimal = Decimal("0.80"),
        short_min_trend_atr: Decimal = Decimal("0.35"),
    ) -> None:
        self.long_stagnation_bars = long_stagnation_bars
        self.short_stagnation_bars = short_stagnation_bars
        self.long_min_trend_atr = long_min_trend_atr
        self.short_min_trend_atr = short_min_trend_atr

    def on_bar(self, ctx: BarContext) -> Signal | None:
        from src.domain.instruments import get_instrument_spec

        e20 = ctx.ema20
        e50 = ctx.ema50
        atr = ctx.atr
        if e20 is None or e50 is None or atr is None or atr <= ZERO:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None

        spec = get_instrument_spec(ctx.ticker)
        long_bps, short_bps = spec.asymmetric_funding_bps()
        close = ctx.bar.close

        # Expensive LONG path: stricter trend strength + 20-bar breakout + faster stagnation.
        long_req = self.long_min_trend_atr + max(ZERO, long_bps) * Decimal("0.10")
        long_strength = (close - e50) / atr
        if (
            ctx.donchian_high_20 is not None
            and close > ctx.donchian_high_20
            and e20 > e50
            and close > e50
            and long_strength >= long_req
        ):
            score = q4(max(Decimal("0.1"), long_strength - max(ZERO, long_bps) * Decimal("0.05")))
            return Signal(
                direction="LONG",
                reason=(
                    f"Carry-Trend LONG ({q2(long_bps)} bps/d): break {q2(ctx.donchian_high_20)}, "
                    f"сила {q2(long_strength)} >= {q2(long_req)} ATR"
                ),
                meta={
                    "strategy": self.id,
                    "funding_bps_day": format(long_bps, "f"),
                    "stagnation_bars": str(self.long_stagnation_bars),
                    "signal_score": format(score, "f"),
                },
                signal_score=score,
            )

        # Favorable SHORT path: softer 10-bar breakdown + longer carry-friendly stagnation.
        short_req = self.short_min_trend_atr + max(ZERO, short_bps) * Decimal("0.10")
        short_strength = (e50 - close) / atr
        if (
            ctx.donchian_low_10 is not None
            and close < ctx.donchian_low_10
            and e20 <= e50
            and close < e50
            and short_strength >= short_req
        ):
            score = q4(max(Decimal("0.1"), short_strength + Decimal("0.25")))
            return Signal(
                direction="SHORT",
                reason=(
                    f"Carry-Trend SHORT ({q2(short_bps)} bps/d): break {q2(ctx.donchian_low_10)}, "
                    f"сила {q2(short_strength)} >= {q2(short_req)} ATR"
                ),
                meta={
                    "strategy": self.id,
                    "funding_bps_day": format(short_bps, "f"),
                    "stagnation_bars": str(self.short_stagnation_bars),
                    "signal_score": format(score, "f"),
                },
                signal_score=score,
            )
        return None


class PairsZScoreReversionStrategy(BotStrategy):
    """Stage 17C marker / single-leg wrapper for causal pairs z-score reversion.

    Full two-legged FORTS FX (``long/short``) and TQBR common/pref (``long_only_switch``)
    execution with rolling causal OLS ``beta_t`` and ``ln(P_A) - beta_t * ln(P_B)`` runs in
    :func:`src.bots.pairs_and_rotation.run_pairs_zscore_replay`.
    When invoked via single-bar ``on_bar(ctx)``, emits a causal BB/z-score reversion signal
    so the registry stays uniform.
    """

    id = "pairs_zscore_reversion"
    name_ru = "Парный Z-Score (стат-арб)"
    description_ru = (
        "Рыночно-нейтральный возврат спреда log(P_A) - beta_t * log(P_B) к среднему: "
        "двухногий long/short для валютных фьючерсов FORTS и long-only switch для "
        "пар Обычка/Преф (SBER/SBERP, TATN/TATNP, SNGS/SNGSP)."
    )
    default_params = {
        "lookback": "60",
        "entry_z": "2.0",
        "exit_z": "0.3",
        "max_hold_bars": "25",
    }

    def __init__(
        self,
        *,
        entry_z: Decimal = Decimal("2.0"),
        exit_z: Decimal = Decimal("0.3"),
    ) -> None:
        self.entry_z = entry_z
        self.exit_z = exit_z

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.bb_mid_20 is None or ctx.bb_std_20 is None or ctx.bb_std_20 <= ZERO:
            return None
        z = q4((ctx.bar.close - ctx.bb_mid_20) / ctx.bb_std_20)
        if z <= -self.entry_z:
            return Signal(
                direction="LONG",
                reason=f"Pairs fallback LONG: z={q2(z)} <= -{q2(self.entry_z)}",
                meta={"strategy": self.id, "z": format(z, "f")},
                signal_score=q4(abs(z)),
            )
        if z >= self.entry_z:
            return Signal(
                direction="SHORT",
                reason=f"Pairs fallback SHORT: z={q2(z)} >= {q2(self.entry_z)}",
                meta={"strategy": self.id, "z": format(z, "f")},
                signal_score=q4(abs(z)),
            )
        return None


class FortsTsmomContinuousStrategy(BotStrategy):
    """Stage 17D continuous multi-horizon CTA / TSMOM strategy for FORTS perpetuals (``1d``).

    Emits strictly causal multi-horizon (``20d / 60d / 120d``) volatility-normalized trend
    signals with asymmetric FORTS carry tilt and rebalance buffer metadata. Full portfolio
    inverse-volatility sizing + cluster cap + rebalance deadband runs in
    :func:`src.bots.tsmom.run_forts_tsmom_replay` and in ``BotRunnerService``.
    """

    id = "forts_tsmom_continuous"
    name_ru = "FORTS TSMOM Continuous (CTA)"
    description_ru = (
        "Непрерывный мульти-горизонтный CTA-тренд (20/60/120 дн.) с нормировкой к "
        "EWMA-волатильности, кластерным лимитом и буфером ребалансировки (25–35%), "
        "снижающим оборачиваемость и потери в Stress 2×."
    )
    default_params = {
        "horizons": "20,60,120",
        "rebalance_buffer_pct": "0.30",
        "target_annual_vol_pct": "10.00",
        "min_abs_signal": "0.05",
    }

    def __init__(
        self,
        *,
        min_abs_signal: Decimal = Decimal("0.20"),
        rebalance_buffer_pct: Decimal = Decimal("0.30"),
    ) -> None:
        self.min_abs_signal = min_abs_signal
        self.rebalance_buffer_pct = rebalance_buffer_pct

    def on_bar(self, ctx: BarContext) -> Signal | None:
        from src.domain.instruments import get_instrument_spec

        vol = ctx.local_vol_20
        e20 = ctx.ema20
        e50 = ctx.ema50
        e100 = ctx.ema100
        if vol is None or vol <= ZERO or e20 is None or e50 is None:
            return None
        close = ctx.bar.close
        if close <= ZERO:
            return None

        # Causal multi-horizon proxy from BarContext (fast: EMA20 vs EMA50, slow: EMA50 vs EMA100)
        z_fast = ((close - e20) / close) / (vol * Decimal("4.47"))
        z_med = ((e20 - e50) / e50) / (vol * Decimal("7.75"))
        z_slow = ((e50 - e100) / e100) / (vol * Decimal("10.95")) if e100 is not None else z_med
        s_fast = z_fast / (_ONE + abs(z_fast))
        s_med = z_med / (_ONE + abs(z_med))
        s_slow = z_slow / (_ONE + abs(z_slow))
        sig = q4(Decimal("0.25") * s_fast + Decimal("0.40") * s_med + Decimal("0.35") * s_slow)

        spec = get_instrument_spec(ctx.ticker)
        long_bps, _short_bps = spec.asymmetric_funding_bps()
        if sig > ZERO and long_bps > ZERO:
            sig = q4(max(ZERO, sig - long_bps * Decimal("0.025")))

        if abs(sig) < self.min_abs_signal:
            return None
        direction: SignalDirection = "LONG" if sig > ZERO else "SHORT"
        return Signal(
            direction=direction,
            reason=(
                f"TSMOM Continuous {direction}: score={q2(sig)}, "
                f"buf={q2(self.rebalance_buffer_pct * _HUNDRED)}%"
            ),
            meta={
                "strategy": self.id,
                "tsmom_signal": format(sig, "f"),
                "rebalance_buffer_pct": format(self.rebalance_buffer_pct, "f"),
                "signal_score": format(abs(sig), "f"),
            },
            signal_score=q4(abs(sig)),
        )


class FortsParabolicShortCarryStrategy(BotStrategy):
    """Stage 17E short-only exhaustion reversion strategy for perpetual FORTS (``1d``).

    Enters strictly ``SHORT`` on extreme parabolic upside extensions above ``EMA20``
    (``close > EMA20 + 2.5*ATR`` and ``RSI(2) > 92``, or exhaustion candle with a long
    upper wick at ``>= 2.0*ATR`` extension and ``RSI(2) >= 85``) to capture mean
    reversion while avoiding positive long funding drag on perpetual futures.
    """

    id = "forts_parabolic_short_carry"
    name_ru = "Parabolic Short-Carry (FORTS)"
    description_ru = (
        "Контртрендовый short-only вход на экстремальных перегревах выше EMA20 "
        "(+2.5×ATR и RSI(2) > 92 либо свеча истощения с длинной верхней тенью) "
        "для возврата к EMA10/EMA20 без уплаты лонгового фандинга вечных FORTS."
    )
    default_params = {
        "ext_atr_mult": "2.5",
        "rsi2_min": "92",
        "wick_ext_atr_mult": "2.0",
        "wick_rsi2_min": "85",
        "wick_ratio_min": "0.45",
        "exit_rsi2_max": "25",
    }

    def __init__(
        self,
        *,
        ext_atr_mult: Decimal = Decimal("2.5"),
        rsi2_min: Decimal = Decimal("92"),
        wick_ext_atr_mult: Decimal = Decimal("2.0"),
        wick_rsi2_min: Decimal = Decimal("85"),
        wick_ratio_min: Decimal = Decimal("0.45"),
        exit_rsi2_max: Decimal = Decimal("25"),
    ) -> None:
        self.ext_atr_mult = ext_atr_mult
        self.rsi2_min = rsi2_min
        self.wick_ext_atr_mult = wick_ext_atr_mult
        self.wick_rsi2_min = wick_rsi2_min
        self.wick_ratio_min = wick_ratio_min
        self.exit_rsi2_max = exit_rsi2_max

    def on_bar(self, ctx: BarContext) -> Signal | None:
        e20 = ctx.ema20
        atr = ctx.atr
        rsi2 = ctx.rsi2
        if e20 is None or atr is None or atr <= ZERO or rsi2 is None:
            return None
        bar = ctx.bar
        if bar.close <= ZERO:
            return None

        dist_atr = (bar.close - e20) / atr
        parabolic = dist_atr >= self.ext_atr_mult and rsi2 > self.rsi2_min

        bar_range = bar.high - bar.low
        upper_wick = bar.high - max(bar.open, bar.close)
        wick_ratio = (upper_wick / bar_range) if bar_range > ZERO else ZERO
        exhaustion_wick = (
            dist_atr >= self.wick_ext_atr_mult
            and rsi2 >= self.wick_rsi2_min
            and wick_ratio >= self.wick_ratio_min
            and bar.close <= bar.open
        )

        if not (parabolic or exhaustion_wick):
            return None

        kind = "parabolic" if parabolic else "wick_exhaustion"
        score = q4(max(Decimal("0.1"), dist_atr + (rsi2 - Decimal("80")) / Decimal("20")))
        return Signal(
            direction="SHORT",
            reason=(
                f"Parabolic Short-Carry ({kind}): dist=+{q2(dist_atr)} ATR, "
                f"RSI2={q2(rsi2)}, wick={q2(wick_ratio * _HUNDRED)}%"
            ),
            meta={
                "strategy": self.id,
                "trigger": kind,
                "dist_atr": format(q4(dist_atr), "f"),
                "rsi2": format(q2(rsi2), "f"),
                "signal_score": format(score, "f"),
            },
            signal_score=score,
        )

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if direction != "SHORT":
            return None
        if ctx.ema20 is not None and ctx.bar.close <= ctx.ema20:
            return f"Reversion to EMA20 ({q2(ctx.bar.close)} <= {q2(ctx.ema20)})"
        if ctx.rsi2 is not None and ctx.rsi2 <= self.exit_rsi2_max:
            return f"RSI2 oversold ({q2(ctx.rsi2)} <= {q2(self.exit_rsi2_max)})"
        return None


from src.bots.structural_strategies import (  # noqa: E402
    StructuralCrossAssetDispersionStrategy,
    StructuralOfzCurveRotationStrategy,
    StructuralPerpShortCarryTrendStrategy,
    StructuralVdoCarryShieldStrategy,
)
from src.bots.tactical_strategies import (  # noqa: E402
    TacticalAsymmetricCarryTrendStrategy,
    TacticalDatedVolBreakoutStrategy,
    TacticalIntradayE2cImpulseStrategy,
)

STRATEGIES: tuple[BotStrategy, ...] = (
    OrbRvolStrategy(),
    VwapPullbackStrategy(),
    MeanReversionZScoreStrategy(),
    DipBuySweepStrategy(),
    DonchianBreakoutStrategy(),
    VolatilitySqueezeStrategy(),
    RegimeSwingPullbackStrategy(),
    KeltnerImpulseStrategy(),
    ExhaustionReversionStrategy(),
    BreakoutRetestStrategy(),
    CompositeRegimeOrchestratorStrategy(),
    AdaptiveMultiLayerSwingStrategy(),
    NeoIntradayMomentumStrategy(),
    BondCarryRotationStrategy(),
    PassivePullbackReversionStrategy(),
    TqbrIbsMeanReversionStrategy(),
    TqbrCrossSectionalMomentumStrategy(),
    FortsCarryTrendStrategy(),
    PairsZScoreReversionStrategy(),
    FortsTsmomContinuousStrategy(),
    FortsParabolicShortCarryStrategy(),
    TacticalDatedVolBreakoutStrategy(),
    TacticalAsymmetricCarryTrendStrategy(),
    TacticalIntradayE2cImpulseStrategy(),
    StructuralOfzCurveRotationStrategy(),
    StructuralVdoCarryShieldStrategy(),
    StructuralPerpShortCarryTrendStrategy(),
    StructuralCrossAssetDispersionStrategy(),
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


def _compute_atr_pct_rank_series(
    atr_series: list[Decimal | None],
    window: int = _ATR_RANK_WINDOW,
) -> list[Decimal | None]:
    """Causal percentile rank (0..100) of current ATR over the last ``window`` ATR bars."""
    n = len(atr_series)
    result: list[Decimal | None] = [None] * n
    buf: list[Decimal] = []
    for idx, val in enumerate(atr_series):
        if val is None or val < ZERO:
            continue
        buf.append(val)
        if len(buf) > window:
            buf.pop(0)
        if len(buf) >= min(20, window):
            le_count = sum(1 for item in buf if item <= val)
            result[idx] = q2(Decimal(le_count) / Decimal(len(buf)) * _HUNDRED)
    return result


def _compute_local_vol_series(
    closes: list[Decimal],
    window: int = _LOCAL_VOL_WINDOW,
) -> list[Decimal | None]:
    """Causal population std of simple bar returns over the last ``window`` returns."""
    n = len(closes)
    result: list[Decimal | None] = [None] * n
    rets: list[Decimal] = []
    window_dec = Decimal(window)
    for idx in range(1, n):
        prev_close = closes[idx - 1]
        if prev_close <= ZERO:
            continue
        rets.append((closes[idx] - prev_close) / prev_close)
        if len(rets) > window:
            rets.pop(0)
        if len(rets) == window:
            mean = sum(rets, ZERO) / window_dec
            var = sum(((r - mean) * (r - mean) for r in rets), ZERO) / window_dec
            result[idx] = q4(var.sqrt()) if var > ZERO else ZERO
    return result


def _classify_causal_regime_decimal(
    *,
    close: Decimal,
    ema20: Decimal | None,
    ema50: Decimal | None,
    ema100: Decimal | None,
    atr: Decimal | None,
    atr_sma20: Decimal | None,
    atr_pct_rank_60: Decimal | None,
) -> CausalRegimeId:
    """Strictly causal pure-Decimal market regime classifier (no look-ahead)."""
    is_high_vol = (atr_pct_rank_60 is not None and atr_pct_rank_60 >= _HIGH_VOL_RANK_THRESHOLD) or (
        atr is not None
        and atr_sma20 is not None
        and atr_sma20 > ZERO
        and atr >= atr_sma20 * _HIGH_VOL_ATR_RATIO
    )
    if is_high_vol:
        return "high_vol_stress"
    if ema20 is not None and ema50 is not None:
        if ema20 > ema50 and close >= ema50 and (ema100 is None or ema50 >= ema100):
            return "calm_trend_up"
        if ema20 < ema50 and close <= ema50 and (ema100 is None or ema50 <= ema100):
            return "calm_trend_down"
    return "choppy_range"


def build_bar_contexts(
    candles: Sequence[Candle],
    *,
    htf_candles: Sequence[Candle] | None = None,
    htf_timeframe: Timeframe = Timeframe.D1,
) -> list[BarContext]:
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
    ema150_series = compute_ema_series(closes, 150)
    ema200_series = compute_ema_series(closes, 200)
    atr_sma20_series = _compute_atr_sma_series(atr_series, period=_BB_PERIOD)
    atr_pct_rank_series = _compute_atr_pct_rank_series(atr_series, window=_ATR_RANK_WINDOW)
    local_vol_series = _compute_local_vol_series(closes, window=_LOCAL_VOL_WINDOW)
    rsi14_series = _compute_rsi_series(closes, period=_RSI_PERIOD)
    rsi3_series = _compute_rsi_series(closes, period=_RSI_FAST_PERIOD)
    rsi2_series = _compute_rsi_series(closes, period=2)
    ibs_series: list[Decimal | None] = [
        q4((c.close - c.low) / (c.high - c.low)) if c.high > c.low else Decimal("0.5000")
        for c in ordered
    ]
    high_10_series: list[Decimal | None] = [q4(max(highs[max(0, i - 9) : i + 1])) for i in range(n)]
    mom_60_skip5_series: list[Decimal | None] = [
        q4((closes[i - 5] - closes[i - 65]) / closes[i - 65])
        if i >= 65 and closes[i - 65] > ZERO
        else None
        for i in range(n)
    ]
    donchian_high, donchian_low = _compute_donchian_series(highs, lows, period=_DONCHIAN_PERIOD)
    donchian_high_10, donchian_low_10 = _compute_donchian_series(
        highs, lows, period=_DONCHIAN_FAST_PERIOD
    )
    bb_mid, bb_std, bb_upper, bb_lower = _compute_bb_series(closes, period=_BB_PERIOD)
    kc_upper: list[Decimal | None] = [None] * n
    kc_lower: list[Decimal | None] = [None] * n
    bb_kc_ratio: list[Decimal | None] = [None] * n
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
            kc_width = kc_u - kc_l
            if bu is not None and bl is not None:
                if kc_width > ZERO:
                    bb_kc_ratio[idx] = q4((bu - bl) / kc_width)
                if bu < kc_u and bl > kc_l:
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

    # Stage 17A Layer 1: strictly causal HTF projection (or slow-EMA proxy on 1d)
    htf_snapshots: list[HtfBiasSnapshot] | None = None
    if htf_candles:
        htf_snapshots = project_htf_context(
            [_ensure_utc(c.ts) for c in ordered],
            htf_candles,
            htf_timeframe=htf_timeframe,
        )

    contexts: list[BarContext] = []
    for idx, candle in enumerate(ordered):
        vwap, upper_1s, lower_1s, upper_2s, lower_2s = vwap_series[idx]
        prev = ordered[idx - 1] if idx > 0 else None
        regime_val = _classify_causal_regime_decimal(
            close=candle.close,
            ema20=ema20_series[idx],
            ema50=ema50_series[idx],
            ema100=ema100_series[idx],
            atr=atr_series[idx],
            atr_sma20=atr_sma20_series[idx],
            atr_pct_rank_60=atr_pct_rank_series[idx],
        )
        if htf_snapshots is not None:
            htf_snap = htf_snapshots[idx]
            htf_dir = htf_snap.htf_trend_dir
            htf_reg: CausalRegimeId = htf_snap.htf_regime_id
            htf_rank = htf_snap.htf_atr_pct_rank
        else:
            # Causal slow-trend proxy when no external HTF series is passed (e.g. 1d)
            e50 = ema50_series[idx]
            e100 = ema100_series[idx]
            if e50 is not None and e100 is not None:
                if e50 > e100 and candle.close >= e100:
                    htf_dir = 1
                elif e50 < e100 and candle.close <= e100:
                    htf_dir = -1
                else:
                    htf_dir = 0
            else:
                htf_dir = 0
            htf_reg = regime_val
            htf_rank = atr_pct_rank_series[idx]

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
                prev_high=prev.high if prev is not None else None,
                ema100=ema100_series[idx],
                atr_sma20=atr_sma20_series[idx],
                rsi14=rsi14_series[idx],
                rsi3=rsi3_series[idx],
                atr_pct_rank_60=atr_pct_rank_series[idx],
                donchian_high_20=donchian_high[idx],
                donchian_low_20=donchian_low[idx],
                donchian_high_10=donchian_high_10[idx],
                donchian_low_10=donchian_low_10[idx],
                bb_mid_20=bb_mid[idx],
                bb_std_20=bb_std[idx],
                bb_upper_20=bb_upper[idx],
                bb_lower_20=bb_lower[idx],
                kc_upper_20=kc_upper[idx],
                kc_lower_20=kc_lower[idx],
                bb_kc_ratio=bb_kc_ratio[idx],
                local_vol_20=local_vol_series[idx],
                regime_id=regime_val,
                bb_squeeze=squeeze_flags[idx],
                prev_bb_squeeze=squeeze_flags[idx - 1] if idx > 0 else False,
                htf_trend_dir=htf_dir,
                htf_regime_id=htf_reg,
                htf_atr_pct_rank=htf_rank,
                ema150=ema150_series[idx],
                ema200=ema200_series[idx],
                rsi2=rsi2_series[idx],
                ibs=ibs_series[idx],
                high_10=high_10_series[idx],
                mom_60_skip5=mom_60_skip5_series[idx],
            )
        )
    return contexts
