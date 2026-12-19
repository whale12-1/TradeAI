"""AI Copilot orchestrator: @-context parser, hybrid LLM/fallback routing, SQLite history."""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol, cast

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import CursorResult, delete, select
from sqlalchemy.orm import Session, sessionmaker

from src.ai.tools import (
    OPENAI_TOOL_SCHEMAS,
    MarketHubProtocol,
    OrderDiffServiceProtocol,
    ToolExecutor,
    ToolTraceEntry,
    format_decimal_ru,
    format_pct_ru,
    format_rub_ru,
)
from src.core.logging import redact_secrets
from src.db.sqlite import CopilotMessage, utc_now
from src.domain.universe import ALL_UNIVERSE_TICKERS

logger = logging.getLogger(__name__)

_UNIVERSE_SET = frozenset(ALL_UNIVERSE_TICKERS)
_MAX_TOOL_ITERATIONS = 4

SYSTEM_PROMPT_RU = (
    "Ты — TradeCursor Copilot, аналитический AI-ассистент терминала MOEX.\n"
    "Строгие правила:\n"
    "1. Никаких индивидуальных инвестиционных рекомендаций (ИИР): никогда не пиши "
    "«покупай», «продавай», «входи» или «бери». Давай только вероятностную аналитику, "
    "наблюдения по уровням/EMA/стакану и расчёт рисков.\n"
    "2. Ты НИКОГДА не исполняешь заявки напрямую. Единственный способ подготовить сделку "
    "по запросу пользователя — вызвать инструмент propose_order_diff, который создаёт "
    "черновик DRAFT. Всегда напоминай, что исполнение требует ручного клика "
    "«Подтвердить и исполнить».\n"
    "3. Все суммы и проценты указывай аккуратно по данным инструментов (русский формат, "
    "запятая в дробной части). Не придумывай котировки или сделки.\n"
    "4. Отвечай кратко, структурированно и на русском языке."
)

_MENTION_RE = re.compile(r"(?:^|\s)@([A-Za-zА-Яа-яЁё0-9._-]+)")
_SYSTEM_ALIAS_MAP: dict[str, str] = {
    "portfolio": "portfolio",
    "портфель": "portfolio",
    "risk": "risk",
    "риск": "risk",
    "риски": "risk",
    "лимиты": "risk",
    "orderbook": "orderbook",
    "стакан": "orderbook",
    "journal": "journal",
    "журнал": "journal",
    "сделки": "journal",
}

_NUMBER_RE = r"\d+(?:[\s\u00A0]\d{3})*(?:[.,]\d+)?"


class ModelHubProtocol(Protocol):
    """Minimal ModelHub contract consumed by CopilotService."""

    def get_inference_target(self) -> Any | None: ...


@dataclass(slots=True)
class ParsedMentions:
    raw: list[str] = field(default_factory=list)
    tickers: list[str] = field(default_factory=list)
    wants_portfolio: bool = False
    wants_risk: bool = False
    wants_orderbook: bool = False
    wants_journal: bool = False


class AttachmentMeta(BaseModel):
    ticker: str | None = None
    timeframe: str | None = None
    visible_range: str | None = None
    source: Literal["chart", "screen_snip"] = "chart"
    has_screenshot: bool = False
    mime_type: str | None = None
    width: int | None = None
    height: int | None = None


class CopilotChatRequest(BaseModel):
    message: str = Field(min_length=1)
    active_ticker: str = "SBER"
    timeframe: Literal["1d", "1h"] = "1d"
    mentions: list[str] = Field(default_factory=list)
    screenshot_base64: str | None = None
    attachment_meta: AttachmentMeta | None = None


class CopilotMessageView(BaseModel):
    id: str
    role: Literal["user", "assistant", "system"]
    content: str
    mentions: list[str] = Field(default_factory=list)
    tool_trace: list[ToolTraceEntry] = Field(default_factory=list)
    order_diff: dict[str, Any] | None = None
    attachment_meta: AttachmentMeta | None = None
    provider: str | None = None
    created_at: str


class CopilotChatResponse(BaseModel):
    user_message: CopilotMessageView
    assistant_message: CopilotMessageView


def parse_mentions(text: str, explicit_mentions: list[str] | None = None) -> ParsedMentions:
    """Extract and deduplicate @-mentions including Russian aliases and MOEX tickers."""
    parsed = ParsedMentions()
    seen_raw: set[str] = set()
    seen_tickers: set[str] = set()

    tokens: list[str] = [m.group(1) for m in _MENTION_RE.finditer(text or "")]
    if explicit_mentions:
        for item in explicit_mentions:
            clean = item.strip().lstrip("@")
            if clean:
                tokens.append(clean)

    for tok in tokens:
        low = tok.lower()
        up = tok.upper()
        if low in _SYSTEM_ALIAS_MAP:
            canon = _SYSTEM_ALIAS_MAP[low]
            tag = f"@{canon}"
            if tag not in seen_raw:
                seen_raw.add(tag)
                parsed.raw.append(tag)
            if canon == "portfolio":
                parsed.wants_portfolio = True
            elif canon == "risk":
                parsed.wants_risk = True
            elif canon == "orderbook":
                parsed.wants_orderbook = True
            elif canon == "journal":
                parsed.wants_journal = True
            continue

        if up in _UNIVERSE_SET:
            tag = f"@{up}"
            if tag not in seen_raw:
                seen_raw.add(tag)
                parsed.raw.append(tag)
            if up not in seen_tickers:
                seen_tickers.add(up)
                parsed.tickers.append(up)
    return parsed


def _parse_ru_decimal(raw: str) -> Decimal | None:
    cleaned = raw.replace("\u00a0", "").replace(" ", "").replace(",", ".").strip()
    if not cleaned:
        return None
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _extract_first_decimal(text: str, pattern: str) -> Decimal | None:
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if not match:
        return None
    return _parse_ru_decimal(match.group(1))


def _sanitize_data_uri(screenshot_base64: str, mime_type: str | None) -> str:
    raw = screenshot_base64.strip()
    if raw.startswith("data:image/"):
        return raw
    mime = (mime_type or "image/png").strip() or "image/png"
    return f"data:{mime};base64,{raw}"


def _extract_order_intent(
    message: str,
    parsed_mentions: ParsedMentions,
    active_ticker: str,
) -> dict[str, Any] | None:
    """Detect Russian buy/sell draft intent and extract exact Decimal parameters."""
    low = message.lower()
    buy_kw = bool(
        re.search(
            r"\b(куп\w*|покуп\w*|лонг\w*|long|buy)\b|собери\s+заявк\w*|черновик\s+покуп",
            low,
        )
    )
    sell_kw = bool(re.search(r"\b(прод\w*|шорт\w*|short|sell)\b|черновик\s+продаж", low))
    if not buy_kw and not sell_kw:
        return None

    side = "sell" if (sell_kw and not buy_kw) else "buy"
    ticker = (
        parsed_mentions.tickers[0] if parsed_mentions.tickers else active_ticker.upper().strip()
    )
    if ticker not in _UNIVERSE_SET:
        ticker = active_ticker.upper().strip()

    risk_pct = _extract_first_decimal(low, rf"риск\w*\s+({_NUMBER_RE})\s*%")
    risk_rub = _extract_first_decimal(low, rf"риск\w*\s+({_NUMBER_RE})\s*(?:₽|руб)")
    stop_loss = _extract_first_decimal(
        low,
        rf"(?:стоп\w*|stop|sl)\s*(?:на\s+|по\s+|:|=)?\s*({_NUMBER_RE})",
    )
    take_profit = _extract_first_decimal(
        low,
        rf"(?:тейк\w*|take|tp|цель\w*)\s*(?:на\s+|по\s+|:|=)?\s*({_NUMBER_RE})",
    )
    entry_price = _extract_first_decimal(
        low,
        rf"(?:по\s+цене|цена\s+входа|вход\w*|лимит\w*|entry)\s*(?::|=)?\s*({_NUMBER_RE})",
    )
    notional_rub = _extract_first_decimal(
        low,
        rf"\bна\s+(?:сумму\s+)?({_NUMBER_RE})\s*(?:₽|руб\w*)?(?!\s*(?:%|лот|акц|шт))",
    )
    lots_match = re.search(r"\b(\d+)\s*(?:лот\w*|lot\w*)", low)
    lots = int(lots_match.group(1)) if lots_match else None

    # Ignore plain phrase "на 1%" matching notional regex.
    if notional_rub is not None and notional_rub < Decimal("100") and risk_pct is not None:
        notional_rub = None
    if notional_rub is not None and notional_rub == stop_loss:
        notional_rub = None

    # Require at least one explicit sizing cue or a stop-loss so general questions
    # like "стоит ли купить SBER" don't silently fabricate arbitrary drafts.
    if lots is None and risk_pct is None and risk_rub is None and notional_rub is None:
        if stop_loss is not None:
            risk_pct = Decimal("1.0")
        else:
            return None

    args: dict[str, Any] = {
        "ticker": ticker,
        "side": side,
        "reason": f"Черновик по запросу пользователя: {message.strip()[:120]}",
    }
    if entry_price is not None:
        args["entry_price"] = format(entry_price, "f")
    if stop_loss is not None:
        args["stop_loss"] = format(stop_loss, "f")
    if take_profit is not None:
        args["take_profit"] = format(take_profit, "f")
    if lots is not None:
        args["lots"] = lots
    elif risk_pct is not None:
        args["risk_pct"] = format(risk_pct, "f")
    elif risk_rub is not None:
        args["risk_rub"] = format(risk_rub, "f")
    elif notional_rub is not None:
        args["notional_rub"] = format(notional_rub, "f")
    return args


def _format_order_diff_summary(diff: dict[str, Any]) -> str:
    side_ru = "Покупка" if diff.get("side") == "buy" else "Продажа"
    ticker = diff.get("ticker", "—")
    lots = diff.get("lots", 0)
    qty = diff.get("quantity", 0)
    verdict = diff.get("verdict", "OK")
    notional_str = format_rub_ru(diff.get("notional_rub"))
    risk_str = (
        f" · Риск: {format_rub_ru(diff.get('risk_rub'))} ({format_pct_ru(diff.get('risk_pct'))})"
        if diff.get("risk_rub") is not None
        else ""
    )
    lines = [
        f"Подготовлен черновик **DRAFT** `{diff.get('id', '—')}` ({side_ru} **{ticker}**):",
        f"- Объём: **{lots} лот.** ({qty} шт.), сумма **{notional_str}**",
        f"- Вход: {format_rub_ru(diff.get('entry_price'))}"
        + (f" · Стоп: {format_rub_ru(diff.get('stop_loss'))}" if diff.get("stop_loss") else "")
        + (f" · Тейк: {format_rub_ru(diff.get('take_profit'))}" if diff.get("take_profit") else ""),
        f"- Комиссия: {format_rub_ru(diff.get('commission_rub'))}"
        + risk_str
        + (
            f" · R/R: {format_decimal_ru(diff.get('risk_reward_ratio'))}"
            if diff.get("risk_reward_ratio") is not None
            else ""
        ),
        f"- Вердикт RiskEngine: **{verdict}**",
        "",
        "Заявка НЕ исполнена. Для исполнения проверьте карточку ниже и нажмите "
        "«Подтвердить и исполнить» (повторная проверка RiskEngine выполняется автоматически).",
    ]
    return "\n".join(lines)


def _format_portfolio_summary(payload: dict[str, Any]) -> str:
    positions = payload.get("positions") or []
    halted = bool(payload.get("trading_halted", False))
    lines = [
        f"**Портфель ({payload.get('broker_mode', 'paper')})**",
        f"- Капитал: **{format_rub_ru(payload.get('total_equity_rub'))}**",
        f"- Свободный кэш: {format_rub_ru(payload.get('cash_rub'))}",
        f"- В бумагах: {format_rub_ru(payload.get('positions_value_rub'))}",
        f"- Дневной P&L: {format_rub_ru(payload.get('daily_pnl_rub'))} "
        f"({format_pct_ru(payload.get('daily_pnl_pct'), signed=True)})",
        f"- Kill Switch: {'ВКЛЮЧЁН' if halted else 'выключен'}",
    ]
    if positions:
        lines.append("")
        lines.append("Открытые позиции:")
        for pos in positions[:8]:
            lines.append(
                f"- **{pos.get('ticker')}**: {pos.get('lots')} лот., "
                f"оценка {format_rub_ru(pos.get('market_value'))}, "
                f"P&L {format_rub_ru(pos.get('unrealized_pnl'))} "
                f"({format_pct_ru(pos.get('unrealized_pnl_pct'), signed=True)})"
            )
    else:
        lines.append("- Открытых позиций нет.")
    return "\n".join(lines)


def _format_risk_summary(payload: dict[str, Any]) -> str:
    halted = bool(payload.get("trading_halted", False))
    max_pos = format_pct_ru(payload.get("max_position_weight_pct", payload.get("max_position_pct")))
    return "\n".join(
        [
            "**Лимиты RiskEngine**",
            f"- Kill Switch: **{'ВКЛЮЧЁН (заявки заблокированы)' if halted else 'выключен'}**",
            f"- Макс. риск на сделку: {format_pct_ru(payload.get('max_risk_per_trade_pct'))}",
            f"- Макс. вес позиции: {max_pos}",
            f"- Дневной лимит убытка: {format_pct_ru(payload.get('daily_loss_limit_pct'))} "
            f"({format_rub_ru(payload.get('max_daily_loss_rub'))})",
        ]
    )


def _format_trades_summary(payload: dict[str, Any]) -> str:
    trades = payload.get("trades") or []
    if not trades:
        return "В журнале пока нет исполненных сделок."
    lines = [f"**Журнал сделок (последние {len(trades)})**"]
    for tr in trades[:10]:
        side_ru = "Покупка" if tr.get("side") == "buy" else "Продажа"
        lines.append(
            f"- **{tr.get('ticker')}** · {side_ru} · {tr.get('lots')} лот. по "
            f"{format_rub_ru(tr.get('price'))} · ком. {format_rub_ru(tr.get('commission_rub'))}"
        )
    return "\n".join(lines)


def _format_snapshot_summary(payload: dict[str, Any]) -> str:
    ticker = payload.get("ticker", "—")
    quote = payload.get("quote") or {}
    indicators = (payload.get("indicators") or {}).get(payload.get("timeframe", "1d")) or {}
    ob = payload.get("orderbook") or {}
    pos = payload.get("position")

    last_px = quote.get("last_price")
    ema20 = indicators.get("ema20")
    ema50 = indicators.get("ema50")
    regime = "данных EMA недостаточно"
    if last_px is not None and ema20 is not None and ema50 is not None:
        lp, e20, e50 = Decimal(str(last_px)), Decimal(str(ema20)), Decimal(str(ema50))
        if lp > e20 > e50:
            regime = "цена выше EMA20 и EMA50 (вероятностно восходящая структура)"
        elif lp < e20 < e50:
            regime = "цена ниже EMA20 и EMA50 (вероятностно нисходящая структура)"
        else:
            regime = "смешанная структура / консолидация вокруг EMA"

    bids = ob.get("bids") or []
    asks = ob.get("asks") or []
    best_bid = format_rub_ru(bids[0]["price"]) if bids else "—"
    best_ask = format_rub_ru(asks[0]["price"]) if asks else "—"

    spread_abs_str = format_rub_ru(ob.get("spread_abs"))
    spread_pct_str = format_pct_ru(ob.get("spread_pct"), decimals=4)
    lines = [
        f"**{ticker} — {payload.get('name', ticker)}** ({payload.get('timeframe', '1d')})",
        f"- Цена: **{format_rub_ru(last_px)}** "
        f"({format_pct_ru(quote.get('change_pct'), signed=True)})",
        f"- EMA20: {format_rub_ru(ema20)} · EMA50: {format_rub_ru(ema50)}",
        f"- Контекст: {regime}",
        f"- Стакан ({ob.get('source', '—')}): bid {best_bid} / ask {best_ask}, "
        f"спред {spread_abs_str} ({spread_pct_str})",
    ]
    if pos:
        lines.append(
            f"- Позиция: {pos.get('lots')} лот., ср. {format_rub_ru(pos.get('avg_price'))}, "
            f"P&L {format_rub_ru(pos.get('unrealized_pnl'))}"
        )
    else:
        lines.append("- Открытой позиции по тикеру нет.")
    lines.append("")
    lines.append("_Аналитика носит вероятностный характер и не является ИИР._")
    return "\n".join(lines)


def _row_to_view(
    row: CopilotMessage,
    order_service: OrderDiffServiceProtocol,
) -> CopilotMessageView:
    mentions: list[str] = json.loads(row.mentions_json) if row.mentions_json else []
    raw_trace: list[dict[str, Any]] = json.loads(row.tool_trace_json) if row.tool_trace_json else []
    tool_trace = [ToolTraceEntry.model_validate(item) for item in raw_trace]
    attachment_meta = (
        AttachmentMeta.model_validate_json(row.attachment_meta_json)
        if row.attachment_meta_json
        else None
    )
    order_diff_dict: dict[str, Any] | None = None
    if row.order_diff_id:
        live_diff = order_service.get_diff(row.order_diff_id)
        if live_diff is not None:
            order_diff_dict = (
                live_diff.model_dump(mode="json")
                if hasattr(live_diff, "model_dump")
                else dict(live_diff)
            )
    return CopilotMessageView(
        id=row.id,
        role=row.role,  # type: ignore[arg-type]
        content=row.content,
        mentions=mentions,
        tool_trace=tool_trace,
        order_diff=order_diff_dict,
        attachment_meta=attachment_meta,
        provider=row.provider,
        created_at=(
            row.created_at.replace(tzinfo=UTC)
            if row.created_at.tzinfo is None
            else row.created_at.astimezone(UTC)
        ).isoformat(),
    )


class CopilotService:
    """Hybrid AI Copilot supporting OpenAI-compatible LLM tool-calling and Russian fallback."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        market_hub: MarketHubProtocol,
        order_service: OrderDiffServiceProtocol,
        model_hub: ModelHubProtocol | None = None,
        llm_transport: httpx.AsyncBaseTransport | None = None,
        llm_timeout_sec: float = 30.0,
    ) -> None:
        self._session_factory = session_factory
        self._market_hub = market_hub
        self._order_service = order_service
        self._model_hub = model_hub
        self._llm_transport = llm_transport
        self._llm_timeout_sec = llm_timeout_sec
        self._tools = ToolExecutor(market_hub=market_hub, order_service=order_service)

    async def chat(self, req: CopilotChatRequest) -> CopilotChatResponse:
        active_ticker = req.active_ticker.upper().strip() or "SBER"
        parsed = parse_mentions(req.message, req.mentions)
        has_screenshot = bool(req.screenshot_base64 and req.screenshot_base64.strip())
        meta = req.attachment_meta
        if has_screenshot:
            meta = (
                meta or AttachmentMeta(ticker=active_ticker, timeframe=req.timeframe)
            ).model_copy(update={"has_screenshot": True})

        now = utc_now()
        user_id = f"msg-{uuid.uuid4().hex[:12]}"
        user_row = CopilotMessage(
            id=user_id,
            role="user",
            content=req.message.strip(),
            mentions_json=json.dumps(parsed.raw, ensure_ascii=False),
            tool_trace_json=None,
            order_diff_id=None,
            attachment_meta_json=meta.model_dump_json() if meta is not None else None,
            provider=None,
            created_at=now,
        )

        target = self._model_hub.get_inference_target() if self._model_hub is not None else None
        assistant_content: str
        tool_trace: list[ToolTraceEntry]
        order_diff_dict: dict[str, Any] | None
        order_diff_id: str | None
        provider: str

        if target is not None:
            try:
                (
                    assistant_content,
                    tool_trace,
                    order_diff_dict,
                    order_diff_id,
                    provider,
                ) = await self._run_llm_loop(req, parsed, active_ticker, meta, target)
            except Exception as exc:  # noqa: BLE001
                err_text = redact_secrets(str(exc)) or type(exc).__name__
                logger.warning("LLM inference failed (%s); falling back to router", err_text)
                (
                    assistant_content,
                    tool_trace,
                    order_diff_dict,
                    order_diff_id,
                ) = await self._run_fallback(req, parsed, active_ticker, meta)
                assistant_content = (
                    f"_LLM временно недоступна ({err_text}) — выполнен расчёт локальным "
                    f"маршрутизатором._\n\n{assistant_content}"
                )
                provider = "fallback_deterministic"
        else:
            (
                assistant_content,
                tool_trace,
                order_diff_dict,
                order_diff_id,
            ) = await self._run_fallback(req, parsed, active_ticker, meta)
            provider = "fallback_deterministic"

        assistant_id = f"msg-{uuid.uuid4().hex[:12]}"
        assistant_row = CopilotMessage(
            id=assistant_id,
            role="assistant",
            content=assistant_content,
            mentions_json=json.dumps(parsed.raw, ensure_ascii=False),
            tool_trace_json=json.dumps(
                [entry.model_dump(mode="json") for entry in tool_trace],
                ensure_ascii=False,
            ),
            order_diff_id=order_diff_id,
            attachment_meta_json=None,
            provider=provider,
            created_at=datetime.now(tz=UTC),
        )

        with self._session_factory() as session:
            session.add(user_row)
            session.add(assistant_row)
            session.commit()

        user_view = CopilotMessageView(
            id=user_id,
            role="user",
            content=user_row.content,
            mentions=parsed.raw,
            tool_trace=[],
            order_diff=None,
            attachment_meta=meta,
            provider=None,
            created_at=now.isoformat(),
        )
        assistant_view = CopilotMessageView(
            id=assistant_id,
            role="assistant",
            content=assistant_content,
            mentions=parsed.raw,
            tool_trace=tool_trace,
            order_diff=order_diff_dict,
            attachment_meta=None,
            provider=provider,
            created_at=assistant_row.created_at.isoformat(),
        )
        return CopilotChatResponse(user_message=user_view, assistant_message=assistant_view)

    async def _run_llm_loop(
        self,
        req: CopilotChatRequest,
        parsed: ParsedMentions,
        active_ticker: str,
        meta: AttachmentMeta | None,
        target: Any,
    ) -> tuple[str, list[ToolTraceEntry], dict[str, Any] | None, str | None, str]:
        base_url = str(target.base_url).rstrip("/")
        model_name = str(target.model)
        provider_name = str(target.provider)
        api_key = getattr(target, "api_key", None)
        supports_vision = bool(getattr(target, "supports_vision", False))

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        context_note = (
            f"Активный тикер: {active_ticker}, таймфрейм: {req.timeframe}, "
            f"упоминания: {', '.join(parsed.raw) or 'нет'}."
        )
        has_img = bool(req.screenshot_base64 and req.screenshot_base64.strip())
        if has_img and meta is not None:
            context_note += (
                f" Вложение: {meta.source}, тикер={meta.ticker or active_ticker}, "
                f"таймфрейм={meta.timeframe or req.timeframe}, "
                f"диапазон={meta.visible_range or '—'}."
            )

        user_content: str | list[dict[str, Any]]
        if has_img and supports_vision and req.screenshot_base64:
            data_uri = _sanitize_data_uri(
                req.screenshot_base64,
                meta.mime_type if meta is not None else None,
            )
            user_content = [
                {"type": "text", "text": f"{req.message}\n\n[{context_note}]"},
                {"type": "image_url", "image_url": {"url": data_uri}},
            ]
        else:
            user_content = f"{req.message}\n\n[{context_note}]"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT_RU},
            {"role": "user", "content": user_content},
        ]
        trace: list[ToolTraceEntry] = []
        last_diff: dict[str, Any] | None = None
        last_diff_id: str | None = None
        final_text = ""

        async with httpx.AsyncClient(
            timeout=self._llm_timeout_sec,
            transport=self._llm_transport,
        ) as client:
            for _ in range(_MAX_TOOL_ITERATIONS):
                payload = {
                    "model": model_name,
                    "messages": messages,
                    "tools": OPENAI_TOOL_SCHEMAS,
                    "tool_choice": "auto",
                    "temperature": 0.2,
                }
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                choice = (body.get("choices") or [{}])[0]
                assistant_msg = choice.get("message") or {}
                tool_calls = assistant_msg.get("tool_calls") or []
                if not tool_calls:
                    final_text = str(assistant_msg.get("content") or "").strip()
                    break

                messages.append(assistant_msg)
                for call in tool_calls:
                    fn = call.get("function") or {}
                    tool_name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = (
                            json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                        )
                    except (ValueError, TypeError):
                        parsed_args = {}
                    result = await self._tools.execute(tool_name, parsed_args)
                    trace.append(result.trace)
                    if result.order_diff is not None:
                        last_diff = result.order_diff
                        last_diff_id = result.order_diff_id
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(call.get("id") or f"call-{uuid.uuid4().hex[:8]}"),
                            "content": json.dumps(result.payload, ensure_ascii=False),
                        }
                    )

        if has_img and not supports_vision:
            final_text = (
                f"{final_text}\n\n_Примечание: текущая модель ({model_name}) не поддерживает "
                "Vision — учтены метаданные снимка без анализа пикселей._"
            ).strip()

        if not final_text and last_diff is not None:
            final_text = _format_order_diff_summary(last_diff)
        if not final_text:
            final_text = "Готово — данные инструментов обновлены."
        return final_text, trace, last_diff, last_diff_id, provider_name

    async def _run_fallback(
        self,
        req: CopilotChatRequest,
        parsed: ParsedMentions,
        active_ticker: str,
        meta: AttachmentMeta | None,
    ) -> tuple[str, list[ToolTraceEntry], dict[str, Any] | None, str | None]:
        trace: list[ToolTraceEntry] = []
        sections: list[str] = []
        order_diff_dict: dict[str, Any] | None = None
        order_diff_id: str | None = None
        low = req.message.lower()

        order_args = _extract_order_intent(req.message, parsed, active_ticker)
        if order_args is not None:
            snap_res = await self._tools.execute(
                "get_ticker_snapshot",
                {"ticker": order_args["ticker"], "timeframe": req.timeframe},
            )
            trace.append(snap_res.trace)
            diff_res = await self._tools.execute("propose_order_diff", order_args)
            trace.append(diff_res.trace)
            if diff_res.order_diff is not None:
                order_diff_dict = diff_res.order_diff
                order_diff_id = diff_res.order_diff_id
                sections.append(_format_order_diff_summary(diff_res.order_diff))
            else:
                sections.append(f"Не удалось сформировать черновик: {diff_res.trace.summary}")
            return "\n\n".join(sections), trace, order_diff_dict, order_diff_id

        wants_portfolio = parsed.wants_portfolio or "портфел" in low or "баланс" in low
        wants_risk = parsed.wants_risk or "лимит" in low or "риск" in low or "kill switch" in low
        wants_journal = parsed.wants_journal or "журнал" in low or "сделк" in low

        if wants_portfolio:
            res = await self._tools.execute("get_portfolio_summary", {})
            trace.append(res.trace)
            sections.append(_format_portfolio_summary(res.payload))

        if wants_risk:
            res = await self._tools.execute("get_risk_settings", {})
            trace.append(res.trace)
            sections.append(_format_risk_summary(res.payload))

        if wants_journal:
            res = await self._tools.execute("get_trades_journal", {"limit": 15})
            trace.append(res.trace)
            sections.append(_format_trades_summary(res.payload))

        target_tickers = list(parsed.tickers)
        has_img = bool(meta and meta.has_screenshot)
        if not target_tickers and (
            parsed.wants_orderbook
            or has_img
            or not (wants_portfolio or wants_risk or wants_journal)
            or any(kw in low for kw in ("стакан", "уровн", "разбер", "ema", "график"))
        ):
            target_tickers = [active_ticker if active_ticker in _UNIVERSE_SET else "SBER"]

        for sym in target_tickers[:2]:
            res = await self._tools.execute(
                "get_ticker_snapshot",
                {"ticker": sym, "timeframe": req.timeframe},
            )
            trace.append(res.trace)
            if res.trace.status == "ok":
                sections.append(_format_snapshot_summary(res.payload))
            else:
                sections.append(res.trace.summary)

        if has_img and meta is not None:
            src_label = "снимок экрана" if meta.source == "screen_snip" else "снимок графика"
            sections.append(
                f"**Вложение ({src_label})**: тикер `{meta.ticker or active_ticker}`, "
                f"таймфрейм `{meta.timeframe or req.timeframe}`, "
                f"диапазон `{meta.visible_range or '—'}`.\n"
                "_Для визуального анализа свечей по пикселям подключите Vision-модель "
                "(например, **Qwen2.5-VL 7B**) в **Model Hub**._"
            )

        if not sections:
            sections.append(
                "Укажите контекст (`@portfolio`, `@risk`, `@journal`, `@SBER`) или опишите "
                "черновик заявки (например: *«купи @SBER с риском 1% и стопом 275»*)."
            )
        return "\n\n".join(sections), trace, order_diff_dict, order_diff_id

    def get_history(self, *, limit: int = 100) -> list[CopilotMessageView]:
        clamped = min(max(limit, 1), 500)
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(CopilotMessage).order_by(CopilotMessage.created_at.desc()).limit(clamped)
                )
                .scalars()
                .all()
            )
        return [_row_to_view(row, self._order_service) for row in reversed(rows)]

    def clear_history(self) -> int:
        with self._session_factory() as session:
            result = cast(CursorResult[Any], session.execute(delete(CopilotMessage)))
            session.commit()
            return int(result.rowcount or 0)
