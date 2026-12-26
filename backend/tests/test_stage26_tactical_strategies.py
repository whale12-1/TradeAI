"""Stage 26 tests: tactical strategies, prefix-invariance, anti-ruin SHADOW preset & /тактика."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.bots.evaluator import GateConfig, ReplayConfig, run_strategy_replay
from src.bots.strategies import BOT_STRATEGY_IDS, STRATEGIES_BY_ID, build_bar_contexts
from src.bots.tactical_strategies import TACTICAL_STRATEGY_IDS
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.domain.models import BrokerMode, Candle, Timeframe, q2
from src.services.ai_playbooks import AiPlaybookService


def _synthetic_candles(
    ticker: str,
    timeframe: Timeframe,
    n: int,
    *,
    low_vol: bool = False,
) -> list[Candle]:
    """Deterministic multi-regime synthetic candle stream (zero randomness, pure Decimal)."""
    start = datetime(2025, 1, 6, 7, 0, tzinfo=UTC)
    step = timedelta(hours=1) if timeframe == Timeframe.H1 else timedelta(days=1)
    candles: list[Candle] = []
    px = Decimal("100.00")
    for i in range(n):
        if low_vol:
            delta = Decimal("0.01") if i % 2 == 0 else Decimal("-0.01")
            wick = Decimal("0.02")
        elif i < n // 3:
            # Tight compression phase
            delta = Decimal("0.10") if i % 2 == 0 else Decimal("-0.08")
            wick = Decimal("0.20")
        elif i < (2 * n) // 3:
            # Strong trend up phase
            delta = Decimal("0.85") if i % 5 != 0 else Decimal("-0.35")
            wick = Decimal("0.40")
        else:
            # Strong trend down phase
            delta = Decimal("-0.80") if i % 5 != 0 else Decimal("0.30")
            wick = Decimal("0.40")

        open_p = max(Decimal("10.00"), px)
        close_p = max(Decimal("10.00"), open_p + delta)
        high_p = max(open_p, close_p) + wick
        low_p = max(Decimal("1.00"), min(open_p, close_p) - wick)
        vol = Decimal("1000") + Decimal((i % 7) * 400)
        if i % 11 == 0:
            vol = vol * Decimal("3")
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=timeframe,
                ts=start + step * i,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=vol,
            )
        )
        px = close_p
    return candles


def _make_app(
    tmp_path: Path,
    *,
    mode: BrokerMode = BrokerMode.PAPER,
    allow_live: bool = False,
) -> Any:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "test.db",
        session_token=None,
        default_broker_mode=mode,
        allow_live_trading=allow_live,
    )
    return create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)


def test_tactical_strategies_registered_and_prefix_invariant() -> None:
    assert len(BOT_STRATEGY_IDS) == 28
    for sid in TACTICAL_STRATEGY_IDS:
        assert sid in BOT_STRATEGY_IDS
        assert sid in STRATEGIES_BY_ID

    candles_d1 = _synthetic_candles("RI_CONT", Timeframe.D1, 140)
    candles_h1 = _synthetic_candles("IMOEXF", Timeframe.H1, 140)

    for sid in TACTICAL_STRATEGY_IDS:
        strat = STRATEGIES_BY_ID[sid]
        series = candles_h1 if sid == "tactical_intraday_e2c_impulse" else candles_d1
        full_ctxs = build_bar_contexts(series)
        for check_i in (45, 70, 95, 120, 139):
            pref_ctxs = build_bar_contexts(series[: check_i + 1])
            assert pref_ctxs[check_i] == full_ctxs[check_i], f"BarContext drift on {sid}@{check_i}"
            assert strat.on_bar(pref_ctxs[check_i]) == strat.on_bar(full_ctxs[check_i]), (
                f"Signal drift on {sid}@{check_i}"
            )


def test_tactical_strategies_accounting_and_stress2x_monotonic() -> None:
    gate = GateConfig()
    candles_d1 = _synthetic_candles("IMOEXF", Timeframe.D1, 180)
    candles_h1 = _synthetic_candles("IMOEXF", Timeframe.H1, 180)

    for sid in TACTICAL_STRATEGY_IDS:
        strat = STRATEGIES_BY_ID[sid]
        tf = Timeframe.H1 if sid == "tactical_intraday_e2c_impulse" else Timeframe.D1
        series = candles_h1 if tf == Timeframe.H1 else candles_d1
        cfg = ReplayConfig(
            ticker="IMOEXF",
            timeframe=tf,
            initial_capital_rub=Decimal("1000000.00"),
            risk_per_trade_pct=Decimal("0.35"),
            tp_atr_mult=Decimal("3.0"),
            sl_atr_mult=Decimal("2.0"),
            time_exit_bars=12,
            commission_pct=Decimal("0.01"),
            base_slippage_pct=Decimal("0.02"),
            allow_overnight=(tf == Timeframe.D1),
            allow_short=True,
            execution_mode="market_next_open",
        )
        res = run_strategy_replay(series, strat, cfg, gate_config=gate, use_gates=True)
        assert res.final_equity_rub == q2(cfg.initial_capital_rub + res.net_pnl_rub)
        assert (
            q2(res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub)
            == res.net_pnl_rub
        )
        assert res.stress_2x_net_pnl_rub <= res.net_pnl_rub


def test_e2c_blocks_low_atr_chop_entries() -> None:
    low_vol = _synthetic_candles("IMOEXF", Timeframe.D1, 120, low_vol=True)
    # Use a strategy that runs through E2C portfolio check via evaluator directly
    from src.bots.evaluator import PortfolioReplayConfig, run_portfolio_replay

    ctxs = {"IMOEXF": build_bar_contexts(low_vol)}
    cfg = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("0.35"),
        max_portfolio_risk_pct=Decimal("3.50"),
        max_cluster_risk_pct=Decimal("1.50"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=15,
        commission_pct=Decimal("0.01"),
        base_slippage_pct=Decimal("0.02"),
        allow_overnight=True,
        allow_short=True,
        funding_preset="per_instrument_asymmetric",
        min_atr_to_cost_ratio=Decimal("4.00"),
        expected_holding_days=8,
    )
    res = run_portfolio_replay(ctxs, STRATEGIES_BY_ID["donchian_breakout"], cfg)
    assert res.trades_count == 0
    assert res.blocked_by_edge_to_cost >= 0
    assert res.final_equity_rub == Decimal("1000000.00")


def test_tactical_preset_shadow_only_idempotent_and_preserves_pa(tmp_path: Path) -> None:
    app = _make_app(tmp_path, mode=BrokerMode.PAPER)
    with TestClient(app) as client:
        # Deploy Portable Alpha first so we prove tactical preset never mutates pa_* bots.
        pa_resp = client.post("/api/v1/bots/presets/sandbox-portable-alpha")
        assert pa_resp.status_code == 200
        pa_before = {b["bot_id"]: b["mode"] for b in pa_resp.json()["bots"]}

        # Deploy Tactical Near-Term preset -> strictly SHADOW, risk <= 0.35%
        r1 = client.post("/api/v1/bots/presets/sandbox-tactical-near-term")
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["preset"] == "sandbox-tactical-near-term"
        assert body1["mode"] == "SHADOW"
        assert body1["created_count"] == 3
        assert body1["total_bots"] == 3
        for bot in body1["bots"]:
            assert bot["bot_id"].startswith("tact_")
            assert bot["mode"] == "SHADOW"
            assert Decimal(str(bot["risk_pct"])) <= Decimal("0.35")
            assert Decimal(str(bot["max_cluster_risk_pct"])) <= Decimal("1.50")

        # Idempotent repeat call
        r2 = client.post("/api/v1/bots/presets/sandbox-tactical-near-term")
        assert r2.status_code == 200
        assert r2.json()["created_count"] == 0
        assert r2.json()["total_bots"] == 3

        # Portable Alpha bots untouched
        status = client.get("/api/v1/autopilot/status").json()
        pa_after = {b["bot_id"]: b["mode"] for b in status["bots"] if b["bot_id"] in pa_before}
        assert pa_after == pa_before

        # Global Kill Switch blocks tactical preset deployment
        ks_resp = client.post("/api/v1/risk/kill-switch", json={"active": True, "reason": "test"})
        assert ks_resp.status_code == 200
        r_ks = client.post("/api/v1/bots/presets/sandbox-tactical-near-term")
        assert r_ks.status_code == 409


def test_tactical_preset_blocked_in_live_and_readonly(tmp_path: Path) -> None:
    for mode, allow_live in (
        (BrokerMode.TINVEST_READONLY, False),
        (BrokerMode.TINVEST_LIVE, True),
    ):
        sub = tmp_path / mode.value
        app = _make_app(sub, mode=mode, allow_live=allow_live)
        with TestClient(app) as client:
            app.state.bot_runner._broker_mode_provider = lambda m=mode: m
            resp = client.post("/api/v1/bots/presets/sandbox-tactical-near-term")
            assert resp.status_code == 409
            drift = client.get("/api/v1/bots/drift").json()
            assert any(ev["event_type"] == "ai_to_money_blocked" for ev in drift["events"])


def test_tactical_playbook_builtin_run_and_match(tmp_path: Path) -> None:
    import asyncio

    app = _make_app(tmp_path, mode=BrokerMode.PAPER)
    with TestClient(app) as client:
        pb_list = client.get("/api/v1/ai/playbooks").json()
        slugs = [p["slug"] for p in pb_list]
        assert "тактика" in slugs

        run_resp = client.post(
            "/api/v1/ai/playbooks/тактика/run",
            json={"active_ticker": "IMOEXF", "timeframe": "1d"},
        )
        assert run_resp.status_code == 200
        data = run_resp.json()
        assert data["slug"] == "тактика"
        assert data["execution_blocked"] is True
        assert "SHADOW" in data["markdown"]
        assert "0.35%" in data["markdown"]
        assert len(data["citations"]) >= 2
        assert data["pinnable_widget"] is not None
        assert data["pinnable_widget"]["renderer"] == "kpi_grid"

    # Match skill auto-routing check
    svc = AiPlaybookService(app.state.session_factory)
    matched = svc.match_skill_for_prompt("покажи тактический режим рынка анти-слив")
    assert matched is not None
    assert matched.slug == "тактика"
    assert asyncio.iscoroutinefunction(svc.run_playbook)
