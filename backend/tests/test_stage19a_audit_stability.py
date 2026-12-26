"""Stage 19A regression tests: retention pruning, bounded caches, locks, isolation & edge cases."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.api.routers.options import create_options_router
from src.bots.basis_collector import BasisCarryCollector
from src.bots.runner import BotRunnerService
from src.bots.runner_exits import manage_open_position_live
from src.core.hardware import get_process_rss_mb
from src.db.bot_store import (
    BotConfigRecord,
    BotDriftEventRecord,
    BotStateRecord,
    OptionIvSnapshotRecord,
    PerpetualBasisSnapshotRecord,
    init_bot_db,
)
from src.db.sqlite import (
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
    prune_telemetry_tables,
)
from src.domain.models import BrokerMode, Candle, PortfolioSummary, Timeframe
from src.options.chain_service import OptionsChainService, _compute_surface_metrics
from src.options.iv_collector import OptionsIvCollector
from src.options.pricing import price_option
from src.options.strategy import OptionLeg, _detect_uncovered_short, analyze_option_strategy
from src.services.hardware import HardwareTelemetryService
from src.services.market_hub import _MAX_TICKER_CACHE_SIZE, _bounded_set


def _make_memory_sf() -> tuple[Engine, sessionmaker[Session]]:
    engine = create_sqlite_engine(Path(":memory:"))
    init_sqlite_db(engine)
    init_bot_db(engine)
    return engine, make_session_factory(engine)


def test_sqlite_retention_pruning_enforces_age_and_row_cap() -> None:
    engine, sf = _make_memory_sf()
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    old_drift = now - timedelta(days=45)
    fresh_drift = now - timedelta(days=5)
    old_snap = now - timedelta(days=120)
    fresh_snap = now - timedelta(days=10)

    with sf() as session:
        session.add_all(
            [
                BotDriftEventRecord(
                    bot_id="b1",
                    event_type="INFO",
                    reason_ru="old",
                    created_at=old_drift,
                ),
                BotDriftEventRecord(
                    bot_id="b1",
                    event_type="INFO",
                    reason_ru="fresh-1",
                    created_at=fresh_drift,
                ),
                BotDriftEventRecord(
                    bot_id="b1",
                    event_type="INFO",
                    reason_ru="fresh-2",
                    created_at=fresh_drift + timedelta(minutes=1),
                ),
                BotDriftEventRecord(
                    bot_id="b1",
                    event_type="INFO",
                    reason_ru="fresh-3",
                    created_at=fresh_drift + timedelta(minutes=2),
                ),
                PerpetualBasisSnapshotRecord(
                    ts_utc=old_snap,
                    perp_ticker="SBERF",
                    spot_ticker="SBER",
                    perp_price=Decimal("301"),
                    spot_price=Decimal("300"),
                    basis_pct=Decimal("0.3333"),
                    annualized_basis_pct=Decimal("4.05"),
                ),
                PerpetualBasisSnapshotRecord(
                    ts_utc=fresh_snap,
                    perp_ticker="SBERF",
                    spot_ticker="SBER",
                    perp_price=Decimal("301"),
                    spot_price=Decimal("300"),
                    basis_pct=Decimal("0.3333"),
                    annualized_basis_pct=Decimal("4.05"),
                ),
                OptionIvSnapshotRecord(
                    ts_utc=old_snap,
                    underlying="Si",
                    expiry_date="2027-01-21",
                    dte=30,
                    underlying_price=Decimal("85000"),
                    atm_iv_pct=Decimal("25.00"),
                    iv_regime="NORMAL",
                ),
                OptionIvSnapshotRecord(
                    ts_utc=fresh_snap,
                    underlying="Si",
                    expiry_date="2027-01-21",
                    dte=30,
                    underlying_price=Decimal("85000"),
                    atm_iv_pct=Decimal("25.00"),
                    iv_regime="NORMAL",
                ),
            ]
        )
        session.commit()

    stats = prune_telemetry_tables(
        sf,
        drift_days=30,
        drift_max_rows=2,
        basis_days=90,
        iv_days=90,
        now_utc=now,
    )
    assert stats["bot_drift_events_deleted"] == 2  # 1 old + 1 excess over cap=2
    assert stats["perpetual_basis_snapshots_deleted"] == 1
    assert stats["option_iv_snapshots_deleted"] == 1

    # Idempotent second pass deletes nothing
    stats2 = prune_telemetry_tables(
        sf,
        drift_days=30,
        drift_max_rows=2,
        basis_days=90,
        iv_days=90,
        now_utc=now,
    )
    assert stats2 == {
        "bot_drift_events_deleted": 0,
        "perpetual_basis_snapshots_deleted": 0,
        "option_iv_snapshots_deleted": 0,
        "notifications_deleted": 0,
        "quant_research_runs_deleted": 0,
        "broker_transactions_deleted": 0,
        "news_stories_deleted": 0,
        "notification_inbox_deleted": 0,
    }
    engine.dispose()


def test_bounded_dict_evicts_oldest_at_max_size() -> None:
    cache: dict[str, int] = {}
    for i in range(_MAX_TICKER_CACHE_SIZE + 25):
        _bounded_set(cache, f"T{i}", i)
    assert len(cache) == _MAX_TICKER_CACHE_SIZE
    assert "T0" not in cache
    assert f"T{_MAX_TICKER_CACHE_SIZE + 24}" in cache


def test_hardware_telemetry_includes_process_rss_mb() -> None:
    rss = get_process_rss_mb()
    assert rss is not None and rss > 0
    svc = HardwareTelemetryService()
    snap = svc.get_cached_sync()
    assert snap.process_rss_mb is not None and snap.process_rss_mb > 0


def test_bot_runner_cycle_lock_prevents_overlap_and_isolates_failures() -> None:
    engine, sf = _make_memory_sf()
    base_ts = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    candles = [
        Candle(
            ticker="SBER",
            timeframe=Timeframe.D1,
            ts=base_ts + timedelta(days=i),
            open=Decimal("300"),
            high=Decimal("305"),
            low=Decimal("295"),
            close=Decimal("302"),
            volume=Decimal("1000"),
        )
        for i in range(10)
    ]

    class _Store:
        def get_candles(self, _ticker: str, _tf: Timeframe, limit: int = 250) -> list[Candle]:
            return candles[-limit:]

    runner = BotRunnerService(
        session_factory=sf,
        market_store=_Store(),
        basis_collector=BasisCarryCollector(sf),
        iv_collector=OptionsIvCollector(
            sf,
            OptionsChainService(raw_payload_fetcher=lambda: {}),
        ),
    )

    with sf() as session:
        b_fail = session.get(BotStateRecord, "volatility_squeeze")
        b_ok = session.get(BotStateRecord, "donchian_breakout")
        assert b_fail is not None and b_ok is not None
        b_fail.mode = "SHADOW"
        b_ok.mode = "SHADOW"
        session.add(
            BotConfigRecord(
                bot_id="volatility_squeeze",
                strategy_id="volatility_squeeze",
                ticker="SBER",
                timeframe="1d",
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=10,
                commission_pct=Decimal("0.05"),
                tickers_json='["SBER"]',
            )
        )
        session.add(
            BotConfigRecord(
                bot_id="donchian_breakout",
                strategy_id="donchian_breakout",
                ticker="SBER",
                timeframe="1d",
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("2.0"),
                time_exit_bars=10,
                commission_pct=Decimal("0.05"),
                tickers_json='["SBER"]',
            )
        )
        session.commit()

    # Check bounded caches
    for i in range(5200):
        runner._remember_signal_key(f"k-{i}")
    assert len(runner._seen_signal_keys) == 5000

    # Check daily ML model eviction
    runner._store_ml_model_cached(
        ("b", "s", "SBER", "2026-12-20"), object(), current_day="2026-12-20"
    )
    runner._store_ml_model_cached(
        ("b", "s", "SBER", "2026-12-21"), object(), current_day="2026-12-21"
    )
    assert all(k[3] == "2026-12-21" for k in runner._ml_daily_cache)

    async def _run() -> None:
        active_now = 0
        max_concurrent = 0
        orig = runner._run_single_bot_cycle

        async def _instrumented(**kwargs: Any) -> list[dict[str, Any]]:
            nonlocal active_now, max_concurrent
            active_now += 1
            max_concurrent = max(max_concurrent, active_now)
            await asyncio.sleep(0.01)
            try:
                if kwargs["bot_id"] == "volatility_squeeze":
                    raise RuntimeError("boom isolated")
                return await orig(**kwargs)
            finally:
                active_now -= 1

        runner._run_single_bot_cycle = _instrumented  # type: ignore[method-assign]
        await asyncio.gather(
            runner.run_live_cycle(now_utc=base_ts + timedelta(days=20)),
            runner.run_live_cycle(now_utc=base_ts + timedelta(days=20)),
        )
        assert max_concurrent == 1
        assert "volatility_squeeze" in runner._last_bot_errors
        assert "donchian_breakout" not in runner._last_bot_errors

    asyncio.run(_run())
    engine.dispose()


def test_manage_open_position_ignores_zero_lots_and_corrupt_decimal() -> None:
    calls: list[str] = []

    class _DummyRunner:
        def _is_live_broker_mode(self) -> bool:
            return False

        def _is_readonly_broker_mode(self) -> bool:
            return False

        async def _submit_reduce_only_close(self, **kwargs: Any) -> bool:
            calls.append(str(kwargs.get("lots")))
            return True

    class _Ctx:
        ticker = "SBER"
        ts = datetime(2026, 12, 21, 20, 45, tzinfo=UTC)  # 23:45 MSK
        atr = Decimal("5")

        class bar:
            close = Decimal("300")
            high = Decimal("302")
            low = Decimal("298")

    cfg = BotConfigRecord(
        bot_id="b1",
        strategy_id="volatility_squeeze",
        ticker="SBER",
        timeframe="1d",
        tp_atr_mult=Decimal("3"),
        sl_atr_mult=Decimal("2"),
        time_exit_bars=10,
        commission_pct=Decimal("0.05"),
        force_eod_flat=True,
    )

    asyncio.run(
        manage_open_position_live(
            _DummyRunner(),
            bot_id="b1",
            cfg_row=cfg,
            pos_data={"ticker": "SBER", "lots": 0, "entry_price": "300", "stop_loss": "295"},
            last_ctx=_Ctx(),  # type: ignore[arg-type]
            effective_now=datetime(2026, 12, 21, 20, 45, tzinfo=UTC),
        )
    )
    asyncio.run(
        manage_open_position_live(
            _DummyRunner(),
            bot_id="b1",
            cfg_row=cfg,
            pos_data={"ticker": "SBER", "lots": 2, "entry_price": "NaN", "stop_loss": "295"},
            last_ctx=_Ctx(),  # type: ignore[arg-type]
            effective_now=datetime(2026, 12, 21, 20, 45, tzinfo=UTC),
        )
    )
    assert calls == []


def test_options_edge_cases_and_preview_risk_live_hub_contract() -> None:
    # 1. DTE == 0 (T == 0) returns exact intrinsic value with zero NaN
    res = price_option(
        underlying_price=Decimal("85000"),
        strike=Decimal("84000"),
        time_to_expiry_years=Decimal("0"),
        volatility=Decimal("0.30"),
        option_type="CALL",
    )
    assert res.theoretical_price == Decimal("1000.0000")
    assert res.greeks.gamma == Decimal("0.000000")

    # 2. call_oi == 0 returns put_call_oi_ratio=None; extreme IV filtered out of smile
    atm_iv, skew, pcr, smile = _compute_surface_metrics(
        [
            {
                "strike": "85000",
                "call": {"iv_pct": "650.00", "delta": "0.50", "oi": 0},
                "put": {"iv_pct": "0.05", "delta": "-0.50", "oi": 100},
            }
        ],
        underlying_price=Decimal("85000"),
        central_strike=Decimal("85000"),
    )
    assert pcr is None
    assert atm_iv is None
    assert skew is None
    assert smile == []

    # 3. Mismatched point_value or earlier expiry does NOT cover short option
    short_leg = OptionLeg(
        option_type="CALL",
        side="SELL",
        strike=Decimal("86000"),
        expiry_date=date(2027, 2, 18),
        premium=Decimal("1000"),
        iv_pct=Decimal("25"),
        quantity=1,
        point_value=Decimal("10"),
    )
    smaller_long = OptionLeg(
        option_type="CALL",
        side="BUY",
        strike=Decimal("88000"),
        expiry_date=date(2027, 2, 18),
        premium=Decimal("500"),
        iv_pct=Decimal("25"),
        quantity=1,
        point_value=Decimal("1"),
    )
    earlier_long = OptionLeg(
        option_type="CALL",
        side="BUY",
        strike=Decimal("88000"),
        expiry_date=date(2027, 1, 21),
        premium=Decimal("500"),
        iv_pct=Decimal("25"),
        quantity=1,
        point_value=Decimal("10"),
    )
    assert _detect_uncovered_short([short_leg, smaller_long], None) is True
    assert _detect_uncovered_short([short_leg, earlier_long], None) is True

    # 4. preview-risk uses hub.active_mode, hub.get_portfolio(), and fails closed on kill switch
    class _BrokenOrderSvc:
        def get_risk_settings(self) -> Any:
            raise RuntimeError("sqlite unavailable")

    class _FakeHub:
        active_mode = BrokerMode.TINVEST_LIVE

        def is_trading_halted(self) -> bool:
            return False

        async def get_portfolio(self) -> PortfolioSummary:
            return PortfolioSummary(
                broker_mode=BrokerMode.TINVEST_LIVE,
                account_id="acc1",
                account_name="Live",
                cash_rub=Decimal("50000"),
                positions_value_rub=Decimal("0"),
                total_equity_rub=Decimal("50000"),
                daily_pnl_rub=Decimal("0"),
                daily_pnl_pct=Decimal("0"),
                unrealized_pnl_rub=Decimal("0"),
                updated_at=datetime(2026, 12, 21, 12, 0, tzinfo=UTC),
            )

    app = FastAPI()
    app.include_router(
        create_options_router(
            OptionsChainService(raw_payload_fetcher=lambda: {}),
            order_service=_BrokenOrderSvc(),
            market_hub=_FakeHub(),
        )
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/options/strategy/preview-risk",
        json={
            "underlying_price": "85000",
            "legs": [
                {
                    "option_type": "CALL",
                    "side": "SELL",
                    "strike": "86000",
                    "expiry_date": "2027-02-18",
                    "premium": "1000",
                    "iv_pct": "25",
                    "quantity": 1,
                    "point_value": "1",
                }
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "BLOCK"
    assert body["execution_blocked"] is True
    codes = {c["code"] for c in body["checks"]}
    assert "KILL_SWITCH_ACTIVE" in codes
    assert "AI_TO_MONEY_WALL" in codes
    assert "UNCOVERED_SHORT_RISK" in codes

    # 5. Null decimal input returns 422 instead of AssertionError 500
    with pytest.raises(ValueError):
        analyze_option_strategy(
            underlying_price=Decimal("85000"),
            legs=[],
            as_of_date=date(2026, 12, 21),
            iv_shift_pct=None,  # type: ignore[arg-type]
        )
