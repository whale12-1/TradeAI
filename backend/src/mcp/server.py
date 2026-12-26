"""Stage 24C Local Read-Only MCP JSON-RPC 2.0 Streamable HTTP server.

Strictly READ-ONLY allowlist of 12 tools. Zero order/cancel/settings/secret tools.
Every Decimal is serialized as an exact plain string; all outputs pass ``redact_secrets``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from decimal import Decimal
from typing import Any

from src.core.logging import redact_secrets
from src.db.sqlite import RiskAuditEvent, utc_now
from src.domain.backtest import BacktestRequest
from src.domain.models import Timeframe
from src.domain.screener_formula import ScreenerFormulaError, parse_screener_formula
from src.services.chart import IndicatorComputeRequest, IndicatorSpec

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_SERVER_NAME = "tradecursor-mcp-readonly"
MCP_SERVER_VERSION = "1.0.0"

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

MCP_TOOL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "get_market_status",
        "description": "Статус транспорта (Push/REST/Paper), сессии MOEX и состояния фида.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "search_instruments",
        "description": "Поиск по широкой вселенной MOEX (1 000+ акций, фьючерсов, облигаций).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "asset_class": {"type": "string", "default": "all"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_candles",
        "description": "OHLCV свечи и опциональные серверные Decimal-индикаторы.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "timeframe": {"type": "string", "default": "1d"},
                "limit": {"type": "integer", "default": 100, "minimum": 1, "maximum": 500},
                "indicators": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["ticker"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_orderbook_microstructure",
        "description": "Стакан, спред, дисбаланс, плотности и лента сделок.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "depth": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50},
            },
            "required": ["ticker"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "query_screener",
        "description": "Запрос к скринеру MOEX с опциональной формулой filter_expr.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_class": {"type": "string", "default": "all"},
                "filter_expr": {"type": "string"},
                "sort_by": {"type": "string", "default": "turnover_rub"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_bonds_analytics",
        "description": "Кривая G-Curve ОФЗ и список облигаций (YTM, дюрация, спред).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_options_chain",
        "description": "Доска опционов ROPD и сводка IV Radar.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "underlying": {"type": "string"},
                "expiry": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_news_radar",
        "description": "Последние дедуплицированные новости и шоковые события.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_portfolio_readonly",
        "description": "Read-only балансы, позиции и P&L без учётных данных и токенов.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "get_trade_journal_summary",
        "description": "KPI объединённого журнала сделок и последние записи.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 200},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "validate_screener_formula",
        "description": "AST dry-run валидатор формулы фильтра скринера (zero eval).",
        "inputSchema": {
            "type": "object",
            "properties": {"expr": {"type": "string"}},
            "required": ["expr"],
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
    {
        "name": "run_readonly_backtest_summary",
        "description": "Read-only сводка турнира ботов, последнего Walk-Forward или бэктеста.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string"},
                "strategy_id": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
    },
]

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


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": redact_secrets(message)},
    }


class McpReadOnlyServer:
    """Fail-closed, strictly read-only MCP JSON-RPC 2.0 server backed by app services."""

    def __init__(self, app_state: Any) -> None:
        self._state = app_state

    def info_payload(self) -> dict[str, Any]:
        return {
            "endpoint_path": "/api/v1/mcp",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "server_name": MCP_SERVER_NAME,
            "server_version": MCP_SERVER_VERSION,
            "read_only": True,
            "execution_blocked": True,
            "auth_header": "X-Session-Token",
            "token_placeholder": "<TRADECURSOR_SESSION_TOKEN>",
            "tools_count": len(MCP_TOOL_CATALOG),
            "tools": MCP_TOOL_CATALOG,
            "resources": MCP_RESOURCES,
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

    async def handle_rpc(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return _rpc_error(
                payload.get("id") if isinstance(payload, dict) else None, -32600, "Invalid Request"
            )
        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        raw_params = payload.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        if method == "notifications/initialized":
            return None if req_id is None else _rpc_result(req_id, {})
        if method == "ping":
            return _rpc_result(req_id, {})
        if method == "initialize":
            return _rpc_result(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {
                        "name": MCP_SERVER_NAME,
                        "version": MCP_SERVER_VERSION,
                    },
                },
            )
        if method == "tools/list":
            return _rpc_result(req_id, {"tools": MCP_TOOL_CATALOG})
        if method == "resources/list":
            return _rpc_result(req_id, {"resources": MCP_RESOURCES})
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            data = await self._read_resource(uri)
            if data is None:
                return _rpc_error(req_id, -32602, f"Unknown resource URI: {uri}")
            clean = _sanitize_decimals_and_secrets(data)
            return _rpc_result(
                req_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(clean, ensure_ascii=False),
                        }
                    ]
                },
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
            except (KeyError, ValueError, TypeError) as exc:
                return _rpc_error(req_id, -32602, str(exc))
            except Exception as exc:  # noqa: BLE001
                logger.debug("MCP tool %s failed: %s", name, exc)
                return _rpc_error(req_id, -32603, f"Tool execution error: {exc}")
            clean_out = _sanitize_decimals_and_secrets(raw_out)
            return _rpc_result(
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
            )

        return _rpc_error(req_id, -32601, f"Method not found: {method}")

    async def _read_resource(self, uri: str) -> dict[str, Any] | None:
        if uri == "tradecursor://market/status":
            return await self._call_tool("get_market_status", {})
        if uri == "tradecursor://portfolio/readonly":
            return await self._call_tool("get_portfolio_readonly", {})
        if uri == "tradecursor://journal/summary":
            return await self._call_tool("get_trade_journal_summary", {"limit": 10})
        if uri == "tradecursor://news/latest":
            return await self._call_tool("get_news_radar", {"limit": 10})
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
