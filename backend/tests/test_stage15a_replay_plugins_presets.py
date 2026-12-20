"""Stage 15A tests: isolated Bar Replay Simulator, spawn plugin sandbox, and terminal presets."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.ai.copilot import CopilotService
from src.ai.tools import ToolExecutor
from src.api.app import create_app
from src.api.routers.modules import create_modules_router
from src.api.routers.replay import create_replay_router
from src.core.config import Settings
from src.core.modules import ModuleRegistry
from src.core.storage import StorageManager
from src.core.vault import InMemoryVault, vault_key_for_mode
from src.db.market_store import MarketStore
from src.db.sqlite import (
    OrderDiffRecord,
    PaperAccount,
    PaperTrade,
    RiskAuditEvent,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import BrokerMode, Candle, Timeframe
from src.market_data.moex import MoexIssClient
from src.plugins.manager import PluginManager
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffBlockedError, OrderDiffService
from src.services.replay import BarReplayService


def _seed_candles(
    store: MarketStore,
    ticker: str,
    tf: Timeframe,
    bars: list[tuple[datetime, str, str, str, str, str]],
) -> None:
    candles = [
        Candle(
            ticker=ticker,
            timeframe=tf,
            ts=ts,
            open=Decimal(o),
            high=Decimal(h),
            low=Decimal(lo),
            close=Decimal(c),
            volume=Decimal(v),
        )
        for ts, o, h, lo, c, v in bars
    ]
    store.upsert_candles(tf, candles)


def _build_replay_app(tmp_path: Path) -> tuple[FastAPI, MarketStore, Any, Any, BarReplayService]:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    store = MarketStore(settings.resolved_market_dir)
    svc = BarReplayService(market_store=store)
    app = FastAPI()
    app.include_router(create_replay_router(svc))
    return app, store, engine, sf, svc


def _pid_is_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(handle)
        STILL_ACTIVE = 259
        return bool(ok and exit_code.value == STILL_ACTIVE)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_bar_replay_isolation_and_zero_lookahead(tmp_path: Path) -> None:
    app, store, engine, sf, svc = _build_replay_app(tmp_path)
    try:
        base = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)  # 11:00 MSK MAIN session
        bars = [
            (
                base + timedelta(hours=i),
                "280.00",
                "282.00" if i != 8 else "999.99",
                "279.00",
                "281.00" if i != 8 else "995.00",
                "10000",
            )
            for i in range(10)
        ]
        _seed_candles(store, "SBER", Timeframe.H1, bars)

        # Snapshot production SQLite before replay.
        with sf() as db:
            prod_trades_before = len(db.execute(select(PaperTrade)).scalars().all())
            prod_diffs_before = len(db.execute(select(OrderDiffRecord)).scalars().all())
            prod_accounts_before = len(db.execute(select(PaperAccount)).scalars().all())

        client = TestClient(app)
        r_create = client.post(
            "/api/v1/replay/sessions",
            json={
                "ticker": "SBER",
                "timeframe": "1h",
                "initial_capital_rub": "500000.00",
                "warmup_bars": 2,
            },
        )
        assert r_create.status_code == 201
        sess = r_create.json()
        sid = sess["session_id"]

        # Strict zero look-ahead: only bars[:3] exist in payload.
        assert sess["cursor_idx"] == 2
        assert len(sess["bars"]) == 3
        assert sess["total_bars"] == 10
        assert "999.99" not in r_create.text
        assert "995.00" not in r_create.text

        r_get = client.get(f"/api/v1/replay/sessions/{sid}")
        assert r_get.status_code == 200
        assert len(r_get.json()["bars"]) == 3
        assert "999.99" not in r_get.text

        # Place BUY order with SL/TP and step forward.
        r_ord = client.post(
            f"/api/v1/replay/sessions/{sid}/orders",
            json={
                "side": "BUY",
                "order_type": "MARKET",
                "lots": 5,
                "stop_loss": "275.00",
                "take_profit": "295.00",
            },
        )
        assert r_ord.status_code == 200
        assert r_ord.json()["order"]["status"] == "FILLED"

        r_step = client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 2})
        assert r_step.status_code == 200
        assert r_step.json()["cursor_idx"] == 4
        assert len(r_step.json()["bars"]) == 5

        r_fin = client.post(f"/api/v1/replay/sessions/{sid}/finish")
        assert r_fin.status_code == 200
        report = r_fin.json()
        init_cap = Decimal(report["initial_capital_rub"])
        final_eq = Decimal(report["final_equity_rub"])
        net_pnl = Decimal(report["net_pnl_rub"])
        gross_pnl = Decimal(report["gross_pnl_rub"])
        fees = Decimal(report["fees_rub"])
        assert net_pnl == final_eq - init_cap
        assert net_pnl == gross_pnl - fees
        assert report["trades_count"] >= 1
        assert "coach_markdown" in report
        assert report["trades"][0]["mae_r"] is not None
        assert report["trades"][0]["mfe_r"] is not None
        assert report["trades"][0]["realized_r"] is not None

        # Verify ZERO writes leaked into production SQLite tables.
        with sf() as db:
            assert len(db.execute(select(PaperTrade)).scalars().all()) == prod_trades_before
            assert len(db.execute(select(OrderDiffRecord)).scalars().all()) == prod_diffs_before
            assert len(db.execute(select(PaperAccount)).scalars().all()) == prod_accounts_before
    finally:
        svc.close_all()
        engine.dispose()


def test_bar_replay_virtual_clock_clearing_and_thin_session(tmp_path: Path) -> None:
    app, store, engine, _sf, svc = _build_replay_app(tmp_path)
    try:
        # 11:02 UTC = 14:02 MSK (FORTS day clearing 14:00-14:05 MSK)
        # 16:30 UTC = 19:30 MSK (EVENING thin session)
        clearing_ts = datetime(2026, 6, 1, 11, 2, tzinfo=UTC)
        evening_ts = datetime(2026, 6, 1, 16, 30, tzinfo=UTC)
        _seed_candles(
            store,
            "IMOEXF",
            Timeframe.M1,
            [
                (clearing_ts, "2850.00", "2852.00", "2848.00", "2850.00", "100"),
                (evening_ts, "2850.00", "2855.00", "2849.00", "2852.00", "50"),
            ],
        )
        client = TestClient(app)
        sid = client.post(
            "/api/v1/replay/sessions",
            json={"ticker": "IMOEXF", "timeframe": "1m", "initial_capital_rub": "500000.00"},
        ).json()["session_id"]

        r_clr = client.post(
            f"/api/v1/replay/sessions/{sid}/orders",
            json={"side": "BUY", "order_type": "MARKET", "lots": 1},
        )
        assert r_clr.status_code == 200
        codes_clr = {c["code"] for c in r_clr.json()["risk_checks"]}
        assert "FORTS_CLEARING_WINDOW" in codes_clr

        client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 1})
        r_eve = client.post(
            f"/api/v1/replay/sessions/{sid}/orders",
            json={"side": "SELL", "order_type": "MARKET", "lots": 1},
        )
        assert r_eve.status_code == 200
        codes_eve = {c["code"] for c in r_eve.json()["risk_checks"]}
        assert "THIN_SESSION_MARKET" in codes_eve
    finally:
        svc.close_all()
        engine.dispose()


def test_bar_replay_conservative_limit_gap_sl_and_same_bar_conflict(tmp_path: Path) -> None:
    app, store, engine, _sf, svc = _build_replay_app(tmp_path)
    try:
        base = datetime(2026, 6, 2, 8, 0, tzinfo=UTC)
        # SBER price_step = 0.01
        _seed_candles(
            store,
            "SBER",
            Timeframe.H1,
            [
                (base, "285.00", "285.50", "284.50", "285.00", "1000"),
                # Bare touch of 284.00 -> must NOT fill BUY LIMIT at 284.00!
                (base + timedelta(hours=1), "285.00", "285.10", "284.00", "284.50", "1000"),
                # Cross by >= 1 price_step (283.99) -> MUST fill at 284.00
                (base + timedelta(hours=2), "284.50", "284.60", "283.99", "284.20", "1000"),
                # Same-bar SL (282.00) AND TP (290.00) -> SL wins conservatively!
                (base + timedelta(hours=3), "284.20", "292.00", "281.50", "289.00", "1000"),
                # Second entry for gap-through SL test
                (base + timedelta(hours=4), "289.00", "289.50", "288.50", "289.00", "1000"),
                # Gap open below SL (287.00) at 284.00 -> fills at slipped open (< 284.00)
                (base + timedelta(hours=5), "284.00", "286.00", "283.50", "285.00", "1000"),
            ],
        )
        client = TestClient(app)
        sid = client.post(
            "/api/v1/replay/sessions",
            json={
                "ticker": "SBER",
                "timeframe": "1h",
                "initial_capital_rub": "500000.00",
                "slippage_bps": "10",
            },
        ).json()["session_id"]

        r_lmt = client.post(
            f"/api/v1/replay/sessions/{sid}/orders",
            json={
                "side": "BUY",
                "order_type": "LIMIT",
                "lots": 1,
                "limit_price": "284.00",
                "stop_loss": "282.00",
                "take_profit": "290.00",
            },
        )
        assert r_lmt.status_code == 200
        assert r_lmt.json()["order"]["status"] == "ACTIVE"

        # Step 1: bare touch -> still ACTIVE
        st1 = client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 1}).json()
        assert len(st1["active_orders"]) == 1
        assert len(st1["positions"]) == 0

        # Step 2: crossed by 0.01 -> FILLED at 284.00 and bracket active
        st2 = client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 1}).json()
        assert len(st2["active_orders"]) == 0
        assert len(st2["positions"]) == 1
        assert Decimal(st2["positions"][0]["avg_price"]) == Decimal("284.00")

        # Step 3: same-bar SL & TP -> SL wins
        st3 = client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 1}).json()
        assert len(st3["positions"]) == 0
        last_trade = st3["trades"][0]
        assert Decimal(last_trade["price"]) < Decimal("282.00")

        # Step 4 & open LONG with SL 287.00
        client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 1})
        client.post(
            f"/api/v1/replay/sessions/{sid}/orders",
            json={"side": "BUY", "order_type": "MARKET", "lots": 1, "stop_loss": "287.00"},
        )
        # Step 5: gap down open=284.00 -> fills worse than open (< 284.00)
        st5 = client.post(f"/api/v1/replay/sessions/{sid}/step", json={"steps": 1}).json()
        assert len(st5["positions"]) == 0
        gap_trade = st5["trades"][0]
        assert Decimal(gap_trade["price"]) < Decimal("284.00")
    finally:
        svc.close_all()
        engine.dispose()


def test_plugin_spawn_sandbox_infinite_loop_kill_and_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    engine = create_sqlite_engine(db_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    manager = PluginManager(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
        timeout_sec=0.35,
        session_factory=sf,
    )
    try:
        manager.create_plugin(
            "infinite_loop",
            """
def run(ctx, ticker="SBER"):
    while True:
        pass
""",
        )
        manager.create_plugin(
            "after_kill",
            """
def run(ctx, ticker="SBER"):
    ctx.set_screener_badge(ticker, "Alive", "YES", tone="positive")
    ctx.log("recovered cleanly")
""",
        )

        # Warm worker first to capture its PID reliably.
        hung_pid = manager.warm_worker()
        assert hung_pid is not None and _pid_is_alive(hung_pid)

        t0 = time.perf_counter()
        res_hang = manager.run_plugin("infinite_loop", ticker="SBER")
        elapsed = time.perf_counter() - t0
        assert res_hang.status == "TIMEOUT"
        assert "PLUGIN_TIMEOUT_KILLED" in (res_hang.error or "")
        assert elapsed < 3.0

        # Worker process must be dead!
        deadline = time.monotonic() + 2.0
        while _pid_is_alive(hung_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_is_alive(hung_pid)

        incidents = manager.get_incidents()
        assert len(incidents) == 1
        assert incidents[0]["event_type"] == "PLUGIN_TIMEOUT_KILLED"
        assert incidents[0]["plugin_id"] == "infinite_loop"

        with sf() as db:
            ev_rows = (
                db.execute(
                    select(RiskAuditEvent).where(
                        RiskAuditEvent.event_type == "PLUGIN_TIMEOUT_KILLED"
                    )
                )
                .scalars()
                .all()
            )
            assert len(ev_rows) == 1

        # Subsequent plugin executes cleanly on a freshly spawned worker.
        res_ok = manager.run_plugin("after_kill", ticker="SBER")
        assert res_ok.status == "OK"
        new_pid = manager.worker_pid
        assert new_pid is not None and new_pid != hung_pid
        assert manager.get_screener_badges()["SBER"]["Alive"]["value"] == "YES"

        manager.shutdown()
        assert manager.worker_pid is None
        deadline = time.monotonic() + 2.0
        while _pid_is_alive(new_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_is_alive(new_pid)
    finally:
        manager.shutdown()
        engine.dispose()


@pytest.mark.asyncio
async def test_plugin_extension_context_v1_and_ai_to_money_wall(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path, allow_live_trading=True)
    vault = InMemoryVault()
    vault.set_token(vault_key_for_mode(BrokerMode.TINVEST_LIVE), "secret-live-token")
    store = MarketStore(cfg.resolved_market_dir)
    base = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
    _seed_candles(
        store,
        "SBER",
        Timeframe.D1,
        [
            (base + timedelta(days=i), "280.00", "284.00", "278.00", "282.00", "10000")
            for i in range(25)
        ],
    )

    def _mock_tinvest(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "GetAccounts" in path:
            return httpx.Response(200, json={"accounts": [{"id": "acc-live", "name": "Live"}]})
        if "GetPortfolio" in path:
            return httpx.Response(
                200,
                json={
                    "totalAmountCurrencies": {"units": "100000", "nano": 0, "currency": "rub"},
                    "totalAmountShares": {"units": "0", "nano": 0, "currency": "rub"},
                    "positions": [],
                },
            )
        if "GetOrders" in path:
            return httpx.Response(200, json={"orders": []})
        if "GetStopOrders" in path:
            return httpx.Response(200, json={"stopOrders": []})
        return httpx.Response(200, json={})

    app = create_app(
        cfg,
        vault=vault,
        market_store=store,
        tinvest_transport=httpx.MockTransport(_mock_tinvest),
        allow_live_moex=False,
    )
    plugin_mgr: PluginManager = app.state.plugin_manager
    order_svc: OrderDiffService = app.state.order_service
    hub = app.state.hub
    try:
        plugin_mgr._plugins_dir = (tmp_path / "plugins").resolve()
        plugin_mgr._plugins_dir.mkdir(parents=True, exist_ok=True)
        plugin_mgr.create_plugin(
            "ctx_probe",
            """
from src.plugins.sdk import PluginContext

def run(ctx: PluginContext, ticker: str = "SBER") -> None:
    ext = ctx.get_extension_context()
    assert ext["schema_version"] == "1.0"
    micro = ext["microstructure"]
    assert micro is not None
    assert "spread_bps" in micro
    assert "cvd_rub" in micro
    assert "imbalance" in micro
    assert isinstance(micro["spread_bps"], str)
    assert isinstance(micro["cvd_rub"], str)
    assert isinstance(micro["imbalance"], str)
    draft = ctx.propose_order_draft(
        ticker=ticker,
        side="BUY",
        quantity_lots=1,
        entry_price="280.00",
        stop_loss="275.00",
        take_profit="295.00",
        thesis="probe draft",
    )
    assert draft["status"] == "DRAFT"
    assert draft["order_diff_id"]
    ctx.set_screener_badge(ticker, "Draft", str(draft["order_diff_id"]), tone="info")
""",
        )

        with TestClient(app) as client:
            res = client.post("/api/v1/plugins/ctx_probe/run?ticker=SBER")
            assert res.status_code == 200
            body = res.json()
            assert body["status"] == "OK", body
            assert len(body["draft_proposals"]) == 1
            diff_id = body["draft_proposals"][0]["order_diff_id"]
            assert diff_id

            saved_diff = order_svc.get_diff(diff_id)
            assert saved_diff is not None
            assert saved_diff.status == "DRAFT"
            assert saved_diff.source == "plugin:ctx_probe"

            # Switch to tinvest_live and prove AI-to-Money wall blocks plugin DRAFT approval.
            hub.switch_mode(
                BrokerMode.TINVEST_LIVE,
                confirm_phrase="LIVE",
                reconciliation_ok=True,
            )
            with pytest.raises(OrderDiffBlockedError):
                await order_svc.approve_diff(diff_id)
    finally:
        plugin_mgr.shutdown()


@pytest.mark.asyncio
async def test_modular_terminal_presets_and_copilot_gating(tmp_path: Path) -> None:
    db_path = tmp_path / "presets.db"
    engine = create_sqlite_engine(db_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    registry = ModuleRegistry(sf)
    storage = StorageManager(tmp_path, registry)
    settings = Settings(data_dir=tmp_path)
    store = MarketStore(settings.resolved_market_dir)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=MoexIssClient(timeout=1.0),
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    orders = OrderDiffService(hub, sf)
    copilot = CopilotService(
        session_factory=sf,
        market_hub=hub,
        order_service=orders,
        model_hub=None,
        module_registry=registry,
    )
    executor = ToolExecutor(market_hub=hub, order_service=orders)
    app = FastAPI()
    app.include_router(create_modules_router(registry, storage))
    client = TestClient(app)

    try:
        r_bad = client.post("/api/v1/modules/preset/nonexistent")
        assert r_bad.status_code == 404

        # 1) pure_terminal
        r_pure = client.post("/api/v1/modules/preset/pure_terminal")
        assert r_pure.status_code == 200
        pure = r_pure.json()
        assert pure["active_preset"] == "pure_terminal"
        assert pure["copilot_enabled"] is False
        assert pure["bar_replay_enabled"] is False
        assert registry.enabled_module_ids() == {
            "intraday_micro",
            "conditional_orders",
            "execution_pro",
        }
        assert copilot.get_tool_budget_summary()["active_preset"] == "pure_terminal"
        blk_news = await executor.execute(
            "get_news_radar", {}, enabled_modules=registry.enabled_module_ids()
        )
        assert blk_news.trace.status == "blocked"
        blk_scr = await executor.execute(
            "run_custom_screener", {}, enabled_modules=registry.enabled_module_ids()
        )
        assert blk_scr.trace.status == "blocked"

        # 2) ai_pilot
        r_ai = client.post("/api/v1/modules/preset/ai_pilot")
        assert r_ai.status_code == 200
        ai = r_ai.json()
        assert ai["active_preset"] == "ai_pilot"
        assert ai["copilot_enabled"] is True
        assert registry.enabled_module_ids() == {
            "intraday_micro",
            "conditional_orders",
            "execution_pro",
            "market_table",
            "news_blackbox",
        }
        assert "get_news_radar" in copilot.get_tool_budget_summary()["active_llm_tools"]
        blk_xray = await executor.execute(
            "get_account_xray_audit", {}, enabled_modules=registry.enabled_module_ids()
        )
        assert blk_xray.trace.status == "blocked"

        # 3) full_algo
        r_algo = client.post("/api/v1/modules/preset/full_algo")
        assert r_algo.status_code == 200
        algo = r_algo.json()
        assert algo["active_preset"] == "full_algo"
        assert algo["copilot_enabled"] is True
        assert algo["bar_replay_enabled"] is True
        assert algo["active_profile"] == "quik_pro"
        assert len(registry.enabled_module_ids()) == 10
        assert "get_account_xray_audit" in copilot.get_tool_budget_summary()["active_llm_tools"]
    finally:
        engine.dispose()
