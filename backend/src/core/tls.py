"""Windows system certificate truststore integration for TLS verification."""

from __future__ import annotations

import logging
import ssl
import threading

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_configured: bool | None = None


def configure_windows_truststore() -> bool:
    """Inject OS trust store into Python ``ssl`` once (idempotent).

    Returns ``True`` if ``truststore.inject_into_ssl()`` succeeded, else ``False``.
    Never disables TLS certificate verification.
    """
    global _configured
    with _lock:
        if _configured is not None:
            return _configured
        try:
            import truststore

            truststore.inject_into_ssl()
            _configured = True
            logger.debug("Configured OS certificate truststore via truststore.")
        except Exception as exc:  # noqa: BLE001
            _configured = False
            logger.warning(
                "Could not enable OS truststore (%s); falling back to default SSL verification.",
                type(exc).__name__,
            )
        return _configured


def create_ssl_context() -> ssl.SSLContext | bool:
    """Return an OS-backed ``SSLContext`` via ``truststore`` when available, else ``True``."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Could not create truststore SSLContext (%s); using default cert verification.",
            type(exc).__name__,
        )
        return True
