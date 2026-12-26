"""Outbound proxy settings (SQLite non-secret + DPAPI credentials) — Stage 22-2A.

Only ``enabled``, ``scheme``, ``host``, ``port`` and ``no_proxy`` are stored in
SQLite. Proxy ``username``/``password`` live exclusively in the OS vault
(Windows Credential Manager / DPAPI via ``keyring``, in-memory in tests) and
are exposed to callers only as the boolean ``has_credentials``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, cast
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.core.proxy import (
    ProxyConfigurationError,
    ProxyEndpoint,
    proxy_kwargs_for_url,
    socksio_available,
)
from src.core.tls import create_ssl_context
from src.core.vault import TokenVault, vault_key_for_proxy_credential
from src.db.sqlite import ProxySettingsRecord, utc_now

logger = logging.getLogger(__name__)

ProxyScheme = Literal["http", "https", "socks5"]
PROXY_TEST_TIMEOUT_SEC = 5.0
_PROXY_SETTINGS_ID = 1
_ENDPOINT_CACHE_TTL_SEC = 5.0
_HOST_PATTERN = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_.\-]{0,251}[A-Za-z0-9_])?$")
_NO_PROXY_PATTERN = re.compile(r"^(?:\*|\.?[A-Za-z0-9_][A-Za-z0-9_.\-:]{0,251})$")


class ProxySettingsView(BaseModel):
    """Non-secret proxy configuration view returned by the API."""

    enabled: bool
    scheme: ProxyScheme
    host: str
    port: int
    no_proxy: list[str]
    has_credentials: bool
    socks5_supported: bool
    proxy_url_redacted: str | None = None


class ProxySettingsUpdate(BaseModel):
    """Write-only update payload; credentials are optional and never read back."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    scheme: ProxyScheme = "http"
    host: str = Field(default="", max_length=255)
    port: int = Field(default=0, ge=0, le=65535)
    no_proxy: list[str] = Field(default_factory=list, max_length=64)
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=512)
    clear_credentials: bool = False


class ProxyTestResult(BaseModel):
    """Bounded strict-TLS proxy connectivity probe result (credentials never echoed)."""

    ok: bool
    latency_ms: int | None = None
    via_proxy: bool
    target_url: str
    proxy_redacted_url: str | None = None
    detail: str
    error_code: str | None = None


def _clean_host(raw: str) -> str:
    host = raw.strip()
    if not host:
        return ""
    if "://" in host or "@" in host or "/" in host or " " in host:
        raise ValueError(
            "Proxy host must be a bare hostname or IP without scheme, path or credentials."
        )
    if not _HOST_PATTERN.fullmatch(host):
        raise ValueError("Proxy host contains unsupported characters.")
    return host.lower()


def clean_no_proxy(entries: list[str]) -> list[str]:
    """Normalize and validate ``no_proxy`` bypass entries."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in entries:
        entry = str(raw).strip().lower()
        if not entry:
            continue
        if not _NO_PROXY_PATTERN.fullmatch(entry):
            raise ValueError(f"Unsupported no_proxy entry: {entry!r}.")
        if entry not in seen:
            seen.add(entry)
            cleaned.append(entry)
    return cleaned


def _load_no_proxy(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str)]


class ProxySettingsService:
    """Persists non-secret proxy settings and resolves the runtime proxy endpoint."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        vault: TokenVault,
        *,
        moex_base_url: str = "https://iss.moex.com/iss",
        probe_url: str | None = None,
        probe_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session_factory = session_factory
        self._vault = vault
        self._probe_url = probe_url or f"{moex_base_url.rstrip('/')}/index.json"
        self._probe_transport = probe_transport
        self._clock = clock
        self._cache: tuple[float, ProxyEndpoint | None] | None = None

    # -- internal --------------------------------------------------------
    def invalidate_cache(self) -> None:
        self._cache = None

    def _load_record(self) -> tuple[bool, str, str, int, list[str]]:
        with self._session_factory() as session:
            row = session.get(ProxySettingsRecord, _PROXY_SETTINGS_ID)
            if row is None:
                return False, "http", "", 0, []
            return (
                bool(row.enabled),
                str(row.scheme or "http"),
                str(row.host or ""),
                int(row.port or 0),
                _load_no_proxy(row.no_proxy_json),
            )

    def _credentials(self) -> tuple[str | None, str | None]:
        username = self._vault.get_token(vault_key_for_proxy_credential("username"))
        password = self._vault.get_token(vault_key_for_proxy_credential("password"))
        return username, password

    def has_credentials(self) -> bool:
        username, _password = self._credentials()
        return bool(username)

    # -- public API ------------------------------------------------------
    def get_endpoint(self) -> ProxyEndpoint | None:
        """Return the active :class:`ProxyEndpoint` (cached briefly) or ``None``."""
        now = time.monotonic()
        cached = self._cache
        if cached is not None and (now - cached[0]) < _ENDPOINT_CACHE_TTL_SEC:
            return cached[1]
        endpoint = self._build_endpoint()
        self._cache = (now, endpoint)
        return endpoint

    def _build_endpoint(self) -> ProxyEndpoint | None:
        enabled, scheme, host, port, no_proxy = self._load_record()
        if not enabled or not host or not (1 <= port <= 65535):
            return None
        if scheme not in ("http", "https", "socks5"):
            logger.warning("Ignoring proxy settings with unsupported scheme.")
            return None
        username, password = self._credentials()
        return ProxyEndpoint(
            scheme=scheme,
            host=host,
            port=port,
            username=username,
            password=password,
            no_proxy=tuple(no_proxy),
        )

    def get_settings(self) -> ProxySettingsView:
        """Return the non-secret proxy configuration view."""
        enabled, scheme, host, port, no_proxy = self._load_record()
        scheme_lit = cast(ProxyScheme, scheme if scheme in ("http", "https", "socks5") else "http")
        endpoint = self.get_endpoint()
        return ProxySettingsView(
            enabled=enabled,
            scheme=scheme_lit,
            host=host,
            port=port,
            no_proxy=no_proxy,
            has_credentials=self.has_credentials(),
            socks5_supported=socksio_available(),
            proxy_url_redacted=endpoint.redacted_url if endpoint is not None else None,
        )

    def update_settings(self, payload: ProxySettingsUpdate) -> ProxySettingsView:
        """Validate and persist proxy settings; secrets go strictly to the vault."""
        host = _clean_host(payload.host)
        no_proxy = clean_no_proxy(payload.no_proxy)
        if payload.enabled:
            if payload.scheme not in ("http", "https", "socks5"):
                raise ValueError("Unsupported proxy scheme.")
            if not host:
                raise ValueError("Proxy host is required when the proxy is enabled.")
            if not (1 <= payload.port <= 65535):
                raise ValueError("Proxy port must be between 1 and 65535 when enabled.")
            if payload.scheme == "socks5" and not socksio_available():
                raise ProxyConfigurationError(
                    "SOCKS5 proxy is unavailable: the optional 'socksio' package is not "
                    "installed. Install socksio or use an HTTP/HTTPS proxy."
                )
        try:
            with self._session_factory() as session:
                row = session.get(ProxySettingsRecord, _PROXY_SETTINGS_ID)
                if row is None:
                    row = ProxySettingsRecord(id=_PROXY_SETTINGS_ID)
                    session.add(row)
                row.enabled = bool(payload.enabled)
                row.scheme = payload.scheme
                row.host = host
                row.port = int(payload.port)
                row.no_proxy_json = json.dumps(no_proxy)
                row.updated_at = self._clock()
                session.commit()
            self._apply_credentials(payload)
        finally:
            self.invalidate_cache()
        return self.get_settings()

    def _apply_credentials(self, payload: ProxySettingsUpdate) -> None:
        username_key = vault_key_for_proxy_credential("username")
        password_key = vault_key_for_proxy_credential("password")
        if payload.clear_credentials:
            self._vault.delete_token(username_key)
            self._vault.delete_token(password_key)
            return
        if payload.username is not None:
            clean_user = payload.username.strip()
            if clean_user:
                self._vault.set_token(username_key, clean_user)
        existing_user = self._vault.get_token(username_key)
        if payload.password is not None and payload.password.strip() and existing_user:
            self._vault.set_token(password_key, payload.password.strip())

    # -- connectivity probe ---------------------------------------------
    def _probe_result(
        self,
        *,
        ok: bool,
        latency_ms: int | None,
        via_proxy: bool,
        proxy_redacted: str | None,
        error_code: str | None,
        detail: str,
        endpoint: ProxyEndpoint | None = None,
    ) -> ProxyTestResult:
        scrubbed = detail
        if endpoint is not None:
            for secret in (endpoint.password, endpoint.username):
                if secret:
                    scrubbed = scrubbed.replace(secret, "[REDACTED]")
                    encoded = quote(secret, safe="")
                    if encoded and encoded != secret:
                        scrubbed = scrubbed.replace(encoded, "[REDACTED]")
        return ProxyTestResult(
            ok=ok,
            latency_ms=latency_ms,
            via_proxy=via_proxy,
            target_url=self._probe_url,
            proxy_redacted_url=proxy_redacted,
            detail=redact_secrets(scrubbed),
            error_code=error_code,
        )

    async def test_connection(self) -> ProxyTestResult:
        """Run a bounded (``<= 5 s``) strict-TLS connectivity probe through the proxy."""
        endpoint = self.get_endpoint()
        proxy_redacted = endpoint.redacted_url if endpoint is not None else None
        try:
            proxy_kwargs = proxy_kwargs_for_url(self._probe_url, endpoint)
        except ProxyConfigurationError as exc:
            return self._probe_result(
                ok=False,
                latency_ms=None,
                via_proxy=False,
                proxy_redacted=proxy_redacted,
                error_code="SOCKS5_UNSUPPORTED",
                detail=str(exc),
            )
        via_proxy = bool(proxy_kwargs)
        client_kwargs: dict[str, Any] = {
            "verify": create_ssl_context(),
            "timeout": httpx.Timeout(PROXY_TEST_TIMEOUT_SEC),
            "follow_redirects": False,
            "trust_env": False,
            "headers": {"User-Agent": "TradeCursor/0.1 (proxy probe)"},
        }
        if self._probe_transport is not None:
            client_kwargs["transport"] = self._probe_transport
        else:
            client_kwargs.update(proxy_kwargs)
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await asyncio.wait_for(
                    client.get(self._probe_url),
                    timeout=PROXY_TEST_TIMEOUT_SEC,
                )
        except (TimeoutError, httpx.TimeoutException):
            return self._probe_result(
                ok=False,
                latency_ms=None,
                via_proxy=via_proxy,
                proxy_redacted=proxy_redacted,
                error_code="TIMEOUT",
                detail=f"Proxy probe timed out after {PROXY_TEST_TIMEOUT_SEC:.0f} s.",
            )
        except ProxyConfigurationError as exc:
            return self._probe_result(
                ok=False,
                latency_ms=None,
                via_proxy=False,
                proxy_redacted=proxy_redacted,
                error_code="SOCKS5_UNSUPPORTED",
                detail=str(exc),
            )
        except httpx.HTTPError as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return self._probe_result(
                ok=False,
                latency_ms=latency_ms,
                via_proxy=via_proxy,
                proxy_redacted=proxy_redacted,
                error_code="CONNECT_ERROR",
                detail=f"{type(exc).__name__}: {exc}",
                endpoint=endpoint,
            )
        except Exception as exc:  # noqa: BLE001 - probe must return a safe result
            logger.warning(
                "Proxy probe failed with unexpected error: %s", redact_secrets(type(exc).__name__)
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            return self._probe_result(
                ok=False,
                latency_ms=latency_ms,
                via_proxy=via_proxy,
                proxy_redacted=proxy_redacted,
                error_code="PROBE_ERROR",
                detail=f"{type(exc).__name__}: {exc}",
                endpoint=endpoint,
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 400:
            return self._probe_result(
                ok=False,
                latency_ms=latency_ms,
                via_proxy=via_proxy,
                proxy_redacted=proxy_redacted,
                error_code=f"HTTP_{response.status_code}",
                detail=f"Probe endpoint returned HTTP {response.status_code}.",
            )
        return self._probe_result(
            ok=True,
            latency_ms=latency_ms,
            via_proxy=via_proxy,
            proxy_redacted=proxy_redacted,
            error_code=None,
            detail="OK",
        )
