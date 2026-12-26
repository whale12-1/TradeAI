"""Stage 26 near-term anti-ruin tactical strategies (pure Decimal, strictly causal).

All three strategies are completely stateless over :class:`~src.bots.strategies.BarContext`,
guaranteeing strict ``prefix-invariance`` by construction (``bars[:i+1]`` yields the exact
same :class:`~src.bots.strategies.Signal` at index ``i`` as ``bars[:N]``). Each keeps
``<= 4`` core parameters and sits in cash during hostile, choppy, or high-stress regimes.
"""

from __future__ import annotations

from decimal import Decimal

from src.bots.strategies import BarContext, BotStrategy, Signal, SignalDirection
from src.domain.models import ZERO, q2, q4

_ONE = Decimal("1")
_HUNDRED = Decimal("100")

TACTICAL_STRATEGY_IDS: tuple[str, ...] = (
    "tactical_dated_vol_breakout",
    "tactical_asymmetric_carry_trend",
    "tactical_intraday_e2c_impulse",
)


def _fmt(val: Decimal | None) -> str:
    return format(val, "f") if val is not None else ""


class TacticalDatedVolBreakoutStrategy(BotStrategy):
    """Compression-to-expansion breakout for dated ``0 bps/day`` FORTS futures & TQBR ``1d``."""

    id = "tactical_dated_vol_breakout"
    name_ru = "Tactical Dated Vol-Breakout"
    description_ru = (
        "Пробой из сжатия волатильности (BB/KC или низкий перцентиль ATR) "
        "для срочных фьючерсов FORTS (0 б.п./день фандинга) с жёстким выходом "
        "в кэш при high_vol_stress и перегретом ATR."
    )
    default_params = {
        "bb_kc_max": "1.15",
        "body_ratio_min": "0.45",
        "max_atr_rank": "78",
        "rvol_min": "1.05",
    }

    def __init__(
        self,
        *,
        bb_kc_max: Decimal = Decimal("1.15"),
        body_ratio_min: Decimal = Decimal("0.45"),
        max_atr_rank: Decimal = Decimal("78"),
        rvol_min: Decimal = Decimal("1.05"),
    ) -> None:
        if bb_kc_max <= ZERO:
            raise ValueError("bb_kc_max должен быть больше нуля.")
        if body_ratio_min <= ZERO or body_ratio_min >= _ONE:
            raise ValueError("body_ratio_min должен быть в (0, 1).")
        if max_atr_rank <= ZERO or max_atr_rank > _HUNDRED:
            raise ValueError("max_atr_rank должен быть в (0, 100].")
        if rvol_min < ZERO:
            raise ValueError("rvol_min не может быть отрицательным.")
        self.bb_kc_max = bb_kc_max
        self.body_ratio_min = body_ratio_min
        self.max_atr_rank = max_atr_rank
        self.rvol_min = rvol_min

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.atr is None or ctx.atr <= ZERO:
            return None
        if ctx.regime_id == "high_vol_stress":
            return None
        if ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 > self.max_atr_rank:
            return None
        if ctx.ema20 is None or ctx.ema50 is None:
            return None

        compressed = (
            ctx.prev_bb_squeeze
            or (ctx.bb_kc_ratio is not None and ctx.bb_kc_ratio <= self.bb_kc_max)
            or (ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 <= Decimal("45"))
        )
        if not compressed:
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

        bb_kc = ctx.bb_kc_ratio if ctx.bb_kc_ratio is not None else _ONE
        score = q4(body_ratio + max(ZERO, Decimal("1.50") - bb_kc))

        long_break = (ctx.donchian_high_10 is not None and bar.close > ctx.donchian_high_10) or (
            ctx.bb_upper_20 is not None and bar.close > ctx.bb_upper_20
        )
        if (
            bar.close > bar.open
            and ctx.ema20 >= ctx.ema50
            and ctx.htf_trend_dir >= 0
            and long_break
        ):
            return Signal(
                direction="LONG",
                reason=(
                    f"Тактический пробой вверх из сжатия "
                    f"(BB/KC={_fmt(q2(bb_kc))}, body={_fmt(q2(body_ratio))})"
                ),
                meta={
                    "strategy": self.id,
                    "bb_kc_ratio": _fmt(q4(bb_kc)),
                    "body_ratio": _fmt(q4(body_ratio)),
                    "atr_rank": _fmt(ctx.atr_pct_rank_60),
                },
                signal_score=score,
            )

        short_break = (ctx.donchian_low_10 is not None and bar.close < ctx.donchian_low_10) or (
            ctx.bb_lower_20 is not None and bar.close < ctx.bb_lower_20
        )
        if (
            bar.close < bar.open
            and ctx.ema20 <= ctx.ema50
            and ctx.htf_trend_dir <= 0
            and short_break
        ):
            return Signal(
                direction="SHORT",
                reason=(
                    f"Тактический пробой вниз из сжатия "
                    f"(BB/KC={_fmt(q2(bb_kc))}, body={_fmt(q2(body_ratio))})"
                ),
                meta={
                    "strategy": self.id,
                    "bb_kc_ratio": _fmt(q4(bb_kc)),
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
            return f"Слом тренда LONG: close < EMA20 < EMA50 ({_fmt(q2(ctx.bar.close))})"
        if direction == "SHORT" and ctx.bar.close > ctx.ema20 and ctx.ema20 > ctx.ema50:
            return f"Слом тренда SHORT: close > EMA20 > EMA50 ({_fmt(q2(ctx.bar.close))})"
        return None


class TacticalAsymmetricCarryTrendStrategy(BotStrategy):
    """Asymmetric carry-aware trend strategy for ``FORTS_PERP`` & ``RU_MACRO`` ``1d``."""

    id = "tactical_asymmetric_carry_trend"
    name_ru = "Tactical Asymmetric Carry-Trend"
    description_ru = (
        "Асимметричная трендовая стратегия для вечных FORTS (5 б.п./день лонг vs 0 б.п. шорт): "
        "сидит в кэше/LQDT в боковике (|EMA20−EMA50| < 0.4·ATR), требует строгий пробой "
        "для LONG и быстро закрывает слабые лонги."
    )
    default_params = {
        "min_trend_sep_atr": "0.40",
        "long_breakout_mult": "0.35",
        "long_atr_rank_max": "65",
        "short_rsi_floor": "28",
    }

    def __init__(
        self,
        *,
        min_trend_sep_atr: Decimal = Decimal("0.40"),
        long_breakout_mult: Decimal = Decimal("0.35"),
        long_atr_rank_max: Decimal = Decimal("65"),
        short_rsi_floor: Decimal = Decimal("28"),
    ) -> None:
        if min_trend_sep_atr < ZERO:
            raise ValueError("min_trend_sep_atr не может быть отрицательным.")
        if long_breakout_mult < ZERO:
            raise ValueError("long_breakout_mult не может быть отрицательным.")
        if long_atr_rank_max <= ZERO or long_atr_rank_max > _HUNDRED:
            raise ValueError("long_atr_rank_max должен быть в (0, 100].")
        if short_rsi_floor < ZERO or short_rsi_floor >= _HUNDRED:
            raise ValueError("short_rsi_floor должен быть в [0, 100).")
        self.min_trend_sep_atr = min_trend_sep_atr
        self.long_breakout_mult = long_breakout_mult
        self.long_atr_rank_max = long_atr_rank_max
        self.short_rsi_floor = short_rsi_floor

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.ema20 is None or ctx.ema50 is None or ctx.atr is None or ctx.atr <= ZERO:
            return None
        trend_sep = abs(ctx.ema20 - ctx.ema50)
        if trend_sep < self.min_trend_sep_atr * ctx.atr:
            # Strict cash-as-a-position sit-out during sideways chop.
            return None

        bar = ctx.bar
        score = q4(trend_sep / ctx.atr)

        # SHORT (0 bps/day funding): trend breakdown or pullback reject beneath EMA20.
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
                        f"Асимметричный SHORT-тренд (sep={_fmt(q2(score))}·ATR, "
                        f"RSI14={_fmt(q2(ctx.rsi14) if ctx.rsi14 is not None else None)})"
                    ),
                    meta={
                        "strategy": self.id,
                        "trend_sep_atr": _fmt(score),
                        "rsi14": _fmt(ctx.rsi14),
                    },
                    signal_score=score,
                )

        # LONG (strict high-conviction filter to overcome 5 bps/day perpetual funding).
        if (
            ctx.ema20 > ctx.ema50
            and ctx.ema100 is not None
            and ctx.ema50 > ctx.ema100
            and bar.close > bar.open
            and bar.close >= ctx.ema20 + self.long_breakout_mult * ctx.atr
            and ctx.donchian_high_20 is not None
            and bar.close > ctx.donchian_high_20
            and (ctx.atr_pct_rank_60 is None or ctx.atr_pct_rank_60 <= self.long_atr_rank_max)
            and (ctx.rsi14 is None or ctx.rsi14 <= Decimal("70"))
        ):
            return Signal(
                direction="LONG",
                reason=(
                    f"Высококонвикционный LONG-пробой (sep={_fmt(q2(score))}·ATR, "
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
        if direction == "LONG" and ctx.ema20 is not None and ctx.bar.close < ctx.ema20:
            return f"Быстрый выход LONG (фандинг): close < EMA20 ({_fmt(q2(ctx.bar.close))})"
        if direction == "SHORT" and ctx.ema50 is not None and ctx.bar.close > ctx.ema50:
            return f"Выход SHORT: close > EMA50 ({_fmt(q2(ctx.bar.close))})"
        return None


class TacticalIntradayE2cImpulseStrategy(BotStrategy):
    """Main-session ``1h`` EOD-flat impulse strategy with zero overnight gap & funding."""

    id = "tactical_intraday_e2c_impulse"
    name_ru = "Tactical Intraday E2C Impulse (1h)"
    description_ru = (
        "Интрадей-импульс на 1h (только основная сессия, EOD-flat без переноса овернайт "
        "и фандинга) на пробое 10-барного экстремума с фильтром RVOL и VWAP."
    )
    default_params = {
        "rvol_min": "1.35",
        "body_ratio_min": "0.50",
        "vwap_atr_band": "0.30",
        "max_atr_rank": "80",
    }

    def __init__(
        self,
        *,
        rvol_min: Decimal = Decimal("1.35"),
        body_ratio_min: Decimal = Decimal("0.50"),
        vwap_atr_band: Decimal = Decimal("0.30"),
        max_atr_rank: Decimal = Decimal("80"),
    ) -> None:
        if rvol_min <= ZERO:
            raise ValueError("rvol_min должен быть больше нуля.")
        if body_ratio_min <= ZERO or body_ratio_min >= _ONE:
            raise ValueError("body_ratio_min должен быть в (0, 1).")
        if vwap_atr_band < ZERO:
            raise ValueError("vwap_atr_band не может быть отрицательным.")
        if max_atr_rank <= ZERO or max_atr_rank > _HUNDRED:
            raise ValueError("max_atr_rank должен быть в (0, 100].")
        self.rvol_min = rvol_min
        self.body_ratio_min = body_ratio_min
        self.vwap_atr_band = vwap_atr_band
        self.max_atr_rank = max_atr_rank

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.session != "main" or ctx.bars_in_session < 2:
            return None
        if ctx.regime_id == "choppy_range":
            return None
        if ctx.atr is None or ctx.atr <= ZERO or ctx.ema20 is None or ctx.ema50 is None:
            return None
        if ctx.rvol is None or ctx.rvol < self.rvol_min:
            return None
        if ctx.atr_pct_rank_60 is not None and ctx.atr_pct_rank_60 > self.max_atr_rank:
            return None

        bar = ctx.bar
        bar_range = bar.high - bar.low
        if bar_range <= ZERO:
            return None
        body_ratio = abs(bar.close - bar.open) / bar_range
        if body_ratio < self.body_ratio_min:
            return None

        score = q4(body_ratio * ctx.rvol)

        if (
            bar.close > bar.open
            and ctx.ema20 > ctx.ema50
            and ctx.htf_trend_dir >= 0
            and ctx.donchian_high_10 is not None
            and bar.close > ctx.donchian_high_10
            and (ctx.vwap is None or bar.close >= ctx.vwap + self.vwap_atr_band * ctx.atr)
        ):
            return Signal(
                direction="LONG",
                reason=(
                    f"Интрадей LONG импульс (RVOL={_fmt(q2(ctx.rvol))}, "
                    f"body={_fmt(q2(body_ratio))})"
                ),
                meta={
                    "strategy": self.id,
                    "rvol": _fmt(ctx.rvol),
                    "body_ratio": _fmt(q4(body_ratio)),
                },
                signal_score=score,
            )

        if (
            bar.close < bar.open
            and ctx.ema20 < ctx.ema50
            and ctx.htf_trend_dir <= 0
            and ctx.donchian_low_10 is not None
            and bar.close < ctx.donchian_low_10
            and (ctx.vwap is None or bar.close <= ctx.vwap - self.vwap_atr_band * ctx.atr)
        ):
            return Signal(
                direction="SHORT",
                reason=(
                    f"Интрадей SHORT импульс (RVOL={_fmt(q2(ctx.rvol))}, "
                    f"body={_fmt(q2(body_ratio))})"
                ),
                meta={
                    "strategy": self.id,
                    "rvol": _fmt(ctx.rvol),
                    "body_ratio": _fmt(q4(body_ratio)),
                },
                signal_score=score,
            )
        return None

    def check_exit(self, ctx: BarContext, direction: SignalDirection) -> str | None:
        if ctx.vwap is None:
            return None
        if direction == "LONG" and ctx.bar.close < ctx.vwap:
            return f"Потеря VWAP LONG ({_fmt(q2(ctx.bar.close))} < {_fmt(q2(ctx.vwap))})"
        if direction == "SHORT" and ctx.bar.close > ctx.vwap:
            return f"Возврат выше VWAP SHORT ({_fmt(q2(ctx.bar.close))} > {_fmt(q2(ctx.vwap))})"
        return None
