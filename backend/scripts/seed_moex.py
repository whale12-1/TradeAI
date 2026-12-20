"""Seed MOEX top-20 equities + IMOEX candles into DuckDB/Parquet storage."""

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
from src.domain.universe import ALL_UNIVERSE_TICKERS
from src.market_data.moex import MoexIssClient

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class TickerSeedResult:
    ticker: str
    rows_1d: int = 0
    rows_1h: int = 0
    last_close: str = "—"
    error: str | None = None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download MOEX ISS candles (3y 1d + 60d 1h) into Parquet.",
    )
    parser.add_argument(
        "--tickers",
        nargs="+",
        default=list(ALL_UNIVERSE_TICKERS),
        help="Optional subset of tickers to seed (defaults to MOEX top-20 + IMOEX).",
    )
    parser.add_argument(
        "--days-1d",
        type=int,
        default=365 * 3,
        help="History depth in days for 1d candles (default: 1095).",
    )
    parser.add_argument(
        "--days-1h",
        type=int,
        default=365,
        help="History depth in days for 1h candles (default: 365; pass 730 for 2y).",
    )
    parser.add_argument(
        "--skip-1d",
        action="store_true",
        help="Skip downloading 1d candles (useful when only refreshing long 1h history).",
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
        default=4,
        help="Maximum concurrent ticker requests to MOEX ISS (default: 4).",
    )
    return parser.parse_args(argv)


async def _fetch_ticker_pair(
    client: MoexIssClient,
    sem: asyncio.Semaphore,
    ticker: str,
    start_1d: datetime,
    start_1h: datetime,
    end_dt: datetime,
    *,
    fetch_1d: bool = True,
) -> tuple[str, list[Candle], list[Candle], str | None]:
    async with sem:
        try:
            if fetch_1d:
                candles_1d, candles_1h = await asyncio.gather(
                    client.fetch_candles(ticker, Timeframe.D1, start_1d.date(), end_dt.date()),
                    client.fetch_candles(ticker, Timeframe.H1, start_1h.date(), end_dt.date()),
                )
            else:
                candles_1d = []
                candles_1h = await client.fetch_candles(
                    ticker, Timeframe.H1, start_1h.date(), end_dt.date()
                )
            return ticker, candles_1d, candles_1h, None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to fetch %s: %s", ticker, exc)
            return ticker, [], [], str(exc)


async def seed_market_data(
    tickers: list[str],
    market_dir: Path,
    base_url: str,
    days_1d: int = 365 * 3,
    days_1h: int = 365,
    concurrency: int = 4,
    *,
    skip_1d: bool = False,
) -> int:
    """Fetch and persist 1d/1h MOEX candles, then print a benchmark summary table."""
    norm_tickers = list(dict.fromkeys(t.upper() for t in tickers if t.strip()))
    if not norm_tickers:
        print("No tickers specified.")
        return 1
    end_dt = datetime.now(UTC)
    start_1d = end_dt - timedelta(days=days_1d)
    start_1h = end_dt - timedelta(days=days_1h)

    store = MarketStore(market_dir)
    sem = asyncio.Semaphore(max(1, concurrency))
    all_1d: list[Candle] = []
    all_1h: list[Candle] = []
    results: dict[str, TickerSeedResult] = {}

    t_start = time.perf_counter()
    async with MoexIssClient(base_url=base_url) as client:
        meta_map = await client.fetch_security_metadata(norm_tickers)
        print(
            f"Seeding {len(norm_tickers)} tickers from {base_url} -> {market_dir} "
            f"(1d: {days_1d}d, 1h: {days_1h}d, metadata: {len(meta_map)})"
        )
        tasks = [
            _fetch_ticker_pair(
                client, sem, ticker, start_1d, start_1h, end_dt, fetch_1d=not skip_1d
            )
            for ticker in norm_tickers
        ]
        fetched = await asyncio.gather(*tasks)

    for ticker, c_1d, c_1h, err in fetched:
        last_close = format(c_1d[-1].close, "f") if c_1d else "—"
        results[ticker] = TickerSeedResult(
            ticker=ticker,
            rows_1d=len(c_1d),
            rows_1h=len(c_1h),
            last_close=last_close,
            error=err,
        )
        all_1d.extend(c_1d)
        all_1h.extend(c_1h)

    upserted_1d = store.upsert_candles(Timeframe.D1, all_1d) if all_1d else 0
    upserted_1h = store.upsert_candles(Timeframe.H1, all_1h) if all_1h else 0
    elapsed_sec = time.perf_counter() - t_start

    # Benchmark DuckDB reads.
    bench_ticker = "SBER" if "SBER" in norm_tickers else norm_tickers[0]
    t_candles = time.perf_counter()
    sample_candles = store.get_candles(bench_ticker, Timeframe.D1, limit=500)
    candles_ms = (time.perf_counter() - t_candles) * 1000.0

    t_quotes = time.perf_counter()
    sample_quotes = store.get_latest_quotes_from_store()
    quotes_ms = (time.perf_counter() - t_quotes) * 1000.0

    stats = store.get_stats()
    size_bytes_raw = stats.get("total_size_bytes", 0)
    if isinstance(size_bytes_raw, int) and not isinstance(size_bytes_raw, bool):
        size_kb = size_bytes_raw / 1024.0
    else:
        size_kb = 0.0

    print()
    print(f"{'TICKER':<8} {'1D ROWS':>8} {'1H ROWS':>8} {'LAST CLOSE':>12}  STATUS")
    print("-" * 58)
    for ticker in norm_tickers:
        row = results[ticker]
        if row.error is not None:
            status = f"ERR: {row.error}"
        elif row.rows_1d > 0 or row.rows_1h > 0:
            status = "OK"
        else:
            status = "EMPTY"
        print(f"{row.ticker:<8} {row.rows_1d:>8} {row.rows_1h:>8} {row.last_close:>12}  {status}")

    print("-" * 58)
    print(
        f"Upserted: 1d={upserted_1d}, 1h={upserted_1h} | "
        f"Stored total: {stats['total_rows']} rows ({stats['unique_tickers']} tickers, "
        f"{size_kb:.1f} KB) | Elapsed: {elapsed_sec:.2f}s"
    )
    print(
        f"Benchmark: get_candles({bench_ticker}, 1d, 500)={len(sample_candles)} rows in "
        f"{candles_ms:.2f} ms | get_latest_quotes()={len(sample_quotes)} quotes in "
        f"{quotes_ms:.2f} ms"
    )

    if upserted_1d == 0 and upserted_1h == 0:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _parse_args(argv)
    settings = Settings()
    market_dir = args.market_dir if args.market_dir is not None else settings.resolved_market_dir
    return asyncio.run(
        seed_market_data(
            tickers=args.tickers,
            market_dir=market_dir,
            base_url=settings.moex_base_url,
            days_1d=args.days_1d,
            days_1h=args.days_1h,
            concurrency=args.concurrency,
            skip_1d=args.skip_1d,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
