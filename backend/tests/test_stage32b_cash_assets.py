from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.brokers.base import OrderRequest
from src.brokers.paper import PaperBrokerAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.bonds import calculate_bond_purchase
from src.domain.instruments import get_instrument_spec
from src.domain.models import OrderSide, compute_commission, q2
from src.market_data.bonds import BondsService


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ticker", "board", "price"),
    [
        ("SU26238RMFS4", "TQOB", "90.125"),
        ("RU000A107D58", "TQCB", "96.801"),
        ("SBER", "TQBR", "285.41"),
        ("LQDT", "TQTF", "2.1683"),
    ],
)
async def test_paper_market_round_trip(tmp_path: Path, ticker: str, board: str, price: str) -> None:
    engine = create_sqlite_engine(tmp_path / "cash.db")
    init_sqlite_db(engine)
    paper = PaperBrokerAdapter(make_session_factory(engine), seed_starter_positions=False)
    catalog = BondsService(tmp_path)
    paper.set_bond_lookup(catalog.get_bond)
    spec = get_instrument_spec(ticker)
    assert spec.board == board
    before = await paper.get_portfolio()
    rate = before.commission_rate_pct
    lots = 3
    qty = lots * spec.lot_size
    for side in (OrderSide.BUY, OrderSide.SELL):
        ref = Decimal(price) + (spec.price_step if side == OrderSide.SELL else Decimal(0))
        if spec.is_bond:
            bond = catalog.get_bond(ticker)
            assert bond is not None and bond.accrued_interest_rub > 0
            calc = calculate_bond_purchase(bond.model_copy(update={"price_pct": ref}), qty, rate)
            fee = calc.commission_rub
            gross = calc.total_debit_rub - fee
        else:
            gross = q2(ref * qty)
            fee = compute_commission(gross, rate)
        fill = await paper.place_order(
            OrderRequest(ticker=ticker, side=side, lots=lots, order_type="MARKET", price=ref)
        )
        after = await paper.get_portfolio()
        assert fill.status == "FILLED"
        assert fill.price == ref
        assert fill.commission_rub == fee
        if side == OrderSide.BUY:
            assert before.cash_rub - after.cash_rub == gross + fee
            assert [(p.ticker, p.quantity) for p in after.positions] == [(ticker, qty)]
        else:
            assert after.cash_rub - before.cash_rub == gross - fee
            assert not after.positions
        before = after
    assert not await paper.get_active_orders()
    engine.dispose()


def test_offline_paper_exposes_etf(tmp_path: Path) -> None:
    app = create_app(
        Settings(data_dir=tmp_path, default_broker_mode="paper", session_token=""),
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    # Exercise the HTTP routes without starting unrelated background collectors.
    client = TestClient(app)
    quotes = client.get("/api/v1/market/tickers")
    assert quotes.status_code == 200
    etf = next(row for row in quotes.json() if row["ticker"] == "LQDT")
    assert (etf["board"], etf["lot_size"], etf["last_price"]) == ("TQTF", 1, "2.1683")
    spec = client.get("/api/v1/market/LQDT/exchange-spec")
    assert spec.status_code == 200
    assert spec.json()["board"] == "TQTF"
    assert spec.json()["price_step"] == "0.0001"
