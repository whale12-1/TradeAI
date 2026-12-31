"""Application orchestration service for market data, brokers, risk, and WS ticks."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import (
    BrokerAccount,
    BrokerAdapter,
    BrokerAuthError,
    BrokerConnectionInfo,
    BrokerError,
    ReadOnlyBrokerError,
)
from src.brokers.paper import (
    DEFAULT_PAPER_ACCOUNT_ID,
    DEFAULT_PAPER_ACCOUNT_NAME,
    FALLBACK_PRICES,
    PaperBrokerAdapter,
    _price_tick_size,
    build_simulated_orderbook,
)
from src.brokers.tinvest import TInvestAdapter
from src.brokers.tinvest_stream import TInvestPushStream
from src.core.config import Settings
from src.core.logging import mask_token, redact_secrets
from src.core.vault import TokenVault, vault_key_for_mode
from src.db.market_store import MarketStore
from src.db.sqlite import BrokerProfile, RiskAuditEvent, RiskSetting, utc_now
from src.domain.bonds import BondSnapshot
from src.domain.instruments import get_instrument_spec
from src.domain.margin_limits import MarginLimitsView
from src.domain.microstructure import (
    ClusterResponse,
    MicrostructureSnapshot,
    TapePrintAnalytics,
    analyze_microstructure,
    build_price_clusters,
    enrich_tape_prints,
)
from src.domain.models import (
    ZERO,
    ActiveOrder,
    BrokerMode,
    Candle,
    Orderbook,
    OrderPushEvent,
    OrderUpdateEvent,
    PortfolioSummary,
    Quote,
    TapePrint,
    Timeframe,
    compute_change,
    q2,
)
from src.domain.risk_engine import MoexSessionStatus, classify_moex_session
from src.domain.universe import ALL_UNIVERSE_TICKERS, DEFAULT_TICKER_META, get_ticker_meta
from src.market_data.moex import MoexIssClient

logger = logging.getLogger(__name__)

_MODE_LABELS: dict[BrokerMode, str] = {
    BrokerMode.PAPER: "Paper (виртуальный счёт)",
    BrokerMode.TINVEST_SANDBOX: "T-Invest Sandbox",
    BrokerMode.TINVEST_READONLY: "T-Invest Read-Only",
    BrokerMode.TINVEST_LIVE: "T-Invest LIVE (реальные деньги)",
}

_MICRO_TICK_OFFSETS_BPS: tuple[Decimal, ...] = (
    Decimal("0"),
    Decimal("2"),
    Decimal("-1"),
    Decimal("3"),
    Decimal("1"),
    Decimal("-2"),
    Decimal("4"),
    Decimal("0"),
    Decimal("-3"),
    Decimal("1"),
)
_TEN_THOUSAND = Decimal("10000")
_LIVE_QUOTE_TTL_SEC = 15.0
_STALE_FEED_THRESHOLD_SEC = 30.0
_TAPE_MAX_LEN = 30
_SESSION_TAPE_MAX_LEN = 2_000
_MAX_TICKER_CACHE_SIZE = 256


def _bounded_set(
    cache: dict[str, Any], key: str, value: Any, max_size: int = _MAX_TICKER_CACHE_SIZE
) -> None:
    """Insert into dict with FIFO eviction when capacity is exceeded."""
    if key in cache:
        cache[key] = value
        return
    if len(cache) >= max_size:
        oldest_key = next(iter(cache), None)
        if oldest_key is not None:
            cache.pop(oldest_key, None)
    cache[key] = value


class MarketStreamProvider(Protocol):
    """Unified streaming/polling provider for orderbook, tape, last prices, and active orders."""

    async def fetch_orderbook(self, ticker: str, depth: int = 10) -> Orderbook: ...

    async def fetch_tape(self, ticker: str, limit: int = _TAPE_MAX_LEN) -> list[TapePrint]: ...

    async def fetch_active_orders(self) -> list[ActiveOrder]: ...

    async def fetch_last_prices(self, tickers: list[str]) -> dict[str, Decimal]: ...


def _make_simulated_print(
    ticker: str,
    base_price: Decimal,
    lot_size: int,
    seed: int,
    ts: datetime,
) -> TapePrint:
    """Create a deterministic, realistic anonymized micro-print around ``base_price``."""
    safe_base = base_price if base_price > ZERO else Decimal("100.00")
    tick = _price_tick_size(safe_base)
    digest = hashlib.blake2b(f"{ticker}:tape:{seed}".encode(), digest_size=6).digest()
    raw_dir = digest[0]
    raw_offset = (digest[1] % 5) - 2  # -2 .. +2 ticks
    raw_lots_bucket = int.from_bytes(digest[2:4], "big") % 100
    raw_lots_extra = int.from_bytes(digest[4:6], "big")

    side: Literal["BUY", "SELL"] = "BUY" if (raw_dir % 2 == 0) else "SELL"
    price = q2(safe_base + tick * Decimal(raw_offset))
    if price <= ZERO:
        price = safe_base

    if raw_lots_bucket < 65:
        lots = 1 + (raw_lots_extra % 12)
    elif raw_lots_bucket < 90:
        lots = 15 + (raw_lots_extra % 60)
    else:
        lots = 80 + (raw_lots_extra % 250)

    from src.domain.instruments import get_instrument_spec

    spec = get_instrument_spec(ticker)
    notional = q2(price * Decimal(lots * max(lot_size, 1)) * spec.point_value)
    return TapePrint(
        ts=ts,
        price=price,
        lots=lots,
        side=side,
        notional_rub=notional,
    )


class PaperMarketStreamProvider:
    """Paper-mode stream provider generating realistic MOEX micro-prints and orderbooks."""

    def __init__(self, paper: PaperBrokerAdapter) -> None:
        self._paper = paper
        self._tapes: dict[str, deque[TapePrint]] = {}
        self._session_cvd_lots: dict[str, int] = {}
        self._session_cvd_rub: dict[str, Decimal] = {}
        self._tape_seq: int = 0

    def _accumulate_cvd(self, symbol: str, pr: TapePrint) -> None:
        prev_lots = self._session_cvd_lots.get(symbol, 0)
        prev_rub = self._session_cvd_rub.get(symbol, ZERO)
        if pr.side == "BUY":
            _bounded_set(self._session_cvd_lots, symbol, prev_lots + pr.lots)
            _bounded_set(self._session_cvd_rub, symbol, q2(prev_rub + pr.notional_rub))
        else:
            _bounded_set(self._session_cvd_lots, symbol, prev_lots - pr.lots)
            _bounded_set(self._session_cvd_rub, symbol, q2(prev_rub - pr.notional_rub))

    def get_session_cvd(self, ticker: str) -> tuple[int, Decimal]:
        symbol = ticker.upper().strip()
        return (
            self._session_cvd_lots.get(symbol, 0),
            self._session_cvd_rub.get(symbol, ZERO),
        )

    def _ensure_seeded_tape(
        self,
        ticker: str,
        ref_price: Decimal,
        lot_size: int,
    ) -> deque[TapePrint]:
        symbol = ticker.upper().strip()
        buf = self._tapes.get(symbol)
        if buf is None:
            buf = deque(maxlen=_TAPE_MAX_LEN)
            now = datetime.now(tz=UTC)
            for idx in range(20):
                self._tape_seq += 1
                ts = now - timedelta(seconds=(20 - idx) * 2)
                pr = _make_simulated_print(symbol, ref_price, lot_size, self._tape_seq, ts)
                buf.appendleft(pr)
                self._accumulate_cvd(symbol, pr)
            _bounded_set(self._tapes, symbol, buf)
        return buf

    def record_tick_prints(
        self,
        ticker: str,
        ref_price: Decimal,
        *,
        count: int = 2,
    ) -> list[TapePrint]:
        """Append ``count`` realistic micro-prints around ``ref_price`` and return latest 30."""
        symbol = ticker.upper().strip()
        meta = DEFAULT_TICKER_META.get(symbol)
        lot_size = meta.lot_size if meta else 1
        buf = self._ensure_seeded_tape(symbol, ref_price, lot_size)
        now = datetime.now(tz=UTC)
        for i in range(max(count, 1)):
            self._tape_seq += 1
            ts = now + timedelta(milliseconds=i * 150)
            pr = _make_simulated_print(symbol, ref_price, lot_size, self._tape_seq, ts)
            buf.appendleft(pr)
            self._accumulate_cvd(symbol, pr)
        return list(buf)

    async def fetch_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        return await self._paper.get_orderbook(ticker, depth=depth)

    async def fetch_tape(self, ticker: str, limit: int = _TAPE_MAX_LEN) -> list[TapePrint]:
        symbol = ticker.upper().strip()
        meta = DEFAULT_TICKER_META.get(symbol)
        lot_size = meta.lot_size if meta else 1
        last_prices, _ = self._paper._load_price_map([symbol])
        ref_price = last_prices.get(symbol, FALLBACK_PRICES.get(symbol, Decimal("100.00")))
        buf = self._ensure_seeded_tape(symbol, ref_price, lot_size)
        return list(buf)[: min(max(limit, 1), _TAPE_MAX_LEN)]

    async def fetch_active_orders(self) -> list[ActiveOrder]:
        return await self._paper.get_active_orders()

    async def fetch_last_prices(self, tickers: list[str]) -> dict[str, Decimal]:
        last_prices, _ = self._paper._load_price_map(tickers)
        return last_prices


class TInvestAdaptiveStreamProvider:
    """Adaptive low-latency HTTP/2 REST poller for T-Invest without protobuf/BoringSSL."""

    def __init__(
        self,
        adapter: TInvestAdapter,
        *,
        push_stream: TInvestPushStream | None = None,
        min_interval_sec: float = 0.5,
        max_interval_sec: float = 5.0,
    ) -> None:
        self._adapter = adapter
        self._push_stream = push_stream
        self._min_interval_sec = min_interval_sec
        self._max_interval_sec = max_interval_sec
        self._current_interval_sec = min_interval_sec
        self._tape_cache: dict[str, tuple[float, list[TapePrint]]] = {}
        self._orderbook_cache: dict[str, tuple[float, Orderbook]] = {}
        self._orders_cache: tuple[float, list[ActiveOrder]] | None = None
        self._prices_cache: tuple[float, dict[str, Decimal]] | None = None

    @property
    def current_interval_sec(self) -> float:
        return self._current_interval_sec

    def _on_success(self) -> None:
        self._current_interval_sec = self._min_interval_sec

    def _on_error(self) -> None:
        self._current_interval_sec = min(self._max_interval_sec, self._current_interval_sec * 2.0)

    async def fetch_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        symbol = ticker.upper().strip()
        if self._push_stream is not None:
            instrument_id, _lot = await self._adapter.find_instrument(symbol)
            self._push_stream.request_ticker(symbol, instrument_id)
            streamed = self._push_stream.get_orderbook(symbol)
            if streamed is not None:
                return streamed
        now = time.monotonic()
        cached = self._orderbook_cache.get(symbol)
        if cached is not None and (now - cached[0]) < self._current_interval_sec:
            return cached[1]
        try:
            ob = await self._adapter.get_orderbook(symbol, depth=depth)
            _bounded_set(self._orderbook_cache, symbol, (now, ob))
            self._on_success()
            return ob
        except (BrokerError, BrokerAuthError):
            self._on_error()
            if cached is not None:
                return cached[1]
            raise

    async def fetch_tape(self, ticker: str, limit: int = _TAPE_MAX_LEN) -> list[TapePrint]:
        symbol = ticker.upper().strip()
        if self._push_stream is not None:
            instrument_id, _lot = await self._adapter.find_instrument(symbol)
            self._push_stream.request_ticker(symbol, instrument_id)
            streamed = self._push_stream.get_tape(symbol, limit)
            if streamed is not None:
                return streamed
        now = time.monotonic()
        cached = self._tape_cache.get(symbol)
        if cached is not None and (now - cached[0]) < self._current_interval_sec:
            return cached[1][:limit]
        try:
            prints = await self._adapter.get_last_trades(symbol, limit=max(limit, _TAPE_MAX_LEN))
            _bounded_set(self._tape_cache, symbol, (now, prints))
            self._on_success()
            return prints[:limit]
        except (BrokerError, BrokerAuthError) as exc:
            self._on_error()
            logger.debug(
                "T-Invest GetLastTrades unavailable for %s (%s); backoff=%.2fs",
                symbol,
                redact_secrets(str(exc)),
                self._current_interval_sec,
            )
            if cached is not None:
                return cached[1][:limit]
            return []

    async def fetch_active_orders(self) -> list[ActiveOrder]:
        if self._push_stream is not None:
            streamed = self._push_stream.get_orders()
            if streamed:
                return streamed
        now = time.monotonic()
        if (
            self._orders_cache is not None
            and (now - self._orders_cache[0]) < self._current_interval_sec
        ):
            return self._orders_cache[1]
        try:
            orders = await self._adapter.get_active_orders()
            self._orders_cache = (now, orders)
            self._on_success()
            return orders
        except (BrokerError, BrokerAuthError):
            self._on_error()
            if self._orders_cache is not None:
                return self._orders_cache[1]
            return []

    async def fetch_last_prices(self, tickers: list[str]) -> dict[str, Decimal]:
        if self._push_stream is not None:
            streamed = self._push_stream.get_last_prices(tickers)
            if streamed:
                return streamed
        now = time.monotonic()
        if (
            self._prices_cache is not None
            and (now - self._prices_cache[0]) < self._current_interval_sec
        ):
            return self._prices_cache[1]
        try:
            prices = await self._adapter.get_last_prices(tickers)
            self._prices_cache = (now, prices)
            self._on_success()
            return prices
        except (BrokerError, BrokerAuthError):
            self._on_error()
            if self._prices_cache is not None:
                return self._prices_cache[1]
            return {}


class MarketHub:
    """Central runtime coordinator for quotes, candles, broker adapters, and kill-switch."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        market_store: MarketStore,
        moex_client: MoexIssClient,
        vault: TokenVault,
        tinvest_transport: httpx.AsyncBaseTransport | None = None,
        allow_live_moex: bool = True,
        clock: Callable[[], datetime] | None = None,
        push_stream_factory: Callable[[BrokerMode, TInvestAdapter, str], TInvestPushStream]
        | None = None,
        push_connect_factory: Any | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._market_store = market_store
        self._moex_client = moex_client
        self._vault = vault
        self._tinvest_transport = tinvest_transport
        self._allow_live_moex = allow_live_moex
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(tz=UTC))
        self._simulator_enabled: bool = False
        self._push_stream_factory = push_stream_factory
        self._push_connect_factory = push_connect_factory
        self._notification_service: Any | None = None
        self._pending_stream_closes: set[asyncio.Task[None]] = set()
        self._push_order_seen: dict[str, None] = {}
        self._push_order_seen_order: deque[str] = deque()
        self._push_recovery_count: int = 0

        self._paper = PaperBrokerAdapter(session_factory, market_store)
        self._paper_stream = PaperMarketStreamProvider(self._paper)
        self._tinvest_adapters: dict[BrokerMode, TInvestAdapter] = {}
        self._tinvest_streams: dict[BrokerMode, TInvestAdaptiveStreamProvider] = {}
        self._tinvest_push_streams: dict[BrokerMode, TInvestPushStream] = {}
        self._order_event_log: deque[tuple[int, OrderUpdateEvent]] = deque(maxlen=128)
        self._order_event_seq: int = 0
        self._ws_client_cursors: dict[str, int] = {}
        self._bot_signal_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=64)
        self._bot_signal_seq: int = 0
        self._ws_signal_cursors: dict[str, int] = {}
        self._alert_event_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=128)
        self._alert_event_seq: int = 0
        self._ws_alert_cursors: dict[str, int] = {}
        self._news_shock_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=64)
        self._news_shock_seq: int = 0
        self._ws_news_cursors: dict[str, int] = {}
        self._notification_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=256)
        self._notification_seq: int = 0
        self._ws_notification_cursors: dict[str, int] = {}
        self._transaction_event_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=256)
        self._transaction_event_seq: int = 0
        self._ws_transaction_cursors: dict[str, int] = {}
        self._notification_inbox_log: deque[tuple[int, dict[str, Any]]] = deque(maxlen=256)
        self._notification_inbox_seq: int = 0
        self._ws_inbox_cursors: dict[str, int] = {}
        self._transaction_service: Any | None = None
        self._active_mode: BrokerMode = BrokerMode.PAPER
        self._soak_portfolio: PortfolioSummary | None = None
        self._soak_open_orders: tuple[BrokerAdapter, str | None, int] | None = None
        self._last_cancelled_count: int = 0
        self._last_risk_notice: str | None = None

        self._quote_cache: dict[str, Quote] = {}
        self._has_store_quotes: bool = False
        self._quote_source: str = "market_closed"
        self._last_paper_orderbooks: dict[str, Orderbook] = {}
        self._last_paper_tapes: dict[str, list[TapePrint]] = {}
        self._session_tapes: dict[str, deque[TapePrint]] = {}
        self._session_tape_dates: dict[str, str] = {}
        self._last_live_fetch_monotonic: float = 0.0
        self._stale_threshold_sec: float = _STALE_FEED_THRESHOLD_SEC
        self._tick_seq: int = 0
        self._conditional_evaluator: Callable[[str, Decimal], Any] | None = None
        self._conditional_cancel_all: Callable[[], int] | None = None
        self._oto_order_callback: Callable[..., Any] | None = None
        self._oto_disarm_all: Callable[..., int] | None = None
        self._module_enabled_check: Callable[[str], bool] | None = None
        self._wide_feed: Any | None = None
        self._reconciliation_status: dict[str, Any] = {
            "status": "OK",
            "last_reconciled_at": None,
            "discrepancies_count": 0,
            "trigger": None,
        }
        self._was_broker_degraded: bool = False
        self._on_broker_recovered: Callable[[], Any] | None = None
        self._on_enter_live_mode: Callable[[], Any] | None = None

        self._bootstrap_state()

    def set_reconciliation_status(self, payload: dict[str, Any]) -> None:
        self._reconciliation_status = dict(payload)

    def get_reconciliation_status(self) -> dict[str, Any]:
        return dict(self._reconciliation_status)

    def set_on_broker_recovered(self, callback: Callable[[], Any] | None) -> None:
        self._on_broker_recovered = callback

    def set_on_enter_live_mode(self, callback: Callable[[], Any] | None) -> None:
        self._on_enter_live_mode = callback

    def set_wide_feed(self, wide_feed: Any | None) -> None:
        """Register Stage 9 WideMarketFeed for full MOEX quote/lot resolution."""
        self._wide_feed = wide_feed

    def set_paper_bond_lookup(self, lookup: Callable[[str], BondSnapshot | None]) -> None:
        self._paper.set_bond_lookup(lookup)
        self._paper_bond_lookup = lookup

    def set_conditional_evaluator(self, evaluator: Callable[[str, Decimal], Any] | None) -> None:
        """Register Stage 8 callback invoked on ticks to evaluate conditional orders."""
        self._conditional_evaluator = evaluator

    def set_conditional_cancel_all(self, canceller: Callable[[], int] | None) -> None:
        """Register callback to cancel all ACTIVE conditional orders on Kill Switch / Cancel All."""
        self._conditional_cancel_all = canceller

    def set_oto_order_callback(self, callback: Callable[..., Any] | None) -> None:
        """Register Stage 28B callback invoked on order fills/cancels for OTO orders."""
        self._oto_order_callback = callback

    def set_oto_disarm_all(self, disarmer: Callable[..., int] | None) -> None:
        """Register Stage 28B callback to disarm ARMED_WAITING_FILL OTO orders."""
        self._oto_disarm_all = disarmer

    def _schedule_oto_order_update(
        self,
        order_id: str,
        *,
        status: str,
        filled_lots: int | None = None,
        fill_price: Decimal | None = None,
    ) -> None:
        cb = self._oto_order_callback
        if cb is None:
            return
        try:
            res = cb(order_id, status=status, filled_lots=filled_lots, fill_price=fill_price)
            if inspect.isawaitable(res):
                try:
                    loop = asyncio.get_running_loop()

                    async def _await_oto(awaitable: Any) -> None:
                        await awaitable

                    loop.create_task(_await_oto(res), name="oto-order-update")
                except RuntimeError:
                    logger.debug("OTO order update skipped (no running loop).")
        except Exception as exc:  # noqa: BLE001
            logger.warning("OTO order update hook failed: %s", redact_secrets(str(exc)))

    def set_module_enabled_check(self, checker: Callable[[str], bool] | None) -> None:
        """Register Stage 8 module checker so disabled modules skip optional work (e.g. tape)."""
        self._module_enabled_check = checker

    def _is_module_enabled(self, module_id: str) -> bool:
        if self._module_enabled_check is None:
            return True
        return bool(self._module_enabled_check(module_id))

    def get_session_status(self) -> MoexSessionStatus:
        """Return current MOEX trading session classification using the hub clock."""
        return classify_moex_session(self._clock())

    @property
    def simulator_enabled(self) -> bool:
        return self._simulator_enabled

    @property
    def feed_status(self) -> str:
        """Return honest market feed status: moex_live | market_closed | simulator | broker."""
        if self._simulator_enabled:
            return "simulator"
        session = self.get_session_status()
        if not session.is_open:
            return "market_closed"
        if self._active_mode != BrokerMode.PAPER:
            return "tinvest_live"
        if self._quote_source == "moex_live":
            return "moex_live"
        return self._quote_source

    def get_feed_status_payload(self) -> dict[str, Any]:
        """Return JSON-safe feed & session status payload for REST endpoints."""
        session = self.get_session_status()
        return {
            "simulator_enabled": self._simulator_enabled,
            "feed_status": self.feed_status,
            "session": session.session,
            "label_ru": session.label_ru,
            "is_open": session.is_open,
            **self.get_transport_status(),
        }

    def get_transport_status(self) -> dict[str, Any]:
        """Return truthful Stage 22 push/REST telemetry merged with Stage 20B fields."""
        if self._active_mode == BrokerMode.PAPER:
            return {
                "transport_mode": "paper_sim",
                "stream_connected": False,
                "stream_reconnects": 0,
                "last_fallback_reason": None,
                "market_stream_connected": False,
                "orders_stream_connected": False,
                "last_push_ts_utc": None,
                "reconnect_count": 0,
                "fallback_reason": None,
                "broker_degraded": bool(self._was_broker_degraded),
            }
        push = self._tinvest_push_streams.get(self._active_mode)
        if push is None:
            return {
                "transport_mode": "rest",
                "stream_connected": False,
                "stream_reconnects": 0,
                "last_fallback_reason": "STREAM_NOT_STARTED",
                "market_stream_connected": False,
                "orders_stream_connected": False,
                "last_push_ts_utc": None,
                "reconnect_count": 0,
                "fallback_reason": "STREAM_NOT_STARTED",
                "broker_degraded": bool(self._was_broker_degraded),
            }
        telemetry = push.telemetry()
        market_ok = bool(telemetry.get("market_stream_connected"))
        return {
            "transport_mode": "push" if market_ok else "rest",
            "stream_connected": market_ok,
            "stream_reconnects": int(telemetry.get("reconnect_count") or 0),
            "last_fallback_reason": telemetry.get("fallback_reason"),
            "market_stream_connected": market_ok,
            "orders_stream_connected": bool(telemetry.get("orders_stream_connected")),
            "last_push_ts_utc": telemetry.get("last_push_ts_utc"),
            "reconnect_count": int(telemetry.get("reconnect_count") or 0),
            "fallback_reason": telemetry.get("fallback_reason"),
            "broker_degraded": bool(self._was_broker_degraded or telemetry.get("broker_degraded")),
        }

    def set_notification_service(self, service: Any | None) -> None:
        """Bind the Stage 21C-1 NotificationService for push execution events."""
        self._notification_service = service

    def set_transaction_service(self, service: Any | None) -> None:
        """Bind Stage 28A TransactionLogService for fill slippage updates."""
        self._transaction_service = service

    def push_transaction_event(self, event_payload: dict[str, Any]) -> None:
        """Append a transaction ledger event to the bounded multi-client ring buffer."""
        self._transaction_event_seq += 1
        self._transaction_event_log.append((self._transaction_event_seq, event_payload))

    def _drain_transaction_events(self, client_id: str = "default") -> list[dict[str, Any]]:
        cursor = self._ws_transaction_cursors.get(client_id, 0)
        events = [event for seq, event in self._transaction_event_log if seq > cursor]
        if self._transaction_event_log:
            self._ws_transaction_cursors[client_id] = self._transaction_event_log[-1][0]
        else:
            self._ws_transaction_cursors[client_id] = self._transaction_event_seq
        return events

    def push_notification_inbox_event(self, event_payload: dict[str, Any]) -> None:
        """Append a Stage 30B inbox notification event to the bounded WS ring buffer."""
        self._notification_inbox_seq += 1
        self._notification_inbox_log.append((self._notification_inbox_seq, event_payload))

    def _drain_notification_inbox_events(self, client_id: str = "default") -> list[dict[str, Any]]:
        cursor = self._ws_inbox_cursors.get(client_id, 0)
        events = [event for seq, event in self._notification_inbox_log if seq > cursor]
        if self._notification_inbox_log:
            self._ws_inbox_cursors[client_id] = self._notification_inbox_log[-1][0]
        else:
            self._ws_inbox_cursors[client_id] = self._notification_inbox_seq
        return events

    def apply_push_last_price(
        self, ticker: str, price: Decimal, ts: datetime | None = None
    ) -> None:
        """Fan out a streamed last price into the shared quote cache (no fabrication)."""
        symbol = ticker.upper().strip()
        if not symbol or price <= ZERO:
            return
        updated_at = ts if ts is not None else self._clock()
        existing = self._quote_cache.get(symbol)
        if existing is None:
            meta = DEFAULT_TICKER_META.get(symbol)
            if meta is None:
                return
            change_abs, change_pct = compute_change(price, price)
            quote = Quote(
                ticker=symbol,
                name=meta.name,
                sector=meta.sector,
                lot_size=meta.lot_size,
                last_price=price,
                prev_close=price,
                change_abs=change_abs,
                change_pct=change_pct,
                volume=ZERO,
                updated_at=updated_at,
                is_index=meta.is_index,
                asset_class=meta.asset_class,
                board=meta.board,
                short_allowed=meta.short_allowed,
                default_commission_pct=meta.default_commission_pct,
            )
            _bounded_set(self._quote_cache, symbol, quote)
            return
        change_abs, change_pct = compute_change(price, existing.prev_close)
        _bounded_set(
            self._quote_cache,
            symbol,
            existing.model_copy(
                update={
                    "last_price": price,
                    "change_abs": change_abs,
                    "change_pct": change_pct,
                    "updated_at": updated_at,
                }
            ),
        )

    def handle_push_order_event(self, event: OrderPushEvent) -> None:
        """Deliver a pushed order/trade event to /ws/market and notifications once."""
        key = event.dedup_key()
        if key in self._push_order_seen:
            return
        self._remember_push_order_key(key)
        self.push_order_update(self._order_update_from_push(event))
        self._emit_push_order_notification(event)
        if (
            self._transaction_service is not None
            and event.update_event == "FILLED"
            and event.price is not None
            and event.price > ZERO
        ):
            update_fn = getattr(self._transaction_service, "update_transaction_fill", None)
            if callable(update_fn):
                update_fn(event.order_id, event.price, status="FILLED")
        if event.update_event in ("FILLED", "PARTIAL", "CANCELLED", "REJECTED"):
            self._schedule_oto_order_update(
                event.order_id,
                status=event.update_event,
                filled_lots=event.lots_executed if event.lots_executed > 0 else None,
                fill_price=event.price,
            )

    def _remember_push_order_key(self, key: str) -> None:
        self._push_order_seen[key] = None
        self._push_order_seen_order.append(key)
        while len(self._push_order_seen_order) > 4096:
            oldest = self._push_order_seen_order.popleft()
            self._push_order_seen.pop(oldest, None)

    def _order_update_from_push(self, event: OrderPushEvent) -> OrderUpdateEvent:
        meta = DEFAULT_TICKER_META.get(event.ticker)
        lot_size = meta.lot_size if meta is not None else 1
        lots = event.lots if event.lots > 0 else max(event.lots_executed, 1)
        message = event.message
        if message is None:
            message = (
                f"Push {event.status.lower()}: {event.side.value.upper()} "
                f"{event.ticker} {event.lots_executed}/{event.lots} лот."
            )
        return OrderUpdateEvent(
            event=event.update_event,
            order_id=event.order_id,
            ticker=event.ticker,
            side=event.side,
            order_type=event.order_type,
            lots=lots,
            quantity=lots * lot_size,
            price=event.price,
            status=event.update_status,
            ts=event.ts,
            message=message,
        )

    def _emit_push_order_notification(self, event: OrderPushEvent) -> None:
        notifications = self._notification_service
        if notifications is None:
            return
        emitter = getattr(notifications, "emit_order_stream_event", None)
        if not callable(emitter):
            return
        try:
            emitter(event)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to emit push order notification: %s", redact_secrets(str(exc)))

    async def handle_push_recovered(self, reason: str = "push_recovered") -> None:
        """Trigger automatic read-only reconciliation after push transport recovery."""
        self._was_broker_degraded = False
        self._push_recovery_count += 1
        callback = self._on_broker_recovered
        if callback is None:
            return
        try:
            result = callback()
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Push recovery reconciliation failed: %s", redact_secrets(str(exc)))

    def set_simulator_enabled(self, enabled: bool) -> dict[str, Any]:
        """Toggle closed-market micro-tick simulator and return updated feed status."""
        self._simulator_enabled = bool(enabled)
        return self.get_feed_status_payload()

    def _effective_paper_source(self, session: MoexSessionStatus) -> str:
        if self._simulator_enabled:
            return "simulator"
        if not session.is_open:
            return "moex_replay" if self._has_store_quotes else "market_closed"
        return self._quote_source

    @property
    def active_mode(self) -> BrokerMode:
        return self._active_mode

    def _record_risk_audit(
        self,
        event_type: str,
        reason: str,
        previous_value: str | None = None,
    ) -> None:
        """Persist a security/risk audit event (e.g. FAT_FINGER_REJECTED) to SQLite."""
        try:
            with self._session_factory() as session:
                session.add(
                    RiskAuditEvent(
                        event_type=event_type,
                        reason=redact_secrets(reason),
                        previous_value=previous_value,
                        created_at=utc_now(),
                    )
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to record risk audit event %s: %s", event_type, exc)

    def get_tinvest_candles_client(self) -> TInvestAdapter | None:
        """Return an available T-Invest adapter for historical candles fallback/priority."""
        active = self._tinvest_adapters.get(self._active_mode)
        if active is not None:
            return active
        for mode in (BrokerMode.TINVEST_READONLY, BrokerMode.TINVEST_SANDBOX):
            adapter = self._tinvest_adapters.get(mode)
            if adapter is not None:
                return adapter
            vault_key = vault_key_for_mode(mode)
            token = self._vault.get_token(vault_key)
            if token and token.strip():
                created = TInvestAdapter(
                    mode=mode,
                    token=token.strip(),
                    sandbox_url=self._settings.tinvest_sandbox_url,
                    prod_url=self._settings.tinvest_prod_url,
                    transport=self._tinvest_transport,
                    fat_finger_max_deviation_pct=self._settings.fat_finger_max_deviation_pct,
                    fat_finger_max_order_rub=self._settings.fat_finger_max_order_rub,
                    live_spec_ttl_sec=self._settings.live_spec_ttl_sec,
                    audit_callback=self._record_risk_audit,
                )
                self._tinvest_adapters[mode] = created
                return created
        return None

    @property
    def market_store(self) -> MarketStore:
        return self._market_store

    @property
    def paper_broker(self) -> PaperBrokerAdapter:
        return self._paper

    @property
    def stream_provider(self) -> MarketStreamProvider:
        if self._active_mode == BrokerMode.PAPER:
            return self._paper_stream
        broker = self.active_broker
        if isinstance(broker, TInvestAdapter):
            provider = self._tinvest_streams.get(self._active_mode)
            if provider is None or provider._adapter is not broker:
                provider = TInvestAdaptiveStreamProvider(
                    broker,
                    push_stream=self._ensure_push_stream(self._active_mode, broker),
                )
                self._tinvest_streams[self._active_mode] = provider
            return provider
        return self._paper_stream

    def _stream_urls_for_mode(self, mode: BrokerMode) -> tuple[str, str] | None:
        """Resolve strict-TLS stream endpoints per broker mode (hard isolation)."""
        if mode == BrokerMode.PAPER:
            return None
        if mode == BrokerMode.TINVEST_SANDBOX:
            market_url = (self._settings.tinvest_sandbox_market_stream_url or "").strip()
            orders_url = (self._settings.tinvest_sandbox_orders_stream_url or "").strip()
            if not market_url or not orders_url:
                return None
            return market_url, orders_url
        return (
            self._settings.tinvest_market_stream_url,
            self._settings.tinvest_orders_stream_url,
        )

    def _wire_push_stream(self, stream: TInvestPushStream) -> None:
        stream.set_last_price_callback(self.apply_push_last_price)
        stream.set_order_event_callback(self.handle_push_order_event)
        stream.set_recovered_callback(self.handle_push_recovered)

    def _ensure_push_stream(
        self, mode: BrokerMode, adapter: TInvestAdapter
    ) -> TInvestPushStream | None:
        if mode == BrokerMode.PAPER:
            return None
        urls = self._stream_urls_for_mode(mode)
        if urls is None:
            return None
        market_url, orders_url = urls
        existing = self._tinvest_push_streams.get(mode)
        if existing is not None:
            return existing
        token = (self._vault.get_token(vault_key_for_mode(mode)) or "").strip()
        if not token:
            return None
        if self._push_stream_factory is not None:
            created = self._push_stream_factory(mode, adapter, token)
        else:
            created = TInvestPushStream(
                token=token,
                account_id=adapter.account_id,
                market_url=market_url,
                orders_url=orders_url,
                connect_factory=self._push_connect_factory,
                clock=self._clock,
                market_open=lambda: self.get_session_status().is_open,
                mode=mode,
            )
        self._wire_push_stream(created)
        self._tinvest_push_streams[mode] = created
        try:
            asyncio.get_running_loop().create_task(
                created.start(), name=f"tinvest-push-start-{mode.value}"
            )
        except RuntimeError:
            logger.debug("T-Invest push stream will start after event loop initialization.")
        return created

    def _stop_push_streams_except(self, keep: BrokerMode | None) -> None:
        """Cancel stream tasks cleanly when switching broker modes."""
        for mode in list(self._tinvest_push_streams):
            if mode == keep:
                continue
            stream = self._tinvest_push_streams.pop(mode, None)
            if stream is not None:
                stream.stop_now()
                self._schedule_push_stream_close(stream)
        for mode in list(self._tinvest_streams):
            if mode != keep:
                self._tinvest_streams.pop(mode, None)

    def _schedule_push_stream_close(self, stream: TInvestPushStream) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            stream.stop_now()
            return

        async def _close() -> None:
            await stream.aclose()

        task = loop.create_task(_close(), name="tinvest-push-close")
        self._pending_stream_closes.add(task)
        task.add_done_callback(self._pending_stream_closes.discard)

    def push_order_update(self, event: OrderUpdateEvent) -> None:
        """Append an order lifecycle event to the multi-client ring buffer."""
        self._order_event_seq += 1
        self._order_event_log.append((self._order_event_seq, event))

    def push_bot_signal(self, signal_payload: dict[str, Any]) -> None:
        """Append a live bot signal to the multi-client ring buffer."""
        self._bot_signal_seq += 1
        self._bot_signal_log.append((self._bot_signal_seq, signal_payload))

    def push_alert_event(self, event_payload: dict[str, Any]) -> None:
        """Append a triggered alert event to the multi-client ring buffer."""
        self._alert_event_seq += 1
        self._alert_event_log.append((self._alert_event_seq, event_payload))

    def push_news_shock_event(self, event_payload: dict[str, Any]) -> None:
        """Append a critical/shock news event to the multi-client ring buffer."""
        self._news_shock_seq += 1
        self._news_shock_log.append((self._news_shock_seq, event_payload))

    def push_notification(self, event_payload: dict[str, Any]) -> None:
        """Append a typed notification envelope to the multi-client ring buffer."""
        self._notification_seq += 1
        self._notification_log.append((self._notification_seq, event_payload))

    def _drain_notifications(self, client_id: str = "default") -> list[dict[str, Any]]:
        cursor = self._ws_notification_cursors.get(client_id, 0)
        events = [event for seq, event in self._notification_log if seq > cursor]
        if self._notification_log:
            self._ws_notification_cursors[client_id] = self._notification_log[-1][0]
        else:
            self._ws_notification_cursors[client_id] = self._notification_seq
        return events

    def _drain_news_shock_events(self, client_id: str = "default") -> list[dict[str, Any]]:
        cursor = self._ws_news_cursors.get(client_id, 0)
        events = [ev for seq, ev in self._news_shock_log if seq > cursor]
        if self._news_shock_log:
            self._ws_news_cursors[client_id] = self._news_shock_log[-1][0]
        else:
            self._ws_news_cursors[client_id] = self._news_shock_seq
        return events

    async def aclose(self) -> None:
        """Release stream caches and adapter references cleanly during shutdown."""
        for push in self._tinvest_push_streams.values():
            push.stop_now()
        for push in self._tinvest_push_streams.values():
            await push.aclose()
        self._tinvest_push_streams.clear()
        if self._pending_stream_closes:
            await asyncio.gather(*list(self._pending_stream_closes), return_exceptions=True)
            self._pending_stream_closes.clear()
        self._tinvest_streams.clear()
        self._tinvest_adapters.clear()
        self._last_paper_orderbooks.clear()
        self._last_paper_tapes.clear()
        self._paper_stream._tapes.clear()
        self._paper_stream._session_cvd_lots.clear()
        self._paper_stream._session_cvd_rub.clear()

    def unregister_ws_client(self, client_id: str) -> None:
        """Clean up per-client event cursors when a WebSocket client disconnects."""
        self._ws_client_cursors.pop(client_id, None)
        self._ws_signal_cursors.pop(client_id, None)
        self._ws_alert_cursors.pop(client_id, None)
        self._ws_news_cursors.pop(client_id, None)
        self._ws_notification_cursors.pop(client_id, None)
        self._ws_transaction_cursors.pop(client_id, None)
        self._ws_inbox_cursors.pop(client_id, None)

    def _drain_order_updates(self, client_id: str = "default") -> list[OrderUpdateEvent]:
        cursor = self._ws_client_cursors.get(client_id, 0)
        events = [ev for seq, ev in self._order_event_log if seq > cursor]
        if self._order_event_log:
            self._ws_client_cursors[client_id] = self._order_event_log[-1][0]
        else:
            self._ws_client_cursors[client_id] = self._order_event_seq
        return events

    def _drain_bot_signals(self, client_id: str = "default") -> list[dict[str, Any]]:
        cursor = self._ws_signal_cursors.get(client_id, 0)
        signals = [sig for seq, sig in self._bot_signal_log if seq > cursor]
        if self._bot_signal_log:
            self._ws_signal_cursors[client_id] = self._bot_signal_log[-1][0]
        else:
            self._ws_signal_cursors[client_id] = self._bot_signal_seq
        return signals

    def _drain_alert_events(self, client_id: str = "default") -> list[dict[str, Any]]:
        cursor = self._ws_alert_cursors.get(client_id, 0)
        events = [ev for seq, ev in self._alert_event_log if seq > cursor]
        if self._alert_event_log:
            self._ws_alert_cursors[client_id] = self._alert_event_log[-1][0]
        else:
            self._ws_alert_cursors[client_id] = self._alert_event_seq
        return events

    async def get_tape(self, ticker: str, limit: int = _TAPE_MAX_LEN) -> list[TapePrint]:
        """Return recent anonymized trade prints (up to 30) for ``ticker``."""
        symbol = ticker.upper().strip() or "SBER"
        clamped = min(max(limit, 1), 100)
        if self._active_mode != BrokerMode.PAPER:
            prints = await self.stream_provider.fetch_tape(symbol, limit=clamped)
            if prints:
                self._record_session_tape(symbol, prints)
                return prints
        session = self.get_session_status()
        if not session.is_open and not self._simulator_enabled:
            # Never synthesize night-timestamped tape prints while market is closed.
            return list(self._last_paper_tapes.get(symbol, []))[:clamped]
        prints = await self._paper_stream.fetch_tape(symbol, limit=clamped)
        _bounded_set(self._last_paper_tapes, symbol, list(prints))
        self._record_session_tape(symbol, prints)
        return prints

    def _record_session_tape(self, symbol: str, prints: list[TapePrint]) -> None:
        session_date = (self._clock() + timedelta(hours=3)).date().isoformat()
        if self._session_tape_dates.get(symbol) != session_date:
            _bounded_set(self._session_tapes, symbol, deque(maxlen=_SESSION_TAPE_MAX_LEN))
            _bounded_set(self._session_tape_dates, symbol, session_date)
        buf = self._session_tapes[symbol]
        existing = {(item.ts, item.price, item.lots, item.side) for item in buf}
        for item in sorted(prints, key=lambda row: row.ts):
            key = (item.ts, item.price, item.lots, item.side)
            if key not in existing:
                buf.append(item)
                existing.add(key)

    async def get_tape_analytics(
        self,
        ticker: str,
        *,
        limit: int,
        min_notional_rub: Decimal | None = None,
        min_lots: int | None = None,
        side: Literal["BUY", "SELL"] | None = None,
    ) -> list[TapePrintAnalytics]:
        symbol = ticker.upper().strip()
        await self.get_tape(symbol, limit=max(limit, _TAPE_MAX_LEN))
        raw = list(reversed(self._session_tapes.get(symbol, deque())))
        enriched = enrich_tape_prints(raw)
        filtered = [
            item
            for item in enriched
            if (min_notional_rub is None or item.notional_rub >= min_notional_rub)
            and (min_lots is None or item.lots >= min_lots)
            and (side is None or item.side == side)
        ]
        return filtered[:limit]

    async def get_clusters(self, ticker: str) -> ClusterResponse:
        symbol = ticker.upper().strip()
        session = self.get_session_status()
        if not session.is_open and not self._simulator_enabled:
            return ClusterResponse(ticker=symbol, data_issues=["MARKET_CLOSED"])
        await self.get_tape(symbol, limit=_TAPE_MAX_LEN)
        tape = list(self._session_tapes.get(symbol, deque()))
        if not tape:
            return ClusterResponse(ticker=symbol, data_issues=["TAPE_COLD"])
        spec = get_instrument_spec(symbol)
        return build_price_clusters(symbol, tape, price_step=spec.price_step)

    async def get_active_orders(self) -> list[ActiveOrder]:
        """Return active resting LIMIT orders from the currently active broker."""
        broker = self.active_broker
        account_id: str | None = getattr(broker, "account_id", None)
        orders = await broker.get_active_orders()
        if broker is self.active_broker and account_id == getattr(broker, "account_id", None):
            self._soak_open_orders = (broker, account_id, len(orders))
        return orders

    async def cancel_order(self, order_id: str) -> ActiveOrder | None:
        """Cancel a single active order and queue a CANCELLED WebSocket event."""
        cancelled = await self.active_broker.cancel_order(order_id)
        if cancelled is not None:
            now = datetime.now(tz=UTC)
            self.push_order_update(
                OrderUpdateEvent(
                    event="CANCELLED",
                    order_id=cancelled.id,
                    ticker=cancelled.ticker,
                    side=cancelled.side,
                    order_type=cancelled.order_type,
                    lots=cancelled.lots,
                    quantity=cancelled.quantity,
                    price=cancelled.limit_price,
                    status="CANCELLED",
                    ts=cancelled.cancelled_at or now,
                    message=f"Заявка {cancelled.id} ({cancelled.ticker}) отменена.",
                )
            )
            if self._oto_order_callback is not None:
                try:
                    oto_res = self._oto_order_callback(cancelled.id, status="CANCELLED")
                    if inspect.isawaitable(oto_res):
                        await oto_res
                except Exception as exc:  # noqa: BLE001
                    logger.warning("OTO cancel hook failed: %s", redact_secrets(str(exc)))
        return cancelled

    async def cancel_all_orders_breakdown(
        self,
        *,
        include_conditional: bool = True,
    ) -> dict[str, int]:
        """Cancel active limit orders, server-side stop orders, and local conditional orders."""
        broker = self.active_broker
        existing = await broker.get_active_orders()
        active_cancelled = 0
        stops_cancelled = 0
        cancel_active_only = getattr(broker, "cancel_all_active_only", None)
        cancel_all_stops = getattr(broker, "cancel_all_stop_orders", None)
        if callable(cancel_active_only):
            active_cancelled = int(await cancel_active_only())
        else:
            active_cancelled = int(await broker.cancel_all_orders())
        if callable(cancel_all_stops):
            try:
                stops_cancelled = int(await cancel_all_stops())
            except (BrokerError, BrokerAuthError) as exc:
                logger.warning(
                    "Failed to cancel broker stop orders: %s",
                    redact_secrets(str(exc)),
                )
        if active_cancelled > 0:
            now = datetime.now(tz=UTC)
            for item in existing:
                self.push_order_update(
                    OrderUpdateEvent(
                        event="CANCELLED",
                        order_id=item.id,
                        ticker=item.ticker,
                        side=item.side,
                        order_type=item.order_type,
                        lots=item.lots,
                        quantity=item.quantity,
                        price=item.limit_price,
                        status="CANCELLED",
                        ts=now,
                        message=f"Заявка {item.id} ({item.ticker}) отменена (cancel-all).",
                    )
                )
        conditional_cancelled = 0
        if include_conditional and self._conditional_cancel_all is not None:
            try:
                conditional_cancelled = int(self._conditional_cancel_all())
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to cancel conditional orders in cancel_all_orders: %s",
                    redact_secrets(str(exc)),
                )
        oto_disarmed = 0
        if include_conditional and self._oto_disarm_all is not None:
            try:
                oto_disarmed = int(self._oto_disarm_all(reason="cancel_all", kill_switch=False))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to disarm OTO orders in cancel_all_orders: %s",
                    redact_secrets(str(exc)),
                )
        total = active_cancelled + stops_cancelled + conditional_cancelled + oto_disarmed
        return {
            "cancelled_count": total,
            "active_orders_cancelled": active_cancelled,
            "broker_stops_cancelled": stops_cancelled,
            "conditional_orders_cancelled": conditional_cancelled,
            "oto_orders_disarmed": oto_disarmed,
        }

    async def cancel_all_orders(self, *, include_conditional: bool = True) -> int:
        """Cancel all active broker orders (and local conditional orders) and queue events."""
        breakdown = await self.cancel_all_orders_breakdown(include_conditional=include_conditional)
        return breakdown["cancelled_count"]

    @property
    def active_broker(self) -> BrokerAdapter:
        if self._active_mode == BrokerMode.PAPER:
            return self._paper
        adapter = self._tinvest_adapters.get(self._active_mode)
        if adapter is not None:
            return adapter
        token = self._vault.get_token(vault_key_for_mode(self._active_mode))
        if not token:
            logger.warning(
                "No token in vault for %s; falling back to paper mode.",
                self._active_mode.value,
            )
            self._active_mode = BrokerMode.PAPER
            return self._paper
        profile_acc_id, profile_label = self._get_profile_account(self._active_mode)
        adapter = TInvestAdapter(
            mode=self._active_mode,
            token=token,
            account_id=profile_acc_id,
            account_name=profile_label,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
            fat_finger_max_deviation_pct=self._settings.fat_finger_max_deviation_pct,
            fat_finger_max_order_rub=self._settings.fat_finger_max_order_rub,
            live_spec_ttl_sec=self._settings.live_spec_ttl_sec,
            audit_callback=self._record_risk_audit,
        )
        self._tinvest_adapters[self._active_mode] = adapter
        return adapter

    def _bootstrap_state(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            if risk is None:
                session.add(
                    RiskSetting(
                        trading_halted=False,
                        max_position_pct=Decimal("25.00"),
                        max_daily_loss_rub=Decimal("50000.00"),
                        updated_at=now,
                        reason=None,
                    )
                )

            existing_profiles = {
                p.mode: p for p in session.execute(select(BrokerProfile)).scalars().all()
            }
            for mode in BrokerMode:
                if mode.value not in existing_profiles:
                    profile = BrokerProfile(
                        mode=mode.value,
                        label=_MODE_LABELS[mode],
                        account_id=(DEFAULT_PAPER_ACCOUNT_ID if mode == BrokerMode.PAPER else None),
                        token_ref=(None if mode == BrokerMode.PAPER else vault_key_for_mode(mode)),
                        is_active=(mode == BrokerMode.PAPER),
                        verified_at=now if mode == BrokerMode.PAPER else None,
                        updated_at=now,
                    )
                    session.add(profile)
                    existing_profiles[mode.value] = profile

            active_profile = next(
                (p for p in existing_profiles.values() if p.is_active),
                existing_profiles[BrokerMode.PAPER.value],
            )
            try:
                candidate_mode = BrokerMode(active_profile.mode)
            except ValueError:
                candidate_mode = BrokerMode.PAPER

            if candidate_mode != BrokerMode.PAPER and not self._vault.has_token(
                vault_key_for_mode(candidate_mode)
            ):
                candidate_mode = BrokerMode.PAPER
                for p in existing_profiles.values():
                    p.is_active = p.mode == BrokerMode.PAPER.value
                    p.updated_at = now

            self._active_mode = candidate_mode
            session.commit()

    def _get_profile_account(self, mode: BrokerMode) -> tuple[str | None, str | None]:
        with self._session_factory() as session:
            profile = session.execute(
                select(BrokerProfile).where(BrokerProfile.mode == mode.value)
            ).scalar_one_or_none()
            if profile is None:
                return None, None
            return profile.account_id, profile.label

    async def get_accounts(self) -> list[BrokerAccount]:
        return await self.active_broker.get_accounts()

    async def get_margin_limits(self) -> MarginLimitsView:
        return await self.active_broker.get_margin_limits()

    def build_tinvest_adapter_for_account(
        self, mode: BrokerMode, account_id: str | None = None
    ) -> TInvestAdapter:
        token = self._vault.get_token(vault_key_for_mode(mode))
        if not token:
            raise BrokerAuthError("Для текущего режима не найден токен Т-Инвестиций.")
        _profile_id, profile_label = self._get_profile_account(mode)
        return TInvestAdapter(
            mode=mode,
            token=token,
            account_id=account_id,
            account_name=profile_label,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
            fat_finger_max_deviation_pct=self._settings.fat_finger_max_deviation_pct,
            fat_finger_max_order_rub=self._settings.fat_finger_max_order_rub,
            live_spec_ttl_sec=self._settings.live_spec_ttl_sec,
            audit_callback=self._record_risk_audit,
        )

    def commit_selected_account(self, adapter: TInvestAdapter, selected: BrokerAccount) -> None:
        now = utc_now()
        with self._session_factory() as session:
            profile = session.execute(
                select(BrokerProfile).where(BrokerProfile.mode == adapter.mode.value)
            ).scalar_one()
            previous = profile.account_id
            profile.account_id = selected.account_id
            profile.label = selected.name
            profile.updated_at = now
            if adapter.mode == BrokerMode.TINVEST_LIVE and previous != selected.account_id:
                session.add(
                    RiskAuditEvent(
                        event_type="live_account_selected",
                        reason=f"Активный live-счёт переключён на {selected.account_id}.",
                        previous_value=previous,
                        created_at=now,
                    )
                )
            session.commit()
        self._tinvest_adapters[adapter.mode] = adapter
        self._tinvest_streams.pop(adapter.mode, None)
        old_push = self._tinvest_push_streams.pop(adapter.mode, None)
        if old_push is not None:
            old_push.stop_now()
            self._schedule_push_stream_close(old_push)

    def get_market_stats(self) -> dict[str, object]:
        return self._market_store.get_stats()

    def is_trading_halted(self) -> bool:
        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            return bool(risk.trading_halted) if risk is not None else False

    @staticmethod
    def _enrich_quote_meta(quote: Quote) -> Quote:
        meta = DEFAULT_TICKER_META.get(quote.ticker.upper())
        if meta is None:
            return quote
        return quote.model_copy(
            update={
                "asset_class": meta.asset_class,
                "board": meta.board,
                "short_allowed": meta.short_allowed,
                "default_commission_pct": meta.default_commission_pct,
            }
        )

    _paper_bond_lookup: Callable[[str], BondSnapshot | None] | None = None

    def _quote_symbols(self) -> tuple[str, ...]:
        if self.active_mode == BrokerMode.PAPER and not self._allow_live_moex:
            return (
                *ALL_UNIVERSE_TICKERS,
                "LQDT",
                "SU26238RMFS4",
                "RU000A107D58",
                "CRH7",
                "TSLAPERPA",
            )
        return ALL_UNIVERSE_TICKERS

    def _build_fallback_quotes(self) -> dict[str, Quote]:
        now = datetime.now(tz=UTC)
        quotes: dict[str, Quote] = {}
        for sym in self._quote_symbols():
            meta = get_ticker_meta(sym)
            assert meta is not None
            price = FALLBACK_PRICES.get(sym, Decimal("100.00"))
            if meta.asset_class == "bond":
                bond = self._paper_bond_lookup(sym) if self._paper_bond_lookup else None
                if bond is None:
                    continue
                price = bond.price_pct
            change_abs, change_pct = compute_change(price, price)
            quotes[sym] = Quote(
                ticker=sym,
                name=meta.name,
                sector=meta.sector,
                lot_size=meta.lot_size,
                last_price=price,
                prev_close=price,
                change_abs=change_abs,
                change_pct=change_pct,
                volume=ZERO,
                updated_at=now,
                is_index=meta.is_index,
                asset_class=meta.asset_class,
                board=meta.board,
                short_allowed=meta.short_allowed,
                default_commission_pct=meta.default_commission_pct,
            )
        return quotes

    async def refresh_quotes(self, *, force_live: bool = False) -> tuple[list[Quote], str]:
        """Return ordered universe quotes from MOEX live, DuckDB store, or closed fallback."""
        now_mono = time.monotonic()
        session = self.get_session_status()
        if not self._quote_cache:
            store_quotes = self._market_store.get_latest_quotes_from_store(
                list(self._quote_symbols())
            )
            if store_quotes:
                merged = self._build_fallback_quotes()
                merged.update({sym: self._enrich_quote_meta(q) for sym, q in store_quotes.items()})
                self._quote_cache = merged
                self._has_store_quotes = True
                self._quote_source = "moex_replay"
            else:
                self._quote_cache = self._build_fallback_quotes()
                self._has_store_quotes = False
                self._quote_source = "market_closed" if not session.is_open else "simulated"

        should_fetch_live = self._allow_live_moex and (
            force_live or (now_mono - self._last_live_fetch_monotonic) >= _LIVE_QUOTE_TTL_SEC
        )
        if should_fetch_live:
            self._last_live_fetch_monotonic = now_mono
            try:
                live = await self._moex_client.fetch_live_quotes(list(ALL_UNIVERSE_TICKERS))
                has_prices = any(q.last_price is not None for q in live.values())
                if live and has_prices:
                    merged = dict(self._quote_cache)
                    for sym, quote in live.items():
                        if quote.last_price is not None:
                            merged[sym] = self._enrich_quote_meta(quote)
                    self._quote_cache = merged
                    if session.is_open:
                        self._quote_source = "moex_live"
                    elif self._quote_source == "moex_live":
                        self._quote_source = (
                            "moex_replay" if self._has_store_quotes else "market_closed"
                        )
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "MOEX live quote fetch unavailable (%s); using %s",
                    redact_secrets(type(exc).__name__),
                    self._quote_source,
                )

        if not session.is_open and self._quote_source == "moex_live":
            self._quote_source = "moex_replay" if self._has_store_quotes else "market_closed"

        effective_source = self._effective_paper_source(session)
        ordered = [
            self._quote_cache[sym] for sym in self._quote_symbols() if sym in self._quote_cache
        ]
        return ordered, effective_source

    async def get_tickers(self) -> list[Quote]:
        quotes, _ = await self.refresh_quotes()
        return quotes

    def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        limit: int = 500,
    ) -> list[Candle]:
        clamped_limit = min(max(limit, 1), 2000)
        return self._market_store.get_candles(
            ticker.upper().strip(),
            timeframe,
            limit=clamped_limit,
        )

    async def get_orderbook(
        self, ticker: str, depth: int = 10, *, fresh: bool = False
    ) -> Orderbook:
        symbol = ticker.upper().strip()
        broker = self.active_broker
        if fresh and broker.mode != BrokerMode.PAPER:
            if not isinstance(broker, TInvestAdapter):
                raise BrokerError("Fresh T-Invest order book unavailable")
            return await broker.get_orderbook(symbol, depth=depth, fresh=True)
        if broker.mode != BrokerMode.PAPER:
            try:
                if isinstance(broker, TInvestAdapter):
                    provider = self.stream_provider
                    if isinstance(provider, TInvestAdaptiveStreamProvider):
                        return await provider.fetch_orderbook(symbol, depth=depth)
                return await broker.get_orderbook(symbol, depth=depth)
            except (BrokerError, BrokerAuthError) as exc:
                logger.warning(
                    "T-Invest orderbook unavailable for %s (%s); falling back to replay.",
                    symbol,
                    redact_secrets(str(exc)),
                )
        quotes, source = await self.refresh_quotes()
        quote_map = {q.ticker: q for q in quotes}
        quote = quote_map.get(symbol)
        wide_inst = (
            self._wide_feed.get_instrument(symbol)
            if self._wide_feed is not None and hasattr(self._wide_feed, "get_instrument")
            else None
        )
        if quote is not None and quote.last_price is not None and quote.last_price > ZERO:
            mid_price = quote.last_price
        elif (
            wide_inst is not None
            and getattr(wide_inst, "last_price", None) is not None
            and wide_inst.last_price > ZERO
        ):
            mid_price = wide_inst.last_price
        else:
            mid_price = FALLBACK_PRICES.get(symbol, Decimal("100.00"))
        meta = DEFAULT_TICKER_META.get(symbol)
        lot_size = (
            meta.lot_size if meta is not None else int(getattr(wide_inst, "lot_size", 1) or 1)
        )
        return build_simulated_orderbook(
            symbol,
            mid_price,
            depth=depth,
            lot_size=lot_size,
            step_seed=self._tick_seq,
            source=source,
        )

    async def get_microstructure(
        self,
        ticker: str,
        *,
        wall_multiple: Decimal = Decimal("2.8"),
    ) -> MicrostructureSnapshot:
        """Compute live orderbook & tape microstructure metrics for ``ticker``."""
        symbol = ticker.upper().strip() or "SBER"
        orderbook = await self.get_orderbook(symbol, depth=10)
        tape = await self.get_tape(symbol, limit=_TAPE_MAX_LEN)
        return analyze_microstructure(orderbook, tape, wall_multiple=wall_multiple)

    async def get_portfolio(self, *, fresh: bool = False) -> PortfolioSummary:
        halted = self.is_trading_halted()
        broker = self.active_broker
        summary = (
            await broker.get_portfolio(fresh=True)
            if fresh and isinstance(broker, TInvestAdapter)
            else await broker.get_portfolio()
        )
        summary.trading_halted = halted
        if broker is self.active_broker:
            self._soak_portfolio = summary
        return summary

    def soak_observations(self) -> tuple[PortfolioSummary | None, int | None, int]:
        """Cached observations only; never initiate a broker call for a watchdog poll."""
        summary = self._soak_portfolio
        broker = self.active_broker
        account_id: str | None = getattr(broker, "account_id", None)
        if summary and (
            summary.broker_mode != self.active_mode or summary.account_id != account_id
        ):
            summary = None
        orders = self._soak_open_orders
        count = orders[2] if orders and orders[0] is broker and orders[1] == account_id else None
        return summary, count, len(self._ws_client_cursors)

    def get_broker_status(self) -> dict[str, Any]:
        with self._session_factory() as session:
            profiles = {p.mode: p for p in session.execute(select(BrokerProfile)).scalars().all()}

        connections: list[BrokerConnectionInfo] = []
        tinvest_info: BrokerConnectionInfo | None = None
        for mode in BrokerMode:
            profile = profiles.get(mode.value)
            if mode == BrokerMode.PAPER:
                connections.append(
                    BrokerConnectionInfo(
                        mode=mode,
                        connected=True,
                        account_id=(profile.account_id if profile else DEFAULT_PAPER_ACCOUNT_ID),
                        account_name=(DEFAULT_PAPER_ACCOUNT_NAME),
                        token_masked="не требуется",
                        is_sandbox=True,
                        verified_at=profile.verified_at if profile else None,
                        message="Локальный виртуальный счёт с комиссией 0,05%.",
                    )
                )
                continue

            vault_key = vault_key_for_mode(mode)
            token = self._vault.get_token(vault_key)
            connected = token is not None
            info = BrokerConnectionInfo(
                mode=mode,
                connected=connected,
                account_id=profile.account_id if profile else None,
                account_name=profile.label if profile else _MODE_LABELS[mode],
                token_masked=mask_token(token),
                is_sandbox=(mode == BrokerMode.TINVEST_SANDBOX),
                verified_at=profile.verified_at if profile and connected else None,
                message=(
                    "Токен сохранён в защищённом хранилище ОС (DPAPI)."
                    if connected
                    else "Токен не подключён."
                ),
            )
            connections.append(info)
            if connected and (mode == self._active_mode or tinvest_info is None):
                tinvest_info = info

        return {
            "mode": self._active_mode.value,
            "available_modes": [m.value for m in BrokerMode],
            "allow_live_trading": bool(self._settings.allow_live_trading),
            "is_live": self._active_mode == BrokerMode.TINVEST_LIVE,
            "trading_halted": self.is_trading_halted(),
            "connections": [c.model_dump(mode="json") for c in connections],
            "tinvest": tinvest_info.model_dump(mode="json") if tinvest_info else None,
            "reconciliation_status": self.get_reconciliation_status(),
        }

    async def connect_tinvest(
        self,
        token: str,
        preferred_mode: BrokerMode | None = None,
    ) -> BrokerConnectionInfo:
        if preferred_mode == BrokerMode.PAPER:
            raise BrokerError("Для режима Paper токен Т-Инвестиций не требуется.")

        info = await TInvestAdapter.verify_and_detect(
            token,
            preferred_mode=preferred_mode,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
        )
        vault_key = vault_key_for_mode(info.mode)
        self._vault.set_token(vault_key, token.strip())

        now = utc_now()
        with self._session_factory() as session:
            profiles = session.execute(select(BrokerProfile)).scalars().all()
            found = False
            for profile in profiles:
                if profile.mode == info.mode.value:
                    profile.account_id = info.account_id
                    profile.label = info.account_name or _MODE_LABELS[info.mode]
                    profile.token_ref = vault_key
                    profile.verified_at = info.verified_at or now
                    profile.is_active = True
                    profile.updated_at = now
                    found = True
                else:
                    profile.is_active = False
                    profile.updated_at = now
            if not found:
                session.add(
                    BrokerProfile(
                        mode=info.mode.value,
                        label=info.account_name or _MODE_LABELS[info.mode],
                        account_id=info.account_id,
                        token_ref=vault_key,
                        is_active=True,
                        verified_at=info.verified_at or now,
                        updated_at=now,
                    )
                )
            session.commit()

        self._stop_push_streams_except(None)
        self._tinvest_streams.pop(info.mode, None)
        self._tinvest_adapters[info.mode] = TInvestAdapter(
            mode=info.mode,
            token=token.strip(),
            account_id=info.account_id,
            account_name=info.account_name,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
            fat_finger_max_deviation_pct=self._settings.fat_finger_max_deviation_pct,
            fat_finger_max_order_rub=self._settings.fat_finger_max_order_rub,
            live_spec_ttl_sec=self._settings.live_spec_ttl_sec,
            audit_callback=self._record_risk_audit,
        )
        self._active_mode = info.mode
        logger.info("Connected T-Invest mode=%s masked=%s", info.mode.value, info.token_masked)
        return info

    def switch_mode(
        self,
        mode: BrokerMode,
        *,
        confirm_phrase: str | None = None,
        reconciliation_ok: bool | None = None,
    ) -> dict[str, Any]:
        if mode == BrokerMode.TINVEST_LIVE:
            if not self._settings.allow_live_trading:
                raise BrokerError(
                    "Режим tinvest_live заблокирован политикой безопасности "
                    "(TRADECURSOR_ALLOW_LIVE_TRADING=false)."
                )
            if (confirm_phrase or "").strip() != "LIVE":
                raise BrokerError(
                    "Для переключения в tinvest_live требуется точное "
                    "подтверждение confirm_phrase='LIVE'."
                )
            if reconciliation_ok is not True:
                raise BrokerError(
                    "Для переключения в tinvest_live требуется успешный "
                    "проход ReconciliationService."
                )

        if mode != BrokerMode.PAPER:
            token = self._vault.get_token(vault_key_for_mode(mode))
            if not token:
                raise BrokerAuthError(
                    "Сначала подключите токен Т-Инвестиций для выбранного режима."
                )
            profile_acc_id, profile_label = self._get_profile_account(mode)
            self._tinvest_adapters[mode] = TInvestAdapter(
                mode=mode,
                token=token,
                account_id=profile_acc_id,
                account_name=profile_label,
                sandbox_url=self._settings.tinvest_sandbox_url,
                prod_url=self._settings.tinvest_prod_url,
                transport=self._tinvest_transport,
                fat_finger_max_deviation_pct=self._settings.fat_finger_max_deviation_pct,
                fat_finger_max_order_rub=self._settings.fat_finger_max_order_rub,
                live_spec_ttl_sec=self._settings.live_spec_ttl_sec,
                audit_callback=self._record_risk_audit,
            )

        now = utc_now()
        with self._session_factory() as session:
            for profile in session.execute(select(BrokerProfile)).scalars().all():
                profile.is_active = profile.mode == mode.value
                profile.updated_at = now
            session.commit()

        self._active_mode = mode
        self._stop_push_streams_except(None if mode == BrokerMode.PAPER else mode)
        self._was_broker_degraded = False
        if mode == BrokerMode.TINVEST_LIVE and self._on_enter_live_mode is not None:
            try:
                self._on_enter_live_mode()
            except Exception as exc:  # noqa: BLE001
                logger.warning("on_enter_live_mode hook failed: %s", redact_secrets(str(exc)))
        return self.get_broker_status()

    def get_risk_status(self) -> dict[str, Any]:
        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            if risk is None:
                now = utc_now()
                risk = RiskSetting(
                    trading_halted=False,
                    max_position_pct=Decimal("25.00"),
                    max_daily_loss_rub=Decimal("50000.00"),
                    updated_at=now,
                    reason=None,
                )
                session.add(risk)
                session.commit()
                session.refresh(risk)
            return {
                "trading_halted": risk.trading_halted,
                "reason": risk.reason,
                "max_position_pct": format(risk.max_position_pct, "f"),
                "max_daily_loss_rub": format(risk.max_daily_loss_rub, "f"),
                "cancelled_orders_count": self._last_cancelled_count,
                "notice": self._last_risk_notice,
                "updated_at": risk.updated_at.isoformat(),
            }

    async def set_kill_switch(self, active: bool, reason: str | None = None) -> dict[str, Any]:
        cancelled = 0
        broker_stops_cancelled = 0
        conditional_cancelled = 0
        oto_disarmed = 0
        notice: str | None = None
        if active:
            if self._conditional_cancel_all is not None:
                try:
                    conditional_cancelled = int(self._conditional_cancel_all())
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Failed to cancel conditional orders on Kill Switch: %s",
                        redact_secrets(str(exc)),
                    )
            if self._oto_disarm_all is not None:
                try:
                    oto_disarmed = int(self._oto_disarm_all(reason="kill_switch", kill_switch=True))
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Failed to disarm OTO orders on Kill Switch: %s",
                        redact_secrets(str(exc)),
                    )
            try:
                broker = self.active_broker
                cancel_active_only = getattr(broker, "cancel_all_active_only", None)
                cancel_all_stops = getattr(broker, "cancel_all_stop_orders", None)
                if callable(cancel_active_only):
                    cancelled = int(await cancel_active_only())
                else:
                    cancelled = int(await broker.cancel_all_orders())
                if callable(cancel_all_stops):
                    try:
                        broker_stops_cancelled = int(await cancel_all_stops())
                    except (BrokerError, BrokerAuthError) as stop_exc:
                        logger.warning(
                            "Failed to cancel broker stop orders on Kill Switch: %s",
                            redact_secrets(str(stop_exc)),
                        )
                total_cancelled = (
                    cancelled + broker_stops_cancelled + conditional_cancelled + oto_disarmed
                )
                parts = [f"активных: {cancelled}"]
                if broker_stops_cancelled > 0:
                    parts.append(f"серверных стопов: {broker_stops_cancelled}")
                if conditional_cancelled > 0:
                    parts.append(f"локальных условных: {conditional_cancelled}")
                if oto_disarmed > 0:
                    parts.append(f"OTO снято: {oto_disarmed}")
                notice = f"Отменено заявок ({total_cancelled}): " + ", ".join(parts) + "."
            except ReadOnlyBrokerError:
                cancelled = 0
                broker_stops_cancelled = 0
                notice = (
                    "Торговля остановлена локально. "
                    "В режиме T-Invest Read-Only отмена заявок у брокера заблокирована"
                    + (
                        f" (отменено локальных условных: {conditional_cancelled}, "
                        f"OTO снято: {oto_disarmed})."
                        if (conditional_cancelled > 0 or oto_disarmed > 0)
                        else "."
                    )
                )
            except (BrokerError, BrokerAuthError) as exc:
                cancelled = 0
                broker_stops_cancelled = 0
                notice = (
                    "Торговля остановлена локально, но отмена заявок у брокера "
                    f"завершилась ошибкой: {redact_secrets(str(exc))}"
                )
            cancelled += broker_stops_cancelled + conditional_cancelled + oto_disarmed
        else:
            notice = "Блокировка торговли снята пользователем."

        now = utc_now()
        clean_reason = reason.strip() if reason else None
        if active and not clean_reason:
            clean_reason = "Экстренная остановка (Kill Switch)"
        if not active:
            clean_reason = None

        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            if risk is None:
                risk = RiskSetting(
                    trading_halted=active,
                    max_position_pct=Decimal("25.00"),
                    max_daily_loss_rub=Decimal("50000.00"),
                    updated_at=now,
                    reason=clean_reason,
                )
                session.add(risk)
            else:
                risk.trading_halted = active
                risk.reason = clean_reason
                risk.updated_at = now
            session.commit()

        self._last_cancelled_count = cancelled
        self._last_risk_notice = notice
        return self.get_risk_status()

    async def reset_paper_account(self) -> PortfolioSummary:
        summary = await self._paper.reset_account()
        summary.trading_halted = self.is_trading_halted()
        return summary

    def _apply_micro_ticks(self, base_quotes: list[Quote], seq: int) -> list[Quote]:
        now = datetime.now(tz=UTC)
        ticked: list[Quote] = []
        for idx, quote in enumerate(base_quotes):
            if quote.last_price is None or quote.last_price <= ZERO:
                ticked.append(quote)
                continue
            offset_bps = _MICRO_TICK_OFFSETS_BPS[(seq + idx) % len(_MICRO_TICK_OFFSETS_BPS)]
            if offset_bps == ZERO:
                ticked.append(quote.model_copy(update={"updated_at": now}))
                continue
            delta = quote.last_price * offset_bps / _TEN_THOUSAND
            new_last = q2(quote.last_price + delta)
            if new_last <= ZERO:
                new_last = quote.last_price
            chg_abs, chg_pct = compute_change(new_last, quote.prev_close)
            ticked.append(
                quote.model_copy(
                    update={
                        "last_price": new_last,
                        "change_abs": chg_abs,
                        "change_pct": chg_pct,
                        "updated_at": now,
                    }
                )
            )
        return ticked

    async def build_ws_message(
        self,
        ticker: str,
        *,
        msg_type: str = "tick",
        client_id: str = "default",
    ) -> dict[str, Any]:
        """Build a real-time WebSocket snapshot or tick payload."""
        symbol = ticker.upper().strip() or "SBER"
        session = self.get_session_status()
        sim_active = self._simulator_enabled
        is_paused_closed = (
            self._active_mode == BrokerMode.PAPER and not session.is_open and not sim_active
        )

        base_quotes, source = await self.refresh_quotes()
        # Never inject artificial micro-tick jitter on top of live MOEX quotes!
        should_apply_ticks = msg_type == "tick" and (
            sim_active
            or (session.is_open and self._active_mode == BrokerMode.PAPER and source != "moex_live")
        )
        if should_apply_ticks:
            self._tick_seq += 1

        quotes = (
            self._apply_micro_ticks(base_quotes, self._tick_seq)
            if should_apply_ticks
            else base_quotes
        )
        quote_map = {q.ticker: q for q in quotes}
        price_overrides = {
            q.ticker: q.last_price
            for q in quotes
            if q.last_price is not None and q.last_price > ZERO
        }
        prev_overrides = {
            q.ticker: q.prev_close
            for q in quotes
            if q.prev_close is not None and q.prev_close > ZERO
        }

        if self._active_mode != BrokerMode.PAPER:
            orderbook = await self.get_orderbook(symbol, depth=10)
            ob_source = "simulator" if sim_active else orderbook.source
            tape = await self.get_tape(symbol, limit=_TAPE_MAX_LEN)
            fill_events: list[OrderUpdateEvent] = []
        else:
            fill_events = []
            if not is_paused_closed:
                for quote in quotes:
                    if quote.last_price is not None and quote.last_price > ZERO:
                        fill_events.extend(
                            self._paper.check_and_fill_limit_orders(quote.ticker, quote.last_price)
                        )
                        stop_results = await self._paper.evaluate_stop_orders(
                            quote.ticker, quote.last_price, now_utc=self._clock()
                        )
                        for result in stop_results:
                            fill_events.append(
                                OrderUpdateEvent(
                                    event="FILLED",
                                    order_id=result.order_id,
                                    ticker=result.ticker,
                                    side=result.side,
                                    order_type="MARKET",
                                    lots=result.lots,
                                    quantity=result.quantity,
                                    price=result.price,
                                    status="FILLED",
                                    ts=result.executed_at,
                                    message="Paper broker-server stop executed.",
                                )
                            )
                        if self._conditional_evaluator is not None and self._is_module_enabled(
                            "conditional_orders"
                        ):
                            try:
                                eval_result = self._conditional_evaluator(
                                    quote.ticker, quote.last_price
                                )
                                if inspect.isawaitable(eval_result):
                                    await eval_result
                            except Exception as exc:  # noqa: BLE001
                                logger.debug(
                                    "Conditional evaluator failed for %s: %s",
                                    quote.ticker,
                                    redact_secrets(str(exc)),
                                )
            active_quote = quote_map.get(symbol)
            mid_price = (
                active_quote.last_price
                if active_quote is not None
                and active_quote.last_price is not None
                and active_quote.last_price > ZERO
                else FALLBACK_PRICES.get(symbol, Decimal("100.00"))
            )
            meta = DEFAULT_TICKER_META.get(symbol)
            ob_source = source
            if is_paused_closed:
                cached_ob = self._last_paper_orderbooks.get(symbol)
                if cached_ob is not None and cached_ob.source == ob_source:
                    orderbook = cached_ob
                else:
                    built_ob = build_simulated_orderbook(
                        symbol,
                        mid_price,
                        depth=10,
                        lot_size=meta.lot_size if meta else 1,
                        step_seed=0,
                        source=ob_source,
                    )
                    if active_quote is not None:
                        built_ob = built_ob.model_copy(
                            update={"updated_at": active_quote.updated_at}
                        )
                    orderbook = built_ob
                    _bounded_set(self._last_paper_orderbooks, symbol, orderbook)
                tape = list(self._last_paper_tapes.get(symbol, []))
            else:
                orderbook = build_simulated_orderbook(
                    symbol,
                    mid_price,
                    depth=10,
                    lot_size=meta.lot_size if meta else 1,
                    step_seed=self._tick_seq,
                    source=ob_source,
                )
                _bounded_set(self._last_paper_orderbooks, symbol, orderbook)
                if should_apply_ticks and self._is_module_enabled("intraday_micro"):
                    tape = self._paper_stream.record_tick_prints(symbol, mid_price, count=2)
                    _bounded_set(self._last_paper_tapes, symbol, list(tape))
                elif self._is_module_enabled("intraday_micro"):
                    tape = await self._paper_stream.fetch_tape(symbol, limit=_TAPE_MAX_LEN)
                    _bounded_set(self._last_paper_tapes, symbol, list(tape))
                else:
                    tape = []

        # Push limit-fill events into the multi-client log so all WS clients receive them.
        for fill_ev in fill_events:
            self.push_order_update(fill_ev)
            if (
                self._transaction_service is not None
                and fill_ev.event == "FILLED"
                and fill_ev.price is not None
                and fill_ev.price > ZERO
            ):
                update_fn = getattr(self._transaction_service, "update_transaction_fill", None)
                if callable(update_fn):
                    update_fn(fill_ev.order_id, fill_ev.price, status="FILLED")
            if fill_ev.event in ("FILLED", "PARTIAL") and self._oto_order_callback is not None:
                try:
                    oto_res = self._oto_order_callback(
                        fill_ev.order_id,
                        status=fill_ev.event,
                        filled_lots=fill_ev.lots,
                        fill_price=fill_ev.price,
                    )
                    if inspect.isawaitable(oto_res):
                        await oto_res
                except Exception as exc:  # noqa: BLE001
                    logger.warning("OTO fill hook failed: %s", redact_secrets(str(exc)))

        all_order_events = self._drain_order_updates(client_id=client_id)
        serialized_events = [ev.model_dump(mode="json") for ev in all_order_events]
        bot_signals = self._drain_bot_signals(client_id=client_id)
        alert_events = self._drain_alert_events(client_id=client_id)
        news_shock_events = self._drain_news_shock_events(client_id=client_id)
        notification_events = self._drain_notifications(client_id=client_id)

        halted = self.is_trading_halted()
        broker_error: str | None = None
        portfolio_payload: dict[str, Any] | None = None
        feed_status = self.feed_status
        if self._active_mode == BrokerMode.PAPER:
            portfolio = self._paper.build_portfolio_summary(
                price_overrides=price_overrides,
                prev_close_overrides=prev_overrides,
                trading_halted_override=halted,
            )
            portfolio_payload = portfolio.model_dump(mode="json")
        else:
            try:
                portfolio = await self.active_broker.get_portfolio()
                portfolio.trading_halted = halted
                portfolio_payload = portfolio.model_dump(mode="json")
                if self._was_broker_degraded:
                    self._was_broker_degraded = False
                    if self._on_broker_recovered is not None:
                        try:
                            rec_res = self._on_broker_recovered()
                            if inspect.isawaitable(rec_res):
                                await rec_res
                        except Exception as rec_exc:  # noqa: BLE001
                            logger.debug(
                                "Broker recovery reconciliation hook failed: %s",
                                redact_secrets(str(rec_exc)),
                            )
            except (BrokerError, BrokerAuthError) as exc:
                # Never silently substitute Paper portfolio when T-Invest fails!
                self._was_broker_degraded = True
                broker_error = redact_secrets(str(exc))
                feed_status = "broker_degraded"
                portfolio_payload = None

        microstructure = analyze_microstructure(orderbook, tape[:_TAPE_MAX_LEN])
        if self._active_mode == BrokerMode.PAPER and symbol in self._paper_stream._session_cvd_lots:
            sess_lots, sess_rub = self._paper_stream.get_session_cvd(symbol)
            microstructure = microstructure.model_copy(
                update={"cvd_lots": sess_lots, "cvd_rub": sess_rub}
            )
        if is_paused_closed and ob_source == "moex_live":
            ob_source = "moex_replay" if self._has_store_quotes else "market_closed"

        now_dt = self._clock()
        active_q = quote_map.get(symbol)
        quote_age_sec: float | None = None
        is_stale = False
        if active_q is not None and active_q.updated_at is not None:
            q_dt = (
                active_q.updated_at
                if active_q.updated_at.tzinfo is not None
                else active_q.updated_at.replace(tzinfo=UTC)
            )
            quote_age_sec = round(max(0.0, (now_dt - q_dt).total_seconds()), 1)
            if (
                session.is_open
                and not sim_active
                and quote_age_sec > self._stale_threshold_sec
                and feed_status == "moex_live"
            ):
                is_stale = True
                feed_status = "STALE"

        return {
            "type": msg_type,
            "ticker": symbol,
            "ts": now_dt.isoformat(),
            "server_ts_ms": int(now_dt.timestamp() * 1000),
            "quote_age_sec": quote_age_sec,
            "is_stale": is_stale,
            "source": ob_source,
            "feed_status": feed_status,
            **self.get_transport_status(),
            "broker_error": broker_error,
            "simulator_enabled": sim_active,
            "session_is_open": session.is_open,
            "quotes": [q.model_dump(mode="json") for q in quotes],
            "orderbook": orderbook.model_dump(mode="json"),
            "tape": [p.model_dump(mode="json") for p in tape[:_TAPE_MAX_LEN]],
            "microstructure": microstructure.model_dump(mode="json"),
            "order_update": serialized_events[-1] if serialized_events else None,
            "order_updates": serialized_events,
            "bot_signals": bot_signals,
            "alert_events": alert_events,
            "news_shock_events": news_shock_events,
            "notification_events": notification_events,
            "portfolio_summary": portfolio_payload,
            "trading_halted": halted,
            "reconciliation_status": self.get_reconciliation_status(),
        }
