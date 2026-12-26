"""Stage 8 modular terminal registry, profile presets, broker adapters, and workspaces."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.db.sqlite import ModuleStateRecord, UserWorkspaceRecord, utc_now
from src.domain.workspace_layout import (
    WorkspaceLayoutValidationError,
    is_modular_layout_payload,
    validate_legacy_workspace_layout,
    validate_modular_workspace_layout,
)

ModuleCategory = Literal["trading", "data", "analytics", "quik", "automation"]

DEFAULT_PROFILE_ID = "swing"

CORE_COPILOT_TOOLS: tuple[str, ...] = (
    "get_portfolio_summary",
    "get_ticker_snapshot",
    "get_risk_settings",
    "propose_order_diff",
    "get_trades_journal",
    "inspect_chart_selection",
    "propose_or_create_alert",
)

BROKER_ADAPTERS: tuple[dict[str, Any], ...] = (
    {
        "id": "paper",
        "name_ru": "Paper Broker (песочница)",
        "status": "active",
        "status_label_ru": "Активен",
        "configurable": False,
        "supports_orders": True,
        "supports_quotes": True,
        "supports_bonds": False,
        "description_ru": "Встроенный симулятор MOEX с виртуальным счётом 1 000 000 ₽.",
    },
    {
        "id": "tinvest",
        "name_ru": "Т-Инвестиции (T-Bank)",
        "status": "configurable",
        "status_label_ru": "Готов к настройке",
        "configurable": True,
        "supports_orders": True,
        "supports_quotes": True,
        "supports_bonds": True,
        "description_ru": (
            "Sandbox и Read-Only режимы через защищённое хранилище Windows Credential Manager."
        ),
    },
    {
        "id": "alor",
        "name_ru": "Алор Брокер",
        "status": "roadmap",
        "status_label_ru": "В планах",
        "configurable": False,
        "supports_orders": False,
        "supports_quotes": False,
        "supports_bonds": False,
        "description_ru": "Планируемый адаптер OpenAPI для акций, фьючерсов и облигаций MOEX.",
    },
    {
        "id": "finam",
        "name_ru": "Финам Trade API",
        "status": "roadmap",
        "status_label_ru": "В планах",
        "configurable": False,
        "supports_orders": False,
        "supports_quotes": False,
        "supports_bonds": False,
        "description_ru": "Планируемый адаптер Finam Trade API (gRPC/REST).",
    },
    {
        "id": "quik_bridge",
        "name_ru": "QUIK Bridge (QLua / Trans2QUIK)",
        "status": "roadmap",
        "status_label_ru": "В планах",
        "configurable": False,
        "supports_orders": False,
        "supports_quotes": False,
        "supports_bonds": False,
        "description_ru": (
            "Планируемый локальный мост к терминалу QUIK для совместимости со шлюзами."
        ),
    },
)


@dataclass(frozen=True, slots=True)
class ModuleManifest:
    """Declarative metadata for a toggleable TradeCursor module built on top of Core."""

    id: str
    name_ru: str
    description_ru: str
    category: ModuleCategory
    default_enabled: bool
    copilot_tools: tuple[str, ...]
    ui_slots: tuple[str, ...]
    storage_paths: tuple[str, ...]
    broker_adapters: tuple[dict[str, Any], ...] = ()
    default_retention_days: int = 90


@dataclass(frozen=True, slots=True)
class ProfilePreset:
    """One-click preset enabling a curated combination of modules."""

    id: str
    name_ru: str
    description_ru: str
    enabled_modules: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TerminalPreset:
    """Stage 15A modular terminal profile along the QUIK <-> full AI/Algo spectrum."""

    id: str
    name_ru: str
    short_label_ru: str
    description_ru: str
    enabled_modules: tuple[str, ...]
    copilot_enabled: bool
    bar_replay_enabled: bool


MODULES: tuple[ModuleManifest, ...] = (
    ModuleManifest(
        id="intraday_micro",
        name_ru="Интрадей 1m/5m/15m и микроструктура",
        description_ru=(
            "Минутные таймфреймы, VWAP/ORB, стакан + лента сделок, "
            "крупные плотности и сканер «В игре»."
        ),
        category="trading",
        default_enabled=True,
        copilot_tools=(
            "get_intraday_scanner",
            "get_microstructure_snapshot",
            "get_session_guard_status",
        ),
        ui_slots=(
            "sidebar.intraday",
            "chart.intraday_tf",
            "chart.microstructure",
            "orderbook.tape",
            "bottom.session_guard",
        ),
        storage_paths=(
            "market/candles_1m.parquet",
            "market/candles_5m.parquet",
            "market/candles_15m.parquet",
        ),
        default_retention_days=30,
    ),
    ModuleManifest(
        id="market_table",
        name_ru="Таблица текущих торгов (QUIK Screener)",
        description_ru=(
            "Табличный скринер MOEX в стиле QUIK с настраиваемыми колонками, "
            "сортировкой и фильтрами."
        ),
        category="quik",
        default_enabled=True,
        copilot_tools=("get_market_screener", "run_custom_screener"),
        ui_slots=("nav.market_table", "workspace.market_table"),
        storage_paths=(),
        default_retention_days=30,
    ),
    ModuleManifest(
        id="bonds_yield",
        name_ru="Облигации ОФЗ / ВДО",
        description_ru=(
            "Скринер облигаций с расчётом YTM, НКД, купонов, дюрации и спреда к ключевой ставке."
        ),
        category="data",
        default_enabled=False,
        copilot_tools=("get_bonds_screener",),
        ui_slots=("nav.bonds", "workspace.bonds"),
        storage_paths=("market/bonds_snapshot.parquet",),
        default_retention_days=30,
    ),
    ModuleManifest(
        id="conditional_orders",
        name_ru="Условные заявки",
        description_ru=(
            "Поддержка STOP_LIMIT с защитным спредом, связанных заявок OCO и TRAILING_STOP."
        ),
        category="trading",
        default_enabled=True,
        copilot_tools=(),
        ui_slots=("order.conditional_types", "bottom.conditional_orders"),
        storage_paths=(),
        default_retention_days=90,
    ),
    ModuleManifest(
        id="news_blackbox",
        name_ru="Новостной радар + Чёрный ящик",
        description_ru=(
            "Поток новостей MOEX/ЦБ РФ, детектор шоков и локальный архив снимков для Event-Study."
        ),
        category="data",
        default_enabled=True,
        copilot_tools=("get_news_radar", "get_blackbox_status"),
        ui_slots=("nav.news", "sidebar.news_radar", "settings.blackbox"),
        storage_paths=("blackbox",),
        default_retention_days=90,
    ),
    ModuleManifest(
        id="ml_xray",
        name_ru="ML-диагностика, Бэктест и Рентген счёта",
        description_ru=(
            "PyTorch 1D-CNN аналоги, лаборатория бэктестов, «Рентген счёта» (CatBoost) "
            "и LoRA Studio."
        ),
        category="analytics",
        default_enabled=True,
        copilot_tools=(
            "analyze_position_analogues",
            "get_market_regime",
            "analyze_stop_noise",
            "analyze_portfolio_correlations",
            "run_strategy_backtest",
            "get_account_xray_audit",
        ),
        ui_slots=(
            "nav.ml",
            "nav.backtest",
            "nav.xray",
            "nav.lora",
            "workspace.analytics",
        ),
        storage_paths=("models/ml", "datasets"),
        default_retention_days=180,
    ),
    ModuleManifest(
        id="python_sdk",
        name_ru="Python SDK (аналог QLua)",
        description_ru=(
            "Песочница пользовательских Python-расширений, индикаторов и алертов без автоторговли."
        ),
        category="automation",
        default_enabled=False,
        copilot_tools=(),
        ui_slots=("nav.python_sdk", "settings.python_sdk"),
        storage_paths=(),
        default_retention_days=90,
    ),
    ModuleManifest(
        id="bot_runner",
        name_ru="Торговые боты и Турнир",
        description_ru=(
            "Контур торговых ботов: 4 единые стратегии (ORB+RVOL, VWAP/EMA20 Pullback, "
            "Mean Reversion ±2σ, Dip Buy Sweep), Triple-Barrier реплей с честными издержками, "
            "сравнение Raw vs Gated и режимы STOPPED/SHADOW/PAPER/PAUSED/KILLED."
        ),
        category="automation",
        default_enabled=False,
        copilot_tools=(),
        ui_slots=("bottom.bots", "nav.bots_tournament"),
        storage_paths=(),
        default_retention_days=90,
    ),
    ModuleManifest(
        id="execution_pro",
        name_ru="Привод (клик по стакану, экспорт CSV)",
        description_ru=(
            "QUIK-привод: клик по цене стакана мгновенно создаёт предзаполненный LIMIT "
            "Order Diff, а Таблица торгов экспортируется в CSV с UTF-8 BOM для Excel."
        ),
        category="quik",
        default_enabled=False,
        copilot_tools=(),
        ui_slots=("orderbook.execution_pro", "workspace.market_table"),
        storage_paths=(),
        default_retention_days=30,
    ),
    ModuleManifest(
        id="multi_chart",
        name_ru="Мульти-график и поводыри (IMOEXF / CNY)",
        description_ru=(
            "Компактная сетка из двух графиков рядом: рабочий тикер и график-поводырь "
            "(IMOEXF / CNY) с синхронным таймфреймом."
        ),
        category="quik",
        default_enabled=False,
        copilot_tools=(),
        ui_slots=("chart.multi_chart",),
        storage_paths=(),
        default_retention_days=30,
    ),
)

MODULES_BY_ID: dict[str, ModuleManifest] = {m.id: m for m in MODULES}

PROFILES: tuple[ProfilePreset, ...] = (
    ProfilePreset(
        id="intraday",
        name_ru="Интрадей",
        description_ru=(
            "Минутные свечи, микроструктура, таблица торгов, условные заявки и новостной радар."
        ),
        enabled_modules=(
            "intraday_micro",
            "market_table",
            "conditional_orders",
            "news_blackbox",
        ),
    ),
    ProfilePreset(
        id="swing",
        name_ru="Свинг / Активный",
        description_ru=(
            "Таблица торгов, условные заявки, новости и полный контур ML / бэктестов / рентгена."
        ),
        enabled_modules=(
            "market_table",
            "conditional_orders",
            "news_blackbox",
            "ml_xray",
        ),
    ),
    ProfilePreset(
        id="bonds_investor",
        name_ru="Облигации и Инвестор",
        description_ru=(
            "Облегчённый профиль: таблица торгов, облигации ОФЗ/ВДО и новостной радар."
        ),
        enabled_modules=(
            "market_table",
            "bonds_yield",
            "news_blackbox",
        ),
    ),
    ProfilePreset(
        id="quik_pro",
        name_ru="QUIK Pro · Все модули",
        description_ru=(
            "Включает все 10 модулей терминала, включая ботов, привод и мульти-график."
        ),
        enabled_modules=tuple(m.id for m in MODULES),
    ),
)

PROFILES_BY_ID: dict[str, ProfilePreset] = {p.id: p for p in PROFILES}

TERMINAL_PRESETS: tuple[TerminalPreset, ...] = (
    TerminalPreset(
        id="pure_terminal",
        name_ru="Чистый терминал",
        short_label_ru="Чистый",
        description_ru=(
            "Только ручная торговля уровня QUIK: график, стакан, лента, OrderTicket, "
            "условные заявки, алерты, портфель и аудит. Copilot, боты, ML и новости выключены."
        ),
        enabled_modules=(
            "intraday_micro",
            "conditional_orders",
            "execution_pro",
        ),
        copilot_enabled=False,
        bar_replay_enabled=False,
    ),
    TerminalPreset(
        id="ai_pilot",
        name_ru="Трейдер + AI-пилот",
        short_label_ru="AI-пилот",
        description_ru=(
            "Чистый терминал + AI Copilot, Pre-Trade / Post-Trade коуч, новости, "
            "таблица торгов и умный скринер/алерты на естественном языке."
        ),
        enabled_modules=(
            "intraday_micro",
            "conditional_orders",
            "execution_pro",
            "market_table",
            "news_blackbox",
        ),
        copilot_enabled=True,
        bar_replay_enabled=False,
    ),
    TerminalPreset(
        id="full_algo",
        name_ru="Алго + Расширения",
        short_label_ru="Алго",
        description_ru=(
            "Все 10 модулей терминала: боты-сканеры, Walk-Forward, ML-режимы, "
            "Python-расширения (песочница) и Bar Replay Simulator."
        ),
        enabled_modules=tuple(m.id for m in MODULES),
        copilot_enabled=True,
        bar_replay_enabled=True,
    ),
)

TERMINAL_PRESETS_BY_ID: dict[str, TerminalPreset] = {p.id: p for p in TERMINAL_PRESETS}

DEFAULT_WORKSPACES: tuple[dict[str, Any], ...] = (
    {
        "id": "ws_trading",
        "name": "Торговый",
        "description": "Основное окно: график, стакан, лента и AI Copilot.",
        "view_type": "trading",
        "is_default": True,
        "sort_order": 0,
        "layout": {
            "view_type": "trading",
            "show_sidebar": True,
            "show_copilot": True,
            "show_bottom": True,
            "active_ticker": "SBER",
            "active_columns": ["ticker", "last_price", "change_pct", "volume_rub"],
        },
    },
    {
        "id": "ws_quik_table",
        "name": "Таблица торгов",
        "description": "Широкая таблица текущих торгов MOEX в стиле QUIK.",
        "view_type": "market_table",
        "is_default": True,
        "sort_order": 1,
        "layout": {
            "view_type": "market_table",
            "show_sidebar": False,
            "show_copilot": False,
            "show_bottom": True,
            "active_ticker": "SBER",
            "active_columns": [
                "ticker",
                "name",
                "last_price",
                "change_pct",
                "bid",
                "ask",
                "spread_bps",
                "volume_rub",
                "rvol",
            ],
        },
    },
    {
        "id": "ws_bonds",
        "name": "Облигации ОФЗ/ВДО",
        "description": "Скринер доходностей YTM, НКД, купонов и дюрации.",
        "view_type": "bonds",
        "is_default": True,
        "sort_order": 2,
        "layout": {
            "view_type": "bonds",
            "show_sidebar": True,
            "show_copilot": False,
            "show_bottom": False,
            "active_ticker": "SU26238RMFS4",
            "active_columns": [
                "secid",
                "shortname",
                "price_pct",
                "ytm_pct",
                "coupon_rub",
                "accrued_int",
                "duration_years",
                "spread_to_key_rate_bps",
            ],
        },
    },
    {
        "id": "ws_analytics",
        "name": "Анализ и ML",
        "description": "ML-аналоги, бэктест-лаборатория, рентген счёта и AI Copilot.",
        "view_type": "analytics",
        "is_default": True,
        "sort_order": 3,
        "layout": {
            "view_type": "analytics",
            "show_sidebar": True,
            "show_copilot": True,
            "show_bottom": True,
            "active_ticker": "SBER",
            "active_columns": ["ticker", "regime", "atr_pct", "change_pct"],
        },
    },
    {
        "id": "ws_autopilot",
        "name": "Автопилот",
        "description": "Фоновый рантайм ботов (PAPER / SANDBOX AUTO).",
        "view_type": "autopilot",
        "is_default": True,
        "sort_order": 4,
        "layout": {
            "view_type": "autopilot",
            "show_sidebar": False,
            "show_copilot": False,
            "show_bottom": False,
        },
    },
    {
        "id": "ws_options",
        "name": "Опционы",
        "description": (
            "Доска опционов FORTS (ROPD), IV Smile, греки Black-76 и конструктор стратегий."
        ),
        "view_type": "options",
        "is_default": True,
        "sort_order": 5,
        "layout": {
            "view_type": "options",
            "show_sidebar": False,
            "show_copilot": False,
            "show_bottom": False,
        },
    },
)

TOTAL_DECLARED_COPILOT_TOOLS: tuple[str, ...] = CORE_COPILOT_TOOLS + tuple(
    tool for mod in MODULES for tool in mod.copilot_tools
)


class UnknownModuleError(KeyError):
    """Raised when an operation references an unknown module id."""


class UnknownProfileError(KeyError):
    """Raised when an operation references an unknown profile preset id."""


class WorkspaceNotFoundError(KeyError):
    """Raised when an operation references an unknown workspace id."""


class WorkspaceConstraintError(ValueError):
    """Raised when a workspace mutation violates registry invariants."""


def _detect_matching_profile(enabled_ids: frozenset[str]) -> str | None:
    for preset in PROFILES:
        if frozenset(preset.enabled_modules) == enabled_ids:
            return preset.id
    return None


def _detect_matching_preset(enabled_ids: frozenset[str]) -> str | None:
    for preset in TERMINAL_PRESETS:
        if frozenset(preset.enabled_modules) == enabled_ids:
            return preset.id
    return None


def _format_bytes_simple(num_bytes: int) -> str:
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


def _workspace_row_to_dict(row: UserWorkspaceRecord) -> dict[str, Any]:
    layout_version = int(getattr(row, "layout_version", 0) or 0)
    raw_json = row.layout_json or ""
    if layout_version == 0 and raw_json.strip() in ("", "{}"):
        layout: dict[str, Any] | None = None
    else:
        try:
            parsed = json.loads(raw_json) if raw_json else {}
            layout = parsed if isinstance(parsed, dict) else (None if layout_version == 0 else {})
        except ValueError:
            layout = None if layout_version == 0 else {}
    created_at = (
        row.created_at.replace(tzinfo=UTC)
        if row.created_at.tzinfo is None
        else row.created_at.astimezone(UTC)
    )
    updated_at = (
        row.updated_at.replace(tzinfo=UTC)
        if row.updated_at.tzinfo is None
        else row.updated_at.astimezone(UTC)
    )
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "view_type": row.view_type,
        "layout_version": layout_version,
        "layout": layout,
        "is_default": bool(row.is_default),
        "sort_order": int(row.sort_order),
        "created_at": created_at.isoformat(),
        "updated_at": updated_at.isoformat(),
    }


def compute_active_copilot_tools(enabled_ids: set[str] | frozenset[str]) -> list[str]:
    """Return ordered list of declared Copilot tools active for the enabled modules."""
    tools = list(CORE_COPILOT_TOOLS)
    for mod in MODULES:
        if mod.id in enabled_ids:
            tools.extend(mod.copilot_tools)
    return tools


class ModuleRegistry:
    """SQLite-backed registry for Stage 8 modules, presets, retention, and workspaces."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._autopilot_migrated = False
        self._options_migrated = False
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            existing_modules = {
                row.id: row for row in session.execute(select(ModuleStateRecord)).scalars().all()
            }
            if not existing_modules:
                default_preset = PROFILES_BY_ID.get(DEFAULT_PROFILE_ID)
                inferred_profile = (
                    DEFAULT_PROFILE_ID
                    if default_preset is not None
                    and frozenset(default_preset.enabled_modules)
                    == frozenset(m.id for m in MODULES if m.default_enabled)
                    else _detect_matching_profile(
                        frozenset(m.id for m in MODULES if m.default_enabled)
                    )
                )
                for mod in MODULES:
                    session.add(
                        ModuleStateRecord(
                            id=mod.id,
                            enabled=mod.default_enabled,
                            active_profile_id=inferred_profile,
                            retention_days=mod.default_retention_days,
                            updated_at=now,
                        )
                    )
            else:
                active_profile = next(
                    (
                        r.active_profile_id
                        for r in existing_modules.values()
                        if r.active_profile_id is not None
                    ),
                    None,
                )
                for mod in MODULES:
                    if mod.id not in existing_modules:
                        session.add(
                            ModuleStateRecord(
                                id=mod.id,
                                enabled=mod.default_enabled,
                                active_profile_id=active_profile,
                                retention_days=mod.default_retention_days,
                                updated_at=now,
                            )
                        )

            existing_ws = session.execute(select(UserWorkspaceRecord.id).limit(1)).first()
            if existing_ws is None:
                for ws in DEFAULT_WORKSPACES:
                    session.add(
                        UserWorkspaceRecord(
                            id=ws["id"],
                            name=ws["name"],
                            description=ws["description"],
                            view_type=ws["view_type"],
                            layout_json=json.dumps(ws["layout"], ensure_ascii=False),
                            is_default=bool(ws["is_default"]),
                            sort_order=int(ws["sort_order"]),
                            created_at=now,
                            updated_at=now,
                        )
                    )
            else:
                # Idempotent one-time migration for pre-Stage-16C DBs missing Autopilot workspace.
                if not self._autopilot_migrated:
                    has_autopilot = (
                        session.execute(
                            select(UserWorkspaceRecord.id).where(
                                UserWorkspaceRecord.view_type == "autopilot"
                            )
                        ).first()
                        is not None
                    )
                    if not has_autopilot:
                        ap = next(ws for ws in DEFAULT_WORKSPACES if ws["view_type"] == "autopilot")
                        if session.get(UserWorkspaceRecord, ap["id"]) is None:
                            orders = (
                                session.execute(select(UserWorkspaceRecord.sort_order))
                                .scalars()
                                .all()
                            )
                            next_order = (max(orders) + 1) if orders else int(ap["sort_order"])
                            session.add(
                                UserWorkspaceRecord(
                                    id=ap["id"],
                                    name=ap["name"],
                                    description=ap["description"],
                                    view_type=ap["view_type"],
                                    layout_json=json.dumps(ap["layout"], ensure_ascii=False),
                                    is_default=bool(ap["is_default"]),
                                    sort_order=next_order,
                                    created_at=now,
                                    updated_at=now,
                                )
                            )
                    self._autopilot_migrated = True
                # Idempotent one-time migration for pre-Stage-18B DBs missing Options workspace.
                if not self._options_migrated:
                    has_options = (
                        session.execute(
                            select(UserWorkspaceRecord.id).where(
                                UserWorkspaceRecord.view_type == "options"
                            )
                        ).first()
                        is not None
                    )
                    if not has_options:
                        opt = next(ws for ws in DEFAULT_WORKSPACES if ws["view_type"] == "options")
                        if session.get(UserWorkspaceRecord, opt["id"]) is None:
                            orders = (
                                session.execute(select(UserWorkspaceRecord.sort_order))
                                .scalars()
                                .all()
                            )
                            next_order = (max(orders) + 1) if orders else int(opt["sort_order"])
                            session.add(
                                UserWorkspaceRecord(
                                    id=opt["id"],
                                    name=opt["name"],
                                    description=opt["description"],
                                    view_type=opt["view_type"],
                                    layout_json=json.dumps(opt["layout"], ensure_ascii=False),
                                    is_default=bool(opt["is_default"]),
                                    sort_order=next_order,
                                    created_at=now,
                                    updated_at=now,
                                )
                            )
                    self._options_migrated = True
            session.commit()

    def _require_module(self, module_id: str) -> ModuleManifest:
        manifest = MODULES_BY_ID.get(module_id)
        if manifest is None:
            raise UnknownModuleError(f"Неизвестный модуль: {module_id}")
        return manifest

    def _load_states(self, session: Session) -> dict[str, ModuleStateRecord]:
        return {row.id: row for row in session.execute(select(ModuleStateRecord)).scalars().all()}

    def is_enabled(self, module_id: str) -> bool:
        """Return whether a module is currently enabled."""
        manifest = self._require_module(module_id)
        self._ensure_seeded()
        with self._session_factory() as session:
            row = session.get(ModuleStateRecord, manifest.id)
            if row is None:
                return manifest.default_enabled
            return bool(row.enabled)

    def enabled_module_ids(self) -> frozenset[str]:
        """Return the immutable set of currently enabled module ids."""
        self._ensure_seeded()
        with self._session_factory() as session:
            rows = self._load_states(session)
        return frozenset(
            mod.id
            for mod in MODULES
            if (rows[mod.id].enabled if mod.id in rows else mod.default_enabled)
        )

    def get_active_profile(self) -> str | None:
        """Return the active profile preset id, or None if customized."""
        self._ensure_seeded()
        with self._session_factory() as session:
            rows = self._load_states(session)
        enabled = frozenset(
            mod.id
            for mod in MODULES
            if (rows[mod.id].enabled if mod.id in rows else mod.default_enabled)
        )
        stored = next(
            (rows[mod.id].active_profile_id for mod in MODULES if mod.id in rows),
            None,
        )
        if (
            stored is not None
            and stored in PROFILES_BY_ID
            and frozenset(PROFILES_BY_ID[stored].enabled_modules) == enabled
        ):
            return stored
        return _detect_matching_profile(enabled)

    def get_retention_days_map(self) -> dict[str, int]:
        """Return retention_days per module id."""
        self._ensure_seeded()
        with self._session_factory() as session:
            rows = self._load_states(session)
        return {
            mod.id: int(rows[mod.id].retention_days)
            if mod.id in rows
            else mod.default_retention_days
            for mod in MODULES
        }

    def toggle_module(self, module_id: str, enabled: bool | None = None) -> dict[str, Any]:
        """Enable, disable, or flip a module state and persist it in SQLite."""
        manifest = self._require_module(module_id)
        self._ensure_seeded()
        now = utc_now()
        with self._session_factory() as session:
            rows = self._load_states(session)
            row = rows.get(manifest.id)
            if row is None:
                new_state = manifest.default_enabled if enabled is None else bool(enabled)
                row = ModuleStateRecord(
                    id=manifest.id,
                    enabled=new_state,
                    active_profile_id=None,
                    retention_days=manifest.default_retention_days,
                    updated_at=now,
                )
                session.add(row)
                rows[manifest.id] = row
            else:
                new_state = (not row.enabled) if enabled is None else bool(enabled)
                row.enabled = new_state
                row.updated_at = now

            enabled_set = frozenset(
                m.id for m in MODULES if (rows[m.id].enabled if m.id in rows else m.default_enabled)
            )
            matched_profile = _detect_matching_profile(enabled_set)
            for item in rows.values():
                item.active_profile_id = matched_profile
            session.commit()
            return {
                "id": manifest.id,
                "name_ru": manifest.name_ru,
                "enabled": new_state,
                "active_profile": matched_profile,
                "retention_days": int(row.retention_days),
            }

    def apply_profile(
        self,
        profile_id: str,
        *,
        storage_manager: Any | None = None,
    ) -> dict[str, Any]:
        """Apply a one-click profile preset and return the updated registry status."""
        preset = PROFILES_BY_ID.get(profile_id)
        if preset is None:
            raise UnknownProfileError(f"Неизвестный профиль: {profile_id}")
        self._ensure_seeded()
        preset_set = frozenset(preset.enabled_modules)
        now = utc_now()
        with self._session_factory() as session:
            rows = self._load_states(session)
            for mod in MODULES:
                target_enabled = mod.id in preset_set
                row = rows.get(mod.id)
                if row is None:
                    session.add(
                        ModuleStateRecord(
                            id=mod.id,
                            enabled=target_enabled,
                            active_profile_id=preset.id,
                            retention_days=mod.default_retention_days,
                            updated_at=now,
                        )
                    )
                else:
                    row.enabled = target_enabled
                    row.active_profile_id = preset.id
                    row.updated_at = now
            session.commit()
        return self.list_status(storage_manager=storage_manager)

    def apply_preset(
        self,
        preset_id: str,
        *,
        storage_manager: Any | None = None,
    ) -> dict[str, Any]:
        """Apply a Stage 15A modular terminal preset (pure_terminal/ai_pilot/full_algo)."""
        preset = TERMINAL_PRESETS_BY_ID.get(preset_id)
        if preset is None:
            raise UnknownProfileError(f"Неизвестный пресет терминала: {preset_id}")
        self._ensure_seeded()
        preset_set = frozenset(preset.enabled_modules)
        matched_profile = _detect_matching_profile(preset_set)
        now = utc_now()
        with self._session_factory() as session:
            rows = self._load_states(session)
            for mod in MODULES:
                target_enabled = mod.id in preset_set
                row = rows.get(mod.id)
                if row is None:
                    session.add(
                        ModuleStateRecord(
                            id=mod.id,
                            enabled=target_enabled,
                            active_profile_id=matched_profile,
                            retention_days=mod.default_retention_days,
                            updated_at=now,
                        )
                    )
                else:
                    row.enabled = target_enabled
                    row.active_profile_id = matched_profile
                    row.updated_at = now
            session.commit()
        return self.list_status(storage_manager=storage_manager)

    def set_retention_days(self, module_id: str, retention_days: int) -> dict[str, Any]:
        """Update retention days for a module cache (1..3650 days)."""
        manifest = self._require_module(module_id)
        if isinstance(retention_days, bool) or not (1 <= int(retention_days) <= 3650):
            raise ValueError("retention_days должен быть целым числом от 1 до 3650.")
        days = int(retention_days)
        self._ensure_seeded()
        now = utc_now()
        with self._session_factory() as session:
            row = session.get(ModuleStateRecord, manifest.id)
            if row is None:
                row = ModuleStateRecord(
                    id=manifest.id,
                    enabled=manifest.default_enabled,
                    active_profile_id=self.get_active_profile(),
                    retention_days=days,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.retention_days = days
                row.updated_at = now
            session.commit()
            return {
                "module_id": manifest.id,
                "retention_days": days,
                "updated_at": now.isoformat(),
            }

    def list_status(self, storage_manager: Any | None = None) -> dict[str, Any]:
        """Return full status payload for UI, settings, Copilot budget, and storage."""
        self._ensure_seeded()
        with self._session_factory() as session:
            rows = self._load_states(session)

        usage_by_module: dict[str, dict[str, Any]] = {}
        total_storage_bytes = 0
        total_storage_formatted = "0 Б"
        if storage_manager is not None:
            usage = storage_manager.get_usage()
            total_storage_bytes = int(usage.get("total_bytes", 0))
            total_storage_formatted = str(
                usage.get("total_formatted") or _format_bytes_simple(total_storage_bytes)
            )
            for item in usage.get("modules", []):
                if isinstance(item, dict) and item.get("module_id"):
                    usage_by_module[str(item["module_id"])] = item

        enabled_ids = frozenset(
            mod.id
            for mod in MODULES
            if (rows[mod.id].enabled if mod.id in rows else mod.default_enabled)
        )
        stored_profile = next(
            (rows[mod.id].active_profile_id for mod in MODULES if mod.id in rows),
            None,
        )
        if stored_profile is not None and stored_profile in PROFILES_BY_ID:
            if frozenset(PROFILES_BY_ID[stored_profile].enabled_modules) == enabled_ids:
                active_profile: str | None = stored_profile
            else:
                active_profile = _detect_matching_profile(enabled_ids)
        else:
            active_profile = _detect_matching_profile(enabled_ids)

        modules_payload: list[dict[str, Any]] = []
        for mod in MODULES:
            row = rows.get(mod.id)
            is_mod_enabled = bool(row.enabled) if row is not None else mod.default_enabled
            retention_days = (
                int(row.retention_days) if row is not None else mod.default_retention_days
            )
            mod_usage = usage_by_module.get(mod.id) or {}
            mod_bytes = int(mod_usage.get("bytes", 0))
            modules_payload.append(
                {
                    "id": mod.id,
                    "name_ru": mod.name_ru,
                    "description_ru": mod.description_ru,
                    "category": mod.category,
                    "default_enabled": mod.default_enabled,
                    "enabled": is_mod_enabled,
                    "copilot_tools": list(mod.copilot_tools),
                    "ui_slots": list(mod.ui_slots),
                    "storage_paths": list(mod.storage_paths),
                    "broker_adapters": [dict(a) for a in mod.broker_adapters],
                    "retention_days": retention_days,
                    "storage_bytes": mod_bytes,
                    "storage_formatted": str(
                        mod_usage.get("formatted") or _format_bytes_simple(mod_bytes)
                    ),
                    "storage_files_count": int(mod_usage.get("files_count", 0)),
                }
            )

        profiles_payload = [
            {
                "id": p.id,
                "name_ru": p.name_ru,
                "description_ru": p.description_ru,
                "enabled_modules": list(p.enabled_modules),
                "active": p.id == active_profile,
            }
            for p in PROFILES
        ]

        active_preset = _detect_matching_preset(enabled_ids)
        presets_payload = [
            {
                "id": p.id,
                "name_ru": p.name_ru,
                "short_label_ru": p.short_label_ru,
                "description_ru": p.description_ru,
                "enabled_modules": list(p.enabled_modules),
                "copilot_enabled": p.copilot_enabled,
                "bar_replay_enabled": p.bar_replay_enabled,
                "active": p.id == active_preset,
            }
            for p in TERMINAL_PRESETS
        ]

        active_tools = compute_active_copilot_tools(enabled_ids)
        return {
            "modules": modules_payload,
            "profiles": profiles_payload,
            "active_profile": active_profile,
            "presets": presets_payload,
            "active_preset": active_preset,
            "copilot_enabled": active_preset != "pure_terminal",
            "bar_replay_enabled": active_preset != "pure_terminal",
            "broker_adapters": [dict(a) for a in BROKER_ADAPTERS],
            "core_copilot_tools": list(CORE_COPILOT_TOOLS),
            "active_copilot_tools": active_tools,
            "active_copilot_tools_count": len(active_tools),
            "total_copilot_tools_count": len(TOTAL_DECLARED_COPILOT_TOOLS),
            "total_storage_bytes": total_storage_bytes,
            "total_storage_formatted": total_storage_formatted,
        }

    # --- Workspace CRUD ---

    def list_workspaces(self) -> list[dict[str, Any]]:
        """Return all persisted workspaces ordered by sort_order then created_at."""
        self._ensure_seeded()
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(UserWorkspaceRecord).order_by(
                        UserWorkspaceRecord.sort_order.asc(),
                        UserWorkspaceRecord.created_at.asc(),
                    )
                )
                .scalars()
                .all()
            )
        return [_workspace_row_to_dict(row) for row in rows]

    def get_workspace(self, workspace_id: str) -> dict[str, Any]:
        """Fetch a single workspace by id."""
        self._ensure_seeded()
        with self._session_factory() as session:
            row = session.get(UserWorkspaceRecord, workspace_id)
            if row is None:
                raise WorkspaceNotFoundError(f"Рабочее пространство не найдено: {workspace_id}")
            return _workspace_row_to_dict(row)

    @staticmethod
    def _serialize_layout_input(
        *,
        view_type: str,
        layout_version: int | None,
        layout: dict[str, Any] | None,
    ) -> tuple[int, str]:
        if layout_version == 1 or is_modular_layout_payload(layout):
            validated = validate_modular_workspace_layout(layout)
            return 1, json.dumps(
                validated.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        if layout is None:
            return 0, "{}"
        safe = validate_legacy_workspace_layout(dict(layout))
        safe.setdefault("view_type", view_type)
        return 0, json.dumps(safe, ensure_ascii=False)

    def create_workspace(
        self,
        *,
        name: str,
        description: str = "",
        view_type: str = "trading",
        layout_version: int | None = None,
        layout: dict[str, Any] | None = None,
        sort_order: int | None = None,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        """Create and persist a new custom user workspace."""
        clean_name = name.strip()
        if not clean_name:
            raise WorkspaceConstraintError("Название рабочего пространства не может быть пустым.")
        self._ensure_seeded()
        ws_id = (workspace_id or f"ws_{uuid.uuid4().hex[:10]}").strip()
        clean_view = view_type.strip() or "trading"
        eff_version, eff_layout_json = self._serialize_layout_input(
            view_type=clean_view,
            layout_version=layout_version,
            layout=layout,
        )
        now = utc_now()
        with self._session_factory() as session:
            if session.get(UserWorkspaceRecord, ws_id) is not None:
                raise WorkspaceConstraintError(
                    f"Рабочее пространство с id '{ws_id}' уже существует."
                )
            if sort_order is None:
                existing = session.execute(select(UserWorkspaceRecord.sort_order)).scalars().all()
                next_order = (max(existing) + 1) if existing else 0
            else:
                next_order = int(sort_order)
            row = UserWorkspaceRecord(
                id=ws_id,
                name=clean_name,
                description=description.strip(),
                view_type=clean_view,
                layout_version=eff_version,
                layout_json=eff_layout_json,
                is_default=False,
                sort_order=next_order,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return _workspace_row_to_dict(row)

    def update_workspace(
        self,
        workspace_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        view_type: str | None = None,
        layout_version: int | None = None,
        layout: dict[str, Any] | None = None,
        sort_order: int | None = None,
    ) -> dict[str, Any]:
        """Update an existing workspace's metadata or JSON layout."""
        self._ensure_seeded()
        with self._session_factory() as session:
            row = session.get(UserWorkspaceRecord, workspace_id)
            if row is None:
                raise WorkspaceNotFoundError(f"Рабочее пространство не найдено: {workspace_id}")
            if name is not None:
                clean_name = name.strip()
                if not clean_name:
                    raise WorkspaceConstraintError(
                        "Название рабочего пространства не может быть пустым."
                    )
                row.name = clean_name
            if description is not None:
                row.description = description.strip()
            if view_type is not None:
                clean_view = view_type.strip()
                if clean_view:
                    row.view_type = clean_view
            if layout_version is not None or layout is not None:
                if layout_version == 1 and layout is None:
                    raise WorkspaceLayoutValidationError(
                        "layout object is required when layout_version is 1."
                    )
                eff_version, eff_layout_json = self._serialize_layout_input(
                    view_type=row.view_type,
                    layout_version=layout_version,
                    layout=layout,
                )
                row.layout_version = eff_version
                row.layout_json = eff_layout_json
            if sort_order is not None:
                row.sort_order = int(sort_order)
            row.updated_at = utc_now()
            session.commit()
            session.refresh(row)
            return _workspace_row_to_dict(row)

    def reset_workspace_layout(self, workspace_id: str) -> dict[str, Any]:
        """Reset a workspace's modular layout back to uncustomized default state."""
        self._ensure_seeded()
        with self._session_factory() as session:
            row = session.get(UserWorkspaceRecord, workspace_id)
            if row is None:
                raise WorkspaceNotFoundError(f"Рабочее пространство не найдено: {workspace_id}")
            row.layout_version = 0
            row.layout_json = "{}"
            row.updated_at = utc_now()
            session.commit()
            session.refresh(row)
            return _workspace_row_to_dict(row)

    def delete_workspace(self, workspace_id: str) -> dict[str, Any]:
        """Delete a workspace, refusing to remove the last remaining one."""
        self._ensure_seeded()
        with self._session_factory() as session:
            all_rows = session.execute(select(UserWorkspaceRecord)).scalars().all()
            target = next((r for r in all_rows if r.id == workspace_id), None)
            if target is None:
                raise WorkspaceNotFoundError(f"Рабочее пространство не найдено: {workspace_id}")
            if len(all_rows) <= 1:
                raise WorkspaceConstraintError(
                    "Нельзя удалить последнее оставшееся рабочее пространство."
                )
            session.delete(target)
            session.commit()
        return {"deleted": True, "id": workspace_id}
