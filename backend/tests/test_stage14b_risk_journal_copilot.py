"""Stage 14B tests: pre-trade vetoes, news shock push, post-trade MAE/MFE, copilot tools."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient

from src.ai.tools import ToolExecutor
from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.alerts import AlertCreateRequest
from src.domain.instruments import get_instrument_spec
from src.domain.models import (
    BrokerMode,
    Candle,
    OrderSide,
    PortfolioSummary,
    Position,
    Timeframe,
)
from src.domain.post_trade import (
    aggregate_post_trade_facts,
    compute_post_trade_metrics,
    render_deterministic_coach,
)
from src.domain.risk_engine import OrderDiffRequest, RiskLimits, evaluate_order_diff
from src.domain.screener_rules import (
    ScreenerRuleQuery,
    parse_nl_alert_specs,
    parse_nl_screener_query,
)
from src.domain.trade_xray import ClosedTrade
from src.news.sources import RawNewsItem
from src.services.news_radar import NewsRadarService
from src.services.post_trade import PostTradeService, llm_output_is_grounded
from src.services.screener import ScreenerRow, ScreenerService

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _pos(ticker: str, qty: int, price: str = "100") -> Position:
    px = Decimal(price)
    return Position(
        ticker=ticker,
        name=ticker,
        quantity=qty,
        lots=qty,
        lot_size=1,
        avg_price=px,
        last_price=px,
        market_value=px * Decimal(qty),
    )


def _portfolio(positions: list[Position] | None = None) -> PortfolioSummary:
    return PortfolioSummary(
        broker_mode=BrokerMode.PAPER,
        account_id="a",
        account_name="a",
        cash_rub=Decimal("1000000"),
        positions_value_rub=Decimal("0"),
        total_equity_rub=Decimal("1000000"),
        daily_pnl_rub=Decimal("0"),
        daily_pnl_pct=Decimal("0"),
        unrealized_pnl_rub=Decimal("0"),
        positions=positions or [],
        updated_at=NOW,
    )


def _req(ticker: str = "SBER", side: OrderSide = OrderSide.BUY) -> OrderDiffRequest:
    price = Decimal("285.00")
    return OrderDiffRequest(
        ticker=ticker,
        side=side,
        order_type="LIMIT",
        limit_price=price,
        entry_price=price,
        stop_loss=Decimal("280.00") if side == OrderSide.BUY else Decimal("290.00"),
        lots=1,
    )


def _codes(ev: Any) -> dict[str, str]:
    return {c.code: c.severity for c in ev.checks}


def test_wide_spread_veto_warn_block_and_precontext() -> None:
    wide = evaluate_order_diff(_req(), _portfolio(), RiskLimits(), spread_abs=Decimal("0.50"))
    assert _codes(wide)["WIDE_SPREAD_VETO"] == "WARN"
    spread_ctx = (wide.pre_trade_checks or {})["spread"]
    assert spread_ctx["spread_bps"] == "17.54"
    assert spread_ctx["status"] == "WARN"

    blocked = evaluate_order_diff(
        _req(),
        _portfolio(),
        RiskLimits(wide_spread_block_bps=Decimal("10")),
        spread_abs=Decimal("0.50"),
    )
    assert _codes(blocked)["WIDE_SPREAD_VETO"] == "BLOCK"
    assert blocked.verdict == "BLOCK"

    # ATR-relative widening: tiny bps but huge share of ATR.
    atr_case = evaluate_order_diff(
        _req(),
        _portfolio(),
        RiskLimits(wide_spread_warn_bps=Decimal("100")),
        spread_abs=Decimal("0.20"),
        atr=Decimal("1.00"),
    )
    assert _codes(atr_case)["WIDE_SPREAD_VETO"] == "WARN"

    tight = evaluate_order_diff(_req(), _portfolio(), RiskLimits(), spread_abs=Decimal("0.05"))
    assert "WIDE_SPREAD_VETO" not in _codes(tight)
    ctx = tight.pre_trade_checks or {}
    assert {"spread", "correlation", "news_shock", "portfolio_heat", "clearing"} <= set(ctx)


def test_macro_and_correlated_exposure() -> None:
    fx_long = _portfolio([_pos("USDRUBF", 1, "96.5")])
    doubled = evaluate_order_diff(_req("CNYRUBF"), fx_long, RiskLimits())
    assert _codes(doubled)["MACRO_CONCENTRATION"] == "WARN"
    peers = (doubled.pre_trade_checks or {})["correlation"]["peers"]
    assert peers[0]["ticker"] == "USDRUBF" and peers[0]["group"] == "FX_RUB"

    # Opposite direction inside the same macro group is a hedge, not a doubling.
    hedge = evaluate_order_diff(_req("CNYRUBF", OrderSide.SELL), fx_long, RiskLimits())
    assert "MACRO_CONCENTRATION" not in _codes(hedge)

    # Historical correlation: positive corr + same direction.
    sber_long = _portfolio([_pos("SBER", 10, "285")])
    corr = evaluate_order_diff(
        _req("VTBR"), sber_long, RiskLimits(), correlations={"SBER": Decimal("0.91")}
    )
    assert _codes(corr)["CORRELATED_EXPOSURE"] == "WARN"
    # Negative corr + opposite direction is also the same bet.
    neg = evaluate_order_diff(
        _req("VTBR", OrderSide.SELL),
        sber_long,
        RiskLimits(),
        correlations={"SBER": Decimal("-0.9")},
    )
    assert "CORRELATED_EXPOSURE" in _codes(neg)
    # Low correlation: no warning.
    low = evaluate_order_diff(
        _req("VTBR"), sber_long, RiskLimits(), correlations={"SBER": Decimal("0.2")}
    )
    assert "CORRELATED_EXPOSURE" not in _codes(low)
    # Optional hard block threshold.
    hard = evaluate_order_diff(
        _req("VTBR"),
        sber_long,
        RiskLimits(correlation_block_threshold=Decimal("0.9")),
        correlations={"SBER": Decimal("0.95")},
    )
    assert _codes(hard)["CORRELATED_EXPOSURE"] == "BLOCK"


def test_news_shock_pushed_to_ws_ring_buffer(tmp_path: Path) -> None:
    cfg = Settings(
        data_dir=tmp_path,
        sqlite_path=tmp_path / "t.db",
        market_dir=tmp_path / "m",
        models_dir=tmp_path / "mo",
        blackbox_dir=tmp_path / "b",
        ws_tick_interval_sec=0.2,
    )
    app = create_app(settings=cfg, vault=InMemoryVault(), allow_live_moex=False)
    with TestClient(app) as client:
        radar: NewsRadarService = app.state.news_radar
        stats = radar.ingest_raw_items(
            [
                RawNewsItem(
                    title="ЦБ внезапно повысил ключевую ставку до 21%",
                    summary="",
                    url="https://example.com/cbr",
                    source_name="test",
                    ts_published_utc=datetime.now(tz=UTC),
                )
            ]
        )
        assert stats["inserted"] == 1
        with client.websocket_connect("/ws/market?ticker=SBER") as ws:
            snap = ws.receive_json()
            events = snap["news_shock_events"]
            assert len(events) == 1
            assert events[0]["shock_level"] == "HIGH"
            assert events[0]["category"] == "CBR_MACRO"
        with client.websocket_connect("/ws/market?ticker=SBER") as ws2:
            # A second client has an independent cursor and also receives the event.
            assert len(ws2.receive_json()["news_shock_events"]) == 1


@pytest.mark.asyncio
async def test_news_llm_refine_with_timeout_and_fallback(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "n.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)

    async def good(_prompt: str) -> str:
        return json.dumps(
            {
                "category": "CORPORATE",
                "sentiment": "NEGATIVE",
                "impact_score": 71,
                "trigger_phrases": ["x"],
            }
        )

    async def slow(_prompt: str) -> str:
        await asyncio.sleep(2)
        return "{}"

    item = RawNewsItem(
        title="ЦБ внезапно повысил ключевую ставку до 21%",
        summary="",
        url="https://example.com/1",
        source_name="t",
        ts_published_utc=datetime.now(tz=UTC),
    )
    radar = NewsRadarService(sf, llm_caller_provider=lambda: good, llm_timeout_sec=1.0)
    ids = radar.ingest_raw_items([item])["inserted_ids"]
    assert await radar.refine_with_llm(ids) == 1
    refined = radar.list_news(limit=5)[0]
    assert refined.classified_by == "llm" and refined.impact_score == 71

    radar2 = NewsRadarService(sf, llm_caller_provider=lambda: slow, llm_timeout_sec=0.5)
    item2 = item.__class__(
        title="Санкции США против банка: блокирующие санкции введены",
        summary="",
        url="https://example.com/2",
        source_name="t",
        ts_published_utc=datetime.now(tz=UTC),
    )
    ids2 = radar2.ingest_raw_items([item2])["inserted_ids"]
    started = asyncio.get_event_loop().time()
    assert await radar2.refine_with_llm(ids2) == 0  # deterministic fallback kept
    assert asyncio.get_event_loop().time() - started < 1.5
    engine.dispose()


def _trade(
    *,
    entry: str,
    exit_: str,
    lots: int = 2,
    commission: str = "2",
    side: Literal["LONG", "SHORT"] = "LONG",
    hour: int = 7,
) -> ClosedTrade:
    spec = get_instrument_spec("SBER")
    qty = Decimal(lots) * Decimal(spec.lot_size)
    e, x = Decimal(entry), Decimal(exit_)
    gross = (x - e) * qty if side == "LONG" else (e - x) * qty
    comm = Decimal(commission)
    t0 = datetime(2026, 12, 15, hour, 0, tzinfo=UTC)
    return ClosedTrade(
        ticker="SBER",
        side=side,
        entry_ts=t0,
        exit_ts=t0 + timedelta(minutes=50),
        entry_price=e,
        exit_price=x,
        lots=lots,
        gross_pnl_rub=gross,
        commission_rub=comm,
        net_pnl_rub=gross - comm,
        net_pnl_pct=Decimal("0"),
        hold_minutes=50,
        source="paper",
    )


def _bar(low: str, high: str, ts: datetime | None = None) -> Candle:
    return Candle(
        ticker="SBER",
        timeframe=Timeframe.H1,
        ts=ts or datetime(2026, 12, 15, 7, 0, tzinfo=UTC),
        open=Decimal("285"),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal("286"),
        volume=Decimal("1000"),
    )


def test_post_trade_mae_mfe_r_and_stop_discipline_decimal() -> None:
    spec = get_instrument_spec("SBER")
    qty = Decimal(2) * Decimal(spec.lot_size)
    pv = spec.point_value
    trade = _trade(entry="285.00", exit_="286.00")
    m = compute_post_trade_metrics(
        trade,
        [_bar("283.00", "290.00")],
        candle_timeframe=Timeframe.H1,
        planned_sl=Decimal("280.00"),
        planned_tp=Decimal("295.00"),
    )
    assert m.mae == Decimal("2.00") and m.mfe == Decimal("5.00")
    risk = Decimal("5.00") * qty * pv
    assert m.planned_risk_rub == risk
    assert m.mae_r == Decimal("0.40") and m.mfe_r == Decimal("1.00")
    assert m.realized_r == (trade.net_pnl_rub / risk).quantize(Decimal("0.01"))
    assert m.stop_status == "OK" and not m.stop_violated
    assert m.early_exit_high_mfe is True
    assert m.fees_to_gross_pct == (
        trade.commission_rub / trade.gross_pnl_rub * Decimal(100)
    ).quantize(Decimal("0.01"))
    for val in (m.mae, m.mfe, m.mae_rub, m.mfe_rub, m.mae_r, m.mfe_r, m.realized_r):
        assert isinstance(val, Decimal)

    violated = compute_post_trade_metrics(
        _trade(entry="285.00", exit_="270.00"),
        [_bar("269.00", "286.00")],
        planned_sl=Decimal("280.00"),
    )
    assert violated.stop_violated and violated.stop_status == "VIOLATED"
    assert violated.realized_r is not None and violated.realized_r < Decimal("-1")

    stopped = compute_post_trade_metrics(
        _trade(entry="285.00", exit_="280.00"),
        [_bar("279.90", "286.00")],
        planned_sl=Decimal("280.00"),
    )
    assert stopped.stop_status == "OK" and not stopped.stop_violated

    no_stop = compute_post_trade_metrics(
        _trade(entry="285.00", exit_="275.00"), [_bar("274.00", "286.00")]
    )
    assert no_stop.stop_status == "VIOLATED" and no_stop.stop_violated
    assert no_stop.realized_r is None

    short = compute_post_trade_metrics(
        _trade(entry="285.00", exit_="283.00", side="SHORT"),
        [_bar("282.00", "287.00")],
        planned_sl=Decimal("290.00"),
    )
    assert short.mae == Decimal("2.00") and short.mfe == Decimal("3.00")

    no_candles = compute_post_trade_metrics(trade, [], planned_sl=Decimal("280.00"))
    assert no_candles.mae is None and no_candles.bars_used == 0


def test_post_trade_aggregate_and_deterministic_coach_and_grounding() -> None:
    trades = [
        _trade(entry="285", exit_="270", hour=7),
        _trade(entry="285", exit_="270", hour=7),
        _trade(entry="285", exit_="270", hour=7),
        _trade(entry="285", exit_="286", hour=12),
    ]
    metrics = [
        compute_post_trade_metrics(
            t, [_bar("269", "290")], planned_sl=Decimal("280") if i < 3 else None
        )
        for i, t in enumerate(trades)
    ]
    facts = aggregate_post_trade_facts(metrics, trades)
    assert facts["trades_count"] == 4
    assert facts["stop_violated_count"] == 3
    assert facts["no_stop_count"] == 1
    codes = {f["code"] for f in facts["findings"]}
    assert {"STOP_VIOLATIONS", "TIME_OF_DAY_LEAK"} <= codes
    leak = facts["hour_leaks"][0]
    assert leak["hour_msk"] == 10 and leak["trades"] == 3
    text = render_deterministic_coach(facts)
    assert "Нарушений стопа: 3 из 4" in text

    assert llm_output_is_grounded("Нарушений стопа: 3 из 4 сделок.", facts)
    assert not llm_output_is_grounded("Вы теряете 99.9% депозита.", facts)
    empty = aggregate_post_trade_facts([], [])
    assert empty["trades_count"] == 0


@pytest.mark.asyncio
async def test_post_trade_service_coach_fallback_without_llm(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "pt.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    now = datetime.now(tz=UTC)
    t = _trade(entry="285.00", exit_="270.00")
    t = t.model_copy(
        update={
            "entry_ts": now - timedelta(hours=3),
            "exit_ts": now - timedelta(hours=2),
            "features": {"planned_sl": "280.00"},
        }
    )

    class _Store:
        def get_candles(self, ticker: str, tf: Timeframe, **kw: Any) -> list[Candle]:
            if tf != Timeframe.H1:
                return []
            return [_bar("269", "290", ts=(now - timedelta(hours=3)).replace(minute=0))]

    xray = SimpleNamespace(_load_all_trades=lambda: [t])
    svc = PostTradeService(session_factory=sf, market_store=_Store(), xray_service=xray)
    result = await svc.coach(limit=10)
    assert result["provider"] == "deterministic"
    assert result["facts"]["stop_violated_count"] == 1
    assert result["trades"][0]["stop_status"] == "VIOLATED"
    assert result["trades"][0]["candle_timeframe"] == "1h"
    assert "AI Post-Trade" in result["coach_markdown"]
    listed = svc.list_metrics(limit=5)
    assert listed[0].planned_sl == Decimal("280.00")
    engine.dispose()


def test_nl_screener_and_alert_parsing() -> None:
    q = parse_nl_screener_query(
        "покажи ликвидные акции в спокойном восходящем тренде с RVOL > 2 и спредом до 15 bps"
    )
    assert q.asset_class == "stock"
    assert q.min_rvol == Decimal("2") and q.max_spread_bps == Decimal("15")
    assert q.regimes == ["calm_trend_up"]
    assert q.min_turnover_rub is not None and q.min_turnover_rub > 0
    with pytest.raises(ValueError):
        ScreenerRuleQuery.model_validate({"regimes": ["moon_phase"]})
    with pytest.raises(ValueError):
        ScreenerRuleQuery.model_validate({"min_rvol": 2.5})  # floats rejected

    specs = parse_nl_alert_specs("создай алерт на пробой VWAP по SBER с RVOL > 2")
    assert [s.rule_type for s in specs] == ["vwap_cross", "rvol_above"]
    assert specs[1].threshold == Decimal("2")
    price = parse_nl_alert_specs("алерт на SBER выше 300")
    assert price[0].rule_type == "price_above" and price[0].threshold == Decimal("300")
    with pytest.raises(ValueError):
        parse_nl_alert_specs("создай алерт на пробой")


class _RowsScreener(ScreenerService):
    def __init__(self, rows: list[ScreenerRow]) -> None:
        super().__init__(market_hub=None, market_store=None)
        self._fixed = rows

    async def _build_rows(self) -> tuple[list[ScreenerRow], dict[str, int]]:
        return list(self._fixed), {}


@pytest.mark.asyncio
async def test_run_custom_screener_and_alert_tools_with_module_gating() -> None:
    def row(ticker: str, rvol: str, spread: int, regime: str, turnover: str) -> ScreenerRow:
        return ScreenerRow(
            ticker=ticker,
            name=ticker,
            asset_class="stock",
            board="TQBR",
            last_price=Decimal("100"),
            turnover_rub=Decimal(turnover),
            spread_bps=spread,
            rvol=Decimal(rvol),
            vwap_dist_pct=Decimal("0.5"),
            regime=regime,
        )

    screener = _RowsScreener(
        [
            row("SBER", "2.50", 8, "calm_trend_up", "500000000"),
            row("GAZP", "1.20", 6, "calm_trend_up", "500000000"),
            row("VTBR", "3.10", 40, "calm_trend_up", "500000000"),
            row("LKOH", "2.80", 9, "choppy_range", "500000000"),
        ]
    )

    created: list[AlertCreateRequest] = []

    class _Alerts:
        def create_alert(self, req: AlertCreateRequest) -> Any:
            created.append(req)
            return SimpleNamespace(model_dump=lambda mode="json": {"ticker": req.ticker})

    executor = ToolExecutor(
        market_hub=SimpleNamespace(),
        order_service=SimpleNamespace(),
        screener_service=screener,
        alert_service=_Alerts(),
    )
    res = await executor.execute(
        "run_custom_screener",
        {
            "query_text": (
                "покажи ликвидные акции в спокойном восходящем тренде "
                "с RVOL > 2 и спредом до 15 bps"
            )
        },
    )
    assert res.trace.status == "ok"
    assert [r["ticker"] for r in res.payload["rows"]] == ["SBER"]

    bad = await executor.execute("run_custom_screener", {"rule_query": {"regimes": ["x"]}})
    assert bad.trace.status == "error"

    proposed = await executor.execute(
        "propose_or_create_alert",
        {
            "query_text": "создай алерт на пробой VWAP по SBER с RVOL > 2",
            "create": False,
        },
    )
    assert proposed.payload["mode"] == "proposed" and not created
    made = await executor.execute(
        "propose_or_create_alert",
        {"query_text": "создай алерт на пробой VWAP по SBER с RVOL > 2"},
    )
    assert made.payload["mode"] == "created" and len(created) == 2

    # enabled_modules gate applies even when callers omit enabled_modules (fallback mode).
    executor.set_enabled_modules_provider(lambda: frozenset())
    blocked = await executor.execute("run_custom_screener", {"query_text": "найди rvol > 2"})
    assert blocked.trace.status == "blocked"
    assert blocked.payload["reason"] == "module_disabled"
    news = await executor.execute("get_news_radar", {})
    assert news.trace.status == "blocked"
    core = await executor.execute("propose_or_create_alert", {"query_text": "алерт на SBER выше 1"})
    assert core.trace.status == "ok"


def test_copilot_service_wires_default_module_gate(tmp_path: Path) -> None:
    cfg = Settings(
        data_dir=tmp_path,
        sqlite_path=tmp_path / "c.db",
        market_dir=tmp_path / "m",
        models_dir=tmp_path / "mo",
        blackbox_dir=tmp_path / "b",
    )
    app = create_app(settings=cfg, vault=InMemoryVault(), allow_live_moex=False)
    with TestClient(app) as client:
        assert app.state.copilot_service._tools._enabled_modules_provider is not None
        resp = client.get("/api/v1/post-trade/summary")
        assert resp.status_code == 200
        assert resp.json()["trades_count"] == 0
        coach = client.post("/api/v1/post-trade/coach", json={"limit": 10})
        assert coach.status_code == 200
        assert coach.json()["provider"] == "deterministic"
