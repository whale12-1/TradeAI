"""Unified portfolio and market events calendar with partial-source degradation."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import httpx

from src.core.tls import create_ssl_context
from src.domain.instruments import get_instrument_spec
from src.domain.models import DecimalModel, PortfolioSummary, q2

EventType = Literal[
    "COUPON", "DIVIDEND", "MATURITY", "FUTURES_EXPIRY", "FUTURES_ROLL_WINDOW", "OPTIONS_EXPIRY"
]
CalendarScope = Literal["portfolio", "watchlist", "all"]


class CalendarEvent(DecimalModel):
    event_date: date
    ticker: str
    event_type: EventType
    title: str
    source: str
    in_portfolio: bool
    amount_per_unit_rub: Decimal | None = None
    estimated_payout_rub: Decimal | None = None
    net_payout_rub: Decimal | None = None


class CalendarDataIssue(DecimalModel):
    source: str
    code: str
    ticker: str | None = None
    message: str


class CalendarResponse(DecimalModel):
    events: list[CalendarEvent]
    data_issues: list[CalendarDataIssue]


class CalendarService:
    def __init__(
        self,
        *,
        portfolio_provider: Callable[[], Any],
        bonds_service: Any,
        wide_feed: Any,
        options_service: Any,
        moex_base_url: str,
        now_utc: Callable[[], datetime] | None = None,
        cache_ttl_sec: float = 900,
        cache_max_size: int = 128,
        allow_live_fetch: bool = True,
    ) -> None:
        self._portfolio_provider = portfolio_provider
        self._bonds = bonds_service
        self._wide = wide_feed
        self._options = options_service
        self._base_url = moex_base_url.rstrip("/")
        self._now = now_utc or (lambda: datetime.now(tz=UTC))
        self._ttl = max(30.0, cache_ttl_sec)
        self._max_size = max(1, cache_max_size)
        self._allow_live_fetch = allow_live_fetch
        self._dividend_cache: OrderedDict[str, tuple[float, list[tuple[date, Decimal | None]]]] = (
            OrderedDict()
        )
        self._client = httpx.AsyncClient(verify=create_ssl_context(), timeout=10.0)

    async def close(self) -> None:
        await self._client.aclose()

    async def _dividends(self, ticker: str) -> list[tuple[date, Decimal | None]]:
        now_mono = time.monotonic()
        cached = self._dividend_cache.get(ticker)
        if cached and now_mono - cached[0] < self._ttl:
            self._dividend_cache.move_to_end(ticker)
            return cached[1]
        if not self._allow_live_fetch:
            raise RuntimeError("live MOEX fetch disabled")
        url = f"{self._base_url}/securities/{ticker}.json"
        response = await self._client.get(
            url,
            params={
                "iss.meta": "off",
                "iss.only": "dividends",
                "dividends.columns": "registryclosedate,value",
            },
        )
        response.raise_for_status()
        block = response.json().get("dividends", {})
        columns = block.get("columns", [])
        parsed: list[tuple[date, Decimal | None]] = []
        for raw in block.get("data", []):
            row = dict(zip(columns, raw, strict=False))
            try:
                event_date = date.fromisoformat(str(row.get("registryclosedate"))[:10])
            except ValueError:
                continue
            value = row.get("value")
            parsed.append((event_date, Decimal(str(value)) if value is not None else None))
        self._dividend_cache[ticker] = (now_mono, parsed)
        self._dividend_cache.move_to_end(ticker)
        while len(self._dividend_cache) > self._max_size:
            self._dividend_cache.popitem(last=False)
        return parsed

    async def get_events(
        self,
        *,
        days_ahead: int = 30,
        scope: CalendarScope = "portfolio",
        event_types: set[EventType] | None = None,
    ) -> CalendarResponse:
        portfolio: PortfolioSummary = await self._portfolio_provider()
        positions = {
            item.ticker.upper(): item for item in portfolio.positions if item.quantity != 0
        }
        if scope == "portfolio":
            tickers = set(positions)
        else:
            instruments = self._wide.list_instruments("all")
            tickers = {item.ticker.upper() for item in instruments[:500]}
        today = self._now().astimezone(UTC).date()
        end = today + timedelta(days=days_ahead)
        allowed = event_types or {
            "COUPON",
            "DIVIDEND",
            "MATURITY",
            "FUTURES_EXPIRY",
            "FUTURES_ROLL_WINDOW",
            "OPTIONS_EXPIRY",
        }
        events: list[CalendarEvent] = []
        issues: list[CalendarDataIssue] = []

        for ticker in sorted(tickers):
            position = positions.get(ticker)
            bond = self._bonds.get_bond(ticker)
            if bond is not None:
                if (
                    "COUPON" in allowed
                    and bond.next_coupon_date
                    and today <= bond.next_coupon_date < end
                ):
                    amount = bond.coupon_value_rub if bond.coupon_value_rub > 0 else None
                    gross = q2(amount * Decimal(position.quantity)) if amount and position else None
                    net = q2(gross * Decimal("0.87")) if gross is not None else None
                    events.append(
                        CalendarEvent(
                            event_date=bond.next_coupon_date,
                            ticker=ticker,
                            event_type="COUPON",
                            title="Купон",
                            source="MOEX_BONDS",
                            in_portfolio=position is not None,
                            amount_per_unit_rub=amount,
                            estimated_payout_rub=gross,
                            net_payout_rub=net,
                        )
                    )
                if (
                    "MATURITY" in allowed
                    and bond.maturity_date
                    and today <= bond.maturity_date < end
                ):
                    gross = (
                        q2(bond.face_value_rub * Decimal(position.quantity)) if position else None
                    )
                    events.append(
                        CalendarEvent(
                            event_date=bond.maturity_date,
                            ticker=ticker,
                            event_type="MATURITY",
                            title="Погашение облигации",
                            source="MOEX_BONDS",
                            in_portfolio=position is not None,
                            amount_per_unit_rub=bond.face_value_rub,
                            estimated_payout_rub=gross,
                            net_payout_rub=None,
                        )
                    )
                continue

            spec = get_instrument_spec(ticker)
            if spec.front_last_trade_date:
                try:
                    expiry = date.fromisoformat(spec.front_last_trade_date[:10])
                except ValueError:
                    expiry = None
                if expiry and today <= expiry < end:
                    if "FUTURES_EXPIRY" in allowed:
                        events.append(
                            CalendarEvent(
                                event_date=expiry,
                                ticker=ticker,
                                event_type="FUTURES_EXPIRY",
                                title="Экспирация фьючерса",
                                source="INSTRUMENT_SPEC",
                                in_portfolio=position is not None,
                            )
                        )
                    if "FUTURES_ROLL_WINDOW" in allowed:
                        roll_date = expiry - timedelta(days=3)
                        if roll_date >= today:
                            events.append(
                                CalendarEvent(
                                    event_date=roll_date,
                                    ticker=ticker,
                                    event_type="FUTURES_ROLL_WINDOW",
                                    title="Окно роллирования T−3",
                                    source="INSTRUMENT_SPEC",
                                    in_portfolio=position is not None,
                                )
                            )

            if "DIVIDEND" in allowed and spec.asset_class == "moex_equity":
                try:
                    for event_date, amount in await self._dividends(ticker):
                        if today <= event_date < end:
                            gross = (
                                q2(amount * Decimal(position.quantity))
                                if amount and position
                                else None
                            )
                            events.append(
                                CalendarEvent(
                                    event_date=event_date,
                                    ticker=ticker,
                                    event_type="DIVIDEND",
                                    title="Дивидендная отсечка",
                                    source="MOEX_ISS",
                                    in_portfolio=position is not None,
                                    amount_per_unit_rub=amount,
                                    estimated_payout_rub=gross,
                                    net_payout_rub=q2(gross * Decimal("0.87"))
                                    if gross is not None
                                    else None,
                                )
                            )
                except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                    issues.append(
                        CalendarDataIssue(
                            source="MOEX_ISS_DIVIDENDS",
                            code="SOURCE_UNAVAILABLE",
                            ticker=ticker,
                            message=str(exc),
                        )
                    )

        if "OPTIONS_EXPIRY" in allowed:
            cached_expiries = self._options.get_cached_expiries()
            if not cached_expiries:
                issues.append(
                    CalendarDataIssue(
                        source="OPTIONS_CHAIN",
                        code="CACHE_COLD",
                        message="Кэш опционных серий ещё не прогрет.",
                    )
                )
            for underlying, expiries in cached_expiries.items():
                for expiry in expiries:
                    if today <= expiry < end and (scope == "all" or underlying in tickers):
                        events.append(
                            CalendarEvent(
                                event_date=expiry,
                                ticker=underlying,
                                event_type="OPTIONS_EXPIRY",
                                title="Экспирация опционов",
                                source="OPTIONS_CHAIN_CACHE",
                                in_portfolio=underlying in positions,
                            )
                        )

        if scope == "watchlist":
            issues.append(
                CalendarDataIssue(
                    source="WATCHLIST",
                    code="COVERAGE_LIMITED",
                    message=(
                        "Использован текущий серверный universe: отдельный пользовательский "
                        "watchlist не хранится."
                    ),
                )
            )
        events.sort(key=lambda item: (item.event_date, item.ticker, item.event_type))
        return CalendarResponse(events=events, data_issues=issues)
