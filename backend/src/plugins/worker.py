"""Isolated Windows-spawn worker process executing AST-validated plugins via JSON IPC."""

from __future__ import annotations

import builtins
import contextlib
import json
import os
import traceback
import types
from multiprocessing.connection import Connection
from typing import Any

from src.plugins.sdk import ExtensionDataContext, PluginContext

# Duplicated minimal allow/deny sets so worker process stays lightweight and self-contained.
_FORBIDDEN_IMPORTS: frozenset[str] = frozenset(
    {
        "subprocess",
        "socket",
        "ctypes",
        "shutil",
        "urllib",
        "http",
        "requests",
        "httpx",
        "ftplib",
        "ssl",
        "multiprocessing",
        "threading",
        "pickle",
        "marshal",
        "importlib",
        "sys",
        "os",
        "builtins",
        "io",
        "keyring",
        "sqlite3",
        "dotenv",
        "signal",
        "pty",
    }
)

_SAFE_STDLIB_IMPORTS: frozenset[str] = frozenset(
    {
        "__future__",
        "decimal",
        "math",
        "statistics",
        "datetime",
        "collections",
        "itertools",
        "functools",
        "typing",
        "dataclasses",
        "re",
        "json",
        "enum",
        "numpy",
    }
)

_ALLOWED_EXACT_IMPORTS: frozenset[str] = frozenset({"src.plugins.sdk"})

_SAFE_BUILTIN_NAMES: tuple[str, ...] = (
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "frozenset",
    "int",
    "isinstance",
    "issubclass",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "pow",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
    "ArithmeticError",
    "AssertionError",
    "Exception",
    "IndexError",
    "KeyError",
    "LookupError",
    "TypeError",
    "ValueError",
    "ZeroDivisionError",
)


def _is_allowed_module(module_name: str) -> bool:
    if module_name in _ALLOWED_EXACT_IMPORTS:
        return True
    root = module_name.split(".", 1)[0]
    return root in _SAFE_STDLIB_IMPORTS


def _make_safe_import() -> Any:
    real_import = builtins.__import__

    def _safe_import(
        name: str,
        globals_dict: dict[str, Any] | None = None,
        locals_dict: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        if level != 0:
            raise ImportError("Относительные импорты запрещены в плагинах.")
        root = name.split(".", 1)[0]
        if root in _FORBIDDEN_IMPORTS or not _is_allowed_module(name):
            raise ImportError(f"Модуль '{name}' запрещён политикой безопасности плагинов.")
        return real_import(name, globals_dict, locals_dict, fromlist, level)

    return _safe_import


def _build_safe_builtins() -> dict[str, Any]:
    safe: dict[str, Any] = {name: getattr(builtins, name) for name in _SAFE_BUILTIN_NAMES}
    safe["__import__"] = _make_safe_import()
    safe["__build_class__"] = builtins.__build_class__
    return safe


def compile_and_exec_plugin(plugin_id: str, source: str, filename: str) -> types.ModuleType:
    """Compile and execute plugin source strictly inside a restricted builtins namespace."""
    module = types.ModuleType(f"tradecursor_plugin_{plugin_id}")
    module.__file__ = filename
    module.__dict__["__builtins__"] = _build_safe_builtins()
    code = compile(source, filename, "exec")
    exec(code, module.__dict__)  # noqa: S102
    return module


def _send_json(conn: Connection, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    conn.send_bytes(raw)


def _recv_json(conn: Connection) -> dict[str, Any]:
    raw = conn.recv_bytes()
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid IPC payload: expected JSON object.")
    return data


def _rpc_call(conn: Connection, method: str, args: dict[str, Any]) -> Any:
    _send_json(conn, {"type": "rpc", "method": method, "args": args})
    reply = _recv_json(conn)
    if reply.get("type") != "rpc_result":
        raise RuntimeError(f"Unexpected IPC message during RPC: {reply.get('type')}")
    if reply.get("error"):
        raise RuntimeError(str(reply["error"]))
    return reply.get("data")


def _execute_request(conn: Connection, msg: dict[str, Any]) -> dict[str, Any]:
    plugin_id = str(msg.get("plugin_id") or "")
    filename = str(msg.get("filename") or f"{plugin_id}.py")
    source = str(msg.get("source") or "")
    ticker = str(msg.get("ticker") or "SBER")
    ext_ctx = ExtensionDataContext.from_dict(msg.get("extension_context"))

    ctx = PluginContext(
        plugin_id=plugin_id,
        active_ticker=ticker,
        extension_context=ext_ctx,
        quote_provider=lambda t: _rpc_call(conn, "quote", {"ticker": t}),
        candles_provider=lambda t, tf, limit: (
            _rpc_call(conn, "candles", {"ticker": t, "timeframe": tf, "limit": int(limit)}) or []
        ),
        microstructure_provider=lambda t: _rpc_call(conn, "microstructure", {"ticker": t}),
        bonds_provider=lambda: _rpc_call(conn, "bonds", {}) or [],
        portfolio_provider=lambda: _rpc_call(conn, "portfolio", {}),
        regime_provider=lambda t: _rpc_call(conn, "regime", {"ticker": t}),
        news_shocks_provider=lambda: _rpc_call(conn, "news_shocks", {}) or [],
        draft_proposer=lambda proposal: _rpc_call(conn, "draft_proposer", {"proposal": proposal}),
    )

    try:
        module = compile_and_exec_plugin(plugin_id, source, filename)
        run_fn = getattr(module, "run", None)
        if not callable(run_fn):
            raise TypeError("Плагин должен экспортировать функцию run(ctx, ticker='SBER').")
        run_fn(ctx, ticker=ctx.active_ticker)
        return {
            "type": "done",
            "status": "OK",
            "logs": ctx.logs,
            "overlays": [ov.to_dict() for ov in ctx.overlays],
            "badges": [b.to_dict() for b in ctx.badges],
            "draft_proposals": ctx.draft_proposals,
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        tb_tail = traceback.format_exc(limit=3).strip().splitlines()
        tb_summary = tb_tail[-1] if tb_tail else f"{type(exc).__name__}: {exc}"
        logs = ctx.logs
        logs.append(f"Ошибка выполнения: {tb_summary}")
        return {
            "type": "done",
            "status": "ERROR",
            "logs": logs,
            "overlays": [ov.to_dict() for ov in ctx.overlays],
            "badges": [b.to_dict() for b in ctx.badges],
            "draft_proposals": ctx.draft_proposals,
            "error": tb_summary,
        }


def plugin_worker_main(conn: Connection) -> None:
    """Entry point for the spawned child worker process (JSON-only pipe IPC)."""
    try:
        while True:
            try:
                msg = _recv_json(conn)
            except (EOFError, OSError):
                break
            msg_type = msg.get("type")
            if msg_type == "ping":
                _send_json(conn, {"type": "pong", "pid": os.getpid()})
            elif msg_type == "shutdown":
                break
            elif msg_type == "run":
                result = _execute_request(conn, msg)
                _send_json(conn, result)
            else:
                _send_json(
                    conn,
                    {
                        "type": "done",
                        "status": "ERROR",
                        "logs": [],
                        "overlays": [],
                        "badges": [],
                        "draft_proposals": [],
                        "error": f"Unknown worker message type: {msg_type}",
                    },
                )
    finally:
        with contextlib.suppress(OSError):
            conn.close()
