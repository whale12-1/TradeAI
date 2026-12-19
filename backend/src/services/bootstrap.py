"""Wave 1 unified bootstrap payload aggregator and non-blocking background warmup."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import asdict, is_dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from src.core.config import Settings
from src.core.logging import redact_secrets
from src.domain.universe import DEFAULT_TICKER_META
from src.services.hardware import HardwareTelemetryService

logger = logging.getLogger(__name__)

_DEFAULT_CACHE_TTL_SEC = 15.0


def _serialize_json_safe(value: Any) -> Any:
    """Recursively convert Decimals, datetimes, Pydantic models, and dataclasses to JSON types."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return _serialize_json_safe(value.model_dump(mode="json"))
    if is_dataclass(value) and not isinstance(value, type):
        return _serialize_json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(k): _serialize_json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_serialize_json_safe(item) for item in value]
    return value


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _overlay_storage_into_modules_status(
    modules_status: dict[str, Any],
    storage_summary: dict[str, Any] | None,
) -> dict[str, Any]:
    if not storage_summary:
        return modules_status
    usage_by_id: dict[str, dict[str, Any]] = {}
    for item in storage_summary.get("modules", []) or []:
        if isinstance(item, dict) and item.get("module_id"):
            usage_by_id[str(item["module_id"])] = item

    merged = dict(modules_status)
    merged["total_storage_bytes"] = int(storage_summary.get("total_bytes", 0))
    if storage_summary.get("total_formatted") is not None:
        merged["total_storage_formatted"] = str(storage_summary["total_formatted"])

    raw_modules = modules_status.get("modules")
    if isinstance(raw_modules, list):
        enriched_modules: list[Any] = []
        for entry in raw_modules:
            if not isinstance(entry, dict):
                enriched_modules.append(entry)
                continue
            mod_id = str(entry.get("id") or "")
            usage = usage_by_id.get(mod_id)
            if usage is None:
                enriched_modules.append(entry)
                continue
            enriched_modules.append(
                {
                    **entry,
                    "storage_bytes": int(usage.get("bytes") or entry.get("storage_bytes") or 0),
                    "storage_formatted": str(
                        usage.get("formatted", entry.get("storage_formatted", "0 Б"))
                    ),
                    "storage_files_count": int(
                        usage.get("files_count") or entry.get("storage_files_count") or 0
                    ),
                }
            )
        merged["modules"] = enriched_modules
    return merged


class BootstrapService:
    """Assembles the single-request `/api/v1/bootstrap` snapshot with RAM caching & warmup."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        hub: Any,
        hardware_service: HardwareTelemetryService,
        ml_service: Any | None = None,
        model_hub: Any | None = None,
        module_registry: Any | None = None,
        storage_manager: Any | None = None,
        order_service: Any | None = None,
        news_radar: Any | None = None,
        copilot_service: Any | None = None,
        wide_feed: Any | None = None,
        market_store: Any | None = None,
        bonds_service: Any | None = None,
        allow_live_moex: bool = True,
        app_version: str = "0.1.0",
        cache_ttl_sec: float = _DEFAULT_CACHE_TTL_SEC,
    ) -> None:
        self._settings = settings
        self._hub = hub
        self._hardware_service = hardware_service
        self._ml_service = ml_service
        self._model_hub = model_hub
        self._module_registry = module_registry
        self._storage_manager = storage_manager
        self._order_service = order_service
        self._news_radar = news_radar
        self._copilot_service = copilot_service
        self._wide_feed = wide_feed
        self._market_store = market_store
        self._bonds_service = bonds_service
        self._allow_live_moex = allow_live_moex
        self._app_version = app_version
        self._cache_ttl_sec = max(0.0, float(cache_ttl_sec))

        self._market_stats_cache: tuple[float, dict[str, Any]] | None = None
        self._storage_cache: tuple[float, dict[str, Any]] | None = None
        self._news_badge_cache: tuple[float, int] | None = None
        self._ml_regimes_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._bonds_count_cache: tuple[float, int] | None = None

        self._warmup_tasks: list[asyncio.Task[None]] = []

    def invalidate_cache(self) -> None:
        """Clear cached slow bootstrap sections."""
        self._market_stats_cache = None
        self._storage_cache = None
        self._news_badge_cache = None
        self._ml_regimes_cache = None
        self._bonds_count_cache = None

    def _is_fresh(self, entry: tuple[float, Any] | None) -> bool:
        return entry is not None and (time.monotonic() - entry[0]) < self._cache_ttl_sec

    async def _get_market_stats_cached(self) -> dict[str, Any]:
        if self._is_fresh(self._market_stats_cache) and self._market_stats_cache is not None:
            return self._market_stats_cache[1]
        stats: dict[str, Any] = {}
        try:
            if self._hub is not None and hasattr(self._hub, "get_market_stats"):
                raw = await asyncio.to_thread(self._hub.get_market_stats)
                serialized = _serialize_json_safe(raw)
                stats = serialized if isinstance(serialized, dict) else {}
            elif self._market_store is not None and hasattr(self._market_store, "get_stats"):
                raw = await asyncio.to_thread(self._market_store.get_stats)
                serialized = _serialize_json_safe(raw)
                stats = serialized if isinstance(serialized, dict) else {}
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap market_stats unavailable: %s", redact_secrets(str(exc)))
            stats = self._market_stats_cache[1] if self._market_stats_cache is not None else {}
        self._market_stats_cache = (time.monotonic(), stats)
        return stats

    async def _get_storage_summary_cached(self) -> dict[str, Any] | None:
        if self._storage_manager is None or not hasattr(self._storage_manager, "get_usage"):
            return None
        if self._is_fresh(self._storage_cache) and self._storage_cache is not None:
            return self._storage_cache[1]
        try:
            raw = await asyncio.to_thread(self._storage_manager.get_usage)
            serialized = _serialize_json_safe(raw)
            if isinstance(serialized, dict):
                self._storage_cache = (time.monotonic(), serialized)
                return serialized
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap storage_summary unavailable: %s", redact_secrets(str(exc)))
            if self._storage_cache is not None:
                return self._storage_cache[1]
        return None

    async def _get_news_badge_count_cached(self) -> int:
        if self._news_radar is None:
            return 0
        if self._is_fresh(self._news_badge_cache) and self._news_badge_cache is not None:
            return self._news_badge_cache[1]
        count = 0
        try:
            if hasattr(self._news_radar, "get_badge_count"):
                raw = await _maybe_await(self._news_radar.get_badge_count())
                count = int(raw or 0)
            elif hasattr(self._news_radar, "list_news"):
                items = await asyncio.to_thread(
                    self._news_radar.list_news,
                    shock_level="HIGH",
                    hours=24,
                    limit=100,
                )
                count = len(items) if isinstance(items, list | tuple) else 0
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap news_badge_count unavailable: %s", redact_secrets(str(exc)))
            count = self._news_badge_cache[1] if self._news_badge_cache is not None else 0
        self._news_badge_cache = (time.monotonic(), count)
        return count

    async def _get_ml_regimes_cached(self) -> list[dict[str, Any]]:
        if self._ml_service is None:
            return []
        if self._is_fresh(self._ml_regimes_cache) and self._ml_regimes_cache is not None:
            return self._ml_regimes_cache[1]
        regimes: list[dict[str, Any]] = []
        try:
            getter = getattr(self._ml_service, "get_regimes", None) or getattr(
                self._ml_service, "get_all_regimes", None
            )
            if callable(getter):
                raw = await asyncio.to_thread(getter)
                serialized = _serialize_json_safe(raw)
                if isinstance(serialized, list):
                    regimes = serialized
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap ml_regimes unavailable: %s", redact_secrets(str(exc)))
            regimes = self._ml_regimes_cache[1] if self._ml_regimes_cache is not None else []
        self._ml_regimes_cache = (time.monotonic(), regimes)
        return regimes

    async def _get_bonds_count_cached(self) -> int:
        if self._bonds_service is None or not hasattr(self._bonds_service, "list_bonds"):
            return 0
        if self._is_fresh(self._bonds_count_cache) and self._bonds_count_cache is not None:
            return self._bonds_count_cache[1]
        count = 0
        try:
            bonds = await asyncio.to_thread(self._bonds_service.list_bonds)
            count = len(bonds) if isinstance(bonds, list | tuple) else 0
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap bonds_count unavailable: %s", redact_secrets(str(exc)))
            count = self._bonds_count_cache[1] if self._bonds_count_cache is not None else 0
        self._bonds_count_cache = (time.monotonic(), count)
        return count

    def _build_modules_status(self, storage_summary: dict[str, Any] | None) -> dict[str, Any]:
        if self._module_registry is None:
            return {}
        try:
            if hasattr(self._module_registry, "get_status_payload"):
                raw = self._module_registry.get_status_payload()
            elif hasattr(self._module_registry, "list_status"):
                raw = self._module_registry.list_status(storage_manager=None)
            elif hasattr(self._module_registry, "get_status"):
                raw = self._module_registry.get_status()
            else:
                return {}
            data = _serialize_json_safe(raw)
            if not isinstance(data, dict):
                return {}
            return _overlay_storage_into_modules_status(data, storage_summary)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap modules_status unavailable: %s", redact_secrets(str(exc)))
            return {}

    def _build_workspaces(self) -> dict[str, Any]:
        if self._module_registry is None or not hasattr(self._module_registry, "list_workspaces"):
            return {"workspaces": []}
        try:
            raw = self._module_registry.list_workspaces()
            data = _serialize_json_safe(raw)
            if isinstance(data, dict) and "workspaces" in data:
                return data
            return {"workspaces": data if isinstance(data, list) else []}
        except Exception as exc:  # noqa: BLE001
            logger.debug("Bootstrap workspaces unavailable: %s", redact_secrets(str(exc)))
            return {"workspaces": []}

    def _build_hardware_payload(self) -> dict[str, Any]:
        telemetry = self._hardware_service.get_cached_sync()
        ml_status: dict[str, Any] = {}
        if self._ml_service is not None and hasattr(self._ml_service, "get_status"):
            try:
                raw_ml = self._ml_service.get_status()
                serialized_ml = _serialize_json_safe(raw_ml)
                if isinstance(serialized_ml, dict):
                    ml_status = serialized_ml
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap ml_status unavailable: %s", redact_secrets(str(exc)))
        return {
            "hardware": telemetry.model_dump(mode="json"),
            "ml_status": ml_status,
        }

    async def _build_tickers_summary(self) -> dict[str, Any]:
        watchlist: list[dict[str, Any]] = []
        if self._hub is not None:
            try:
                if hasattr(self._hub, "get_tickers"):
                    quotes = await _maybe_await(self._hub.get_tickers())
                else:
                    quotes = []
                serialized = _serialize_json_safe(quotes)
                if isinstance(serialized, list):
                    watchlist = serialized
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap tickers unavailable: %s", redact_secrets(str(exc)))
                cache = getattr(self._hub, "_quote_cache", None)
                if isinstance(cache, dict):
                    serialized_cache = _serialize_json_safe(list(cache.values()))
                    if isinstance(serialized_cache, list):
                        watchlist = serialized_cache

        universe_counts: dict[str, int]
        if self._wide_feed is not None and hasattr(self._wide_feed, "get_universe_counts"):
            try:
                raw_counts = await _maybe_await(self._wide_feed.get_universe_counts())
                if isinstance(raw_counts, dict):
                    universe_counts = {
                        "stocks": int(raw_counts.get("stocks", 0)),
                        "futures": int(raw_counts.get("futures", 0)),
                        "bonds": int(raw_counts.get("bonds", 0)),
                    }
                else:
                    universe_counts = await self._fallback_universe_counts(watchlist)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap universe_counts unavailable: %s", redact_secrets(str(exc)))
                universe_counts = await self._fallback_universe_counts(watchlist)
        else:
            universe_counts = await self._fallback_universe_counts(watchlist)

        return {
            "watchlist": watchlist,
            "universe_counts": universe_counts,
        }

    async def _fallback_universe_counts(self, watchlist: list[dict[str, Any]]) -> dict[str, int]:
        stocks = 0
        futures = 0
        for item in watchlist:
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or "").upper()
            asset_class = str(item.get("asset_class") or "").lower()
            if not asset_class:
                meta = DEFAULT_TICKER_META.get(ticker)
                asset_class = str(meta.asset_class).lower() if meta is not None else "stock"
            if asset_class == "futures":
                futures += 1
            elif asset_class == "stock":
                stocks += 1
        bonds = await self._get_bonds_count_cached()
        return {"stocks": stocks, "futures": futures, "bonds": bonds}

    async def build_bootstrap_payload(self) -> dict[str, Any]:
        """Assemble the full startup state snapshot in a single non-blocking call."""
        # Kick off hardware warmup if cold without blocking the response.
        if not self._hardware_service.is_warm:
            try:
                await self._hardware_service.warmup()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Hardware warmup trigger failed: %s", redact_secrets(str(exc)))

        (
            market_stats,
            storage_summary,
            news_badge_count,
            ml_regimes,
            tickers_summary,
        ) = await asyncio.gather(
            self._get_market_stats_cached(),
            self._get_storage_summary_cached(),
            self._get_news_badge_count_cached(),
            self._get_ml_regimes_cached(),
            self._build_tickers_summary(),
        )

        # Health
        active_mode = getattr(self._hub, "active_mode", None)
        if active_mode is None:
            broker_mode_value = "paper"
        elif hasattr(active_mode, "value"):
            broker_mode_value = str(active_mode.value)
        else:
            broker_mode_value = str(active_mode)
        trading_halted = False
        if self._hub is not None and hasattr(self._hub, "is_trading_halted"):
            try:
                trading_halted = bool(self._hub.is_trading_halted())
            except Exception:  # noqa: BLE001
                trading_halted = False
        app_name = self._settings.app_name if self._settings is not None else "TradeCursor"
        session_token = self._settings.session_token if self._settings is not None else None
        auth_required = bool(session_token and session_token.strip())
        health = {
            "status": "ok",
            "app": app_name,
            "version": self._app_version,
            "broker_mode": broker_mode_value,
            "trading_halted": trading_halted,
            "auth_required": auth_required,
            "market_stats": market_stats,
        }

        # Portfolio & broker/risk/feed statuses
        portfolio: dict[str, Any] | None = None
        if self._hub is not None and hasattr(self._hub, "get_portfolio"):
            try:
                raw_portfolio = await _maybe_await(self._hub.get_portfolio())
                serialized_p = _serialize_json_safe(raw_portfolio)
                if isinstance(serialized_p, dict):
                    portfolio = serialized_p
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap portfolio unavailable: %s", redact_secrets(str(exc)))
                portfolio = None

        broker_status: dict[str, Any] = {}
        if self._hub is not None and hasattr(self._hub, "get_broker_status"):
            try:
                raw_bs = _serialize_json_safe(self._hub.get_broker_status())
                if isinstance(raw_bs, dict):
                    broker_status = raw_bs
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap broker_status unavailable: %s", redact_secrets(str(exc)))

        risk_status: dict[str, Any] = {}
        if self._hub is not None and hasattr(self._hub, "get_risk_status"):
            try:
                raw_rs = _serialize_json_safe(self._hub.get_risk_status())
                if isinstance(raw_rs, dict):
                    risk_status = raw_rs
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap risk_status unavailable: %s", redact_secrets(str(exc)))

        feed_status: dict[str, Any] = {}
        if self._hub is not None and hasattr(self._hub, "get_feed_status_payload"):
            try:
                raw_fs = _serialize_json_safe(self._hub.get_feed_status_payload())
                if isinstance(raw_fs, dict):
                    feed_status = raw_fs
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap feed_status unavailable: %s", redact_secrets(str(exc)))

        # Risk limits & session status & order diffs & trades
        risk_limits: dict[str, Any] | None = None
        if self._order_service is not None:
            limits_fn = getattr(self._order_service, "get_risk_settings", None) or getattr(
                self._order_service, "get_risk_limits", None
            )
            if callable(limits_fn):
                try:
                    raw_rl = _serialize_json_safe(limits_fn())
                    if isinstance(raw_rl, dict):
                        risk_limits = raw_rl
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Bootstrap risk_limits unavailable: %s", redact_secrets(str(exc)))

        session_status: dict[str, Any] | None = None
        if self._order_service is not None and hasattr(self._order_service, "get_session_status"):
            try:
                raw_ss = await _maybe_await(self._order_service.get_session_status())
                serialized_ss = _serialize_json_safe(raw_ss)
                if isinstance(serialized_ss, dict):
                    session_status = serialized_ss
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap session_status unavailable: %s", redact_secrets(str(exc)))

        order_diffs: list[dict[str, Any]] = []
        if self._order_service is not None:
            diffs_fn = getattr(self._order_service, "list_diffs", None) or getattr(
                self._order_service, "list_order_diffs", None
            )
            if callable(diffs_fn):
                try:
                    raw_diffs = _serialize_json_safe(diffs_fn(limit=50))
                    if isinstance(raw_diffs, list):
                        order_diffs = raw_diffs
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Bootstrap order_diffs unavailable: %s", redact_secrets(str(exc)))

        trades: list[dict[str, Any]] = []
        if self._order_service is not None and hasattr(self._order_service, "list_trades"):
            try:
                raw_trades = _serialize_json_safe(self._order_service.list_trades(limit=100))
                if isinstance(raw_trades, list):
                    trades = raw_trades
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap trades unavailable: %s", redact_secrets(str(exc)))

        # Active orders
        active_orders: list[dict[str, Any]] = []
        if self._hub is not None and hasattr(self._hub, "get_active_orders"):
            try:
                raw_orders = await _maybe_await(self._hub.get_active_orders())
                serialized_orders = _serialize_json_safe(raw_orders)
                if isinstance(serialized_orders, list):
                    active_orders = serialized_orders
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap active_orders unavailable: %s", redact_secrets(str(exc)))

        # Model Hub status (15s cached internally)
        models_status: dict[str, Any] | None = None
        if self._model_hub is not None and hasattr(self._model_hub, "get_status"):
            try:
                raw_ms = await _maybe_await(self._model_hub.get_status())
                serialized_ms = _serialize_json_safe(raw_ms)
                if isinstance(serialized_ms, dict):
                    models_status = serialized_ms
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap models_status unavailable: %s", redact_secrets(str(exc)))

        # Copilot history
        copilot_history: list[dict[str, Any]] = []
        if self._copilot_service is not None and hasattr(self._copilot_service, "get_history"):
            try:
                raw_ch = _serialize_json_safe(self._copilot_service.get_history(limit=100))
                if isinstance(raw_ch, list):
                    copilot_history = raw_ch
            except Exception as exc:  # noqa: BLE001
                logger.debug("Bootstrap copilot_history unavailable: %s", redact_secrets(str(exc)))

        return {
            "health": health,
            "modules_status": self._build_modules_status(storage_summary),
            "workspaces": self._build_workspaces(),
            "portfolio": portfolio,
            "broker_status": broker_status,
            "risk_status": risk_status,
            "risk_limits": risk_limits,
            "session_status": session_status,
            "feed_status": feed_status,
            "hardware": self._build_hardware_payload(),
            "models_status": models_status,
            "tickers_summary": tickers_summary,
            "storage_summary": storage_summary,
            "news_badge_count": news_badge_count,
            "active_orders": active_orders,
            "copilot_history": copilot_history,
            "ml_regimes": ml_regimes,
            "order_diffs": order_diffs,
            "trades": trades,
        }

    async def _safe_run(self, label: str, coro: Any) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("Warmup task '%s' failed: %s", label, redact_secrets(str(exc)))

    async def start_background_warmup(self) -> None:
        """Start non-blocking background warmup tasks for slow subsystems."""
        await self._hardware_service.warmup()

        if self._model_hub is not None and hasattr(self._model_hub, "get_status"):
            self._warmup_tasks.append(
                asyncio.create_task(self._safe_run("model_hub", self._model_hub.get_status()))
            )

        if (
            self._allow_live_moex
            and self._wide_feed is not None
            and hasattr(self._wide_feed, "warmup")
        ):
            self._warmup_tasks.append(
                asyncio.create_task(
                    self._safe_run("wide_feed", _maybe_await(self._wide_feed.warmup()))
                )
            )

        self._warmup_tasks.append(
            asyncio.create_task(
                self._safe_run("storage_summary", self._get_storage_summary_cached())
            )
        )
        self._warmup_tasks.append(
            asyncio.create_task(self._safe_run("market_stats", self._get_market_stats_cached()))
        )

    async def stop_background_warmup(self) -> None:
        """Cancel and await all background warmup tasks cleanly."""
        tasks = list(self._warmup_tasks)
        self._warmup_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._hardware_service.stop()
