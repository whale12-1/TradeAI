"""Stage 22-2A deterministic tests: screener formulas, proxy settings, diagnostics bundle.

Zero live network calls: proxy probes use an injected ``httpx.MockTransport``,
credentials use ``InMemoryVault`` and time is a fixed ``now_utc``.
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select

from src.api.routers.diagnostics import create_diagnostics_router
from src.api.routers.proxy_settings import create_proxy_settings_router
from src.api.routers.quik import create_quik_router
from src.core.logging import (
    configure_logging,
    redact_secrets,
    reset_log_ring,
)
from src.core.proxy import (
    ProxyConfigurationError,
    ProxyEndpoint,
    is_loopback_host,
    proxy_bypassed,
    proxy_kwargs_for_url,
    socksio_available,
)
from src.core.vault import InMemoryVault, vault_key_for_proxy_credential
from src.db.bot_store import init_bot_db
from src.db.quik_store import init_quik_db
from src.db.sqlite import (
    ModuleStateRecord,
    PaperAccount,
    PaperTrade,
    ProxySettingsRecord,
    ScreenerFilterPresetRecord,
    ScreenerFormatRuleRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import Quote
from src.domain.screener_formula import (
    MAX_AST_NODES,
    MAX_EXPRESSION_LENGTH,
    MAX_NESTING_DEPTH,
    SCREENER_TONES,
    ScreenerFormulaError,
    parse_screener_formula,
)
from src.services.diagnostics_bundle import (
    MAX_BUNDLE_BYTES,
    MAX_LOG_LINES,
    DiagnosticsBundleService,
)
from src.services.notifications import NotificationService
from src.services.preferences import ConfigBundleV1, ConfigImportRequest, PreferencesService
from src.services.proxy_settings import ProxySettingsService, ProxySettingsUpdate
from src.services.screener import ScreenerService
from src.services.screener_presets import (
    ScreenerFilterPresetCreate,
    ScreenerFilterPresetUpdate,
    ScreenerFormatRuleUpsert,
    ScreenerPresetService,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
PROXY_USER = "proxy-user-alpha"
PROXY_PASSWORD = "super-secret-proxy-password"
TINVEST_TOKEN = "t.SUPER_SECRET_TOKEN_987654321"
TELEGRAM_TOKEN = "bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ACCOUNT_ID = "ACCOUNT-998877"
TRADE_TICKER = "ZZZTRADE"


class _FakeHub:
    """Minimal market hub returning deterministic quotes (no orderbook lookup)."""

    def __init__(self, quotes: list[Quote]) -> None:
        self._quotes = quotes

    async def get_tickers(self) -> list[Quote]:
        return list(self._quotes)


def _quote(
    ticker: str,
    name: str,
    price: str,
    change_pct: str | None,
    *,
    volume: str = "100",
) -> Quote:
    return Quote(
        ticker=ticker,
        name=name,
        sector="Тест",
        lot_size=10,
        last_price=Decimal(price),
        prev_close=Decimal(price),
        change_abs=Decimal("0.00"),
        change_pct=None if change_pct is None else Decimal(change_pct),
        volume=Decimal(volume),
        updated_at=NOW,
        asset_class="stock",
        board="TQBR",
    )


def _screener() -> ScreenerService:
    hub = _FakeHub(
        [
            _quote("SBER", "Сбербанк", "300.00", "1.50"),
            _quote("GAZP", "Газпром", "150.00", "-2.00"),
            _quote("LKOH", "Лукойл", "6000.00", "3.00"),
            _quote("GMKN", "Норникель", "120.00", "0.50"),
            _quote("YDEX", "Яндекс", "4000.00", None),
        ]
    )
    return ScreenerService(market_hub=hub)


# ---------------------------------------------------------------------------
# 1. Safe Decimal timeline: formula parser security, precision, null safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "expr",
    [
        '__import__("os")',
        "abs(rvol)",
        "price.__class__",
        "price.real > 1",
        "len(ticker) > 1",
        "rvol >",
        "rvol > 1 = 2",
        "unknown_field > 1",
        "rvol > 1 AND",
        "rvol > 1 && change_pct > 0",
        "rvol > 1; DROP TABLE paper_trades",
        "'unterminated",
        "1 + * 2",
        "rvol[0] > 1",
    ],
)
def test_formula_parser_rejects_unsafe_and_invalid_syntax(expr: str) -> None:
    with pytest.raises(ScreenerFormulaError):
        parse_screener_formula(expr)


def test_formula_parser_enforces_length_nodes_and_depth_caps() -> None:
    with pytest.raises(ScreenerFormulaError, match="maximum length"):
        parse_screener_formula("rvol > " + "1" * (MAX_EXPRESSION_LENGTH + 1))
    with pytest.raises(ScreenerFormulaError, match="maximum length") as length_exc:
        parse_screener_formula("rvol > " + "1" * (MAX_EXPRESSION_LENGTH + 1))
    assert str(length_exc.value)

    too_many_nodes = " + ".join(["1"] * (MAX_AST_NODES + 5))
    with pytest.raises(ScreenerFormulaError, match="AST nodes"):
        parse_screener_formula(f"rvol > {too_many_nodes}")

    too_deep = "(" * (MAX_NESTING_DEPTH + 1) + "rvol > 1" + ")" * (MAX_NESTING_DEPTH + 1)
    with pytest.raises(ScreenerFormulaError, match="nesting depth"):
        parse_screener_formula(too_deep)

    too_many_nots = "NOT " * (MAX_NESTING_DEPTH + 1) + "rvol > 1"
    with pytest.raises(ScreenerFormulaError, match="nesting depth"):
        parse_screener_formula(too_many_nots)

    assert parse_screener_formula("rvol > 1").expr == "rvol > 1"


def test_formula_decimal_math_is_exact_and_float_free() -> None:
    formula = parse_screener_formula("price + 0.1 == 300.1 AND price * 2 == 600")
    assert formula.evaluate({"last_price": Decimal("300.00")}) is True
    # Binary float arithmetic would fail this exact boundary check.
    boundary = parse_screener_formula("rvol > 1.5")
    assert boundary.evaluate({"rvol": Decimal("1.5")}) is False
    assert boundary.evaluate({"rvol": Decimal("1.5000001")}) is True
    # Alias mapping + arithmetic inside comparisons.
    alias = parse_screener_formula("price / 100 == 3 AND delta_open_interest > 0")
    assert alias.evaluate({"last_price": Decimal("300"), "open_interest_delta": 5}) is True
    # Floats are rejected and never participate in math.
    assert parse_screener_formula("rvol > 1.5").evaluate({"rvol": 2.0}) is False
    # String comparisons are supported for categorical columns.
    assert (
        parse_screener_formula('asset_class == "stock" AND board != "RFUD"').evaluate(
            {"asset_class": "stock", "board": "TQBR"}
        )
        is True
    )
    # Node accounting is exposed for validation previews.
    assert formula.node_count > 0


def test_formula_null_fields_and_division_by_zero_fail_safely() -> None:
    comparison = parse_screener_formula("rvol > 1")
    assert comparison.evaluate({"rvol": None}) is False
    assert parse_screener_formula("rvol != 1").evaluate({"rvol": None}) is False
    assert parse_screener_formula("rvol == 1").evaluate({}) is False
    # Kleene logic: unknown is never silently promoted to a definite result.
    assert parse_screener_formula("NOT (rvol > 1)").evaluate({"rvol": None}) is False
    assert (
        parse_screener_formula("rvol > 1 OR change_pct > 0").evaluate(
            {"rvol": None, "change_pct": Decimal("1")}
        )
        is True
    )
    assert (
        parse_screener_formula("rvol > 1 AND change_pct > 0").evaluate(
            {"rvol": None, "change_pct": Decimal("1")}
        )
        is False
    )
    # Division by zero degrades to unknown (False) with zero exceptions.
    division = parse_screener_formula("turnover_rub / open_interest > 2")
    assert division.evaluate({"turnover_rub": Decimal("100"), "open_interest": 0}) is False
    assert division.evaluate({"turnover_rub": Decimal("100"), "open_interest": None}) is False
    assert division.evaluate({"turnover_rub": Decimal("100"), "open_interest": 10}) is True
    nested_zero = parse_screener_formula("price / (rvol - 1) > 1")
    assert nested_zero.evaluate({"last_price": Decimal("100"), "rvol": Decimal("1")}) is False
    # Non-boolean top-level values are never truthy.
    assert parse_screener_formula("rvol").evaluate({"rvol": Decimal("5")}) is False
    assert parse_screener_formula("rvol > 1 AND 1").evaluate({"rvol": Decimal("5")}) is False


# ---------------------------------------------------------------------------
# 2. Server-side filtering, presets CRUD, conditional formatting tones
# ---------------------------------------------------------------------------


def _run(coro: Any) -> Any:
    import asyncio

    return asyncio.run(coro)


@pytest.fixture
def store(tmp_path: Path) -> Generator[tuple[Any, Any, InMemoryVault], None, None]:
    engine = create_sqlite_engine(tmp_path / "stage22.sqlite3")
    init_sqlite_db(engine)
    init_quik_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    try:
        yield sf, engine, InMemoryVault()
    finally:
        engine.dispose()


def _service_app(presets: ScreenerPresetService, screener: ScreenerService) -> TestClient:
    app = FastAPI()
    app.include_router(create_quik_router(screener, None, None, screener_presets_service=presets))
    return TestClient(app)


def test_screener_formula_filter_applies_before_sort_and_pagination() -> None:
    service = _screener()
    rows, total, _counts = _run(service.get_screener_page(filter_expr="change_pct > 1", limit=1))
    assert total == 2  # SBER (1.5) and LKOH (3.0); null change_pct excluded
    assert len(rows) == 1
    assert rows[0].ticker == "LKOH"  # default turnover sort desc, filtered before paging

    page_all, total_all, _ = _run(
        service.get_screener_page(filter_expr="change_pct > 1", limit=10, offset=1)
    )
    assert total_all == 2
    assert [row.ticker for row in page_all] == ["SBER"]
    # Division by zero inside a formula must not crash row evaluation.
    safe_rows, safe_total, _ = _run(
        service.get_screener_page(filter_expr="turnover_rub / open_interest > 0", limit=10)
    )
    assert safe_rows == []
    assert safe_total == 0
    # Without filter, the null change_pct row is still returned.
    _rows, unfiltered_total, _ = _run(service.get_screener_page(limit=10))
    assert unfiltered_total == 5


def test_screener_filter_preset_crud_and_validation_via_http(store: Any) -> None:
    sf, _engine, _vault = store
    presets = ScreenerPresetService(sf, clock=lambda: NOW)
    client = _service_app(presets, _screener())

    created = client.post(
        "/api/v1/quik/screener/filters",
        json={"id": "liquid-movers", "name": "Ликвидные движения", "expr": "change_pct > 1"},
    )
    assert created.status_code == 200
    body = created.json()["filter"]
    assert body["id"] == "liquid-movers"
    assert body["created_at"].startswith("2026-12-25")

    duplicate = client.post(
        "/api/v1/quik/screener/filters",
        json={"id": "liquid-movers", "name": "dup", "expr": "rvol > 1"},
    )
    assert duplicate.status_code == 409

    bad = client.post(
        "/api/v1/quik/screener/filters",
        json={"name": "evil", "expr": '__import__("os")'},
    )
    assert bad.status_code == 422

    listed = client.get("/api/v1/quik/screener/filters")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    updated = client.put(
        "/api/v1/quik/screener/filters/liquid-movers",
        json={"expr": "change_pct > 0.4"},
    )
    assert updated.status_code == 200
    assert updated.json()["filter"]["expr"] == "change_pct > 0.4"
    assert updated.json()["filter"]["name"] == "Ликвидные движения"

    missing = client.put("/api/v1/quik/screener/filters/nope", json={"name": "x"})
    assert missing.status_code == 404

    validate_ok = client.post("/api/v1/quik/screener/filters/validate", json={"expr": "rvol >= 1"})
    assert validate_ok.status_code == 200
    assert validate_ok.json()["valid"] is True
    assert validate_ok.json()["fields_used"] == ["rvol"]

    validate_bad = client.post("/api/v1/quik/screener/filters/validate", json={"expr": "x.y"})
    assert validate_bad.status_code == 422

    # Applying the saved preset server-side keeps total accurate.
    page = client.get("/api/v1/quik/screener", params={"filter_preset_id": "liquid-movers"})
    assert page.status_code == 200
    payload = page.json()
    assert payload["total_count"] == 3  # SBER 1.5, LKOH 3.0, GMKN 0.5
    assert payload["filter_expr"] == "change_pct > 0.4"
    assert {row["ticker"] for row in payload["rows"]} == {"SBER", "LKOH", "GMKN"}

    conflict = client.get(
        "/api/v1/quik/screener",
        params={"filter_preset_id": "liquid-movers", "filter_expr": "rvol > 1"},
    )
    assert conflict.status_code == 422

    bad_filter = client.get("/api/v1/quik/screener", params={"filter_expr": "unknown > 1"})
    assert bad_filter.status_code == 422

    missing_preset = client.get("/api/v1/quik/screener", params={"filter_preset_id": "missing"})
    assert missing_preset.status_code == 404

    deleted = client.delete("/api/v1/quik/screener/filters/liquid-movers")
    assert deleted.status_code == 200
    assert client.get("/api/v1/quik/screener/filters").json()["count"] == 0
    assert client.delete("/api/v1/quik/screener/filters/liquid-movers").status_code == 404


def test_format_rules_crud_priority_and_obsidian_tones(store: Any) -> None:
    sf, _engine, _vault = store
    presets = ScreenerPresetService(sf, clock=lambda: NOW)
    client = _service_app(presets, _screener())

    rules_payload = [
        {
            "id": "row-negative",
            "name": "Падение",
            "expr": "change_pct < 0",
            "tone": "negative",
            "target_column": "*",
            "priority": 20,
        },
        {
            "id": "col-positive",
            "name": "Рост %",
            "expr": "change_pct > 2",
            "tone": "positive",
            "target_column": "change_pct",
            "priority": 50,
        },
        {
            "id": "col-warning",
            "name": "Умеренный рост",
            "expr": "change_pct > 0",
            "tone": "warning",
            "target_column": "price",
            "priority": 100,
        },
        {
            "id": "disabled-accent",
            "name": "Отключено",
            "enabled": False,
            "expr": 'ticker == "SBER"',
            "tone": "accent",
            "target_column": "*",
            "priority": 1,
        },
    ]
    for payload in rules_payload:
        response = client.post("/api/v1/quik/screener/format-rules", json=payload)
        assert response.status_code == 200, response.text

    # "price" is normalized to the canonical row column `last_price`.
    listed = client.get("/api/v1/quik/screener/format-rules").json()
    assert listed["count"] == 4
    assert "last_price" in {rule["target_column"] for rule in listed["rules"]}
    assert {rule["tone"] for rule in listed["rules"]} <= set(SCREENER_TONES)

    bad_tone = client.post(
        "/api/v1/quik/screener/format-rules",
        json={"name": "css", "expr": "rvol > 1", "tone": "#ff0000"},
    )
    assert bad_tone.status_code == 422
    bad_expr = client.post(
        "/api/v1/quik/screener/format-rules",
        json={"name": "eval", "expr": "eval(ticker)", "tone": "accent"},
    )
    assert bad_expr.status_code == 422
    bad_column = client.post(
        "/api/v1/quik/screener/format-rules",
        json={"name": "col", "expr": "rvol > 1", "target_column": "password"},
    )
    assert bad_column.status_code == 422

    page = client.get("/api/v1/quik/screener", params={"limit": 10})
    assert page.status_code == 200
    rows = {row["ticker"]: row for row in page.json()["rows"]}
    for row in rows.values():
        assert set(row["cell_tones"].values()) <= set(SCREENER_TONES)
        if row["row_tone"] is not None:
            assert row["row_tone"] in SCREENER_TONES

    assert rows["GAZP"]["row_tone"] == "negative"
    assert rows["GAZP"]["cell_tones"] == {}
    # Disabled highest-priority rule never fires (SBER keeps no row tone).
    assert rows["SBER"]["row_tone"] is None
    assert rows["SBER"]["cell_tones"] == {"last_price": "warning"}
    assert rows["LKOH"]["cell_tones"] == {"change_pct": "positive", "last_price": "warning"}
    assert rows["LKOH"]["row_tone"] is None
    assert rows["GMKN"]["cell_tones"] == {"last_price": "warning"}
    assert rows["YDEX"]["row_tone"] is None
    assert rows["YDEX"]["cell_tones"] == {}

    # Lower priority number wins on the same target column.
    updated = client.put(
        "/api/v1/quik/screener/format-rules/col-warning",
        json={
            "name": "Умеренный рост",
            "expr": "change_pct > 0",
            "tone": "accent",
            "target_column": "change_pct",
            "priority": 10,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["rule"]["tone"] == "accent"
    page_after = client.get("/api/v1/quik/screener", params={"limit": 10}).json()
    rows_after = {row["ticker"]: row for row in page_after["rows"]}
    assert rows_after["LKOH"]["cell_tones"]["change_pct"] == "accent"
    assert rows_after["SBER"]["cell_tones"]["change_pct"] == "accent"

    assert client.delete("/api/v1/quik/screener/format-rules/col-warning").status_code == 200
    assert client.delete("/api/v1/quik/screener/format-rules/col-warning").status_code == 404


def test_config_bundle_round_trips_screener_presets_and_format_rules(store: Any) -> None:
    sf, _engine, _vault = store
    presets = ScreenerPresetService(sf, clock=lambda: NOW)
    preferences = PreferencesService(sf)

    presets.create_filter_preset(
        ScreenerFilterPresetCreate(id="p1", name="Импульс", expr="change_pct > 1")
    )
    presets.create_format_rule(
        ScreenerFormatRuleUpsert(
            id="r1",
            name="Позитив",
            expr="change_pct > 2",
            tone="positive",
            target_column="change_pct",
            priority=10,
        )
    )
    with sf() as session:
        session.add(ModuleStateRecord(id="custom", enabled=False, retention_days=7))
        session.commit()

    bundle = preferences.export_config()
    raw = bundle.model_dump(mode="json")
    assert raw["schema_version"] == 1
    assert raw["screener_filter_presets"] == [
        {"id": "p1", "name": "Импульс", "expr": "change_pct > 1"}
    ]
    assert raw["screener_format_rules"][0]["tone"] == "positive"
    assert "password" not in json.dumps(raw, ensure_ascii=False).lower()

    # Dry-run replace diff reports the screener sections without mutating.
    reduced = bundle.model_copy(update={"screener_filter_presets": [], "modules": []})
    preview = preferences.import_config(
        ConfigImportRequest(mode="replace", dry_run=True, bundle=reduced)
    )
    assert preview.dry_run is True
    assert preview.changed["screener_filter_presets"]["delete"] == 1
    assert preview.changed["screener_format_rules"]["update"] == 1
    with sf() as session:
        assert session.get(ScreenerFilterPresetRecord, "p1") is not None

    applied = preferences.import_config(
        ConfigImportRequest(mode="replace", dry_run=False, bundle=reduced)
    )
    assert applied.dry_run is False
    with sf() as session:
        assert session.get(ScreenerFilterPresetRecord, "p1") is None
        assert session.get(ScreenerFormatRuleRecord, "r1") is not None

    # Backwards compatibility: a legacy bundle without the new sections validates.
    legacy = {key: value for key, value in raw.items() if not key.startswith("screener_")}
    assert ConfigBundleV1.model_validate(legacy).screener_format_rules == []

    # Formulas are re-validated on import.
    poisoned = raw | {
        "screener_filter_presets": [{"id": "bad", "name": "bad", "expr": "__import__('os')"}]
    }
    with pytest.raises(ValidationError):
        ConfigBundleV1.model_validate(poisoned)

    # Round-trip merge restores the exported data.
    restored = preferences.import_config(
        ConfigImportRequest(mode="merge", dry_run=False, bundle=bundle)
    )
    assert restored.dry_run is False
    assert [preset.id for preset in presets.list_filter_presets()] == ["p1"]
    assert [rule.id for rule in presets.list_format_rules()] == ["r1"]
    assert any(
        row.id == "custom" for row in sf().execute(select(ModuleStateRecord)).scalars().all()
    )

    updated = presets.update_filter_preset("p1", ScreenerFilterPresetUpdate(expr="change_pct > 0"))
    assert updated.expr == "change_pct > 0"
    presets.delete_filter_preset("p1")
    assert presets.list_filter_presets() == []


# ---------------------------------------------------------------------------
# 3. Outbound proxy settings: persistence, vault masking, probe
# ---------------------------------------------------------------------------


def _proxy_client(service: ProxySettingsService) -> TestClient:
    app = FastAPI()
    app.include_router(create_proxy_settings_router(service))
    return TestClient(app)


def _enable_http_proxy_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "enabled": True,
        "scheme": "http",
        "host": "proxy.internal",
        "port": 8080,
        "no_proxy": ["localhost", ".moex.com"],
        "username": PROXY_USER,
        "password": PROXY_PASSWORD,
    }
    payload.update(overrides)
    return payload


def test_proxy_settings_persist_non_secret_fields_and_vault_credentials(store: Any) -> None:
    sf, engine, vault = store
    proxy = ProxySettingsService(
        sf, vault, moex_base_url="https://iss.moex.com/iss", clock=lambda: NOW
    )
    default_view = proxy.get_settings()
    assert default_view.enabled is False
    assert default_view.has_credentials is False
    assert default_view.socks5_supported is socksio_available()
    assert default_view.proxy_url_redacted is None

    client = _proxy_client(proxy)
    response = client.put("/api/v1/settings/proxy", json=_enable_http_proxy_payload())
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["enabled"] is True
    assert data["scheme"] == "http"
    assert data["host"] == "proxy.internal"
    assert data["port"] == 8080
    assert data["no_proxy"] == ["localhost", ".moex.com"]
    assert data["has_credentials"] is True
    assert data["proxy_url_redacted"] == "http://proxy.internal:8080"
    assert PROXY_PASSWORD not in response.text
    assert PROXY_USER not in response.text

    # Credentials live exclusively in the DPAPI-style vault.
    assert vault.get_token(vault_key_for_proxy_credential("username")) == PROXY_USER
    assert vault.get_token(vault_key_for_proxy_credential("password")) == PROXY_PASSWORD

    # SQLite never gains credential columns or values.
    columns = {col["name"] for col in sa_inspect(engine).get_columns("proxy_settings")}
    assert columns == {"id", "enabled", "scheme", "host", "port", "no_proxy_json", "updated_at"}
    with sf() as session:
        row = session.get(ProxySettingsRecord, 1)
        assert row is not None
        dumped = f"{row.scheme}|{row.host}|{row.port}|{row.no_proxy_json}"
    assert PROXY_PASSWORD not in dumped
    assert PROXY_USER not in dumped

    # GET never leaks secrets either.
    got = client.get("/api/v1/settings/proxy")
    assert got.status_code == 200
    assert PROXY_PASSWORD not in got.text
    assert PROXY_USER not in got.text

    # Bare hosts only: scheme/credentials/paths are rejected.
    for bad_host in ("http://proxy.internal", "user:pass@proxy.internal", "proxy.internal/path"):
        bad = client.put("/api/v1/settings/proxy", json=_enable_http_proxy_payload(host=bad_host))
        assert bad.status_code == 422
    bad_port = client.put("/api/v1/settings/proxy", json=_enable_http_proxy_payload(port=0))
    assert bad_port.status_code == 422
    bad_no_proxy = client.put(
        "/api/v1/settings/proxy", json=_enable_http_proxy_payload(no_proxy=["bad entry"])
    )
    assert bad_no_proxy.status_code == 422

    cleared = client.put(
        "/api/v1/settings/proxy", json=_enable_http_proxy_payload(clear_credentials=True)
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_credentials"] is False
    assert vault.get_token(vault_key_for_proxy_credential("username")) is None
    assert vault.get_token(vault_key_for_proxy_credential("password")) is None


def test_proxy_loopback_bypass_no_proxy_and_socks5_handling() -> None:
    endpoint = ProxyEndpoint(
        scheme="http",
        host="proxy.internal",
        port=8080,
        username="user",
        password="p@ss:word",
        no_proxy=("moex.com",),
    )
    for loopback_url in (
        "http://127.0.0.1:8765/api/v1/health",
        "http://localhost:8765/ws/market",
        "http://[::1]:9000/api/v1/health",
        "http://127.0.0.2:8765/",
    ):
        assert proxy_kwargs_for_url(loopback_url, endpoint) == {}
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("sub.localhost") is True
    assert is_loopback_host("iss.moex.com") is False
    assert proxy_bypassed("api.moex.com", ["moex.com"]) is True
    assert proxy_bypassed("notmoex.com", ["moex.com"]) is False
    assert proxy_bypassed("anything.example", ["*"]) is True
    # no_proxy suffix match bypasses ISS.
    assert proxy_kwargs_for_url("https://iss.moex.com/iss/index.json", endpoint) == {}
    # Non-bypassed public target receives URL-encoded credentials.
    kwargs = proxy_kwargs_for_url("https://api.tinkoff.ru/rest/x", endpoint)
    assert kwargs == {"proxy": "http://user:p%40ss%3Aword@proxy.internal:8080"}
    assert proxy_kwargs_for_url("https://api.tinkoff.ru/rest/x", None) == {}
    assert "p@ss" not in endpoint.redacted_url
    assert PROXY_PASSWORD not in repr(endpoint)

    socks_endpoint = ProxyEndpoint(scheme="socks5", host="socks.internal", port=1080)
    if socksio_available():
        assert proxy_kwargs_for_url("https://iss.moex.com/iss/index.json", socks_endpoint) == {
            "proxy": "socks5://socks.internal:1080"
        }
    else:
        with pytest.raises(ProxyConfigurationError, match="socksio"):
            proxy_kwargs_for_url("https://iss.moex.com/iss/index.json", socks_endpoint)


def test_proxy_put_socks5_fails_closed_without_socksio(store: Any) -> None:
    sf, _engine, vault = store
    proxy = ProxySettingsService(sf, vault, moex_base_url="https://iss.moex.com/iss")
    client = _proxy_client(proxy)
    payload = _enable_http_proxy_payload(scheme="socks5", host="socks.internal", port=1080)
    response = client.put("/api/v1/settings/proxy", json=payload)
    if socksio_available():
        assert response.status_code == 200
        assert response.json()["scheme"] == "socks5"
    else:
        assert response.status_code == 422
        assert "socksio" in response.json()["detail"]
        assert proxy.get_settings().enabled is False
        assert PROXY_PASSWORD not in response.text


def test_proxy_redaction_masks_url_credentials_and_passwords() -> None:
    text = (
        f"proxy error http://{PROXY_USER}:{PROXY_PASSWORD}@proxy.internal:8080 "
        f"password=hunter2 token=abc123secret {TINVEST_TOKEN} {TELEGRAM_TOKEN}"
    )
    redacted = redact_secrets(text)
    assert PROXY_USER not in redacted
    assert PROXY_PASSWORD not in redacted
    assert "hunter2" not in redacted
    assert "abc123secret" not in redacted
    assert TINVEST_TOKEN not in redacted
    assert TELEGRAM_TOKEN not in redacted
    assert "proxy.internal:8080" in redacted
    assert "[REDACTED]" in redacted


def test_proxy_connection_probe_is_mocked_and_credential_free(store: Any) -> None:
    sf, _engine, vault = store
    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    proxy = ProxySettingsService(
        sf,
        vault,
        moex_base_url="https://iss.moex.com/iss",
        probe_transport=httpx.MockTransport(_handler),
        clock=lambda: NOW,
    )
    client = _proxy_client(proxy)

    # Disabled proxy: probe still runs directly (via_proxy False).
    direct = client.post("/api/v1/settings/proxy/test")
    assert direct.status_code == 200
    assert direct.json()["via_proxy"] is False
    assert direct.json()["ok"] is True
    assert direct.json()["target_url"] == "https://iss.moex.com/iss/index.json"

    update = client.put(
        "/api/v1/settings/proxy", json=_enable_http_proxy_payload(no_proxy=["localhost"])
    )
    assert update.status_code == 200

    probe = client.post("/api/v1/settings/proxy/test")
    assert probe.status_code == 200
    body = probe.json()
    assert body["ok"] is True
    assert body["via_proxy"] is True
    assert body["detail"] == "OK"
    assert body["proxy_redacted_url"] == "http://proxy.internal:8080"
    assert isinstance(body["latency_ms"], int)
    assert body["latency_ms"] >= 0
    assert PROXY_PASSWORD not in probe.text
    assert PROXY_USER not in probe.text
    assert seen and seen[-1] == "https://iss.moex.com/iss/index.json"

    # no_proxy covering the probe host bypasses the proxy (never leaked).
    bypass_update = client.put(
        "/api/v1/settings/proxy", json=_enable_http_proxy_payload(no_proxy=["moex.com"])
    )
    assert bypass_update.status_code == 200
    bypass_probe = client.post("/api/v1/settings/proxy/test")
    assert bypass_probe.status_code == 200
    assert bypass_probe.json()["via_proxy"] is False


def test_proxy_probe_failure_is_safe_and_redacted(store: Any) -> None:
    sf, _engine, vault = store

    def _boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"cannot connect via http://{PROXY_USER}:{PROXY_PASSWORD}@proxy.internal:8080",
            request=request,
        )

    proxy = ProxySettingsService(
        sf,
        vault,
        moex_base_url="https://iss.moex.com/iss",
        probe_transport=httpx.MockTransport(_boom),
    )
    client = _proxy_client(proxy)
    enabled = client.put(
        "/api/v1/settings/proxy", json=_enable_http_proxy_payload(no_proxy=["localhost"])
    )
    assert enabled.status_code == 200
    result = client.post("/api/v1/settings/proxy/test")
    assert result.status_code == 200
    body = result.json()
    assert body["ok"] is False
    assert body["error_code"] == "CONNECT_ERROR"
    assert body["via_proxy"] is True
    assert PROXY_PASSWORD not in result.text
    assert PROXY_USER not in result.text
    assert PROXY_PASSWORD not in body["detail"]


# ---------------------------------------------------------------------------
# 4. Sanitized diagnostics ZIP bundle
# ---------------------------------------------------------------------------


def _seed_diagnostics_state(sf: Any, vault: InMemoryVault) -> ProxySettingsService:
    presets = ScreenerPresetService(sf, clock=lambda: NOW)
    presets.create_filter_preset(
        ScreenerFilterPresetCreate(id="p1", name="Импульс", expr="change_pct > 1")
    )
    presets.create_format_rule(
        ScreenerFormatRuleUpsert(
            id="r1",
            name="Позитив",
            expr="change_pct > 2",
            tone="positive",
            target_column="change_pct",
            priority=10,
        )
    )
    notifications = NotificationService(sf, vault, market_hub=_FakeHub([]), clock=lambda: NOW)
    notifications.update_settings(
        notifications.get_settings().model_copy(
            update={"telegram_enabled": True, "telegram_chat_id": "999888"}
        ),
        telegram_token=TELEGRAM_TOKEN,
    )
    proxy = ProxySettingsService(sf, vault, moex_base_url="https://iss.moex.com/iss")
    proxy.update_settings(
        ProxySettingsUpdate(
            enabled=True,
            scheme="http",
            host="proxy.internal",
            port=8080,
            username=PROXY_USER,
            password=PROXY_PASSWORD,
        )
    )
    with sf() as session:
        session.add(
            PaperAccount(
                id="paper-main",
                name="Paper",
                cash_rub=Decimal("123456.78"),
                initial_cash_rub=Decimal("1000000.00"),
            )
        )
        session.add(
            PaperTrade(
                account_id="paper-main",
                ticker=TRADE_TICKER,
                side="BUY",
                quantity=10,
                price=Decimal("123456.78"),
                commission_rub=Decimal("6.17"),
            )
        )
        session.commit()
    return proxy


def _bundle_service(
    sf: Any,
    engine: Any,
    proxy: ProxySettingsService,
    *,
    max_bytes: int = MAX_BUNDLE_BYTES,
    log_tail_provider: Any = None,
) -> DiagnosticsBundleService:
    kwargs: dict[str, Any] = {}
    if log_tail_provider is not None:
        kwargs["log_tail_provider"] = log_tail_provider
    return DiagnosticsBundleService(
        engine=engine,
        preferences_service=PreferencesService(sf),
        broker_mode_provider=lambda: "paper",
        transport_provider=lambda: {
            "transport_mode": "paper_sim",
            "market_stream_connected": False,
            "broker_degraded": False,
        },
        hardware_provider=lambda: {
            "os_name": "Windows 11",
            "ram_total_gb": 27.8,
            "process_rss_mb": 210.5,
            "cpu_model": "AMD Ryzen 7 8845H",
        },
        module_states_provider=lambda: [
            {"id": "bonds_yield", "enabled": True, "retention_days": 90}
        ],
        proxy_summary_provider=lambda: proxy.get_settings().model_dump(mode="json"),
        now_utc=lambda: NOW,
        max_bundle_bytes=max_bytes,
        **kwargs,
    )


def test_diagnostics_bundle_structure_and_secret_exclusion(store: Any) -> None:
    sf, engine, vault = store
    proxy = _seed_diagnostics_state(sf, vault)

    configure_logging()
    reset_log_ring()
    logging.getLogger("stage22.diagnostics").info(
        "diagnostics probe %s %s http://%s:%s@proxy.internal:8080 password=%s",
        TINVEST_TOKEN,
        TELEGRAM_TOKEN,
        PROXY_USER,
        PROXY_PASSWORD,
        PROXY_PASSWORD,
    )

    service = _bundle_service(sf, engine, proxy)
    app = FastAPI()
    app.include_router(create_diagnostics_router(service))
    client = TestClient(app)
    response = client.get("/api/v1/diagnostics/bundle.zip")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    disposition = response.headers["content-disposition"]
    assert disposition == 'attachment; filename="tradecursor-diagnostics-2026-12-25.zip"'
    assert int(response.headers["x-bundle-bytes"]) == len(response.content)
    assert len(response.content) <= MAX_BUNDLE_BYTES

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert names == ["manifest.json", "config_sanitized.json", "logs_tail.txt"]
        assert not any(name.endswith((".db", ".sqlite3", ".parquet", ".env")) for name in names)
        manifest = json.loads(archive.read("manifest.json"))
        config = json.loads(archive.read("config_sanitized.json"))
        logs = archive.read("logs_tail.txt").decode("utf-8")

    assert manifest["app"]["stage"] == "22-2A"
    assert manifest["app"]["version"] == "0.1.0"
    assert manifest["broker_mode"] == "paper"
    assert manifest["transport"]["transport_mode"] == "paper_sim"
    assert manifest["hardware"]["cpu_model"] == "AMD Ryzen 7 8845H"
    assert manifest["modules"] == [{"id": "bonds_yield", "enabled": True, "retention_days": 90}]
    assert manifest["packages"]["fastapi"] is not None
    assert manifest["sqlite_table_row_counts"]["paper_trades"] == 1
    assert manifest["sqlite_table_row_counts"]["screener_filter_presets"] == 1
    assert manifest["proxy"]["enabled"] is True
    assert manifest["proxy"]["has_credentials"] is True
    assert manifest["proxy"]["proxy_url_redacted"] == "http://proxy.internal:8080"
    assert manifest["platform"]["python_version"].startswith("3.")

    assert len(config["screener_filter_presets"]) == 1
    assert config["screener_format_rules"][0]["tone"] == "positive"
    assert "telegram_token" not in json.dumps(config).lower()

    log_lines = logs.splitlines()
    assert len(log_lines) <= MAX_LOG_LINES
    assert any("diagnostics probe" in line for line in log_lines)
    assert "[REDACTED" in logs

    # Explicit secret / trade-data exclusion across every entry and raw bytes.
    entries_text = "\n".join(
        [
            json.dumps(manifest, ensure_ascii=False),
            json.dumps(config, ensure_ascii=False),
            logs,
        ]
    )
    for secret in (
        TINVEST_TOKEN,
        TELEGRAM_TOKEN,
        PROXY_PASSWORD,
        PROXY_USER,
        "123456.78",
        TRADE_TICKER,
    ):
        assert secret not in entries_text
        assert secret.encode("utf-8") not in response.content


def test_diagnostics_bundle_log_tail_is_bounded_and_scrubbed(store: Any) -> None:
    sf, engine, vault = store
    proxy = _seed_diagnostics_state(sf, vault)

    def _many_lines(limit: int) -> list[str]:
        return [f"line-{index:04d}" for index in range(1500)][-limit:]

    bounded = _bundle_service(sf, engine, proxy, log_tail_provider=_many_lines)
    payload, filename = bounded.build_bundle()
    assert filename == "tradecursor-diagnostics-2026-12-25.zip"
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        logs = archive.read("logs_tail.txt").decode("utf-8").splitlines()
    assert len(logs) == MAX_LOG_LINES
    assert logs[0] == "line-0500"
    assert logs[-1] == "line-1499"

    def _leaky_lines(limit: int) -> list[str]:
        return [
            f"leak token={TINVEST_TOKEN} proxy http://{PROXY_USER}:{PROXY_PASSWORD}@p:1",
            f"password={PROXY_PASSWORD}",
        ][-limit:]

    leaky = _bundle_service(sf, engine, proxy, log_tail_provider=_leaky_lines)
    leaky_payload, _ = leaky.build_bundle()
    with zipfile.ZipFile(io.BytesIO(leaky_payload)) as archive:
        leaky_logs = archive.read("logs_tail.txt").decode("utf-8")
    assert TINVEST_TOKEN not in leaky_logs
    assert PROXY_PASSWORD not in leaky_logs
    assert PROXY_USER not in leaky_logs
    assert "[REDACTED" in leaky_logs


def test_diagnostics_bundle_enforces_size_cap(store: Any) -> None:
    sf, engine, vault = store
    proxy = _seed_diagnostics_state(sf, vault)
    tiny = _bundle_service(sf, engine, proxy, max_bytes=512)
    with pytest.raises(ValueError, match="exceeds"):
        tiny.build_bundle()
