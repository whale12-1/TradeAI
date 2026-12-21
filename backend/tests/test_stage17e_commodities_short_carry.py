"""Stage 17E tests: Continuous Futures Stitcher, Short-Carry, front-month resolver & preset."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.bots.evaluator import GateConfig, PortfolioReplayConfig, run_portfolio_replay
from src.bots.runner import BotBlockedError, BotRunnerService
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    STRATEGIES,
    BotStrategy,
    FortsParabolicShortCarryStrategy,
    Signal,
    build_bar_contexts,
)
from src.bots.tsmom import TsmomConfig, run_forts_tsmom_replay
from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest import select_front_month_contract
from src.db.bot_store import BotBase
from src.db.market_store import MarketStore
from src.db.sqlite import Base
from src.domain.instruments import get_instrument_spec
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe, q2
from src.market_data.continuous_futures import (
    ContractBar,
    FuturesContractData,
    generate_contract_codes,
    stitch_continuous_futures,
)


def _weekdays(start: date, count: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


class _AlwaysBuyOnceStrategy(BotStrategy):
    id = "test_buy_once_stage17e"
    name_ru = "Test Buy Once"
    description_ru = "Emits one LONG signal on bar 15."
    default_params: dict[str, str] = {}

    def on_bar(self, ctx: Any) -> Signal | None:
        if ctx.idx == 15:
            return Signal(direction="LONG", reason="hold_through_roll", signal_score=Decimal("1"))
        return None


def _build_two_contract_gap_fixture(
    gap_mult: Decimal = Decimal("1.20"),
) -> tuple[list[FuturesContractData], str]:
    """Build two flat contracts where Contract B trades +20% above Contract A."""
    days = _weekdays(date(2026, 1, 5), 40)
    # Contract A expires at day 22 (roll should happen around T-3 = day 19).
    exp_a = days[22]
    exp_b = days[39]
    bars_a = [
        ContractBar(
            contract_id="BRG6",
            trade_date=d,
            open=Decimal("100.00"),
            high=Decimal("100.50"),
            low=Decimal("99.50"),
            close=Decimal("100.00"),
            volume=Decimal("10000"),
        )
        for d in days[:23]
    ]
    px_b = q2(Decimal("100.00") * gap_mult)
    bars_b = [
        ContractBar(
            contract_id="BRH6",
            trade_date=d,
            open=px_b,
            high=px_b + Decimal("0.50"),
            low=px_b - Decimal("0.50"),
            close=px_b,
            volume=Decimal("5000"),
        )
        for d in days[10:]
    ]
    return (
        [
            FuturesContractData(contract_id="BRG6", last_trade_date=exp_a, bars=bars_a),
            FuturesContractData(contract_id="BRH6", last_trade_date=exp_b, bars=bars_b),
        ],
        days[19],
    )


def test_commodity_specs_and_strategy_count() -> None:
    assert len(BOT_STRATEGY_IDS) == 21
    assert len(STRATEGIES) == 21
    assert "forts_parabolic_short_carry" in BOT_STRATEGY_IDS

    expected_point_values = {
        "BR_CONT": Decimal("834.458"),
        "NG_CONT": Decimal("8344.58"),
        "SV_CONT": Decimal("834.458"),
        "GD_CONT": Decimal("83.4458"),
    }
    for sym, pv in expected_point_values.items():
        spec = get_instrument_spec(sym)
        assert spec.is_continuous_future is True
        assert spec.point_value == pv
        assert spec.default_long_funding_bps_per_day == ZERO
        assert spec.default_short_funding_bps_per_day == ZERO
        assert spec.short_allowed is True
        assert spec.active_front_contract is not None

    assert generate_contract_codes("SV", 2026, 2026, monthly=False) == [
        "SVH6",
        "SVM6",
        "SVU6",
        "SVZ6",
    ]
    assert len(generate_contract_codes("BR", 2026, 2026, monthly=True)) == 12


def test_continuous_stitcher_prefix_invariance_and_zero_fake_roll_pnl() -> None:
    contracts, _approx_roll = _build_two_contract_gap_fixture(Decimal("1.20"))
    bundle = stitch_continuous_futures("BR_CONT", contracts, min_roll_days_before_expiry=3)
    assert bundle.roll_count == 1
    assert bundle.contracts_used == ["BRG6", "BRH6"]
    ev = bundle.roll_events[0]
    assert ev.roll_gap == Decimal("20.0000")
    assert ev.roll_gap_pct == Decimal("20.00")

    # Adjusted candles must show ZERO +20% jump across the roll.
    adj_candles = bundle.to_adjusted_candles()
    roll_idx = next(i for i, b in enumerate(bundle.bars) if b.is_roll_date)
    assert adj_candles[roll_idx].close == Decimal("100.0000")
    assert adj_candles[roll_idx].open == Decimal("100.0000")

    # Strict prefix-invariance: adding a 3rd contract with a +50% gap after roll_idx
    # must NOT alter any adjusted bar up to and including roll_idx.
    extra_days = _weekdays(date(2026, 2, 20), 25)
    c3 = FuturesContractData(
        contract_id="BRJ6",
        last_trade_date=extra_days[-1],
        bars=[
            ContractBar(
                contract_id="BRJ6",
                trade_date=d,
                open=Decimal("180.00"),
                high=Decimal("181.00"),
                low=Decimal("179.00"),
                close=Decimal("180.00"),
                volume=Decimal("50000"),
            )
            for d in extra_days
        ],
    )
    bundle_ext = stitch_continuous_futures(
        "BR_CONT", [*contracts, c3], min_roll_days_before_expiry=3
    )
    ext_candles = bundle_ext.to_adjusted_candles()
    full_ctxs = build_bar_contexts(ext_candles)
    prefix_ctxs = build_bar_contexts(ext_candles[: roll_idx + 1])
    for i in range(roll_idx + 1):
        assert ext_candles[i].close == adj_candles[i].close
        assert full_ctxs[i].ema20 == prefix_ctxs[i].ema20
        assert full_ctxs[i].atr == prefix_ctxs[i].atr

    # Evaluator MUST NOT turn the +20% contango gap into fake profit/loss!
    cfg = PortfolioReplayConfig(
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("2.00"),
        tp_atr_mult=Decimal("10.0"),
        sl_atr_mult=Decimal("5.0"),
        time_exit_bars=25,
        commission_pct=Decimal("0.01"),
        base_slippage_pct=Decimal("0.02"),
        allow_overnight=True,
        allow_short=True,
        execution_mode="market_next_open",
        funding_preset="zero",
        max_concurrent_positions=1,
        max_portfolio_risk_pct=Decimal("5.00"),
    )
    res = run_portfolio_replay(
        {"BR_CONT": build_bar_contexts(adj_candles)},
        _AlwaysBuyOnceStrategy(),
        cfg,
        gate_config=GateConfig(),
        continuous_bundles={"BR_CONT": bundle},
        use_gates=False,
    )
    assert res.trades_count == 1
    assert res.roll_count == 1
    assert res.roll_costs_rub > ZERO
    # Underlying price stayed flat (100 -> 100 in A, 120 -> 120 in B):
    # net P&L MUST be strictly <= 0 (only entry/exit/roll costs, ZERO fake +20% gain!).
    assert res.net_pnl_rub < ZERO
    assert abs(res.gross_pnl_rub) < Decimal("5.00")
    # Exact accounting identity to the kopeck.
    assert res.final_equity_rub == q2(Decimal("1000000.00") + res.net_pnl_rub)
    assert res.net_pnl_rub == q2(
        res.gross_pnl_rub - res.fees_rub - res.slippage_rub - res.funding_rub
    )


def test_tsmom_continuous_zero_fake_roll_pnl() -> None:
    contracts, _ = _build_two_contract_gap_fixture(Decimal("1.25"))
    bundle = stitch_continuous_futures("BR_CONT", contracts, min_roll_days_before_expiry=3)
    res = run_forts_tsmom_replay(
        {"BR_CONT": bundle.to_adjusted_candles()},
        config=TsmomConfig(
            initial_capital_rub=Decimal("1000000.00"),
            funding_preset="zero",
        ),
        continuous_bundles={"BR_CONT": bundle},
    )
    assert res.accounting_ok is True
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)


def test_parabolic_short_carry_prefix_invariance_and_short_only() -> None:
    # Build synthetic parabolic rally with sharp spike on bar 40.
    candles: list[Candle] = []
    start = datetime(2026, 1, 5, tzinfo=UTC)
    px = Decimal("100.00")
    for i in range(55):
        if i < 35:
            px = q2(px + Decimal("0.20"))
            h, low_p, c = px + Decimal("0.40"), px - Decimal("0.40"), px
        elif i <= 40:
            px = q2(px + Decimal("4.50"))
            h, low_p, c = px + Decimal("1.00"), px - Decimal("0.50"), px
        else:
            px = q2(px - Decimal("3.50"))
            h, low_p, c = px + Decimal("0.50"), px - Decimal("0.80"), px
        candles.append(
            Candle(
                ticker="IMOEXF",
                timeframe=Timeframe.D1,
                ts=start + timedelta(days=i),
                open=q2(c - Decimal("0.30")),
                high=q2(h),
                low=q2(low_p),
                close=c,
                volume=Decimal("10000"),
            )
        )

    strat = FortsParabolicShortCarryStrategy()
    full_ctxs = build_bar_contexts(candles)
    short_signals = 0
    for i in range(25, len(full_ctxs)):
        sig_full = strat.on_bar(full_ctxs[i])
        prefix_ctxs = build_bar_contexts(candles[: i + 1])
        sig_pref = strat.on_bar(prefix_ctxs[-1])
        assert sig_full == sig_pref
        if sig_full is not None:
            assert sig_full.direction == "SHORT"
            short_signals += 1
    assert short_signals >= 1
    # Check causal exit once price reverts back down.
    assert strat.check_exit(full_ctxs[-1], "SHORT") is not None
    assert strat.check_exit(full_ctxs[-1], "LONG") is None


def test_select_front_month_contract_skips_expiring_and_mini() -> None:
    now = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
    payload = [
        {
            "ticker": "BMF7",  # mini Brent — must be ignored
            "uid": "mini-uid",
            "lastTradeDate": "2027-01-04T16:00:00Z",
            "apiTradeAvailableFlag": True,
            "lot": 1,
        },
        {
            "ticker": "BRZ6",  # expiring in 2 days (< 5) — must be skipped
            "uid": "expiring-uid",
            "lastTradeDate": "2026-12-23T16:00:00Z",
            "apiTradeAvailableFlag": True,
            "lot": 1,
        },
        {
            "ticker": "BRF7",  # 14 days left — must be selected
            "uid": "brf7-uid",
            "lastTradeDate": "2027-01-04T16:00:00Z",
            "apiTradeAvailableFlag": True,
            "lot": 1,
            "minPriceIncrement": {"units": "0", "nano": 10000000},
            "minPriceIncrementAmount": {"units": "8", "nano": 344580000},
            "initialMarginOnBuy": {"units": "15876", "nano": 830000000},
        },
        {
            "ticker": "NGZ6",  # 8 days left — warning True
            "uid": "ngz6-uid",
            "lastTradeDate": "2026-12-29T11:00:00Z",
            "apiTradeAvailableFlag": True,
            "lot": 1,
        },
    ]
    br = select_front_month_contract("BR_CONT", payload, min_days_to_expiry=5, now_utc=now)
    assert br is not None
    assert br.contract_ticker == "BRF7"
    assert br.instrument_id == "brf7-uid"
    assert br.days_to_expiry == 14
    assert br.roll_warning is False
    assert br.initial_margin_rub == Decimal("15876.83")

    ng = select_front_month_contract("NG_CONT", payload, min_days_to_expiry=5, now_utc=now)
    assert ng is not None
    assert ng.contract_ticker == "NGZ6"
    assert ng.roll_warning is True


def _make_runner(tmp_path: Path, mode: BrokerMode) -> BotRunnerService:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    BotBase.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    paper = PaperBrokerAdapter(session_factory=sf, seed_starter_positions=False)
    return BotRunnerService(
        session_factory=sf,
        market_store=MarketStore(tmp_path / "market"),
        broker_adapter_provider=lambda: paper,
        broker_mode_provider=lambda: mode,
        kill_switch_provider=lambda: False,
    )


def test_sandbox_commodities_preset_shadow_only_and_live_blocked(tmp_path: Path) -> None:
    runner_sbx = _make_runner(tmp_path / "sbx", BrokerMode.TINVEST_SANDBOX)
    res1 = runner_sbx.deploy_sandbox_commodities_preset()
    assert res1["preset"] == "sandbox-commodities"
    assert res1["created_count"] == 3
    assert res1["total_bots"] == 3
    for bot in res1["bots"]:
        assert bot["mode"] == "SHADOW"
        assert bot["active_contracts"] == {
            "BR_CONT": "BRF7",
            "NG_CONT": "NGF7",
            "SV_CONT": "SVH7",
            "GD_CONT": "GDH7",
            "PT_CONT": "PTH7",
            "PD_CONT": "PDH7",
            "CE_CONT": "CEH7",
            "CC_CONT": "CCG7",
        }
    # Idempotent re-deploy creates 0 duplicates.
    res2 = runner_sbx.deploy_sandbox_commodities_preset()
    assert res2["created_count"] == 0
    assert res2["total_bots"] == 3

    runner_live = _make_runner(tmp_path / "live", BrokerMode.TINVEST_LIVE)
    with pytest.raises(BotBlockedError):
        runner_live.deploy_sandbox_commodities_preset()
