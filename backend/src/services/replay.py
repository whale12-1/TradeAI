"""Isolated Bar Replay Simulator service with virtual clock and zero look-ahead."""

from __future__ import annotations

import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from src.brokers.base import BrokerError, OrderRequest, OrderResult
from src.brokers.paper import PaperBrokerAdapter, _quantize_price
from src.db.market_store import MarketStore
from src.db.sqlite import PaperPosition, PaperTrade, init_sqlite_db, make_session_factory
from src.domain.instruments import get_instrument_spec
from src.domain.models import (
    HUNDRED,
    ZERO,
    ActiveOrder,
    Candle,
    DecimalModel,
    OrderSide,
    OrderType,
    PortfolioSummary,
    Position,
    Timeframe,
    q2,
)
from src.domain.post_trade import (
    PostTradeMetrics,
    aggregate_post_trade_facts,
    compute_post_trade_metrics,
    render_deterministic_coach,
    select_window_candles,
)
from src.domain.risk_engine import (
    OrderDiffRequest,
    RiskCheckItem,
    RiskCheckSeverity,
    RiskLimits,
    TradeRecordView,
    evaluate_order_diff,
    parse_strict_decimal,
)
from src.domain.trade_xray import ClosedTrade
from src.domain.universe import DEFAULT_TICKER_META
from src.ml.regimes import MarketRegimeView, classify_ticker_regime

logger = logging.getLogger(__name__)

_MSK_TZ = timezone(timedelta(hours=3))
_BPS = Decimal("10000")
_MAX_ACTIVE_SESSIONS = 16


class ReplayNotFoundError(KeyError):
    """Raised when a replay session ID does not exist."""


class ReplayStateError(ValueError):
    """Raised when an operation is invalid for the current replay session state."""


class ReplayRiskBlockedError(ValueError):
    """Raised when RiskEngine blocks a virtual replay order."""

    def __init__(
        self,
        message: str,
        *,
        verdict: RiskCheckSeverity,
        checks: list[RiskCheckItem],
    ) -> None:
        super().__init__(message)
        self.verdict = verdict
        self.checks = checks


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_bound_date(raw: str | None, *, end_of_day: bool = False) -> datetime | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            parsed_d = date.fromisoformat(text)
            if end_of_day:
                return datetime(parsed_d.year, parsed_d.month, parsed_d.day, 23, 59, 59, tzinfo=UTC)
            return datetime(parsed_d.year, parsed_d.month, parsed_d.day, 0, 0, 0, tzinfo=UTC)
        parsed_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return _ensure_utc(parsed_dt)
    except ValueError as exc:
        raise ValueError(
            f"Некорректный формат даты '{raw}'. Ожидается YYYY-MM-DD или ISO-8601."
        ) from exc


def _apply_adverse_slippage(
    price: Decimal,
    closing_side: OrderSide,
    slippage_bps: Decimal,
    step: Decimal,
) -> Decimal:
    if slippage_bps <= ZERO:
        return _quantize_price(price, step)
    mult = (
        Decimal("1") + (slippage_bps / _BPS)
        if closing_side == OrderSide.BUY
        else Decimal("1") - (slippage_bps / _BPS)
    )
    slipped = _quantize_price(price * mult, step)
    if slipped <= ZERO:
        return max(step, Decimal("0.01"))
    return slipped


class ReplayCreateRequest(DecimalModel):
    """Parameters for starting a new isolated Bar Replay session."""

    ticker: str = Field(min_length=1, max_length=32)
    timeframe: Timeframe = Timeframe.H1
    start_date: str | None = None
    end_date: str | None = None
    initial_capital_rub: Decimal = Decimal("1000000.00")
    warmup_bars: int = Field(default=0, ge=0, le=500)
    slippage_bps: Decimal = Decimal("2")

    @field_validator("ticker", mode="before")
    @classmethod
    def _norm_ticker(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("ticker не может быть пустым.")
        return value.strip().upper().lstrip("@")

    @field_validator("initial_capital_rub", "slippage_bps", mode="before")
    @classmethod
    def _val_dec(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class ReplayOrderRequest(DecimalModel):
    """Virtual order submission request inside a Bar Replay session."""

    side: OrderSide
    order_type: OrderType = "MARKET"
    lots: int = Field(ge=1)
    limit_price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None

    @field_validator("side", mode="before")
    @classmethod
    def _norm_side(cls, value: Any) -> str:
        if isinstance(value, OrderSide):
            return value.value
        if isinstance(value, str):
            norm = value.strip().lower()
            if norm in ("buy", "sell"):
                return norm
        raise ValueError("side должен быть 'buy'/'BUY' или 'sell'/'SELL'.")

    @field_validator("order_type", mode="before")
    @classmethod
    def _norm_type(cls, value: Any) -> str:
        if value is None:
            return "MARKET"
        if isinstance(value, str):
            norm = value.strip().upper()
            if norm in ("MARKET", "LIMIT"):
                return norm
        raise ValueError("order_type должен быть 'MARKET' или 'LIMIT'.")

    @field_validator("limit_price", "stop_loss", "take_profit", mode="before")
    @classmethod
    def _val_dec(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class ReplayStepRequest(DecimalModel):
    """Advance replay cursor by N bars."""

    steps: int = Field(default=1, ge=1, le=500)


class ReplayConditionalOrder(DecimalModel):
    """Ephemeral SL/TP conditional order scoped strictly to one replay session."""

    id: str
    ticker: str
    side: OrderSide
    kind: Literal["STOP_LOSS", "TAKE_PROFIT"]
    trigger_price: Decimal
    lots: int
    status: Literal["ACTIVE", "FILLED", "CANCELLED"]
    oco_group_id: str | None = None
    created_at: datetime
    filled_at: datetime | None = None


class ReplayEquityPoint(DecimalModel):
    """Mark-to-market equity curve point for a replay session."""

    ts: datetime
    equity_rub: Decimal
    drawdown_pct: Decimal


class ReplaySessionState(DecimalModel):
    """Strictly causal replay state view: never contains bars past cursor_idx."""

    session_id: str
    ticker: str
    timeframe: Timeframe
    status: Literal["ACTIVE", "FINISHED"]
    cursor_idx: int
    total_bars: int
    remaining_bars: int
    finished: bool
    virtual_now_utc: datetime
    current_bar: Candle
    bars: list[Candle] = Field(default_factory=list)
    regime: MarketRegimeView | None = None
    portfolio: PortfolioSummary
    positions: list[Position] = Field(default_factory=list)
    active_orders: list[ActiveOrder] = Field(default_factory=list)
    conditional_orders: list[ReplayConditionalOrder] = Field(default_factory=list)
    trades: list[TradeRecordView] = Field(default_factory=list)
    equity_curve: list[ReplayEquityPoint] = Field(default_factory=list)
    last_events: list[str] = Field(default_factory=list)


class ReplayOrderResponse(DecimalModel):
    """Result of placing a virtual order in a replay session."""

    order: OrderResult
    risk_verdict: RiskCheckSeverity
    risk_checks: list[RiskCheckItem] = Field(default_factory=list)
    session: ReplaySessionState


class ReplayFinishReport(DecimalModel):
    """Final post-trade review returned when finishing a replay session."""

    session_id: str
    ticker: str
    timeframe: Timeframe
    bars_replayed: int
    initial_capital_rub: Decimal
    final_equity_rub: Decimal
    gross_pnl_rub: Decimal
    fees_rub: Decimal
    net_pnl_rub: Decimal
    max_dd_rub: Decimal
    max_dd_pct: Decimal
    trades_count: int
    wins_count: int
    win_rate_pct: Decimal | None = None
    avg_mae_r: Decimal | None = None
    avg_mfe_r: Decimal | None = None
    avg_realized_r: Decimal | None = None
    trades: list[PostTradeMetrics] = Field(default_factory=list)
    facts: dict[str, Any] = Field(default_factory=dict)
    coach_markdown: str


@dataclass
class _OpenPlanLot:
    side: Literal["LONG", "SHORT"]
    remaining_qty: int
    remaining_comm: Decimal
    price: Decimal
    ts: datetime
    planned_sl: Decimal | None
    planned_tp: Decimal | None


@dataclass
class _ReplaySession:
    session_id: str
    ticker: str
    timeframe: Timeframe
    all_bars: list[Candle]
    cursor_idx: int
    initial_capital_rub: Decimal
    slippage_bps: Decimal
    engine: Engine
    session_factory: sessionmaker[Session]
    paper: PaperBrokerAdapter
    status: Literal["ACTIVE", "FINISHED"] = "ACTIVE"
    conditional_orders: list[ReplayConditionalOrder] = field(default_factory=list)
    pending_brackets: dict[str, tuple[Decimal | None, Decimal | None, int]] = field(
        default_factory=dict
    )
    trade_plans_by_idx: list[tuple[Decimal | None, Decimal | None]] = field(default_factory=list)
    equity_curve: list[ReplayEquityPoint] = field(default_factory=list)
    peak_equity_rub: Decimal = ZERO
    max_dd_rub: Decimal = ZERO
    max_dd_pct: Decimal = ZERO
    last_events: list[str] = field(default_factory=list)
    final_report: ReplayFinishReport | None = None
    disposed: bool = False

    def dispose(self) -> None:
        if not self.disposed:
            self.disposed = True
            self.engine.dispose()


def _attach_bracket(
    sess: _ReplaySession,
    *,
    entry_side: OrderSide,
    lots: int,
    stop_loss: Decimal | None,
    take_profit: Decimal | None,
    now_utc: datetime,
) -> list[str]:
    events: list[str] = []
    if stop_loss is None and take_profit is None:
        return events
    close_side = OrderSide.SELL if entry_side == OrderSide.BUY else OrderSide.BUY
    oco_id = (
        f"roco-{uuid.uuid4().hex[:8]}"
        if (stop_loss is not None and take_profit is not None)
        else None
    )
    if stop_loss is not None and stop_loss > ZERO:
        sess.conditional_orders.append(
            ReplayConditionalOrder(
                id=f"rsl-{uuid.uuid4().hex[:8]}",
                ticker=sess.ticker,
                side=close_side,
                kind="STOP_LOSS",
                trigger_price=stop_loss,
                lots=lots,
                status="ACTIVE",
                oco_group_id=oco_id,
                created_at=now_utc,
            )
        )
        events.append(f"Установлен SL {stop_loss} ₽ ({lots} лот.)")
    if take_profit is not None and take_profit > ZERO:
        sess.conditional_orders.append(
            ReplayConditionalOrder(
                id=f"rtp-{uuid.uuid4().hex[:8]}",
                ticker=sess.ticker,
                side=close_side,
                kind="TAKE_PROFIT",
                trigger_price=take_profit,
                lots=lots,
                status="ACTIVE",
                oco_group_id=oco_id,
                created_at=now_utc,
            )
        )
        events.append(f"Установлен TP {take_profit} ₽ ({lots} лот.)")
    return events


def _cancel_oco_siblings(sess: _ReplaySession, order: ReplayConditionalOrder) -> None:
    if not order.oco_group_id:
        return
    for other in sess.conditional_orders:
        if (
            other.id != order.id
            and other.oco_group_id == order.oco_group_id
            and other.status == "ACTIVE"
        ):
            other.status = "CANCELLED"


def _cancel_all_active_conditionals(sess: _ReplaySession) -> int:
    cancelled = 0
    for co in sess.conditional_orders:
        if co.status == "ACTIVE":
            co.status = "CANCELLED"
            cancelled += 1
    return cancelled


def _count_replay_trades_today_msk(sess: _ReplaySession, now_utc: datetime) -> int:
    today_msk = _ensure_utc(now_utc).astimezone(_MSK_TZ).date()
    with sess.session_factory() as db:
        rows = db.execute(select(PaperTrade.executed_at)).scalars().all()
    return sum(1 for ts in rows if _ensure_utc(ts).astimezone(_MSK_TZ).date() == today_msk)


def _list_replay_trades(sess: _ReplaySession) -> list[TradeRecordView]:
    meta = DEFAULT_TICKER_META.get(sess.ticker)
    spec = get_instrument_spec(sess.ticker)
    with sess.session_factory() as db:
        rows = (
            db.execute(
                select(PaperTrade).order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc())
            )
            .scalars()
            .all()
        )
    out: list[TradeRecordView] = []
    for row in rows:
        lot_size = spec.lot_size
        lots = row.quantity // max(lot_size, 1)
        px = q2(row.price)
        out.append(
            TradeRecordView(
                id=row.id,
                account_id=row.account_id,
                ticker=row.ticker.upper(),
                ticker_name=meta.name if meta else row.ticker.upper(),
                side=OrderSide(row.side),
                lots=lots,
                quantity=row.quantity,
                lot_size=lot_size,
                price=px,
                notional_rub=q2(px * Decimal(row.quantity) * spec.point_value),
                commission_rub=q2(row.commission_rub),
                executed_at=_ensure_utc(row.executed_at),
            )
        )
    return out


def _get_open_position_qty(sess: _ReplaySession) -> int:
    with sess.session_factory() as db:
        pos = db.execute(
            select(PaperPosition).where(
                PaperPosition.account_id == sess.paper.account_id,
                PaperPosition.ticker == sess.ticker,
            )
        ).scalar_one_or_none()
        return int(pos.quantity) if pos is not None else 0


def _record_equity_point(sess: _ReplaySession) -> PortfolioSummary:
    cur_bar = sess.all_bars[sess.cursor_idx]
    prev_bar = sess.all_bars[sess.cursor_idx - 1] if sess.cursor_idx > 0 else cur_bar
    portfolio = sess.paper.build_portfolio_summary(
        price_overrides={sess.ticker: cur_bar.close},
        prev_close_overrides={sess.ticker: prev_bar.close},
        trading_halted_override=False,
        now_utc=cur_bar.ts,
    )
    eq = q2(portfolio.total_equity_rub)
    if eq > sess.peak_equity_rub:
        sess.peak_equity_rub = eq
    dd_rub = q2(max(ZERO, sess.peak_equity_rub - eq))
    dd_pct = q2(dd_rub / sess.peak_equity_rub * HUNDRED) if sess.peak_equity_rub > ZERO else ZERO
    if dd_rub > sess.max_dd_rub:
        sess.max_dd_rub = dd_rub
    if dd_pct > sess.max_dd_pct:
        sess.max_dd_pct = dd_pct
    if not sess.equity_curve or sess.equity_curve[-1].ts != cur_bar.ts:
        sess.equity_curve.append(
            ReplayEquityPoint(ts=cur_bar.ts, equity_rub=eq, drawdown_pct=dd_pct)
        )
    else:
        sess.equity_curve[-1] = ReplayEquityPoint(ts=cur_bar.ts, equity_rub=eq, drawdown_pct=dd_pct)
    return portfolio


def _match_closed_trades_with_plans(
    sess: _ReplaySession,
) -> tuple[list[tuple[ClosedTrade, Decimal | None, Decimal | None]], Decimal]:
    spec = get_instrument_spec(sess.ticker)
    meta = DEFAULT_TICKER_META.get(sess.ticker)
    asset_class = meta.asset_class if meta else "stock"
    lot_size = max(spec.lot_size, 1)
    pv = spec.point_value

    with sess.session_factory() as db:
        rows = (
            db.execute(
                select(PaperTrade).order_by(PaperTrade.executed_at.asc(), PaperTrade.id.asc())
            )
            .scalars()
            .all()
        )

    long_q: deque[_OpenPlanLot] = deque()
    short_q: deque[_OpenPlanLot] = deque()
    matched: list[tuple[ClosedTrade, Decimal | None, Decimal | None]] = []
    total_fees = ZERO

    for idx, row in enumerate(rows):
        side = OrderSide(row.side)
        qty = int(row.quantity)
        px = Decimal(row.price)
        comm = Decimal(row.commission_rub)
        total_fees += comm
        ts = _ensure_utc(row.executed_at)
        planned_sl, planned_tp = (
            sess.trade_plans_by_idx[idx] if idx < len(sess.trade_plans_by_idx) else (None, None)
        )
        remaining = qty
        remaining_comm = comm

        if side == OrderSide.BUY:
            while remaining > 0 and short_q:
                lot = short_q[0]
                close_qty = min(remaining, lot.remaining_qty)
                close_exit_comm = q2(remaining_comm * Decimal(close_qty) / Decimal(remaining))
                close_entry_comm = q2(
                    lot.remaining_comm * Decimal(close_qty) / Decimal(lot.remaining_qty)
                )
                gross = q2((lot.price - px) * Decimal(close_qty) * pv)
                tot_comm = q2(close_entry_comm + close_exit_comm)
                net = q2(gross - tot_comm)
                notional = lot.price * Decimal(close_qty) * pv
                net_pct = q2(net / notional * HUNDRED) if notional > ZERO else ZERO
                hold_min = max(0, int((ts - lot.ts).total_seconds() // 60))
                matched.append(
                    (
                        ClosedTrade(
                            ticker=sess.ticker,
                            asset_class=asset_class,
                            side="SHORT",
                            entry_ts=lot.ts,
                            exit_ts=ts,
                            entry_price=lot.price,
                            exit_price=px,
                            lots=max(1, close_qty // lot_size),
                            gross_pnl_rub=gross,
                            commission_rub=tot_comm,
                            net_pnl_rub=net,
                            net_pnl_pct=net_pct,
                            hold_minutes=hold_min,
                            source="paper",
                        ),
                        lot.planned_sl,
                        lot.planned_tp,
                    )
                )
                lot.remaining_qty -= close_qty
                lot.remaining_comm = max(ZERO, lot.remaining_comm - close_entry_comm)
                remaining -= close_qty
                remaining_comm = max(ZERO, remaining_comm - close_exit_comm)
                if lot.remaining_qty == 0:
                    short_q.popleft()
            if remaining > 0:
                long_q.append(
                    _OpenPlanLot(
                        side="LONG",
                        remaining_qty=remaining,
                        remaining_comm=remaining_comm,
                        price=px,
                        ts=ts,
                        planned_sl=planned_sl,
                        planned_tp=planned_tp,
                    )
                )
        else:
            while remaining > 0 and long_q:
                lot = long_q[0]
                close_qty = min(remaining, lot.remaining_qty)
                close_exit_comm = q2(remaining_comm * Decimal(close_qty) / Decimal(remaining))
                close_entry_comm = q2(
                    lot.remaining_comm * Decimal(close_qty) / Decimal(lot.remaining_qty)
                )
                gross = q2((px - lot.price) * Decimal(close_qty) * pv)
                tot_comm = q2(close_entry_comm + close_exit_comm)
                net = q2(gross - tot_comm)
                notional = lot.price * Decimal(close_qty) * pv
                net_pct = q2(net / notional * HUNDRED) if notional > ZERO else ZERO
                hold_min = max(0, int((ts - lot.ts).total_seconds() // 60))
                matched.append(
                    (
                        ClosedTrade(
                            ticker=sess.ticker,
                            asset_class=asset_class,
                            side="LONG",
                            entry_ts=lot.ts,
                            exit_ts=ts,
                            entry_price=lot.price,
                            exit_price=px,
                            lots=max(1, close_qty // lot_size),
                            gross_pnl_rub=gross,
                            commission_rub=tot_comm,
                            net_pnl_rub=net,
                            net_pnl_pct=net_pct,
                            hold_minutes=hold_min,
                            source="paper",
                        ),
                        lot.planned_sl,
                        lot.planned_tp,
                    )
                )
                lot.remaining_qty -= close_qty
                lot.remaining_comm = max(ZERO, lot.remaining_comm - close_entry_comm)
                remaining -= close_qty
                remaining_comm = max(ZERO, remaining_comm - close_exit_comm)
                if lot.remaining_qty == 0:
                    long_q.popleft()
            if remaining > 0:
                short_q.append(
                    _OpenPlanLot(
                        side="SHORT",
                        remaining_qty=remaining,
                        remaining_comm=remaining_comm,
                        price=px,
                        ts=ts,
                        planned_sl=planned_sl,
                        planned_tp=planned_tp,
                    )
                )
    return matched, q2(total_fees)


def _sync_plan_list_len(
    sess: _ReplaySession, default_sl: Decimal | None = None, default_tp: Decimal | None = None
) -> None:
    with sess.session_factory() as db:
        total = len(db.execute(select(PaperTrade.id)).scalars().all())
    while len(sess.trade_plans_by_idx) < total:
        sess.trade_plans_by_idx.append((default_sl, default_tp))


class BarReplayService:
    """Manages completely isolated in-memory Bar Replay sessions."""

    def __init__(
        self,
        *,
        market_store: MarketStore,
        risk_limits_provider: Callable[[], RiskLimits] | None = None,
        max_sessions: int = _MAX_ACTIVE_SESSIONS,
    ) -> None:
        self._market_store = market_store
        self._risk_limits_provider = risk_limits_provider
        self._max_sessions = max(1, max_sessions)
        self._lock = threading.RLock()
        self._sessions: dict[str, _ReplaySession] = {}

    def _get_session(self, session_id: str) -> _ReplaySession:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                raise ReplayNotFoundError(f"Сессия реплея '{session_id}' не найдена.")
            return sess

    def _get_limits(self) -> RiskLimits:
        if self._risk_limits_provider is not None:
            try:
                base = self._risk_limits_provider()
                # Replay is isolated simulation: never inherit live Kill Switch or cooldown.
                return base.model_copy(
                    update={"trading_halted": False, "reason": None, "cooldown_until_utc": None}
                )
            except Exception:  # noqa: BLE001
                logger.debug("Fallback to default RiskLimits for Bar Replay")
        return RiskLimits()

    async def _build_state(self, sess: _ReplaySession) -> ReplaySessionState:
        visible_bars = list(sess.all_bars[: sess.cursor_idx + 1])
        cur_bar = visible_bars[-1]
        portfolio = _record_equity_point(sess)
        active_orders = await sess.paper.get_active_orders() if not sess.disposed else []
        trades = _list_replay_trades(sess) if not sess.disposed else []
        regime = (
            classify_ticker_regime(sess.ticker, visible_bars) if len(visible_bars) >= 2 else None
        )
        total = len(sess.all_bars)
        remaining = max(0, total - 1 - sess.cursor_idx)
        return ReplaySessionState(
            session_id=sess.session_id,
            ticker=sess.ticker,
            timeframe=sess.timeframe,
            status=sess.status,
            cursor_idx=sess.cursor_idx,
            total_bars=total,
            remaining_bars=remaining,
            finished=sess.status == "FINISHED" or remaining == 0,
            virtual_now_utc=cur_bar.ts,
            current_bar=cur_bar,
            bars=visible_bars,
            regime=regime,
            portfolio=portfolio,
            positions=list(portfolio.positions),
            active_orders=active_orders,
            conditional_orders=list(sess.conditional_orders),
            trades=trades,
            equity_curve=list(sess.equity_curve),
            last_events=list(sess.last_events[-12:]),
        )

    def _evict_if_needed_locked(self) -> None:
        while len(self._sessions) >= self._max_sessions:
            oldest_id = next(iter(self._sessions))
            old = self._sessions.pop(oldest_id)
            old.dispose()

    async def create_session(self, req: ReplayCreateRequest) -> ReplaySessionState:
        if req.initial_capital_rub <= ZERO:
            raise ValueError("initial_capital_rub должен быть больше нуля.")
        if req.slippage_bps < ZERO:
            raise ValueError("slippage_bps не может быть отрицательным.")

        start_dt = _parse_bound_date(req.start_date, end_of_day=False)
        end_dt = _parse_bound_date(req.end_date, end_of_day=True)
        candles = self._market_store.get_candles(
            req.ticker,
            req.timeframe,
            limit=2000,
            start=start_dt,
            end=end_dt,
        )
        if not candles:
            raise ValueError(
                f"Нет исторических свечей для {req.ticker} ({req.timeframe.value}) "
                "в выбранном диапазоне."
            )

        cursor_idx = min(max(0, req.warmup_bars), len(candles) - 1)
        session_id = f"rpl-{uuid.uuid4().hex[:10]}"

        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        init_sqlite_db(engine)
        sf = make_session_factory(engine)
        paper = PaperBrokerAdapter(
            sf,
            market_store=None,
            account_id=f"replay-{session_id}",
            initial_cash_rub=q2(req.initial_capital_rub),
            seed_starter_positions=False,
        )

        sess = _ReplaySession(
            session_id=session_id,
            ticker=req.ticker,
            timeframe=req.timeframe,
            all_bars=list(candles),
            cursor_idx=cursor_idx,
            initial_capital_rub=q2(req.initial_capital_rub),
            slippage_bps=req.slippage_bps,
            engine=engine,
            session_factory=sf,
            paper=paper,
            peak_equity_rub=q2(req.initial_capital_rub),
            last_events=[
                f"Сессия {req.ticker} ({req.timeframe.value}) запущена: "
                f"бар {cursor_idx + 1}/{len(candles)}"
            ],
        )
        with self._lock:
            self._evict_if_needed_locked()
            self._sessions[session_id] = sess
        return await self._build_state(sess)

    async def get_session_state(self, session_id: str) -> ReplaySessionState:
        sess = self._get_session(session_id)
        return await self._build_state(sess)

    async def _evaluate_conditionals_on_bar(self, sess: _ReplaySession, bar: Candle) -> list[str]:
        events: list[str] = []
        spec = get_instrument_spec(sess.ticker)
        step = spec.price_step

        # Process active SL/TP orders conservatively: gap-through at open, SL beats TP on same bar.
        active = [c for c in sess.conditional_orders if c.status == "ACTIVE"]
        if not active:
            return events

        # Group by oco_group_id so SL vs TP conflicts resolve deterministically in favour of SL.
        groups: dict[str, list[ReplayConditionalOrder]] = {}
        singles: list[ReplayConditionalOrder] = []
        for co in active:
            if co.oco_group_id:
                groups.setdefault(co.oco_group_id, []).append(co)
            else:
                singles.append(co)

        ordered_batches: list[list[ReplayConditionalOrder]] = [
            sorted(items, key=lambda x: 0 if x.kind == "STOP_LOSS" else 1)
            for items in groups.values()
        ]
        ordered_batches.extend([[s] for s in singles])

        for batch in ordered_batches:
            for co in batch:
                if co.status != "ACTIVE":
                    continue
                is_long_exit = co.side == OrderSide.SELL
                fill_px: Decimal | None = None
                trigger_note = ""

                if co.kind == "STOP_LOSS":
                    if is_long_exit:
                        if bar.open <= co.trigger_price:
                            fill_px = _apply_adverse_slippage(
                                bar.open, co.side, sess.slippage_bps, step
                            )
                            trigger_note = f"гэп-SL @ {fill_px} ₽ (open={bar.open})"
                        elif bar.low <= co.trigger_price:
                            fill_px = _apply_adverse_slippage(
                                co.trigger_price, co.side, sess.slippage_bps, step
                            )
                            trigger_note = f"SL @ {fill_px} ₽"
                    else:
                        if bar.open >= co.trigger_price:
                            fill_px = _apply_adverse_slippage(
                                bar.open, co.side, sess.slippage_bps, step
                            )
                            trigger_note = f"гэп-SL @ {fill_px} ₽ (open={bar.open})"
                        elif bar.high >= co.trigger_price:
                            fill_px = _apply_adverse_slippage(
                                co.trigger_price, co.side, sess.slippage_bps, step
                            )
                            trigger_note = f"SL @ {fill_px} ₽"
                else:
                    if (is_long_exit and bar.high >= co.trigger_price) or (
                        not is_long_exit and bar.low <= co.trigger_price
                    ):
                        fill_px = _quantize_price(co.trigger_price, step)
                        trigger_note = f"TP @ {fill_px} ₽"

                if fill_px is None:
                    continue

                open_qty = _get_open_position_qty(sess)
                spec_lot = max(spec.lot_size, 1)
                close_lots = min(co.lots, abs(open_qty) // spec_lot)
                if close_lots <= 0:
                    co.status = "CANCELLED"
                    _cancel_oco_siblings(sess, co)
                    continue

                try:
                    await sess.paper.place_order(
                        OrderRequest(
                            ticker=sess.ticker,
                            side=co.side,
                            lots=close_lots,
                            order_type="MARKET",
                            price=fill_px,
                        ),
                        market_price_override=fill_px,
                        now_utc=bar.ts,
                    )
                    _sync_plan_list_len(sess)
                    co.status = "FILLED"
                    co.filled_at = bar.ts
                    _cancel_oco_siblings(sess, co)
                    events.append(f"Сработал {trigger_note} ({close_lots} лот.)")
                    break
                except BrokerError as exc:
                    events.append(f"Ошибка исполнения {co.kind}: {exc}")
                    break
        return events

    async def step_session(self, session_id: str, steps: int = 1) -> ReplaySessionState:
        sess = self._get_session(session_id)
        if sess.status == "FINISHED":
            raise ReplayStateError("Сессия реплея уже завершена.")

        step_count = max(1, min(int(steps), 500))
        new_events: list[str] = []
        for _ in range(step_count):
            if sess.cursor_idx >= len(sess.all_bars) - 1:
                break
            sess.cursor_idx += 1
            bar = sess.all_bars[sess.cursor_idx]

            # 1) Check conditional SL/TP orders against newly revealed bar.
            new_events.extend(await self._evaluate_conditionals_on_bar(sess, bar))

            # 2) Check resting LIMIT orders strictly crossed by >= 1 price_step.
            fill_events = sess.paper.check_and_fill_limit_orders(
                sess.ticker,
                bar.close,
                bar_low=bar.low,
                bar_high=bar.high,
                now_utc=bar.ts,
            )
            for ev in fill_events:
                new_events.append(
                    ev.message or f"{ev.event}: {ev.ticker} {ev.side.value.upper()} {ev.lots} лот."
                )
                if ev.event == "FILLED":
                    bracket = sess.pending_brackets.pop(ev.order_id, None)
                    sl_val, tp_val = (bracket[0], bracket[1]) if bracket else (None, None)
                    _sync_plan_list_len(sess, default_sl=sl_val, default_tp=tp_val)
                    if bracket is not None:
                        new_events.extend(
                            _attach_bracket(
                                sess,
                                entry_side=ev.side,
                                lots=ev.lots,
                                stop_loss=sl_val,
                                take_profit=tp_val,
                                now_utc=bar.ts,
                            )
                        )
            _record_equity_point(sess)

        if new_events:
            sess.last_events.extend(new_events)
            sess.last_events = sess.last_events[-20:]
        return await self._build_state(sess)

    async def place_order(
        self,
        session_id: str,
        req: ReplayOrderRequest,
    ) -> ReplayOrderResponse:
        sess = self._get_session(session_id)
        if sess.status == "FINISHED":
            raise ReplayStateError("Сессия реплея уже завершена.")

        cur_bar = sess.all_bars[sess.cursor_idx]
        prev_bar = sess.all_bars[sess.cursor_idx - 1] if sess.cursor_idx > 0 else cur_bar
        spec = get_instrument_spec(sess.ticker)

        portfolio = sess.paper.build_portfolio_summary(
            price_overrides={sess.ticker: cur_bar.close},
            prev_close_overrides={sess.ticker: prev_bar.close},
            trading_halted_override=False,
            now_utc=cur_bar.ts,
        )
        limits = self._get_limits()
        trades_today = _count_replay_trades_today_msk(sess, cur_bar.ts)

        eval_req = OrderDiffRequest(
            ticker=sess.ticker,
            side=req.side,
            order_type=req.order_type,
            limit_price=req.limit_price,
            entry_price=req.limit_price if req.order_type == "LIMIT" else cur_bar.close,
            stop_loss=req.stop_loss,
            take_profit=req.take_profit,
            lots=req.lots,
            source="replay_manual",
        )
        evaluation = evaluate_order_diff(
            eval_req,
            portfolio,
            limits,
            resolved_entry_price=cur_bar.close,
            now_utc=cur_bar.ts,
            trades_today_count=trades_today,
            short_allowed=spec.short_allowed,
        )
        if evaluation.verdict == "BLOCK":
            first_msg = next(
                (c.message for c in evaluation.checks if c.severity == "BLOCK"),
                "Виртуальная заявка заблокирована RiskEngine.",
            )
            raise ReplayRiskBlockedError(
                first_msg,
                verdict=evaluation.verdict,
                checks=evaluation.checks,
            )

        exec_px = (
            req.limit_price
            if req.order_type == "LIMIT" and req.limit_price is not None
            else cur_bar.close
        )
        result = await sess.paper.place_order(
            OrderRequest(
                ticker=sess.ticker,
                side=req.side,
                lots=req.lots,
                order_type=req.order_type,
                limit_price=req.limit_price,
                price=exec_px,
            ),
            market_price_override=cur_bar.close,
            now_utc=cur_bar.ts,
        )

        ev_lines = [
            f"Заявка {result.side.value.upper()} {sess.ticker} {result.lots} лот. "
            f"({req.order_type}) -> {result.status} @ {result.price} ₽"
        ]
        if result.status == "FILLED":
            _sync_plan_list_len(sess, default_sl=req.stop_loss, default_tp=req.take_profit)
            ev_lines.extend(
                _attach_bracket(
                    sess,
                    entry_side=req.side,
                    lots=req.lots,
                    stop_loss=req.stop_loss,
                    take_profit=req.take_profit,
                    now_utc=cur_bar.ts,
                )
            )
        elif result.status == "ACTIVE" and (
            req.stop_loss is not None or req.take_profit is not None
        ):
            sess.pending_brackets[result.order_id] = (req.stop_loss, req.take_profit, req.lots)

        sess.last_events.extend(ev_lines)
        sess.last_events = sess.last_events[-20:]
        state = await self._build_state(sess)
        return ReplayOrderResponse(
            order=result,
            risk_verdict=evaluation.verdict,
            risk_checks=evaluation.checks,
            session=state,
        )

    async def flatten_session(self, session_id: str) -> ReplaySessionState:
        sess = self._get_session(session_id)
        if sess.status == "FINISHED":
            raise ReplayStateError("Сессия реплея уже завершена.")

        cur_bar = sess.all_bars[sess.cursor_idx]
        cancelled_lmt = await sess.paper.cancel_all_orders()
        cancelled_cond = _cancel_all_active_conditionals(sess)
        sess.pending_brackets.clear()

        open_qty = _get_open_position_qty(sess)
        if open_qty != 0:
            spec = get_instrument_spec(sess.ticker)
            lots = max(1, abs(open_qty) // max(spec.lot_size, 1))
            close_side = OrderSide.SELL if open_qty > 0 else OrderSide.BUY
            await sess.paper.place_order(
                OrderRequest(
                    ticker=sess.ticker,
                    side=close_side,
                    lots=lots,
                    order_type="MARKET",
                    price=cur_bar.close,
                ),
                market_price_override=cur_bar.close,
                now_utc=cur_bar.ts,
            )
            _sync_plan_list_len(sess)
            sess.last_events.append(
                f"Flatten: закрыто {lots} лот. {sess.ticker} @ {cur_bar.close} ₽ "
                f"(отменено лим.: {cancelled_lmt}, усл.: {cancelled_cond})"
            )
        else:
            sess.last_events.append(
                f"Flatten: позиция плоская (отменено лим.: {cancelled_lmt}, усл.: {cancelled_cond})"
            )
        sess.last_events = sess.last_events[-20:]
        return await self._build_state(sess)

    async def finish_session(self, session_id: str) -> ReplayFinishReport:
        sess = self._get_session(session_id)
        if sess.final_report is not None:
            return sess.final_report

        if not sess.disposed:
            await self.flatten_session(session_id)
            cur_bar = sess.all_bars[sess.cursor_idx]
            portfolio = _record_equity_point(sess)
            final_equity = q2(portfolio.total_equity_rub)
            matched, total_fees = _match_closed_trades_with_plans(sess)
            visible_bars = sess.all_bars[: sess.cursor_idx + 1]

            metrics_list: list[PostTradeMetrics] = []
            closed_list: list[ClosedTrade] = []
            for trade, planned_sl, planned_tp in matched:
                closed_list.append(trade)
                win_candles = select_window_candles(
                    visible_bars, trade.entry_ts, trade.exit_ts, sess.timeframe
                )
                metrics_list.append(
                    compute_post_trade_metrics(
                        trade,
                        win_candles,
                        candle_timeframe=sess.timeframe,
                        planned_sl=planned_sl,
                        planned_tp=planned_tp,
                    )
                )

            facts = aggregate_post_trade_facts(metrics_list, closed_list)
            coach_md = render_deterministic_coach(facts)
            net_pnl = q2(final_equity - sess.initial_capital_rub)
            gross_pnl = q2(net_pnl + total_fees)
            wins = sum(1 for m in metrics_list if m.net_pnl_rub > ZERO)
            win_rate = (
                q2(Decimal(wins) / Decimal(len(metrics_list)) * HUNDRED) if metrics_list else None
            )

            def _opt_dec(val: Any) -> Decimal | None:
                return Decimal(str(val)) if val is not None else None

            report = ReplayFinishReport(
                session_id=sess.session_id,
                ticker=sess.ticker,
                timeframe=sess.timeframe,
                bars_replayed=sess.cursor_idx + 1,
                initial_capital_rub=sess.initial_capital_rub,
                final_equity_rub=final_equity,
                gross_pnl_rub=gross_pnl,
                fees_rub=total_fees,
                net_pnl_rub=net_pnl,
                max_dd_rub=q2(sess.max_dd_rub),
                max_dd_pct=q2(sess.max_dd_pct),
                trades_count=len(metrics_list),
                wins_count=wins,
                win_rate_pct=win_rate,
                avg_mae_r=_opt_dec(facts.get("avg_mae_r")),
                avg_mfe_r=_opt_dec(facts.get("avg_mfe_r")),
                avg_realized_r=_opt_dec(facts.get("avg_realized_r")),
                trades=metrics_list,
                facts=facts,
                coach_markdown=coach_md,
            )
            sess.status = "FINISHED"
            sess.final_report = report
            sess.last_events.append(
                f"Сессия завершена ({cur_bar.ts.isoformat()}): "
                f"нетто {net_pnl} ₽, сделок: {len(metrics_list)}"
            )
            sess.dispose()
            return report

        raise ReplayStateError("Сессия реплея уже закрыта.")

    def delete_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.pop(session_id, None)
            if sess is None:
                raise ReplayNotFoundError(f"Сессия реплея '{session_id}' не найдена.")
            sess.dispose()
        return {"deleted": True, "session_id": session_id}

    def close_all(self) -> None:
        with self._lock:
            for sess in list(self._sessions.values()):
                sess.dispose()
            self._sessions.clear()
