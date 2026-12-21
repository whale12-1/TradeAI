"""Stage 17D comprehensive tests: pairs audit, CapitalBudget, TSMOM, and BasisCarryCollector."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.bots.basis_collector import BasisCarryCollector, compute_basis_metrics
from src.bots.pairs_and_rotation import PairsZScoreConfig, run_pairs_zscore_replay
from src.bots.portfolio_vol import PortfolioVolTargeter, VolTargetConfig
from src.bots.runner import BotRunnerService
from src.bots.strategies import STRATEGIES_BY_ID, build_bar_contexts
from src.bots.tsmom import (
    TsmomConfig,
    compute_causal_tsmom_signal_series,
    run_forts_tsmom_replay,
    should_rebalance_lots,
)
from src.core.config import Settings
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import ZERO, Candle, Timeframe, q2


def _make_candles(
    ticker: str,
    closes: list[Decimal],
    *,
    start: datetime = datetime(2024, 1, 1, 7, 0, tzinfo=UTC),
) -> list[Candle]:
    out: list[Candle] = []
    prev = closes[0]
    for i, c in enumerate(closes):
        ts = start + timedelta(days=i)
        hi = max(prev, c) * Decimal("1.005")
        lo = min(prev, c) * Decimal("0.995")
        out.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=ts,
                open=q2(prev),
                high=q2(hi),
                low=q2(lo),
                close=q2(c),
                volume=Decimal("10000"),
            )
        )
        prev = c
    return out


def test_long_only_switch_carries_real_underlying_drawdown_not_free_short() -> None:
    """When both stocks fall, long_only_switch MUST suffer real underlying loss (no free short)."""
    closes_a: list[Decimal] = []
    closes_b: list[Decimal] = []
    for i in range(110):
        base = Decimal("200") - Decimal(i) * Decimal("0.1")
        # Create a sharp dislocation on bar 75 where A drops below B (z < -2 -> BUY A)
        if i < 75:
            closes_a.append(base)
            closes_b.append(base)
        elif i == 75:
            closes_a.append(base * Decimal("0.94"))
            closes_b.append(base)
        else:
            # Both crash by -30% together while spread converges back
            crash = base * Decimal("0.70")
            closes_a.append(crash)
            closes_b.append(crash)
    ca = _make_candles("SBER", closes_a)
    cb = _make_candles("SBERP", closes_b)
    res = run_pairs_zscore_replay(
        ca,
        cb,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_only_switch",
            allocation_pct=Decimal("100.00"),
            lookback=40,
            entry_z=Decimal("1.50"),
            exit_z=Decimal("0.30"),
            max_hold_bars=20,
            record_trades=True,
        ),
    )
    assert res.accounting_ok
    assert res.trades_count >= 1
    assert res.net_pnl_rub < ZERO
    assert res.max_dd_pct > Decimal("10.00")
    assert q2(sum(res.daily_pnl.values(), ZERO)) == res.net_pnl_rub
    assert res.in_market_pct > ZERO
    assert len(res.trades) == res.trades_count


def test_pairs_equity_long_short_charges_daily_borrow_fee() -> None:
    """Market-neutral equity long_short must charge daily short borrow fee (funding_debit > 0)."""
    closes_a = [Decimal("200") + Decimal((i % 5) - 2) for i in range(100)]
    closes_b = [Decimal("200") for _ in range(100)]
    closes_a[65] = Decimal("220")
    closes_b[65] = Decimal("198")
    ca = _make_candles("SBER", closes_a)
    cb = _make_candles("SBERP", closes_b)
    res_0 = run_pairs_zscore_replay(
        ca,
        cb,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_short",
            lookback=40,
            entry_z=Decimal("1.50"),
            equity_short_borrow_annual_pct=ZERO,
        ),
    )
    res_16 = run_pairs_zscore_replay(
        ca,
        cb,
        PairsZScoreConfig(
            ticker_a="SBER",
            ticker_b="SBERP",
            mode="long_short",
            lookback=40,
            entry_z=Decimal("1.50"),
            equity_short_borrow_annual_pct=Decimal("16.00"),
        ),
    )
    assert res_0.accounting_ok and res_16.accounting_ok
    assert res_0.funding_debit_rub == ZERO
    assert res_16.funding_debit_rub > ZERO
    assert res_16.net_pnl_rub < res_0.net_pnl_rub
    assert q2(sum(res_16.daily_pnl.values(), ZERO)) == res_16.net_pnl_rub


def test_capital_budget_zero_overlay_for_100pct_spot_and_exact_hybrid_share() -> None:
    """100% spot_cash legs MUST receive 0.00 LQDT Cash-Overlay; 70/30 hybrid gets 56%."""
    days = [
        (datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=i)).date().isoformat() for i in range(40)
    ]
    flat_pnl = {d: Decimal("100.00") for d in days}
    lqdt_rets = {d: Decimal("0.0005") for d in days}
    vt = PortfolioVolTargeter(
        VolTargetConfig(target_annual_vol_pct=Decimal("10.00"), cash_overlay_share=Decimal("0.80"))
    )

    spot_only = vt.combine(
        label="spot_only",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"xmom": flat_pnl},
        strategy_capital_class={"xmom": "spot_cash"},
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=False,
    )
    assert spot_only.effective_overlay_share == ZERO
    assert spot_only.cash_overlay_income_rub == ZERO
    assert spot_only.final_equity_with_overlay_rub == spot_only.final_equity_rub

    futures_only = vt.combine(
        label="futures_only",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"trio": flat_pnl},
        strategy_capital_class={"trio": "margin_futures"},
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=False,
    )
    assert futures_only.effective_overlay_share == Decimal("0.8000")
    assert futures_only.cash_overlay_income_rub > ZERO

    hybrid = vt.combine(
        label="hybrid_70_30",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"forts": flat_pnl, "spot": flat_pnl},
        strategy_weights={"forts": Decimal("0.70"), "spot": Decimal("0.30")},
        strategy_capital_class={"forts": "margin_futures", "spot": "spot_cash"},
        cash_overlay_daily_returns=lqdt_rets,
        use_vol_targeting=False,
    )
    assert hybrid.effective_overlay_share == Decimal("0.5600")
    assert ZERO < hybrid.cash_overlay_income_rub < futures_only.cash_overlay_income_rub


def test_tsmom_prefix_invariance_exact_accounting_and_buffer_reduces_trades() -> None:
    """TSMOM signals must be strictly prefix-invariant; 30% buffer cuts trade count vs 0%."""
    closes = [
        Decimal("100") + Decimal(i) * Decimal("0.25") + Decimal(((i * 7) % 11) - 5) * Decimal("0.6")
        for i in range(220)
    ]
    cut = 160
    mutated = list(closes)
    for i in range(cut + 1, len(mutated)):
        mutated[i] = mutated[i] * Decimal("3") if i % 2 == 0 else mutated[i] * Decimal("0.3")

    sig_a, vol_a = compute_causal_tsmom_signal_series(closes)
    sig_b, vol_b = compute_causal_tsmom_signal_series(mutated)
    assert sig_a[: cut + 1] == sig_b[: cut + 1]
    assert vol_a[: cut + 1] == vol_b[: cut + 1]

    # Strategy registered in global registry and fires on a clean trend
    assert "forts_tsmom_continuous" in STRATEGIES_BY_ID
    trend_closes = [Decimal("100") + Decimal(i) * Decimal("0.8") for i in range(180)]
    trend_ctxs = build_bar_contexts(_make_candles("IMOEXF", trend_closes))
    assert any(STRATEGIES_BY_ID["forts_tsmom_continuous"].on_bar(c) is not None for c in trend_ctxs)

    # Rebalance buffer deadband check
    assert not should_rebalance_lots(10, 11, Decimal("0.30"))
    assert should_rebalance_lots(10, 15, Decimal("0.30"))
    assert should_rebalance_lots(10, -2, Decimal("0.30"))
    assert should_rebalance_lots(5, 0, Decimal("0.30"))

    # Full replay accounting + buffer trade reduction check
    candles_map = {
        "IMOEXF": _make_candles("IMOEXF", closes),
        "CNYRUBF": _make_candles(
            "CNYRUBF",
            [
                Decimal("12.0")
                + Decimal(i) * Decimal("0.01")
                + Decimal((i % 7) - 3) * Decimal("0.08")
                for i in range(220)
            ],
        ),
        "GLDRUBF": _make_candles(
            "GLDRUBF",
            [
                Decimal("7000") + Decimal(i) * Decimal("8") + Decimal((i % 9) - 4) * Decimal("45")
                for i in range(220)
            ],
        ),
    }
    r_buf0 = run_forts_tsmom_replay(
        candles_map,
        config=TsmomConfig(
            target_annual_vol_pct=Decimal("20.00"),
            rebalance_buffer_pct=Decimal("0.00"),
            max_gross_leverage=Decimal("4.00"),
        ),
        label="buf0",
    )
    r_buf30 = run_forts_tsmom_replay(
        candles_map,
        config=TsmomConfig(
            target_annual_vol_pct=Decimal("20.00"),
            rebalance_buffer_pct=Decimal("0.30"),
            max_gross_leverage=Decimal("4.00"),
        ),
        label="buf30",
    )
    assert r_buf0.accounting_ok and r_buf30.accounting_ok
    assert q2(sum(r_buf0.daily_pnl.values(), ZERO)) == r_buf0.net_pnl_rub
    assert q2(sum(r_buf30.daily_pnl.values(), ZERO)) == r_buf30.net_pnl_rub
    assert r_buf30.trades_count <= r_buf0.trades_count


def test_basis_collector_sqlite_resilience_and_radar_endpoint(tmp_path: Path) -> None:
    """BasisCarryCollector handles missing quotes safely and serves GET /autopilot/basis-radar."""
    basis_pct, ann_pct = compute_basis_metrics(Decimal("273.00"), Decimal("270.00"))
    assert basis_pct > ZERO
    assert ann_pct > basis_pct

    db_path = tmp_path / "state.db"
    engine = create_sqlite_engine(db_path)
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    collector = BasisCarryCollector(sf, market_store=MarketStore(tmp_path / "market"))

    def _partial_quotes(ticker: str) -> dict[str, str] | None:
        if ticker == "SBERF":
            return {"last": "273.50", "bid": "273.40", "ask": "273.60"}
        if ticker == "SBER":
            return {"last": "270.00", "bid": "269.95", "ask": "270.05"}
        # Missing GAZPF/GAZP/IMOEXF must not raise
        return None

    saved = collector.collect_once(
        _partial_quotes, now_utc=datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
    )
    assert len(saved) == 1
    assert saved[0]["perp_ticker"] == "SBERF"
    assert saved[0]["spot_ticker"] == "SBER"
    assert Decimal(saved[0]["basis_pct"]) > ZERO

    radar = collector.get_basis_radar(history_limit=5)
    assert radar["snapshots_count"] == 1
    assert len(radar["pairs"]) == 3

    # Verify HTTP endpoint via FastAPI TestClient
    settings = Settings(data_dir=tmp_path / "data")
    app = create_app(settings=settings, allow_live_moex=False)
    with TestClient(app) as client:
        resp = client.get("/api/v1/autopilot/basis-radar")
        assert resp.status_code == 200
        body = resp.json()
        assert "pairs" in body
        assert len(body["pairs"]) == 3
        assert "note_ru" in body


def test_pairs_preset_demoted_to_shadow_after_stage17d_audit(tmp_path: Path) -> None:
    """After Stage 17D beta audit, all pairs preset bots default strictly to SHADOW."""
    engine = create_sqlite_engine(tmp_path / "state.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    service = BotRunnerService(
        session_factory=make_session_factory(engine),
        market_store=MarketStore(tmp_path / "market"),
    )
    res = service.deploy_sandbox_pairs_preset()
    modes = {b["bot_id"]: b["mode"] for b in res["bots"]}
    assert modes["pairs_sber_sberp"] == "SHADOW"
    assert modes["pairs_sngs_sngsp"] == "SHADOW"
    assert modes["pairs_fx_usdrubf_cnyrubf"] == "SHADOW"
