"""Unified Trade Journal (MANUAL + AUTOPILOT) with pure Decimal KPIs, notes, and CSV export."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.db.bot_store import BotDriftEventRecord, BotStateRecord
from src.db.journal_models import JournalEntry
from src.db.sqlite import OrderDiffRecord, PaperTrade, utc_now
from src.domain.models import HUNDRED, ZERO, DecimalModel, OrderSide, q2
from src.domain.universe import DEFAULT_TICKER_META

JournalSource = Literal["MANUAL", "AUTOPILOT"]

UNIFIED_JOURNAL_CSV_COLUMNS: tuple[str, ...] = (
    "ID",
    "Источник",
    "Дата/время (UTC)",
    "Тикер",
    "Направление",
    "Лоты",
    "Цена входа",
    "Цена выхода",
    "Комиссия ₽",
    "Проскальзывание bps",
    "Реализ. P&L ₽",
    "R-multiple",
    "Удержание (сек)",
    "Теги",
    "Заметка",
)


class UnifiedJournalTrade(DecimalModel):
    """Merged manual or autopilot trade enriched with R-multiple, tags, and trader note."""

    id: str
    trade_id: int | None = None
    source: JournalSource
    bot_id: str | None = None
    ticker: str
    ticker_name: str
    side: OrderSide
    lots: int
    entry_price: Decimal
    exit_price: Decimal | None = None
    commission_rub: Decimal
    slippage_bps: Decimal | None = None
    realized_pnl_rub: Decimal | None = None
    r_multiple: Decimal | None = None
    hold_duration_sec: int | None = None
    executed_at: datetime
    tags: list[str] = Field(default_factory=list)
    note: str = ""


class UnifiedJournalSummary(DecimalModel):
    """Aggregate KPI metrics over the filtered unified trade journal."""

    total_trades: int
    closed_trades: int
    winrate_pct: Decimal | None = None
    profit_factor: Decimal | None = None
    realized_pnl_rub: Decimal
    total_commission_rub: Decimal
    avg_r_multiple: Decimal | None = None


class UnifiedJournalResponse(DecimalModel):
    """Response payload for GET /api/v1/journal/trades."""

    items: list[UnifiedJournalTrade]
    summary: UnifiedJournalSummary


class UnifiedJournalNotePatchRequest(BaseModel):
    """Payload for PATCH /api/v1/journal/trades/{trade_id}/note."""

    tags: list[str] | None = None
    note: str | None = Field(default=None, max_length=8000)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(t).strip() for t in parsed if str(t).strip()]
    except ValueError:
        return []
    return []


def _normalize_tags(raw_tags: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_tags:
        cleaned = " ".join(str(raw).strip().split())[:40]
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if len(result) >= 20:
            break
    return result


def _is_autopilot_source(source: str | None) -> bool:
    s = (source or "").strip().lower()
    return s.startswith("bot_") or s.startswith("autopilot") or s.startswith("pa_")


def _compute_summary(items: list[UnifiedJournalTrade]) -> UnifiedJournalSummary:
    total_comm = sum((t.commission_rub for t in items), ZERO)
    closed_pnls = [t.realized_pnl_rub for t in items if t.realized_pnl_rub is not None]
    total_pnl = sum(closed_pnls, ZERO)
    wins = [p for p in closed_pnls if p > ZERO]
    losses = [p for p in closed_pnls if p < ZERO]

    winrate: Decimal | None = None
    if closed_pnls:
        winrate = q2(Decimal(len(wins)) / Decimal(len(closed_pnls)) * HUNDRED)

    profit_factor: Decimal | None = None
    gross_win = sum(wins, ZERO)
    gross_loss = abs(sum(losses, ZERO))
    if gross_loss > ZERO:
        profit_factor = q2(gross_win / gross_loss)
    elif gross_win > ZERO:
        profit_factor = Decimal("99.99")

    r_vals = [t.r_multiple for t in items if t.r_multiple is not None]
    avg_r: Decimal | None = None
    if r_vals:
        avg_r = q2(sum(r_vals, ZERO) / Decimal(len(r_vals)))

    return UnifiedJournalSummary(
        total_trades=len(items),
        closed_trades=len(closed_pnls),
        winrate_pct=winrate,
        profit_factor=profit_factor,
        realized_pnl_rub=q2(total_pnl),
        total_commission_rub=q2(total_comm),
        avg_r_multiple=avg_r,
    )


def _csv_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, Decimal):
        return format(val, "f")
    if isinstance(val, datetime):
        return _ensure_utc(val).isoformat()
    if isinstance(val, list):
        return ", ".join(str(x) for x in val)
    return str(val).replace("\r", " ").replace("\n", " ").replace(";", ",").strip()


class UnifiedJournalService:
    """Queries and annotates merged MANUAL + AUTOPILOT trades using SQLite."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def list_trades(
        self,
        *,
        source: str | None = None,
        ticker: str | None = None,
        tag: str | None = None,
        limit: int = 200,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> UnifiedJournalResponse:
        """Return filtered unified manual & autopilot trades plus Decimal KPI summary."""
        clamped = min(max(int(limit), 1), 1000)
        norm_source = source.strip().upper() if source and source.strip() else None
        norm_ticker = ticker.strip().upper() if ticker and ticker.strip() else None
        norm_tag = tag.strip().lower() if tag and tag.strip() else None

        items: list[UnifiedJournalTrade] = []
        with self._session_factory() as session:
            trades_stmt = select(PaperTrade)
            if since is not None:
                trades_stmt = trades_stmt.where(PaperTrade.executed_at >= _ensure_utc(since))
            if until is not None:
                trades_stmt = trades_stmt.where(PaperTrade.executed_at < _ensure_utc(until))
            trades = (
                session.execute(
                    trades_stmt.order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc()).limit(
                        clamped
                    )
                )
                .scalars()
                .all()
            )
            journal_rows = {
                je.trade_id: je for je in session.execute(select(JournalEntry)).scalars().all()
            }
            diffs = (
                session.execute(
                    select(OrderDiffRecord)
                    .order_by(OrderDiffRecord.created_at.desc())
                    .limit(clamped * 2)
                )
                .scalars()
                .all()
            )
            diffs_by_id = {d.id: d for d in diffs}
            diffs_by_ticker: dict[str, list[OrderDiffRecord]] = {}
            for d in diffs:
                diffs_by_ticker.setdefault(d.ticker.upper(), []).append(d)

            for tr in trades:
                je = journal_rows.get(tr.id)
                matched_diff = (
                    diffs_by_id.get(je.order_diff_id) if je and je.order_diff_id else None
                )
                if matched_diff is None:
                    tr_ts = _ensure_utc(tr.executed_at)
                    for cand in diffs_by_ticker.get(tr.ticker.upper(), []):
                        if cand.side.lower() != tr.side.lower():
                            continue
                        delta = abs((_ensure_utc(cand.created_at) - tr_ts).total_seconds())
                        if delta <= 120.0:
                            matched_diff = cand
                            break

                src: JournalSource = (
                    "AUTOPILOT"
                    if matched_diff and _is_autopilot_source(matched_diff.source)
                    else "MANUAL"
                )
                meta = DEFAULT_TICKER_META.get(tr.ticker.upper())
                lot_size = int(meta.lot_size) if meta else 1
                lots = max(1, int(tr.quantity) // max(1, lot_size))
                side_enum: OrderSide = OrderSide.BUY if tr.side.lower() == "buy" else OrderSide.SELL

                r_mult: Decimal | None = None
                if (
                    tr.realized_pnl_rub is not None
                    and matched_diff is not None
                    and matched_diff.risk_rub is not None
                    and matched_diff.risk_rub > ZERO
                ):
                    r_mult = q2(tr.realized_pnl_rub / matched_diff.risk_rub)

                slip_bps: Decimal | None = None
                if matched_diff is not None and matched_diff.entry_price > ZERO:
                    ref_px = matched_diff.limit_price or matched_diff.entry_price
                    if ref_px > ZERO:
                        raw_diff = (
                            (tr.price - ref_px)
                            if side_enum == OrderSide.BUY
                            else (ref_px - tr.price)
                        )
                        slip_bps = q2(raw_diff / ref_px * Decimal("10000"))

                items.append(
                    UnifiedJournalTrade(
                        id=f"paper-{tr.id}",
                        trade_id=tr.id,
                        source=src,
                        bot_id=(
                            matched_diff.source
                            if src == "AUTOPILOT" and matched_diff is not None
                            else None
                        ),
                        ticker=tr.ticker.upper(),
                        ticker_name=meta.name if meta else tr.ticker.upper(),
                        side=side_enum,
                        lots=lots,
                        entry_price=q2(tr.price),
                        exit_price=None,
                        commission_rub=q2(tr.commission_rub),
                        slippage_bps=slip_bps,
                        realized_pnl_rub=(
                            q2(tr.realized_pnl_rub) if tr.realized_pnl_rub is not None else None
                        ),
                        r_multiple=r_mult,
                        hold_duration_sec=None,
                        executed_at=_ensure_utc(tr.executed_at),
                        tags=_parse_tags(je.tags_json) if je else [],
                        note=(je.note if je else ""),
                    )
                )

            # Include bot drift fill/exit events if present without matching PaperTrade
            bot_names = {
                row.id: row.name_ru
                for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            drift_stmt = select(BotDriftEventRecord).where(
                BotDriftEventRecord.event_type.in_(
                    ("POSITION_CLOSED", "EXIT_EXECUTED", "TP_FILLED", "SL_FILLED")
                )
            )
            if since is not None:
                drift_stmt = drift_stmt.where(BotDriftEventRecord.created_at >= _ensure_utc(since))
            if until is not None:
                drift_stmt = drift_stmt.where(BotDriftEventRecord.created_at < _ensure_utc(until))
            drift_rows = (
                session.execute(
                    drift_stmt.order_by(BotDriftEventRecord.created_at.desc()).limit(clamped)
                )
                .scalars()
                .all()
            )
            for ev in drift_rows:
                try:
                    payload = json.loads(ev.metrics_json or "{}")
                except ValueError:
                    payload = {}
                sym = str(payload.get("ticker") or "").upper().strip()
                if not sym:
                    continue
                try:
                    entry_px = q2(Decimal(str(payload.get("entry_price") or "0")))
                except Exception:  # noqa: BLE001
                    entry_px = ZERO
                if entry_px <= ZERO:
                    continue
                exit_px: Decimal | None = None
                if payload.get("exit_price") is not None:
                    try:
                        exit_px = q2(Decimal(str(payload["exit_price"])))
                    except Exception:  # noqa: BLE001
                        exit_px = None
                pnl: Decimal | None = None
                if payload.get("pnl_rub") is not None:
                    try:
                        pnl = q2(Decimal(str(payload["pnl_rub"])))
                    except Exception:  # noqa: BLE001
                        pnl = None
                comm = ZERO
                if payload.get("commission_rub") is not None:
                    try:
                        comm = q2(Decimal(str(payload["commission_rub"])))
                    except Exception:  # noqa: BLE001
                        comm = ZERO
                slip: Decimal | None = None
                if payload.get("slippage_bps") is not None:
                    try:
                        slip = q2(Decimal(str(payload["slippage_bps"])))
                    except Exception:  # noqa: BLE001
                        slip = None
                r_mult = None
                if payload.get("r_multiple") is not None:
                    try:
                        r_mult = q2(Decimal(str(payload["r_multiple"])))
                    except Exception:  # noqa: BLE001
                        r_mult = None
                hold_sec: int | None = None
                if payload.get("hold_duration_sec") is not None:
                    try:
                        hold_sec = int(payload["hold_duration_sec"])
                    except Exception:  # noqa: BLE001
                        hold_sec = None
                direction = str(payload.get("direction") or "LONG").upper()
                items.append(
                    UnifiedJournalTrade(
                        id=f"bot-{ev.id}",
                        trade_id=None,
                        source="AUTOPILOT",
                        bot_id=ev.bot_id,
                        ticker=sym,
                        ticker_name=bot_names.get(ev.bot_id, sym),
                        side=(OrderSide.BUY if direction != "SHORT" else OrderSide.SELL),
                        lots=max(1, int(payload.get("lots") or 1)),
                        entry_price=entry_px,
                        exit_price=exit_px,
                        commission_rub=comm,
                        slippage_bps=slip,
                        realized_pnl_rub=pnl,
                        r_multiple=r_mult,
                        hold_duration_sec=hold_sec,
                        executed_at=_ensure_utc(ev.created_at),
                        tags=[ev.event_type],
                        note=ev.reason_ru,
                    )
                )

        # Apply filters
        filtered: list[UnifiedJournalTrade] = []
        for item in items:
            if norm_source in ("MANUAL", "AUTOPILOT") and item.source != norm_source:
                continue
            if norm_ticker and norm_ticker not in item.ticker.upper():
                continue
            if norm_tag and not any(norm_tag in t.lower() for t in item.tags):
                continue
            filtered.append(item)

        filtered.sort(key=lambda x: x.executed_at, reverse=True)
        filtered = filtered[:clamped]
        return UnifiedJournalResponse(items=filtered, summary=_compute_summary(filtered))

    def patch_trade_note(
        self,
        trade_id: int,
        req: UnifiedJournalNotePatchRequest,
    ) -> UnifiedJournalTrade:
        """Persist updated tags and/or note for a paper trade in ``journal_entries``."""
        now = utc_now()
        with self._session_factory() as session:
            tr = session.get(PaperTrade, trade_id)
            if tr is None:
                raise KeyError(f"Сделка #{trade_id} не найдена.")
            entry = session.execute(
                select(JournalEntry).where(JournalEntry.trade_id == trade_id)
            ).scalar_one_or_none()
            if entry is None:
                tags = _normalize_tags(req.tags or [])
                note = (req.note or "").strip()
                entry = JournalEntry(
                    trade_id=trade_id,
                    tags_json=json.dumps(tags, ensure_ascii=False),
                    note=note,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            else:
                if req.tags is not None:
                    entry.tags_json = json.dumps(_normalize_tags(req.tags), ensure_ascii=False)
                if req.note is not None:
                    entry.note = req.note.strip()
                entry.updated_at = now
            session.commit()

        res = self.list_trades(limit=1000)
        for item in res.items:
            if item.trade_id == trade_id:
                return item
        raise KeyError(f"Сделка #{trade_id} не найдена после обновления.")

    def export_csv(
        self,
        *,
        source: str | None = None,
        ticker: str | None = None,
        tag: str | None = None,
        limit: int = 1000,
    ) -> bytes:
        """Export filtered unified journal rows as UTF-8 BOM CSV with Russian headers."""
        data = self.list_trades(source=source, ticker=ticker, tag=tag, limit=limit)
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(list(UNIFIED_JOURNAL_CSV_COLUMNS))
        for item in data.items:
            writer.writerow(
                [
                    _csv_cell(item.id),
                    _csv_cell(item.source),
                    _csv_cell(item.executed_at),
                    _csv_cell(item.ticker),
                    _csv_cell("Покупка" if item.side == OrderSide.BUY else "Продажа"),
                    _csv_cell(item.lots),
                    _csv_cell(item.entry_price),
                    _csv_cell(item.exit_price),
                    _csv_cell(item.commission_rub),
                    _csv_cell(item.slippage_bps),
                    _csv_cell(item.realized_pnl_rub),
                    _csv_cell(item.r_multiple),
                    _csv_cell(item.hold_duration_sec),
                    _csv_cell(item.tags),
                    _csv_cell(item.note),
                ]
            )
        return ("\ufeff" + buf.getvalue()).encode("utf-8")
