"""Stage 27 tests: structural strategies, options overlay sim, SHADOW preset & /альфа playbook."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.bots.evaluator import GateConfig, ReplayConfig, run_strategy_replay
from src.bots.portfolio_vol import PortfolioVolTargeter, VolTargetConfig
from src.bots.strategies import BOT_STRATEGY_IDS, STRATEGIES_BY_ID, build_bar_contexts
from src.bots.structural_strategies import (
    STRUCTURAL_STRATEGY_IDS,
    StructuralVdoCarryShieldStrategy,
)
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.domain.instruments import InstrumentSpec
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe, q2
from src.options.overlay_sim import (
    CausalVolIvFilterConfig,
    OptionOverlaySimConfig,
    apply_causal_vol_iv_filter,
    simulate_option_overlay,
)
from src.services.ai_playbooks import AiPlaybookService


def _synthetic_candles(
    ticker: str,
    n: int = 160,
    *,
    base_px: Decimal = Decimal("100.00"),
) -> list[Candle]:
    """Deterministic multi-regime daily candle series (pure Decimal, zero randomness)."""
    start = datetime(2025, 1, 6, 7, 0, tzinfo=UTC)
    candles: list[Candle] = []
    px = base_px
    for i in range(n):
        if i < n // 3:
            delta = Decimal("0.15") if i % 2 == 0 else Decimal("-0.10")
            wick = Decimal("0.25")
        elif i < (2 * n) // 3:
            delta = Decimal("0.90") if i % 5 != 0 else Decimal("-0.30")
            wick = Decimal("0.45")
        else:
            delta = Decimal("-0.85") if i % 5 != 0 else Decimal("0.30")
            wick = Decimal("0.45")
        open_p = max(Decimal("10.00"), px)
        close_p = max(Decimal("10.00"), open_p + delta)
        high_p = max(open_p, close_p) + wick
        low_p = max(Decimal("1.00"), min(open_p, close_p) - wick)
        vol = Decimal("1000") + Decimal((i % 7) * 350)
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=start + timedelta(days=i),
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


def test_structural_strategies_registered_and_prefix_invariant() -> None:
    assert len(BOT_STRATEGY_IDS) == 28
    for sid in STRUCTURAL_STRATEGY_IDS:
        assert sid in BOT_STRATEGY_IDS
        assert sid in STRATEGIES_BY_ID

    series = _synthetic_candles("RI_CONT", 150)
    full_ctxs = build_bar_contexts(series)
    for sid in STRUCTURAL_STRATEGY_IDS:
        strat = STRATEGIES_BY_ID[sid]
        for idx in (45, 75, 105, 130, 149):
            pref_ctxs = build_bar_contexts(series[: idx + 1])
            assert pref_ctxs[idx] == full_ctxs[idx]
            assert strat.on_bar(pref_ctxs[idx]) == strat.on_bar(full_ctxs[idx])
            assert strat.check_exit(pref_ctxs[idx], "LONG") == strat.check_exit(
                full_ctxs[idx], "LONG"
            )


def test_vdo_distressed_rejection_and_bond_accounting() -> None:
    strat = StructuralVdoCarryShieldStrategy(min_price_pct=Decimal("70.00"))
    # Build healthy uptrend then sudden distressed drop below 70%.
    cs = _synthetic_candles("RU000A10TEST", 120, base_px=Decimal("95.00"))
    last = cs[-1]
    distressed = Candle(
        ticker=last.ticker,
        timeframe=Timeframe.D1,
        ts=last.ts + timedelta(days=1),
        open=Decimal("68.00"),
        high=Decimal("68.50"),
        low=Decimal("60.00"),
        close=Decimal("62.00"),
        volume=Decimal("500"),
    )
    ctxs = build_bar_contexts([*cs, distressed])
    assert strat.on_bar(ctxs[-1]) is None
    exit_reason = strat.check_exit(ctxs[-1], "LONG")
    assert exit_reason is not None
    assert "дистресс" in exit_reason.lower()

    # Exact accounting identity with explicit bond spec (unit_multiplier=10, daily coupon).
    bond_spec = InstrumentSpec(
        ticker="RU000A10TEST",
        asset_class="moex_bond",
        board="TQCB",
        fee_model="percent_notional",
        commission_pct=Decimal("0.04"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("0.10"),
        short_allowed=False,
        is_bond=True,
        quote_is_percent_of_par=True,
        face_value=Decimal("1000"),
        annual_coupon_pct=Decimal("22.00"),
    )
    assert bond_spec.unit_multiplier == Decimal("10")
    cfg = ReplayConfig(
        ticker="RU000A10TEST",
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("0.50"),
        tp_atr_mult=Decimal("4.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=20,
        commission_pct=Decimal("0.04"),
        base_slippage_pct=Decimal("0.10"),
        allow_overnight=True,
        allow_short=False,
        execution_mode="market_next_open",
        instrument_spec=bond_spec,
    )
    res = run_strategy_replay(cs, strat, cfg, gate_config=GateConfig())
    assert res.final_equity_rub == q2(cfg.initial_capital_rub + res.net_pnl_rub)
    assert res.stress_2x_net_pnl_rub <= res.net_pnl_rub

    # Synthetic default haircut check: -60% loss on <=8% issuer slice = -4.80% impact.
    issuer_cap_pct = Decimal("8.00")
    default_loss_pct = q2(issuer_cap_pct * Decimal("0.60"))
    assert default_loss_pct == Decimal("4.80")


def test_spot_cash_zero_double_counting_of_lqdt() -> None:
    dates = [f"2026-01-{d:02d}" for d in range(1, 11)]
    pnl_map = {d: Decimal("1000.00") for d in dates}
    lqdt_rets = {d: Decimal("0.001") for d in dates}
    vt = PortfolioVolTargeter(
        VolTargetConfig(target_annual_vol_pct=Decimal("10.00"), cash_overlay_share=Decimal("0.80"))
    )
    res = vt.combine(
        label="spot_only",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"vdo": pnl_map},
        strategy_capital_class={"vdo": "spot_cash"},
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=False,
    )
    assert res.cash_overlay_income_rub == ZERO
    assert res.final_equity_with_overlay_rub == res.final_equity_rub
    assert res.accounting_ok is True


def test_options_overlay_sim_decimal_prefix_and_execution_blocked() -> None:
    # Causal vol/IV filter prefix-invariance + execution_blocked=True.
    pnls = [
        Decimal("500.00") if i % 3 else Decimal("-1200.00" if i > 40 else "-300.00")
        for i in range(90)
    ]
    ivs: list[Decimal | None] = [Decimal("20.00") + Decimal(i % 15) for i in range(90)]
    cfg = CausalVolIvFilterConfig(rv_short_window=5, rv_long_window=20, pct_lookback=30)
    full = apply_causal_vol_iv_filter(pnls, iv_series_pct=ivs, config=cfg)
    assert full.execution_blocked is True
    for k in (25, 50, 75):
        pref = apply_causal_vol_iv_filter(pnls[:k], iv_series_pct=ivs[:k], config=cfg)
        assert pref.scales == full.scales[:k]
        assert pref.filtered_daily_pnl == full.filtered_daily_pnl[:k]

    # Rolling Black-76 simulations: strict Decimal, exact accounting, 2x <= 1x, blocked.
    candles = _synthetic_candles("RI_CONT", 140, base_px=Decimal("100000.00"))
    for kind in ("protective_put", "zero_cost_collar", "credit_put_spread", "credit_call_spread"):
        r1 = simulate_option_overlay(
            candles,
            OptionOverlaySimConfig(
                strategy_kind=kind,
                point_value=Decimal("1.6689"),
                option_half_spread_pct=Decimal("0.08"),
                friction_mult=Decimal("1.0"),
            ),
        )
        assert r1.execution_blocked is True
        assert r1.accounting_ok is True
        assert isinstance(r1.net_pnl_rub, Decimal)
        assert r1.final_equity_rub == q2(r1.initial_capital_rub + r1.net_pnl_rub)
        assert r1.net_pnl_rub == q2(r1.gross_pnl_rub - r1.fees_rub - r1.slippage_rub)
        assert r1.stress_2x_net_pnl_rub <= r1.net_pnl_rub


def test_structural_preset_shadow_only_idempotent_and_preserves_existing(tmp_path: Path) -> None:
    app = _make_app(tmp_path, mode=BrokerMode.PAPER)
    with TestClient(app) as client:
        # Deploy PA4 + Tactical first to confirm neither is altered or deleted.
        r_pa = client.post("/api/v1/bots/presets/sandbox-portable-alpha")
        assert r_pa.status_code == 200
        r_tact = client.post("/api/v1/bots/presets/sandbox-tactical-near-term")
        assert r_tact.status_code == 200

        r1 = client.post("/api/v1/bots/presets/sandbox-structural-alpha")
        assert r1.status_code == 200
        p1 = r1.json()
        assert p1["preset"] == "sandbox-structural-alpha"
        assert p1["mode"] == "SHADOW"
        assert p1["created_count"] == 1
        assert p1["total_bots"] == 1
        assert all(b["mode"] == "SHADOW" for b in p1["bots"])
        assert p1["bots"][0]["bot_id"] == "struct_perp_short_carry_1d"
        assert p1["bots"][0]["strategy_id"] == "structural_perp_short_carry_trend"
        assert len(p1["excluded_sleeves"]) >= 5

        # Idempotent second call.
        r2 = client.post("/api/v1/bots/presets/sandbox-structural-alpha")
        assert r2.status_code == 200
        assert r2.json()["created_count"] == 0

        # PA4 & Tactical bots remain intact.
        status = client.get("/api/v1/autopilot/status").json()
        t_bots = {b["bot_id"] for b in status["bots"]}
        assert "pa_core_vol_squeeze_1d" in t_bots
        assert "tact_forts_vol_squeeze_1d" in t_bots
        assert "struct_perp_short_carry_1d" in t_bots


def test_structural_preset_blocked_in_live_readonly_and_kill_switch(tmp_path: Path) -> None:
    for mode, allow_live in (
        (BrokerMode.TINVEST_LIVE, True),
        (BrokerMode.TINVEST_READONLY, False),
    ):
        app = _make_app(tmp_path / mode.value, mode=mode, allow_live=allow_live)
        with TestClient(app) as client:
            app.state.bot_runner._broker_mode_provider = lambda m=mode: m
            r = client.post("/api/v1/bots/presets/sandbox-structural-alpha")
            assert r.status_code == 409
            drift = client.get("/api/v1/bots/drift").json()
            assert any(ev["event_type"] == "ai_to_money_blocked" for ev in drift.get("events", []))

    app_ks = _make_app(tmp_path / "ks", mode=BrokerMode.PAPER)
    with TestClient(app_ks) as client:
        ks_resp = client.post("/api/v1/risk/kill-switch", json={"active": True, "reason": "test"})
        assert ks_resp.status_code == 200
        r = client.post("/api/v1/bots/presets/sandbox-structural-alpha")
        assert r.status_code == 409


def test_alpha_playbook_offline_widget_citations_and_matching(tmp_path: Path) -> None:
    app = _make_app(tmp_path, mode=BrokerMode.PAPER)
    with TestClient(app) as client:
        list_resp = client.get("/api/v1/ai/playbooks")
        assert list_resp.status_code == 200
        slugs = {pb["slug"] for pb in list_resp.json()}
        assert "альфа" in slugs

        run_resp = client.post(
            "/api/v1/ai/playbooks/альфа/run",
            json={"active_ticker": "IMOEXF", "timeframe": "1d", "attached_widgets": []},
        )
        assert run_resp.status_code == 200
        data = run_resp.json()
        assert data["slug"] == "альфа"
        assert data["execution_blocked"] is True
        assert data["provider"] == "deterministic"
        assert data["pinnable_widget"] is not None
        assert data["pinnable_widget"]["renderer"] == "comparison_table"
        assert len(data["citations"]) >= 4
        assert "16.16%" in data["markdown"]
        assert "MARGIN_SAFE" in data["markdown"]

    svc = AiPlaybookService(app.state.session_factory)
    matched = svc.match_skill_for_prompt("Покажи структурная альфа и граница капитала")
    assert matched is not None
    assert matched.slug == "альфа"
