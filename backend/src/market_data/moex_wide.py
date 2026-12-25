"""Full MOEX market snapshot feed (TQBR equities, RFUD FORTS, bonds) with fast RAM search."""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import httpx

from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import configure_windows_truststore, create_ssl_context
from src.domain.models import HUNDRED, ZERO, DecimalModel, q2, q4
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)

WideAssetClass = Literal["stock", "futures", "bond", "index", "etf", "option"]

_SNAPSHOT_FILENAME = "wide_snapshot.json"
_TWO = Decimal("2")
_TEN_THOUSAND = Decimal("10000")
_NEG_ONE = Decimal("-1")
_TQBR_PATH = "engines/stock/markets/shares/boards/TQBR/securities.json"
_RFUD_PATH = "engines/futures/markets/forts/boards/RFUD/securities.json"


class WideInstrument(DecimalModel):
    """Normalized MOEX instrument snapshot across shares, FORTS futures, bonds, and indices."""

    ticker: str
    name: str
    short_name: str
    asset_class: WideAssetClass
    board: str
    engine: str
    market: str
    last_price: Decimal | None = None
    prev_close: Decimal | None = None
    change_pct: Decimal | None = None
    turnover_rub: Decimal | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    spread_bps: int | None = None
    numtrades: int | None = None
    lot_size: int = 1
    open_interest: int | None = None
    open_interest_delta: int | None = None
    price_limit_up: Decimal | None = None
    price_limit_down: Decimal | None = None
    trading_status: str | None = None
    is_discrete_auction: bool | None = None
    ytm_pct: Decimal | None = None
    updated_at: datetime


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


def _to_positive_decimal_or_none(value: Any) -> Decimal | None:
    dec = _to_decimal_or_none(value)
    if dec is None or dec <= ZERO:
        return None
    return dec


def _to_nonneg_int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < ZERO:
        return None
    return int(dec)


def _to_int_or_none(value: Any) -> int | None:
    dec = _to_decimal_or_none(value)
    return int(dec) if dec is not None else None


def _trading_state(md: dict[str, Any]) -> tuple[str | None, bool | None]:
    raw = md.get("TRADINGSTATUS") or md.get("STATUS")
    status = str(raw).strip().upper() if raw is not None and str(raw).strip() else None
    if status is None:
        return None, None
    return status, status in {"D", "DISCRETE_AUCTION", "TRADING_STATUS_DISCRETE_AUCTION"}


def _clean_price(value: Decimal) -> Decimal:
    dec = q4(value)
    normalized = dec.normalize()
    if normalized == 0:
        return Decimal("0.00")
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return q2(dec)
    return normalized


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
        if isinstance(raw_row, list):
            rows.append(dict(zip(columns, raw_row, strict=False)))
    return rows


def _first_positive_decimal(row: dict[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        if key in row:
            parsed = _to_positive_decimal_or_none(row.get(key))
            if parsed is not None:
                return parsed
    return None


def _first_decimal(row: dict[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        if key in row:
            parsed = _to_decimal_or_none(row.get(key))
            if parsed is not None:
                return parsed
    return None


def compute_spread_bps(bid: Decimal | None, ask: Decimal | None) -> int | None:
    """Compute spread in basis points using strict Decimal: (ask-bid)/mid * 10000."""
    if bid is None or ask is None or bid <= ZERO or ask < bid:
        return None
    mid = (ask + bid) / _TWO
    if mid <= ZERO:
        return None
    bps = ((ask - bid) / mid) * _TEN_THOUSAND
    return int(bps.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _compute_change_pct(last_price: Decimal | None, prev_close: Decimal | None) -> Decimal | None:
    if last_price is None or prev_close is None or prev_close <= ZERO:
        return None
    return q2(((last_price - prev_close) / prev_close) * HUNDRED)


def _is_perpetual_future(secid: str) -> bool:
    upper = secid.upper()
    return upper.endswith("RUBF") or upper in ("IMOEXF", "GLDRUBF")


def parse_wide_tqbr_payload(
    payload: dict[str, Any],
    now_utc: datetime | None = None,
) -> list[WideInstrument]:
    """Parse MOEX ISS TQBR securities + marketdata payload into WideInstrument list."""
    ts = now_utc or datetime.now(tz=UTC)
    sec_rows = _parse_block_rows(payload, "securities")
    md_rows = _parse_block_rows(payload, "marketdata")
    md_by_secid: dict[str, dict[str, Any]] = {}
    for row in md_rows:
        sid = str(row.get("SECID") or "").upper().strip()
        if sid:
            md_by_secid[sid] = row

    items: list[WideInstrument] = []
    seen: set[str] = set()
    for sec in sec_rows:
        secid = str(sec.get("SECID") or "").upper().strip()
        if not secid or secid in seen:
            continue
        seen.add(secid)
        md = md_by_secid.get(secid, {})

        last_raw = _first_positive_decimal(
            md,
            ("LAST", "LCURRENTPRICE", "MARKETPRICE", "MARKETPRICE2"),
        )
        if last_raw is None:
            last_raw = _first_positive_decimal(sec, ("PREVPRICE", "PREVLEGALCLOSEPRICE"))

        prev_raw = _first_positive_decimal(sec, ("PREVLEGALCLOSEPRICE", "PREVPRICE"))
        last_price = _clean_price(last_raw) if last_raw is not None else None
        prev_close = _clean_price(prev_raw) if prev_raw is not None else None
        change_pct = _compute_change_pct(last_price, prev_close)

        turnover_raw = _first_decimal(md, ("VALTODAY", "VALTODAY_RUR"))
        turnover_rub = (
            q2(turnover_raw) if turnover_raw is not None and turnover_raw >= ZERO else None
        )

        bid_raw = _to_positive_decimal_or_none(md.get("BID"))
        ask_raw = _to_positive_decimal_or_none(md.get("OFFER"))
        bid = _clean_price(bid_raw) if bid_raw is not None else None
        ask = _clean_price(ask_raw) if ask_raw is not None else None
        spread_bps = compute_spread_bps(bid, ask)
        price_limit_up = _first_positive_decimal(md, ("HIGHLIMIT",))
        price_limit_down = _first_positive_decimal(md, ("LOWLIMIT",))
        trading_status, is_discrete_auction = _trading_state(md)

        numtrades = _to_nonneg_int_or_none(md.get("NUMTRADES"))
        raw_lot = _to_nonneg_int_or_none(sec.get("LOTSIZE"))
        lot_size = raw_lot if raw_lot is not None and raw_lot > 0 else 1

        short_name = str(sec.get("SHORTNAME") or secid).strip() or secid
        name = str(sec.get("SECNAME") or sec.get("NAME") or short_name).strip() or short_name

        items.append(
            WideInstrument(
                ticker=secid,
                name=name,
                short_name=short_name,
                asset_class="stock",
                board="TQBR",
                engine="stock",
                market="shares",
                last_price=last_price,
                prev_close=prev_close,
                change_pct=change_pct,
                turnover_rub=turnover_rub,
                bid=bid,
                ask=ask,
                spread_bps=spread_bps,
                numtrades=numtrades,
                lot_size=lot_size,
                open_interest=None,
                open_interest_delta=None,
                price_limit_up=_clean_price(price_limit_up) if price_limit_up is not None else None,
                price_limit_down=(
                    _clean_price(price_limit_down) if price_limit_down is not None else None
                ),
                trading_status=trading_status,
                is_discrete_auction=is_discrete_auction,
                ytm_pct=None,
                updated_at=ts,
            )
        )

    items.sort(
        key=lambda x: (
            -(x.turnover_rub if x.turnover_rub is not None else _NEG_ONE),
            x.ticker,
        )
    )
    return items


def parse_wide_rfud_payload(
    payload: dict[str, Any],
    now_utc: datetime | None = None,
) -> list[WideInstrument]:
    """Parse MOEX ISS RFUD FORTS payload keeping perpetuals and active liquid futures."""
    ts = now_utc or datetime.now(tz=UTC)
    sec_rows = _parse_block_rows(payload, "securities")
    md_rows = _parse_block_rows(payload, "marketdata")
    md_by_secid: dict[str, dict[str, Any]] = {}
    for row in md_rows:
        sid = str(row.get("SECID") or "").upper().strip()
        if sid:
            md_by_secid[sid] = row

    items: list[WideInstrument] = []
    seen: set[str] = set()
    for sec in sec_rows:
        secid = str(sec.get("SECID") or "").upper().strip()
        if not secid or secid in seen:
            continue
        seen.add(secid)
        md = md_by_secid.get(secid, {})

        last_raw = _first_positive_decimal(
            md,
            ("LAST", "SETTLEPRICE", "CURRENTPRICE", "LCURRENTPRICE", "MARKETPRICE"),
        )
        if last_raw is None:
            last_raw = _first_positive_decimal(sec, ("PREVSETTLEPRICE", "PREVPRICE"))
        if last_raw is None or last_raw <= ZERO:
            continue

        turnover_raw = _first_decimal(md, ("VALTODAY", "VALTODAY_RUR"))
        turnover_rub = (
            q2(turnover_raw) if turnover_raw is not None and turnover_raw >= ZERO else None
        )
        numtrades = _to_nonneg_int_or_none(md.get("NUMTRADES"))
        open_interest = _to_nonneg_int_or_none(md.get("OPENPOSITION"))
        open_interest_delta = _to_int_or_none(md.get("OICHANGE"))
        price_limit_up = _first_positive_decimal(md, ("HIGHLIMIT",))
        price_limit_down = _first_positive_decimal(md, ("LOWLIMIT",))
        trading_status, is_discrete_auction = _trading_state(md)
        is_perp = _is_perpetual_future(secid)

        has_activity = (
            is_perp
            or (turnover_rub is not None and turnover_rub > ZERO)
            or (numtrades is not None and numtrades > 0)
            or (open_interest is not None and open_interest > 0)
        )
        if not has_activity:
            continue

        prev_raw = _first_positive_decimal(
            sec,
            ("PREVSETTLEPRICE", "PREVLEGALCLOSEPRICE", "PREVPRICE"),
        )
        last_price = _clean_price(last_raw)
        prev_close = _clean_price(prev_raw) if prev_raw is not None else None
        change_pct = _compute_change_pct(last_price, prev_close)

        bid_raw = _to_positive_decimal_or_none(md.get("BID"))
        ask_raw = _to_positive_decimal_or_none(md.get("OFFER"))
        bid = _clean_price(bid_raw) if bid_raw is not None else None
        ask = _clean_price(ask_raw) if ask_raw is not None else None
        spread_bps = compute_spread_bps(bid, ask)

        raw_lot = _to_nonneg_int_or_none(sec.get("LOTSIZE"))
        lot_size = raw_lot if raw_lot is not None and raw_lot > 0 else 1

        short_name = str(sec.get("SHORTNAME") or secid).strip() or secid
        name = str(sec.get("SECNAME") or sec.get("NAME") or short_name).strip() or short_name

        items.append(
            WideInstrument(
                ticker=secid,
                name=name,
                short_name=short_name,
                asset_class="futures",
                board="RFUD",
                engine="futures",
                market="forts",
                last_price=last_price,
                prev_close=prev_close,
                change_pct=change_pct,
                turnover_rub=turnover_rub,
                bid=bid,
                ask=ask,
                spread_bps=spread_bps,
                numtrades=numtrades,
                lot_size=lot_size,
                open_interest=open_interest,
                open_interest_delta=open_interest_delta,
                price_limit_up=_clean_price(price_limit_up) if price_limit_up is not None else None,
                price_limit_down=(
                    _clean_price(price_limit_down) if price_limit_down is not None else None
                ),
                trading_status=trading_status,
                is_discrete_auction=is_discrete_auction,
                ytm_pct=None,
                updated_at=ts,
            )
        )

    items.sort(
        key=lambda x: (
            -(x.turnover_rub if x.turnover_rub is not None else _NEG_ONE),
            -(x.open_interest if x.open_interest is not None else -1),
            x.ticker,
        )
    )
    return items


def _build_default_meta_instruments(
    now_utc: datetime | None = None,
) -> tuple[list[WideInstrument], list[WideInstrument]]:
    ts = now_utc or datetime.now(tz=UTC)
    stocks: list[WideInstrument] = []
    futures: list[WideInstrument] = []
    for meta in DEFAULT_TICKER_META.values():
        if meta.asset_class == "index":
            continue
        inst = WideInstrument(
            ticker=meta.ticker,
            name=meta.name,
            short_name=meta.name,
            asset_class=meta.asset_class,
            board=meta.board,
            engine=meta.engine,
            market=meta.market,
            lot_size=meta.lot_size,
            updated_at=ts,
        )
        if meta.asset_class == "futures":
            futures.append(inst)
        else:
            stocks.append(inst)
    return stocks, futures


def _bond_to_wide(bond: Any) -> WideInstrument:
    secid = str(getattr(bond, "secid", "")).upper().strip()
    short_name = str(getattr(bond, "short_name", "") or secid).strip()
    name = str(getattr(bond, "name", "") or short_name).strip()
    updated_raw = getattr(bond, "updated_at", None)
    updated_at = updated_raw if isinstance(updated_raw, datetime) else datetime.now(tz=UTC)
    return WideInstrument(
        ticker=secid,
        name=name,
        short_name=short_name,
        asset_class="bond",
        board=str(getattr(bond, "board", "TQCB")),
        engine="stock",
        market="bonds",
        last_price=getattr(bond, "dirty_price_rub", None),
        prev_close=None,
        change_pct=None,
        turnover_rub=getattr(bond, "turnover_rub", None),
        bid=None,
        ask=None,
        spread_bps=None,
        numtrades=None,
        lot_size=1,
        open_interest=None,
        ytm_pct=getattr(bond, "ytm_pct", None),
        updated_at=updated_at,
    )


class WideMarketFeed:
    """RAM-cached wide MOEX market feed with atomic JSON snapshot and fast search."""

    def __init__(
        self,
        market_dir: Path,
        *,
        moex_base_url: str = "https://iss.moex.com/iss",
        bonds_service: Any | None = None,
        ttl_sec: float = 45.0,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.market_dir = Path(market_dir)
        self.moex_base_url = moex_base_url.rstrip("/")
        self._bonds_service = bonds_service
        self.ttl_sec = ttl_sec
        self.timeout = timeout
        self._transport = transport
        self._snapshot_path = self.market_dir / _SNAPSHOT_FILENAME

        self._stocks: list[WideInstrument] = []
        self._futures: list[WideInstrument] = []
        self._by_ticker: dict[str, WideInstrument] = {}
        self._search_index: list[tuple[str, str, str, WideInstrument]] = []
        self._loaded = False
        self._last_refresh_mono: float | None = None

    @property
    def snapshot_path(self) -> Path:
        return self._snapshot_path

    def _rebuild_indices(self) -> None:
        by_ticker: dict[str, WideInstrument] = {}
        search_idx: list[tuple[str, str, str, WideInstrument]] = []
        for inst in (*self._stocks, *self._futures):
            t_upper = inst.ticker.upper()
            by_ticker[t_upper] = inst
            search_idx.append((t_upper.lower(), inst.name.lower(), inst.short_name.lower(), inst))
        self._by_ticker = by_ticker
        self._search_index = search_idx

    def _save_snapshot(self) -> None:
        self.market_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "saved_at": datetime.now(tz=UTC).isoformat(),
            "stocks": [s.model_dump(mode="json") for s in self._stocks],
            "futures": [f.model_dump(mode="json") for f in self._futures],
        }
        tmp_path = self._snapshot_path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp_path, self._snapshot_path)
        except OSError as exc:
            logger.warning(
                "Failed to persist wide MOEX snapshot: %s",
                redact_secrets(str(exc)),
            )
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def _load_snapshot(self) -> bool:
        if not self._snapshot_path.exists():
            return False
        try:
            raw = json.loads(self._snapshot_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return False
            stocks_raw = raw.get("stocks")
            futures_raw = raw.get("futures")
            stocks = (
                [WideInstrument.model_validate(item) for item in stocks_raw]
                if isinstance(stocks_raw, list)
                else []
            )
            futures = (
                [WideInstrument.model_validate(item) for item in futures_raw]
                if isinstance(futures_raw, list)
                else []
            )
            if not stocks and not futures:
                return False
            self._stocks = stocks
            self._futures = futures
            self._rebuild_indices()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to read wide MOEX snapshot: %s",
                redact_secrets(str(exc)),
            )
            return False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        if not self._load_snapshot():
            self._stocks, self._futures = _build_default_meta_instruments()
            self._rebuild_indices()
        self._loaded = True

    def _get_bond_instruments(self) -> list[WideInstrument]:
        if self._bonds_service is None:
            return []
        list_bonds = getattr(self._bonds_service, "list_bonds", None)
        if not callable(list_bonds):
            return []
        try:
            raw_bonds = list_bonds(sort_by="turnover_rub", sort_dir="desc")
        except Exception as exc:  # noqa: BLE001
            logger.debug("WideMarketFeed bonds lookup skipped: %s", redact_secrets(str(exc)))
            return []
        return [_bond_to_wide(b) for b in raw_bonds if getattr(b, "secid", None)]

    async def _fetch_board_json(self, client: httpx.AsyncClient, path: str) -> dict[str, Any]:
        params = {"iss.meta": "off", "iss.only": "securities,marketdata"}
        primary_url = f"{self.moex_base_url}/{path.lstrip('/')}"
        response = await client.get(primary_url, params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError(
                f"Expected dict JSON from MOEX ISS, got {type(payload).__name__}"
            ) from None
        return payload

    async def refresh(self, *, force: bool = False) -> dict[str, int]:
        """Refresh wide TQBR equities and RFUD FORTS snapshots with offline fallback."""
        self._ensure_loaded()
        now_mono = time.monotonic()
        if (
            not force
            and self._last_refresh_mono is not None
            and (now_mono - self._last_refresh_mono) < self.ttl_sec
        ):
            return self.get_universe_counts()

        configure_windows_truststore()
        now_utc = datetime.now(tz=UTC)
        new_stocks: list[WideInstrument] = []
        new_futures: list[WideInstrument] = []

        client_kwargs: dict[str, Any] = {
            "timeout": self.timeout,
            "headers": {"User-Agent": "TradeCursor/0.1 (MOEX wide feed)"},
            "verify": create_ssl_context(),
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        else:
            client_kwargs.update(outbound_proxy_kwargs(self.moex_base_url))

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                try:
                    tqbr_payload = await self._fetch_board_json(client, _TQBR_PATH)
                    new_stocks = parse_wide_tqbr_payload(tqbr_payload, now_utc=now_utc)
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning(
                        "MOEX wide TQBR fetch failed: %s",
                        redact_secrets(str(exc)),
                    )
                try:
                    rfud_payload = await self._fetch_board_json(client, _RFUD_PATH)
                    new_futures = parse_wide_rfud_payload(rfud_payload, now_utc=now_utc)
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning(
                        "MOEX wide RFUD fetch failed: %s",
                        redact_secrets(str(exc)),
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("MOEX wide feed client error: %s", redact_secrets(str(exc)))

        if new_stocks or new_futures:
            if new_stocks:
                self._stocks = new_stocks
            if new_futures:
                self._futures = new_futures
            self._rebuild_indices()
            self._last_refresh_mono = now_mono
            self._save_snapshot()

        return self.get_universe_counts()

    async def warmup(self) -> dict[str, int]:
        """Load disk snapshot immediately, then attempt a non-forced live refresh."""
        self._ensure_loaded()
        return await self.refresh(force=False)

    def get_instrument(self, ticker: str) -> WideInstrument | None:
        """Look up an instrument by ticker (case-insensitive) across stocks, futures, and bonds."""
        self._ensure_loaded()
        needle = ticker.upper().strip()
        if not needle:
            return None
        found = self._by_ticker.get(needle)
        if found is not None:
            return found
        if self._bonds_service is not None:
            get_bond = getattr(self._bonds_service, "get_bond", None)
            if callable(get_bond):
                try:
                    bond = get_bond(needle)
                except Exception:  # noqa: BLE001
                    bond = None
                if bond is not None:
                    return _bond_to_wide(bond)
        return None

    def list_instruments(self, asset_class: str = "all") -> list[WideInstrument]:
        """Return cached instruments filtered by asset_class ('all', 'stock', 'futures', 'bond')."""
        self._ensure_loaded()
        norm = asset_class.strip().lower()
        if norm == "stock":
            return list(self._stocks)
        if norm == "futures":
            return list(self._futures)
        if norm == "bond":
            return self._get_bond_instruments()
        return [*self._stocks, *self._futures, *self._get_bond_instruments()]

    def get_universe_counts(self) -> dict[str, int]:
        """Return instrument counts across stocks, futures, and bonds."""
        self._ensure_loaded()
        bonds_count = len(self._get_bond_instruments())
        return {
            "stocks": len(self._stocks),
            "futures": len(self._futures),
            "bonds": bonds_count,
        }

    def search(
        self,
        q: str = "",
        asset_class: str = "all",
        limit: int = 30,
    ) -> list[WideInstrument]:
        """Fast RAM search across stocks, FORTS, and bonds by ticker and Russian name."""
        self._ensure_loaded()
        eff_limit = max(1, min(limit, 200))
        norm_class = asset_class.strip().lower()
        needle = q.strip().lower()

        candidates: list[tuple[str, str, str, WideInstrument]] = []
        if norm_class in ("all", "", "stock"):
            candidates.extend(
                entry for entry in self._search_index if entry[3].asset_class == "stock"
            )
        if norm_class in ("all", "", "futures"):
            candidates.extend(
                entry for entry in self._search_index if entry[3].asset_class == "futures"
            )
        if norm_class in ("all", "", "bond"):
            for bond_inst in self._get_bond_instruments():
                candidates.append(
                    (
                        bond_inst.ticker.lower(),
                        bond_inst.name.lower(),
                        bond_inst.short_name.lower(),
                        bond_inst,
                    )
                )

        if not needle:
            ranked_empty = sorted(
                (entry[3] for entry in candidates),
                key=lambda x: (
                    -(x.turnover_rub if x.turnover_rub is not None else _NEG_ONE),
                    x.ticker,
                ),
            )
            return ranked_empty[:eff_limit]

        scored: list[tuple[int, Decimal, str, WideInstrument]] = []
        for t_low, name_low, short_low, inst in candidates:
            if t_low == needle:
                tier = 0
            elif t_low.startswith(needle):
                tier = 1
            elif needle in t_low:
                tier = 2
            elif short_low.startswith(needle) or name_low.startswith(needle):
                tier = 3
            elif needle in short_low or needle in name_low:
                tier = 4
            else:
                continue
            neg_turnover = -(inst.turnover_rub if inst.turnover_rub is not None else _NEG_ONE)
            scored.append((tier, neg_turnover, inst.ticker, inst))

        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return [item[3] for item in scored[:eff_limit]]
