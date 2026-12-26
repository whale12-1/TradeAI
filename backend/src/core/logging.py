"""Structured logging helpers with strict secret redaction."""

from __future__ import annotations

import logging
import re
import threading
from collections import deque

_TOKEN_PATTERNS = (
    re.compile(r"(t\.[A-Za-z0-9_\-]{12,})"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"(X-Session-Token['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"(token=)[^&\s]+", re.IGNORECASE),
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,})"),
    re.compile(r"(api[_-]?key['\"]?\s*[:=]\s*['\"]?)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"(bot\d{6,}:[A-Za-z0-9_-]{20,})", re.IGNORECASE),
    re.compile(
        r"((?:webhook[_-]?(?:secret|url)|telegram[_-]?token)['\"]?\s*[:=]\s*['\"]?)[^\s,'\"]+",
        re.IGNORECASE,
    ),
    # Stage 22-2A: inline credentials inside any URL (proxy `user:pass@host` or `user@host`).
    re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)[^/\s@]+@"),
    # Stage 22-2A: keyed password / credential pairs in logs or JSON fragments.
    # The lookbehind keeps explicit presence flags such as ``has_credentials`` intact.
    re.compile(
        r"(?<![\w-])((?:(?:proxy[_-]?)?pass(?:word|wd)?|credentials?)['\"]?\s*[:=]\s*['\"]?)"
        r"[^\s,'\"}]+",
        re.IGNORECASE,
    ),
)


def redact_secrets(text: str) -> str:
    """Mask T-Invest tokens, LLM API keys, bearer headers, and session tokens in free text."""
    result = text
    result = _TOKEN_PATTERNS[0].sub("[REDACTED_TINVEST_TOKEN]", result)
    result = _TOKEN_PATTERNS[1].sub(r"\1[REDACTED]", result)
    result = _TOKEN_PATTERNS[2].sub(r"\1[REDACTED]", result)
    result = _TOKEN_PATTERNS[3].sub(r"\1[REDACTED]", result)
    result = _TOKEN_PATTERNS[4].sub("[REDACTED_API_KEY]", result)
    result = _TOKEN_PATTERNS[5].sub(r"\1[REDACTED]", result)
    result = _TOKEN_PATTERNS[6].sub("[REDACTED_TELEGRAM_TOKEN]", result)
    result = _TOKEN_PATTERNS[7].sub(r"\1[REDACTED]", result)
    result = _TOKEN_PATTERNS[8].sub(r"\1[REDACTED]@", result)
    result = _TOKEN_PATTERNS[9].sub(r"\1[REDACTED]", result)
    return result


def mask_token(token: str | None) -> str:
    """Return a safe display preview like `t.ab…yz` or empty marker."""
    if not token:
        return "не задан"
    clean = token.strip()
    if len(clean) <= 8:
        return "***"
    return f"{clean[:4]}…{clean[-4:]}"


class RingLogHandler(logging.Handler):
    """Bounded in-memory log ring used by the sanitized diagnostics bundle."""

    def __init__(self, max_lines: int = 2000, max_line_chars: int = 8192) -> None:
        super().__init__()
        self._buffer: deque[str] = deque(maxlen=max(1, int(max_lines)))
        self._max_line_chars = max(128, int(max_line_chars))
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:  # noqa: BLE001 - logging must never crash the app
            return
        sanitized = redact_secrets(line)
        if len(sanitized) > self._max_line_chars:
            sanitized = f"{sanitized[: self._max_line_chars]}…[truncated]"
        with self._lock:
            self._buffer.append(sanitized)

    def tail(self, limit: int = 1000) -> list[str]:
        with self._lock:
            lines = list(self._buffer)
        eff = max(1, int(limit))
        return lines[-eff:]

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()


_RING_HANDLER: RingLogHandler | None = None
_RING_HANDLER_LOCK = threading.Lock()
_RING_FORMATTER = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")


def get_ring_log_handler() -> RingLogHandler:
    """Return the process-wide bounded ring handler, creating it on first use."""
    global _RING_HANDLER
    with _RING_HANDLER_LOCK:
        if _RING_HANDLER is None:
            handler = RingLogHandler()
            handler.setFormatter(_RING_FORMATTER)
            handler.addFilter(SecretRedactingFilter())
            _RING_HANDLER = handler
        return _RING_HANDLER


def get_log_tail(limit: int = 1000) -> list[str]:
    """Return the most recent bounded, already-redacted backend log lines."""
    return [redact_secrets(line) for line in get_ring_log_handler().tail(limit)]


def reset_log_ring() -> None:
    """Clear the in-memory log ring (used by deterministic tests)."""
    get_ring_log_handler().clear()


class SecretRedactingFilter(logging.Filter):
    """Logging filter that strips secrets from formatted log records and tracebacks."""

    _exc_formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:  # noqa: BLE001
            rendered = str(record.msg)
        redacted = redact_secrets(rendered)
        if redacted != rendered or isinstance(record.msg, str):
            record.msg = redacted
            record.args = None
        if record.exc_info:
            try:
                formatted_exc = self._exc_formatter.formatException(record.exc_info)
            except Exception:  # noqa: BLE001
                formatted_exc = ""
            record.exc_text = redact_secrets(formatted_exc)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_secrets(record.stack_info)
        return True


def configure_logging(level: int = logging.INFO) -> None:
    """Configure root logger with secret redaction filter attached."""
    root = logging.getLogger()
    if not root.handlers:
        handler: logging.Handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        root.addHandler(handler)
    root.setLevel(level)
    redactor = SecretRedactingFilter()
    for existing in root.handlers:
        if not any(isinstance(f, SecretRedactingFilter) for f in existing.filters):
            existing.addFilter(redactor)
    ring = get_ring_log_handler()
    if ring not in root.handlers:
        root.addHandler(ring)
