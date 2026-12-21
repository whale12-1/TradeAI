"""Stage 19B backend tests: G-Curve, Bond Calculator, Alerts, Unified Journal, DOM Pro."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.sqlite import (
    PaperAccount,
    PaperTrade,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.alerts import AlertCreateRequest, evaluate_alert_rule
from src.domain.bonds import BondSnapshot
from src.domain.models import BrokerMode, OrderSide
from src.services.alerts import AlertService
from src.services.bonds_analytics import (
    BondsAnalyticsService,
    GCurvePoint,
    compute_g_spread_bps,
    parse_moex_zcyc_payload,
)
from src.services.journal_unified import UnifiedJournalNotePatchRequest, UnifiedJournalService


def _sample_ofz(
    secid: str = "SU26248RMFS3",
    *,
    price_pct: str = "87.55",
    ytm_pct: str = "16.20",
    duration_years: str = "6.50",
    years_to_maturity: str = "10.00",
    coupon_rate_pct: str = "12.25",
    coupon_value_rub: str = "61.08",
) -> BondSnapshot:
    today = date(2026, 12, 21)
    return BondSnapshot(
        secid=secid,
        isin="RU000A108EH4",
        name="ОФЗ 26248",
        short_name="ОФЗ 26248",
        bond_type="OFZ",
        credit_tier="AAA",
        board="TQOB",
        price_pct=Decimal(price_pct),
        face_value_rub=Decimal("1000"),
        accrued_interest_rub=Decimal("21.40"),
        dirty_price_rub=Decimal("896.90"),
        coupon_value_rub=Decimal(coupon_value_rub),
        coupon_rate_pct=Decimal(coupon_rate_pct),
        coupon_period_days=182,
        next_coupon_date=today + timedelta(days=90),
        maturity_date=today + timedelta(days=int(Decimal(years_to_maturity) * Decimal("365"))),
        years_to_maturity=Decimal(years_to_maturity),
        ytm_pct=Decimal(ytm_pct),
        duration_years=Decimal(duration_years),
        spread_to_key_rate_bps=220,
        turnover_rub=Decimal("1200000000"),
        updated_at=datetime(2026, 12, 21, 10, 0, tzinfo=UTC),
    )


def _make_test_app(tmp_path: Path) -> tuple[Any, dict[str, str]]:
    settings = Settings(
        data_dir=tmp_path / "data",
        sqlite_path=tmp_path / "data" / "app.db",
        market_dir=tmp_path / "data" / "market",
        models_dir=tmp_path / "data" / "models",
        session_token="test-token-19b",
        default_broker_mode="paper",
        allow_live_trading=False,
    )
    app = create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)
    return app, {"X-Session-Token": "test-token-19b"}


def test_gcurve_and_bond_calculator_decimal_math() -> None:
    curve = [
        GCurvePoint(tenor_years=Decimal("1.0"), ytm_pct=Decimal("14.50")),
        GCurvePoint(tenor_years=Decimal("5.0"), ytm_pct=Decimal("15.00")),
        GCurvePoint(tenor_years=Decimal("10.0"), ytm_pct=Decimal("15.50")),
    ]
    # Bond yields 16.20% at duration 5.0y where curve is 15.00% -> +120 bps positive premium
    spread = compute_g_spread_bps(Decimal("16.20"), Decimal("5.0"), curve)
    assert spread == 120

    # Parse MOEX ISS ZCYC yearyields payload
    parsed = parse_moex_zcyc_payload(
        {
            "yearyields": {
                "columns": ["period", "value"],
                "data": [[0.5, 14.2], [2.0, 14.8], [5.0, 15.1], [10.0, 15.4], [15.0, 15.6]],
            }
        }
    )
    assert len(parsed) == 9
    assert parsed[0].tenor_years == Decimal("0.5")
    assert parsed[0].ytm_pct == Decimal("14.20")

    bond = _sample_ofz()
    svc = BondsAnalyticsService(bonds_service=None, allow_live_fetch=False)
    calc_base = svc.calculate_analytics(bond, lots=10, as_of=date(2026, 12, 21))
    assert calc_base.modified_duration_years > Decimal("0")
    assert calc_base.convexity > Decimal("0")
    assert len(calc_base.rate_shocks) == 4
    assert len(calc_base.upcoming_coupons) >= 4

    shock_map = {s.shift_bps: s for s in calc_base.rate_shocks}
    # Lower rates -> positive P&L; higher rates -> negative P&L
    assert shock_map[-200].pnl_rub > Decimal("0")
    assert shock_map[200].pnl_rub < Decimal("0")

    # Lower price override strictly raises YTM
    calc_cheaper = svc.calculate_analytics(
        bond, lots=10, price_pct_override=Decimal("78.00"), as_of=date(2026, 12, 21)
    )
    assert calc_cheaper.ytm_pct > calc_base.ytm_pct
    assert calc_cheaper.total_debit_rub < calc_base.total_debit_rub


def test_bonds_gcurve_and_calculate_endpoints(tmp_path: Path) -> None:
    app, headers = _make_test_app(tmp_path)
    with TestClient(app) as client:
        r_curve = client.get("/api/v1/bonds/gcurve", headers=headers)
        assert r_curve.status_code == 200
        data = r_curve.json()
        assert len(data["points"]) >= 5
        assert "key_rate_pct" in data

        r_bonds = client.get("/api/v1/bonds", headers=headers)
        assert r_bonds.status_code == 200
        bonds = r_bonds.json()["bonds"]
        assert len(bonds) > 0
        first = bonds[0]
        assert "g_spread_bps" in first

        r_calc = client.post(
            "/api/v1/bonds/calculate",
            headers=headers,
            json={"secid": first["secid"], "lots": 5, "price_pct": "90.00"},
        )
        assert r_calc.status_code == 200
        calc = r_calc.json()
        assert calc["lots"] == 5
        assert calc["price_pct"] == "90.00"
        assert "modified_duration_years" in calc
        assert "convexity" in calc
        assert len(calc["rate_shocks"]) == 4


def test_alerts_price_change_and_iv_no_repeat_spam(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "alerts.db")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    fixed_now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    svc = AlertService(
        session_factory=sf,
        market_hub=object(),
        iv_provider=lambda sym: Decimal("42.50") if sym == "SI" else None,
        clock=lambda: fixed_now,
    )

    a_above = svc.create_alert(
        AlertCreateRequest.model_validate(
            {
                "ticker": "SBER",
                "rule_type": "PRICE_ABOVE",
                "threshold": "280.00",
                "mode": "one_shot",
            }
        )
    )
    a_below = svc.create_alert(
        AlertCreateRequest.model_validate(
            {
                "ticker": "GAZP",
                "rule_type": "PRICE_BELOW",
                "threshold": "130.00",
                "mode": "one_shot",
            }
        )
    )
    a_chg = svc.create_alert(
        AlertCreateRequest.model_validate(
            {
                "ticker": "LKOH",
                "rule_type": "CHANGE_PCT_ABOVE",
                "threshold": "3.00",
                "mode": "one_shot",
            }
        )
    )
    a_iv = svc.create_alert(
        AlertCreateRequest.model_validate(
            {
                "ticker": "SI",
                "rule_type": "IV_ABOVE",
                "threshold": "35.00",
                "mode": "one_shot",
            }
        )
    )

    # First evaluation triggers all four
    events = svc.evaluate_prices(
        {"SBER": Decimal("285.00"), "GAZP": Decimal("125.00"), "LKOH": Decimal("7100.00")},
        changes_pct={"LKOH": Decimal("3.50")},
        iv_map={"SI": Decimal("42.50")},
        now_utc=fixed_now,
    )
    assert len(events) == 4

    # Second evaluation MUST NOT re-fire one_shot alerts (no spam)
    events2 = svc.evaluate_prices(
        {"SBER": Decimal("290.00"), "GAZP": Decimal("120.00"), "LKOH": Decimal("7200.00")},
        changes_pct={"LKOH": Decimal("5.00")},
        iv_map={"SI": Decimal("48.00")},
        now_utc=fixed_now + timedelta(minutes=1),
    )
    assert events2 == []

    by_id = {a.id: a for a in svc.list_alerts()}
    assert by_id[a_above.id].status == "TRIGGERED"
    assert by_id[a_above.id].triggered_value == Decimal("285.00")
    assert by_id[a_below.id].status == "TRIGGERED"
    assert by_id[a_chg.id].status == "TRIGGERED"
    assert by_id[a_iv.id].status == "TRIGGERED"
    assert by_id[a_iv.id].triggered_value == Decimal("42.50")

    ok, val, msg = evaluate_alert_rule(
        "iv_above",
        Decimal("30.00"),
        ticker="Si",
        last_price=None,
        atm_iv_pct=Decimal("31.25"),
    )
    assert ok is True
    assert val == Decimal("31.25")
    assert "ATM IV" in msg


def test_unified_journal_note_and_csv_export(tmp_path: Path) -> None:
    app, headers = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # Insert sample executed paper trade directly via app session factory
        sf = app.state.unified_journal_service._session_factory
        with sf() as session:
            acc = session.execute(select(PaperAccount)).scalars().first()
            assert acc is not None
            tr = PaperTrade(
                account_id=acc.id,
                ticker="SBER",
                side=OrderSide.BUY.value,
                quantity=10,
                price=Decimal("285.50"),
                commission_rub=Decimal("1.43"),
                realized_pnl_rub=Decimal("450.00"),
                executed_at=datetime(2026, 12, 21, 11, 0, tzinfo=UTC),
            )
            session.add(tr)
            session.commit()
            trade_id = tr.id

        r_list = client.get("/api/v1/journal/trades", headers=headers)
        assert r_list.status_code == 200
        body = r_list.json()
        assert body["summary"]["total_trades"] >= 1
        assert Decimal(body["summary"]["total_commission_rub"]) >= Decimal("1.43")

        r_patch = client.patch(
            f"/api/v1/journal/trades/{trade_id}/note",
            headers=headers,
            json={"tags": ["По плану", "Новость"], "note": "Чистый вход по уровню"},
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()
        assert "По плану" in patched["tags"]
        assert patched["note"] == "Чистый вход по уровню"

        r_csv = client.get("/api/v1/journal/export.csv?tag=плану", headers=headers)
        assert r_csv.status_code == 200
        assert "text/csv" in r_csv.headers["content-type"]
        text = r_csv.content.decode("utf-8-sig")
        assert "Тикер" in text
        assert "SBER" in text
        assert "Чистый вход по уровню" in text

        # Direct service sanity check
        svc = UnifiedJournalService(sf)
        updated = svc.patch_trade_note(
            trade_id, UnifiedJournalNotePatchRequest(note="Обновлённая заметка")
        )
        assert updated.note == "Обновлённая заметка"


def test_dom_pro_blocks_one_click_in_live_mode(tmp_path: Path) -> None:
    app, headers = _make_test_app(tmp_path)
    with TestClient(app) as client:
        # Paper preview succeeds and returns DRAFT OrderDiff with Auto SL/TP bracket
        r_preview = client.post(
            "/api/v1/orders/dom-click",
            headers=headers,
            json={
                "ticker": "SBER",
                "side": "buy",
                "price": "280.00",
                "sizing_mode": "one_r",
                "lots": 1,
                "auto_bracket": True,
                "bracket_mode": "pct",
                "sl_value": "1.0",
                "tp_value": "2.5",
                "one_click": False,
                "armed": False,
            },
        )
        assert r_preview.status_code == 200
        preview_data = r_preview.json()
        assert preview_data["executed"] is False
        assert preview_data["stop_venue"] == "BROKER_SERVER"
        assert preview_data["diff"]["stop_loss"] is not None
        assert preview_data["diff"]["take_profit"] is not None

        # Simulate live mode -> 1-Click MUST be HARD BLOCKED with 409 LIVE_CONFIRMATION_REQUIRED
        hub = app.state.hub
        original_mode = hub._active_mode
        try:
            hub._active_mode = BrokerMode.TINVEST_LIVE
            r_live = client.post(
                "/api/v1/orders/dom-click",
                headers=headers,
                json={
                    "ticker": "SBER",
                    "side": "buy",
                    "price": "280.00",
                    "sizing_mode": "fixed",
                    "lots": 1,
                    "auto_bracket": True,
                    "bracket_mode": "pct",
                    "sl_value": "1.0",
                    "tp_value": "2.5",
                    "one_click": True,
                    "armed": True,
                },
            )
            assert r_live.status_code == 409
            assert r_live.json()["blocked_reason"] == "LIVE_CONFIRMATION_REQUIRED"
            assert r_live.json()["executed"] is False
        finally:
            hub._active_mode = original_mode
