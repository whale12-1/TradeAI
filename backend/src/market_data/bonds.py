"""MOEX ISS bond loader, exact-Decimal Parquet cache, and offline fallback catalog."""

from __future__ import annotations

import logging
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from src.core.logging import redact_secrets
from src.core.proxy import outbound_proxy_kwargs
from src.core.tls import configure_windows_truststore, create_ssl_context
from src.domain.bonds import (
    DEFAULT_BOND_COMMISSION_PCT,
    KEY_RATE_PCT,
    BondBoard,
    BondPurchaseCalc,
    BondSnapshot,
    BondType,
    CreditTier,
    calculate_bond_purchase,
    compute_approx_ytm_pct,
    compute_dirty_price_rub,
    compute_macaulay_duration_years,
    compute_spread_to_key_rate_bps,
    compute_years_to_maturity,
    parse_decimal_safe,
)
from src.domain.models import ZERO, q2, q4

logger = logging.getLogger(__name__)

_BONDS_CACHE_FILENAME = "bonds_snapshot.parquet"

_BONDS_PARQUET_SCHEMA = pa.schema(
    [
        ("secid", pa.string()),
        ("isin", pa.string()),
        ("name", pa.string()),
        ("short_name", pa.string()),
        ("bond_type", pa.string()),
        ("credit_tier", pa.string()),
        ("board", pa.string()),
        ("price_pct", pa.string()),
        ("face_value_rub", pa.string()),
        ("accrued_interest_rub", pa.string()),
        ("dirty_price_rub", pa.string()),
        ("coupon_value_rub", pa.string()),
        ("coupon_rate_pct", pa.string()),
        ("coupon_period_days", pa.int64()),
        ("next_coupon_date", pa.string()),
        ("maturity_date", pa.string()),
        ("years_to_maturity", pa.string()),
        ("ytm_pct", pa.string()),
        ("duration_years", pa.string()),
        ("spread_to_key_rate_bps", pa.int64()),
        ("turnover_rub", pa.string()),
        ("updated_at", pa.string()),
    ]
)

_FALLBACK_SPECS: tuple[
    tuple[
        str,
        str,
        str,
        str,
        BondType,
        CreditTier,
        BondBoard,
        str,
        str,
        str,
        str,
        int,
        int,
        int,
        str,
        str,
    ],
    ...,
] = (
    # (secid, isin, name, short_name, bond_type, credit_tier, board,
    #  price_pct, face_value, nkd, coupon_rate_pct, period_days, next_cpn_days, mat_days,
    #  turnover_rub, ytm_override_or_empty)
    (
        "SU26238RMFS4",
        "RU000A1038V6",
        "ОФЗ 26238 (длинный, 2041)",
        "ОФЗ 26238",
        "OFZ",
        "AAA",
        "TQOB",
        "58.42",
        "1000",
        "18.63",
        "7.10",
        182,
        85,
        5480,
        "1845000000",
        "",
    ),
    (
        "SU26243RMFS4",
        "RU000A106E90",
        "ОФЗ 26243 (2038)",
        "ОФЗ 26243",
        "OFZ",
        "AAA",
        "TQOB",
        "72.85",
        "1000",
        "24.12",
        "9.80",
        182,
        92,
        4230,
        "1520000000",
        "",
    ),
    (
        "SU26244RMFS2",
        "RU000A1074G2",
        "ОФЗ 26244 (2034)",
        "ОФЗ 26244",
        "OFZ",
        "AAA",
        "TQOB",
        "84.10",
        "1000",
        "14.88",
        "11.25",
        182,
        134,
        2940,
        "2180000000",
        "",
    ),
    (
        "SU26246RMFS7",
        "RU000A108EE1",
        "ОФЗ 26246 (2036)",
        "ОФЗ 26246",
        "OFZ",
        "AAA",
        "TQOB",
        "86.95",
        "1000",
        "32.55",
        "12.00",
        182,
        83,
        3650,
        "1960000000",
        "",
    ),
    (
        "SU26247RMFS5",
        "RU000A108EF8",
        "ОФЗ 26247 (2039)",
        "ОФЗ 26247",
        "OFZ",
        "AAA",
        "TQOB",
        "87.30",
        "1000",
        "29.10",
        "12.25",
        182,
        95,
        4580,
        "1340000000",
        "",
    ),
    (
        "SU26248RMFS3",
        "RU000A108EH4",
        "ОФЗ 26248 (2040)",
        "ОФЗ 26248",
        "OFZ",
        "AAA",
        "TQOB",
        "87.55",
        "1000",
        "21.40",
        "12.25",
        182,
        118,
        4945,
        "1180000000",
        "",
    ),
    (
        "SU26240RMFS0",
        "RU000A103BR0",
        "ОФЗ 26240 (2036)",
        "ОФЗ 26240",
        "OFZ",
        "AAA",
        "TQOB",
        "61.20",
        "1000",
        "11.75",
        "7.00",
        182,
        120,
        3590,
        "980000000",
        "",
    ),
    (
        "SU26241RMFS8",
        "RU000A105BJ4",
        "ОФЗ 26241 (2032)",
        "ОФЗ 26241",
        "OFZ",
        "AAA",
        "TQOB",
        "78.60",
        "1000",
        "19.30",
        "9.50",
        182,
        107,
        2140,
        "875000000",
        "",
    ),
    (
        "SU26242RMFS6",
        "RU000A105RV3",
        "ОФЗ 26242 (2029)",
        "ОФЗ 26242",
        "OFZ",
        "AAA",
        "TQOB",
        "86.45",
        "1000",
        "22.80",
        "9.00",
        182,
        89,
        980,
        "740000000",
        "",
    ),
    (
        "SU26230RMFS1",
        "RU000A100EF5",
        "ОФЗ 26230 (2039)",
        "ОФЗ 26230",
        "OFZ",
        "AAA",
        "TQOB",
        "62.90",
        "1000",
        "15.20",
        "7.70",
        182,
        110,
        4520,
        "610000000",
        "",
    ),
    (
        "SU29014RMFS6",
        "RU000A101N52",
        "ОФЗ 29014 (флоатер RUONIA)",
        "ОФЗ 29014",
        "FLOATER",
        "AAA",
        "TQOB",
        "99.45",
        "1000",
        "16.80",
        "14.10",
        91,
        48,
        520,
        "920000000",
        "14.55",
    ),
    (
        "SU29024RMFS5",
        "RU000A1066J2",
        "ОФЗ 29024 (флоатер RUONIA)",
        "ОФЗ 29024",
        "FLOATER",
        "AAA",
        "TQOB",
        "98.80",
        "1000",
        "14.25",
        "14.20",
        91,
        54,
        2940,
        "810000000",
        "14.85",
    ),
    (
        "SU29025RMFS2",
        "RU000A1074H0",
        "ОФЗ 29025 (флоатер RUONIA)",
        "ОФЗ 29025",
        "FLOATER",
        "AAA",
        "TQOB",
        "98.15",
        "1000",
        "11.90",
        "14.25",
        91,
        61,
        4180,
        "690000000",
        "15.05",
    ),
    (
        "RU000A107D58",
        "RU000A107D58",
        "Сбербанк 001P-SBER46",
        "СберБ 1P46",
        "CORP",
        "AAA",
        "TQCB",
        "96.80",
        "1000",
        "11.40",
        "13.85",
        182,
        121,
        740,
        "325000000",
        "",
    ),
    (
        "RU000A1065H8",
        "RU000A1065H8",
        "Газпром Капитал БО-001Р-08",
        "ГазпКап1P8",
        "CORP",
        "AAA",
        "TQCB",
        "93.40",
        "1000",
        "18.10",
        "12.90",
        182,
        80,
        1120,
        "290000000",
        "",
    ),
    (
        "RU000A107V61",
        "RU000A107V61",
        "РЖД БО-001Р-28R",
        "РЖД 1Р-28R",
        "CORP",
        "AAA",
        "TQCB",
        "95.25",
        "1000",
        "9.65",
        "13.95",
        91,
        65,
        1460,
        "275000000",
        "",
    ),
    (
        "RU000A106A86",
        "RU000A106A86",
        "Роснефть 002Р-14",
        "Роснефть14",
        "CORP",
        "AAA",
        "TQCB",
        "94.60",
        "1000",
        "13.50",
        "13.40",
        182,
        108,
        1320,
        "240000000",
        "",
    ),
    (
        "RU000A1082K4",
        "RU000A1082K4",
        "ЛУКОЙЛ БО-001Р-03",
        "ЛУКОЙЛ1Р03",
        "CORP",
        "AAA",
        "TQCB",
        "97.90",
        "1000",
        "8.20",
        "14.60",
        91,
        70,
        1020,
        "210000000",
        "",
    ),
    (
        "RU000A107RZ0",
        "RU000A107RZ0",
        "Норникель БО-001Р-07 (флоатер)",
        "ГМК 1Р-07",
        "FLOATER",
        "AAA",
        "TQCB",
        "99.20",
        "1000",
        "12.30",
        "15.30",
        91,
        61,
        1280,
        "195000000",
        "16.10",
    ),
    (
        "RU000A108P46",
        "RU000A108P46",
        "НОВАТЭК 001Р-02 (флоатер)",
        "НОВАТЭК1Р2",
        "FLOATER",
        "AAA",
        "TQCB",
        "99.05",
        "1000",
        "10.15",
        "15.10",
        30,
        18,
        1420,
        "185000000",
        "16.25",
    ),
    (
        "RU000A107U88",
        "RU000A107U88",
        "МТС БО-002Р-05",
        "МТС 2P-05",
        "CORP",
        "AA",
        "TQCB",
        "95.70",
        "1000",
        "7.40",
        "14.80",
        30,
        15,
        890,
        "165000000",
        "",
    ),
    (
        "RU000A107S59",
        "RU000A107S59",
        "ИКС 5 Финанс 003Р-04",
        "ИКС5 3Р-04",
        "CORP",
        "AA",
        "TQCB",
        "96.35",
        "1000",
        "6.80",
        "15.20",
        30,
        16,
        960,
        "155000000",
        "",
    ),
    (
        "RU000A107HG1",
        "RU000A107HG1",
        "АФК Система 001Р-29",
        "Система29",
        "CORP",
        "A",
        "TQCB",
        "92.40",
        "1000",
        "14.90",
        "16.50",
        91,
        58,
        1040,
        "128000000",
        "",
    ),
    (
        "RU000A107G55",
        "RU000A107G55",
        "Брусника 002Р-02",
        "Брусн2Р02",
        "CORP",
        "A",
        "TQCB",
        "91.15",
        "1000",
        "12.60",
        "18.25",
        30,
        14,
        780,
        "94000000",
        "",
    ),
    (
        "RU000A107P03",
        "RU000A107P03",
        "АйДи Коллект БО-01-01 (ВДО)",
        "АйДиКолл1",
        "CORP",
        "VDO",
        "TQCB",
        "94.80",
        "1000",
        "8.95",
        "22.50",
        30,
        12,
        640,
        "62000000",
        "",
    ),
)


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


def _parse_iso_date(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text == "0000-00-00":
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _classify_bond(
    secid: str,
    name: str,
    short_name: str,
    board: BondBoard,
    ytm_pct: Decimal,
    coupon_rate_pct: Decimal,
) -> tuple[BondType, CreditTier]:
    upper_sec = secid.upper()
    upper_name = f"{name} {short_name}".upper()
    is_floater = (
        upper_sec.startswith(("SU290", "SU240"))
        or "ФЛОАТ" in upper_name
        or "RUONIA" in upper_name
        or "КС+" in upper_name
        or "FLOAT" in upper_name
    )
    if is_floater:
        bond_type: BondType = "FLOATER"
    elif board == "TQOB" or upper_sec.startswith("SU"):
        bond_type = "OFZ"
    else:
        bond_type = "CORP"

    if board == "TQOB" or upper_sec.startswith("SU"):
        tier: CreditTier = "AAA"
    elif any(
        k in upper_name
        for k in ("СБЕР", "ГАЗПРОМ", "РЖД", "РОСНЕФТ", "ЛУКОЙЛ", "НОВАТЭК", "НОРНИКЕЛ", "ВТБ")
    ):
        tier = "AAA"
    elif ytm_pct >= Decimal("20.00") or coupon_rate_pct >= Decimal("20.00"):
        tier = "VDO"
    elif ytm_pct >= Decimal("17.50") or coupon_rate_pct >= Decimal("16.50"):
        tier = "A"
    elif ytm_pct >= Decimal("15.50"):
        tier = "AA"
    else:
        tier = "AA"
    return bond_type, tier


def build_fallback_bonds_catalog(now_utc: datetime | None = None) -> list[BondSnapshot]:
    """Return a realistic offline catalog of 25 key Russian OFZ, corporate, and floater bonds."""
    ts = now_utc or datetime.now(tz=UTC)
    today = ts.date()
    snapshots: list[BondSnapshot] = []

    for (
        secid,
        isin,
        name,
        short_name,
        bond_type,
        credit_tier,
        board,
        price_str,
        face_str,
        nkd_str,
        coupon_rate_str,
        period_days,
        next_cpn_days,
        mat_days,
        turnover_str,
        ytm_override,
    ) in _FALLBACK_SPECS:
        price_pct = Decimal(price_str)
        face_value = Decimal(face_str)
        nkd = Decimal(nkd_str)
        coupon_rate = Decimal(coupon_rate_str)
        coupon_value = q2(
            face_value * coupon_rate / Decimal("100") * Decimal(period_days) / Decimal("365")
        )
        next_coupon_date = today + timedelta(days=next_cpn_days)
        maturity_date = today + timedelta(days=mat_days)
        years_to_maturity = compute_years_to_maturity(maturity_date, as_of=today)
        dirty_price = compute_dirty_price_rub(price_pct, face_value, nkd)

        if ytm_override:
            ytm_pct = q2(Decimal(ytm_override))
        else:
            ytm_pct = compute_approx_ytm_pct(
                price_pct=price_pct,
                face_value_rub=face_value,
                coupon_rate_pct=coupon_rate,
                years_to_maturity=years_to_maturity,
                accrued_interest_rub=nkd,
                coupon_period_days=period_days,
                coupon_value_rub=coupon_value,
            )

        if bond_type == "FLOATER":
            # Floaters reset duration to the next coupon fixing window.
            duration_years = q2(Decimal(period_days) / Decimal("365"))
        else:
            duration_years = compute_macaulay_duration_years(
                price_pct=price_pct,
                face_value_rub=face_value,
                coupon_value_rub=coupon_value,
                coupon_period_days=period_days,
                ytm_pct=ytm_pct,
                years_to_maturity=years_to_maturity,
                accrued_interest_rub=nkd,
                coupon_rate_pct=coupon_rate,
            )

        snapshots.append(
            BondSnapshot(
                secid=secid,
                isin=isin,
                name=name,
                short_name=short_name,
                bond_type=bond_type,
                credit_tier=credit_tier,
                board=board,
                price_pct=q2(price_pct),
                face_value_rub=q2(face_value),
                accrued_interest_rub=q2(nkd),
                dirty_price_rub=dirty_price,
                coupon_value_rub=coupon_value,
                coupon_rate_pct=q2(coupon_rate),
                coupon_period_days=period_days,
                next_coupon_date=next_coupon_date,
                maturity_date=maturity_date,
                years_to_maturity=q2(years_to_maturity),
                ytm_pct=ytm_pct,
                duration_years=duration_years,
                spread_to_key_rate_bps=compute_spread_to_key_rate_bps(ytm_pct, KEY_RATE_PCT),
                turnover_rub=q2(Decimal(turnover_str)),
                updated_at=ts,
            )
        )

    return snapshots


def parse_moex_bonds_payload(
    payload: dict[str, Any],
    board: BondBoard,
    *,
    now_utc: datetime | None = None,
    limit: int = 40,
) -> list[BondSnapshot]:
    """Parse MOEX ISS ``securities`` + ``marketdata`` bond response into ``BondSnapshot`` list."""
    ts = now_utc or datetime.now(tz=UTC)
    today = ts.date()
    sec_rows = _parse_block_rows(payload, "securities")
    md_rows = _parse_block_rows(payload, "marketdata")
    md_by_secid: dict[str, dict[str, Any]] = {}
    for row in md_rows:
        sid = str(row.get("SECID") or "").upper().strip()
        if sid:
            md_by_secid[sid] = row

    candidates: list[BondSnapshot] = []
    for sec in sec_rows:
        secid = str(sec.get("SECID") or "").upper().strip()
        if not secid:
            continue
        md = md_by_secid.get(secid, {})
        price_pct = (
            parse_decimal_safe(md.get("LAST"))
            or parse_decimal_safe(md.get("LCURRENTPRICE"))
            or parse_decimal_safe(sec.get("PREVPRICE"))
            or parse_decimal_safe(sec.get("PREVLEGALCLOSEPRICE"))
        )
        face_value = parse_decimal_safe(sec.get("FACEVALUE"), Decimal("1000"))
        if price_pct <= ZERO or face_value <= ZERO:
            continue

        turnover = parse_decimal_safe(md.get("VALTODAY")) or parse_decimal_safe(
            md.get("VALTODAY_RUR")
        )
        nkd = parse_decimal_safe(sec.get("ACCRUEDINT"))
        coupon_value = parse_decimal_safe(sec.get("COUPONVALUE"))
        coupon_rate = parse_decimal_safe(sec.get("COUPONPERCENT"))
        raw_period = sec.get("COUPONPERIOD")
        coupon_period_days = (
            int(raw_period)
            if isinstance(raw_period, int | float)
            and not isinstance(raw_period, bool)
            and raw_period > 0
            else 182
        )
        if coupon_value <= ZERO and coupon_rate > ZERO:
            coupon_value = q2(
                face_value
                * coupon_rate
                / Decimal("100")
                * Decimal(coupon_period_days)
                / Decimal("365")
            )
        if (
            coupon_rate <= ZERO
            and coupon_value > ZERO
            and face_value > ZERO
            and coupon_period_days > 0
        ):
            coupon_rate = q2(
                coupon_value
                * Decimal("365")
                / Decimal(coupon_period_days)
                / face_value
                * Decimal("100")
            )

        next_coupon_date = _parse_iso_date(sec.get("NEXTCOUPON"))
        maturity_date = _parse_iso_date(sec.get("MATDATE"))
        years_to_maturity = compute_years_to_maturity(maturity_date, as_of=today)
        dirty_price = compute_dirty_price_rub(price_pct, face_value, nkd)

        raw_ytm = (
            parse_decimal_safe(md.get("YIELD"))
            or parse_decimal_safe(sec.get("YIELDATPREVWAPRICE"))
            or parse_decimal_safe(md.get("YIELDATWAP"))
        )
        if raw_ytm > ZERO:
            ytm_pct = q2(raw_ytm)
        else:
            ytm_pct = compute_approx_ytm_pct(
                price_pct=price_pct,
                face_value_rub=face_value,
                coupon_rate_pct=coupon_rate,
                years_to_maturity=years_to_maturity,
                accrued_interest_rub=nkd,
                coupon_period_days=coupon_period_days,
                coupon_value_rub=coupon_value,
            )

        raw_dur_days = parse_decimal_safe(md.get("DURATION"))
        if raw_dur_days > ZERO:
            duration_years = q2(raw_dur_days / Decimal("365"))
        else:
            duration_years = compute_macaulay_duration_years(
                price_pct=price_pct,
                face_value_rub=face_value,
                coupon_value_rub=coupon_value,
                coupon_period_days=coupon_period_days,
                ytm_pct=ytm_pct,
                years_to_maturity=years_to_maturity,
                accrued_interest_rub=nkd,
                coupon_rate_pct=coupon_rate,
            )

        isin = str(sec.get("ISIN") or secid).strip()
        short_name = str(sec.get("SHORTNAME") or secid).strip()
        name = str(sec.get("SECNAME") or sec.get("NAME") or short_name).strip()
        bond_type, credit_tier = _classify_bond(
            secid,
            name,
            short_name,
            board,
            ytm_pct,
            coupon_rate,
        )
        if bond_type == "FLOATER" and raw_dur_days <= ZERO:
            duration_years = q2(Decimal(coupon_period_days) / Decimal("365"))

        candidates.append(
            BondSnapshot(
                secid=secid,
                isin=isin,
                name=name,
                short_name=short_name,
                bond_type=bond_type,
                credit_tier=credit_tier,
                board=board,
                price_pct=q2(price_pct),
                face_value_rub=q2(face_value),
                accrued_interest_rub=q2(nkd),
                dirty_price_rub=dirty_price,
                coupon_value_rub=q2(coupon_value),
                coupon_rate_pct=q2(coupon_rate),
                coupon_period_days=coupon_period_days,
                next_coupon_date=next_coupon_date,
                maturity_date=maturity_date,
                years_to_maturity=q4(years_to_maturity),
                ytm_pct=ytm_pct,
                duration_years=duration_years,
                spread_to_key_rate_bps=compute_spread_to_key_rate_bps(ytm_pct, KEY_RATE_PCT),
                turnover_rub=q2(turnover),
                updated_at=ts,
            )
        )

    candidates.sort(key=lambda b: b.turnover_rub, reverse=True)
    return candidates[:limit]


def save_bonds_parquet(bonds: list[BondSnapshot], path: Path) -> None:
    """Persist ``BondSnapshot`` list to Parquet storing all Decimals as exact strings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    columns: dict[str, list[Any]] = {field.name: [] for field in _BONDS_PARQUET_SCHEMA}
    for bond in bonds:
        columns["secid"].append(bond.secid)
        columns["isin"].append(bond.isin)
        columns["name"].append(bond.name)
        columns["short_name"].append(bond.short_name)
        columns["bond_type"].append(bond.bond_type)
        columns["credit_tier"].append(bond.credit_tier)
        columns["board"].append(bond.board)
        columns["price_pct"].append(format(bond.price_pct, "f"))
        columns["face_value_rub"].append(format(bond.face_value_rub, "f"))
        columns["accrued_interest_rub"].append(format(bond.accrued_interest_rub, "f"))
        columns["dirty_price_rub"].append(format(bond.dirty_price_rub, "f"))
        columns["coupon_value_rub"].append(format(bond.coupon_value_rub, "f"))
        columns["coupon_rate_pct"].append(format(bond.coupon_rate_pct, "f"))
        columns["coupon_period_days"].append(int(bond.coupon_period_days))
        columns["next_coupon_date"].append(
            bond.next_coupon_date.isoformat() if bond.next_coupon_date is not None else None
        )
        columns["maturity_date"].append(
            bond.maturity_date.isoformat() if bond.maturity_date is not None else None
        )
        columns["years_to_maturity"].append(format(bond.years_to_maturity, "f"))
        columns["ytm_pct"].append(format(bond.ytm_pct, "f"))
        columns["duration_years"].append(format(bond.duration_years, "f"))
        columns["spread_to_key_rate_bps"].append(int(bond.spread_to_key_rate_bps))
        columns["turnover_rub"].append(format(bond.turnover_rub, "f"))
        columns["updated_at"].append(bond.updated_at.isoformat())

    table = pa.table(columns, schema=_BONDS_PARQUET_SCHEMA)
    tmp_path = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        pq.write_table(table, tmp_path)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def load_bonds_parquet(path: Path) -> list[BondSnapshot]:
    """Read ``BondSnapshot`` list back from Parquet with exact Decimal fidelity."""
    if not path.exists():
        return []
    table = pq.read_table(path)
    bonds: list[BondSnapshot] = []
    for row in table.to_pylist():
        raw_updated = str(row.get("updated_at") or "")
        try:
            updated_at = datetime.fromisoformat(raw_updated)
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=UTC)
        except ValueError:
            updated_at = datetime.now(tz=UTC)

        bonds.append(
            BondSnapshot(
                secid=str(row["secid"]),
                isin=str(row["isin"]),
                name=str(row["name"]),
                short_name=str(row["short_name"]),
                bond_type=cast(BondType, str(row["bond_type"])),
                credit_tier=cast(CreditTier, str(row["credit_tier"])),
                board=cast(BondBoard, str(row["board"])),
                price_pct=Decimal(str(row["price_pct"])),
                face_value_rub=Decimal(str(row["face_value_rub"])),
                accrued_interest_rub=Decimal(str(row["accrued_interest_rub"])),
                dirty_price_rub=Decimal(str(row["dirty_price_rub"])),
                coupon_value_rub=Decimal(str(row["coupon_value_rub"])),
                coupon_rate_pct=Decimal(str(row["coupon_rate_pct"])),
                coupon_period_days=int(row["coupon_period_days"]),
                next_coupon_date=_parse_iso_date(row.get("next_coupon_date")),
                maturity_date=_parse_iso_date(row.get("maturity_date")),
                years_to_maturity=Decimal(str(row["years_to_maturity"])),
                ytm_pct=Decimal(str(row["ytm_pct"])),
                duration_years=Decimal(str(row["duration_years"])),
                spread_to_key_rate_bps=int(row["spread_to_key_rate_bps"]),
                turnover_rub=Decimal(str(row["turnover_rub"])),
                updated_at=updated_at,
            )
        )
    return bonds


_SORT_FIELD_MAP = {
    "secid": lambda b: b.secid,
    "name": lambda b: b.name.lower(),
    "bond_type": lambda b: b.bond_type,
    "credit_tier": lambda b: b.credit_tier,
    "price_pct": lambda b: b.price_pct,
    "ytm_pct": lambda b: b.ytm_pct,
    "coupon_rate_pct": lambda b: b.coupon_rate_pct,
    "duration_years": lambda b: b.duration_years,
    "years_to_maturity": lambda b: b.years_to_maturity,
    "spread_to_key_rate_bps": lambda b: b.spread_to_key_rate_bps,
    "turnover_rub": lambda b: b.turnover_rub,
}


class BondsService:
    """Service managing MOEX OFZ/corporate bond snapshots, caching, and purchase math."""

    def __init__(
        self,
        market_dir: Path,
        moex_base_url: str = "https://iss.moex.com/iss",
        timeout: float = 8.0,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.market_dir = Path(market_dir)
        self.moex_base_url = moex_base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._cache_path = self.market_dir / _BONDS_CACHE_FILENAME
        self._bonds: list[BondSnapshot] = []
        self._loaded = False

    @property
    def cache_path(self) -> Path:
        return self._cache_path

    def _ensure_loaded(self) -> list[BondSnapshot]:
        if not self._loaded:
            cached = load_bonds_parquet(self._cache_path)
            self._bonds = cached if cached else build_fallback_bonds_catalog()
            self._loaded = True
        return self._bonds

    async def _fetch_board_json(
        self, client: httpx.AsyncClient, board: BondBoard
    ) -> dict[str, Any]:
        path = f"engines/stock/markets/bonds/boards/{board}/securities.json"
        params = {"iss.meta": "off", "iss.only": "securities,marketdata"}
        primary_url = f"{self.moex_base_url}/{path}"
        try:
            response = await client.get(primary_url, params=params)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError(
                    f"Expected dict JSON from MOEX ISS, got {type(payload).__name__}"
                ) from None
            return payload
        except httpx.ConnectError:
            if not primary_url.startswith("https://"):
                raise
            http_url = "http://" + primary_url.removeprefix("https://")
            logger.debug("MOEX HTTPS connect failed for %s; retrying over HTTP.", board)
            response = await client.get(http_url, params=params)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError(
                    f"Expected dict JSON from MOEX ISS, got {type(payload).__name__}"
                ) from None
            return payload

    async def refresh_bonds(self) -> list[BondSnapshot]:
        """Fetch fresh OFZ (`TQOB`) and corporate (`TQCB`) snapshots from MOEX ISS.

        Falls back cleanly to the built-in 25-bond catalog when MOEX is unreachable.
        Always updates the Parquet cache atomically.
        """
        configure_windows_truststore()
        now_utc = datetime.now(tz=UTC)
        collected: list[BondSnapshot] = []
        client_kwargs: dict[str, Any] = {
            "timeout": self.timeout,
            "headers": {"User-Agent": "TradeCursor/0.1 (MOEX bonds client)"},
            "verify": create_ssl_context(),
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        else:
            client_kwargs.update(outbound_proxy_kwargs(self.moex_base_url))

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                for board, limit in (("TQOB", 60), ("TQCB", 140)):
                    board_lit = cast(BondBoard, board)
                    try:
                        payload = await self._fetch_board_json(client, board_lit)
                        parsed = parse_moex_bonds_payload(
                            payload,
                            board_lit,
                            now_utc=now_utc,
                            limit=limit,
                        )
                        collected.extend(parsed)
                    except (httpx.HTTPError, ValueError) as exc:
                        logger.warning(
                            "MOEX bond board %s fetch failed: %s",
                            board,
                            redact_secrets(str(exc)),
                        )
        except Exception as exc:  # noqa: BLE001
            logger.warning("MOEX bonds client error: %s", redact_secrets(str(exc)))

        if not collected:
            collected = build_fallback_bonds_catalog(now_utc=now_utc)

        self._bonds = collected
        self._loaded = True
        try:
            save_bonds_parquet(collected, self._cache_path)
        except OSError as exc:
            logger.warning("Failed to persist bonds Parquet cache: %s", redact_secrets(str(exc)))
        return list(self._bonds)

    def get_bond(self, secid: str) -> BondSnapshot | None:
        """Look up a bond snapshot by SECID or ISIN (case-insensitive)."""
        needle = secid.strip().upper()
        if not needle:
            return None
        for bond in self._ensure_loaded():
            if bond.secid.upper() == needle or bond.isin.upper() == needle:
                return bond
        return None

    def list_bonds(
        self,
        *,
        bond_type: str | None = None,
        min_ytm: Decimal | None = None,
        max_years: Decimal | None = None,
        search: str | None = None,
        sort_by: str = "ytm_pct",
        sort_dir: str = "desc",
    ) -> list[BondSnapshot]:
        """Filter and sort cached bond snapshots strictly on the server."""
        items = list(self._ensure_loaded())

        if bond_type and bond_type.strip().lower() != "all":
            target_type = bond_type.strip().upper()
            items = [b for b in items if b.bond_type.upper() == target_type]

        if min_ytm is not None:
            items = [b for b in items if b.ytm_pct >= min_ytm]

        if max_years is not None:
            items = [b for b in items if b.years_to_maturity <= max_years]

        if search and search.strip():
            needle = search.strip().lower()
            items = [
                b
                for b in items
                if needle in b.secid.lower()
                or needle in b.isin.lower()
                or needle in b.name.lower()
                or needle in b.short_name.lower()
            ]

        key_fn = _SORT_FIELD_MAP.get(sort_by, _SORT_FIELD_MAP["ytm_pct"])
        reverse = sort_dir.strip().lower() != "asc"
        items.sort(key=cast(Any, key_fn), reverse=reverse)
        return items

    def calculate_purchase(
        self,
        secid: str,
        lots: int,
        commission_pct: Decimal = DEFAULT_BOND_COMMISSION_PCT,
    ) -> BondPurchaseCalc:
        """Compute exact Decimal purchase breakdown for ``secid``."""
        bond = self.get_bond(secid)
        if bond is None:
            raise KeyError(f"Облигация '{secid}' не найдена.")
        return calculate_bond_purchase(bond, lots, commission_pct=commission_pct)
