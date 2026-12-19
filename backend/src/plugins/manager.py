"""Safe AST-validated Python plugin loader, sandbox runner, and state manager."""

from __future__ import annotations

import ast
import builtins
import json
import re
import threading
import time
import traceback
import types
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from pathlib import Path
from typing import Any

from src.core.config import REPO_ROOT
from src.core.logging import redact_secrets
from src.plugins.sdk import (
    BondsProvider,
    CandlesProvider,
    DraftProposer,
    MicrostructureProvider,
    PluginBadge,
    PluginContext,
    PluginMeta,
    PluginOverlay,
    PluginRunResult,
    PortfolioProvider,
    QuoteProvider,
)

PLUGIN_FILENAME_RE = re.compile(r"^[a-z0-9_]+\.py$")
PLUGIN_ID_RE = re.compile(r"^[a-z0-9_]+$")
DEFAULT_TIMEOUT_SEC = 3.0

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


class PluginManager:
    """Manages discovery, AST validation, editing, and sandboxed execution of plugins."""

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
        draft_proposer: DraftProposer | None = None,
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
        self._draft_proposer = draft_proposer

        self._lock = threading.RLock()
        self._enabled: dict[str, bool] = {}
        self._overlays_by_plugin: dict[str, list[PluginOverlay]] = {}
        self._badges_by_plugin: dict[str, list[PluginBadge]] = {}
        self._last_results: dict[str, PluginRunResult] = {}
        self._meta_cache: dict[str, tuple[int, int, PluginMeta, list[str], bool]] = {}

        self._load_state()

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
            try:
                module = _compile_and_exec_plugin(plugin_id, source, path.name)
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

    def run_plugin(self, plugin_id: str, ticker: str = "SBER") -> PluginRunResult:
        """Execute a plugin in an isolated context with AST check and hard timeout."""
        resolved_id, path = self._resolve_plugin_path(plugin_id)
        with self._lock:
            if not path.exists():
                raise PluginNotFoundError(f"Плагин '{resolved_id}' не найден.")
            source = path.read_text(encoding="utf-8")

        start = time.perf_counter()
        validation_errors = validate_plugin_source(source)
        if validation_errors:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            result = PluginRunResult(
                plugin_id=resolved_id,
                status="BLOCKED",
                elapsed_ms=elapsed_ms,
                logs=[f"Блокировка AST: {err}" for err in validation_errors],
                error="; ".join(validation_errors),
            )
            with self._lock:
                self._last_results[resolved_id] = result
            return result

        ctx = PluginContext(
            plugin_id=resolved_id,
            active_ticker=ticker,
            quote_provider=self._quote_provider,
            candles_provider=self._candles_provider,
            microstructure_provider=self._microstructure_provider,
            bonds_provider=self._bonds_provider,
            portfolio_provider=self._portfolio_provider,
            draft_proposer=self._draft_proposer,
        )

        def _invoke() -> None:
            module = _compile_and_exec_plugin(resolved_id, source, path.name)
            run_fn = getattr(module, "run", None)
            if not callable(run_fn):
                raise TypeError("Плагин должен экспортировать функцию run(ctx, ticker='SBER').")
            run_fn(ctx, ticker=ctx.active_ticker)

        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"plugin-{resolved_id}")
        future = executor.submit(_invoke)
        try:
            future.result(timeout=self._timeout_sec)
        except FuturesTimeoutError:
            future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            timeout_msg = f"Превышен лимит времени выполнения ({self._timeout_sec:.1f} с)."
            logs = ctx.logs
            logs.append(timeout_msg)
            result = PluginRunResult(
                plugin_id=resolved_id,
                status="TIMEOUT",
                elapsed_ms=elapsed_ms,
                logs=logs,
                overlays=ctx.overlays,
                badges=ctx.badges,
                draft_proposals=ctx.draft_proposals,
                error=timeout_msg,
            )
            with self._lock:
                self._last_results[resolved_id] = result
            return result
        except Exception as exc:  # noqa: BLE001
            executor.shutdown(wait=False, cancel_futures=True)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            tb_tail = traceback.format_exc(limit=3).strip().splitlines()
            tb_summary = tb_tail[-1] if tb_tail else f"{type(exc).__name__}: {exc}"
            err_text = redact_secrets(tb_summary)
            logs = ctx.logs
            logs.append(f"Ошибка выполнения: {err_text}")
            result = PluginRunResult(
                plugin_id=resolved_id,
                status="ERROR",
                elapsed_ms=elapsed_ms,
                logs=logs,
                overlays=ctx.overlays,
                badges=ctx.badges,
                draft_proposals=ctx.draft_proposals,
                error=err_text,
            )
            with self._lock:
                self._last_results[resolved_id] = result
            return result
        else:
            executor.shutdown(wait=False)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            result = PluginRunResult(
                plugin_id=resolved_id,
                status="OK",
                elapsed_ms=elapsed_ms,
                logs=ctx.logs,
                overlays=ctx.overlays,
                badges=ctx.badges,
                draft_proposals=ctx.draft_proposals,
                error=None,
            )
            with self._lock:
                self._last_results[resolved_id] = result
                self._overlays_by_plugin[resolved_id] = list(ctx.overlays)
                self._badges_by_plugin[resolved_id] = list(ctx.badges)
            return result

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
