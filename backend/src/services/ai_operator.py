"""Stage 24A AI Operator: text -> validated workspace artifacts behind explicit human approval.

All calculations use pure ``Decimal`` on the backend. Proposing artifacts is strictly
read-only (zero DB/disk/broker writes). Applying requires ``confirm=True`` and
``source="manual"`` and NEVER submits broker orders or approves ``OrderDiff``s.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from src.ai.llm_client import chat_once
from src.brokers.base import ReadOnlyBrokerError
from src.core.logging import redact_secrets
from src.db.sqlite import RiskAuditEvent, utc_now
from src.domain.alerts import AlertCreateRequest, AlertRuleType
from src.domain.models import BrokerMode, DecimalModel, OrderSide, Timeframe, q2
from src.domain.risk_engine import parse_strict_decimal
from src.domain.screener_formula import (
    SCREENER_TONES,
    ScreenerFormulaError,
    normalize_target_column,
    parse_screener_formula,
)
from src.domain.universe import ALL_UNIVERSE_TICKERS
from src.domain.workspace_layout import WidgetType, reject_forbidden_keys
from src.plugins.manager import PluginManager, PluginValidationError, validate_plugin_source
from src.services.alerts import AlertService
from src.services.chart import ChartAnnotationInput, ChartConflictError, ChartService
from src.services.orders import is_human_order_source
from src.services.screener_presets import (
    ScreenerFilterPresetCreate,
    ScreenerFormatRuleUpsert,
    ScreenerPresetService,
)
from src.services.transaction_pocket import (
    PocketItemInput,
    PocketItemView,
    TransactionPocketService,
)

logger = logging.getLogger(__name__)

AiArtifactKind = Literal[
    "screener_filter",
    "screener_format_rule",
    "alert_draft",
    "chart_annotation_draft",
    "pocket_draft_bundle",
    "python_plugin_draft",
    "workspace_action",
]

_ALLOWED_WIDGET_TYPES: frozenset[str] = frozenset(
    {
        "chart",
        "dom_pro",
        "orderbook_tape",
        "watchlist",
        "portfolio",
        "screener",
        "bonds",
        "options",
        "orders_stops",
        "pocket",
        "journal",
        "news",
        "autopilot",
        "copilot",
        "ai_widget",
    }
)

_KNOWN_TICKERS = frozenset(ALL_UNIVERSE_TICKERS) | frozenset(
    {"IMOEXF", "CNYRUBF", "USDRUBF", "GLDRUBF", "IMOEX", "SU26254RMFS1", "SU26238RMFS4"}
)
_NUMBER_RE = re.compile(r"(?<![\w])[-+]?\d+(?:[.,]\d+)?(?:/\d+)?%?")
_TICKER_TOKEN_RE = re.compile(r"@?([A-Za-z][A-Za-z0-9]{1,15})")
_FORMULA_HINT_RE = re.compile(
    r"\b(?:last_price|price|change_pct|turnover_rub|volume|spread_bps|rvol|vwap_dist_pct|"
    r"ytm_pct|open_interest|open_interest_delta|delta_open_interest|dlong|dshort|"
    r"ticker|asset_class|board|regime|orb_signal)\s*(?:==|!=|<=|>=|<|>)",
    re.IGNORECASE,
)
_INLINE_EXPR_RE = re.compile(
    r"`([^`]+)`|"
    r"((?:\(?\s*(?:last_price|price|change_pct|turnover_rub|volume|spread_bps|rvol|"
    r"vwap_dist_pct|ytm_pct|open_interest|open_interest_delta|delta_open_interest|"
    r"dlong|dshort|ticker|asset_class|board|regime|orb_signal)\s*(?:==|!=|<=|>=|<|>)"
    r"[^;\n\.]+))",
    re.IGNORECASE,
)
_SAFE_PLUGIN_ID_RE = re.compile(r"[^a-z0-9_]+")
_RU_NUM_RE = re.compile(r"\d+(?:[\s\u00a0]\d{3})*(?:[.,]\d+)?")

_INTENT_PATTERNS: tuple[tuple[AiArtifactKind, re.Pattern[str]], ...] = (
    (
        "python_plugin_draft",
        re.compile(
            r"(?:напиши|создай|сгенерируй|сделай)\w*\s+(?:python[\s-]*)?(?:sdk[\s-]*)?плагин|"
            r"\bpython[\s-]*плагин\b|\bsdk[\s-]*плагин\b|\bwrite\s+(?:a\s+)?plugin\b|"
            r"\bcreate\s+(?:a\s+)?plugin\b",
            re.IGNORECASE,
        ),
    ),
    (
        "pocket_draft_bundle",
        re.compile(
            r"наброса\w*\s+корзин|корзин\w*\s+(?:в\s+карман|заявок)|"
            r"(?:добав|слож|полож|собери)\w*\s+.*в\s+карман|"
            r"пакет\s+заявок|\bpocket\s+bundle\b|\btransaction\s+pocket\b",
            re.IGNORECASE,
        ),
    ),
    (
        "screener_format_rule",
        re.compile(
            r"подсвет\w*\s+(?:в\s+)?скринер|правил\w*\s+подсветк|"
            r"форматирован\w*\s+скринер|\bhighlight\s+(?:in\s+)?screener\b|"
            r"\bformat\s+rule\b",
            re.IGNORECASE,
        ),
    ),
    (
        "alert_draft",
        re.compile(
            r"(?:поставь|создай|добавь|настрой|сделай)\w*\s+(?:мне\s+)?алерт|"
            r"\bалерт\w*\s+(?:на|по|когда)\b|уведом\w*\s+когда|"
            r"\b(?:set|create|add)\s+(?:an?\s+)?alert\b",
            re.IGNORECASE,
        ),
    ),
    (
        "chart_annotation_draft",
        re.compile(
            r"(?:нарисуй|нанеси|добав\w*|поставь|построй)\w*\s+(?:на\s+график\w*\s+)?"
            r"(?:уровен\w*|лини\w*\s+тренда|тренд|фибо\w*|сетк\w*\s+фибоначчи|"
            r"прямоугольник|канал|зону|поддержк\w*|сопротивлен\w*)|"
            r"нанес\w*\s+на\s+график|\bfib(?:onacci)?\s+retracement\b|"
            r"\bdraw\s+(?:level|trendline|rectangle|fib)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "workspace_action",
        re.compile(
            r"(?:открой|покажи)\s+виджет\s+|переключи\s+(?:график|стакан|dom)\s+на\s+|"
            r"закрепи\s+заметк\w*|\bopen\s+widget\b|\bpin\s+note\b",
            re.IGNORECASE,
        ),
    ),
    (
        "screener_filter",
        re.compile(
            r"отфильтру\w*\s+скринер|фильтр\w*\s+(?:для\s+)?скринер|"
            r"формул\w*\s+(?:для\s+)?скринер|\bscreener\s+filter\b|"
            r"сохрани\s+фильтр",
            re.IGNORECASE,
        ),
    ),
)


class AiOperatorError(Exception):
    """Domain exception carrying an explicit HTTP status code and error code."""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "OPERATOR_ERROR"):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class AiActionArtifact(BaseModel):
    """Typed, strictly validated workspace artifact proposed by AI Operator."""

    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(min_length=1, max_length=64)
    kind: AiArtifactKind
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=500)
    validation_status: Literal["VALID", "INVALID"]
    validation_errors: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)
    execution_blocked: Literal[True] = True


class AiOperatorProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    active_ticker: str = Field(default="SBER", min_length=1, max_length=32)
    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1d"
    workspace_context: dict[str, Any] | None = None


class AiOperatorProposeResponse(DecimalModel):
    summary: str
    artifacts: list[AiActionArtifact] = Field(default_factory=list)
    provider: str = "deterministic"
    execution_blocked: Literal[True] = True


class AiOperatorApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact: AiActionArtifact
    confirm: bool = False
    source: str = Field(default="manual", max_length=64)


class AiOperatorApplyResponse(BaseModel):
    applied: bool
    kind: AiArtifactKind
    artifact_id: str
    detail: str
    result: dict[str, Any] = Field(default_factory=dict)


def detect_operator_intent(prompt: str) -> AiArtifactKind | None:
    """Deterministically detect whether a prompt requests a workspace artifact."""
    text = (prompt or "").strip()
    if not text:
        return None
    for kind, pattern in _INTENT_PATTERNS:
        if pattern.search(text):
            return kind
    if _FORMULA_HINT_RE.search(text):
        low = text.lower()
        if any(tok in low for tok in ("подсвет", "цвет", "тон", "highlight")):
            return "screener_format_rule"
        return "screener_filter"
    return None


def _extract_decimal(raw: str) -> Decimal | None:
    cleaned = raw.replace("\u00a0", "").replace(" ", "").replace(",", ".").strip()
    if not cleaned:
        return None
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _extract_tickers(prompt: str, active_ticker: str) -> list[str]:
    found: list[str] = []
    for match in _TICKER_TOKEN_RE.finditer(prompt):
        tok = match.group(1).upper()
        if tok in _KNOWN_TICKERS and tok not in found:
            found.append(tok)
    if not found:
        fallback = active_ticker.strip().upper() or "SBER"
        found.append(fallback)
    return found


def _extract_formula_expr(prompt: str) -> str | None:
    match = _INLINE_EXPR_RE.search(prompt)
    if match:
        candidate = (match.group(1) or match.group(2) or "").strip()
        candidate = candidate.rstrip(".,;:!?")
        if candidate and _FORMULA_HINT_RE.search(candidate):
            return candidate
    return None


def _make_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _numeric_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for m in _NUMBER_RE.findall(text):
        out.add(m.replace(",", ".").rstrip("%"))
    return out


class AiOperatorService:
    """Orchestrates validated AI workspace artifact proposals and explicit human apply."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        market_hub: Any,
        screener_presets_service: ScreenerPresetService,
        alert_service: AlertService,
        chart_service: ChartService,
        pocket_service: TransactionPocketService,
        plugin_manager: PluginManager,
        order_service: Any | None = None,
        model_hub: Any | None = None,
        ai_widgets_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._hub = market_hub
        self._screener_presets = screener_presets_service
        self._alerts = alert_service
        self._chart = chart_service
        self._pocket = pocket_service
        self._plugins = plugin_manager
        self._orders = order_service
        self._model_hub = model_hub
        self._ai_widgets = ai_widgets_service

    def detect_operator_intent(self, prompt: str) -> AiArtifactKind | None:
        return detect_operator_intent(prompt)

    def _audit(self, event_type: str, reason: str, *, previous_value: str | None = None) -> None:
        try:
            with self._session_factory() as session:
                session.add(
                    RiskAuditEvent(
                        event_type=event_type,
                        reason=redact_secrets(reason)[:500],
                        previous_value=previous_value[:120] if previous_value else None,
                        created_at=utc_now(),
                    )
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to persist AI operator audit %s: %s", event_type, exc)

    def _quote_price(self, ticker: str) -> Decimal | None:
        cache = getattr(self._hub, "_quote_cache", None)
        if isinstance(cache, dict):
            quote = cache.get(ticker)
            px = getattr(quote, "last_price", None)
            if isinstance(px, Decimal) and px.is_finite() and px > 0:
                return px
        candles = self._safe_candles(ticker, "1d", limit=5)
        if candles:
            close = getattr(candles[-1], "close", None)
            if isinstance(close, Decimal) and close.is_finite() and close > 0:
                return close
        return None

    def _safe_candles(
        self,
        ticker: str,
        timeframe: str,
        *,
        limit: int = 30,
    ) -> list[Any]:
        try:
            tf = Timeframe(timeframe)
            return list(self._hub.get_candles(ticker, tf, limit=limit) or [])
        except Exception as exc:  # noqa: BLE001
            logger.debug("Operator candle lookup failed for %s: %s", ticker, exc)
            return []

    async def _maybe_enrich_summary(
        self,
        default_summary: str,
        facts: dict[str, Any],
    ) -> tuple[str, str]:
        if self._model_hub is None:
            return default_summary, "deterministic"
        target = self._model_hub.get_inference_target()
        if target is None:
            return default_summary, "deterministic"
        facts_json = json.dumps(facts, ensure_ascii=False, default=str)
        prompt = (
            "Перепиши одной короткой русской фразой (до 200 символов) описание артефакта. "
            "Не добавляй НИ ОДНОГО нового числа, цены или процента, "
            "которых нет во входных фактах.\n"
            f"Факты: {facts_json}"
        )
        enriched = await chat_once(
            self._model_hub,
            "Ты краткий ассистент терминала MOEX. Отвечай без ИИР.",
            prompt,
            timeout=4.0,
            temperature=0.1,
        )
        if not enriched:
            return default_summary, "deterministic"
        text, provider = enriched
        allowed_numbers = _numeric_tokens(facts_json) | _numeric_tokens(default_summary)
        if not _numeric_tokens(text).issubset(allowed_numbers):
            logger.debug("Rejected LLM operator summary containing unverified numbers.")
            return default_summary, "deterministic"
        return text.strip()[:400] or default_summary, provider

    def _build_screener_filter(self, prompt: str) -> AiActionArtifact:
        low = prompt.lower()
        explicit = _extract_formula_expr(prompt)
        if explicit:
            expr = explicit
            name = "AI-фильтр"
        elif "rvol" in low:
            expr = "rvol >= 1.5 AND turnover_rub >= 100000000"
            name = "AI: Повышенный RVOL"
        elif "спред" in low or "spread" in low:
            expr = "spread_bps <= 15 AND turnover_rub >= 50000000"
            name = "AI: Узкий спред"
        elif "доходност" in low or "офз" in low or "ytm" in low or "облигац" in low:
            expr = "asset_class == 'bond' AND ytm_pct >= 14"
            name = "AI: Облигации с YTM ≥ 14%"
        elif "паден" in low or "минус" in low:
            expr = "change_pct < 0 AND turnover_rub >= 100000000"
            name = "AI: Снижение ликвидных бумаг"
        else:
            expr = "change_pct > 0 AND turnover_rub >= 100000000"
            name = "AI: Ликвидный рост"

        errors: list[str] = []
        fields_used: list[str] = []
        try:
            compiled = parse_screener_formula(expr)
            fields_used = list(compiled.fields_used)
        except ScreenerFormulaError as exc:
            errors.append(str(exc))

        return AiActionArtifact(
            artifact_id=_make_id("flt"),
            kind="screener_filter",
            title=name,
            summary=f"Формула скринера (AST): {expr}",
            validation_status="VALID" if not errors else "INVALID",
            validation_errors=errors,
            payload={
                "name": name,
                "expr": expr,
                "fields_used": fields_used,
            },
        )

    def _build_screener_format_rule(self, prompt: str) -> AiActionArtifact:
        low = prompt.lower()
        explicit = _extract_formula_expr(prompt)
        if explicit:
            expr = explicit
        elif "rvol" in low:
            expr = "rvol >= 2"
        elif "спред" in low or "spread" in low:
            expr = "spread_bps > 30"
        elif "паден" in low or "красн" in low or "минус" in low:
            expr = "change_pct <= -2"
        else:
            expr = "change_pct >= 2"

        tone = "positive"
        if any(w in low for w in ("красн", "паден", "минус", "negative", "риск")):
            tone = "negative"
        elif any(w in low for w in ("желт", "жёлт", "оранж", "спред", "warning", "вниман")):
            tone = "warning"
        elif any(w in low for w in ("син", "акцент", "rvol", "accent")):
            tone = "accent"
        elif any(w in low for w in ("серый", "нейтрал", "neutral")):
            tone = "neutral"

        target_column = "*"
        if "объем" in low or "объём" in low or "rvol" in low:
            target_column = "rvol"
        elif "спред" in low or "spread" in low:
            target_column = "spread_bps"
        elif "изменен" in low or "процент" in low:
            target_column = "change_pct"
        elif "доходност" in low or "ytm" in low:
            target_column = "ytm_pct"

        errors: list[str] = []
        try:
            parse_screener_formula(expr)
        except ScreenerFormulaError as exc:
            errors.append(str(exc))
        try:
            target_column = normalize_target_column(target_column)
        except ValueError as exc:
            errors.append(str(exc))
        if tone not in SCREENER_TONES:
            errors.append(f"Недопустимый тон: {tone}")

        name = f"AI подсветка: {expr[:48]}"
        return AiActionArtifact(
            artifact_id=_make_id("fmt"),
            kind="screener_format_rule",
            title=name,
            summary=f"Подсветка '{tone}' для '{target_column}' при условии {expr}",
            validation_status="VALID" if not errors else "INVALID",
            validation_errors=errors,
            payload={
                "name": name,
                "target_column": target_column,
                "expr": expr,
                "tone": tone,
                "priority": 100,
                "enabled": True,
            },
        )

    def _build_alert_draft(self, prompt: str, active_ticker: str) -> AiActionArtifact:
        low = prompt.lower()
        ticker = _extract_tickers(prompt, active_ticker)[0]
        rule_type: AlertRuleType = "price_above"
        if "ниже" in low or "упад" in low or "below" in low or "меньше" in low:
            rule_type = "price_below"
        elif "rvol" in low:
            rule_type = "rvol_above"
        elif "iv" in low or "волатил" in low:
            rule_type = "iv_above"
        elif "vwap" in low:
            rule_type = "vwap_cross"
        elif "измен" in low or "%" in low:
            rule_type = "change_pct_above"

        threshold: Decimal | None = None
        if rule_type != "vwap_cross":
            num_match = _RU_NUM_RE.search(prompt)
            if num_match:
                threshold = _extract_decimal(num_match.group(0))
            if threshold is None or threshold <= 0:
                if rule_type in ("price_above", "price_below"):
                    quote = self._quote_price(ticker) or Decimal("100")
                    mult = Decimal("1.02") if rule_type == "price_above" else Decimal("0.98")
                    threshold = q2(quote * mult)
                elif rule_type == "rvol_above":
                    threshold = Decimal("2.00")
                elif rule_type == "iv_above":
                    threshold = Decimal("35.00")
                else:
                    threshold = Decimal("3.00")

        errors: list[str] = []
        payload: dict[str, Any] = {
            "ticker": ticker,
            "condition_type": rule_type,
            "threshold": format(threshold, "f") if threshold is not None else None,
            "mode": "one_shot",
            "cooldown_sec": 300,
            "note": f"AI Operator: {prompt.strip()[:140]}",
        }
        try:
            AlertCreateRequest(
                ticker=ticker,
                rule_type=rule_type,
                threshold=threshold,
                mode="one_shot",
                cooldown_sec=300,
                note=str(payload["note"]),
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(redact_secrets(str(exc)))

        thr_label = format(threshold, "f") if threshold is not None else "VWAP"
        return AiActionArtifact(
            artifact_id=_make_id("alt"),
            kind="alert_draft",
            title=f"Алерт {ticker} · {rule_type}",
            summary=f"Черновик алерта для {ticker}: {rule_type} ({thr_label}).",
            validation_status="VALID" if not errors else "INVALID",
            validation_errors=errors,
            payload=payload,
        )

    def _build_chart_annotation_draft(
        self,
        prompt: str,
        active_ticker: str,
        timeframe: str,
    ) -> AiActionArtifact:
        low = prompt.lower()
        ticker = _extract_tickers(prompt, active_ticker)[0]
        kind: Literal["horizontal_level", "trendline", "rectangle", "fib_retracement"] = (
            "horizontal_level"
        )
        if "фибо" in low or "fib" in low:
            kind = "fib_retracement"
        elif "прямоугольник" in low or "rectangle" in low or "зон" in low:
            kind = "rectangle"
        elif "тренд" in low or "trendline" in low or "канал" in low:
            kind = "trendline"

        candles = self._safe_candles(ticker, timeframe, limit=40)
        fallback_px = self._quote_price(ticker) or Decimal("250")
        anchors: list[dict[str, Any]] = []
        color = "accent"
        label = f"AI: {kind}"

        if kind == "horizontal_level":
            num_match = _RU_NUM_RE.search(prompt)
            explicit_px = _extract_decimal(num_match.group(0)) if num_match else None
            if explicit_px is not None and explicit_px > 0:
                price = explicit_px
            elif candles:
                if "поддерж" in low:
                    price = min(Decimal(str(c.low)) for c in candles[-20:])
                    color = "positive"
                    label = "AI: Поддержка"
                elif "сопротивл" in low:
                    price = max(Decimal(str(c.high)) for c in candles[-20:])
                    color = "negative"
                    label = "AI: Сопротивление"
                else:
                    price = Decimal(str(candles[-1].close))
                    label = "AI: Уровень"
            else:
                price = fallback_px
                label = "AI: Уровень"
            anchors = [{"price": format(q2(price), "f")}]
        else:
            if len(candles) >= 2:
                first = candles[max(0, len(candles) - 20)]
                last = candles[-1]
                p1 = Decimal(str(first.low))
                p2 = Decimal(str(last.high))
                if p1 == p2:
                    p2 = p1 + Decimal("1")
                t1 = first.ts.isoformat() if isinstance(first.ts, datetime) else str(first.ts)
                t2 = last.ts.isoformat() if isinstance(last.ts, datetime) else str(last.ts)
                if t1 == t2:
                    t1 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC).isoformat()
                    t2 = datetime(2026, 1, 10, 10, 0, tzinfo=UTC).isoformat()
            else:
                p1 = q2(fallback_px * Decimal("0.97"))
                p2 = q2(fallback_px * Decimal("1.03"))
                t1 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC).isoformat()
                t2 = datetime(2026, 1, 10, 10, 0, tzinfo=UTC).isoformat()
            anchors = [
                {"price": format(q2(p1), "f"), "ts": t1},
                {"price": format(q2(p2), "f"), "ts": t2},
            ]
            label_map = {
                "trendline": "AI: Линия тренда",
                "rectangle": "AI: Зона / прямоугольник",
                "fib_retracement": "AI: Сетка Фибоначчи",
            }
            label = label_map[kind]

        payload: dict[str, Any] = {
            "ticker": ticker,
            "timeframe": timeframe,
            "kind": kind,
            "anchors": anchors,
            "label": label,
            "color": color,
            "style": "solid",
        }
        errors: list[str] = []
        try:
            self._build_chart_annotation_input(payload)
        except Exception as exc:  # noqa: BLE001
            errors.append(redact_secrets(str(exc)))

        return AiActionArtifact(
            artifact_id=_make_id("ann"),
            kind="chart_annotation_draft",
            title=f"{label} · {ticker}",
            summary=f"Разметка графика ({kind}) для {ticker} ({timeframe}).",
            validation_status="VALID" if not errors else "INVALID",
            validation_errors=errors,
            payload=payload,
        )

    def _build_chart_annotation_input(self, payload: dict[str, Any]) -> ChartAnnotationInput:
        ticker = str(payload.get("ticker") or "").strip().upper()
        timeframe = payload.get("timeframe")
        kind = str(payload.get("kind") or "horizontal_level")
        if kind not in {"horizontal_level", "trendline", "rectangle", "fib_retracement"}:
            raise ValueError(f"Неподдерживаемый тип разметки: {kind}")
        anchors = payload.get("anchors") or []
        if not isinstance(anchors, list) or not anchors:
            raise ValueError("Требуется хотя бы одна опорная точка (anchors).")
        p1 = parse_strict_decimal(anchors[0].get("price"), field_name="anchors[0].price")
        if p1 is None or p1 <= 0:
            raise ValueError("Некорректная цена первой опорной точки.")
        p2: Decimal | None = None
        ts1: datetime | None = None
        ts2: datetime | None = None
        if len(anchors) >= 2:
            p2 = parse_strict_decimal(anchors[1].get("price"), field_name="anchors[1].price")
            if p2 is None or p2 <= 0:
                raise ValueError("Некорректная цена второй опорной точки.")
            if anchors[0].get("ts"):
                ts1 = datetime.fromisoformat(str(anchors[0]["ts"]).replace("Z", "+00:00"))
            if anchors[1].get("ts"):
                ts2 = datetime.fromisoformat(str(anchors[1]["ts"]).replace("Z", "+00:00"))
        color = str(payload.get("color") or "accent")
        style = str(payload.get("style") or "solid")
        return ChartAnnotationInput(
            ticker=ticker,
            timeframe=cast(Timeframe | None, timeframe),
            type=cast(Any, kind),
            price=p1,
            price_end=p2,
            ts_start=ts1,
            ts_end=ts2,
            label=str(payload.get("label") or "")[:120] or None,
            style=cast(Any, style if style in {"solid", "dashed", "dotted"} else "solid"),
            color=cast(
                Any,
                color
                if color in {"accent", "positive", "negative", "warning", "muted"}
                else "accent",
            ),
            locked=False,
        )

    async def _build_pocket_draft_bundle(
        self,
        prompt: str,
        active_ticker: str,
    ) -> AiActionArtifact:
        low = prompt.lower()
        tickers = _extract_tickers(prompt, active_ticker)[:3]
        side: OrderSide = (
            OrderSide.SELL
            if any(w in low for w in ("прод", "шорт", "short", "sell"))
            else OrderSide.BUY
        )
        lots_match = re.search(r"\b(\d{1,5})\s*(?:лот|lot)", low)
        lots = Decimal(lots_match.group(1)) if lots_match else Decimal("1")
        if lots <= 0:
            lots = Decimal("1")

        now = utc_now()
        items_payload: list[dict[str, Any]] = []
        synthetic_views: list[PocketItemView] = []
        errors: list[str] = []

        for idx, ticker in enumerate(tickers):
            quote_px = self._quote_price(ticker)
            order_type: Literal["LIMIT", "MARKET"] = "LIMIT" if quote_px is not None else "MARKET"
            price_val = q2(quote_px) if quote_px is not None else None
            try:
                validated = PocketItemInput(
                    ticker=ticker,
                    side=side,
                    order_type=order_type,
                    lots=lots,
                    price=price_val,
                    time_in_force="DAY",
                    note=f"AI черновик: {prompt.strip()[:120]}",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{ticker}: {redact_secrets(str(exc))}")
                continue

            item_dict: dict[str, Any] = {
                "ticker": validated.ticker,
                "side": validated.side.value,
                "order_type": validated.order_type,
                "lots": format(validated.lots, "f"),
                "price": format(validated.price, "f") if validated.price is not None else None,
                "time_in_force": validated.time_in_force,
                "note": validated.note,
            }
            items_payload.append(item_dict)
            synthetic_views.append(
                PocketItemView(
                    id=f"preview-{idx}",
                    ticker=validated.ticker,
                    side=validated.side,
                    order_type=validated.order_type,
                    lots=validated.lots,
                    price=validated.price,
                    time_in_force=validated.time_in_force,
                    note=validated.note,
                    created_at=now,
                    updated_at=now,
                )
            )

        risk_preview: dict[str, Any] = {
            "broker_mode": getattr(getattr(self._hub, "active_mode", None), "value", "paper"),
            "items": [],
            "total_estimated_notional_rub": "0",
            "total_estimated_fees_rub": "0",
            "aggregate_risk_codes": [],
        }
        if synthetic_views:
            try:
                report = await self._pocket.validate(items_snapshot=synthetic_views)
                risk_preview = report.model_dump(mode="json")
                verdict_by_idx = {
                    v["item_id"]: v for v in risk_preview.get("items", []) if isinstance(v, dict)
                }
                for idx, item_dict in enumerate(items_payload):
                    v = verdict_by_idx.get(f"preview-{idx}")
                    if v:
                        item_dict["verdict"] = v.get("verdict", "ALLOW")
                        item_dict["risk_codes"] = v.get("risk_codes", [])
                        item_dict["estimated_notional_rub"] = v.get("estimated_notional_rub")
                        item_dict["estimated_fees_rub"] = v.get("estimated_fees_rub")
            except Exception as exc:  # noqa: BLE001
                logger.debug("Pocket dry-run validation failed: %s", exc)
                risk_preview["aggregate_risk_codes"] = ["PREVIEW_UNAVAILABLE"]

        return AiActionArtifact(
            artifact_id=_make_id("pkt"),
            kind="pocket_draft_bundle",
            title=f"Черновик корзины ({len(items_payload)} поз.)",
            summary=(
                "Подготовлен черновик для Кармана заявок с предварительной проверкой RiskEngine. "
                "Исполнение на брокере НЕ выполняется."
            ),
            validation_status="VALID" if items_payload and not errors else "INVALID",
            validation_errors=errors,
            payload={
                "items": items_payload,
                "risk_preview": risk_preview,
            },
        )

    def _generate_plugin_source(
        self,
        plugin_id: str,
        plugin_name: str,
        ticker: str,
    ) -> str:
        safe_name = plugin_name.replace('"', "'")[:64]
        safe_ticker = ticker.strip().upper()[:16] or "SBER"
        return (
            '"""AI-generated read-only TradeCursor Python SDK plugin."""\n\n'
            "from decimal import Decimal\n"
            "from src.plugins.sdk import PluginContext, PluginMeta\n\n"
            "META = PluginMeta(\n"
            f'    id="{plugin_id}",\n'
            f'    name="{safe_name}",\n'
            '    version="1.0.0",\n'
            '    author="AI Operator (Draft)",\n'
            '    description="Read-only индикатор для графика и скринера (без автоторговли).",\n'
            '    target_assets=("stock", "futures"),\n'
            '    permissions=("read_market", "chart_overlay", "screener_column"),\n'
            ")\n\n"
            f'def run(ctx: PluginContext, ticker: str = "{safe_ticker}") -> None:\n'
            '    """Вычисляет среднюю цену закрытия по последним свечам и ставит уровень."""\n'
            '    candles = ctx.get_candles(ticker, timeframe="1h", limit=20)\n'
            "    if not candles:\n"
            '        ctx.log(ticker + ": недостаточно свечей для расчёта.")\n'
            '        ctx.set_screener_badge(ticker, "AI SMA", "—", tone="neutral")\n'
            "        return\n"
            '    closes = [Decimal(str(bar.get("close", "0"))) for bar in candles]\n'
            "    closes = [c for c in closes if c > 0]\n"
            "    if not closes:\n"
            '        ctx.set_screener_badge(ticker, "AI SMA", "—", tone="neutral")\n'
            "        return\n"
            "    avg_price = (sum(closes, Decimal('0')) / Decimal(len(closes)))"
            ".quantize(Decimal('0.01'))\n"
            "    last_close = closes[-1]\n"
            '    tone = "positive" if last_close >= avg_price else "negative"\n'
            '    ctx.add_overlay(label="AI SMA20", price=str(avg_price), '
            'color="#3B82F6", style="dashed", ticker=ticker)\n'
            '    ctx.set_screener_badge(ticker, "AI SMA", str(avg_price), tone=tone)\n'
            '    ctx.log(ticker + ": AI SMA20 = " + str(avg_price))\n'
        )

    async def _attempt_plugin_repair(
        self,
        source: str,
        error_text: str,
        attempt: int,
        plugin_id: str,
        plugin_name: str,
        active_ticker: str,
        repair_fn: Callable[[str, str, int], Awaitable[str]] | None,
    ) -> str:
        """Produce a repaired plugin draft using custom callback, active LLM, or safe template."""
        if repair_fn is not None:
            return await repair_fn(source, error_text, attempt)
        if self._model_hub is not None and self._model_hub.get_inference_target() is not None:
            repair_prompt = (
                "Исправь Python SDK плагин TradeCursor по точному сообщению об ошибке. "
                "Верни ТОЛЬКО чистый Python-код без markdown-ограждений. "
                "Запрещены os/subprocess/open/eval/exec/сетевые вызовы. "
                "Используй Decimal и ctx.add_overlay(label=..., price=..., ticker=...).\n"
                f"Ошибка:\n{error_text[:1000]}\n\nИсходный код:\n{source[:4000]}"
            )
            repaired = await chat_once(
                self._model_hub,
                "Ты Python SDK инженер read-only плагинов TradeCursor.",
                repair_prompt,
                timeout=8.0,
                temperature=0.1,
            )
            if repaired:
                code = repaired[0].strip()
                fence = re.search(r"```(?:python)?\s*\n(.*?)```", code, flags=re.DOTALL)
                if fence:
                    code = fence.group(1).strip()
                if code:
                    return code
        # Deterministic safe fallback repair for common syntax/import/overlay issues.
        return self._generate_plugin_source(plugin_id, plugin_name, active_ticker)

    async def _build_python_plugin_draft(
        self,
        prompt: str,
        active_ticker: str,
        *,
        custom_source: str | None = None,
        custom_plugin_id: str | None = None,
        auto_repair: bool | None = None,
        max_repair_attempts: int = 3,
        on_step: Callable[[dict[str, Any]], None] | None = None,
        repair_fn: Callable[[str, str, int], Awaitable[str]] | None = None,
    ) -> AiActionArtifact:
        raw_id = custom_id = (
            custom_plugin_id or f"ai_{active_ticker.strip().lower()}_{uuid.uuid4().hex[:6]}"
        )
        del custom_id
        plugin_id = _SAFE_PLUGIN_ID_RE.sub("_", raw_id.lower()).strip("_") or "ai_plugin_draft"
        if plugin_id.startswith("_"):
            plugin_id = f"ai{plugin_id}"
        plugin_id = plugin_id[:40]
        plugin_name = f"AI: {prompt.strip()[:36]}" if prompt.strip() else "AI Plugin Draft"
        source = (
            custom_source
            if custom_source is not None
            else self._generate_plugin_source(plugin_id, plugin_name, active_ticker)
        )
        # Preserve Stage 24A security-test invariant: explicit custom_source disables
        # silent replacement unless auto_repair=True is explicitly requested.
        should_repair = (custom_source is None) if auto_repair is None else bool(auto_repair)
        max_attempts = min(max(int(max_repair_attempts), 1), 3) if should_repair else 1

        ast_errors: list[str] = []
        sandbox_status = "BLOCKED"
        sandbox_elapsed_ms = 0
        sandbox_error: str | None = None
        sandbox_logs: list[str] = []
        repair_history: list[dict[str, Any]] = []
        attempt_used = 1

        for attempt in range(1, max_attempts + 1):
            attempt_used = attempt
            if on_step is not None:
                on_step(
                    {
                        "event_type": "INFO",
                        "message": (
                            f"Проверка плагина {plugin_id} (попытка {attempt}/{max_attempts})"
                        ),
                        "details": {"plugin_id": plugin_id, "attempt": attempt},
                    }
                )
            ast_errors = validate_plugin_source(source)
            sandbox_status = "BLOCKED"
            sandbox_elapsed_ms = 0
            sandbox_error = None
            sandbox_logs = []

            if ast_errors:
                sandbox_error = "; ".join(ast_errors)
            else:
                run_res = await self._plugins.dry_run_source_async(
                    plugin_id,
                    source,
                    ticker=active_ticker,
                    timeout_sec=3.0,
                )
                sandbox_status = run_res.status
                sandbox_elapsed_ms = run_res.elapsed_ms
                sandbox_error = run_res.error
                sandbox_logs = list(run_res.logs)

            if not ast_errors and sandbox_status == "OK":
                if on_step is not None:
                    on_step(
                        {
                            "event_type": "SUCCESS",
                            "message": (
                                f"Плагин {plugin_id} прошёл AST и spawn sandbox "
                                f"(попытка {attempt}, {sandbox_elapsed_ms} мс)"
                            ),
                            "details": {
                                "plugin_id": plugin_id,
                                "attempt": attempt,
                                "sandbox_status": sandbox_status,
                                "elapsed_ms": sandbox_elapsed_ms,
                            },
                        }
                    )
                break

            err_msg = sandbox_error or f"Sandbox status: {sandbox_status}"
            repair_history.append(
                {
                    "attempt": attempt,
                    "ast_errors": list(ast_errors),
                    "sandbox_status": sandbox_status,
                    "error": redact_secrets(err_msg)[:300],
                }
            )
            if on_step is not None:
                on_step(
                    {
                        "event_type": "WARNING",
                        "message": (
                            f"Попытка {attempt} не прошла проверку: {redact_secrets(err_msg)[:140]}"
                        ),
                        "details": {"plugin_id": plugin_id, "attempt": attempt},
                    }
                )
            if attempt < max_attempts and should_repair:
                source = await self._attempt_plugin_repair(
                    source,
                    err_msg,
                    attempt,
                    plugin_id,
                    plugin_name,
                    active_ticker,
                    repair_fn,
                )

        errors = list(ast_errors)
        if not ast_errors and sandbox_status != "OK":
            errors.append(sandbox_error or f"Sandbox status: {sandbox_status}")

        retries_count = max(0, attempt_used - 1)
        return AiActionArtifact(
            artifact_id=_make_id("plg"),
            kind="python_plugin_draft",
            title=f"Python SDK плагин: {plugin_id}",
            summary=(
                f"Read-only плагин прошёл AST-валидацию и sandbox dry-run ({sandbox_status})"
                + (f" после самовосстановления ({retries_count} повт.)." if retries_count else ".")
                if not errors
                else f"Плагин отклонён проверкой безопасности ({sandbox_status})."
            ),
            validation_status="VALID" if not errors else "INVALID",
            validation_errors=errors,
            payload={
                "plugin_id": plugin_id,
                "name": plugin_name,
                "source": source,
                "ast_valid": len(ast_errors) == 0,
                "ast_errors": ast_errors,
                "sandbox_status": sandbox_status,
                "sandbox_elapsed_ms": sandbox_elapsed_ms,
                "sandbox_logs": sandbox_logs,
                "repair_attempts": retries_count,
                "total_attempts": attempt_used,
                "repair_history": repair_history,
            },
        )

    def _build_workspace_action(self, prompt: str, active_ticker: str) -> AiActionArtifact:
        low = prompt.lower()
        ticker = _extract_tickers(prompt, active_ticker)[0]
        if "закрепи" in low or "pin note" in low:
            note_body = prompt.strip()
            payload: dict[str, Any] = {
                "action": "pin_note_widget",
                "title": f"Заметка: {ticker}",
                "markdown_body": note_body[:2000],
                "tags": ["note", ticker.lower()],
            }
            return AiActionArtifact(
                artifact_id=_make_id("wsa"),
                kind="workspace_action",
                title=f"Закрепить заметку: {ticker}",
                summary="Создаст read-only карточку заметки (note_card) на рабочем столе.",
                validation_status="VALID",
                validation_errors=[],
                payload=payload,
            )

        widget_map = {
            "скринер": "screener",
            "screener": "screener",
            "облигац": "bonds",
            "bonds": "bonds",
            "опцион": "options",
            "options": "options",
            "стакан": "dom_pro",
            "dom": "dom_pro",
            "портфел": "portfolio",
            "журнал": "journal",
            "новост": "news",
            "автопилот": "autopilot",
            "график": "chart",
            "chart": "chart",
        }
        widget_type = "chart"
        for cue, wtype in widget_map.items():
            if cue in low:
                widget_type = wtype
                break
        action_name = (
            "update_widget_ticker"
            if ("переключи" in low and widget_type in {"chart", "dom_pro", "orderbook_tape"})
            else "open_widget"
        )
        payload = {
            "action": action_name,
            "widget_type": widget_type,
            "ticker": ticker if widget_type in {"chart", "dom_pro", "orderbook_tape"} else None,
        }
        return AiActionArtifact(
            artifact_id=_make_id("wsa"),
            kind="workspace_action",
            title=f"Действие на доске: {widget_type}",
            summary=(
                f"Переключить {widget_type} на {ticker}."
                if action_name == "update_widget_ticker"
                else f"Открыть/сфокусировать виджет {widget_type}."
            ),
            validation_status="VALID",
            validation_errors=[],
            payload=payload,
        )

    async def propose(
        self,
        req: AiOperatorProposeRequest,
        *,
        on_step: Callable[[dict[str, Any]], None] | None = None,
    ) -> AiOperatorProposeResponse:
        """Propose strictly validated workspace artifacts without mutating DB, disk, or broker."""
        active_ticker = req.active_ticker.strip().upper() or "SBER"
        intent = self.detect_operator_intent(req.prompt) or "screener_filter"

        artifacts: list[AiActionArtifact] = []
        if intent == "screener_filter":
            artifacts.append(self._build_screener_filter(req.prompt))
        elif intent == "screener_format_rule":
            artifacts.append(self._build_screener_format_rule(req.prompt))
        elif intent == "alert_draft":
            artifacts.append(self._build_alert_draft(req.prompt, active_ticker))
        elif intent == "chart_annotation_draft":
            artifacts.append(
                self._build_chart_annotation_draft(req.prompt, active_ticker, req.timeframe)
            )
        elif intent == "pocket_draft_bundle":
            artifacts.append(await self._build_pocket_draft_bundle(req.prompt, active_ticker))
        elif intent == "python_plugin_draft":
            artifacts.append(
                await self._build_python_plugin_draft(req.prompt, active_ticker, on_step=on_step)
            )
        elif intent == "workspace_action":
            artifacts.append(self._build_workspace_action(req.prompt, active_ticker))

        primary = artifacts[0]
        base_summary = (
            f"Подготовлен проверенный артефакт **{primary.title}** "
            f"(`{primary.validation_status}`). "
            "Никакие изменения и заявки не применены — требуется явное подтверждение."
        )
        facts = {
            "kind": primary.kind,
            "title": primary.title,
            "validation_status": primary.validation_status,
            "execution_blocked": True,
        }
        summary, provider = await self._maybe_enrich_summary(base_summary, facts)
        return AiOperatorProposeResponse(
            summary=summary,
            artifacts=artifacts,
            provider=provider,
            execution_blocked=True,
        )

    async def apply(self, req: AiOperatorApplyRequest) -> AiOperatorApplyResponse:
        """Apply ONE validated workspace artifact behind explicit human confirmation."""
        src = (req.source or "").strip()
        if not is_human_order_source(src) or src.lower() != "manual":
            self._audit(
                "ai_to_money_blocked",
                f"ai_operator_apply_blocked:{src or 'empty'}",
                previous_value=req.artifact.artifact_id,
            )
            raise AiOperatorError(
                "Применение артефакта разрешено только человеку (source='manual').",
                status_code=409,
                code="AI_TO_MONEY_BLOCKED",
            )
        if not req.confirm:
            raise AiOperatorError(
                "Требуется явное подтверждение пользователя (confirm=true).",
                status_code=400,
                code="CONFIRMATION_REQUIRED",
            )
        if req.artifact.validation_status != "VALID":
            raise AiOperatorError(
                "Нельзя применить артефакт со статусом INVALID.",
                status_code=422,
                code="INVALID_ARTIFACT",
            )

        kind = req.artifact.kind
        payload = req.artifact.payload
        result_data: dict[str, Any] = {}
        detail = ""

        if kind == "screener_filter":
            expr = str(payload.get("expr") or "").strip()
            name = str(payload.get("name") or req.artifact.title).strip()[:120]
            try:
                parse_screener_formula(expr)
                created = self._screener_presets.create_filter_preset(
                    ScreenerFilterPresetCreate(name=name, expr=expr)
                )
            except (ScreenerFormulaError, ValueError) as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=422, code="INVALID_FORMULA"
                ) from None
            result_data = created.model_dump(mode="json")
            detail = f"Фильтр скринера «{created.name}» сохранён."

        elif kind == "screener_format_rule":
            expr = str(payload.get("expr") or "").strip()
            name = str(payload.get("name") or req.artifact.title).strip()[:120]
            target_column = str(payload.get("target_column") or "*")
            tone = str(payload.get("tone") or "neutral")
            priority = int(payload.get("priority", 100))
            try:
                parse_screener_formula(expr)
                target_column = normalize_target_column(target_column)
                created_rule = self._screener_presets.create_format_rule(
                    ScreenerFormatRuleUpsert(
                        name=name,
                        target_column=target_column,
                        expr=expr,
                        tone=cast(Any, tone),
                        priority=priority,
                        enabled=bool(payload.get("enabled", True)),
                    )
                )
            except (ScreenerFormulaError, ValueError) as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=422, code="INVALID_FORMAT_RULE"
                ) from None
            result_data = created_rule.model_dump(mode="json")
            detail = f"Правило подсветки «{created_rule.name}» сохранено."

        elif kind == "alert_draft":
            ticker = str(payload.get("ticker") or "").strip().upper()
            rule_type = str(payload.get("condition_type") or "price_above")
            raw_thr = payload.get("threshold")
            threshold = (
                parse_strict_decimal(raw_thr, field_name="threshold")
                if raw_thr is not None
                else None
            )
            try:
                alert_req = AlertCreateRequest(
                    ticker=ticker,
                    rule_type=cast(AlertRuleType, rule_type),
                    threshold=threshold,
                    mode=cast(Any, str(payload.get("mode") or "one_shot")),
                    cooldown_sec=int(payload.get("cooldown_sec", 300)),
                    note=str(payload.get("note") or "")[:300] or None,
                )
                created_alert = self._alerts.create_alert(alert_req)
            except ValueError as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=422, code="INVALID_ALERT"
                ) from None
            result_data = created_alert.model_dump(mode="json")
            detail = f"Алерт для {created_alert.ticker} создан."

        elif kind == "chart_annotation_draft":
            try:
                ann_input = self._build_chart_annotation_input(payload)
                created_ann = self._chart.create_annotation(ann_input)
            except ChartConflictError as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=409, code="CHART_LIMIT_REACHED"
                ) from None
            except ValueError as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=422, code="INVALID_ANNOTATION"
                ) from None
            result_data = created_ann.model_dump(mode="json")
            detail = f"Разметка на графике {created_ann.ticker} добавлена."

        elif kind == "pocket_draft_bundle":
            if getattr(self._hub, "active_mode", None) == BrokerMode.TINVEST_READONLY:
                raise ReadOnlyBrokerError(
                    "Режим tinvest_readonly: добавление черновиков в карман заблокировано."
                )
            raw_items = payload.get("items") or []
            if not isinstance(raw_items, list) or not raw_items:
                raise AiOperatorError(
                    "Пустой список позиций корзины.", status_code=422, code="EMPTY_POCKET_BUNDLE"
                )
            created_items: list[dict[str, Any]] = []
            for entry in raw_items:
                if not isinstance(entry, dict):
                    raise AiOperatorError("Некорректный элемент корзины.", status_code=422)
                try:
                    item_in = PocketItemInput(
                        ticker=str(entry.get("ticker") or ""),
                        side=OrderSide(str(entry.get("side") or "buy").lower()),
                        order_type=cast(Any, str(entry.get("order_type") or "LIMIT").upper()),
                        lots=parse_strict_decimal(entry.get("lots"), field_name="lots")
                        or Decimal("1"),
                        price=(
                            parse_strict_decimal(entry.get("price"), field_name="price")
                            if entry.get("price") is not None
                            else None
                        ),
                        time_in_force=cast(Any, str(entry.get("time_in_force") or "DAY").upper()),
                        note=str(entry.get("note") or "")[:500] or None,
                    )
                    staged = self._pocket.create_item(item_in)
                    created_items.append(staged.model_dump(mode="json"))
                except ValueError as exc:
                    raise AiOperatorError(
                        redact_secrets(str(exc)), status_code=422, code="INVALID_POCKET_ITEM"
                    ) from None
            result_data = {"items": created_items, "count": len(created_items)}
            detail = f"В Карман добавлено черновиков: {len(created_items)} (заявки НЕ отправлены)."

        elif kind == "python_plugin_draft":
            plugin_id = str(payload.get("plugin_id") or "").strip().lower()
            source = str(payload.get("source") or "")
            ast_errors = validate_plugin_source(source)
            if ast_errors:
                raise AiOperatorError(
                    "; ".join(ast_errors), status_code=422, code="PLUGIN_AST_BLOCKED"
                )
            try:
                created_plugin = self._plugins.create_plugin(plugin_id, source)
            except PluginValidationError as exc:
                raise AiOperatorError(
                    "; ".join(exc.errors), status_code=422, code="PLUGIN_AST_BLOCKED"
                ) from None
            except FileExistsError as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=409, code="PLUGIN_EXISTS"
                ) from None
            except ValueError as exc:
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=422, code="INVALID_PLUGIN_ID"
                ) from None
            result_data = created_plugin
            detail = f"Плагин '{plugin_id}' сохранён в plugins/ (AST проверен)."

        elif kind == "workspace_action":
            try:
                reject_forbidden_keys(payload, path="workspace_action")
            except Exception as exc:  # noqa: BLE001
                raise AiOperatorError(
                    redact_secrets(str(exc)), status_code=422, code="FORBIDDEN_KEY"
                ) from None
            action_name = str(payload.get("action") or "")
            if action_name in {"open_widget", "update_widget_ticker"}:
                widget_type = str(payload.get("widget_type") or "")
                if widget_type not in _ALLOWED_WIDGET_TYPES:
                    raise AiOperatorError(
                        f"Недопустимый тип виджета: {widget_type}",
                        status_code=422,
                        code="INVALID_WIDGET_TYPE",
                    )
                ticker_opt = (
                    str(payload["ticker"]).strip().upper()[:32] if payload.get("ticker") else None
                )
                result_data = {
                    "action": action_name,
                    "widget_type": cast(WidgetType, widget_type),
                    "ticker": ticker_opt,
                }
                detail = (
                    f"Виджет {widget_type} переключён на {ticker_opt}."
                    if action_name == "update_widget_ticker" and ticker_opt
                    else f"Открытие виджета {widget_type} подтверждено."
                )
            elif action_name == "pin_note_widget":
                from src.domain.ai_widgets import AiWidgetSpecV1, NoteCardPayload

                title = str(payload.get("title") or "Заметка").strip()[:80]
                body = str(payload.get("markdown_body") or "")
                raw_tags = payload.get("tags")
                tags = [str(t)[:32] for t in raw_tags[:8]] if isinstance(raw_tags, list) else []
                try:
                    spec = AiWidgetSpecV1(
                        widget_id=_make_id("aiw-note"),
                        title=title,
                        renderer="note_card",
                        subtitle="AI Operator · Read-Only Note",
                        updated_at_utc=utc_now().isoformat(),
                        source_citations=[],
                        payload=NoteCardPayload(markdown_body=body, tags=tags).model_dump(
                            mode="json"
                        ),
                    )
                except ValueError as exc:
                    raise AiOperatorError(
                        redact_secrets(str(exc)), status_code=422, code="INVALID_NOTE_WIDGET"
                    ) from None
                if self._ai_widgets is not None:
                    spec = self._ai_widgets.create_widget(spec)
                result_data = {
                    "action": "pin_note_widget",
                    "widget_spec": spec.model_dump(mode="json"),
                }
                detail = f"Заметка «{spec.title}» сохранена и готова к закреплению."
            else:
                raise AiOperatorError(
                    f"Неподдерживаемое действие на доске: {action_name}",
                    status_code=422,
                    code="INVALID_WORKSPACE_ACTION",
                )

        self._audit(
            "ai_operator_applied",
            f"{kind}:{req.artifact.artifact_id}",
            previous_value=src,
        )
        return AiOperatorApplyResponse(
            applied=True,
            kind=kind,
            artifact_id=req.artifact.artifact_id,
            detail=detail,
            result=result_data,
        )
