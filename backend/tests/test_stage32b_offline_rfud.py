from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.market_data.moex import MoexIssClient


def test_offline_rfud_quotes_and_specs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def reject_live(*_args: object, **_kwargs: object) -> None:
        pytest.fail("offline RFUD quotes attempted a live fetch")

    monkeypatch.setattr(MoexIssClient, "fetch_live_quotes", reject_live)
    app = create_app(
        Settings(data_dir=tmp_path, default_broker_mode="paper"), allow_live_moex=False
    )
    with TestClient(app) as client:
        quotes = {row["ticker"]: row for row in client.get("/api/v1/market/tickers").json()}
        for ticker, price, go in [("CNYRUBF", "13.20", "995.35"), ("CRH7", "13.275", "1260.84")]:
            quote = quotes[ticker]
            assert (quote["board"], quote["lot_size"], quote["last_price"]) == ("RFUD", 1, price)
            spec = client.get(f"/api/v1/market/{ticker}/exchange-spec").json()
            assert (spec["board"], spec["lot_size"], spec["price_step"]) == ("RFUD", 1, "0.001")
            assert (spec["step_price"], spec["initial_margin_rub"], spec["point_value"]) == (
                "1.0",
                go,
                "1000",
            )
