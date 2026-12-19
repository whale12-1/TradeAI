"""Read-only and draft-only tool definitions and executor for the AI Copilot.

Hard safety invariant (AI-to-Money Wall):
    Copilot NEVER places, modifies, cancels, or approves real or paper orders directly.
    The only mutating tool exposed is ``propose_order_diff``, which creates a ``DRAFT``
    OrderDiff ticket requiring explicit manual confirmation by the user.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from src.core.logging import redact_secrets
from src.domain.models import (
    Candle,
    Orderbook,
    OrderSide,
    PortfolioSummary,
    Quote,
    Timeframe,
    compute_ema_series,
)
from src.domain.universe import ALL_UNIVERSE_TICKERS

logger = logging.getLogger(__name__)

_UNIVERSE_SET = frozenset(ALL_UNIVERSE_TICKERS)
_ZERO = Decimal("0")

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "get_portfolio_summary",
        "get_ticker_snapshot",
        "get_risk_settings",
        "propose_order_diff",
        "get_trades_journal",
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
)

_TOOL_LABELS: dict[str, str] = {
    "get_portfolio_summary": "Сводка портфеля",
    "get_ticker_snapshot": "Снимок тикера и стакана",
    "get_risk_settings": "Риск-лимиты и Kill Switch",
    "propose_order_diff": "Черновик Order Diff",
    "get_trades_journal": "Журнал сделок",
}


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
    """Executes the 5 strictly sandboxed Copilot tools with audit tracing."""

    def __init__(
        self,
        *,
        market_hub: MarketHubProtocol,
        order_service: OrderDiffServiceProtocol,
    ) -> None:
        self._market_hub = market_hub
        self._order_service = order_service

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
    ) -> ToolExecutionResult:
        """Dispatch a tool call, enforcing the AI-to-Money Wall on every request."""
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
            supported = ", ".join(ALL_UNIVERSE_TICKERS)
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

        entry_price = _parse_optional_decimal(args.get("entry_price"), "entry_price")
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
        summary = (
            f"Создан DRAFT {diff_id or '—'}: {side_label} {raw_ticker}, "
            f"{computed_lots} лот., вход {entry_disp}, вердикт {verdict}."
        )
        clean_args = {
            k: v
            for k, v in {
                "ticker": raw_ticker,
                "side": side.value,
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
