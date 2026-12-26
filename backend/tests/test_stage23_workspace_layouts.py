"""Stage 23-1 tests: modular workspace layout contracts, migration, CRUD, ConfigBundleV1."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from src.api.routers.modules import create_modules_router
from src.api.routers.notifications import create_notifications_router
from src.core.modules import ModuleRegistry
from src.core.storage import StorageManager
from src.core.vault import InMemoryVault
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.workspace_layout import MAX_WORKSPACE_WIDGETS, WIDGET_CATALOG
from src.services.notifications import NotificationService
from src.services.preferences import HOTKEY_DEFAULTS, PreferencesService


def _sample_layout() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "widgets": {
            "chart-1": {
                "instance_id": "chart-1",
                "widget_type": "chart",
                "title": "График SBER",
                "link_group": "blue",
                "ticker": "sber",
                "params": {"timeframe": "1h"},
            },
            "dom-1": {
                "instance_id": "dom-1",
                "widget_type": "dom_pro",
                "link_group": "blue",
                "ticker": "SBER",
                "params": {},
            },
        },
        "grid": {
            "root": {"type": "branch", "data": []},
            "width": 1200,
            "height": 700,
            "orientation": "HORIZONTAL",
        },
    }


def _make_app(tmp_path: Path) -> tuple[TestClient, Any]:
    engine = create_sqlite_engine(tmp_path / "ws.sqlite3")
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    registry = ModuleRegistry(sf)
    storage = StorageManager(tmp_path / "data", registry)
    prefs = PreferencesService(sf)
    notifications = NotificationService(sf, InMemoryVault())
    app = FastAPI()
    app.include_router(create_modules_router(registry, storage))
    app.include_router(create_notifications_router(notifications, prefs))
    return TestClient(app), sf


def test_legacy_user_workspaces_migration_adds_layout_version(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "legacy_ws.sqlite3")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE user_workspaces (
                    id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(120) NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    view_type VARCHAR(32) NOT NULL DEFAULT 'trading',
                    layout_json TEXT NOT NULL DEFAULT '{}',
                    is_default BOOLEAN NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
        )
    init_sqlite_db(engine)
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(user_workspaces)"))}
    assert "layout_version" in cols


def test_widget_catalog_exposes_all_fifteen_widgets(tmp_path: Path) -> None:
    client, _sf = _make_app(tmp_path)
    res = client.get("/api/v1/workspaces/widget-catalog")
    assert res.status_code == 200
    body = res.json()
    assert body["max_widgets"] == MAX_WORKSPACE_WIDGETS == 24
    types = [w["widget_type"] for w in body["widgets"]]
    assert len(types) == 15
    assert types == [item.widget_type for item in WIDGET_CATALOG]


def test_workspace_layout_crud_preserve_and_reset(tmp_path: Path) -> None:
    client, _sf = _make_app(tmp_path)
    layout = _sample_layout()
    created = client.post(
        "/api/v1/workspaces",
        json={"name": "Scalp OS", "view_type": "trading", "layout_version": 1, "layout": layout},
    )
    assert created.status_code == 201
    ws = created.json()
    ws_id = ws["id"]
    assert ws["layout_version"] == 1
    assert ws["layout"]["widgets"]["chart-1"]["ticker"] == "SBER"

    # Metadata-only PUT preserves existing layout_version and layout.
    renamed = client.put(f"/api/v1/workspaces/{ws_id}", json={"name": "Scalp Pro"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Scalp Pro"
    assert renamed.json()["layout_version"] == 1
    assert renamed.json()["layout"]["widgets"]["dom-1"]["widget_type"] == "dom_pro"

    # PATCH updates modular layout.
    layout["widgets"]["dom-1"]["link_group"] = "green"
    patched = client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"layout_version": 1, "layout": layout},
    )
    assert patched.status_code == 200
    assert patched.json()["layout"]["widgets"]["dom-1"]["link_group"] == "green"

    # Reset clears modular layout back to layout_version=0, layout=None.
    reset = client.post(f"/api/v1/workspaces/{ws_id}/reset-layout")
    assert reset.status_code == 200
    assert reset.json()["layout_version"] == 0
    assert reset.json()["layout"] is None


def test_workspace_layout_validation_rejects_bad_inputs_with_422(tmp_path: Path) -> None:
    client, _sf = _make_app(tmp_path)
    ws_id = client.get("/api/v1/workspaces").json()["workspaces"][0]["id"]

    # Unknown widget_type
    bad_type = _sample_layout()
    bad_type["widgets"]["chart-1"]["widget_type"] = "evil_iframe"
    assert client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": bad_type}).status_code == 422

    # Invalid link_group
    bad_link = _sample_layout()
    bad_link["widgets"]["chart-1"]["link_group"] = "purple"
    assert client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": bad_link}).status_code == 422

    # > 24 widgets
    too_many = {
        "schema_version": 1,
        "widgets": {
            f"w-{i}": {"instance_id": f"w-{i}", "widget_type": "chart"}
            for i in range(MAX_WORKSPACE_WIDGETS + 1)
        },
        "grid": {},
    }
    assert client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": too_many}).status_code == 422

    # Mismatched instance_id key
    mismatch = _sample_layout()
    mismatch["widgets"]["wrong-key"] = mismatch["widgets"].pop("chart-1")
    assert client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": mismatch}).status_code == 422

    # Secret key inside grid
    secret_grid = _sample_layout()
    secret_grid["grid"]["api_token"] = "t.super_secret"
    assert (
        client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": secret_grid}).status_code == 422
    )

    # Widget params nesting depth > 12 stays rejected
    deep_widget_params: dict[str, Any] = {"leaf": 1}
    for _ in range(13):
        deep_widget_params = {"child": deep_widget_params}
    too_deep_widget = _sample_layout()
    too_deep_widget["widgets"]["chart-1"]["params"] = deep_widget_params
    assert (
        client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": too_deep_widget}).status_code
        == 422
    )

    # Realistic Dockview v4 grid nesting depth (16) is allowed
    dockview_nested: dict[str, Any] = {"leaf": 1}
    for _ in range(15):
        dockview_nested = {"child": dockview_nested}
    realistic_grid = _sample_layout()
    realistic_grid["grid"] = dockview_nested
    assert (
        client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": realistic_grid}).status_code
        == 200
    )

    # Pathological grid nesting depth > 24 is rejected
    deep: dict[str, Any] = {"leaf": 1}
    for _ in range(25):
        deep = {"child": deep}
    too_deep = _sample_layout()
    too_deep["grid"] = deep
    assert client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": too_deep}).status_code == 422

    # Serialized JSON > 256 KiB
    oversized = _sample_layout()
    oversized["grid"]["blob"] = "x" * (270 * 1024)
    assert (
        client.patch(f"/api/v1/workspaces/{ws_id}", json={"layout": oversized}).status_code == 422
    )


def test_config_bundle_v1_layout_roundtrip_and_legacy_compat(tmp_path: Path) -> None:
    client, _sf = _make_app(tmp_path)
    layout = _sample_layout()
    created = client.post(
        "/api/v1/workspaces",
        json={"name": "Portable OS", "view_type": "trading", "layout_version": 1, "layout": layout},
    )
    assert created.status_code == 201
    ws_id = created.json()["id"]

    exported = client.get("/api/v1/config/export")
    assert exported.status_code == 200
    bundle = exported.json()
    matched = [w for w in bundle["workspaces"] if w["id"] == ws_id]
    assert len(matched) == 1
    assert matched[0]["layout_version"] == 1
    assert matched[0]["layout"]["widgets"]["chart-1"]["widget_type"] == "chart"

    # Reset workspace, then dry-run + apply import restores layout atomically.
    client.post(f"/api/v1/workspaces/{ws_id}/reset-layout")
    dry = client.post(
        "/api/v1/config/import",
        json={"mode": "merge", "dry_run": True, "bundle": bundle},
    )
    assert dry.status_code == 200
    applied = client.post(
        "/api/v1/config/import",
        json={"mode": "merge", "dry_run": False, "bundle": bundle},
    )
    assert applied.status_code == 200
    ws_list = client.get("/api/v1/workspaces").json()["workspaces"]
    restored = next(w for w in ws_list if w["id"] == ws_id)
    assert restored["layout_version"] == 1
    assert restored["layout"]["widgets"]["chart-1"]["link_group"] == "blue"

    # Backwards compatibility: old bundle without layout_version still imports cleanly.
    legacy_bundle = {
        "schema_version": 1,
        "exported_at": datetime(2026, 12, 26, 10, 0, tzinfo=UTC).isoformat(),
        "modules": [],
        "workspaces": [
            {
                "id": "ws_legacy_old",
                "name": "Legacy",
                "description": "",
                "view_type": "trading",
                "layout": {"view_type": "trading"},
                "is_default": False,
                "sort_order": 99,
            }
        ],
        "indicator_presets": [],
        "notifications": bundle["notifications"],
        "hotkeys": dict(HOTKEY_DEFAULTS),
    }
    res_legacy = client.post(
        "/api/v1/config/import",
        json={"mode": "merge", "dry_run": False, "bundle": legacy_bundle},
    )
    assert res_legacy.status_code == 200

    # Invalid widget_type in import bundle rejected with HTTP 422.
    bad_bundle = dict(bundle)
    bad_bundle["workspaces"] = [dict(w) for w in bundle["workspaces"]]
    bad_ws = next(w for w in bad_bundle["workspaces"] if w["id"] == ws_id)
    bad_ws["layout"] = _sample_layout()
    bad_ws["layout"]["widgets"]["chart-1"]["widget_type"] = "bad_widget"
    bad_res = client.post(
        "/api/v1/config/import",
        json={"mode": "merge", "dry_run": True, "bundle": bad_bundle},
    )
    assert bad_res.status_code == 422
