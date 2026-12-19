"""SQLite-backed paper trading broker adapter with pure Decimal math."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, cast

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import BrokerError, OrderRequest, OrderResult
from src.db.sqlite import (
    PaperAccount,
    PaperActiveOrder,
    PaperPosition,
    PaperTrade,
    RiskSetting,
    utc_now,
)
from src.domain.models import (
    HUNDRED,
    ZERO,
    ActiveOrder,
    ActiveOrderStatus,
    BrokerMode,
    Orderbook,
    OrderbookLevel,
    OrderSide,
    OrderType,
    OrderUpdateEvent,
    PortfolioSummary,
    Position,
    compute_commission,
    compute_position_metrics,
    compute_spread,
    q2,
)
from src.domain.universe import DEFAULT_TICKER_META

if TYPE_CHECKING:
    from src.db.market_store import MarketStore

DEFAULT_PAPER_ACCOUNT_ID = "paper-default"
DEFAULT_PAPER_ACCOUNT_NAME = "Бумажный счёт (1 000 000 ₽)"
DEFAULT_INITIAL_CASH_RUB = Decimal("1000000.00")
DEFAULT_COMMISSION_RATE_PCT = Decimal("0.05")
FUTURES_COMMISSION_RATE_PCT = Decimal("0.01")

# Used solely when DuckDB/Parquet candle store has not been seeded yet.
FALLBACK_PRICES: dict[str, Decimal] = {
    "SBER": Decimal("285.40"),
    "T": Decimal("2940.00"),
    "LKOH": Decimal("7050.00"),
    "GAZP": Decimal("138.50"),
    "ROSN": Decimal("520.00"),
    "NVTK": Decimal("1040.00"),
    "YDEX": Decimal("4120.00"),
    "GMKN": Decimal("118.40"),
    "PLZL": Decimal("14500.00"),
    "MOEX": Decimal("210.50"),
    "VTBR": Decimal("86.20"),
    "TATN": Decimal("630.00"),
    "CHMF": Decimal("1240.00"),
    "NLMK": Decimal("142.00"),
    "MTSS": Decimal("218.00"),
    "ALRS": Decimal("54.80"),
    "AFLT": Decimal("58.40"),
    "PHOR": Decimal("5750.00"),
    "IRAO": Decimal("3.82"),
    "SNGS": Decimal("25.40"),
    "IMOEX": Decimal("2850.00"),
    "IMOEXF": Decimal("2850.00"),
    "CNYRUBF": Decimal("13.20"),
    "USDRUBF": Decimal("96.50"),
    "GLDRUBF": Decimal("2680.00"),
}

# Target starter allocation in RUB (leaves ~450k RUB free cash out of 1M RUB).
_STARTER_ALLOCATIONS_RUB: tuple[tuple[str, Decimal], ...] = (
    ("SBER", Decimal("160000.00")),
    ("LKOH", Decimal("150000.00")),
    ("T", Decimal("120000.00")),
    ("YDEX", Decimal("120000.00")),
)


def _price_tick_size(price: Decimal) -> Decimal:
    if price >= Decimal("1000"):
        return Decimal("0.50")
    if price >= Decimal("100"):
        return Decimal("0.05")
    if price >= Decimal("10"):
        return Decimal("0.02")
    return Decimal("0.01")


def _deterministic_qty(ticker: str, side_tag: str, level: int, step_seed: int) -> int:
    digest = hashlib.blake2b(
        f"{ticker}:{side_tag}:{level}:{step_seed}".encode(),
        digest_size=4,
    ).digest()
    raw = int.from_bytes(digest, "big")
    base = 12 + level * 9
    jitter = raw % 35
    return base + jitter


def build_simulated_orderbook(
    ticker: str,
    mid_price: Decimal,
    *,
    depth: int = 10,
    lot_size: int = 1,
    step_seed: int = 0,
    source: str = "simulated",
    updated_at: datetime | None = None,
) -> Orderbook:
    """Build a deterministic Decimal-only orderbook around ``mid_price``."""
    symbol = ticker.upper()
    clamped_depth = min(max(depth, 1), 20)
    safe_mid = mid_price if mid_price > ZERO else Decimal("100.00")
    tick = _price_tick_size(safe_mid)
    half_spread = tick

    bids: list[OrderbookLevel] = []
    asks: list[OrderbookLevel] = []
    for idx in range(clamped_depth):
        bid_price = q2(safe_mid - half_spread - tick * Decimal(idx))
        if bid_price <= ZERO:
            bid_price = Decimal("0.01")
        ask_price = q2(safe_mid + half_spread + tick * Decimal(idx))
        bid_qty = _deterministic_qty(symbol, "bid", idx, step_seed)
        ask_qty = _deterministic_qty(symbol, "ask", idx, step_seed)
        bids.append(
            OrderbookLevel(
                price=bid_price,
                quantity=bid_qty,
                total_rub=q2(bid_price * Decimal(bid_qty * max(lot_size, 1))),
            )
        )
        asks.append(
            OrderbookLevel(
                price=ask_price,
                quantity=ask_qty,
                total_rub=q2(ask_price * Decimal(ask_qty * max(lot_size, 1))),
            )
        )

    spread_abs, spread_pct = compute_spread(bids, asks)
    return Orderbook(
        ticker=symbol,
        bids=bids,
        asks=asks,
        spread_abs=spread_abs,
        spread_pct=spread_pct,
        updated_at=updated_at or datetime.now(tz=UTC),
        source=source,
    )


class PaperBrokerAdapter:
    """Local virtual broker persisted in SQLite with 0,05% commission."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_store: MarketStore | None = None,
        *,
        account_id: str = DEFAULT_PAPER_ACCOUNT_ID,
        initial_cash_rub: Decimal = DEFAULT_INITIAL_CASH_RUB,
        commission_rate_pct: Decimal = DEFAULT_COMMISSION_RATE_PCT,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._account_id = account_id
        self._initial_cash_rub = q2(initial_cash_rub)
        self._commission_rate_pct = commission_rate_pct
        self._pending_orders: dict[str, OrderRequest] = {}
        self._ensure_seeded()

    @property
    def mode(self) -> BrokerMode:
        return BrokerMode.PAPER

    @property
    def account_id(self) -> str:
        return self._account_id

    @property
    def pending_order_count(self) -> int:
        return len(self._pending_orders)

    def register_pending_order(self, order: OrderRequest) -> str:
        """Track a simulated resting order so kill-switch cancellation can cancel it."""
        order_id = f"paper-pending-{uuid.uuid4().hex[:10]}"
        self._pending_orders[order_id] = order
        return order_id

    def _load_price_map(
        self,
        tickers: list[str] | None = None,
    ) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
        """Return ``(last_prices, prev_closes)`` from MarketStore with fallback defaults."""
        last_prices: dict[str, Decimal] = {}
        prev_closes: dict[str, Decimal] = {}

        if self._market_store is not None:
            quotes = self._market_store.get_latest_quotes_from_store(tickers)
            for sym, quote in quotes.items():
                if quote.last_price is not None and quote.last_price > ZERO:
                    last_prices[sym] = quote.last_price
                if quote.prev_close is not None and quote.prev_close > ZERO:
                    prev_closes[sym] = quote.prev_close

        target = tickers if tickers is not None else list(FALLBACK_PRICES.keys())
        for raw_sym in target:
            sym = raw_sym.upper()
            if sym not in last_prices and sym in FALLBACK_PRICES:
                last_prices[sym] = FALLBACK_PRICES[sym]
            if sym not in prev_closes and sym in last_prices:
                prev_closes[sym] = last_prices[sym]
        return last_prices, prev_closes

    def _seed_account_locked(self, session: Session) -> PaperAccount:
        now = utc_now()
        account = session.get(PaperAccount, self._account_id)
        if account is None:
            account = PaperAccount(
                id=self._account_id,
                name=DEFAULT_PAPER_ACCOUNT_NAME,
                currency="RUB",
                cash_rub=self._initial_cash_rub,
                initial_cash_rub=self._initial_cash_rub,
                commission_rate_pct=self._commission_rate_pct,
                created_at=now,
                updated_at=now,
            )
            session.add(account)
            session.flush()
        else:
            session.execute(
                delete(PaperPosition).where(PaperPosition.account_id == self._account_id)
            )
            session.execute(delete(PaperTrade).where(PaperTrade.account_id == self._account_id))
            session.execute(
                delete(PaperActiveOrder).where(PaperActiveOrder.account_id == self._account_id)
            )
            account.name = DEFAULT_PAPER_ACCOUNT_NAME
            account.cash_rub = self._initial_cash_rub
            account.initial_cash_rub = self._initial_cash_rub
            account.commission_rate_pct = self._commission_rate_pct
            account.updated_at = now

        starter_tickers = [t for t, _ in _STARTER_ALLOCATIONS_RUB]
        last_prices, _ = self._load_price_map(starter_tickers)
        remaining_cash = self._initial_cash_rub

        for ticker, target_budget in _STARTER_ALLOCATIONS_RUB:
            price = last_prices.get(ticker)
            if price is None or price <= ZERO:
                continue
            meta = DEFAULT_TICKER_META[ticker]
            lot_cost = price * Decimal(meta.lot_size)
            if lot_cost <= ZERO or lot_cost > remaining_cash:
                continue
            budget = min(target_budget, remaining_cash)
            lots = int(budget // lot_cost)
            if lots <= 0:
                continue
            qty = lots * meta.lot_size
            notional = q2(price * Decimal(qty))
            if notional > remaining_cash:
                continue
            remaining_cash = q2(remaining_cash - notional)
            session.add(
                PaperPosition(
                    account_id=self._account_id,
                    ticker=ticker,
                    quantity=qty,
                    lot_size=meta.lot_size,
                    avg_price=q2(price),
                    updated_at=now,
                )
            )

        account.cash_rub = remaining_cash
        return account

    def _ensure_seeded(self) -> None:
        with self._session_factory() as session:
            existing = session.get(PaperAccount, self._account_id)
            if existing is None:
                self._seed_account_locked(session)
                session.commit()

    def _get_risk_row(self, session: Session) -> RiskSetting | None:
        return session.execute(select(RiskSetting).order_by(RiskSetting.id.asc())).scalars().first()

    def _is_trading_halted(self, session: Session) -> bool:
        setting = self._get_risk_row(session)
        return bool(setting.trading_halted) if setting is not None else False

    @staticmethod
    def _is_short_allowed(symbol: str) -> bool:
        meta = DEFAULT_TICKER_META.get(symbol.upper())
        return bool(meta.short_allowed) if meta is not None else False

    def _commission_rate_for_ticker(
        self,
        session: Session,
        symbol: str,
        account_rate: Decimal,
    ) -> Decimal:
        meta = DEFAULT_TICKER_META.get(symbol.upper())
        risk_row = self._get_risk_row(session)
        if meta is not None and meta.asset_class == "futures":
            if risk_row is not None:
                return risk_row.futures_commission_pct
            return meta.default_commission_pct
        if risk_row is not None:
            return risk_row.stock_commission_pct
        return account_rate

    def get_recent_realized_pnls(self, limit: int = 20) -> list[Decimal]:
        """Return realized P&L values from closing trades, newest first."""
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(PaperTrade.realized_pnl_rub)
                    .where(
                        PaperTrade.account_id == self._account_id,
                        PaperTrade.realized_pnl_rub.is_not(None),
                    )
                    .order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc())
                    .limit(min(max(limit, 1), 200))
                )
                .scalars()
                .all()
            )
            return [q2(v) for v in rows if v is not None]

    @staticmethod
    def _apply_fill_to_position(
        session: Session,
        *,
        account_id: str,
        account: PaperAccount,
        pos: PaperPosition | None,
        symbol: str,
        lot_size: int,
        side: OrderSide,
        quantity: int,
        fill_price: Decimal,
        notional: Decimal,
        commission: Decimal,
        short_allowed: bool,
        already_reserved_sell: int,
        now: datetime,
    ) -> Decimal | None:
        """Apply fill to long/short position, update cash, and return realized P&L on closes."""
        realized_pnl: Decimal | None = None
        if side == OrderSide.BUY:
            total_debit = q2(notional + commission)
            if account.cash_rub < total_debit:
                raise BrokerError(
                    f"Недостаточно средств: нужно {total_debit} ₽, доступно {account.cash_rub} ₽."
                )
            account.cash_rub = q2(account.cash_rub - total_debit)
            if pos is None:
                session.add(
                    PaperPosition(
                        account_id=account_id,
                        ticker=symbol,
                        quantity=quantity,
                        lot_size=lot_size,
                        avg_price=fill_price,
                        updated_at=now,
                    )
                )
            elif pos.quantity >= 0:
                new_qty = pos.quantity + quantity
                total_cost = Decimal(pos.quantity) * pos.avg_price + notional
                pos.quantity = new_qty
                pos.avg_price = q2(total_cost / Decimal(new_qty))
                pos.updated_at = now
            else:
                # Covering a short position (possibly flipping to long).
                short_qty = abs(pos.quantity)
                close_qty = min(quantity, short_qty)
                open_long_qty = quantity - close_qty
                realized_pnl = q2((pos.avg_price - fill_price) * Decimal(close_qty) - commission)
                if open_long_qty == 0:
                    remaining = pos.quantity + quantity
                    if remaining == 0:
                        session.delete(pos)
                    else:
                        pos.quantity = remaining
                        pos.updated_at = now
                else:
                    pos.quantity = open_long_qty
                    pos.avg_price = fill_price
                    pos.updated_at = now
        else:
            current_qty = pos.quantity if pos is not None else 0
            if pos is not None and pos.quantity > 0:
                available_long = max(0, current_qty - already_reserved_sell)
                if quantity > available_long and not short_allowed:
                    raise BrokerError(
                        f"Недостаточно бумаг {symbol}: нужно {quantity}, доступно {available_long}."
                    )
                close_qty = min(quantity, current_qty)
                open_short_qty = quantity - close_qty
                if open_short_qty > 0:
                    required_margin = q2(Decimal(open_short_qty) * fill_price + commission)
                    if account.cash_rub < required_margin:
                        raise BrokerError(
                            f"Недостаточно средств для шорта {symbol}: нужно "
                            f"{required_margin} ₽, доступно {account.cash_rub} ₽."
                        )
                realized_pnl = q2((fill_price - pos.avg_price) * Decimal(close_qty) - commission)
                account.cash_rub = q2(account.cash_rub + notional - commission)
                remaining_qty = current_qty - quantity
                if remaining_qty == 0:
                    session.delete(pos)
                elif remaining_qty > 0:
                    pos.quantity = remaining_qty
                    pos.updated_at = now
                else:
                    pos.quantity = remaining_qty
                    pos.avg_price = fill_price
                    pos.updated_at = now
            else:
                if not short_allowed:
                    available = max(0, current_qty - already_reserved_sell)
                    raise BrokerError(
                        f"Недостаточно бумаг {symbol}: нужно {quantity}, доступно {available}."
                    )
                required_margin = q2(notional + commission)
                if account.cash_rub < required_margin:
                    raise BrokerError(
                        f"Недостаточно средств для шорта {symbol}: нужно "
                        f"{required_margin} ₽, доступно {account.cash_rub} ₽."
                    )
                account.cash_rub = q2(account.cash_rub + notional - commission)
                if pos is None:
                    session.add(
                        PaperPosition(
                            account_id=account_id,
                            ticker=symbol,
                            quantity=-quantity,
                            lot_size=lot_size,
                            avg_price=fill_price,
                            updated_at=now,
                        )
                    )
                else:
                    prev_abs = abs(pos.quantity)
                    new_abs = prev_abs + quantity
                    total_cost = Decimal(prev_abs) * pos.avg_price + notional
                    pos.quantity = -new_abs
                    pos.avg_price = q2(total_cost / Decimal(new_abs))
                    pos.updated_at = now
        return realized_pnl

    def build_portfolio_summary(
        self,
        *,
        price_overrides: dict[str, Decimal] | None = None,
        prev_close_overrides: dict[str, Decimal] | None = None,
        trading_halted_override: bool | None = None,
    ) -> PortfolioSummary:
        """Compute current paper portfolio metrics in pure Decimal."""
        with self._session_factory() as session:
            account = session.get(PaperAccount, self._account_id)
            if account is None:
                account = self._seed_account_locked(session)
                session.commit()
            rows = (
                session.execute(
                    select(PaperPosition)
                    .where(PaperPosition.account_id == self._account_id)
                    .order_by(PaperPosition.ticker.asc())
                )
                .scalars()
                .all()
            )
            halted = (
                trading_halted_override
                if trading_halted_override is not None
                else self._is_trading_halted(session)
            )
            cash_rub = q2(account.cash_rub)
            commission_rate = account.commission_rate_pct
            acc_name = account.name

        tickers = [r.ticker for r in rows]
        store_last, store_prev = self._load_price_map(tickers) if tickers else ({}, {})

        positions: list[Position] = []
        positions_value = ZERO
        unrealized_total = ZERO
        daily_total = ZERO

        for row in rows:
            sym = row.ticker.upper()
            meta = DEFAULT_TICKER_META.get(sym)
            last_price = (
                price_overrides.get(sym)
                if price_overrides and sym in price_overrides
                else store_last.get(sym)
            )
            prev_close = (
                prev_close_overrides.get(sym)
                if prev_close_overrides and sym in prev_close_overrides
                else store_prev.get(sym)
            )
            mv, unrl_pnl, unrl_pct, daily_pnl = compute_position_metrics(
                row.quantity,
                row.avg_price,
                last_price,
                prev_close,
            )
            if mv is not None:
                positions_value += mv
            if unrl_pnl is not None:
                unrealized_total += unrl_pnl
            if daily_pnl is not None:
                daily_total += daily_pnl
            lots = row.quantity // max(row.lot_size, 1)
            positions.append(
                Position(
                    ticker=sym,
                    name=meta.name if meta else sym,
                    quantity=row.quantity,
                    lots=lots,
                    lot_size=row.lot_size,
                    avg_price=q2(row.avg_price),
                    last_price=q2(last_price) if last_price is not None else None,
                    market_value=mv,
                    unrealized_pnl=unrl_pnl,
                    unrealized_pnl_pct=unrl_pct,
                    daily_pnl=daily_pnl,
                )
            )

        positions_value = q2(positions_value)
        total_equity = q2(cash_rub + positions_value)
        daily_total = q2(daily_total)
        prev_equity = total_equity - daily_total
        daily_pct = q2(daily_total / prev_equity * HUNDRED) if prev_equity > ZERO else ZERO

        return PortfolioSummary(
            broker_mode=BrokerMode.PAPER,
            account_id=self._account_id,
            account_name=acc_name,
            cash_rub=cash_rub,
            positions_value_rub=positions_value,
            total_equity_rub=total_equity,
            daily_pnl_rub=daily_total,
            daily_pnl_pct=daily_pct,
            unrealized_pnl_rub=q2(unrealized_total),
            commission_rate_pct=commission_rate,
            trading_halted=halted,
            positions=positions,
            updated_at=datetime.now(tz=UTC),
        )

    async def get_portfolio(self) -> PortfolioSummary:
        return self.build_portfolio_summary()

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        symbol = ticker.upper().strip()
        last_prices, _ = self._load_price_map([symbol])
        mid_price = last_prices.get(symbol, Decimal("100.00"))
        meta = DEFAULT_TICKER_META.get(symbol)
        lot_size = meta.lot_size if meta else 1
        source = "moex_replay" if self._market_store is not None else "simulated"
        if self._market_store is not None and not self._market_store.get_latest_quotes_from_store(
            [symbol]
        ):
            source = "simulated"
        return build_simulated_orderbook(
            symbol,
            mid_price,
            depth=depth,
            lot_size=lot_size,
            source=source,
        )

    @staticmethod
    def _ensure_utc(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    @classmethod
    def _active_order_to_model(cls, row: PaperActiveOrder) -> ActiveOrder:
        symbol = row.ticker.upper()
        meta = DEFAULT_TICKER_META.get(symbol)
        return ActiveOrder(
            id=row.id,
            ticker=symbol,
            ticker_name=meta.name if meta else symbol,
            side=OrderSide(row.side),
            order_type=cast(OrderType, row.order_type),
            lots=row.lots,
            quantity=row.quantity,
            lot_size=row.lot_size,
            limit_price=q2(row.limit_price),
            reserved_cash_rub=q2(row.reserved_cash_rub),
            reserved_shares=row.reserved_shares,
            status=cast(ActiveOrderStatus, row.status),
            created_at=cls._ensure_utc(row.created_at),
            updated_at=cls._ensure_utc(row.updated_at),
            filled_at=cls._ensure_utc(row.filled_at) if row.filled_at is not None else None,
            cancelled_at=(
                cls._ensure_utc(row.cancelled_at) if row.cancelled_at is not None else None
            ),
            diff_id=row.diff_id,
        )

    def _reserved_sell_shares(self, session: Session, ticker: str) -> int:
        rows = (
            session.execute(
                select(PaperActiveOrder.reserved_shares).where(
                    PaperActiveOrder.account_id == self._account_id,
                    PaperActiveOrder.ticker == ticker.upper(),
                    PaperActiveOrder.side == OrderSide.SELL.value,
                    PaperActiveOrder.status == "ACTIVE",
                )
            )
            .scalars()
            .all()
        )
        return sum(int(qty) for qty in rows)

    def get_available_shares(self, ticker: str) -> int:
        """Return unreserved share quantity available for new SELL orders."""
        symbol = ticker.upper().strip()
        with self._session_factory() as session:
            pos = session.execute(
                select(PaperPosition).where(
                    PaperPosition.account_id == self._account_id,
                    PaperPosition.ticker == symbol,
                )
            ).scalar_one_or_none()
            if pos is None:
                return 0
            reserved = self._reserved_sell_shares(session, symbol)
            return max(0, pos.quantity - reserved)

    async def get_active_orders(self) -> list[ActiveOrder]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(PaperActiveOrder)
                    .where(
                        PaperActiveOrder.account_id == self._account_id,
                        PaperActiveOrder.status == "ACTIVE",
                    )
                    .order_by(PaperActiveOrder.created_at.desc(), PaperActiveOrder.id.desc())
                )
                .scalars()
                .all()
            )
            return [self._active_order_to_model(r) for r in rows]

    async def cancel_order(self, order_id: str) -> ActiveOrder | None:
        now = utc_now()
        with self._session_factory() as session:
            row = session.execute(
                select(PaperActiveOrder).where(
                    PaperActiveOrder.id == order_id,
                    PaperActiveOrder.account_id == self._account_id,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            if row.status != "ACTIVE":
                raise BrokerError(
                    f"Заявка {order_id} не может быть отменена (статус: {row.status})."
                )
            account = session.get(PaperAccount, self._account_id)
            if account is not None and row.side == OrderSide.BUY.value:
                account.cash_rub = q2(account.cash_rub + row.reserved_cash_rub)
                account.updated_at = now
            row.status = "CANCELLED"
            row.cancelled_at = now
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return self._active_order_to_model(row)

    async def cancel_all_orders(self) -> int:
        now = utc_now()
        cancelled_db = 0
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(PaperActiveOrder).where(
                        PaperActiveOrder.account_id == self._account_id,
                        PaperActiveOrder.status == "ACTIVE",
                    )
                )
                .scalars()
                .all()
            )
            account = session.get(PaperAccount, self._account_id)
            for row in rows:
                if account is not None and row.side == OrderSide.BUY.value:
                    account.cash_rub = q2(account.cash_rub + row.reserved_cash_rub)
                row.status = "CANCELLED"
                row.cancelled_at = now
                row.updated_at = now
                cancelled_db += 1
            if account is not None and cancelled_db > 0:
                account.updated_at = now
            session.commit()

        count = cancelled_db + len(self._pending_orders)
        self._pending_orders.clear()
        return count

    def check_and_fill_limit_orders(self, ticker: str, price: Decimal) -> list[OrderUpdateEvent]:
        """Auto-fill any ACTIVE paper limit orders for ``ticker`` touched/crossed by ``price``."""
        symbol = ticker.upper().strip()
        if not symbol or price <= ZERO:
            return []
        tick_price = q2(price)
        now = utc_now()
        events: list[OrderUpdateEvent] = []

        with self._session_factory() as session:
            if self._is_trading_halted(session):
                return []

            rows = (
                session.execute(
                    select(PaperActiveOrder)
                    .where(
                        PaperActiveOrder.account_id == self._account_id,
                        PaperActiveOrder.ticker == symbol,
                        PaperActiveOrder.status == "ACTIVE",
                    )
                    .order_by(PaperActiveOrder.created_at.asc(), PaperActiveOrder.id.asc())
                )
                .scalars()
                .all()
            )
            if not rows:
                return []

            account = session.get(PaperAccount, self._account_id)
            if account is None:
                return []

            for row in rows:
                side = OrderSide(row.side)
                limit_px = q2(row.limit_price)
                triggered = (side == OrderSide.BUY and tick_price <= limit_px) or (
                    side == OrderSide.SELL and tick_price >= limit_px
                )
                if not triggered:
                    continue

                fill_price = limit_px
                notional = q2(fill_price * Decimal(row.quantity))
                comm_rate = self._commission_rate_for_ticker(
                    session, symbol, account.commission_rate_pct
                )
                commission = compute_commission(notional, comm_rate)
                short_allowed = self._is_short_allowed(symbol)

                pos = session.execute(
                    select(PaperPosition).where(
                        PaperPosition.account_id == self._account_id,
                        PaperPosition.ticker == symbol,
                    )
                ).scalar_one_or_none()

                realized_pnl: Decimal | None = None
                if side == OrderSide.BUY:
                    # Release reserved cash before unified cash debit.
                    account.cash_rub = q2(account.cash_rub + row.reserved_cash_rub)
                    try:
                        realized_pnl = self._apply_fill_to_position(
                            session,
                            account_id=self._account_id,
                            account=account,
                            pos=pos,
                            symbol=symbol,
                            lot_size=row.lot_size,
                            side=side,
                            quantity=row.quantity,
                            fill_price=fill_price,
                            notional=notional,
                            commission=commission,
                            short_allowed=short_allowed,
                            already_reserved_sell=0,
                            now=now,
                        )
                    except BrokerError:
                        # Restore reserve and cancel order.
                        account.cash_rub = q2(account.cash_rub - row.reserved_cash_rub)
                        row.status = "CANCELLED"
                        row.cancelled_at = now
                        row.updated_at = now
                        events.append(
                            OrderUpdateEvent(
                                event="CANCELLED",
                                order_id=row.id,
                                ticker=symbol,
                                side=side,
                                order_type="LIMIT",
                                lots=row.lots,
                                quantity=row.quantity,
                                price=fill_price,
                                status="CANCELLED",
                                ts=now,
                                message=(
                                    f"Лимитная покупка {symbol} отменена: недостаточно средств."
                                ),
                            )
                        )
                        continue
                else:
                    if row.reserved_cash_rub > ZERO:
                        account.cash_rub = q2(account.cash_rub + row.reserved_cash_rub)
                    if (pos is None or pos.quantity < row.quantity) and not short_allowed:
                        row.status = "CANCELLED"
                        row.cancelled_at = now
                        row.updated_at = now
                        events.append(
                            OrderUpdateEvent(
                                event="CANCELLED",
                                order_id=row.id,
                                ticker=symbol,
                                side=side,
                                order_type="LIMIT",
                                lots=row.lots,
                                quantity=row.quantity,
                                price=fill_price,
                                status="CANCELLED",
                                ts=now,
                                message=(
                                    f"Лимитная продажа {symbol} отменена: недостаточно бумаг."
                                ),
                            )
                        )
                        continue
                    try:
                        realized_pnl = self._apply_fill_to_position(
                            session,
                            account_id=self._account_id,
                            account=account,
                            pos=pos,
                            symbol=symbol,
                            lot_size=row.lot_size,
                            side=side,
                            quantity=row.quantity,
                            fill_price=fill_price,
                            notional=notional,
                            commission=commission,
                            short_allowed=short_allowed,
                            already_reserved_sell=0,
                            now=now,
                        )
                    except BrokerError:
                        if row.reserved_cash_rub > ZERO:
                            account.cash_rub = q2(account.cash_rub - row.reserved_cash_rub)
                        row.status = "CANCELLED"
                        row.cancelled_at = now
                        row.updated_at = now
                        events.append(
                            OrderUpdateEvent(
                                event="CANCELLED",
                                order_id=row.id,
                                ticker=symbol,
                                side=side,
                                order_type="LIMIT",
                                lots=row.lots,
                                quantity=row.quantity,
                                price=fill_price,
                                status="CANCELLED",
                                ts=now,
                                message=(
                                    f"Лимитная продажа {symbol} отменена: "
                                    "недостаточно средств/бумаг."
                                ),
                            )
                        )
                        continue

                row.status = "FILLED"
                row.filled_at = now
                row.updated_at = now
                account.updated_at = now
                session.add(
                    PaperTrade(
                        account_id=self._account_id,
                        ticker=symbol,
                        side=side.value,
                        quantity=row.quantity,
                        price=fill_price,
                        commission_rub=commission,
                        realized_pnl_rub=realized_pnl,
                        executed_at=now,
                    )
                )
                events.append(
                    OrderUpdateEvent(
                        event="FILLED",
                        order_id=row.id,
                        ticker=symbol,
                        side=side,
                        order_type="LIMIT",
                        lots=row.lots,
                        quantity=row.quantity,
                        price=fill_price,
                        status="FILLED",
                        ts=now,
                        message=(
                            f"Исполнена лимитная заявка {side.value.upper()} {symbol} "
                            f"({row.lots} лот. по {fill_price} ₽)."
                        ),
                    )
                )

            if events:
                session.commit()
        return events

    async def place_order(self, order: OrderRequest) -> OrderResult:
        symbol = order.ticker.upper().strip()
        meta = DEFAULT_TICKER_META.get(symbol)
        if meta is None or meta.is_index:
            raise BrokerError(f"Инструмент {symbol} недоступен для бумажных заявок.")
        if order.lots <= 0:
            raise BrokerError("Количество лотов должно быть положительным.")

        last_prices, _ = self._load_price_map([symbol])
        market_price = last_prices.get(symbol)
        quantity = order.lots * meta.lot_size
        now = utc_now()

        is_limit = order.order_type == "LIMIT"
        limit_px: Decimal | None = None
        if is_limit:
            raw_limit = order.limit_price if order.limit_price is not None else order.price
            if raw_limit is None or raw_limit <= ZERO:
                raise BrokerError(
                    "Для лимитной заявки (LIMIT) необходимо указать положительную цену limit_price."
                )
            limit_px = q2(raw_limit)
            # Determine if crossing the spread vs passive resting order.
            is_crossing = bool(
                market_price is not None
                and market_price > ZERO
                and (
                    (order.side == OrderSide.BUY and limit_px >= market_price)
                    or (order.side == OrderSide.SELL and limit_px <= market_price)
                )
            )

            if not is_crossing:
                notional = q2(limit_px * Decimal(quantity))
                with self._session_factory() as session:
                    if self._is_trading_halted(session):
                        raise BrokerError("Торги остановлены (Kill Switch активен).")

                    account = session.get(PaperAccount, self._account_id)
                    if account is None:
                        account = self._seed_account_locked(session)

                    comm_rate = self._commission_rate_for_ticker(
                        session, symbol, account.commission_rate_pct
                    )
                    commission = compute_commission(notional, comm_rate)
                    short_allowed = self._is_short_allowed(symbol)
                    reserved_cash = ZERO
                    reserved_shares = 0

                    if order.side == OrderSide.BUY:
                        reserved_cash = q2(notional + commission)
                        if account.cash_rub < reserved_cash:
                            raise BrokerError(
                                f"Недостаточно средств для резерва лимитной заявки: нужно "
                                f"{reserved_cash} ₽, доступно {account.cash_rub} ₽."
                            )
                        account.cash_rub = q2(account.cash_rub - reserved_cash)
                    else:
                        pos = session.execute(
                            select(PaperPosition).where(
                                PaperPosition.account_id == self._account_id,
                                PaperPosition.ticker == symbol,
                            )
                        ).scalar_one_or_none()
                        already_reserved = self._reserved_sell_shares(session, symbol)
                        owned_qty = max(0, pos.quantity) if pos is not None else 0
                        available = max(0, owned_qty - already_reserved)
                        if available < quantity:
                            if not short_allowed:
                                raise BrokerError(
                                    f"Недостаточно свободных бумаг {symbol} для лимитной продажи: "
                                    f"нужно {quantity}, доступно {available}."
                                )
                            open_short_qty = quantity - available
                            reserved_cash = q2(Decimal(open_short_qty) * limit_px + commission)
                            if account.cash_rub < reserved_cash:
                                raise BrokerError(
                                    f"Недостаточно средств для обеспечения лимитного шорта: "
                                    f"нужно {reserved_cash} ₽, доступно {account.cash_rub} ₽."
                                )
                            account.cash_rub = q2(account.cash_rub - reserved_cash)
                            reserved_shares = available
                        else:
                            reserved_shares = quantity

                    order_id = f"paper-lmt-{uuid.uuid4().hex[:10]}"
                    account.updated_at = now
                    session.add(
                        PaperActiveOrder(
                            id=order_id,
                            account_id=self._account_id,
                            ticker=symbol,
                            side=order.side.value,
                            order_type="LIMIT",
                            lots=order.lots,
                            quantity=quantity,
                            lot_size=meta.lot_size,
                            limit_price=limit_px,
                            reserved_cash_rub=reserved_cash,
                            reserved_shares=reserved_shares,
                            status="ACTIVE",
                            diff_id=order.diff_id,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    session.commit()

                return OrderResult(
                    order_id=order_id,
                    ticker=symbol,
                    side=order.side,
                    lots=order.lots,
                    quantity=quantity,
                    price=limit_px,
                    commission_rub=commission,
                    status="ACTIVE",
                    executed_at=now,
                )

            # Crossing LIMIT executes immediately at current market price (price improvement).
            exec_price = q2(market_price) if market_price is not None else limit_px
        else:
            raw_exec = order.price if order.price is not None else market_price
            if raw_exec is None or raw_exec <= ZERO:
                raise BrokerError(f"Не удалось определить цену для {symbol}.")
            exec_price = q2(raw_exec)

        notional = q2(exec_price * Decimal(quantity))

        with self._session_factory() as session:
            if self._is_trading_halted(session):
                raise BrokerError("Торги остановлены (Kill Switch активен).")

            account = session.get(PaperAccount, self._account_id)
            if account is None:
                account = self._seed_account_locked(session)

            comm_rate = self._commission_rate_for_ticker(
                session, symbol, account.commission_rate_pct
            )
            commission = compute_commission(notional, comm_rate)
            short_allowed = self._is_short_allowed(symbol)
            pos = session.execute(
                select(PaperPosition).where(
                    PaperPosition.account_id == self._account_id,
                    PaperPosition.ticker == symbol,
                )
            ).scalar_one_or_none()
            already_reserved = (
                self._reserved_sell_shares(session, symbol) if order.side == OrderSide.SELL else 0
            )
            realized_pnl = self._apply_fill_to_position(
                session,
                account_id=self._account_id,
                account=account,
                pos=pos,
                symbol=symbol,
                lot_size=meta.lot_size,
                side=order.side,
                quantity=quantity,
                fill_price=exec_price,
                notional=notional,
                commission=commission,
                short_allowed=short_allowed,
                already_reserved_sell=already_reserved,
                now=now,
            )

            account.updated_at = now
            session.add(
                PaperTrade(
                    account_id=self._account_id,
                    ticker=symbol,
                    side=order.side.value,
                    quantity=quantity,
                    price=exec_price,
                    commission_rub=commission,
                    realized_pnl_rub=realized_pnl,
                    executed_at=now,
                )
            )
            session.commit()

        return OrderResult(
            order_id=f"paper-{uuid.uuid4().hex[:12]}",
            ticker=symbol,
            side=order.side,
            lots=order.lots,
            quantity=quantity,
            price=exec_price,
            commission_rub=commission,
            status="FILLED",
            executed_at=now,
        )

    async def reset_account(self) -> PortfolioSummary:
        """Reset virtual account back to 1 000 000 RUB with starter blue-chip positions."""
        self._pending_orders.clear()
        with self._session_factory() as session:
            self._seed_account_locked(session)
            session.commit()
        return self.build_portfolio_summary()
