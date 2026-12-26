"""Sanitized diagnostic ZIP bundle builder (Stage 22-2A).

The archive is built entirely in memory and is strictly bounded (``<= 5 MiB``).
It contains exactly three entries:

- ``manifest.json`` — app/stage metadata, platform, key package versions,
  broker mode, transport telemetry, hardware summary, module states, proxy
  summary (never credentials) and SQLite table row counts only.
- ``config_sanitized.json`` — Stage 21C-1 non-secret config export.
- ``logs_tail.txt`` — bounded, redacted recent backend log lines.

Secrets, DPAPI values, tokens, proxy credentials, account ids, balances,
positions, orders, trades, ``.env``, ``.db`` and ``.parquet`` files are never
included; every text entry passes a final :func:`redact_secrets` scrub pass.
"""

from __future__ import annotations

import io
import json
import logging
import platform
import sys
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import metadata
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.core.logging import get_log_tail, redact_secrets

logger = logging.getLogger(__name__)

MAX_BUNDLE_BYTES = 5 * 1024 * 1024
MAX_LOG_LINES = 1000
BUNDLE_ENTRIES: tuple[str, ...] = (
    "manifest.json",
    "config_sanitized.json",
    "logs_tail.txt",
)
_FORBIDDEN_SUFFIXES: tuple[str, ...] = (".db", ".sqlite", ".sqlite3", ".parquet", ".env")
_KEY_PACKAGES: tuple[str, ...] = (
    "fastapi",
    "uvicorn",
    "sqlalchemy",
    "duckdb",
    "pyarrow",
    "httpx",
    "pydantic",
    "pydantic-settings",
    "keyring",
    "numpy",
    "psutil",
    "torch",
    "truststore",
    "catboost",
    "websockets",
)
_HARDWARE_KEYS: tuple[str, ...] = (
    "os_name",
    "cpu_model",
    "physical_cores",
    "logical_cores",
    "ram_total_gb",
    "ram_used_gb",
    "ram_free_gb",
    "ram_percent",
    "process_rss_mb",
    "torch_version",
    "cuda_available",
    "recommended_llm_slot",
    "ml_device_policy",
)


def scrub_diagnostic_text(value: str) -> str:
    """Redact secrets/proxy credentials from one diagnostics text entry."""
    cleaned = redact_secrets(value)
    recheck = redact_secrets(cleaned)
    if recheck != cleaned:
        cleaned = recheck
    return cleaned


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_diagnostic_text(value)
    if isinstance(value, dict):
        return {str(key): _sanitize_value(child) for key, child in value.items()}
    if isinstance(value, list | tuple):
        return [_sanitize_value(child) for child in value]
    return value


def _package_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in _KEY_PACKAGES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
        except Exception as exc:  # noqa: BLE001 - metadata must never break export
            logger.debug("Package metadata lookup failed for %s (%s)", name, type(exc).__name__)
            versions[name] = None
    return versions


class DiagnosticsBundleService:
    """Assembles the sanitized in-memory diagnostics ZIP archive."""

    def __init__(
        self,
        *,
        engine: Engine,
        preferences_service: Any,
        broker_mode_provider: Callable[[], str],
        transport_provider: Callable[[], dict[str, Any]],
        hardware_provider: Callable[[], dict[str, Any]],
        module_states_provider: Callable[[], list[dict[str, Any]]],
        proxy_summary_provider: Callable[[], dict[str, Any]] | None = None,
        log_tail_provider: Callable[[int], list[str]] = get_log_tail,
        app_version: str = "0.1.0",
        stage: str = "22-2A",
        now_utc: Callable[[], datetime] | None = None,
        max_bundle_bytes: int = MAX_BUNDLE_BYTES,
    ) -> None:
        self._engine = engine
        self._preferences_service = preferences_service
        self._broker_mode_provider = broker_mode_provider
        self._transport_provider = transport_provider
        self._hardware_provider = hardware_provider
        self._module_states_provider = module_states_provider
        self._proxy_summary_provider = proxy_summary_provider
        self._log_tail_provider = log_tail_provider
        self._app_version = app_version
        self._stage = stage
        self._now_utc = now_utc
        self._max_bundle_bytes = max(1024, int(max_bundle_bytes))

    def _now(self) -> datetime:
        if self._now_utc is not None:
            return self._now_utc()
        return datetime.now(tz=UTC)

    # -- section builders ------------------------------------------------
    def _table_row_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        inspector = sa_inspect(self._engine)
        with self._engine.connect() as conn:
            for table in sorted(inspector.get_table_names()):
                if not table.replace("_", "").isalnum():
                    continue
                try:
                    row = conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar()
                except Exception as exc:  # noqa: BLE001 - one bad table must not break export
                    logger.debug(
                        "Diagnostics row count skipped for %s (%s)", table, type(exc).__name__
                    )
                    continue
                counts[table] = int(row or 0)
        return counts

    def _hardware_summary(self) -> dict[str, Any]:
        try:
            raw = self._hardware_provider()
        except Exception as exc:  # noqa: BLE001 - telemetry is best-effort
            logger.debug("Diagnostics hardware summary failed (%s)", type(exc).__name__)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {key: raw.get(key) for key in _HARDWARE_KEYS if key in raw}

    def _module_states(self) -> list[dict[str, Any]]:
        try:
            states = self._module_states_provider()
        except Exception as exc:  # noqa: BLE001 - module registry is best-effort
            logger.debug("Diagnostics module states failed (%s)", type(exc).__name__)
            return []
        return [dict(item) for item in states]

    def _proxy_summary(self) -> dict[str, Any]:
        if self._proxy_summary_provider is None:
            return {}
        try:
            summary = self._proxy_summary_provider()
        except Exception as exc:  # noqa: BLE001 - proxy summary is best-effort
            logger.debug("Diagnostics proxy summary failed (%s)", type(exc).__name__)
            return {}
        return dict(summary) if isinstance(summary, dict) else {}

    def _transport_summary(self) -> dict[str, Any]:
        try:
            raw = self._transport_provider()
        except Exception as exc:  # noqa: BLE001 - transport telemetry is best-effort
            logger.debug("Diagnostics transport summary failed (%s)", type(exc).__name__)
            return {}
        return dict(raw) if isinstance(raw, dict) else {}

    def _build_manifest(self, now: datetime) -> dict[str, Any]:
        try:
            broker_mode = str(self._broker_mode_provider())
        except Exception as exc:  # noqa: BLE001 - broker mode probe is best-effort
            logger.debug("Diagnostics broker mode failed (%s)", type(exc).__name__)
            broker_mode = "unknown"
        return {
            "app": {
                "name": "TradeCursor",
                "version": self._app_version,
                "stage": self._stage,
                "generated_at_utc": now.astimezone(UTC).isoformat(),
            },
            "platform": {
                "python_version": sys.version.split()[0],
                "python_implementation": platform.python_implementation(),
                "system": platform.system(),
                "release": platform.release(),
                "machine": platform.machine(),
            },
            "packages": _package_versions(),
            "broker_mode": broker_mode,
            "transport": self._transport_summary(),
            "hardware": self._hardware_summary(),
            "modules": self._module_states(),
            "proxy": self._proxy_summary(),
            "sqlite_table_row_counts": self._table_row_counts(),
            "bundle": {
                "entries": list(BUNDLE_ENTRIES),
                "max_bytes": self._max_bundle_bytes,
                "max_log_lines": MAX_LOG_LINES,
                "excludes": [
                    "secrets",
                    "dpapi_values",
                    "tokens",
                    "proxy_credentials",
                    "account_ids",
                    "balances",
                    "positions",
                    "orders",
                    "trades",
                    ".env",
                    ".db",
                    ".parquet",
                ],
            },
        }

    # -- archive assembly -------------------------------------------------
    def _sanitized_config(self) -> dict[str, Any]:
        bundle = self._preferences_service.export_config()
        raw = bundle.model_dump(mode="json")
        sanitized = _sanitize_value(raw)
        if not isinstance(sanitized, dict):
            raise ValueError("Configuration export is not a JSON object.")
        return sanitized

    def _sanitized_log_lines(self, limit: int) -> list[str]:
        text_lines = self._log_tail_provider(max(1, limit))
        return [scrub_diagnostic_text(line) for line in text_lines][-max(1, limit) :]

    def _scrub_entry(self, name: str, payload: str) -> bytes:
        lowered = name.lower()
        if lowered.endswith(_FORBIDDEN_SUFFIXES) or ".env" in lowered:
            raise ValueError(f"Forbidden diagnostics bundle entry rejected: {name}")
        cleaned = scrub_diagnostic_text(payload)
        if redact_secrets(cleaned) != cleaned:
            cleaned = redact_secrets(cleaned)
        return cleaned.encode("utf-8")

    def _build_zip(
        self,
        manifest: dict[str, Any],
        config: dict[str, Any],
        log_lines: list[str],
    ) -> bytes:
        manifest_text = json.dumps(
            _sanitize_value(manifest), ensure_ascii=False, indent=2, sort_keys=True, default=str
        )
        config_text = json.dumps(
            _sanitize_value(config), ensure_ascii=False, indent=2, sort_keys=True, default=str
        )
        log_text = "\n".join(log_lines)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", self._scrub_entry("manifest.json", manifest_text))
            archive.writestr(
                "config_sanitized.json",
                self._scrub_entry("config_sanitized.json", config_text),
            )
            archive.writestr("logs_tail.txt", self._scrub_entry("logs_tail.txt", log_text))
        return buffer.getvalue()

    def build_bundle(self) -> tuple[bytes, str]:
        """Build the sanitized diagnostics ZIP; returns ``(payload, filename)``."""
        now = self._now()
        manifest = self._build_manifest(now)
        config = self._sanitized_config()
        log_lines = self._sanitized_log_lines(MAX_LOG_LINES)
        payload = self._build_zip(manifest, config, log_lines)
        while len(payload) > self._max_bundle_bytes and log_lines:
            half = len(log_lines) // 2
            log_lines = log_lines[-half:] if half > 0 else []
            payload = self._build_zip(manifest, config, log_lines)
        if len(payload) > self._max_bundle_bytes:
            raise ValueError("Diagnostics bundle exceeds the 5 MiB safety cap.")
        stamp = now.astimezone(UTC).strftime("%Y-%m-%d")
        return payload, f"tradecursor-diagnostics-{stamp}.zip"
