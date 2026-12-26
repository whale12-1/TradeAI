"""Stage 27 multi-asset structural alpha strategies (pure Decimal, strictly causal).

All four strategies are completely stateless over :class:`~src.bots.strategies.BarContext`,
guaranteeing strict ``prefix-invariance`` by construction (``bars[:i+1]`` yields the exact
same :class:`~src.bots.strategies.Signal` at index ``i`` as ``bars[:N]``). Each keeps
``<= 4`` core parameters and enforces conservative anti-ruin regime filters.
"""

from __future__ import annotations

from decimal import Decimal

from src.bots.strategies import BarContext, BotStrategy, Signal, SignalDirection
from src.domain.models import ZERO, q2, q4

_ONE = Decimal("1")
_HUNDRED = Decimal("100")

STRUCTURAL_STRATEGY_IDS: tuple[str, ...] = (
    "structural_ofz_curve_rotation",
    "structural_vdo_carry_shield",
    "structural_perp_short_carry_trend",
    "structural_cross_asset_dispersion",
)


def _fmt(val: Decimal | None) -> str:
    return format(val, "f") if val is not None else ""


class StructuralOfzCurveRotationStrategy(BotStrategy):
    """Long-only causal OFZ yield-curve duration rotation (``TQOB`` + idle ``LQDT``)."""

    id = "structural_ofz_curve_rotation"
    name_ru = "Structural OFZ Curve Rotation"
    description_ru = (
        "Каузальная long-only ротация дюрации ОФЗ-ПД (TQOB): держит длинный/средний "
        "конец при благоприятном тренде (close > EMA50, EMA20 >= EMA50) и отсутствии "
        "стресса волатильности; при росте доходностей и сломе тренда выходит в LQDT."
    )
    default_params = {
        "min_trend_atr": "0.20",
        "max_atr_rank": "75",
        "rsi_cap": "72",
        "pullback_band_atr": "0.60",
    }

    def __init__(
        self,
        *,
        min_trend_atr: Decimal = Decimal("0.20"),
        max_atr_rank: Decimal = Decimal("75"),
        rsi_cap: Decimal = Decimal("72"),
        pullback_band_atr: Decimal = Decimal("0.60"),
    ) -> None:
        if min_trend_atr < ZERO:
            raise ValueError("min_trend_atr не может быть отрицательным.")
        if max_atr_rank <= ZERO or max_atr_rank > _HUNDRED:
            raise ValueError("max_atr_rank должен быть в (0, 100].")
        if rsi_cap <= ZERO or rsi_cap > _HUNDRED:
            raise ValueError("rsi_cap должен быть в (0, 100].")
        if pullback_band_atr < ZERO:
            raise ValueError("pullback_band_atr не может быть отрицательным.")
        self.min_trend_atr = min_trend_atr
        self.max_atr_rank = max_atr_rank
        self.rsi_cap = rsi_cap
        self.pullback_band_atr = pullback_band_atr

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.atr is None or ctx.atr <= ZERO or ctx.ema20 is None or ctx.ema50 is None:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        if ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 > self.max_atr_rank:
            return None
        if ctx.rsi14 is not None and ctx.rsi14 > self.rsi_cap:
            return None

        bar = ctx.bar
        if ctx.ema20 < ctx.ema50 or bar.close <= ctx.ema50:
            return None

        trend_strength = (bar.close - ctx.ema50) / ctx.atr
        if trend_strength < self.min_trend_atr:
            return None

        near_ema20 = bar.low <= ctx.ema20 + self.pullback_band_atr * ctx.atr
        fresh_cross = ctx.prev_close is not None and ctx.prev_close <= ctx.ema50
        donchian_break = ctx.donchian_high_10 is not None and bar.close > ctx.donchian_high_10
        if not (near_ema20 or fresh_cross or donchian_break):
            return None

        score = q4(max(_ONE, trend_strength))
        return Signal(
            direction="LONG",
            reason=(
                f"ОФЗ ротация LONG: close={_fmt(q2(bar.close))} > EMA50={_fmt(q2(ctx.ema50))}, "
                f"сила={_fmt(q2(trend_strength))}·ATR"
            ),
            meta={
                "strategy": self.id,
                "trend_strength_atr": _fmt(q4(trend_strength)),
                "atr_rank": _fmt(ctx.atr_pct_rank_60),
                "rsi14": _fmt(ctx.rsi14),
            },
            signal_score=score,
        )

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if direction != "LONG":
            return None
        if ctx.regime_id == "high_vol_stress":
            return "Выход ОФЗ: режим high_vol_stress"
        if ctx.ema50 is not None and ctx.bar.close < ctx.ema50:
            return f"Выход ОФЗ: close < EMA50 ({_fmt(q2(ctx.bar.close))})"
        if (
            ctx.ema20 is not None
            and ctx.ema50 is not None
            and ctx.bar.close < ctx.ema20
            and ctx.ema20 < ctx.ema50
        ):
            return f"Выход ОФЗ: слом тренда close < EMA20 < EMA50 ({_fmt(q2(ctx.bar.close))})"
        return None


class StructuralVdoCarryShieldStrategy(BotStrategy):
    """Long-only causal high-yield corporate/VDO carry-with-stop shield (``TQCB``)."""

    id = "structural_vdo_carry_shield"
    name_ru = "Structural VDO Carry Shield"
    description_ru = (
        "Каузальный long-only щит для ликвидных ВДО (TQCB): отсеивает дистресс "
        "(цена < min_price_pct), волатильный стресс и резкие проливы кредитного риска; "
        "требует положительной/стабильной динамики относительно EMA20/EMA50."
    )
    default_params = {
        "max_atr_rank": "70",
        "max_bar_drop_atr": "1.50",
        "min_price_pct": "70.00",
        "trend_buffer_atr": "0.10",
    }

    def __init__(
        self,
        *,
        max_atr_rank: Decimal = Decimal("70"),
        max_bar_drop_atr: Decimal = Decimal("1.50"),
        min_price_pct: Decimal = Decimal("70.00"),
        trend_buffer_atr: Decimal = Decimal("0.10"),
    ) -> None:
        if max_atr_rank <= ZERO or max_atr_rank > _HUNDRED:
            raise ValueError("max_atr_rank должен быть в (0, 100].")
        if max_bar_drop_atr <= ZERO:
            raise ValueError("max_bar_drop_atr должен быть больше нуля.")
        if min_price_pct <= ZERO or min_price_pct > Decimal("120"):
            raise ValueError("min_price_pct должен быть в (0, 120].")
        if trend_buffer_atr < ZERO:
            raise ValueError("trend_buffer_atr не может быть отрицательным.")
        self.max_atr_rank = max_atr_rank
        self.max_bar_drop_atr = max_bar_drop_atr
        self.min_price_pct = min_price_pct
        self.trend_buffer_atr = trend_buffer_atr

    def on_bar(self, ctx: BarContext) -> Signal | None:
        bar = ctx.bar
        if bar.close < self.min_price_pct:
            return None
        if ctx.atr is None or ctx.atr <= ZERO or ctx.ema20 is None or ctx.ema50 is None:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        if ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 > self.max_atr_rank:
            return None
        if ctx.prev_close is not None and (ctx.prev_close - bar.close) > (
            self.max_bar_drop_atr * ctx.atr
        ):
            return None
        if ctx.ema20 < ctx.ema50:
            return None
        if bar.close < ctx.ema20 - self.trend_buffer_atr * ctx.atr:
            return None

        stability = max(ZERO, (_HUNDRED - (ctx.atr_pct_rank_60 or Decimal("50"))) / _HUNDRED)
        trend_bonus = max(ZERO, (bar.close - ctx.ema50) / ctx.atr)
        score = q4(Decimal("0.50") + stability + trend_bonus)
        return Signal(
            direction="LONG",
            reason=(
                f"ВДО Carry Shield LONG: px={_fmt(q2(bar.close))}%, "
                f"EMA20={_fmt(q2(ctx.ema20))} >= EMA50={_fmt(q2(ctx.ema50))}"
            ),
            meta={
                "strategy": self.id,
                "price_pct": _fmt(q2(bar.close)),
                "atr_rank": _fmt(ctx.atr_pct_rank_60),
            },
            signal_score=score,
        )

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if direction != "LONG":
            return None
        bar = ctx.bar
        if bar.close < self.min_price_pct:
            return f"ВДО дистресс-выход: px={_fmt(q2(bar.close))}% < {_fmt(self.min_price_pct)}%"
        if ctx.regime_id == "high_vol_stress":
            return "ВДО кредит-щит: high_vol_stress"
        if (
            ctx.atr is not None
            and ctx.atr > ZERO
            and ctx.prev_close is not None
            and (ctx.prev_close - bar.close) > (self.max_bar_drop_atr * ctx.atr)
        ):
            return (
                f"ВДО резкий пролив: Δ={_fmt(q2(bar.close - ctx.prev_close))} "
                f"(> {_fmt(self.max_bar_drop_atr)}·ATR)"
            )
        if ctx.ema50 is not None and bar.close < ctx.ema50:
            return f"ВДО слом поддержки: close < EMA50 ({_fmt(q2(bar.close))})"
        return None


class StructuralPerpShortCarryTrendStrategy(BotStrategy):
    """Refined asymmetric carry-trend engine for ``RFUD`` perpetual futures."""

    id = "structural_perp_short_carry_trend"
    name_ru = "Structural Perp Short-Carry Trend"
    description_ru = (
        "Асимметричная кэрри-трендовая стратегия для вечных фьючерсов RFUD "
        "(5 б.п./день штраф на LONG vs 0 б.п. SHORT): пропускает боковик, "
        "ловит структурные шорт-тренды и требует сверхжёсткий пробой для LONG "
        "с быстрым выходом при стагнации."
    )
    default_params = {
        "min_sep_atr": "0.45",
        "long_break_atr": "0.50",
        "short_rsi_floor": "26",
        "max_long_atr_rank": "60",
    }

    def __init__(
        self,
        *,
        min_sep_atr: Decimal = Decimal("0.45"),
        long_break_atr: Decimal = Decimal("0.50"),
        short_rsi_floor: Decimal = Decimal("26"),
        max_long_atr_rank: Decimal = Decimal("60"),
    ) -> None:
        if min_sep_atr < ZERO:
            raise ValueError("min_sep_atr не может быть отрицательным.")
        if long_break_atr < ZERO:
            raise ValueError("long_break_atr не может быть отрицательным.")
        if short_rsi_floor < ZERO or short_rsi_floor >= _HUNDRED:
            raise ValueError("short_rsi_floor должен быть в [0, 100).")
        if max_long_atr_rank <= ZERO or max_long_atr_rank > _HUNDRED:
            raise ValueError("max_long_atr_rank должен быть в (0, 100].")
        self.min_sep_atr = min_sep_atr
        self.long_break_atr = long_break_atr
        self.short_rsi_floor = short_rsi_floor
        self.max_long_atr_rank = max_long_atr_rank

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.ema20 is None or ctx.ema50 is None or ctx.atr is None or ctx.atr <= ZERO:
            return None
        trend_sep = abs(ctx.ema20 - ctx.ema50)
        if trend_sep < self.min_sep_atr * ctx.atr:
            return None

        bar = ctx.bar
        score = q4(trend_sep / ctx.atr)

        # SHORT (0 bps/day funding): structural downtrend breakdown or EMA20 rejection.
        if (
            ctx.ema20 < ctx.ema50
            and (ctx.ema100 is None or bar.close <= ctx.ema100)
            and bar.close < bar.open
            and (ctx.rsi14 is None or ctx.rsi14 >= self.short_rsi_floor)
            and (ctx.atr_pct_rank_60 is None or ctx.atr_pct_rank_60 <= Decimal("85"))
        ):
            short_trigger = (
                ctx.donchian_low_10 is not None and bar.close < ctx.donchian_low_10
            ) or (bar.high >= ctx.ema20 - Decimal("0.25") * ctx.atr and bar.close < ctx.ema20)
            if short_trigger:
                return Signal(
                    direction="SHORT",
                    reason=(
                        f"Перп Short-Carry SHORT (0 б.п. фандинг, sep={_fmt(q2(score))}·ATR, "
                        f"RSI14={_fmt(q2(ctx.rsi14) if ctx.rsi14 is not None else None)})"
                    ),
                    meta={
                        "strategy": self.id,
                        "trend_sep_atr": _fmt(score),
                        "rsi14": _fmt(ctx.rsi14),
                    },
                    signal_score=score,
                )

        # LONG (strict high-conviction breakout only to overcome 5 bps/day funding drag).
        if (
            ctx.ema20 > ctx.ema50
            and ctx.ema100 is not None
            and ctx.ema50 > ctx.ema100
            and bar.close > bar.open
            and bar.close >= ctx.ema20 + self.long_break_atr * ctx.atr
            and ctx.donchian_high_20 is not None
            and bar.close > ctx.donchian_high_20
            and (ctx.atr_pct_rank_60 is None or ctx.atr_pct_rank_60 <= self.max_long_atr_rank)
            and (ctx.rsi14 is None or ctx.rsi14 <= Decimal("68"))
        ):
            return Signal(
                direction="LONG",
                reason=(
                    f"Перп Short-Carry LONG пробой (sep={_fmt(q2(score))}·ATR, "
                    f"ATR%={_fmt(ctx.atr_pct_rank_60)})"
                ),
                meta={
                    "strategy": self.id,
                    "trend_sep_atr": _fmt(score),
                    "atr_rank": _fmt(ctx.atr_pct_rank_60),
                    "rsi14": _fmt(ctx.rsi14),
                },
                signal_score=score,
            )
        return None

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if direction == "LONG" and ctx.ema20 is not None:
            if ctx.bar.close < ctx.ema20:
                return (
                    f"Перп быстрый выход LONG (фандинг): close < EMA20 ({_fmt(q2(ctx.bar.close))})"
                )
            if (
                ctx.atr is not None
                and ctx.atr > ZERO
                and ctx.bar.close < ctx.bar.open
                and ctx.bar.close < ctx.ema20 + Decimal("0.10") * ctx.atr
            ):
                return "Перп стагнация LONG у EMA20 (защита от фандинга)"
        if direction == "SHORT" and ctx.ema50 is not None and ctx.bar.close > ctx.ema50:
            return f"Перп выход SHORT: close > EMA50 ({_fmt(q2(ctx.bar.close))})"
        return None


class StructuralCrossAssetDispersionStrategy(BotStrategy):
    """Volatility-scaled cross-asset trend breakout for ``0 bps/day`` dated futures."""

    id = "structural_cross_asset_dispersion"
    name_ru = "Structural Cross-Asset Dispersion"
    description_ru = (
        "Межклассовая волатильно-нормированная трендовая стратегия для срочных "
        "фьючерсов (0 б.п./день фандинга): FX_G10, сырьё, глобальные индексы и "
        "неоактивы с жёстким отсечением high_vol_stress и флэта."
    )
    default_params = {
        "min_sep_atr": "0.35",
        "body_ratio_min": "0.42",
        "max_atr_rank": "82",
        "rvol_min": "0.95",
    }

    def __init__(
        self,
        *,
        min_sep_atr: Decimal = Decimal("0.35"),
        body_ratio_min: Decimal = Decimal("0.42"),
        max_atr_rank: Decimal = Decimal("82"),
        rvol_min: Decimal = Decimal("0.95"),
    ) -> None:
        if min_sep_atr < ZERO:
            raise ValueError("min_sep_atr не может быть отрицательным.")
        if body_ratio_min <= ZERO or body_ratio_min >= _ONE:
            raise ValueError("body_ratio_min должен быть в (0, 1).")
        if max_atr_rank <= ZERO or max_atr_rank > _HUNDRED:
            raise ValueError("max_atr_rank должен быть в (0, 100].")
        if rvol_min < ZERO:
            raise ValueError("rvol_min не может быть отрицательным.")
        self.min_sep_atr = min_sep_atr
        self.body_ratio_min = body_ratio_min
        self.max_atr_rank = max_atr_rank
        self.rvol_min = rvol_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.atr is None or ctx.atr <= ZERO or ctx.ema20 is None or ctx.ema50 is None:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        if ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 > self.max_atr_rank:
            return None

        trend_sep = abs(ctx.ema20 - ctx.ema50)
        if trend_sep < self.min_sep_atr * ctx.atr:
            return None

        bar = ctx.bar
        bar_range = bar.high - bar.low
        if bar_range <= ZERO:
            return None
        body_ratio = abs(bar.close - bar.open) / bar_range
        if body_ratio < self.body_ratio_min:
            return None
        if ctx.rvol is not None and ctx.rvol < self.rvol_min:
            return None

        sep_atr = trend_sep / ctx.atr
        score = q4(sep_atr + body_ratio)

        long_break = (ctx.donchian_high_20 is not None and bar.close > ctx.donchian_high_20) or (
            ctx.bb_upper_20 is not None and bar.close > ctx.bb_upper_20
        )
        if bar.close > bar.open and ctx.ema20 > ctx.ema50 and ctx.htf_trend_dir >= 0 and long_break:
            return Signal(
                direction="LONG",
                reason=(
                    f"Cross-Asset LONG пробой (sep={_fmt(q2(sep_atr))}·ATR, "
                    f"body={_fmt(q2(body_ratio))})"
                ),
                meta={
                    "strategy": self.id,
                    "trend_sep_atr": _fmt(q4(sep_atr)),
                    "body_ratio": _fmt(q4(body_ratio)),
                    "atr_rank": _fmt(ctx.atr_pct_rank_60),
                },
                signal_score=score,
            )

        short_break = (ctx.donchian_low_20 is not None and bar.close < ctx.donchian_low_20) or (
            ctx.bb_lower_20 is not None and bar.close < ctx.bb_lower_20
        )
        if (
            bar.close < bar.open
            and ctx.ema20 < ctx.ema50
            and ctx.htf_trend_dir <= 0
            and short_break
        ):
            return Signal(
                direction="SHORT",
                reason=(
                    f"Cross-Asset SHORT пробой (sep={_fmt(q2(sep_atr))}·ATR, "
                    f"body={_fmt(q2(body_ratio))})"
                ),
                meta={
                    "strategy": self.id,
                    "trend_sep_atr": _fmt(q4(sep_atr)),
                    "body_ratio": _fmt(q4(body_ratio)),
                    "atr_rank": _fmt(ctx.atr_pct_rank_60),
                },
                signal_score=score,
            )
        return None

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if ctx.ema20 is None or ctx.ema50 is None:
            return None
        if direction == "LONG" and ctx.bar.close < ctx.ema20 and ctx.ema20 < ctx.ema50:
            return f"Cross-Asset слом LONG: close < EMA20 < EMA50 ({_fmt(q2(ctx.bar.close))})"
        if direction == "SHORT" and ctx.bar.close > ctx.ema20 and ctx.ema20 > ctx.ema50:
            return f"Cross-Asset слом SHORT: close > EMA20 > EMA50 ({_fmt(q2(ctx.bar.close))})"
        return None
