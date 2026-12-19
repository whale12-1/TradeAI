"""Session-token authentication middleware and WebSocket auth guard."""

from __future__ import annotations

import hmac
import logging

from fastapi import Request, WebSocket
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

logger = logging.getLogger(__name__)

SESSION_TOKEN_HEADER = "X-Session-Token"
EXEMPT_PATHS = frozenset({"/api/v1/health"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def is_loopback_host(host: str | None) -> bool:
    """Return True if the peer host is a local loopback address."""
    if not host:
        return False
    return host.lower() in _LOOPBACK_HOSTS


def verify_token_match(provided: str | None, expected: str) -> bool:
    """Constant-time comparison for local session tokens."""
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class SessionAuthMiddleware(BaseHTTPMiddleware):
    """Enforce ``X-Session-Token`` on ``/api/v1/*`` except ``/api/v1/health``."""

    def __init__(self, app: ASGIApp, *, session_token: str | None) -> None:
        super().__init__(app)
        clean = session_token.strip() if session_token else ""
        self._session_token: str | None = clean or None

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or path in EXEMPT_PATHS or not path.startswith("/api/"):
            return await call_next(request)

        if self._session_token is not None:
            provided = request.headers.get(SESSION_TOKEN_HEADER)
            if not verify_token_match(provided, self._session_token):
                return JSONResponse(
                    status_code=401,
                    content={
                        "detail": "Недействительный или отсутствующий заголовок X-Session-Token."
                    },
                )
            return await call_next(request)

        # Dev mode without session token: restrict strictly to loopback peers.
        client_host = request.client.host if request.client else None
        if not is_loopback_host(client_host):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "В dev-режиме без токена сессии разрешены только loopback-запросы."
                },
            )
        return await call_next(request)


def verify_websocket_auth(websocket: WebSocket, session_token: str | None) -> bool:
    """Validate ``?token=`` query param or ``X-Session-Token`` header for WebSockets."""
    clean = session_token.strip() if session_token else ""
    if clean:
        provided = websocket.query_params.get("token") or websocket.headers.get(
            SESSION_TOKEN_HEADER
        )
        return verify_token_match(provided, clean)

    client_host = websocket.client.host if websocket.client else None
    return is_loopback_host(client_host)
