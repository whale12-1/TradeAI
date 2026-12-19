"""Stage 8 per-module disk usage computation and safe cache purging."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from src.core.modules import MODULES, MODULES_BY_ID, ModuleRegistry, UnknownModuleError

_PROTECTED_NAMES: frozenset[str] = frozenset(
    {
        "tradecursor.db",
        "tradecursor.db-wal",
        "tradecursor.db-shm",
        "tradecursor.db-journal",
        ".env",
        ".env.local",
        "secrets",
        "keys",
        "vault",
    }
)


class UnsafeStoragePathError(ValueError):
    """Raised when a storage path escapes data_dir or targets protected operational files."""


def format_bytes_ru(num_bytes: int) -> str:
    """Format byte size in Russian locale units (Б / КБ / МБ / ГБ)."""
    value = max(0, int(num_bytes))
    if value < 1024:
        return f"{value} Б"
    kb = value / 1024
    if kb < 1024:
        return f"{kb:.1f}".replace(".", ",") + " КБ"
    mb = kb / 1024
    if mb < 1024:
        return f"{mb:.1f}".replace(".", ",") + " МБ"
    gb = mb / 1024
    return f"{gb:.2f}".replace(".", ",") + " ГБ"


def _is_protected_file(path: Path) -> bool:
    name_low = path.name.lower()
    if name_low in _PROTECTED_NAMES:
        return True
    return name_low.endswith(".db") and name_low.startswith("tradecursor")


def _measure_path(target: Path) -> tuple[int, int]:
    """Return (bytes, file_count) for a file or directory, excluding protected files."""
    if not target.exists():
        return 0, 0
    if target.is_file():
        if _is_protected_file(target):
            return 0, 0
        try:
            return int(target.stat().st_size), 1
        except OSError:
            return 0, 0
    total_bytes = 0
    total_files = 0
    if target.is_dir():
        for entry in target.rglob("*"):
            if not entry.is_file() or _is_protected_file(entry):
                continue
            try:
                total_bytes += int(entry.stat().st_size)
                total_files += 1
            except OSError:
                continue
    return total_bytes, total_files


class StorageManager:
    """Computes real disk usage per Stage 8 module and safely purges module caches."""

    def __init__(self, data_dir: Path, module_registry: ModuleRegistry) -> None:
        self._data_dir = data_dir.resolve()
        self._module_registry = module_registry

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def resolve_safe_storage_path(self, rel_path: str) -> Path:
        """Resolve a module-relative path and enforce strict containment inside data_dir."""
        raw = rel_path.strip()
        if not raw:
            raise UnsafeStoragePathError("Путь хранилища не может быть пустым.")
        rel_obj = Path(raw)
        if rel_obj.is_absolute():
            raise UnsafeStoragePathError(f"Абсолютные пути запрещены: {raw}")
        if ".." in rel_obj.parts:
            raise UnsafeStoragePathError(f"Выход за пределы data_dir запрещён: {raw}")

        resolved = (self._data_dir / rel_obj).resolve()
        if resolved == self._data_dir:
            raise UnsafeStoragePathError("Операция над корневым каталогом data_dir запрещена.")
        try:
            resolved.relative_to(self._data_dir)
        except ValueError as exc:
            raise UnsafeStoragePathError(
                f"Путь '{raw}' выходит за пределы каталога данных."
            ) from exc

        for part in resolved.relative_to(self._data_dir).parts:
            if part.lower() in _PROTECTED_NAMES:
                raise UnsafeStoragePathError(f"Доступ к защищённому ресурсу запрещён: {raw}")
        if _is_protected_file(resolved):
            raise UnsafeStoragePathError(f"Доступ к защищённому файлу запрещён: {raw}")
        return resolved

    def get_module_usage(self, module_id: str) -> dict[str, Any]:
        """Compute current disk usage for a single registered module."""
        manifest = MODULES_BY_ID.get(module_id)
        if manifest is None:
            raise UnknownModuleError(f"Неизвестный модуль: {module_id}")
        enabled_ids = self._module_registry.enabled_module_ids()
        retention_map = self._module_registry.get_retention_days_map()
        total_bytes = 0
        total_files = 0
        for rel in manifest.storage_paths:
            target = self.resolve_safe_storage_path(rel)
            b, f = _measure_path(target)
            total_bytes += b
            total_files += f
        return {
            "module_id": manifest.id,
            "name_ru": manifest.name_ru,
            "enabled": manifest.id in enabled_ids,
            "paths": list(manifest.storage_paths),
            "bytes": total_bytes,
            "formatted": format_bytes_ru(total_bytes),
            "files_count": total_files,
            "retention_days": retention_map.get(manifest.id, manifest.default_retention_days),
            "can_purge": len(manifest.storage_paths) > 0,
        }

    def get_usage(self) -> dict[str, Any]:
        """Return aggregated disk usage across all modules (never counting operational DB)."""
        enabled_ids = self._module_registry.enabled_module_ids()
        retention_map = self._module_registry.get_retention_days_map()
        modules_usage: list[dict[str, Any]] = []
        grand_total_bytes = 0
        grand_total_files = 0
        for mod in MODULES:
            mod_bytes = 0
            mod_files = 0
            for rel in mod.storage_paths:
                target = self.resolve_safe_storage_path(rel)
                b, f = _measure_path(target)
                mod_bytes += b
                mod_files += f
            grand_total_bytes += mod_bytes
            grand_total_files += mod_files
            modules_usage.append(
                {
                    "module_id": mod.id,
                    "name_ru": mod.name_ru,
                    "enabled": mod.id in enabled_ids,
                    "paths": list(mod.storage_paths),
                    "bytes": mod_bytes,
                    "formatted": format_bytes_ru(mod_bytes),
                    "files_count": mod_files,
                    "retention_days": retention_map.get(mod.id, mod.default_retention_days),
                    "can_purge": len(mod.storage_paths) > 0,
                }
            )
        return {
            "data_dir": str(self._data_dir),
            "modules": modules_usage,
            "total_bytes": grand_total_bytes,
            "total_formatted": format_bytes_ru(grand_total_bytes),
            "total_files_count": grand_total_files,
        }

    def purge_module_cache(self, module_id: str) -> dict[str, Any]:
        """Safely delete only the files/directories declared in the module's storage_paths."""
        manifest = MODULES_BY_ID.get(module_id)
        if manifest is None:
            raise UnknownModuleError(f"Неизвестный модуль: {module_id}")

        freed_bytes = 0
        removed_files = 0
        for rel in manifest.storage_paths:
            target = self.resolve_safe_storage_path(rel)
            if not target.exists():
                continue
            if target.is_file():
                if _is_protected_file(target):
                    continue
                try:
                    freed_bytes += int(target.stat().st_size)
                    target.unlink()
                    removed_files += 1
                except OSError:
                    continue
            elif target.is_dir():
                for child in list(target.iterdir()):
                    child_resolved = child.resolve()
                    try:
                        child_resolved.relative_to(self._data_dir)
                    except ValueError as exc:
                        raise UnsafeStoragePathError(
                            f"Обнаружен небезопасный путь при очистке: {child.name}"
                        ) from exc
                    if _is_protected_file(child):
                        continue
                    if child.is_file() or child.is_symlink():
                        try:
                            if child.is_file():
                                freed_bytes += int(child.stat().st_size)
                            child.unlink()
                            removed_files += 1
                        except OSError:
                            continue
                    elif child.is_dir():
                        b, f = _measure_path(child)
                        has_protected = any(
                            _is_protected_file(p) for p in child.rglob("*") if p.is_file()
                        )
                        if has_protected:
                            continue
                        shutil.rmtree(child)
                        freed_bytes += b
                        removed_files += f
                target.mkdir(parents=True, exist_ok=True)

        return {
            "module_id": manifest.id,
            "freed_bytes": freed_bytes,
            "freed_formatted": format_bytes_ru(freed_bytes),
            "removed_files": removed_files,
            "paths": list(manifest.storage_paths),
        }
