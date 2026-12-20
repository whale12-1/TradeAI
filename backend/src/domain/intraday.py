"""Pure Decimal intraday overlays (VWAP bands, ORB, RVOL by TOD, ATR) and in-play scanner."""

from __future__ import annotations

from bisect import bisect_right
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from src.domain.models import (
    HUNDRED,
    ZERO,
    AssetClass,
    Candle,
    DecimalModel,
    Quote,
    TickerMeta,
    Timeframe,
    q2,
    q4,
)
from src.domain.universe import DEFAULT_TICKER_META, FORTS_PERPETUAL_TICKERS, MOEX_TOP20_TICKERS

MSK_TZ = timezone(timedelta(hours=3))
ORB_START_MSK = time(9, 0)
ORB_END_MSK = time(9, 30)

PositionState = Literal[
    "above_vwap",
    "below_vwap",
    "orb_breakout_up",
    "orb_breakout_down",
    "neutral",
]
OrbSignal = Literal["BREAKOUT_UP", "BREAKOUT_DOWN", "INSIDE", "UNKNOWN"]

VwapTuple = tuple[
    Decimal | None,
    Decimal | None,
    Decimal | None,
    Decimal | None,
    Decimal | None,
]

_THREE = Decimal("3")
_TWO = Decimal("2")
_SCORE_CAP = Decimal("100")
_RVOL_MAX_PTS = Decimal("40")
_RVOL_WEIGHT = Decimal("15")
_VWAP_DEV_MAX_PTS = Decimal("25")
_VWAP_DEV_WEIGHT = Decimal("10")
_MOVE_MAX_PTS = Decimal("20")
_MOVE_WEIGHT = Decimal("5")
_ORB_BONUS_PTS = Decimal("15")


class IntradayOverlayPoint(DecimalModel):
    ts: datetime
    vwap: Decimal | None = None
    vwap_upper_1s: Decimal | None = None
    vwap_lower_1s: Decimal | None = None
    vwap_upper_2s: Decimal | None = None
    vwap_lower_2s: Decimal | None = None
    rvol: Decimal | None = None
    atr_intraday: Decimal | None = None


class IntradayOverlaysResponse(DecimalModel):
    ticker: str
    timeframe: Timeframe
    session_date: str | None = None
    vwap: Decimal | None = None
    vwap_upper_1s: Decimal | None = None
    vwap_lower_1s: Decimal | None = None
    orh: Decimal | None = None
    orl: Decimal | None = None
    rvol: Decimal | None = None
    atr_intraday: Decimal | None = None
    position_state: PositionState = "neutral"
    points: list[IntradayOverlayPoint] = Field(default_factory=list)


class IntradayScannerRow(DecimalModel):
    ticker: str
    name: str
    asset_class: AssetClass = "stock"
    board: str = "TQBR"
    last_price: Decimal | None = None
    change_pct: Decimal | None = None
    vwap: Decimal | None = None
    vwap_deviation_pct: Decimal | None = None
    orh: Decimal | None = None
    orl: Decimal | None = None
    rvol: Decimal | None = None
    atr_intraday: Decimal | None = None
    position_state: PositionState = "neutral"
    in_play_score: Decimal = ZERO
    orb_signal: OrbSignal = "UNKNOWN"
    turnover_rub: Decimal | None = None


def _to_msk(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC).astimezone(MSK_TZ)
    return ts.astimezone(MSK_TZ)


def _decimal_median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / _TWO


def _parse_session_date(session_date: date | str | None) -> date | None:
    if session_date is None:
        return None
    if isinstance(session_date, date):
        return session_date
    return date.fromisoformat(session_date.strip())


def _vwap_and_std_series(candles: list[Candle]) -> list[tuple[Decimal, Decimal] | None]:
    """Causal per-bar ``(vwap, std_dev)`` pairs anchored to the Moscow trading date."""
    if not candles:
        return []

    # Accumulate per Moscow trading date in chronological order.
    cum_vol_by_day: dict[date, Decimal] = {}
    cum_pv_by_day: dict[date, Decimal] = {}
    cum_p2v_by_day: dict[date, Decimal] = {}
    results: list[tuple[Decimal, Decimal] | None] = []

    for candle in candles:
        msk_day = _to_msk(candle.ts).date()
        vol = candle.volume if candle.volume > ZERO else ZERO
        tp = (candle.high + candle.low + candle.close) / _THREE

        cum_vol = cum_vol_by_day.get(msk_day, ZERO) + vol
        cum_pv = cum_pv_by_day.get(msk_day, ZERO) + tp * vol
        cum_p2v = cum_p2v_by_day.get(msk_day, ZERO) + tp * tp * vol

        cum_vol_by_day[msk_day] = cum_vol
        cum_pv_by_day[msk_day] = cum_pv
        cum_p2v_by_day[msk_day] = cum_p2v

        if cum_vol <= ZERO:
            results.append(None)
            continue

        vwap = cum_pv / cum_vol
        variance = (cum_p2v / cum_vol) - (vwap * vwap)
        if variance < ZERO:
            variance = ZERO
        results.append((vwap, variance.sqrt()))

    return results


def compute_session_vwap_series(candles: list[Candle]) -> list[VwapTuple]:
    """Compute session-anchored VWAP and ±1σ / ±2σ population std dev bands (UTC+3 reset)."""
    results: list[VwapTuple] = []
    for point in _vwap_and_std_series(candles):
        if point is None:
            results.append((None, None, None, None, None))
            continue
        vwap, std_dev = point
        results.append(
            (
                q4(vwap),
                q4(vwap + std_dev),
                q4(vwap - std_dev),
                q4(vwap + _TWO * std_dev),
                q4(vwap - _TWO * std_dev),
            )
        )
    return results


def compute_session_vwap_std_series(candles: list[Candle]) -> list[Decimal | None]:
    """Return the causal session VWAP population σ series (UTC+3 reset) in pure Decimal."""
    return [None if point is None else q4(point[1]) for point in _vwap_and_std_series(candles)]


def _fallback_orb_bar_count(timeframe: Timeframe) -> int:
    if timeframe == Timeframe.M1:
        return 30
    if timeframe == Timeframe.M5:
        return 6
    if timeframe == Timeframe.M15:
        return 2
    if timeframe == Timeframe.H1:
        return 1
    return 6


def compute_opening_range(
    candles_5m_or_1m: list[Candle],
    session_date: date | str | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """Return (ORH, ORL) for 09:00–09:30 MSK, falling back to first 6×5m / 30×1m bars."""
    if not candles_5m_or_1m:
        return None, None

    ordered = sorted(candles_5m_or_1m, key=lambda c: c.ts)
    target_date = _parse_session_date(session_date)
    if target_date is None:
        target_date = _to_msk(ordered[-1].ts).date()

    session_bars = [c for c in ordered if _to_msk(c.ts).date() == target_date]
    if not session_bars:
        return None, None

    orb_window = [c for c in session_bars if ORB_START_MSK <= _to_msk(c.ts).time() < ORB_END_MSK]
    if not orb_window:
        count = _fallback_orb_bar_count(session_bars[0].timeframe)
        orb_window = session_bars[:count]

    if not orb_window:
        return None, None

    orh = q4(max(c.high for c in orb_window))
    orl = q4(min(c.low for c in orb_window))
    return orh, orl


def compute_rvol_by_tod(candles: list[Candle]) -> list[Decimal | None]:
    """Compute cumulative volume ratio vs median cumulative volume at same MSK TOD on prior days."""
    if not candles:
        return []

    # Work in chronological order while mapping results back to input indices.
    indexed = sorted(enumerate(candles), key=lambda item: item[1].ts)
    results: list[Decimal | None] = [None] * len(candles)

    # Prior days stored as parallel sorted lists: (list_of_tod_minutes, list_of_cum_vol).
    prior_days: list[tuple[list[int], list[Decimal]]] = []

    current_day: date | None = None
    cum_vol = ZERO
    day_tods: list[int] = []
    day_cum_vols: list[Decimal] = []

    for orig_idx, candle in indexed:
        msk_dt = _to_msk(candle.ts)
        msk_day = msk_dt.date()
        tod_min = msk_dt.hour * 60 + msk_dt.minute

        if current_day is None:
            current_day = msk_day
        elif msk_day != current_day:
            if day_tods:
                prior_days.append((day_tods, day_cum_vols))
            current_day = msk_day
            cum_vol = ZERO
            day_tods = []
            day_cum_vols = []

        bar_vol = candle.volume if candle.volume > ZERO else ZERO
        cum_vol += bar_vol

        if day_tods and day_tods[-1] == tod_min:
            day_cum_vols[-1] = cum_vol
        else:
            day_tods.append(tod_min)
            day_cum_vols.append(cum_vol)

        if prior_days:
            samples: list[Decimal] = []
            for p_tods, p_vols in prior_days:
                pos = bisect_right(p_tods, tod_min) - 1
                if pos >= 0:
                    samples.append(p_vols[pos])
            median_vol = _decimal_median(samples)
            if median_vol is not None and median_vol > ZERO:
                results[orig_idx] = q4(cum_vol / median_vol)

    return results


def compute_intraday_atr(candles: list[Candle], period: int = 14) -> list[Decimal | None]:
    """Compute Wilder's Average True Range series in pure Decimal."""
    n = len(candles)
    if period <= 0 or n == 0:
        return [None] * n
    if n < period:
        return [None] * n

    true_ranges: list[Decimal] = []
    for idx, candle in enumerate(candles):
        hl = candle.high - candle.low
        if idx == 0:
            true_ranges.append(hl)
        else:
            prev_close = candles[idx - 1].close
            tr = max(hl, abs(candle.high - prev_close), abs(candle.low - prev_close))
            true_ranges.append(tr)

    period_dec = Decimal(period)
    prev_weight = Decimal(period - 1)
    result: list[Decimal | None] = [None] * n
    atr = sum(true_ranges[:period], ZERO) / period_dec
    result[period - 1] = q4(atr)

    for idx in range(period, n):
        atr = (atr * prev_weight + true_ranges[idx]) / period_dec
        result[idx] = q4(atr)

    return result


def _evaluate_position_state(
    price: Decimal | None,
    vwap: Decimal | None,
    orh: Decimal | None,
    orl: Decimal | None,
) -> PositionState:
    if price is None:
        return "neutral"
    if orh is not None and price > orh:
        return "orb_breakout_up"
    if orl is not None and price < orl:
        return "orb_breakout_down"
    if vwap is not None and price > vwap:
        return "above_vwap"
    if vwap is not None and price < vwap:
        return "below_vwap"
    return "neutral"


def _evaluate_orb_signal(
    price: Decimal | None,
    orh: Decimal | None,
    orl: Decimal | None,
) -> OrbSignal:
    if price is None or orh is None or orl is None:
        return "UNKNOWN"
    if price > orh:
        return "BREAKOUT_UP"
    if price < orl:
        return "BREAKOUT_DOWN"
    return "INSIDE"


def build_intraday_overlays(
    ticker: str,
    timeframe: Timeframe,
    candles: list[Candle],
) -> IntradayOverlaysResponse:
    """Build VWAP bands, ORB levels, RVOL by TOD, ATR(14), and position state."""
    norm_ticker = ticker.upper()
    if not candles:
        return IntradayOverlaysResponse(ticker=norm_ticker, timeframe=timeframe)

    ordered = sorted(candles, key=lambda c: c.ts)
    vwap_series = compute_session_vwap_series(ordered)
    rvol_series = compute_rvol_by_tod(ordered)
    atr_series = compute_intraday_atr(ordered, period=14)

    latest_date = _to_msk(ordered[-1].ts).date()
    orh, orl = compute_opening_range(ordered, session_date=latest_date)

    points: list[IntradayOverlayPoint] = []
    for idx, candle in enumerate(ordered):
        vwap, upper_1s, lower_1s, upper_2s, lower_2s = vwap_series[idx]
        points.append(
            IntradayOverlayPoint(
                ts=candle.ts,
                vwap=vwap,
                vwap_upper_1s=upper_1s,
                vwap_lower_1s=lower_1s,
                vwap_upper_2s=upper_2s,
                vwap_lower_2s=lower_2s,
                rvol=rvol_series[idx],
                atr_intraday=atr_series[idx],
            )
        )

    last_pt = points[-1]
    last_close = ordered[-1].close
    position_state = _evaluate_position_state(last_close, last_pt.vwap, orh, orl)

    return IntradayOverlaysResponse(
        ticker=norm_ticker,
        timeframe=timeframe,
        session_date=latest_date.isoformat(),
        vwap=last_pt.vwap,
        vwap_upper_1s=last_pt.vwap_upper_1s,
        vwap_lower_1s=last_pt.vwap_lower_1s,
        orh=orh,
        orl=orl,
        rvol=last_pt.rvol,
        atr_intraday=last_pt.atr_intraday,
        position_state=position_state,
        points=points,
    )


def _compute_in_play_score(
    rvol: Decimal | None,
    vwap_deviation_pct: Decimal | None,
    change_pct: Decimal | None,
    orb_signal: OrbSignal,
) -> Decimal:
    score = ZERO
    if rvol is not None and rvol > ZERO:
        score += min(_RVOL_MAX_PTS, rvol * _RVOL_WEIGHT)
    if vwap_deviation_pct is not None:
        score += min(_VWAP_DEV_MAX_PTS, abs(vwap_deviation_pct) * _VWAP_DEV_WEIGHT)
    if change_pct is not None:
        score += min(_MOVE_MAX_PTS, abs(change_pct) * _MOVE_WEIGHT)
    if orb_signal in ("BREAKOUT_UP", "BREAKOUT_DOWN"):
        score += _ORB_BONUS_PTS
    return q2(min(_SCORE_CAP, max(ZERO, score)))


def _compute_session_change_pct(
    candles: list[Candle],
    last_price: Decimal | None,
) -> Decimal | None:
    if not candles or last_price is None:
        return None
    latest_day = _to_msk(candles[-1].ts).date()
    prev_bars = [c for c in candles if _to_msk(c.ts).date() < latest_day]
    if prev_bars:
        ref = prev_bars[-1].close
    else:
        session_bars = [c for c in candles if _to_msk(c.ts).date() == latest_day]
        ref = session_bars[0].open if session_bars else ZERO
    if ref <= ZERO:
        return None
    return q2((last_price - ref) / ref * HUNDRED)


_WIDE_MOVE_MAX_PTS = Decimal("40")
_TURNOVER_5B = Decimal("5000000000")
_TURNOVER_1B = Decimal("1000000000")
_TURNOVER_300M = Decimal("300000000")
_TURNOVER_100M = Decimal("100000000")
_TURNOVER_20M = Decimal("20000000")


def _compute_wide_turnover_bonus(turnover_rub: Decimal | None) -> Decimal:
    if turnover_rub is None or turnover_rub <= ZERO:
        return ZERO
    if turnover_rub >= _TURNOVER_5B:
        return Decimal("25")
    if turnover_rub >= _TURNOVER_1B:
        return Decimal("20")
    if turnover_rub >= _TURNOVER_300M:
        return Decimal("15")
    if turnover_rub >= _TURNOVER_100M:
        return Decimal("10")
    if turnover_rub >= _TURNOVER_20M:
        return Decimal("5")
    return Decimal("2")


def _compute_wide_in_play_score(
    change_pct: Decimal | None,
    turnover_rub: Decimal | None,
) -> Decimal:
    score = ZERO
    if change_pct is not None:
        score += min(_WIDE_MOVE_MAX_PTS, abs(change_pct) * _MOVE_WEIGHT)
    score += _compute_wide_turnover_bonus(turnover_rub)
    return q2(min(_SCORE_CAP, max(ZERO, score)))


def build_intraday_scanner(
    market_store: Any,
    quotes: dict[str, Quote] | None = None,
    *,
    asset_filter: str | None = None,
    wide_instruments: list[Any] | None = None,
    max_rows: int = 50,
) -> list[IntradayScannerRow]:
    """Rank universe tickers (stocks + FORTS) by intraday in-play score (0–100)."""
    norm_filter = asset_filter.strip().lower() if asset_filter else None
    if norm_filter == "all":
        norm_filter = None

    quotes_map = quotes or {}
    rows: list[IntradayScannerRow] = []

    if wide_instruments:
        avail_fn = getattr(market_store, "get_available_tickers", None)
        available_m1: set[str] | None = None
        if callable(avail_fn):
            try:
                available_m1 = set(avail_fn(Timeframe.M1))
            except Exception:  # noqa: BLE001
                available_m1 = None

        for item in wide_instruments:
            item_class = str(getattr(item, "asset_class", "")).lower()
            if item_class not in ("stock", "futures"):
                continue
            if norm_filter is not None and item_class != norm_filter:
                continue
            ticker = str(item.ticker).upper()
            asset_class: AssetClass = "futures" if item_class == "futures" else "stock"
            board = str(getattr(item, "board", "RFUD" if asset_class == "futures" else "TQBR"))
            name = str(getattr(item, "short_name", None) or item.name)
            turnover_rub: Decimal | None = getattr(item, "turnover_rub", None)

            if available_m1 is not None and ticker not in available_m1:
                candles = []
            else:
                candles = market_store.get_candles(ticker, Timeframe.M5, limit=1500)
            quote = quotes_map.get(ticker)
            if quote is not None and quote.last_price is not None:
                last_price: Decimal | None = quote.last_price
            elif getattr(item, "last_price", None) is not None:
                last_price = item.last_price
            elif candles:
                last_price = candles[-1].close
            else:
                last_price = None

            if quote is not None and quote.change_pct is not None:
                change_pct: Decimal | None = quote.change_pct
            elif getattr(item, "change_pct", None) is not None:
                change_pct = item.change_pct
            else:
                change_pct = _compute_session_change_pct(candles, last_price)

            if candles:
                overlays = build_intraday_overlays(ticker, Timeframe.M5, candles)
                vwap = overlays.vwap
                vwap_deviation_pct: Decimal | None = None
                if last_price is not None and vwap is not None and vwap > ZERO:
                    vwap_deviation_pct = q2((last_price - vwap) / vwap * HUNDRED)
                orb_signal = _evaluate_orb_signal(last_price, overlays.orh, overlays.orl)
                position_state = _evaluate_position_state(
                    last_price, vwap, overlays.orh, overlays.orl
                )
                in_play_score = _compute_in_play_score(
                    overlays.rvol,
                    vwap_deviation_pct,
                    change_pct,
                    orb_signal,
                )
                rows.append(
                    IntradayScannerRow(
                        ticker=ticker,
                        name=name,
                        asset_class=asset_class,
                        board=board,
                        last_price=last_price,
                        change_pct=change_pct,
                        vwap=vwap,
                        vwap_deviation_pct=vwap_deviation_pct,
                        orh=overlays.orh,
                        orl=overlays.orl,
                        rvol=overlays.rvol,
                        atr_intraday=overlays.atr_intraday,
                        position_state=position_state,
                        in_play_score=in_play_score,
                        orb_signal=orb_signal,
                        turnover_rub=turnover_rub,
                    )
                )
            else:
                in_play_score = _compute_wide_in_play_score(change_pct, turnover_rub)
                rows.append(
                    IntradayScannerRow(
                        ticker=ticker,
                        name=name,
                        asset_class=asset_class,
                        board=board,
                        last_price=last_price,
                        change_pct=change_pct,
                        vwap=None,
                        vwap_deviation_pct=None,
                        orh=None,
                        orl=None,
                        rvol=None,
                        atr_intraday=None,
                        position_state="neutral",
                        in_play_score=in_play_score,
                        orb_signal="UNKNOWN",
                        turnover_rub=turnover_rub,
                    )
                )
    else:
        universe = (*MOEX_TOP20_TICKERS, *FORTS_PERPETUAL_TICKERS)
        for ticker in universe:
            meta: TickerMeta = DEFAULT_TICKER_META[ticker]
            if norm_filter is not None and meta.asset_class != norm_filter:
                continue

            candles = market_store.get_candles(ticker, Timeframe.M5, limit=1500)
            overlays = build_intraday_overlays(ticker, Timeframe.M5, candles)
            quote = quotes_map.get(ticker)

            if quote is not None and quote.last_price is not None:
                last_price = quote.last_price
            elif candles:
                last_price = candles[-1].close
            else:
                last_price = None

            if quote is not None and quote.change_pct is not None:
                change_pct = quote.change_pct
            else:
                change_pct = _compute_session_change_pct(candles, last_price)

            vwap = overlays.vwap
            vwap_deviation_pct = None
            if last_price is not None and vwap is not None and vwap > ZERO:
                vwap_deviation_pct = q2((last_price - vwap) / vwap * HUNDRED)

            orb_signal = _evaluate_orb_signal(last_price, overlays.orh, overlays.orl)
            position_state = _evaluate_position_state(last_price, vwap, overlays.orh, overlays.orl)
            in_play_score = _compute_in_play_score(
                overlays.rvol,
                vwap_deviation_pct,
                change_pct,
                orb_signal,
            )

            rows.append(
                IntradayScannerRow(
                    ticker=ticker,
                    name=meta.name,
                    asset_class=meta.asset_class,
                    board=meta.board,
                    last_price=last_price,
                    change_pct=change_pct,
                    vwap=vwap,
                    vwap_deviation_pct=vwap_deviation_pct,
                    orh=overlays.orh,
                    orl=overlays.orl,
                    rvol=overlays.rvol,
                    atr_intraday=overlays.atr_intraday,
                    position_state=position_state,
                    in_play_score=in_play_score,
                    orb_signal=orb_signal,
                    turnover_rub=None,
                )
            )

    rows.sort(
        key=lambda r: (
            -r.in_play_score,
            -(abs(r.rvol) if r.rvol is not None else ZERO),
            -(abs(r.change_pct) if r.change_pct is not None else ZERO),
            -(r.turnover_rub if r.turnover_rub is not None else ZERO),
            r.ticker,
        )
    )
    return rows[: max(1, max_rows)] if wide_instruments else rows
