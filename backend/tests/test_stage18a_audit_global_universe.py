"""Stage 18A regression tests: audit fixes, decomposition, global universe, and options spec."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.ai.copilot import _extract_order_intent, parse_mentions
from src.api.routers.bots import create_bots_router
from src.api.routers.market import create_market_router
from src.bots import evaluator, evaluator_accounting, runner
from src.bots.runner import (
    BotBlockedError,
    BotRunnerService,
    compute_one_r_lots,
)
from src.db.bot_store import init_bot_db
from src.db.sqlite import init_sqlite_db
from src.domain.instruments import get_instrument_spec
from src.domain.models import ZERO, BrokerMode, Timeframe
from src.domain.options import OptionChainSnapshot, OptionContractSpec
from src.domain.universe import (
    FX_G10_CONTINUOUS_TICKERS,
    GLOBAL_EQUITY_CONTINUOUS_TICKERS,
    GLOBAL_MACRO_CONTINUOUS_TICKERS,
    RU_MACRO_CONTINUOUS_TICKERS,
    get_ticker_meta,
)


def _make_runner(broker_mode: BrokerMode = BrokerMode.TINVEST_SANDBOX) -> BotRunnerService:
    engine = create_engine(
        "sqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_sqlite_db(engine)
    init_bot_db(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    return BotRunnerService(
        session_factory=session_factory,
        market_store=None,
        broker_mode_provider=lambda: broker_mode,
    )


def test_decomposition_reexports_backwards_compatible() -> None:
    """All symbols extracted from evaluator.py and runner.py remain importable."""
    assert evaluator.GateConfig is evaluator_accounting.GateConfig
    assert evaluator.ReplayConfig is evaluator_accounting.ReplayConfig
    assert evaluator.TradeSim is evaluator_accounting.TradeSim
    assert evaluator.stress_2x_trade_net is evaluator_accounting.stress_2x_trade_net
    assert evaluator.compute_daily_equity_stats is evaluator_accounting.compute_daily_equity_stats
    assert evaluator.compute_avg_pairwise_corr is evaluator_accounting.compute_avg_pairwise_corr
    assert callable(runner.compute_one_r_lots)
    assert callable(compute_one_r_lots)
    assert hasattr(runner.BotRunnerService, "deploy_sandbox_global_macro_preset")
    assert hasattr(runner.BotRunnerService, "deploy_sandbox_portable_alpha_preset")
    assert hasattr(runner.BotRunnerService, "reconcile_positions_on_boot")


def test_sqlite_composite_indexes_created() -> None:
    """Stage 18A composite indexes exist on bot_drift_events and perpetual_basis_snapshots."""
    engine = create_engine(
        "sqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_bot_db(engine)
    insp = inspect(engine)
    drift_idx = {i["name"] for i in insp.get_indexes("bot_drift_events")}
    basis_idx = {i["name"] for i in insp.get_indexes("perpetual_basis_snapshots")}
    assert "ix_bot_drift_events_bot_created" in drift_idx
    assert "ix_bot_drift_events_type_created" in drift_idx
    assert "ix_perpetual_basis_perp_ts" in basis_idx


def test_copilot_bond_question_never_fabricates_foreign_mstrf_draft() -> None:
    """Analytical questions must NOT fabricate bogus DRAFT/BLOCK OrderDiffs (MSTRF bug)."""
    bond_prompt = (
        "Разбери выпуск облигации СамолетP13 (RU000A107RZ0, ISIN RU000A107RZ0): "
        "тип Корп., рейтинг VDO, YTM 10 152,68%, купон 21,00%, "
        "погашение через 0,09 лет, спред к КС +1013868 б.п.. "
        "Стоит ли покупать на 10 лотов?"
    )
    assert _extract_order_intent(bond_prompt, parse_mentions(bond_prompt), "MSTRF") is None
    assert (
        _extract_order_intent("Стоит ли купить SBER на 5 лотов?", parse_mentions("SBER"), "SBER")
        is None
    )
    # Unknown active ticker without mention must not fabricate a blocked draft either
    assert _extract_order_intent("Купи 5 лотов по 100", parse_mentions(""), "MSTRF") is None
    # Valid explicit order command still works identically
    ok = _extract_order_intent(
        "Купи @SBER 5 лотов лимиткой по 285",
        parse_mentions("Купи @SBER 5 лотов лимиткой по 285"),
        "SBER",
    )
    assert ok is not None
    assert ok["ticker"] == "SBER"
    assert ok["order_type"] == "LIMIT"
    assert ok["lots"] == 5


def test_global_continuous_futures_specs_and_clusters() -> None:
    """All 14 Stage 18A global macro series carry exact specs, 0 bps funding, and clusters."""
    assert len(GLOBAL_MACRO_CONTINUOUS_TICKERS) == 14
    for sym in GLOBAL_EQUITY_CONTINUOUS_TICKERS:
        spec = get_instrument_spec(sym)
        assert spec.is_continuous_future is True
        assert spec.risk_cluster == "GLOBAL_EQUITY"
        assert spec.default_long_funding_bps_per_day == ZERO
        assert spec.default_short_funding_bps_per_day == ZERO
        assert spec.point_value > ZERO
        assert get_ticker_meta(sym) is not None
    for sym in FX_G10_CONTINUOUS_TICKERS:
        spec = get_instrument_spec(sym)
        assert spec.is_continuous_future is True
        assert spec.risk_cluster == "FX_G10"
        assert spec.default_long_funding_bps_per_day == ZERO
        assert spec.point_value > ZERO
    for sym in RU_MACRO_CONTINUOUS_TICKERS:
        spec = get_instrument_spec(sym)
        assert spec.is_continuous_future is True
        assert spec.risk_cluster == "RU_MACRO"
        assert spec.default_long_funding_bps_per_day == ZERO
        assert spec.point_value > ZERO
    # Case-insensitive lookup for Si_CONT -> SI_CONT
    assert get_instrument_spec("Si_CONT").ticker == "SI_CONT"
    # Verify ETF additions
    for etf in ("LQDT", "TMON", "TMOS", "SBMX", "SBGB", "GOLD"):
        meta = get_ticker_meta(etf)
        assert meta is not None
        assert meta.asset_class == "etf"
        assert meta.board == "TQTF"


def test_option_contract_spec_strict_decimal() -> None:
    """OptionContractSpec enforces strict Decimal and rejects float/non-positive values."""
    opt = OptionContractSpec(
        ticker="SR300CB7",
        underlying="SBER",
        strike="300.00",  # type: ignore[arg-type]
        expiry_date=date(2027, 2, 17),
        option_type="CALL",
        settlement_type="SETTLEMENT",
        central_strike="300.00",  # type: ignore[arg-type]
        lot=1,
        price_step="1.0",  # type: ignore[arg-type]
        step_price="10.0",  # type: ignore[arg-type]
    )
    assert opt.board == "ROPD"
    assert opt.point_value == Decimal("10")
    assert opt.unit_multiplier == Decimal("10")

    snap = OptionChainSnapshot(
        underlying="SBER",
        expiry_date=date(2027, 2, 17),
        spot_price="298.50",  # type: ignore[arg-type]
        central_strike="300.00",  # type: ignore[arg-type]
        contracts=[opt],
    )
    dumped = snap.model_dump(mode="json")
    assert dumped["spot_price"] == "298.50"
    assert dumped["contracts"][0]["strike"] == "300.00"

    with pytest.raises(ValidationError):
        OptionContractSpec(
            ticker="SR300CB7",
            underlying="SBER",
            strike=300.0,  # type: ignore[arg-type]
            expiry_date=date(2027, 2, 17),
            option_type="CALL",
        )


def test_market_asset_classes_endpoint() -> None:
    """GET /api/v1/market/asset-classes exposes all asset classes including option."""

    class _FakeStore:
        def list_cached_tickers(self, _tf: Timeframe) -> list[str]:
            return ["SBER", "LQDT", "SF_CONT", "BR_CONT"]

    app = FastAPI()
    app.include_router(create_market_router(market_hub=None, market_store=_FakeStore()))
    client = TestClient(app)
    resp = client.get("/api/v1/market/asset-classes")
    assert resp.status_code == 200
    data = resp.json()
    by_id = {row["asset_class"]: row for row in data["classes"]}
    assert {
        "stock",
        "bond",
        "etf",
        "futures_perp",
        "futures_commodity",
        "futures_global",
        "neo_perp",
        "option",
    } <= set(by_id)
    assert by_id["option"]["board"] == "ROPD"
    assert by_id["futures_global"]["instruments_count"] == 14
    assert by_id["futures_global"]["cached_candles_count"] == 1
    assert by_id["etf"]["instruments_count"] == 6


def test_sandbox_global_macro_preset_shadow_only_and_live_blocked() -> None:
    """POST /api/v1/bots/presets/sandbox-global-macro deploys SHADOW only & blocks live."""
    svc = _make_runner(BrokerMode.TINVEST_SANDBOX)
    first = svc.deploy_sandbox_global_macro_preset()
    assert first["preset"] == "sandbox-global-macro"
    assert first["total_bots"] == 3
    assert all(b["mode"] == "SHADOW" for b in first["bots"])
    # Idempotent second call
    second = svc.deploy_sandbox_global_macro_preset()
    assert second["created_count"] == 0
    assert second["total_bots"] == 3

    # Hard-blocked in tinvest_live (AI-to-Money wall)
    live_svc = _make_runner(BrokerMode.TINVEST_LIVE)
    with pytest.raises(BotBlockedError):
        live_svc.deploy_sandbox_global_macro_preset()

    app = FastAPI()
    app.include_router(create_bots_router(live_svc))
    client = TestClient(app)
    resp = client.post("/api/v1/bots/presets/sandbox-global-macro")
    assert resp.status_code == 409
