"""Stage 26 Phase 1: Pure-Decimal Multi-Horizon MOEX Market Regime Diagnostics.

Analyzes 4 nested calendar-day horizons (30d / 90d / 180d / 365d) ending on the
latest available bar for every series across:
1. TQBR_EQUITIES (1d, 1h, 15m where available)
2. FORTS_PERP (1d, 1h, 15m where available)
3. COMMODITIES_CONT (1d, dated 0 bps/day funding + roll events)
4. GLOBAL_MACRO_CONT: GLOBAL_EQUITY, FX_G10, RU_MACRO (1d)
5. BONDS_DEFENSIVE: OFZ-PD, LQDT/TMON money market, RGBIF, plus IMOEX benchmark (1d)

Outputs machine-readable JSON to ``data/research/market_regime_2026.json`` (gitignored)
and concise tables to stdout. Strictly pure ``Decimal`` financial math (zero floats).
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

from src.bots.layers import compute_edge_to_cost_ratio
from src.bots.strategies import build_bar_contexts
from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import HUNDRED, ZERO, Candle, Timeframe, q2, q4
from src.domain.universe import (
    COMMODITY_CONTINUOUS_TICKERS,
    EXTENDED_FORTS_PERPETUAL_TICKERS,
    FX_G10_CONTINUOUS_TICKERS,
    GLOBAL_EQUITY_CONTINUOUS_TICKERS,
    LIQUID_EQUITIES_STAGE17C_TICKERS,
    LIQUID_OFZ_TICKERS,
    MONEY_MARKET_TICKERS,
    RU_MACRO_CONTINUOUS_TICKERS,
)
from src.market_data.continuous_futures import (
    ContinuousSeriesBundle,
    load_all_continuous_bundles,
)
from src.services.bonds_analytics import BondsAnalyticsService

_MATH_PREC = 34
_ZERO = ZERO
_ONE = Decimal("1")
_SQRT_252 = Decimal("252").sqrt()
_DAYS_365 = Decimal("365")
_HORIZONS_DAYS: tuple[int, ...] = (30, 90, 180, 365)

_TQBR_RT_COMM_BPS = Decimal("8.00")
_TQBR_RT_SLIP_BPS = Decimal("8.00")
_FORTS_RT_COMM_BPS = Decimal("2.00")
_FORTS_RT_SLIP_BPS = Decimal("4.00")
_FORTS_LONG_DAILY_FUND_BPS = Decimal("5.00")
_FORTS_HOLDING_DAYS = 8
_E2C_TRADABLE = Decimal("4.0")
_E2C_MARGINAL = Decimal("3.0")


def _dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _median(vals: Sequence[Decimal]) -> Decimal | None:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / Decimal("2")


def _sample_std(vals: Sequence[Decimal]) -> Decimal | None:
    n = len(vals)
    if n < 2:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        mean = sum(vals, _ZERO) / Decimal(n)
        var = sum(((x - mean) * (x - mean) for x in vals), _ZERO) / Decimal(n - 1)
        if var <= _ZERO:
            return _ZERO
        return var.sqrt()


def _annualized_vol_pct(rets: Sequence[Decimal], ann_factor: Decimal = _SQRT_252) -> Decimal | None:
    std = _sample_std(rets)
    if std is None:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        return q2(std * ann_factor * HUNDRED)


def _daily_returns_list(candles: Sequence[Candle]) -> list[Decimal]:
    out: list[Decimal] = []
    for i in range(1, len(candles)):
        prev_c = candles[i - 1].close
        cur_c = candles[i].close
        if prev_c > _ZERO:
            with localcontext() as ctx:
                ctx.prec = _MATH_PREC
                out.append((cur_c - prev_c) / prev_c)
    return out


def _daily_returns_map(candles: Sequence[Candle]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for i in range(1, len(candles)):
        prev_c = candles[i - 1].close
        cur_c = candles[i].close
        if prev_c > _ZERO:
            with localcontext() as ctx:
                ctx.prec = _MATH_PREC
                out[candles[i].ts.date().isoformat()] = (cur_c - prev_c) / prev_c
    return out


def _efficiency_ratio(closes: Sequence[Decimal]) -> Decimal | None:
    if len(closes) < 2:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        net_move = abs(closes[-1] - closes[0])
        path_len = sum((abs(closes[i] - closes[i - 1]) for i in range(1, len(closes))), _ZERO)
        if path_len <= _ZERO:
            return _ZERO
        return q4(net_move / path_len)


def _wilder_adx_series(candles: Sequence[Candle], period: int = 14) -> list[Decimal | None]:
    """Pure-Decimal causal Wilder ADX(period) series."""
    n = len(candles)
    adx_out: list[Decimal | None] = [None] * n
    if n < period * 2 + 1:
        return adx_out

    p_dec = Decimal(period)
    p_minus_1 = Decimal(period - 1)
    tr_list: list[Decimal] = [_ZERO]
    pdm_list: list[Decimal] = [_ZERO]
    ndm_list: list[Decimal] = [_ZERO]

    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        for i in range(1, n):
            cur = candles[i]
            prev = candles[i - 1]
            tr = max(
                cur.high - cur.low,
                abs(cur.high - prev.close),
                abs(cur.low - prev.close),
            )
            up_move = cur.high - prev.high
            down_move = prev.low - cur.low
            pdm = up_move if (up_move > down_move and up_move > _ZERO) else _ZERO
            ndm = down_move if (down_move > up_move and down_move > _ZERO) else _ZERO
            tr_list.append(max(_ZERO, tr))
            pdm_list.append(pdm)
            ndm_list.append(ndm)

        smooth_tr = sum(tr_list[1 : period + 1], _ZERO)
        smooth_pdm = sum(pdm_list[1 : period + 1], _ZERO)
        smooth_ndm = sum(ndm_list[1 : period + 1], _ZERO)

        dx_vals: list[tuple[int, Decimal]] = []
        if smooth_tr > _ZERO:
            pdi = HUNDRED * smooth_pdm / smooth_tr
            ndi = HUNDRED * smooth_ndm / smooth_tr
            denom = pdi + ndi
            dx = HUNDRED * abs(pdi - ndi) / denom if denom > _ZERO else _ZERO
            dx_vals.append((period, dx))

        for i in range(period + 1, n):
            smooth_tr = smooth_tr - (smooth_tr / p_dec) + tr_list[i]
            smooth_pdm = smooth_pdm - (smooth_pdm / p_dec) + pdm_list[i]
            smooth_ndm = smooth_ndm - (smooth_ndm / p_dec) + ndm_list[i]
            if smooth_tr > _ZERO:
                pdi = HUNDRED * smooth_pdm / smooth_tr
                ndi = HUNDRED * smooth_ndm / smooth_tr
                denom = pdi + ndi
                dx = HUNDRED * abs(pdi - ndi) / denom if denom > _ZERO else _ZERO
            else:
                dx = _ZERO
            dx_vals.append((i, dx))

        if len(dx_vals) >= period:
            seed = sum((v for _, v in dx_vals[:period]), _ZERO) / p_dec
            adx_out[dx_vals[period - 1][0]] = q2(seed)
            prev_adx = seed
            for idx, dx in dx_vals[period:]:
                prev_adx = (prev_adx * p_minus_1 + dx) / p_dec
                adx_out[idx] = q2(prev_adx)

    return adx_out


def _slice_horizon(candles: Sequence[Candle], days: int) -> list[Candle]:
    if not candles:
        return []
    end_ts = candles[-1].ts
    cutoff = end_ts - timedelta(days=days)
    return [c for c in candles if c.ts >= cutoff]


def _classify_e2c(e2c: Decimal | None) -> str:
    if e2c is None:
        return "NO_DATA"
    if e2c >= _E2C_TRADABLE:
        return "TRADABLE"
    if e2c >= _E2C_MARGINAL:
        return "MARGINAL"
    return "COST_DOMINATED"


def _compute_series_diagnostics(
    ticker: str,
    bucket: str,
    timeframe: Timeframe,
    candles: Sequence[Candle],
    *,
    rt_comm_bps: Decimal,
    rt_slip_bps: Decimal,
    long_daily_fund_bps: Decimal,
    roll_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ordered = sorted(candles, key=lambda c: c.ts)
    if len(ordered) < 10:
        return {
            "ticker": ticker,
            "bucket": bucket,
            "timeframe": timeframe.value,
            "bars": len(ordered),
        }

    ctxs = build_bar_contexts(ordered)
    adx_series = _wilder_adx_series(ordered, period=14)
    ts_list = [c.ts for c in ordered]
    end_ts = ts_list[-1]

    # Realized annualized vol on 1d (20d / 60d / 180d trailing bars)
    vol_20: Decimal | None = None
    vol_60: Decimal | None = None
    vol_180: Decimal | None = None
    vol_ratio_20_60: Decimal | None = None
    vol_ratio_20_180: Decimal | None = None
    if timeframe == Timeframe.D1:
        rets_all = _daily_returns_list(ordered)
        if len(rets_all) >= 20:
            vol_20 = _annualized_vol_pct(rets_all[-20:])
        if len(rets_all) >= 60:
            vol_60 = _annualized_vol_pct(rets_all[-60:])
        if len(rets_all) >= 180:
            vol_180 = _annualized_vol_pct(rets_all[-180:])
        if vol_20 is not None and vol_60 is not None and vol_60 > _ZERO:
            vol_ratio_20_60 = q2(vol_20 / vol_60)
        if vol_20 is not None and vol_180 is not None and vol_180 > _ZERO:
            vol_ratio_20_180 = q2(vol_20 / vol_180)

    horizons: dict[str, Any] = {}
    for days in _HORIZONS_DAYS:
        cutoff = end_ts - timedelta(days=days)
        idxs = [i for i, t in enumerate(ts_list) if t >= cutoff]
        if len(idxs) < 5:
            horizons[f"{days}d"] = {"bars": len(idxs), "available": False}
            continue
        sub_c = [ordered[i] for i in idxs]
        sub_ctx = [ctxs[i] for i in idxs]
        sub_adx = [adx_series[i] for i in idxs if adx_series[i] is not None]

        first_c = sub_c[0].close
        last_c = sub_c[-1].close
        ret_pct = q2((last_c - first_c) / first_c * HUNDRED) if first_c > _ZERO else _ZERO
        er = _efficiency_ratio([c.close for c in sub_c])
        adx_vals = [a for a in sub_adx if a is not None]
        adx_med = q2(_median(adx_vals)) if adx_vals else None  # type: ignore[arg-type]
        adx_last = adx_vals[-1] if adx_vals else None

        reg_counts = Counter(c.regime_id for c in sub_ctx)
        total_reg = Decimal(len(sub_ctx))
        reg_dist = {
            reg: str(q2(Decimal(reg_counts.get(reg, 0)) / total_reg * HUNDRED))
            for reg in ("calm_trend_up", "calm_trend_down", "choppy_range", "high_vol_stress")
        }

        e2c_long_list: list[Decimal] = []
        e2c_short_list: list[Decimal] = []
        atr_bps_list: list[Decimal] = []
        for cx in sub_ctx:
            if cx.atr is None or cx.atr <= _ZERO or cx.bar.close <= _ZERO:
                continue
            with localcontext() as lctx:
                lctx.prec = _MATH_PREC
                atr_bps_list.append(q2((cx.atr / cx.bar.close) * Decimal("10000")))
            r_short = compute_edge_to_cost_ratio(
                atr=cx.atr,
                close_price=cx.bar.close,
                round_trip_commission_bps=rt_comm_bps,
                round_trip_slippage_bps=rt_slip_bps,
                daily_funding_bps=_ZERO,
                expected_holding_days=0,
            )
            r_long = compute_edge_to_cost_ratio(
                atr=cx.atr,
                close_price=cx.bar.close,
                round_trip_commission_bps=rt_comm_bps,
                round_trip_slippage_bps=rt_slip_bps,
                daily_funding_bps=long_daily_fund_bps,
                expected_holding_days=_FORTS_HOLDING_DAYS if long_daily_fund_bps > _ZERO else 0,
            )
            if r_short is not None:
                e2c_short_list.append(r_short)
            if r_long is not None:
                e2c_long_list.append(r_long)

        e2c_short_med = q2(_median(e2c_short_list)) if e2c_short_list else None  # type: ignore[arg-type]
        e2c_long_med = q2(_median(e2c_long_list)) if e2c_long_list else None  # type: ignore[arg-type]
        atr_bps_med = q2(_median(atr_bps_list)) if atr_bps_list else None  # type: ignore[arg-type]

        horizons[f"{days}d"] = {
            "available": True,
            "bars": len(sub_c),
            "return_pct": str(ret_pct),
            "er": str(er) if er is not None else None,
            "adx_median": str(adx_med) if adx_med is not None else None,
            "adx_last": str(adx_last) if adx_last is not None else None,
            "atr_bps_median": str(atr_bps_med) if atr_bps_med is not None else None,
            "e2c_short_or_intraday": str(e2c_short_med) if e2c_short_med is not None else None,
            "e2c_long_8d": str(e2c_long_med) if e2c_long_med is not None else None,
            "e2c_status_short_or_dated": _classify_e2c(e2c_short_med),
            "e2c_status_long_8d": _classify_e2c(e2c_long_med),
            "regime_pct": reg_dist,
        }

    return {
        "ticker": ticker,
        "bucket": bucket,
        "timeframe": timeframe.value,
        "bars": len(ordered),
        "first_ts": ordered[0].ts.isoformat(),
        "last_ts": ordered[-1].ts.isoformat(),
        "last_close": str(q4(ordered[-1].close)),
        "vol_20d_pct": str(vol_20) if vol_20 is not None else None,
        "vol_60d_pct": str(vol_60) if vol_60 is not None else None,
        "vol_180d_pct": str(vol_180) if vol_180 is not None else None,
        "vol_ratio_20_60": str(vol_ratio_20_60) if vol_ratio_20_60 is not None else None,
        "vol_ratio_20_180": str(vol_ratio_20_180) if vol_ratio_20_180 is not None else None,
        "roll_info": roll_info,
        "horizons": horizons,
    }


def _roll_summary(bundle: ContinuousSeriesBundle) -> dict[str, Any]:
    if not bundle.roll_events:
        return {"roll_count": 0, "avg_abs_roll_gap_pct": None, "rolls_per_year": None}
    gaps = [abs(r.roll_gap_pct) for r in bundle.roll_events]
    avg_gap = q2(sum(gaps, _ZERO) / Decimal(len(gaps)))
    span_days = max(
        1,
        (
            datetime.fromisoformat(bundle.last_date).date()
            - datetime.fromisoformat(bundle.first_date).date()
        ).days,
    )
    rpy = q2(Decimal(len(bundle.roll_events)) * _DAYS_365 / Decimal(span_days))
    return {
        "roll_count": len(bundle.roll_events),
        "avg_abs_roll_gap_pct": str(avg_gap),
        "rolls_per_year": str(rpy),
        "last_contract": bundle.bars[-1].contract_id if bundle.bars else None,
    }


def _pearson_decimal(
    a: Mapping[str, Decimal], b: Mapping[str, Decimal], days: int
) -> Decimal | None:
    common = sorted(set(a) & set(b))
    if not common:
        return None
    end_d = datetime.fromisoformat(common[-1]).date()
    cutoff = (end_d - timedelta(days=days)).isoformat()
    sub = [d for d in common if d >= cutoff]
    if len(sub) < 15:
        return None
    xs = [a[d] for d in sub]
    ys = [b[d] for d in sub]
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        n_d = Decimal(len(sub))
        mx = sum(xs, _ZERO) / n_d
        my = sum(ys, _ZERO) / n_d
        cov = sum(((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)), _ZERO)
        vx = sum(((x - mx) * (x - mx) for x in xs), _ZERO)
        vy = sum(((y - my) * (y - my) for y in ys), _ZERO)
        if vx <= _ZERO or vy <= _ZERO:
            return None
        return q2(cov / (vx * vy).sqrt())


def _cluster_equal_weight_returns(
    return_maps: Mapping[str, Mapping[str, Decimal]],
    tickers: Sequence[str],
) -> dict[str, Decimal]:
    present = [return_maps[t] for t in tickers if t in return_maps and return_maps[t]]
    if not present:
        return {}
    all_dates = sorted({d for rm in present for d in rm})
    out: dict[str, Decimal] = {}
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        for d in all_dates:
            vals = [rm[d] for rm in present if d in rm]
            if vals:
                out[d] = sum(vals, _ZERO) / Decimal(len(vals))
    return out


def _annualized_carry(candles: Sequence[Candle], days: int) -> Decimal | None:
    sub = _slice_horizon(candles, days)
    if len(sub) < 2:
        return None
    first_c = sub[0].close
    last_c = sub[-1].close
    cal_days = (sub[-1].ts.date() - sub[0].ts.date()).days
    if first_c <= _ZERO or cal_days < 7:
        return None
    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        simple_ret = (last_c - first_c) / first_c
        return q2(simple_ret * (_DAYS_365 / Decimal(cal_days)) * HUNDRED)


def _basis_stats_from_store(store: MarketStore, perp: str, spot: str) -> dict[str, Any]:
    p_cs = store.get_candles(perp, Timeframe.D1, limit=2500)
    s_cs = store.get_candles(spot, Timeframe.D1, limit=2500)
    p_map = {c.ts.date().isoformat(): c.close for c in p_cs if c.close > _ZERO}
    s_map = {c.ts.date().isoformat(): c.close for c in s_cs if c.close > _ZERO}
    common = sorted(set(p_map) & set(s_map))
    if not common:
        return {"pair": f"{perp}/{spot}", "bars": 0}
    end_d = datetime.fromisoformat(common[-1]).date()

    def _stats_for(days: int) -> dict[str, str | None]:
        cutoff = (end_d - timedelta(days=days)).isoformat()
        sub = [d for d in common if d >= cutoff]
        if not sub:
            return {"avg_basis_pct": None, "ann_basis_pct": None}
        vals = [(p_map[d] - s_map[d]) / s_map[d] * HUNDRED for d in sub if s_map[d] > _ZERO]
        if not vals:
            return {"avg_basis_pct": None, "ann_basis_pct": None}
        avg_b = q2(sum(vals, _ZERO) / Decimal(len(vals)))
        # Annualized reference over 30d basis horizon only as indicator
        return {"avg_basis_pct": str(avg_b), "last_basis_pct": str(q2(vals[-1]))}

    return {
        "pair": f"{perp}/{spot}",
        "bars": len(common),
        "last_date": common[-1],
        "h30": _stats_for(30),
        "h90": _stats_for(90),
        "h180": _stats_for(180),
        "h365": _stats_for(365),
    }


def _read_iv_snapshots_readonly(db_path: Path) -> dict[str, Any]:
    if not db_path.is_file():
        return {"available": False, "count": 0}
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM option_iv_snapshots")
        cnt = int(cur.fetchone()[0])
        if cnt == 0:
            conn.close()
            return {"available": True, "count": 0}
        cur.execute("SELECT MAX(ts_utc), MIN(ts_utc) FROM option_iv_snapshots")
        max_ts, min_ts = cur.fetchone()
        cur.execute(
            """
            SELECT underlying, expiry_date, dte, atm_iv_pct,
                   skew_25d_pct, put_call_oi_ratio, iv_regime, ts_utc
            FROM option_iv_snapshots
            WHERE ts_utc = (SELECT MAX(ts_utc) FROM option_iv_snapshots)
            ORDER BY underlying, dte
            """
        )
        rows = cur.fetchall()
        conn.close()
        latest_by_ul: dict[str, list[dict[str, Any]]] = {}
        for ul, exp, dte, iv, skew, pcr, reg, ts_u in rows:
            latest_by_ul.setdefault(str(ul), []).append(
                {
                    "expiry_date": str(exp),
                    "dte": dte,
                    "atm_iv_pct": str(iv),
                    "skew_25d_pct": str(skew) if skew is not None else None,
                    "put_call_oi_ratio": str(pcr) if pcr is not None else None,
                    "iv_regime": str(reg),
                    "ts_utc": str(ts_u),
                }
            )
        return {
            "available": True,
            "count": cnt,
            "min_ts_utc": str(min_ts),
            "max_ts_utc": str(max_ts),
            "latest_snapshot_rows": len(rows),
            "by_underlying": latest_by_ul,
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "count": 0, "error": str(exc)}


def _bucket_rollup(rows: Sequence[dict[str, Any]], horizon: str) -> dict[str, Any]:
    valid = [r for r in rows if r.get("horizons", {}).get(horizon, {}).get("available")]
    if not valid:
        return {"count": 0}
    ers = [_dec(r["horizons"][horizon]["er"]) for r in valid]
    adxs = [_dec(r["horizons"][horizon]["adx_median"]) for r in valid]
    e2cs = [_dec(r["horizons"][horizon]["e2c_short_or_intraday"]) for r in valid]
    e2cl = [_dec(r["horizons"][horizon]["e2c_long_8d"]) for r in valid]
    rets = [_dec(r["horizons"][horizon]["return_pct"]) for r in valid]
    vols20 = [_dec(r.get("vol_20d_pct")) for r in valid]
    vr20_60 = [_dec(r.get("vol_ratio_20_60")) for r in valid]

    ers_d = [v for v in ers if v is not None]
    adxs_d = [v for v in adxs if v is not None]
    e2cs_d = [v for v in e2cs if v is not None]
    e2cl_d = [v for v in e2cl if v is not None]
    rets_d = [v for v in rets if v is not None]
    vols_d = [v for v in vols20 if v is not None]
    vr_d = [v for v in vr20_60 if v is not None]

    # Average regime pct across bucket
    reg_avg: dict[str, str] = {}
    for reg in ("calm_trend_up", "calm_trend_down", "choppy_range", "high_vol_stress"):
        vals = [_dec(r["horizons"][horizon]["regime_pct"][reg]) for r in valid]
        vals_d = [v for v in vals if v is not None]
        reg_avg[reg] = str(q2(sum(vals_d, _ZERO) / Decimal(len(vals_d)))) if vals_d else "0.00"

    tradable_cnt = sum(
        1 for r in valid if r["horizons"][horizon]["e2c_status_short_or_dated"] == "TRADABLE"
    )
    cost_dom_cnt = sum(
        1 for r in valid if r["horizons"][horizon]["e2c_status_short_or_dated"] == "COST_DOMINATED"
    )
    tradable_long_cnt = sum(
        1 for r in valid if r["horizons"][horizon]["e2c_status_long_8d"] == "TRADABLE"
    )

    return {
        "count": len(valid),
        "median_return_pct": str(q2(_median(rets_d))) if rets_d else None,  # type: ignore[arg-type]
        "median_er": str(q4(_median(ers_d))) if ers_d else None,  # type: ignore[arg-type]
        "median_adx": str(q2(_median(adxs_d))) if adxs_d else None,  # type: ignore[arg-type]
        "median_vol_20d_pct": str(q2(_median(vols_d))) if vols_d else None,  # type: ignore[arg-type]
        "median_vol_ratio_20_60": str(q2(_median(vr_d))) if vr_d else None,  # type: ignore[arg-type]
        "median_e2c_short_or_dated": str(q2(_median(e2cs_d))) if e2cs_d else None,  # type: ignore[arg-type]
        "median_e2c_long_8d": str(q2(_median(e2cl_d))) if e2cl_d else None,  # type: ignore[arg-type]
        "tradable_short_or_dated": tradable_cnt,
        "cost_dom_short_or_dated": cost_dom_cnt,
        "tradable_long_8d": tradable_long_cnt,
        "avg_regime_pct": reg_avg,
    }


def main() -> None:
    settings = Settings()
    market_dir = settings.resolved_market_dir
    repo_root = Path(__file__).resolve().parents[2]
    if not market_dir.is_dir():
        market_dir = repo_root / "data" / "market"
    db_path = repo_root / "data" / "tradecursor.db"
    out_dir = repo_root / "data" / "research"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "market_regime_2026.json"

    store = MarketStore(market_dir)
    all_bundles = load_all_continuous_bundles(market_dir)
    now_utc = datetime.now(UTC).isoformat()

    series_rows: list[dict[str, Any]] = []
    d1_ret_maps: dict[str, dict[str, Decimal]] = {}

    # 1. TQBR Equities (1d, 1h, 15m)
    for t in LIQUID_EQUITIES_STAGE17C_TICKERS:
        for tf in (Timeframe.D1, Timeframe.H1, Timeframe.M15):
            cs = store.get_candles(t, tf, limit=5000)
            if not cs:
                continue
            if tf == Timeframe.D1:
                d1_ret_maps[t] = _daily_returns_map(cs)
            series_rows.append(
                _compute_series_diagnostics(
                    t,
                    "TQBR_EQUITIES",
                    tf,
                    cs,
                    rt_comm_bps=_TQBR_RT_COMM_BPS,
                    rt_slip_bps=_TQBR_RT_SLIP_BPS,
                    long_daily_fund_bps=_ZERO,
                )
            )

    # 2. FORTS Perpetuals (1d, 1h, 15m)
    for t in EXTENDED_FORTS_PERPETUAL_TICKERS:
        for tf in (Timeframe.D1, Timeframe.H1, Timeframe.M15):
            cs = store.get_candles(t, tf, limit=5000)
            if not cs:
                continue
            if tf == Timeframe.D1:
                d1_ret_maps[t] = _daily_returns_map(cs)
            series_rows.append(
                _compute_series_diagnostics(
                    t,
                    "FORTS_PERP",
                    tf,
                    cs,
                    rt_comm_bps=_FORTS_RT_COMM_BPS,
                    rt_slip_bps=_FORTS_RT_SLIP_BPS,
                    long_daily_fund_bps=_FORTS_LONG_DAILY_FUND_BPS,
                )
            )

    # 3. Dated Continuous Futures (Commodities + Global Macro)
    cont_buckets = [
        ("COMMODITIES_CONT", COMMODITY_CONTINUOUS_TICKERS),
        ("GLOBAL_EQUITY", GLOBAL_EQUITY_CONTINUOUS_TICKERS),
        ("FX_G10", FX_G10_CONTINUOUS_TICKERS),
        ("RU_MACRO", RU_MACRO_CONTINUOUS_TICKERS),
    ]
    for b_name, tickers in cont_buckets:
        for t in tickers:
            bundle = all_bundles.get(t)
            if bundle is not None and bundle.bars:
                cs = bundle.to_adjusted_candles()
                roll_info = _roll_summary(bundle)
            else:
                cs = store.get_candles(t, Timeframe.D1, limit=5000)
                roll_info = None
            if not cs:
                continue
            d1_ret_maps[t] = _daily_returns_map(cs)
            series_rows.append(
                _compute_series_diagnostics(
                    t,
                    b_name,
                    Timeframe.D1,
                    cs,
                    rt_comm_bps=_FORTS_RT_COMM_BPS,
                    rt_slip_bps=_FORTS_RT_SLIP_BPS,
                    long_daily_fund_bps=_ZERO,
                    roll_info=roll_info,
                )
            )

    # 4. Bonds & Defensive Benchmark (1d)
    money_market_carry: dict[str, Any] = {}
    for t in (*LIQUID_OFZ_TICKERS, *MONEY_MARKET_TICKERS, "RGBIF", "IMOEX"):
        cs = store.get_candles(t, Timeframe.D1, limit=5000)
        if not cs:
            continue
        d1_ret_maps[t] = _daily_returns_map(cs)
        if t in MONEY_MARKET_TICKERS:
            money_market_carry[t] = {
                f"{d}d_ann_pct": str(_annualized_carry(cs, d))
                if _annualized_carry(cs, d) is not None
                else None
                for d in _HORIZONS_DAYS
            }
            money_market_carry[t]["last_date"] = cs[-1].ts.date().isoformat()
        series_rows.append(
            _compute_series_diagnostics(
                t,
                "BONDS_DEFENSIVE",
                Timeframe.D1,
                cs,
                rt_comm_bps=Decimal("4.00"),
                rt_slip_bps=Decimal("4.00"),
                long_daily_fund_bps=_ZERO,
            )
        )

    # 5. OFZ ZCYC Yield Curve (strict TLS via BondsAnalyticsService)
    bonds_svc = BondsAnalyticsService(
        bonds_service=None,
        moex_base_url="https://iss.moex.com/iss",
        allow_live_fetch=True,
        timeout_sec=8.0,
    )
    try:
        gcurve = bonds_svc.get_gcurve(force_refresh=True)
        zcyc_points = {str(p.tenor_years): str(p.ytm_pct) for p in gcurve.points}
        p_1y = next((p.ytm_pct for p in gcurve.points if p.tenor_years == Decimal("1.0")), None)
        p_10y = next((p.ytm_pct for p in gcurve.points if p.tenor_years == Decimal("10.0")), None)
        slope_10_1 = str(q2(p_10y - p_1y)) if (p_10y is not None and p_1y is not None) else None
        zcyc_info: dict[str, Any] = {
            "source": gcurve.source,
            "as_of": gcurve.as_of.isoformat(),
            "key_rate_pct": str(gcurve.key_rate_pct),
            "points": zcyc_points,
            "slope_10y_minus_1y_pct": slope_10_1,
        }
    except Exception as exc:  # noqa: BLE001
        zcyc_info = {"source": "error", "error": str(exc)}
    finally:
        bonds_svc.close()

    # 6. Historical Basis & SQLite IV Radar
    basis_info = [
        _basis_stats_from_store(store, "SBERF", "SBER"),
        _basis_stats_from_store(store, "GAZPF", "GAZP"),
        _basis_stats_from_store(store, "IMOEXF", "IMOEX"),
    ]
    iv_info = _read_iv_snapshots_readonly(db_path)

    # 7. Cross-Cluster Correlation Matrix (60d and 180d)
    clusters = {
        "TQBR_BC": ["SBER", "LKOH", "GAZP", "ROSN", "NVTK", "YDEX", "T", "GMKN", "PLZL"],
        "IMOEXF": ["IMOEXF"],
        "FX_RUB": ["USDRUBF", "CNYRUBF", "EURRUBF"],
        "GLDRUBF": ["GLDRUBF"],
        "COMM_EN": ["BR_CONT", "NG_CONT"],
        "COMM_MET": ["SV_CONT", "GD_CONT", "PT_CONT", "PD_CONT", "CE_CONT"],
        "GLOB_EQ": list(GLOBAL_EQUITY_CONTINUOUS_TICKERS),
        "FX_G10": list(FX_G10_CONTINUOUS_TICKERS),
        "RU_MACRO": list(RU_MACRO_CONTINUOUS_TICKERS),
        "OFZ_LONG": list(LIQUID_OFZ_TICKERS),
        "LQDT": ["LQDT"],
    }
    cluster_rets = {
        name: _cluster_equal_weight_returns(d1_ret_maps, ticks) for name, ticks in clusters.items()
    }
    cluster_names = list(clusters.keys())
    corr_60: dict[str, dict[str, str | None]] = {}
    corr_180: dict[str, dict[str, str | None]] = {}
    for a in cluster_names:
        corr_60[a] = {}
        corr_180[a] = {}
        for b in cluster_names:
            c60 = _pearson_decimal(cluster_rets[a], cluster_rets[b], 60)
            c180 = _pearson_decimal(cluster_rets[a], cluster_rets[b], 180)
            corr_60[a][b] = str(c60) if c60 is not None else None
            corr_180[a][b] = str(c180) if c180 is not None else None

    # 8. Bucket Rollups
    rollups: dict[str, dict[str, Any]] = {}
    bucket_tf_keys = [
        ("TQBR_EQUITIES", "1d"),
        ("TQBR_EQUITIES", "1h"),
        ("TQBR_EQUITIES", "15m"),
        ("FORTS_PERP", "1d"),
        ("FORTS_PERP", "1h"),
        ("FORTS_PERP", "15m"),
        ("COMMODITIES_CONT", "1d"),
        ("GLOBAL_EQUITY", "1d"),
        ("FX_G10", "1d"),
        ("RU_MACRO", "1d"),
        ("BONDS_DEFENSIVE", "1d"),
    ]
    for b_name, tf_val in bucket_tf_keys:
        subset = [r for r in series_rows if r["bucket"] == b_name and r["timeframe"] == tf_val]
        if not subset:
            continue
        rollups[f"{b_name}:{tf_val}"] = {
            f"{d}d": _bucket_rollup(subset, f"{d}d") for d in _HORIZONS_DAYS
        }

    report = {
        "generated_at_utc": now_utc,
        "market_dir": str(market_dir),
        "zcyc": zcyc_info,
        "money_market_carry": money_market_carry,
        "basis_historical": basis_info,
        "iv_radar_snapshots": iv_info,
        "bucket_rollups": rollups,
        "correlations_60d": corr_60,
        "correlations_180d": corr_180,
        "series": series_rows,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- Concise Stdout Summary ----
    print("=" * 124)
    print(f"STAGE 26 PHASE 1 — MOEX MARKET REGIME DIAGNOSTICS (generated {now_utc})")
    print("=" * 124)
    print(
        f"ZCYC source={zcyc_info.get('source')} | "
        f"key_rate={zcyc_info.get('key_rate_pct')}% | "
        f"slope(10y-1y)={zcyc_info.get('slope_10y_minus_1y_pct')}%"
    )
    if "points" in zcyc_info:
        print("  ZCYC:", ", ".join(f"{k}y={v}%" for k, v in zcyc_info["points"].items()))
    print("Money-Market Carry:", json.dumps(money_market_carry, ensure_ascii=False))
    print(
        f"IV Radar SQLite snapshots: {iv_info.get('count', 0)} "
        f"(max_ts={iv_info.get('max_ts_utc', '—')})"
    )
    if iv_info.get("by_underlying"):
        for ul, items in sorted(iv_info["by_underlying"].items()):
            front = items[0]
            print(
                f"  IV {ul}: dte={front['dte']} atm={front['atm_iv_pct']}% "
                f"skew={front['skew_25d_pct']} pcr={front['put_call_oi_ratio']} "
                f"regime={front['iv_regime']}"
            )

    print("\n--- Historical Basis (perp vs spot) ---")
    for bi in basis_info:
        if bi.get("bars", 0) == 0:
            continue
        print(
            f"  {bi['pair']:14s} last_dt={bi['last_date']} | "
            f"30d={bi['h30']['avg_basis_pct']}% | 90d={bi['h90']['avg_basis_pct']}% | "
            f"180d={bi['h180']['avg_basis_pct']}% | 365d={bi['h365']['avg_basis_pct']}% | "
            f"last={bi['h30']['last_basis_pct']}%"
        )

    print("\n--- Bucket Rollups (Median Metrics) ---")
    print(
        f"  {'BUCKET:TF':22s} | {'H':>4} | {'Ret%':>7} | {'ER':>6} | {'ADX':>5} | "
        f"{'V20%':>5} | {'V20/60':>6} | {'E2Cs':>5} | {'E2Cl8':>5} | "
        f"{'TRD/CD':>7} | {'CHOP%':>5} | {'HV%':>5}"
    )
    print("  " + "-" * 118)
    for key, hmap in rollups.items():
        for h in ("30d", "90d", "180d", "365d"):
            d = hmap[h]
            if d.get("count", 0) == 0:
                continue
            reg = d["avg_regime_pct"]
            v20 = str(d["median_vol_20d_pct"] or "—")
            vr = str(d["median_vol_ratio_20_60"] or "—")
            e2cs = str(d["median_e2c_short_or_dated"] or "—")
            e2cl = str(d["median_e2c_long_8d"] or "—")
            print(
                f"  {key:22s} | {h:>4} | {str(d['median_return_pct'] or '—'):>7} | "
                f"{str(d['median_er'] or '—'):>6} | {str(d['median_adx'] or '—'):>5} | "
                f"{v20:>5} | {vr:>6} | {e2cs:>5} | {e2cl:>5} | "
                f"{d['tradable_short_or_dated']:>3}/{d['cost_dom_short_or_dated']:<3} | "
                f"{reg['choppy_range']:>5} | {reg['high_vol_stress']:>5}"
            )

    print("\n--- Top E2C / Trend Efficiency (90d, 1d) ---")
    d1_rows = [
        r for r in series_rows if r["timeframe"] == "1d" and r["horizons"]["90d"].get("available")
    ]
    d1_sorted = sorted(
        d1_rows,
        key=lambda r: _dec(r["horizons"]["90d"]["er"]) or _ZERO,
        reverse=True,
    )
    for r in d1_sorted[:15]:
        h90 = r["horizons"]["90d"]
        h30 = r["horizons"]["30d"]
        e2cs_s = str(h90.get("e2c_short_or_intraday", "—"))
        e2cl_s = str(h90.get("e2c_long_8d", "—"))
        adx_s = str(h90.get("adx_median", "—"))
        print(
            f"  {r['ticker']:12s} {r['bucket']:16s} last={r['last_ts'][:10]} | "
            f"30d={str(h30.get('return_pct', '—')):>7}% ER30={str(h30.get('er', '—')):>6} | "
            f"90d={str(h90.get('return_pct', '—')):>7}% ER90={str(h90.get('er', '—')):>6} "
            f"ADX={adx_s:>5} | E2Cs={e2cs_s:>5} E2Cl8={e2cl_s:>5} "
            f"V20/60={str(r.get('vol_ratio_20_60') or '—'):>4}"
        )

    print("\n--- Bottom E2C (COST_DOMINATED on 90d, all TFs) ---")
    all_90 = [r for r in series_rows if r["horizons"]["90d"].get("available")]
    all_90_e2c = sorted(
        all_90,
        key=lambda r: _dec(r["horizons"]["90d"]["e2c_short_or_intraday"]) or Decimal("999"),
    )
    for r in all_90_e2c[:15]:
        h90 = r["horizons"]["90d"]
        e2cs_b = str(h90.get("e2c_short_or_intraday", "—"))
        st_b = h90.get("e2c_status_short_or_dated")
        print(
            f"  {r['ticker']:12s} {r['timeframe']:3s} {r['bucket']:16s} | "
            f"ATR_bps={str(h90.get('atr_bps_median', '—')):>6} | "
            f"E2Cs={e2cs_b:>5} ({st_b}) | "
            f"E2Cl8={str(h90.get('e2c_long_8d', '—')):>5}"
        )

    print(f"\nSaved JSON report -> {out_path}")


if __name__ == "__main__":
    main()
