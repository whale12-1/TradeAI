"""Async REST adapter for T-Investments API (Sandbox and strict Read-Only)."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import importlib.util
import json
import logging
import random
import ssl
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from email.utils import parsedate_to_datetime
from typing import Any, Literal, cast

import httpx

from src.brokers.base import (
    AccountAccessLevel,
    AccountStatus,
    BrokerAccount,
    BrokerAuthError,
    BrokerConnectionInfo,
    BrokerError,
    BrokerStopOrder,
    FatFingerError,
    MaxLotsView,
    OrderRequest,
    OrderResult,
    ReadOnlyBrokerError,
    ReplaceOrderResult,
    StopOrderKind,
    StopOrderRequest,
    StopOrderResult,
)
from src.core.logging import mask_token, redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.domain.instruments import get_instrument_spec
from src.domain.margin_limits import MarginLimitsView
from src.domain.models import (
    ZERO,
    ActiveOrder,
    BrokerMode,
    Candle,
    Orderbook,
    OrderbookLevel,
    OrderSide,
    PortfolioSummary,
    Position,
    TapePrint,
    Timeframe,
    compute_spread,
    q2,
    q4,
)
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)

_NANO_SCALE = Decimal("1000000000")
_SVC_PREFIX = "tinkoff.public.invest.api.contract.v1."

DEFAULT_SANDBOX_URL = "https://sandbox-invest-public-api.tinkoff.ru/rest"
DEFAULT_PROD_URL = "https://invest-public-api.tinkoff.ru/rest"

_TINVEST_CANDLE_INTERVALS: dict[Timeframe, tuple[str, timedelta]] = {
    Timeframe.M1: ("CANDLE_INTERVAL_1_MIN", timedelta(days=1)),
    Timeframe.M5: ("CANDLE_INTERVAL_5_MIN", timedelta(days=1)),
    Timeframe.M15: ("CANDLE_INTERVAL_15_MIN", timedelta(days=1)),
    Timeframe.H1: ("CANDLE_INTERVAL_HOUR", timedelta(days=7)),
    Timeframe.H4: ("CANDLE_INTERVAL_4_HOUR", timedelta(days=30)),
    Timeframe.D1: ("CANDLE_INTERVAL_DAY", timedelta(days=365)),
}


def _clean_candle_price(value: Decimal) -> Decimal:
    dec = q4(value)
    normalized = dec.normalize()
    if normalized == 0:
        return Decimal("0.00")
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return q2(dec)
    return normalized


def _ensure_utc_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


_H2_AVAILABLE = importlib.util.find_spec("h2") is not None


def _parse_iso_ts(raw: Any) -> datetime:
    if isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(tz=UTC)


def parse_quotation(q: dict[str, Any] | None) -> Decimal | None:
    """Convert a T-Invest ``Quotation`` / ``MoneyValue`` dict into exact ``Decimal``."""
    if not q or not isinstance(q, dict):
        return None
    raw_units = q.get("units", 0)
    raw_nano = q.get("nano", 0)
    if raw_units is None and raw_nano is None:
        return None
    try:
        units = Decimal(str(raw_units)) if raw_units not in (None, "") else ZERO
        nano = Decimal(str(raw_nano)) if raw_nano not in (None, "") else ZERO
    except Exception:  # noqa: BLE001
        return None
    return units + (nano / _NANO_SCALE)


def _decimal_to_quotation(value: Decimal) -> dict[str, Any]:
    """Encode an exact ``Decimal`` as a T-Invest ``Quotation`` payload."""
    units = int(value)
    nano = int(((value - Decimal(units)) * _NANO_SCALE).quantize(Decimal("1"), ROUND_HALF_UP))
    return {"units": str(units), "nano": nano}


def _snap_to_price_step(value: Decimal, price_step: Decimal) -> Decimal:
    """Snap a ``Decimal`` price to the instrument's ``price_step`` tick grid."""
    if price_step <= ZERO:
        return q4(value)
    ticks = (value / price_step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    snapped = ticks * price_step
    return snapped if snapped > ZERO else price_step


def _build_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "x-app-name": "tradecursor.desktop",
    }


def _extract_error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            msg = data.get("message") or data.get("description") or data.get("error")
            if msg:
                return redact_secrets(str(msg))
    except ValueError:
        pass
    return redact_secrets(response.text[:240] or f"HTTP {response.status_code}")


def _pick_first_account(accounts: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    if not accounts:
        return None, None
    preferred = next(
        (acc for acc in accounts if acc.get("status") == "ACCOUNT_STATUS_OPEN"),
        accounts[0],
    )
    acc_id = str(preferred.get("id") or "") or None
    acc_name = str(preferred.get("name") or "") or None
    return acc_id, acc_name


DEFAULT_FAT_FINGER_MAX_DEVIATION_PCT = Decimal("5.00")
DEFAULT_FAT_FINGER_MAX_ORDER_RUB = Decimal("2000000.00")
DEFAULT_LIVE_SPEC_TTL_SEC = 300.0
_FUTURES_MONTH_CODES = frozenset("FGHJKMNQUVXZ")


@dataclass(frozen=True, slots=True)
class FrontMonthResolution:
    """Resolved live front-month contract for a continuous commodity ticker."""

    symbolic_ticker: str
    contract_ticker: str
    instrument_id: str
    last_trade_date: str
    days_to_expiry: int
    lot: int = 1
    min_price_increment: Decimal | None = None
    min_price_increment_amount: Decimal | None = None
    initial_margin_rub: Decimal | None = None
    roll_warning: bool = False


def select_front_month_contract(
    symbolic_ticker: str,
    futures_payload: list[dict[str, Any]],
    *,
    min_days_to_expiry: int = 5,
    roll_warning_days: int = 8,
    now_utc: datetime | None = None,
) -> FrontMonthResolution | None:
    """Pure causal selector picking the earliest liquid dated contract >= ``min_days_to_expiry``.

    Strictly matches standard 4-char MOEX tickers ``<PREFIX><MONTH_CODE><DIGIT>``
    (e.g. ``BRF7``, ``NGF7``, ``SVH7``, ``GDH7``) so mini contracts like ``BMF7`` are
    never confused with benchmark contracts.
    """
    symbol = symbolic_ticker.upper().strip()
    spec = get_instrument_spec(symbol)
    prefix = spec.underlying_prefix or symbol.removesuffix("_CONT")
    if len(prefix) != 2:
        return None
    ref_dt = _ensure_utc_dt(now_utc) if now_utc is not None else datetime.now(tz=UTC)
    ref_date = ref_dt.date()

    candidates: list[tuple[str, int, dict[str, Any]]] = []
    for item in futures_payload:
        if not isinstance(item, dict):
            continue
        if item.get("apiTradeAvailableFlag") is False:
            continue
        ticker = str(item.get("ticker") or "").upper().strip()
        if (
            len(ticker) != 4
            or not ticker.startswith(prefix)
            or ticker[2] not in _FUTURES_MONTH_CODES
            or not ticker[3].isdigit()
        ):
            continue
        raw_last = str(item.get("lastTradeDate") or "").strip()
        if len(raw_last) < 10:
            continue
        try:
            exp_date = datetime.fromisoformat(raw_last.replace("Z", "+00:00")).date()
        except ValueError:
            continue
        days_left = (exp_date - ref_date).days
        if days_left < min_days_to_expiry:
            continue
        uid = str(item.get("uid") or item.get("figi") or "").strip()
        if not uid:
            continue
        candidates.append((exp_date.isoformat(), days_left, item))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], str(x[2].get("ticker") or "")))
    exp_iso, days_left, chosen = candidates[0]
    raw_lot = chosen.get("lot")
    lot_val = int(raw_lot) if isinstance(raw_lot, (int, float)) and raw_lot > 0 else 1
    return FrontMonthResolution(
        symbolic_ticker=symbol,
        contract_ticker=str(chosen.get("ticker") or "").upper().strip(),
        instrument_id=str(chosen.get("uid") or chosen.get("figi") or "").strip(),
        last_trade_date=exp_iso,
        days_to_expiry=days_left,
        lot=lot_val,
        min_price_increment=parse_quotation(chosen.get("minPriceIncrement")),
        min_price_increment_amount=parse_quotation(chosen.get("minPriceIncrementAmount")),
        initial_margin_rub=parse_quotation(chosen.get("initialMarginOnBuy")),
        roll_warning=days_left <= roll_warning_days,
    )


@dataclass(slots=True)
class LiveInstrumentSpec:
    """Cached live instrument metadata fetched from T-Invest with TTL."""

    instrument_id: str
    ticker: str
    lot: int
    min_price_increment: Decimal | None
    trading_status: str
    fetched_at: float


@dataclass(slots=True)
class PendingExitRetry:
    """Deferred reduce-only exit order queued for exponential-backoff retry."""

    client_order_id: str
    order: OrderRequest
    bot_id: str | None = None
    reason: str = ""
    attempts: int = 0
    max_attempts: int = 12
    next_retry_at: datetime | None = None
    last_error: str | None = None
    status: Literal["PENDING", "COMPLETED", "CANCELLED", "EXHAUSTED"] = "PENDING"
    created_at: datetime | None = None


class PendingExitRetryQueue:
    """Exponential-backoff retry queue for reduce-only exits rejected during clearing / 5xx."""

    def __init__(
        self,
        *,
        base_delay_sec: float = 5.0,
        max_delay_sec: float = 300.0,
    ) -> None:
        self._base_delay_sec = max(0.1, float(base_delay_sec))
        self._max_delay_sec = max(self._base_delay_sec, float(max_delay_sec))
        self._items: dict[str, PendingExitRetry] = {}
        self._completed_ids: set[str] = set()

    def enqueue(
        self,
        order: OrderRequest,
        *,
        client_order_id: str | None = None,
        bot_id: str | None = None,
        reason: str = "",
        last_error: str | None = None,
        now_utc: datetime | None = None,
        max_attempts: int = 12,
    ) -> PendingExitRetry:
        """Enqueue a reduce-only exit with deduplication by ``client_order_id``."""
        now = _ensure_utc_dt(now_utc) if now_utc is not None else datetime.now(tz=UTC)
        cid = (
            client_order_id or order.client_order_id or f"exit:{order.ticker}:{order.side.value}"
        ).strip()
        if cid in self._completed_ids:
            return PendingExitRetry(
                client_order_id=cid,
                order=order,
                bot_id=bot_id,
                reason=reason,
                status="COMPLETED",
                created_at=now,
            )
        existing = self._items.get(cid)
        if existing is not None:
            existing.last_error = last_error or existing.last_error
            return existing
        normalized_order = order.model_copy(update={"client_order_id": cid, "reduce_only": True})
        item = PendingExitRetry(
            client_order_id=cid,
            order=normalized_order,
            bot_id=bot_id,
            reason=reason,
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            next_retry_at=now + timedelta(seconds=self._base_delay_sec),
            last_error=last_error,
            status="PENDING",
            created_at=now,
        )
        self._items[cid] = item
        return item

    def list_pending(self) -> list[dict[str, Any]]:
        return [
            {
                "client_order_id": item.client_order_id,
                "ticker": item.order.ticker,
                "side": item.order.side.value,
                "lots": item.order.lots,
                "bot_id": item.bot_id,
                "reason": item.reason,
                "attempts": item.attempts,
                "max_attempts": item.max_attempts,
                "next_retry_at": item.next_retry_at.isoformat() if item.next_retry_at else None,
                "last_error": item.last_error,
                "status": item.status,
            }
            for item in self._items.values()
            if item.status == "PENDING"
        ]

    def cancel_all(self, *, reason: str = "Kill Switch") -> int:
        cancelled = 0
        for item in self._items.values():
            if item.status == "PENDING":
                item.status = "CANCELLED"
                item.last_error = reason
                cancelled += 1
        self._items.clear()
        return cancelled

    async def process_due(
        self,
        executor: Callable[[OrderRequest], Awaitable[OrderResult]],
        *,
        now_utc: datetime | None = None,
        kill_switch_active: bool = False,
    ) -> list[dict[str, Any]]:
        """Retry all due exit orders; cancel all immediately if Kill Switch is active."""
        if kill_switch_active:
            cancelled = self.cancel_all(reason="Kill Switch active")
            return [{"event": "CANCELLED_ALL", "count": cancelled}] if cancelled else []

        now = _ensure_utc_dt(now_utc) if now_utc is not None else datetime.now(tz=UTC)
        outcomes: list[dict[str, Any]] = []
        for cid, item in list(self._items.items()):
            if item.status != "PENDING":
                self._items.pop(cid, None)
                continue
            if item.next_retry_at is not None and now < item.next_retry_at:
                continue
            item.attempts += 1
            try:
                result = await executor(item.order)
                item.status = "COMPLETED"
                self._completed_ids.add(cid)
                self._items.pop(cid, None)
                outcomes.append(
                    {
                        "client_order_id": cid,
                        "ticker": item.order.ticker,
                        "bot_id": item.bot_id,
                        "status": "COMPLETED",
                        "order_id": result.order_id,
                        "attempts": item.attempts,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                err_text = redact_secrets(str(exc))
                item.last_error = err_text
                if item.attempts >= item.max_attempts:
                    item.status = "EXHAUSTED"
                    self._items.pop(cid, None)
                    outcomes.append(
                        {
                            "client_order_id": cid,
                            "ticker": item.order.ticker,
                            "bot_id": item.bot_id,
                            "status": "EXHAUSTED",
                            "error": err_text,
                            "attempts": item.attempts,
                        }
                    )
                else:
                    delay = min(
                        self._max_delay_sec,
                        self._base_delay_sec * (2 ** max(0, item.attempts - 1)),
                    )
                    item.next_retry_at = now + timedelta(seconds=delay)
                    outcomes.append(
                        {
                            "client_order_id": cid,
                            "ticker": item.order.ticker,
                            "bot_id": item.bot_id,
                            "status": "RETRY_SCHEDULED",
                            "error": err_text,
                            "attempts": item.attempts,
                            "next_retry_at": item.next_retry_at.isoformat(),
                        }
                    )
        return outcomes


_ACCOUNT_READS = frozenset(
    {
        "OperationsService/GetPortfolio",
        "OperationsService/GetPositions",
        "OrdersService/GetOrders",
        "SandboxService/GetSandboxPortfolio",
        "SandboxService/GetSandboxPositions",
        "SandboxService/GetSandboxOrders",
        "StopOrdersService/GetStopOrders",
    }
)
_READ_TTLS = dict.fromkeys(_ACCOUNT_READS, 0.65) | {
    "MarketDataService/GetOrderBook": 0.25,
    "InstrumentsService/FindInstrument": 1.0,
}
_RETRYABLE = _READ_TTLS.keys() | {
    "OrdersService/CancelOrder",
    "SandboxService/CancelSandboxOrder",
    "StopOrdersService/CancelStopOrder",
}
_TRANSIENT_STATUS = {429, 502, 503, 504}


def _retry_delay(attempt: int, response: httpx.Response | None) -> float:
    delay: float = random.uniform(0.2, 0.4) * (1 << attempt)
    if response is None or response.status_code != 429:
        return delay
    header = response.headers.get("Retry-After", "").strip()
    if header.isascii() and header.isdecimal() and len(header) <= 10:
        return max(delay, float(header))
    try:
        retry_at = parsedate_to_datetime(header)
        return max(delay, (_ensure_utc_dt(retry_at) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        # An oversized numeric delay is beyond our retry budget, not permission to retry early.
        return float("inf") if header.isdecimal() else delay


class TInvestHTTPError(BrokerError):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"Ошибка API Т-Инвестиций ({status_code}): {message}")


class TInvestAdapter:
    """T-Investments REST adapter (``tinvest_sandbox``, ``tinvest_readonly``, ``tinvest_live``)."""

    def __init__(
        self,
        *,
        mode: BrokerMode,
        token: str,
        account_id: str | None = None,
        account_name: str | None = None,
        sandbox_url: str = DEFAULT_SANDBOX_URL,
        prod_url: str = DEFAULT_PROD_URL,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        candle_page_delay_sec: float = 0.05,
        fat_finger_max_deviation_pct: Decimal = DEFAULT_FAT_FINGER_MAX_DEVIATION_PCT,
        fat_finger_max_order_rub: Decimal = DEFAULT_FAT_FINGER_MAX_ORDER_RUB,
        live_spec_ttl_sec: float = DEFAULT_LIVE_SPEC_TTL_SEC,
        audit_callback: Callable[[str, str, str | None], None] | None = None,
    ) -> None:
        if mode not in (
            BrokerMode.TINVEST_SANDBOX,
            BrokerMode.TINVEST_READONLY,
            BrokerMode.TINVEST_LIVE,
        ):
            raise ValueError(f"Unsupported T-Invest mode: {mode}")
        clean_token = token.strip()
        if not clean_token:
            raise BrokerAuthError("Токен Т-Инвестиций не задан.")

        self._mode = mode
        self._token = clean_token
        self._account_id = account_id
        self._account_name = account_name
        clean_sandbox_url = sandbox_url.rstrip("/")
        clean_prod_url = prod_url.rstrip("/")
        if not clean_sandbox_url.startswith("https://"):
            raise ValueError("sandbox_url must use https:// (insecure http:// is forbidden).")
        if not clean_prod_url.startswith("https://"):
            raise ValueError("prod_url must use https:// (insecure http:// is forbidden).")
        self._sandbox_url = clean_sandbox_url
        self._prod_url = clean_prod_url
        self._timeout = timeout
        self._transport = transport
        self._candle_page_delay_sec = max(0.0, float(candle_page_delay_sec))
        self._fat_finger_max_deviation_pct = Decimal(str(fat_finger_max_deviation_pct))
        self._fat_finger_max_order_rub = Decimal(str(fat_finger_max_order_rub))
        self._live_spec_ttl_sec = max(0.0, float(live_spec_ttl_sec))
        self._audit_callback = audit_callback
        # Maps MOEX ticker -> (instrument_id, lot_size) (legacy accessor kept in sync)
        self._instrument_cache: dict[str, tuple[str, int]] = {}
        # TTL-cached live instrument specs (lot, min_price_increment, trading_status)
        self._live_spec_cache: dict[str, LiveInstrumentSpec] = {}
        # Last known market prices for pre-flight Fat-Finger deviation guard
        self._last_price_cache: dict[str, Decimal] = {}
        self._max_lots_cache: dict[str, tuple[float, MaxLotsView]] = {}
        self._max_cache_size: int = 256
        self._exit_retry_queue = PendingExitRetryQueue()
        self._read_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._read_locks = tuple(asyncio.Lock() for _ in range(32))
        self._account_epoch = 0
        self._mutations_in_flight = 0

    def _invalidate_account_reads(self) -> None:
        self._account_epoch += 1
        # The cache is bounded; keep market-data entries independent of order traffic.
        for key in tuple(self._read_cache):
            if key.split("\n", 1)[0] in _ACCOUNT_READS:
                del self._read_cache[key]

    def _bounded_cache_put(self, cache: dict[str, Any], key: str, value: Any) -> None:
        if key in cache:
            cache[key] = value
            return
        if len(cache) >= self._max_cache_size:
            oldest = next(iter(cache), None)
            if oldest is not None:
                cache.pop(oldest, None)
        cache[key] = value

    @property
    def mode(self) -> BrokerMode:
        return self._mode

    @property
    def account_id(self) -> str | None:
        return self._account_id

    @property
    def account_name(self) -> str | None:
        return self._account_name

    @staticmethod
    def _parse_account(raw: dict[str, Any], active_id: str | None) -> BrokerAccount | None:
        account_id = str(raw.get("id") or "").strip()
        if not account_id:
            return None
        raw_type = str(raw.get("type") or "").upper()
        account_type: Literal["BROKER", "IIS", "SANDBOX", "PAPER", "OTHER"]
        if "IIS" in raw_type:
            account_type = "IIS"
        elif "BROKER" in raw_type:
            account_type = "BROKER"
        else:
            account_type = "OTHER"
        raw_status = str(raw.get("status") or "").upper()
        status: AccountStatus = (
            "OPEN"
            if raw_status.endswith("OPEN")
            else "CLOSED"
            if raw_status.endswith("CLOSED")
            else "NEW"
            if raw_status.endswith("NEW")
            else "UNKNOWN"
        )
        raw_access = str(raw.get("accessLevel") or "").upper()
        access: AccountAccessLevel = (
            "FULL_ACCESS"
            if raw_access.endswith("FULL_ACCESS")
            else "READ_ONLY"
            if raw_access.endswith("READ_ONLY")
            else "NO_ACCESS"
            if raw_access.endswith("NO_ACCESS")
            else "UNKNOWN"
        )
        opened_at: datetime | None = None
        raw_opened = raw.get("openedDate")
        if isinstance(raw_opened, str) and raw_opened.strip():
            try:
                opened_at = datetime.fromisoformat(raw_opened.replace("Z", "+00:00"))
            except ValueError:
                opened_at = None
        return BrokerAccount(
            account_id=account_id,
            name=str(raw.get("name") or account_id),
            account_type=account_type,
            status=status,
            access_level=access,
            is_active=account_id == active_id,
            opened_at=opened_at,
        )

    async def get_accounts(self) -> list[BrokerAccount]:
        endpoint = (
            "SandboxService/GetSandboxAccounts"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "UsersService/GetAccounts"
        )
        data = await self._post_json(endpoint, {})
        raw_accounts = data.get("accounts")
        rows = raw_accounts if isinstance(raw_accounts, list) else []
        result: list[BrokerAccount] = []
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            parsed = self._parse_account(raw, self._account_id)
            if parsed is not None:
                if self._mode == BrokerMode.TINVEST_SANDBOX:
                    parsed.account_type = "SANDBOX"
                    parsed.status = "OPEN" if parsed.status == "UNKNOWN" else parsed.status
                    parsed.access_level = "FULL_ACCESS"
                result.append(parsed)
        return result

    async def select_account(self, account_id: str) -> BrokerAccount:
        requested = account_id.strip()
        if not requested:
            raise BrokerError("account_id не должен быть пустым.")
        accounts = await self.get_accounts()
        selected = next((item for item in accounts if item.account_id == requested), None)
        if selected is None:
            raise BrokerError("Выбранный счёт отсутствует в текущем контуре Т-Инвестиций.")
        if selected.status != "OPEN":
            raise BrokerError("Выбранный счёт не открыт и не может стать активным.")
        if selected.access_level == "NO_ACCESS":
            raise BrokerError("Для выбранного счёта отсутствуют права доступа.")
        self._account_id = selected.account_id
        self._account_name = selected.name
        selected.is_active = True
        return selected

    @property
    def base_url(self) -> str:
        return self._sandbox_url if self._mode == BrokerMode.TINVEST_SANDBOX else self._prod_url

    def _assert_writable(self) -> None:
        """Hard safety gate: block all mutating operations before any HTTP call."""
        if self._mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError(
                "Режим T-Invest Read-Only: отправка, изменение и отмена заявок "
                "физически заблокированы."
            )

    def _make_client(self) -> httpx.AsyncClient:
        verify: ssl.SSLContext | bool = create_ssl_context() if self._transport is None else True
        use_http2 = _H2_AVAILABLE and self._transport is None
        proxy_kwargs: dict[str, Any] = (
            outbound_proxy_kwargs(self.base_url) if self._transport is None else {}
        )
        return httpx.AsyncClient(
            timeout=self._timeout,
            transport=self._transport,
            headers=_build_headers(self._token),
            verify=verify,
            http2=use_http2,
            **proxy_kwargs,
        )

    async def _post_json(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
        mutating: bool = False,
        fresh: bool = False,
    ) -> dict[str, Any]:
        if mutating:
            self._assert_writable()
            self._invalidate_account_reads()
            self._mutations_in_flight += 1
            try:
                return await self._request_json(endpoint, payload, base_url=base_url)
            finally:
                self._mutations_in_flight -= 1
                self._invalidate_account_reads()
        ttl = _READ_TTLS.get(endpoint)
        if ttl is None or fresh:
            return await self._request_json(endpoint, payload, base_url=base_url)
        account_read = endpoint in _ACCOUNT_READS
        key = f"{endpoint}\n{base_url or self.base_url}\n{json.dumps(payload, sort_keys=True)}"
        async with self._read_locks[hash(key) % len(self._read_locks)]:
            epoch = self._account_epoch
            can_cache = not account_read or not self._mutations_in_flight
            cached = self._read_cache.get(key) if can_cache else None
            if cached is not None and cached[0] > time.monotonic():
                return copy.deepcopy(cached[1])
            data = await self._request_json(endpoint, payload, base_url=base_url)
            if can_cache and (not account_read or epoch == self._account_epoch):
                self._bounded_cache_put(
                    self._read_cache, key, (time.monotonic() + ttl, copy.deepcopy(data))
                )
            return data

    async def _request_json(
        self, endpoint: str, payload: dict[str, Any], *, base_url: str | None
    ) -> dict[str, Any]:
        url = f"{(base_url or self.base_url).rstrip('/')}/{_SVC_PREFIX}{endpoint}"
        try:
            async with self._make_client() as client:
                response = await self._post_with_retry(client, url, endpoint, payload)
        except httpx.HTTPError as exc:
            detail = redact_secrets(str(exc))
            logger.warning("T-Invest transport error on %s: %s", endpoint, detail)
            raise BrokerError(f"Ошибка соединения с Т-Инвестициями: {detail}") from None

        if response.status_code in (401, 403):
            msg = _extract_error_message(response)
            raise BrokerAuthError(f"Токен Т-Инвестиций отклонён: {msg}")
        if response.status_code >= 400:
            msg = _extract_error_message(response)
            raise TInvestHTTPError(response.status_code, msg)
        try:
            data: Any = response.json()
        except ValueError:
            raise BrokerError("Некорректный JSON-ответ от API Т-Инвестиций.") from None
        if not isinstance(data, dict):
            raise BrokerError("Неожиданный формат ответа от API Т-Инвестиций.")
        return data

    @staticmethod
    async def _post_with_retry(
        client: httpx.AsyncClient, url: str, endpoint: str, payload: dict[str, Any]
    ) -> httpx.Response:
        # Bound additional latency, even when Retry-After is longer than the API budget.
        deadline = time.monotonic() + 4.0
        for attempt in range(3):
            try:
                response = await client.post(url, json=payload)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                delay = _retry_delay(attempt, None)
                if (
                    endpoint not in _RETRYABLE
                    or attempt == 2
                    or time.monotonic() + delay >= deadline
                ):
                    raise
            else:
                if (
                    endpoint not in _RETRYABLE
                    or response.status_code not in _TRANSIENT_STATUS
                    or attempt == 2
                ):
                    return response
                delay = _retry_delay(attempt, response)
                if time.monotonic() + delay >= deadline:
                    return response
            logger.info(
                "Retrying T-Invest %s after transient failure (attempt %d)", endpoint, attempt + 2
            )
            await asyncio.sleep(delay)
        raise AssertionError("T-Invest retry budget exhausted without a result")

    @classmethod
    async def verify_and_detect(
        cls,
        token: str,
        *,
        preferred_mode: BrokerMode | None = None,
        sandbox_url: str = DEFAULT_SANDBOX_URL,
        prod_url: str = DEFAULT_PROD_URL,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> BrokerConnectionInfo:
        """Probe T-Invest endpoints to classify a token as sandbox or read-only prod."""
        clean = token.strip()
        if not clean:
            raise BrokerAuthError("Токен Т-Инвестиций не задан.")

        masked = mask_token(clean)
        headers = _build_headers(clean)
        now = datetime.now(tz=UTC)

        async def _probe(base: str, endpoint: str) -> dict[str, Any]:
            url = f"{base.rstrip('/')}/{_SVC_PREFIX}{endpoint}"
            verify: ssl.SSLContext | bool = create_ssl_context() if transport is None else True
            proxy_kwargs: dict[str, Any] = outbound_proxy_kwargs(url) if transport is None else {}
            async with httpx.AsyncClient(
                timeout=timeout,
                transport=transport,
                headers=headers,
                verify=verify,
                **proxy_kwargs,
            ) as client:
                response = await client.post(url, json={})
            if response.status_code in (401, 403):
                raise BrokerAuthError(_extract_error_message(response))
            if response.status_code >= 400:
                raise BrokerError(_extract_error_message(response))
            parsed: Any = response.json()
            if not isinstance(parsed, dict):
                raise BrokerError("Неожиданный формат ответа API.")
            return parsed

        async def _check_sandbox() -> BrokerConnectionInfo:
            data = await _probe(sandbox_url, "SandboxService/GetSandboxAccounts")
            raw_accounts = data.get("accounts")
            accounts = raw_accounts if isinstance(raw_accounts, list) else []
            acc_id, acc_name = _pick_first_account(accounts)
            return BrokerConnectionInfo(
                mode=BrokerMode.TINVEST_SANDBOX,
                connected=True,
                account_id=acc_id,
                account_name=acc_name or "Sandbox счёт",
                token_masked=masked,
                is_sandbox=True,
                verified_at=now,
                message=(
                    "Подключена песочница Т-Инвестиций."
                    if acc_id
                    else "Токен песочницы подтверждён (открытых счетов пока нет)."
                ),
            )

        async def _check_readonly() -> BrokerConnectionInfo:
            await _probe(prod_url, "UsersService/GetInfo")
            data = await _probe(prod_url, "UsersService/GetAccounts")
            raw_accounts = data.get("accounts")
            accounts = raw_accounts if isinstance(raw_accounts, list) else []
            acc_id, acc_name = _pick_first_account(accounts)
            return BrokerConnectionInfo(
                mode=BrokerMode.TINVEST_READONLY,
                connected=True,
                account_id=acc_id,
                account_name=acc_name or "Брокерский счёт (Read-Only)",
                token_masked=masked,
                is_sandbox=False,
                verified_at=now,
                message=(
                    "Токен подтверждён в режиме Read-Only: заявки и отмены физически заблокированы."
                ),
            )

        if preferred_mode == BrokerMode.TINVEST_SANDBOX:
            try:
                return await _check_sandbox()
            except httpx.HTTPError as exc:
                raise BrokerError(
                    f"Не удалось связаться с песочницей Т-Инвестиций: {redact_secrets(str(exc))}"
                ) from None

        if preferred_mode == BrokerMode.TINVEST_READONLY:
            try:
                return await _check_readonly()
            except httpx.HTTPError as exc:
                raise BrokerError(
                    f"Не удалось связаться с API Т-Инвестиций: {redact_secrets(str(exc))}"
                ) from None

        # Auto-detect: probe prod first (read-only), fall back to sandbox.
        prod_error: Exception | None = None
        try:
            return await _check_readonly()
        except (BrokerAuthError, BrokerError, httpx.HTTPError, ValueError) as exc:
            prod_error = exc

        try:
            return await _check_sandbox()
        except (BrokerAuthError, BrokerError, httpx.HTTPError, ValueError) as sandbox_exc:
            if isinstance(prod_error, BrokerAuthError) or isinstance(sandbox_exc, BrokerAuthError):
                raise BrokerAuthError(
                    "Токен отклонён и боевым контуром, и песочницей Т-Инвестиций."
                ) from None
            detail = redact_secrets(str(sandbox_exc))
            raise BrokerError(f"Не удалось проверить токен Т-Инвестиций: {detail}") from None

    async def open_sandbox_account(self, name: str = "TradeCursor Sandbox") -> str:
        """Open a new sandbox account via SandboxService/OpenSandboxAccount."""
        if self._mode != BrokerMode.TINVEST_SANDBOX:
            raise BrokerError("Открытие счёта доступно только в режиме tinvest_sandbox.")
        payload: dict[str, Any] = {"name": name.strip()} if name.strip() else {}
        data = await self._post_json("SandboxService/OpenSandboxAccount", payload, mutating=True)
        acc_id = str(data.get("accountId") or "").strip()
        if not acc_id:
            raise BrokerError("Песочница Т-Инвестиций не вернула accountId.")
        self._account_id = acc_id
        self._account_name = name.strip() or "Sandbox счёт"
        return acc_id

    async def sandbox_pay_in(self, amount_rub: Decimal) -> Decimal:
        """Top up the active sandbox account in RUB via SandboxService/SandboxPayIn."""
        if self._mode != BrokerMode.TINVEST_SANDBOX:
            raise BrokerError("Пополнение песочницы доступно только в режиме tinvest_sandbox.")
        if amount_rub <= ZERO:
            raise BrokerError("Сумма пополнения должна быть положительной.")
        account_id, _ = await self._ensure_account()
        quotation = _decimal_to_quotation(q2(amount_rub))
        data = await self._post_json(
            "SandboxService/SandboxPayIn",
            {
                "accountId": account_id,
                "amount": {
                    "currency": "rub",
                    "units": quotation["units"],
                    "nano": quotation["nano"],
                },
            },
            mutating=True,
        )
        balance = parse_quotation(data.get("balance"))
        return q2(balance) if balance is not None else ZERO

    async def _ensure_account(self) -> tuple[str, str]:
        if self._account_id:
            fallback_name = (
                "Sandbox счёт" if self._mode == BrokerMode.TINVEST_SANDBOX else "Read-Only счёт"
            )
            return self._account_id, self._account_name or fallback_name

        if self._mode == BrokerMode.TINVEST_SANDBOX:
            data = await self._post_json("SandboxService/GetSandboxAccounts", {})
        else:
            data = await self._post_json("UsersService/GetAccounts", {})
        raw_accounts = data.get("accounts")
        accounts = raw_accounts if isinstance(raw_accounts, list) else []
        acc_id, acc_name = _pick_first_account(accounts)
        if not acc_id:
            raise BrokerError("В Т-Инвестициях не найдено ни одного доступного счёта.")
        self._account_id = acc_id
        self._account_name = acc_name or (
            "Sandbox счёт" if self._mode == BrokerMode.TINVEST_SANDBOX else "Read-Only счёт"
        )
        return acc_id, self._account_name

    @property
    def exit_retry_queue(self) -> PendingExitRetryQueue:
        return self._exit_retry_queue

    def _record_audit(
        self, event_type: str, reason: str, previous_value: str | None = None
    ) -> None:
        if self._audit_callback is not None:
            with contextlib.suppress(Exception):
                self._audit_callback(event_type, reason, previous_value)

    async def resolve_front_month_contract(
        self,
        symbolic_ticker: str,
        *,
        min_days_to_expiry: int = 5,
        roll_warning_days: int = 8,
        now_utc: datetime | None = None,
    ) -> FrontMonthResolution:
        """Resolve a continuous commodity symbol (``BR_CONT`` etc.) to front-month."""
        symbol = symbolic_ticker.upper().strip()
        data = await self._post_json(
            "InstrumentsService/Futures",
            {"instrumentStatus": "INSTRUMENT_STATUS_BASE"},
        )
        raw_items = data.get("instruments")
        items = raw_items if isinstance(raw_items, list) else []
        res = select_front_month_contract(
            symbol,
            items,
            min_days_to_expiry=min_days_to_expiry,
            roll_warning_days=roll_warning_days,
            now_utc=now_utc,
        )
        if res is None:
            raise BrokerError(
                f"Не найден активный контракт для {symbol} (запас >= {min_days_to_expiry} дн.)."
            )
        return res

    async def get_live_instrument_spec(
        self,
        ticker: str,
        *,
        force_refresh: bool = False,
    ) -> LiveInstrumentSpec:
        """Fetch and TTL-cache live instrument specs (lot, tick size, trading status)."""
        symbol = ticker.upper().strip()
        meta_spec = get_instrument_spec(symbol)
        if meta_spec.is_continuous_future:
            fm = await self.resolve_front_month_contract(symbol)
            spec_obj = LiveInstrumentSpec(
                instrument_id=fm.instrument_id,
                ticker=fm.contract_ticker,
                lot=fm.lot,
                min_price_increment=fm.min_price_increment,
                trading_status="SECURITY_TRADING_STATUS_NORMAL_TRADING",
                fetched_at=time.monotonic(),
            )
            self._bounded_cache_put(self._live_spec_cache, symbol, spec_obj)
            self._bounded_cache_put(self._instrument_cache, symbol, (fm.instrument_id, fm.lot))
            return spec_obj
        now_mono = time.monotonic()
        cached_spec = self._live_spec_cache.get(symbol)
        if (
            not force_refresh
            and cached_spec is not None
            and (now_mono - cached_spec.fetched_at) < self._live_spec_ttl_sec
        ):
            return cached_spec

        data = await self._post_json(
            "InstrumentsService/FindInstrument",
            {
                "query": symbol,
                "apiTradeAvailableFlag": True,
            },
        )
        raw_items = data.get("instruments")
        items = raw_items if isinstance(raw_items, list) else []
        chosen: dict[str, Any] | None = None
        preferred_boards = ("TQBR", "RFUD", "TQOB", "TQCB", "SPBFUT", "SPBDMFUT")
        for board in preferred_boards:
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_ticker = str(item.get("ticker") or "").upper()
                class_code = str(item.get("classCode") or "").upper()
                if item_ticker == symbol and class_code == board:
                    chosen = item
                    break
            if chosen is not None:
                break
        if chosen is None:
            for item in items:
                if isinstance(item, dict) and str(item.get("ticker") or "").upper() == symbol:
                    chosen = item
                    break
        if chosen is None:
            raise BrokerError(f"Инструмент {symbol} не найден в Т-Инвестициях.")

        instrument_id = str(chosen.get("uid") or chosen.get("figi") or "")
        if not instrument_id:
            raise BrokerError(f"У инструмента {symbol} отсутствует uid/figi.")
        raw_lot = chosen.get("lot")
        default_lot = DEFAULT_TICKER_META[symbol].lot_size if symbol in DEFAULT_TICKER_META else 1
        lot_size = (
            int(raw_lot) if isinstance(raw_lot, (int, float)) and raw_lot > 0 else default_lot
        )
        # A sandbox instrument lookup can report a unit lot for a known
        # multi-unit instrument. Keep sandbox execution and portfolio sizing
        # on the same lot size as the pre-trade engine in that case.
        if self._mode == BrokerMode.TINVEST_SANDBOX and lot_size == 1 and default_lot > 1:
            lot_size = default_lot
        min_inc = parse_quotation(chosen.get("minPriceIncrement"))
        trading_status = str(chosen.get("tradingStatus") or "SECURITY_TRADING_STATUS_UNSPECIFIED")
        spec_obj = LiveInstrumentSpec(
            instrument_id=instrument_id,
            ticker=symbol,
            lot=lot_size,
            min_price_increment=min_inc,
            trading_status=trading_status,
            fetched_at=now_mono,
        )
        self._bounded_cache_put(self._live_spec_cache, symbol, spec_obj)
        self._bounded_cache_put(self._instrument_cache, symbol, (instrument_id, lot_size))
        return spec_obj

    async def find_instrument(self, ticker: str) -> tuple[str, int]:
        """Resolve a MOEX ticker (share, futures, or bond) to ``(instrument_id, lot_size)``."""
        symbol = ticker.upper().strip()
        cached_spec = self._live_spec_cache.get(symbol)
        if (
            cached_spec is not None
            and (time.monotonic() - cached_spec.fetched_at) < self._live_spec_ttl_sec
        ):
            return cached_spec.instrument_id, cached_spec.lot
        # Backward-compat: allow tests that pre-populate _instrument_cache directly
        if cached_spec is None and symbol in self._instrument_cache:
            return self._instrument_cache[symbol]
        live_spec = await self.get_live_instrument_spec(symbol)
        return live_spec.instrument_id, live_spec.lot

    async def get_max_lots(
        self,
        ticker: str,
        price: Decimal | None,
        account_id: str | None = None,
    ) -> MaxLotsView:
        symbol = ticker.upper().strip()
        cache_key = f"{account_id or self._account_id or ''}:{symbol}:{price or ''}"
        now_mono = time.monotonic()
        cached = self._max_lots_cache.get(cache_key)
        if cached is not None and (now_mono - cached[0]) < 30.0:
            return cached[1]
        stale = cached[1].model_copy(update={"data_status": "stale"}) if cached else None
        try:
            resolved_account = account_id
            if resolved_account is None:
                resolved_account, _ = await self._ensure_account()
            instrument_id, _ = await self.find_instrument(symbol)
            payload: dict[str, Any] = {
                "accountId": resolved_account,
                "instrumentId": instrument_id,
            }
            if price is not None:
                if price <= ZERO:
                    raise BrokerError("price должен быть положительным.")
                payload["price"] = _decimal_to_quotation(price)
            max_data, risk_data = await asyncio.wait_for(
                asyncio.gather(
                    self._post_json("OrdersService/GetMaxLots", payload),
                    self._post_json(
                        "InstrumentsService/GetRiskRates",
                        {"instrumentId": instrument_id},
                    ),
                ),
                timeout=min(max(self._timeout, 0.1), 5.0),
            )

            def _lots(block: Any) -> int | None:
                if not isinstance(block, dict):
                    return None
                raw = block.get("quantity")
                try:
                    return int(raw) if raw is not None else None
                except (TypeError, ValueError):
                    return None

            result = MaxLotsView(
                ticker=symbol,
                account_id=resolved_account,
                max_buy_lots=_lots(max_data.get("buyLimits")),
                max_sell_lots=_lots(max_data.get("sellLimits")),
                max_buy_margin_lots=_lots(max_data.get("buyMarginLimits")),
                max_sell_margin_lots=_lots(max_data.get("sellMarginLimits")),
                dlong=parse_quotation(risk_data.get("dlong")),
                dshort=parse_quotation(risk_data.get("dshort")),
                dlong_min=parse_quotation(risk_data.get("dlongMin")),
                dshort_min=parse_quotation(risk_data.get("dshortMin")),
                data_status="ok",
            )
            self._bounded_cache_put(self._max_lots_cache, cache_key, (now_mono, result))
            return result
        except (BrokerError, BrokerAuthError, httpx.HTTPError, TimeoutError):
            return stale or MaxLotsView(
                ticker=symbol,
                account_id=account_id or self._account_id,
                data_status="unavailable",
            )

    async def get_portfolio(self, *, fresh: bool = False) -> PortfolioSummary:
        account_id, account_name = await self._ensure_account()
        endpoint = (
            "SandboxService/GetSandboxPortfolio"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OperationsService/GetPortfolio"
        )
        payload = {"accountId": account_id, "currency": "RUB"}
        data = await self._post_json(endpoint, payload, fresh=fresh)
        now = datetime.now(tz=UTC)

        cash_rub = parse_quotation(data.get("totalAmountCurrencies")) or ZERO
        positions_value = ZERO
        gross_exposure = ZERO
        unrealized_total = ZERO
        variation_margin_total = ZERO
        accrued_interest_total = ZERO
        positions: list[Position] = []

        raw_positions = data.get("positions")
        pos_list = raw_positions if isinstance(raw_positions, list) else []
        for item in pos_list:
            if not isinstance(item, dict):
                continue
            inst_type = str(item.get("instrumentType") or "").lower()
            ticker = str(item.get("ticker") or item.get("figi") or "").upper()
            if inst_type == "currency":
                if cash_rub == ZERO and ticker in ("RUB", "RUB000UTSTOM"):
                    cur_qty = parse_quotation(item.get("quantity")) or ZERO
                    cash_rub = q2(cur_qty)
                continue

            meta = DEFAULT_TICKER_META.get(ticker)
            cached_instrument = self._instrument_cache.get(ticker)
            lot_size = cached_instrument[1] if cached_instrument else (meta.lot_size if meta else 1)
            qty_dec = parse_quotation(item.get("quantity"))
            lots_dec = parse_quotation(item.get("quantityLots"))
            # Portfolio quantity normally counts units. Sandbox can duplicate the
            # lot count in both fields. Compare exact quotations so an odd lot
            # (e.g. 5 units / 0.5 lots) is never rounded into an executable lot.
            if lots_dec is not None and (
                qty_dec is None
                or (
                    self._mode == BrokerMode.TINVEST_SANDBOX
                    and lot_size > 1
                    and qty_dec == lots_dec
                )
            ):
                qty_dec = lots_dec * Decimal(lot_size)
            if qty_dec is None:
                continue
            qty = int(qty_dec)
            if qty == 0:
                continue

            lots = int(qty_dec / Decimal(lot_size))
            avg_price = parse_quotation(item.get("averagePositionPrice")) or ZERO
            last_price = parse_quotation(item.get("currentPrice"))
            expected_yield = parse_quotation(item.get("expectedYield"))
            daily_yield = parse_quotation(item.get("dailyYield"))
            var_margin = parse_quotation(item.get("varMargin"))
            current_nkd = parse_quotation(item.get("currentNkd"))
            if var_margin is not None:
                variation_margin_total += var_margin
            if current_nkd is not None and inst_type == "bond":
                accrued_interest_total += current_nkd * abs(qty_dec)

            market_value = q2(qty_dec * last_price) if last_price is not None else None
            unrealized = q2(expected_yield) if expected_yield is not None else None
            if unrealized is None and market_value is not None and avg_price > ZERO:
                unrealized = q2(market_value - qty_dec * avg_price)
            cost_basis = abs(qty_dec * avg_price)
            unrealized_pct = (
                q2(unrealized / cost_basis * Decimal("100"))
                if unrealized is not None and cost_basis > ZERO
                else None
            )

            if market_value is not None:
                positions_value += market_value
                gross_exposure += abs(market_value)
            if unrealized is not None:
                unrealized_total += unrealized

            positions.append(
                Position(
                    ticker=ticker or "UNKNOWN",
                    name=meta.name if meta else ticker,
                    quantity=qty,
                    lots=lots,
                    lot_size=lot_size,
                    avg_price=q2(avg_price),
                    last_price=q2(last_price) if last_price is not None else None,
                    market_value=market_value,
                    unrealized_pnl=unrealized,
                    unrealized_pnl_pct=unrealized_pct,
                    daily_pnl=q2(daily_yield) if daily_yield is not None else None,
                )
            )

        reported_total = parse_quotation(data.get("totalAmountPortfolio"))
        total_equity = (
            q2(reported_total)
            if reported_total is not None and reported_total > ZERO
            else q2(cash_rub + positions_value)
        )
        daily_pnl_rub = sum(
            (p.daily_pnl for p in positions if p.daily_pnl is not None),
            ZERO,
        )
        daily_pnl_rub = q2(daily_pnl_rub)
        prev_equity = total_equity - daily_pnl_rub
        daily_pnl_pct = (
            q2(daily_pnl_rub / prev_equity * Decimal("100")) if prev_equity > ZERO else ZERO
        )

        # Real margin attributes via UsersService/GetMarginAttributes (fail-safe if disabled).
        liquid_portfolio_rub: Decimal | None = None
        starting_margin_rub = ZERO
        minimal_margin_rub = ZERO
        free_margin_rub: Decimal | None = q2(cash_rub)
        margin_enabled = False
        if self._mode != BrokerMode.TINVEST_SANDBOX:
            try:
                margin_data = await self._post_json(
                    "UsersService/GetMarginAttributes",
                    {"accountId": account_id},
                    mutating=False,
                )
                lp = parse_quotation(margin_data.get("liquidPortfolio"))
                sm = parse_quotation(margin_data.get("startingMargin"))
                mm = parse_quotation(margin_data.get("minimalMargin"))
                if lp is not None:
                    liquid_portfolio_rub = q2(lp)
                    margin_enabled = True
                if sm is not None:
                    starting_margin_rub = q2(sm)
                    margin_enabled = True
                if mm is not None:
                    minimal_margin_rub = q2(mm)
                if liquid_portfolio_rub is not None:
                    free_margin_rub = q2(liquid_portfolio_rub - starting_margin_rub)
            except (BrokerError, BrokerAuthError) as exc:
                logger.debug(
                    "GetMarginAttributes unavailable for account %s: %s",
                    account_id,
                    redact_secrets(str(exc)),
                )
        else:
            liquid_portfolio_rub = total_equity
            free_margin_rub = q2(cash_rub)

        denom = (
            liquid_portfolio_rub
            if liquid_portfolio_rub is not None and liquid_portfolio_rub > ZERO
            else total_equity
        )
        leverage_ratio = (
            q2(gross_exposure / denom) if denom > ZERO and gross_exposure > ZERO else ZERO
        )

        return PortfolioSummary(
            broker_mode=self._mode,
            account_id=account_id,
            account_name=account_name,
            cash_rub=q2(cash_rub),
            positions_value_rub=q2(positions_value),
            total_equity_rub=total_equity,
            daily_pnl_rub=daily_pnl_rub,
            daily_pnl_pct=daily_pnl_pct,
            unrealized_pnl_rub=q2(unrealized_total),
            commission_rate_pct=Decimal("0.05"),
            trading_halted=False,
            liquid_portfolio_rub=liquid_portfolio_rub,
            starting_margin_rub=starting_margin_rub,
            minimal_margin_rub=minimal_margin_rub,
            free_margin_rub=free_margin_rub,
            leverage_ratio=leverage_ratio,
            variation_margin_rub=q2(variation_margin_total),
            accrued_interest_rub=q2(accrued_interest_total),
            margin_enabled=margin_enabled,
            positions=positions,
            updated_at=now,
        )

    async def get_margin_limits(self) -> MarginLimitsView:
        account_id, _account_name = await self._ensure_account()
        now = datetime.now(tz=UTC)
        issues: list[str] = []
        portfolio: PortfolioSummary | None = None
        positions_data: dict[str, Any] | None = None
        margin_data: dict[str, Any] | None = None

        try:
            portfolio = await self.get_portfolio()
        except (BrokerError, BrokerAuthError):
            issues.append("PORTFOLIO_UNAVAILABLE")

        positions_endpoint = (
            "SandboxService/GetSandboxPositions"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OperationsService/GetPositions"
        )
        try:
            positions_data = await self._post_json(positions_endpoint, {"accountId": account_id})
        except (BrokerError, BrokerAuthError):
            issues.append("POSITIONS_UNAVAILABLE")

        if self._mode != BrokerMode.TINVEST_SANDBOX:
            try:
                margin_data = await self._post_json(
                    "UsersService/GetMarginAttributes", {"accountId": account_id}
                )
            except (BrokerError, BrokerAuthError):
                issues.append("MARGIN_ATTRIBUTES_UNAVAILABLE")
        else:
            issues.append("MARGIN_ATTRIBUTES_UNAVAILABLE")

        liquid = parse_quotation(margin_data.get("liquidPortfolio")) if margin_data else None
        starting = parse_quotation(margin_data.get("startingMargin")) if margin_data else None
        minimal = parse_quotation(margin_data.get("minimalMargin")) if margin_data else None
        sufficiency = (
            parse_quotation(margin_data.get("fundsSufficiencyLevel")) if margin_data else None
        )
        npr1 = q2(liquid - starting) if liquid is not None and starting is not None else None
        npr2 = q2(liquid - minimal) if liquid is not None and minimal is not None else None
        status: Literal["NORMAL", "CAUTION", "MARGIN_CALL", "UNAVAILABLE"]
        if npr2 is not None and npr2 < ZERO:
            status = "MARGIN_CALL"
        elif npr1 is not None and npr1 < ZERO:
            status = "CAUTION"
        elif npr1 is not None and npr2 is not None:
            status = "NORMAL"
        else:
            status = "UNAVAILABLE"

        cash_t0: Decimal | None = None
        blocked_orders: Decimal | None = None
        if positions_data is not None:
            # Securities balance is unblocked inventory, not total portfolio
            # quantity. GetPositions is used here for cash/blocked cash only.
            money = positions_data.get("money")
            money_rows = money if isinstance(money, list) else []
            rub_total = ZERO
            rub_seen = False
            for item in money_rows:
                if not isinstance(item, dict) or str(item.get("currency") or "").lower() != "rub":
                    continue
                value = parse_quotation(item)
                if value is not None:
                    rub_total += value
                    rub_seen = True
            if rub_seen:
                cash_t0 = q2(rub_total)
            blocked = positions_data.get("blocked")
            blocked_rows = blocked if isinstance(blocked, list) else []
            blocked_total = ZERO
            blocked_seen = False
            for item in blocked_rows:
                if not isinstance(item, dict) or str(item.get("currency") or "").lower() != "rub":
                    continue
                value = parse_quotation(item)
                if value is not None:
                    blocked_total += value
                    blocked_seen = True
            if blocked_seen:
                blocked_orders = q2(blocked_total)

        if cash_t0 is None and portfolio is not None:
            cash_t0 = portfolio.cash_rub
            issues.append("CASH_T0_FROM_PORTFOLIO")
        issues.extend(["CASH_T1_UNAVAILABLE", "BLOCKED_GO_UNAVAILABLE"])
        variation = portfolio.variation_margin_rub if portfolio is not None else None
        leverage = portfolio.leverage_ratio if portfolio is not None else None
        return MarginLimitsView(
            account_id=account_id,
            mode=self._mode,
            as_of=now,
            source=(
                "tinvest" if portfolio is not None or positions_data is not None else "unavailable"
            ),
            npr1_rub=npr1,
            npr2_rub=npr2,
            uds_pct=q2(sufficiency * Decimal("100")) if sufficiency is not None else None,
            margin_sufficiency_ratio=sufficiency,
            margin_status=status,
            leverage_ratio=leverage,
            cash_t0_rub=cash_t0,
            cash_t1_rub=None,
            free_cash_rub=npr1 if npr1 is not None else cash_t0,
            blocked_go_rub=None,
            blocked_orders_rub=blocked_orders,
            variation_margin_rub=variation,
            data_issues=list(dict.fromkeys(issues)),
        )

    async def get_orderbook(
        self, ticker: str, depth: int = 10, *, fresh: bool = False
    ) -> Orderbook:
        symbol = ticker.upper().strip()
        instrument_id, lot_size = await self.find_instrument(symbol)
        clamped_depth = min(max(depth, 1), 50)
        data = await self._post_json(
            "MarketDataService/GetOrderBook",
            {"instrumentId": instrument_id, "depth": clamped_depth},
            fresh=fresh,
        )

        def _parse_levels(raw: Any) -> list[OrderbookLevel]:
            levels: list[OrderbookLevel] = []
            if not isinstance(raw, list):
                return levels
            for entry in raw:
                if not isinstance(entry, dict):
                    continue
                price = parse_quotation(entry.get("price"))
                if price is None:
                    continue
                raw_qty = entry.get("quantity", 0)
                qty = int(raw_qty) if raw_qty is not None else 0
                total_rub = q2(price * Decimal(qty * lot_size))
                levels.append(OrderbookLevel(price=q2(price), quantity=qty, total_rub=total_rub))
            return levels

        bids = _parse_levels(data.get("bids"))
        asks = _parse_levels(data.get("asks"))
        spread_abs, spread_pct = compute_spread(bids, asks)

        upper = parse_quotation(data.get("limitUp"))
        lower = parse_quotation(data.get("limitDown"))
        upper = upper if upper is not None and upper.is_finite() and upper > 0 else None
        lower = lower if lower is not None and lower.is_finite() and lower > 0 else None
        if upper is not None and lower is not None and lower > upper:
            upper = lower = None
        raw_ts = data.get("orderbookTs")
        try:
            limits_as_of = datetime.fromisoformat(raw_ts) if isinstance(raw_ts, str) else None
        except ValueError:
            limits_as_of = None

        return Orderbook(
            ticker=symbol,
            bids=bids,
            asks=asks,
            spread_abs=spread_abs,
            spread_pct=spread_pct,
            updated_at=datetime.now(tz=UTC),
            source="tinvest_live",
            price_limit_up=upper,
            price_limit_down=lower,
            price_limits_as_of=limits_as_of,
        )

    async def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        only_complete: bool = True,
        rate_limit_delay_sec: float | None = None,
    ) -> list[Candle]:
        """Fetch paginated historical candles from T-Invest MarketDataService/GetCandles.

        Paginates by T-Invest API window limits for each timeframe, resolves shares/futures/bonds
        via multi-class ``find_instrument``, converts ``Quotation`` strictly to ``Decimal``,
        deduplicates by UTC timestamp, and gracefully skips empty windows without losing data.
        """
        symbol = ticker.upper().strip()
        if not symbol:
            return []
        start_utc = _ensure_utc_dt(start)
        end_utc = _ensure_utc_dt(end)
        if start_utc > end_utc:
            return []
        interval_spec = _TINVEST_CANDLE_INTERVALS.get(timeframe)
        if interval_spec is None:
            raise ValueError(f"Неподдерживаемый таймфрейм для T-Invest GetCandles: {timeframe!r}")
        interval_enum, max_window = interval_spec
        delay = (
            self._candle_page_delay_sec
            if rate_limit_delay_sec is None
            else max(0.0, float(rate_limit_delay_sec))
        )

        instrument_id, _lot_size = await self.find_instrument(symbol)
        by_ts: dict[datetime, Candle] = {}
        cursor = start_utc
        page_index = 0
        # Ensure deep multi-year 1h pagination (e.g. 3y = ~157 7-day pages) is not truncated.
        estimated_pages = int((end_utc - start_utc) / max_window) + 2
        max_pages = max(120, min(estimated_pages, 400))

        while cursor < end_utc and page_index < max_pages:
            window_end = min(cursor + max_window, end_utc)
            if page_index > 0 and delay > 0:
                await asyncio.sleep(delay)

            payload: dict[str, Any] = {
                "instrumentId": instrument_id,
                "from": cursor.isoformat().replace("+00:00", "Z"),
                "to": window_end.isoformat().replace("+00:00", "Z"),
                "interval": interval_enum,
            }
            try:
                data = await self._post_json(
                    "MarketDataService/GetCandles",
                    payload,
                    mutating=False,
                )
            except BrokerAuthError:
                raise
            except BrokerError as exc:
                logger.warning(
                    "T-Invest GetCandles failed for %s (%s, %s..%s): %s",
                    symbol,
                    timeframe.value,
                    cursor.isoformat(),
                    window_end.isoformat(),
                    redact_secrets(str(exc)),
                )
                if not by_ts:
                    raise
                break

            raw_candles = data.get("candles")
            entries = raw_candles if isinstance(raw_candles, list) else []
            for item in entries:
                if not isinstance(item, dict):
                    continue
                if only_complete and item.get("isComplete") is False:
                    continue
                raw_time = item.get("time")
                if not isinstance(raw_time, str) or not raw_time.strip():
                    continue
                try:
                    parsed_dt = datetime.fromisoformat(raw_time.strip().replace("Z", "+00:00"))
                    ts = (
                        parsed_dt if parsed_dt.tzinfo is not None else parsed_dt.replace(tzinfo=UTC)
                    )
                    ts = ts.astimezone(UTC)
                except ValueError:
                    continue
                if timeframe == Timeframe.D1:
                    ts = datetime(ts.year, ts.month, ts.day, tzinfo=UTC)

                open_px = parse_quotation(item.get("open"))
                high_px = parse_quotation(item.get("high"))
                low_px = parse_quotation(item.get("low"))
                close_px = parse_quotation(item.get("close"))
                if (
                    open_px is None
                    or high_px is None
                    or low_px is None
                    or close_px is None
                    or open_px <= ZERO
                    or high_px <= ZERO
                    or low_px <= ZERO
                    or close_px <= ZERO
                ):
                    continue

                raw_vol = item.get("volume", 0)
                try:
                    vol_dec = Decimal(str(raw_vol)) if raw_vol not in (None, "") else ZERO
                    if not vol_dec.is_finite() or vol_dec < ZERO:
                        vol_dec = ZERO
                except Exception:  # noqa: BLE001
                    vol_dec = ZERO

                by_ts[ts] = Candle(
                    ticker=symbol,
                    timeframe=timeframe,
                    ts=ts,
                    open=_clean_candle_price(open_px),
                    high=_clean_candle_price(high_px),
                    low=_clean_candle_price(low_px),
                    close=_clean_candle_price(close_px),
                    volume=vol_dec.quantize(Decimal("1"))
                    if vol_dec == vol_dec.to_integral_value()
                    else vol_dec.normalize(),
                )

            cursor = window_end
            page_index += 1

        return [by_ts[ts] for ts in sorted(by_ts)]

    async def get_last_prices(self, tickers: list[str]) -> dict[str, Decimal]:
        """Fetch latest prices for MOEX tickers via MarketDataService/GetLastPrices."""
        uid_to_ticker: dict[str, str] = {}
        instrument_ids: list[str] = []
        for raw in tickers:
            sym = raw.upper().strip()
            if not sym:
                continue
            try:
                inst_id, _ = await self.find_instrument(sym)
            except BrokerError:
                continue
            uid_to_ticker[inst_id] = sym
            instrument_ids.append(inst_id)

        if not instrument_ids:
            return {}

        data = await self._post_json(
            "MarketDataService/GetLastPrices",
            {"instrumentId": instrument_ids},
        )
        raw_prices = data.get("lastPrices")
        entries = raw_prices if isinstance(raw_prices, list) else []
        prices: dict[str, Decimal] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            inst_uid = str(entry.get("instrumentUid") or entry.get("figi") or "")
            mapped_sym = uid_to_ticker.get(inst_uid)
            if not mapped_sym:
                continue
            px = parse_quotation(entry.get("price"))
            if px is not None and px > ZERO:
                prices[mapped_sym] = q2(px)
                self._bounded_cache_put(self._last_price_cache, mapped_sym, q2(px))
        return prices

    async def get_last_trades(self, ticker: str, *, limit: int = 30) -> list[TapePrint]:
        """Fetch recent anonymized tape prints via MarketDataService/GetLastTrades."""
        symbol = ticker.upper().strip()
        instrument_id, lot_size = await self.find_instrument(symbol)
        now = datetime.now(tz=UTC)
        from_ts = now - timedelta(minutes=15)
        data = await self._post_json(
            "MarketDataService/GetLastTrades",
            {
                "instrumentId": instrument_id,
                "from": from_ts.isoformat().replace("+00:00", "Z"),
                "to": now.isoformat().replace("+00:00", "Z"),
            },
        )
        raw_trades = data.get("trades")
        entries = raw_trades if isinstance(raw_trades, list) else []
        prints: list[TapePrint] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            price = parse_quotation(item.get("price"))
            if price is None or price <= ZERO:
                continue
            raw_qty = item.get("quantity", 0)
            try:
                lots = int(raw_qty)
            except (TypeError, ValueError):
                lots = 0
            if lots <= 0:
                continue
            raw_dir = str(item.get("direction") or "").upper()
            side: Literal["BUY", "SELL"] = "SELL" if "SELL" in raw_dir else "BUY"
            px = q2(price)
            notional = q2(px * Decimal(lots * max(lot_size, 1)))
            prints.append(
                TapePrint(
                    ts=_parse_iso_ts(item.get("time")),
                    price=px,
                    lots=lots,
                    side=side,
                    notional_rub=notional,
                )
            )
        prints.sort(key=lambda p: p.ts, reverse=True)
        return prints[: min(max(limit, 1), 100)]

    async def get_active_orders(self, *, fresh: bool = False) -> list[ActiveOrder]:
        """Fetch active resting orders from SandboxService or OrdersService."""
        account_id, _ = await self._ensure_account()
        endpoint = (
            "SandboxService/GetSandboxOrders"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OrdersService/GetOrders"
        )
        data = await self._post_json(endpoint, {"accountId": account_id}, fresh=fresh)
        raw_orders = data.get("orders")
        entries = raw_orders if isinstance(raw_orders, list) else []
        now = datetime.now(tz=UTC)
        result: list[ActiveOrder] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            order_id = str(item.get("orderId") or "")
            if not order_id:
                continue
            ticker = str(item.get("ticker") or item.get("figi") or "").upper()
            meta = DEFAULT_TICKER_META.get(ticker)
            lot_size = meta.lot_size if meta else 1
            raw_lots = item.get("lotsRequested", 0)
            try:
                lots = int(raw_lots)
            except (TypeError, ValueError):
                lots = 0
            if lots <= 0:
                lots = 1
            raw_dir = str(item.get("direction") or "").upper()
            side = OrderSide.SELL if "SELL" in raw_dir else OrderSide.BUY
            limit_px = (
                parse_quotation(item.get("initialSecurityPrice"))
                or parse_quotation(item.get("averagePositionPrice"))
                or ZERO
            )
            created_at = _parse_iso_ts(item.get("orderDate"))
            raw_type = str(item.get("orderType") or "").upper()
            order_type: Literal["MARKET", "LIMIT"] = "MARKET" if "MARKET" in raw_type else "LIMIT"
            result.append(
                ActiveOrder(
                    id=order_id,
                    ticker=ticker or "UNKNOWN",
                    ticker_name=meta.name if meta else (ticker or "UNKNOWN"),
                    side=side,
                    order_type=order_type,
                    lots=lots,
                    quantity=lots * lot_size,
                    lot_size=lot_size,
                    limit_price=q2(limit_px),
                    reserved_cash_rub=ZERO,
                    reserved_shares=0,
                    status="ACTIVE",
                    created_at=created_at,
                    updated_at=now,
                )
            )
        return result

    async def get_operations_history(
        self,
        *,
        days: int = 180,
        limit_per_page: int = 500,
    ) -> list[dict[str, Any]]:
        """Fetch executed BUY/SELL trade operations strictly read-only via cursor pagination."""
        account_id, _ = await self._ensure_account()
        clamped_days = min(max(int(days), 1), 1095)
        clamped_limit = min(max(int(limit_per_page), 1), 1000)
        to_dt = datetime.now(tz=UTC)
        from_dt = to_dt - timedelta(days=clamped_days)

        cursor: str | None = None
        max_pages = 50
        normalized: list[dict[str, Any]] = []

        for _ in range(max_pages):
            payload: dict[str, Any] = {
                "accountId": account_id,
                "from": from_dt.isoformat().replace("+00:00", "Z"),
                "to": to_dt.isoformat().replace("+00:00", "Z"),
                "state": "OPERATION_STATE_EXECUTED",
                "limit": clamped_limit,
                "operationTypes": [
                    "OPERATION_TYPE_BUY",
                    "OPERATION_TYPE_SELL",
                    "OPERATION_TYPE_BUY_CARD",
                    "OPERATION_TYPE_BUY_MARGIN",
                    "OPERATION_TYPE_SELL_MARGIN",
                ],
                "withoutTrades": False,
                "withoutCommissions": False,
                "withoutOvernights": True,
            }
            if cursor:
                payload["cursor"] = cursor

            data = await self._post_json(
                "OperationsService/GetOperationsByCursor",
                payload,
                mutating=False,
            )
            raw_items = data.get("items")
            items = raw_items if isinstance(raw_items, list) else []

            for item in items:
                if not isinstance(item, dict):
                    continue
                state = str(item.get("state") or "").upper()
                if state and state != "OPERATION_STATE_EXECUTED":
                    continue
                op_type = str(item.get("type") or "").upper()
                if "BUY" in op_type:
                    side: Literal["BUY", "SELL"] = "BUY"
                elif "SELL" in op_type:
                    side = "SELL"
                else:
                    continue

                op_id = str(item.get("id") or "")
                ticker = str(item.get("ticker") or item.get("figi") or "").upper().strip()
                figi = str(item.get("figi") or "").strip()
                if not ticker and not figi:
                    continue
                raw_inst_type = str(item.get("instrumentType") or "").lower()
                if "future" in raw_inst_type:
                    asset_class = "futures"
                elif "bond" in raw_inst_type:
                    asset_class = "bond"
                elif "etf" in raw_inst_type:
                    asset_class = "etf"
                else:
                    meta = DEFAULT_TICKER_META.get(ticker)
                    asset_class = meta.asset_class if meta else "stock"

                meta = DEFAULT_TICKER_META.get(ticker)
                lot_size = meta.lot_size if meta else 1

                raw_qty = item.get("quantity", 0)
                try:
                    qty = abs(int(raw_qty))
                except (TypeError, ValueError):
                    qty = 0

                raw_price = parse_quotation(item.get("price"))
                raw_payment = parse_quotation(item.get("payment"))
                raw_commission = parse_quotation(item.get("commission"))
                commission = abs(raw_commission) if raw_commission is not None else ZERO
                op_ts = _parse_iso_ts(item.get("date"))

                trades_info = item.get("tradesInfo")
                raw_trades = trades_info.get("trades") if isinstance(trades_info, dict) else None
                if isinstance(raw_trades, list) and raw_trades:
                    valid_fills: list[tuple[Decimal, int, datetime]] = []
                    total_fill_qty = 0
                    for fill in raw_trades:
                        if not isinstance(fill, dict):
                            continue
                        f_price = parse_quotation(fill.get("price"))
                        if f_price is None or f_price <= ZERO:
                            continue
                        try:
                            f_qty = abs(int(fill.get("quantity", 0)))
                        except (TypeError, ValueError):
                            f_qty = 0
                        if f_qty <= 0:
                            continue
                        f_ts = _parse_iso_ts(fill.get("date")) if fill.get("date") else op_ts
                        valid_fills.append((f_price, f_qty, f_ts))
                        total_fill_qty += f_qty

                    if valid_fills and total_fill_qty > 0:
                        allocated_comm = ZERO
                        for idx, (f_price, f_qty, f_ts) in enumerate(valid_fills):
                            if idx == len(valid_fills) - 1:
                                fill_comm = commission - allocated_comm
                            else:
                                fill_comm = (
                                    commission * Decimal(f_qty) / Decimal(total_fill_qty)
                                ).quantize(Decimal("0.0001"))
                                allocated_comm += fill_comm
                            normalized.append(
                                {
                                    "operation_id": f"{op_id}:{idx}" if op_id else "",
                                    "ticker": ticker or figi,
                                    "figi": figi,
                                    "asset_class": asset_class,
                                    "side": side,
                                    "quantity": f_qty,
                                    "lot_size": lot_size,
                                    "price": format(f_price, "f"),
                                    "payment_rub": format(f_price * Decimal(f_qty), "f"),
                                    "commission_rub": format(max(ZERO, fill_comm), "f"),
                                    "executed_at": f_ts.isoformat(),
                                    "instrument_type": raw_inst_type or "share",
                                }
                            )
                        continue

                if qty <= 0:
                    continue
                if raw_price is None or raw_price <= ZERO:
                    if raw_payment is not None and raw_payment != ZERO:
                        raw_price = abs(raw_payment) / Decimal(qty)
                    else:
                        continue
                payment_abs = (
                    abs(raw_payment) if raw_payment is not None else raw_price * Decimal(qty)
                )
                normalized.append(
                    {
                        "operation_id": op_id,
                        "ticker": ticker or figi,
                        "figi": figi,
                        "asset_class": asset_class,
                        "side": side,
                        "quantity": qty,
                        "lot_size": lot_size,
                        "price": format(raw_price, "f"),
                        "payment_rub": format(payment_abs, "f"),
                        "commission_rub": format(commission, "f"),
                        "executed_at": op_ts.isoformat(),
                        "instrument_type": raw_inst_type or "share",
                    }
                )

            has_next = bool(data.get("hasNext"))
            next_cursor_raw = data.get("nextCursor")
            next_cursor = str(next_cursor_raw).strip() if next_cursor_raw else ""
            if not has_next or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor

        normalized.sort(key=lambda row: str(row.get("executed_at") or ""))
        return normalized

    async def cancel_order(self, order_id: str) -> ActiveOrder | None:
        # Must raise BEFORE any HTTP request when in read-only mode.
        self._assert_writable()
        clean_id = order_id.strip()
        if not clean_id:
            raise BrokerError("Не указан идентификатор заявки для отмены.")
        account_id, _ = await self._ensure_account()
        endpoint = (
            "SandboxService/CancelSandboxOrder"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OrdersService/CancelOrder"
        )
        try:
            await self._post_json(
                endpoint,
                {"accountId": account_id, "orderId": clean_id},
                mutating=True,
            )
        except TInvestHTTPError as exc:
            if exc.status_code != 404 or self._mode != BrokerMode.TINVEST_SANDBOX:
                raise
            # A fill can race cancellation. Absence from the fresh active list
            # proves only that it is not resting, not that it was cancelled.
            if any(order.id == clean_id for order in await self.get_active_orders(fresh=True)):
                raise
            return None
        now = datetime.now(tz=UTC)
        return ActiveOrder(
            id=clean_id,
            ticker="UNKNOWN",
            ticker_name="UNKNOWN",
            side=OrderSide.BUY,
            order_type="LIMIT",
            lots=1,
            quantity=1,
            lot_size=1,
            limit_price=ZERO,
            status="CANCELLED",
            created_at=now,
            updated_at=now,
            cancelled_at=now,
        )

    async def replace_order(
        self,
        order_id: str,
        *,
        new_price: Decimal,
        new_quantity: int,
        idempotency_key: str,
    ) -> ReplaceOrderResult | None:
        """Replace an active LIMIT order using the broker's atomic ReplaceOrder method."""
        self._assert_writable()
        clean_id = order_id.strip()
        clean_key = idempotency_key.strip()
        if not clean_id or not clean_key or new_price <= ZERO or new_quantity <= 0:
            raise BrokerError("Некорректные параметры изменения заявки.")
        active = next(
            (item for item in await self.get_active_orders() if item.id == clean_id),
            None,
        )
        if active is None:
            return None
        if active.order_type != "LIMIT" or new_quantity % active.lot_size != 0:
            raise BrokerError("Можно изменять только LIMIT-заявку с количеством, кратным лоту.")
        account_id, _ = await self._ensure_account()
        broker_key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"tradecursor:replace:{clean_key}"))
        payload = {
            "accountId": account_id,
            "orderId": clean_id,
            "idempotencyKey": broker_key,
            "quantity": str(new_quantity // active.lot_size),
            "price": _decimal_to_quotation(new_price),
            "priceType": "PRICE_TYPE_CURRENCY",
        }
        endpoint = (
            "SandboxService/ReplaceSandboxOrder"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OrdersService/ReplaceOrder"
        )
        response = await self._post_json(endpoint, payload, mutating=True)
        new_id = str(response.get("orderId") or clean_id)
        price = parse_quotation(response.get("initialSecurityPrice")) or new_price
        now = datetime.now(tz=UTC)
        replacement = active.model_copy(
            update={
                "id": new_id,
                "lots": new_quantity // active.lot_size,
                "quantity": new_quantity,
                "limit_price": q2(price),
                "updated_at": now,
            }
        )
        return ReplaceOrderResult(previous_order_id=clean_id, order=replacement)

    async def get_stop_orders(self) -> list[BrokerStopOrder]:
        """Fetch active server-side stop orders via StopOrdersService/GetStopOrders."""
        account_id, _ = await self._ensure_account()
        data = await self._post_json(
            "StopOrdersService/GetStopOrders",
            {"accountId": account_id},
            mutating=False,
        )
        raw_stops = data.get("stopOrders")
        entries = raw_stops if isinstance(raw_stops, list) else []
        result: list[BrokerStopOrder] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            stop_id = str(item.get("stopOrderId") or "").strip()
            if not stop_id:
                continue
            ticker = str(item.get("ticker") or item.get("figi") or "").upper()
            meta = DEFAULT_TICKER_META.get(ticker)
            lot_size = meta.lot_size if meta else 1
            raw_lots = item.get("lotsRequested", 1)
            try:
                lots = max(1, int(raw_lots))
            except (TypeError, ValueError):
                lots = 1
            raw_dir = str(item.get("direction") or "").upper()
            side = OrderSide.SELL if "SELL" in raw_dir else OrderSide.BUY
            raw_type = str(item.get("orderType") or "").upper()
            if "TAKE_PROFIT" in raw_type:
                stop_kind: StopOrderKind = "TAKE_PROFIT"
            elif "STOP_LOSS" in raw_type:
                stop_kind = "STOP_LOSS"
            else:
                stop_kind = "STOP_LIMIT"
            stop_px = parse_quotation(item.get("stopPrice")) or ZERO
            limit_px = parse_quotation(item.get("price"))
            raw_trailing = item.get("trailingData")
            trailing: dict[str, Any] = raw_trailing if isinstance(raw_trailing, dict) else {}
            trailing_indent = parse_quotation(trailing.get("indent"))
            trailing_spread = parse_quotation(trailing.get("spread"))
            raw_indent_type = str(trailing.get("indentType") or "")
            indent_type = None
            if trailing_indent is not None:
                indent_type = (
                    "PERCENT"
                    if "RELATIVE" in raw_indent_type or "PERCENT" in raw_indent_type
                    else "PRICE"
                )
            result.append(
                BrokerStopOrder(
                    id=stop_id,
                    ticker=ticker or "UNKNOWN",
                    side=side,
                    stop_order_type=stop_kind,
                    lots=lots,
                    quantity=lots * lot_size,
                    lot_size=lot_size,
                    stop_price=stop_px,
                    limit_price=limit_px,
                    trailing_indent=trailing_indent,
                    trailing_spread=trailing_spread,
                    indent_type=cast(Any, indent_type),
                    status=str(item.get("status") or "ACTIVE"),
                    created_at=_parse_iso_ts(item.get("createDate")),
                )
            )
        return result

    async def post_stop_order(self, order: StopOrderRequest) -> StopOrderResult:
        """Place a server-side stop order via StopOrdersService/PostStopOrder."""
        self._assert_writable()
        if order.lots <= 0:
            raise BrokerError("Количество лотов для стоп-заявки должно быть положительным.")
        if order.stop_price <= ZERO:
            raise BrokerError("Стоп-цена должна быть положительной.")
        symbol = order.ticker.upper().strip()
        spec = get_instrument_spec(symbol)
        snapped_stop = _snap_to_price_step(order.stop_price, spec.price_step)
        snapped_limit: Decimal | None = None
        if order.stop_order_type == "STOP_LIMIT":
            if order.price is None or order.price <= ZERO:
                raise BrokerError(
                    "Для серверного STOP_LIMIT требуется положительная лимитная цена."
                )
            snapped_limit = _snap_to_price_step(order.price, spec.price_step)
        if order.trailing_indent is not None:
            if order.stop_order_type != "TAKE_PROFIT" or order.indent_type is None:
                raise BrokerError("Трейлинг поддерживается только для TAKE_PROFIT с indent_type.")
            if (
                order.trailing_indent <= ZERO
                or order.trailing_spread is None
                or order.trailing_spread < ZERO
            ):
                raise BrokerError("trailing_indent должен быть > 0, trailing_spread — >= 0.")

        account_id, _ = await self._ensure_account()
        instrument_id, lot_size = await self.find_instrument(symbol)
        idem_key = (order.client_order_id or "").strip()
        order_uid = (
            str(uuid.uuid5(uuid.NAMESPACE_URL, f"tradecursor:stop:{idem_key}"))
            if idem_key
            else str(uuid.uuid4())
        )
        type_map = {
            "STOP_LIMIT": "STOP_ORDER_TYPE_STOP_LIMIT",
            "STOP_LOSS": "STOP_ORDER_TYPE_STOP_LOSS",
            "TAKE_PROFIT": "STOP_ORDER_TYPE_TAKE_PROFIT",
        }
        payload: dict[str, Any] = {
            "instrumentId": instrument_id,
            "quantity": str(order.lots),
            "stopPrice": _decimal_to_quotation(snapped_stop),
            "direction": (
                "STOP_ORDER_DIRECTION_BUY"
                if order.side == OrderSide.BUY
                else "STOP_ORDER_DIRECTION_SELL"
            ),
            "accountId": account_id,
            "expirationType": order.expiration_type,
            "stopOrderType": type_map[order.stop_order_type],
            "orderId": order_uid,
        }
        if snapped_limit is not None:
            payload["price"] = _decimal_to_quotation(snapped_limit)
        if order.trailing_indent is not None:
            payload["trailingData"] = {
                "indent": _decimal_to_quotation(order.trailing_indent),
                "indentType": (
                    "TRAILING_VALUE_TYPE_RELATIVE"
                    if order.indent_type == "PERCENT"
                    else "TRAILING_VALUE_TYPE_ABSOLUTE"
                ),
                "spread": _decimal_to_quotation(cast(Decimal, order.trailing_spread)),
                "spreadType": (
                    "TRAILING_VALUE_TYPE_RELATIVE"
                    if order.indent_type == "PERCENT"
                    else "TRAILING_VALUE_TYPE_ABSOLUTE"
                ),
            }

        resp = await self._post_json(
            "StopOrdersService/PostStopOrder",
            payload,
            mutating=True,
        )
        stop_order_id = str(resp.get("stopOrderId") or order_uid)
        return StopOrderResult(
            stop_order_id=stop_order_id,
            ticker=symbol,
            side=order.side,
            stop_order_type=order.stop_order_type,
            lots=order.lots,
            quantity=order.lots * lot_size,
            stop_price=snapped_stop,
            limit_price=snapped_limit,
            trailing_indent=order.trailing_indent,
            trailing_spread=order.trailing_spread,
            indent_type=order.indent_type,
            status="ACTIVE",
            created_at=datetime.now(tz=UTC),
        )

    async def cancel_stop_order(self, stop_order_id: str) -> bool:
        """Cancel a single server-side stop order via StopOrdersService/CancelStopOrder."""
        self._assert_writable()
        clean_id = stop_order_id.strip()
        if not clean_id:
            raise BrokerError("Не указан идентификатор серверной стоп-заявки.")
        account_id, _ = await self._ensure_account()
        await self._post_json(
            "StopOrdersService/CancelStopOrder",
            {"accountId": account_id, "stopOrderId": clean_id},
            mutating=True,
        )
        return True

    async def cancel_all_stop_orders(self) -> int:
        """Cancel all active server-side stop orders on the broker account."""
        self._assert_writable()
        self._invalidate_account_reads()
        stops = await self.get_stop_orders()
        cancelled = 0
        for stop in stops:
            await self.cancel_stop_order(stop.id)
            cancelled += 1
        return cancelled

    async def cancel_all_active_only(self) -> int:
        """Cancel only active resting limit orders (excluding server stop orders)."""
        self._assert_writable()
        account_id, _ = await self._ensure_account()
        list_endpoint = (
            "SandboxService/GetSandboxOrders"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OrdersService/GetOrders"
        )
        data = await self._request_json(list_endpoint, {"accountId": account_id}, base_url=None)
        self._invalidate_account_reads()
        raw_orders = data.get("orders")
        orders = raw_orders if isinstance(raw_orders, list) else []
        cancelled = 0
        for order in orders:
            if not isinstance(order, dict):
                continue
            order_id = str(order.get("orderId") or "")
            if not order_id:
                continue
            if await self.cancel_order(order_id) is not None:
                cancelled += 1
        return cancelled

    async def cancel_all_orders(self) -> int:
        # Must raise BEFORE any HTTP request when in read-only mode.
        self._assert_writable()
        cancelled = await self.cancel_all_active_only()
        try:
            cancelled += await self.cancel_all_stop_orders()
        except BrokerError as exc:
            logger.warning(
                "Failed to cancel broker stop orders during cancel_all_orders: %s",
                redact_secrets(str(exc)),
            )
        return cancelled

    def _check_fat_finger(
        self,
        order: OrderRequest,
        *,
        limit_px: Decimal | None,
        market_px: Decimal | None,
        lot_size: int,
    ) -> None:
        """Pre-flight Fat-Finger guard: reject extreme price deviation or notional before HTTP."""
        symbol = order.ticker.upper().strip()
        spec = get_instrument_spec(symbol)
        is_limit = order.order_type == "LIMIT"

        if (
            is_limit
            and limit_px is not None
            and market_px is not None
            and market_px > ZERO
            and self._fat_finger_max_deviation_pct > ZERO
        ):
            deviation_pct = q2(abs(limit_px - market_px) / market_px * Decimal("100"))
            if deviation_pct > self._fat_finger_max_deviation_pct:
                msg = (
                    f"FAT_FINGER_REJECTED: отклонение цены LIMIT по {symbol} "
                    f"({format(limit_px, 'f')} vs рынок {format(market_px, 'f')}) "
                    f"= {format(deviation_pct, 'f')}% > лимита "
                    f"{format(self._fat_finger_max_deviation_pct, 'f')}%."
                )
                logger.warning(msg)
                self._record_audit("fat_finger_rejected", msg, symbol)
                raise FatFingerError(msg)

        check_px = limit_px if (is_limit and limit_px is not None) else (order.price or market_px)
        if check_px is not None and check_px > ZERO and self._fat_finger_max_order_rub > ZERO:
            notional_rub = q2(check_px * Decimal(order.lots * max(lot_size, 1)) * spec.point_value)
            if notional_rub > self._fat_finger_max_order_rub:
                msg = (
                    f"FAT_FINGER_REJECTED: номинал заявки по {symbol} "
                    f"({format(notional_rub, 'f')} ₽, {order.lots} лот.) превышает лимит "
                    f"{format(self._fat_finger_max_order_rub, 'f')} ₽."
                )
                logger.warning(msg)
                self._record_audit("fat_finger_rejected", msg, symbol)
                raise FatFingerError(msg)

    async def place_order(self, order: OrderRequest) -> OrderResult:
        # Must raise BEFORE any HTTP request when in read-only mode.
        self._assert_writable()
        if order.lots <= 0:
            raise BrokerError("Количество лотов должно быть положительным.")
        is_limit = order.order_type == "LIMIT"
        if order.time_in_force == "POST_ONLY":
            raise BrokerError("POST_ONLY не поддерживается API Т-Инвестиций.")
        if order.time_in_force in ("IOC", "FOK") and not is_limit:
            raise BrokerError("IOC/FOK поддерживаются только для LIMIT-заявок.")
        limit_px = order.limit_price if order.limit_price is not None else order.price
        if is_limit and (limit_px is None or limit_px <= ZERO):
            raise BrokerError(
                "Для лимитной заявки (LIMIT) необходимо указать положительную цену limit_price."
            )
        symbol = order.ticker.upper().strip()
        spec = get_instrument_spec(symbol)
        # Pre-flight Fat-Finger check BEFORE any network call when reference/cached price is known.
        ref_market_px: Decimal | None = order.reference_price
        if (
            ref_market_px is None
            and is_limit
            and order.limit_price is not None
            and order.price is not None
            and order.price > ZERO
            and order.price != order.limit_price
        ):
            ref_market_px = order.price
        if ref_market_px is None:
            ref_market_px = self._last_price_cache.get(symbol)
        cached_lot = (
            self._live_spec_cache[symbol].lot
            if symbol in self._live_spec_cache
            else (
                self._instrument_cache[symbol][1]
                if symbol in self._instrument_cache
                else spec.lot_size
            )
        )
        self._check_fat_finger(
            order,
            limit_px=limit_px,
            market_px=ref_market_px,
            lot_size=cached_lot,
        )

        account_id, _ = await self._ensure_account()
        instrument_id, lot_size = await self.find_instrument(symbol)
        if lot_size != cached_lot:
            self._check_fat_finger(
                order,
                limit_px=limit_px,
                market_px=ref_market_px,
                lot_size=lot_size,
            )

        idem_key = (order.client_order_id or order.diff_id or "").strip()
        order_uid = (
            str(uuid.uuid5(uuid.NAMESPACE_URL, f"tradecursor:order:{idem_key}"))
            if idem_key
            else str(uuid.uuid4())
        )
        payload: dict[str, Any] = {
            "instrumentId": instrument_id,
            "quantity": str(order.lots),
            "direction": (
                "ORDER_DIRECTION_BUY" if order.side == OrderSide.BUY else "ORDER_DIRECTION_SELL"
            ),
            "accountId": account_id,
            "orderType": "ORDER_TYPE_LIMIT" if is_limit else "ORDER_TYPE_MARKET",
            "orderId": order_uid,
            "timeInForce": {
                "DAY": "TIME_IN_FORCE_DAY",
                "IOC": "TIME_IN_FORCE_FILL_AND_KILL",
                "FOK": "TIME_IN_FORCE_FILL_OR_KILL",
            }[order.time_in_force],
        }
        if is_limit and limit_px is not None:
            payload["price"] = _decimal_to_quotation(limit_px)

        endpoint = (
            "SandboxService/PostSandboxOrder"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OrdersService/PostOrder"
        )
        resp = await self._post_json(
            endpoint,
            payload,
            mutating=True,
        )
        exec_price = (
            parse_quotation(resp.get("executedOrderPrice"))
            or parse_quotation(resp.get("initialSecurityPrice"))
            or (limit_px if is_limit else order.price)
            or ZERO
        )
        commission = parse_quotation(resp.get("executedCommission")) or ZERO
        return OrderResult(
            order_id=str(resp.get("orderId") or order_uid),
            ticker=order.ticker.upper(),
            side=order.side,
            lots=order.lots,
            quantity=order.lots * lot_size,
            price=q2(exec_price),
            commission_rub=q2(commission),
            status=str(resp.get("executionReportStatus") or "SUBMITTED"),
            executed_at=datetime.now(tz=UTC),
        )
