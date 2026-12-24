"""Stage 21B-1 execution sizing, TIF, and bond price-from-YTM contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.brokers.base import BrokerError, OrderRequest, ReadOnlyBrokerError
from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.bonds import compute_approx_ytm_pct
from src.domain.models import BrokerMode, OrderSide


def _paper(tmp_path: Path, *, cash: str = "10000") -> PaperBrokerAdapter:
    engine = create_sqlite_engine(tmp_path / "paper.db")
    init_sqlite_db(engine)
    return PaperBrokerAdapter(
        make_session_factory(engine),
        initial_cash_rub=Decimal(cash),
        seed_starter_positions=False,
    )


@pytest.mark.asyncio
async def test_paper_get_max_lots_exact_zero_and_cash_floor(tmp_path: Path) -> None:
    paper = _paper(tmp_path, cash="10000")
    result = await paper.get_max_lots("SBER", Decimal("100"))
    assert result.data_status == "ok"
    assert result.max_buy_lots == 9  # 10 lots would exceed cash once commission is included.
    assert result.max_sell_lots == 0
    payload = result.model_dump(mode="json")
    assert payload["max_sell_lots"] == 0
    assert payload["dlong"] is None


@pytest.mark.asyncio
async def test_tinvest_get_max_lots_and_unavailable_fallback() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = __import__("json").loads(request.content.decode())
        calls.append((request.url.path, payload))
        if request.url.path.endswith("GetMaxLots"):
            return httpx.Response(
                200,
                json={
                    "buyLimits": {"quantity": "0"},
                    "sellLimits": {"quantity": "3"},
                    "buyMarginLimits": {"quantity": "5"},
                    "sellMarginLimits": {"quantity": "7"},
                },
            )
        if request.url.path.endswith("GetRiskRates"):
            return httpx.Response(
                200,
                json={
                    "dlong": {"units": "0", "nano": 250000000},
                    "dshort": {"units": "0", "nano": 300000000},
                },
            )
        return httpx.Response(500, json={"message": "unexpected"})

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="test-token",
        account_id="acc-1",
        transport=httpx.MockTransport(handler),
    )
    adapter._instrument_cache["SBER"] = ("uid-sber", 10)
    result = await adapter.get_max_lots("SBER", Decimal("300"))
    assert result.max_buy_lots == 0
    assert result.max_sell_lots == 3
    assert result.dlong == Decimal("0.25")
    assert result.dshort == Decimal("0.3")
    assert result.data_status == "ok"
    assert any(path.endswith("GetMaxLots") for path, _ in calls)

    async def failed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "down"})

    unavailable = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="test-token",
        account_id="acc-1",
        transport=httpx.MockTransport(failed),
    )
    unavailable._instrument_cache["SBER"] = ("uid-sber", 10)
    fallback = await unavailable.get_max_lots("SBER", None)
    assert fallback.data_status == "unavailable"
    assert fallback.max_buy_lots is None


@pytest.mark.asyncio
async def test_paper_tif_execution_semantics(tmp_path: Path) -> None:
    paper = _paper(tmp_path, cash="100000")
    fixed_now = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
    ioc = await paper.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("90"),
            time_in_force="IOC",
        ),
        market_price_override=Decimal("100"),
        now_utc=fixed_now,
    )
    assert ioc.status == "CANCELLED"
    assert await paper.get_active_orders() == []

    fok = await paper.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("100"),
            time_in_force="FOK",
        ),
        market_price_override=Decimal("100"),
        now_utc=fixed_now,
    )
    assert fok.status == "FILLED"
    with pytest.raises(BrokerError, match="POST_ONLY"):
        await paper.place_order(
            OrderRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                lots=1,
                order_type="LIMIT",
                limit_price=Decimal("101"),
                time_in_force="POST_ONLY",
            ),
            market_price_override=Decimal("100"),
            now_utc=fixed_now,
        )


@pytest.mark.asyncio
async def test_tinvest_tif_mapping_and_readonly_guard_before_http() -> None:
    seen: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = __import__("json").loads(request.content.decode())
        seen.append(payload)
        return httpx.Response(
            200,
            json={
                "orderId": "order-1",
                "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
                "executedOrderPrice": {"units": "100", "nano": 0},
                "executedCommission": {"units": "0", "nano": 0},
            },
        )

    adapter = TInvestAdapter(
        mode=BrokerMode.TINVEST_SANDBOX,
        token="test-token",
        account_id="acc-1",
        transport=httpx.MockTransport(handler),
    )
    adapter._instrument_cache["SBER"] = ("uid-sber", 10)
    await adapter.place_order(
        OrderRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            lots=1,
            order_type="LIMIT",
            limit_price=Decimal("100"),
            reference_price=Decimal("100"),
            time_in_force="IOC",
        )
    )
    assert seen[-1]["timeInForce"] == "TIME_IN_FORCE_FILL_AND_KILL"

    network_calls = 0

    async def forbidden(_request: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        return httpx.Response(500)

    readonly = TInvestAdapter(
        mode=BrokerMode.TINVEST_READONLY,
        token="test-token",
        account_id="acc-1",
        transport=httpx.MockTransport(forbidden),
    )
    with pytest.raises(ReadOnlyBrokerError):
        await readonly.place_order(
            OrderRequest(ticker="SBER", side=OrderSide.BUY, lots=1, price=Decimal("100"))
        )
    assert network_calls == 0


def test_price_from_ytm_endpoint_round_trip_and_validation(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "app.db",
        market_dir=tmp_path / "data" / "market",
        models_dir=tmp_path / "data" / "models",
        session_token="stage21b-token",
        default_broker_mode="paper",
        allow_live_trading=False,
    )
    app = create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)
    headers = {"X-Session-Token": "stage21b-token"}
    with TestClient(app) as client:
        invalid_tif = client.post(
            "/api/v1/orders/diffs",
            headers=headers,
            json={
                "ticker": "SBER",
                "side": "buy",
                "order_type": "MARKET",
                "lots": 1,
                "entry_price": "280",
                "time_in_force": "IOC",
            },
        )
        assert invalid_tif.status_code == 200
        assert invalid_tif.json()["verdict"] == "BLOCK"
        assert "UNSUPPORTED_TIF" in {item["code"] for item in invalid_tif.json()["checks"]}

        bond = client.get("/api/v1/bonds", headers=headers).json()["bonds"][0]
        target = bond["ytm_pct"]
        response = client.post(
            f"/api/v1/bonds/{bond['secid']}/price-from-ytm",
            headers=headers,
            json={"target_ytm_pct": target, "lots": 2},
        )
        assert response.status_code == 200
        body = response.json()
        for field in (
            "price_pct",
            "clean_price_rub",
            "nkd_rub",
            "dirty_price_rub",
            "total_cost_rub",
            "estimated_fee_rub",
        ):
            assert isinstance(body[field], str)
        round_trip = compute_approx_ytm_pct(
            Decimal(body["price_pct"]),
            Decimal(bond["face_value_rub"]),
            Decimal(bond["coupon_rate_pct"]),
            Decimal(bond["years_to_maturity"]),
            accrued_interest_rub=Decimal(bond["accrued_interest_rub"]),
            coupon_period_days=int(bond["coupon_period_days"]),
            coupon_value_rub=Decimal(bond["coupon_value_rub"]),
        )
        assert abs(round_trip - Decimal(target)) <= Decimal("0.01")

        invalid = client.post(
            "/api/v1/bonds/SBER/price-from-ytm",
            headers=headers,
            json={"target_ytm_pct": "15", "lots": 1},
        )
        assert invalid.status_code == 422
        float_ytm = client.post(
            f"/api/v1/bonds/{bond['secid']}/price-from-ytm",
            headers=headers,
            json={"target_ytm_pct": 15.0, "lots": 1},
        )
        assert float_ytm.status_code == 422
