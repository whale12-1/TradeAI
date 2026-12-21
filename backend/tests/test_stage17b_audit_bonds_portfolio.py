"""Stage 17B regression tests: bot audit fixes, bond math, new strategies, and Vol-Targeting."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.bots.evaluator import ReplayConfig, run_strategy_replay
from src.bots.portfolio_vol import PortfolioVolTargeter, VolTargetConfig
from src.bots.runner import BotRunnerService, compute_one_r_lots
from src.bots.strategies import (
    BondCarryRotationStrategy,
    PassivePullbackReversionStrategy,
    build_bar_contexts,
)
from src.db.bot_store import BotConfigRecord, BotDriftEventRecord, init_bot_db
from src.domain.instruments import get_instrument_spec
from src.domain.models import ZERO, BrokerMode, Candle, Timeframe, q2


def _make_candles(
    ticker: str,
    closes: list[Decimal],
    *,
    tf: Timeframe = Timeframe.D1,
    start: datetime | None = None,
) -> list[Candle]:
    base = start or datetime(2025, 1, 2, 10, 0, tzinfo=UTC)
    step = timedelta(days=1) if tf == Timeframe.D1 else timedelta(hours=1)
    out: list[Candle] = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        hi = max(prev, c) + Decimal("0.50")
        lo = max(Decimal("0.01"), min(prev, c) - Decimal("0.50"))
        out.append(
            Candle(
                ticker=ticker,
                timeframe=tf,
                ts=base + step * i,
                open=prev,
                high=hi,
                low=lo,
                close=c,
                volume=Decimal("1000"),
            )
        )
    return out


class _FakeMarketStore:
    def __init__(self, data: dict[tuple[str, Timeframe], list[Candle]]) -> None:
        self._data = data

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 500) -> list[Candle]:
        return list(self._data.get((ticker.upper(), timeframe), []))[-limit:]


class _FakeBroker:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.positions: list[Any] = []
        self.stop_orders: list[Any] = []
        self.fail_post_stop: bool = False
        self._next_stop_id = 1

    async def get_portfolio(self) -> Any:
        return SimpleNamespace(positions=list(self.positions), equity=Decimal("1000000.00"))

    async def get_stop_orders(self) -> list[Any]:
        return list(self.stop_orders)

    async def post_stop_order(self, req: Any) -> Any:
        if self.fail_post_stop:
            self.events.append(("post_stop_failed", req.stop_price))
            raise RuntimeError("Simulated broker stop reject")
        sid = f"stop_new_{self._next_stop_id}"
        self._next_stop_id += 1
        self.events.append(("post_stop", sid, req.lots, req.stop_price))
        return SimpleNamespace(stop_order_id=sid)

    async def cancel_stop_order(self, stop_order_id: str) -> bool:
        self.events.append(("cancel_stop", stop_order_id))
        return True

    async def cancel_order(self, order_id: str) -> Any:
        self.events.append(("cancel_order", order_id))
        return SimpleNamespace(order_id=order_id)

    async def place_order(self, req: Any) -> Any:
        self.events.append(("place_order", req.ticker, req.side.value, req.lots, req.reduce_only))
        return SimpleNamespace(order_id="ord_exit_1", price=Decimal("100.00"))


def _make_runner(
    broker: _FakeBroker | None = None,
    market_data: dict[tuple[str, Timeframe], list[Candle]] | None = None,
) -> tuple[BotRunnerService, sessionmaker[Any]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_bot_db(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    runner = BotRunnerService(
        session_factory=sf,
        market_store=_FakeMarketStore(market_data or {}),
        kill_switch_provider=lambda: False,
        broker_mode_provider=lambda: BrokerMode.TINVEST_SANDBOX,
        broker_adapter_provider=(lambda: broker) if broker is not None else None,
    )
    return runner, sf


# ------------------------------------------------------------------ Block 1 audit regressions


@pytest.mark.asyncio
async def test_safe_server_stop_replacement_order_and_abort_safety() -> None:
    broker = _FakeBroker()
    runner, _sf = _make_runner(broker=broker)

    new_id = await runner._replace_server_stop_safely(
        bot_id="b1",
        ticker="IMOEXF",
        is_long=True,
        lots=2,
        new_stop_price=Decimal("2800.0"),
        old_stop_order_id="stop_old_1",
    )
    assert new_id == "stop_new_1"
    # MUST place new stop FIRST and only THEN cancel old stop.
    assert [e[0] for e in broker.events] == ["post_stop", "cancel_stop"]
    assert broker.events[1] == ("cancel_stop", "stop_old_1")

    # If placing the new stop fails, old stop MUST NOT be cancelled.
    broker.events.clear()
    broker.fail_post_stop = True
    kept = await runner._replace_server_stop_safely(
        bot_id="b1",
        ticker="IMOEXF",
        is_long=True,
        lots=2,
        new_stop_price=Decimal("2810.0"),
        old_stop_order_id="stop_new_1",
    )
    assert kept == "stop_new_1"
    assert [e[0] for e in broker.events] == ["post_stop_failed"]


@pytest.mark.asyncio
async def test_live_partial_tp_reduces_lots_and_replaces_stop() -> None:
    broker = _FakeBroker()
    runner, sf = _make_runner(broker=broker)
    preset = runner.deploy_sandbox_forts_preset()
    assert preset["created_count"] >= 3
    bot_id = "forts_1d_vol_squeeze"

    with sf() as session:
        cfg = session.get(BotConfigRecord, bot_id)
        assert cfg is not None
        cfg.broker_stop_order_id = "stop_init_1"
        cfg.open_position_json = json.dumps(
            {
                "status": "OPEN",
                "ticker": "IMOEXF",
                "direction": "LONG",
                "entry_price": "100.00",
                "stop_loss": "90.00",
                "take_profit": "130.00",
                "risk_per_unit": "10.00",
                "lots": 4,
                "bars_held": 2,
                "partial_tp_taken": False,
                "high_watermark": "100.00",
                "low_watermark": "100.00",
                "last_bar_ts": "2025-01-01T10:00:00+00:00",
                "broker_stop_order_id": "stop_init_1",
            }
        )
        session.commit()
        session.refresh(cfg)

    # Bar pushes high to 116 (+1.6R >= 1.5R) -> close floor(4 * 0.5) = 2 lots reduce_only.
    candles = _make_candles("IMOEXF", [Decimal("100")] * 25 + [Decimal("116")])
    ctx = build_bar_contexts(candles)[-1]
    await runner._manage_open_position_live(
        bot_id=bot_id,
        cfg_row=cfg,
        pos_data=json.loads(cfg.open_position_json or "{}"),
        last_ctx=ctx,
        effective_now=datetime(2025, 2, 1, 12, 0, tzinfo=UTC),
    )

    place_ev = [e for e in broker.events if e[0] == "place_order"]
    assert len(place_ev) == 1
    assert place_ev[0] == ("place_order", "IMOEXF", "sell", 2, True)
    post_idx = next(i for i, e in enumerate(broker.events) if e[0] == "post_stop")
    cancel_idx = next(i for i, e in enumerate(broker.events) if e[0] == "cancel_stop")
    assert post_idx < cancel_idx

    with sf() as session:
        cfg_after = session.get(BotConfigRecord, bot_id)
        assert cfg_after is not None
        pos_after = json.loads(cfg_after.open_position_json or "{}")
        assert pos_after["lots"] == 2
        assert pos_after["partial_tp_taken"] is True
        assert (
            cfg_after.broker_stop_order_id == "stop_new_1"
            or cfg_after.broker_stop_order_id == "stop_new_2"
        )


@pytest.mark.asyncio
async def test_pending_limit_ttl_cancels_expired_order() -> None:
    broker = _FakeBroker()
    runner, sf = _make_runner(broker=broker)
    runner.deploy_sandbox_forts_preset()
    bot_id = "forts_1d_donchian"
    pos_data = {
        "status": "PENDING_LIMIT",
        "ticker": "IMOEXF",
        "direction": "LONG",
        "entry_price": "100.00",
        "stop_loss": "95.00",
        "broker_order_id": "lim_42",
        "bars_waited": 1,
        "ttl_bars": 2,
        "last_bar_ts": "2025-01-01T10:00:00+00:00",
    }
    with sf() as session:
        cfg = session.get(BotConfigRecord, bot_id)
        assert cfg is not None
        cfg.open_position_json = json.dumps(pos_data)
        session.commit()
        session.refresh(cfg)

    ctx = build_bar_contexts(_make_candles("IMOEXF", [Decimal("101")] * 20))[-1]
    still_pending = await runner._manage_pending_limit_live(
        bot_id=bot_id,
        cfg_row=cfg,
        pos_data=dict(pos_data),
        last_ctx=ctx,
        effective_now=datetime(2025, 2, 1, 12, 0, tzinfo=UTC),
    )
    assert still_pending is False
    assert ("cancel_order", "lim_42") in broker.events
    with sf() as session:
        cfg_after = session.get(BotConfigRecord, bot_id)
        assert cfg_after is not None
        assert cfg_after.open_position_json is None


@pytest.mark.asyncio
async def test_boot_reconciliation_clears_phantom_position() -> None:
    broker = _FakeBroker()
    broker.positions = []  # closed while server was offline
    runner, sf = _make_runner(broker=broker)
    runner.deploy_sandbox_forts_preset()
    bot_id = "forts_1d_vol_squeeze"

    with sf() as session:
        cfg = session.get(BotConfigRecord, bot_id)
        assert cfg is not None
        cfg.broker_stop_order_id = "stop_ghost_1"
        cfg.open_position_json = json.dumps(
            {"status": "OPEN", "ticker": "IMOEXF", "direction": "LONG", "lots": 2}
        )
        session.commit()

    res = await runner.reconcile_positions_on_boot()
    assert res["status"] == "OK"
    assert res["cleared"] == 1
    with sf() as session:
        cfg_after = session.get(BotConfigRecord, bot_id)
        assert cfg_after is not None
        assert cfg_after.open_position_json is None
        assert cfg_after.broker_stop_order_id is None
        events = session.query(BotDriftEventRecord).filter_by(bot_id=bot_id).all()
        assert any(e.event_type == "BOOT_RECONCILE_CLOSED" for e in events)


def test_preset_idempotency_updates_layers_and_preserves_open_position() -> None:
    runner, sf = _make_runner()
    first = runner.deploy_sandbox_forts_preset()
    assert first["created_count"] == 4
    with sf() as session:
        cfg = session.get(BotConfigRecord, "forts_1d_vol_squeeze")
        assert cfg is not None
        cfg.open_position_json = json.dumps({"status": "OPEN", "ticker": "IMOEXF", "lots": 3})
        cfg.broker_stop_order_id = "keep_me_stop"
        cfg.max_cluster_risk_pct = Decimal("9.99")
        session.commit()

    second = runner.deploy_sandbox_forts_preset()
    assert second["created_count"] == 0
    with sf() as session:
        cfg_after = session.get(BotConfigRecord, "forts_1d_vol_squeeze")
        assert cfg_after is not None
        assert cfg_after.max_cluster_risk_pct == Decimal("1.25")
        assert cfg_after.broker_stop_order_id == "keep_me_stop"
        assert "IMOEXF" in (cfg_after.open_position_json or "")


def test_one_r_sizing_parity_across_stage17a_instruments() -> None:
    for sym in ("BTCUSDF", "ETHUSDF", "SOLUSDF", "RGBIF", "TSLAPERPA", "SU26238RMFS4"):
        spec = get_instrument_spec(sym)
        assert spec.unit_multiplier > ZERO
        lots = compute_one_r_lots(
            equity_rub=Decimal("1000000.00"),
            risk_pct=Decimal("1.00"),
            entry_price=Decimal("100.00"),
            stop_loss=Decimal("95.00"),
            spec=spec,
        )
        assert lots >= 1


# ------------------------------------------------------------------ Block 2 bond math & strategies


def test_bond_spec_percent_of_par_and_coupon_carry() -> None:
    spec = get_instrument_spec("SU26238RMFS4")
    assert spec.is_bond is True
    assert spec.quote_is_percent_of_par is True
    assert spec.short_allowed is False
    assert spec.face_value == Decimal("1000")
    assert spec.annual_coupon_pct == Decimal("7.10")
    assert spec.unit_multiplier == Decimal("10")
    assert spec.quote_to_rub(Decimal("50.00")) == Decimal("500.00")
    # 1 bond * 1000 * 7.10% / 365 * 365 = 71.00 RUB
    assert spec.daily_coupon_rub(1, 365) == Decimal("71.00")

    lqdt = get_instrument_spec("LQDT")
    assert lqdt.annual_coupon_pct == ZERO
    assert lqdt.short_allowed is False


def test_bond_replay_accrues_coupon_carry_and_keeps_exact_identity() -> None:
    # Gently rising OFZ price series (% of par) so bond_carry_rotation enters LONG.
    closes = [Decimal("50.00") + Decimal(i) * Decimal("0.12") for i in range(120)]
    candles = _make_candles("SU26247RMFS5", closes)
    cfg = ReplayConfig(
        ticker="SU26247RMFS5",
        timeframe=Timeframe.D1,
        initial_capital_rub=Decimal("1000000.00"),
        risk_per_trade_pct=Decimal("1.00"),
        tp_atr_mult=Decimal("5.0"),
        sl_atr_mult=Decimal("2.0"),
        time_exit_bars=25,
        allow_overnight=True,
    )
    res = run_strategy_replay(candles, BondCarryRotationStrategy(), cfg, use_gates=True)
    assert res.final_equity_rub == q2(res.initial_capital_rub + res.net_pnl_rub)
    assert all(t.direction == "LONG" for t in res.trades)
    if res.trades_count > 0:
        assert res.funding_credit_rub > ZERO


def test_prefix_invariance_new_strategies_and_vol_targeter() -> None:
    closes = [
        Decimal("100.0") + Decimal(i % 7 - 3) * Decimal("0.8") + Decimal(i) * Decimal("0.2")
        for i in range(90)
    ]
    candles = _make_candles("RGBIF", closes)
    full_ctxs = build_bar_contexts(candles)
    s_bond = BondCarryRotationStrategy()
    s_pass = PassivePullbackReversionStrategy()

    for idx in (40, 60, 80):
        prefix_ctxs = build_bar_contexts(candles[: idx + 1])
        assert s_bond.on_bar(prefix_ctxs[-1]) == s_bond.on_bar(full_ctxs[idx])
        assert s_pass.on_bar(prefix_ctxs[-1]) == s_pass.on_bar(full_ctxs[idx])

    # PortfolioVolTargeter strict prefix invariance & accounting identity.
    pnl_a = {
        f"2025-01-{d:02d}": Decimal("1000") if d % 2 == 0 else Decimal("-400") for d in range(1, 31)
    }
    mmf = {f"2025-01-{d:02d}": Decimal("0.0005") for d in range(1, 31)}
    vt = PortfolioVolTargeter(VolTargetConfig(target_annual_vol_pct=Decimal("10.00")))
    full_p = vt.combine(
        label="full",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"a": pnl_a},
        cash_overlay_daily_returns=mmf,
    )
    prefix_dates = {k: v for k, v in pnl_a.items() if k <= "2025-01-20"}
    pref_p = vt.combine(
        label="pref",
        initial_capital_rub=Decimal("1000000.00"),
        strategy_daily_pnl={"a": prefix_dates},
        cash_overlay_daily_returns=mmf,
    )
    assert full_p.accounting_ok is True
    assert pref_p.accounting_ok is True
    assert full_p.equity_curve_rub[: len(pref_p.equity_curve_rub)] == pref_p.equity_curve_rub
    assert full_p.cagr_with_overlay_pct > full_p.cagr_pct
