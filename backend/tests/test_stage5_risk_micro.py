"""Stage 5 tests: microstructure, MOEX session guard, anti-tilt, FORTS short, intraday BT."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, text

from src.brokers.base import BrokerError, OrderRequest
from src.brokers.paper import PaperBrokerAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import (
    PaperTrade,
    RiskAuditEvent,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.backtest import BacktestRequest, run_backtest
from src.domain.microstructure import analyze_microstructure
from src.domain.models import (
    Candle,
    Orderbook,
    OrderbookLevel,
    OrderSide,
    PortfolioSummary,
    TapePrint,
    TickerMeta,
    Timeframe,
)
from src.domain.risk_engine import (
    OrderDiffRequest,
    RiskLimits,
    classify_moex_session,
    evaluate_order_diff,
)
from src.domain.universe import DEFAULT_TICKER_META
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffBlockedError, OrderDiffService


def _make_portfolio(
    *,
    cash_rub: str = "1000000.00",
    daily_pnl_rub: str = "0.00",
    daily_pnl_pct: str = "0.00",
) -> PortfolioSummary:
    cash = Decimal(cash_rub)
    return PortfolioSummary(
        broker_mode="paper",  # type: ignore[arg-type]
        account_id="test-paper",
        account_name="Test",
        cash_rub=cash,
        positions_value_rub=Decimal("0.00"),
        total_equity_rub=cash,
        daily_pnl_rub=Decimal(daily_pnl_rub),
        daily_pnl_pct=Decimal(daily_pnl_pct),
        unrealized_pnl_rub=Decimal("0.00"),
        commission_rate_pct=Decimal("0.05"),
        trading_halted=False,
        positions=[],
        updated_at=datetime.now(UTC),
    )


def _make_service(tmp_path: Path) -> tuple[MarketHub, OrderDiffService, object]:
    settings = Settings(
        data_dir=tmp_path / "data",
        market_dir=tmp_path / "data" / "market",
        sqlite_path=tmp_path / "data" / "state.db",
        session_token=None,
    )
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(base_url=settings.moex_base_url, timeout=1.0)
    vault = InMemoryVault()
    hub = MarketHub(
        settings=settings,
        session_factory=session_factory,
        market_store=store,
        moex_client=moex,
        vault=vault,
        allow_live_moex=False,
    )
    return hub, OrderDiffService(hub=hub, session_factory=session_factory), session_factory


def test_sqlite_legacy_risk_settings_migration_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    engine = create_sqlite_engine(db_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE risk_settings ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "trading_halted INTEGER NOT NULL DEFAULT 0, "
                "max_position_pct VARCHAR(40) NOT NULL DEFAULT '25.00', "
                "max_daily_loss_rub VARCHAR(40) NOT NULL DEFAULT '50000.00', "
                "updated_at DATETIME NOT NULL, "
                "reason TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE order_diffs ("
                "id VARCHAR(64) PRIMARY KEY, broker_mode VARCHAR(32) NOT NULL, "
                "source VARCHAR(32) NOT NULL, ticker VARCHAR(32) NOT NULL, "
                "side VARCHAR(8) NOT NULL, lots INTEGER NOT NULL, quantity INTEGER NOT NULL, "
                "lot_size INTEGER NOT NULL, entry_price VARCHAR(40) NOT NULL, "
                "status VARCHAR(24) NOT NULL, verdict VARCHAR(16) NOT NULL, "
                "before_after_json TEXT NOT NULL, checks_json TEXT NOT NULL, "
                "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE paper_trades ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, account_id VARCHAR(64) NOT NULL, "
                "ticker VARCHAR(32) NOT NULL, side VARCHAR(8) NOT NULL, "
                "quantity INTEGER NOT NULL, price VARCHAR(40) NOT NULL, "
                "commission_rub VARCHAR(40) NOT NULL, executed_at DATETIME NOT NULL)"
            )
        )

    init_sqlite_db(engine)
    init_sqlite_db(engine)  # second run must be idempotent

    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(risk_settings)")).fetchall()}
        trade_cols = {
            row[1] for row in conn.execute(text("PRAGMA table_info(paper_trades)")).fetchall()
        }
    for expected in (
        "max_trades_per_day",
        "cooldown_losses_trigger",
        "cooldown_minutes",
        "cooldown_until_utc",
        "stock_commission_pct",
        "futures_commission_pct",
        "block_overnight_warn",
    ):
        assert expected in cols
    assert "realized_pnl_rub" in trade_cols


def test_round_trip_friction_and_high_friction_ratio_warning() -> None:
    portfolio = _make_portfolio(cash_rub="1000000.00")
    limits = RiskLimits()

    # SBER lot_size=10, 10 lots = 100 shares @ 285.00 => notional = 28500.00
    # Stock commission = 0.05% => entry = 14.25, round-trip = 28.50
    # Spread = 0.50 => spread cost = 50.00 => total friction = 78.50
    # Tight take_profit = 286.00 => gross profit = 100.00 => friction = 78.50% (> 25% WARN)
    ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("284.00"),
            take_profit=Decimal("286.00"),
            lots=10,
        ),
        portfolio,
        limits,
        spread_abs=Decimal("0.50"),
    )
    assert ev.commission_rate_pct == Decimal("0.05")
    assert ev.commission_rub == Decimal("14.25")
    assert ev.round_trip_commission_rub == Decimal("28.50")
    assert ev.estimated_spread_cost_rub == Decimal("50.00")
    assert ev.total_friction_rub == Decimal("78.50")
    assert ev.friction_pct_of_target == Decimal("78.50")
    assert ev.verdict == "WARN"
    assert any(c.code == "HIGH_FRICTION_RATIO" and c.severity == "WARN" for c in ev.checks)

    # Without explicit spread_abs, falls back to notional * 0.0004 (11.40)
    ev_default_spread = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("270.00"),
            take_profit=Decimal("315.00"),
            lots=10,
        ),
        portfolio,
        limits,
    )
    assert ev_default_spread.estimated_spread_cost_rub == Decimal("11.40")
    assert ev_default_spread.total_friction_rub == Decimal("39.90")
    assert ev_default_spread.verdict == "OK"


def test_moex_all_six_sessions_and_session_guard_warnings() -> None:
    # Monday = 2026-12-14, Saturday = 2026-12-19 (MSK = UTC+3)
    cases = [
        (datetime(2026, 12, 14, 4, 0, tzinfo=UTC), "MORNING", True, True, 120),  # 07:00 MSK
        (datetime(2026, 12, 14, 7, 0, tzinfo=UTC), "MAIN", False, True, 530),  # 10:00 MSK
        (datetime(2026, 12, 14, 15, 30, tzinfo=UTC), "MAIN", False, True, 20),  # 18:30 MSK
        (datetime(2026, 12, 14, 15, 55, tzinfo=UTC), "CLOSING_AUCTION", True, True, 5),  # 18:55
        (datetime(2026, 12, 14, 17, 0, tzinfo=UTC), "EVENING", True, True, 230),  # 20:00 MSK
        (datetime(2026, 12, 14, 21, 0, tzinfo=UTC), "CLOSED", False, False, None),  # 00:00 MSK
        (datetime(2026, 12, 19, 8, 0, tzinfo=UTC), "WEEKEND", True, True, 480),  # Sat 11:00 MSK
        (datetime(2026, 12, 19, 17, 0, tzinfo=UTC), "CLOSED", False, False, None),  # Sat 20:00
    ]
    for ts, expected_session, expected_thin, expected_open, expected_mins in cases:
        st = classify_moex_session(ts)
        assert st.session == expected_session, f"{ts} -> {st}"
        assert st.is_thin is expected_thin
        assert st.is_open is expected_open
        assert st.minutes_to_close == expected_mins
        if expected_mins is not None and expected_mins <= 60:
            assert st.overnight_cash_hint is not None
            assert "TMON" in st.overnight_cash_hint or "LQDT" in st.overnight_cash_hint
        else:
            assert st.overnight_cash_hint is None

    portfolio = _make_portfolio(cash_rub="1000000.00")
    limits = RiskLimits(block_overnight_warn=True)

    # MARKET in EVENING triggers THIN_SESSION_MARKET WARN
    evening_ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            order_type="MARKET",
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("270.00"),
            lots=2,
        ),
        portfolio,
        limits,
        now_utc=datetime(2026, 12, 14, 17, 0, tzinfo=UTC),
    )
    assert any(c.code == "THIN_SESSION_MARKET" and c.severity == "WARN" for c in evening_ev.checks)

    # LIMIT in EVENING does NOT trigger THIN_SESSION_MARKET
    limit_ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            order_type="LIMIT",
            limit_price=Decimal("285.00"),
            stop_loss=Decimal("270.00"),
            lots=2,
        ),
        portfolio,
        limits,
        now_utc=datetime(2026, 12, 14, 17, 0, tzinfo=UTC),
    )
    assert not any(c.code == "THIN_SESSION_MARKET" for c in limit_ev.checks)

    # MAIN with < 30 min to close triggers OVERNIGHT_GAP_RISK
    late_main_ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            order_type="MARKET",
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("270.00"),
            lots=2,
        ),
        portfolio,
        limits,
        now_utc=datetime(2026, 12, 14, 15, 30, tzinfo=UTC),  # 18:30 MSK, 20 min left
    )
    assert any(c.code == "OVERNIGHT_GAP_RISK" and c.severity == "WARN" for c in late_main_ev.checks)


def test_max_trades_per_day_blocks_order() -> None:
    portfolio = _make_portfolio(cash_rub="1000000.00")
    limits = RiskLimits(max_trades_per_day=3)
    ev = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("270.00"),
            lots=1,
        ),
        portfolio,
        limits,
        trades_today_count=3,
    )
    assert ev.verdict == "BLOCK"
    assert any(c.code == "MAX_TRADES_PER_DAY" and c.severity == "BLOCK" for c in ev.checks)


@pytest.mark.asyncio
async def test_antitilt_cooldown_trigger_block_and_reset_audit(tmp_path: Path) -> None:
    _hub, service, session_factory = _make_service(tmp_path)
    t0 = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)  # Monday 11:00 MSK (MAIN)

    service.update_risk_settings(
        cooldown_losses_trigger=2, cooldown_minutes=15, max_trades_per_day=10
    )

    # Seed 1 losing closed trade in DB -> no cooldown yet
    with session_factory() as session:  # type: ignore[operator]
        session.add(
            PaperTrade(
                account_id="paper-default",
                ticker="SBER",
                side="sell",
                quantity=10,
                price=Decimal("280.00"),
                commission_rub=Decimal("1.40"),
                realized_pnl_rub=Decimal("-500.00"),
                executed_at=t0 - timedelta(minutes=5),
            )
        )
        session.add(
            PaperTrade(
                account_id="paper-default",
                ticker="SBER",
                side="sell",
                quantity=10,
                price=Decimal("279.00"),
                commission_rub=Decimal("1.40"),
                realized_pnl_rub=Decimal("-400.00"),
                executed_at=t0 - timedelta(minutes=2),
            )
        )
        session.commit()

    # Manually trigger via internal check (as approve_diff does on closing trade fill)
    with session_factory() as session:  # type: ignore[operator]
        triggered = service._maybe_trigger_cooldown(session, t0)
        session.commit()
    assert triggered is True

    st = service.get_session_status(now_utc=t0 + timedelta(minutes=1))
    assert st["cooldown_active"] is True
    assert st["consecutive_losses"] == 2
    assert st["cooldown_remaining_seconds"] == 14 * 60

    draft = await service.create_diff(
        {
            "ticker": "GAZP",
            "side": "buy",
            "entry_price": "138.50",
            "stop_loss": "130.00",
            "lots": 2,
        },
        now_utc=t0 + timedelta(minutes=1),
    )
    assert draft.verdict == "BLOCK"
    assert any(c.code == "ANTITILT_COOLDOWN" and c.severity == "BLOCK" for c in draft.checks)

    with pytest.raises(OrderDiffBlockedError):
        await service.approve_diff(draft.id, now_utc=t0 + timedelta(minutes=1))

    # Empty reason must be rejected
    with pytest.raises(ValueError):
        service.reset_cooldown("   ")

    limits_after = service.reset_cooldown(
        "Осознанный перерыв завершён", now_utc=t0 + timedelta(minutes=2)
    )
    assert limits_after.cooldown_until_utc is None

    with session_factory() as session:  # type: ignore[operator]
        events = (
            session.execute(select(RiskAuditEvent).order_by(RiskAuditEvent.id.asc()))
            .scalars()
            .all()
        )
    assert [e.event_type for e in events] == [
        "cooldown_triggered",
        "order_blocked",
        "cooldown_reset",
    ]
    assert events[-1].reason == "Осознанный перерыв завершён"


def test_microstructure_spread_imbalance_tape_and_wall_detection() -> None:
    now = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    ob = Orderbook(
        ticker="SBER",
        bids=[
            OrderbookLevel(price=Decimal("285.00"), quantity=10, total_rub=Decimal("28500.00")),
            OrderbookLevel(price=Decimal("284.90"), quantity=10, total_rub=Decimal("28490.00")),
            OrderbookLevel(
                price=Decimal("284.80"), quantity=50, total_rub=Decimal("142400.00")
            ),  # 5x wall
        ],
        asks=[
            OrderbookLevel(price=Decimal("285.20"), quantity=10, total_rub=Decimal("28520.00")),
            OrderbookLevel(price=Decimal("285.30"), quantity=10, total_rub=Decimal("28530.00")),
            OrderbookLevel(
                price=Decimal("285.40"), quantity=30, total_rub=Decimal("85620.00")
            ),  # 3x wall
        ],
        updated_at=now,
        source="test",
    )
    # 6 prints over 30 seconds => 12 prints/min; buy lots = 30, sell lots = 10 => 75.00%
    tape = [
        TapePrint(
            ts=now - timedelta(seconds=30),
            price=Decimal("285.00"),
            lots=10,
            side="BUY",
            notional_rub=Decimal("28500.00"),
        ),
        TapePrint(
            ts=now - timedelta(seconds=24),
            price=Decimal("285.10"),
            lots=10,
            side="BUY",
            notional_rub=Decimal("28510.00"),
        ),
        TapePrint(
            ts=now - timedelta(seconds=18),
            price=Decimal("285.00"),
            lots=5,
            side="SELL",
            notional_rub=Decimal("14250.00"),
        ),
        TapePrint(
            ts=now - timedelta(seconds=12),
            price=Decimal("285.20"),
            lots=10,
            side="BUY",
            notional_rub=Decimal("28520.00"),
        ),
        TapePrint(
            ts=now - timedelta(seconds=6),
            price=Decimal("285.10"),
            lots=5,
            side="SELL",
            notional_rub=Decimal("14255.00"),
        ),
        TapePrint(
            ts=now, price=Decimal("285.20"), lots=0, side="BUY", notional_rub=Decimal("0.00")
        ),
    ]
    snap = analyze_microstructure(ob, tape, wall_multiple=Decimal("2.8"))
    assert snap.ticker == "SBER"
    # mid = 285.10, spread = 0.20 => 0.20/285.10*10000 = 7.02 bps
    assert snap.spread_bps == Decimal("7.02")
    assert snap.bid_volume == 70
    assert snap.ask_volume == 50
    # imbalance = (70 - 50) / 120 = 0.1667
    assert snap.imbalance_ratio == Decimal("0.1667")
    assert snap.tape_buy_pressure_pct == Decimal("75.00")
    assert snap.tape_prints_per_min == Decimal("12.00")
    assert snap.median_level_volume == Decimal("10.00")
    assert len(snap.walls) == 2
    assert snap.walls[0].side == "BID"
    assert snap.walls[0].multiple_of_median == Decimal("5.00")
    assert snap.walls[1].side == "ASK"
    assert snap.walls[1].multiple_of_median == Decimal("3.00")


@pytest.mark.asyncio
async def test_paper_forts_short_open_close_commission_and_stock_short_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        DEFAULT_TICKER_META,
        "IMOEXF",
        TickerMeta(
            ticker="IMOEXF",
            name="Индекс МосБиржи (вечный)",
            sector="Индекс",
            lot_size=1,
            board="RFUD",
            engine="futures",
            market="forts",
            asset_class="futures",
            short_allowed=True,
            default_commission_pct=Decimal("0.01"),
        ),
    )
    engine = create_sqlite_engine(tmp_path / "paper.db")
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    paper = PaperBrokerAdapter(session_factory)

    # Stock with short_allowed=False MUST reject selling unowned shares
    with pytest.raises(BrokerError):
        await paper.place_order(
            OrderRequest(ticker="GAZP", side=OrderSide.SELL, lots=10, price=Decimal("138.50"))
        )

    # Stock buy uses 0.05% commission
    stock_res = await paper.place_order(
        OrderRequest(ticker="GAZP", side=OrderSide.BUY, lots=10, price=Decimal("100.00"))
    )
    # 10 lots * 10 = 100 shares * 100 = 10000.00; 0.05% = 5.00
    assert stock_res.commission_rub == Decimal("5.00")

    # FORTS perpetual short entry uses InstrumentSpec (IMOEXF: point_value=10, 3.00 RUB/contract)
    short_open = await paper.place_order(
        OrderRequest(ticker="IMOEXF", side=OrderSide.SELL, lots=10, price=Decimal("2850.00"))
    )
    # 10 contracts * 3.00 RUB/contract = 30.00 RUB
    assert short_open.commission_rub == Decimal("30.00")
    pf_mid = await paper.get_portfolio()
    imoexf_pos = next(p for p in pf_mid.positions if p.ticker == "IMOEXF")
    assert imoexf_pos.quantity == -10
    assert imoexf_pos.lots == -10

    # Cover short at lower price => positive realized P&L scaled by point_value=10
    short_cover = await paper.place_order(
        OrderRequest(ticker="IMOEXF", side=OrderSide.BUY, lots=10, price=Decimal("2800.00"))
    )
    assert short_cover.commission_rub == Decimal("30.00")
    pf_after = await paper.get_portfolio()
    assert not any(p.ticker == "IMOEXF" for p in pf_after.positions)

    pnls = paper.get_recent_realized_pnls(limit=5)
    # (2850 - 2800) * 10 * point_value(10) - 30.00 = 4970.00
    assert pnls[0] == Decimal("4970.00")


def _make_intraday_candles_for_two_days() -> list[Candle]:
    """Generate 2 MSK trading days of 5m candles with dips, ORB breakout, and RVOL spike."""
    candles: list[Candle] = []
    for day_offset in (0, 1):
        day_start = datetime(2026, 12, 14 + day_offset, 7, 0, tzinfo=UTC)  # 10:00 MSK
        for bar_idx in range(30):
            ts = day_start + timedelta(minutes=5 * bar_idx)
            # Opening 3 bars stay around 100..101
            if bar_idx < 3:
                o, h, low, c, v = "100.00", "101.00", "99.50", "100.50", "1000"
            elif bar_idx == 8:
                # Sharp volume dip far below VWAP -> triggers vwap_reversion
                o, h, low, c, v = "99.00", "99.50", "94.00", "94.50", "1500"
            elif bar_idx == 14:
                # Breakout above ORH (101) with high RVOL -> orb_breakout & rvol_momentum
                o, h, low, c, v = "100.50", "105.00", "100.50", "104.50", "5000"
            elif bar_idx >= 15:
                o, h, low, c, v = "104.50", "106.00", "104.00", "105.50", "1200"
            else:
                o, h, low, c, v = "100.00", "100.80", "99.50", "100.20", "1000"
            candles.append(
                Candle(
                    ticker="SBER",
                    timeframe=Timeframe.M5,
                    ts=ts,
                    open=Decimal(o),
                    high=Decimal(h),
                    low=Decimal(low),
                    close=Decimal(c),
                    volume=Decimal(v),
                )
            )
    return candles


def test_intraday_backtest_all_three_strategies_and_eod_flat() -> None:
    candles = _make_intraday_candles_for_two_days()

    for strategy in ("vwap_reversion", "orb_breakout", "rvol_momentum"):
        res = run_backtest(
            candles,
            BacktestRequest(
                ticker="SBER",
                strategy=strategy,
                timeframe=Timeframe.M5,
                eod_flat=True,
                commission_rate_pct=Decimal("0.05"),
                slippage_pct=Decimal("0.01"),
                stop_loss_pct=Decimal("10.00"),
                take_profit_pct=Decimal("20.00"),
            ),
            lot_size=10,
        )
        assert res.timeframe == "5m"
        assert res.eod_flat is True
        assert res.trades_count >= 1, f"{strategy} produced no trades"
        assert res.total_commission_rub > Decimal("0")
        assert res.total_commission_rub == sum(
            (t.commission_rub for t in res.trades), Decimal("0.00")
        )
        # Zero overnight positions: every trade enters and exits on the same MSK calendar day
        for trade in res.trades:
            assert trade.entry_date[:10] == trade.exit_date[:10], (
                f"{strategy} carried overnight position: {trade}"
            )
        if strategy in ("orb_breakout", "rvol_momentum"):
            assert res.eod_flat_exits >= 1
            assert any(t.exit_reason == "eod_flat" for t in res.trades)
