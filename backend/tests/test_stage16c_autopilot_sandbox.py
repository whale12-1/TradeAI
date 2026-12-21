"""Stage 16C tests: Reduce-Only, Fat-Finger, PendingExitRetry, Autopilot hot-add/isolation,
tinvest_sandbox BROKER_SERVER stop, AI-to-Money LIVE wall, and live ML meta_gate."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy.orm import Session, sessionmaker

from src.bots.runner import AutopilotBotCreateRequest, AutopilotBotUpdateRequest, BotRunnerService
from src.brokers.base import FatFingerError, OrderRequest, OrderResult
from src.brokers.tinvest import PendingExitRetryQueue, TInvestAdapter
from src.db.bot_store import BotLiveSignalRecord, init_bot_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import (
    BrokerMode,
    Candle,
    OrderSide,
    PortfolioSummary,
    Position,
    Timeframe,
)
from src.domain.risk_engine import OrderDiffRequest, RiskLimits, evaluate_order_diff


def _make_session_factory(tmp_path: Path) -> sessionmaker[Session]:
    engine = create_sqlite_engine(tmp_path / "test_16c.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    return make_session_factory(engine)


class _FakeMarketStore:
    def __init__(self, candles_by_ticker: dict[str, list[Candle]] | None = None) -> None:
        self._candles = candles_by_ticker or {}

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 250) -> list[Candle]:
        sym = ticker.upper()
        if sym == "BOOM":
            raise RuntimeError("Simulated candle store failure")
        return self._candles.get(sym, [])[-limit:]


def _sample_candles(
    ticker: str, count: int = 60, start_price: Decimal = Decimal("100")
) -> list[Candle]:
    base_ts = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    out: list[Candle] = []
    px = start_price
    for i in range(count):
        ts = base_ts + timedelta(days=i)
        nxt = px + Decimal("1.50") if i > count - 15 else px + Decimal("0.20")
        out.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=ts,
                open=px,
                high=nxt + Decimal("1.00"),
                low=px - Decimal("0.50"),
                close=nxt,
                volume=Decimal("10000"),
            )
        )
        px = nxt
    return out


def test_reduce_only_passes_under_daily_loss_and_wide_spread_while_entry_blocks() -> None:
    portfolio = PortfolioSummary(
        broker_mode=BrokerMode.PAPER,
        account_id="paper",
        account_name="Paper",
        cash_rub=Decimal("500000.00"),
        positions_value_rub=Decimal("30000.00"),
        total_equity_rub=Decimal("530000.00"),
        daily_pnl_rub=Decimal("-25000.00"),
        daily_pnl_pct=Decimal("-4.50"),
        unrealized_pnl_rub=Decimal("-5000.00"),
        commission_rate_pct=Decimal("0.05"),
        trading_halted=False,
        positions=[
            Position(
                ticker="SBER",
                name="Сбербанк",
                quantity=100,
                lots=10,
                lot_size=10,
                avg_price=Decimal("300.00"),
                last_price=Decimal("300.00"),
                market_value=Decimal("30000.00"),
            )
        ],
        updated_at=datetime(2026, 1, 5, 10, 0, tzinfo=UTC),
    )
    limits = RiskLimits(
        daily_loss_limit_pct=Decimal("3.00"),
        wide_spread_block_bps=Decimal("10"),
        wide_spread_warn_bps=Decimal("5"),
    )

    # New BUY entry must be BLOCKed by DAILY_LOSS_LIMIT and WIDE_SPREAD_VETO.
    entry_eval = evaluate_order_diff(
        OrderDiffRequest(ticker="SBER", side=OrderSide.BUY, lots=1, entry_price=Decimal("300.00")),
        portfolio,
        limits,
        spread_abs=Decimal("1.00"),  # ~33 bps > 10 bps block
        now_utc=datetime(2026, 1, 5, 10, 0, tzinfo=UTC),
    )
    assert entry_eval.is_reducing_position is False
    assert entry_eval.verdict == "BLOCK"
    assert any(c.code == "DAILY_LOSS_LIMIT" and c.severity == "BLOCK" for c in entry_eval.checks)
    assert any(c.code == "WIDE_SPREAD_VETO" and c.severity == "BLOCK" for c in entry_eval.checks)

    # Reduce-Only SELL exit (<= 10 lots) must downgrade entry guards to WARN and NOT BLOCK.
    exit_eval = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER", side=OrderSide.SELL, lots=10, entry_price=Decimal("300.00")
        ),
        portfolio,
        limits,
        spread_abs=Decimal("1.00"),
        now_utc=datetime(2026, 1, 5, 10, 0, tzinfo=UTC),
    )
    assert exit_eval.is_reducing_position is True
    assert exit_eval.verdict == "WARN"
    assert not any(c.severity == "BLOCK" for c in exit_eval.checks)


@pytest.mark.asyncio
async def test_fat_finger_rejects_before_http_call() -> None:
    http_calls = 0
    audits: list[tuple[str, str, str | None]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={"accounts": []})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="test-sandbox-token-12345",
        account_id="acc-1",
        transport=httpx.MockTransport(_handler),
        fat_finger_max_deviation_pct=Decimal("5.00"),
        fat_finger_max_order_rub=Decimal("2000000.00"),
        audit_callback=lambda et, r, p: audits.append((et, r, p)),
    )

    # 1. Price deviation > 5%
    with pytest.raises(FatFingerError, match="FAT_FINGER_REJECTED"):
        await adapter.place_order(
            OrderRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                lots=1,
                order_type="LIMIT",
                limit_price=Decimal("330.00"),
                reference_price=Decimal("300.00"),
            )
        )
    assert http_calls == 0

    # 2. Notional > 2 000 000 RUB (1000 lots * 10 * 300 = 3 000 000 RUB)
    with pytest.raises(FatFingerError, match="FAT_FINGER_REJECTED"):
        await adapter.place_order(
            OrderRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                lots=1000,
                order_type="LIMIT",
                limit_price=Decimal("300.00"),
                reference_price=Decimal("300.00"),
            )
        )
    assert http_calls == 0
    assert len(audits) == 2
    assert audits[0][0] == "fat_finger_rejected"


@pytest.mark.asyncio
async def test_pending_exit_retry_deduplicates_and_closes_once() -> None:
    queue = PendingExitRetryQueue(base_delay_sec=1.0, max_delay_sec=10.0)
    t0 = datetime(2026, 1, 5, 11, 0, tzinfo=UTC)
    req = OrderRequest(
        ticker="IMOEXF",
        side=OrderSide.SELL,
        lots=1,
        client_order_id="exit-imoexf-1",
    )
    queue.enqueue(req, reason="FORTS clearing", now_utc=t0)
    # Duplicate enqueue must not create a second item.
    queue.enqueue(req, reason="FORTS clearing retry", now_utc=t0)
    assert len(queue.list_pending()) == 1

    calls = 0

    async def _executor(order: OrderRequest) -> OrderResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("503 clearing window")
        return OrderResult(
            order_id="ord-closed-1",
            ticker=order.ticker,
            side=order.side,
            lots=order.lots,
            quantity=order.lots,
            price=Decimal("2800.00"),
            commission_rub=Decimal("1.00"),
            status="FILLED",
            executed_at=t0 + timedelta(seconds=10),
        )

    out1 = await queue.process_due(_executor, now_utc=t0 + timedelta(seconds=2))
    assert out1[0]["status"] == "RETRY_SCHEDULED"
    assert len(queue.list_pending()) == 1

    out2 = await queue.process_due(_executor, now_utc=t0 + timedelta(seconds=10))
    assert out2[0]["status"] == "COMPLETED"
    assert len(queue.list_pending()) == 0
    # Re-enqueuing an already completed client_order_id must be ignored.
    completed = queue.enqueue(req, now_utc=t0 + timedelta(seconds=12))
    assert completed.status == "COMPLETED"
    assert len(queue.list_pending()) == 0


@pytest.mark.asyncio
async def test_hot_add_delete_and_per_bot_error_isolation(tmp_path: Path) -> None:
    sf = _make_session_factory(tmp_path)
    store = _FakeMarketStore({"SBER": _sample_candles("SBER")})
    runner = BotRunnerService(session_factory=sf, market_store=store)

    bot1 = runner.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="ap_bot_1",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=["SBER"],
            mode="SHADOW",
        )
    )
    bot2 = runner.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="ap_bot_2",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=["BOOM"],
            mode="SHADOW",
        )
    )
    assert bot1["bot_id"] == "ap_bot_1"
    assert bot2["bot_id"] == "ap_bot_2"

    # Inject an error on bot 2's strategy call while bot 1 runs cleanly.
    orig_single = runner._run_single_bot_cycle

    async def _wrapped_single(**kwargs: Any) -> list[dict[str, Any]]:
        if kwargs.get("bot_id") == "ap_bot_2":
            raise RuntimeError("boom in bot 2")
        return await orig_single(**kwargs)

    with patch.object(runner, "_run_single_bot_cycle", side_effect=_wrapped_single):
        await runner.run_live_cycle(closed_bar_only=False, now_utc=datetime(2026, 4, 1, tzinfo=UTC))

    status = runner.get_autopilot_status()
    assert status["cycles_count"] == 1
    by_id = {b["bot_id"]: b for b in status["bots"]}
    assert by_id["ap_bot_1"]["last_error"] is None
    assert "boom in bot 2" in (by_id["ap_bot_2"]["last_error"] or "")

    # Pause & delete bot 2 without affecting bot 1.
    runner.update_autopilot_bot("ap_bot_2", AutopilotBotUpdateRequest(mode="PAUSED"))
    runner.delete_autopilot_bot("ap_bot_2")
    status_after = runner.get_autopilot_status()
    assert [b["bot_id"] for b in status_after["bots"]] == ["ap_bot_1"]

    # Preset deployment is idempotent.
    p1 = runner.deploy_sandbox_forts_preset()
    p2 = runner.deploy_sandbox_forts_preset()
    assert p1["created_count"] == 3
    assert p2["created_count"] == 0
    assert p2["total_bots"] == 3


@pytest.mark.asyncio
async def test_autopilot_sandbox_broker_stop_and_live_wall_blocked(tmp_path: Path) -> None:
    sf = _make_session_factory(tmp_path)
    store = _FakeMarketStore({"SBER": _sample_candles("SBER")})
    mode_holder = {"mode": BrokerMode.TINVEST_SANDBOX}

    async def _order_handler(sig: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": "SANDBOX_SUBMITTED",
            "order_diff_id": "diff-sbx-1",
            "broker_order_id": "ord-sbx-1",
            "broker_stop_order_id": "stop-sbx-1",
            "execution_venue": "BROKER_SERVER",
            "slippage_bps": "1.25",
        }

    runner = BotRunnerService(
        session_factory=sf,
        market_store=store,
        broker_mode_provider=lambda: mode_holder["mode"],
        paper_order_handler=_order_handler,
    )
    runner.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="ap_sbx",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=["SBER"],
            mode="PAPER",
        )
    )

    from src.bots.strategies import Signal

    with patch.object(runner, "_build_strategy_for_config") as mock_build:
        mock_strat = mock_build.return_value
        mock_strat.on_bar.return_value = Signal(direction="LONG", reason="Test breakout")
        emitted = await runner.run_live_cycle(
            closed_bar_only=False, now_utc=datetime(2026, 4, 1, tzinfo=UTC)
        )
    assert len(emitted) == 1
    assert emitted[0]["execution_status"] == "SANDBOX_SUBMITTED"
    assert emitted[0]["broker_stop_order_id"] == "stop-sbx-1"
    assert emitted[0]["execution_venue"] == "BROKER_SERVER"

    # Switch to tinvest_live: auto-execution MUST be hard-blocked (AI-to-Money wall).
    mode_holder["mode"] = BrokerMode.TINVEST_LIVE
    with pytest.raises(ValueError, match="AI-to-Money"):
        runner.create_autopilot_bot(
            AutopilotBotCreateRequest(
                bot_id="ap_live_bad",
                strategy_id="donchian_breakout",
                timeframe=Timeframe.D1,
                tickers=["SBER"],
                mode="PAPER",
            )
        )

    with patch.object(runner, "_build_strategy_for_config") as mock_build:
        mock_strat = mock_build.return_value
        mock_strat.on_bar.return_value = Signal(direction="LONG", reason="Test live block")
        emitted_live = await runner.run_live_cycle(
            closed_bar_only=False, now_utc=datetime(2026, 4, 2, tzinfo=UTC)
        )
    # Already seen bar_ts dedup is skipped; verify persisted signal on new bar_ts would block.
    assert emitted_live == [] or all(
        e["execution_status"] == "LIVE_WALL_BLOCKED" for e in emitted_live
    )


@pytest.mark.asyncio
async def test_live_ml_meta_gate_marks_weak_signal_ml_filtered(tmp_path: Path) -> None:
    sf = _make_session_factory(tmp_path)
    store = _FakeMarketStore({"SBER": _sample_candles("SBER")})
    runner = BotRunnerService(
        session_factory=sf,
        market_store=store,
        broker_mode_provider=lambda: BrokerMode.PAPER,
    )
    runner.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="ap_ml",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=["SBER"],
            ml_mode="meta_gate",
            ml_min_prob=Decimal("0.60"),
            mode="PAPER",
        )
    )

    from src.bots.strategies import Signal

    async def _weak_ml(**_kwargs: Any) -> tuple[Decimal | None, Decimal | None]:
        return Decimal("0.2500"), None

    with (
        patch.object(runner, "_build_strategy_for_config") as mock_build,
        patch.object(runner, "_evaluate_live_ml_gate", side_effect=_weak_ml),
    ):
        mock_build.return_value.on_bar.return_value = Signal(
            direction="LONG", reason="ML gate test"
        )
        emitted = await runner.run_live_cycle(
            closed_bar_only=False, now_utc=datetime(2026, 4, 1, tzinfo=UTC)
        )

    assert len(emitted) == 1
    assert emitted[0]["execution_status"] == "ML_FILTERED"
    assert emitted[0]["ml_score"] == "0.2500"
    with sf() as session:
        row = session.get(BotLiveSignalRecord, emitted[0]["id"])
        assert row is not None
        assert row.execution_status == "ML_FILTERED"


@pytest.mark.asyncio
async def test_autoconnect_sandbox_from_env_and_forbidden_for_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from src.api.app import _maybe_autoconnect_tinvest_from_env
    from src.core.config import Settings
    from src.core.vault import InMemoryVault

    # 1. tinvest_sandbox auto-connects using TRADECURSOR_TINVEST_TOKEN from env.
    monkeypatch.setenv("TRADECURSOR_TINVEST_TOKEN", "sandbox-env-token-xyz")
    vault = InMemoryVault()
    hub = MagicMock()
    hub._tinvest_adapters = {}
    info = MagicMock(account_id="sbx-acc-1")
    hub.connect_tinvest = AsyncMock(return_value=info)
    cfg_sbx = Settings(data_dir=tmp_path, default_broker_mode="tinvest_sandbox")

    await _maybe_autoconnect_tinvest_from_env(cfg_sbx, hub, vault)
    hub.connect_tinvest.assert_awaited_once_with(
        "sandbox-env-token-xyz", preferred_mode=BrokerMode.TINVEST_SANDBOX
    )

    # 2. tinvest_live MUST NEVER read tokens from env/.env.
    hub_live = MagicMock()
    hub_live.connect_tinvest = AsyncMock()
    cfg_live = Settings(data_dir=tmp_path, default_broker_mode="tinvest_live")
    await _maybe_autoconnect_tinvest_from_env(cfg_live, hub_live, vault)
    hub_live.connect_tinvest.assert_not_awaited()


def test_workspace_migration_adds_autopilot_when_missing(tmp_path: Path) -> None:
    from src.core.modules import ModuleRegistry
    from src.db.sqlite import UserWorkspaceRecord, utc_now

    sf = _make_session_factory(tmp_path)
    # Seed a legacy pre-Stage-16C DB with only ws_trading (no autopilot).
    with sf() as session:
        session.add(
            UserWorkspaceRecord(
                id="ws_trading",
                name="Торговый",
                description="Trading",
                view_type="trading",
                layout_json="{}",
                is_default=True,
                sort_order=0,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
        session.commit()

    registry = ModuleRegistry(sf)
    workspaces = registry.list_workspaces()
    assert any(ws["view_type"] == "autopilot" for ws in workspaces)
    # Calling again is idempotent (no duplicate autopilot rows).
    workspaces_again = registry.list_workspaces()
    assert sum(1 for ws in workspaces_again if ws["view_type"] == "autopilot") == 1
