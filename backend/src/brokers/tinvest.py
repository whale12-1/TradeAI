"""Async REST adapter for T-Investments API (Sandbox and strict Read-Only)."""

from __future__ import annotations

import importlib.util
import logging
import ssl
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import httpx

from src.brokers.base import (
    BrokerAuthError,
    BrokerConnectionInfo,
    BrokerError,
    OrderRequest,
    OrderResult,
    ReadOnlyBrokerError,
)
from src.core.logging import mask_token, redact_secrets
from src.core.tls import create_ssl_context
from src.domain.models import (
    ZERO,
    ActiveOrder,
    BrokerMode,
    Orderbook,
    OrderbookLevel,
    OrderSide,
    PortfolioSummary,
    Position,
    TapePrint,
    compute_spread,
    q2,
)
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)

_NANO_SCALE = Decimal("1000000000")
_SVC_PREFIX = "tinkoff.public.invest.api.contract.v1."

DEFAULT_SANDBOX_URL = "https://sandbox-invest-public-api.tinkoff.ru/rest"
DEFAULT_PROD_URL = "https://invest-public-api.tinkoff.ru/rest"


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
    nano = int((value - Decimal(units)) * _NANO_SCALE)
    return {"units": str(units), "nano": nano}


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


class TInvestAdapter:
    """T-Investments REST adapter supporting ``tinvest_sandbox`` and ``tinvest_readonly``."""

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
    ) -> None:
        if mode not in (BrokerMode.TINVEST_SANDBOX, BrokerMode.TINVEST_READONLY):
            raise ValueError(f"Unsupported T-Invest mode: {mode}")
        clean_token = token.strip()
        if not clean_token:
            raise BrokerAuthError("Токен Т-Инвестиций не задан.")

        self._mode = mode
        self._token = clean_token
        self._account_id = account_id
        self._account_name = account_name
        self._sandbox_url = sandbox_url.rstrip("/")
        self._prod_url = prod_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        # Maps MOEX ticker -> (instrument_id, lot_size)
        self._instrument_cache: dict[str, tuple[str, int]] = {}

    @property
    def mode(self) -> BrokerMode:
        return self._mode

    @property
    def account_id(self) -> str | None:
        return self._account_id

    @property
    def account_name(self) -> str | None:
        return self._account_name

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
        return httpx.AsyncClient(
            timeout=self._timeout,
            transport=self._transport,
            headers=_build_headers(self._token),
            verify=verify,
            http2=use_http2,
        )

    async def _post_json(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        base_url: str | None = None,
        mutating: bool = False,
    ) -> dict[str, Any]:
        if mutating:
            self._assert_writable()
        url = f"{(base_url or self.base_url).rstrip('/')}/{_SVC_PREFIX}{endpoint}"
        try:
            async with self._make_client() as client:
                response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            detail = redact_secrets(str(exc))
            logger.warning("T-Invest transport error on %s: %s", endpoint, detail)
            raise BrokerError(f"Ошибка соединения с Т-Инвестициями: {detail}") from None

        if response.status_code in (401, 403):
            msg = _extract_error_message(response)
            raise BrokerAuthError(f"Токен Т-Инвестиций отклонён: {msg}")
        if response.status_code >= 400:
            msg = _extract_error_message(response)
            raise BrokerError(f"Ошибка API Т-Инвестиций ({response.status_code}): {msg}")
        try:
            data: Any = response.json()
        except ValueError:
            raise BrokerError("Некорректный JSON-ответ от API Т-Инвестиций.") from None
        if not isinstance(data, dict):
            raise BrokerError("Неожиданный формат ответа от API Т-Инвестиций.")
        return data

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
            async with httpx.AsyncClient(
                timeout=timeout,
                transport=transport,
                headers=headers,
                verify=verify,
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

    async def find_instrument(self, ticker: str) -> tuple[str, int]:
        """Resolve a MOEX ticker to ``(instrument_id, lot_size)`` via FindInstrument."""
        symbol = ticker.upper().strip()
        cached = self._instrument_cache.get(symbol)
        if cached is not None:
            return cached

        data = await self._post_json(
            "InstrumentsService/FindInstrument",
            {
                "query": symbol,
                "instrumentKind": "INSTRUMENT_TYPE_SHARE",
                "apiTradeAvailableFlag": True,
            },
        )
        raw_items = data.get("instruments")
        items = raw_items if isinstance(raw_items, list) else []
        chosen: dict[str, Any] | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            item_ticker = str(item.get("ticker") or "").upper()
            class_code = str(item.get("classCode") or "").upper()
            if item_ticker == symbol and class_code == "TQBR":
                chosen = item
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
        self._instrument_cache[symbol] = (instrument_id, lot_size)
        return instrument_id, lot_size

    async def get_portfolio(self) -> PortfolioSummary:
        account_id, account_name = await self._ensure_account()
        endpoint = (
            "SandboxService/GetSandboxPortfolio"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OperationsService/GetPortfolio"
        )
        data = await self._post_json(endpoint, {"accountId": account_id, "currency": "RUB"})
        now = datetime.now(tz=UTC)

        cash_rub = parse_quotation(data.get("totalAmountCurrencies")) or ZERO
        positions_value = ZERO
        unrealized_total = ZERO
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

            qty_dec = parse_quotation(item.get("quantity")) or ZERO
            qty = int(qty_dec)
            if qty == 0:
                continue

            lots_dec = parse_quotation(item.get("quantityLots"))
            meta = DEFAULT_TICKER_META.get(ticker)
            lot_size = meta.lot_size if meta else 1
            lots = int(lots_dec) if lots_dec is not None else max(1, qty // max(lot_size, 1))
            avg_price = parse_quotation(item.get("averagePositionPrice")) or ZERO
            last_price = parse_quotation(item.get("currentPrice"))
            expected_yield = parse_quotation(item.get("expectedYield"))
            daily_yield = parse_quotation(item.get("dailyYield"))

            market_value = q2(qty_dec * last_price) if last_price is not None else None
            unrealized = q2(expected_yield) if expected_yield is not None else None
            if unrealized is None and market_value is not None and avg_price > ZERO:
                unrealized = q2(market_value - qty_dec * avg_price)
            cost_basis = qty_dec * avg_price
            unrealized_pct = (
                q2(unrealized / cost_basis * Decimal("100"))
                if unrealized is not None and cost_basis > ZERO
                else None
            )

            if market_value is not None:
                positions_value += market_value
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
            positions=positions,
            updated_at=now,
        )

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        symbol = ticker.upper().strip()
        instrument_id, lot_size = await self.find_instrument(symbol)
        clamped_depth = min(max(depth, 1), 50)
        data = await self._post_json(
            "MarketDataService/GetOrderBook",
            {"instrumentId": instrument_id, "depth": clamped_depth},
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

        return Orderbook(
            ticker=symbol,
            bids=bids,
            asks=asks,
            spread_abs=spread_abs,
            spread_pct=spread_pct,
            updated_at=datetime.now(tz=UTC),
            source="tinvest_live",
        )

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

    async def get_active_orders(self) -> list[ActiveOrder]:
        """Fetch active resting orders from SandboxService or OrdersService."""
        account_id, _ = await self._ensure_account()
        endpoint = (
            "SandboxService/GetSandboxOrders"
            if self._mode == BrokerMode.TINVEST_SANDBOX
            else "OrdersService/GetOrders"
        )
        data = await self._post_json(endpoint, {"accountId": account_id})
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

    async def cancel_order(self, order_id: str) -> ActiveOrder | None:
        # Must raise BEFORE any HTTP request when in read-only mode.
        self._assert_writable()
        clean_id = order_id.strip()
        if not clean_id:
            raise BrokerError("Не указан идентификатор заявки для отмены.")
        account_id, _ = await self._ensure_account()
        await self._post_json(
            "SandboxService/CancelSandboxOrder",
            {"accountId": account_id, "orderId": clean_id},
            mutating=True,
        )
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

    async def cancel_all_orders(self) -> int:
        # Must raise BEFORE any HTTP request when in read-only mode.
        self._assert_writable()
        account_id, _ = await self._ensure_account()
        data = await self._post_json(
            "SandboxService/GetSandboxOrders",
            {"accountId": account_id},
        )
        raw_orders = data.get("orders")
        orders = raw_orders if isinstance(raw_orders, list) else []
        cancelled = 0
        for order in orders:
            if not isinstance(order, dict):
                continue
            order_id = str(order.get("orderId") or "")
            if not order_id:
                continue
            await self._post_json(
                "SandboxService/CancelSandboxOrder",
                {"accountId": account_id, "orderId": order_id},
                mutating=True,
            )
            cancelled += 1
        return cancelled

    async def place_order(self, order: OrderRequest) -> OrderResult:
        # Must raise BEFORE any HTTP request when in read-only mode.
        self._assert_writable()
        if order.lots <= 0:
            raise BrokerError("Количество лотов должно быть положительным.")
        limit_px = order.limit_price if order.limit_price is not None else order.price
        is_limit = order.order_type == "LIMIT" or order.limit_price is not None
        if order.order_type == "LIMIT" and (limit_px is None or limit_px <= ZERO):
            raise BrokerError(
                "Для лимитной заявки (LIMIT) необходимо указать положительную цену limit_price."
            )
        account_id, _ = await self._ensure_account()
        instrument_id, lot_size = await self.find_instrument(order.ticker)

        order_uid = str(uuid.uuid4())
        payload: dict[str, Any] = {
            "instrumentId": instrument_id,
            "quantity": str(order.lots),
            "direction": (
                "ORDER_DIRECTION_BUY" if order.side == OrderSide.BUY else "ORDER_DIRECTION_SELL"
            ),
            "accountId": account_id,
            "orderType": (
                "ORDER_TYPE_LIMIT" if (is_limit or limit_px is not None) else "ORDER_TYPE_MARKET"
            ),
            "orderId": order_uid,
        }
        if limit_px is not None and (is_limit or order.price is not None):
            payload["price"] = _decimal_to_quotation(limit_px)

        resp = await self._post_json(
            "SandboxService/PostSandboxOrder",
            payload,
            mutating=True,
        )
        exec_price = (
            parse_quotation(resp.get("executedOrderPrice"))
            or parse_quotation(resp.get("initialSecurityPrice"))
            or limit_px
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
