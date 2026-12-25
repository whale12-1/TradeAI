"""OS-backed token vault (Windows Credential Manager / DPAPI via keyring)."""

from __future__ import annotations

import logging
from typing import Protocol

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from src.core.logging import redact_secrets
from src.domain.models import BrokerMode

logger = logging.getLogger(__name__)


class VaultError(RuntimeError):
    """Raised when the OS credential store fails to read or write a secret."""


class TokenVault(Protocol):
    """Minimal secret-storage contract for broker API tokens."""

    def set_token(self, key: str, token: str) -> None: ...

    def get_token(self, key: str) -> str | None: ...

    def delete_token(self, key: str) -> None: ...

    def has_token(self, key: str) -> bool: ...


def vault_key_for_mode(mode: BrokerMode) -> str:
    """Return the stable keyring entry key associated with a broker mode."""
    return f"broker:{mode.value}:token"


def vault_key_for_llm_cloud() -> str:
    """Return the stable keyring entry key for the BYOK OpenAI-compatible LLM key."""
    return "llm:cloud:api_key"


def vault_key_for_notification_secret(name: str) -> str:
    """Return a stable keyring entry for Notification Center delivery secrets."""
    clean = name.strip().lower()
    if clean not in {"telegram_token", "webhook_url", "webhook_secret"}:
        raise ValueError("Unknown notification secret key.")
    return f"notifications:{clean}"


def vault_key_for_proxy_credential(part: str) -> str:
    """Return a stable keyring entry for outbound HTTP/SOCKS5 proxy credentials."""
    clean = part.strip().lower()
    if clean not in {"username", "password"}:
        raise ValueError("Unknown proxy credential key.")
    return f"proxy:{clean}"


class KeyringVault:
    """Windows Credential Manager / DPAPI vault backed by ``keyring``."""

    def __init__(self, service_name: str = "TradeCursor") -> None:
        self._service_name = service_name

    @property
    def service_name(self) -> str:
        return self._service_name

    def set_token(self, key: str, token: str) -> None:
        clean = token.strip()
        if not clean:
            raise ValueError("Token must not be empty.")
        try:
            keyring.set_password(self._service_name, key, clean)
        except KeyringError as exc:
            logger.error(
                "Keyring write failed for service=%s key=%s (%s)",
                self._service_name,
                key,
                redact_secrets(type(exc).__name__),
            )
            raise VaultError("Не удалось сохранить токен в защищённом хранилище ОС.") from None

    def get_token(self, key: str) -> str | None:
        try:
            secret = keyring.get_password(self._service_name, key)
        except KeyringError as exc:
            logger.warning(
                "Keyring read failed for service=%s key=%s (%s)",
                self._service_name,
                key,
                redact_secrets(type(exc).__name__),
            )
            return None
        if secret is None:
            return None
        stripped = secret.strip()
        return stripped or None

    def delete_token(self, key: str) -> None:
        try:
            keyring.delete_password(self._service_name, key)
        except PasswordDeleteError:
            return
        except KeyringError as exc:
            logger.warning(
                "Keyring delete failed for service=%s key=%s (%s)",
                self._service_name,
                key,
                redact_secrets(type(exc).__name__),
            )
            raise VaultError("Не удалось удалить токен из защищённого хранилища ОС.") from None

    def has_token(self, key: str) -> bool:
        return self.get_token(key) is not None


class InMemoryVault:
    """Isolated in-memory vault strictly for automated tests."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    def set_token(self, key: str, token: str) -> None:
        clean = token.strip()
        if not clean:
            raise ValueError("Token must not be empty.")
        self._store[key] = clean

    def get_token(self, key: str) -> str | None:
        return self._store.get(key)

    def delete_token(self, key: str) -> None:
        self._store.pop(key, None)

    def has_token(self, key: str) -> bool:
        return key in self._store
