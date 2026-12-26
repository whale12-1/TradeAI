"""Stage 25C thin loopback-only `stdio` MCP bridge for Claude Desktop / Cursor.

Usage:
    uv run python -m src.mcp.stdio_bridge [--port 8765]

Reads newline-delimited JSON-RPC from stdin, forwards strictly to
``http://127.0.0.1:<port>/api/v1/mcp`` with ``X-Session-Token`` from
``TRADECURSOR_SESSION_TOKEN``, writes ONLY valid JSON-RPC lines to stdout,
and logs all diagnostics strictly to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import TextIO
from urllib.parse import urlparse

import httpx

from src.core.logging import redact_secrets


def _validate_loopback_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in {"127.0.0.1", "localhost"}:
        raise ValueError(
            "stdio_bridge разрешён только для loopback-адреса http://127.0.0.1:<port>."
        )
    return base_url.rstrip("/")


def run_stdio_bridge(
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    *,
    base_url: str = "http://127.0.0.1:8765",
    session_token: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 30.0,
) -> int:
    """Run the newline-delimited JSON-RPC stdio bridge until stdin EOF."""
    target = _validate_loopback_url(base_url)
    endpoint = f"{target}/api/v1/mcp"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if session_token and session_token.strip():
        headers["X-Session-Token"] = session_token.strip()

    client_kwargs: dict[str, object] = {"timeout": timeout, "trust_env": False}
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:  # type: ignore[arg-type]
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                stdout.flush()
                continue

            req_id = msg.get("id") if isinstance(msg, dict) else None
            try:
                req_headers = dict(headers)
                if isinstance(msg, dict):
                    method = msg.get("method")
                    if isinstance(method, str) and method:
                        req_headers["Mcp-Method"] = method
                    params = msg.get("params")
                    if isinstance(params, dict) and isinstance(params.get("name"), str):
                        req_headers["Mcp-Name"] = params["name"]
                resp = client.post(endpoint, headers=req_headers, json=msg)
                if resp.status_code == 202 or not resp.content:
                    continue
                if resp.status_code >= 400:
                    err_text = redact_secrets(resp.text[:300])
                    stderr.write(f"[tradecursor-mcp-stdio] HTTP {resp.status_code}: {err_text}\n")
                    stderr.flush()
                    if req_id is not None:
                        err_obj = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32000,
                                "message": f"HTTP {resp.status_code}: {err_text}",
                            },
                        }
                        stdout.write(json.dumps(err_obj, ensure_ascii=False) + "\n")
                        stdout.flush()
                    continue
                body = resp.json()
                stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
                stdout.flush()
            except Exception as exc:  # noqa: BLE001
                err_msg = redact_secrets(str(exc)) or type(exc).__name__
                stderr.write(f"[tradecursor-mcp-stdio] error: {err_msg}\n")
                stderr.flush()
                if req_id is not None:
                    err_obj = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32603, "message": err_msg},
                    }
                    stdout.write(json.dumps(err_obj, ensure_ascii=False) + "\n")
                    stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TradeCursor local read-only MCP stdio bridge")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("TRADECURSOR_PORT", "8765")),
        help="Local TradeCursor FastAPI port (loopback 127.0.0.1 only).",
    )
    args = parser.parse_args(argv)
    if args.port < 1 or args.port > 65535:
        sys.stderr.write("[tradecursor-mcp-stdio] invalid port\n")
        return 2
    token = os.environ.get("TRADECURSOR_SESSION_TOKEN")
    return run_stdio_bridge(
        sys.stdin,
        sys.stdout,
        sys.stderr,
        base_url=f"http://127.0.0.1:{args.port}",
        session_token=token,
    )


if __name__ == "__main__":
    raise SystemExit(main())
