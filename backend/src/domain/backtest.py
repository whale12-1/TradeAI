"""Pure Decimal DuckDB-backed strategy backtester with zero look-ahead bias."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator

from src.domain.models import (
    HUNDRED,
    ZERO,
    Candle,
    DecimalModel,
    Timeframe,
    compute_commission,
    q2,
    q4,
)
from src.domain.risk_engine import parse_strict_decimal

StrategyId = Literal[
    "ema_cross",
    "rsi_pullback",
    "volume_breakout",
    "bollinger_mean_reversion",
    "vwap_reversion",
    "orb_breakout",
    "rvol_momentum",
]
ExitReason = Literal["signal", "stop_loss", "take_profit", "eod_flat", "end_of_period"]

_MSK_TZ = timezone(timedelta(hours=3))
_INTRADAY_TIMEFRAMES = {Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.H1}
_ONE = Decimal("1")
_TWO = Decimal("2")
_THREE = Decimal("3")
_TRADING_DAYS_PER_YEAR = Decimal("252")
_CALENDAR_DAYS_PER_YEAR = Decimal("365.25")
_MATH_PRECISION = 34


def _ensure_utc(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _msk_day_str(ts: datetime) -> str:
    return _ensure_utc(ts).astimezone(_MSK_TZ).date().isoformat()


def _format_price(value: Decimal) -> Decimal:
    """Quantize price to 4dp and strip trailing zeros beyond 2dp."""
    dec = q4(value)
    normalized = dec.normalize()
    if normalized == ZERO:
        return Decimal("0.00")
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return q2(dec)
    return normalized


class StrategyMeta(DecimalModel):
    """Metadata describing a built-in declarative backtest strategy."""

    id: StrategyId
    name: str
    description_ru: str
    default_params: dict[str, Any] = Field(default_factory=dict)


class EmaCrossParams(DecimalModel):
    fast_period: int = Field(default=20, ge=2, le=200)
    slow_period: int = Field(default=50, ge=3, le=250)

    @field_validator("slow_period")
    @classmethod
    def _validate_order(cls, value: int, info: Any) -> int:
        fast = info.data.get("fast_period")
        if isinstance(fast, int) and value <= fast:
            raise ValueError("slow_period должен быть строго больше fast_period.")
        return value


class RsiPullbackParams(DecimalModel):
    rsi_period: int = Field(default=14, ge=2, le=100)
    buy_below: Decimal = Decimal("35")
    sell_above: Decimal = Decimal("65")

    @field_validator("buy_below", "sell_above", mode="before")
    @classmethod
    def _parse_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("buy_below")
    @classmethod
    def _validate_buy_below(cls, value: Decimal) -> Decimal:
        if value <= ZERO or value >= HUNDRED:
            raise ValueError("buy_below должен быть в диапазоне (0, 100).")
        return value

    @field_validator("sell_above")
    @classmethod
    def _validate_sell_above(cls, value: Decimal, info: Any) -> Decimal:
        if value <= ZERO or value > HUNDRED:
            raise ValueError("sell_above должен быть в диапазоне (0, 100].")
        buy_below = info.data.get("buy_below")
        if isinstance(buy_below, Decimal) and value <= buy_below:
            raise ValueError("sell_above должен быть строго больше buy_below.")
        return value


class VolumeBreakoutParams(DecimalModel):
    lookback: int = Field(default=20, ge=2, le=200)
    volume_mult: Decimal = Decimal("1.5")
    exit_lookback: int = Field(default=10, ge=2, le=200)

    @field_validator("volume_mult", mode="before")
    @classmethod
    def _parse_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("volume_mult")
    @classmethod
    def _validate_volume_mult(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("volume_mult должен быть больше нуля.")
        return value


class BollingerMeanReversionParams(DecimalModel):
    period: int = Field(default=20, ge=2, le=200)
    std_mult: Decimal = Decimal("2.0")

    @field_validator("std_mult", mode="before")
    @classmethod
    def _parse_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("std_mult")
    @classmethod
    def _validate_std_mult(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("std_mult должен быть больше нуля.")
        return value


class VwapReversionParams(DecimalModel):
    std_mult: Decimal = Decimal("1.5")
    min_bars_in_session: int = Field(default=3, ge=1, le=50)

    @field_validator("std_mult", mode="before")
    @classmethod
    def _parse_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("std_mult")
    @classmethod
    def _validate_std_mult(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("std_mult должен быть больше нуля.")
        return value


class OrbBreakoutParams(DecimalModel):
    opening_bars: int = Field(default=3, ge=1, le=30)
    rvol_min: Decimal = Decimal("1.2")
    rvol_lookback: int = Field(default=10, ge=2, le=100)

    @field_validator("rvol_min", mode="before")
    @classmethod
    def _parse_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("rvol_min")
    @classmethod
    def _validate_rvol_min(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("rvol_min должен быть больше нуля.")
        return value


class RvolMomentumParams(DecimalModel):
    rvol_min: Decimal = Decimal("1.8")
    rvol_lookback: int = Field(default=10, ge=2, le=100)
    min_bars_in_session: int = Field(default=3, ge=1, le=50)

    @field_validator("rvol_min", mode="before")
    @classmethod
    def _parse_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("rvol_min")
    @classmethod
    def _validate_rvol_min(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("rvol_min должен быть больше нуля.")
        return value


_STRATEGY_CATALOG: tuple[StrategyMeta, ...] = (
    StrategyMeta(
        id="ema_cross",
        name="EMA Cross",
        description_ru=(
            "Пересечение быстрой и медленной экспоненциальных скользящих средних "
            "(по умолчанию 20/50). Вход при пересечении снизу вверх, выход — сверху вниз."
        ),
        default_params={"fast_period": 20, "slow_period": 50},
    ),
    StrategyMeta(
        id="rsi_pullback",
        name="RSI Pullback",
        description_ru=(
            "Возвратный вход после перепроданности по RSI (по умолчанию период 14, "
            "вход <= 35, выход >= 65)."
        ),
        default_params={"rsi_period": 14, "buy_below": "35", "sell_above": "65"},
    ),
    StrategyMeta(
        id="volume_breakout",
        name="Volume Breakout",
        description_ru=(
            "Пробой максимума последних N баров при повышенном объёме "
            "(>= mult × средний объём); выход при пробое минимума последних M баров."
        ),
        default_params={"lookback": 20, "volume_mult": "1.5", "exit_lookback": 10},
    ),
    StrategyMeta(
        id="bollinger_mean_reversion",
        name="Bollinger Mean Reversion",
        description_ru=(
            "Возврат к среднему по полосам Боллинджера (по умолчанию 20, 2.0): "
            "вход при закрытии ниже нижней полосы, выход при возврате к средней линии."
        ),
        default_params={"period": 20, "std_mult": "2.0"},
    ),
    StrategyMeta(
        id="vwap_reversion",
        name="VWAP Reversion",
        description_ru=(
            "Внутридневной возврат к сессионному VWAP: вход при закрытии <= VWAP − 1.5σ, "
            "выход при возврате к VWAP, по стопу или при закрытии дня (EOD-flat)."
        ),
        default_params={"std_mult": "1.5", "min_bars_in_session": 3},
    ),
    StrategyMeta(
        id="orb_breakout",
        name="ORB Breakout",
        description_ru=(
            "Пробой диапазона открытия (ORH) с подтверждением RVOL >= 1.2; "
            "выход при пробое ORL, по стопу или при закрытии дня (EOD-flat)."
        ),
        default_params={"opening_bars": 3, "rvol_min": "1.2", "rvol_lookback": 10},
    ),
    StrategyMeta(
        id="rvol_momentum",
        name="RVOL Momentum",
        description_ru=(
            "Внутридневной импульс выше VWAP при всплеске относительного объёма RVOL >= 1.8; "
            "выход при закрытии ниже VWAP или при закрытии дня (EOD-flat)."
        ),
        default_params={"rvol_min": "1.8", "rvol_lookback": 10, "min_bars_in_session": 3},
    ),
)

_STRATEGY_META_BY_ID: dict[StrategyId, StrategyMeta] = {meta.id: meta for meta in _STRATEGY_CATALOG}


class BacktestRequest(DecimalModel):
    """Input specification for a single-instrument daily strategy backtest."""

    ticker: str
    strategy: StrategyId
    timeframe: Timeframe = Timeframe.D1
    eod_flat: bool = True
    period_years: int = Field(default=3, ge=1, le=3)
    initial_capital_rub: Decimal = Decimal("1000000.00")
    stop_loss_pct: Decimal | None = Decimal("5.00")
    take_profit_pct: Decimal | None = Decimal("10.00")
    commission_rate_pct: Decimal = Decimal("0.05")
    slippage_pct: Decimal = Decimal("0.05")
    risk_free_rate_pct: Decimal = Decimal("16.00")
    skip_high_vol_stress: bool = False
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("ticker должен быть строкой.")
        normalized = value.upper().strip()
        if not normalized:
            raise ValueError("ticker не может быть пустым.")
        return normalized

    @field_validator(
        "initial_capital_rub",
        "stop_loss_pct",
        "take_profit_pct",
        "commission_rate_pct",
        "slippage_pct",
        "risk_free_rate_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("initial_capital_rub")
    @classmethod
    def _validate_capital(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("initial_capital_rub должен быть больше нуля.")
        return value

    @field_validator("stop_loss_pct")
    @classmethod
    def _validate_stop_loss(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (value <= ZERO or value >= HUNDRED):
            raise ValueError("stop_loss_pct должен быть в диапазоне (0, 100).")
        return value

    @field_validator("take_profit_pct")
    @classmethod
    def _validate_take_profit(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value <= ZERO:
            raise ValueError("take_profit_pct должен быть больше нуля.")
        return value

    @field_validator("commission_rate_pct", "slippage_pct")
    @classmethod
    def _validate_fee_pct(cls, value: Decimal, info: Any) -> Decimal:
        if value < ZERO or value >= HUNDRED:
            raise ValueError(f"{info.field_name} должен быть в диапазоне [0, 100).")
        return value

    @field_validator("risk_free_rate_pct")
    @classmethod
    def _validate_rf(cls, value: Decimal) -> Decimal:
        if value < ZERO:
            raise ValueError("risk_free_rate_pct не может быть отрицательным.")
        return value


class BacktestTrade(DecimalModel):
    """Completed round-trip long trade produced by the backtest engine."""

    entry_date: str
    exit_date: str
    entry_price: Decimal
    exit_price: Decimal
    lots: int
    quantity: int
    exit_reason: ExitReason
    pnl_rub: Decimal
    pnl_pct: Decimal
    commission_rub: Decimal


class EquityPoint(DecimalModel):
    """Daily equity curve point compared against buy-and-hold."""

    date: str
    equity_rub: Decimal
    buy_and_hold_rub: Decimal
    drawdown_pct: Decimal


class BacktestResult(DecimalModel):
    """Complete strict-Decimal report returned by ``run_backtest``."""

    ticker: str
    strategy: StrategyId
    strategy_name: str
    period_years: int
    start_date: str
    end_date: str
    bars_count: int
    skip_high_vol_stress: bool
    stress_bars_skipped: int
    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    total_return_pct: Decimal
    cagr_pct: Decimal | None
    buy_and_hold_pct: Decimal
    alpha_vs_bh_pct: Decimal
    risk_free_benchmark_pct: Decimal
    max_drawdown_pct: Decimal
    sharpe_ratio: Decimal | None
    win_rate_pct: Decimal | None
    profit_factor: Decimal | None
    trades_count: int
    total_commission_rub: Decimal = ZERO
    eod_flat_exits: int = 0
    timeframe: str = "1d"
    eod_flat: bool = True
    equity_curve: list[EquityPoint] = Field(default_factory=list)
    trades: list[BacktestTrade] = Field(default_factory=list)
    ml_filter_note_ru: str | None = None


def list_strategies() -> list[StrategyMeta]:
    """Return metadata for all built-in declarative strategies."""
    return [meta.model_copy(deep=True) for meta in _STRATEGY_CATALOG]


AnyStrategyParams = (
    EmaCrossParams
    | RsiPullbackParams
    | VolumeBreakoutParams
    | BollingerMeanReversionParams
    | VwapReversionParams
    | OrbBreakoutParams
    | RvolMomentumParams
)


def _validate_strategy_params(
    strategy: StrategyId,
    raw_params: dict[str, Any] | None,
) -> AnyStrategyParams:
    payload = dict(raw_params or {})
    try:
        if strategy == "ema_cross":
            return EmaCrossParams.model_validate(payload)
        if strategy == "rsi_pullback":
            return RsiPullbackParams.model_validate(payload)
        if strategy == "volume_breakout":
            return VolumeBreakoutParams.model_validate(payload)
        if strategy == "bollinger_mean_reversion":
            return BollingerMeanReversionParams.model_validate(payload)
        if strategy == "vwap_reversion":
            return VwapReversionParams.model_validate(payload)
        if strategy == "orb_breakout":
            return OrbBreakoutParams.model_validate(payload)
        if strategy == "rvol_momentum":
            return RvolMomentumParams.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"Некорректные параметры стратегии {strategy}: {exc}") from exc
    raise ValueError(f"Неизвестная стратегия: {strategy}")


def get_strategy_warmup_bars(
    strategy: StrategyId,
    params: dict[str, Any] | None = None,
) -> int:
    """Return recommended warmup bar count prior to the evaluation window."""
    parsed = _validate_strategy_params(strategy, params)
    if isinstance(parsed, EmaCrossParams):
        return max(parsed.slow_period * 3, 60)
    if isinstance(parsed, RsiPullbackParams):
        return max(parsed.rsi_period * 4, 60)
    if isinstance(parsed, VolumeBreakoutParams):
        return max(parsed.lookback, parsed.exit_lookback) + 5
    if isinstance(parsed, BollingerMeanReversionParams):
        return parsed.period + 5
    if isinstance(parsed, VwapReversionParams):
        return max(parsed.min_bars_in_session, 10)
    if isinstance(parsed, OrbBreakoutParams):
        return max(parsed.opening_bars, parsed.rvol_lookback) + 5
    return max(parsed.rvol_lookback, parsed.min_bars_in_session) + 5


def _ema_series(values: list[Decimal], period: int) -> list[Decimal | None]:
    """Causal pure-Decimal exponential moving average series."""
    n = len(values)
    result: list[Decimal | None] = [None] * n
    if period <= 0 or n < period:
        return result
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        alpha = _TWO / Decimal(period + 1)
        one_minus_alpha = _ONE - alpha
        seed = sum(values[:period], ZERO) / Decimal(period)
        result[period - 1] = seed
        prev = seed
        for idx in range(period, n):
            prev = values[idx] * alpha + prev * one_minus_alpha
            result[idx] = prev
    return result


def _rsi_series(closes: list[Decimal], period: int) -> list[Decimal | None]:
    """Causal Wilder RSI series in pure Decimal."""
    n = len(closes)
    result: list[Decimal | None] = [None] * n
    if period <= 0 or n <= period:
        return result
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        p_dec = Decimal(period)
        p_minus_1 = Decimal(period - 1)

        gains_sum = ZERO
        losses_sum = ZERO
        for idx in range(1, period + 1):
            delta = closes[idx] - closes[idx - 1]
            if delta > ZERO:
                gains_sum += delta
            elif delta < ZERO:
                losses_sum -= delta

        avg_gain = gains_sum / p_dec
        avg_loss = losses_sum / p_dec
        result[period] = _rsi_from_averages(avg_gain, avg_loss)

        for idx in range(period + 1, n):
            delta = closes[idx] - closes[idx - 1]
            gain = delta if delta > ZERO else ZERO
            loss = -delta if delta < ZERO else ZERO
            avg_gain = (avg_gain * p_minus_1 + gain) / p_dec
            avg_loss = (avg_loss * p_minus_1 + loss) / p_dec
            result[idx] = _rsi_from_averages(avg_gain, avg_loss)
    return result


def _rsi_from_averages(avg_gain: Decimal, avg_loss: Decimal) -> Decimal:
    if avg_loss == ZERO:
        return Decimal("50") if avg_gain == ZERO else HUNDRED
    rs = avg_gain / avg_loss
    return HUNDRED - (HUNDRED / (_ONE + rs))


def _sma_series(values: list[Decimal], period: int) -> list[Decimal | None]:
    """Causal simple moving average in pure Decimal."""
    n = len(values)
    result: list[Decimal | None] = [None] * n
    if period <= 0 or n < period:
        return result
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        p_dec = Decimal(period)
        window_sum = sum(values[:period], ZERO)
        result[period - 1] = window_sum / p_dec
        for idx in range(period, n):
            window_sum += values[idx] - values[idx - period]
            result[idx] = window_sum / p_dec
    return result


def _rolling_std_series(
    values: list[Decimal],
    period: int,
    sma: list[Decimal | None],
) -> list[Decimal | None]:
    """Causal population rolling standard deviation using Decimal.sqrt()."""
    n = len(values)
    result: list[Decimal | None] = [None] * n
    if period <= 0 or n < period:
        return result
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        p_dec = Decimal(period)
        for idx in range(period - 1, n):
            mean = sma[idx]
            if mean is None:
                continue
            variance = sum((v - mean) * (v - mean) for v in values[idx - period + 1 : idx + 1])
            variance /= p_dec
            result[idx] = variance.sqrt() if variance > ZERO else ZERO
    return result


def _compute_session_vwap_series(
    candles: list[Candle],
) -> tuple[list[Decimal | None], list[Decimal | None], list[int]]:
    """Compute causal MSK-session VWAP, volume-weighted std dev, and 0-based bar-in-session."""
    n = len(candles)
    vwap_list: list[Decimal | None] = [None] * n
    std_list: list[Decimal | None] = [None] * n
    bar_in_session: list[int] = [0] * n

    current_day: str | None = None
    cum_pv = ZERO
    cum_p2v = ZERO
    cum_v = ZERO
    session_idx = 0

    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        for idx, bar in enumerate(candles):
            day = _msk_day_str(bar.ts)
            if day != current_day:
                current_day = day
                cum_pv = ZERO
                cum_p2v = ZERO
                cum_v = ZERO
                session_idx = 0
            bar_in_session[idx] = session_idx
            session_idx += 1

            typical = (bar.high + bar.low + bar.close) / _THREE
            vol = bar.volume if bar.volume > ZERO else ZERO
            if vol > ZERO:
                cum_pv += typical * vol
                cum_p2v += typical * typical * vol
                cum_v += vol
            if cum_v > ZERO:
                vwap = cum_pv / cum_v
                var = max(ZERO, (cum_p2v / cum_v) - (vwap * vwap))
                vwap_list[idx] = vwap
                std_list[idx] = var.sqrt() if var > ZERO else ZERO
    return vwap_list, std_list, bar_in_session


def _compute_rolling_rvol_series(candles: list[Candle], lookback: int) -> list[Decimal | None]:
    """Causal relative volume: volume[i] / mean(volume[i-lookback:i])."""
    n = len(candles)
    result: list[Decimal | None] = [None] * n
    if lookback <= 0 or n <= lookback:
        return result
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        lb_dec = Decimal(lookback)
        for idx in range(lookback, n):
            prev_avg = sum((candles[j].volume for j in range(idx - lookback, idx)), ZERO) / lb_dec
            if prev_avg > ZERO:
                result[idx] = candles[idx].volume / prev_avg
    return result


def _compute_signals(
    candles: list[Candle],
    strategy: StrategyId,
    parsed_params: AnyStrategyParams,
) -> tuple[list[bool], list[bool]]:
    """Compute strictly causal (<= bar i) entry and exit signals."""
    n = len(candles)
    entries = [False] * n
    exits = [False] * n
    closes = [c.close for c in candles]

    if isinstance(parsed_params, EmaCrossParams):
        fast = _ema_series(closes, parsed_params.fast_period)
        slow = _ema_series(closes, parsed_params.slow_period)
        for idx in range(1, n):
            f_prev = fast[idx - 1]
            s_prev = slow[idx - 1]
            f_curr = fast[idx]
            s_curr = slow[idx]
            if f_prev is None or s_prev is None or f_curr is None or s_curr is None:
                continue
            if f_prev <= s_prev and f_curr > s_curr:
                entries[idx] = True
            elif f_prev >= s_prev and f_curr < s_curr:
                exits[idx] = True
        return entries, exits

    if isinstance(parsed_params, RsiPullbackParams):
        rsi = _rsi_series(closes, parsed_params.rsi_period)
        for idx in range(n):
            val = rsi[idx]
            if val is None:
                continue
            if val <= parsed_params.buy_below:
                entries[idx] = True
            elif val >= parsed_params.sell_above:
                exits[idx] = True
        return entries, exits

    if isinstance(parsed_params, VolumeBreakoutParams):
        highs = [c.high for c in candles]
        lows = [c.low for c in candles]
        volumes = [c.volume for c in candles]
        lb = parsed_params.lookback
        exit_lb = parsed_params.exit_lookback
        with localcontext() as ctx:
            ctx.prec = _MATH_PRECISION
            lb_dec = Decimal(lb)
            for idx in range(n):
                if idx >= lb:
                    prev_high = max(highs[idx - lb : idx])
                    avg_vol = sum(volumes[idx - lb : idx], ZERO) / lb_dec
                    if (
                        avg_vol > ZERO
                        and closes[idx] > prev_high
                        and volumes[idx] >= avg_vol * parsed_params.volume_mult
                    ):
                        entries[idx] = True
                if idx >= exit_lb:
                    prev_low = min(lows[idx - exit_lb : idx])
                    if closes[idx] < prev_low:
                        exits[idx] = True
        return entries, exits

    if isinstance(parsed_params, BollingerMeanReversionParams):
        sma = _sma_series(closes, parsed_params.period)
        std = _rolling_std_series(closes, parsed_params.period, sma)
        with localcontext() as ctx:
            ctx.prec = _MATH_PRECISION
            for idx in range(n):
                mid = sma[idx]
                sigma = std[idx]
                if mid is None or sigma is None:
                    continue
                lower = mid - parsed_params.std_mult * sigma
                if closes[idx] < lower:
                    entries[idx] = True
                elif closes[idx] >= mid:
                    exits[idx] = True
        return entries, exits

    if isinstance(parsed_params, VwapReversionParams):
        vwap_list, std_list, bar_in_session = _compute_session_vwap_series(candles)
        with localcontext() as ctx:
            ctx.prec = _MATH_PRECISION
            for idx in range(n):
                vwap = vwap_list[idx]
                sigma = std_list[idx]
                if vwap is None or sigma is None:
                    continue
                if bar_in_session[idx] >= parsed_params.min_bars_in_session and sigma > ZERO:
                    lower = vwap - parsed_params.std_mult * sigma
                    if closes[idx] <= lower:
                        entries[idx] = True
                if closes[idx] >= vwap:
                    exits[idx] = True
        return entries, exits

    if isinstance(parsed_params, OrbBreakoutParams):
        rvol_list = _compute_rolling_rvol_series(candles, parsed_params.rvol_lookback)
        current_day: str | None = None
        session_idx = 0
        orh: Decimal | None = None
        orl: Decimal | None = None
        for idx, bar in enumerate(candles):
            day = _msk_day_str(bar.ts)
            if day != current_day:
                current_day = day
                session_idx = 0
                orh = None
                orl = None
            if session_idx < parsed_params.opening_bars:
                orh = bar.high if orh is None else max(orh, bar.high)
                orl = bar.low if orl is None else min(orl, bar.low)
            else:
                rvol = rvol_list[idx]
                if (
                    orh is not None
                    and rvol is not None
                    and bar.close > orh
                    and rvol >= parsed_params.rvol_min
                ):
                    entries[idx] = True
                if orl is not None and bar.close < orl:
                    exits[idx] = True
            session_idx += 1
        return entries, exits

    # rvol_momentum
    vwap_list, _std_list, bar_in_session = _compute_session_vwap_series(candles)
    rvol_list = _compute_rolling_rvol_series(candles, parsed_params.rvol_lookback)
    for idx, bar in enumerate(candles):
        vwap = vwap_list[idx]
        rvol = rvol_list[idx]
        if vwap is None:
            continue
        if (
            bar_in_session[idx] >= parsed_params.min_bars_in_session
            and rvol is not None
            and rvol >= parsed_params.rvol_min
            and bar.close > vwap
            and bar.close > bar.open
        ):
            entries[idx] = True
        elif bar.close < vwap:
            exits[idx] = True
    return entries, exits


def _size_max_lots(
    cash: Decimal,
    fill_price: Decimal,
    lot_size: int,
    commission_rate_pct: Decimal,
) -> int:
    """Compute maximum affordable whole lots including exact commission via ROUND_FLOOR."""
    if cash <= ZERO or fill_price <= ZERO or lot_size <= 0:
        return 0
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        lot_notional = fill_price * Decimal(lot_size)
        if lot_notional <= ZERO:
            return 0
        comm_factor = _ONE + (commission_rate_pct / HUNDRED)
        est_lots = int(
            (cash / (lot_notional * comm_factor)).to_integral_value(rounding=ROUND_FLOOR)
        )
        lots = max(0, est_lots)
        # Fine-tune for q2 rounding on notional and commission.
        while lots > 0:
            notional = q2(fill_price * Decimal(lots * lot_size))
            comm = compute_commission(notional, commission_rate_pct)
            if notional + comm <= cash:
                break
            lots -= 1
        while True:
            next_lots = lots + 1
            notional = q2(fill_price * Decimal(next_lots * lot_size))
            comm = compute_commission(notional, commission_rate_pct)
            if notional + comm <= cash:
                lots = next_lots
            else:
                break
        return lots


def _compute_sharpe_ratio(
    equities: list[Decimal],
    risk_free_rate_pct: Decimal,
) -> Decimal | None:
    """Annualized Sharpe ratio computed strictly with Decimal and Decimal.sqrt()."""
    if len(equities) < 3:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        rf_annual = risk_free_rate_pct / HUNDRED
        rf_daily = ((_ONE + rf_annual).ln() / _TRADING_DAYS_PER_YEAR).exp() - _ONE
        excess_returns: list[Decimal] = []
        for idx in range(1, len(equities)):
            prev = equities[idx - 1]
            curr = equities[idx]
            if prev <= ZERO:
                continue
            excess_returns.append(((curr - prev) / prev) - rf_daily)
        count = len(excess_returns)
        if count < 2:
            return None
        mean_excess = sum(excess_returns, ZERO) / Decimal(count)
        variance = sum((r - mean_excess) * (r - mean_excess) for r in excess_returns) / Decimal(
            count - 1
        )
        if variance <= ZERO:
            return None
        std_dev = variance.sqrt()
        if std_dev <= ZERO:
            return None
        return q2((mean_excess / std_dev) * _TRADING_DAYS_PER_YEAR.sqrt())


def _compute_cagr_pct(
    initial_capital: Decimal,
    final_equity: Decimal,
    days_elapsed: int,
) -> Decimal | None:
    if days_elapsed < 30 or initial_capital <= ZERO or final_equity <= ZERO:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        years = Decimal(days_elapsed) / _CALENDAR_DAYS_PER_YEAR
        ratio = final_equity / initial_capital
        cagr = (ratio.ln() / years).exp() - _ONE
        return q2(cagr * HUNDRED)


def _compute_rf_benchmark_pct(risk_free_rate_pct: Decimal, days_elapsed: int) -> Decimal:
    if days_elapsed <= 0 or risk_free_rate_pct <= ZERO:
        return ZERO
    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        years = Decimal(days_elapsed) / _CALENDAR_DAYS_PER_YEAR
        rf_annual = risk_free_rate_pct / HUNDRED
        compounded = ((_ONE + rf_annual).ln() * years).exp() - _ONE
        return q2(compounded * HUNDRED)


def _build_ml_filter_note(
    skip_high_vol_stress: bool,
    stress_dates: set[str] | None,
    stress_bars_skipped: int,
) -> str | None:
    if not skip_high_vol_stress:
        return None
    if stress_dates is None:
        return "ML-фильтр режима стресса включён, но данные о стресс-датах недоступны."
    if stress_bars_skipped > 0:
        return (
            f"ML-фильтр пропустил {stress_bars_skipped} сигналов входа "
            "в режиме высокой волатильности."
        )
    return "ML-фильтр активен: в выбранном периоде сигналы входа не попали на стресс-дни."


def _empty_result(
    request: BacktestRequest,
    strategy_meta: StrategyMeta,
    stress_dates: set[str] | None,
) -> BacktestResult:
    capital = q2(request.initial_capital_rub)
    return BacktestResult(
        ticker=request.ticker,
        strategy=request.strategy,
        strategy_name=strategy_meta.name,
        period_years=request.period_years,
        start_date="",
        end_date="",
        bars_count=0,
        skip_high_vol_stress=request.skip_high_vol_stress,
        stress_bars_skipped=0,
        initial_capital_rub=capital,
        final_equity_rub=capital,
        total_return_pct=ZERO,
        cagr_pct=None,
        buy_and_hold_pct=ZERO,
        alpha_vs_bh_pct=ZERO,
        risk_free_benchmark_pct=ZERO,
        max_drawdown_pct=ZERO,
        sharpe_ratio=None,
        win_rate_pct=None,
        profit_factor=None,
        trades_count=0,
        total_commission_rub=ZERO,
        eod_flat_exits=0,
        timeframe=request.timeframe.value,
        eod_flat=request.eod_flat,
        equity_curve=[],
        trades=[],
        ml_filter_note_ru=_build_ml_filter_note(request.skip_high_vol_stress, stress_dates, 0),
    )


def run_backtest(
    candles: list[Candle],
    request: BacktestRequest,
    *,
    lot_size: int = 1,
    stress_dates: set[str] | None = None,
    eval_start_date: str | None = None,
) -> BacktestResult:
    """Run a strict-Decimal, zero-look-ahead long-only backtest over daily candles.

    Conventions:
    - Signals are evaluated strictly from candles ``<= i`` (at close of bar ``i``).
    - Signal entries and exits execute at ``Open`` of bar ``i + 1`` with adverse slippage.
    - Intrabar SL/TP is conservative: if both trigger on the same bar, SL executes first.
      Gap-down below SL fills at bar ``Open`` (worse price), minus slippage.
    - ``EquityPoint.drawdown_pct`` is ``<= 0`` (underwater curve);
      ``BacktestResult.max_drawdown_pct`` is positive magnitude (``>= 0``).
    """
    if lot_size <= 0:
        raise ValueError("lot_size должен быть положительным целым числом.")

    strategy_meta = _STRATEGY_META_BY_ID[request.strategy]
    parsed_params = _validate_strategy_params(request.strategy, request.params)

    if not candles:
        return _empty_result(request, strategy_meta, stress_dates)

    is_intraday = request.timeframe in _INTRADAY_TIMEFRAMES
    # Sort chronologically and deduplicate (by full ISO timestamp for intraday, date for 1d).
    by_key: dict[str, Candle] = {}
    for candle in sorted(candles, key=lambda c: _ensure_utc(c.ts)):
        key = (
            _ensure_utc(candle.ts).astimezone(_MSK_TZ).isoformat()
            if is_intraday
            else candle.ts.date().isoformat()
        )
        by_key[key] = candle
    ordered_dates = list(by_key.keys())
    ordered_candles = list(by_key.values())
    bar_days = [
        _msk_day_str(c.ts) if is_intraday else d[:10]
        for c, d in zip(ordered_candles, ordered_dates, strict=True)
    ]

    eval_start_idx = 0
    if eval_start_date is not None:
        eval_start_idx = next(
            (i for i, d in enumerate(ordered_dates) if d[:10] >= eval_start_date[:10]),
            len(ordered_dates),
        )
    if eval_start_idx >= len(ordered_candles):
        return _empty_result(request, strategy_meta, stress_dates)

    entry_signals, exit_signals = _compute_signals(ordered_candles, request.strategy, parsed_params)

    slip_rate = request.slippage_pct / HUNDRED
    sl_rate = request.stop_loss_pct / HUNDRED if request.stop_loss_pct is not None else None
    tp_rate = request.take_profit_pct / HUNDRED if request.take_profit_pct is not None else None
    active_stress = stress_dates if stress_dates is not None else set()

    initial_capital = q2(request.initial_capital_rub)
    cash = initial_capital
    peak_equity = initial_capital
    min_drawdown_pct = ZERO

    pos_lots = 0
    pos_qty = 0
    pos_entry_date = ""
    pos_entry_price = ZERO
    pos_entry_notional = ZERO
    pos_entry_comm = ZERO
    pos_stop_price: Decimal | None = None
    pos_take_price: Decimal | None = None

    pending_entry = False
    pending_exit = False
    stress_bars_skipped = 0
    eod_flat_exits = 0

    trades: list[BacktestTrade] = []
    equity_curve: list[EquityPoint] = []
    equity_values: list[Decimal] = []
    daily_equity_by_day: dict[str, Decimal] = {}

    bh_base_price = ordered_candles[eval_start_idx].close
    last_idx = len(ordered_candles) - 1

    def _close_position(exit_date: str, exit_fill: Decimal, reason: ExitReason) -> None:
        nonlocal cash, pos_lots, pos_qty, pos_entry_date, pos_entry_price
        nonlocal pos_entry_notional, pos_entry_comm, pos_stop_price, pos_take_price

        safe_fill = max(ZERO, q4(exit_fill))
        exit_notional = q2(safe_fill * Decimal(pos_qty))
        exit_comm = compute_commission(exit_notional, request.commission_rate_pct)
        total_comm = q2(pos_entry_comm + exit_comm)
        cash = q2(cash + exit_notional - exit_comm)

        pnl_rub = q2((exit_notional - pos_entry_notional) - total_comm)
        cost_basis = pos_entry_notional + pos_entry_comm
        pnl_pct = q2(pnl_rub / cost_basis * HUNDRED) if cost_basis > ZERO else ZERO

        trades.append(
            BacktestTrade(
                entry_date=pos_entry_date,
                exit_date=exit_date,
                entry_price=_format_price(pos_entry_price),
                exit_price=_format_price(safe_fill),
                lots=pos_lots,
                quantity=pos_qty,
                exit_reason=reason,
                pnl_rub=pnl_rub,
                pnl_pct=pnl_pct,
                commission_rub=total_comm,
            )
        )

        pos_lots = 0
        pos_qty = 0
        pos_entry_date = ""
        pos_entry_price = ZERO
        pos_entry_notional = ZERO
        pos_entry_comm = ZERO
        pos_stop_price = None
        pos_take_price = None

    with localcontext() as ctx:
        ctx.prec = _MATH_PRECISION
        for idx in range(eval_start_idx, len(ordered_candles)):
            bar = ordered_candles[idx]
            bar_date = ordered_dates[idx]

            # 1. Execute pending signal-based order from previous bar's close at this bar's Open.
            if pending_exit and pos_qty > 0:
                exit_fill = bar.open * (_ONE - slip_rate)
                _close_position(bar_date, exit_fill, "signal")
            elif pending_entry and pos_qty == 0:
                buy_fill = q4(bar.open * (_ONE + slip_rate))
                lots = _size_max_lots(cash, buy_fill, lot_size, request.commission_rate_pct)
                if lots > 0:
                    qty = lots * lot_size
                    entry_notional = q2(buy_fill * Decimal(qty))
                    entry_comm = compute_commission(entry_notional, request.commission_rate_pct)
                    cash = q2(cash - entry_notional - entry_comm)
                    pos_lots = lots
                    pos_qty = qty
                    pos_entry_date = bar_date
                    pos_entry_price = buy_fill
                    pos_entry_notional = entry_notional
                    pos_entry_comm = entry_comm
                    pos_stop_price = (
                        q4(buy_fill * (_ONE - sl_rate)) if sl_rate is not None else None
                    )
                    pos_take_price = (
                        q4(buy_fill * (_ONE + tp_rate)) if tp_rate is not None else None
                    )
            pending_entry = False
            pending_exit = False

            # 2. Conservative intrabar SL/TP check (SL triggers first if both hit).
            if pos_qty > 0:
                sl_hit = pos_stop_price is not None and bar.low <= pos_stop_price
                tp_hit = pos_take_price is not None and bar.high >= pos_take_price
                if sl_hit and pos_stop_price is not None:
                    raw_exit = bar.open if bar.open <= pos_stop_price else pos_stop_price
                    _close_position(bar_date, raw_exit * (_ONE - slip_rate), "stop_loss")
                elif tp_hit and pos_take_price is not None:
                    _close_position(bar_date, pos_take_price * (_ONE - slip_rate), "take_profit")

            # 3. Intraday EOD-flat: close any open position on the last bar of each MSK day.
            is_last_bar_of_day = (idx == last_idx) or (bar_days[idx + 1] != bar_days[idx])
            if is_intraday and request.eod_flat and is_last_bar_of_day and pos_qty > 0:
                _close_position(bar_date, bar.close * (_ONE - slip_rate), "eod_flat")
                eod_flat_exits += 1
            # 3b. Force-close open position at the final bar close.
            elif idx == last_idx and pos_qty > 0:
                _close_position(bar_date, bar.close * (_ONE - slip_rate), "end_of_period")

            # 4. Mark-to-market equity curve & buy-and-hold baseline.
            pos_value = q2(Decimal(pos_qty) * bar.close) if pos_qty > 0 else ZERO
            equity_rub = q2(cash + pos_value)
            if equity_rub > peak_equity:
                peak_equity = equity_rub
            drawdown_pct = (
                q2((equity_rub - peak_equity) / peak_equity * HUNDRED)
                if peak_equity > ZERO
                else ZERO
            )
            if drawdown_pct < min_drawdown_pct:
                min_drawdown_pct = drawdown_pct

            buy_and_hold_rub = (
                q2(initial_capital * bar.close / bh_base_price)
                if bh_base_price > ZERO
                else initial_capital
            )
            equity_values.append(equity_rub)
            daily_equity_by_day[bar_days[idx]] = equity_rub
            equity_curve.append(
                EquityPoint(
                    date=bar_date,
                    equity_rub=equity_rub,
                    buy_and_hold_rub=buy_and_hold_rub,
                    drawdown_pct=drawdown_pct,
                )
            )

            # 5. Evaluate close-of-bar signal for execution on next bar's Open.
            if idx < last_idx:
                if is_intraday and request.eod_flat and is_last_bar_of_day:
                    # Never queue an overnight entry when EOD-flat is enforced.
                    pending_entry = False
                    pending_exit = False
                elif pos_qty > 0:
                    if exit_signals[idx]:
                        pending_exit = True
                elif entry_signals[idx]:
                    if request.skip_high_vol_stress and bar_date[:10] in active_stress:
                        stress_bars_skipped += 1
                    else:
                        pending_entry = True

    start_date_str = ordered_dates[eval_start_idx]
    end_date_str = ordered_dates[last_idx]
    days_elapsed = (
        date.fromisoformat(end_date_str[:10]) - date.fromisoformat(start_date_str[:10])
    ).days

    final_equity_rub = equity_curve[-1].equity_rub
    total_return_pct = q2((final_equity_rub - initial_capital) / initial_capital * HUNDRED)
    cagr_pct = _compute_cagr_pct(initial_capital, final_equity_rub, days_elapsed)

    bh_last_close = ordered_candles[last_idx].close
    buy_and_hold_pct = (
        q2((bh_last_close - bh_base_price) / bh_base_price * HUNDRED)
        if bh_base_price > ZERO
        else ZERO
    )
    alpha_vs_bh_pct = q2(total_return_pct - buy_and_hold_pct)
    risk_free_benchmark_pct = _compute_rf_benchmark_pct(request.risk_free_rate_pct, days_elapsed)
    max_drawdown_pct = q2(abs(min_drawdown_pct))
    sharpe_equities = list(daily_equity_by_day.values()) if is_intraday else equity_values
    sharpe_ratio = _compute_sharpe_ratio(sharpe_equities, request.risk_free_rate_pct)

    trades_count = len(trades)
    total_commission_rub = q2(sum((t.commission_rub for t in trades), ZERO))
    if trades_count == 0:
        win_rate_pct: Decimal | None = None
        profit_factor: Decimal | None = None
    else:
        wins = sum(1 for t in trades if t.pnl_rub > ZERO)
        win_rate_pct = q2(Decimal(wins) / Decimal(trades_count) * HUNDRED)
        gross_profit = sum((t.pnl_rub for t in trades if t.pnl_rub > ZERO), ZERO)
        gross_loss = sum((abs(t.pnl_rub) for t in trades if t.pnl_rub < ZERO), ZERO)
        profit_factor = q2(gross_profit / gross_loss) if gross_loss > ZERO else None

    return BacktestResult(
        ticker=request.ticker,
        strategy=request.strategy,
        strategy_name=strategy_meta.name,
        period_years=request.period_years,
        start_date=start_date_str,
        end_date=end_date_str,
        bars_count=len(equity_curve),
        skip_high_vol_stress=request.skip_high_vol_stress,
        stress_bars_skipped=stress_bars_skipped,
        initial_capital_rub=initial_capital,
        final_equity_rub=final_equity_rub,
        total_return_pct=total_return_pct,
        cagr_pct=cagr_pct,
        buy_and_hold_pct=buy_and_hold_pct,
        alpha_vs_bh_pct=alpha_vs_bh_pct,
        risk_free_benchmark_pct=risk_free_benchmark_pct,
        max_drawdown_pct=max_drawdown_pct,
        sharpe_ratio=sharpe_ratio,
        win_rate_pct=win_rate_pct,
        profit_factor=profit_factor,
        trades_count=trades_count,
        total_commission_rub=total_commission_rub,
        eod_flat_exits=eod_flat_exits,
        timeframe=request.timeframe.value,
        eod_flat=request.eod_flat,
        equity_curve=equity_curve,
        trades=trades,
        ml_filter_note_ru=_build_ml_filter_note(
            request.skip_high_vol_stress,
            stress_dates,
            stress_bars_skipped,
        ),
    )
