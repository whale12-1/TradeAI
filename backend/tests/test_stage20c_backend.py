"""Stage 20C backend contracts: replace, screener sort, chart storage, and calendar."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from src.brokers.base import BrokerError, OrderRequest
from src.brokers.paper import PaperBrokerAdapter
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import OrderSide
from src.services.calendar import CalendarService
from src.services.chart import ChartAnnotationInput, ChartService
from src.services.screener import ScreenerRow, ScreenerService


def _paper(tmp_path: Path) -> PaperBrokerAdapter:
    engine = create_sqlite_engine(tmp_path / "stage20c.db")
    init_sqlite_db(engine)
    return PaperBrokerAdapter(make_session_factory(engine), market_store=None)


@pytest.mark.asyncio
async def test_paper_replace_recalculates_reserve_atomically(tmp_path: Path) -> None:
    paper = _paper(tmp_path)
    before = await paper.get_portfolio()
    placed = await paper.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("250.00"),
            client_order_id="stage20c-place",
        )
    )
    active_before = (await paper.get_active_orders())[0]
    cash_after_place = (await paper.get_portfolio()).cash_rub

    replaced = await paper.replace_order(
        placed.order_id,
        new_price=Decimal("251.00"),
        new_quantity=20,
        idempotency_key="stage20c-replace",
    )
    assert replaced is not None
    assert replaced.previous_order_id == placed.order_id
    assert replaced.order.quantity == 20
    assert replaced.order.lots == 2
    assert replaced.order.limit_price == Decimal("251.00")
    assert replaced.order.reserved_cash_rub > active_before.reserved_cash_rub
    cash_after_replace = (await paper.get_portfolio()).cash_rub
    assert cash_after_replace == cash_after_place - (
        replaced.order.reserved_cash_rub - active_before.reserved_cash_rub
    )

    with pytest.raises(BrokerError):
        await paper.replace_order(
            placed.order_id,
            new_price=Decimal("999999.00"),
            new_quantity=20,
            idempotency_key="stage20c-reject",
        )
    unchanged = (await paper.get_active_orders())[0]
    assert unchanged.limit_price == Decimal("251.00")
    assert unchanged.quantity == 20
    assert (await paper.get_portfolio()).cash_rub == cash_after_replace
    assert before.cash_rub > cash_after_replace


@pytest.mark.asyncio
async def test_screener_open_interest_sort_keeps_nulls_last() -> None:
    rows = [
        ScreenerRow(ticker="A", name="A", asset_class="futures", board="RFUD", open_interest=None),
        ScreenerRow(ticker="B", name="B", asset_class="futures", board="RFUD", open_interest=10),
        ScreenerRow(ticker="C", name="C", asset_class="futures", board="RFUD", open_interest=20),
    ]
    service = object.__new__(ScreenerService)

    async def _build_rows() -> tuple[list[ScreenerRow], dict[str, int]]:
        return rows, {"futures": 3}

    service._build_rows = _build_rows  # type: ignore[method-assign]
    service._plugin_badges_provider = None
    asc, _, _ = await service.get_screener_page(sort_by="open_interest", sort_dir="asc")
    desc, _, _ = await service.get_screener_page(sort_by="open_interest", sort_dir="desc")
    assert [row.ticker for row in asc] == ["B", "C", "A"]
    assert [row.ticker for row in desc] == ["C", "B", "A"]


def test_chart_annotations_include_global_and_seed_is_idempotent(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "chart.db")
    init_sqlite_db(engine)
    factory = make_session_factory(engine)
    service = ChartService(factory)
    service.create_annotation(
        ChartAnnotationInput(ticker="SBER", type="horizontal_level", price=Decimal("250"))
    )
    service.create_annotation(
        ChartAnnotationInput(
            ticker="SBER", timeframe="5m", type="horizontal_level", price=Decimal("251")
        )
    )
    service.create_annotation(
        ChartAnnotationInput(
            ticker="SBER", timeframe="1h", type="horizontal_level", price=Decimal("252")
        )
    )
    assert [item.price for item in service.list_annotations("SBER", "5m")] == [
        Decimal("250"),
        Decimal("251"),
    ]
    assert len(service.list_presets()) == 3
    assert len(ChartService(factory).list_presets()) == 3


@pytest.mark.asyncio
async def test_calendar_is_deterministic_and_marks_portfolio(tmp_path: Path) -> None:
    paper = _paper(tmp_path)
    fixed = datetime(2026, 12, 23, 12, tzinfo=UTC)

    class _Bonds:
        def get_bond(self, _ticker: str) -> None:
            return None

    class _Wide:
        def list_instruments(self, _asset_class: str) -> list[object]:
            return []

    class _Options:
        def get_cached_expiries(self) -> dict[str, list[date]]:
            return {"SBER": [fixed.date() + timedelta(days=5)]}

    service = CalendarService(
        portfolio_provider=paper.get_portfolio,
        bonds_service=_Bonds(),
        wide_feed=_Wide(),
        options_service=_Options(),
        moex_base_url="https://iss.moex.com/iss",
        now_utc=lambda: fixed,
        allow_live_fetch=False,
    )
    try:
        response = await service.get_events(
            days_ahead=30,
            scope="portfolio",
            event_types={"OPTIONS_EXPIRY"},
        )
    finally:
        await service.close()
    assert response.events[0].ticker == "SBER"
    assert response.events[0].title == "Экспирация опционов"
    assert response.events[0].in_portfolio is True
    assert response.events[0].amount_per_unit_rub is None
