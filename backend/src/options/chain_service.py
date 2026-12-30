"""Stage 18B live FORTS ROPD option chain service (strict TLS + 60s TTL cache)."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import create_ssl_context
from src.domain.models import HUNDRED, ZERO, q2, q4
from src.domain.options import OptionType
from src.options.pricing import (
    PricingModel,
    days_to_years,
    price_option,
    solve_implied_volatility,
)

logger = logging.getLogger(__name__)

MOEX_ROPD_URL = (
    "https://iss.moex.com/iss/engines/futures/markets/options/boards/ROPD/securities.json"
)
_ROPD_SEC_COLS = (
    "SECID,BOARDID,SHORTNAME,ASSETCODE,OPTIONTYPE,STRIKE,CENTRALSTRIKE,"
    "LASTTRADEDATE,MINSTEP,STEPPRICE,PREVSETTLEPRICE,SETTLEPRICE_CLR,"
    "PREVOPENPOSITION,UNDERLYINGASSET,UNDERLYINGTYPE,UNDERLYINGSETTLEPRICE,IMNP,IMBUY"
)
_ROPD_MD_COLS = "SECID,BID,OFFER,LAST,SETTLEPRICE,VOLTODAY,NUMTRADES,OPENPOSITION,UPDATETIME"

_DEFAULT_TTL_SEC = 60.0
_DEFAULT_RISK_FREE_RATE = Decimal("0.14")
_HALF = Decimal("0.5")
_TWO = Decimal("2")


@dataclass(frozen=True, slots=True)
class UnderlyingDef:
    """Mapping between UI underlying code and MOEX ISS ROPD asset filters."""

    code: str
    label_ru: str
    asset_code: str
    underlying_type: str  # "F" (futures, Black-76) | "S" (equity spot, Black-Scholes)
    model: PricingModel
    currency: str = "RUB"


SUPPORTED_UNDERLYINGS: tuple[UnderlyingDef, ...] = (
    UnderlyingDef("Si", "USD/RUB (Si)", "Si", "F", "BLACK_76"),
    UnderlyingDef("RI", "Индекс РТС (RI)", "RTS", "F", "BLACK_76"),
    UnderlyingDef("MIX", "Индекс Мосбиржи (MIX)", "MIX", "F", "BLACK_76"),
    UnderlyingDef("BR", "Нефть Brent (BR)", "BR", "F", "BLACK_76"),
    UnderlyingDef("NG", "Природный газ (NG)", "NG", "F", "BLACK_76"),
    UnderlyingDef("GD", "Золото (GD)", "GOLD", "F", "BLACK_76"),
    UnderlyingDef("CR", "CNY/RUB (CR)", "CNY", "F", "BLACK_76"),
    UnderlyingDef("SBERF", "Фьючерс Сбер (SBERF)", "SBRF", "F", "BLACK_76"),
    UnderlyingDef("SBER", "Акция Сбер (SBER)", "SBRF", "S", "BLACK_SCHOLES"),
)

UNDERLYINGS_BY_CODE: dict[str, UnderlyingDef] = {u.code.upper(): u for u in SUPPORTED_UNDERLYINGS}


def _to_dec(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = Decimal(text)
        return val if val.is_finite() else None
    except InvalidOperation:
        return None


def _to_int(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    try:
        return max(0, int(raw))
    except (ValueError, TypeError):
        return 0


def _fmt_dec(value: Decimal | None, *, fallback: str | None = None) -> str | None:
    if value is None:
        return fallback
    return format(value, "f")


def _extract_table(payload: dict[str, Any], block_name: str) -> list[dict[str, Any]]:
    block = payload.get(block_name)
    if not isinstance(block, dict):
        return []
    cols = block.get("columns")
    data = block.get("data")
    if not isinstance(cols, list) or not isinstance(data, list):
        return []
    return [dict(zip(cols, row, strict=False)) for row in data if isinstance(row, list)]


@dataclass(slots=True)
class _ParsedContract:
    ticker: str
    asset_code: str
    underlying_asset: str
    underlying_type: str
    underlying_price: Decimal | None
    option_type: OptionType
    strike: Decimal
    central_strike: Decimal | None
    expiry_date: date
    price_step: Decimal
    step_price: Decimal
    im_seller: Decimal | None
    im_buyer: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    settle_price: Decimal | None
    oi: int
    volume: int


def _parse_ropd_payload(
    payload: dict[str, Any],
    *,
    as_of_date: date,
) -> dict[tuple[str, str], list[_ParsedContract]]:
    """Index MOEX ISS ROPD payload by ``(ASSET_CODE, UNDERLYING_TYPE)``."""
    sec_rows = _extract_table(payload, "securities")
    md_rows = _extract_table(payload, "marketdata")
    md_by_sec: dict[str, dict[str, Any]] = {
        str(row.get("SECID", "")).strip(): row for row in md_rows if row.get("SECID")
    }

    target_keys = {(u.asset_code, u.underlying_type) for u in SUPPORTED_UNDERLYINGS}
    indexed: dict[tuple[str, str], list[_ParsedContract]] = defaultdict(list)

    for sec in sec_rows:
        asset_code = str(sec.get("ASSETCODE") or "").strip()
        u_type = str(sec.get("UNDERLYINGTYPE") or "").strip().upper()
        key = (asset_code, u_type)
        if key not in target_keys:
            continue

        secid = str(sec.get("SECID") or "").strip()
        if not secid:
            continue

        opt_raw = str(sec.get("OPTIONTYPE") or "").strip().upper()
        if opt_raw not in ("C", "P"):
            continue
        opt_type: OptionType = "CALL" if opt_raw == "C" else "PUT"

        strike = _to_dec(sec.get("STRIKE"))
        if strike is None or strike <= ZERO:
            continue

        exp_raw = str(sec.get("LASTTRADEDATE") or "").strip()
        try:
            exp_date = date.fromisoformat(exp_raw[:10])
        except ValueError:
            continue
        if exp_date < as_of_date:
            continue

        min_step = _to_dec(sec.get("MINSTEP")) or Decimal("1")
        step_price = _to_dec(sec.get("STEPPRICE")) or Decimal("1")
        if min_step <= ZERO:
            min_step = Decimal("1")
        if step_price <= ZERO:
            step_price = Decimal("1")

        md = md_by_sec.get(secid, {})
        bid_raw = _to_dec(md.get("BID"))
        ask_raw = _to_dec(md.get("OFFER"))
        last_raw = _to_dec(md.get("LAST"))
        bid = bid_raw if bid_raw is not None and bid_raw > ZERO else None
        ask = ask_raw if ask_raw is not None and ask_raw > ZERO else None
        last = last_raw if last_raw is not None and last_raw > ZERO else None

        settle_price = (
            _to_dec(sec.get("SETTLEPRICE_CLR"))
            or _to_dec(sec.get("PREVSETTLEPRICE"))
            or _to_dec(md.get("SETTLEPRICE"))
        )
        if settle_price is not None and settle_price <= ZERO:
            settle_price = None

        oi = _to_int(md.get("OPENPOSITION"))
        if oi == 0:
            oi = _to_int(sec.get("PREVOPENPOSITION"))
        volume = _to_int(md.get("VOLTODAY"))

        u_px = _to_dec(sec.get("UNDERLYINGSETTLEPRICE"))
        if u_px is not None and u_px <= ZERO:
            u_px = None
        c_strike = _to_dec(sec.get("CENTRALSTRIKE"))
        if c_strike is not None and c_strike <= ZERO:
            c_strike = None

        indexed[key].append(
            _ParsedContract(
                ticker=secid,
                asset_code=asset_code,
                underlying_asset=str(sec.get("UNDERLYINGASSET") or "").strip(),
                underlying_type=u_type,
                underlying_price=u_px,
                option_type=opt_type,
                strike=q4(strike),
                central_strike=q4(c_strike) if c_strike is not None else None,
                expiry_date=exp_date,
                price_step=min_step,
                step_price=step_price,
                im_seller=_to_dec(sec.get("IMNP")),
                im_buyer=_to_dec(sec.get("IMBUY")),
                bid=q4(bid) if bid is not None else None,
                ask=q4(ask) if ask is not None else None,
                last=q4(last) if last is not None else None,
                settle_price=q4(settle_price) if settle_price is not None else None,
                oi=oi,
                volume=volume,
            )
        )

    return dict(indexed)


def _mark_price_for_contract(c: _ParsedContract) -> Decimal | None:
    if c.bid is not None and c.ask is not None and c.ask >= c.bid:
        return q4((c.bid + c.ask) * _HALF)
    if c.last is not None and c.last > ZERO:
        return c.last
    if c.settle_price is not None and c.settle_price > ZERO:
        return c.settle_price
    if c.ask is not None and c.ask > ZERO:
        return c.ask
    if c.bid is not None and c.bid > ZERO:
        return c.bid
    return None


def _compute_surface_metrics(
    rows: list[dict[str, Any]],
    *,
    underlying_price: Decimal | None,
    central_strike: Decimal | None,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, list[dict[str, Any]]]:
    """Return ``(atm_iv_pct, skew_25d_pct, put_call_oi_ratio, smile_points)``."""
    total_call_oi = 0
    total_put_oi = 0
    smile: list[dict[str, Any]] = []

    best_put_25: tuple[Decimal, Decimal] | None = None  # (|delta + 0.25|, iv_pct)
    best_call_25: tuple[Decimal, Decimal] | None = None  # (|delta - 0.25|, iv_pct)

    for row in rows:
        strike = Decimal(row["strike"])
        call = row.get("call")
        put = row.get("put")
        c_iv = _to_dec(call.get("iv_pct")) if isinstance(call, dict) else None
        p_iv = _to_dec(put.get("iv_pct")) if isinstance(put, dict) else None
        if c_iv is not None and not (Decimal("0.10") <= c_iv <= Decimal("500.00")):
            c_iv = None
        if p_iv is not None and not (Decimal("0.10") <= p_iv <= Decimal("500.00")):
            p_iv = None
        if isinstance(call, dict):
            total_call_oi += int(call.get("oi") or 0)
            c_delta = _to_dec(call.get("delta"))
            if (
                c_iv is not None
                and c_delta is not None
                and Decimal("0.05") <= c_delta <= Decimal("0.48")
            ):
                dist = abs(c_delta - Decimal("0.25"))
                if best_call_25 is None or dist < best_call_25[0]:
                    best_call_25 = (dist, c_iv)
        if isinstance(put, dict):
            total_put_oi += int(put.get("oi") or 0)
            p_delta = _to_dec(put.get("delta"))
            if (
                p_iv is not None
                and p_delta is not None
                and Decimal("-0.48") <= p_delta <= Decimal("-0.05")
            ):
                dist = abs(p_delta + Decimal("0.25"))
                if best_put_25 is None or dist < best_put_25[0]:
                    best_put_25 = (dist, p_iv)

        # Prefer OTM leg for clean volatility smile curve.
        ref_iv: Decimal | None
        if underlying_price is not None:
            if strike < underlying_price:
                ref_iv = p_iv if p_iv is not None else c_iv
            elif strike > underlying_price:
                ref_iv = c_iv if c_iv is not None else p_iv
            elif c_iv is not None and p_iv is not None:
                ref_iv = q2((c_iv + p_iv) / _TWO)
            else:
                ref_iv = c_iv or p_iv
        elif c_iv is not None and p_iv is not None:
            ref_iv = q2((c_iv + p_iv) / _TWO)
        else:
            ref_iv = c_iv or p_iv

        if ref_iv is not None:
            smile.append(
                {
                    "strike": row["strike"],
                    "iv_pct": format(q2(ref_iv), "f"),
                    "call_iv_pct": format(q2(c_iv), "f") if c_iv is not None else None,
                    "put_iv_pct": format(q2(p_iv), "f") if p_iv is not None else None,
                }
            )

    atm_iv: Decimal | None = None
    ref_px = central_strike or underlying_price
    if ref_px is not None and smile:
        closest = min(smile, key=lambda pt: abs(Decimal(pt["strike"]) - ref_px))
        atm_iv = q2(Decimal(closest["iv_pct"]))

    skew_25d: Decimal | None = None
    if best_put_25 is not None and best_call_25 is not None:
        skew_25d = q2(best_put_25[1] - best_call_25[1])

    pc_oi_ratio: Decimal | None = None
    if total_call_oi > 0:
        pc_oi_ratio = q2(Decimal(total_put_oi) / Decimal(total_call_oi))

    return atm_iv, skew_25d, pc_oi_ratio, smile


class OptionsChainService:
    """Fetches, caches, prices, and enriches FORTS ROPD option chains (strict TLS)."""

    def __init__(
        self,
        *,
        ttl_sec: float = _DEFAULT_TTL_SEC,
        risk_free_rate: Decimal = _DEFAULT_RISK_FREE_RATE,
        raw_payload_fetcher: Callable[[], dict[str, Any]] | None = None,
        clock: Callable[[], datetime] | None = None,
        timeout_sec: float = 20.0,
        allow_live_fetch: bool = True,
    ) -> None:
        self._ttl_sec = max(5.0, float(ttl_sec))
        self._risk_free_rate = risk_free_rate
        self._raw_payload_fetcher = raw_payload_fetcher
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._allow_live_fetch = allow_live_fetch
        self._timeout_sec = max(5.0, float(timeout_sec))
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._client: httpx.Client | None = None
        self._client_proxy_kwargs: dict[str, Any] = {}
        self._cached_index: dict[tuple[str, str], list[_ParsedContract]] | None = None
        self._cached_at_mono: float = 0.0
        self._cached_updated_at: datetime | None = None
        self._last_error: str | None = None

    def close(self) -> None:
        """Close the reusable HTTP client cleanly during application shutdown."""
        with self._fetch_lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "OptionsChainService client close error: %s", redact_secrets(str(exc))
                    )
                finally:
                    self._client = None
                    self._client_proxy_kwargs = {}

    def get_cached_expiries(self) -> dict[str, list[date]]:
        """Return a non-blocking snapshot of already cached option expiries."""
        with self._lock:
            index = self._cached_index
            if index is None:
                return {}
            result: dict[str, set[date]] = {}
            for contracts in index.values():
                for contract in contracts:
                    result.setdefault(contract.underlying_asset, set()).add(contract.expiry_date)
            return {key: sorted(values) for key, values in result.items()}

    def _get_client_locked(self) -> httpx.Client:
        """Return a strict-TLS client, rebuilding it when the proxy config changed."""
        proxy_kwargs = outbound_proxy_kwargs(MOEX_ROPD_URL)
        client = self._client
        if client is None or client.is_closed or self._client_proxy_kwargs != proxy_kwargs:
            if client is not None and not client.is_closed:
                try:
                    client.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "OptionsChainService stale client close error: %s",
                        redact_secrets(str(exc)),
                    )
            ctx = create_ssl_context()
            client = httpx.Client(
                verify=ctx,
                timeout=self._timeout_sec,
                **proxy_kwargs,
            )
            self._client = client
            self._client_proxy_kwargs = dict(proxy_kwargs)
        return client

    def _fetch_live_payload(self) -> dict[str, Any]:
        params = {
            "iss.meta": "off",
            "iss.only": "securities,marketdata",
            "securities.columns": _ROPD_SEC_COLS,
            "marketdata.columns": _ROPD_MD_COLS,
        }
        client = self._get_client_locked()
        resp = client.get(MOEX_ROPD_URL, params=params)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("Некорректный JSON-ответ MOEX ISS ROPD.")
        return data

    def _ensure_index(self) -> tuple[dict[tuple[str, str], list[_ParsedContract]], str, str | None]:
        """Return ``(indexed_contracts, source_status, error_ru)`` with singleflight fallback."""
        if not self._allow_live_fetch:
            today = self._clock().date()
            expiry = (today + timedelta(days=30)).isoformat()
            columns = _ROPD_SEC_COLS.split(",")
            rows = []
            for strike, call, put in (
                (95000, 7500, 3000),
                (100000, 4000, 4000),
                (105000, 3000, 7500),
            ):
                for side, premium in (("C", call), ("P", put)):
                    rows.append(
                        [
                            f"PAPER-SI-{strike}-{side}",
                            "ROPD",
                            "Paper Si",
                            "Si",
                            side,
                            strike,
                            100000,
                            expiry,
                            1,
                            1,
                            premium,
                            premium,
                            100,
                            "Si",
                            "F",
                            100000,
                            None,
                            None,
                        ]
                    )
            return (
                _parse_ropd_payload(
                    {"securities": {"columns": columns, "data": rows}}, as_of_date=today
                ),
                "stale_cache",
                "Учебные данные Paper; не рыночные котировки.",
            )
        now_mono = time.monotonic()
        with self._lock:
            if self._cached_index is not None and (now_mono - self._cached_at_mono) < self._ttl_sec:
                return self._cached_index, "live", None

        with self._fetch_lock:
            # Double-check after acquiring singleflight lock so concurrent misses share 1 fetch.
            now_mono = time.monotonic()
            with self._lock:
                if (
                    self._cached_index is not None
                    and (now_mono - self._cached_at_mono) < self._ttl_sec
                ):
                    return self._cached_index, "live", None
            try:
                payload = (
                    self._raw_payload_fetcher()
                    if self._raw_payload_fetcher is not None
                    else self._fetch_live_payload()
                )
                now_dt = self._clock()
                parsed = _parse_ropd_payload(payload, as_of_date=now_dt.date())
                with self._lock:
                    self._cached_index = parsed
                    self._cached_at_mono = time.monotonic()
                    self._cached_updated_at = now_dt
                    self._last_error = None
                return parsed, "live", None
            except Exception as exc:  # noqa: BLE001
                err_msg = f"MOEX ISS ROPD временно недоступен: {type(exc).__name__}"
                logger.warning("%s (%s)", err_msg, redact_secrets(str(exc)))
                with self._lock:
                    self._last_error = err_msg
                    if self._cached_index is not None:
                        return self._cached_index, "stale_cache", err_msg
                return {}, "degraded", err_msg

    def list_underlyings(self) -> dict[str, Any]:
        """Return supported underlyings with active expirations and contract counts."""
        index, source_status, error_ru = self._ensure_index()
        items: list[dict[str, Any]] = []
        for u in SUPPORTED_UNDERLYINGS:
            contracts = index.get((u.asset_code, u.underlying_type), [])
            exps = sorted({c.expiry_date.isoformat() for c in contracts})
            u_px = next((c.underlying_price for c in contracts if c.underlying_price), None)
            items.append(
                {
                    "code": u.code,
                    "label_ru": u.label_ru,
                    "asset_code": u.asset_code,
                    "underlying_type": u.underlying_type,
                    "model": u.model,
                    "contracts_count": len(contracts),
                    "expirations": exps,
                    "underlying_price": _fmt_dec(q4(u_px) if u_px is not None else None),
                }
            )
        return {
            "source": "moex_iss_ropd",
            "source_status": source_status,
            "error_ru": error_ru,
            "updated_at": (
                self._cached_updated_at.isoformat() if self._cached_updated_at is not None else None
            ),
            "underlyings": items,
        }

    def get_chain(
        self,
        underlying: str = "Si",
        expiry: str | None = None,
    ) -> dict[str, Any]:
        """Return priced option chain (`Call | Strike | Put`), Greeks, and IV smile."""
        code_key = (underlying or "Si").strip().upper()
        u_def = UNDERLYINGS_BY_CODE.get(code_key)
        if u_def is None:
            raise KeyError(f"Неподдерживаемый базовый актив: {underlying}")

        index, source_status, error_ru = self._ensure_index()
        all_contracts = index.get((u_def.asset_code, u_def.underlying_type), [])
        exp_dates = sorted({c.expiry_date for c in all_contracts})
        exp_strs = [d.isoformat() for d in exp_dates]

        today = self._clock().date()
        if not exp_dates:
            return {
                "underlying": u_def.code,
                "label_ru": u_def.label_ru,
                "underlying_asset": None,
                "model": u_def.model,
                "board": "ROPD",
                "source": "moex_iss_ropd",
                "source_status": source_status if source_status != "live" else "empty",
                "error_ru": error_ru,
                "expiry_date": None,
                "expirations": [],
                "dte_days": 0,
                "underlying_price": None,
                "central_strike": None,
                "point_value": "1",
                "atm_iv_pct": None,
                "skew_25d_pct": None,
                "put_call_oi_ratio": None,
                "rows": [],
                "smile": [],
                "updated_at": (
                    self._cached_updated_at.isoformat()
                    if self._cached_updated_at is not None
                    else None
                ),
            }

        selected_exp: date
        if expiry:
            try:
                req_date = date.fromisoformat(expiry[:10])
                selected_exp = req_date if req_date in exp_dates else exp_dates[0]
            except ValueError:
                selected_exp = exp_dates[0]
        else:
            # Prefer nearest expiration with >= 3 days to expiry when available.
            future_exps = [d for d in exp_dates if (d - today).days >= 3]
            selected_exp = future_exps[0] if future_exps else exp_dates[0]

        exp_contracts = [c for c in all_contracts if c.expiry_date == selected_exp]
        # Guard against multi-series collisions on the same date: keep largest underlying_asset.
        asset_counts: dict[str, int] = defaultdict(int)
        for c in exp_contracts:
            asset_counts[c.underlying_asset] += 1
        primary_asset = max(asset_counts, key=lambda k: asset_counts[k]) if asset_counts else ""
        filtered = [c for c in exp_contracts if c.underlying_asset == primary_asset]

        u_px = next((c.underlying_price for c in filtered if c.underlying_price), None)
        c_strike = next((c.central_strike for c in filtered if c.central_strike), None)
        if c_strike is None and u_px is not None and filtered:
            c_strike = min((c.strike for c in filtered), key=lambda k: abs(k - u_px))

        sample = filtered[0] if filtered else None
        point_value = (
            q4(sample.step_price / sample.price_step) if sample is not None else Decimal("1")
        )
        dte_days = max(0, (selected_exp - today).days)
        t_years = days_to_years(max(1, dte_days)) if dte_days == 0 else days_to_years(dte_days)

        # Solve IV per contract, store by strike.
        by_strike: dict[Decimal, dict[str, Any]] = {}
        atm_fallback_iv = Decimal("0.30")
        if u_px is not None and c_strike is not None:
            near_ivs: list[Decimal] = []
            for c in filtered:
                if c.strike == c_strike:
                    mp = _mark_price_for_contract(c)
                    if mp is not None:
                        solved = solve_implied_volatility(
                            market_price=mp,
                            underlying_price=u_px,
                            strike=c.strike,
                            time_to_expiry_years=t_years,
                            option_type=c.option_type,
                            risk_free_rate=self._risk_free_rate,
                            model=u_def.model,
                        )
                        if solved is not None:
                            near_ivs.append(solved)
            if near_ivs:
                atm_fallback_iv = sum(near_ivs, ZERO) / Decimal(len(near_ivs))

        for c in filtered:
            slot = by_strike.setdefault(
                c.strike,
                {
                    "strike": format(c.strike, "f"),
                    "is_atm": c_strike is not None and c.strike == c_strike,
                    "call": None,
                    "put": None,
                },
            )
            mp = _mark_price_for_contract(c)
            solved_iv: Decimal | None = None
            if u_px is not None and mp is not None:
                solved_iv = solve_implied_volatility(
                    market_price=mp,
                    underlying_price=u_px,
                    strike=c.strike,
                    time_to_expiry_years=t_years,
                    option_type=c.option_type,
                    risk_free_rate=self._risk_free_rate,
                    model=u_def.model,
                )
            eff_vol = solved_iv if solved_iv is not None else atm_fallback_iv
            theo_res = (
                price_option(
                    underlying_price=u_px,
                    strike=c.strike,
                    time_to_expiry_years=t_years,
                    volatility=eff_vol,
                    option_type=c.option_type,
                    risk_free_rate=self._risk_free_rate,
                    model=u_def.model,
                )
                if u_px is not None
                else None
            )
            leg_payload = {
                "ticker": c.ticker,
                "option_type": c.option_type,
                "bid": _fmt_dec(c.bid),
                "ask": _fmt_dec(c.ask),
                "last": _fmt_dec(c.last),
                "mark_price": _fmt_dec(mp),
                "settle_price": _fmt_dec(c.settle_price),
                "oi": c.oi,
                "volume": c.volume,
                "iv_pct": format(q2(solved_iv * HUNDRED), "f") if solved_iv is not None else None,
                "delta": format(theo_res.greeks.delta, "f") if theo_res is not None else None,
                "gamma": format(theo_res.greeks.gamma, "f") if theo_res is not None else None,
                "vega": format(theo_res.greeks.vega, "f") if theo_res is not None else None,
                "theta": format(theo_res.greeks.theta, "f") if theo_res is not None else None,
                "rho": format(theo_res.greeks.rho, "f") if theo_res is not None else None,
                "theoretical_price": (
                    format(theo_res.theoretical_price, "f") if theo_res is not None else None
                ),
                "im_seller": _fmt_dec(q2(c.im_seller) if c.im_seller is not None else None),
                "im_buyer": _fmt_dec(q2(c.im_buyer) if c.im_buyer is not None else None),
            }
            if c.option_type == "CALL":
                slot["call"] = leg_payload
            else:
                slot["put"] = leg_payload

        rows = [by_strike[k] for k in sorted(by_strike)]
        atm_iv_pct, skew_25d_pct, pc_oi_ratio, smile = _compute_surface_metrics(
            rows,
            underlying_price=u_px,
            central_strike=c_strike,
        )

        return {
            "underlying": u_def.code,
            "label_ru": u_def.label_ru,
            "underlying_asset": primary_asset or None,
            "model": u_def.model,
            "board": "ROPD",
            "source": "moex_iss_ropd",
            "source_status": source_status,
            "error_ru": error_ru,
            "expiry_date": selected_exp.isoformat(),
            "expirations": exp_strs,
            "dte_days": dte_days,
            "underlying_price": _fmt_dec(q4(u_px) if u_px is not None else None),
            "central_strike": _fmt_dec(q4(c_strike) if c_strike is not None else None),
            "point_value": format(point_value, "f"),
            "atm_iv_pct": _fmt_dec(atm_iv_pct),
            "skew_25d_pct": _fmt_dec(skew_25d_pct),
            "put_call_oi_ratio": _fmt_dec(pc_oi_ratio),
            "rows": rows,
            "smile": smile,
            "updated_at": (
                self._cached_updated_at.isoformat() if self._cached_updated_at is not None else None
            ),
        }
