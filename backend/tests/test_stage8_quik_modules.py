"""Offline unit and API tests for Stage 8 QUIK screener, bonds, and conditional orders."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.orm import sessionmaker

from src.api.routers.quik import create_quik_router
from src.brokers.base import OrderRequest, OrderResult, ReadOnlyBrokerError
from src.db.quik_store import init_quik_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.bonds import (
    KEY_RATE_PCT,
    calculate_bond_purchase,
    compute_approx_ytm_pct,
    compute_dirty_price_rub,
    compute_macaulay_duration_years,
    compute_spread_to_key_rate_bps,
)
from src.domain.conditional_orders import (
    ConditionalOrderStatus,
    ConditionalOrderType,
    compute_protective_limit_price,
)
from src.domain.models import (
    BrokerMode,
    Candle,
    Orderbook,
    OrderbookLevel,
    OrderSide,
    Quote,
    Timeframe,
)
from src.market_data.bonds import (
    BondsService,
    build_fallback_bonds_catalog,
    load_bonds_parquet,
    save_bonds_parquet,
)
from src.services.conditional_orders import (
    ConditionalOrderBlockedError,
    ConditionalOrderService,
)
from src.services.screener import ScreenerService


class _FakeBroker:
    def __init__(self, mode: BrokerMode = BrokerMode.PAPER) -> None:
        self._mode = mode
        self.placed: list[OrderRequest] = []
        self._seq = 0

    @property
    def mode(self) -> BrokerMode:
        return self._mode

    async def place_order(self, order: OrderRequest) -> OrderResult:
        if self._mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Read-only mode forbids order placement")
        self.placed.append(order)
        self._seq += 1
        exec_price = order.limit_price or order.price or Decimal("100.00")
        return OrderResult(
            order_id=f"fake-{self._seq}",
            ticker=order.ticker,
            side=order.side,
            lots=order.lots,
            quantity=order.lots * 10,
            price=exec_price,
            commission_rub=Decimal("1.50"),
            status="FILLED",
            executed_at=datetime.now(tz=UTC),
        )


class _FakeHub:
    def __init__(
        self,
        *,
        mode: BrokerMode = BrokerMode.PAPER,
        halted: bool = False,
        quotes: list[Quote] | None = None,
    ) -> None:
        self.broker = _FakeBroker(mode=mode)
        self.active_mode = mode
        self.halted = halted
        self._quotes = quotes or []

    @property
    def active_broker(self) -> _FakeBroker:
        return self.broker

    def is_trading_halted(self) -> bool:
        return self.halted

    async def get_tickers(self) -> list[Quote]:
        return list(self._quotes)

    async def get_orderbook(self, ticker: str, depth: int = 3) -> Orderbook:
        now = datetime.now(tz=UTC)
        price = Decimal("300.00")
        for q in self._quotes:
            if q.ticker == ticker and q.last_price:
                price = q.last_price
                break
        return Orderbook(
            ticker=ticker,
            bids=[OrderbookLevel(price=price - Decimal("0.15"), quantity=10, total_rub=price * 10)],
            asks=[OrderbookLevel(price=price + Decimal("0.15"), quantity=10, total_rub=price * 10)],
            spread_abs=Decimal("0.30"),
            spread_pct=Decimal("0.1000"),
            updated_at=now,
            source="test",
        )


class _FakeStore:
    def __init__(self, candles_by_ticker: dict[str, list[Candle]]) -> None:
        self._candles = candles_by_ticker

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 60) -> list[Candle]:
        return list(self._candles.get(ticker, []))[-limit:]


class _FakeNewsRadar:
    def __init__(self, shocks: dict[str, dict[str, Any]]) -> None:
        self._shocks = shocks

    def get_active_shock(self, ticker: str, window_minutes: int = 30) -> dict[str, Any] | None:
        return self._shocks.get(ticker.upper())


def _make_session_factory() -> sessionmaker[Any]:
    engine = create_sqlite_engine(Path(":memory:"))
    init_sqlite_db(engine)
    init_quik_db(engine)
    return make_session_factory(engine)


# ---------------------------------------------------------------------------
# Bonds domain & service tests
# ---------------------------------------------------------------------------


def test_bonds_decimal_ytm_duration_and_purchase_calc() -> None:
    # Dirty price: 84.10% of 1000 + 14.88 = 855.88
    dirty = compute_dirty_price_rub(Decimal("84.10"), Decimal("1000"), Decimal("14.88"))
    assert dirty == Decimal("855.88")
    assert isinstance(dirty, Decimal)

    # Discount bond YTM > coupon rate
    ytm_discount = compute_approx_ytm_pct(
        price_pct=Decimal("84.10"),
        face_value_rub=Decimal("1000"),
        coupon_rate_pct=Decimal("11.25"),
        years_to_maturity=Decimal("8.0"),
        accrued_interest_rub=Decimal("14.88"),
        coupon_period_days=182,
    )
    assert ytm_discount > Decimal("11.25")
    assert isinstance(ytm_discount, Decimal)

    # Premium bond YTM < coupon rate
    ytm_premium = compute_approx_ytm_pct(
        price_pct=Decimal("112.00"),
        face_value_rub=Decimal("1000"),
        coupon_rate_pct=Decimal("14.00"),
        years_to_maturity=Decimal("5.0"),
        accrued_interest_rub=Decimal("0"),
        coupon_period_days=182,
    )
    assert ytm_premium < Decimal("14.00")

    # Duration is positive and less than maturity for coupon bonds
    dur = compute_macaulay_duration_years(
        price_pct=Decimal("84.10"),
        face_value_rub=Decimal("1000"),
        coupon_value_rub=Decimal("56.10"),
        coupon_period_days=182,
        ytm_pct=ytm_discount,
        years_to_maturity=Decimal("8.0"),
        accrued_interest_rub=Decimal("14.88"),
    )
    assert Decimal("0") < dur < Decimal("8.0")

    # Spread to key rate (14.00%) in integer bps
    assert Decimal("14.00") == KEY_RATE_PCT
    assert compute_spread_to_key_rate_bps(Decimal("16.25")) == 225
    assert compute_spread_to_key_rate_bps(Decimal("13.50")) == -50

    # Purchase calc with exact Decimal math
    catalog = build_fallback_bonds_catalog(datetime(2026, 6, 1, tzinfo=UTC))
    bond = catalog[0].model_copy(
        update={
            "price_pct": Decimal("90.00"),
            "face_value_rub": Decimal("1000.00"),
            "accrued_interest_rub": Decimal("20.00"),
            "dirty_price_rub": Decimal("920.00"),
            "coupon_value_rub": Decimal("50.00"),
            "coupon_period_days": 182,
            "coupon_rate_pct": Decimal("10.00"),
        }
    )
    calc = calculate_bond_purchase(bond, lots=5, commission_pct=Decimal("0.05"))
    assert calc.clean_cost_rub == Decimal("4500.00")
    assert calc.accrued_interest_total_rub == Decimal("100.00")
    assert calc.commission_rub == Decimal("2.30")  # (4500 + 100) * 0.0005
    assert calc.total_debit_rub == Decimal("4602.30")
    assert calc.annual_coupon_rub > Decimal("500.00")
    assert calc.tax_13_rub == (calc.annual_coupon_rub * Decimal("0.13")).quantize(Decimal("0.01"))
    assert calc.net_annual_coupon_rub == calc.annual_coupon_rub - calc.tax_13_rub
    assert calc.current_yield_pct > Decimal("11.00")


def test_bonds_parquet_roundtrip_and_filtering(tmp_path: Path) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    catalog = build_fallback_bonds_catalog(now)
    assert len(catalog) == 25

    parquet_path = tmp_path / "bonds_snapshot.parquet"
    save_bonds_parquet(catalog, parquet_path)
    loaded = load_bonds_parquet(parquet_path)
    assert len(loaded) == len(catalog)
    for orig, restored in zip(catalog, loaded, strict=True):
        assert restored.secid == orig.secid
        assert restored.price_pct == orig.price_pct
        assert restored.ytm_pct == orig.ytm_pct
        assert restored.accrued_interest_rub == orig.accrued_interest_rub
        assert restored.dirty_price_rub == orig.dirty_price_rub
        assert restored.duration_years == orig.duration_years
        assert isinstance(restored.ytm_pct, Decimal)

    svc = BondsService(market_dir=tmp_path)
    ofz_only = svc.list_bonds(bond_type="OFZ", sort_by="ytm_pct", sort_dir="desc")
    assert ofz_only and all(b.bond_type == "OFZ" for b in ofz_only)
    assert ofz_only == sorted(ofz_only, key=lambda b: b.ytm_pct, reverse=True)

    high_ytm = svc.list_bonds(min_ytm=Decimal("18.00"))
    assert high_ytm and all(b.ytm_pct >= Decimal("18.00") for b in high_ytm)

    short_mat = svc.list_bonds(max_years=Decimal("3.0"))
    assert short_mat and all(b.years_to_maturity <= Decimal("3.0") for b in short_mat)

    found = svc.list_bonds(search="26238")
    assert [b.secid for b in found] == ["SU26238RMFS4"]


async def test_bonds_refresh_http_fallback_on_connect_error_and_offline(tmp_path: Path) -> None:
    calls: list[str] = []
    mat = (date.today() + timedelta(days=730)).isoformat()
    nxt = (date.today() + timedelta(days=90)).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.scheme == "https":
            raise httpx.ConnectError("TLS refused in test", request=request)
        if "/boards/TQOB/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "securities": {
                        "columns": [
                            "SECID",
                            "ISIN",
                            "SHORTNAME",
                            "SECNAME",
                            "FACEVALUE",
                            "PREVPRICE",
                            "ACCRUEDINT",
                            "COUPONVALUE",
                            "COUPONPERCENT",
                            "COUPONPERIOD",
                            "NEXTCOUPON",
                            "MATDATE",
                            "YIELDATPREVWAPRICE",
                        ],
                        "data": [
                            [
                                "SU26244RMFS2",
                                "RU000A1074G2",
                                "ОФЗ 26244",
                                "ОФЗ 26244 (mock)",
                                1000,
                                88.5,
                                12.34,
                                56.10,
                                11.25,
                                182,
                                nxt,
                                mat,
                                16.45,
                            ]
                        ],
                    },
                    "marketdata": {
                        "columns": ["SECID", "LAST", "VALTODAY", "YIELD", "DURATION"],
                        "data": [["SU26244RMFS2", 88.75, 500000000, 16.40, 620]],
                    },
                },
            )
        return httpx.Response(200, json={"securities": {"columns": [], "data": []}})

    svc = BondsService(
        market_dir=tmp_path,
        moex_base_url="https://iss.moex.com/iss",
        transport=httpx.MockTransport(handler),
    )
    refreshed = await svc.refresh_bonds()
    assert any(u.startswith("https://") for u in calls)
    assert any(u.startswith("http://") for u in calls)
    assert len(refreshed) == 1
    assert refreshed[0].secid == "SU26244RMFS2"
    assert refreshed[0].ytm_pct == Decimal("16.40")
    assert svc.cache_path.exists()

    # Completely offline falls back to 25-bond catalog without raising.
    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    offline_svc = BondsService(
        market_dir=tmp_path / "offline",
        transport=httpx.MockTransport(fail_handler),
    )
    fallback = await offline_svc.refresh_bonds()
    assert len(fallback) == 25


# ---------------------------------------------------------------------------
# Screener tests
# ---------------------------------------------------------------------------


async def test_screener_sorting_presets_plugins_and_bonds_toggle(tmp_path: Path) -> None:
    now = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    quotes = [
        Quote(
            ticker="SBER",
            name="Сбербанк",
            sector="Финансы",
            lot_size=10,
            last_price=Decimal("300.00"),
            prev_close=Decimal("295.00"),
            change_abs=Decimal("5.00"),
            change_pct=Decimal("1.69"),
            volume=Decimal("1000"),
            updated_at=now,
            asset_class="stock",
            board="TQBR",
        ),
        Quote(
            ticker="IMOEXF",
            name="Индекс МосБиржи (вечн.)",
            sector="Фьючерсы FORTS",
            lot_size=1,
            last_price=Decimal("2800.00"),
            prev_close=Decimal("2790.00"),
            change_abs=Decimal("10.00"),
            change_pct=Decimal("0.36"),
            volume=Decimal("500"),
            updated_at=now,
            asset_class="futures",
            board="RFUD",
        ),
        Quote(
            ticker="IMOEX",
            name="Индекс МосБиржи",
            sector="Индекс",
            lot_size=1,
            last_price=Decimal("2800.00"),
            prev_close=Decimal("2800.00"),
            change_abs=Decimal("0.00"),
            change_pct=Decimal("0.00"),
            volume=Decimal("0"),
            updated_at=now,
            asset_class="index",
            board="SNDX",
            is_index=True,
        ),
    ]
    sber_candles = [
        Candle(
            ticker="SBER",
            timeframe=Timeframe.M5,
            ts=now - timedelta(minutes=5 * (10 - i)),
            open=Decimal("295"),
            high=Decimal("301"),
            low=Decimal("294"),
            close=Decimal("298"),
            volume=Decimal("100") if i < 9 else Decimal("250"),
        )
        for i in range(10)
    ]
    hub = _FakeHub(quotes=quotes)
    store = _FakeStore({"SBER": sber_candles})
    bonds = BondsService(market_dir=tmp_path)
    news = _FakeNewsRadar({"SBER": {"id": "n1", "title": "Дивиденды", "impact_score": 85}})

    def badges_provider(tickers: list[str]) -> dict[str, dict[str, Any]]:
        return {t: {"smart_tape": {"label": "BUY", "score": 78}} for t in tickers if t == "SBER"}

    screener = ScreenerService(
        hub,
        market_store=store,
        bonds_service=bonds,
        news_radar=news,
        plugin_badges_provider=badges_provider,
        is_module_enabled=lambda mid: mid == "bonds_yield",
    )

    all_rows = await screener.get_screener(sort_by="turnover_rub", sort_dir="desc")
    assert all(r.ticker != "IMOEX" for r in all_rows)  # index excluded
    assert any(r.asset_class == "stock" for r in all_rows)
    assert any(r.asset_class == "futures" for r in all_rows)
    assert any(r.asset_class == "bond" for r in all_rows)

    rvol_rows = await screener.get_screener(preset="rvol_high")
    assert [r.ticker for r in rvol_rows] == ["SBER"]
    assert rvol_rows[0].rvol == Decimal("2.50")
    assert rvol_rows[0].plugin_signals["smart_tape"]["label"] == "BUY"

    shock_rows = await screener.get_screener(preset="news_shock")
    assert [r.ticker for r in shock_rows] == ["SBER"]

    fut_rows = await screener.get_screener(preset="futures")
    assert [r.ticker for r in fut_rows] == ["IMOEXF"]

    bond_rows = await screener.get_screener(preset="bonds", sort_by="ytm_pct", sort_dir="desc")
    assert len(bond_rows) == 25
    assert bond_rows[0].ytm_pct is not None and bond_rows[-1].ytm_pct is not None
    assert bond_rows[0].ytm_pct >= bond_rows[-1].ytm_pct

    # Module disabled hides bonds gracefully
    no_bonds_screener = ScreenerService(
        hub,
        is_module_enabled=lambda _mid: False,
    )
    rows_no_bonds = await no_bonds_screener.get_screener()
    assert all(r.asset_class != "bond" for r in rows_no_bonds)


# ---------------------------------------------------------------------------
# Conditional orders tests
# ---------------------------------------------------------------------------


def test_protective_limit_price_buy_and_sell() -> None:
    buy_lim = compute_protective_limit_price(Decimal("300.00"), OrderSide.BUY, Decimal("0.50"))
    sell_lim = compute_protective_limit_price(Decimal("300.00"), OrderSide.SELL, Decimal("0.50"))
    assert buy_lim == Decimal("301.50")
    assert sell_lim == Decimal("298.50")


async def test_stop_limit_lifecycle_and_execution() -> None:
    sf = _make_session_factory()
    hub = _FakeHub(mode=BrokerMode.PAPER)
    svc = ConditionalOrderService(sf, hub)

    drafts = svc.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.STOP_LIMIT,
        lots=2,
        trigger_price=Decimal("290.00"),
        protective_spread_pct=Decimal("0.50"),
    )
    assert len(drafts) == 1
    order = drafts[0]
    assert order.status == ConditionalOrderStatus.DRAFT
    assert order.limit_price == Decimal("288.55")
    assert order.quantity == 20
    assert order.max_slippage_rub == Decimal("29.00")

    activated = svc.approve(order.id)
    assert activated[0].status == ConditionalOrderStatus.ACTIVE

    # Price above trigger does not fire
    res_no_hit = await svc.evaluate_conditional_orders("SBER", Decimal("295.00"))
    assert res_no_hit[0].status == ConditionalOrderStatus.ACTIVE
    assert len(hub.broker.placed) == 0

    # Price crosses below trigger -> triggers and fills via broker
    res_hit = await svc.evaluate_conditional_orders("SBER", Decimal("289.50"))
    assert res_hit[0].status == ConditionalOrderStatus.FILLED
    assert res_hit[0].executed_order_id == "fake-1"
    assert len(hub.broker.placed) == 1
    assert hub.broker.placed[0].limit_price == Decimal("288.55")


async def test_oco_mutual_cancellation_on_trigger_and_cancel() -> None:
    sf = _make_session_factory()
    hub = _FakeHub(mode=BrokerMode.PAPER)
    svc = ConditionalOrderService(sf, hub)

    pair = svc.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.OCO,
        lots=1,
        take_profit_price=Decimal("320.00"),
        stop_loss_price=Decimal("280.00"),
        protective_spread_pct=Decimal("0.20"),
    )
    assert len(pair) == 2
    tp, sl = pair
    assert tp.oco_group_id is not None
    assert tp.oco_group_id == sl.oco_group_id
    assert tp.linked_order_id == sl.id
    assert sl.linked_order_id == tp.id

    # Approving one leg activates both
    activated = svc.approve(tp.id)
    assert len(activated) == 2
    assert all(o.status == ConditionalOrderStatus.ACTIVE for o in activated)

    # Price hits take profit -> SL leg becomes CANCELLED_BY_OCO
    updated = await svc.evaluate_conditional_orders("SBER", Decimal("321.00"))
    by_id = {o.id: o for o in updated}
    assert by_id[tp.id].status == ConditionalOrderStatus.FILLED
    assert by_id[sl.id].status == ConditionalOrderStatus.CANCELLED_BY_OCO
    assert len(hub.broker.placed) == 1

    # Second OCO pair: cancelling one leg marks sibling CANCELLED_BY_OCO
    pair2 = svc.create_draft(
        ticker="LKOH",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.OCO,
        lots=1,
        take_profit_price=Decimal("7500.00"),
        stop_loss_price=Decimal("6800.00"),
    )
    svc.approve(pair2[0].id)
    cancelled = svc.cancel(pair2[1].id)
    by_id2 = {o.id: o for o in cancelled}
    assert by_id2[pair2[1].id].status == ConditionalOrderStatus.CANCELLED
    assert by_id2[pair2[0].id].status == ConditionalOrderStatus.CANCELLED_BY_OCO


async def test_trailing_stop_ratchet_and_trigger() -> None:
    sf = _make_session_factory()
    hub = _FakeHub(mode=BrokerMode.PAPER)
    svc = ConditionalOrderService(sf, hub)

    # SELL trailing stop starting at 100.00 with 2% trail -> trigger 98.00
    created = svc.create_draft(
        ticker="SBER",
        side=OrderSide.SELL,
        order_type=ConditionalOrderType.TRAILING_STOP,
        lots=1,
        reference_price=Decimal("100.00"),
        trail_offset_pct=Decimal("2.00"),
        protective_spread_pct=Decimal("0.50"),
    )
    order = created[0]
    assert order.peak_price == Decimal("100.00")
    assert order.trigger_price == Decimal("98.00")
    svc.approve(order.id)

    # Price rises to 110 -> peak & trigger ratchet UP to 110.00 / 107.80
    u1 = await svc.evaluate_conditional_orders("SBER", Decimal("110.00"))
    assert u1[0].peak_price == Decimal("110.00")
    assert u1[0].trigger_price == Decimal("107.80")
    assert u1[0].status == ConditionalOrderStatus.ACTIVE

    # Price drops slightly to 108.50 -> peak & trigger MUST NOT loosen!
    u2 = await svc.evaluate_conditional_orders("SBER", Decimal("108.50"))
    assert u2[0].peak_price == Decimal("110.00")
    assert u2[0].trigger_price == Decimal("107.80")
    assert u2[0].status == ConditionalOrderStatus.ACTIVE

    # Price crosses below 107.80 -> triggers and fills
    u3 = await svc.evaluate_conditional_orders("SBER", Decimal("107.50"))
    assert u3[0].status == ConditionalOrderStatus.FILLED
    assert len(hub.broker.placed) == 1


async def test_conditional_orders_readonly_and_kill_switch_guards() -> None:
    sf = _make_session_factory()
    hub = _FakeHub(mode=BrokerMode.TINVEST_READONLY)
    svc = ConditionalOrderService(sf, hub)

    draft = svc.create_draft(
        ticker="SBER",
        side=OrderSide.BUY,
        order_type=ConditionalOrderType.STOP_LIMIT,
        lots=1,
        trigger_price=Decimal("300.00"),
    )[0]
    assert draft.reason is not None and "Read-Only" in draft.reason
    with pytest.raises(ConditionalOrderBlockedError):
        svc.approve(draft.id)

    # Switch to paper, activate, then engage kill switch before trigger
    hub.active_mode = BrokerMode.PAPER
    hub.broker = _FakeBroker(mode=BrokerMode.PAPER)
    svc.approve(draft.id)
    hub.halted = True

    with pytest.raises(ConditionalOrderBlockedError):
        d2 = svc.create_draft(
            ticker="GAZP",
            side=OrderSide.BUY,
            order_type=ConditionalOrderType.STOP_LIMIT,
            lots=1,
            trigger_price=Decimal("150.00"),
        )[0]
        svc.approve(d2.id)

    res = await svc.evaluate_conditional_orders("SBER", Decimal("305.00"))
    assert res[0].status == ConditionalOrderStatus.REJECTED
    assert len(hub.broker.placed) == 0

    assert svc.cancel_all() == 1


# ---------------------------------------------------------------------------
# FastAPI router tests
# ---------------------------------------------------------------------------


async def test_quik_router_endpoints_end_to_end(tmp_path: Path) -> None:
    sf = _make_session_factory()
    now = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    hub = _FakeHub(
        quotes=[
            Quote(
                ticker="SBER",
                name="Сбербанк",
                sector="Финансы",
                lot_size=10,
                last_price=Decimal("300.00"),
                prev_close=Decimal("299.00"),
                change_abs=Decimal("1.00"),
                change_pct=Decimal("0.33"),
                volume=Decimal("1000"),
                updated_at=now,
                asset_class="stock",
                board="TQBR",
            )
        ]
    )
    bonds = BondsService(market_dir=tmp_path)
    screener = ScreenerService(hub, bonds_service=bonds)
    cond = ConditionalOrderService(sf, hub)

    app = FastAPI()
    app.include_router(create_quik_router(screener, bonds, cond))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        r_scr = await client.get("/api/v1/quik/screener", params={"asset_class": "stock"})
        assert r_scr.status_code == 200
        assert r_scr.json()["count"] == 1
        assert r_scr.json()["rows"][0]["ticker"] == "SBER"

        r_bonds = await client.get("/api/v1/bonds", params={"bond_type": "OFZ"})
        assert r_bonds.status_code == 200
        assert r_bonds.json()["count"] > 0
        secid = r_bonds.json()["bonds"][0]["secid"]

        r_calc = await client.post(
            "/api/v1/bonds/calculate",
            json={"secid": secid, "lots": 3, "commission_pct": "0.05"},
        )
        assert r_calc.status_code == 200
        assert r_calc.json()["lots"] == 3
        assert isinstance(r_calc.json()["total_debit_rub"], str)

        r_missing = await client.post(
            "/api/v1/bonds/calculate",
            json={"secid": "NO_SUCH_BOND", "lots": 1},
        )
        assert r_missing.status_code == 404

        r_draft = await client.post(
            "/api/v1/orders/conditional/draft",
            json={
                "ticker": "SBER",
                "side": "sell",
                "order_type": "STOP_LIMIT",
                "lots": 2,
                "trigger_price": "295.00",
                "protective_spread_pct": "0.20",
            },
        )
        assert r_draft.status_code == 200
        order_id = r_draft.json()["order"]["id"]
        assert r_draft.json()["order"]["status"] == "DRAFT"

        r_app = await client.post(f"/api/v1/orders/conditional/{order_id}/approve")
        assert r_app.status_code == 200
        assert r_app.json()["order"]["status"] == "ACTIVE"

        r_list = await client.get("/api/v1/orders/conditional", params={"status": "ACTIVE"})
        assert r_list.status_code == 200
        assert r_list.json()["count"] == 1

        r_cancel = await client.post(f"/api/v1/orders/conditional/{order_id}/cancel")
        assert r_cancel.status_code == 200
        assert r_cancel.json()["order"]["status"] == "CANCELLED"

        r_all = await client.post("/api/v1/orders/conditional/cancel-all")
        assert r_all.status_code == 200
        assert r_all.json()["cancelled_count"] == 0
