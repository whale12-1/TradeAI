"""Unified Post-Trade pipeline: Journal + Account X-Ray + MAE/MFE/R + AI coach."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.ai.llm_client import chat_once
from src.db.journal_models import JournalEntry
from src.db.sqlite import OrderDiffRecord
from src.domain.models import Candle, Timeframe
from src.domain.post_trade import (
    PostTradeMetrics,
    aggregate_post_trade_facts,
    compute_post_trade_metrics,
    render_deterministic_coach,
    select_window_candles,
)
from src.domain.trade_xray import ClosedTrade

logger = logging.getLogger(__name__)

_PLAN_MATCH_WINDOW = timedelta(minutes=15)
_CANDLE_TIMEFRAMES: tuple[Timeframe, ...] = (
    Timeframe.M1,
    Timeframe.M5,
    Timeframe.H1,
    Timeframe.D1,
)
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")

_COACH_SYSTEM_PROMPT_RU = (
    "Ты — AI-коуч по дисциплине трейдера (TradeCursor). Тебе переданы ТОЧНЫЕ детерминированные "
    "метрики в JSON. Строгие правила: 1) используй ТОЛЬКО числа из JSON, ничего не выдумывай и "
    "не пересчитывай; 2) никаких инвестиционных рекомендаций по бумагам; 3) структурируй ответ "
    "в Markdown по системным ошибкам и дай 2-3 процессных правила; 4) кратко, по-русски."
)


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _numbers_in(text: str) -> set[str]:
    return {m.replace(",", ".") for m in _NUM_RE.findall(text)}


def llm_output_is_grounded(llm_text: str, facts: dict[str, Any]) -> bool:
    """Accept LLM text only if every number it cites exists in the deterministic facts."""
    allowed = _numbers_in(json.dumps(facts, ensure_ascii=False, default=str))
    allowed |= _numbers_in(render_deterministic_coach(facts))
    allowed |= {"1", "2", "3"}  # list numbering / small enumerations
    return all(num in allowed for num in _numbers_in(llm_text))


class PostTradeService:
    """Builds per-trade MAE/MFE/R metrics and a grounded batch coach report."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        market_store: Any,
        xray_service: Any,
        model_hub: Any | None = None,
        llm_timeout_sec: float = 8.0,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._xray = xray_service
        self._model_hub = model_hub
        self._llm_timeout_sec = llm_timeout_sec

    def _match_plan(
        self,
        session: Session,
        trade: ClosedTrade,
    ) -> tuple[str | None, Decimal | None, Decimal | None]:
        """Link a closed trade to its executed OrderDiff plan (SL/TP) when available."""
        feats = trade.features if isinstance(trade.features, dict) else {}
        raw_sl = feats.get("planned_sl")
        raw_tp = feats.get("planned_tp")
        if raw_sl is not None:
            try:
                return (
                    str(feats.get("order_diff_id") or "") or None,
                    Decimal(str(raw_sl)),
                    Decimal(str(raw_tp)) if raw_tp is not None else None,
                )
            except Exception:  # noqa: BLE001
                pass
        entry = _to_utc(trade.entry_ts)
        want_side = "buy" if trade.side == "LONG" else "sell"
        rows = (
            session.execute(
                select(OrderDiffRecord).where(
                    OrderDiffRecord.ticker == trade.ticker.upper(),
                    OrderDiffRecord.side == want_side,
                    OrderDiffRecord.status == "APPROVED_EXECUTED",
                    OrderDiffRecord.executed_at.is_not(None),
                )
            )
            .scalars()
            .all()
        )
        best: OrderDiffRecord | None = None
        best_delta: timedelta | None = None
        for row in rows:
            if row.executed_at is None:
                continue
            delta = abs(_to_utc(row.executed_at) - entry)
            if delta <= _PLAN_MATCH_WINDOW and (best_delta is None or delta < best_delta):
                best, best_delta = row, delta
        if best is None:
            return None, None, None
        return best.id, best.stop_loss, best.take_profit

    def _window_candles(self, trade: ClosedTrade) -> tuple[list[Candle], Timeframe | None]:
        entry, exit_ = _to_utc(trade.entry_ts), _to_utc(trade.exit_ts)
        for tf in _CANDLE_TIMEFRAMES:
            try:
                bars = self._market_store.get_candles(
                    trade.ticker.upper(),
                    tf,
                    limit=5000,
                    start=entry - timedelta(days=1),
                    end=exit_ + timedelta(days=1),
                )
            except Exception:  # noqa: BLE001
                bars = []
            window = select_window_candles(bars, entry, exit_, tf)
            if window:
                return window, tf
        return [], None

    def compute_for_trades(self, trades: list[ClosedTrade]) -> list[PostTradeMetrics]:
        """Compute unified metrics for closed trades (sorted newest last)."""
        out: list[PostTradeMetrics] = []
        with self._session_factory() as session:
            for trade in trades:
                diff_id, sl, tp = self._match_plan(session, trade)
                window, tf = self._window_candles(trade)
                metrics = compute_post_trade_metrics(
                    trade,
                    window,
                    candle_timeframe=tf,
                    planned_sl=sl,
                    planned_tp=tp,
                    order_diff_id=diff_id,
                )
                if diff_id:
                    entry = session.execute(
                        select(JournalEntry).where(JournalEntry.order_diff_id == diff_id)
                    ).scalar_one_or_none()
                    if entry is not None:
                        try:
                            tags = json.loads(entry.tags_json or "[]")
                        except ValueError:
                            tags = []
                        metrics.journal_tags = [str(t) for t in tags if str(t).strip()]
                        metrics.discipline_score = entry.discipline_score
                out.append(metrics)
        return out

    def _select_trades(self, limit: int, days: int | None) -> list[ClosedTrade]:
        trades = list(self._xray._load_all_trades())
        trades.sort(key=lambda t: _to_utc(t.exit_ts))
        if days is not None and days > 0:
            cutoff = datetime.now(tz=UTC) - timedelta(days=days)
            trades = [t for t in trades if _to_utc(t.exit_ts) >= cutoff]
        return trades[-max(1, min(limit, 500)) :]

    def list_metrics(self, *, limit: int = 100, days: int | None = None) -> list[PostTradeMetrics]:
        return self.compute_for_trades(self._select_trades(limit, days))

    def summary(self, *, limit: int = 100, days: int | None = None) -> dict[str, Any]:
        trades = self._select_trades(limit, days)
        metrics = self.compute_for_trades(trades)
        return aggregate_post_trade_facts(metrics, trades)

    async def coach(self, *, limit: int = 50, days: int | None = None) -> dict[str, Any]:
        """Batch AI coach: deterministic facts first, grounded LLM text with safe fallback."""
        trades = self._select_trades(limit, days)
        metrics = self.compute_for_trades(trades)
        facts = aggregate_post_trade_facts(metrics, trades)
        deterministic = render_deterministic_coach(facts)
        provider = "deterministic"
        markdown = deterministic
        if facts.get("trades_count", 0) > 0 and self._model_hub is not None:
            llm = await chat_once(
                self._model_hub,
                _COACH_SYSTEM_PROMPT_RU,
                json.dumps(facts, ensure_ascii=False, default=str),
                timeout=self._llm_timeout_sec,
            )
            if llm is not None and llm_output_is_grounded(llm[0], facts):
                markdown, provider = llm[0], llm[1]
            elif llm is not None:
                logger.info("Post-trade coach LLM output rejected (ungrounded numbers).")
        return {
            "provider": provider,
            "facts": facts,
            "coach_markdown": markdown,
            "trades": [m.model_dump(mode="json") for m in metrics],
        }
