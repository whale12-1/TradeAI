"""SQLite-backed paper trading broker adapter with pure Decimal math."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal, cast

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import (
    BrokerAccount,
    BrokerError,
    BrokerStopOrder,
    MaxLotsView,
    OrderRequest,
    OrderResult,
    ReplaceOrderResult,
    StopOrderRequest,
    StopOrderResult,
)
from src.db.sqlite import (
    PaperAccount,
    PaperActiveOrder,
    PaperPosition,
    PaperTrade,
    RiskSetting,
    utc_now,
)
from src.domain.bonds import BondSnapshot, compute_clean_price_rub
from src.domain.instruments import InstrumentSpec, get_instrument_spec
from src.domain.margin_limits import MarginLimitsView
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
from src.domain.universe import DEFAULT_TICKER_META, get_ticker_meta
from src.market_data.bonds import build_fallback_bonds_catalog

if TYPE_CHECKING:
    from src.db.market_store import MarketStore

_MSK_TZ = timezone(timedelta(hours=3))
_TWO_DP_STEP = Decimal("0.01")


def _quantize_price(value: Decimal, step: Decimal) -> Decimal:
    """Quantize price to ``step`` (or 2 dp if step >= 0.01) without losing sub-kopeck ticks."""
    if step <= ZERO:
        return q2(value)
    if step < _TWO_DP_STEP:
        ticks = (value / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return (ticks * step).normalize() if ticks != ZERO else ZERO
    return q2(value)


DEFAULT_PAPER_ACCOUNT_ID = "paper-default"
DEFAULT_PAPER_ACCOUNT_NAME = "Бумажный счёт (1 000 000 ₽)"
DEFAULT_INITIAL_CASH_RUB = Decimal("1000000.00")
DEFAULT_COMMISSION_RATE_PCT = Decimal("0.05")
FUTURES_COMMISSION_RATE_PCT = Decimal("0.01")

# Used solely when DuckDB/Parquet candle store has not been seeded yet.
FALLBACK_PRICES: dict[str, Decimal] = {
    "LQDT": Decimal("2.1683"),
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
    "TSLAPERPA": Decimal("425.25"),
    "IMOEXF": Decimal("2850.00"),
    "CNYRUBF": Decimal("13.20"),
    "CRH7": Decimal("13.275"),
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
        seed_starter_positions: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._account_id = account_id
        self._initial_cash_rub = q2(initial_cash_rub)
        self._commission_rate_pct = commission_rate_pct
        self._seed_starter_positions = seed_starter_positions
        self._pending_orders: dict[str, OrderRequest] = {}
        self._stop_orders: dict[str, BrokerStopOrder] = {}
        self._stop_peaks: dict[str, Decimal] = {}
        self._ensure_seeded()

    @property
    def mode(self) -> BrokerMode:
        return BrokerMode.PAPER

    @property
    def account_id(self) -> str:
        return self._account_id

    async def get_accounts(self) -> list[BrokerAccount]:
        return [
            BrokerAccount(
                account_id=self._account_id,
                name=DEFAULT_PAPER_ACCOUNT_NAME,
                account_type="PAPER",
                status="OPEN",
                access_level="FULL_ACCESS",
                is_active=True,
            )
        ]

    async def select_account(self, account_id: str) -> BrokerAccount:
        # Paper has one isolated local account; selection is deliberately idempotent.
        return (await self.get_accounts())[0]

    async def get_margin_limits(self) -> MarginLimitsView:
        summary = self.build_portfolio_summary()
        with self._session_factory() as session:
            blocked_orders = (
                session.execute(
                    select(PaperActiveOrder.reserved_cash_rub).where(
                        PaperActiveOrder.account_id == self._account_id,
                        PaperActiveOrder.status == "ACTIVE",
                    )
                )
                .scalars()
                .all()
            )
        blocked_orders_rub = q2(sum(blocked_orders, ZERO))
        npr1 = q2(summary.total_equity_rub - summary.starting_margin_rub)
        npr2 = q2(summary.total_equity_rub - summary.minimal_margin_rub)
        ratio = (
            q2(summary.total_equity_rub / summary.starting_margin_rub)
            if summary.starting_margin_rub > ZERO
            else None
        )
        status: Literal["NORMAL", "CAUTION", "MARGIN_CALL", "UNAVAILABLE"]
        if npr2 < ZERO:
            status = "MARGIN_CALL"
        elif npr1 < ZERO:
            status = "CAUTION"
        else:
            status = "NORMAL"
        return MarginLimitsView(
            account_id=self._account_id,
            mode=BrokerMode.PAPER,
            as_of=summary.updated_at,
            source="paper",
            npr1_rub=npr1,
            npr2_rub=npr2,
            uds_pct=q2(ratio * HUNDRED) if ratio is not None else None,
            margin_sufficiency_ratio=ratio,
            margin_status=status,
            leverage_ratio=summary.leverage_ratio,
            cash_t0_rub=summary.cash_rub,
            cash_t1_rub=None,
            free_cash_rub=summary.cash_rub,
            blocked_go_rub=summary.starting_margin_rub,
            blocked_orders_rub=blocked_orders_rub,
            variation_margin_rub=summary.variation_margin_rub,
            data_issues=["CASH_T1_UNAVAILABLE"],
        )

    async def get_max_lots(
        self,
        ticker: str,
        price: Decimal | None,
        account_id: str | None = None,
    ) -> MaxLotsView:
        symbol = ticker.upper().strip()
        if account_id is not None and account_id != self._account_id:
            return MaxLotsView(ticker=symbol, account_id=account_id, data_status="unavailable")
        meta = get_ticker_meta(symbol)
        if meta is None or meta.is_index:
            return MaxLotsView(
                ticker=symbol, account_id=self._account_id, data_status="unavailable"
            )
        spec = get_instrument_spec(symbol)
        effective_price = price
        if effective_price is None:
            effective_price = self._load_price_map([symbol])[0].get(symbol)
        if effective_price is None or effective_price <= ZERO:
            return MaxLotsView(
                ticker=symbol, account_id=self._account_id, data_status="unavailable"
            )

        with self._session_factory() as session:
            account = session.get(PaperAccount, self._account_id)
            if account is None:
                return MaxLotsView(
                    ticker=symbol, account_id=self._account_id, data_status="unavailable"
                )
            position = session.execute(
                select(PaperPosition).where(
                    PaperPosition.account_id == self._account_id,
                    PaperPosition.ticker == symbol,
                )
            ).scalar_one_or_none()
            available_shares = max(
                0,
                (max(0, position.quantity) if position is not None else 0)
                - self._reserved_sell_shares(session, symbol),
            )
            max_sell = available_shares // max(spec.lot_size, 1)
            lot_notional = (
                self._settlement_notional(spec, effective_price, spec.lot_size)
                if spec.is_bond
                else effective_price * Decimal(spec.lot_size) * spec.point_value
            )
            if lot_notional <= ZERO:
                max_buy = 0
            else:
                estimated = int(
                    (account.cash_rub / lot_notional).quantize(Decimal("1"), rounding=ROUND_FLOOR)
                )
                max_buy = max(0, estimated)
                while max_buy > 0:
                    notional = q2(lot_notional * Decimal(max_buy))
                    commission = self._compute_leg_commission(
                        session, spec, notional, max_buy, account.commission_rate_pct
                    )
                    if q2(notional + commission) <= account.cash_rub:
                        break
                    max_buy -= 1

            margin_buy: int | None = None
            margin_sell: int | None = None
            if self._is_short_allowed(symbol):
                margin_sell = max_buy
            if (
                spec.asset_class == "forts_futures"
                and spec.initial_margin_rub is not None
                and spec.initial_margin_rub > ZERO
            ):
                margin_lots = int(
                    (account.cash_rub / spec.initial_margin_rub).quantize(
                        Decimal("1"), rounding=ROUND_FLOOR
                    )
                )
                margin_buy = max(0, margin_lots)
                margin_sell = max(0, margin_lots)

        return MaxLotsView(
            ticker=symbol,
            account_id=self._account_id,
            max_buy_lots=max_buy,
            max_sell_lots=max_sell,
            max_buy_margin_lots=margin_buy,
            max_sell_margin_lots=margin_sell,
            data_status="ok",
        )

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
            if sym not in last_prices and get_instrument_spec(sym).is_bond:
                last_prices[sym] = self._bond_snapshot(sym).price_pct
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

        if not self._seed_starter_positions:
            account.cash_rub = self._initial_cash_rub
            return account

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

    _bond_lookup: Callable[[str], BondSnapshot | None] | None = None

    def set_bond_lookup(self, lookup: Callable[[str], BondSnapshot | None]) -> None:
        self._bond_lookup = lookup

    def _bond_snapshot(self, ticker: str) -> BondSnapshot:
        bond = (
            self._bond_lookup(ticker)
            if self._bond_lookup is not None
            else next((b for b in build_fallback_bonds_catalog() if b.secid == ticker), None)
        )
        if bond is None:
            raise BrokerError(f"Missing paper bond settlement data for {ticker}")
        return bond

    def _settlement_notional(self, spec: InstrumentSpec, price: Decimal, quantity: int) -> Decimal:
        if spec.is_bond:
            bond = self._bond_snapshot(spec.ticker)
            return q2(compute_clean_price_rub(price, bond.face_value_rub) * quantity) + q2(
                bond.accrued_interest_rub * quantity
            )
        return q2(price * Decimal(quantity) * spec.point_value)

    def _compute_leg_commission(
        self,
        session: Session,
        spec: InstrumentSpec,
        notional: Decimal,
        lots: int,
        account_rate: Decimal,
    ) -> Decimal:
        if spec.fee_model == "fixed_rub_per_contract" or spec.asset_class == "neo_perp":
            return spec.leg_commission_rub(notional, lots)
        comm_rate = self._commission_rate_for_ticker(session, spec.ticker, account_rate)
        return compute_commission(notional, comm_rate)

    def _realized_pnl_today_msk(
        self,
        session: Session,
        now_utc: datetime | None = None,
    ) -> Decimal:
        """Sum realized P&L of trades executed on the current MSK trading date."""
        ref_utc = self._ensure_utc(now_utc) if now_utc is not None else utc_now()
        today_msk = ref_utc.astimezone(_MSK_TZ).date()
        rows = session.execute(
            select(PaperTrade.realized_pnl_rub, PaperTrade.executed_at).where(
                PaperTrade.account_id == self._account_id,
                PaperTrade.realized_pnl_rub.is_not(None),
            )
        ).all()
        total = ZERO
        for pnl_val, exec_at in rows:
            if pnl_val is None or exec_at is None:
                continue
            if self._ensure_utc(exec_at).astimezone(_MSK_TZ).date() == today_msk:
                total += Decimal(pnl_val)
        return q2(total)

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
        point_value: Decimal = Decimal("1"),
        price_step: Decimal = _TWO_DP_STEP,
    ) -> Decimal | None:
        """Apply fill to long/short position with locked short collateral and point_value."""
        realized_pnl: Decimal | None = None
        if side == OrderSide.BUY:
            if pos is None or pos.quantity >= 0:
                total_debit = q2(notional + commission)
                if account.cash_rub < total_debit:
                    raise BrokerError(
                        f"Недостаточно средств: нужно {total_debit} ₽, "
                        f"доступно {account.cash_rub} ₽."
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
                else:
                    new_qty = pos.quantity + quantity
                    total_cost_quote = Decimal(pos.quantity) * pos.avg_price + (
                        Decimal(quantity) * fill_price
                    )
                    pos.quantity = new_qty
                    pos.avg_price = _quantize_price(total_cost_quote / Decimal(new_qty), price_step)
                    pos.updated_at = now
            else:
                # Covering a short position (possibly flipping to long).
                short_qty = abs(pos.quantity)
                close_qty = min(quantity, short_qty)
                open_long_qty = quantity - close_qty
                released_collateral = q2(Decimal(close_qty) * pos.avg_price * point_value)
                gross_realized = q2((pos.avg_price - fill_price) * Decimal(close_qty) * point_value)
                realized_pnl = q2(gross_realized - commission)
                open_long_notional = (
                    q2(Decimal(open_long_qty) * fill_price * point_value)
                    if open_long_qty > 0
                    else ZERO
                )
                new_cash = q2(
                    account.cash_rub
                    + released_collateral
                    + gross_realized
                    - open_long_notional
                    - commission
                )
                if open_long_qty > 0 and new_cash < ZERO:
                    raise BrokerError(
                        f"Недостаточно средств для разворота в лонг {symbol}: "
                        f"дефицит {abs(new_cash)} ₽."
                    )
                account.cash_rub = new_cash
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
                close_proceeds = (
                    notional
                    if close_qty == quantity
                    else q2(Decimal(close_qty) * fill_price * point_value)
                )
                open_short_collateral = (
                    q2(Decimal(open_short_qty) * fill_price * point_value)
                    if open_short_qty > 0
                    else ZERO
                )
                new_cash = q2(
                    account.cash_rub + close_proceeds - open_short_collateral - commission
                )
                if open_short_qty > 0 and new_cash < ZERO:
                    raise BrokerError(
                        f"Недостаточно средств для шорта {symbol}: нужно "
                        f"{q2(open_short_collateral + commission)} ₽, "
                        f"доступно {q2(account.cash_rub + close_proceeds)} ₽."
                    )
                realized_pnl = q2(
                    (fill_price - pos.avg_price) * Decimal(close_qty) * point_value - commission
                )
                account.cash_rub = new_cash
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
                # Lock collateral out of free cash so shorts cannot pyramid infinitely.
                account.cash_rub = q2(account.cash_rub - required_margin)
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
                    total_cost_quote = Decimal(prev_abs) * pos.avg_price + (
                        Decimal(quantity) * fill_price
                    )
                    pos.quantity = -new_abs
                    pos.avg_price = _quantize_price(total_cost_quote / Decimal(new_abs), price_step)
                    pos.updated_at = now
        return realized_pnl

    def build_portfolio_summary(
        self,
        *,
        price_overrides: dict[str, Decimal] | None = None,
        prev_close_overrides: dict[str, Decimal] | None = None,
        trading_halted_override: bool | None = None,
        now_utc: datetime | None = None,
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
            realized_daily_pnl = self._realized_pnl_today_msk(session, now_utc=now_utc)
            cash_rub = q2(account.cash_rub)
            commission_rate = account.commission_rate_pct
            acc_name = account.name

        tickers = [r.ticker for r in rows]
        store_last, store_prev = self._load_price_map(tickers) if tickers else ({}, {})

        positions: list[Position] = []
        positions_value = ZERO
        positions_equity_total = ZERO
        gross_exposure = ZERO
        starting_margin_rub = ZERO
        variation_margin_rub = ZERO
        unrealized_total = ZERO
        daily_total = realized_daily_pnl

        for row in rows:
            sym = row.ticker.upper()
            meta = DEFAULT_TICKER_META.get(sym)
            spec = get_instrument_spec(sym)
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
                point_value=spec.point_value,
            )
            lots = row.quantity // max(row.lot_size, 1)
            if mv is not None:
                positions_value += mv
                gross_exposure += abs(mv)
                if row.quantity >= 0:
                    positions_equity_total += mv
                else:
                    locked_collateral = q2(
                        Decimal(abs(row.quantity)) * row.avg_price * spec.point_value
                    )
                    positions_equity_total += locked_collateral + (unrl_pnl or ZERO)
            if spec.asset_class in {"forts_futures", "neo_perp"}:
                abs_lots = max(abs(lots), 1 if row.quantity != 0 else 0)
                if spec.initial_margin_rub and spec.initial_margin_rub > ZERO:
                    starting_margin_rub += spec.initial_margin_rub * Decimal(abs_lots)
                elif mv is not None:
                    starting_margin_rub += abs(mv) * Decimal("0.15")
                if unrl_pnl is not None:
                    variation_margin_rub += unrl_pnl
            elif row.quantity < 0:
                short_ref = (
                    abs(mv)
                    if mv is not None
                    else (Decimal(abs(row.quantity)) * row.avg_price * spec.point_value)
                )
                starting_margin_rub += short_ref
            if unrl_pnl is not None:
                unrealized_total += unrl_pnl
            if daily_pnl is not None:
                daily_total += daily_pnl
            positions.append(
                Position(
                    ticker=sym,
                    name=meta.name if meta else sym,
                    quantity=row.quantity,
                    lots=lots,
                    lot_size=row.lot_size,
                    avg_price=_quantize_price(row.avg_price, spec.price_step),
                    last_price=(
                        _quantize_price(last_price, spec.price_step)
                        if last_price is not None
                        else None
                    ),
                    market_value=mv,
                    unrealized_pnl=unrl_pnl,
                    unrealized_pnl_pct=unrl_pct,
                    daily_pnl=daily_pnl,
                )
            )

        positions_value = q2(positions_value)
        total_equity = q2(cash_rub + positions_equity_total)
        starting_margin_rub = q2(starting_margin_rub)
        minimal_margin_rub = q2(starting_margin_rub * Decimal("0.5"))
        free_margin_rub = q2(total_equity - starting_margin_rub)
        leverage_ratio = (
            q2(gross_exposure / total_equity)
            if total_equity > ZERO and gross_exposure > ZERO
            else ZERO
        )
        variation_margin_rub = q2(variation_margin_rub)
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
            liquid_portfolio_rub=total_equity,
            starting_margin_rub=starting_margin_rub,
            minimal_margin_rub=minimal_margin_rub,
            free_margin_rub=free_margin_rub,
            leverage_ratio=leverage_ratio,
            variation_margin_rub=variation_margin_rub,
            accrued_interest_rub=ZERO,
            margin_enabled=starting_margin_rub > ZERO,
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
            if account is not None and row.reserved_cash_rub > ZERO:
                account.cash_rub = q2(account.cash_rub + row.reserved_cash_rub)
                account.updated_at = now
            row.status = "CANCELLED"
            row.cancelled_at = now
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return self._active_order_to_model(row)

    async def update_order_price(self, order_id: str, new_price: Decimal) -> ActiveOrder | None:
        """Atomically move an ACTIVE paper LIMIT order to ``new_price`` adjusting cash reserve."""
        if new_price <= ZERO:
            raise BrokerError("Новая цена заявки должна быть больше нуля.")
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
                    f"Заявка {order_id} не может быть изменена (статус: {row.status})."
                )
            spec = get_instrument_spec(row.ticker)
            snapped = _quantize_price(new_price, spec.price_step)
            if snapped <= ZERO:
                raise BrokerError("Цена после округления к шагу цены должна быть больше нуля.")

            if row.side == OrderSide.BUY.value:
                account = session.get(PaperAccount, self._account_id)
                if account is None:
                    raise BrokerError("Виртуальный счёт Paper не найден.")
                new_notional = self._settlement_notional(spec, snapped, row.quantity)
                new_comm = (
                    self._compute_leg_commission(
                        session, spec, new_notional, row.lots, account.commission_rate_pct
                    )
                    if spec.is_bond
                    else spec.leg_commission_rub(new_notional, row.lots)
                )
                new_reserved = q2(new_notional + new_comm)
                delta = q2(new_reserved - row.reserved_cash_rub)
                if delta > account.cash_rub:
                    raise BrokerError(
                        f"Недостаточно средств для переноса BUY-заявки: требуется дополнительно "
                        f"{format(delta, 'f')} ₽, доступно {format(account.cash_rub, 'f')} ₽."
                    )
                account.cash_rub = q2(account.cash_rub - delta)
                account.updated_at = now
                row.reserved_cash_rub = new_reserved

            row.limit_price = snapped
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return self._active_order_to_model(row)

    async def replace_order(
        self,
        order_id: str,
        *,
        new_price: Decimal,
        new_quantity: int,
        idempotency_key: str,
    ) -> ReplaceOrderResult | None:
        """Atomically replace price/quantity without releasing the old reservation first."""
        _ = idempotency_key
        if new_price <= ZERO or new_quantity <= 0:
            raise BrokerError("Цена и количество заявки должны быть больше нуля.")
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
            if row.status != "ACTIVE" or row.order_type != "LIMIT":
                raise BrokerError(f"Заявка {order_id} не является активной LIMIT-заявкой.")
            if new_quantity % row.lot_size != 0:
                raise BrokerError("Количество должно быть кратно размеру лота.")
            spec = get_instrument_spec(row.ticker)
            snapped = _quantize_price(new_price, spec.price_step)
            if snapped != new_price:
                raise BrokerError("Цена должна соответствовать шагу цены инструмента.")
            new_lots = new_quantity // row.lot_size
            account = session.get(PaperAccount, self._account_id)
            if account is None:
                raise BrokerError("Виртуальный счёт Paper не найден.")
            if row.side == OrderSide.BUY.value:
                new_notional = self._settlement_notional(spec, snapped, new_quantity)
                fee = (
                    self._compute_leg_commission(
                        session, spec, new_notional, new_lots, account.commission_rate_pct
                    )
                    if spec.is_bond
                    else spec.leg_commission_rub(new_notional, new_lots)
                )
                new_reserved = q2(new_notional + fee)
                delta = q2(new_reserved - row.reserved_cash_rub)
                if delta > account.cash_rub:
                    raise BrokerError("Недостаточно свободных средств для изменения заявки.")
                account.cash_rub = q2(account.cash_rub - delta)
                row.reserved_cash_rub = new_reserved
            else:
                position = session.execute(
                    select(PaperPosition).where(
                        PaperPosition.account_id == self._account_id,
                        PaperPosition.ticker == row.ticker,
                    )
                ).scalar_one_or_none()
                held = position.quantity if position is not None else 0
                other_reserved = (
                    self._reserved_sell_shares(session, row.ticker) - row.reserved_shares
                )
                if new_quantity > max(0, held - other_reserved):
                    raise BrokerError("Недостаточно свободных бумаг для изменения заявки.")
                row.reserved_shares = new_quantity
            row.limit_price = snapped
            row.quantity = new_quantity
            row.lots = new_lots
            row.updated_at = now
            account.updated_at = now
            session.commit()
            session.refresh(row)
            return ReplaceOrderResult(
                previous_order_id=order_id, order=self._active_order_to_model(row)
            )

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
                if account is not None and row.reserved_cash_rub > ZERO:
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

    async def get_stop_orders(self) -> list[BrokerStopOrder]:
        return list(self._stop_orders.values())

    async def post_stop_order(self, order: StopOrderRequest) -> StopOrderResult:
        if order.lots <= 0 or order.stop_price <= ZERO:
            raise BrokerError("Стоп-цена и количество лотов должны быть положительными.")
        if order.trailing_indent is not None:
            if order.stop_order_type != "TAKE_PROFIT" or order.indent_type is None:
                raise BrokerError("Трейлинг поддерживается только для TAKE_PROFIT с indent_type.")
            if (
                order.trailing_indent <= ZERO
                or order.trailing_spread is None
                or order.trailing_spread < ZERO
            ):
                raise BrokerError("trailing_indent должен быть > 0, trailing_spread — >= 0.")
        symbol = order.ticker.upper().strip()
        spec = get_instrument_spec(symbol)
        stop_id = order.client_order_id or f"paper-stop-{uuid.uuid4().hex[:12]}"
        existing = self._stop_orders.get(stop_id)
        if existing is not None:
            return StopOrderResult(
                stop_order_id=existing.id,
                ticker=existing.ticker,
                side=existing.side,
                stop_order_type=existing.stop_order_type,
                lots=existing.lots,
                quantity=existing.quantity,
                stop_price=existing.stop_price,
                limit_price=existing.limit_price,
                trailing_indent=existing.trailing_indent,
                trailing_spread=existing.trailing_spread,
                indent_type=existing.indent_type,
                created_at=existing.created_at,
            )
        now = utc_now()
        stop = BrokerStopOrder(
            id=stop_id,
            ticker=symbol,
            side=order.side,
            stop_order_type=order.stop_order_type,
            lots=order.lots,
            quantity=order.lots * spec.lot_size,
            lot_size=spec.lot_size,
            stop_price=_quantize_price(order.stop_price, spec.price_step),
            limit_price=(
                _quantize_price(order.price, spec.price_step) if order.price is not None else None
            ),
            trailing_indent=order.trailing_indent,
            trailing_spread=order.trailing_spread,
            indent_type=order.indent_type,
            created_at=now,
        )
        self._stop_orders[stop_id] = stop
        self._stop_peaks[stop_id] = stop.stop_price
        return StopOrderResult(
            stop_order_id=stop.id,
            ticker=stop.ticker,
            side=stop.side,
            stop_order_type=stop.stop_order_type,
            lots=stop.lots,
            quantity=stop.quantity,
            stop_price=stop.stop_price,
            limit_price=stop.limit_price,
            trailing_indent=stop.trailing_indent,
            trailing_spread=stop.trailing_spread,
            indent_type=stop.indent_type,
            created_at=stop.created_at,
        )

    async def cancel_stop_order(self, stop_order_id: str) -> bool:
        if stop_order_id not in self._stop_orders:
            return False
        del self._stop_orders[stop_order_id]
        self._stop_peaks.pop(stop_order_id, None)
        return True

    async def cancel_all_stop_orders(self) -> int:
        count = len(self._stop_orders)
        self._stop_orders.clear()
        self._stop_peaks.clear()
        return count

    async def cancel_all_active_only(self) -> int:
        return await self.cancel_all_orders()

    async def evaluate_stop_orders(
        self, ticker: str, last_price: Decimal, *, now_utc: datetime | None = None
    ) -> list[OrderResult]:
        """Causally ratchet and execute paper broker-server stops on observed prices."""
        symbol = ticker.upper().strip()
        results: list[OrderResult] = []
        for stop_id, stop in list(self._stop_orders.items()):
            if stop.ticker != symbol:
                continue
            trigger = stop.stop_price
            if stop.trailing_indent is not None and stop.indent_type is not None:
                peak = self._stop_peaks.get(stop_id, last_price)
                favorable = last_price > peak if stop.side == OrderSide.SELL else last_price < peak
                if favorable:
                    peak = last_price
                    self._stop_peaks[stop_id] = peak
                offset = (
                    stop.trailing_indent
                    if stop.indent_type == "PRICE"
                    else peak * stop.trailing_indent / HUNDRED
                )
                trigger = peak - offset if stop.side == OrderSide.SELL else peak + offset
                stop.stop_price = _quantize_price(trigger, get_instrument_spec(symbol).price_step)
            crossed = (
                last_price <= trigger if stop.side == OrderSide.SELL else last_price >= trigger
            )
            if not crossed:
                continue
            cancelled = await self.cancel_stop_order(stop_id)
            if not cancelled:
                continue
            results.append(
                await self.place_order(
                    OrderRequest(
                        ticker=symbol,
                        side=stop.side,
                        lots=stop.lots,
                        order_type="MARKET",
                        client_order_id=f"{stop_id}:trigger",
                        reduce_only=True,
                        reference_price=last_price,
                        price=last_price,
                    ),
                    now_utc=now_utc,
                )
            )
        return results

    def check_and_fill_limit_orders(
        self,
        ticker: str,
        price: Decimal,
        *,
        bar_low: Decimal | None = None,
        bar_high: Decimal | None = None,
        now_utc: datetime | None = None,
    ) -> list[OrderUpdateEvent]:
        """Auto-fill ACTIVE paper limit orders strictly crossed by >= 1 ``price_step``."""
        symbol = ticker.upper().strip()
        if not symbol or price <= ZERO:
            return []
        spec = get_instrument_spec(symbol)
        step = spec.price_step
        tick_price = _quantize_price(price, step)
        buy_ref = (
            _quantize_price(bar_low, step) if bar_low is not None and bar_low > ZERO else tick_price
        )
        sell_ref = (
            _quantize_price(bar_high, step)
            if bar_high is not None and bar_high > ZERO
            else tick_price
        )
        now = self._ensure_utc(now_utc) if now_utc is not None else utc_now()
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
                limit_px = _quantize_price(Decimal(row.limit_price), step)
                # Conservative fill: price must cross strictly through limit by >= 1 price_step.
                triggered = (side == OrderSide.BUY and buy_ref <= (limit_px - step)) or (
                    side == OrderSide.SELL and sell_ref >= (limit_px + step)
                )
                if not triggered:
                    continue

                fill_price = limit_px
                notional = self._settlement_notional(spec, fill_price, row.quantity)
                commission = self._compute_leg_commission(
                    session, spec, notional, row.lots, account.commission_rate_pct
                )
                short_allowed = self._is_short_allowed(symbol)

                pos = session.execute(
                    select(PaperPosition).where(
                        PaperPosition.account_id == self._account_id,
                        PaperPosition.ticker == symbol,
                    )
                ).scalar_one_or_none()

                realized_pnl: Decimal | None = None
                if side == OrderSide.BUY:
                    # Release reserved cash before unified cash debit; on error, keep cash released.
                    if row.reserved_cash_rub > ZERO:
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
                            point_value=spec.point_value,
                            price_step=step,
                        )
                    except BrokerError:
                        # Order cancelled -> reserved cash remains returned to free cash!
                        row.status = "CANCELLED"
                        row.cancelled_at = now
                        row.updated_at = now
                        account.updated_at = now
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
                        account.updated_at = now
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
                            point_value=spec.point_value,
                            price_step=step,
                        )
                    except BrokerError:
                        # Order cancelled -> reserved cash remains returned to free cash!
                        row.status = "CANCELLED"
                        row.cancelled_at = now
                        row.updated_at = now
                        account.updated_at = now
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

    async def place_order(
        self,
        order: OrderRequest,
        *,
        market_price_override: Decimal | None = None,
        now_utc: datetime | None = None,
    ) -> OrderResult:
        symbol = order.ticker.upper().strip()
        meta = get_ticker_meta(symbol)
        if meta is None or meta.is_index:
            raise BrokerError(f"Инструмент {symbol} недоступен для бумажных заявок.")
        if order.lots <= 0:
            raise BrokerError("Количество лотов должно быть положительным.")

        spec = get_instrument_spec(symbol)
        step = spec.price_step
        if market_price_override is not None and market_price_override > ZERO:
            market_price: Decimal | None = market_price_override
        else:
            last_prices, _ = self._load_price_map([symbol])
            market_price = last_prices.get(symbol)
        quantity = order.lots * spec.lot_size
        now = self._ensure_utc(now_utc) if now_utc is not None else utc_now()
        idempotency_key = (order.client_order_id or order.diff_id or "").strip() or None

        is_limit = order.order_type == "LIMIT"
        limit_px: Decimal | None = None
        if is_limit:
            raw_limit = order.limit_price if order.limit_price is not None else order.price
            if raw_limit is None or raw_limit <= ZERO:
                raise BrokerError(
                    "Для лимитной заявки (LIMIT) необходимо указать положительную цену limit_price."
                )
            limit_px = _quantize_price(raw_limit, step)
            # Determine if crossing the spread vs passive resting order.
            is_crossing = bool(
                market_price is not None
                and market_price > ZERO
                and (
                    (order.side == OrderSide.BUY and limit_px >= market_price)
                    or (order.side == OrderSide.SELL and limit_px <= market_price)
                )
            )

            if order.time_in_force == "POST_ONLY" and is_crossing:
                raise BrokerError("POST_ONLY заявка пересекает текущий спред.")
            if order.time_in_force in ("IOC", "FOK") and not is_crossing:
                return OrderResult(
                    order_id=f"paper-cancel-{uuid.uuid4().hex[:10]}",
                    ticker=symbol,
                    side=order.side,
                    lots=order.lots,
                    quantity=quantity,
                    price=limit_px,
                    commission_rub=ZERO,
                    status="CANCELLED",
                    executed_at=now,
                )

            if not is_crossing:
                notional = self._settlement_notional(spec, limit_px, quantity)
                with self._session_factory() as session:
                    if idempotency_key is not None:
                        existing_lmt = session.execute(
                            select(PaperActiveOrder).where(
                                PaperActiveOrder.account_id == self._account_id,
                                PaperActiveOrder.diff_id == idempotency_key,
                            )
                        ).scalar_one_or_none()
                        if existing_lmt is not None:
                            return OrderResult(
                                order_id=existing_lmt.id,
                                ticker=existing_lmt.ticker,
                                side=OrderSide(existing_lmt.side),
                                lots=existing_lmt.lots,
                                quantity=existing_lmt.quantity,
                                price=_quantize_price(Decimal(existing_lmt.limit_price), step),
                                commission_rub=ZERO,
                                status=existing_lmt.status,
                                executed_at=self._ensure_utc(existing_lmt.created_at),
                            )

                    if self._is_trading_halted(session):
                        raise BrokerError("Торги остановлены (Kill Switch активен).")

                    account = session.get(PaperAccount, self._account_id)
                    if account is None:
                        account = self._seed_account_locked(session)

                    commission = self._compute_leg_commission(
                        session, spec, notional, order.lots, account.commission_rate_pct
                    )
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
                            reserved_cash = q2(
                                Decimal(open_short_qty) * limit_px * spec.point_value + commission
                            )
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
                            lot_size=spec.lot_size,
                            limit_price=limit_px,
                            reserved_cash_rub=reserved_cash,
                            reserved_shares=reserved_shares,
                            status="ACTIVE",
                            diff_id=idempotency_key,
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
            exec_price = (
                _quantize_price(market_price, step) if market_price is not None else limit_px
            )
        else:
            if order.time_in_force == "POST_ONLY":
                raise BrokerError("POST_ONLY поддерживается только для LIMIT-заявок.")
            raw_exec = order.price if order.price is not None else market_price
            if raw_exec is None or raw_exec <= ZERO:
                raise BrokerError(f"Не удалось определить цену для {symbol}.")
            exec_price = _quantize_price(raw_exec, step)

        notional = self._settlement_notional(spec, exec_price, quantity)

        with self._session_factory() as session:
            if self._is_trading_halted(session):
                raise BrokerError("Торги остановлены (Kill Switch активен).")

            account = session.get(PaperAccount, self._account_id)
            if account is None:
                account = self._seed_account_locked(session)

            commission = self._compute_leg_commission(
                session, spec, notional, order.lots, account.commission_rate_pct
            )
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
                lot_size=spec.lot_size,
                side=order.side,
                quantity=quantity,
                fill_price=exec_price,
                notional=notional,
                commission=commission,
                short_allowed=short_allowed,
                already_reserved_sell=already_reserved,
                now=now,
                point_value=spec.point_value,
                price_step=step,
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
