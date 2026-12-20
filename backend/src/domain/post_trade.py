"""Pure Decimal post-trade analytics: MAE/MFE, realized R, stop discipline, coaching facts."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from src.domain.instruments import get_instrument_spec
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, Timeframe, q2, q4
from src.domain.trade_xray import ClosedTrade, is_tilt_reentry_trade

MSK = timezone(timedelta(hours=3))
NO_STOP_LOSS_VIOLATION_PCT = Decimal("2.00")
STOP_SLIPPAGE_TOLERANCE_PCT = Decimal("10")
EARLY_EXIT_CAPTURE_PCT = Decimal("40")
OVERTRADING_TRADES_PER_DAY = 8
MIN_TRADES_FOR_HOUR_LEAK = 3

TF_DURATION: dict[Timeframe, timedelta] = {
    Timeframe.M1: timedelta(minutes=1),
    Timeframe.M5: timedelta(minutes=5),
    Timeframe.M15: timedelta(minutes=15),
    Timeframe.H1: timedelta(hours=1),
    Timeframe.H4: timedelta(hours=4),
    Timeframe.D1: timedelta(days=1),
}

StopStatus = Literal["OK", "VIOLATED", "NO_STOP"]


class PostTradeMetrics(DecimalModel):
    """Unified per-trade post-trade metrics (Journal + X-Ray), strictly Decimal."""

    ticker: str
    side: Literal["LONG", "SHORT"]
    entry_ts: datetime
    exit_ts: datetime
    entry_price: Decimal
    exit_price: Decimal
    lots: int
    gross_pnl_rub: Decimal
    commission_rub: Decimal
    net_pnl_rub: Decimal
    order_diff_id: str | None = None
    journal_tags: list[str] = Field(default_factory=list)
    discipline_score: int | None = None
    planned_sl: Decimal | None = None
    planned_tp: Decimal | None = None
    planned_risk_rub: Decimal | None = None
    mae: Decimal | None = None
    mfe: Decimal | None = None
    mae_rub: Decimal | None = None
    mfe_rub: Decimal | None = None
    mae_r: Decimal | None = None
    mfe_r: Decimal | None = None
    realized_r: Decimal | None = None
    fees_to_gross_pct: Decimal | None = None
    mfe_capture_pct: Decimal | None = None
    early_exit_high_mfe: bool = False
    stop_status: StopStatus = "NO_STOP"
    stop_violated: bool = False
    stop_reason: str | None = None
    bars_used: int = 0
    candle_timeframe: str | None = None


def select_window_candles(
    candles: list[Candle],
    entry_ts: datetime,
    exit_ts: datetime,
    timeframe: Timeframe,
) -> list[Candle]:
    """Candles whose bar interval overlaps ``[entry_ts, exit_ts]``."""
    dur = TF_DURATION.get(timeframe, timedelta(hours=1))
    entry = entry_ts if entry_ts.tzinfo else entry_ts.replace(tzinfo=UTC)
    exit_ = exit_ts if exit_ts.tzinfo else exit_ts.replace(tzinfo=UTC)
    out: list[Candle] = []
    for c in candles:
        start = c.ts if c.ts.tzinfo else c.ts.replace(tzinfo=UTC)
        if start + dur > entry and start <= exit_:
            out.append(c)
    return out


def compute_excursions(
    side: Literal["LONG", "SHORT"],
    entry_price: Decimal,
    exit_price: Decimal,
    candles: list[Candle],
) -> tuple[Decimal, Decimal] | None:
    """Return ``(mae, mfe)`` in price units, both >= 0. ``None`` if no candles."""
    if not candles:
        return None
    low = min(min(c.low for c in candles), entry_price, exit_price)
    high = max(max(c.high for c in candles), entry_price, exit_price)
    if side == "LONG":
        return max(ZERO, entry_price - low), max(ZERO, high - entry_price)
    return max(ZERO, high - entry_price), max(ZERO, entry_price - low)


def compute_post_trade_metrics(
    trade: ClosedTrade,
    candles: list[Candle],
    *,
    candle_timeframe: Timeframe | None = None,
    planned_sl: Decimal | None = None,
    planned_tp: Decimal | None = None,
    order_diff_id: str | None = None,
) -> PostTradeMetrics:
    """Compute MAE/MFE, realized R, fees ratio, and stop discipline in exact Decimal."""
    spec = get_instrument_spec(trade.ticker)
    qty = Decimal(trade.lots) * Decimal(spec.lot_size)
    pv = spec.point_value
    unit_rub = qty * pv

    mae = mfe = None
    mae_rub = mfe_rub = None
    exc = compute_excursions(trade.side, trade.entry_price, trade.exit_price, candles)
    if exc is not None:
        mae, mfe = exc
        mae_rub, mfe_rub = q2(mae * unit_rub), q2(mfe * unit_rub)

    planned_risk_rub: Decimal | None = None
    stop_distance: Decimal | None = None
    valid_sl = planned_sl is not None and planned_sl > ZERO
    if valid_sl and planned_sl is not None:
        stop_distance = abs(trade.entry_price - planned_sl)
        if stop_distance > ZERO:
            planned_risk_rub = q2(stop_distance * unit_rub)

    realized_r = (
        q2(trade.net_pnl_rub / planned_risk_rub)
        if planned_risk_rub is not None and planned_risk_rub > ZERO
        else None
    )
    mae_r = (
        q2(mae_rub / planned_risk_rub)
        if mae_rub is not None and planned_risk_rub is not None and planned_risk_rub > ZERO
        else None
    )
    mfe_r = (
        q2(mfe_rub / planned_risk_rub)
        if mfe_rub is not None and planned_risk_rub is not None and planned_risk_rub > ZERO
        else None
    )
    gross_abs = abs(trade.gross_pnl_rub)
    fees_pct = q2(trade.commission_rub / gross_abs * HUNDRED) if gross_abs > ZERO else None
    capture_pct = (
        q2(trade.gross_pnl_rub / mfe_rub * HUNDRED)
        if mfe_rub is not None and mfe_rub > ZERO
        else None
    )
    early_exit = bool(
        capture_pct is not None
        and mfe_rub is not None
        and trade.gross_pnl_rub > ZERO
        and capture_pct < EARLY_EXIT_CAPTURE_PCT
        and mfe_rub >= trade.commission_rub * Decimal(2)
        and (mfe_r is None or mfe_r >= Decimal(1))
    )

    stop_status: StopStatus = "NO_STOP"
    violated = False
    reason: str | None = None
    if stop_distance is not None and stop_distance > ZERO:
        tol = max(
            spec.price_step * Decimal(2),
            stop_distance * STOP_SLIPPAGE_TOLERANCE_PCT / HUNDRED,
        )
        realized_loss_px = (
            trade.entry_price - trade.exit_price
            if trade.side == "LONG"
            else trade.exit_price - trade.entry_price
        )
        if realized_loss_px > stop_distance + tol:
            violated = True
            reason = "Убыток превысил плановый стоп сверх допустимого проскальзывания."
        elif mae is not None and mae > stop_distance + tol and realized_loss_px < stop_distance:
            violated = True
            reason = "Цена прошла плановый стоп, но сделка не была закрыта по нему."
        stop_status = "VIOLATED" if violated else "OK"
    else:
        notional = trade.entry_price * unit_rub
        if notional > ZERO and trade.net_pnl_rub < ZERO:
            loss_pct = q2(abs(trade.net_pnl_rub) / notional * HUNDRED)
            if loss_pct >= NO_STOP_LOSS_VIOLATION_PCT:
                violated = True
                reason = f"Сделка без планового стопа закрыта с убытком {loss_pct}% номинала."
    return PostTradeMetrics(
        ticker=trade.ticker,
        side=trade.side,
        entry_ts=trade.entry_ts,
        exit_ts=trade.exit_ts,
        entry_price=trade.entry_price,
        exit_price=trade.exit_price,
        lots=trade.lots,
        gross_pnl_rub=trade.gross_pnl_rub,
        commission_rub=trade.commission_rub,
        net_pnl_rub=trade.net_pnl_rub,
        order_diff_id=order_diff_id,
        planned_sl=planned_sl if valid_sl else None,
        planned_tp=planned_tp,
        planned_risk_rub=planned_risk_rub,
        mae=mae,
        mfe=mfe,
        mae_rub=mae_rub,
        mfe_rub=mfe_rub,
        mae_r=mae_r,
        mfe_r=mfe_r,
        realized_r=realized_r,
        fees_to_gross_pct=fees_pct,
        mfe_capture_pct=capture_pct,
        early_exit_high_mfe=early_exit,
        stop_status=("VIOLATED" if violated else stop_status),
        stop_violated=violated,
        stop_reason=reason,
        bars_used=len(candles),
        candle_timeframe=candle_timeframe.value if candle_timeframe else None,
    )


def _avg(values: list[Decimal]) -> Decimal | None:
    return q2(sum(values, ZERO) / Decimal(len(values))) if values else None


def _s(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def aggregate_post_trade_facts(
    metrics: list[PostTradeMetrics],
    trades: list[ClosedTrade] | None = None,
) -> dict[str, Any]:
    """Exact deterministic facts + findings used as the sole input for coaching text."""
    n = len(metrics)
    if n == 0:
        return {"trades_count": 0, "findings": [], "numbers": []}
    wins = [m for m in metrics if m.net_pnl_rub > ZERO]
    total_net = sum((m.net_pnl_rub for m in metrics), ZERO)
    total_fees = sum((m.commission_rub for m in metrics), ZERO)
    total_gross_abs = sum((abs(m.gross_pnl_rub) for m in metrics), ZERO)
    costs_pct = q2(total_fees / total_gross_abs * HUNDRED) if total_gross_abs > ZERO else None
    avg_mae_r = _avg([m.mae_r for m in metrics if m.mae_r is not None])
    avg_mfe_r = _avg([m.mfe_r for m in metrics if m.mfe_r is not None])
    avg_r = _avg([m.realized_r for m in metrics if m.realized_r is not None])
    violated = [m for m in metrics if m.stop_violated]
    no_stop = [m for m in metrics if m.stop_status == "NO_STOP"]
    early = [m for m in metrics if m.early_exit_high_mfe]
    violated_rate = q2(Decimal(len(violated)) / Decimal(n) * HUNDRED)

    by_hour: dict[int, list[Decimal]] = defaultdict(list)
    by_day: dict[str, int] = defaultdict(int)
    for m in metrics:
        by_hour[m.entry_ts.astimezone(MSK).hour].append(m.net_pnl_rub)
        by_day[m.entry_ts.astimezone(MSK).date().isoformat()] += 1
    hour_leaks = sorted(
        (
            (h, sum(v, ZERO), len(v))
            for h, v in by_hour.items()
            if len(v) >= MIN_TRADES_FOR_HOUR_LEAK and sum(v, ZERO) < ZERO
        ),
        key=lambda x: x[1],
    )
    overtrade_days = {d: c for d, c in by_day.items() if c > OVERTRADING_TRADES_PER_DAY}
    tilt = sum(1 for t in (trades or []) if is_tilt_reentry_trade(t))

    findings: list[dict[str, Any]] = []
    if violated:
        findings.append(
            {
                "code": "STOP_VIOLATIONS",
                "severity": "high",
                "fact": (f"Нарушений стопа: {len(violated)} из {n} сделок ({violated_rate}%)."),
            }
        )
    if no_stop:
        findings.append(
            {
                "code": "NO_PLANNED_STOP",
                "severity": "medium",
                "fact": f"Сделок без планового стопа: {len(no_stop)} из {n}.",
            }
        )
    if early:
        findings.append(
            {
                "code": "EARLY_EXIT_HIGH_MFE",
                "severity": "medium",
                "fact": (
                    f"Ранних выходов при высоком MFE: {len(early)} "
                    f"(захвачено <{EARLY_EXIT_CAPTURE_PCT}% потенциала)."
                ),
            }
        )
    for h, pnl, cnt in hour_leaks[:2]:
        findings.append(
            {
                "code": "TIME_OF_DAY_LEAK",
                "severity": "medium",
                "fact": f"Утечка в {h:02d}:00 МСК: {cnt} сделок, нетто {q2(pnl)} ₽.",
            }
        )
    if overtrade_days:
        day, cnt = max(overtrade_days.items(), key=lambda x: x[1])
        findings.append(
            {
                "code": "OVERTRADING",
                "severity": "medium",
                "fact": (
                    f"Переторговка: {cnt} входов за день {day} "
                    f"(порог {OVERTRADING_TRADES_PER_DAY})."
                ),
            }
        )
    if tilt:
        findings.append(
            {
                "code": "TILT_REENTRY",
                "severity": "high",
                "fact": f"Входов сразу после убытка (тильт): {tilt}.",
            }
        )
    if costs_pct is not None and costs_pct >= Decimal(30):
        findings.append(
            {
                "code": "COST_SHARE",
                "severity": "medium",
                "fact": f"Издержки съедают {costs_pct}% от валового результата.",
            }
        )
    if avg_mfe_r is not None and avg_r is not None and avg_mfe_r - avg_r >= Decimal(1):
        findings.append(
            {
                "code": "GIVEBACK",
                "severity": "medium",
                "fact": (
                    f"Средний MFE {avg_mfe_r}R против реализованных {avg_r}R — отдаёте прибыль."
                ),
            }
        )

    facts: dict[str, Any] = {
        "trades_count": n,
        "win_rate_pct": _s(q2(Decimal(len(wins)) / Decimal(n) * HUNDRED)),
        "net_pnl_rub": _s(q2(total_net)),
        "fees_rub": _s(q2(total_fees)),
        "costs_to_gross_pct": _s(costs_pct),
        "avg_mae_r": _s(avg_mae_r),
        "avg_mfe_r": _s(avg_mfe_r),
        "avg_realized_r": _s(avg_r),
        "stop_violated_count": len(violated),
        "stop_violated_rate_pct": _s(violated_rate),
        "no_stop_count": len(no_stop),
        "early_exit_count": len(early),
        "tilt_reentry_count": tilt,
        "hour_leaks": [
            {"hour_msk": h, "net_pnl_rub": _s(q2(p)), "trades": c} for h, p, c in hour_leaks[:3]
        ],
        "overtrading_days": overtrade_days,
        "findings": findings,
    }
    return facts


def render_deterministic_coach(facts: dict[str, Any]) -> str:
    """Educational Markdown coach report built only from deterministic facts."""
    if int(facts.get("trades_count", 0)) == 0:
        return "### AI Post-Trade разбор\n\nНет закрытых сделок для анализа."
    lines = [
        "### AI Post-Trade разбор (детерминированный)",
        "",
        f"- Сделок: **{facts['trades_count']}**, винрейт {facts['win_rate_pct']}%, "
        f"нетто {facts['net_pnl_rub']} ₽.",
    ]
    if facts.get("avg_mae_r") is not None:
        lines.append(
            f"- Средний MAE {facts['avg_mae_r']}R, MFE {facts.get('avg_mfe_r')}R, "
            f"реализовано {facts.get('avg_realized_r')}R."
        )
    findings = facts.get("findings") or []
    if findings:
        lines += ["", "**Системные ошибки:**"]
        lines += [f"- [{f['severity']}] {f['fact']}" for f in findings]
    else:
        lines += ["", "Системных ошибок по заданным критериям не обнаружено."]
    lines += ["", "_Разбор носит исключительно образовательный характер, не является ИИР._"]
    return "\n".join(lines)


__all__ = [
    "PostTradeMetrics",
    "aggregate_post_trade_facts",
    "compute_excursions",
    "compute_post_trade_metrics",
    "q4",
    "render_deterministic_coach",
    "select_window_candles",
]
