"""Stage 19A autonomous backend memory soak test (tracemalloc + RSS).

Runs 200 iterations of key hot paths without network calls:
1. OptionsChainService cache + MOEX ROPD payload parsing
2. options/pricing.py + options/strategy.py (Black-76, IV solver, payoff curve)
3. BotRunnerService.run_live_cycle() (in-memory SQLite + synthetic candles)
4. BasisCarryCollector + OptionsIvCollector writes + SQLite retention pruning
5. CopilotService._extract_order_intent parser

Prints ``initial -> mid -> final`` memory deltas (MiB) and top-5 tracemalloc sites.
"""

from __future__ import annotations

import asyncio
import gc
import sys
import tracemalloc
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psutil

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from src.ai.copilot import ParsedMentions, _extract_order_intent  # noqa: E402
from src.bots.basis_collector import BasisCarryCollector  # noqa: E402
from src.bots.runner import BotRunnerService  # noqa: E402
from src.db.bot_store import init_bot_db  # noqa: E402
from src.db.sqlite import (  # noqa: E402
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
    prune_telemetry_tables,
)
from src.domain.models import Candle, Timeframe  # noqa: E402
from src.options.chain_service import OptionsChainService  # noqa: E402
from src.options.iv_collector import OptionsIvCollector  # noqa: E402
from src.options.pricing import days_to_years, price_option, solve_implied_volatility  # noqa: E402
from src.options.strategy import OptionLeg, analyze_option_strategy  # noqa: E402


class _FakeMarketStore:
    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles

    def get_candles(self, _ticker: str, _tf: Timeframe, limit: int = 250) -> list[Candle]:
        return self._candles[-limit:]


def _build_synthetic_candles(count: int = 120) -> list[Candle]:
    base_ts = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    candles: list[Candle] = []
    px = Decimal("85000")
    for i in range(count):
        delta = Decimal("150") if i % 2 == 0 else Decimal("-120")
        o = px
        c = px + delta
        candles.append(
            Candle(
                ticker="Si",
                timeframe=Timeframe.D1,
                ts=base_ts + timedelta(days=i),
                open=o,
                high=max(o, c) + Decimal("200"),
                low=min(o, c) - Decimal("200"),
                close=c,
                volume=Decimal("1000"),
            )
        )
        px = c
    return candles


def _build_mock_ropd_payload(exp_iso: str) -> dict[str, Any]:
    sec_cols = [
        "SECID",
        "BOARDID",
        "SHORTNAME",
        "ASSETCODE",
        "OPTIONTYPE",
        "STRIKE",
        "CENTRALSTRIKE",
        "LASTTRADEDATE",
        "MINSTEP",
        "STEPPRICE",
        "PREVSETTLEPRICE",
        "SETTLEPRICE_CLR",
        "PREVOPENPOSITION",
        "UNDERLYINGASSET",
        "UNDERLYINGTYPE",
        "UNDERLYINGSETTLEPRICE",
        "IMNP",
        "IMBUY",
    ]
    md_cols = [
        "SECID",
        "BID",
        "OFFER",
        "LAST",
        "SETTLEPRICE",
        "VOLTODAY",
        "NUMTRADES",
        "OPENPOSITION",
        "UPDATETIME",
    ]
    sec_rows: list[list[Any]] = []
    md_rows: list[list[Any]] = []
    for k in (80000, 82500, 85000, 87500, 90000):
        for otype in ("C", "P"):
            secid = f"Si{k}{otype}6"
            sec_rows.append(
                [
                    secid,
                    "ROPD",
                    secid,
                    "Si",
                    otype,
                    k,
                    85000,
                    exp_iso,
                    1,
                    1,
                    2200,
                    2200,
                    500,
                    "SiH7",
                    "F",
                    85000,
                    12000,
                    2200,
                ]
            )
            md_rows.append([secid, 2100, 2300, 2200, 2200, 100, 15, 1200, "12:00:00"])
    return {
        "securities": {"columns": sec_cols, "data": sec_rows},
        "marketdata": {"columns": md_cols, "data": md_rows},
    }


async def run_soak(iterations: int = 200) -> int:
    engine = create_sqlite_engine(Path(":memory:"))
    init_sqlite_db(engine)
    init_bot_db(engine)
    session_factory = make_session_factory(engine)

    now_dt = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    exp_date = date(2027, 1, 21)
    payload = _build_mock_ropd_payload(exp_date.isoformat())

    chain_svc = OptionsChainService(
        ttl_sec=5.0,
        raw_payload_fetcher=lambda: payload,
        clock=lambda: now_dt,
    )
    iv_collector = OptionsIvCollector(session_factory, chain_svc, underlyings=("Si",))
    basis_collector = BasisCarryCollector(session_factory)
    store = _FakeMarketStore(_build_synthetic_candles(120))
    runner = BotRunnerService(
        session_factory=session_factory,
        market_store=store,
        quote_provider=lambda sym: {"last": "300.50" if sym == "SBERF" else "300.00"},
        basis_collector=basis_collector,
        iv_collector=iv_collector,
    )

    legs = [
        OptionLeg(
            option_type="CALL",
            side="BUY",
            strike=Decimal("85000"),
            expiry_date=exp_date,
            premium=Decimal("2200"),
            iv_pct=Decimal("25"),
            quantity=1,
            point_value=Decimal("1"),
        ),
        OptionLeg(
            option_type="CALL",
            side="SELL",
            strike=Decimal("90000"),
            expiry_date=exp_date,
            premium=Decimal("900"),
            iv_pct=Decimal("24"),
            quantity=1,
            point_value=Decimal("1"),
        ),
    ]

    proc = psutil.Process()

    async def _one_iter(i: int) -> None:
        ts = now_dt + timedelta(minutes=i)
        chain_svc.get_chain("Si")
        price_option(
            underlying_price=Decimal("85000"),
            strike=Decimal("87500"),
            time_to_expiry_years=days_to_years(30),
            volatility=Decimal("0.25"),
            option_type="CALL",
        )
        solve_implied_volatility(
            market_price=Decimal("2200"),
            underlying_price=Decimal("85000"),
            strike=Decimal("85000"),
            time_to_expiry_years=days_to_years(30),
            option_type="CALL",
        )
        analyze_option_strategy(
            underlying_price=Decimal("85000"),
            legs=legs,
            as_of_date=now_dt.date(),
        )
        await runner.run_live_cycle(closed_bar_only=True, now_utc=ts)
        basis_collector.collect_once(
            lambda sym: {"last": "300.50" if sym == "SBERF" else "300.00"},
            now_utc=ts,
        )
        iv_collector.collect_once(now_utc=ts)
        _extract_order_intent(
            "Разбери облигацию ОФЗ 26238. Стоит ли покупать 10 лотов?",
            ParsedMentions(),
            "SBER",
        )
        if i % 50 == 49:
            prune_telemetry_tables(
                session_factory,
                drift_days=30,
                drift_max_rows=500,
                basis_days=90,
                iv_days=90,
                now_utc=ts + timedelta(days=100),
            )

    # Warmup (JIT caches, SQLAlchemy statement cache, Pydantic schemas)
    for w in range(5):
        await _one_iter(w)

    gc.collect()
    tracemalloc.start()
    snap_init = tracemalloc.take_snapshot()
    py_init_mb = tracemalloc.get_traced_memory()[0] / (1024**2)
    rss_init_mb = proc.memory_info().rss / (1024**2)

    mid = iterations // 2
    py_mid_mb = py_init_mb
    rss_mid_mb = rss_init_mb
    for i in range(iterations):
        await _one_iter(i + 10)
        if i + 1 == mid:
            gc.collect()
            py_mid_mb = tracemalloc.get_traced_memory()[0] / (1024**2)
            rss_mid_mb = proc.memory_info().rss / (1024**2)

    gc.collect()
    snap_final = tracemalloc.take_snapshot()
    py_final_mb = tracemalloc.get_traced_memory()[0] / (1024**2)
    rss_final_mb = proc.memory_info().rss / (1024**2)

    top_stats = snap_final.compare_to(snap_init, "lineno")[:5]

    print(f"=== Stage 19A Backend Memory Soak ({iterations} iterations) ===")
    print(
        f"Python traced (MB): {py_init_mb:.2f} -> {py_mid_mb:.2f} -> {py_final_mb:.2f} "
        f"(delta={py_final_mb - py_init_mb:+.2f} MB)"
    )
    print(
        f"Process RSS  (MB): {rss_init_mb:.2f} -> {rss_mid_mb:.2f} -> {rss_final_mb:.2f} "
        f"(delta={rss_final_mb - rss_init_mb:+.2f} MB)"
    )
    print("Top-5 tracemalloc deltas:")
    for idx, stat in enumerate(top_stats, 1):
        print(f"  {idx}. {stat}")

    chain_svc.close()
    engine.dispose()
    tracemalloc.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_soak(200)))
