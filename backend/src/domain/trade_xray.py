"""Pure Decimal FIFO trade matching, session analytics, leak detection, and What-If X-Ray."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field

from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4
from src.domain.universe import DEFAULT_TICKER_META

MSK_TZ = timezone(timedelta(hours=3))

SessionPhase = Literal[
    "MORNING",
    "MAIN_OPEN_90M",
    "MAIN_MID",
    "MAIN_CLOSE",
    "EVENING",
    "WEEKEND",
]

SESSION_PHASE_LABELS_RU: dict[str, str] = {
    "MORNING": "Утренняя сессия (06:50–09:59)",
    "MAIN_OPEN_90M": "Открытие основной (10:00–11:29)",
    "MAIN_MID": "Середина дня (11:30–17:59)",
    "MAIN_CLOSE": "Закрытие основной (18:00–18:59)",
    "EVENING": "Вечерняя сессия (19:00–23:59)",
    "WEEKEND": "Выходные",
}

HOLD_BUCKET_LABELS_RU: dict[str, str] = {
    "lt_5m": "До 5 мин",
    "5m_30m": "5–30 мин",
    "30m_4h": "30 мин – 4 ч",
    "4h_1d": "4 ч – 1 д",
    "gt_1d": "Более 1 дня",
}

HOLD_BUCKET_ORDER: tuple[str, ...] = ("lt_5m", "5m_30m", "30m_4h", "4h_1d", "gt_1d")

TILT_REENTRY_MINUTES = 15
MIN_LEAK_SAMPLE_SIZE = 8


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_ts(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return _to_utc(raw)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return _to_utc(dt)
    return datetime.now(tz=UTC)


def _to_decimal(raw: Any, default: Decimal = ZERO) -> Decimal:
    if raw is None or raw == "":
        return default
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, bool):
        return default
    try:
        return Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


def _fmt_dec(value: Decimal) -> str:
    return format(q2(value), "f")


def _fmt_dec_raw(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


class ClosedTrade(DecimalModel):
    """Exact Decimal round-trip trade matched via FIFO."""

    ticker: str
    asset_class: str = "stock"
    side: Literal["LONG", "SHORT"]
    entry_ts: datetime
    exit_ts: datetime
    entry_price: Decimal
    exit_price: Decimal
    lots: int
    gross_pnl_rub: Decimal
    commission_rub: Decimal
    net_pnl_rub: Decimal
    net_pnl_pct: Decimal
    hold_minutes: int
    source: Literal["tinvest", "paper", "demo"] = "demo"
    features: dict[str, Any] = Field(default_factory=dict)


@dataclass
class _OpenLot:
    side: Literal["LONG", "SHORT"]
    remaining_qty: int
    remaining_comm: Decimal
    price: Decimal
    ts: datetime
    lot_size: int
    asset_class: str


def classify_session_phase(ts_utc: datetime) -> SessionPhase:
    """Classify a UTC timestamp into a MOEX trading session phase in MSK (UTC+3)."""
    msk = _to_utc(ts_utc).astimezone(MSK_TZ)
    if msk.weekday() >= 5:
        return "WEEKEND"
    hm = msk.hour * 60 + msk.minute
    if 6 * 60 + 50 <= hm <= 9 * 60 + 59:
        return "MORNING"
    if 10 * 60 <= hm <= 11 * 60 + 29:
        return "MAIN_OPEN_90M"
    if 11 * 60 + 30 <= hm <= 17 * 60 + 59:
        return "MAIN_MID"
    if 18 * 60 <= hm <= 18 * 60 + 59:
        return "MAIN_CLOSE"
    return "EVENING"


def classify_hold_bucket(hold_minutes: int) -> str:
    """Bucket a trade's holding duration in minutes."""
    if hold_minutes < 5:
        return "lt_5m"
    if hold_minutes < 30:
        return "5m_30m"
    if hold_minutes < 240:
        return "30m_4h"
    if hold_minutes < 1440:
        return "4h_1d"
    return "gt_1d"


def is_tilt_reentry_trade(trade: ClosedTrade) -> bool:
    """Return True when the trade was entered < 15m after a losing trade."""
    raw_flag = trade.features.get("is_tilt_reentry")
    if isinstance(raw_flag, bool):
        return raw_flag
    mins = trade.features.get("minutes_since_prev_trade")
    streak = trade.features.get("prev_losses_streak")
    if mins is None or streak is None:
        return False
    try:
        return float(mins) < TILT_REENTRY_MINUTES and int(streak) >= 1
    except (TypeError, ValueError):
        return False


def _allocate_proportional(total: Decimal, part_qty: int, remaining_qty: int) -> Decimal:
    if remaining_qty <= 0 or part_qty <= 0 or total == ZERO:
        return ZERO
    if part_qty >= remaining_qty:
        return total
    return (total * Decimal(part_qty) / Decimal(remaining_qty)).quantize(
        Decimal("0.0001"),
        rounding=ROUND_HALF_UP,
    )


def fifo_match_executions(
    executions: list[dict[str, Any]],
    *,
    source: str,
) -> list[ClosedTrade]:
    """Match raw BUY/SELL executions into closed round-trips using strict Decimal FIFO."""
    norm_source: Literal["tinvest", "paper", "demo"] = (
        "tinvest" if source == "tinvest" else ("paper" if source == "paper" else "demo")
    )

    prepared: list[tuple[datetime, int, dict[str, Any]]] = []
    for idx, ex in enumerate(executions):
        ts = _parse_ts(ex.get("executed_at") or ex.get("ts") or ex.get("date"))
        prepared.append((ts, idx, ex))
    prepared.sort(key=lambda item: (item[0], item[1]))

    open_queues: dict[str, deque[_OpenLot]] = {}
    closed: list[ClosedTrade] = []

    for ts, _idx, ex in prepared:
        ticker = str(ex.get("ticker") or ex.get("symbol") or "").upper().strip()
        if not ticker:
            continue
        raw_side = str(ex.get("side") or "").upper().strip()
        if raw_side not in ("BUY", "SELL"):
            continue

        meta = DEFAULT_TICKER_META.get(ticker)
        raw_lot_size = ex.get("lot_size")
        try:
            lot_size = (
                int(raw_lot_size)
                if raw_lot_size is not None and int(raw_lot_size) > 0
                else (meta.lot_size if meta else 1)
            )
        except (TypeError, ValueError):
            lot_size = meta.lot_size if meta else 1

        raw_qty = ex.get("quantity")
        raw_lots = ex.get("lots")
        exec_qty = 0
        if raw_qty is not None:
            try:
                exec_qty = abs(int(raw_qty))
            except (TypeError, ValueError):
                exec_qty = 0
        elif raw_lots is not None:
            try:
                exec_qty = abs(int(raw_lots)) * lot_size
            except (TypeError, ValueError):
                exec_qty = 0
        if exec_qty <= 0:
            continue

        price = _to_decimal(ex.get("price"), ZERO)
        if price <= ZERO:
            continue

        exec_comm = abs(_to_decimal(ex.get("commission_rub") or ex.get("commission"), ZERO))
        asset_class = str(ex.get("asset_class") or (meta.asset_class if meta else "stock")).lower()
        target_open_side: Literal["LONG", "SHORT"] = "LONG" if raw_side == "BUY" else "SHORT"

        queue = open_queues.setdefault(ticker, deque())
        rem_qty = exec_qty
        rem_comm = exec_comm

        while rem_qty > 0 and queue and queue[0].side != target_open_side:
            head = queue[0]
            match_qty = min(rem_qty, head.remaining_qty)
            open_comm_alloc = _allocate_proportional(
                head.remaining_comm, match_qty, head.remaining_qty
            )
            close_comm_alloc = _allocate_proportional(rem_comm, match_qty, rem_qty)

            if head.side == "LONG":
                gross_pnl = (price - head.price) * Decimal(match_qty)
            else:
                gross_pnl = (head.price - price) * Decimal(match_qty)

            total_comm = q2(open_comm_alloc + close_comm_alloc)
            gross_q = q2(gross_pnl)
            net_pnl = q2(gross_q - total_comm)
            entry_notional = head.price * Decimal(match_qty)
            net_pnl_pct = q2(net_pnl / entry_notional * HUNDRED) if entry_notional > ZERO else ZERO
            eff_lot_size = head.lot_size if head.lot_size > 0 else lot_size
            lots_matched = (
                match_qty // eff_lot_size if match_qty >= eff_lot_size and eff_lot_size > 0 else 1
            )
            hold_minutes = max(0, int((ts - head.ts).total_seconds() // 60))

            closed.append(
                ClosedTrade(
                    ticker=ticker,
                    asset_class=head.asset_class or asset_class,
                    side=head.side,
                    entry_ts=head.ts,
                    exit_ts=ts,
                    entry_price=q4(head.price),
                    exit_price=q4(price),
                    lots=lots_matched,
                    gross_pnl_rub=gross_q,
                    commission_rub=total_comm,
                    net_pnl_rub=net_pnl,
                    net_pnl_pct=net_pnl_pct,
                    hold_minutes=hold_minutes,
                    source=norm_source,
                    features={
                        "quantity": match_qty,
                        "lot_size": eff_lot_size,
                        "session_phase": classify_session_phase(head.ts),
                        "hour_msk": _to_utc(head.ts).astimezone(MSK_TZ).hour,
                        "weekday": _to_utc(head.ts).astimezone(MSK_TZ).weekday(),
                    },
                )
            )

            head.remaining_qty -= match_qty
            head.remaining_comm -= open_comm_alloc
            rem_qty -= match_qty
            rem_comm -= close_comm_alloc

            if head.remaining_qty <= 0:
                queue.popleft()

        if rem_qty > 0:
            queue.append(
                _OpenLot(
                    side=target_open_side,
                    remaining_qty=rem_qty,
                    remaining_comm=rem_comm,
                    price=price,
                    ts=ts,
                    lot_size=lot_size,
                    asset_class=asset_class,
                )
            )

    closed.sort(key=lambda t: (t.exit_ts, t.entry_ts, t.ticker))
    return closed


def _build_segment_row(key: str, label_ru: str, group: list[ClosedTrade]) -> dict[str, Any]:
    count = len(group)
    wins = sum(1 for t in group if t.net_pnl_rub > ZERO)
    gross = sum((t.gross_pnl_rub for t in group), ZERO)
    comm = sum((t.commission_rub for t in group), ZERO)
    net = sum((t.net_pnl_rub for t in group), ZERO)
    win_rate = q2(Decimal(wins) / Decimal(count) * HUNDRED) if count > 0 else ZERO
    avg_pnl = q2(net / Decimal(count)) if count > 0 else ZERO
    return {
        "key": key,
        "label_ru": label_ru,
        "trades_count": count,
        "win_count": wins,
        "loss_count": count - wins,
        "win_rate_pct": _fmt_dec(win_rate),
        "gross_pnl_rub": _fmt_dec(gross),
        "commission_rub": _fmt_dec(comm),
        "net_pnl_rub": _fmt_dec(net),
        "avg_pnl_rub": _fmt_dec(avg_pnl),
    }


def _trade_session(trade: ClosedTrade) -> str:
    raw = trade.features.get("session_phase")
    if isinstance(raw, str) and raw in SESSION_PHASE_LABELS_RU:
        return raw
    return classify_session_phase(trade.entry_ts)


def _trade_hour_msk(trade: ClosedTrade) -> int:
    raw = trade.features.get("hour_msk")
    if isinstance(raw, int) and 0 <= raw <= 23:
        return raw
    return _to_utc(trade.entry_ts).astimezone(MSK_TZ).hour


def _matches_leak(trade: ClosedTrade, seg_type: str, seg_key: str) -> bool:
    if seg_type == "tilt_reentry":
        return is_tilt_reentry_trade(trade)
    if seg_type == "session":
        return _trade_session(trade) == seg_key
    if seg_type == "ticker":
        return trade.ticker.upper() == seg_key.upper()
    if seg_type == "hold_bucket":
        return classify_hold_bucket(trade.hold_minutes) == seg_key
    if seg_type == "hour":
        return str(_trade_hour_msk(trade)) == seg_key
    return False


def _detect_leaks(
    trades: list[ClosedTrade],
    *,
    min_count: int = MIN_LEAK_SAMPLE_SIZE,
) -> list[dict[str, Any]]:
    """Detect top-3 negative-expectancy behavioral/session/ticker leaks."""
    candidates: list[tuple[Decimal, dict[str, Any]]] = []

    def _maybe_add(
        seg_type: str,
        seg_key: str,
        title_ru: str,
        description_ru: str,
        group: list[ClosedTrade],
    ) -> None:
        if len(group) < min_count:
            return
        net = sum((t.net_pnl_rub for t in group), ZERO)
        if net >= ZERO:
            return
        wins = sum(1 for t in group if t.net_pnl_rub > ZERO)
        comm = sum((t.commission_rub for t in group), ZERO)
        wr = q2(Decimal(wins) / Decimal(len(group)) * HUNDRED)
        candidates.append(
            (
                net,
                {
                    "id": f"{seg_type}:{seg_key}",
                    "title_ru": title_ru,
                    "description_ru": description_ru,
                    "segment_type": seg_type,
                    "segment_key": seg_key,
                    "trades_count": len(group),
                    "win_rate_pct": _fmt_dec(wr),
                    "net_pnl_rub": _fmt_dec(net),
                    "commission_rub": _fmt_dec(comm),
                },
            )
        )

    tilt_group = [t for t in trades if is_tilt_reentry_trade(t)]
    _maybe_add(
        "tilt_reentry",
        "tilt_reentry",
        "Повторные входы после убытка (< 15 мин)",
        "Эмоциональные сделки-отыгрыши в первые 15 минут после закрытия убыточной позиции.",
        tilt_group,
    )

    by_session: dict[str, list[ClosedTrade]] = {}
    by_ticker: dict[str, list[ClosedTrade]] = {}
    by_hold: dict[str, list[ClosedTrade]] = {}
    by_hour: dict[int, list[ClosedTrade]] = {}

    for t in trades:
        by_session.setdefault(_trade_session(t), []).append(t)
        by_ticker.setdefault(t.ticker.upper(), []).append(t)
        by_hold.setdefault(classify_hold_bucket(t.hold_minutes), []).append(t)
        by_hour.setdefault(_trade_hour_msk(t), []).append(t)

    for sess, grp in by_session.items():
        sess_label = SESSION_PHASE_LABELS_RU.get(sess, sess)
        desc = (
            "Тонкая ликвидность, расширенные спреды и повышенный шум вечером съедают матожидание."
            if sess == "EVENING"
            else f"Устойчивый отрицательный результат в фазе «{sess_label}»."
        )
        _maybe_add("session", sess, f"Утечка в сессии: {sess_label}", desc, grp)

    for ticker, grp in by_ticker.items():
        _maybe_add(
            "ticker",
            ticker,
            f"Системный минус по {ticker}",
            f"Стабильно отрицательная серия сделок по инструменту {ticker}.",
            grp,
        )

    for bucket, grp in by_hold.items():
        b_label = HOLD_BUCKET_LABELS_RU.get(bucket, bucket)
        _maybe_add(
            "hold_bucket",
            bucket,
            f"Горизонт удержания: {b_label}",
            f"Сделки с длительностью «{b_label}» дают отрицательный суммарный итог.",
            grp,
        )

    for hour, grp in by_hour.items():
        _maybe_add(
            "hour",
            str(hour),
            f"Слабый час входа: {hour:02d}:00 МСК",
            f"Входы в {hour:02d}:00–{hour:02d}:59 МСК систематически закрываются в минус.",
            grp,
        )

    candidates.sort(key=lambda item: (item[0], -item[1]["trades_count"], item[1]["id"]))

    # Prefer distinct segment types first so top-3 stays actionable (avoid EVENING + 20h + 21h).
    selected: list[dict[str, Any]] = []
    used_types: set[str] = set()
    used_ids: set[str] = set()
    negative_sessions = {
        c[1]["segment_key"] for c in candidates if c[1]["segment_type"] == "session"
    }

    for _net, leak in candidates:
        seg_type = str(leak["segment_type"])
        if seg_type == "hour":
            h = int(leak["segment_key"])
            if h >= 19 and "EVENING" in negative_sessions:
                continue
        if seg_type not in used_types:
            selected.append(leak)
            used_types.add(seg_type)
            used_ids.add(str(leak["id"]))
        if len(selected) >= 3:
            return selected

    for _net, leak in candidates:
        lid = str(leak["id"])
        if lid in used_ids:
            continue
        if leak["segment_type"] == "hour":
            h = int(leak["segment_key"])
            if h >= 19 and "EVENING" in negative_sessions:
                continue
        selected.append(leak)
        used_ids.add(lid)
        if len(selected) >= 3:
            break

    return selected


def build_xray_report(trades: list[ClosedTrade]) -> dict[str, Any]:
    """Build complete Account X-Ray report with KPIs, breakdowns, top-3 leaks, and What-If."""
    ordered = sorted(trades, key=lambda t: (t.exit_ts, t.entry_ts, t.ticker))
    total = len(ordered)

    if total == 0:
        return {
            "total_trades": 0,
            "win_count": 0,
            "loss_count": 0,
            "win_rate_pct": "0.00",
            "profit_factor": "0.00",
            "gross_pnl_rub": "0.00",
            "total_commission_rub": "0.00",
            "actual_net_pnl_rub": "0.00",
            "avg_win_rub": "0.00",
            "avg_loss_rub": "0.00",
            "avg_hold_minutes": 0,
            "by_session": [],
            "by_hour": [],
            "by_ticker": [],
            "by_hold_bucket": [],
            "by_tilt_reentry": [],
            "leaks": [],
            "what_if": {
                "actual_net_pnl_rub": "0.00",
                "filtered_net_pnl_rub": "0.00",
                "saved_rub": "0.00",
                "excluded_trades_count": 0,
                "excluded_leak_ids": [],
                "equity_curve": [],
            },
        }

    wins = [t for t in ordered if t.net_pnl_rub > ZERO]
    losses = [t for t in ordered if t.net_pnl_rub <= ZERO]
    win_count = len(wins)
    loss_count = len(losses)

    gross_total = sum((t.gross_pnl_rub for t in ordered), ZERO)
    comm_total = sum((t.commission_rub for t in ordered), ZERO)
    net_total = sum((t.net_pnl_rub for t in ordered), ZERO)

    gross_wins = sum((t.net_pnl_rub for t in wins), ZERO)
    gross_losses = abs(sum((t.net_pnl_rub for t in losses), ZERO))
    if gross_losses > ZERO:
        profit_factor = q2(gross_wins / gross_losses)
    elif gross_wins > ZERO:
        profit_factor = Decimal("99.99")
    else:
        profit_factor = ZERO

    win_rate_pct = q2(Decimal(win_count) / Decimal(total) * HUNDRED)
    avg_win_rub = q2(gross_wins / Decimal(win_count)) if win_count > 0 else ZERO
    avg_loss_rub = (
        q2(sum((t.net_pnl_rub for t in losses), ZERO) / Decimal(loss_count))
        if loss_count > 0
        else ZERO
    )
    avg_hold_minutes = int(round(sum(t.hold_minutes for t in ordered) / total))

    # Breakdowns
    sess_groups: dict[str, list[ClosedTrade]] = {}
    hour_groups: dict[int, list[ClosedTrade]] = {}
    ticker_groups: dict[str, list[ClosedTrade]] = {}
    hold_groups: dict[str, list[ClosedTrade]] = {}
    tilt_trades: list[ClosedTrade] = []
    normal_trades: list[ClosedTrade] = []

    for t in ordered:
        sess_groups.setdefault(_trade_session(t), []).append(t)
        hour_groups.setdefault(_trade_hour_msk(t), []).append(t)
        ticker_groups.setdefault(t.ticker.upper(), []).append(t)
        hold_groups.setdefault(classify_hold_bucket(t.hold_minutes), []).append(t)
        if is_tilt_reentry_trade(t):
            tilt_trades.append(t)
        else:
            normal_trades.append(t)

    session_order = ("MORNING", "MAIN_OPEN_90M", "MAIN_MID", "MAIN_CLOSE", "EVENING", "WEEKEND")
    by_session = [
        _build_segment_row(k, SESSION_PHASE_LABELS_RU.get(k, k), sess_groups[k])
        for k in session_order
        if k in sess_groups
    ]
    by_hour = [
        _build_segment_row(f"{h:02d}", f"{h:02d}:00", hour_groups[h]) for h in sorted(hour_groups)
    ]
    by_ticker = sorted(
        (_build_segment_row(k, k, grp) for k, grp in ticker_groups.items()),
        key=lambda row: Decimal(row["net_pnl_rub"]),
    )
    by_hold_bucket = [
        _build_segment_row(k, HOLD_BUCKET_LABELS_RU[k], hold_groups[k])
        for k in HOLD_BUCKET_ORDER
        if k in hold_groups
    ]
    by_tilt_reentry = [
        _build_segment_row("tilt_reentry", "Повтор < 15 мин после убытка", tilt_trades),
        _build_segment_row("normal", "Обычные входы", normal_trades),
    ]

    leaks = _detect_leaks(ordered)
    top_two_leaks = leaks[:2]
    excluded_leak_ids = [str(lk["id"]) for lk in top_two_leaks]

    actual_eq = ZERO
    filtered_eq = ZERO
    excluded_count = 0
    equity_curve: list[dict[str, Any]] = []

    for idx, t in enumerate(ordered, start=1):
        is_excluded = any(
            _matches_leak(t, str(lk["segment_type"]), str(lk["segment_key"]))
            for lk in top_two_leaks
        )
        actual_eq = q2(actual_eq + t.net_pnl_rub)
        if is_excluded:
            excluded_count += 1
        else:
            filtered_eq = q2(filtered_eq + t.net_pnl_rub)

        equity_curve.append(
            {
                "idx": idx,
                "ts": _to_utc(t.exit_ts).isoformat(),
                "actual_equity_rub": _fmt_dec(actual_eq),
                "filtered_equity_rub": _fmt_dec(filtered_eq),
            }
        )

    saved_rub = q2(filtered_eq - actual_eq)

    return {
        "total_trades": total,
        "win_count": win_count,
        "loss_count": loss_count,
        "win_rate_pct": _fmt_dec(win_rate_pct),
        "profit_factor": _fmt_dec(profit_factor),
        "gross_pnl_rub": _fmt_dec(gross_total),
        "total_commission_rub": _fmt_dec(comm_total),
        "actual_net_pnl_rub": _fmt_dec(net_total),
        "avg_win_rub": _fmt_dec(avg_win_rub),
        "avg_loss_rub": _fmt_dec(avg_loss_rub),
        "avg_hold_minutes": avg_hold_minutes,
        "by_session": by_session,
        "by_hour": by_hour,
        "by_ticker": by_ticker,
        "by_hold_bucket": by_hold_bucket,
        "by_tilt_reentry": by_tilt_reentry,
        "leaks": leaks,
        "what_if": {
            "actual_net_pnl_rub": _fmt_dec(actual_eq),
            "filtered_net_pnl_rub": _fmt_dec(filtered_eq),
            "saved_rub": _fmt_dec(saved_rub),
            "excluded_trades_count": excluded_count,
            "excluded_leak_ids": excluded_leak_ids,
            "equity_curve": equity_curve,
        },
    }
