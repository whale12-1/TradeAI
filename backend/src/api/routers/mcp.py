"""Stage 24C FastAPI router exposing the loopback-only read-only MCP endpoint."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from src.api.auth import is_loopback_host
from src.mcp.server import McpReadOnlyServer


def create_mcp_router(mcp_server: McpReadOnlyServer) -> APIRouter:
    router = APIRouter(prefix="/api/v1/mcp", tags=["mcp-readonly"])

    def _require_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else None
        if not is_loopback_host(client_host):
            raise HTTPException(
                status_code=403,
                detail="MCP-сервер доступен исключительно с loopback-адреса.",
            )

    @router.get("/info")
    async def mcp_info(request: Request) -> dict[str, Any]:
        _require_loopback(request)
        return mcp_server.info_payload()

    @router.post("")
    async def mcp_rpc(request: Request, body: dict[str, Any]) -> Any:
        _require_loopback(request)
        reply = await mcp_server.handle_rpc(body)
        if reply is None:
            return Response(status_code=202)
        return reply

    return router
