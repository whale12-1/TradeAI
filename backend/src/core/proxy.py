"""Outbound HTTP/HTTPS/SOCKS5 proxy helpers shared by all strict-TLS clients (Stage 22-2A).

Invariants:

- Proxy credentials are carried only in :class:`ProxyEndpoint` (built from the
  DPAPI/keyring vault at request time) and are never logged, persisted, or
  serialized; :attr:`ProxyEndpoint.redacted_url` is the only safe rendering.
- Loopback targets (``127.0.0.0/8``, ``localhost``, ``::1``) and ``no_proxy``
  matches always bypass the external proxy.
- ``socks5`` requires the optional ``socksio`` package; when it is missing the
  resolver fails closed with :class:`ProxyConfigurationError` instead of
  silently falling back to a direct connection.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.util import find_spec
from typing import Any, Final

from src.core.tls import create_ssl_context

logger = logging.getLogger(__name__)

PROXY_SCHEMES: Final[tuple[str, ...]] = ("http", "https", "socks5")
LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "localhost.localdomain"})


class ProxyConfigurationError(RuntimeError):
    """Raised when the configured proxy cannot be used (fail-closed, never direct)."""


@dataclass(frozen=True)
class ProxyEndpoint:
    """Resolved proxy endpoint; credentials live only in memory."""

    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None
    no_proxy: tuple[str, ...] = ()

    @property
    def has_credentials(self) -> bool:
        return bool(self.username)

    @property
    def redacted_url(self) -> str:
        """Safe proxy URL without credentials (for logs, errors and diagnostics)."""
        return f"{self.scheme}://{self.host}:{self.port}"

    @property
    def url(self) -> str:
        """Proxy URL including URL-encoded credentials when configured."""
        if not self.username:
            return self.redacted_url
        user = urllib.parse.quote(self.username, safe="")
        if self.password:
            secret = urllib.parse.quote(self.password, safe="")
            return f"{self.scheme}://{user}:{secret}@{self.host}:{self.port}"
        return f"{self.scheme}://{user}@{self.host}:{self.port}"

    def __repr__(self) -> str:
        return f"ProxyEndpoint(scheme={self.scheme!r}, host={self.host!r}, port={self.port!r})"

    __str__ = __repr__


def socksio_available() -> bool:
    """Return True when the optional ``socksio`` dependency enables SOCKS5 in httpx."""
    try:
        return find_spec("socksio") is not None
    except (ImportError, ValueError):
        return False


def is_loopback_host(host: str) -> bool:
    """Return True for ``localhost``, ``127.0.0.0/8`` and ``::1`` style loopback hosts."""
    clean = (host or "").strip().strip("[]").lower()
    if not clean:
        return False
    if clean in LOOPBACK_HOSTS or clean.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(clean)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        return bool(mapped.is_loopback)
    return bool(address.is_loopback)


def url_host(url: str) -> str:
    """Extract the hostname from a URL (empty string when unparsable)."""
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return ""
    return (parsed.hostname or "").strip().lower()


def proxy_bypassed(host: str, no_proxy: Iterable[str]) -> bool:
    """Return True when ``host`` matches the ``no_proxy`` bypass list."""
    clean = (host or "").strip().strip("[]").lower()
    if not clean:
        return True
    for raw in no_proxy:
        entry = raw.strip().strip("[]").lower()
        if not entry:
            continue
        if entry == "*":
            return True
        candidate = entry.lstrip(".")
        if clean == candidate or clean.endswith(f".{candidate}"):
            return True
    return False


def proxy_kwargs_for_url(url: str, endpoint: ProxyEndpoint | None) -> dict[str, Any]:
    """Return ``httpx`` client kwargs (``{"proxy": ...}``) for an outbound URL.

    Loopback targets and ``no_proxy`` matches are always bypassed. A ``socks5``
    endpoint without ``socksio`` fails closed.
    """
    if endpoint is None:
        return {}
    host = url_host(url)
    if is_loopback_host(host):
        return {}
    if proxy_bypassed(host, endpoint.no_proxy):
        return {}
    if endpoint.scheme == "socks5" and not socksio_available():
        raise ProxyConfigurationError(
            "SOCKS5 proxy requires the optional 'socksio' package which is not installed; "
            "install socksio or switch to an HTTP/HTTPS proxy."
        )
    return {"proxy": endpoint.url}


def websocket_proxy_kwargs(url: str, endpoint: ProxyEndpoint | None) -> dict[str, Any]:
    """Return ``websockets`` asyncio-client proxy kwargs for a ``wss://`` URL.

    The returned dict always carries an explicit ``proxy`` key so environment
    proxy discovery (``websockets`` default ``proxy=True``) can never leak in:
    ``None`` disables the proxy for loopback / ``no_proxy`` targets and when no
    external proxy is configured. ``https://`` proxies receive a strict TLS
    ``proxy_ssl`` context via :func:`create_ssl_context`. ``socks5`` needs the
    optional ``python_socks`` package for ``websockets`` and fails closed.
    """
    if endpoint is None:
        return {"proxy": None}
    kwargs = proxy_kwargs_for_url(url, endpoint)
    proxy_url = kwargs.get("proxy")
    if not proxy_url:
        return {"proxy": None}
    if endpoint.scheme == "socks5":
        if find_spec("python_socks") is None:
            raise ProxyConfigurationError(
                "SOCKS5 proxy for WebSocket streams requires the optional 'python_socks' "
                "package; install python-socks or switch to an HTTP/HTTPS proxy."
            )
        return {"proxy": proxy_url}
    if endpoint.scheme == "https":
        return {"proxy": proxy_url, "proxy_ssl": create_ssl_context()}
    return {"proxy": proxy_url}


_ProxyProvider = Callable[[], ProxyEndpoint | None]
_provider_lock = threading.Lock()
_provider: _ProxyProvider | None = None


def set_proxy_endpoint_provider(provider: _ProxyProvider | None) -> None:
    """Bind the process-wide provider that resolves the active proxy endpoint."""
    global _provider
    with _provider_lock:
        _provider = provider


def clear_proxy_endpoint_provider() -> None:
    """Remove the process-wide proxy provider (used by tests)."""
    set_proxy_endpoint_provider(None)


def outbound_proxy_kwargs(url: str) -> dict[str, Any]:
    """Return proxy kwargs for an outbound request using the active configuration.

    Provider failures are logged (redacted) and treated as "no proxy", except
    :class:`ProxyConfigurationError`, which always fails closed.
    """
    with _provider_lock:
        provider = _provider
    if provider is None:
        return {}
    try:
        endpoint = provider()
    except ProxyConfigurationError:
        raise
    except Exception as exc:  # noqa: BLE001 - never break outbound I/O on settings errors
        logger.warning(
            "Proxy settings unavailable; request continues without proxy (%s)",
            type(exc).__name__,
        )
        return {}
    return proxy_kwargs_for_url(url, endpoint)


def outbound_websocket_proxy_kwargs(url: str) -> dict[str, Any]:
    """Return ``websockets`` proxy kwargs for an outbound ``wss://`` URL.

    Mirrors :func:`outbound_proxy_kwargs` (same provider, loopback bypass and
    fail-closed :class:`ProxyConfigurationError`), always returning an explicit
    ``proxy`` key so unconfigured environments stay direct-only.
    """
    with _provider_lock:
        provider = _provider
    if provider is None:
        return {"proxy": None}
    try:
        endpoint = provider()
    except ProxyConfigurationError:
        raise
    except Exception as exc:  # noqa: BLE001 - never break outbound I/O on settings errors
        logger.warning(
            "Proxy settings unavailable; stream continues without proxy (%s)",
            type(exc).__name__,
        )
        return {"proxy": None}
    return websocket_proxy_kwargs(url, endpoint)
