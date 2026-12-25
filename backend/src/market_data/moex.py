"""Async MOEX ISS market data client and pure JSON response parsers."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import httpx

from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.domain.models import (
    AssetClass,
    Candle,
    Quote,
    TickerMeta,
    Timeframe,
    compute_change,
    q2,
    q4,
)
from src.domain.universe import (
    ALL_UNIVERSE_TICKERS,
    DEFAULT_TICKER_META,
    EXTENDED_FORTS_PERPETUAL_TICKERS,
    FORTS_PERPETUAL_TICKERS,
    IMOEX_TICKER,
    get_ticker_meta,
)

if TYPE_CHECKING:
    from src.db.market_store import MarketStore

logger = logging.getLogger(__name__)

# Moscow stays on permanent UTC+3 without DST; fixed offset avoids Windows tzdata dependency.
MSK_TZ = timezone(timedelta(hours=3))

MOEX_INTERVALS: dict[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.H1: 60,
    Timeframe.D1: 24,
}

_MOEX_DEFAULT_PAGE_SIZE = 500
_MAX_PAGES = 200


def _to_decimal_or_none(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _clean_price(value: Decimal) -> Decimal:
    dec = q4(value)
    normalized = dec.normalize()
    if normalized == 0:
        return Decimal("0.00")
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return q2(dec)
    return normalized


def _clean_volume(value: Decimal) -> Decimal:
    dec = q4(value)
    if dec == dec.to_integral_value():
        return dec.quantize(Decimal("1"))
    return dec.normalize()


def _parse_block_rows(payload: dict[str, Any], block_name: str) -> list[dict[str, Any]]:
    block = payload.get(block_name)
    if not isinstance(block, dict):
        return []
    columns = block.get("columns")
    data = block.get("data")
    if not isinstance(columns, list) or not isinstance(data, list):
        return []
    rows: list[dict[str, Any]] = []
    for raw_row in data:
        if not isinstance(raw_row, list):
            continue
        rows.append(dict(zip(columns, raw_row, strict=False)))
    return rows


def _parse_moex_timestamp(value: Any, timeframe: Timeframe) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if timeframe == Timeframe.D1:
        # Preserve MOEX trading session date cleanly at UTC midnight for daily charts.
        return datetime(dt.year, dt.month, dt.day, tzinfo=UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=MSK_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _parse_systime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=MSK_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _first_decimal(row: dict[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        if key in row:
            parsed = _to_decimal_or_none(row.get(key))
            if parsed is not None:
                return parsed
    return None


def parse_iss_candles(
    payload: dict[str, Any],
    ticker: str,
    timeframe: Timeframe,
) -> list[Candle]:
    """Parse MOEX ISS candles JSON payload into chronological pure Decimal Candles."""
    norm_ticker = ticker.upper()
    rows = _parse_block_rows(payload, "candles")
    by_ts: dict[datetime, Candle] = {}

    for row in rows:
        ts = _parse_moex_timestamp(row.get("begin"), timeframe)
        open_px = _to_decimal_or_none(row.get("open"))
        high_px = _to_decimal_or_none(row.get("high"))
        low_px = _to_decimal_or_none(row.get("low"))
        close_px = _to_decimal_or_none(row.get("close"))
        if ts is None or open_px is None or high_px is None or low_px is None or close_px is None:
            continue

        vol_raw = _to_decimal_or_none(row.get("volume"))
        volume = _clean_volume(vol_raw) if vol_raw is not None else Decimal("0")

        by_ts[ts] = Candle(
            ticker=norm_ticker,
            timeframe=timeframe,
            ts=ts,
            open=_clean_price(open_px),
            high=_clean_price(high_px),
            low=_clean_price(low_px),
            close=_clean_price(close_px),
            volume=volume,
        )

    return [by_ts[ts] for ts in sorted(by_ts)]


def parse_iss_quotes(
    payload: dict[str, Any],
    meta_map: dict[str, TickerMeta],
) -> dict[str, Quote]:
    """Parse MOEX ISS securities + marketdata JSON into pure Decimal Quotes."""
    sec_rows = {
        str(r["SECID"]).upper(): r
        for r in _parse_block_rows(payload, "securities")
        if r.get("SECID")
    }
    md_rows = {
        str(r["SECID"]).upper(): r
        for r in _parse_block_rows(payload, "marketdata")
        if r.get("SECID")
    }

    all_secids = list(dict.fromkeys([*md_rows.keys(), *sec_rows.keys()]))
    filter_to_meta = bool(meta_map)
    now_utc = datetime.now(UTC)
    quotes: dict[str, Quote] = {}

    for secid in all_secids:
        if filter_to_meta and secid not in meta_map:
            continue
        sec = sec_rows.get(secid, {})
        md = md_rows.get(secid, {})
        meta = meta_map.get(secid) or DEFAULT_TICKER_META.get(secid)
        is_index = meta.is_index if meta is not None else secid == IMOEX_TICKER

        if is_index:
            last_raw = _first_decimal(md, ("CURRENTVALUE", "LAST", "CLOSEVALUE"))
            if last_raw is None:
                last_raw = _first_decimal(sec, ("LASTVALUE", "PREVPRICE"))
            prev_raw = _first_decimal(md, ("LASTVALUE",))
            if prev_raw is None:
                prev_raw = _first_decimal(sec, ("PREVPRICE", "LASTVALUE"))
            if prev_raw is None:
                last_change = _first_decimal(md, ("LASTCHANGE",))
                if last_raw is not None and last_change is not None:
                    prev_raw = last_raw - last_change
            vol_raw = _first_decimal(md, ("VALTODAY", "VOLTODAY"))
        elif meta is not None and meta.asset_class == "futures":
            last_raw = _first_decimal(
                md,
                ("LAST", "SETTLEPRICE", "CURRENTPRICE", "LCURRENTPRICE", "MARKETPRICE"),
            )
            if last_raw is None:
                last_raw = _first_decimal(sec, ("PREVSETTLEPRICE", "PREVPRICE"))
            prev_raw = _first_decimal(
                sec,
                ("PREVSETTLEPRICE", "PREVLEGALCLOSEPRICE", "PREVPRICE"),
            )
            vol_raw = _first_decimal(md, ("VOLTODAY", "VALTODAY"))
        else:
            last_raw = _first_decimal(md, ("LAST", "LCURRENTPRICE", "MARKETPRICE", "MARKETPRICE2"))
            if last_raw is None:
                last_raw = _first_decimal(sec, ("PREVLEGALCLOSEPRICE", "PREVPRICE"))
            prev_raw = _first_decimal(sec, ("PREVLEGALCLOSEPRICE", "PREVPRICE"))
            vol_raw = _first_decimal(md, ("VOLTODAY", "VALTODAY"))

        last_price = _clean_price(last_raw) if last_raw is not None else None
        prev_close = _clean_price(prev_raw) if prev_raw is not None else None
        change_abs, change_pct = compute_change(last_price, prev_close)
        volume = _clean_volume(vol_raw) if vol_raw is not None else None

        updated_at = _parse_systime(md.get("SYSTIME")) or now_utc
        lot_raw = sec.get("LOTSIZE")
        parsed_lot = (
            int(lot_raw)
            if isinstance(lot_raw, int | float) and not isinstance(lot_raw, bool) and lot_raw > 0
            else None
        )
        if meta is not None:
            name = meta.name
            sector = meta.sector
            lot_size = parsed_lot if parsed_lot is not None else meta.lot_size
            asset_class: AssetClass = meta.asset_class
            board = meta.board
            short_allowed = meta.short_allowed
            default_commission_pct = meta.default_commission_pct
        else:
            name = str(sec.get("SHORTNAME") or sec.get("NAME") or secid)
            sector = "Индекс" if is_index else "MOEX"
            lot_size = parsed_lot if parsed_lot is not None else 1
            asset_class = "index" if is_index else "stock"
            board = "SNDX" if is_index else "TQBR"
            short_allowed = False
            default_commission_pct = Decimal("0") if is_index else Decimal("0.05")

        quotes[secid] = Quote(
            ticker=secid,
            name=name,
            sector=sector,
            lot_size=lot_size,
            last_price=last_price,
            prev_close=prev_close,
            change_abs=change_abs,
            change_pct=change_pct,
            volume=volume,
            updated_at=updated_at,
            is_index=is_index,
            asset_class=asset_class,
            board=board,
            short_allowed=short_allowed,
            default_commission_pct=default_commission_pct,
        )

    return quotes


def parse_iss_securities_meta(
    payload: dict[str, Any],
    base_meta: dict[str, TickerMeta] | None = None,
) -> dict[str, TickerMeta]:
    """Merge LOTSIZE/SHORTNAME from MOEX ISS securities block onto curated metadata."""
    source = base_meta if base_meta is not None else DEFAULT_TICKER_META
    merged: dict[str, TickerMeta] = dict(source)
    for row in _parse_block_rows(payload, "securities"):
        secid_raw = row.get("SECID")
        if not secid_raw:
            continue
        secid = str(secid_raw).upper()
        existing = merged.get(secid)
        lot_raw = row.get("LOTSIZE")
        lot_size = (
            int(lot_raw)
            if isinstance(lot_raw, int | float) and not isinstance(lot_raw, bool) and lot_raw > 0
            else (existing.lot_size if existing is not None else 1)
        )
        if existing is not None:
            merged[secid] = existing.model_copy(update={"lot_size": lot_size})
        else:
            is_index = secid == IMOEX_TICKER
            name = str(row.get("SHORTNAME") or row.get("NAME") or secid)
            merged[secid] = TickerMeta(
                ticker=secid,
                name=name,
                sector="Индекс" if is_index else "MOEX",
                lot_size=lot_size,
                board="SNDX" if is_index else "TQBR",
                is_index=is_index,
            )
    return merged


def _is_index_ticker(ticker: str) -> bool:
    norm = ticker.upper()
    meta = DEFAULT_TICKER_META.get(norm)
    return meta.is_index if meta is not None else norm == IMOEX_TICKER


def _is_futures_ticker(ticker: str) -> bool:
    norm = ticker.upper()
    meta = get_ticker_meta(norm)
    if meta is not None:
        return meta.asset_class == "futures"
    return norm in EXTENDED_FORTS_PERPETUAL_TICKERS


def _ticker_meta_or_default(ticker: str) -> TickerMeta:
    norm = ticker.upper()
    meta = get_ticker_meta(norm)
    if meta is not None:
        return meta
    if norm == IMOEX_TICKER:
        return TickerMeta(
            ticker=norm,
            name=norm,
            sector="Индекс",
            lot_size=1,
            board="SNDX",
            engine="stock",
            market="index",
            asset_class="index",
            short_allowed=False,
            default_commission_pct=Decimal("0"),
            is_index=True,
        )
    if norm in FORTS_PERPETUAL_TICKERS:
        return TickerMeta(
            ticker=norm,
            name=norm,
            sector="Фьючерсы FORTS",
            lot_size=1,
            board="RFUD",
            engine="futures",
            market="forts",
            asset_class="futures",
            short_allowed=True,
            default_commission_pct=Decimal("0.01"),
            is_index=False,
        )
    return TickerMeta(ticker=norm, name=norm, sector="MOEX", lot_size=1)


def _board_path(ticker: str) -> str:
    meta = _ticker_meta_or_default(ticker)
    return f"engines/{meta.engine}/markets/{meta.market}/boards/{meta.board}"


@dataclass(frozen=True)
class CandleFetchResult:
    """Historical candle fetch result carrying explicit incompleteness warnings."""

    candles: list[Candle]
    incomplete: bool = False
    warnings: list[str] = field(default_factory=list)


class MoexIssClient:
    """Async HTTP client for MOEX ISS public endpoints."""

    def __init__(
        self,
        base_url: str = "https://iss.moex.com/iss",
        timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
        *,
        allow_insecure_http_fallback: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.allow_insecure_http_fallback = bool(allow_insecure_http_fallback)
        self.last_http_downgrade: bool = False
        self.last_fetch_incomplete: bool = False
        self.last_fetch_warnings: list[str] = []
        self._external_client = client
        self._owned_client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> MoexIssClient:
        if self._external_client is None and self._owned_client is None:
            self._owned_client = httpx.AsyncClient(
                timeout=self.timeout,
                headers={"User-Agent": "TradeCursor/0.1 (MOEX ISS client)"},
                verify=create_ssl_context(),
                **outbound_proxy_kwargs(self.base_url),
            )
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None

    async def _get_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        active_client = self._external_client or self._owned_client
        if active_client is not None:
            return await self._request_with_retry(active_client, url, params)
        async with httpx.AsyncClient(
            timeout=self.timeout,
            headers={"User-Agent": "TradeCursor/0.1 (MOEX ISS client)"},
            verify=create_ssl_context(),
            **outbound_proxy_kwargs(url),
        ) as temp_client:
            return await self._request_with_retry(temp_client, url, params)

    async def _request_with_retry(
        self,
        client: httpx.AsyncClient,
        url: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        active_url = url
        tried_http_fallback = False
        for attempt in range(3):
            try:
                response = await client.get(active_url, params=params)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError(
                        f"Expected dict JSON from MOEX ISS, got {type(payload).__name__}"
                    )
                return payload
            except httpx.ConnectError as exc:
                if (
                    self.allow_insecure_http_fallback
                    and active_url.startswith("https://")
                    and not tried_http_fallback
                ):
                    tried_http_fallback = True
                    http_url = "http://" + active_url.removeprefix("https://")
                    self.last_http_downgrade = True
                    logger.warning(
                        "MOEX HTTPS connect failed; falling back to plaintext HTTP "
                        "(opt-in moex_allow_http_fallback=True): %s",
                        http_url,
                    )
                    try:
                        response = await client.get(http_url, params=params)
                        response.raise_for_status()
                        payload = response.json()
                        if not isinstance(payload, dict):
                            raise ValueError(
                                f"Expected dict JSON from MOEX ISS, got {type(payload).__name__}"
                            )
                        return payload
                    except (
                        httpx.TimeoutException,
                        httpx.TransportError,
                        httpx.HTTPStatusError,
                    ) as http_exc:
                        if isinstance(
                            http_exc, httpx.HTTPStatusError
                        ) and http_exc.response.status_code not in (
                            429,
                            500,
                            502,
                            503,
                            504,
                        ):
                            raise
                        active_url = http_url
                        last_exc = http_exc
                else:
                    last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(0.5 * (2**attempt))
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (
                    429,
                    500,
                    502,
                    503,
                    504,
                ):
                    raise
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(0.5 * (2**attempt))
        assert last_exc is not None
        raise last_exc

    async def _fetch_candles_endpoint(
        self,
        norm_ticker: str,
        timeframe: Timeframe,
        start_date: date,
        end_date: date,
        endpoint: str,
        *,
        tolerate_errors: bool = False,
    ) -> CandleFetchResult:
        if start_date > end_date:
            return CandleFetchResult(candles=[], incomplete=False, warnings=[])
        if timeframe not in MOEX_INTERVALS:
            raise ValueError(
                f"Timeframe {timeframe.value!r} is not directly fetched from MOEX ISS; "
                "use 1m/1h/1d and resample 5m/15m in MarketStore."
            )
        interval = MOEX_INTERVALS[timeframe]
        all_by_ts: dict[datetime, Candle] = {}
        start_offset = 0
        incomplete = False
        warnings: list[str] = []

        for _ in range(_MAX_PAGES):
            params: dict[str, Any] = {
                "from": start_date.isoformat(),
                "till": end_date.isoformat(),
                "interval": interval,
                "start": start_offset,
                "iss.meta": "off",
            }
            try:
                payload = await self._get_json(endpoint, params)
            except (httpx.HTTPError, ValueError) as exc:
                if tolerate_errors:
                    safe_err = redact_secrets(str(exc))
                    warn_msg = (
                        f"Неполная история MOEX для {norm_ticker} ({timeframe.value}, "
                        f"start={start_offset}): {safe_err}"
                    )
                    logger.warning(
                        "MOEX candles fetch failed for %s (%s, start=%d): %s",
                        norm_ticker,
                        timeframe.value,
                        start_offset,
                        safe_err,
                    )
                    incomplete = True
                    warnings.append(warn_msg)
                    break
                raise
            raw_rows = _parse_block_rows(payload, "candles")
            if not raw_rows:
                if tolerate_errors and start_offset == 0:
                    warn_msg = (
                        f"MOEX вернул пустую историю для {norm_ticker} ({timeframe.value}, "
                        f"{start_date.isoformat()}..{end_date.isoformat()})"
                    )
                    logger.info(
                        "MOEX returned empty candles for %s (%s, %s..%s)",
                        norm_ticker,
                        timeframe.value,
                        start_date.isoformat(),
                        end_date.isoformat(),
                    )
                    incomplete = True
                    warnings.append(warn_msg)
                break

            parsed_page = parse_iss_candles(payload, norm_ticker, timeframe)
            for candle in parsed_page:
                all_by_ts[candle.ts] = candle

            start_offset += len(raw_rows)
            cursor_rows = _parse_block_rows(payload, "candles.cursor")
            if cursor_rows:
                total = cursor_rows[0].get("TOTAL")
                if isinstance(total, int) and start_offset >= total:
                    break
            if len(raw_rows) < _MOEX_DEFAULT_PAGE_SIZE:
                break

        if self.last_http_downgrade:
            warnings.append(
                "Использован небезопасный HTTP-фолбэк MOEX (moex_allow_http_fallback=True)."
            )

        self.last_fetch_incomplete = incomplete
        self.last_fetch_warnings = list(warnings)
        return CandleFetchResult(
            candles=[all_by_ts[ts] for ts in sorted(all_by_ts)],
            incomplete=incomplete,
            warnings=warnings,
        )

    async def fetch_candles_for_board_with_meta(
        self,
        ticker: str,
        timeframe: Timeframe,
        start_date: date,
        end_date: date,
        *,
        board: str = "TQBR",
        engine: str = "stock",
        market: str = "shares",
    ) -> CandleFetchResult:
        """Fetch paginated candles plus explicit completeness/warning metadata."""
        norm_ticker = ticker.upper().strip()
        norm_engine = engine.strip() or "stock"
        norm_market = market.strip() or "shares"
        norm_board = board.strip().upper() or "TQBR"
        endpoint = (
            f"engines/{norm_engine}/markets/{norm_market}/boards/{norm_board}"
            f"/securities/{norm_ticker}/candles.json"
        )
        return await self._fetch_candles_endpoint(
            norm_ticker,
            timeframe,
            start_date,
            end_date,
            endpoint,
            tolerate_errors=norm_board == "RFUD",
        )

    async def fetch_candles_for_board(
        self,
        ticker: str,
        timeframe: Timeframe,
        start_date: date,
        end_date: date,
        *,
        board: str = "TQBR",
        engine: str = "stock",
        market: str = "shares",
    ) -> list[Candle]:
        """Fetch paginated OHLCV candles from an explicit MOEX engine/market/board."""
        result = await self.fetch_candles_for_board_with_meta(
            ticker,
            timeframe,
            start_date,
            end_date,
            board=board,
            engine=engine,
            market=market,
        )
        return result.candles

    async def fetch_candles_with_meta(
        self,
        ticker: str,
        timeframe: Timeframe,
        start_date: date,
        end_date: date,
    ) -> CandleFetchResult:
        """Fetch paginated OHLCV candles plus explicit completeness/warning metadata."""
        norm_ticker = ticker.upper()
        is_futures = _is_futures_ticker(norm_ticker)
        endpoint = f"{_board_path(norm_ticker)}/securities/{norm_ticker}/candles.json"
        return await self._fetch_candles_endpoint(
            norm_ticker,
            timeframe,
            start_date,
            end_date,
            endpoint,
            tolerate_errors=is_futures,
        )

    async def fetch_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        start_date: date,
        end_date: date,
    ) -> list[Candle]:
        """Fetch paginated OHLCV candles from MOEX ISS between start_date and end_date."""
        result = await self.fetch_candles_with_meta(ticker, timeframe, start_date, end_date)
        return result.candles

    async def fetch_candles_1m(
        self,
        ticker: str,
        days: int = 7,
        *,
        end_date: date | None = None,
    ) -> list[Candle]:
        """Fetch paginated 1-minute MOEX ISS candles for the last ``days`` calendar days."""
        eff_end = end_date if end_date is not None else datetime.now(UTC).date()
        start_date = eff_end - timedelta(days=max(1, days))
        return await self.fetch_candles(ticker, Timeframe.M1, start_date, eff_end)

    async def fetch_live_quotes(self, tickers: list[str]) -> dict[str, Quote]:
        """Fetch latest quotes snapshot across TQBR shares, RFUD FORTS, and SNDX indices."""
        if not tickers:
            return {}
        norm_tickers = list(dict.fromkeys(t.upper() for t in tickers if t.strip()))
        groups: dict[str, list[str]] = {}
        for ticker in norm_tickers:
            groups.setdefault(_board_path(ticker), []).append(ticker)

        quotes: dict[str, Quote] = {}

        for board_path, group in groups.items():
            meta_map = {t: _ticker_meta_or_default(t) for t in group}
            is_forts = "/forts/boards/RFUD" in board_path
            try:
                payload = await self._get_json(
                    f"{board_path}/securities.json",
                    {
                        "securities": ",".join(group),
                        "iss.meta": "off",
                        "iss.only": "securities,marketdata",
                    },
                )
                parsed = parse_iss_quotes(payload, meta_map)
                if is_forts and not parsed:
                    logger.info("MOEX FORTS returned empty quotes for %s", ",".join(group))
                quotes.update(parsed)
            except (httpx.HTTPError, ValueError) as exc:
                if is_forts:
                    logger.warning(
                        "MOEX FORTS quotes fetch failed for %s: %s",
                        ",".join(group),
                        redact_secrets(str(exc)),
                    )
                    continue
                raise

        return quotes

    async def fetch_security_metadata(self, tickers: list[str]) -> dict[str, TickerMeta]:
        """Fetch LOTSIZE/SHORTNAME metadata from MOEX ISS with fallback to DEFAULT_TICKER_META."""
        norm_tickers = list(dict.fromkeys(t.upper() for t in tickers if t.strip()))
        result: dict[str, TickerMeta] = {t: _ticker_meta_or_default(t) for t in norm_tickers}

        groups: dict[str, list[str]] = {}
        for ticker in norm_tickers:
            groups.setdefault(_board_path(ticker), []).append(ticker)

        for board_path, group in groups.items():
            try:
                payload = await self._get_json(
                    f"{board_path}/securities.json",
                    {
                        "securities": ",".join(group),
                        "iss.meta": "off",
                        "iss.only": "securities",
                    },
                )
                merged = parse_iss_securities_meta(payload, base_meta=result)
                for t in group:
                    if t in merged:
                        result[t] = merged[t]
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning(
                    "MOEX metadata fetch failed for %s: %s",
                    ",".join(group),
                    redact_secrets(str(exc)),
                )

        return result


@dataclass(frozen=True)
class IncrementalRefreshResult:
    """Summary returned by an incremental MOEX candle refresh."""

    updated_tickers: list[str]
    new_bars_1d: int
    new_bars_1h: int
    last_bar_ts: str | None
    errors: dict[str, str] = field(default_factory=dict)
    new_bars_1m: int = 0


def _compute_incremental_start(
    last_ts: datetime | None,
    end_date: date,
    fallback_days: int,
    overlap_days: int,
) -> date:
    if last_ts is None:
        return end_date - timedelta(days=max(1, fallback_days))
    base_date = last_ts.astimezone(UTC).date()
    start_date = base_date - timedelta(days=max(0, overlap_days))
    return min(start_date, end_date)


async def refresh_market_candles(
    market_store: MarketStore,
    tickers: list[str] | None = None,
    *,
    moex_client: MoexIssClient | None = None,
    base_url: str = "https://iss.moex.com/iss",
    concurrency: int = 4,
    fallback_days_1d: int = 365 * 3,
    fallback_days_1h: int = 60,
    overlap_days_1d: int = 0,
    overlap_days_1h: int = 0,
    include_1m: bool = False,
    fallback_days_1m: int = 7,
    overlap_days_1m: int = 0,
    end_date: date | None = None,
) -> IncrementalRefreshResult:
    """Fetch only new 1d/1h (and optionally 1m) candles since last stored ts and upsert them."""
    source_tickers = tickers if tickers is not None else list(ALL_UNIVERSE_TICKERS)
    norm_tickers = list(dict.fromkeys(t.upper().strip() for t in source_tickers if t.strip()))
    if not norm_tickers:
        return IncrementalRefreshResult(
            updated_tickers=[],
            new_bars_1d=0,
            new_bars_1h=0,
            last_bar_ts=None,
            errors={},
            new_bars_1m=0,
        )

    eff_end = end_date if end_date is not None else datetime.now(UTC).date()
    last_ts_1d = market_store.get_last_timestamps(Timeframe.D1, norm_tickers)
    last_ts_1h = market_store.get_last_timestamps(Timeframe.H1, norm_tickers)
    last_ts_1m = market_store.get_last_timestamps(Timeframe.M1, norm_tickers) if include_1m else {}

    sem = asyncio.Semaphore(max(1, concurrency))

    async def _fetch_one(
        client: MoexIssClient,
        ticker: str,
    ) -> tuple[str, list[Candle], list[Candle], list[Candle], str | None]:
        start_1d = _compute_incremental_start(
            last_ts_1d.get(ticker), eff_end, fallback_days_1d, overlap_days_1d
        )
        start_1h = _compute_incremental_start(
            last_ts_1h.get(ticker), eff_end, fallback_days_1h, overlap_days_1h
        )
        async with sem:
            try:
                if include_1m and not _is_index_ticker(ticker):
                    start_1m = _compute_incremental_start(
                        last_ts_1m.get(ticker), eff_end, fallback_days_1m, overlap_days_1m
                    )
                    candles_1d, candles_1h, candles_1m = await asyncio.gather(
                        client.fetch_candles(ticker, Timeframe.D1, start_1d, eff_end),
                        client.fetch_candles(ticker, Timeframe.H1, start_1h, eff_end),
                        client.fetch_candles(ticker, Timeframe.M1, start_1m, eff_end),
                    )
                    return ticker, candles_1d, candles_1h, candles_1m, None
                candles_1d, candles_1h = await asyncio.gather(
                    client.fetch_candles(ticker, Timeframe.D1, start_1d, eff_end),
                    client.fetch_candles(ticker, Timeframe.H1, start_1h, eff_end),
                )
                return ticker, candles_1d, candles_1h, [], None
            except Exception as exc:  # noqa: BLE001
                safe_msg = redact_secrets(str(exc))
                logger.warning("Incremental MOEX refresh failed for %s: %s", ticker, safe_msg)
                return ticker, [], [], [], safe_msg

    if moex_client is not None:
        fetched = await asyncio.gather(*(_fetch_one(moex_client, t) for t in norm_tickers))
    else:
        async with MoexIssClient(base_url=base_url) as client:
            fetched = await asyncio.gather(*(_fetch_one(client, t) for t in norm_tickers))

    all_1d: list[Candle] = []
    all_1h: list[Candle] = []
    all_1m: list[Candle] = []
    updated_tickers: list[str] = []
    errors: dict[str, str] = {}

    for ticker, c_1d, c_1h, c_1m, err in fetched:
        if err is not None:
            errors[ticker] = err
            continue
        if c_1d or c_1h or c_1m:
            updated_tickers.append(ticker)
        all_1d.extend(c_1d)
        all_1h.extend(c_1h)
        all_1m.extend(c_1m)

    _upserted_1d, new_bars_1d = market_store.upsert_candles_incremental(Timeframe.D1, all_1d)
    _upserted_1h, new_bars_1h = market_store.upsert_candles_incremental(Timeframe.H1, all_1h)
    new_bars_1m = 0
    if include_1m and all_1m:
        _upserted_1m, new_bars_1m = market_store.upsert_candles_1m(all_1m)

    after_1d = market_store.get_last_timestamps(Timeframe.D1, norm_tickers)
    after_1h = market_store.get_last_timestamps(Timeframe.H1, norm_tickers)
    all_after = [*after_1d.values(), *after_1h.values()]
    if include_1m:
        after_1m = market_store.get_last_timestamps(Timeframe.M1, norm_tickers)
        all_after.extend(after_1m.values())
    last_bar_ts = max(all_after).astimezone(UTC).isoformat() if all_after else None

    return IncrementalRefreshResult(
        updated_tickers=sorted(updated_tickers),
        new_bars_1d=new_bars_1d,
        new_bars_1h=new_bars_1h,
        last_bar_ts=last_bar_ts,
        errors=errors,
        new_bars_1m=new_bars_1m,
    )
