"""Stage 17E causal Continuous Futures Stitcher for FORTS commodities (BR, NG, SV, GD).

Key invariants (strict ``Decimal``, zero look-ahead, zero fake roll P&L):

1. **Causal roll rule:** switches from ``cur`` to the next chronological contract ``nxt``
   at the open of day ``d`` when either:
   * ``cur`` has ``<= min_roll_days_before_expiry`` (default ``3``) trading days left
     before ``last_trade_date``, OR
   * ``nxt`` had strictly higher volume than ``cur`` for ``volume_cross_bars``
     (default ``2``) consecutive closed bars strictly prior to ``d``.
2. **Causal forward-ratio adjustment (prefix-invariant):** indicators run on
   ``adj_open/high/low/close = raw * cum_ratio`` where ``cum_ratio`` updates ONLY on
   roll dates strictly using already-known closes (``from_prev_close / to_prev_close``).
   Future rolls never alter past adjusted prices, and prices remain strictly positive
   even under steep commodity contango (e.g. Henry Hub ``NG``).
3. **Honest real-contract P&L & roll costs:** every ``ContinuousBar`` retains raw
   unadjusted prices for the active contract plus ``exit_old_open`` / ``entry_new_open``
   on roll dates so evaluators close the expiring leg at the old contract's real price,
   open the new leg at the new contract's real price, and charge round-trip roll costs
   (commission + slippage) with zero artificial contango/backwardation P&L.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import Field

from src.core.logging import redact_secrets
from src.core.tls import create_ssl_context
from src.domain.models import HUNDRED, ZERO, Candle, DecimalModel, Timeframe, q2, q4

logger = logging.getLogger(__name__)

_MONTH_CODES: tuple[tuple[int, str], ...] = (
    (1, "F"),
    (2, "G"),
    (3, "H"),
    (4, "J"),
    (5, "K"),
    (6, "M"),
    (7, "N"),
    (8, "Q"),
    (9, "U"),
    (10, "V"),
    (11, "X"),
    (12, "Z"),
)
_QUARTERLY_MONTHS: frozenset[int] = frozenset({3, 6, 9, 12})
_MATH_PREC = 34
_ONE = Decimal("1")

RollReason = Literal["T-3", "VOLUME_CROSS", "CONTRACT_END"]


@dataclass(frozen=True, slots=True)
class CommoditySeriesSpec:
    """Definition of a continuous FORTS commodity series."""

    symbol: str
    asset_prefix: str
    moex_asset_code: str
    monthly: bool
    name_ru: str
    risk_cluster: str


COMMODITY_SERIES_SPECS: dict[str, CommoditySeriesSpec] = {
    "BR_CONT": CommoditySeriesSpec(
        symbol="BR_CONT",
        asset_prefix="BR",
        moex_asset_code="BR",
        monthly=True,
        name_ru="Нефть Brent (склейка FORTS)",
        risk_cluster="COMMODITIES_ENERGY",
    ),
    "NG_CONT": CommoditySeriesSpec(
        symbol="NG_CONT",
        asset_prefix="NG",
        moex_asset_code="NG",
        monthly=True,
        name_ru="Природный газ HH (склейка FORTS)",
        risk_cluster="COMMODITIES_ENERGY",
    ),
    "SV_CONT": CommoditySeriesSpec(
        symbol="SV_CONT",
        asset_prefix="SV",
        moex_asset_code="SILV",
        monthly=False,
        name_ru="Серебро (склейка FORTS)",
        risk_cluster="COMMODITIES_METALS",
    ),
    "GD_CONT": CommoditySeriesSpec(
        symbol="GD_CONT",
        asset_prefix="GD",
        moex_asset_code="GOLD",
        monthly=False,
        name_ru="Золото USD (склейка FORTS)",
        risk_cluster="COMMODITIES_METALS",
    ),
    "PT_CONT": CommoditySeriesSpec(
        symbol="PT_CONT",
        asset_prefix="PT",
        moex_asset_code="PLT",
        monthly=False,
        name_ru="Платина USD (склейка FORTS)",
        risk_cluster="COMMODITIES_METALS",
    ),
    "PD_CONT": CommoditySeriesSpec(
        symbol="PD_CONT",
        asset_prefix="PD",
        moex_asset_code="PLD",
        monthly=False,
        name_ru="Палладий USD (склейка FORTS)",
        risk_cluster="COMMODITIES_METALS",
    ),
    "CE_CONT": CommoditySeriesSpec(
        symbol="CE_CONT",
        asset_prefix="CE",
        moex_asset_code="COPPER",
        monthly=False,
        name_ru="Медь USD (склейка FORTS)",
        risk_cluster="COMMODITIES_METALS",
    ),
    "CC_CONT": CommoditySeriesSpec(
        symbol="CC_CONT",
        asset_prefix="CC",
        moex_asset_code="COCOA",
        monthly=True,
        name_ru="Какао RUB (склейка FORTS)",
        risk_cluster="COMMODITIES_AGRI",
    ),
}

COMMODITY_CONTINUOUS_TICKERS: tuple[str, ...] = tuple(COMMODITY_SERIES_SPECS.keys())

# Stage 18A verified global & macro continuous futures (strictly >= 950 real daily bars).
GLOBAL_SERIES_SPECS: dict[str, CommoditySeriesSpec] = {
    "SF_CONT": CommoditySeriesSpec(
        symbol="SF_CONT",
        asset_prefix="SF",
        moex_asset_code="SPYF",
        monthly=False,
        name_ru="S&P 500 (склейка FORTS)",
        risk_cluster="GLOBAL_EQUITY",
    ),
    "NA_CONT": CommoditySeriesSpec(
        symbol="NA_CONT",
        asset_prefix="NA",
        moex_asset_code="NASD",
        monthly=False,
        name_ru="Nasdaq-100 (склейка FORTS)",
        risk_cluster="GLOBAL_EQUITY",
    ),
    "HS_CONT": CommoditySeriesSpec(
        symbol="HS_CONT",
        asset_prefix="HS",
        moex_asset_code="HANG",
        monthly=False,
        name_ru="Hang Seng (склейка FORTS)",
        risk_cluster="GLOBAL_EQUITY",
    ),
    "DX_CONT": CommoditySeriesSpec(
        symbol="DX_CONT",
        asset_prefix="DX",
        moex_asset_code="DAX",
        monthly=False,
        name_ru="DAX (склейка FORTS)",
        risk_cluster="GLOBAL_EQUITY",
    ),
    "N2_CONT": CommoditySeriesSpec(
        symbol="N2_CONT",
        asset_prefix="N2",
        moex_asset_code="NIKK",
        monthly=False,
        name_ru="Nikkei 225 (склейка FORTS)",
        risk_cluster="GLOBAL_EQUITY",
    ),
    "ED_CONT": CommoditySeriesSpec(
        symbol="ED_CONT",
        asset_prefix="ED",
        moex_asset_code="ED",
        monthly=False,
        name_ru="EUR/USD (склейка FORTS)",
        risk_cluster="FX_G10",
    ),
    "JP_CONT": CommoditySeriesSpec(
        symbol="JP_CONT",
        asset_prefix="JP",
        moex_asset_code="UJPY",
        monthly=False,
        name_ru="USD/JPY (склейка FORTS)",
        risk_cluster="FX_G10",
    ),
    "GU_CONT": CommoditySeriesSpec(
        symbol="GU_CONT",
        asset_prefix="GU",
        moex_asset_code="GBPU",
        monthly=False,
        name_ru="GBP/USD (склейка FORTS)",
        risk_cluster="FX_G10",
    ),
    "UC_CONT": CommoditySeriesSpec(
        symbol="UC_CONT",
        asset_prefix="UC",
        moex_asset_code="UCNY",
        monthly=False,
        name_ru="USD/CNY (склейка FORTS)",
        risk_cluster="FX_G10",
    ),
    "RB_CONT": CommoditySeriesSpec(
        symbol="RB_CONT",
        asset_prefix="RB",
        moex_asset_code="RGBI",
        monthly=False,
        name_ru="ОФЗ RGBI (склейка FORTS)",
        risk_cluster="RU_MACRO",
    ),
    "MIX_CONT": CommoditySeriesSpec(
        symbol="MIX_CONT",
        asset_prefix="MX",
        moex_asset_code="MIX",
        monthly=False,
        name_ru="Индекс МосБиржи (склейка FORTS)",
        risk_cluster="RU_MACRO",
    ),
    "RI_CONT": CommoditySeriesSpec(
        symbol="RI_CONT",
        asset_prefix="RI",
        moex_asset_code="RTS",
        monthly=False,
        name_ru="Индекс РТС (склейка FORTS)",
        risk_cluster="RU_MACRO",
    ),
    "SI_CONT": CommoditySeriesSpec(
        symbol="SI_CONT",
        asset_prefix="Si",
        moex_asset_code="Si",
        monthly=False,
        name_ru="USD/RUB (склейка FORTS)",
        risk_cluster="RU_MACRO",
    ),
    "CR_CONT": CommoditySeriesSpec(
        symbol="CR_CONT",
        asset_prefix="CR",
        moex_asset_code="CNY",
        monthly=False,
        name_ru="CNY/RUB (склейка FORTS)",
        risk_cluster="RU_MACRO",
    ),
}

GLOBAL_CONTINUOUS_TICKERS: tuple[str, ...] = tuple(GLOBAL_SERIES_SPECS.keys())
ALL_CONTINUOUS_SERIES_SPECS: dict[str, CommoditySeriesSpec] = {
    **COMMODITY_SERIES_SPECS,
    **GLOBAL_SERIES_SPECS,
}
ALL_CONTINUOUS_TICKERS: tuple[str, ...] = tuple(ALL_CONTINUOUS_SERIES_SPECS.keys())


class ContractBar(DecimalModel):
    """Single unadjusted daily bar of one specific FORTS futures contract."""

    contract_id: str
    trade_date: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal = ZERO
    open_position: Decimal = ZERO


class FuturesContractData(DecimalModel):
    """Historical daily bars and expiration date for one dated FORTS contract."""

    contract_id: str
    last_trade_date: str
    bars: list[ContractBar] = Field(default_factory=list)


class RollEvent(DecimalModel):
    """Metadata describing a single causal roll between two consecutive contracts."""

    roll_date: str
    from_contract: str
    to_contract: str
    from_prev_close: Decimal
    to_prev_close: Decimal
    from_open: Decimal
    to_open: Decimal
    from_close: Decimal
    to_close: Decimal
    roll_gap: Decimal
    roll_gap_pct: Decimal
    cum_ratio_after: Decimal
    reason: RollReason


class ContinuousBar(DecimalModel):
    """Stitched continuous bar carrying both causal-adjusted and raw contract prices."""

    trade_date: str
    contract_id: str
    # Raw unadjusted OHLCV of the active contract on this date.
    raw_open: Decimal
    raw_high: Decimal
    raw_low: Decimal
    raw_close: Decimal
    volume: Decimal
    # Strictly causal forward-ratio adjusted OHLC for indicators & charting.
    adj_open: Decimal
    adj_high: Decimal
    adj_low: Decimal
    adj_close: Decimal
    cum_ratio: Decimal
    # Roll execution details (populated strictly on roll dates).
    is_roll_date: bool = False
    roll_from_contract: str | None = None
    exit_old_open: Decimal | None = None
    exit_old_close: Decimal | None = None
    entry_new_open: Decimal | None = None
    roll_gap: Decimal = ZERO
    roll_reason: RollReason | None = None


class ContinuousSeriesBundle(DecimalModel):
    """Complete stitched continuous futures series persisted under ``data/market/``."""

    symbol: str
    asset_prefix: str
    contracts_used: list[str] = Field(default_factory=list)
    first_date: str = ""
    last_date: str = ""
    roll_count: int = 0
    bars: list[ContinuousBar] = Field(default_factory=list)
    roll_events: list[RollEvent] = Field(default_factory=list)

    def to_adjusted_candles(self) -> list[Candle]:
        """Convert causal forward-ratio adjusted bars to ``Candle`` list for ``MarketStore``."""
        out: list[Candle] = []
        for b in self.bars:
            dt = date.fromisoformat(b.trade_date)
            ts = datetime(dt.year, dt.month, dt.day, tzinfo=UTC)
            out.append(
                Candle(
                    ticker=self.symbol,
                    timeframe=Timeframe.D1,
                    ts=ts,
                    open=q4(b.adj_open),
                    high=q4(b.adj_high),
                    low=q4(b.adj_low),
                    close=q4(b.adj_close),
                    volume=q4(b.volume),
                )
            )
        return out

    def bar_map_by_date(self) -> dict[str, ContinuousBar]:
        """Return ``{YYYY-MM-DD: ContinuousBar}`` mapping for roll-aware replay engines."""
        return {b.trade_date: b for b in self.bars}


def generate_contract_codes(
    prefix: str,
    start_year: int = 2022,
    end_year: int = 2027,
    *,
    monthly: bool = True,
    max_year_month: tuple[int, int] | None = (2027, 6),
) -> list[str]:
    """Generate MOEX FORTS contract tickers (e.g. ``BRF7``, ``SVH7``) chronologically."""
    clean = prefix.upper().strip()
    codes: list[str] = []
    for year in range(start_year, end_year + 1):
        digit = year % 10
        for month, m_code in _MONTH_CODES:
            if not monthly and month not in _QUARTERLY_MONTHS:
                continue
            if max_year_month is not None and (year, month) > max_year_month:
                continue
            codes.append(f"{clean}{m_code}{digit}")
    return codes


def _contract_sort_key(c: FuturesContractData) -> tuple[str, str]:
    return (c.last_trade_date, c.contract_id)


def _approx_trading_days_between(d_from: date, d_to: date) -> int:
    """Count weekdays strictly after ``d_from`` up to and including ``d_to``."""
    if d_to <= d_from:
        return 0
    count = 0
    cur = d_from
    while cur < d_to:
        cur = date.fromordinal(cur.toordinal() + 1)
        if cur.weekday() < 5:
            count += 1
    return count


def stitch_continuous_futures(
    symbol: str,
    contracts: Sequence[FuturesContractData],
    *,
    min_roll_days_before_expiry: int = 3,
    volume_cross_bars: int = 2,
    start_date: str | None = None,
    end_date: str | None = None,
) -> ContinuousSeriesBundle:
    """Stitch dated FORTS futures contracts into a strictly causal continuous series.

    Guarantees:
    * Never looks ahead when choosing roll dates (volume cross checks strictly closed
      bars ``< d``; ``T-3`` checks weekday distance to ``last_trade_date``).
    * ``adj_*`` prices use causal forward-ratio adjustment updated only on roll dates
      (strict ``prefix-invariance`` and strictly positive prices).
    * Raw prices and explicit ``exit_old_open`` / ``entry_new_open`` fields are kept
      on every roll bar so backtesters realize zero artificial roll P&L.
    """
    norm_sym = symbol.upper().strip()
    valid_contracts = [
        c for c in contracts if c.bars and c.last_trade_date and len(c.last_trade_date) >= 10
    ]
    valid_contracts.sort(key=_contract_sort_key)
    if not valid_contracts:
        return ContinuousSeriesBundle(
            symbol=norm_sym,
            asset_prefix=norm_sym.removesuffix("_CONT"),
        )

    bar_maps: dict[str, dict[str, ContractBar]] = {}
    all_dates_set: set[str] = set()
    for c in valid_contracts:
        bm: dict[str, ContractBar] = {}
        for b in c.bars:
            if b.close <= ZERO or b.open <= ZERO:
                continue
            if start_date and b.trade_date < start_date:
                continue
            if end_date and b.trade_date > end_date:
                continue
            bm[b.trade_date] = b
            all_dates_set.add(b.trade_date)
        bar_maps[c.contract_id] = bm

    dates = sorted(all_dates_set)
    if not dates:
        return ContinuousSeriesBundle(
            symbol=norm_sym,
            asset_prefix=norm_sym.removesuffix("_CONT"),
        )

    # Pick initial active contract: earliest expiring contract with data on or after dates[0]
    # that still has > min_roll_days_before_expiry (else next available).
    cur_idx = 0
    first_dt = date.fromisoformat(dates[0])
    for idx, c in enumerate(valid_contracts):
        exp_dt = date.fromisoformat(c.last_trade_date[:10])
        if (
            dates[0] in bar_maps[c.contract_id]
            and _approx_trading_days_between(first_dt, exp_dt) > min_roll_days_before_expiry
        ):
            cur_idx = idx
            break
    else:
        for idx, c in enumerate(valid_contracts):
            if dates[0] in bar_maps[c.contract_id]:
                cur_idx = idx
                break

    cum_ratio = _ONE
    vol_cross_streak = 0
    prev_date: str | None = None
    contracts_used: list[str] = []
    stitched: list[ContinuousBar] = []
    roll_events: list[RollEvent] = []

    with localcontext() as ctx:
        ctx.prec = _MATH_PREC
        for d in dates:
            cur_contract = valid_contracts[cur_idx]
            cur_bm = bar_maps[cur_contract.contract_id]
            cur_bar = cur_bm.get(d)
            d_dt = date.fromisoformat(d)
            cur_exp_dt = date.fromisoformat(cur_contract.last_trade_date[:10])

            # Check causal roll trigger strictly from state known BEFORE day `d` open.
            roll_reason: RollReason | None = None
            target_idx: int | None = None

            if cur_idx < len(valid_contracts) - 1:
                # Find the earliest next contract that has a bar on `d` (or `prev_date`).
                nxt_idx = cur_idx + 1
                nxt_contract = valid_contracts[nxt_idx]
                nxt_bm = bar_maps[nxt_contract.contract_id]

                days_left = _approx_trading_days_between(d_dt, cur_exp_dt)
                if cur_bar is None and d > cur_contract.last_trade_date[:10]:
                    roll_reason = "CONTRACT_END"
                    target_idx = nxt_idx
                elif days_left <= min_roll_days_before_expiry and d in nxt_bm:
                    roll_reason = "T-3"
                    target_idx = nxt_idx
                elif vol_cross_streak >= volume_cross_bars and d in nxt_bm:
                    roll_reason = "VOLUME_CROSS"
                    target_idx = nxt_idx

                # If immediate next contract has no data on `d` on expiry, skip forward.
                if roll_reason == "CONTRACT_END" and target_idx is not None:
                    while (
                        target_idx < len(valid_contracts)
                        and d not in bar_maps[valid_contracts[target_idx].contract_id]
                    ):
                        target_idx += 1
                    if target_idx >= len(valid_contracts):
                        target_idx = None
                        roll_reason = None

            is_roll = False
            roll_from_id: str | None = None
            exit_old_open: Decimal | None = None
            exit_old_close: Decimal | None = None
            entry_new_open: Decimal | None = None
            roll_gap = ZERO

            if roll_reason is not None and target_idx is not None:
                from_contract = cur_contract
                to_contract = valid_contracts[target_idx]
                from_bm = bar_maps[from_contract.contract_id]
                to_bm = bar_maps[to_contract.contract_id]

                old_prev = from_bm.get(prev_date) if prev_date else None
                new_prev = to_bm.get(prev_date) if prev_date else None
                old_today = from_bm.get(d)
                new_today = to_bm.get(d)

                if new_today is not None:
                    # Causal ratio adjustment uses strictly already-closed prev_date bars
                    # (falling back to today's open if prev_date was unavailable for one leg).
                    if (
                        old_prev is not None
                        and new_prev is not None
                        and old_prev.close > ZERO
                        and new_prev.close > ZERO
                    ):
                        ratio_num = old_prev.close
                        ratio_den = new_prev.close
                    elif old_today is not None and old_today.open > ZERO and new_today.open > ZERO:
                        ratio_num = old_today.open
                        ratio_den = new_today.open
                    else:
                        ratio_num = _ONE
                        ratio_den = _ONE

                    if ratio_den > ZERO and ratio_num > ZERO:
                        cum_ratio = cum_ratio * (ratio_num / ratio_den)

                    from_prev_c = old_prev.close if old_prev is not None else ratio_num
                    to_prev_c = new_prev.close if new_prev is not None else ratio_den
                    old_exec_open = old_today.open if old_today is not None else from_prev_c
                    old_exec_close = old_today.close if old_today is not None else from_prev_c

                    roll_gap = q4(new_today.open - old_exec_open)
                    roll_gap_pct = (
                        q2((roll_gap / old_exec_open) * HUNDRED) if old_exec_open > ZERO else ZERO
                    )

                    roll_events.append(
                        RollEvent(
                            roll_date=d,
                            from_contract=from_contract.contract_id,
                            to_contract=to_contract.contract_id,
                            from_prev_close=q4(from_prev_c),
                            to_prev_close=q4(to_prev_c),
                            from_open=q4(old_exec_open),
                            to_open=q4(new_today.open),
                            from_close=q4(old_exec_close),
                            to_close=q4(new_today.close),
                            roll_gap=roll_gap,
                            roll_gap_pct=roll_gap_pct,
                            cum_ratio_after=q4(cum_ratio),
                            reason=roll_reason,
                        )
                    )

                    is_roll = True
                    roll_from_id = from_contract.contract_id
                    exit_old_open = q4(old_exec_open)
                    exit_old_close = q4(old_exec_close)
                    entry_new_open = q4(new_today.open)

                    cur_idx = target_idx
                    cur_contract = to_contract
                    cur_bm = to_bm
                    cur_bar = new_today
                    vol_cross_streak = 0

            if cur_bar is None:
                prev_date = d
                continue

            if not contracts_used or contracts_used[-1] != cur_contract.contract_id:
                contracts_used.append(cur_contract.contract_id)

            adj_o = max(Decimal("0.0001"), q4(cur_bar.open * cum_ratio))
            adj_h = max(Decimal("0.0001"), q4(cur_bar.high * cum_ratio))
            adj_l = max(Decimal("0.0001"), q4(cur_bar.low * cum_ratio))
            adj_c = max(Decimal("0.0001"), q4(cur_bar.close * cum_ratio))
            # Ensure OHLC consistency after rounding.
            adj_h = max(adj_h, adj_o, adj_c)
            adj_l = min(adj_l, adj_o, adj_c)

            stitched.append(
                ContinuousBar(
                    trade_date=d,
                    contract_id=cur_contract.contract_id,
                    raw_open=q4(cur_bar.open),
                    raw_high=q4(cur_bar.high),
                    raw_low=q4(cur_bar.low),
                    raw_close=q4(cur_bar.close),
                    volume=q4(cur_bar.volume),
                    adj_open=adj_o,
                    adj_high=adj_h,
                    adj_low=adj_l,
                    adj_close=adj_c,
                    cum_ratio=q4(cum_ratio),
                    is_roll_date=is_roll,
                    roll_from_contract=roll_from_id,
                    exit_old_open=exit_old_open,
                    exit_old_close=exit_old_close,
                    entry_new_open=entry_new_open,
                    roll_gap=roll_gap,
                    roll_reason=roll_reason if is_roll else None,
                )
            )

            # Update volume cross streak strictly AFTER bar `d` closes (used on `d+1`).
            if cur_idx < len(valid_contracts) - 1:
                nxt_bar = bar_maps[valid_contracts[cur_idx + 1].contract_id].get(d)
                if (
                    nxt_bar is not None
                    and cur_bar.volume > ZERO
                    and nxt_bar.volume > cur_bar.volume
                ):
                    vol_cross_streak += 1
                else:
                    vol_cross_streak = 0
            else:
                vol_cross_streak = 0

            prev_date = d

    return ContinuousSeriesBundle(
        symbol=norm_sym,
        asset_prefix=norm_sym.removesuffix("_CONT"),
        contracts_used=contracts_used,
        first_date=stitched[0].trade_date if stitched else "",
        last_date=stitched[-1].trade_date if stitched else "",
        roll_count=len(roll_events),
        bars=stitched,
        roll_events=roll_events,
    )


def continuous_dir(market_dir: Path) -> Path:
    """Return directory storing continuous futures metadata JSON bundles."""
    return market_dir / "continuous_futures"


def save_continuous_bundle(market_dir: Path, bundle: ContinuousSeriesBundle) -> Path:
    """Persist a ``ContinuousSeriesBundle`` atomically as UTF-8 JSON (no BOM)."""
    out_dir = continuous_dir(market_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{bundle.symbol}.json"
    tmp = out_dir / f".{bundle.symbol}.tmp.json"
    tmp.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(target)
    return target


def load_continuous_bundle(market_dir: Path, symbol: str) -> ContinuousSeriesBundle | None:
    """Load a persisted ``ContinuousSeriesBundle`` for ``symbol`` if present."""
    path = continuous_dir(market_dir) / f"{symbol.upper().strip()}.json"
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return ContinuousSeriesBundle.model_validate(raw)


def load_all_continuous_bundles(market_dir: Path) -> dict[str, ContinuousSeriesBundle]:
    """Load all persisted continuous futures bundles keyed by symbolic ticker."""
    out_dir = continuous_dir(market_dir)
    if not out_dir.is_dir():
        return {}
    bundles: dict[str, ContinuousSeriesBundle] = {}
    for sym in ALL_CONTINUOUS_TICKERS:
        b = load_continuous_bundle(market_dir, sym)
        if b is not None and b.bars:
            bundles[sym] = b
    return bundles


# ------------------------------------------------------------------ MOEX ISS Loader


def _parse_dec_or_none(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _extract_block(payload: dict[str, Any], name: str) -> list[dict[str, Any]]:
    block = payload.get(name)
    if not isinstance(block, dict):
        return []
    cols = block.get("columns")
    data = block.get("data")
    if not isinstance(cols, list) or not isinstance(data, list):
        return []
    return [dict(zip(cols, row, strict=False)) for row in data if isinstance(row, list)]


def _normalize_iss_root(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/iss"):
        return clean
    return f"{clean}/iss"


async def _fetch_contract_last_trade_date(
    client: httpx.AsyncClient,
    contract_id: str,
    base_url: str,
) -> str | None:
    url = f"{_normalize_iss_root(base_url)}/securities/{contract_id}.json"
    try:
        resp = await client.get(url, params={"iss.meta": "off"})
        if resp.status_code != 200:
            return None
        payload = resp.json()
        desc = payload.get("description")
        if not isinstance(desc, dict):
            return None
        for row in desc.get("data", []):
            if isinstance(row, list) and len(row) >= 3 and str(row[0]).upper() == "LSTDELDATE":
                val = str(row[2] or "").strip()
                if len(val) >= 10:
                    return val[:10]
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not fetch LSTDELDATE for %s: %s", contract_id, redact_secrets(str(exc)))
    return None


async def fetch_moex_contract_history(
    client: httpx.AsyncClient,
    contract_id: str,
    *,
    base_url: str = "https://iss.moex.com",
    from_date: str = "2021-10-01",
    till_date: str | None = None,
) -> FuturesContractData | None:
    """Fetch paginated MOEX ISS RFUD history for one futures contract (strict TLS)."""
    url = (
        f"{_normalize_iss_root(base_url)}/history/engines/futures/markets/forts"
        f"/boards/RFUD/securities/{contract_id}.json"
    )
    bars_by_date: dict[str, ContractBar] = {}
    start_idx = 0
    max_pages = 10

    for _ in range(max_pages):
        params: dict[str, str | int] = {
            "iss.meta": "off",
            "from": from_date,
            "start": start_idx,
        }
        if till_date:
            params["till"] = till_date
        try:
            resp = await client.get(url, params=params)
        except Exception as exc:  # noqa: BLE001
            logger.warning("MOEX ISS fetch error for %s: %s", contract_id, redact_secrets(str(exc)))
            return None
        if resp.status_code != 200:
            return None
        payload = resp.json()
        rows = _extract_block(payload, "history")
        if not rows:
            break
        for row in rows:
            td = str(row.get("TRADEDATE") or "").strip()[:10]
            if len(td) < 10:
                continue
            o = _parse_dec_or_none(row.get("OPEN"))
            h = _parse_dec_or_none(row.get("HIGH"))
            low_p = _parse_dec_or_none(row.get("LOW"))
            c = _parse_dec_or_none(row.get("CLOSE"))
            settle = _parse_dec_or_none(row.get("SETTLEPRICE"))
            if c is None or c <= ZERO:
                if settle is not None and settle > ZERO:
                    c = settle
                else:
                    continue
            if o is None or o <= ZERO:
                o = c
            if h is None or h <= ZERO:
                h = max(o, c)
            if low_p is None or low_p <= ZERO:
                low_p = min(o, c)
            vol = _parse_dec_or_none(row.get("VOLUME")) or ZERO
            oi = _parse_dec_or_none(row.get("OPENPOSITION")) or ZERO
            bars_by_date[td] = ContractBar(
                contract_id=contract_id,
                trade_date=td,
                open=q4(o),
                high=q4(max(h, o, c)),
                low=q4(min(low_p, o, c)),
                close=q4(c),
                volume=q4(max(ZERO, vol)),
                open_position=q4(max(ZERO, oi)),
            )

        cursor_rows = _extract_block(payload, "history.cursor")
        if cursor_rows:
            cur_index = int(cursor_rows[0].get("INDEX", start_idx))
            total = int(cursor_rows[0].get("TOTAL", 0))
            page_size = int(cursor_rows[0].get("PAGESIZE", len(rows)))
            if cur_index + page_size >= total or page_size <= 0:
                break
            start_idx = cur_index + page_size
        elif len(rows) < 100:
            break
        else:
            start_idx += len(rows)

    if not bars_by_date:
        return None

    sorted_bars = [bars_by_date[k] for k in sorted(bars_by_date)]
    last_td = await _fetch_contract_last_trade_date(client, contract_id, base_url)
    if not last_td:
        last_td = sorted_bars[-1].trade_date
    return FuturesContractData(
        contract_id=contract_id,
        last_trade_date=last_td,
        bars=sorted_bars,
    )


async def fetch_and_stitch_commodity_series(
    spec: CommoditySeriesSpec,
    *,
    base_url: str = "https://iss.moex.com",
    start_year: int = 2022,
    end_year: int = 2027,
    max_year_month: tuple[int, int] | None = (2027, 4),
    from_date: str = "2021-10-01",
    stitch_start_date: str = "2022-01-01",
    concurrency: int = 6,
    client: httpx.AsyncClient | None = None,
) -> ContinuousSeriesBundle:
    """Download all contracts for ``spec`` via strict-TLS MOEX ISS and stitch them."""
    codes = generate_contract_codes(
        spec.asset_prefix,
        start_year=start_year,
        end_year=end_year,
        monthly=spec.monthly,
        max_year_month=max_year_month,
    )
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _run_with_client(active_client: httpx.AsyncClient) -> list[FuturesContractData]:
        async def _one(code: str) -> FuturesContractData | None:
            async with sem:
                return await fetch_moex_contract_history(
                    active_client,
                    code,
                    base_url=base_url,
                    from_date=from_date,
                )

        raw = await asyncio.gather(*(_one(code) for code in codes))
        return [item for item in raw if item is not None and item.bars]

    if client is not None:
        loaded = await _run_with_client(client)
    else:
        ssl_ctx = create_ssl_context()
        async with httpx.AsyncClient(verify=ssl_ctx, timeout=25.0) as owned_client:
            loaded = await _run_with_client(owned_client)

    return stitch_continuous_futures(
        spec.symbol,
        loaded,
        min_roll_days_before_expiry=3,
        volume_cross_bars=2,
        start_date=stitch_start_date,
    )
