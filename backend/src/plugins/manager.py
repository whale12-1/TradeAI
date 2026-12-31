"""Safe AST-validated Python plugin loader, sandbox runner, and state manager."""

from __future__ import annotations

import ast
import asyncio
import atexit
import builtins
import contextlib
import json
import logging
import multiprocessing
import re
import threading
import time
import types
import weakref
from datetime import UTC, datetime
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from multiprocessing.connection import PipeConnection

    _PipeConn = PipeConnection[Any, Any]
else:
    _PipeConn = Any

from src.core.config import REPO_ROOT
from src.core.logging import redact_secrets
from src.plugins.sdk import (
    EXTENSION_CONTEXT_SCHEMA_VERSION,
    BondsProvider,
    CandlesProvider,
    DraftProposer,
    ExtensionDataContext,
    MicrostructureProvider,
    NewsShocksProvider,
    PluginBadge,
    PluginMeta,
    PluginOverlay,
    PluginRunResult,
    PortfolioProvider,
    QuoteProvider,
    RegimeProvider,
    to_decimal_strings,
)
from src.plugins.worker import compile_and_exec_plugin, plugin_worker_main

logger = logging.getLogger(__name__)

PLUGIN_FILENAME_RE = re.compile(r"^[a-z0-9_]+\.py$")
PLUGIN_ID_RE = re.compile(r"^[a-z0-9_]+$")
DEFAULT_TIMEOUT_SEC = 3.0
WORKER_STARTUP_TIMEOUT_SEC = 15.0
MAX_INCIDENTS = 100

FORBIDDEN_IMPORTS: frozenset[str] = frozenset(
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

SAFE_STDLIB_IMPORTS: frozenset[str] = frozenset(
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

ALLOWED_EXACT_IMPORTS: frozenset[str] = frozenset({"src.plugins.sdk"})

FORBIDDEN_CALLS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "input",
        "breakpoint",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "memoryview",
        "exit",
        "quit",
    }
)

FORBIDDEN_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__code__",
        "__import__",
        "__dict__",
        "__class__",
        "__bases__",
        "__mro__",
        "__getattribute__",
        "__setattr__",
        "__delattr__",
        "environ",
        "unlink",
        "rmdir",
        "rmtree",
        "system",
        "popen",
        "remove",
        "chmod",
        "chown",
        "symlink",
        "link",
        "write_text",
        "write_bytes",
        "read_text",
        "read_bytes",
    }
)

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "__builtins__",
        "__import__",
        "__globals__",
        "__subclasses__",
        "__code__",
        "__loader__",
        "__spec__",
        "keyring",
    }
)

FORBIDDEN_STRING_MARKERS: tuple[str, ...] = (
    ".env",
    "tradecursor_session_token",
    "keyring",
)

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


class PluginValidationError(ValueError):
    """Raised when plugin source fails static AST security validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors) if self.errors else "Ошибка валидации плагина.")


class PluginNotFoundError(KeyError):
    """Raised when a requested plugin ID does not exist in ``plugins_dir``."""


def _is_allowed_module(module_name: str) -> bool:
    if module_name in ALLOWED_EXACT_IMPORTS:
        return True
    root = module_name.split(".", 1)[0]
    return root in SAFE_STDLIB_IMPORTS


def _dotted_expr_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_expr_name(node.value)
        if parent is not None:
            return f"{parent}.{node.attr}"
    return None


def validate_plugin_source(source: str) -> list[str]:
    """Statically validate Python plugin source via AST security rules.

    Returns an empty list when the source is safe to execute, or a list of
    human-readable blocking violations.
    """
    errors: list[str] = []
    if not isinstance(source, str) or not source.strip():
        return ["Исходный код плагина пуст."]

    try:
        tree = ast.parse(source, filename="<plugin>")
    except SyntaxError as exc:
        line_info = f" (строка {exc.lineno})" if exc.lineno else ""
        return [f"Синтаксическая ошибка{line_info}: {exc.msg}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                root = mod.split(".", 1)[0]
                if root in FORBIDDEN_IMPORTS:
                    errors.append(f"Запрещённый импорт: {mod}")
                elif not _is_allowed_module(mod):
                    errors.append(f"Модуль не входит в разрешённый список SDK: {mod}")

        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                errors.append("Относительные импорты запрещены в плагинах.")
                continue
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            if root in FORBIDDEN_IMPORTS:
                errors.append(f"Запрещённый импорт: {mod}")
            elif not _is_allowed_module(mod):
                errors.append(f"Модуль не входит в разрешённый список SDK: {mod or '<empty>'}")
            for alias in node.names:
                if alias.name == "*":
                    errors.append(f"Звёздочный импорт (import *) запрещён для '{mod}'.")
                elif alias.name in FORBIDDEN_NAMES or alias.name in FORBIDDEN_IMPORTS:
                    errors.append(f"Запрещённый символ в импорте: {alias.name}")

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
                if func_name in FORBIDDEN_CALLS:
                    errors.append(f"Запрещённый вызов: {func_name}()")
            elif isinstance(node.func, ast.Attribute):
                dotted = _dotted_expr_name(node.func)
                if node.func.attr in FORBIDDEN_CALLS:
                    errors.append(f"Запрещённый вызов: {dotted or node.func.attr}()")
                elif dotted in {
                    "os.system",
                    "os.popen",
                    "os.remove",
                    "os.unlink",
                    "os.rmdir",
                    "shutil.rmtree",
                    "Path.unlink",
                    "Path.rmdir",
                }:
                    errors.append(f"Запрещённый вызов: {dotted}()")

        elif isinstance(node, ast.Attribute):
            attr = node.attr
            if attr in FORBIDDEN_ATTRIBUTES:
                errors.append(f"Запрещённый доступ к атрибуту: {attr}")
            elif attr.startswith("__") and attr.endswith("__"):
                errors.append(f"Доступ к dunder-атрибуту запрещён: {attr}")

        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                errors.append(f"Запрещённое имя: {node.id}")

        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            lowered = node.value.lower()
            for marker in FORBIDDEN_STRING_MARKERS:
                if marker in lowered:
                    errors.append(f"Запрещённая строка (защита секретов): содержит '{marker}'")

    # Deduplicate while preserving deterministic order.
    seen: set[str] = set()
    unique: list[str] = []
    for err in errors:
        if err not in seen:
            seen.add(err)
            unique.append(err)
    return unique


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
        if root in FORBIDDEN_IMPORTS or not _is_allowed_module(name):
            raise ImportError(f"Модуль '{name}' запрещён политикой безопасности плагинов.")
        return real_import(name, globals_dict, locals_dict, fromlist, level)

    return _safe_import


def _build_safe_builtins() -> dict[str, Any]:
    safe: dict[str, Any] = {name: getattr(builtins, name) for name in _SAFE_BUILTIN_NAMES}
    safe["__import__"] = _make_safe_import()
    # Needed only for class definitions executed inside plugin namespaces.
    safe["__build_class__"] = builtins.__build_class__
    return safe


def _compile_and_exec_plugin(plugin_id: str, source: str, filename: str) -> types.ModuleType:
    module = types.ModuleType(f"tradecursor_plugin_{plugin_id}")
    module.__file__ = filename
    module.__dict__["__builtins__"] = _build_safe_builtins()
    code = compile(source, filename, "exec")
    exec(code, module.__dict__)  # noqa: S102
    return module


def _default_meta(plugin_id: str) -> PluginMeta:
    return PluginMeta(
        id=plugin_id,
        name=plugin_id,
        version="0.0.0",
        author="unknown",
        description="",
    )


def _extract_meta_ast(plugin_id: str, source: str) -> tuple[PluginMeta, bool] | None:
    """Best-effort static AST extraction of ``META = PluginMeta(...)`` and ``def run``."""
    try:
        tree = ast.parse(source, filename=f"{plugin_id}.py")
    except SyntaxError:
        return None
    has_run = any(
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "run"
        for node in tree.body
    )
    meta_vals: dict[str, Any] = {}
    found_meta = False
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "META" for t in node.targets)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "PluginMeta"
        ):
            found_meta = True
            for kw in node.value.keywords:
                if kw.arg is None:
                    continue
                with contextlib.suppress(Exception):
                    meta_vals[kw.arg] = ast.literal_eval(kw.value)
    if not found_meta:
        return _default_meta(plugin_id), has_run
    target_raw = meta_vals.get("target_assets")
    perms_raw = meta_vals.get("permissions")
    meta = PluginMeta(
        id=str(meta_vals.get("id") or plugin_id),
        name=str(meta_vals.get("name") or plugin_id),
        version=str(meta_vals.get("version") or "0.0.0"),
        author=str(meta_vals.get("author") or "unknown"),
        description=str(meta_vals.get("description") or ""),
        target_assets=tuple(str(x) for x in target_raw)
        if isinstance(target_raw, tuple | list)
        else ("stock",),
        permissions=tuple(str(x) for x in perms_raw)
        if isinstance(perms_raw, tuple | list)
        else ("read_market", "chart_overlay", "screener_column", "propose_draft"),
    )
    return meta, has_run


def _send_pipe_json(conn: _PipeConn, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    conn.send_bytes(raw)


def _recv_pipe_json(conn: _PipeConn) -> dict[str, Any]:
    raw = conn.recv_bytes()
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid IPC payload from plugin worker.")
    return data


def _terminate_worker_pair(proc: BaseProcess | None, conn: _PipeConn | None) -> None:
    if conn is not None:
        with contextlib.suppress(OSError):
            conn.close()
    if proc is not None:
        with contextlib.suppress(Exception):
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=0.5)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=0.5)


_LIVE_MANAGERS: weakref.WeakSet[PluginManager] = weakref.WeakSet()


def _atexit_shutdown_all() -> None:
    for mgr in list(_LIVE_MANAGERS):
        with contextlib.suppress(Exception):
            mgr.shutdown()


atexit.register(_atexit_shutdown_all)


class PluginManager:
    """Manages discovery, AST validation, editing, and spawn-process sandboxed execution."""

    def __init__(
        self,
        plugins_dir: Path | None = None,
        *,
        data_dir: Path | None = None,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        quote_provider: QuoteProvider | None = None,
        candles_provider: CandlesProvider | None = None,
        microstructure_provider: MicrostructureProvider | None = None,
        bonds_provider: BondsProvider | None = None,
        portfolio_provider: PortfolioProvider | None = None,
        regime_provider: RegimeProvider | None = None,
        news_shocks_provider: NewsShocksProvider | None = None,
        draft_proposer: DraftProposer | None = None,
        session_factory: Any | None = None,
    ) -> None:
        self._plugins_dir = (plugins_dir or (REPO_ROOT / "plugins")).resolve()
        self._plugins_dir.mkdir(parents=True, exist_ok=True)
        self._data_dir = data_dir.resolve() if data_dir is not None else None
        self._state_path = self._data_dir / "plugins_state.json" if self._data_dir else None
        self._timeout_sec = max(0.05, float(timeout_sec))

        self._quote_provider = quote_provider
        self._candles_provider = candles_provider
        self._microstructure_provider = microstructure_provider
        self._bonds_provider = bonds_provider
        self._portfolio_provider = portfolio_provider
        self._regime_provider = regime_provider
        self._news_shocks_provider = news_shocks_provider
        self._draft_proposer = draft_proposer
        self._session_factory = session_factory

        self._lock = threading.RLock()
        self._worker_lock = threading.Lock()
        self._mp_ctx = multiprocessing.get_context("spawn")
        self._worker_proc: BaseProcess | None = None
        self._worker_conn: _PipeConn | None = None

        self._enabled: dict[str, bool] = {}
        self._overlays_by_plugin: dict[str, list[PluginOverlay]] = {}
        self._badges_by_plugin: dict[str, list[PluginBadge]] = {}
        self._last_results: dict[str, PluginRunResult] = {}
        self._incidents: list[dict[str, Any]] = []
        self._meta_cache: dict[str, tuple[int, int, PluginMeta, list[str], bool]] = {}

        self._load_state()
        _LIVE_MANAGERS.add(self)

    @property
    def worker_pid(self) -> int | None:
        proc = self._worker_proc
        if proc is not None and proc.is_alive():
            return proc.pid
        return None

    def get_incidents(self) -> list[dict[str, Any]]:
        """Return recorded sandbox incidents (e.g., PLUGIN_TIMEOUT_KILLED)."""
        with self._lock:
            return list(self._incidents)

    def _record_incident(
        self,
        *,
        event_type: str,
        plugin_id: str,
        ticker: str,
        pid: int | None,
        reason: str,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "event_type": event_type,
            "plugin_id": plugin_id,
            "ticker": ticker,
            "pid": pid,
            "reason": redact_secrets(reason),
            "ts": datetime.now(UTC).isoformat(),
        }
        with self._lock:
            self._incidents.append(entry)
            if len(self._incidents) > MAX_INCIDENTS:
                self._incidents = self._incidents[-MAX_INCIDENTS:]
        if self._session_factory is not None:
            try:
                from src.db.sqlite import RiskAuditEvent, utc_now

                with self._session_factory() as db:
                    db.add(
                        RiskAuditEvent(
                            event_type=event_type,
                            reason=entry["reason"],
                            previous_value=f"{plugin_id}:{pid}",
                            created_at=utc_now(),
                        )
                    )
                    db.commit()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Failed to persist plugin incident %s: %s", event_type, exc)
        return entry

    def _ensure_worker_locked(self) -> tuple[BaseProcess, _PipeConn]:
        proc = self._worker_proc
        conn = self._worker_conn
        if proc is not None and conn is not None and proc.is_alive():
            return proc, conn

        self._kill_worker_locked()
        parent_conn, child_conn = self._mp_ctx.Pipe(duplex=True)
        new_proc = self._mp_ctx.Process(
            target=plugin_worker_main,
            args=(child_conn,),
            name="tradecursor-plugin-worker",
            daemon=True,
        )
        new_proc.start()
        child_conn.close()

        # Perform warmup handshake before any plugin timeout starts counting.
        try:
            _send_pipe_json(parent_conn, {"type": "ping"})
            if not parent_conn.poll(WORKER_STARTUP_TIMEOUT_SEC):
                raise TimeoutError("Plugin worker startup handshake timed out.")
            reply = _recv_pipe_json(parent_conn)
            if reply.get("type") != "pong":
                raise RuntimeError(f"Unexpected plugin worker handshake reply: {reply}")
        except Exception:
            _terminate_worker_pair(new_proc, parent_conn)
            raise

        self._worker_proc = new_proc
        self._worker_conn = parent_conn
        return new_proc, parent_conn

    def _kill_worker_locked(self) -> int | None:
        proc = self._worker_proc
        conn = self._worker_conn
        pid = proc.pid if proc is not None else None
        self._worker_proc = None
        self._worker_conn = None
        _terminate_worker_pair(proc, conn)
        return pid

    def warm_worker(self) -> int | None:
        """Pre-spawn and handshake the isolated worker process to avoid cold-start latency."""
        with self._worker_lock:
            proc, _conn = self._ensure_worker_locked()
            return proc.pid

    def shutdown(self) -> None:
        """Gracefully terminate the worker process and release IPC pipes."""
        with self._worker_lock:
            proc = self._worker_proc
            conn = self._worker_conn
            self._worker_proc = None
            self._worker_conn = None
            if conn is not None and proc is not None and proc.is_alive():
                try:
                    _send_pipe_json(conn, {"type": "shutdown"})
                    proc.join(timeout=0.5)
                except Exception:  # noqa: BLE001
                    pass
            _terminate_worker_pair(proc, conn)

    def _build_extension_context(self, ticker: str) -> ExtensionDataContext:
        clean = ticker.strip().upper().lstrip("@") or "SBER"
        quote_raw = self._safe_call_provider(self._quote_provider, clean)
        candles_raw = self._safe_call_provider(self._candles_provider, clean, "15m", 60) or []
        micro_raw = self._safe_call_provider(self._microstructure_provider, clean)
        regime_raw = self._safe_call_provider(self._regime_provider, clean)
        portfolio_raw = self._safe_call_provider(self._portfolio_provider)
        shocks_raw = self._safe_call_provider(self._news_shocks_provider) or []
        return ExtensionDataContext.from_dict(
            {
                "schema_version": EXTENSION_CONTEXT_SCHEMA_VERSION,
                "ticker": clean,
                "captured_at": datetime.now(UTC).isoformat(),
                "quote": quote_raw if isinstance(quote_raw, dict) else None,
                "candles": list(candles_raw) if isinstance(candles_raw, list | tuple) else [],
                "microstructure": micro_raw if isinstance(micro_raw, dict) else None,
                "regime": regime_raw if isinstance(regime_raw, dict) else None,
                "portfolio": portfolio_raw if isinstance(portfolio_raw, dict) else None,
                "news_shocks": list(shocks_raw) if isinstance(shocks_raw, list | tuple) else [],
            }
        )

    @staticmethod
    def _safe_call_provider(provider: Any, *args: Any) -> Any:
        if provider is None:
            return None
        try:
            return provider(*args)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Plugin provider call failed: %s", redact_secrets(str(exc)))
            return None

    def _handle_rpc(self, method: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if method == "quote":
                data = self._safe_call_provider(
                    self._quote_provider, str(args.get("ticker") or "SBER")
                )
            elif method == "candles":
                data = (
                    self._safe_call_provider(
                        self._candles_provider,
                        str(args.get("ticker") or "SBER"),
                        str(args.get("timeframe") or "15m"),
                        int(args.get("limit") or 120),
                    )
                    or []
                )
            elif method == "microstructure":
                data = self._safe_call_provider(
                    self._microstructure_provider, str(args.get("ticker") or "SBER")
                )
            elif method == "bonds":
                data = self._safe_call_provider(self._bonds_provider) or []
            elif method == "portfolio":
                data = self._safe_call_provider(self._portfolio_provider)
            elif method == "regime":
                data = self._safe_call_provider(
                    self._regime_provider, str(args.get("ticker") or "SBER")
                )
            elif method == "news_shocks":
                data = self._safe_call_provider(self._news_shocks_provider) or []
            elif method == "draft_proposer":
                raw_prop = args.get("proposal")
                if not isinstance(raw_prop, dict) or self._draft_proposer is None:
                    data = None
                else:
                    res = self._draft_proposer(dict(raw_prop))
                    if isinstance(res, dict):
                        data = dict(res)
                        # Hard Plugin-to-Money Wall invariant: force DRAFT across IPC boundary.
                        data["status"] = "DRAFT"
                    else:
                        data = None
            else:
                return {
                    "type": "rpc_result",
                    "error": f"Unknown RPC method: {method}",
                    "data": None,
                }
            return {"type": "rpc_result", "data": to_decimal_strings(data)}
        except Exception as exc:  # noqa: BLE001
            return {"type": "rpc_result", "error": redact_secrets(str(exc)), "data": None}

    @property
    def plugins_dir(self) -> Path:
        return self._plugins_dir

    def _load_state(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        if isinstance(raw, dict):
            enabled_map = raw.get("enabled")
            if isinstance(enabled_map, dict):
                for key, val in enabled_map.items():
                    if isinstance(key, str) and isinstance(val, bool):
                        self._enabled[key] = val

    def _save_state(self) -> None:
        if self._state_path is None:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"enabled": self._enabled}
            self._state_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            return

    def _resolve_plugin_path(self, plugin_id_or_filename: str) -> tuple[str, Path]:
        if not isinstance(plugin_id_or_filename, str):
            raise ValueError("Идентификатор плагина должен быть строкой.")
        raw = plugin_id_or_filename.strip()
        if not raw or "/" in raw or "\\" in raw or ".." in raw:
            raise ValueError(f"Недопустимый идентификатор плагина: '{plugin_id_or_filename}'.")

        if raw.endswith(".py"):
            filename = raw
            if not PLUGIN_FILENAME_RE.match(filename):
                raise ValueError(
                    "Имя файла плагина должно соответствовать ^[a-z0-9_]+\\.py$ "
                    f"(получено '{raw}')."
                )
            plugin_id = filename[:-3]
        else:
            if not PLUGIN_ID_RE.match(raw):
                raise ValueError(
                    "ID плагина должен содержать только строчные латинские буквы, "
                    f"цифры и '_' (получено '{raw}')."
                )
            plugin_id = raw
            filename = f"{plugin_id}.py"

        if filename.startswith("_") or not PLUGIN_FILENAME_RE.match(filename):
            raise ValueError(f"Недопустимое имя файла плагина: '{filename}'.")

        base_dir = self._plugins_dir.resolve()
        candidate = (base_dir / filename).resolve()
        if candidate.parent != base_dir:
            raise ValueError("Обнаружена попытка выхода за пределы директории плагинов.")
        raw_path = base_dir / filename
        if raw_path.is_symlink():
            raise ValueError("Символические ссылки в директории плагинов запрещены.")
        return plugin_id, candidate

    def _inspect_file(self, plugin_id: str, path: Path) -> tuple[PluginMeta, list[str], bool]:
        stat = path.stat()
        cached = self._meta_cache.get(plugin_id)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2], list(cached[3]), cached[4]

        source = path.read_text(encoding="utf-8")
        errors = validate_plugin_source(source)
        meta = _default_meta(plugin_id)
        has_run = False

        if not errors:
            parsed_static = _extract_meta_ast(plugin_id, source)
            if parsed_static is not None:
                meta, has_run = parsed_static
            else:
                try:
                    module = compile_and_exec_plugin(plugin_id, source, path.name)
                    raw_meta = getattr(module, "META", None)
                    if isinstance(raw_meta, PluginMeta):
                        meta = raw_meta
                    run_fn = getattr(module, "run", None)
                    has_run = callable(run_fn)
                except Exception as exc:  # noqa: BLE001
                    errors = [f"Ошибка загрузки метаданных плагина: {redact_secrets(str(exc))}"]

        self._meta_cache[plugin_id] = (stat.st_mtime_ns, stat.st_size, meta, errors, has_run)
        return meta, list(errors), has_run

    def _build_summary(self, plugin_id: str, path: Path) -> dict[str, Any]:
        meta, errors, has_run = self._inspect_file(plugin_id, path)
        enabled = self._enabled.get(plugin_id, True)
        last_result = self._last_results.get(plugin_id)
        overlays = self._overlays_by_plugin.get(plugin_id, [])
        badges = self._badges_by_plugin.get(plugin_id, [])
        return {
            **meta.to_dict(),
            "id": plugin_id,
            "meta_id": meta.id,
            "filename": path.name,
            "enabled": enabled,
            "ast_valid": len(errors) == 0,
            "validation_errors": errors,
            "has_run": has_run,
            "last_result": last_result.to_dict() if last_result is not None else None,
            "overlays_count": len(overlays) if enabled else 0,
            "badges_count": len(badges) if enabled else 0,
        }

    def list_plugins(self) -> list[dict[str, Any]]:
        """Discover and return status summaries for all valid plugin files."""
        with self._lock:
            self._plugins_dir.mkdir(parents=True, exist_ok=True)
            summaries: list[dict[str, Any]] = []
            for entry in sorted(self._plugins_dir.iterdir(), key=lambda p: p.name):
                if not entry.is_file() or entry.is_symlink():
                    continue
                if entry.name.startswith("_") or not PLUGIN_FILENAME_RE.match(entry.name):
                    continue
                plugin_id = entry.stem
                summaries.append(self._build_summary(plugin_id, entry))
            return summaries

    def toggle_plugin(self, plugin_id: str, enabled: bool | None = None) -> dict[str, Any]:
        """Enable/disable a plugin (toggling current state when ``enabled`` is None)."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        with self._lock:
            if not path.exists():
                raise PluginNotFoundError(f"Плагин '{resolved_id}' не найден.")
            current = self._enabled.get(resolved_id, True)
            new_state = (not current) if enabled is None else bool(enabled)
            self._enabled[resolved_id] = new_state
            self._save_state()
            return self._build_summary(resolved_id, path)

    def get_source(self, plugin_id: str) -> dict[str, Any]:
        """Read plugin source code along with its current AST validation state."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        with self._lock:
            if not path.exists():
                raise PluginNotFoundError(f"Плагин '{resolved_id}' не найден.")
            source = path.read_text(encoding="utf-8")
            errors = validate_plugin_source(source)
            return {
                "id": resolved_id,
                "filename": path.name,
                "source": source,
                "ast_valid": len(errors) == 0,
                "validation_errors": errors,
            }

    def create_plugin(self, plugin_id: str, source: str) -> dict[str, Any]:
        """Validate AST and create a new plugin file in ``plugins_dir``."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        errors = validate_plugin_source(source)
        if errors:
            raise PluginValidationError(errors)

        with self._lock:
            if path.exists():
                raise FileExistsError(f"Плагин '{resolved_id}' уже существует.")
            self._plugins_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
            self._enabled[resolved_id] = True
            self._meta_cache.pop(resolved_id, None)
            self._save_state()
            summary = self._build_summary(resolved_id, path)
            return {
                "id": resolved_id,
                "filename": path.name,
                "ast_valid": True,
                "validation_errors": [],
                "plugin": summary,
            }

    def delete_plugin(self, plugin_id: str) -> None:
        """Remove a plugin's source and its persisted enablement and cached outputs."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        with self._worker_lock, self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                raise PluginNotFoundError(resolved_id) from None
            self._enabled.pop(resolved_id, None)
            self._meta_cache.pop(resolved_id, None)
            self._last_results.pop(resolved_id, None)
            self._overlays_by_plugin.pop(resolved_id, None)
            self._badges_by_plugin.pop(resolved_id, None)
            self._save_state()

    def update_source(self, plugin_id: str, source: str) -> dict[str, Any]:
        """Validate AST and overwrite an existing plugin file atomically."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        errors = validate_plugin_source(source)
        if errors:
            raise PluginValidationError(errors)

        with self._lock:
            if not path.exists():
                raise PluginNotFoundError(f"Плагин '{resolved_id}' не найден.")
            path.write_text(source, encoding="utf-8")
            self._meta_cache.pop(resolved_id, None)
            summary = self._build_summary(resolved_id, path)
            return {
                "id": resolved_id,
                "filename": path.name,
                "ast_valid": True,
                "validation_errors": [],
                "plugin": summary,
            }

    def _execute_source_in_worker(
        self,
        *,
        plugin_id: str,
        filename: str,
        source: str,
        ticker: str,
        timeout_sec: float | None = None,
        persist_state: bool = True,
    ) -> PluginRunResult:
        """Run AST-validated ``source`` in the warm spawn worker with hard kill timeout."""
        validation_errors = validate_plugin_source(source)
        if validation_errors:
            result = PluginRunResult(
                plugin_id=plugin_id,
                status="BLOCKED",
                elapsed_ms=0,
                logs=[f"Блокировка AST: {err}" for err in validation_errors],
                error="; ".join(validation_errors),
            )
            if persist_state:
                with self._lock:
                    self._last_results[plugin_id] = result
            return result

        effective_timeout = (
            min(max(float(timeout_sec), 0.2), self._timeout_sec)
            if timeout_sec is not None
            else self._timeout_sec
        )
        clean_ticker = ticker.strip().upper().lstrip("@") or "SBER"
        ext_ctx = self._build_extension_context(clean_ticker)

        with self._worker_lock:
            proc, conn = self._ensure_worker_locked()
            worker_pid = proc.pid
            start = time.perf_counter()
            deadline = time.monotonic() + effective_timeout
            try:
                _send_pipe_json(
                    conn,
                    {
                        "type": "run",
                        "plugin_id": plugin_id,
                        "filename": filename,
                        "source": source,
                        "ticker": clean_ticker,
                        "extension_context": ext_ctx.to_dict(),
                    },
                )
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self._kill_worker_locked()
                        elapsed_ms = int((time.perf_counter() - start) * 1000)
                        timeout_msg = (
                            f"PLUGIN_TIMEOUT_KILLED: превышен лимит времени "
                            f"({effective_timeout:.2f} с), воркер PID={worker_pid} завершён."
                        )
                        self._record_incident(
                            event_type="PLUGIN_TIMEOUT_KILLED",
                            plugin_id=plugin_id,
                            ticker=clean_ticker,
                            pid=worker_pid,
                            reason=timeout_msg,
                        )
                        result = PluginRunResult(
                            plugin_id=plugin_id,
                            status="TIMEOUT",
                            elapsed_ms=elapsed_ms,
                            logs=[timeout_msg],
                            error=timeout_msg,
                        )
                        if persist_state:
                            with self._lock:
                                self._last_results[plugin_id] = result
                        return result

                    if not conn.poll(min(0.05, remaining)):
                        if not proc.is_alive():
                            self._kill_worker_locked()
                            elapsed_ms = int((time.perf_counter() - start) * 1000)
                            crash_msg = (
                                f"Воркер плагина (PID={worker_pid}) неожиданно завершился "
                                f"(exitcode={proc.exitcode})."
                            )
                            result = PluginRunResult(
                                plugin_id=plugin_id,
                                status="ERROR",
                                elapsed_ms=elapsed_ms,
                                logs=[crash_msg],
                                error=crash_msg,
                            )
                            if persist_state:
                                with self._lock:
                                    self._last_results[plugin_id] = result
                            return result
                        continue

                    msg = _recv_pipe_json(conn)
                    msg_type = msg.get("type")
                    if msg_type == "rpc":
                        raw_args = msg.get("args")
                        rpc_args = raw_args if isinstance(raw_args, dict) else {}
                        reply = self._handle_rpc(
                            str(msg.get("method") or ""),
                            rpc_args,
                        )
                        _send_pipe_json(conn, reply)
                        continue
                    if msg_type == "done":
                        elapsed_ms = int((time.perf_counter() - start) * 1000)
                        status_raw = str(msg.get("status") or "ERROR")
                        overlays = [
                            PluginOverlay(
                                plugin_id=str(o.get("plugin_id") or plugin_id),
                                ticker=str(o.get("ticker") or clean_ticker),
                                label=str(o.get("label") or ""),
                                price=str(o.get("price") or "0"),
                                color=str(o.get("color") or "#38bdf8"),
                                style=str(o.get("style") or "dashed"),
                            )
                            for o in (msg.get("overlays") or [])
                            if isinstance(o, dict)
                        ]
                        badges = [
                            PluginBadge(
                                plugin_id=str(b.get("plugin_id") or plugin_id),
                                ticker=str(b.get("ticker") or clean_ticker),
                                column=str(b.get("column") or ""),
                                value=str(b.get("value") or ""),
                                tone=str(b.get("tone") or "neutral"),
                            )
                            for b in (msg.get("badges") or [])
                            if isinstance(b, dict)
                        ]
                        drafts = [
                            dict(d, status="DRAFT")
                            for d in (msg.get("draft_proposals") or [])
                            if isinstance(d, dict)
                        ]
                        logs = [redact_secrets(str(line)) for line in (msg.get("logs") or [])]
                        err_val = (
                            redact_secrets(str(msg["error"]))
                            if msg.get("error") is not None
                            else None
                        )
                        result = PluginRunResult(
                            plugin_id=plugin_id,
                            status="OK" if status_raw == "OK" else "ERROR",
                            elapsed_ms=elapsed_ms,
                            logs=logs,
                            overlays=overlays,
                            badges=badges,
                            draft_proposals=drafts,
                            error=err_val,
                        )
                        if persist_state:
                            with self._lock:
                                self._last_results[plugin_id] = result
                                if result.status == "OK":
                                    self._overlays_by_plugin[plugin_id] = list(overlays)
                                    self._badges_by_plugin[plugin_id] = list(badges)
                        return result
            except (EOFError, OSError, ValueError) as exc:
                self._kill_worker_locked()
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                err_text = redact_secrets(f"Ошибка IPC песочницы плагинов: {exc}")
                result = PluginRunResult(
                    plugin_id=plugin_id,
                    status="ERROR",
                    elapsed_ms=elapsed_ms,
                    logs=[err_text],
                    error=err_text,
                )
                if persist_state:
                    with self._lock:
                        self._last_results[plugin_id] = result
                return result

    def dry_run_source(
        self,
        plugin_id: str,
        source: str,
        *,
        ticker: str = "SBER",
        timeout_sec: float = 3.0,
    ) -> PluginRunResult:
        """AST-validate and dry-run plugin source in spawn sandbox without writing to disk."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        validation_errors = validate_plugin_source(source)
        if validation_errors:
            return PluginRunResult(
                plugin_id=resolved_id,
                status="BLOCKED",
                elapsed_ms=0,
                logs=[f"Блокировка AST: {err}" for err in validation_errors],
                error="; ".join(validation_errors),
            )
        parsed_meta = _extract_meta_ast(resolved_id, source)
        if parsed_meta is None:
            err = "Синтаксическая ошибка в исходном коде плагина."
            return PluginRunResult(
                plugin_id=resolved_id,
                status="BLOCKED",
                elapsed_ms=0,
                logs=[err],
                error=err,
            )
        _, has_run = parsed_meta
        if not has_run:
            err = "Плагин должен определять функцию run(ctx, ticker='SBER')."
            return PluginRunResult(
                plugin_id=resolved_id,
                status="BLOCKED",
                elapsed_ms=0,
                logs=[err],
                error=err,
            )
        return self._execute_source_in_worker(
            plugin_id=resolved_id,
            filename=path.name,
            source=source,
            ticker=ticker,
            timeout_sec=min(max(float(timeout_sec), 0.2), 3.0),
            persist_state=False,
        )

    async def dry_run_source_async(
        self,
        plugin_id: str,
        source: str,
        *,
        ticker: str = "SBER",
        timeout_sec: float = 3.0,
    ) -> PluginRunResult:
        """Async wrapper around ``dry_run_source`` running outside the event loop."""
        return await asyncio.to_thread(
            self.dry_run_source,
            plugin_id,
            source,
            ticker=ticker,
            timeout_sec=timeout_sec,
        )

    def run_plugin(self, plugin_id: str, ticker: str = "SBER") -> PluginRunResult:
        """Execute a plugin inside a warm spawned child process with hard kill timeout."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        with self._lock:
            if not path.exists():
                raise PluginNotFoundError(f"Плагин '{resolved_id}' не найден.")
            source = path.read_text(encoding="utf-8")

        return self._execute_source_in_worker(
            plugin_id=resolved_id,
            filename=path.name,
            source=source,
            ticker=ticker,
            persist_state=True,
        )

    async def run_plugin_async(self, plugin_id: str, ticker: str = "SBER") -> PluginRunResult:
        """Run a plugin in the spawn worker without blocking the FastAPI event loop."""
        return await asyncio.to_thread(self.run_plugin, plugin_id, ticker)

    def get_overlays(self, ticker: str) -> list[dict[str, Any]]:
        """Return cached chart overlays for ``ticker`` from all enabled plugins."""
        clean_ticker = ticker.strip().upper().lstrip("@")
        if not clean_ticker:
            return []
        with self._lock:
            result: list[dict[str, Any]] = []
            for plugin_id, overlays in self._overlays_by_plugin.items():
                if not self._enabled.get(plugin_id, True):
                    continue
                for overlay in overlays:
                    if overlay.ticker == clean_ticker:
                        result.append(overlay.to_dict())
            return result

    def get_screener_badges(self) -> dict[str, dict[str, dict[str, Any]]]:
        """Return screener badge mapping: ``ticker -> {column: {value, tone, plugin_id}}``."""
        with self._lock:
            out: dict[str, dict[str, dict[str, Any]]] = {}
            for plugin_id, badges in self._badges_by_plugin.items():
                if not self._enabled.get(plugin_id, True):
                    continue
                for badge in badges:
                    ticker_map = out.setdefault(badge.ticker, {})
                    ticker_map[badge.column] = {
                        "value": badge.value,
                        "tone": badge.tone,
                        "plugin_id": badge.plugin_id,
                    }
            return out
