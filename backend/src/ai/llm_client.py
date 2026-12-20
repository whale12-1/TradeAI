"""Shared minimal OpenAI-compatible single-shot chat helper with hard timeout."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from src.core.logging import redact_secrets
from src.core.tls import create_ssl_context

logger = logging.getLogger(__name__)


def has_inference_target(model_hub: Any | None) -> bool:
    """Return True when ModelHub exposes a usable OpenAI-compatible target."""
    if model_hub is None:
        return False
    try:
        target = model_hub.get_inference_target()
    except Exception:  # noqa: BLE001
        return False
    return bool(
        target is not None and getattr(target, "base_url", "") and getattr(target, "model", "")
    )


async def chat_once(
    model_hub: Any | None,
    system_prompt: str,
    user_prompt: str,
    *,
    timeout: float = 6.0,
    temperature: float = 0.2,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str] | None:
    """Run one chat completion; return ``(content, provider)`` or ``None`` on any failure."""
    if model_hub is None or not has_inference_target(model_hub):
        return None
    target = model_hub.get_inference_target()
    base_url = str(getattr(target, "base_url", "")).rstrip("/")
    model = str(getattr(target, "model", ""))
    provider = str(getattr(target, "provider", "llm"))
    api_key = getattr(target, "api_key", None)
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
    }
    try:
        client_kwargs: dict[str, Any] = {"timeout": timeout}
        if transport is not None:
            client_kwargs["transport"] = transport
        elif base_url.startswith("https://"):
            client_kwargs["verify"] = create_ssl_context()
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            body = resp.json()
        choice = (body.get("choices") or [{}])[0]
        content = str((choice.get("message") or {}).get("content") or "").strip()
        if not content:
            return None
        return redact_secrets(content), provider
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM call failed, deterministic fallback used: %s", redact_secrets(str(exc)))
        return None
