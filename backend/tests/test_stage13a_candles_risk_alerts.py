"""Stage 13A tests: T-Invest candles, MOEX reliability, Risk-First, RegimeId, and Alerts."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.alerts import AlertCreateRequest, AlertUpdateRequest, evaluate_alert_rule
from src.domain.models import (
    BrokerMode,
    Candle,
    OrderSide,
    PortfolioSummary,
    Position,
    Timeframe,
)
from src.domain.risk_engine import (
    OrderDiffRequest,
    RiskLimits,
    RiskSizeRequest,
    calculate_risk_size,
    evaluate_order_diff,
    is_forts_clearing_window,
)
from src.market_data.moex import MoexIssClient
from src.ml.regimes import REGIME_META
from src.services.alerts import AlertService
from src.services.screener import _classify_regime_simple


def _make_candle(
    ticker: str,
    close: str,
    ts: datetime,
    *,
    tf: Timeframe = Timeframe.M5,
    high: str | None = None,
    low: str | None = None,
    volume: str = "1000",
) -> Candle:
    c = Decimal(close)
    return Candle(
        ticker=ticker,
        timeframe=tf,
        ts=ts,
        open=c,
        high=Decimal(high) if high is not None else c + Decimal("0.5"),
        low=Decimal(low) if low is not None else c - Decimal("0.5"),
        close=c,
        volume=Decimal(volume),
    )


def _make_portfolio(
    *,
    cash: str = "1000000.00",
    equity: str = "1000000.00",
    positions: list[Position] | None = None,
) -> PortfolioSummary:
    return PortfolioSummary(
        broker_mode=BrokerMode.PAPER,
        account_id="paper-1",
        account_name="Paper",
        cash_rub=Decimal(cash),
        positions_value_rub=Decimal("0"),
        total_equity_rub=Decimal(equity),
        daily_pnl_rub=Decimal("0"),
        daily_pnl_pct=Decimal("0"),
        unrealized_pnl_rub=Decimal("0"),
        commission_rate_pct=Decimal("0.05"),
        trading_halted=False,
        positions=positions or [],
        updated_at=datetime(2026, 12, 18, 9, 0, tzinfo=UTC),
    )


# ---------------------------------------------------------------------------
# Block 1: TInvestAdapter.get_candles, MOEX opt-in HTTP fallback & FORTS meta
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tinvest_get_candles_pagination_decimal_and_futures() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path.endswith("FindInstrument"):
            query = body["query"]
            if query == "CNYRUBF":
                return httpx.Response(
                    200,
                    json={
                        "instruments": [
                            {
                                "ticker": "CNYRUBF",
                                "classCode": "RFUD",
                                "uid": "uid-cnyrubf",
                                "lot": 1,
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "ticker": "SBER",
                            "classCode": "TQBR",
                            "uid": "uid-sber",
                            "lot": 10,
                        }
                    ]
                },
            )
        if request.url.path.endswith("GetCandles"):
            calls.append(body)
            # First page returns 1 complete + 1 incomplete candle; second page returns empty window
            if len(calls) == 1:
                return httpx.Response(
                    200,
                    json={
                        "candles": [
                            {
                                "open": {"units": "12", "nano": 500000000},
                                "high": {"units": "12", "nano": 750000000},
                                "low": {"units": "12", "nano": 400000000},
                                "close": {"units": "12", "nano": 605000000},
                                "volume": "42",
                                "time": "2026-12-15T07:00:00Z",
                                "isComplete": True,
                            },
                            {
                                "open": {"units": "12", "nano": 600000000},
                                "high": {"units": "12", "nano": 700000000},
                                "low": {"units": "12", "nano": 550000000},
                                "close": {"units": "12", "nano": 650000000},
                                "volume": "5",
                                "time": "2026-12-15T07:01:00Z",
                                "isComplete": False,
                            },
                        ]
                    },
                )
            if len(calls) == 2:
                # Empty window must be skipped cleanly
                return httpx.Response(200, json={"candles": []})
            return httpx.Response(
                200,
                json={
                    "candles": [
                        {
                            "open": {"units": "12", "nano": 610000000},
                            "high": {"units": "12", "nano": 800000000},
                            "low": {"units": "12", "nano": 590000000},
                            "close": {"units": "12", "nano": 725000000},
                            "volume": "100",
                            "time": "2026-12-17T08:00:00Z",
                            "isComplete": True,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="test-token-readonly",
        transport=httpx.MockTransport(handler),
        candle_page_delay_sec=0.0,
    )
    start = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)
    end = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
    candles = await adapter.get_candles("CNYRUBF", Timeframe.M1, start, end)

    # 3 daily windows paginated for 1m candles
    assert len(calls) == 3
    assert all(c["interval"] == "CANDLE_INTERVAL_1_MIN" for c in calls)
    assert all(c["instrumentId"] == "uid-cnyrubf" for c in calls)
    assert len(candles) == 2
    assert isinstance(candles[0].close, Decimal)
    assert candles[0].close == Decimal("12.605")
    assert candles[1].close == Decimal("12.725")


@pytest.mark.asyncio
async def test_moex_refuses_http_downgrade_by_default_and_reports_forts_incomplete() -> None:
    seen_default: list[str] = []

    def https_fail_handler(request: httpx.Request) -> httpx.Response:
        seen_default.append(str(request.url))
        if request.url.scheme == "https":
            raise httpx.ConnectError("TLS reset", request=request)
        return httpx.Response(200, json={"candles": {"columns": [], "data": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(https_fail_handler)) as client:
        moex_strict = MoexIssClient(client=client)
        with pytest.raises(httpx.ConnectError):
            await moex_strict.fetch_candles_for_board(
                "SBER",
                Timeframe.D1,
                date(2026, 12, 1),
                date(2026, 12, 10),
                board="TQBR",
                engine="stock",
                market="shares",
            )
    assert seen_default
    assert all(u.startswith("https://") for u in seen_default)

    # FORTS tolerate_errors=True must report incomplete=True + warnings (not silent empty).
    async with httpx.AsyncClient(transport=httpx.MockTransport(https_fail_handler)) as client:
        moex_forts = MoexIssClient(client=client)
        res = await moex_forts.fetch_candles_for_board_with_meta(
            "SBERF",
            Timeframe.D1,
            date(2026, 12, 1),
            date(2026, 12, 10),
            board="RFUD",
            engine="futures",
            market="forts",
        )
    assert res.candles == []
    assert res.incomplete is True
    assert len(res.warnings) >= 1
    assert moex_forts.last_fetch_incomplete is True


@pytest.mark.asyncio
async def test_market_store_uses_tinvest_fallback_and_priority(tmp_path: Path) -> None:
    store = MarketStore(tmp_path / "market")
    ts = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    ti_candles = [_make_candle("SBERF", "300.50", ts, tf=Timeframe.M1)]
    moex_candles = [_make_candle("SBERF", "301.00", ts, tf=Timeframe.M1)]

    class _FakeEmptyMoex:
        last_fetch_incomplete = True

        async def fetch_candles_for_board_with_meta(self, *_args: Any, **_kwargs: Any) -> Any:
            from src.market_data.moex import CandleFetchResult

            return CandleFetchResult(candles=[], incomplete=True, warnings=["empty"])

    class _FakeGoodMoex:
        last_fetch_incomplete = False

        async def fetch_candles_for_board_with_meta(self, *_args: Any, **_kwargs: Any) -> Any:
            from src.market_data.moex import CandleFetchResult

            return CandleFetchResult(candles=moex_candles, incomplete=False, warnings=[])

    class _FakeTInvest:
        async def get_candles(self, *_args: Any, **_kwargs: Any) -> list[Candle]:
            return ti_candles

    # Fallback when MOEX is incomplete/empty
    rows = await store.ensure_ticker_candles(
        "SBERF",
        Timeframe.M1,
        moex_client=_FakeEmptyMoex(),
        tinvest_client=_FakeTInvest(),
        prefer_tinvest=False,
    )
    assert len(rows) == 1
    assert rows[0].close == Decimal("300.50")

    # Priority when prefer_tinvest=True
    store2 = MarketStore(tmp_path / "market2")
    rows2 = await store2.ensure_ticker_candles(
        "SBERF",
        Timeframe.M1,
        moex_client=_FakeGoodMoex(),
        tinvest_client=_FakeTInvest(),
        prefer_tinvest=True,
    )
    assert len(rows2) == 1
    assert rows2[0].close == Decimal("300.50")


# ---------------------------------------------------------------------------
# Block 2: risk-size API, portfolio_heat, FORTS clearing, RegimeId screener
# ---------------------------------------------------------------------------


def test_risk_size_tqbr_and_forts_point_value() -> None:
    portfolio = _make_portfolio(cash="1000000.00", equity="1000000.00")
    limits = RiskLimits()
    main_now = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)  # 12:00 MSK (MAIN, no clearing)

    # TQBR SBER: lot_size=10, point_value=1 -> risk/lot = (300 - 295) * 10 = 50 RUB
    sber = calculate_risk_size(
        RiskSizeRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("300.00"),
            stop_loss=Decimal("295.00"),
            take_profit=Decimal("310.00"),
            risk_rub=Decimal("525.00"),
        ),
        portfolio,
        limits,
        now_utc=main_now,
    )
    assert sber.lots == 10  # floor(525 / 50)
    assert sber.quantity == 100
    assert sber.point_value == Decimal("1")
    assert sber.risk_rub == Decimal("500.00")
    assert sber.rr_ratio == Decimal("2.00")

    # FORTS CNYRUBF: lot_size=1, point_value=1000 -> risk/lot = (13.00 - 12.90) * 1000 = 100 RUB
    cny = calculate_risk_size(
        RiskSizeRequest(
            ticker="CNYRUBF",
            side=OrderSide.BUY,
            entry_price=Decimal("13.00"),
            stop_loss=Decimal("12.90"),
            take_profit=Decimal("13.20"),
            risk_rub=Decimal("350.00"),
        ),
        portfolio,
        limits,
        now_utc=main_now,
    )
    assert cny.lots == 3  # floor(350 / 100)
    assert cny.point_value == Decimal("1000")
    assert cny.risk_rub == Decimal("300.00")
    assert cny.rr_ratio == Decimal("2.00")


def test_portfolio_heat_and_forts_clearing_windows() -> None:
    portfolio = _make_portfolio(cash="1000000.00", equity="1000000.00")
    limits = RiskLimits(
        portfolio_heat_warn_pct=Decimal("4.00"),
        max_portfolio_heat_pct=Decimal("6.00"),
    )

    # 14:02 MSK == 11:02 UTC (Friday 2026-12-18)
    in_day_clearing = datetime(2026, 12, 18, 11, 2, tzinfo=UTC)
    assert is_forts_clearing_window(in_day_clearing, "CNYRUBF") == (True, "14:00–14:05 МСК")
    assert is_forts_clearing_window(in_day_clearing, "SBER") == (False, None)

    # 18:55 MSK == 15:55 UTC (Friday 2026-12-18)
    in_eve_clearing = datetime(2026, 12, 18, 15, 55, tzinfo=UTC)
    assert is_forts_clearing_window(in_eve_clearing, "IMOEXF") == (True, "18:50–19:05 МСК")

    # 15:00 MSK == 12:00 UTC -> outside clearing
    outside_clearing = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    assert is_forts_clearing_window(outside_clearing, "CNYRUBF") == (False, None)

    # WARN heat check: open risk 35 000 + proposed 10 000 = 45 000 (4.5%)
    eval_warn = evaluate_order_diff(
        OrderDiffRequest(
            ticker="CNYRUBF",
            side=OrderSide.BUY,
            order_type="LIMIT",
            limit_price=Decimal("13.00"),
            stop_loss=Decimal("12.90"),
            risk_rub=Decimal("10000.00"),
        ),
        portfolio,
        limits,
        now_utc=in_day_clearing,
        open_positions_risk_rub=Decimal("35000.00"),
    )
    codes_warn = {c.code: c.severity for c in eval_warn.checks}
    assert codes_warn["PORTFOLIO_HEAT"] == "WARN"
    assert codes_warn["FORTS_CLEARING_WINDOW"] == "WARN"

    # BLOCK heat check: open risk 55 000 + proposed 10 000 = 65 000 (6.5%)
    eval_block = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            order_type="LIMIT",
            limit_price=Decimal("300.00"),
            stop_loss=Decimal("295.00"),
            risk_rub=Decimal("10000.00"),
        ),
        portfolio,
        limits,
        now_utc=outside_clearing,
        open_positions_risk_rub=Decimal("55000.00"),
    )
    codes_block = {c.code: c.severity for c in eval_block.checks}
    assert codes_block["PORTFOLIO_HEAT"] == "BLOCK"
    assert "FORTS_CLEARING_WINDOW" not in codes_block
    assert eval_block.verdict == "BLOCK"


def test_screener_regime_uses_canonical_regime_ids() -> None:
    base = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    uptrend = [
        _make_candle(
            "SBER",
            str(Decimal("100") + Decimal("0.3") * i),
            base + timedelta(hours=i),
            tf=Timeframe.H1,
            high=str(Decimal("100.2") + Decimal("0.3") * i),
            low=str(Decimal("99.8") + Decimal("0.3") * i),
        )
        for i in range(40)
    ]
    downtrend = [
        _make_candle(
            "GAZP",
            str(Decimal("200") - Decimal("0.5") * i),
            base + timedelta(hours=i),
            tf=Timeframe.H1,
            high=str(Decimal("200.2") - Decimal("0.5") * i),
            low=str(Decimal("199.8") - Decimal("0.5") * i),
        )
        for i in range(40)
    ]
    flat = [
        _make_candle(
            "VTBR",
            "100.0" if i % 2 == 0 else "100.2",
            base + timedelta(hours=i),
            tf=Timeframe.H1,
        )
        for i in range(40)
    ]
    r_up = _classify_regime_simple(uptrend, "SBER")
    r_down = _classify_regime_simple(downtrend, "GAZP")
    r_flat = _classify_regime_simple(flat, "VTBR")

    assert r_up in REGIME_META
    assert r_down in REGIME_META
    assert r_flat in REGIME_META
    assert r_up == "calm_trend_up"
    assert r_down == "calm_trend_down"
    assert r_flat == "choppy_range"


def test_risk_size_rest_endpoint(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path)
    app = create_app(cfg, vault=InMemoryVault(), allow_live_moex=False)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/orders/risk-size",
            json={
                "ticker": "SBER",
                "side": "buy",
                "entry_price": "300.00",
                "stop_loss": "295.00",
                "take_profit": "315.00",
                "risk_rub": "1000.00",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["lots"] == 20
        assert body["rr_ratio"] == "3.00"
        assert body["portfolio_heat_pct"] == "0.10"
        assert body["point_value"] == "1"


# ---------------------------------------------------------------------------
# Block 3: AlertService, cooldown, WS ring buffer & REST API
# ---------------------------------------------------------------------------


def test_alert_rules_pure_decimal() -> None:
    ok, val, msg = evaluate_alert_rule(
        "price_above",
        Decimal("305.00"),
        ticker="SBER",
        last_price=Decimal("305.50"),
    )
    assert ok is True and val == Decimal("305.50") and "SBER" in msg

    ok_cross, _, _ = evaluate_alert_rule(
        "vwap_cross",
        None,
        ticker="SBER",
        last_price=Decimal("301.00"),
        prev_price=Decimal("299.00"),
        vwap=Decimal("300.00"),
    )
    assert ok_cross is True

    ok_rvol, val_rvol, _ = evaluate_alert_rule(
        "rvol_above",
        Decimal("1.50"),
        ticker="SBER",
        last_price=Decimal("300.00"),
        rvol=Decimal("2.10"),
    )
    assert ok_rvol is True and val_rvol == Decimal("2.10")


@pytest.mark.asyncio
async def test_alert_service_background_cooldown_and_ws_ring_buffer(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "alerts.db")
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    now_holder = [datetime(2026, 12, 18, 10, 0, tzinfo=UTC)]
    pushed: list[dict[str, Any]] = []

    class _FakeQuote:
        def __init__(self, ticker: str, last_price: Decimal) -> None:
            self.ticker = ticker
            self.last_price = last_price

    class _FakeHub:
        def __init__(self) -> None:
            self.price = Decimal("300.00")

        async def refresh_quotes(self) -> tuple[list[_FakeQuote], str]:
            return [_FakeQuote("SBER", self.price)], "moex_live"

    hub = _FakeHub()
    svc = AlertService(
        session_factory,
        hub,
        event_callback=pushed.append,
        clock=lambda: now_holder[0],
    )

    one_shot = svc.create_alert(
        AlertCreateRequest(
            ticker="SBER",
            rule_type="price_above",
            threshold=Decimal("305.00"),
            mode="one_shot",
        )
    )
    rep = svc.create_alert(
        AlertCreateRequest(
            ticker="SBER",
            rule_type="price_above",
            threshold=Decimal("304.00"),
            mode="repeatable",
            cooldown_sec=60,
        )
    )

    # Trigger via run_once (no WS open)
    hub.price = Decimal("306.00")
    ev1 = await svc.run_once()
    assert len(ev1) == 2
    assert len(pushed) == 2

    # one_shot must now be TRIGGERED; repeatable must honor 60s cooldown
    alerts_after = {a.id: a for a in svc.list_alerts()}
    assert alerts_after[one_shot.id].status == "TRIGGERED"
    assert alerts_after[rep.id].status == "ACTIVE"

    now_holder[0] = now_holder[0] + timedelta(seconds=30)
    ev2 = await svc.run_once()
    assert ev2 == []

    now_holder[0] = now_holder[0] + timedelta(seconds=35)
    ev3 = await svc.run_once()
    assert len(ev3) == 1
    assert ev3[0].alert_id == rep.id

    # Update & delete
    updated = svc.update_alert(rep.id, AlertUpdateRequest(status="DISABLED"))
    assert updated.status == "DISABLED"
    assert svc.delete_alert(one_shot.id) is True
    assert svc.delete_alert("non-existent") is False
    assert len(svc.list_events()) == 3
    engine.dispose()


def test_alerts_rest_api_and_ws_ring_buffer(tmp_path: Path) -> None:
    cfg = Settings(data_dir=tmp_path)
    app = create_app(cfg, vault=InMemoryVault(), allow_live_moex=False)
    with TestClient(app) as client:
        create_resp = client.post(
            "/api/v1/alerts",
            json={
                "ticker": "GAZP",
                "rule_type": "price_below",
                "threshold": "130.50",
                "mode": "one_shot",
                "note": "Поддержка",
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        alert_id = created["id"]

        listed = client.get("/api/v1/alerts")
        assert listed.status_code == 200
        assert any(a["id"] == alert_id for a in listed.json())

        patched = client.patch(f"/api/v1/alerts/{alert_id}", json={"status": "DISABLED"})
        assert patched.status_code == 200
        assert patched.json()["status"] == "DISABLED"

        # Ring buffer delivers pushed alert event independently to two WS clients
        hub = app.state.hub
        hub.push_alert_event(
            {
                "id": "aev-test-1",
                "alert_id": alert_id,
                "ticker": "GAZP",
                "rule_type": "price_below",
                "threshold": "130.50",
                "trigger_value": "129.90",
                "message": "Алерт GAZP: цена 129.9 ≤ 130.5",
                "triggered_at": datetime.now(tz=UTC).isoformat(),
            }
        )
        ev_c1 = hub._drain_alert_events("client-a")
        ev_c2 = hub._drain_alert_events("client-b")
        ev_c1_repeat = hub._drain_alert_events("client-a")
        assert len(ev_c1) == 1
        assert len(ev_c2) == 1
        assert ev_c1_repeat == []
        hub.unregister_ws_client("client-a")
        hub.unregister_ws_client("client-b")

        deleted = client.delete(f"/api/v1/alerts/{alert_id}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}

        events_resp = client.get("/api/v1/alerts/events")
        assert events_resp.status_code == 200
