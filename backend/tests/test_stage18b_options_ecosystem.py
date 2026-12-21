"""Stage 18B tests: Black-76/BS pricing, IV solver, strategies, ROPD chain, IV collector, API."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routers.options import create_options_router
from src.core.modules import ModuleRegistry
from src.db.bot_store import OptionIvSnapshotRecord, init_bot_db
from src.db.sqlite import (
    UserWorkspaceRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.options import OptionType
from src.options.chain_service import OptionsChainService
from src.options.iv_collector import OptionsIvCollector, classify_iv_regime
from src.options.pricing import days_to_years, price_option, solve_implied_volatility
from src.options.strategy import (
    STRATEGY_PRESETS,
    OptionLeg,
    analyze_option_strategy,
    build_option_strategy_preset,
    evaluate_option_strategy_risk,
)

_FIXED_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
_FIXED_EXP = date(2027, 1, 21)


def _sample_ropd_payload() -> dict[str, Any]:
    """Deterministic synthetic MOEX ISS ROPD payload mimicking real columns."""
    sec_cols = [
        "SECID",
        "BOARDID",
        "SHORTNAME",
        "ASSETCODE",
        "OPTIONTYPE",
        "STRIKE",
        "CENTRALSTRIKE",
        "LASTTRADEDATE",
        "MINSTEP",
        "STEPPRICE",
        "PREVSETTLEPRICE",
        "SETTLEPRICE_CLR",
        "PREVOPENPOSITION",
        "UNDERLYINGASSET",
        "UNDERLYINGTYPE",
        "UNDERLYINGSETTLEPRICE",
        "IMNP",
        "IMBUY",
    ]
    md_cols = [
        "SECID",
        "BID",
        "OFFER",
        "LAST",
        "SETTLEPRICE",
        "VOLTODAY",
        "NUMTRADES",
        "OPENPOSITION",
        "UPDATETIME",
    ]
    sec_rows: list[list[Any]] = []
    md_rows: list[list[Any]] = []
    f_px = Decimal("84500")
    t_years = days_to_years((_FIXED_EXP - _FIXED_NOW.date()).days)
    r = Decimal("0.14")

    for strike_int in (78000, 80000, 82000, 84500, 87000, 89000, 91000):
        k = Decimal(str(strike_int))
        # Classic downward-sloping FX smile (higher put IV on lower strikes).
        moneyness_offset = (f_px - k) / f_px
        vol = Decimal("0.22") + moneyness_offset * Decimal("0.35")
        vol = max(Decimal("0.15"), min(Decimal("0.55"), vol))
        pair_types: tuple[tuple[str, OptionType], ...] = (("C", "CALL"), ("P", "PUT"))
        for opt_code, opt_type in pair_types:
            res = price_option(
                underlying_price=f_px,
                strike=k,
                time_to_expiry_years=t_years,
                volatility=vol,
                option_type=opt_type,
                risk_free_rate=r,
                model="BLACK_76",
            )
            px = res.theoretical_price
            secid = f"Si{strike_int}{'B' if opt_code == 'C' else 'M'}A7"
            sec_rows.append(
                [
                    secid,
                    "ROPD",
                    secid,
                    "Si",
                    opt_code,
                    float(k),
                    84500.0,
                    _FIXED_EXP.isoformat(),
                    1.0,
                    1.0,
                    float(px),
                    float(px),
                    150,
                    "SiH7",
                    "F",
                    float(f_px),
                    6000.0,
                    float(px),
                ]
            )
            md_rows.append(
                [
                    secid,
                    float(max(Decimal("1"), px - Decimal("10"))),
                    float(px + Decimal("10")),
                    float(px),
                    float(px),
                    25,
                    10,
                    200 if opt_code == "P" else 100,
                    "12:00:00",
                ]
            )
    # Include a spot USD option that MUST NOT collide with SiH7 futures options.
    sec_rows.append(
        [
            "Si84.5CA7",
            "ROPD",
            "Si84.5CA7",
            "Si",
            "C",
            84.5,
            84.5,
            _FIXED_EXP.isoformat(),
            0.001,
            0.1,
            2.5,
            2.5,
            10,
            "USD000UTSTOM",
            "C",
            83.5,
            500.0,
            2.5,
        ]
    )
    md_rows.append(["Si84.5CA7", 2.4, 2.6, 2.5, 2.5, 5, 1, 10, "12:00:00"])

    return {
        "securities": {"columns": sec_cols, "data": sec_rows},
        "marketdata": {"columns": md_cols, "data": md_rows},
    }


def test_black76_put_call_parity_greeks_and_iv_roundtrip() -> None:
    f_px = Decimal("84500")
    k_px = Decimal("82000")
    r = Decimal("0.14")
    vol = Decimal("0.28")
    t_years = days_to_years(45)

    call = price_option(
        underlying_price=f_px,
        strike=k_px,
        time_to_expiry_years=t_years,
        volatility=vol,
        option_type="CALL",
        risk_free_rate=r,
        model="BLACK_76",
    )
    put = price_option(
        underlying_price=f_px,
        strike=k_px,
        time_to_expiry_years=t_years,
        volatility=vol,
        option_type="PUT",
        risk_free_rate=r,
        model="BLACK_76",
    )

    disc = Decimal(f"{math.exp(-float(r) * float(t_years)):.10f}")
    lhs = call.theoretical_price - put.theoretical_price
    rhs = disc * (f_px - k_px)
    assert abs(lhs - rhs) <= Decimal("0.01")

    # Monotonicity & signs of Greeks
    assert Decimal("0") < call.greeks.delta < Decimal("1")
    assert Decimal("-1") < put.greeks.delta < Decimal("0")
    assert abs((call.greeks.delta - put.greeks.delta) - disc) <= Decimal("0.001")
    assert call.greeks.gamma > Decimal("0")
    assert call.greeks.vega > Decimal("0")
    assert put.greeks.gamma > Decimal("0")
    assert put.greeks.vega > Decimal("0")

    # IV roundtrip across ITM / ATM / OTM
    for strike in (Decimal("76000"), Decimal("84500"), Decimal("93000")):
        for opt_type in ("CALL", "PUT"):
            target_iv = Decimal("0.3150")
            priced = price_option(
                underlying_price=f_px,
                strike=strike,
                time_to_expiry_years=t_years,
                volatility=target_iv,
                option_type=opt_type,
                risk_free_rate=r,
                model="BLACK_76",
            )
            solved = solve_implied_volatility(
                market_price=priced.theoretical_price,
                underlying_price=f_px,
                strike=strike,
                time_to_expiry_years=t_years,
                option_type=opt_type,
                risk_free_rate=r,
                model="BLACK_76",
            )
            assert solved is not None
            assert abs(solved - target_iv) <= Decimal("0.001")

    # Boundary guards: T=0 and price below intrinsic return None cleanly
    assert (
        solve_implied_volatility(
            market_price=Decimal("500"),
            underlying_price=f_px,
            strike=Decimal("80000"),
            time_to_expiry_years=Decimal("0"),
            option_type="CALL",
        )
        is None
    )
    assert (
        solve_implied_volatility(
            market_price=Decimal("100"),
            underlying_price=f_px,
            strike=Decimal("80000"),
            time_to_expiry_years=t_years,
            option_type="CALL",
            risk_free_rate=r,
        )
        is None
    )


def test_strategy_analyzer_presets_and_risk_engine() -> None:
    assert len(STRATEGY_PRESETS) == 10
    u_px = Decimal("84500")

    # Bull Call Spread: 84000C buy @ 2500, 87000C sell @ 1200 -> debit=1300, max=1700, BE=85300
    bull_legs = [
        OptionLeg(
            option_type="CALL",
            side="BUY",
            strike=Decimal("84000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("2500"),
            iv_pct=Decimal("24"),
            quantity=1,
            point_value=Decimal("1"),
        ),
        OptionLeg(
            option_type="CALL",
            side="SELL",
            strike=Decimal("87000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("1200"),
            iv_pct=Decimal("23"),
            quantity=1,
            point_value=Decimal("1"),
        ),
    ]
    bull = analyze_option_strategy(
        underlying_price=u_px,
        legs=bull_legs,
        as_of_date=_FIXED_NOW.date(),
    )
    assert len(bull.payoff_curve) >= 61
    assert bull.max_loss_rub == Decimal("-1300.00")
    assert bull.max_profit_rub == Decimal("1700.00")
    assert bull.breakevens == [Decimal("85300.00")]
    assert bull.has_uncovered_short is False
    assert bull.margin_estimate_rub == Decimal("1300.00")

    # Long Straddle: 84500C buy @ 2000 + 84500P buy @ 1900 -> loss=-3900, upside inf, 2 BEs
    straddle = analyze_option_strategy(
        underlying_price=u_px,
        legs=[
            OptionLeg(
                option_type="CALL",
                side="BUY",
                strike=u_px,
                expiry_date=_FIXED_EXP,
                premium=Decimal("2000"),
                iv_pct=Decimal("24"),
            ),
            OptionLeg(
                option_type="PUT",
                side="BUY",
                strike=u_px,
                expiry_date=_FIXED_EXP,
                premium=Decimal("1900"),
                iv_pct=Decimal("24"),
            ),
        ],
        as_of_date=_FIXED_NOW.date(),
    )
    assert straddle.max_loss_rub == Decimal("-3900.00")
    assert straddle.max_profit_rub is None
    assert straddle.breakevens == [Decimal("80600.00"), Decimal("88400.00")]

    # Iron Condor: limited profit & limited loss
    condor_legs = [
        OptionLeg(
            option_type="PUT",
            side="BUY",
            strike=Decimal("78000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("300"),
        ),
        OptionLeg(
            option_type="PUT",
            side="SELL",
            strike=Decimal("81000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("800"),
        ),
        OptionLeg(
            option_type="CALL",
            side="SELL",
            strike=Decimal("88000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("750"),
        ),
        OptionLeg(
            option_type="CALL",
            side="BUY",
            strike=Decimal("91000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("250"),
        ),
    ]
    condor = analyze_option_strategy(
        underlying_price=u_px,
        legs=condor_legs,
        as_of_date=_FIXED_NOW.date(),
    )
    assert condor.max_profit_rub == Decimal("1000.00")
    assert condor.max_loss_rub == Decimal("-2000.00")
    assert condor.has_uncovered_short is False

    # RiskEngine checks: Kill Switch BLOCK & uncovered short BLOCK
    ks_verdict = evaluate_option_strategy_risk(
        analysis=condor,
        legs=condor_legs,
        kill_switch_active=True,
        broker_mode="paper",
        account_equity_rub=Decimal("1000000"),
        free_cash_rub=Decimal("1000000"),
    )
    assert ks_verdict["verdict"] == "BLOCK"
    assert ks_verdict["execution_blocked"] is True

    naked_legs = [
        OptionLeg(
            option_type="CALL",
            side="SELL",
            strike=Decimal("90000"),
            expiry_date=_FIXED_EXP,
            premium=Decimal("500"),
        )
    ]
    naked_analysis = analyze_option_strategy(
        underlying_price=u_px,
        legs=naked_legs,
        as_of_date=_FIXED_NOW.date(),
    )
    assert naked_analysis.has_uncovered_short is True
    naked_verdict = evaluate_option_strategy_risk(
        analysis=naked_analysis,
        legs=naked_legs,
        kill_switch_active=False,
        broker_mode="paper",
        account_equity_rub=Decimal("1000000"),
        free_cash_rub=Decimal("1000000"),
    )
    assert naked_verdict["verdict"] == "BLOCK"
    assert any(c["code"] == "UNCOVERED_SHORT_RISK" for c in naked_verdict["checks"])

    # Verify all 10 presets build cleanly from a synthetic chain
    svc = OptionsChainService(
        raw_payload_fetcher=_sample_ropd_payload,
        clock=lambda: _FIXED_NOW,
    )
    chain = svc.get_chain("Si")
    for p_info in STRATEGY_PRESETS:
        legs, _u = build_option_strategy_preset(
            preset_id=p_info.id,
            rows=chain["rows"],
            underlying_price=Decimal(chain["underlying_price"]),
            expiry_date=_FIXED_EXP,
            point_value=Decimal(chain["point_value"]),
        )
        assert len(legs) >= 1


def test_ropd_chain_service_iv_collector_api_and_ws_migration(tmp_path: Path) -> None:
    calls = {"count": 0}

    def fetcher() -> dict[str, Any]:
        calls["count"] += 1
        return _sample_ropd_payload()

    svc = OptionsChainService(
        ttl_sec=60.0,
        raw_payload_fetcher=fetcher,
        clock=lambda: _FIXED_NOW,
    )
    chain = svc.get_chain("Si")
    assert chain["source_status"] == "live"
    assert chain["underlying_asset"] == "SiH7"
    assert len(chain["rows"]) == 7  # spot Si84.5CA7 excluded cleanly!
    assert chain["atm_iv_pct"] is not None
    assert chain["skew_25d_pct"] is not None
    assert Decimal(chain["skew_25d_pct"]) > Decimal("0")  # downward skew -> put IV > call IV
    assert chain["put_call_oi_ratio"] == "2.00"
    assert len(chain["smile"]) == 7

    # Degraded fallback preserves stale cache without crashing
    def failing_fetcher() -> dict[str, Any]:
        raise RuntimeError("MOEX down")

    svc._raw_payload_fetcher = failing_fetcher
    svc._cached_at_mono = 0.0
    stale = svc.get_chain("Si")
    assert stale["source_status"] == "stale_cache"
    assert len(stale["rows"]) == 7

    # SQLite OptionIvSnapshotRecord + OptionsIvCollector + IV Radar
    db_path = tmp_path / "test_opts.db"
    engine = create_sqlite_engine(db_path)
    try:
        init_sqlite_db(engine)
        init_bot_db(engine)
        sf = make_session_factory(engine)

        # Simulate pre-Stage-18B DB missing ws_options -> verify idempotent migration
        with sf() as s:
            existing_opt = s.get(UserWorkspaceRecord, "ws_options")
            if existing_opt is not None:
                s.delete(existing_opt)
                s.commit()
        reg = ModuleRegistry(sf)
        assert any(w["id"] == "ws_options" for w in reg.list_workspaces())
        # Deleting ws_options in same session must NOT resurrect on next read
        reg.delete_workspace("ws_options")
        assert not any(w["id"] == "ws_options" for w in reg.list_workspaces())

        collector = OptionsIvCollector(sf, svc, underlyings=("Si",))
        saved = collector.collect_once(now_utc=_FIXED_NOW)
        assert len(saved) == 1
        assert saved[0]["underlying"] == "Si"

        with sf() as s:
            assert s.query(OptionIvSnapshotRecord).count() == 1

        radar = collector.get_iv_radar()
        assert radar["snapshots_count"] == 1
        assert radar["underlyings"][0]["latest"]["atm_iv_pct"] == chain["atm_iv_pct"]

        regime, pct = classify_iv_regime(
            Decimal("65.00"),
            [Decimal("20"), Decimal("25"), Decimal("30"), Decimal("35"), Decimal("40")],
        )
        assert regime == "PANIC_IV"
        assert pct == Decimal("100.00")

        # FastAPI router smoke
        app = FastAPI()
        app.include_router(create_options_router(svc, iv_collector=collector))
        client = TestClient(app)

        assert client.get("/api/v1/options/underlyings").status_code == 200
        assert client.get("/api/v1/options/chain?underlying=Si").status_code == 200
        assert (
            client.get("/api/v1/options/presets?underlying=Si&preset=iron_condor").status_code
            == 200
        )
        assert client.get("/api/v1/options/iv-radar").status_code == 200

        r_an = client.post(
            "/api/v1/options/strategy/analyze",
            json={
                "underlying_price": "84500",
                "legs": [
                    {
                        "option_type": "CALL",
                        "side": "BUY",
                        "strike": "84500",
                        "expiry_date": _FIXED_EXP.isoformat(),
                        "premium": "2000",
                        "iv_pct": "24",
                    }
                ],
                "iv_shift_pct": "5",
            },
        )
        assert r_an.status_code == 200
        assert len(r_an.json()["payoff_curve"]) >= 61

        r_risk = client.post(
            "/api/v1/options/strategy/preview-risk",
            json={
                "underlying_price": "84500",
                "legs": [
                    {
                        "option_type": "CALL",
                        "side": "SELL",
                        "strike": "85000",
                        "expiry_date": _FIXED_EXP.isoformat(),
                        "premium": "1500",
                        "iv_pct": "24",
                    }
                ],
            },
        )
        assert r_risk.status_code == 200
        assert r_risk.json()["verdict"] == "BLOCK"
        assert r_risk.json()["execution_blocked"] is True
    finally:
        engine.dispose()
