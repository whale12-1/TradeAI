"""Stage 12B tests: live bot scanner loop, dedup, BotConfigRecord, guards & portfolio search."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from src.api.app import create_app
from src.bots.runner import BotReplayRequest, BotRunnerService, CandidateBlockedError
from src.bots.strategies import BarContext, Signal
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.bot_store import (
    BotCandidateRecord,
    BotConfigRecord,
    BotStateRecord,
    init_bot_db,
)
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory, utc_now
from src.domain.models import Candle, Timeframe
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub


class _FakeMarketStore:
    def __init__(self, candles_by_key: dict[tuple[str, Timeframe], list[Candle]]) -> None:
        self._candles = candles_by_key

    def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        limit: int = 250,
    ) -> list[Candle]:
        rows = self._candles.get((ticker.upper(), timeframe), [])
        return rows[-limit:]


def _make_sf(tmp_path: Path, name: str = "stage12b.db") -> sessionmaker[Session]:
    engine = create_sqlite_engine(tmp_path / name)
    init_sqlite_db(engine)
    init_bot_db(engine)
    return make_session_factory(engine)


def _make_candles(ticker: str, tf: Timeframe, count: int, start_utc: datetime) -> list[Candle]:
    step = timedelta(hours=1) if tf == Timeframe.H1 else timedelta(minutes=15)
    candles: list[Candle] = []
    px = Decimal("280.00")
    for idx in range(count):
        ts = start_utc + step * idx
        bump = Decimal("1.20") if idx % 3 == 0 else Decimal("-0.40")
        o = px
        c = px + bump
        h = max(o, c) + Decimal("0.80")
        low = min(o, c) - Decimal("0.50")
        vol = Decimal("10000") if idx == count - 1 else Decimal("2000")
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=tf,
                ts=ts,
                open=o,
                high=h,
                low=low,
                close=c,
                volume=vol,
            )
        )
        px = c
    return candles


def test_bot_payload_parses_json_string_fees_to_gross_pct(tmp_path: Path) -> None:
    """_bot_payload() must parse JSON string fees_to_gross_pct instead of returning None."""
    sf = _make_sf(tmp_path, "fees_payload.db")
    runner = BotRunnerService(session_factory=sf, market_store=_FakeMarketStore({}))
    with sf() as session:
        row = session.get(BotStateRecord, "orb_rvol")
        assert row is not None
        row.last_metrics_json = json.dumps(
            {
                "gated": {
                    "cost_dominated": False,
                    "cost_flag": "OK",
                    "fees_to_gross_pct": "34.50",
                    "trades_count": 10,
                }
            }
        )
        session.commit()
    tournament = runner.get_tournament()
    orb = next(b for b in tournament["bots"] if b["bot_id"] == "orb_rvol")
    assert orb["fees_to_gross_pct"] == "34.50"


def test_adopt_candidate_blocks_rejected_overfit_and_filter_failures(tmp_path: Path) -> None:
    """Manual adopt_candidate() must block REJECTED_OVERFIT and passes_filters=False."""
    sf = _make_sf(tmp_path, "adopt_guard.db")
    runner = BotRunnerService(session_factory=sf, market_store=_FakeMarketStore({}))
    params_payload = {
        "params": {
            "strategy_id": "orb_rvol",
            "tp_atr_mult": "3.0",
            "sl_atr_mult": "2.0",
            "time_exit_bars": 16,
            "session_filter": "all",
            "commission_pct": "0.05",
        }
    }
    now = utc_now()
    with sf() as session:
        session.add(
            BotCandidateRecord(
                id="cand_overfit",
                run_id="run_1",
                strategy_id="orb_rvol",
                ticker="SBER",
                timeframe="1h",
                verdict="REJECTED_OVERFIT",
                composite_score=Decimal("-1.0"),
                oos_net_pnl_rub=Decimal("-5000.00"),
                oos_max_dd_pct=Decimal("5.00"),
                stability_pct=Decimal("20.00"),
                cost_dominated=False,
                passes_filters=True,
                payload_json=json.dumps(params_payload),
                filter_reasons_json="[]",
                created_at=now,
            )
        )
        session.add(
            BotCandidateRecord(
                id="cand_filtered",
                run_id="run_1",
                strategy_id="orb_rvol",
                ticker="SBER",
                timeframe="1h",
                verdict="CANDIDATE_WATCH",
                composite_score=Decimal("1.0"),
                oos_net_pnl_rub=Decimal("500.00"),
                oos_max_dd_pct=Decimal("2.00"),
                stability_pct=Decimal("60.00"),
                cost_dominated=False,
                passes_filters=False,
                payload_json=json.dumps(params_payload),
                filter_reasons_json=json.dumps(["LOW_OOS_SAMPLE: < 25"]),
                created_at=now,
            )
        )
        session.commit()

    with pytest.raises(CandidateBlockedError, match="REJECTED_OVERFIT"):
        runner.adopt_candidate("cand_overfit")

    with pytest.raises(CandidateBlockedError, match="FILTER_BLOCK"):
        runner.adopt_candidate("cand_filtered")

    events = runner.get_drift_events(bot_id="orb_rvol")
    types = {e["event_type"] for e in events}
    assert "OVERFIT_BLOCK" in types
    assert "FILTER_BLOCK" in types


@pytest.mark.asyncio
async def test_live_cycle_closed_bar_causality_dedup_config_and_readonly_ml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live cycle uses closed bars only, dedups, reads BotConfig, enriches ML read-only."""
    sf = _make_sf(tmp_path, "live_loop.db")
    start_utc = datetime(2026, 2, 18, 7, 0, tzinfo=UTC)
    candles = _make_candles("LKOH", Timeframe.H1, 30, start_utc)
    store = _FakeMarketStore({("LKOH", Timeframe.H1): candles})

    seen_bar_ts: list[datetime] = []

    class _AlwaysSignalStrategy:
        id = "orb_rvol"
        name_ru = "ORB"
        description_ru = "test"

        def on_bar(self, ctx: BarContext) -> Signal | None:
            seen_bar_ts.append(ctx.ts)
            return Signal(direction="LONG", reason="Test closed-bar breakout")

    pushed_signals: list[dict[str, Any]] = []
    paper_routed: list[dict[str, Any]] = []

    def _ml_low_score(_ticker: str, _ctx: BarContext) -> Decimal:
        # Very low score (0.05) MUST NOT block signal in read-only diagnostic mode!
        return Decimal("0.05")

    def _paper_handler(sig: dict[str, Any]) -> dict[str, Any]:
        paper_routed.append(sig)
        return {"status": "PAPER_SUBMITTED", "order_diff_id": "diff-1"}

    runner = BotRunnerService(
        session_factory=sf,
        market_store=store,
        ml_score_provider=_ml_low_score,
        ml_gate_blocking=False,
        regime_provider=lambda _t: {"regime_id": "calm_trend_up", "label_ru": "Спокойный рост"},
        signal_callback=pushed_signals.append,
        paper_order_handler=_paper_handler,
    )
    monkeypatch.setattr(
        runner,
        "_build_strategy_for_config",
        lambda _sid, _cfg: _AlwaysSignalStrategy(),
    )

    now = utc_now()
    with sf() as session:
        session.add(
            BotConfigRecord(
                bot_id="orb_rvol",
                strategy_id="orb_rvol",
                ticker="LKOH",
                timeframe="1h",
                tp_atr_mult=Decimal("4.0"),
                sl_atr_mult=Decimal("1.5"),
                time_exit_bars=20,
                session_filter="all",
                commission_pct=Decimal("0.05"),
                source="ADOPTED",
                adopted_at=now,
                updated_at=now,
            )
        )
        state = session.get(BotStateRecord, "orb_rvol")
        assert state is not None
        state.mode = "PAPER"
        session.commit()

    # While last candle (idx 29) is still forming (now = last_ts + 10 min < +60 min),
    # live cycle MUST evaluate candles[-2] (idx 28), NOT candles[-1]!
    forming_now = candles[-1].ts + timedelta(minutes=10)
    emitted1 = await runner.run_live_cycle(closed_bar_only=True, now_utc=forming_now)
    assert len(emitted1) == 1
    assert emitted1[0]["ticker"] == "LKOH"
    assert seen_bar_ts[-1] == candles[-2].ts
    # Read-only ML score attached, NEVER blocked signal despite 0.05 < threshold!
    assert emitted1[0]["ml_score"] == "0.05"
    assert emitted1[0]["regime_id"] == "calm_trend_up"
    assert emitted1[0]["regime_label_ru"] == "Спокойный рост"
    assert emitted1[0]["execution_status"] == "PAPER_SUBMITTED"
    assert len(pushed_signals) == 1
    assert len(paper_routed) == 1

    # Repeated poll on same closed bar -> ZERO duplicates!
    emitted2 = await runner.run_live_cycle(closed_bar_only=True, now_utc=forming_now)
    assert emitted2 == []

    # Simulated restart (fresh instance, empty RAM set) -> STILL deduplicated via SQLite!
    runner_restarted = BotRunnerService(session_factory=sf, market_store=store)
    monkeypatch.setattr(
        runner_restarted,
        "_build_strategy_for_config",
        lambda _sid, _cfg: _AlwaysSignalStrategy(),
    )
    emitted3 = await runner_restarted.run_live_cycle(closed_bar_only=True, now_utc=forming_now)
    assert emitted3 == []
    assert len(runner_restarted.list_live_signals(ticker="LKOH")) == 1


def test_run_replay_applies_bot_config_and_readonly_ml_does_not_block(tmp_path: Path) -> None:
    """run_replay() reads BotConfigRecord and keeps ml_gate_active=False when read-only."""
    sf = _make_sf(tmp_path, "replay_cfg.db")
    start_utc = datetime(2026, 2, 1, 7, 0, tzinfo=UTC)
    candles = _make_candles("SBER", Timeframe.H1, 120, start_utc)
    store = _FakeMarketStore({("SBER", Timeframe.H1): candles})

    runner = BotRunnerService(
        session_factory=sf,
        market_store=store,
        ml_score_provider=lambda _t, _c: Decimal("0.01"),
        ml_gate_blocking=False,
    )
    now = utc_now()
    with sf() as session:
        session.add(
            BotConfigRecord(
                bot_id="orb_rvol",
                strategy_id="orb_rvol",
                ticker="SBER",
                timeframe="1h",
                tp_atr_mult=Decimal("5.0"),
                sl_atr_mult=Decimal("1.5"),
                time_exit_bars=24,
                session_filter="all",
                commission_pct=Decimal("0.05"),
                source="ADOPTED",
                adopted_at=now,
                updated_at=now,
            )
        )
        session.commit()

    res = runner.run_replay(
        BotReplayRequest(
            ticker="SBER",
            timeframe=Timeframe.H1,
            strategies=["orb_rvol"],
            bars=120,
        )
    )
    assert "orb_rvol" in res["configs_applied"]
    assert res["ml_gate_active"] is False
    assert res["ml_diagnostic_active"] is True


@pytest.mark.asyncio
async def test_market_hub_bot_signals_multiclient_ring_buffer(tmp_path: Path) -> None:
    """Multiple WS clients both receive bot_signals pushed into MarketHub ring buffer."""
    sf = _make_sf(tmp_path, "hub_sig.db")
    settings = Settings(data_dir=tmp_path / "data")
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(timeout=1.0)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=moex,
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    hub.push_bot_signal(
        {
            "id": "sig_test_1",
            "bot_id": "orb_rvol",
            "ticker": "SBER",
            "direction": "LONG",
            "entry_price": "285.00",
        }
    )
    m1 = await hub.build_ws_message("SBER", msg_type="tick", client_id="c1")
    m2 = await hub.build_ws_message("SBER", msg_type="tick", client_id="c2")
    assert len(m1["bot_signals"]) == 1
    assert len(m2["bot_signals"]) == 1
    assert m1["bot_signals"][0]["id"] == "sig_test_1"
    hub.unregister_ws_client("c1")
    hub.unregister_ws_client("c2")
    await moex.aclose()


def test_bots_portfolio_search_and_signals_rest_endpoints(tmp_path: Path) -> None:
    """POST /api/v1/bots/search/portfolio and GET /api/v1/bots/signals work E2E."""
    settings = Settings(data_dir=tmp_path / "data")
    app = create_app(
        settings=settings,
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    with TestClient(app) as client:
        sig_resp = client.get("/api/v1/bots/signals")
        assert sig_resp.status_code == 200
        assert "signals" in sig_resp.json()

        port_resp = client.post(
            "/api/v1/bots/search/portfolio",
            json={
                "tickers": ["SBER", "LKOH"],
                "timeframes": ["1h"],
                "strategies": ["orb_rvol"],
                "max_trials": 2,
                "folds": 1,
                "min_train_bars": 60,
                "min_test_bars": 30,
                "funding_preset": "asymmetric",
                "execution_mode": "market_next_open",
            },
        )
        assert port_resp.status_code == 200, port_resp.text
        data = port_resp.json()
        assert data["tickers"] == ["SBER", "LKOH"]
        assert "candidates" in data
