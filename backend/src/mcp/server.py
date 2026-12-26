"""Stage 25C Dual-Era Local Read-Only MCP JSON-RPC 2.0 Server (2026-07-28 + Legacy).

Strictly READ-ONLY allowlist of 13 deterministically sorted tools. Zero order/cancel/settings/secret
tools. Every Decimal is serialized as an exact plain string; all outputs pass ``redact_secrets``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

from src.core.logging import redact_secrets
from src.db.sqlite import RiskAuditEvent, utc_now
from src.domain.backtest import BacktestRequest
from src.domain.models import Timeframe
from src.domain.screener_formula import ScreenerFormulaError, parse_screener_formula
from src.services.chart import IndicatorComputeRequest, IndicatorSpec

logger = logging.getLogger(__name__)

MCP_MODERN_VERSION = "2026-07-28"
MCP_LEGACY_VERSION = "2025-11-25"
MCP_SUPPORTED_VERSIONS: tuple[str, ...] = ("2026-07-28", "2025-11-25", "2025-03-26")
MCP_PROTOCOL_VERSION = MCP_MODERN_VERSION
MCP_SERVER_NAME = "tradecursor-mcp-readonly"
MCP_SERVER_DISPLAY_NAME = "TradeCursor"
MCP_SERVER_VERSION = "2.0.0"

_JSON_SCHEMA_2020_12 = "https://json-schema.org/draft/2020-12/schema"
_META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
_META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"
_RO_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_MUTATING_SUBSTRINGS = (
    "order",
    "place",
    "submit",
    "cancel",
    "execute",
    "approve",
    "flatten",
    "kill",
    "delete",
    "promote",
    "mode",
    "secret",
    "token",
    "proxy",
    "reset",
)

_RAW_TOOL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "get_market_status",
        "description": "Статус транспорта (Push/REST/Paper), сессии MOEX и состояния фида.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 5000, "cacheScope": "private"},
    },
    {
        "name": "search_instruments",
        "description": "Поиск по широкой вселенной MOEX (1 000+ акций, фьючерсов, облигаций).",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "asset_class": {"type": "string", "default": "all"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "required": ["query"],
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 30000, "cacheScope": "private"},
    },
    {
        "name": "search_research_documents",
        "description": "CPU-only BM25 поиск по загруженным PDF/MD/TXT/CSV с номерами страниц.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "doc_ids": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 15000, "cacheScope": "private"},
    },
    {
        "name": "get_candles",
        "description": "OHLCV свечи и опциональные серверные Decimal-индикаторы.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "timeframe": {"type": "string", "default": "1d"},
                "limit": {"type": "integer", "default": 100, "minimum": 1, "maximum": 500},
                "indicators": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["ticker"],
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 15000, "cacheScope": "private"},
    },
    {
        "name": "get_orderbook_microstructure",
        "description": "Стакан, спред, дисбаланс, плотности и лента сделок.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "depth": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
            },
            "required": ["ticker"],
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 3000, "cacheScope": "private"},
    },
    {
        "name": "query_screener",
        "description": "Запрос к скринеру MOEX с опциональной формулой filter_expr.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "asset_class": {"type": "string", "default": "all"},
                "filter_expr": {"type": "string"},
                "sort_by": {"type": "string", "default": "turnover_rub"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 10000, "cacheScope": "private"},
    },
    {
        "name": "get_bonds_analytics",
        "description": "Кривая G-Curve ОФЗ и список облигаций (YTM, дюрация, спред).",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 60000, "cacheScope": "private"},
    },
    {
        "name": "get_options_chain",
        "description": "Доска опционов ROPD и сводка IV Radar.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "underlying": {"type": "string"},
                "expiry": {"type": "string"},
            },
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 30000, "cacheScope": "private"},
    },
    {
        "name": "get_news_radar",
        "description": "Последние дедуплицированные новости и шоковые события.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 30000, "cacheScope": "private"},
    },
    {
        "name": "get_portfolio_readonly",
        "description": "Read-only балансы, позиции и P&L без учётных данных и токенов.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 5000, "cacheScope": "private"},
    },
    {
        "name": "get_trade_journal_summary",
        "description": "KPI объединённого журнала сделок и последние записи.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 200},
            },
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 15000, "cacheScope": "private"},
    },
    {
        "name": "validate_screener_formula",
        "description": "AST dry-run валидатор формулы фильтра скринера (zero eval).",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {"expr": {"type": "string"}},
            "required": ["expr"],
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 60000, "cacheScope": "private"},
    },
    {
        "name": "run_readonly_backtest_summary",
        "description": "Read-only сводка турнира ботов, последнего Walk-Forward или бэктеста.",
        "inputSchema": {
            "$schema": _JSON_SCHEMA_2020_12,
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "strategy_id": {"type": "string"},
            },
        },
        "annotations": dict(_RO_ANNOTATIONS),
        "_meta": {"ttlMs": 30000, "cacheScope": "private"},
    },
]

# Deterministic alphabetical ordering required by modern MCP 2026-07-28.
MCP_TOOL_CATALOG: list[dict[str, Any]] = sorted(_RAW_TOOL_CATALOG, key=lambda t: str(t["name"]))

_TOOL_NAMES = frozenset(item["name"] for item in MCP_TOOL_CATALOG)

MCP_RESOURCES: list[dict[str, str]] = [
    {
        "uri": "tradecursor://market/status",
        "name": "Market Status",
        "mimeType": "application/json",
    },
    {
        "uri": "tradecursor://portfolio/readonly",
        "name": "Portfolio (Read-Only)",
        "mimeType": "application/json",
    },
    {
        "uri": "tradecursor://journal/summary",
        "name": "Trade Journal Summary",
        "mimeType": "application/json",
    },
    {
        "uri": "tradecursor://news/latest",
        "name": "News Radar Latest",
        "mimeType": "application/json",
    },
]

MCP_RESOURCE_TEMPLATES: list[dict[str, str]] = [
    {
        "uriTemplate": "tradecursor://candles/{ticker}/{timeframe}",
        "name": "Ticker Candles",
        "description": "OHLCV свечи и индикаторы для заданного тикера и таймфрейма.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "tradecursor://orderbook/{ticker}",
        "name": "Ticker Orderbook & Microstructure",
        "description": "Глубина стакана, спред и дисбаланс по тикеру.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "tradecursor://screener/{preset_id}",
        "name": "Screener Preset Snapshot",
        "description": "Результат сохранённого пресета фильтра скринера MOEX.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "tradecursor://rules/trader",
        "name": "Trader Rules (.traderules)",
        "description": "Активные пользовательские правила трейдера (Markdown, read-only).",
        "mimeType": "text/markdown",
    },
]

_SERVER_INSTRUCTIONS = (
    "TradeCursor Read-Only MCP Server (AI-to-Money Wall enforced). "
    "All monetary, price, and risk numbers are exact Decimal strings. "
    "Mutating/order/token tools are strictly forbidden. / "
    "Локальный read-only MCP-сервер терминала MOEX TradeCursor. "
    "Все числа возвращаются как точные строки Decimal."
)

_CANDLES_URI_RE = re.compile(r"^tradecursor://candles/([^/]+)/([^/]+)$")
_ORDERBOOK_URI_RE = re.compile(r"^tradecursor://orderbook/([^/]+)$")
_SCREENER_URI_RE = re.compile(r"^tradecursor://screener/([^/]+)$")


def _sanitize_decimals_and_secrets(value: Any) -> Any:
    """Recursively serialize Decimals to exact plain strings and redact secrets."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_decimals_and_secrets(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_sanitize_decimals_and_secrets(item) for item in value]
    if hasattr(value, "model_dump"):
        return _sanitize_decimals_and_secrets(value.model_dump(mode="json"))
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(
    req_id: Any,
    code: int,
    message: str,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": redact_secrets(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _header_get(headers: Mapping[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            clean = str(v).strip()
            return clean or None
    return None


def _modern_meta(*, ttl_ms: int = 15000) -> dict[str, Any]:
    return {
        _META_SERVER_INFO: {
            "name": MCP_SERVER_DISPLAY_NAME,
            "version": MCP_SERVER_VERSION,
        },
        "ttlMs": ttl_ms,
        "cacheScope": "private",
    }


class McpReadOnlyServer:
    """Fail-closed, strictly read-only dual-era MCP JSON-RPC 2.0 server."""

    def __init__(self, app_state: Any) -> None:
        self._state = app_state

    def _list_prompts(self) -> list[dict[str, Any]]:
        pbs = getattr(self._state, "ai_playbooks_service", None)
        if pbs is None:
            return []
        try:
            items = pbs.list_playbooks()
        except Exception as exc:  # noqa: BLE001
            logger.debug("MCP prompts list failed: %s", exc)
            return []
        prompts: list[dict[str, Any]] = []
        for pb in items:
            prompts.append(
                {
                    "name": pb.slug,
                    "title": pb.title,
                    "description": pb.description,
                    "arguments": [
                        {
                            "name": "ticker",
                            "description": "Опциональный тикер MOEX (например SBER).",
                            "required": False,
                        }
                    ],
                }
            )
        prompts.sort(key=lambda p: str(p["name"]))
        return prompts

    def info_payload(self) -> dict[str, Any]:
        prompts = self._list_prompts()
        return {
            "endpoint_path": "/api/v1/mcp",
            "protocol_version": MCP_MODERN_VERSION,
            "protocol_versions": [MCP_MODERN_VERSION, MCP_LEGACY_VERSION],
            "server_name": MCP_SERVER_NAME,
            "server_display_name": MCP_SERVER_DISPLAY_NAME,
            "server_version": MCP_SERVER_VERSION,
            "read_only": True,
            "execution_blocked": True,
            "auth_header": "X-Session-Token",
            "token_placeholder": "<TRADECURSOR_SESSION_TOKEN>",
            "tools_count": len(MCP_TOOL_CATALOG),
            "tools": MCP_TOOL_CATALOG,
            "resources": MCP_RESOURCES,
            "resource_templates": MCP_RESOURCE_TEMPLATES,
            "resource_templates_count": len(MCP_RESOURCE_TEMPLATES),
            "prompts_count": len(prompts),
            "stdio_command": "uv run python -m src.mcp.stdio_bridge",
        }

    def _audit_blocked_tool(self, tool_name: str) -> None:
        sf = getattr(self._state, "session_factory", None)
        if sf is None:
            return
        try:
            with sf() as session:
                session.add(
                    RiskAuditEvent(
                        event_type="ai_to_money_blocked",
                        reason=f"mcp_mutating_tool_blocked:{redact_secrets(tool_name)[:120]}",
                        previous_value="mcp",
                        created_at=utc_now(),
                    )
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to record MCP audit event: %s", exc)

    def _wrap_result(
        self,
        req_id: Any,
        result: dict[str, Any],
        *,
        is_modern: bool,
        ttl_ms: int = 15000,
    ) -> dict[str, Any]:
        if is_modern:
            enriched = dict(result)
            enriched.setdefault("resultType", "complete")
            existing_meta = enriched.get("_meta")
            meta = dict(existing_meta) if isinstance(existing_meta, dict) else {}
            meta.update(_modern_meta(ttl_ms=ttl_ms))
            enriched["_meta"] = meta
            return _rpc_result(req_id, enriched)
        return _rpc_result(req_id, result)

    async def handle_rpc(
        self,
        payload: dict[str, Any],
        *,
        request_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return _rpc_error(
                payload.get("id") if isinstance(payload, dict) else None,
                -32600,
                "Invalid Request",
            )
        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        raw_params = payload.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        # Extract optional per-request protocol version & mirror headers (MCP 2026-07-28).
        raw_params_meta = params.get("_meta")
        params_meta: dict[str, Any] = raw_params_meta if isinstance(raw_params_meta, dict) else {}
        raw_body_meta = payload.get("_meta")
        body_meta: dict[str, Any] = raw_body_meta if isinstance(raw_body_meta, dict) else {}
        meta_version = params_meta.get(_META_PROTOCOL_VERSION) or body_meta.get(
            _META_PROTOCOL_VERSION
        )
        hdr_version = _header_get(request_headers, "MCP-Protocol-Version")
        hdr_method = _header_get(request_headers, "Mcp-Method")
        hdr_name = _header_get(request_headers, "Mcp-Name")

        if hdr_method is not None and hdr_method != method:
            return _rpc_error(
                req_id,
                -32020,
                f"HeaderMismatch: Mcp-Method '{hdr_method}' != '{method}'.",
            )
        if hdr_name is not None and method in {"tools/call", "prompts/get"}:
            body_name = str(params.get("name") or "")
            if hdr_name != body_name:
                return _rpc_error(
                    req_id,
                    -32020,
                    f"HeaderMismatch: Mcp-Name '{hdr_name}' != '{body_name}'.",
                )
        if (
            hdr_version is not None
            and isinstance(meta_version, str)
            and hdr_version != meta_version
        ):
            return _rpc_error(
                req_id,
                -32020,
                f"HeaderMismatch: MCP-Protocol-Version '{hdr_version}' != '{meta_version}'.",
            )

        requested_version: str | None = None
        if isinstance(meta_version, str) and meta_version.strip():
            requested_version = meta_version.strip()
        elif hdr_version is not None:
            requested_version = hdr_version

        if requested_version is not None and requested_version not in MCP_SUPPORTED_VERSIONS:
            return _rpc_error(
                req_id,
                -32022,
                f"UnsupportedProtocolVersion: {requested_version}",
                data={"supported": [MCP_MODERN_VERSION, MCP_LEGACY_VERSION]},
            )

        is_modern = requested_version == MCP_MODERN_VERSION or method == "server/discover"

        if method == "notifications/initialized":
            return None if req_id is None else _rpc_result(req_id, {})
        if method == "ping":
            return _rpc_result(req_id, {})
        if method == "server/discover":
            return _rpc_result(
                req_id,
                {
                    "protocolVersions": [MCP_MODERN_VERSION, MCP_LEGACY_VERSION],
                    "serverInfo": {
                        "name": MCP_SERVER_DISPLAY_NAME,
                        "title": "TradeCursor Read-Only Terminal",
                        "version": MCP_SERVER_VERSION,
                    },
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "instructions": _SERVER_INSTRUCTIONS,
                    "resultType": "complete",
                    "_meta": _modern_meta(ttl_ms=60000),
                },
            )
        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "").strip()
            negotiated = (
                client_proto
                if client_proto in MCP_SUPPORTED_VERSIONS
                else (requested_version or MCP_LEGACY_VERSION)
            )
            return _rpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": MCP_SERVER_NAME,
                        "version": MCP_SERVER_VERSION,
                    },
                    "instructions": _SERVER_INSTRUCTIONS,
                },
            )
        if method == "tools/list":
            return self._wrap_result(
                req_id,
                {"tools": MCP_TOOL_CATALOG},
                is_modern=is_modern,
                ttl_ms=60000,
            )
        if method == "prompts/list":
            return self._wrap_result(
                req_id,
                {"prompts": self._list_prompts()},
                is_modern=is_modern,
                ttl_ms=60000,
            )
        if method == "prompts/get":
            prompt_name = str(params.get("name") or "").strip()
            raw_prompt_args = params.get("arguments")
            prompt_args: dict[str, Any] = (
                raw_prompt_args if isinstance(raw_prompt_args, dict) else {}
            )
            pbs = getattr(self._state, "ai_playbooks_service", None)
            if pbs is None:
                return _rpc_error(req_id, -32602, "Prompts service unavailable.")
            try:
                pb = pbs.get_playbook(prompt_name)
            except ValueError:
                pb = None
            if pb is None:
                return _rpc_error(req_id, -32602, f"Unknown prompt: {prompt_name}")
            ticker = str(prompt_args.get("ticker") or "").strip().upper()
            text = pb.prompt_template
            if ticker:
                text = f"{text}\nФокус-тикер: {ticker}"
            return self._wrap_result(
                req_id,
                {
                    "description": pb.description,
                    "messages": [
                        {
                            "role": "user",
                            "content": {"type": "text", "text": redact_secrets(text)},
                        }
                    ],
                },
                is_modern=is_modern,
                ttl_ms=30000,
            )
        if method == "resources/list":
            return self._wrap_result(
                req_id,
                {"resources": MCP_RESOURCES},
                is_modern=is_modern,
                ttl_ms=60000,
            )
        if method == "resources/templates/list":
            return self._wrap_result(
                req_id,
                {"resourceTemplates": MCP_RESOURCE_TEMPLATES},
                is_modern=is_modern,
                ttl_ms=60000,
            )
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            mime_type = "application/json"
            data = await self._read_resource(uri)
            if uri == "tradecursor://rules/trader":
                mime_type = "text/markdown"
            if data is None:
                return _rpc_error(req_id, -32602, f"Unknown resource URI: {uri}")
            if isinstance(data, str):
                text_out = redact_secrets(data)
            else:
                clean = _sanitize_decimals_and_secrets(data)
                text_out = json.dumps(clean, ensure_ascii=False)
            return self._wrap_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": mime_type,
                            "text": text_out,
                        }
                    ]
                },
                is_modern=is_modern,
                ttl_ms=15000,
            )
        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                return _rpc_error(req_id, -32602, "arguments must be an object")
            if name not in _TOOL_NAMES:
                low_name = name.lower()
                if any(tok in low_name for tok in _MUTATING_SUBSTRINGS):
                    self._audit_blocked_tool(name)
                return _rpc_error(
                    req_id,
                    -32601,
                    f"Tool '{name}' is not allowed on the read-only MCP server.",
                )
            try:
                raw_out = await self._call_tool(name, args)
            except (KeyError, ValueError, TypeError, ScreenerFormulaError) as exc:
                err_text = redact_secrets(str(exc))
                return self._wrap_result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": err_text}],
                        "structuredContent": {"error": err_text},
                        "isError": True,
                    },
                    is_modern=is_modern,
                    ttl_ms=0,
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("MCP tool %s failed: %s", name, exc)
                err_text = redact_secrets(f"Tool execution error: {exc}")
                return self._wrap_result(
                    req_id,
                    {
                        "content": [{"type": "text", "text": err_text}],
                        "structuredContent": {"error": err_text},
                        "isError": True,
                    },
                    is_modern=is_modern,
                    ttl_ms=0,
                )
            clean_out = _sanitize_decimals_and_secrets(raw_out)
            return self._wrap_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(clean_out, ensure_ascii=False),
                        }
                    ],
                    "structuredContent": clean_out,
                    "isError": False,
                },
                is_modern=is_modern,
                ttl_ms=15000,
            )

        return _rpc_error(req_id, -32601, f"Method not found: {method}")

    async def _read_resource(self, uri: str) -> dict[str, Any] | str | None:
        if uri == "tradecursor://market/status":
            return await self._call_tool("get_market_status", {})
        if uri == "tradecursor://portfolio/readonly":
            return await self._call_tool("get_portfolio_readonly", {})
        if uri == "tradecursor://journal/summary":
            return await self._call_tool("get_trade_journal_summary", {"limit": 10})
        if uri == "tradecursor://news/latest":
            return await self._call_tool("get_news_radar", {"limit": 10})
        if uri == "tradecursor://rules/trader":
            svc = getattr(self._state, "trader_rules_service", None)
            if svc is None:
                return ""
            return str(svc.get_rules().content_markdown)

        m_candles = _CANDLES_URI_RE.match(uri)
        if m_candles:
            ticker = unquote(m_candles.group(1)).upper()
            tf = unquote(m_candles.group(2))
            try:
                return await self._call_tool(
                    "get_candles", {"ticker": ticker, "timeframe": tf, "limit": 100}
                )
            except Exception:  # noqa: BLE001
                return None

        m_ob = _ORDERBOOK_URI_RE.match(uri)
        if m_ob:
            ticker = unquote(m_ob.group(1)).upper()
            return await self._call_tool("get_orderbook_microstructure", {"ticker": ticker})

        m_scr = _SCREENER_URI_RE.match(uri)
        if m_scr:
            preset_id = unquote(m_scr.group(1))
            presets_svc = getattr(self._state, "screener_presets_service", None)
            filter_expr: str | None = None
            if presets_svc is not None:
                try:
                    for p in presets_svc.list_filter_presets():
                        if p.id == preset_id:
                            filter_expr = p.expr
                            break
                except Exception:  # noqa: BLE001
                    filter_expr = None
            args: dict[str, Any] = {"limit": 20}
            if filter_expr:
                args["filter_expr"] = filter_expr
            return await self._call_tool("query_screener", args)
        return None

    async def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        hub = self._state.hub
        if name == "get_market_status":
            return dict(hub.get_feed_status_payload())

        if name == "search_instruments":
            q = str(args.get("query") or "").strip()
            if not q:
                raise ValueError("query is required")
            asset_class = str(args.get("asset_class") or "all")
            limit = min(max(int(args.get("limit", 20)), 1), 100)
            items = self._state.wide_feed.search(q=q, asset_class=asset_class, limit=limit)
            return {"items": items, "count": len(items)}

        if name == "search_research_documents":
            q = str(args.get("query") or "").strip()
            if not q:
                raise ValueError("query is required")
            raw_ids = args.get("doc_ids")
            doc_ids = [str(x) for x in raw_ids[:16]] if isinstance(raw_ids, list) else None
            limit = min(max(int(args.get("limit", 5)), 1), 20)
            docs_svc = getattr(self._state, "research_docs_service", None)
            if docs_svc is None:
                return {"hits": [], "count": 0}
            hits = docs_svc.search(q, doc_ids=doc_ids, limit=limit)
            return {"hits": [h.model_dump(mode="json") for h in hits], "count": len(hits)}

        if name == "get_candles":
            ticker = str(args.get("ticker") or "").strip().upper()
            if not ticker:
                raise ValueError("ticker is required")
            tf_str = str(args.get("timeframe") or "1d")
            tf = Timeframe(tf_str)
            limit = min(max(int(args.get("limit", 100)), 1), 500)
            candles = hub.get_candles(ticker, tf, limit=limit)
            out: dict[str, Any] = {
                "ticker": ticker,
                "timeframe": tf.value,
                "candles": [c.model_dump(mode="json") for c in candles],
            }
            req_inds = args.get("indicators") or []
            if isinstance(req_inds, list) and req_inds and candles:
                specs = [IndicatorSpec(kind=str(k).upper()) for k in req_inds[:6]]  # type: ignore[arg-type]
                ind_resp = self._state.chart_service.compute_indicators(
                    IndicatorComputeRequest(
                        ticker=ticker,
                        timeframe=tf,
                        indicators=specs,
                    )
                )
                out["indicators"] = ind_resp.model_dump(mode="json")
            return out

        if name == "get_orderbook_microstructure":
            ticker = str(args.get("ticker") or "").strip().upper()
            if not ticker:
                raise ValueError("ticker is required")
            depth = min(max(int(args.get("depth", 10)), 1), 50)
            ob = await hub.get_orderbook(ticker, depth=depth)
            micro = await hub.get_microstructure(ticker)
            return {"ticker": ticker, "orderbook": ob, "microstructure": micro}

        if name == "query_screener":
            asset_class = str(args.get("asset_class") or "all")
            filter_expr = str(args["filter_expr"]).strip() if args.get("filter_expr") else None
            if filter_expr:
                parse_screener_formula(filter_expr)
            sort_by = str(args.get("sort_by") or "turnover_rub")
            limit = min(max(int(args.get("limit", 20)), 1), 100)
            rows, total, counts = await self._state.screener_service.get_screener_page(
                asset_class=asset_class,
                preset="all",
                sort_by=sort_by,
                sort_dir="desc",
                filter_expr=filter_expr,
                limit=limit,
                offset=0,
            )
            return {"rows": rows, "total_count": total, "universe_counts": counts}

        if name == "get_bonds_analytics":
            limit = min(max(int(args.get("limit", 20)), 1), 100)
            gcurve = await asyncio.to_thread(self._state.bonds_analytics_service.get_gcurve, False)
            bonds = self._state.bonds_service.list_bonds()[:limit]
            return {"gcurve": gcurve, "bonds": bonds}

        if name == "get_options_chain":
            underlying = args.get("underlying")
            expiry = args.get("expiry")
            iv_radar = self._state.options_iv_collector.get_iv_radar(history_limit=12)
            if underlying:
                chain = await asyncio.to_thread(
                    self._state.options_chain_service.get_chain,
                    str(underlying).strip().upper(),
                    str(expiry) if expiry else None,
                )
                return {"chain": chain, "iv_radar": iv_radar}
            underlyings = await asyncio.to_thread(
                self._state.options_chain_service.list_underlyings
            )
            return {"underlyings": underlyings, "iv_radar": iv_radar}

        if name == "get_news_radar":
            opt_ticker = str(args["ticker"]).strip().upper() if args.get("ticker") else None
            limit = min(max(int(args.get("limit", 20)), 1), 100)
            items = self._state.news_radar.list_news(ticker=opt_ticker, limit=limit)
            return {"items": items, "count": len(items)}

        if name == "get_portfolio_readonly":
            portfolio = await hub.get_portfolio()
            return {"portfolio": portfolio, "read_only": True}

        if name == "get_trade_journal_summary":
            opt_ticker = str(args["ticker"]).strip().upper() if args.get("ticker") else None
            limit = min(max(int(args.get("limit", 25)), 1), 200)
            journal = self._state.unified_journal_service.list_trades(
                ticker=opt_ticker, limit=limit
            )
            return {"summary": journal.summary, "items": journal.items[:limit]}

        if name == "validate_screener_formula":
            expr = str(args.get("expr") or "")
            try:
                compiled = parse_screener_formula(expr)
                return {
                    "valid": True,
                    "expr": compiled.expr,
                    "fields_used": list(compiled.fields_used),
                    "node_count": compiled.node_count,
                    "max_depth": compiled.max_depth,
                }
            except ScreenerFormulaError as exc:
                return {"valid": False, "expr": expr, "error": str(exc)}

        if name == "run_readonly_backtest_summary":
            opt_ticker = str(args["ticker"]).strip().upper() if args.get("ticker") else None
            opt_strategy = str(args["strategy_id"]).strip() if args.get("strategy_id") else None
            if opt_ticker and opt_strategy:
                allowed_strategies = {
                    "ema_cross",
                    "rsi_pullback",
                    "volume_breakout",
                    "bollinger_mean_reversion",
                    "vwap_reversion",
                    "orb_breakout",
                    "rvol_momentum",
                }
                if opt_strategy not in allowed_strategies:
                    raise ValueError(f"Unsupported strategy_id: {opt_strategy}")
                res = await asyncio.to_thread(
                    self._state.backtest_service.run,
                    BacktestRequest(ticker=opt_ticker, strategy=opt_strategy),  # type: ignore[arg-type]
                )
                return {"backtest": res}
            return {
                "tournament": self._state.bot_runner.get_tournament(),
                "latest_search": self._state.bot_runner.latest_search_run(),
                "read_only": True,
            }

        raise ValueError(f"Unsupported tool: {name}")
