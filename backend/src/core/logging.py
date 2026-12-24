"""Structured logging helpers with strict secret redaction."""

from __future__ import annotations

import logging
import re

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
    return result


def mask_token(token: str | None) -> str:
    """Return a safe display preview like `t.ab…yz` or empty marker."""
    if not token:
        return "не задан"
    clean = token.strip()
    if len(clean) <= 8:
        return "***"
    return f"{clean[:4]}…{clean[-4:]}"


class SecretRedactingFilter(logging.Filter):
    """Logging filter that strips secrets from formatted log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:  # noqa: BLE001
            rendered = str(record.msg)
        redacted = redact_secrets(rendered)
        if redacted != rendered or isinstance(record.msg, str):
            record.msg = redacted
            record.args = None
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
