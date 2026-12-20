"""Read-only and draft-only tool definitions and executor for the AI Copilot.

Hard safety invariant (AI-to-Money Wall):
    Copilot NEVER places, modifies, cancels, or approves real or paper orders directly.
    The only mutating tool exposed is ``propose_order_diff``, which creates a ``DRAFT``
    OrderDiff ticket requiring explicit manual confirmation by the user.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from src.core.logging import redact_secrets
from src.domain.alerts import AlertCreateRequest
from src.domain.models import (
    Candle,
    Orderbook,
    OrderSide,
    PortfolioSummary,
    Quote,
    Timeframe,
    compute_ema_series,
)
from src.domain.screener_rules import (
    ScreenerRuleQuery,
    parse_nl_alert_specs,
    parse_nl_screener_query,
)
from src.domain.universe import ALL_UNIVERSE_TICKERS

logger = logging.getLogger(__name__)

_FORTS_PERPETUAL_FALLBACK: frozenset[str] = frozenset({"IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF"})
_UNIVERSE_SET = frozenset(ALL_UNIVERSE_TICKERS) | _FORTS_PERPETUAL_FALLBACK
_ZERO = Decimal("0")

_TIMEFRAME_MAP: dict[str, Timeframe] = {
    "1m": Timeframe.M1,
    "5m": Timeframe.M5,
    "15m": Timeframe.M15,
    "1h": Timeframe.H1,
    "1d": Timeframe.D1,
}

_INTRADAY_STRATEGIES: frozenset[str] = frozenset(
    {"vwap_reversion", "orb_breakout", "rvol_momentum"}
)

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "get_portfolio_summary",
        "get_ticker_snapshot",
        "get_risk_settings",
        "propose_order_diff",
        "get_trades_journal",
        "analyze_position_analogues",
        "get_market_regime",
        "analyze_stop_noise",
        "analyze_portfolio_correlations",
        "run_strategy_backtest",
        "inspect_chart_selection",
        "get_intraday_scanner",
        "get_microstructure_snapshot",
        "get_session_guard_status",
        "get_account_xray_audit",
        "get_news_radar",
        "get_blackbox_status",
        "get_market_screener",
        "get_bonds_screener",
        "run_custom_screener",
        "propose_or_create_alert",
    }
)

FORBIDDEN_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "place_order",
        "execute_order",
        "submit_order",
        "send_order",
        "modify_order",
        "cancel_order",
        "cancel_orders",
        "cancel_all_orders",
        "approve_diff",
        "approve_order_diff",
        "reset_cooldown",
    }
)

_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "place_order",
    "execute_order",
    "submit_order",
    "cancel_order",
    "cancel_all",
    "modify_order",
    "approve_diff",
    "approve_order",
    "reset_cooldown",
)

_TOOL_LABELS: dict[str, str] = {
    "get_portfolio_summary": "Сводка портфеля",
    "get_ticker_snapshot": "Снимок тикера и стакана",
    "get_risk_settings": "Риск-лимиты и Kill Switch",
    "propose_order_diff": "Черновик Order Diff",
    "get_trades_journal": "Журнал сделок",
    "analyze_position_analogues": "ML-аналоги паттерна",
    "get_market_regime": "Режим рынка (ML)",
    "analyze_stop_noise": "Шум стоп-лосса (ML)",
    "analyze_portfolio_correlations": "Корреляции портфеля (ML)",
    "run_strategy_backtest": "Бэктест стратегии",
    "inspect_chart_selection": "Разбор выделения графика",
    "get_intraday_scanner": "Интрадей-радар «В игре»",
    "get_microstructure_snapshot": "Микроструктура и VWAP",
    "get_session_guard_status": "Статус сессии и анти-тильта",
    "get_account_xray_audit": "Рентген счёта и поведенческие утечки",
    "get_news_radar": "Радар новостей MOEX",
    "get_blackbox_status": "Статус чёрного ящика и Event-Study",
    "get_market_screener": "Таблица текущих торгов MOEX",
    "get_bonds_screener": "Скринер облигаций ОФЗ / ВДО",
    "run_custom_screener": "Умный скринер (правила)",
    "propose_or_create_alert": "Алерт (создание/предложение)",
}

# Mapping of every implemented Copilot tool to its Stage 8 module id (None = Core).
TOOL_MODULE_MAP: dict[str, str | None] = {
    # Core (always active)
    "get_portfolio_summary": None,
    "propose_or_create_alert": None,
    "get_ticker_snapshot": None,
    "get_risk_settings": None,
    "propose_order_diff": None,
    "get_trades_journal": None,
    "inspect_chart_selection": None,
    # Module: intraday_micro
    "get_intraday_scanner": "intraday_micro",
    "get_microstructure_snapshot": "intraday_micro",
    "get_session_guard_status": "intraday_micro",
    # Module: news_blackbox
    "get_news_radar": "news_blackbox",
    "get_blackbox_status": "news_blackbox",
    # Module: market_table
    "get_market_screener": "market_table",
    "run_custom_screener": "market_table",
    # Module: bonds_yield
    "get_bonds_screener": "bonds_yield",
    # Module: ml_xray
    "analyze_position_analogues": "ml_xray",
    "get_market_regime": "ml_xray",
    "analyze_stop_noise": "ml_xray",
    "analyze_portfolio_correlations": "ml_xray",
    "run_strategy_backtest": "ml_xray",
    "get_account_xray_audit": "ml_xray",
}

# Reserved module-owned tools (empty once all Stage 8 tools are live).
RESERVED_FUTURE_TOOL_MODULES: dict[str, str] = {}

_RESERVED_TOOL_LABELS: dict[str, str] = {
    "get_market_screener": "Таблица текущих торгов MOEX",
    "get_bonds_screener": "Скринер облигаций ОФЗ / ВДО",
}

# Complete metadata index (module_id, label, reserved) without polluting OpenAI tool dicts.
TOOL_METADATA: dict[str, dict[str, Any]] = {
    **{
        name: {
            "name": name,
            "module_id": mod_id,
            "label": _TOOL_LABELS.get(name, name),
            "reserved": False,
        }
        for name, mod_id in TOOL_MODULE_MAP.items()
    },
    **{
        name: {
            "name": name,
            "module_id": mod_id,
            "label": _RESERVED_TOOL_LABELS.get(name, name),
            "reserved": True,
        }
        for name, mod_id in RESERVED_FUTURE_TOOL_MODULES.items()
    },
}


def is_tool_module_enabled(
    tool_name: str,
    enabled_modules: set[str] | frozenset[str] | None,
) -> bool:
    """Return True if the tool is a Core tool or its owning module is enabled."""
    if enabled_modules is None:
        return True
    module_id = TOOL_MODULE_MAP.get(tool_name)
    if module_id is None:
        if tool_name in RESERVED_FUTURE_TOOL_MODULES:
            return RESERVED_FUTURE_TOOL_MODULES[tool_name] in enabled_modules
        return True
    return module_id in enabled_modules


def get_active_tool_schemas(
    enabled_modules: set[str] | frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Return OpenAI tool schemas filtered by enabled Stage 8 modules.

    When ``enabled_modules`` is ``None``, all registered schemas are returned
    for backward compatibility.
    """
    if enabled_modules is None:
        return list(OPENAI_TOOL_SCHEMAS)
    active: list[dict[str, Any]] = []
    for schema in OPENAI_TOOL_SCHEMAS:
        fn = schema.get("function") or {}
        name = str(fn.get("name") or "")
        if is_tool_module_enabled(name, enabled_modules):
            active.append(schema)
    return active


class MlDiagnosticsProtocol(Protocol):
    """Subset of MlDiagnosticsService consumed by Copilot tools."""

    def get_regimes(self) -> list[Any]: ...

    def get_ticker_regime(self, ticker: str) -> Any | None: ...

    def analyze_stop_noise(
        self,
        ticker: str,
        stop_loss: Decimal,
        *,
        entry_price: Decimal | None = None,
        side: Literal["buy", "sell"] = "buy",
    ) -> Any: ...

    def analyze_analogues(
        self,
        ticker: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        top_k: int = 15,
        preview_count: int = 5,
    ) -> Any: ...

    def analyze_portfolio_correlations(
        self,
        tickers: list[str],
        *,
        weights_by_ticker: dict[str, float] | None = None,
        window_days: int = 60,
    ) -> Any: ...


class BacktestServiceProtocol(Protocol):
    """Subset of BacktestService consumed by Copilot tools."""

    def list_strategies(self) -> list[Any]: ...

    def run(self, request: Any) -> Any: ...


class MarketHubProtocol(Protocol):
    """Subset of MarketHub used by Copilot tools."""

    async def get_portfolio(self) -> PortfolioSummary: ...

    async def get_tickers(self) -> list[Quote]: ...

    def get_candles(self, ticker: str, timeframe: Timeframe, limit: int = 120) -> list[Candle]: ...

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook: ...


class OrderDiffServiceProtocol(Protocol):
    """Subset of OrderDiffService used by Copilot tools and history hydration."""

    def get_risk_settings(self) -> Any: ...

    async def create_diff(self, req: Any) -> Any: ...

    def get_diff(self, diff_id: str) -> Any | None: ...

    def list_trades(self, *, limit: int = 100) -> list[Any]: ...


class XrayServiceProtocol(Protocol):
    """Subset of XrayService consumed by Copilot tools."""

    def get_summary(self) -> dict[str, Any]: ...


class ToolTraceEntry(BaseModel):
    """UI-visible audit entry for every tool call requested by the Copilot."""

    tool: str
    label: str
    status: Literal["ok", "error", "blocked"]
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str


@dataclass(slots=True)
class ToolExecutionResult:
    """Internal result returned by ToolExecutor for both LLM and fallback routers."""

    trace: ToolTraceEntry
    payload: dict[str, Any]
    order_diff: dict[str, Any] | None = None
    order_diff_id: str | None = None
    ml_summary: dict[str, Any] | None = None
    backtest_summary: dict[str, Any] | None = None
    chart_annotations: list[dict[str, Any]] = field(default_factory=list)


OPENAI_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_portfolio_summary",
            "description": (
                "Получить текущую сводку портфеля (@portfolio): капитал, свободные средства, "
                "позиции, нереализованный и дневной P&L, режим брокера и статус Kill Switch."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_ticker_snapshot",
            "description": (
                "Получить снимок тикера MOEX: текущая котировка, изменение за день, "
                "EMA20/EMA50 по таймфреймам 1d и 1h, топ-5 уровней стакана (bid/ask и спред) "
                "и открытая позиция по тикеру, если она есть."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Тикер из вселенной MOEX (например SBER, LKOH, T, IMOEX).",
                    },
                    "timeframe": {
                        "type": "string",
                        "enum": ["1d", "1h"],
                        "description": "Основной таймфрейм анализа (по умолчанию 1d).",
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_risk_settings",
            "description": (
                "Получить активные риск-лимиты (@risk) и статус экстренной остановки Kill Switch."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_order_diff",
            "description": (
                "Создать ТОЛЬКО черновик (DRAFT) Order Diff с расчётом лотности, комиссии и "
                "проверкой риск-лимитов. НИКОГДА не исполняет заявку — пользователь должен "
                "подтвердить её вручную кнопкой «Подтвердить и исполнить»."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Тикер бумаги MOEX (например SBER, LKOH, T).",
                    },
                    "side": {
                        "type": "string",
                        "enum": ["buy", "sell"],
                        "description": "Направление сделки: buy (покупка) или sell (продажа).",
                    },
                    "order_type": {
                        "type": "string",
                        "enum": ["MARKET", "LIMIT"],
                        "description": (
                            "Тип заявки: MARKET (рыночная, по умолчанию) или LIMIT (лимитная)."
                        ),
                    },
                    "limit_price": {
                        "type": ["string", "null"],
                        "description": (
                            "Лимитная цена в рублях (обязательна при order_type='LIMIT')."
                        ),
                    },
                    "entry_price": {
                        "type": ["string", "null"],
                        "description": "Цена входа в рублях (десятичная строка). null — по рынку.",
                    },
                    "stop_loss": {
                        "type": ["string", "null"],
                        "description": "Уровень стоп-лосса в рублях (десятичная строка).",
                    },
                    "take_profit": {
                        "type": ["string", "null"],
                        "description": "Уровень тейк-профита в рублях (десятичная строка).",
                    },
                    "risk_pct": {
                        "type": ["string", "null"],
                        "description": "Риск на сделку в % от капитала (например '1' или '1.5').",
                    },
                    "risk_rub": {
                        "type": ["string", "null"],
                        "description": "Риск на сделку в рублях (например '10000').",
                    },
                    "notional_rub": {
                        "type": ["string", "null"],
                        "description": "Целевой объём позиции в рублях (например '100000').",
                    },
                    "lots": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "description": "Явное число лотов (если задано пользователем).",
                    },
                    "reason": {
                        "type": ["string", "null"],
                        "description": "Краткое пояснение контекста черновика на русском языке.",
                    },
                },
                "required": ["ticker", "side"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trades_journal",
            "description": (
                "Получить журнал последних исполненных сделок (@journal) с ценой, лотами и "
                "комиссией."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "description": "Максимальное количество записей (по умолчанию 20).",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_position_analogues",
            "description": (
                "Найти исторические аналоги текущей позиции или выбранного диапазона (@ml) "
                "и вероятностное распределение доходности за 5 и 20 торговых дней."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Тикер бумаги MOEX (например SBER, YDEX, LKOH).",
                    },
                    "start_date": {
                        "type": ["string", "null"],
                        "description": "Начало выделенного диапазона YYYY-MM-DD (опционально).",
                    },
                    "end_date": {
                        "type": ["string", "null"],
                        "description": "Конец выделенного диапазона YYYY-MM-DD (опционально).",
                    },
                    "top_k": {
                        "type": "integer",
                        "minimum": 3,
                        "maximum": 50,
                        "description": "Количество ближайших аналогов (по умолчанию 15).",
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_market_regime",
            "description": (
                "Определить текущий режим рынка (@regimes): тренд, волатильность, боковик "
                "по одному тикеру или по всему рынку MOEX."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": ["string", "null"],
                        "description": "Тикер MOEX или null для обзора всех тикеров.",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_stop_noise",
            "description": (
                "Оценить вероятность выбивания стоп-лосса нормальным рыночным шумом "
                "за 3 торговых дня и предложить ориентир безопасного стопа за шумом."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Тикер бумаги MOEX.",
                    },
                    "stop_loss": {
                        "type": "string",
                        "description": "Уровень стоп-лосса в рублях (десятичная строка).",
                    },
                    "entry_price": {
                        "type": ["string", "null"],
                        "description": "Плановая цена входа в рублях (опционально).",
                    },
                    "side": {
                        "type": "string",
                        "enum": ["buy", "sell"],
                        "description": "Направление позиции: buy или sell.",
                    },
                },
                "required": ["ticker", "stop_loss"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_portfolio_correlations",
            "description": (
                "Проанализировать корреляции открытых позиций портфеля, концентрацию рисков "
                "и коэффициент диверсификации."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "window_days": {
                        "type": "integer",
                        "minimum": 10,
                        "maximum": 500,
                        "description": "Окно расчёта корреляций в торговых днях (по умолчанию 60).",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_strategy_backtest",
            "description": (
                "Запустить детерминированный бэктест стратегии (@backtest) на исторических "
                "свечах MOEX с учётом комиссий и вернуть метрики (доходность, просадка, Sharpe)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Тикер бумаги MOEX.",
                    },
                    "strategy_id": {
                        "type": "string",
                        "enum": [
                            "ema_cross",
                            "rsi_pullback",
                            "volume_breakout",
                            "bollinger_mean_reversion",
                            "vwap_reversion",
                            "orb_breakout",
                            "rvol_momentum",
                        ],
                        "description": "Идентификатор стратегии для бэктеста.",
                    },
                    "timeframe": {
                        "type": "string",
                        "enum": ["1m", "5m", "15m", "1h", "1d"],
                        "description": "Таймфрейм тестирования (по умолчанию 1d).",
                    },
                    "eod_flat": {
                        "type": "boolean",
                        "description": (
                            "Принудительно закрывать позиции в конце дня MSK (для интрадея)."
                        ),
                    },
                },
                "required": ["ticker", "strategy_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_chart_selection",
            "description": (
                "Рентген выделенного диапазона на графике (@selection): точная статистика "
                "баров, паттерн, объёмный профиль (Volume POC), поддержка/сопротивление зоны, "
                "EMA/VWAP/RSI/ATR, ближайшие уровни пользователя и исторические ML-аналоги. "
                "После вызова отвечай в 4 пунктах: 1. Что происходит, 2. Где главный объём "
                "(POC) и уровни, 3. Два сценария: удержание / пробой, 4. Главные риски "
                "(строго без ИИР)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": ["string", "null"],
                        "description": "Тикер (по умолчанию из chart_context).",
                    },
                    "timeframe": {
                        "type": ["string", "null"],
                        "enum": ["1m", "5m", "15m", "1h", "1d", None],
                        "description": "Таймфрейм (по умолчанию из chart_context).",
                    },
                    "start_date": {
                        "type": ["string", "null"],
                        "description": "Начало диапазона YYYY-MM-DD (по умолчанию из выделения).",
                    },
                    "end_date": {
                        "type": ["string", "null"],
                        "description": "Конец диапазона YYYY-MM-DD (по умолчанию из выделения).",
                    },
                    "from_ts": {
                        "type": ["string", "null"],
                        "description": (
                            "Начало диапазона ISO-8601 (опционально, точнее start_date)."
                        ),
                    },
                    "to_ts": {
                        "type": ["string", "null"],
                        "description": "Конец диапазона ISO-8601 (опционально, точнее end_date).",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_intraday_scanner",
            "description": (
                "Получить рейтинг инструментов «В игре» (@intraday / @радар) на основе "
                "RVOL, отклонения от VWAP, пробоя ORB и внутридневного движения."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "asset_class": {
                        "type": "string",
                        "enum": ["all", "stock", "futures"],
                        "description": (
                            "Фильтр класса активов: all, stock (акции) или futures (FORTS)."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "description": "Максимальное количество строк в выдаче (по умолчанию 10).",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_microstructure_snapshot",
            "description": (
                "Проанализировать микроструктуру стакана, ленту сделок и внутридневные уровни "
                "VWAP/ORB (@micro / @плотности): спред в bps, дисбаланс, давление покупок, "
                "крупные плотности (стены)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": (
                            "Тикер MOEX или вечный фьючерс FORTS (например SBER, IMOEXF)."
                        ),
                    },
                    "timeframe": {
                        "type": "string",
                        "enum": ["1m", "5m", "15m", "1h", "1d"],
                        "description": "Таймфрейм расчёта VWAP/ORB оверлеев (по умолчанию 5m).",
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_session_guard_status",
            "description": (
                "Получить статус торговой сессии MOEX (MSK), счётчик сделок за день, "
                "анти-тильт паузу (@session / @сессия) и подсказку по фондам ликвидности TMON/LQDT."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_account_xray_audit",
            "description": (
                "Выполнить рентген счёта и аудит поведенческих утечек (@xray / @аудит / @утечки): "
                "KPI (чистый P&L, win rate, profit factor, комиссии), главные утечки, "
                "What-If экономия и статус личной ML-модели."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_news_radar",
            "description": (
                "Получить свежие новости MOEX, ЦБ РФ и e-disclosure из News Radar "
                "(@news / @новости) с фильтрацией по тикеру, уровню шока и периоду. "
                "Только чтение, без инвестиционных рекомендаций."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": ["string", "null"],
                        "description": (
                            "Тикер бумаги MOEX (например SBER, PLZL) или null для рынка."
                        ),
                    },
                    "shock_level": {
                        "type": ["string", "null"],
                        "enum": ["HIGH", "MEDIUM", "LOW", None],
                        "description": "Фильтр по уровню новостного шока (опционально).",
                    },
                    "hours": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "maximum": 720,
                        "description": "Глубина выборки в часах (опционально).",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "description": "Максимальное количество новостей (по умолчанию 15).",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_blackbox_status",
            "description": (
                "Получить статус чёрного ящика (@recorder / @архив): число снимков рынка, "
                "размеченных Event-Study новостей, объём на диске и готовность датасета к ML."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_market_screener",
            "description": (
                "Получить строки Таблицы текущих торгов QUIK (@screener / @таблица): "
                "котировки, оборот, RVOL, расстояние до VWAP, режим и сигналы плагинов."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "asset_class": {
                        "type": "string",
                        "enum": ["all", "stock", "futures", "bond"],
                        "description": "Фильтр по классу актива.",
                    },
                    "preset": {
                        "type": "string",
                        "enum": ["all", "rvol_high", "news_shock", "futures", "bonds"],
                        "description": "Пресет фильтрации скринера.",
                    },
                    "search": {"type": "string", "description": "Поиск по тикеру или названию."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_bonds_screener",
            "description": (
                "Получить скринер облигаций ОФЗ и ВДО (@bonds / @облигации): "
                "YTM %, НКД ₽, купон, дюрация, срок до погашения и спред к ключевой ставке."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "bond_type": {
                        "type": "string",
                        "enum": ["OFZ", "CORP", "FLOATER"],
                        "description": "Тип облигаций.",
                    },
                    "min_ytm": {"type": "string", "description": "Минимальная доходность YTM %."},
                    "max_years": {"type": "string", "description": "Максимальный срок (лет)."},
                    "search": {"type": "string", "description": "Поиск по названию/ISIN/коду."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_custom_screener",
            "description": (
                "Умный скринер по структурированным правилам (без eval): класс инструмента, "
                "RVOL, спред bps, % дня, режим рынка, положение к VWAP/ORB. Передай rule_query "
                "или query_text на естественном языке."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query_text": {"type": "string", "description": "Запрос на русском."},
                    "rule_query": {
                        "type": "object",
                        "description": "ScreenerRuleQuery.",
                        "properties": {
                            "asset_class": {
                                "type": "string",
                                "enum": ["all", "stock", "futures", "bond"],
                            },
                            "min_rvol": {"type": "string"},
                            "max_rvol": {"type": "string"},
                            "min_spread_bps": {"type": "string"},
                            "max_spread_bps": {"type": "string"},
                            "min_change_pct": {"type": "string"},
                            "max_change_pct": {"type": "string"},
                            "min_turnover_rub": {"type": "string"},
                            "regimes": {"type": "array", "items": {"type": "string"}},
                            "vwap_position": {"type": "string", "enum": ["above", "below"]},
                            "orb_position": {
                                "type": "string",
                                "enum": ["above", "below", "inside"],
                            },
                            "only_news_shock": {"type": "boolean"},
                            "limit": {"type": "integer"},
                        },
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_or_create_alert",
            "description": (
                "Создать или предложить алерт (price_above/price_below/vwap_cross/rvol_above). "
                "Алерты не торгуют. Передай alert_spec или query_text на русском."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query_text": {"type": "string"},
                    "create": {"type": "boolean", "description": "false = только предложить."},
                    "alert_spec": {
                        "type": "object",
                        "properties": {
                            "ticker": {"type": "string"},
                            "rule_type": {
                                "type": "string",
                                "enum": ["price_above", "price_below", "vwap_cross", "rvol_above"],
                            },
                            "threshold": {"type": "string"},
                            "mode": {"type": "string", "enum": ["one_shot", "repeatable"]},
                        },
                    },
                },
                "additionalProperties": False,
            },
        },
    },
]


def format_decimal_ru(value: Decimal | int | str | None, decimals: int = 2) -> str:
    """Format a Decimal in Russian locale (space thousands, comma decimal separator)."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "—"
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return "—"
    if not dec.is_finite():
        return "—"
    quant = Decimal(10) ** (-decimals) if decimals > 0 else Decimal(1)
    rounded = dec.quantize(quant)
    sign = "-" if rounded < _ZERO else ""
    abs_str = format(abs(rounded), "f")
    if "." in abs_str:
        int_part, frac_part = abs_str.split(".", 1)
    else:
        int_part, frac_part = abs_str, ""
    grouped = f"{int(int_part):,}".replace(",", " ")
    if decimals > 0:
        return f"{sign}{grouped},{frac_part}"
    return f"{sign}{grouped}"


def format_rub_ru(value: Decimal | int | str | None, decimals: int = 2) -> str:
    """Format a monetary RUB value in Russian locale."""
    formatted = format_decimal_ru(value, decimals=decimals)
    return "—" if formatted == "—" else f"{formatted} ₽"


def format_pct_ru(
    value: Decimal | int | str | None,
    *,
    decimals: int = 2,
    signed: bool = False,
) -> str:
    """Format a percentage value in Russian locale."""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return "—"
    if not dec.is_finite():
        return "—"
    prefix = "+" if signed and dec > _ZERO else ""
    return f"{prefix}{format_decimal_ru(dec, decimals=decimals)}%"


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    return value


def _to_json_dict(obj: Any) -> dict[str, Any]:
    converted = _json_safe(obj)
    if isinstance(converted, dict):
        return converted
    return {"value": converted}


def _parse_optional_decimal(value: Any, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Поле {field_name} должно быть числом, получено bool.")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int | float | str):
        text = str(value).strip()
        if not text:
            return None
        cleaned = (
            text.replace("\u00a0", "")
            .replace(" ", "")
            .replace("₽", "")
            .replace("%", "")
            .replace(",", ".")
        )
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(
                f"Некорректное десятичное значение для {field_name}: {value!r}"
            ) from exc
    else:
        raise ValueError(f"Неподдерживаемый тип для {field_name}: {type(value).__name__}")
    if not dec.is_finite():
        raise ValueError(f"Поле {field_name} должно быть конечным числом.")
    return dec


def _parse_optional_int(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Поле {field_name} должно быть целым числом.")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if not text.isdigit() and not (text.startswith("-") and text[1:].isdigit()):
            raise ValueError(f"Поле {field_name} должно быть целым числом: {value!r}")
        return int(text)
    raise ValueError(f"Неподдерживаемый тип для {field_name}: {type(value).__name__}")


def _is_forbidden_tool(tool_name: str) -> bool:
    lowered = tool_name.strip().lower()
    return lowered in FORBIDDEN_TOOL_NAMES or any(sub in lowered for sub in _FORBIDDEN_SUBSTRINGS)


def _parse_iso_utc(value: str | None, *, is_end: bool = False) -> datetime | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            suffix = "T23:59:59.999999+00:00" if is_end else "T00:00:00+00:00"
            return datetime.fromisoformat(text + suffix)
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _extract_last_emas(candles: list[Candle]) -> tuple[Decimal | None, Decimal | None]:
    if not candles:
        return None, None
    last = candles[-1]
    ema20 = last.ema20
    ema50 = last.ema50
    closes = [c.close for c in candles]
    if ema20 is None:
        series20 = compute_ema_series(closes, 20)
        ema20 = series20[-1] if series20 else None
    if ema50 is None:
        series50 = compute_ema_series(closes, 50)
        ema50 = series50[-1] if series50 else None
    return ema20, ema50


def _build_order_diff_request(
    *,
    ticker: str,
    side: OrderSide,
    order_type: Literal["MARKET", "LIMIT"] = "MARKET",
    limit_price: Decimal | None = None,
    entry_price: Decimal | None,
    stop_loss: Decimal | None,
    take_profit: Decimal | None,
    risk_pct: Decimal | None,
    risk_rub: Decimal | None,
    notional_rub: Decimal | None,
    lots: int | None,
    reason: str | None,
) -> Any:
    payload: dict[str, Any] = {
        "ticker": ticker,
        "side": side,
        "order_type": order_type,
        "limit_price": limit_price,
        "entry_price": entry_price,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "risk_pct": risk_pct,
        "risk_rub": risk_rub,
        "notional_rub": notional_rub,
        "lots": lots,
        "source": "copilot",
        "reason": reason,
    }
    try:
        from src.domain.risk_engine import OrderDiffRequest

        return OrderDiffRequest(**payload)
    except ImportError:
        return payload


class ToolExecutor:
    """Executes strictly sandboxed read/draft Copilot tools with audit tracing."""

    def __init__(
        self,
        *,
        market_hub: MarketHubProtocol,
        order_service: OrderDiffServiceProtocol,
        ml_service: MlDiagnosticsProtocol | None = None,
        backtest_service: BacktestServiceProtocol | None = None,
        market_store: Any | None = None,
        xray_service: XrayServiceProtocol | None = None,
        news_radar: Any | None = None,
        recorder: Any | None = None,
        screener_service: Any | None = None,
        bonds_service: Any | None = None,
        alert_service: Any | None = None,
    ) -> None:
        self._alert_service = alert_service
        self._enabled_modules_provider: Callable[[], frozenset[str] | None] | None = None
        self._market_hub = market_hub
        self._order_service = order_service
        self._ml_service = ml_service
        self._backtest_service = backtest_service
        self._market_store = market_store
        self._xray_service = xray_service
        self._news_radar = news_radar
        self._recorder = recorder
        self._screener_service = screener_service
        self._bonds_service = bonds_service

    def set_enabled_modules_provider(
        self,
        provider: Callable[[], frozenset[str] | None] | None,
    ) -> None:
        """Default module gate applied whenever callers omit ``enabled_modules`` (fallback mode)."""
        self._enabled_modules_provider = provider

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        chart_context: Any | None = None,
        enabled_modules: set[str] | frozenset[str] | None = None,
    ) -> ToolExecutionResult:
        """Dispatch a tool call, enforcing the AI-to-Money Wall and module gating."""
        if enabled_modules is None and self._enabled_modules_provider is not None:
            enabled_modules = self._enabled_modules_provider()
        clean_name = tool_name.strip()
        safe_args = _to_json_dict(args) if isinstance(args, dict) else {}

        if _is_forbidden_tool(clean_name):
            msg = (
                f"Инструмент '{clean_name}' заблокирован политикой AI-to-Money Wall: "
                "Copilot не имеет права напрямую отправлять, изменять или отменять заявки. "
                "Используйте propose_order_diff для создания черновика (DRAFT)."
            )
            logger.warning("Blocked forbidden copilot tool call: %s", redact_secrets(clean_name))
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool=clean_name,
                    label="Блокировка безопасности",
                    status="blocked",
                    args=safe_args,
                    summary=msg,
                ),
                payload={"error": msg, "blocked": True},
            )

        if clean_name not in ALLOWED_TOOLS:
            msg = f"Неизвестный инструмент '{clean_name}' отклонён."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool=clean_name,
                    label=clean_name,
                    status="error",
                    args=safe_args,
                    summary=msg,
                ),
                payload={"error": msg},
            )

        owner_module = TOOL_MODULE_MAP.get(clean_name)
        if (
            owner_module is not None
            and enabled_modules is not None
            and owner_module not in enabled_modules
        ):
            label = _TOOL_LABELS[clean_name]
            msg = (
                f"Инструмент '{clean_name}' недоступен: модуль '{owner_module}' отключён. "
                "Включите его в разделе «Настройки → Модули»."
            )
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool=clean_name,
                    label=label,
                    status="blocked",
                    args=safe_args,
                    summary=msg,
                ),
                payload={
                    "error": msg,
                    "blocked": True,
                    "module_id": owner_module,
                    "reason": "module_disabled",
                },
            )

        label = _TOOL_LABELS[clean_name]
        try:
            if clean_name == "get_portfolio_summary":
                return await self._get_portfolio_summary(label)
            if clean_name == "get_ticker_snapshot":
                return await self._get_ticker_snapshot(label, safe_args)
            if clean_name == "get_risk_settings":
                return self._get_risk_settings(label)
            if clean_name == "propose_order_diff":
                return await self._propose_order_diff(label, safe_args)
            if clean_name == "get_trades_journal":
                return self._get_trades_journal(label, safe_args)
            if clean_name == "analyze_position_analogues":
                return self._analyze_position_analogues(label, safe_args)
            if clean_name == "get_market_regime":
                return self._get_market_regime(label, safe_args)
            if clean_name == "analyze_stop_noise":
                return self._analyze_stop_noise(label, safe_args)
            if clean_name == "analyze_portfolio_correlations":
                return await self._analyze_portfolio_correlations(label, safe_args)
            if clean_name == "run_strategy_backtest":
                return self._run_strategy_backtest(label, safe_args)
            if clean_name == "inspect_chart_selection":
                return self._inspect_chart_selection(label, safe_args, chart_context)
            if clean_name == "get_intraday_scanner":
                return await self._get_intraday_scanner(label, safe_args)
            if clean_name == "get_microstructure_snapshot":
                return await self._get_microstructure_snapshot(label, safe_args)
            if clean_name == "get_session_guard_status":
                return await self._get_session_guard_status(label)
            if clean_name == "get_account_xray_audit":
                return self._get_account_xray_audit(label)
            if clean_name == "get_news_radar":
                return self._exec_get_news_radar(label, safe_args)
            if clean_name == "get_blackbox_status":
                return self._exec_get_blackbox_status(label)
            if clean_name == "get_market_screener":
                return await self._exec_get_market_screener(label, safe_args)
            if clean_name == "get_bonds_screener":
                return self._exec_get_bonds_screener(label, safe_args)
            if clean_name == "run_custom_screener":
                return await self._exec_run_custom_screener(label, safe_args)
            if clean_name == "propose_or_create_alert":
                return self._exec_propose_or_create_alert(label, safe_args)
        except Exception as exc:  # noqa: BLE001
            err = redact_secrets(str(exc)) or type(exc).__name__
            logger.warning("Copilot tool %s failed: %s", clean_name, err)
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool=clean_name,
                    label=label,
                    status="error",
                    args=safe_args,
                    summary=f"Ошибка выполнения: {err}",
                ),
                payload={"error": err},
            )

        msg = f"Инструмент '{clean_name}' не обработан."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool=clean_name,
                label=label,
                status="error",
                args=safe_args,
                summary=msg,
            ),
            payload={"error": msg},
        )

    async def _get_portfolio_summary(self, label: str) -> ToolExecutionResult:
        portfolio = await self._market_hub.get_portfolio()
        payload = portfolio.model_dump(mode="json")
        pos_count = len(portfolio.positions)
        summary = (
            f"Капитал {format_rub_ru(portfolio.total_equity_rub)}, "
            f"кэш {format_rub_ru(portfolio.cash_rub)}, "
            f"позиций: {pos_count}, "
            f"дневной P&L {format_rub_ru(portfolio.daily_pnl_rub)}."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_portfolio_summary",
                label=label,
                status="ok",
                args={},
                summary=summary,
            ),
            payload=payload,
        )

    async def _get_ticker_snapshot(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        raw_ticker = str(args.get("ticker", "")).strip().upper().lstrip("@")
        if raw_ticker not in _UNIVERSE_SET:
            supported = ", ".join(sorted(_UNIVERSE_SET))
            msg = f"Тикер '{raw_ticker or '—'}' не входит в поддерживаемую вселенную ({supported})."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_ticker_snapshot",
                    label=label,
                    status="error",
                    args={"ticker": raw_ticker},
                    summary=msg,
                ),
                payload={"error": msg},
            )

        raw_tf = str(args.get("timeframe", "1d")).strip().lower()
        primary_tf = Timeframe.H1 if raw_tf == "1h" else Timeframe.D1

        quotes = await self._market_hub.get_tickers()
        quote = next((q for q in quotes if q.ticker == raw_ticker), None)

        candles_1d = self._market_hub.get_candles(raw_ticker, Timeframe.D1, limit=120)
        candles_1h = self._market_hub.get_candles(raw_ticker, Timeframe.H1, limit=120)
        ema20_1d, ema50_1d = _extract_last_emas(candles_1d)
        ema20_1h, ema50_1h = _extract_last_emas(candles_1h)

        orderbook = await self._market_hub.get_orderbook(raw_ticker, depth=5)
        portfolio = await self._market_hub.get_portfolio()
        position = next((p for p in portfolio.positions if p.ticker == raw_ticker), None)

        bids_top = [lvl.model_dump(mode="json") for lvl in orderbook.bids[:5]]
        asks_top = [lvl.model_dump(mode="json") for lvl in orderbook.asks[:5]]

        payload: dict[str, Any] = {
            "ticker": raw_ticker,
            "name": quote.name if quote else raw_ticker,
            "sector": quote.sector if quote else None,
            "lot_size": quote.lot_size if quote else 1,
            "is_index": quote.is_index if quote else False,
            "timeframe": primary_tf.value,
            "quote": quote.model_dump(mode="json") if quote else None,
            "indicators": {
                "1d": {
                    "candles_count": len(candles_1d),
                    "ema20": format(ema20_1d, "f") if ema20_1d is not None else None,
                    "ema50": format(ema50_1d, "f") if ema50_1d is not None else None,
                    "last_close": format(candles_1d[-1].close, "f") if candles_1d else None,
                },
                "1h": {
                    "candles_count": len(candles_1h),
                    "ema20": format(ema20_1h, "f") if ema20_1h is not None else None,
                    "ema50": format(ema50_1h, "f") if ema50_1h is not None else None,
                    "last_close": format(candles_1h[-1].close, "f") if candles_1h else None,
                },
            },
            "orderbook": {
                "source": orderbook.source,
                "spread_abs": (
                    format(orderbook.spread_abs, "f") if orderbook.spread_abs is not None else None
                ),
                "spread_pct": (
                    format(orderbook.spread_pct, "f") if orderbook.spread_pct is not None else None
                ),
                "bids": bids_top,
                "asks": asks_top,
            },
            "position": position.model_dump(mode="json") if position else None,
        }

        price_str = format_rub_ru(quote.last_price) if quote else "—"
        chg_str = format_pct_ru(quote.change_pct, signed=True) if quote else "—"
        spread_str = (
            format_rub_ru(orderbook.spread_abs) if orderbook.spread_abs is not None else "—"
        )
        summary = f"{raw_ticker}: {price_str} ({chg_str}), спред {spread_str}, уровней 5/5."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_ticker_snapshot",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args={"ticker": raw_ticker, "timeframe": primary_tf.value},
                summary=summary,
            ),
            payload=payload,
        )

    def _get_risk_settings(self, label: str) -> ToolExecutionResult:
        settings_obj = self._order_service.get_risk_settings()
        payload = _to_json_dict(settings_obj)
        halted = bool(payload.get("trading_halted", False))
        ks_text = "ВКЛЮЧЁН (торговля остановлена)" if halted else "выключен"
        risk_pct = format_pct_ru(payload.get("max_risk_per_trade_pct"))
        pos_pct = format_pct_ru(
            payload.get("max_position_weight_pct", payload.get("max_position_pct"))
        )
        summary = f"Kill Switch: {ks_text}, риск/сделка ≤ {risk_pct}, вес позиции ≤ {pos_pct}."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_risk_settings",
                label=label,
                status="ok",
                args={},
                summary=summary,
            ),
            payload=payload,
        )

    async def _propose_order_diff(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        raw_ticker = str(args.get("ticker", "")).strip().upper().lstrip("@")
        if not raw_ticker:
            raise ValueError("Не указан тикер для черновика Order Diff.")
        raw_side = str(args.get("side", "")).strip().lower()
        if raw_side not in {"buy", "sell"}:
            raise ValueError(
                f"Некорректное направление сделки side={raw_side!r}; ожидается buy/sell."
            )
        side = OrderSide(raw_side)

        raw_order_type = str(args.get("order_type") or "MARKET").strip().upper()
        if raw_order_type not in {"MARKET", "LIMIT"}:
            raise ValueError(
                f"Некорректный тип заявки order_type={raw_order_type!r}; "
                "ожидается MARKET или LIMIT."
            )
        order_type: Literal["MARKET", "LIMIT"] = "LIMIT" if raw_order_type == "LIMIT" else "MARKET"
        limit_price = _parse_optional_decimal(args.get("limit_price"), "limit_price")
        entry_price = _parse_optional_decimal(args.get("entry_price"), "entry_price")
        if order_type == "LIMIT" and limit_price is None and entry_price is not None:
            limit_price = entry_price
        elif limit_price is not None and order_type == "MARKET":
            order_type = "LIMIT"
        stop_loss = _parse_optional_decimal(args.get("stop_loss"), "stop_loss")
        take_profit = _parse_optional_decimal(args.get("take_profit"), "take_profit")
        risk_pct = _parse_optional_decimal(args.get("risk_pct"), "risk_pct")
        risk_rub = _parse_optional_decimal(args.get("risk_rub"), "risk_rub")
        notional_rub = _parse_optional_decimal(args.get("notional_rub"), "notional_rub")
        lots = _parse_optional_int(args.get("lots"), "lots")
        if lots is not None and lots <= 0:
            raise ValueError("Количество лотов должно быть положительным целым числом.")

        raw_reason = args.get("reason")
        reason = (
            str(raw_reason).strip() if raw_reason is not None and str(raw_reason).strip() else None
        )

        req = _build_order_diff_request(
            ticker=raw_ticker,
            side=side,
            order_type=order_type,
            limit_price=limit_price,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            risk_pct=risk_pct,
            risk_rub=risk_rub,
            notional_rub=notional_rub,
            lots=lots,
            reason=reason,
        )
        diff_obj = await self._order_service.create_diff(req)
        diff_dict = _to_json_dict(diff_obj)
        diff_id = str(getattr(diff_obj, "id", None) or diff_dict.get("id") or "")
        verdict = str(getattr(diff_obj, "verdict", None) or diff_dict.get("verdict") or "OK")
        computed_lots = getattr(diff_obj, "lots", None)
        if computed_lots is None:
            computed_lots = diff_dict.get("lots", 0)
        entry_disp = format_rub_ru(diff_dict.get("entry_price"))
        side_label = "Покупка" if side == OrderSide.BUY else "Продажа"
        type_suffix = " (LIMIT)" if order_type == "LIMIT" else ""
        summary = (
            f"Создан DRAFT {diff_id or '—'}: {side_label}{type_suffix} {raw_ticker}, "
            f"{computed_lots} лот., вход {entry_disp}, вердикт {verdict}."
        )
        clean_args = {
            k: v
            for k, v in {
                "ticker": raw_ticker,
                "side": side.value,
                "order_type": order_type,
                "limit_price": format(limit_price, "f") if limit_price is not None else None,
                "entry_price": format(entry_price, "f") if entry_price is not None else None,
                "stop_loss": format(stop_loss, "f") if stop_loss is not None else None,
                "take_profit": format(take_profit, "f") if take_profit is not None else None,
                "risk_pct": format(risk_pct, "f") if risk_pct is not None else None,
                "risk_rub": format(risk_rub, "f") if risk_rub is not None else None,
                "notional_rub": format(notional_rub, "f") if notional_rub is not None else None,
                "lots": lots,
                "reason": reason,
            }.items()
            if v is not None
        }
        payload = {
            "order_diff_id": diff_id or None,
            "order_diff": diff_dict,
            "note": (
                "Создан черновик DRAFT. Заявка НЕ исполнена — требуется ручное подтверждение "
                "пользователем кнопкой «Подтвердить и исполнить»."
            ),
        }
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="propose_order_diff",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args=clean_args,
                summary=summary,
            ),
            payload=payload,
            order_diff=diff_dict,
            order_diff_id=diff_id or None,
        )

    def _get_trades_journal(self, label: str, args: dict[str, Any]) -> ToolExecutionResult:
        raw_limit = _parse_optional_int(args.get("limit"), "limit")
        limit = 20 if raw_limit is None else min(max(raw_limit, 1), 100)
        trades = self._order_service.list_trades(limit=limit)
        items = [_to_json_dict(t) for t in trades]
        summary = f"Загружено сделок из журнала: {len(items)}."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_trades_journal",
                label=label,
                status="ok",
                args={"limit": limit},
                summary=summary,
            ),
            payload={"count": len(items), "trades": items},
        )

    def _analyze_position_analogues(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        if self._ml_service is None:
            msg = "ML-диагностика недоступна в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="analyze_position_analogues",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_ticker = str(args.get("ticker", "")).strip().upper().lstrip("@")
        if not raw_ticker:
            raise ValueError("Не указан тикер для поиска ML-аналогов.")
        start_date = str(args["start_date"]).strip() if args.get("start_date") else None
        end_date = str(args["end_date"]).strip() if args.get("end_date") else None
        raw_k = _parse_optional_int(args.get("top_k"), "top_k")
        top_k = 15 if raw_k is None else min(max(raw_k, 3), 50)

        report = self._ml_service.analyze_analogues(
            raw_ticker,
            start_date=start_date,
            end_date=end_date,
            top_k=top_k,
            preview_count=5,
        )
        payload = _to_json_dict(report)
        matches_count = len(payload.get("matches") or payload.get("analogues") or [])
        summary = f"{raw_ticker}: найдено аналогов — {matches_count} (top_k={top_k})."
        ml_summary = {"kind": "analogues", "ticker": raw_ticker, "analogues": payload}
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="analyze_position_analogues",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args={
                    k: v
                    for k, v in {
                        "ticker": raw_ticker,
                        "start_date": start_date,
                        "end_date": end_date,
                        "top_k": top_k,
                    }.items()
                    if v is not None
                },
                summary=summary,
            ),
            payload=payload,
            ml_summary=ml_summary,
        )

    def _get_market_regime(self, label: str, args: dict[str, Any]) -> ToolExecutionResult:
        if self._ml_service is None:
            msg = "ML-диагностика режимов рынка недоступна."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_market_regime",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_ticker = str(args.get("ticker") or "").strip().upper().lstrip("@")
        if raw_ticker:
            regime = self._ml_service.get_ticker_regime(raw_ticker)
            if regime is None:
                msg = f"Режим рынка для {raw_ticker} пока не рассчитан."
                return ToolExecutionResult(
                    trace=ToolTraceEntry(
                        tool="get_market_regime",
                        label=f"{label} · {raw_ticker}",
                        status="error",
                        args={"ticker": raw_ticker},
                        summary=msg,
                    ),
                    payload={"error": msg},
                )
            payload = _to_json_dict(regime)
            regime_label = str(
                payload.get("label_ru")
                or payload.get("regime_label_ru")
                or payload.get("regime")
                or "неизвестен"
            )
            summary = f"{raw_ticker}: режим «{regime_label}»."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_market_regime",
                    label=f"{label} · {raw_ticker}",
                    status="ok",
                    args={"ticker": raw_ticker},
                    summary=summary,
                ),
                payload=payload,
                ml_summary={"kind": "regime", "ticker": raw_ticker, "regime": payload},
            )

        regimes = self._ml_service.get_regimes()
        items = [_to_json_dict(item) for item in regimes]
        summary = f"Загружены режимы рынка для {len(items)} инструментов."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_market_regime",
                label=label,
                status="ok",
                args={},
                summary=summary,
            ),
            payload={"count": len(items), "regimes": items},
            ml_summary={"kind": "regimes", "regimes": items},
        )

    def _analyze_stop_noise(self, label: str, args: dict[str, Any]) -> ToolExecutionResult:
        if self._ml_service is None:
            msg = "ML-оценка шума стоп-лосса недоступна."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="analyze_stop_noise",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_ticker = str(args.get("ticker", "")).strip().upper().lstrip("@")
        if not raw_ticker:
            raise ValueError("Не указан тикер для оценки шума стоп-лосса.")
        stop_loss = _parse_optional_decimal(args.get("stop_loss"), "stop_loss")
        if stop_loss is None or stop_loss <= _ZERO:
            raise ValueError("Укажите положительный stop_loss для оценки шума.")
        entry_price = _parse_optional_decimal(args.get("entry_price"), "entry_price")
        raw_side = str(args.get("side") or "buy").strip().lower()
        side_lit: Literal["buy", "sell"] = "sell" if raw_side == "sell" else "buy"

        noise = self._ml_service.analyze_stop_noise(
            raw_ticker,
            stop_loss,
            entry_price=entry_price,
            side=side_lit,
        )
        payload = _to_json_dict(noise)
        prob_pct = float(noise.noise_hit_prob_pct)
        safe_stop_str = format(noise.safe_stop_price, "f")
        band_low_str = format(noise.noise_band_low, "f")
        band_high_str = format(noise.noise_band_high, "f")
        noise_bound_str = band_low_str if side_lit == "buy" else band_high_str
        annotations = [
            {
                "price": noise_bound_str,
                "label": f"Граница шума ({format_rub_ru(noise_bound_str)})",
                "kind": "noise_bound",
                "color": "#f59e0b",
            },
            {
                "price": safe_stop_str,
                "label": f"Стоп за шумом ({format_rub_ru(safe_stop_str)})",
                "kind": "stop_suggestion",
                "color": "#22c55e",
            },
        ]
        summary = (
            f"{raw_ticker}: вероятность выбивания стопа {format_rub_ru(stop_loss)} за 3 дн. — "
            f"{prob_pct:.1f}%; ориентир за шумом: {format_rub_ru(safe_stop_str)}."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="analyze_stop_noise",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args={
                    k: v
                    for k, v in {
                        "ticker": raw_ticker,
                        "stop_loss": format(stop_loss, "f"),
                        "entry_price": format(entry_price, "f")
                        if entry_price is not None
                        else None,
                        "side": side_lit,
                    }.items()
                    if v is not None
                },
                summary=summary,
            ),
            payload=payload,
            ml_summary={"kind": "stop_noise", "ticker": raw_ticker, "stop_noise": payload},
            chart_annotations=annotations,
        )

    async def _analyze_portfolio_correlations(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        if self._ml_service is None:
            msg = "ML-диагностика корреляций портфеля недоступна."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="analyze_portfolio_correlations",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_window = _parse_optional_int(args.get("window_days"), "window_days")
        window_days = 60 if raw_window is None else min(max(raw_window, 10), 500)

        portfolio = await self._market_hub.get_portfolio()
        equity = portfolio.total_equity_rub
        tickers: list[str] = []
        weights: dict[str, float] = {}
        for pos in portfolio.positions:
            symbol = pos.ticker.upper().strip()
            if not symbol:
                continue
            if symbol not in tickers:
                tickers.append(symbol)
            mv = pos.market_value
            if mv is None:
                px = (
                    pos.last_price
                    if pos.last_price is not None and pos.last_price > _ZERO
                    else pos.avg_price
                )
                mv = Decimal(pos.quantity) * px
            if equity > _ZERO and mv > _ZERO:
                weights[symbol] = float(mv / equity)

        report = self._ml_service.analyze_portfolio_correlations(
            tickers,
            weights_by_ticker=weights or None,
            window_days=window_days,
        )
        payload = _to_json_dict(report)
        summary = (
            f"Проанализированы корреляции по {len(tickers)} позициям (окно {window_days} дн.)."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="analyze_portfolio_correlations",
                label=label,
                status="ok",
                args={"window_days": window_days, "tickers_count": len(tickers)},
                summary=summary,
            ),
            payload=payload,
            ml_summary={"kind": "portfolio_correlations", "portfolio": payload},
        )

    def _run_strategy_backtest(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        if self._backtest_service is None:
            msg = "Модуль Backtest Lab недоступен в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="run_strategy_backtest",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_ticker = str(args.get("ticker", "")).strip().upper().lstrip("@")
        if not raw_ticker:
            raise ValueError("Не указан тикер для запуска бэктеста.")
        strategy_id = (
            str(args.get("strategy_id") or args.get("strategy") or "ema_cross").strip().lower()
        )
        raw_years = _parse_optional_int(args.get("period_years"), "period_years")
        period_years = 3 if raw_years is None else min(max(raw_years, 1), 3)
        skip_stress = bool(args.get("skip_high_vol_stress", False))
        raw_tf = str(args.get("timeframe") or "").strip().lower()
        is_intraday_req = strategy_id in _INTRADAY_STRATEGIES or raw_tf in {"1m", "5m", "15m"}
        tf_str = raw_tf if raw_tf in _TIMEFRAME_MAP else ("5m" if is_intraday_req else "1d")
        eod_flat = bool(args.get("eod_flat", is_intraday_req))

        from src.domain.backtest import BacktestRequest

        req_kwargs: dict[str, Any] = {
            "ticker": raw_ticker,
            "strategy": strategy_id,
            "period_years": period_years,
            "skip_high_vol_stress": skip_stress,
        }
        model_fields = getattr(BacktestRequest, "model_fields", {})
        if "timeframe" in model_fields:
            req_kwargs["timeframe"] = _TIMEFRAME_MAP[tf_str]
        if "eod_flat" in model_fields:
            req_kwargs["eod_flat"] = eod_flat

        req = BacktestRequest(**req_kwargs)
        result = self._backtest_service.run(req)
        payload = _to_json_dict(result)
        payload.setdefault("timeframe", tf_str)
        payload.setdefault("eod_flat", eod_flat)
        total_ret = payload.get("total_return_pct")
        trades_cnt = payload.get("trades_count", len(payload.get("trades") or []))
        tf_tag = f" · {tf_str}" if is_intraday_req else ""
        flat_tag = " · EOD flat" if is_intraday_req and eod_flat else ""
        summary = (
            f"{raw_ticker} · {strategy_id}{tf_tag}{flat_tag} ({period_years} г.): "
            f"доходность {format_pct_ru(total_ret, signed=True)}, сделок: {trades_cnt}."
        )
        trace_args: dict[str, Any] = {
            "ticker": raw_ticker,
            "strategy": strategy_id,
            "period_years": period_years,
            "skip_high_vol_stress": skip_stress,
        }
        if is_intraday_req or raw_tf:
            trace_args["timeframe"] = tf_str
            trace_args["eod_flat"] = eod_flat
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="run_strategy_backtest",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args=trace_args,
                summary=summary,
            ),
            payload=payload,
            backtest_summary=payload,
        )

    def _compute_fallback_zone_poc(self, bars: list[Candle]) -> Decimal | None:
        if not bars:
            return None
        lo = min(c.low for c in bars)
        hi = max(c.high for c in bars)
        if hi <= lo:
            return lo.quantize(Decimal("0.01"))
        bins = 10
        span = hi - lo
        step = span / Decimal(bins)
        if step <= _ZERO:
            return lo.quantize(Decimal("0.01"))
        weights = [_ZERO] * bins
        for bar in bars:
            typical = (bar.high + bar.low + bar.close) / Decimal("3")
            idx = int(((typical - lo) / step).to_integral_value(rounding="ROUND_FLOOR"))
            idx = max(0, min(bins - 1, idx))
            weights[idx] += bar.volume if bar.volume > _ZERO else Decimal("1")
        best_idx = max(range(bins), key=lambda i: weights[i])
        center = lo + step * (Decimal(best_idx) + Decimal("0.5"))
        return center.quantize(Decimal("0.01"))

    def _inspect_chart_selection(
        self,
        label: str,
        args: dict[str, Any],
        chart_context: Any | None,
    ) -> ToolExecutionResult:
        ctx_ticker = getattr(chart_context, "ticker", None) if chart_context is not None else None
        ctx_tf = getattr(chart_context, "timeframe", None) if chart_context is not None else None
        ctx_sel = getattr(chart_context, "selection", None) if chart_context is not None else None
        ctx_levels = (
            list(getattr(chart_context, "user_levels", None) or [])
            if chart_context is not None
            else []
        )

        raw_ticker = str(args.get("ticker") or ctx_ticker or "SBER").strip().upper().lstrip("@")
        raw_tf = str(args.get("timeframe") or ctx_tf or "1d").strip().lower()
        tf = _TIMEFRAME_MAP.get(raw_tf, Timeframe.D1)

        from_ts = (
            str(args["from_ts"]).strip()
            if args.get("from_ts")
            else str(args["start_date"]).strip()
            if args.get("start_date")
            else (
                getattr(ctx_sel, "from_ts", None) or getattr(ctx_sel, "from_date", None)
                if ctx_sel is not None
                else None
            )
        )
        to_ts = (
            str(args["to_ts"]).strip()
            if args.get("to_ts")
            else str(args["end_date"]).strip()
            if args.get("end_date")
            else (
                getattr(ctx_sel, "to_ts", None) or getattr(ctx_sel, "to", None)
                if ctx_sel is not None
                else None
            )
        )
        start_date = from_ts[:10] if from_ts else None
        end_date = to_ts[:10] if to_ts else None

        store = self._resolve_market_store()
        candles: list[Candle] = []
        if store is not None and hasattr(store, "get_candles"):
            try:
                candles = list(store.get_candles(raw_ticker, tf, limit=500))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Store candle load skipped for %s: %s", raw_ticker, exc)
        if not candles:
            try:
                candles = list(self._market_hub.get_candles(raw_ticker, tf, limit=500))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Hub candle load skipped for %s: %s", raw_ticker, exc)

        selected_bars: list[Candle] = []
        if start_date and end_date:
            lo_date, hi_date = sorted((start_date, end_date))
            selected_bars = [c for c in candles if lo_date <= c.ts.date().isoformat() <= hi_date]
        elif candles:
            selected_bars = candles[-20:]

        zone_dict: dict[str, Any] | None = None
        eff_from_ts = from_ts or (selected_bars[0].ts.isoformat() if selected_bars else None)
        eff_to_ts = to_ts or (selected_bars[-1].ts.isoformat() if selected_bars else None)
        related_news: list[dict[str, Any]] = []
        if self._news_radar is not None and eff_from_ts and eff_to_ts:
            from_dt = _parse_iso_utc(eff_from_ts, is_end=False)
            to_dt = _parse_iso_utc(eff_to_ts, is_end=True)
            if from_dt is not None and to_dt is not None:
                if from_dt > to_dt:
                    from_dt, to_dt = to_dt, from_dt
                get_in_range = getattr(self._news_radar, "get_news_in_range", None)
                if callable(get_in_range):
                    try:
                        raw_news = get_in_range(
                            raw_ticker,
                            from_dt - timedelta(minutes=15),
                            to_dt,
                            include_macro=True,
                            limit=10,
                        )
                        related_news = [_to_json_dict(item) for item in list(raw_news or [])]
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "Selection news lookup skipped for %s: %s",
                            raw_ticker,
                            redact_secrets(str(exc)),
                        )
        if eff_from_ts and eff_to_ts:
            try:
                from src.domain.zone_analyzer import analyze_zone

                zone_obj = analyze_zone(
                    raw_ticker,
                    tf,
                    eff_from_ts,
                    eff_to_ts,
                    market_store=store,
                    candles=candles or None,
                    ml_service=self._ml_service,
                    related_news=related_news,
                )
                zone_dict = _to_json_dict(zone_obj)
            except ImportError:
                zone_dict = None
            except Exception as exc:  # noqa: BLE001
                logger.debug("analyze_zone fallback for %s: %s", raw_ticker, exc)
                zone_dict = None

        sel_high: Decimal | None = None
        sel_low: Decimal | None = None
        sel_open: Decimal | None = None
        sel_close: Decimal | None = None
        sel_change_rub: Decimal | None = None
        sel_change_pct: Decimal | None = None
        sel_range_pct: Decimal | None = None
        sel_close_pos_pct: Decimal | None = None
        total_volume = _ZERO
        avg_volume: Decimal | None = None
        bars_count = len(selected_bars)
        poc_price: Decimal | None = None

        if selected_bars:
            sel_high = max(c.high for c in selected_bars)
            sel_low = min(c.low for c in selected_bars)
            sel_open = selected_bars[0].open
            sel_close = selected_bars[-1].close
            sel_change_rub = (sel_close - sel_open).quantize(Decimal("0.01"))
            if sel_open > _ZERO:
                sel_change_pct = ((sel_close - sel_open) / sel_open * Decimal("100")).quantize(
                    Decimal("0.01")
                )
            if sel_low > _ZERO:
                sel_range_pct = ((sel_high - sel_low) / sel_low * Decimal("100")).quantize(
                    Decimal("0.01")
                )
            if sel_high > sel_low:
                sel_close_pos_pct = (
                    (sel_close - sel_low) / (sel_high - sel_low) * Decimal("100")
                ).quantize(Decimal("0.1"))
            total_volume = sum((c.volume for c in selected_bars), _ZERO)
            avg_volume = (total_volume / Decimal(bars_count)).quantize(Decimal("0.01"))
            poc_price = self._compute_fallback_zone_poc(selected_bars)
        elif ctx_sel is not None:
            bars_count = int(getattr(ctx_sel, "bars_count", 0) or 0)
            sel_high = _parse_optional_decimal(getattr(ctx_sel, "high", None), "high")
            sel_low = _parse_optional_decimal(getattr(ctx_sel, "low", None), "low")
            sel_change_pct = _parse_optional_decimal(
                getattr(ctx_sel, "change_pct", None),
                "change_pct",
            )
            if sel_high is not None and sel_low is not None:
                poc_price = ((sel_high + sel_low) / Decimal("2")).quantize(Decimal("0.01"))

        if zone_dict is None:
            ema20, ema50 = _extract_last_emas(selected_bars or candles)
            ema_context_ru = "данных EMA недостаточно"
            if sel_close is not None and ema20 is not None and ema50 is not None:
                if sel_close > ema20 > ema50:
                    ema_context_ru = "цена выше EMA20 и EMA50 (восходящий контекст)"
                elif sel_close < ema20 < ema50:
                    ema_context_ru = "цена ниже EMA20 и EMA50 (нисходящий контекст)"
                else:
                    ema_context_ru = "смешанная структура вокруг EMA20/EMA50"

            pattern_type = "consolidation"
            pattern_label_ru = "Консолидация / боковик"
            if sel_change_pct is not None:
                if sel_change_pct >= Decimal("2"):
                    pattern_type = "impulse_up"
                    pattern_label_ru = "Восходящий импульс"
                elif sel_change_pct <= Decimal("-2"):
                    pattern_type = "impulse_down"
                    pattern_label_ru = "Нисходящий импульс"

            vol_ratio: Decimal | None = None
            baseline_volume: Decimal | None = None
            if candles and avg_volume is not None and avg_volume > _ZERO:
                all_vols = [c.volume for c in candles if c.volume > _ZERO]
                if all_vols:
                    baseline_volume = (sum(all_vols, _ZERO) / Decimal(len(all_vols))).quantize(
                        Decimal("0.01")
                    )
                    if baseline_volume > _ZERO:
                        vol_ratio = (avg_volume / baseline_volume).quantize(Decimal("0.01"))

            fallback_facts: list[str] = []
            if bars_count > 0:
                fallback_facts.append(f"Диапазон охватывает {bars_count} баров ({tf.value}).")
            if vol_ratio is not None:
                fallback_facts.append(
                    f"Средний объём к базовому: {format_decimal_ru(vol_ratio, decimals=2)}×."
                )

            zone_dict = {
                "ticker": raw_ticker,
                "timeframe": tf.value,
                "from_ts": eff_from_ts,
                "to_ts": eff_to_ts,
                "bars_count": bars_count,
                "duration_label_ru": f"{bars_count} баров ({tf.value})" if bars_count else "—",
                "open": format(sel_open, "f") if sel_open is not None else None,
                "close": format(sel_close, "f") if sel_close is not None else None,
                "change_rub": format(sel_change_rub, "f") if sel_change_rub is not None else None,
                "change_pct": format(sel_change_pct, "f") if sel_change_pct is not None else None,
                "high": format(sel_high, "f") if sel_high is not None else None,
                "low": format(sel_low, "f") if sel_low is not None else None,
                "range_pct": format(sel_range_pct, "f") if sel_range_pct is not None else None,
                "close_position_pct": (
                    format(sel_close_pos_pct, "f") if sel_close_pos_pct is not None else None
                ),
                "pattern_type": pattern_type,
                "pattern_label_ru": pattern_label_ru,
                "pattern_facts": fallback_facts,
                "total_volume": format(total_volume, "f") if selected_bars else None,
                "avg_volume": format(avg_volume, "f") if avg_volume is not None else None,
                "baseline_volume": (
                    format(baseline_volume, "f") if baseline_volume is not None else None
                ),
                "vol_ratio": format(vol_ratio, "f") if vol_ratio is not None else None,
                "volume_poc_price": format(poc_price, "f") if poc_price is not None else None,
                "volume_trend": "stable",
                "volume_trend_label_ru": "ровный профиль объёма",
                "support_level": format(sel_low, "f") if sel_low is not None else None,
                "resistance_level": format(sel_high, "f") if sel_high is not None else None,
                "ema20": format(ema20, "f") if ema20 is not None else None,
                "ema50": format(ema50, "f") if ema50 is not None else None,
                "ema_context_ru": ema_context_ru,
                "vwap": None,
                "vwap_dist_pct": None,
                "rsi14_start": None,
                "rsi14_end": None,
                "atr14": None,
                "move_in_atr": None,
                "chart_annotations": [],
                "cnn_analogues_summary": None,
                "related_news": related_news,
            }

        # Sync top-level backwards-compatible metrics from zone_dict when present
        z_high = _parse_optional_decimal(zone_dict.get("high"), "high")
        z_low = _parse_optional_decimal(zone_dict.get("low"), "low")
        z_open = _parse_optional_decimal(zone_dict.get("open"), "open")
        z_close = _parse_optional_decimal(zone_dict.get("close"), "close")
        z_change_pct = _parse_optional_decimal(zone_dict.get("change_pct"), "change_pct")
        z_total_vol = _parse_optional_decimal(zone_dict.get("total_volume"), "total_volume")
        z_avg_vol = _parse_optional_decimal(zone_dict.get("avg_volume"), "avg_volume")
        z_bars = int(zone_dict.get("bars_count") or bars_count)
        z_poc = zone_dict.get("volume_poc_price")
        z_support = zone_dict.get("support_level") or zone_dict.get("low")
        z_resistance = zone_dict.get("resistance_level") or zone_dict.get("high")

        ref_price = z_close if z_close is not None else sel_close
        if ref_price is None and z_high is not None and z_low is not None:
            ref_price = (z_high + z_low) / Decimal("2")

        level_items: list[dict[str, Any]] = []
        for lvl in ctx_levels:
            lvl_price = _parse_optional_decimal(getattr(lvl, "price", None), "price")
            if lvl_price is None:
                continue
            dist = abs(lvl_price - ref_price) if ref_price is not None else _ZERO
            level_items.append(
                {
                    "id": str(getattr(lvl, "id", "")),
                    "price": format(lvl_price, "f"),
                    "label": str(getattr(lvl, "label", "") or ""),
                    "kind": str(getattr(lvl, "kind", "custom")),
                    "_dist": dist,
                }
            )
        level_items.sort(key=lambda item: item["_dist"])
        nearest_levels = [
            {k: v for k, v in item.items() if k != "_dist"} for item in level_items[:4]
        ]

        analogues_payload: dict[str, Any] | None = None
        if isinstance(zone_dict.get("cnn_analogues_summary"), dict):
            analogues_payload = zone_dict["cnn_analogues_summary"]
        elif self._ml_service is not None:
            try:
                report = self._ml_service.analyze_analogues(
                    raw_ticker,
                    start_date=start_date,
                    end_date=end_date,
                    top_k=15,
                    preview_count=5,
                )
                analogues_payload = _to_json_dict(report)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Selection analogues skipped for %s: %s", raw_ticker, exc)

        annotations: list[dict[str, Any]] = []
        seen_ann: set[tuple[str, str]] = set()

        def _add_ann(price: Any, ann_label: str, kind: str, color: str) -> None:
            if price is None:
                return
            p_str = str(price)
            key = (ann_label, p_str)
            if key in seen_ann:
                return
            seen_ann.add(key)
            annotations.append({"price": p_str, "label": ann_label, "kind": kind, "color": color})

        if z_poc is not None:
            _add_ann(z_poc, f"Volume POC ({format_rub_ru(z_poc)})", "level", "#f59e0b")
        if z_support is not None:
            _add_ann(z_support, f"Поддержка зоны ({format_rub_ru(z_support)})", "level", "#10b981")
        if z_resistance is not None:
            _add_ann(
                z_resistance,
                f"Сопротивление зоны ({format_rub_ru(z_resistance)})",
                "level",
                "#f43f5e",
            )
        for lvl in nearest_levels[:2]:
            lvl_kind = lvl["kind"]
            lbl = lvl["label"] or (
                "Поддержка"
                if lvl_kind == "support"
                else "Сопротивление"
                if lvl_kind == "resistance"
                else "Уровень"
            )
            _add_ann(lvl["price"], f"{lbl} ({format_rub_ru(lvl['price'])})", "level", "#a78bfa")

        # Include any extra annotations produced by zone_analyzer without duplicating labels
        existing_labels = {a["label"].split(" (")[0].lower() for a in annotations}
        for raw_ann in zone_dict.get("chart_annotations") or []:
            if not isinstance(raw_ann, dict) or raw_ann.get("price") is None:
                continue
            r_label = str(raw_ann.get("label") or "")
            if r_label.split(" (")[0].lower() in existing_labels:
                continue
            raw_kind = str(raw_ann.get("kind") or "level")
            norm_kind = (
                raw_kind
                if raw_kind in {"level", "noise_bound", "target", "stop_suggestion"}
                else "level"
            )
            _add_ann(
                raw_ann["price"],
                r_label or "Уровень зоны",
                norm_kind,
                str(raw_ann.get("color") or "#38bdf8"),
            )

        payload: dict[str, Any] = {
            "ticker": raw_ticker,
            "timeframe": tf.value,
            "start_date": start_date,
            "end_date": end_date,
            "bars_count": z_bars,
            "high": format(z_high, "f") if z_high is not None else None,
            "low": format(z_low, "f") if z_low is not None else None,
            "open": format(z_open, "f") if z_open is not None else None,
            "close": format(z_close, "f") if z_close is not None else None,
            "change_pct": format(z_change_pct, "f") if z_change_pct is not None else None,
            "total_volume": format(z_total_vol, "f") if z_total_vol is not None else None,
            "avg_volume": format(z_avg_vol, "f") if z_avg_vol is not None else None,
            "nearest_user_levels": nearest_levels,
            "analogues": analogues_payload,
            "related_news": related_news,
            "zone_analysis": zone_dict,
        }
        range_text = f"{start_date}…{end_date}" if start_date and end_date else "последние бары"
        summary = (
            f"{raw_ticker} ({range_text}): {z_bars} баров, "
            f"изм. {format_pct_ru(z_change_pct, signed=True)}, "
            f"POC {format_rub_ru(z_poc)}, "
            f"диапазон {format_rub_ru(z_low)}–{format_rub_ru(z_high)}."
        )
        ml_summary: dict[str, Any] | None = (
            {"kind": "selection_analogues", "ticker": raw_ticker, "analogues": analogues_payload}
            if analogues_payload is not None
            else {"kind": "zone_analysis", "ticker": raw_ticker, "zone_analysis": zone_dict}
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="inspect_chart_selection",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args={
                    k: v
                    for k, v in {
                        "ticker": raw_ticker,
                        "timeframe": tf.value,
                        "start_date": start_date,
                        "end_date": end_date,
                    }.items()
                    if v is not None
                },
                summary=summary,
            ),
            payload=payload,
            ml_summary=ml_summary,
            chart_annotations=annotations,
        )

    def _resolve_market_store(self) -> Any | None:
        if self._market_store is not None:
            return self._market_store
        store = getattr(self._market_hub, "market_store", None)
        if store is not None:
            return store
        return getattr(self._market_hub, "_market_store", None)

    async def _get_intraday_scanner(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        raw_asset = str(args.get("asset_class") or "all").strip().lower()
        if raw_asset not in {"all", "stock", "futures"}:
            raw_asset = "all"
        raw_limit = _parse_optional_int(args.get("limit"), "limit")
        limit = 10 if raw_limit is None else min(max(raw_limit, 1), 30)
        asset_filter: str | None = None if raw_asset == "all" else raw_asset

        try:
            from src.domain.intraday import build_intraday_scanner
        except ImportError:
            msg = "Интрадей-сканер пока не инициализирован (модуль intraday недоступен)."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_intraday_scanner",
                    label=label,
                    status="ok",
                    args={"asset_class": raw_asset, "limit": limit},
                    summary=msg,
                ),
                payload={"asset_class": raw_asset, "count": 0, "rows": []},
            )

        store = self._resolve_market_store()
        quotes_map: dict[str, Quote] | None = None
        try:
            quotes = await self._market_hub.get_tickers()
            if quotes:
                quotes_map = {q.ticker.upper(): q for q in quotes}
        except Exception:  # noqa: BLE001
            quotes_map = None

        try:
            rows = build_intraday_scanner(store, quotes_map, asset_filter=asset_filter)
        except FileNotFoundError:
            rows = []

        serialized = [_to_json_dict(row) for row in rows[:limit]]
        top_names = ", ".join(str(r.get("ticker", "")) for r in serialized[:5] if r.get("ticker"))
        summary = f"Найдено инструментов «В игре»: {len(serialized)}" + (
            f" ({top_names})." if top_names else " (данные 1m пока не загружены)."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_intraday_scanner",
                label=label,
                status="ok",
                args={"asset_class": raw_asset, "limit": limit},
                summary=summary,
            ),
            payload={"asset_class": raw_asset, "count": len(serialized), "rows": serialized},
        )

    async def _get_microstructure_snapshot(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        raw_ticker = str(args.get("ticker", "")).strip().upper().lstrip("@")
        if raw_ticker not in _UNIVERSE_SET:
            msg = f"Тикер '{raw_ticker or '—'}' не входит в поддерживаемую вселенную."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_microstructure_snapshot",
                    label=label,
                    status="error",
                    args={"ticker": raw_ticker},
                    summary=msg,
                ),
                payload={"error": msg},
            )

        raw_tf = str(args.get("timeframe") or "5m").strip().lower()
        tf = _TIMEFRAME_MAP.get(raw_tf, Timeframe.M5)

        micro_obj: Any = None
        get_micro_fn = getattr(self._market_hub, "get_microstructure", None)
        if callable(get_micro_fn):
            try:
                micro_obj = await _maybe_await(get_micro_fn(raw_ticker))
            except NotImplementedError:
                micro_obj = None

        if micro_obj is None:
            from src.domain.microstructure import analyze_microstructure

            orderbook = await self._market_hub.get_orderbook(raw_ticker, depth=15)
            tape: list[Any] = []
            get_tape_fn = getattr(self._market_hub, "get_tape", None)
            if callable(get_tape_fn):
                raw_tape = await _maybe_await(get_tape_fn(raw_ticker))
                tape = list(raw_tape) if raw_tape else []
            micro_obj = analyze_microstructure(orderbook, tape)

        micro_payload = _to_json_dict(micro_obj)

        overlays_payload: dict[str, Any] | None = None
        try:
            from src.domain.intraday import build_intraday_overlays

            store = self._resolve_market_store()
            candles: list[Candle] = []
            if store is not None and hasattr(store, "get_candles"):
                candles = list(store.get_candles(raw_ticker, tf, limit=500))
            if not candles and hasattr(self._market_hub, "get_candles"):
                candles = list(self._market_hub.get_candles(raw_ticker, tf, limit=500))
            if candles:
                overlays_obj = build_intraday_overlays(raw_ticker, tf, candles)
                overlays_payload = _to_json_dict(overlays_obj)
        except ImportError:
            overlays_payload = None
        except Exception as exc:  # noqa: BLE001
            logger.debug("Overlays skipped in micro tool for %s: %s", raw_ticker, exc)
            overlays_payload = None

        annotations: list[dict[str, Any]] = []
        if overlays_payload:
            vwap_val = overlays_payload.get("vwap")
            orh_val = overlays_payload.get("orh")
            orl_val = overlays_payload.get("orl")
            if vwap_val is not None:
                annotations.append(
                    {
                        "price": str(vwap_val),
                        "label": f"VWAP ({format_rub_ru(vwap_val)})",
                        "kind": "level",
                        "color": "#38bdf8",
                    }
                )
            if orh_val is not None:
                annotations.append(
                    {
                        "price": str(orh_val),
                        "label": f"ORH ({format_rub_ru(orh_val)})",
                        "kind": "level",
                        "color": "#10b981",
                    }
                )
            if orl_val is not None:
                annotations.append(
                    {
                        "price": str(orl_val),
                        "label": f"ORL ({format_rub_ru(orl_val)})",
                        "kind": "level",
                        "color": "#f43f5e",
                    }
                )

        walls = micro_payload.get("walls") or []
        largest_wall: dict[str, Any] | None = None
        if isinstance(walls, list) and walls:

            def _wall_weight(item: Any) -> Decimal:
                if not isinstance(item, dict):
                    return _ZERO
                try:
                    return Decimal(str(item.get("notional_rub") or item.get("lots") or "0"))
                except InvalidOperation:
                    return _ZERO

            candidate = max(
                (w for w in walls if isinstance(w, dict)),
                key=_wall_weight,
                default=None,
            )
            if candidate is not None and candidate.get("price") is not None:
                largest_wall = candidate
                wall_side = str(candidate.get("side") or "WALL").upper()
                mult = format_decimal_ru(candidate.get("multiple_of_median"), decimals=1)
                annotations.append(
                    {
                        "price": str(candidate["price"]),
                        "label": (
                            f"Плотность {wall_side} {format_rub_ru(candidate['price'])} ({mult}×)"
                        ),
                        "kind": "level",
                        "color": "#f59e0b",
                    }
                )

        payload: dict[str, Any] = {
            "ticker": raw_ticker,
            "timeframe": tf.value,
            **micro_payload,
            "overlays": overlays_payload,
            "largest_wall": largest_wall,
        }
        spread_str = format_decimal_ru(micro_payload.get("spread_bps"), decimals=1)
        imb_str = format_decimal_ru(micro_payload.get("imbalance_ratio"), decimals=2)
        buy_p_str = format_pct_ru(micro_payload.get("tape_buy_pressure_pct"), decimals=1)
        walls_cnt = len(walls) if isinstance(walls, list) else 0
        summary = (
            f"{raw_ticker}: спред {spread_str} bps, дисбаланс {imb_str}, "
            f"давление покупок {buy_p_str}, плотностей: {walls_cnt}."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_microstructure_snapshot",
                label=f"{label} · {raw_ticker}",
                status="ok",
                args={"ticker": raw_ticker, "timeframe": tf.value},
                summary=summary,
            ),
            payload=payload,
            chart_annotations=annotations,
        )

    async def _get_session_guard_status(self, label: str) -> ToolExecutionResult:
        get_status_fn = getattr(self._order_service, "get_session_status", None)
        if callable(get_status_fn):
            raw_status = await _maybe_await(get_status_fn())
            payload = _to_json_dict(raw_status)
        else:
            settings_obj = self._order_service.get_risk_settings()
            settings_dict = _to_json_dict(settings_obj)
            session_info: dict[str, Any] = {}
            try:
                from src.domain.risk_engine import classify_moex_session

                session_info = _to_json_dict(classify_moex_session())
            except (ImportError, AttributeError):
                session_info = {"session": "UNKNOWN", "label_ru": "Неизвестно", "is_thin": False}
            payload = {
                **session_info,
                "trades_today": 0,
                "max_trades_per_day": settings_dict.get("max_trades_per_day", 8),
                "cooldown_active": False,
                "cooldown_until_utc": None,
                "cooldown_remaining_seconds": 0,
                "consecutive_losses": 0,
                "overnight_cash_hint": session_info.get("overnight_cash_hint"),
            }

        session_label = str(payload.get("label_ru") or payload.get("session") or "—")
        trades_today = payload.get("trades_today", 0)
        max_trades = payload.get("max_trades_per_day", 8)
        cd_active = bool(payload.get("cooldown_active", False))
        cd_text = (
            f"АКТИВЕН ({payload.get('cooldown_remaining_seconds', 0)} сек.)"
            if cd_active
            else "выключен"
        )
        summary = (
            f"Сессия MOEX: {session_label}, сделок: {trades_today}/{max_trades}, "
            f"анти-тильт: {cd_text}."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_session_guard_status",
                label=label,
                status="ok",
                args={},
                summary=summary,
            ),
            payload=payload,
        )

    def _get_account_xray_audit(self, label: str) -> ToolExecutionResult:
        if self._xray_service is None:
            msg = "Модуль рентгена счёта (X-Ray) недоступен в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_account_xray_audit",
                    label=label,
                    status="error",
                    args={},
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_summary = self._xray_service.get_summary()
        payload = _to_json_dict(raw_summary)
        net_pnl = payload.get("actual_net_pnl_rub")
        win_rate = payload.get("win_rate_pct")
        leaks = payload.get("leaks") or []
        what_if = payload.get("what_if") or {}
        saved_rub = what_if.get("saved_rub") if isinstance(what_if, dict) else None
        summary = (
            f"Чистый P&L: {format_rub_ru(net_pnl)}, "
            f"Win Rate: {format_pct_ru(win_rate)}, "
            f"утечек: {len(leaks)}, "
            f"потенц. экономия What-If: {format_rub_ru(saved_rub)}."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_account_xray_audit",
                label=label,
                status="ok",
                args={},
                summary=summary,
            ),
            payload=payload,
        )

    def _exec_get_news_radar(self, label: str, args: dict[str, Any]) -> ToolExecutionResult:
        if self._news_radar is None:
            msg = "Модуль News Radar недоступен в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_news_radar",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        raw_ticker = str(args.get("ticker") or "").strip().upper().lstrip("@")
        ticker: str | None = raw_ticker or None
        raw_shock = str(args.get("shock_level") or "").strip().upper()
        shock_level: str | None = raw_shock if raw_shock in {"HIGH", "MEDIUM", "LOW"} else None
        raw_hours = _parse_optional_int(args.get("hours"), "hours")
        hours: int | None = min(max(raw_hours, 1), 720) if raw_hours is not None else None
        raw_limit = _parse_optional_int(args.get("limit"), "limit")
        limit = 15 if raw_limit is None else min(max(raw_limit, 1), 100)

        raw_items = list(
            self._news_radar.list_news(
                ticker=ticker,
                shock_level=shock_level,
                hours=hours,
                limit=limit,
            )
        )
        labels_map: dict[str, dict[str, Any]] = {}
        if self._recorder is not None:
            get_labels = getattr(self._recorder, "get_labels_map", None)
            if callable(get_labels):
                raw_map = get_labels()
                if isinstance(raw_map, dict):
                    labels_map = {
                        str(k): _to_json_dict(v) for k, v in raw_map.items() if isinstance(v, dict)
                    }

        items: list[dict[str, Any]] = []
        for entry in raw_items:
            data = _to_json_dict(entry)
            item_id = str(data.get("id") or "")
            lbl = labels_map.get(item_id)
            if lbl:
                for key in (
                    "price_t0",
                    "ret_5m_pct",
                    "ret_15m_pct",
                    "ret_60m_pct",
                    "vol_spike_15m",
                    "labeled_status",
                ):
                    if key in lbl:
                        data[key] = lbl[key]
            items.append(data)

        active_shock_dict: dict[str, Any] | None = None
        if ticker is not None:
            get_shock = getattr(self._news_radar, "get_active_shock", None)
            if callable(get_shock):
                raw_shock_obj = get_shock(ticker, window_minutes=30)
                if raw_shock_obj is not None:
                    active_shock_dict = _to_json_dict(raw_shock_obj)

        high_count = sum(1 for i in items if str(i.get("shock_level") or "").upper() == "HIGH")
        scope = ticker or "MOEX"
        summary = f"{scope}: найдено новостей — {len(items)}" + (
            f" (HIGH-шоков: {high_count})." if high_count else "."
        )
        clean_args = {
            k: v
            for k, v in {
                "ticker": ticker,
                "shock_level": shock_level,
                "hours": hours,
                "limit": limit,
            }.items()
            if v is not None
        }
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_news_radar",
                label=f"{label} · {scope}" if ticker else label,
                status="ok",
                args=clean_args,
                summary=summary,
            ),
            payload={
                "count": len(items),
                "items": items,
                "active_shock": active_shock_dict,
                "filters": clean_args,
            },
        )

    def _exec_get_blackbox_status(self, label: str) -> ToolExecutionResult:
        if self._recorder is None:
            msg = "Модуль Black-Box Recorder недоступен в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_blackbox_status",
                    label=label,
                    status="error",
                    args={},
                    summary=msg,
                ),
                payload={"error": msg},
            )
        stats = _to_json_dict(self._recorder.get_stats())
        snaps = stats.get("market_snapshots_count", 0)
        events = stats.get("news_events_count", 0)
        labeled = stats.get("labeled_count", 0)
        disk_mb = format_decimal_ru(stats.get("disk_mb", 0), decimals=2)
        summary = (
            f"Снимков: {snaps}, новостей: {events} (размечено Event-Study: {labeled}), "
            f"диск: {disk_mb} МБ."
        )
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_blackbox_status",
                label=label,
                status="ok",
                args={},
                summary=summary,
            ),
            payload=stats,
        )

    async def _exec_get_market_screener(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        if self._screener_service is None:
            msg = "Модуль «Таблица текущих торгов» недоступен в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_market_screener",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        asset_class = str(args.get("asset_class") or "all")
        preset = str(args.get("preset") or "all")
        search = args.get("search")
        rows = await self._screener_service.get_screener(
            asset_class=asset_class,
            preset=preset,
            search=str(search) if search else None,
        )
        items = [_to_json_dict(r) for r in rows[:20]]
        summary = f"Инструментов в скринере: {len(rows)} (показано {len(items)})."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_market_screener",
                label=label,
                status="ok",
                args=args,
                summary=summary,
            ),
            payload={"rows": items, "count": len(rows)},
        )

    async def _exec_run_custom_screener(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        def _err(msg: str) -> ToolExecutionResult:
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="run_custom_screener",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )

        if self._screener_service is None:
            return _err("Модуль «Таблица текущих торгов» недоступен.")
        raw_query = args.get("rule_query")
        text = args.get("query_text")
        try:
            if isinstance(raw_query, dict):
                query = ScreenerRuleQuery.model_validate(raw_query)
            elif isinstance(text, str) and text.strip():
                query = parse_nl_screener_query(text)
            else:
                return _err("Укажите rule_query или query_text.")
        except ValueError as exc:
            return _err(f"Некорректное правило скринера: {redact_secrets(str(exc))}")
        rows = await self._screener_service.run_rule_query(query)
        items = [_to_json_dict(r) for r in rows]
        summary = f"Умный скринер: найдено {len(items)} инструментов."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="run_custom_screener",
                label=label,
                status="ok",
                args=args,
                summary=summary,
            ),
            payload={
                "rule_query": query.model_dump(mode="json"),
                "rows": items,
                "count": len(items),
            },
        )

    def _exec_propose_or_create_alert(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        def _err(msg: str) -> ToolExecutionResult:
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="propose_or_create_alert",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )

        raw_spec = args.get("alert_spec")
        text = args.get("query_text")
        try:
            if isinstance(raw_spec, dict):
                specs = [AlertCreateRequest.model_validate(raw_spec)]
            elif isinstance(text, str) and text.strip():
                specs = parse_nl_alert_specs(text)
            else:
                return _err("Укажите alert_spec или query_text.")
        except ValueError as exc:
            return _err(f"Некорректное правило алерта: {redact_secrets(str(exc))}")
        alert_service = self._alert_service
        create = bool(args.get("create", True)) and alert_service is not None
        items: list[dict[str, Any]] = []
        for spec in specs:
            if create and alert_service is not None:
                view = alert_service.create_alert(spec)
                items.append(_to_json_dict(view))
            else:
                items.append(_to_json_dict(spec))
        mode = "created" if create else "proposed"
        parts = [
            f"{s.ticker} {s.rule_type}" + (f" {format(s.threshold, 'f')}" if s.threshold else "")
            for s in specs
        ]
        verb = "Создан" if create else "Предложен"
        summary = f"{verb} алерт: " + "; ".join(parts)
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="propose_or_create_alert",
                label=label,
                status="ok",
                args=args,
                summary=summary,
            ),
            payload={"mode": mode, "alerts": items, "count": len(items)},
        )

    def _exec_get_bonds_screener(
        self,
        label: str,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        if self._bonds_service is None:
            msg = "Модуль «Облигации ОФЗ / ВДО» недоступен в текущей конфигурации."
            return ToolExecutionResult(
                trace=ToolTraceEntry(
                    tool="get_bonds_screener",
                    label=label,
                    status="error",
                    args=args,
                    summary=msg,
                ),
                payload={"error": msg},
            )
        bond_type = str(args["bond_type"]).upper() if args.get("bond_type") else None
        min_ytm = _parse_filter_decimal(args.get("min_ytm"))
        max_years = _parse_filter_decimal(args.get("max_years"))
        search = str(args["search"]) if args.get("search") else None
        bonds = self._bonds_service.list_bonds(
            bond_type=bond_type,
            min_ytm=min_ytm,
            max_years=max_years,
            search=search,
        )
        items = [_to_json_dict(b) for b in bonds[:20]]
        summary = f"Найдено облигаций: {len(bonds)} (показано {len(items)})."
        return ToolExecutionResult(
            trace=ToolTraceEntry(
                tool="get_bonds_screener",
                label=label,
                status="ok",
                args=args,
                summary=summary,
            ),
            payload={"bonds": items, "count": len(bonds)},
        )


def _parse_filter_decimal(raw: Any) -> Decimal | None:
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        dec = Decimal(str(raw).replace(",", ".").strip())
        return dec if dec.is_finite() else None
    except InvalidOperation:
        return None
