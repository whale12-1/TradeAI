"""Seed MOEX top-20 equities + IMOEX candles into DuckDB/Parquet storage."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.logging import redact_secrets
from src.db.market_store import MarketStore
from src.domain.models import BrokerMode, Candle, Timeframe
from src.domain.universe import (
    ALL_UNIVERSE_TICKERS,
    EXTENDED_FORTS_STAGE17A_TICKERS,
    LIQUID_BONDS_UNIVERSE_TICKERS,
    LIQUID_EQUITIES_STAGE17C_TICKERS,
    NEO_PERP_TICKERS,
)
from src.market_data.continuous_futures import (
    COMMODITY_SERIES_SPECS,
    GLOBAL_SERIES_SPECS,
    CommoditySeriesSpec,
    fetch_and_stitch_commodity_series,
    save_continuous_bundle,
)
from src.market_data.moex import MoexIssClient

logger = logging.getLogger(__name__)


class CandleProvider(Protocol):
    """Minimal read-only historical candle provider (implemented by ``TInvestAdapter``)."""

    async def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        only_complete: bool = True,
        rate_limit_delay_sec: float | None = None,
    ) -> list[Candle]: ...


@dataclass(slots=True)
class TickerSeedResult:
    ticker: str
    rows_1d: int = 0
    rows_1h: int = 0
    rows_15m: int = 0
    last_close: str = "—"
    source: str = "moex"
    error: str | None = None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download MOEX / T-Invest candles (up to 5y 1d + 3y 1h + 15m) into Parquet.",
    )
    parser.add_argument(
        "--tickers",
        nargs="+",
        default=None,
        help="Optional subset of tickers to seed (defaults to MOEX top-20 + FORTS + IMOEX).",
    )
    parser.add_argument(
        "--extended-forts",
        action="store_true",
        help=(
            "Seed the extended FORTS perpetual basket "
            "(IMOEXF, CNYRUBF, USDRUBF, GLDRUBF, EURRUBF, SBERF, GAZPF, BTCUSDF, "
            "ETHUSDF, SOLUSDF, AMDF, AMZNF, TSLAF, SP500F, RGBIF) "
            "with deeper defaults (5y 1d + 3y 1h)."
        ),
    )
    parser.add_argument(
        "--neo-assets",
        action="store_true",
        help=(
            "Seed SPBDMFUT neo-asset perpetuals (TSLAPERPA, NVDAPERPA, AMDPERPA, "
            "COINPERPA, AAPLPERPA, AMZNPERPA) with 1d, 1h, and 15m candles via T-Invest."
        ),
    )
    parser.add_argument(
        "--liquid-bonds",
        action="store_true",
        help=(
            "Seed liquid long OFZ-PD bonds (SU26238RMFS4, SU26243RMFS4, SU26244RMFS2, "
            "SU26246RMFS7, SU26247RMFS5, SU26248RMFS3) and money-market funds (LQDT, TMON) "
            "with up to 5y 1d history via T-Invest."
        ),
    )
    parser.add_argument(
        "--liquid-equities",
        action="store_true",
        help=(
            "Seed Stage 17C liquid TQBR blue-chips + preferred shares "
            "(SBER, SBERP, LKOH, GAZP, ROSN, NVTK, YDEX, T, GMKN, PLZL, MOEX, VTBR, "
            "TATN, TATNP, SNGS, SNGSP, NLMK, CHMF, MTSS, ALRS, PHOR) "
            "with up to 5y 1d history via T-Invest / MOEX ISS."
        ),
    )
    parser.add_argument(
        "--commodity-futures",
        action="store_true",
        help=(
            "Fetch dated FORTS commodity futures (BR, NG, CC monthly; SV, GD, PT, PD, CE "
            "quarterly) for 2022-2026 via strict-TLS MOEX ISS, stitch causally, and store "
            "BR/NG/SV/GD/PT/PD/CE/CC_CONT + roll metadata."
        ),
    )
    parser.add_argument(
        "--global-futures",
        action="store_true",
        help=(
            "Fetch Stage 18A global & macro dated FORTS futures "
            "(GLOBAL_EQUITY: SF/NA/HS/DX/N2; FX_G10: ED/JP/GU/UC; RU_MACRO: RB/MIX/RI/SI/CR) "
            "for 2022-2026 via strict-TLS MOEX ISS and store *_CONT + roll metadata."
        ),
    )
    parser.add_argument(
        "--days-1d",
        type=int,
        default=None,
        help="History depth in days for 1d candles (default: 1095, or 1825 with --extended-forts).",
    )
    parser.add_argument(
        "--days-1h",
        type=int,
        default=None,
        help="History depth in days for 1h candles (default: 365, or 1095 with --extended-forts).",
    )
    parser.add_argument(
        "--days-15m",
        type=int,
        default=None,
        help="History depth in days for 15m candles (default: 0, or 120 with --neo-assets).",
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
        help="Maximum concurrent ticker requests (default: 4).",
    )
    parser.add_argument(
        "--tinvest-token",
        type=str,
        default=None,
        help=(
            "Optional T-Invest API token for primary GetCandles history "
            "(defaults to TRADECURSOR_TINVEST_TOKEN or TINVEST_TOKEN env var)."
        ),
    )
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help=(
            "Use T-Invest sandbox endpoint (BrokerMode.TINVEST_SANDBOX). "
            "Auto-enabled when TRADECURSOR_DEFAULT_BROKER_MODE=tinvest_sandbox."
        ),
    )
    return parser.parse_args(argv)


def _load_dotenv_defaults(env_path: Path) -> bool:
    """Load key=value defaults from a local .env file without overriding process env vars."""
    if not env_path.is_file():
        return False
    loaded_any = False
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            continue
        clean_value = value.strip()
        if (
            len(clean_value) >= 2
            and clean_value[0] == clean_value[-1]
            and clean_value[0] in ("'", '"')
        ):
            clean_value = clean_value[1:-1]
        if clean_key not in os.environ:
            os.environ[clean_key] = clean_value
            loaded_any = True
    return loaded_any


async def _fetch_ticker_pair(
    moex_client: MoexIssClient,
    tinvest_client: CandleProvider | None,
    sem: asyncio.Semaphore,
    ticker: str,
    start_1d: datetime,
    start_1h: datetime,
    end_dt: datetime,
    *,
    fetch_1d: bool = True,
    start_15m: datetime | None = None,
) -> tuple[str, list[Candle], list[Candle], list[Candle], str, str | None]:
    async with sem:
        tinvest_err: str | None = None
        if tinvest_client is not None:
            try:
                candles_1d = (
                    await tinvest_client.get_candles(ticker, Timeframe.D1, start_1d, end_dt)
                    if fetch_1d
                    else []
                )
                candles_1h = await tinvest_client.get_candles(
                    ticker, Timeframe.H1, start_1h, end_dt
                )
                candles_15m = (
                    await tinvest_client.get_candles(ticker, Timeframe.M15, start_15m, end_dt)
                    if start_15m is not None
                    else []
                )
                if candles_1d or candles_1h or candles_15m:
                    return ticker, candles_1d, candles_1h, candles_15m, "tinvest", None
                tinvest_err = "T-Invest returned empty candle set"
            except Exception as exc:  # noqa: BLE001
                tinvest_err = redact_secrets(str(exc))
                logger.warning(
                    "T-Invest fetch failed for %s (%s); falling back to secure MOEX ISS",
                    ticker,
                    tinvest_err,
                )
        try:
            if fetch_1d:
                candles_1d, candles_1h = await asyncio.gather(
                    moex_client.fetch_candles(ticker, Timeframe.D1, start_1d.date(), end_dt.date()),
                    moex_client.fetch_candles(ticker, Timeframe.H1, start_1h.date(), end_dt.date()),
                )
            else:
                candles_1d = []
                candles_1h = await moex_client.fetch_candles(
                    ticker, Timeframe.H1, start_1h.date(), end_dt.date()
                )
            return ticker, candles_1d, candles_1h, [], "moex", None
        except Exception as exc:  # noqa: BLE001
            safe_err = redact_secrets(str(exc))
            if tinvest_err:
                safe_err = f"tinvest={tinvest_err}; moex={safe_err}"
            logger.warning("Failed to fetch %s: %s", ticker, safe_err)
            return ticker, [], [], [], "none", safe_err


async def seed_market_data(
    tickers: list[str],
    market_dir: Path,
    base_url: str,
    days_1d: int = 365 * 3,
    days_1h: int = 365,
    concurrency: int = 4,
    *,
    days_15m: int = 0,
    skip_1d: bool = False,
    tinvest_token: str | None = None,
    tinvest_mode: BrokerMode = BrokerMode.TINVEST_READONLY,
    tinvest_sandbox_url: str | None = None,
    tinvest_prod_url: str | None = None,
    tinvest_client: CandleProvider | None = None,
    moex_client: MoexIssClient | None = None,
) -> int:
    """Fetch and persist 1d/1h/15m candles via T-Invest (primary) or MOEX ISS (fallback)."""
    norm_tickers = list(dict.fromkeys(t.upper() for t in tickers if t.strip()))
    if not norm_tickers:
        print("No tickers specified.")
        return 1
    end_dt = datetime.now(UTC)
    start_1d = end_dt - timedelta(days=days_1d)
    start_1h = end_dt - timedelta(days=days_1h)
    start_15m = end_dt - timedelta(days=days_15m) if days_15m > 0 else None

    active_tinvest = tinvest_client
    if active_tinvest is None and tinvest_token and tinvest_token.strip():
        if tinvest_mode not in (BrokerMode.TINVEST_SANDBOX, BrokerMode.TINVEST_READONLY):
            raise ValueError(f"seed_moex supports only sandbox/readonly modes, got {tinvest_mode}")
        adapter_kwargs: dict[str, object] = {
            "token": tinvest_token.strip(),
            "mode": tinvest_mode,
        }
        if tinvest_sandbox_url:
            if not tinvest_sandbox_url.startswith("https://"):
                raise ValueError("tinvest_sandbox_url must use https://")
            adapter_kwargs["sandbox_url"] = tinvest_sandbox_url
        if tinvest_prod_url:
            if not tinvest_prod_url.startswith("https://"):
                raise ValueError("tinvest_prod_url must use https://")
            adapter_kwargs["prod_url"] = tinvest_prod_url
        active_tinvest = TInvestAdapter(**adapter_kwargs)  # type: ignore[arg-type]

    store = MarketStore(market_dir)
    sem = asyncio.Semaphore(max(1, concurrency))
    all_1d: list[Candle] = []
    all_1h: list[Candle] = []
    all_15m: list[Candle] = []
    results: dict[str, TickerSeedResult] = {}

    t_start = time.perf_counter()
    if moex_client is not None:
        tasks = [
            _fetch_ticker_pair(
                moex_client,
                active_tinvest,
                sem,
                ticker,
                start_1d,
                start_1h,
                end_dt,
                fetch_1d=not skip_1d,
                start_15m=start_15m,
            )
            for ticker in norm_tickers
        ]
        fetched = await asyncio.gather(*tasks)
    else:
        async with MoexIssClient(
            base_url=base_url,
            allow_insecure_http_fallback=False,
        ) as client:
            if active_tinvest is None:
                try:
                    meta_map = await client.fetch_security_metadata(norm_tickers)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "MOEX metadata fetch failed (%s); continuing with candle requests",
                        redact_secrets(str(exc)),
                    )
                    meta_map = {}
            else:
                meta_map = {}
            source_label = (
                f"T-Invest ({tinvest_mode.value}) + secure MOEX ISS"
                if active_tinvest is not None
                else base_url
            )
            print(
                f"Seeding {len(norm_tickers)} tickers from {source_label} -> {market_dir} "
                f"(1d: {days_1d}d, 1h: {days_1h}d, 15m: {days_15m}d, metadata: {len(meta_map)})"
            )
            tasks = [
                _fetch_ticker_pair(
                    client,
                    active_tinvest,
                    sem,
                    ticker,
                    start_1d,
                    start_1h,
                    end_dt,
                    fetch_1d=not skip_1d,
                    start_15m=start_15m,
                )
                for ticker in norm_tickers
            ]
            fetched = await asyncio.gather(*tasks)

    for ticker, c_1d, c_1h, c_15m, source, err in fetched:
        ref = c_1d or c_1h or c_15m
        last_close = format(ref[-1].close, "f") if ref else "—"
        results[ticker] = TickerSeedResult(
            ticker=ticker,
            rows_1d=len(c_1d),
            rows_1h=len(c_1h),
            rows_15m=len(c_15m),
            last_close=last_close,
            source=source,
            error=err,
        )
        all_1d.extend(c_1d)
        all_1h.extend(c_1h)
        all_15m.extend(c_15m)

    upserted_1d = store.upsert_candles(Timeframe.D1, all_1d) if all_1d else 0
    upserted_1h = store.upsert_candles(Timeframe.H1, all_1h) if all_1h else 0
    upserted_15m = store.upsert_candles(Timeframe.M15, all_15m) if all_15m else 0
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
    print(
        f"{'TICKER':<10} {'1D ROWS':>8} {'1H ROWS':>8} {'15M ROWS':>8} "
        f"{'LAST CLOSE':>12} {'SRC':<8} STATUS"
    )
    print("-" * 76)
    for ticker in norm_tickers:
        row = results[ticker]
        if row.error is not None:
            status = f"ERR: {row.error}"
        elif row.rows_1d > 0 or row.rows_1h > 0 or row.rows_15m > 0:
            status = "OK"
        else:
            status = "EMPTY"
        print(
            f"{row.ticker:<10} {row.rows_1d:>8} {row.rows_1h:>8} {row.rows_15m:>8} "
            f"{row.last_close:>12} {row.source:<8} {status}"
        )

    print("-" * 76)
    print(
        f"Upserted: 1d={upserted_1d}, 1h={upserted_1h}, 15m={upserted_15m} | "
        f"Stored total: {stats['total_rows']} rows ({stats['unique_tickers']} tickers, "
        f"{size_kb:.1f} KB) | Elapsed: {elapsed_sec:.2f}s"
    )
    print(
        f"Benchmark: get_candles({bench_ticker}, 1d, 500)={len(sample_candles)} rows in "
        f"{candles_ms:.2f} ms | get_latest_quotes()={len(sample_quotes)} quotes in "
        f"{quotes_ms:.2f} ms"
    )

    if upserted_1d == 0 and upserted_1h == 0 and upserted_15m == 0:
        return 1
    return 0


async def seed_commodity_futures(
    market_dir: Path,
    base_url: str = "https://iss.moex.com",
    *,
    start_year: int = 2022,
    end_year: int = 2027,
    concurrency: int = 6,
    specs: Mapping[str, CommoditySeriesSpec] | None = None,
) -> int:
    """Download, causally stitch, and save continuous FORTS futures series."""
    t_start = time.perf_counter()
    store = MarketStore(market_dir)
    all_candles: list[Candle] = []
    target_specs = specs if specs is not None else COMMODITY_SERIES_SPECS
    print()
    print(
        f"{'SYMBOL':<10} {'BARS':>6} {'CONTRACTS':>10} {'ROLLS':>6} "
        f"{'FIRST DATE':<11} {'LAST DATE':<11} {'LAST RAW':>10} {'LAST ADJ':>10}"
    )
    print("-" * 86)
    for spec in target_specs.values():
        bundle = await fetch_and_stitch_commodity_series(
            spec,
            base_url=base_url,
            start_year=start_year,
            end_year=end_year,
            concurrency=concurrency,
        )
        if not bundle.bars:
            print(f"{spec.symbol:<10} {'0':>6} {'0':>10} {'0':>6} EMPTY")
            continue
        save_continuous_bundle(market_dir, bundle)
        candles = bundle.to_adjusted_candles()
        all_candles.extend(candles)
        last_bar = bundle.bars[-1]
        print(
            f"{bundle.symbol:<10} {len(bundle.bars):>6} {len(bundle.contracts_used):>10} "
            f"{bundle.roll_count:>6} {bundle.first_date:<11} {bundle.last_date:<11} "
            f"{last_bar.raw_close:>10} {last_bar.adj_close:>10}"
        )
    upserted = store.upsert_candles(Timeframe.D1, all_candles) if all_candles else 0
    elapsed = time.perf_counter() - t_start
    print("-" * 86)
    print(f"Upserted 1d continuous candles: {upserted} | Elapsed: {elapsed:.2f}s")
    return 0 if upserted > 0 else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    _load_dotenv_defaults(Path(__file__).resolve().parents[1] / ".env")
    args = _parse_args(argv)
    settings = Settings()
    market_dir = args.market_dir if args.market_dir is not None else settings.resolved_market_dir
    if args.commodity_futures:
        return asyncio.run(
            seed_commodity_futures(
                market_dir=market_dir,
                base_url=settings.moex_base_url,
                concurrency=max(1, args.concurrency),
            )
        )
    if args.global_futures:
        return asyncio.run(
            seed_commodity_futures(
                market_dir=market_dir,
                base_url=settings.moex_base_url,
                concurrency=max(1, args.concurrency),
                specs=GLOBAL_SERIES_SPECS,
            )
        )
    if args.tickers:
        tickers = list(args.tickers)
    elif args.neo_assets and args.extended_forts:
        tickers = list(EXTENDED_FORTS_STAGE17A_TICKERS) + list(NEO_PERP_TICKERS)
    elif args.neo_assets:
        tickers = list(NEO_PERP_TICKERS)
    elif args.extended_forts:
        tickers = list(EXTENDED_FORTS_STAGE17A_TICKERS)
    elif args.liquid_bonds:
        tickers = list(LIQUID_BONDS_UNIVERSE_TICKERS)
    elif args.liquid_equities:
        tickers = list(LIQUID_EQUITIES_STAGE17C_TICKERS)
    else:
        tickers = list(ALL_UNIVERSE_TICKERS)
    days_1d = (
        args.days_1d
        if args.days_1d is not None
        else (
            1825
            if (args.extended_forts or args.liquid_bonds or args.liquid_equities)
            else (365 if args.neo_assets else 1095)
        )
    )
    days_1h = (
        args.days_1h
        if args.days_1h is not None
        else (
            1095
            if args.extended_forts
            else (
                180
                if args.neo_assets
                else (60 if (args.liquid_bonds or args.liquid_equities) else 365)
            )
        )
    )
    days_15m = args.days_15m if args.days_15m is not None else (120 if args.neo_assets else 0)
    tinvest_token = (
        args.tinvest_token
        or os.environ.get("TRADECURSOR_TINVEST_TOKEN")
        or os.environ.get("TINVEST_TOKEN")
    )
    use_sandbox = bool(
        args.sandbox
        or settings.default_broker_mode.strip().lower() == BrokerMode.TINVEST_SANDBOX.value
    )
    tinvest_mode = BrokerMode.TINVEST_SANDBOX if use_sandbox else BrokerMode.TINVEST_READONLY
    return asyncio.run(
        seed_market_data(
            tickers=tickers,
            market_dir=market_dir,
            base_url=settings.moex_base_url,
            days_1d=days_1d,
            days_1h=days_1h,
            days_15m=days_15m,
            concurrency=args.concurrency,
            skip_1d=args.skip_1d,
            tinvest_token=tinvest_token,
            tinvest_mode=tinvest_mode,
            tinvest_sandbox_url=settings.tinvest_sandbox_url,
            tinvest_prod_url=settings.tinvest_prod_url,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
