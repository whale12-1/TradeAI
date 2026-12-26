"""Stage 25C FastAPI router exposing the loopback-only dual-era read-only MCP endpoint."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response

from src.api.auth import is_loopback_host
from src.mcp.server import McpReadOnlyServer

_ALLOWED_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_allowed_origin(origin: str) -> bool:
    clean = origin.strip().lower()
    if not clean or clean == "null":
        return False
    if clean in {"tauri://localhost", "https://tauri.localhost"}:
        return True
    try:
        parsed = urlparse(clean)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in _ALLOWED_ORIGIN_HOSTS


def create_mcp_router(mcp_server: McpReadOnlyServer) -> APIRouter:
    router = APIRouter(prefix="/api/v1/mcp", tags=["mcp-readonly"])

    def _require_loopback_and_origin(request: Request) -> None:
        client_host = request.client.host if request.client else None
        if not is_loopback_host(client_host):
            raise HTTPException(
                status_code=403,
                detail="MCP-сервер доступен исключительно с loopback-адреса.",
            )
        origin = request.headers.get("origin")
        if origin is not None and not _is_allowed_origin(origin):
            raise HTTPException(
                status_code=403,
                detail="Запрещённый заголовок Origin для локального MCP-сервера.",
            )

    @router.get("/info")
    async def mcp_info(request: Request) -> dict[str, Any]:
        _require_loopback_and_origin(request)
        return mcp_server.info_payload()

    @router.post("")
    async def mcp_rpc(request: Request, body: dict[str, Any]) -> Any:
        _require_loopback_and_origin(request)
        reply = await mcp_server.handle_rpc(body, request_headers=dict(request.headers))
        if reply is None:
            return Response(status_code=202)
        return reply

    return router
