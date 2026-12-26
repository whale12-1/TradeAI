"""Stage 21C-3: classic indicators, CSV, Transaction Pocket, cross-ticker stops."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.market import create_market_router
from src.brokers.base import OrderRequest, OrderResult, ReadOnlyBrokerError
from src.db.quik_store import init_quik_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.chart_indicators import adx, donchian, ichimoku, obv, parabolic_sar, stochastic, wma
from src.domain.conditional_orders import ConditionalOrderType
from src.domain.models import BrokerMode, Candle, OrderSide, PortfolioSummary, Timeframe
from src.domain.risk_engine import RiskLimits
from src.services.chart import ChartService, IndicatorComputeRequest, IndicatorSpec
from src.services.conditional_orders import ConditionalOrderBlockedError, ConditionalOrderService
from src.services.transaction_pocket import (
    PocketExecuteRequest,
    PocketItemInput,
    TransactionPocketService,
)

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


def _candles(count: int = 90, ticker: str = "SBER") -> list[Candle]:
    rows: list[Candle] = []
    for index in range(count):
        close = Decimal("100") + Decimal(index) / Decimal("10")
        rows.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=NOW + timedelta(days=index),
                open=close - Decimal("0.2"),
                high=close + Decimal("1"),
                low=close - Decimal("1"),
                close=close,
                volume=Decimal(1000 + index * 10),
            )
        )
    return rows


def _factory(tmp_path: Path) -> Any:
    engine = create_sqlite_engine(tmp_path / "stage21c3.sqlite3")
    init_sqlite_db(engine)
    init_quik_db(engine)
    return make_session_factory(engine)


def test_classic_indicators_are_prefix_invariant_and_warm_up() -> None:
    rows = _candles()
    closes = [row.close for row in rows]
    functions = (
        lambda data: wma([row.close for row in data], 20),
        lambda data: ichimoku(data, 9, 26, 52),
        lambda data: parabolic_sar(data, Decimal("0.02"), Decimal("0.2")),
        lambda data: adx(data, 14),
        lambda data: stochastic(data, 14, 3),
        obv,
        lambda data: donchian(data, 20),
    )
    for function in functions:
        full = function(rows)
        for size in (30, 55, len(rows)):
            assert full[:size] == function(rows[:size])
    assert wma(closes, 20)[18] is None and wma(closes, 20)[19] is not None
    assert adx(rows, 14)[26][0] is None and adx(rows, 14)[27][0] is not None
    assert stochastic(rows, 14, 3)[14][1] is None
    assert stochastic(rows, 14, 3)[15][1] is not None
    assert obv(rows)[0] == Decimal("0")


class _Store:
    def __init__(self, rows: list[Candle]) -> None:
        self.rows = rows

    def get_candles(
        self, _ticker: str, _timeframe: Timeframe, limit: int = 500, **kwargs: Any
    ) -> list[Candle]:
        end = kwargs.get("end")
        selected = [row for row in self.rows if end is None or row.ts <= end]
        return selected[-limit:]


def test_chart_metadata_and_series_alignment(tmp_path: Path) -> None:
    rows = _candles()
    service = ChartService(_factory(tmp_path), _Store(rows))  # type: ignore[arg-type]
    metadata = {item.kind: item for item in service.indicator_metadata()}
    assert {"SMA", "EMA", "WMA", "BB", "MACD", "RSI", "ATR"} <= metadata.keys()
    assert {"ICHIMOKU", "PSAR", "ADX", "STOCHASTIC", "OBV", "DONCHIAN"} <= metadata.keys()
    response = service.compute_indicators(
        IndicatorComputeRequest(
            ticker="SBER",
            timeframe=Timeframe.D1,
            from_ts=rows[20].ts,
            indicators=[
                IndicatorSpec(kind="WMA", params={"period": 20}),
                IndicatorSpec(kind="ADX", params={"period": 14}),
                IndicatorSpec(kind="DONCHIAN", params={"period": 20}),
            ],
        )
    )
    assert not response.data_issues
    assert all(len(item.points) == len(rows) - 20 for item in response.series)
    assert all(item.points[0].ts == rows[20].ts for item in response.series)


def test_candle_csv_has_bom_alignment_and_formula_sanitization() -> None:
    rows = _candles(5, ticker="=EVIL")
    app = FastAPI()
    app.include_router(create_market_router(object(), _Store(rows)))
    response = TestClient(app).get("/api/v1/market/%3DEVIL/candles/export.csv?timeframe=1d")
    assert response.status_code == 200
    assert response.content.startswith(b"\xef\xbb\xbf")
    text = response.content.decode("utf-8-sig")
    lines = text.splitlines()
    assert len(lines) == 6
    assert lines[1].startswith("'=EVIL;1d;")
    assert "=EVIL" not in response.headers["content-disposition"]


class _Broker:
    def __init__(self) -> None:
        self.placed: list[OrderRequest] = []

    async def place_order(self, request: OrderRequest) -> OrderResult:
        self.placed.append(request)
        return OrderResult(
            order_id=f"order-{len(self.placed)}",
            ticker=request.ticker,
            side=request.side,
            lots=request.lots,
            quantity=request.lots,
            price=request.limit_price or request.price or Decimal("100"),
            commission_rub=Decimal("1"),
            status="FILLED",
            executed_at=NOW,
        )


class _Hub:
    def __init__(self, mode: BrokerMode = BrokerMode.PAPER) -> None:
        self.active_mode = mode
        self.active_broker = _Broker()
        self._quote_cache: dict[str, Any] = {}
        self.halted = False

    def is_trading_halted(self) -> bool:
        return self.halted

    async def get_portfolio(self) -> PortfolioSummary:
        return PortfolioSummary(
            broker_mode=self.active_mode,
            account_id="test",
            account_name="Test",
            cash_rub=Decimal("1000000"),
            positions_value_rub=Decimal("0"),
            total_equity_rub=Decimal("1000000"),
            daily_pnl_rub=Decimal("0"),
            daily_pnl_pct=Decimal("0"),
            unrealized_pnl_rub=Decimal("0"),
            positions=[],
            updated_at=NOW,
        )


class _Orders:
    @staticmethod
    def get_risk_settings() -> RiskLimits:
        return RiskLimits()


class _TightOrders:
    @staticmethod
    def get_risk_settings() -> RiskLimits:
        return RiskLimits(max_position_weight_pct=Decimal("15"))


@pytest.mark.asyncio
async def test_transaction_pocket_aggregates_same_ticker_exposure(tmp_path: Path) -> None:
    hub = _Hub()
    service = TransactionPocketService(_factory(tmp_path), hub, _TightOrders())
    for _ in range(2):
        service.create_item(
            PocketItemInput(
                ticker="SBER",
                side=OrderSide.BUY,
                lots=Decimal("100"),
                price=Decimal("100"),
            )
        )
    report = await service.validate(now_utc=NOW)
    assert report.aggregate_risk_codes == ["AGGREGATE_POSITION_WEIGHT_EXCEEDED"]
    assert all(item.verdict == "BLOCK" for item in report.items)
    assert all("AGGREGATE_POSITION_WEIGHT_EXCEEDED" in item.risk_codes for item in report.items)


@pytest.mark.asyncio
async def test_transaction_pocket_execute_replay_and_per_item_kill_switch(tmp_path: Path) -> None:
    hub = _Hub()
    service = TransactionPocketService(_factory(tmp_path), hub, _Orders())
    service.create_item(
        PocketItemInput(ticker="SBER", side=OrderSide.BUY, lots=Decimal("1"), price=Decimal("100"))
    )
    service.create_item(
        PocketItemInput(ticker="GAZP", side=OrderSide.BUY, lots=Decimal("1"), price=Decimal("100"))
    )
    original_place = hub.active_broker.place_order

    async def place_then_halt(request: OrderRequest) -> OrderResult:
        result = await original_place(request)
        hub.halted = True
        return result

    hub.active_broker.place_order = place_then_halt  # type: ignore[method-assign]
    body = PocketExecuteRequest(confirm=True, idempotency_key="pocket-key")
    first = await service.execute(body, now_utc=NOW)
    assert len(first["submitted"]) == 1
    assert first["skipped_blocked"][0]["risk_codes"] == ["KILL_SWITCH"]
    replay = await service.execute(body, now_utc=NOW)
    assert replay["submitted"] == first["submitted"]
    assert replay["replayed"] is True


@pytest.mark.asyncio
async def test_cross_ticker_stop_triggers_target_and_guards_live_readonly(tmp_path: Path) -> None:
    from types import SimpleNamespace

    hub = _Hub()
    hub._quote_cache["SBER"] = SimpleNamespace(last_price=Decimal("280.00"))
    service = ConditionalOrderService(_factory(tmp_path), hub)
    draft = service.create_draft(
        ticker="SBER",
        trigger_ticker="GAZP",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.STOP_LIMIT,
        lots=1,
        trigger_price=Decimal("150"),
        execution_venue="LOCAL_TERMINAL",
    )[0]
    service.approve(draft.id)
    updated = await service.evaluate_conditional_orders("GAZP", Decimal("149"))
    assert updated[0].trigger_ticker == "GAZP"
    assert hub.active_broker.placed[0].ticker == "SBER"
    assert hub.active_broker.placed[0].price == Decimal("280.00")

    live = _Hub(BrokerMode.TINVEST_LIVE)
    live_service = ConditionalOrderService(_factory(tmp_path / "live"), live)
    with pytest.raises(ConditionalOrderBlockedError):
        live_service.create_draft(
            ticker="SBER",
            trigger_ticker="GAZP",
            side=OrderSide.SELL,
            order_type=ConditionalOrderType.STOP_LIMIT,
            lots=1,
            trigger_price=Decimal("150"),
            execution_venue="LOCAL_TERMINAL",
        )
    readonly = _Hub(BrokerMode.TINVEST_READONLY)
    readonly_service = ConditionalOrderService(_factory(tmp_path / "readonly"), readonly)
    with pytest.raises(ReadOnlyBrokerError):
        readonly_service.create_draft(
            ticker="SBER",
            trigger_ticker="GAZP",
            side=OrderSide.SELL,
            order_type=ConditionalOrderType.STOP_LIMIT,
            lots=1,
            trigger_price=Decimal("150"),
            execution_venue="LOCAL_TERMINAL",
        )
