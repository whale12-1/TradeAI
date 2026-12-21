"""Stage 17F tests: StrategyRiskParityAllocator, Edge-to-Cost gate, short funding & commodities."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.bots.evaluator import (
    GateConfig,
    PortfolioReplayConfig,
    ReplayConfig,
    evaluate_strategy_pair,
    run_portfolio_replay,
)
from src.bots.layers import compute_edge_to_cost_ratio
from src.bots.portfolio_vol import (
    PortfolioVolTargeter,
    RiskParityConfig,
    StrategyRiskParityAllocator,
    VolTargetConfig,
)
from src.bots.runner import (
    AutopilotBotCreateRequest,
    AutopilotPortfolioRiskUpdateRequest,
    BotBlockedError,
    BotRunnerService,
    compute_one_r_lots,
)
from src.bots.strategies import (
    BarContext,
    BotStrategy,
    Signal,
    build_bar_contexts,
)
from src.brokers.paper import PaperBrokerAdapter
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.sqlite import Base
from src.domain.instruments import InstrumentSpec, get_instrument_spec
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe, q4
from src.market_data.continuous_futures import COMMODITY_CONTINUOUS_TICKERS, COMMODITY_SERIES_SPECS


def _make_daily_series(
    n_days: int,
    step_fn: object,
    *,
    start: date = date(2025, 1, 2),
) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    cur = start
    for i in range(n_days):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        out[cur.isoformat()] = step_fn(i)  # type: ignore[operator]
        cur += timedelta(days=1)
    return out


def _make_candles(
    ticker: str,
    n: int,
    *,
    start_px: Decimal = Decimal("2700.0"),
    amp: Decimal = Decimal("10.0"),
) -> list[Candle]:
    start_dt = datetime(2025, 1, 2, 10, 0, tzinfo=UTC)
    out: list[Candle] = []
    px = start_px
    for i in range(n):
        ts = start_dt + timedelta(days=i)
        drift = Decimal("2.0") if (i % 5 != 0) else Decimal("-3.0")
        o = q4(px)
        c = q4(max(Decimal("100.0"), px + drift))
        h = q4(max(o, c) + amp)
        low_p = q4(min(o, c) - amp)
        out.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=ts,
                open=o,
                high=h,
                low=low_p,
                close=c,
                volume=Decimal("10000"),
            )
        )
        px = c
    return out


class _AlwaysLongEveryN(BotStrategy):
    id = "test_always_long_n"
    name_ru = "Test Always Long"
    description_ru = "Deterministic entry every 10 bars"

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx >= 20 and ctx.idx % 10 == 0:
            return Signal(direction="LONG", reason="test_entry")
        return None


class _AlwaysShortOnce(BotStrategy):
    id = "test_always_short_once"
    name_ru = "Test Always Short"
    description_ru = "Single deterministic short"

    def on_bar(self, ctx: BarContext) -> Signal | None:
        if ctx.idx == 15:
            return Signal(direction="SHORT", reason="test_short")
        return None


def test_risk_parity_prefix_invariance_and_bounds() -> None:
    """Weights on day t must be identical when future days t+1..T change dramatically."""
    alloc = StrategyRiskParityAllocator(
        RiskParityConfig(
            vol_lookback=60,
            min_observations=20,
            min_weight=Decimal("0.05"),
            max_weight=Decimal("0.45"),
            vol_floor=Decimal("0.0010"),
        )
    )
    quiet = _make_daily_series(
        90, lambda i: Decimal("2000") if i % 2 == 0 else Decimal("-2000")
    )  # 0.2% daily
    noisy = _make_daily_series(
        90, lambda i: Decimal("8000") if i % 2 == 0 else Decimal("-8000")
    )  # 0.8% daily (4x vol!)
    medium = _make_daily_series(
        90, lambda i: Decimal("4000") if i % 2 == 0 else Decimal("-4000")
    )  # 0.4% daily

    full_map = {"quiet": quiet, "medium": medium, "noisy": noisy}
    dates = sorted(quiet.keys())
    sched_full = alloc.compute_weight_series(
        full_map, initial_capital_rub=Decimal("1000000"), dates=dates
    )

    # Check prefix invariance at cut=70 with wildly mutated future days 70..89
    mutated = {
        "quiet": {
            d: (Decimal("99000") if i >= 70 else v) for i, (d, v) in enumerate(quiet.items())
        },
        "medium": {
            d: (Decimal("-55000") if i >= 70 else v) for i, (d, v) in enumerate(medium.items())
        },
        "noisy": {d: (Decimal("1000") if i >= 70 else v) for i, (d, v) in enumerate(noisy.items())},
    }
    sched_mut = alloc.compute_weight_series(
        mutated, initial_capital_rub=Decimal("1000000"), dates=dates
    )
    for d in dates[:71]:  # day 70 itself only sees 0..69 (lag 1)!
        assert sched_full[d] == sched_mut[d], f"Look-ahead leak at {d}"

    # Verify inverse-vol ordering, bounds, and exact simplex sum == 1.0000
    w_end = sched_full[dates[-1]]
    assert sum(w_end.values(), ZERO) == Decimal("1.0000")
    assert w_end["quiet"] > w_end["medium"] > w_end["noisy"]
    for w in w_end.values():
        assert Decimal("0.05") <= w <= Decimal("0.45")
    # quiet (0.2%) has 4x lower vol than noisy (0.8%), clamped to max_weight=0.45
    assert w_end["quiet"] == Decimal("0.4500")
    assert w_end["noisy"] < Decimal("0.25")


def test_portfolio_vol_targeter_risk_parity_accounting() -> None:
    quiet = _make_daily_series(80, lambda i: Decimal("3000") if i % 3 != 0 else Decimal("-1000"))
    noisy = _make_daily_series(80, lambda i: Decimal("12000") if i % 2 == 0 else Decimal("-11000"))
    mid = _make_daily_series(80, lambda i: Decimal("5000") if i % 2 == 0 else Decimal("-4000"))
    vt = PortfolioVolTargeter(VolTargetConfig(target_annual_vol_pct=Decimal("10.00")))
    res = vt.combine(
        label="RP test",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"quiet": quiet, "mid": mid, "noisy": noisy},
        strategy_capital_class={
            "quiet": "margin_futures",
            "mid": "margin_futures",
            "noisy": "margin_futures",
        },
        allocation_mode="risk_parity",
    )
    assert res.accounting_ok is True
    assert res.allocation_mode == "risk_parity"
    assert res.effective_overlay_share == Decimal("0.8000")
    assert res.avg_strategy_weights["quiet"] > res.avg_strategy_weights["noisy"]


def test_edge_to_cost_ratio_and_replay_filter() -> None:
    ratio_wide = compute_edge_to_cost_ratio(
        atr=Decimal("5.0"),
        close_price=Decimal("100.0"),  # 500 bps
        round_trip_commission_bps=Decimal("10.0"),
        round_trip_slippage_bps=Decimal("10.0"),
        daily_funding_bps=Decimal("3.0"),
        expected_holding_days=10,  # 30 bps -> total 50 bps
    )
    assert ratio_wide == Decimal("10.0000")

    # Negative funding (carry credit) must NEVER reduce friction
    ratio_credit = compute_edge_to_cost_ratio(
        atr=Decimal("2.0"),
        close_price=Decimal("100.0"),  # 200 bps
        round_trip_commission_bps=Decimal("10.0"),
        round_trip_slippage_bps=Decimal("10.0"),
        daily_funding_bps=Decimal("-5.0"),
        expected_holding_days=10,
    )
    assert ratio_credit == Decimal("10.0000")

    # Narrow ATR candles must be blocked when min_atr_to_cost_ratio is high
    narrow = _make_candles("IMOEXF", 80, start_px=Decimal("2700.0"), amp=Decimal("8.0"))
    ctxs = {"IMOEXF": build_bar_contexts(narrow)}
    cfg_off = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        commission_pct=Decimal("0.01"),
        base_slippage_pct=Decimal("0.05"),
        funding_preset="per_instrument_asymmetric",
        min_atr_to_cost_ratio=None,
    )
    cfg_strict = cfg_off.model_copy(
        update={"min_atr_to_cost_ratio": Decimal("6.0"), "expected_holding_days": 8}
    )
    res_off = run_portfolio_replay(ctxs, _AlwaysLongEveryN(), cfg_off, gate_config=GateConfig())
    res_strict = run_portfolio_replay(
        ctxs, _AlwaysLongEveryN(), cfg_strict, gate_config=GateConfig()
    )
    assert res_off.trades_count > 0
    assert res_strict.blocked_by_edge_to_cost > 0
    assert res_strict.trades_count < res_off.trades_count


def test_short_funding_asymmetric_floor_and_explicit_credit_regression() -> None:
    """Block 1 regression: asymmetric floors short credits at 0; explicit credits apply once."""
    spec = InstrumentSpec(
        ticker="TESTF",
        asset_class="forts_futures",
        board="RFUD",
        fee_model="fixed_rub_per_contract",
        fixed_rub_per_contract=Decimal("2.00"),
        lot_size=1,
        price_step=Decimal("0.01"),
        step_price=Decimal("1.00"),
        default_long_funding_bps_per_day=Decimal("5.00"),
        default_short_funding_bps_per_day=Decimal("-4.00"),  # hypothetical carry credit
        short_allowed=True,
    )
    long_bps, short_bps = spec.asymmetric_funding_bps()
    assert long_bps == Decimal("5.00")
    assert short_bps == ZERO  # conservatively floored -> explains Carry = 0 in Stage 17E

    # Explicit negative short funding DOES credit funding_credit_rub and is NOT doubled in Stress 2x
    candles = _make_candles("TESTF", 60, amp=Decimal("1.0"))
    cfg = ReplayConfig(
        ticker="TESTF",
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("20.0"),
        sl_atr_mult=Decimal("20.0"),
        time_exit_bars=10,
        allow_overnight=True,
        allow_short=True,
        short_funding_bps_per_day=Decimal("-5.00"),
        instrument_spec=spec,
    )
    outcome = evaluate_strategy_pair(candles, _AlwaysShortOnce(), cfg, gate_config=GateConfig())
    r = outcome.raw
    assert r.trades_count == 1
    assert r.funding_credit_rub > ZERO
    assert r.funding_debit_rub == ZERO
    expected_s2x = (
        r.gross_pnl_rub
        - Decimal("2") * (r.fees_rub + r.slippage_rub + r.funding_debit_rub)
        + r.funding_credit_rub
    )
    assert r.stress_2x_net_pnl_rub == expected_s2x


def test_runner_risk_parity_mode_and_live_block(tmp_path: Path) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    init_bot_db(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    mode_holder = {"mode": "tinvest_sandbox"}
    paper = PaperBrokerAdapter(session_factory=session_factory, seed_starter_positions=False)
    svc = BotRunnerService(
        session_factory=session_factory,
        market_store=MarketStore(tmp_path / "market"),
        broker_adapter_provider=lambda: paper,
        broker_mode_provider=lambda: BrokerMode(mode_holder["mode"]),
        kill_switch_provider=lambda: False,
    )
    svc.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="quiet_bot",
            name_ru="Quiet",
            strategy_id="forts_tsmom_continuous",
            timeframe=Timeframe.D1,
            tickers=["BR_CONT"],
            mode="SHADOW",
        )
    )
    svc.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="mid_bot",
            name_ru="Mid",
            strategy_id="volatility_squeeze",
            timeframe=Timeframe.D1,
            tickers=["IMOEXF"],
            mode="SHADOW",
        )
    )
    svc.create_autopilot_bot(
        AutopilotBotCreateRequest(
            bot_id="noisy_bot",
            name_ru="Noisy",
            strategy_id="donchian_breakout",
            timeframe=Timeframe.D1,
            tickers=["NG_CONT"],
            mode="SHADOW",
        )
    )

    status = svc.update_portfolio_risk_config(
        AutopilotPortfolioRiskUpdateRequest(allocation_mode="risk_parity")
    )
    assert status["portfolio_risk"]["allocation_mode"] == "risk_parity"
    assert len(status["bots"]) == 3

    # Verify quiet bot receives higher weight & multiplier than noisy bot when history is supplied.
    risk_with_hist = svc.get_portfolio_risk_status(
        bots_payload=status["bots"],
        bot_daily_returns={
            "quiet_bot": [Decimal("0.002") if i % 2 == 0 else Decimal("-0.002") for i in range(40)],
            "mid_bot": [Decimal("0.004") if i % 2 == 0 else Decimal("-0.004") for i in range(40)],
            "noisy_bot": [Decimal("0.008") if i % 2 == 0 else Decimal("-0.008") for i in range(40)],
        },
    )
    w = risk_with_hist["allocation_weights"]
    m = risk_with_hist["allocation_multipliers"]
    assert Decimal(w["quiet_bot"]) > Decimal(w["mid_bot"]) > Decimal(w["noisy_bot"])
    assert Decimal(m["quiet_bot"]) > Decimal("1.0")
    assert Decimal(m["noisy_bot"]) < Decimal("1.0")

    # Verify live sizing reflects risk_parity_multiplier cleanly via compute_one_r_lots
    spec = get_instrument_spec("IMOEXF")
    lots_noisy = compute_one_r_lots(
        Decimal("1000000"),
        Decimal("1.00"),
        Decimal("2700"),
        Decimal("2650"),
        spec,
        vol_scale=Decimal(m["noisy_bot"]),
    )
    lots_quiet = compute_one_r_lots(
        Decimal("1000000"),
        Decimal("1.00"),
        Decimal("2700"),
        Decimal("2650"),
        spec,
        vol_scale=Decimal(m["quiet_bot"]),
    )
    assert lots_quiet > lots_noisy

    # AI-to-Money wall remains hard-blocked in tinvest_live
    mode_holder["mode"] = "tinvest_live"
    try:
        svc.deploy_sandbox_commodities_preset()
        raise AssertionError("Expected BotBlockedError in tinvest_live")
    except BotBlockedError:
        pass


def test_expanded_commodity_specs_registered() -> None:
    expected = (
        "BR_CONT",
        "NG_CONT",
        "SV_CONT",
        "GD_CONT",
        "PT_CONT",
        "PD_CONT",
        "CE_CONT",
        "CC_CONT",
    )
    for sym in expected:
        assert sym in COMMODITY_CONTINUOUS_TICKERS
        assert sym in COMMODITY_SERIES_SPECS
        spec = get_instrument_spec(sym)
        assert spec.is_continuous_future is True
        assert spec.default_long_funding_bps_per_day == ZERO
        assert spec.default_short_funding_bps_per_day == ZERO
        assert spec.point_value > ZERO
        assert spec.active_front_contract is not None
    assert get_instrument_spec("CC_CONT").risk_cluster == "COMMODITIES_AGRI"
    assert get_instrument_spec("PT_CONT").risk_cluster == "COMMODITIES_METALS"
    assert get_instrument_spec("PD_CONT").risk_cluster == "COMMODITIES_METALS"
    assert get_instrument_spec("CE_CONT").risk_cluster == "COMMODITIES_METALS"
