"""Stage 20B MOEX/FORTS enrichment and exchange-risk tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast

from src.domain.exchange_spec import build_exchange_spec
from src.domain.models import OrderSide
from src.domain.risk_engine import (
    OrderDiffEvaluation,
    OrderDiffSideSnapshot,
)
from src.market_data.moex_wide import parse_wide_rfud_payload, parse_wide_tqbr_payload
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffService
from src.services.screener import ScreenerRow


def _payload(sec: list[object], md: list[object]) -> dict[str, object]:
    return {
        "securities": {
            "columns": ["SECID", "SHORTNAME", "PREVSETTLEPRICE", "LOTSIZE"],
            "data": [sec],
        },
        "marketdata": {
            "columns": [
                "SECID",
                "LAST",
                "VALTODAY",
                "OPENPOSITION",
                "OICHANGE",
                "HIGHLIMIT",
                "LOWLIMIT",
                "TRADINGSTATUS",
            ],
            "data": [md],
        },
    }


def test_rfud_parser_and_screener_expose_nullable_exchange_fields() -> None:
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    item = parse_wide_rfud_payload(
        _payload(
            ["IMOEXF", "IMOEX perp", "3000", 1],
            ["IMOEXF", "3010", "100000", 12000, -250, "3500", "2500", "D"],
        ),
        now_utc=now,
    )[0]
    assert item.price_limit_up == Decimal("3500.00")
    assert item.price_limit_down == Decimal("2500.00")
    assert item.open_interest_delta == -250
    assert item.is_discrete_auction is True

    row = ScreenerRow(
        ticker=item.ticker,
        name=item.name,
        asset_class="futures",
        board=item.board,
        open_interest=item.open_interest,
        open_interest_delta=item.open_interest_delta,
        price_limit_up=item.price_limit_up,
        price_limit_down=item.price_limit_down,
        trading_status=item.trading_status,
        is_discrete_auction=item.is_discrete_auction,
    )
    payload = row.model_dump(mode="json")
    assert payload["open_interest_delta"] == -250
    assert payload["price_limit_up"] == "3500.00"


def test_tqbr_parser_reads_price_limits_and_unknowns_stay_nullable() -> None:
    payload = {
        "securities": {
            "columns": ["SECID", "SHORTNAME", "PREVPRICE", "LOTSIZE"],
            "data": [["SBER", "Сбер", "300", 10]],
        },
        "marketdata": {
            "columns": ["SECID", "LAST", "HIGHLIMIT", "LOWLIMIT", "TRADINGSTATUS"],
            "data": [["SBER", "301", "330", "270", None]],
        },
    }
    item = parse_wide_tqbr_payload(payload)[0]
    assert item.price_limit_up == Decimal("330.00")
    assert item.trading_status is None
    assert item.is_discrete_auction is None


def test_exchange_spec_marks_old_market_state_stale() -> None:
    class OldWide:
        board = "TQBR"
        updated_at = datetime.now(tz=UTC) - timedelta(minutes=10)
        price_limit_up = Decimal("330")
        price_limit_down = Decimal("270")
        open_interest = None
        open_interest_delta = None
        trading_status = "D"
        is_discrete_auction = True

    spec = build_exchange_spec("SBER", OldWide())
    assert spec.market_data_stale is True
    assert spec.price_limit_up == Decimal("330")


def test_exchange_risk_blocks_only_fresh_confirmed_limit_breach() -> None:
    now = datetime.now(tz=UTC)
    fresh = parse_wide_tqbr_payload(
        {
            "securities": {
                "columns": ["SECID", "SHORTNAME", "PREVPRICE", "LOTSIZE"],
                "data": [["SBER", "Сбер", "300", 10]],
            },
            "marketdata": {
                "columns": ["SECID", "LAST", "HIGHLIMIT", "LOWLIMIT", "TRADINGSTATUS"],
                "data": [["SBER", "301", "330", "270", "D"]],
            },
        },
        now_utc=now,
    )[0]

    class Feed:
        item = fresh

        def get_instrument(self, ticker: str) -> object:
            return self.item

    class Hub:
        _wide_feed = Feed()

    side = OrderDiffSideSnapshot(
        cash_rub=Decimal("1000000"),
        position_lots=0,
        position_qty=0,
        position_value_rub=Decimal("0"),
        ticker_weight_pct=Decimal("0"),
        sector_weight_pct=Decimal("0"),
    )
    evaluation = OrderDiffEvaluation(
        ticker="SBER",
        ticker_name="Сбер",
        sector="Финансы",
        side=OrderSide.BUY,
        lots=1,
        quantity=10,
        lot_size=10,
        entry_price=Decimal("331"),
        notional_rub=Decimal("3310"),
        commission_rub=Decimal("1.66"),
        total_cash_impact_rub=Decimal("-3311.66"),
        before=side,
        after=side,
        verdict="OK",
    )
    service = object.__new__(OrderDiffService)
    service._hub = cast(MarketHub, Hub())
    service._price_bounds = {}
    checks, verdict, _meta = service._apply_exchange_checks(evaluation, [])
    assert verdict == "BLOCK"
    assert {item.code for item in checks} == {"PRICE_LIMIT_BREACH", "DISCRETE_AUCTION"}

    Feed.item = fresh.model_copy(update={"updated_at": now - timedelta(minutes=10)})
    checks, verdict, _meta = service._apply_exchange_checks(evaluation, [])
    assert verdict == "BLOCK"
    assert {item.code for item in checks} == {"PRICE_LIMIT_BREACH"}

    service._price_bounds.clear()
    checks, verdict, _meta = service._apply_exchange_checks(evaluation, [])
    assert verdict == "OK"
    assert checks == []
