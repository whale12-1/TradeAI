"""Seed 1m intraday candles (MOEX top-20 + FORTS perpetuals) and FORTS 1d/1h history."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.core.config import Settings
from src.db.market_store import MarketStore
from src.domain.models import Candle, Timeframe
from src.domain.universe import FORTS_PERPETUAL_TICKERS, MOEX_TOP20_TICKERS
from src.market_data.moex import MoexIssClient

logger = logging.getLogger(__name__)

DEFAULT_INTRADAY_TICKERS: tuple[str, ...] = (*MOEX_TOP20_TICKERS, *FORTS_PERPETUAL_TICKERS)


@dataclass(slots=True)
class IntradaySeedRow:
    ticker: str
    is_forts: bool
    rows_1m: int = 0
    rows_1h: int = 0
    rows_1d: int = 0
    last_close: str = "—"
    error: str | None = None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download MOEX ISS 1m candles (top-20 + FORTS) and FORTS 1d/1h into Parquet.",
    )
    parser.add_argument(
        "--tickers",
        nargs="+",
        default=list(DEFAULT_INTRADAY_TICKERS),
        help="Optional subset of tickers to seed (defaults to MOEX top-20 + 4 FORTS perpetuals).",
    )
    parser.add_argument(
        "--days-1m",
        type=int,
        default=7,
        help="History depth in days for 1m candles (default: 7).",
    )
    parser.add_argument(
        "--days-1d",
        type=int,
        default=365 * 3,
        help="History depth in days for FORTS 1d candles (default: 1095).",
    )
    parser.add_argument(
        "--days-1h",
        type=int,
        default=60,
        help="History depth in days for FORTS 1h candles (default: 60).",
    )
    parser.add_argument(
        "--market-dir",
        type=Path,
        default=None,
        help="Override target market Parquet directory (defaults to Settings.resolved_market_dir).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Maximum concurrent ticker requests to MOEX ISS (default: 3).",
    )
    parser.add_argument(
        "--skip-forts-htf",
        action="store_true",
        help="Skip fetching 1d/1h candles for FORTS perpetuals.",
    )
    return parser.parse_args(argv)


async def _fetch_ticker_intraday(
    client: MoexIssClient,
    sem: asyncio.Semaphore,
    ticker: str,
    *,
    days_1m: int,
    days_1d: int,
    days_1h: int,
    end_dt: datetime,
    fetch_forts_htf: bool,
) -> tuple[str, list[Candle], list[Candle], list[Candle], str | None]:
    is_forts = ticker in FORTS_PERPETUAL_TICKERS
    async with sem:
        try:
            c_1m = await client.fetch_candles_1m(ticker, days=days_1m, end_date=end_dt.date())
            c_1d: list[Candle] = []
            c_1h: list[Candle] = []
            if is_forts and fetch_forts_htf:
                start_1d = (end_dt - timedelta(days=days_1d)).date()
                start_1h = (end_dt - timedelta(days=days_1h)).date()
                c_1d, c_1h = await asyncio.gather(
                    client.fetch_candles(ticker, Timeframe.D1, start_1d, end_dt.date()),
                    client.fetch_candles(ticker, Timeframe.H1, start_1h, end_dt.date()),
                )
            return ticker, c_1m, c_1h, c_1d, None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to fetch intraday candles for %s: %s", ticker, exc)
            return ticker, [], [], [], str(exc)


async def seed_intraday_data(
    tickers: list[str],
    market_dir: Path,
    base_url: str,
    *,
    days_1m: int = 7,
    days_1d: int = 365 * 3,
    days_1h: int = 60,
    concurrency: int = 3,
    fetch_forts_htf: bool = True,
) -> int:
    """Fetch and persist 1m MOEX/FORTS candles (plus FORTS 1d/1h), then print a summary."""
    norm_tickers = list(dict.fromkeys(t.upper().strip() for t in tickers if t.strip()))
    if not norm_tickers:
        print("No tickers specified.")
        return 1

    end_dt = datetime.now(UTC)
    store = MarketStore(market_dir)
    sem = asyncio.Semaphore(max(1, concurrency))
    all_1m: list[Candle] = []
    all_1h: list[Candle] = []
    all_1d: list[Candle] = []
    rows: dict[str, IntradaySeedRow] = {}

    t_start = time.perf_counter()
    print(
        f"Seeding intraday data for {len(norm_tickers)} tickers from {base_url} -> {market_dir} "
        f"(1m: {days_1m}d, FORTS 1h: {days_1h}d, FORTS 1d: {days_1d}d)"
    )
    async with MoexIssClient(base_url=base_url) as client:
        fetched = await asyncio.gather(
            *(
                _fetch_ticker_intraday(
                    client,
                    sem,
                    ticker,
                    days_1m=days_1m,
                    days_1d=days_1d,
                    days_1h=days_1h,
                    end_dt=end_dt,
                    fetch_forts_htf=fetch_forts_htf,
                )
                for ticker in norm_tickers
            )
        )

    forts_1m_total = 0
    forts_1h_total = 0
    forts_1d_total = 0
    for ticker, c_1m, c_1h, c_1d, err in fetched:
        is_forts = ticker in FORTS_PERPETUAL_TICKERS
        last_close = (
            format(c_1m[-1].close, "f") if c_1m else (format(c_1d[-1].close, "f") if c_1d else "—")
        )
        rows[ticker] = IntradaySeedRow(
            ticker=ticker,
            is_forts=is_forts,
            rows_1m=len(c_1m),
            rows_1h=len(c_1h),
            rows_1d=len(c_1d),
            last_close=last_close,
            error=err,
        )
        all_1m.extend(c_1m)
        all_1h.extend(c_1h)
        all_1d.extend(c_1d)
        if is_forts:
            forts_1m_total += len(c_1m)
            forts_1h_total += len(c_1h)
            forts_1d_total += len(c_1d)

    upserted_1m, new_1m = store.upsert_candles_1m(all_1m, max_days=30)
    upserted_1h = store.upsert_candles(Timeframe.H1, all_1h) if all_1h else 0
    upserted_1d = store.upsert_candles(Timeframe.D1, all_1d) if all_1d else 0
    elapsed_sec = time.perf_counter() - t_start

    stats_1m = store.get_candles_1m_stats()
    size_bytes_raw = stats_1m.get("size_bytes", 0)
    size_kb = (
        size_bytes_raw / 1024.0
        if isinstance(size_bytes_raw, int) and not isinstance(size_bytes_raw, bool)
        else 0.0
    )

    print()
    print(
        f"{'TICKER':<9} {'TYPE':<6} {'1M ROWS':>8} {'1H ROWS':>8} {'1D ROWS':>8} "
        f"{'LAST':>12}  STATUS"
    )
    print("-" * 70)
    for ticker in norm_tickers:
        row = rows[ticker]
        kind = "FORTS" if row.is_forts else "STOCK"
        if row.error is not None:
            status = f"ERR: {row.error}"
        elif row.rows_1m > 0 or row.rows_1h > 0 or row.rows_1d > 0:
            status = "OK"
        else:
            status = "EMPTY"
        print(
            f"{row.ticker:<9} {kind:<6} {row.rows_1m:>8} {row.rows_1h:>8} {row.rows_1d:>8} "
            f"{row.last_close:>12}  {status}"
        )

    print("-" * 70)
    print(
        f"Upserted 1m={upserted_1m} (new={new_1m}) | FORTS fetched: "
        f"1m={forts_1m_total}, 1h={forts_1h_total} (upserted={upserted_1h}), "
        f"1d={forts_1d_total} (upserted={upserted_1d})"
    )
    print(
        f"Stored 1m total: {stats_1m['total_rows']} rows across {stats_1m['unique_tickers']} "
        f"tickers ({size_kb:.1f} KB) | Elapsed: {elapsed_sec:.2f}s"
    )

    if upserted_1m == 0 and upserted_1h == 0 and upserted_1d == 0:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _parse_args(argv)
    settings = Settings()
    market_dir = args.market_dir if args.market_dir is not None else settings.resolved_market_dir
    return asyncio.run(
        seed_intraday_data(
            tickers=args.tickers,
            market_dir=market_dir,
            base_url=settings.moex_base_url,
            days_1m=args.days_1m,
            days_1d=args.days_1d,
            days_1h=args.days_1h,
            concurrency=args.concurrency,
            fetch_forts_htf=not args.skip_forts_htf,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
