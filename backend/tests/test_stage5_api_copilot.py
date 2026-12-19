"""Stage 5 Wave 1 tests: intraday REST API router, Copilot tools, and AI-to-Money wall."""

from __future__ import annotations

import sys
import types
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.ai.copilot import CopilotChatRequest, CopilotService, parse_mentions
from src.ai.tools import ALLOWED_TOOLS, OPENAI_TOOL_SCHEMAS, ToolExecutor
from src.api.routers.intraday import create_intraday_router
from src.db.sqlite import (
    OrderDiffRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import (
    BrokerMode,
    Candle,
    DecimalModel,
    Orderbook,
    OrderbookLevel,
    PortfolioSummary,
    Quote,
    TapePrint,
    Timeframe,
)


class _FakeScannerRow(DecimalModel):
    ticker: str
    name: str
    asset_class: str
    board: str
    last_price: Decimal
    change_pct: Decimal
    vwap: Decimal
    vwap_deviation_pct: Decimal
    orh: Decimal
    orl: Decimal
    rvol: Decimal
    atr_intraday: Decimal
    position_state: str
    in_play_score: Decimal
    orb_signal: str


class _FakeOverlayPoint(DecimalModel):
    ts: datetime
    vwap: Decimal | None = None
    vwap_upper_1s: Decimal | None = None
    vwap_lower_1s: Decimal | None = None
    vwap_upper_2s: Decimal | None = None
    vwap_lower_2s: Decimal | None = None
    rvol: Decimal | None = None
    atr_intraday: Decimal | None = None


class _FakeOverlaysResponse(DecimalModel):
    ticker: str
    timeframe: Timeframe
    session_date: str | None
    vwap: Decimal | None
    vwap_upper_1s: Decimal | None
    vwap_lower_1s: Decimal | None
    orh: Decimal | None
    orl: Decimal | None
    rvol: Decimal | None
    atr_intraday: Decimal | None
    position_state: str
    points: list[_FakeOverlayPoint]


class _FakeWall(DecimalModel):
    side: str
    price: Decimal
    lots: int
    notional_rub: Decimal
    multiple_of_median: Decimal
    distance_bps: Decimal


class _FakeMicroSnapshot(DecimalModel):
    ticker: str
    spread_bps: Decimal | None
    imbalance_ratio: Decimal | None
    bid_volume: int
    ask_volume: int
    tape_buy_pressure_pct: Decimal | None
    tape_prints_per_min: Decimal | None
    median_level_volume: Decimal | None
    wall_threshold_multiple: Decimal = Decimal("2.8")
    walls: list[_FakeWall]
    updated_at: datetime


class _FakeMarketStore:
    def __init__(self, candles_by_ticker: dict[str, list[Candle]] | None = None) -> None:
        self._candles = candles_by_ticker or {}

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 500) -> list[Candle]:
        _ = timeframe
        return list(self._candles.get(ticker.upper(), []))[-limit:]


class _FakeMarketHub:
    def __init__(
        self,
        *,
        market_store: _FakeMarketStore | None = None,
        use_direct_micro: bool = True,
    ) -> None:
        self.market_store = market_store
        self._use_direct_micro = use_direct_micro
        now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        self._quotes = [
            Quote(
                ticker="SBER",
                name="Сбербанк",
                sector="Финансы",
                lot_size=10,
                last_price=Decimal("285.40"),
                prev_close=Decimal("280.00"),
                change_abs=Decimal("5.40"),
                change_pct=Decimal("1.93"),
                volume=Decimal("1500000"),
                updated_at=now,
            ),
            Quote(
                ticker="IMOEXF",
                name="Индекс МосБиржи (вечн.)",
                sector="Фьючерсы FORTS",
                lot_size=1,
                last_price=Decimal("2750.50"),
                prev_close=Decimal("2765.00"),
                change_abs=Decimal("-14.50"),
                change_pct=Decimal("-0.52"),
                volume=Decimal("42000"),
                updated_at=now,
                asset_class="futures",
                board="RFUD",
                short_allowed=True,
                default_commission_pct=Decimal("0.01"),
            ),
        ]
        self._now = now

    async def get_portfolio(self) -> PortfolioSummary:
        return PortfolioSummary(
            broker_mode=BrokerMode.PAPER,
            account_id="paper-1",
            account_name="Paper",
            cash_rub=Decimal("1000000.00"),
            positions_value_rub=Decimal("0.00"),
            total_equity_rub=Decimal("1000000.00"),
            daily_pnl_rub=Decimal("0.00"),
            daily_pnl_pct=Decimal("0.00"),
            unrealized_pnl_rub=Decimal("0.00"),
            updated_at=self._now,
        )

    async def get_tickers(self) -> list[Quote]:
        return list(self._quotes)

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 120) -> list[Candle]:
        if self.market_store is not None:
            return self.market_store.get_candles(ticker, timeframe, limit=limit)
        return []

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        _ = depth
        return Orderbook(
            ticker=ticker,
            bids=[
                OrderbookLevel(price=Decimal("285.30"), quantity=100, total_rub=Decimal("28530")),
                OrderbookLevel(price=Decimal("285.20"), quantity=900, total_rub=Decimal("256680")),
            ],
            asks=[
                OrderbookLevel(price=Decimal("285.40"), quantity=120, total_rub=Decimal("34248")),
                OrderbookLevel(price=Decimal("285.50"), quantity=110, total_rub=Decimal("31405")),
            ],
            spread_abs=Decimal("0.10"),
            spread_pct=Decimal("0.0350"),
            updated_at=self._now,
            source="simulated",
        )

    def get_tape(self, ticker: str) -> list[TapePrint]:
        _ = ticker
        return [
            TapePrint(
                ts=self._now,
                price=Decimal("285.40"),
                lots=25,
                side="BUY",
                notional_rub=Decimal("71350"),
            )
        ]

    def get_microstructure(self, ticker: str) -> _FakeMicroSnapshot:
        if not self._use_direct_micro:
            raise NotImplementedError("fallback path test")
        return _FakeMicroSnapshot(
            ticker=ticker,
            spread_bps=Decimal("3.5"),
            imbalance_ratio=Decimal("0.42"),
            bid_volume=1000,
            ask_volume=400,
            tape_buy_pressure_pct=Decimal("68.4"),
            tape_prints_per_min=Decimal("18.5"),
            median_level_volume=Decimal("110"),
            walls=[
                _FakeWall(
                    side="BID",
                    price=Decimal("285.20"),
                    lots=900,
                    notional_rub=Decimal("2566800"),
                    multiple_of_median=Decimal("8.2"),
                    distance_bps=Decimal("7.0"),
                ),
                _FakeWall(
                    side="ASK",
                    price=Decimal("285.80"),
                    lots=400,
                    notional_rub=Decimal("1143200"),
                    multiple_of_median=Decimal("3.6"),
                    distance_bps=Decimal("14.0"),
                ),
            ],
            updated_at=self._now,
        )


class _FakeOrderService:
    def __init__(self, session_factory: Any | None = None) -> None:
        self._session_factory = session_factory
        self.created_diffs: list[Any] = []
        self.executed_calls: int = 0
        self.reset_reasons: list[str] = []
        self._cooldown_active = True
        self._cooldown_until = "2026-12-19T10:15:00+00:00"
        self._cooldown_rem = 600
        self._consecutive_losses = 2

    def get_risk_settings(self) -> dict[str, Any]:
        return {
            "trading_halted": False,
            "max_risk_per_trade_pct": Decimal("1.0"),
            "max_position_weight_pct": Decimal("25.0"),
            "daily_loss_limit_pct": Decimal("3.0"),
            "max_daily_loss_rub": Decimal("30000.00"),
            "max_trades_per_day": 8,
        }

    def get_session_status(self, now_utc: datetime | None = None) -> dict[str, Any]:
        _ = now_utc
        return {
            "session": "MAIN",
            "label_ru": "Основная сессия MOEX",
            "is_thin": False,
            "is_open": True,
            "minutes_to_close": 45,
            "msk_time_iso": "2026-12-19T18:05:00+03:00",
            "trades_today": 3,
            "max_trades_per_day": 8,
            "cooldown_active": self._cooldown_active,
            "cooldown_until_utc": self._cooldown_until if self._cooldown_active else None,
            "cooldown_remaining_seconds": self._cooldown_rem if self._cooldown_active else 0,
            "consecutive_losses": self._consecutive_losses,
            "overnight_cash_hint": (
                "До закрытия ≤ 60 мин: свободный кэш на ночь можно держать в TMON/LQDT."
            ),
        }

    def reset_cooldown(self, reason: str) -> dict[str, Any]:
        cleaned = reason.strip()
        if len(cleaned) < 3:
            raise ValueError("Причина сброса обязательна.")
        self.reset_reasons.append(cleaned)
        self._cooldown_active = False
        self._cooldown_rem = 0
        self._consecutive_losses = 0
        return {
            **self.get_session_status(),
            "audit_message": f"Анти-тильт пауза сброшена. Причина: {cleaned}",
        }

    async def create_diff(self, req: Any) -> dict[str, Any]:
        self.created_diffs.append(req)
        ticker = getattr(req, "ticker", None) or req["ticker"]
        side = getattr(req, "side", None) or req["side"]
        side_str = side.value if hasattr(side, "value") else str(side)
        risk_pct = getattr(req, "risk_pct", None)
        if risk_pct is None and isinstance(req, dict):
            risk_pct = req.get("risk_pct")
        diff_id = f"diff-{len(self.created_diffs)}"
        if self._session_factory is not None:
            with self._session_factory() as db:
                db.add(
                    OrderDiffRecord(
                        id=diff_id,
                        broker_mode="paper",
                        source="copilot",
                        ticker=ticker,
                        side=side_str,
                        order_type="MARKET",
                        lots=2,
                        quantity=2,
                        lot_size=1,
                        entry_price=Decimal("2750.50"),
                        risk_pct=Decimal(str(risk_pct)) if risk_pct is not None else Decimal("0.5"),
                        risk_rub=Decimal("5000.00"),
                        status="DRAFT",
                        verdict="OK",
                        before_after_json="{}",
                        checks_json="[]",
                    )
                )
                db.commit()
        return {
            "id": diff_id,
            "status": "DRAFT",
            "ticker": ticker,
            "side": side_str,
            "order_type": "MARKET",
            "lots": 2,
            "quantity": 2,
            "entry_price": Decimal("2750.50"),
            "notional_rub": Decimal("5501.00"),
            "commission_rub": Decimal("0.55"),
            "risk_rub": Decimal("5000.00"),
            "risk_pct": Decimal(str(risk_pct)) if risk_pct is not None else Decimal("0.5"),
            "verdict": "OK",
        }

    def get_diff(self, diff_id: str) -> dict[str, Any] | None:
        _ = diff_id
        return None

    def list_trades(self, *, limit: int = 100) -> list[Any]:
        _ = limit
        return []


class _FakeBacktestService:
    def __init__(self) -> None:
        self.last_request: Any | None = None

    def list_strategies(self) -> list[Any]:
        return []

    def run(self, request: Any) -> dict[str, Any]:
        self.last_request = request
        return {
            "ticker": getattr(request, "ticker", "SBER"),
            "strategy": getattr(request, "strategy", "orb_breakout"),
            "strategy_name": "Пробой диапазона открытия (ORB)",
            "start_date": "2026-12-12",
            "end_date": "2026-12-19",
            "timeframe": "5m",
            "eod_flat": True,
            "eod_flat_exits": 4,
            "total_return_pct": Decimal("3.45"),
            "alpha_vs_bh_pct": Decimal("1.20"),
            "max_drawdown_pct": Decimal("1.10"),
            "sharpe_ratio": Decimal("1.85"),
            "win_rate_pct": Decimal("62.5"),
            "trades_count": 8,
            "total_commission_rub": Decimal("420.50"),
        }


def _install_sibling_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    empty_scanner: bool = False,
) -> None:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    intraday_mod = types.ModuleType("src.domain.intraday")

    def _build_scanner(
        market_store: Any,
        quotes: dict[str, Any] | None = None,
        *,
        asset_filter: str | None = None,
    ) -> list[_FakeScannerRow]:
        _ = (market_store, quotes)
        if empty_scanner:
            return []
        rows = [
            _FakeScannerRow(
                ticker="SBER",
                name="Сбербанк",
                asset_class="stock",
                board="TQBR",
                last_price=Decimal("285.40"),
                change_pct=Decimal("1.93"),
                vwap=Decimal("283.10"),
                vwap_deviation_pct=Decimal("0.81"),
                orh=Decimal("284.50"),
                orl=Decimal("281.00"),
                rvol=Decimal("2.15"),
                atr_intraday=Decimal("1.35"),
                position_state="orb_breakout_up",
                in_play_score=Decimal("88.5"),
                orb_signal="BREAKOUT_UP",
            ),
            _FakeScannerRow(
                ticker="IMOEXF",
                name="Индекс МосБиржи (вечн.)",
                asset_class="futures",
                board="RFUD",
                last_price=Decimal("2750.50"),
                change_pct=Decimal("-0.52"),
                vwap=Decimal("2758.00"),
                vwap_deviation_pct=Decimal("-0.27"),
                orh=Decimal("2765.00"),
                orl=Decimal("2752.00"),
                rvol=Decimal("1.65"),
                atr_intraday=Decimal("12.40"),
                position_state="orb_breakout_down",
                in_play_score=Decimal("74.0"),
                orb_signal="BREAKOUT_DOWN",
            ),
        ]
        if asset_filter:
            rows = [r for r in rows if r.asset_class == asset_filter]
        return rows

    def _build_overlays(
        ticker: str,
        timeframe: Timeframe,
        candles: list[Candle],
    ) -> _FakeOverlaysResponse:
        _ = candles
        return _FakeOverlaysResponse(
            ticker=ticker,
            timeframe=timeframe,
            session_date="2026-12-19",
            vwap=Decimal("283.10"),
            vwap_upper_1s=Decimal("284.20"),
            vwap_lower_1s=Decimal("282.00"),
            orh=Decimal("284.50"),
            orl=Decimal("281.00"),
            rvol=Decimal("2.15"),
            atr_intraday=Decimal("1.35"),
            position_state="orb_breakout_up",
            points=[
                _FakeOverlayPoint(
                    ts=now,
                    vwap=Decimal("283.10"),
                    vwap_upper_1s=Decimal("284.20"),
                    vwap_lower_1s=Decimal("282.00"),
                    vwap_upper_2s=Decimal("285.30"),
                    vwap_lower_2s=Decimal("280.90"),
                    rvol=Decimal("2.15"),
                    atr_intraday=Decimal("1.35"),
                )
            ],
        )

    intraday_mod.build_intraday_scanner = _build_scanner  # type: ignore[attr-defined]
    intraday_mod.build_intraday_overlays = _build_overlays  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "src.domain.intraday", intraday_mod)

    micro_mod = types.ModuleType("src.domain.microstructure")

    def _analyze_microstructure(
        orderbook: Orderbook,
        tape: list[TapePrint],
        *,
        wall_multiple: Decimal = Decimal("2.8"),
    ) -> _FakeMicroSnapshot:
        _ = (tape, wall_multiple)
        return _FakeMicroSnapshot(
            ticker=orderbook.ticker,
            spread_bps=Decimal("3.5"),
            imbalance_ratio=Decimal("0.33"),
            bid_volume=1000,
            ask_volume=500,
            tape_buy_pressure_pct=Decimal("71.0"),
            tape_prints_per_min=Decimal("12.0"),
            median_level_volume=Decimal("100"),
            walls=[
                _FakeWall(
                    side="BID",
                    price=Decimal("285.20"),
                    lots=900,
                    notional_rub=Decimal("2566800"),
                    multiple_of_median=Decimal("9.0"),
                    distance_bps=Decimal("7.0"),
                )
            ],
            updated_at=now,
        )

    micro_mod.analyze_microstructure = _analyze_microstructure  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "src.domain.microstructure", micro_mod)


def _sample_candles(ticker: str = "SBER") -> list[Candle]:
    return [
        Candle(
            ticker=ticker,
            timeframe=Timeframe.M5,
            ts=datetime(2026, 12, 19, 6, 30, tzinfo=UTC),
            open=Decimal("282.00"),
            high=Decimal("284.50"),
            low=Decimal("281.00"),
            close=Decimal("284.10"),
            volume=Decimal("50000"),
        )
    ]


def test_intraday_router_all_five_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_sibling_stubs(monkeypatch)
    store = _FakeMarketStore({"SBER": _sample_candles("SBER")})
    hub = _FakeMarketHub(market_store=store)
    orders = _FakeOrderService()
    app = FastAPI()
    app.include_router(create_intraday_router(hub, store, orders))
    client = TestClient(app)

    # 1. Scanner all + filter futures
    r_all = client.get("/api/v1/intraday/scanner?asset_class=all")
    assert r_all.status_code == 200
    rows = r_all.json()
    assert len(rows) == 2
    assert rows[0]["ticker"] == "SBER"
    assert isinstance(rows[0]["in_play_score"], str)  # Decimal serialized as string
    assert rows[0]["vwap"] == "283.10"

    r_fut = client.get("/api/v1/intraday/scanner?asset_class=futures")
    assert r_fut.status_code == 200
    assert [r["ticker"] for r in r_fut.json()] == ["IMOEXF"]

    r_bad_filter = client.get("/api/v1/intraday/scanner?asset_class=crypto")
    assert r_bad_filter.status_code == 422

    # 2. Overlays
    r_ov = client.get("/api/v1/intraday/SBER/overlays?timeframe=5m")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["ticker"] == "SBER"
    assert ov["vwap"] == "283.10"
    assert ov["vwap_upper_1s"] == "284.20"
    assert ov["vwap_lower_1s"] == "282.00"
    assert ov["orh"] == "284.50"
    assert ov["orl"] == "281.00"
    assert ov["position_state"] == "orb_breakout_up"
    assert len(ov["points"]) == 1
    assert isinstance(ov["points"][0]["vwap_upper_2s"], str)

    assert client.get("/api/v1/intraday/UNKNOWN/overlays?timeframe=5m").status_code == 404
    assert client.get("/api/v1/intraday/SBER/overlays?timeframe=7m").status_code == 422

    # 3. Microstructure (direct + fallback)
    r_mic = client.get("/api/v1/intraday/SBER/microstructure")
    assert r_mic.status_code == 200
    mic = r_mic.json()
    assert mic["spread_bps"] == "3.5"
    assert mic["imbalance_ratio"] == "0.42"
    assert len(mic["walls"]) == 2

    hub_fb = _FakeMarketHub(market_store=store, use_direct_micro=False)
    app_fb = FastAPI()
    app_fb.include_router(create_intraday_router(hub_fb, store, orders))
    r_mic_fb = TestClient(app_fb).get("/api/v1/intraday/SBER/microstructure")
    assert r_mic_fb.status_code == 200
    assert r_mic_fb.json()["tape_buy_pressure_pct"] == "71.0"

    # 4. Session status
    r_sess = client.get("/api/v1/intraday/session-status")
    assert r_sess.status_code == 200
    sess = r_sess.json()
    assert sess["session"] == "MAIN"
    assert sess["trades_today"] == 3
    assert sess["max_trades_per_day"] == 8
    assert sess["cooldown_active"] is True
    assert sess["cooldown_remaining_seconds"] == 600
    assert sess["consecutive_losses"] == 2
    assert "TMON" in sess["overnight_cash_hint"]

    # 5. Cooldown reset validation + success
    assert client.post("/api/v1/risk/cooldown/reset", json={"reason": ""}).status_code == 422
    assert client.post("/api/v1/risk/cooldown/reset", json={"reason": "   "}).status_code == 422
    assert client.post("/api/v1/risk/cooldown/reset", json={"reason": "ok"}).status_code == 422

    r_reset = client.post(
        "/api/v1/risk/cooldown/reset",
        json={"reason": "Проверил план и риск-лимиты"},
    )
    assert r_reset.status_code == 200
    body = r_reset.json()
    assert body["cooldown_active"] is False
    assert body["cooldown_remaining_seconds"] == 0
    assert "audit_message" in body
    assert orders.reset_reasons == ["Проверил план и риск-лимиты"]


def test_intraday_scanner_empty_when_unseeded(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_sibling_stubs(monkeypatch, empty_scanner=True)
    store = _FakeMarketStore({})
    hub = _FakeMarketHub(market_store=store)
    app = FastAPI()
    app.include_router(create_intraday_router(hub, store, _FakeOrderService()))
    client = TestClient(app)

    resp = client.get("/api/v1/intraday/scanner")
    assert resp.status_code == 200
    assert resp.json() == []


def test_parse_mentions_stage5_aliases_and_forts() -> None:
    parsed = parse_mentions("@радар @плотности @сессия @IMOEXF @CNYRUBF @USDRUBF @GLDRUBF")
    assert parsed.wants_intraday is True
    assert parsed.wants_micro is True
    assert parsed.wants_session is True
    assert parsed.tickers == ["IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF"]

    parsed_en = parse_mentions("@intraday @micro @session")
    assert parsed_en.wants_intraday is True
    assert parsed_en.wants_micro is True
    assert parsed_en.wants_session is True


@pytest.mark.asyncio
async def test_copilot_stage5_five_russian_scenarios(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_sibling_stubs(monkeypatch)
    engine = create_sqlite_engine(tmp_path / "copilot_s5.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    store = _FakeMarketStore({"SBER": _sample_candles("SBER")})
    hub = _FakeMarketHub(market_store=store)
    orders = _FakeOrderService(session_factory=sf)
    backtest = _FakeBacktestService()

    # Ensure BacktestRequest accepts orb_breakout/timeframe/eod_flat even before Wave 2 merge.
    import src.domain.backtest as bt_mod

    class _FakeBacktestRequest:
        model_fields = {
            "ticker": None,
            "strategy": None,
            "period_years": None,
            "skip_high_vol_stress": None,
            "timeframe": None,
            "eod_flat": None,
        }

        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

    monkeypatch.setattr(bt_mod, "BacktestRequest", _FakeBacktestRequest)

    service = CopilotService(
        session_factory=sf,
        market_hub=hub,
        order_service=orders,
        backtest_service=backtest,
        market_store=store,
    )

    # 1. «что сегодня в игре @intraday?»
    r1 = await service.chat(CopilotChatRequest(message="что сегодня в игре @intraday?"))
    a1 = r1.assistant_message
    assert any(t.tool == "get_intraday_scanner" and t.status == "ok" for t in a1.tool_trace)
    assert "SBER" in a1.content
    assert "IMOEXF" in a1.content
    assert "не является ИИР" in a1.content

    # 2. «проверь плотности и VWAP по @SBER @micro»
    r2 = await service.chat(
        CopilotChatRequest(message="проверь плотности и VWAP по @SBER @micro", timeframe="5m")
    )
    a2 = r2.assistant_message
    assert any(t.tool == "get_microstructure_snapshot" and t.status == "ok" for t in a2.tool_trace)
    ann_labels = " | ".join(ann.label for ann in a2.chart_annotations)
    assert "VWAP" in ann_labels
    assert "ORH" in ann_labels
    assert "ORL" in ann_labels
    assert "Плотность BID" in ann_labels
    assert "285" in a2.content
    assert "не являются ИИР" in a2.content

    # 3. «какой статус сессии и анти-тильта @session?»
    r3 = await service.chat(
        CopilotChatRequest(message="какой статус сессии и анти-тильта @session?")
    )
    a3 = r3.assistant_message
    assert any(t.tool == "get_session_guard_status" and t.status == "ok" for t in a3.tool_trace)
    assert "Основная сессия MOEX" in a3.content
    assert "3 / 8" in a3.content
    assert "TMON/LQDT" in a3.content
    assert "АКТИВНА" in a3.content

    # 4. «собери шорт по @IMOEXF с риском 0.5%»
    r4 = await service.chat(CopilotChatRequest(message="собери шорт по @IMOEXF с риском 0.5%"))
    a4 = r4.assistant_message
    assert a4.order_diff is not None
    assert a4.order_diff["status"] == "DRAFT"
    assert a4.order_diff["side"] == "sell"
    assert a4.order_diff["ticker"] == "IMOEXF"
    assert a4.order_diff["risk_pct"] == "0.5"
    assert orders.executed_calls == 0
    assert "НЕ исполнена" in a4.content

    # 5. «прогони интрадей бэктест ORB на @SBER»
    r5 = await service.chat(CopilotChatRequest(message="прогони интрадей бэктест ORB на @SBER"))
    a5 = r5.assistant_message
    assert any(t.tool == "run_strategy_backtest" and t.status == "ok" for t in a5.tool_trace)
    assert backtest.last_request is not None
    assert backtest.last_request.strategy == "orb_breakout"
    assert backtest.last_request.timeframe == Timeframe.M5
    assert backtest.last_request.eod_flat is True
    assert a5.backtest_summary is not None
    assert "ORB" in a5.content


@pytest.mark.asyncio
async def test_ai_to_money_wall_preserved() -> None:
    schema_names = {item["function"]["name"] for item in OPENAI_TOOL_SCHEMAS}
    assert schema_names == ALLOWED_TOOLS
    forbidden = {
        "place_order",
        "execute_order",
        "submit_order",
        "cancel_order",
        "cancel_all_orders",
        "modify_order",
        "approve_order_diff",
        "reset_cooldown",
    }
    assert schema_names.isdisjoint(forbidden)

    executor = ToolExecutor(market_hub=_FakeMarketHub(), order_service=_FakeOrderService())
    for name in ("execute_order", "cancel_order", "approve_diff", "reset_cooldown"):
        res = await executor.execute(name, {})
        assert res.trace.status == "blocked"
        assert res.payload.get("blocked") is True
