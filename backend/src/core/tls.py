"""Windows system certificate truststore integration for TLS verification."""

from __future__ import annotations

import logging
import os
import ssl
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_configured: bool | None = None
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_RUSSIAN_CA_BUNDLE = _REPO_ROOT / "data" / "certs" / "russian_trusted_ca_bundle.pem"


def _resolve_extra_ca_bundle(extra_ca_file: Path | None = None) -> Path | None:
    if extra_ca_file is not None:
        return extra_ca_file if extra_ca_file.is_file() else None
    env_bundle = os.environ.get("TRADECURSOR_CA_BUNDLE", "").strip()
    if env_bundle:
        candidate = Path(env_bundle)
        if candidate.is_file():
            return candidate
        logger.warning(
            "Configured TRADECURSOR_CA_BUNDLE does not exist (%s); ignoring.",
            env_bundle,
        )
    if _DEFAULT_RUSSIAN_CA_BUNDLE.is_file():
        return _DEFAULT_RUSSIAN_CA_BUNDLE
    return None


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


def create_ssl_context(extra_ca_file: Path | None = None) -> ssl.SSLContext | bool:
    """Return a strict TLS ``SSLContext`` (never disables verification).

    When ``TRADECURSOR_CA_BUNDLE`` or the gitignored project-local
    ``data/certs/russian_trusted_ca_bundle.pem`` is present, builds a standard
    ``CERT_REQUIRED`` + ``check_hostname=True`` context combining ``certifi``
    (or system defaults) with that CA bundle so Russian TLS endpoints
    (T-Invest API, MOEX ISS) verify strictly without modifying the OS store.
    """
    bundle_path = _resolve_extra_ca_bundle(extra_ca_file)
    if bundle_path is not None:
        try:
            import certifi

            cafile = certifi.where()
        except Exception:  # noqa: BLE001
            cafile = None
        ctx = ssl.create_default_context(cafile=cafile)
        ctx.load_verify_locations(cafile=str(bundle_path))
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = True
        return ctx
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Could not create truststore SSLContext (%s); using default cert verification.",
            type(exc).__name__,
        )
        return True
