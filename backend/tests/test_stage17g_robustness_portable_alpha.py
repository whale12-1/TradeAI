"""Stage 17G tests: robustness engine, live E2C_FILTERED parity, Portable Alpha preset."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.api.routers.bots import create_bots_router
from src.bots.robustness import (
    PlateauPoint,
    compute_deflated_sharpe_ratio,
    compute_yearly_breakdown,
    evaluate_parameter_plateau,
    run_block_bootstrap,
)
from src.bots.runner import (
    AutopilotBotCreateRequest,
    BotBlockedError,
    BotRunnerService,
)
from src.bots.strategies import BarContext, BotStrategy, Signal
from src.db.bot_store import BotConfigRecord, init_bot_db
from src.db.sqlite import Base
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe


def _make_daily_dates_and_pnls(
    n_days_per_year: int = 250,
) -> tuple[list[str], list[Decimal], dict[str, Decimal]]:
    dates: list[str] = []
    pnls: list[Decimal] = []
    ov: dict[str, Decimal] = {}
    for year in (2022, 2023, 2024):
        d = datetime(year, 1, 3, tzinfo=UTC)
        for i in range(n_days_per_year):
            ds = (d + timedelta(days=i)).date().isoformat()
            dates.append(ds)
            pnls.append(Decimal("1200.00") if i % 2 == 0 else Decimal("-200.00"))
            ov[ds] = Decimal("0.0005")
    return dates, pnls, ov


def test_compute_yearly_breakdown_balanced_and_concentrated() -> None:
    dates, pnls, ov = _make_daily_dates_and_pnls(n_days_per_year=120)
    s2x_pnls = [p - Decimal("100.00") for p in pnls]
    rep = compute_yearly_breakdown(
        dates,
        pnls,
        initial_capital_rub=Decimal("1000000.00"),
        overlay_daily_returns=ov,
        overlay_share=Decimal("0.80"),
        stress2x_daily_pnls=s2x_pnls,
    )
    assert rep.total_years == 3
    assert rep.positive_years_count == 3
    assert rep.concentration_risk is False
    assert rep.max_year_share_pct is not None
    assert rep.max_year_share_pct < Decimal("40.00")
    for row in rep.years:
        assert row.overlay_return_pct > row.raw_return_pct
        assert row.stress2x_raw_return_pct is not None
        assert row.stress2x_raw_return_pct < row.raw_return_pct
        assert row.sharpe is not None

    # Single dominant year triggers concentration_risk (> 60%).
    conc_pnls = [Decimal("5000.00") if d.startswith("2024") else Decimal("50.00") for d in dates]
    conc_rep = compute_yearly_breakdown(dates, conc_pnls, initial_capital_rub=Decimal("1000000.00"))
    assert conc_rep.concentration_risk is True
    assert conc_rep.max_year_share_pct is not None
    assert conc_rep.max_year_share_pct > Decimal("60.00")


def test_deflated_sharpe_ratio_strictly_decreases_with_n_trials() -> None:
    # Realistic noisy return stream with SR_ann ~ 1.1 so DSR stays strictly inside (0, 1).
    pattern = [
        Decimal("0.0120"),
        Decimal("-0.0105"),
        Decimal("0.0085"),
        Decimal("-0.0090"),
        Decimal("0.0055"),
        Decimal("-0.0040"),
        Decimal("0.0010"),
        Decimal("-0.0020"),
        Decimal("0.0045"),
        Decimal("-0.0035"),
    ]
    rets = [pattern[i % len(pattern)] for i in range(1000)]
    dsr_1 = compute_deflated_sharpe_ratio(rets, n_trials=1)
    dsr_10 = compute_deflated_sharpe_ratio(rets, n_trials=10)
    dsr_60 = compute_deflated_sharpe_ratio(rets, n_trials=60)
    dsr_100 = compute_deflated_sharpe_ratio(rets, n_trials=100)

    assert dsr_1.expected_max_daily_sharpe == ZERO
    assert dsr_1.expected_max_daily_sharpe < dsr_10.expected_max_daily_sharpe
    assert dsr_10.expected_max_daily_sharpe < dsr_60.expected_max_daily_sharpe
    assert dsr_60.expected_max_daily_sharpe < dsr_100.expected_max_daily_sharpe

    assert dsr_1.dsr_prob > dsr_10.dsr_prob
    assert dsr_10.dsr_prob > dsr_60.dsr_prob
    assert dsr_60.dsr_prob > dsr_100.dsr_prob

    # Weak stream under heavy multiple testing is flagged OVERFIT_RISK.
    weak_rets = [Decimal("0.0080") if i % 2 == 0 else Decimal("-0.0079") for i in range(500)]
    weak_dsr = compute_deflated_sharpe_ratio(weak_rets, n_trials=60)
    assert weak_dsr.verdict == "OVERFIT_RISK"
    assert weak_dsr.dsr_prob < Decimal("0.75")


def test_run_block_bootstrap_deterministic_with_seed_42() -> None:
    # Non-periodic regime stream (winning trend + losing drawdown clusters).
    rets = [Decimal("0.0150") if (i // 20) % 3 == 0 else Decimal("-0.0060") for i in range(300)]
    ov_rets = [Decimal("0.0005")] * len(rets)
    s2x_rets = [r - Decimal("0.0002") for r in rets]

    a = run_block_bootstrap(
        rets,
        overlay_daily_returns=ov_rets,
        stress2x_daily_returns=s2x_rets,
        n_simulations=200,
        block_size=10,
        seed=42,
    )
    b = run_block_bootstrap(
        rets,
        overlay_daily_returns=ov_rets,
        stress2x_daily_returns=s2x_rets,
        n_simulations=200,
        block_size=10,
        seed=42,
    )
    c = run_block_bootstrap(
        rets,
        overlay_daily_returns=ov_rets,
        stress2x_daily_returns=s2x_rets,
        n_simulations=200,
        block_size=10,
        seed=99,
    )
    assert a == b
    assert a.median_max_dd_pct <= a.p95_max_dd_pct <= a.worst_max_dd_pct
    assert Decimal("0") <= a.prob_raw_cagr_pos_pct <= Decimal("100")
    assert Decimal("0") <= a.prob_overlay_gt_cbr_pct <= Decimal("100")
    assert a.prob_stress2x_pos_pct is not None
    assert (a.median_raw_cagr_pct, a.p95_max_dd_pct) != (
        c.median_raw_cagr_pct,
        c.p95_max_dd_pct,
    )


def test_evaluate_parameter_plateau_verdicts() -> None:
    robust = evaluate_parameter_plateau(
        [
            PlateauPoint(
                label=f"p{i}",
                param_name="e2c",
                param_value=str(i),
                sharpe=Decimal("1.10") + Decimal("0.05") * i,
                daily_t_stat=Decimal("2.10"),
                raw_cagr_pct=Decimal("8.00"),
                overlay_cagr_pct=Decimal("18.00"),
                stress2x_raw_cagr_pct=Decimal("4.50"),
                max_dd_pct=Decimal("6.00"),
            )
            for i in range(4)
        ]
    )
    assert robust.plateau_verdict == "ROBUST_PLATEAU"
    assert robust.all_stress2x_positive is True

    fragile = evaluate_parameter_plateau(
        [
            PlateauPoint(
                label="p0",
                param_name="e2c",
                param_value="0",
                sharpe=Decimal("0.20"),
                daily_t_stat=Decimal("0.40"),
                raw_cagr_pct=Decimal("1.00"),
                overlay_cagr_pct=Decimal("10.00"),
                stress2x_raw_cagr_pct=Decimal("-2.00"),
                max_dd_pct=Decimal("12.00"),
            ),
            PlateauPoint(
                label="p1",
                param_name="e2c",
                param_value="1",
                sharpe=Decimal("1.40"),
                daily_t_stat=Decimal("2.20"),
                raw_cagr_pct=Decimal("9.00"),
                overlay_cagr_pct=Decimal("19.00"),
                stress2x_raw_cagr_pct=Decimal("4.00"),
                max_dd_pct=Decimal("5.00"),
            ),
        ]
    )
    assert fragile.plateau_verdict == "FRAGILE_PEAK"
    assert fragile.all_stress2x_positive is False


class _FakeMarketStore:
    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles

    def get_candles(self, ticker: str, tf: Timeframe, limit: int = 250) -> list[Candle]:
        return list(self._candles[-limit:])


class _AlwaysLongStrategy(BotStrategy):
    id = "volatility_squeeze"
    name_ru = "Test Always Long"
    description_ru = "Test strategy"

    def on_bar(self, ctx: BarContext) -> Signal | None:
        return Signal(direction="LONG", reason="test_signal")


def _make_narrow_candles(ticker: str, count: int = 40) -> list[Candle]:
    base = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
    out: list[Candle] = []
    for i in range(count):
        px = Decimal("2700.00")
        out.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=base + timedelta(days=i),
                open=px,
                high=px + Decimal("2.00"),
                low=px - Decimal("2.00"),
                close=px,
                volume=Decimal("1000"),
            )
        )
    return out


def _make_runner(
    tmp_path: Path,
    candles: list[Candle],
    mode_holder: dict[str, str],
    order_calls: list[dict[str, Any]],
) -> tuple[BotRunnerService, sessionmaker[Any]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    init_bot_db(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def _order_handler(sig: dict[str, Any]) -> dict[str, Any]:
        order_calls.append(sig)
        return {"status": "SANDBOX_SUBMITTED", "lots": 1, "slippage_bps": "1.50"}

    svc = BotRunnerService(
        session_factory=session_factory,
        market_store=_FakeMarketStore(candles),
        broker_mode_provider=lambda: BrokerMode(mode_holder["mode"]),
        kill_switch_provider=lambda: False,
        paper_order_handler=_order_handler,
    )
    return svc, session_factory


def test_live_runner_e2c_filtered_blocks_narrow_atr_signal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _make_narrow_candles("IMOEXF", count=40)
    mode_holder = {"mode": "tinvest_sandbox"}
    order_calls: list[dict[str, Any]] = []
    svc, _sf = _make_runner(tmp_path, candles, mode_holder, order_calls)

    monkeypatch.setattr(svc, "_build_strategy_for_config", lambda _sid, _cfg: _AlwaysLongStrategy())

    svc.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="e2c_test_bot",
            name_ru="E2C Test",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=["IMOEXF"],
            execution_mode="market_open",
            risk_pct=Decimal("1.00"),
            min_atr_to_cost_ratio=Decimal("4.00"),
            mode="PAPER",
        )
    )

    # Narrow ATR (4 RUB on 2700 ≈ 14.8 bps) vs round-trip + 8d funding (~44+ bps) -> E2C_FILTERED
    now_after = candles[-1].ts + timedelta(days=2)
    emitted = asyncio.run(svc.run_live_cycle(closed_bar_only=True, now_utc=now_after))
    assert len(emitted) == 1
    assert emitted[0]["execution_status"] == "E2C_FILTERED"
    assert order_calls == []

    status = svc.get_autopilot_status()
    ft = status["forward_test"]
    assert ft["e2c_filtered_count"] == 1
    assert ft["signals_total"] == 1
    assert ft["target_days"] == 20
    assert status["bots"][0]["min_atr_to_cost_ratio"] == "4.00"
    assert any("E2C" in lbl for lbl in status["bots"][0]["active_layers"])


def test_portable_alpha_preset_idempotent_and_live_blocked(tmp_path: Path) -> None:
    mode_holder = {"mode": "tinvest_sandbox"}
    order_calls: list[dict[str, Any]] = []
    svc, session_factory = _make_runner(
        tmp_path, _make_narrow_candles("IMOEXF"), mode_holder, order_calls
    )

    app = FastAPI()
    app.include_router(create_bots_router(svc))
    client = TestClient(app)

    r1 = client.post("/api/v1/bots/presets/sandbox-portable-alpha")
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["preset"] == "sandbox-portable-alpha"
    assert body1["created_count"] == 4
    assert body1["total_bots"] == 4
    assert body1["allocation_mode"] == "risk_parity"
    assert body1["target_annual_vol_pct"] == "12.00"
    assert body1["max_vol_scale"] == "3.00"

    by_id = {b["bot_id"]: b for b in body1["bots"]}
    # Only PROMOTED_SHADOW legs get PAPER; CANDIDATE_WATCH commodities stay strictly SHADOW.
    assert by_id["pa_core_vol_squeeze_1d"]["mode"] == "PAPER"
    assert by_id["pa_core_vol_squeeze_1d"]["min_atr_to_cost_ratio"] == "4.00"
    assert by_id["pa_core_carry_trend_1d"]["mode"] == "PAPER"
    assert by_id["pa_core_carry_trend_1d"]["min_atr_to_cost_ratio"] is None
    assert by_id["pa_comm_vol_squeeze_1d"]["mode"] == "SHADOW"
    assert by_id["pa_comm_donchian_1d"]["mode"] == "SHADOW"

    # Simulate an open position & server stop on one bot, then re-deploy idempotently.
    fake_pos = json.dumps({"status": "OPEN", "ticker": "IMOEXF", "lots": 2})
    with session_factory() as session:
        cfg = session.get(BotConfigRecord, "pa_core_vol_squeeze_1d")
        assert cfg is not None
        cfg.open_position_json = fake_pos
        cfg.broker_stop_order_id = "stop_keep_123"
        session.commit()

    r2 = client.post("/api/v1/bots/presets/sandbox-portable-alpha")
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["created_count"] == 0
    assert body2["total_bots"] == 4
    with session_factory() as session:
        cfg2 = session.get(BotConfigRecord, "pa_core_vol_squeeze_1d")
        assert cfg2 is not None
        assert cfg2.open_position_json == fake_pos
        assert cfg2.broker_stop_order_id == "stop_keep_123"

    # Hard-blocked in tinvest_live (AI-to-Money wall).
    mode_holder["mode"] = "tinvest_live"
    r_live = client.post("/api/v1/bots/presets/sandbox-portable-alpha")
    assert r_live.status_code == 409
    with pytest.raises(BotBlockedError):
        svc.deploy_sandbox_portable_alpha_preset()
