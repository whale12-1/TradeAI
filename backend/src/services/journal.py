"""AI Trade Journal service and Copilot message feedback persistence."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.core.logging import redact_secrets
from src.core.tls import create_ssl_context
from src.db.journal_models import CopilotFeedback, JournalEntry
from src.db.sqlite import CopilotMessage, OrderDiffRecord, PaperTrade, utc_now
from src.domain.models import ZERO, DecimalModel, OrderSide, q2
from src.domain.universe import DEFAULT_TICKER_META

logger = logging.getLogger(__name__)

RECOMMENDED_JOURNAL_TAGS: tuple[str, ...] = (
    "по плану",
    "пробой",
    "откат",
    "FOMO",
    "ранний выход",
    "усреднение",
)

_POSITIVE_TAGS: frozenset[str] = frozenset(
    {
        "по плану",
        "дисциплина",
        "по тренду",
        "системно",
        "чистый вход",
    }
)
_NEGATIVE_TAGS: frozenset[str] = frozenset(
    {
        "fomo",
        "усреднение",
        "ранний выход",
        "переторговка",
        "месть рынку",
        "тильт",
        "без стопа",
        "нарушение плана",
        "импульс",
    }
)

_REVIEW_SYSTEM_PROMPT_RU = (
    "Ты — аналитический AI-рецензент торгового журнала MOEX (TradeCursor). "
    "Строгие правила:\n"
    "1. Никаких индивидуальных инвестиционных рекомендаций (ИИР): никогда не советуй "
    "покупать, продавать или держать конкретную бумагу.\n"
    "2. Оценивай ТОЛЬКО дисциплину процесса, риск-менеджмент, наличие стоп-лосса, "
    "дистанцию стопа относительно рыночного шума, режим рынка, R/R и поведенческие теги.\n"
    "3. Пиши кратко, структурированно в Markdown на русском языке. "
    "Используй переданную оценку дисциплины без изменения числа.\n"
    "4. Заверши коротким напоминанием, что разбор носит исключительно "
    "образовательный и аналитический характер."
)

_MAX_TAGS = 20
_MAX_TAG_LEN = 40
_DIFF_MATCH_WINDOW_SEC = 120.0


class ModelHubProtocol(Protocol):
    """Minimal ModelHub contract consumed by JournalService."""

    def get_inference_target(self) -> Any | None: ...


class MlDiagnosticsProtocol(Protocol):
    """Optional ML diagnostics contract used to enrich deterministic reviews."""

    def get_ticker_regime(self, ticker: str) -> Any | None: ...

    def analyze_stop_noise(
        self,
        ticker: str,
        stop_loss: Decimal,
        *,
        entry_price: Decimal | None = None,
        side: Literal["buy", "sell"] = "buy",
    ) -> Any: ...


class TradeNotFoundError(Exception):
    """Raised when a referenced paper trade does not exist."""


class CopilotMessageNotFoundError(Exception):
    """Raised when a referenced copilot message does not exist."""


class JournalEntryUpsertRequest(BaseModel):
    """Payload to update trader tags and notes for a trade."""

    tags: list[str] = Field(default_factory=list)
    note: str = Field(default="", max_length=8000)
    order_diff_id: str | None = None


class ReviewFactor(BaseModel):
    """Single deterministic discipline scoring factor."""

    key: str
    label: str
    delta: int
    status: Literal["ok", "warn", "bad", "info"]
    detail: str


class JournalTradeView(DecimalModel):
    """Paper trade enriched with optional OrderDiff metrics and journal review."""

    trade_id: int
    account_id: str
    ticker: str
    ticker_name: str
    side: OrderSide
    lots: int
    quantity: int
    lot_size: int
    price: Decimal
    notional_rub: Decimal
    commission_rub: Decimal
    executed_at: datetime
    order_diff_id: str | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    risk_pct: Decimal | None = None
    risk_rub: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    tags: list[str] = Field(default_factory=list)
    note: str = ""
    ai_review_markdown: str | None = None
    discipline_score: int | None = None
    journal_updated_at: datetime | None = None


class JournalAiReviewResponse(DecimalModel):
    """Result returned by POST /api/v1/journal/{trade_id}/ai-review."""

    trade_id: int
    discipline_score: int
    ai_review_markdown: str
    provider: str
    factors: list[ReviewFactor] = Field(default_factory=list)
    updated_at: datetime


class CopilotFeedbackRequest(BaseModel):
    """User feedback payload for a Copilot message."""

    rating: Literal["good", "bad"]
    corrected_answer: str | None = Field(default=None, max_length=16000)
    note: str | None = Field(default=None, max_length=2000)


class CopilotFeedbackView(BaseModel):
    """Saved Copilot message feedback record."""

    id: int
    message_id: str
    rating: Literal["good", "bad"]
    corrected_answer: str | None = None
    note: str | None = None
    created_at: datetime
    updated_at: datetime


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _fmt_dec_ru(value: Decimal, digits: int = 2) -> str:
    quant = Decimal(10) ** (-digits)
    text = f"{value.quantize(quant):,f}".replace(",", " ").replace(".", ",")
    return text


def _normalize_tags(raw_tags: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_tags:
        cleaned = " ".join(str(raw).strip().split())
        if not cleaned:
            continue
        cleaned = cleaned[:_MAX_TAG_LEN]
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if len(result) >= _MAX_TAGS:
            break
    return result


def _parse_tags(raw_json: str | None) -> list[str]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return _normalize_tags([str(item) for item in parsed])


def _parse_opt_dec(raw: Any) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def _extract_rr(diff: OrderDiffRecord | None) -> Decimal | None:
    if diff is None or not diff.before_after_json:
        return None
    try:
        payload = json.loads(diff.before_after_json)
    except (ValueError, TypeError):
        return None
    metrics = payload.get("metrics") if isinstance(payload, dict) else None
    if not isinstance(metrics, dict):
        return None
    return _parse_opt_dec(metrics.get("risk_reward_ratio"))


def _match_order_diff(
    trade: PaperTrade,
    journal: JournalEntry | None,
    diffs_by_id: dict[str, OrderDiffRecord],
    diffs_by_key: dict[tuple[str, str, int], list[OrderDiffRecord]],
) -> OrderDiffRecord | None:
    if journal is not None and journal.order_diff_id:
        explicit = diffs_by_id.get(journal.order_diff_id)
        if explicit is not None:
            return explicit

    candidates = diffs_by_key.get((trade.ticker.upper(), trade.side.upper(), trade.quantity))
    if not candidates:
        return None

    trade_ts = _ensure_utc(trade.executed_at).timestamp()
    best: OrderDiffRecord | None = None
    best_delta = _DIFF_MATCH_WINDOW_SEC + 1.0
    for candidate in candidates:
        ref_dt = candidate.executed_at or candidate.updated_at or candidate.created_at
        delta = abs(_ensure_utc(ref_dt).timestamp() - trade_ts)
        if delta < best_delta:
            best_delta = delta
            best = candidate
    return best if best_delta <= _DIFF_MATCH_WINDOW_SEC else None


def _build_trade_view(
    trade: PaperTrade,
    journal: JournalEntry | None,
    diff: OrderDiffRecord | None,
) -> JournalTradeView:
    symbol = trade.ticker.upper()
    meta = DEFAULT_TICKER_META.get(symbol)
    lot_size = meta.lot_size if meta is not None else 1
    lots = trade.quantity // max(lot_size, 1)
    price = q2(trade.price)
    notional_rub = q2(price * Decimal(trade.quantity))
    rr = _extract_rr(diff)

    return JournalTradeView(
        trade_id=trade.id,
        account_id=trade.account_id,
        ticker=symbol,
        ticker_name=meta.name if meta is not None else symbol,
        side=OrderSide(trade.side.lower()),
        lots=lots,
        quantity=trade.quantity,
        lot_size=lot_size,
        price=price,
        notional_rub=notional_rub,
        commission_rub=q2(trade.commission_rub),
        executed_at=_ensure_utc(trade.executed_at),
        order_diff_id=(journal.order_diff_id if journal and journal.order_diff_id else None)
        or (diff.id if diff is not None else None),
        stop_loss=q2(diff.stop_loss) if diff is not None and diff.stop_loss is not None else None,
        take_profit=q2(diff.take_profit)
        if diff is not None and diff.take_profit is not None
        else None,
        risk_pct=q2(diff.risk_pct) if diff is not None and diff.risk_pct is not None else None,
        risk_rub=q2(diff.risk_rub) if diff is not None and diff.risk_rub is not None else None,
        risk_reward_ratio=q2(rr) if rr is not None else None,
        tags=_parse_tags(journal.tags_json) if journal is not None else [],
        note=journal.note if journal is not None else "",
        ai_review_markdown=journal.ai_review_markdown if journal is not None else None,
        discipline_score=journal.discipline_score if journal is not None else None,
        journal_updated_at=_ensure_utc(journal.updated_at) if journal is not None else None,
    )


def _feedback_to_view(row: CopilotFeedback) -> CopilotFeedbackView:
    rating: Literal["good", "bad"] = "good" if row.rating == "good" else "bad"
    return CopilotFeedbackView(
        id=row.id,
        message_id=row.message_id,
        rating=rating,
        corrected_answer=row.corrected_answer,
        note=row.note,
        created_at=_ensure_utc(row.created_at),
        updated_at=_ensure_utc(row.updated_at),
    )


def _evaluate_discipline(
    trade_view: JournalTradeView,
    *,
    ml_service: MlDiagnosticsProtocol | None,
) -> tuple[int, list[ReviewFactor]]:
    """Compute a deterministic 0–100 discipline score and analytical factor breakdown."""
    score = 75
    factors: list[ReviewFactor] = []
    side_lc: Literal["buy", "sell"] = "buy" if trade_view.side == OrderSide.BUY else "sell"

    # 1. Stop-loss presence.
    if trade_view.stop_loss is not None and trade_view.stop_loss > ZERO:
        score += 10
        factors.append(
            ReviewFactor(
                key="stop_loss",
                label="Наличие стоп-лосса",
                delta=10,
                status="ok",
                detail=f"Стоп-лосс задан на уровне {_fmt_dec_ru(trade_view.stop_loss)} ₽.",
            )
        )
    else:
        score -= 20
        factors.append(
            ReviewFactor(
                key="stop_loss",
                label="Наличие стоп-лосса",
                delta=-20,
                status="bad",
                detail="В связанном OrderDiff не обнаружен защитный стоп-лосс.",
            )
        )

    # 2. Stop-in-noise check (ML / ATR empirical excursion).
    if ml_service is not None and trade_view.stop_loss is not None and trade_view.stop_loss > ZERO:
        try:
            noise = ml_service.analyze_stop_noise(
                trade_view.ticker,
                trade_view.stop_loss,
                entry_price=trade_view.price,
                side=side_lc,
            )
            in_noise = bool(getattr(noise, "in_noise_zone", False))
            prob = float(getattr(noise, "noise_hit_prob_pct", 0.0))
            dist_atr = float(getattr(noise, "stop_distance_atr", 0.0))
            if in_noise:
                score -= 10
                factors.append(
                    ReviewFactor(
                        key="stop_noise",
                        label="Дистанция стопа к шуму",
                        delta=-10,
                        status="warn",
                        detail=(
                            f"Стоп находится в зоне рыночного шума "
                            f"(вероятность касания {prob:.1f}%, {dist_atr:.2f} ATR)."
                        ),
                    )
                )
            else:
                score += 5
                factors.append(
                    ReviewFactor(
                        key="stop_noise",
                        label="Дистанция стопа к шуму",
                        delta=5,
                        status="ok",
                        detail=(
                            f"Стоп вынесен за пределы типичного шума "
                            f"(вероятность касания {prob:.1f}%, {dist_atr:.2f} ATR)."
                        ),
                    )
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Stop-noise check skipped for %s: %s", trade_view.ticker, exc)

    # 3. Market regime alignment.
    if ml_service is not None:
        try:
            regime = ml_service.get_ticker_regime(trade_view.ticker)
            if regime is not None:
                regime_id = str(getattr(regime, "regime", ""))
                regime_label = str(getattr(regime, "label_ru", regime_id))
                if (regime_id == "calm_trend_up" and side_lc == "buy") or (
                    regime_id == "calm_trend_down" and side_lc == "sell"
                ):
                    score += 5
                    factors.append(
                        ReviewFactor(
                            key="regime",
                            label="Режим рынка",
                            delta=5,
                            status="ok",
                            detail=f"Направление совпадает с режимом «{regime_label}».",
                        )
                    )
                elif (regime_id == "calm_trend_down" and side_lc == "buy") or (
                    regime_id == "calm_trend_up" and side_lc == "sell"
                ):
                    score -= 8
                    factors.append(
                        ReviewFactor(
                            key="regime",
                            label="Режим рынка",
                            delta=-8,
                            status="warn",
                            detail=f"Сделка против текущего режима «{regime_label}».",
                        )
                    )
                elif regime_id == "high_vol_stress":
                    score -= 5
                    factors.append(
                        ReviewFactor(
                            key="regime",
                            label="Режим рынка",
                            delta=-5,
                            status="warn",
                            detail=(
                                f"Повышенная волатильность («{regime_label}»): риск шире обычного."
                            ),
                        )
                    )
                elif regime_id == "choppy_range":
                    score -= 3
                    factors.append(
                        ReviewFactor(
                            key="regime",
                            label="Режим рынка",
                            delta=-3,
                            status="info",
                            detail=f"Боковой/пилообразный режим («{regime_label}»).",
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Regime check skipped for %s: %s", trade_view.ticker, exc)

    # 4. Risk/Reward ratio.
    rr = trade_view.risk_reward_ratio
    if rr is not None:
        if rr >= Decimal("2.0"):
            score += 10
            factors.append(
                ReviewFactor(
                    key="rr",
                    label="Соотношение R/R",
                    delta=10,
                    status="ok",
                    detail=f"R/R составляет 1:{_fmt_dec_ru(rr)} (высокий запас потенциала).",
                )
            )
        elif rr >= Decimal("1.5"):
            score += 5
            factors.append(
                ReviewFactor(
                    key="rr",
                    label="Соотношение R/R",
                    delta=5,
                    status="ok",
                    detail=f"R/R составляет 1:{_fmt_dec_ru(rr)} (сбалансированный профиль).",
                )
            )
        elif rr < Decimal("1.0"):
            score -= 10
            factors.append(
                ReviewFactor(
                    key="rr",
                    label="Соотношение R/R",
                    delta=-10,
                    status="bad",
                    detail=f"R/R составляет 1:{_fmt_dec_ru(rr)} (потенциал меньше риска).",
                )
            )
        else:
            factors.append(
                ReviewFactor(
                    key="rr",
                    label="Соотношение R/R",
                    delta=0,
                    status="info",
                    detail=f"R/R составляет 1:{_fmt_dec_ru(rr)} (умеренный профиль).",
                )
            )
    else:
        factors.append(
            ReviewFactor(
                key="rr",
                label="Соотношение R/R",
                delta=0,
                status="info",
                detail="R/R не рассчитан (не указаны стоп и/или тейк-профит).",
            )
        )

    # 5. Risk sizing.
    risk_pct = trade_view.risk_pct
    if risk_pct is not None:
        if risk_pct <= Decimal("1.5"):
            score += 5
            factors.append(
                ReviewFactor(
                    key="risk_sizing",
                    label="Риск на сделку",
                    delta=5,
                    status="ok",
                    detail=f"Риск {_fmt_dec_ru(risk_pct)}% в пределах базового ориентира ≤ 1,5%.",
                )
            )
        elif risk_pct > Decimal("2.5"):
            score -= 15
            factors.append(
                ReviewFactor(
                    key="risk_sizing",
                    label="Риск на сделку",
                    delta=-15,
                    status="bad",
                    detail=f"Повышенный риск на сделку: {_fmt_dec_ru(risk_pct)}% (> 2,5%).",
                )
            )
        else:
            score -= 5
            factors.append(
                ReviewFactor(
                    key="risk_sizing",
                    label="Риск на сделку",
                    delta=-5,
                    status="warn",
                    detail=f"Риск {_fmt_dec_ru(risk_pct)}% умеренно превышает ориентир 1,5%.",
                )
            )

    # 6. Behavioral / execution tags.
    pos_hits = [t for t in trade_view.tags if t.lower() in _POSITIVE_TAGS]
    neg_hits = [t for t in trade_view.tags if t.lower() in _NEGATIVE_TAGS]
    if pos_hits:
        delta = min(len(pos_hits) * 5, 10)
        score += delta
        factors.append(
            ReviewFactor(
                key="positive_tags",
                label="Дисциплинарные теги",
                delta=delta,
                status="ok",
                detail=f"Отмечено: {', '.join(pos_hits)}.",
            )
        )
    if neg_hits:
        delta = -min(len(neg_hits) * 12, 30)
        score += delta
        factors.append(
            ReviewFactor(
                key="emotional_tags",
                label="Эмоциональные / рисковые теги",
                delta=delta,
                status="bad",
                detail=f"Обнаружены маркеры отклонения от плана: {', '.join(neg_hits)}.",
            )
        )

    clamped = max(0, min(100, score))
    return clamped, factors


def _render_deterministic_review(
    trade_view: JournalTradeView,
    score: int,
    factors: list[ReviewFactor],
) -> str:
    side_label = "Покупка" if trade_view.side == OrderSide.BUY else "Продажа"
    if score >= 80:
        verdict = "Высокая дисциплина исполнения"
    elif score >= 60:
        verdict = "Умеренная дисциплина — есть точки улучшения"
    else:
        verdict = "Низкая дисциплина — нарушены базовые риск-правила"

    lines = [
        f"### Разбор сделки #{trade_view.trade_id} · {trade_view.ticker} ({side_label})",
        f"**Оценка дисциплины:** {score}/100 — {verdict}",
        "",
        "**Параметры исполнения:**",
        (
            f"- Объём: {trade_view.lots} лот. ({trade_view.quantity} шт.) "
            f"по {_fmt_dec_ru(trade_view.price)} ₽ "
            f"(оборот {_fmt_dec_ru(trade_view.notional_rub)} ₽, "
            f"комиссия {_fmt_dec_ru(trade_view.commission_rub)} ₽)."
        ),
    ]
    if trade_view.stop_loss is not None:
        lines.append(f"- Стоп-лосс: {_fmt_dec_ru(trade_view.stop_loss)} ₽.")
    if trade_view.take_profit is not None:
        lines.append(f"- Тейк-профит: {_fmt_dec_ru(trade_view.take_profit)} ₽.")
    if trade_view.tags:
        lines.append(f"- Теги: {', '.join(trade_view.tags)}.")
    if trade_view.note.strip():
        lines.append(f"- Заметка трейдера: {trade_view.note.strip()}")

    lines.append("")
    lines.append("**Факторы оценки:**")
    for factor in factors:
        sign = f"+{factor.delta}" if factor.delta > 0 else str(factor.delta)
        lines.append(f"- **{factor.label}** ({sign}): {factor.detail}")

    lines.append("")
    lines.append("**На что обратить внимание при следующем разборе:**")
    bad_or_warn = [f for f in factors if f.status in {"bad", "warn"}]
    if bad_or_warn:
        for item in bad_or_warn[:3]:
            lines.append(f"- Зафиксировать правило для фактора «{item.label}»: {item.detail}")
    else:
        lines.append(
            "- Процесс сделки выглядит последовательным; сохраните критерии входа в плане."
        )

    lines.append("")
    lines.append(
        "> *Аналитическая заметка носит исключительно образовательный характер и не является "
        "индивидуальной инвестиционной рекомендацией (ИИР).*"
    )
    return "\n".join(lines)


def _build_llm_user_prompt(
    trade_view: JournalTradeView,
    score: int,
    factors: list[ReviewFactor],
) -> str:
    payload = {
        "trade_id": trade_view.trade_id,
        "ticker": trade_view.ticker,
        "side": trade_view.side.value,
        "lots": trade_view.lots,
        "quantity": trade_view.quantity,
        "price_rub": format(trade_view.price, "f"),
        "notional_rub": format(trade_view.notional_rub, "f"),
        "commission_rub": format(trade_view.commission_rub, "f"),
        "stop_loss_rub": format(trade_view.stop_loss, "f") if trade_view.stop_loss else None,
        "take_profit_rub": format(trade_view.take_profit, "f") if trade_view.take_profit else None,
        "risk_pct": format(trade_view.risk_pct, "f") if trade_view.risk_pct else None,
        "risk_reward_ratio": (
            format(trade_view.risk_reward_ratio, "f") if trade_view.risk_reward_ratio else None
        ),
        "tags": trade_view.tags,
        "note": trade_view.note,
        "discipline_score": score,
        "factors": [f.model_dump() for f in factors],
    }
    return (
        "Сделай краткий аналитический разбор следующей сделки в Markdown (без ИИР):\n"
        f"```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```"
    )


class JournalService:
    """Orchestrates AI Trade Journal entries, reviews, and Copilot feedback."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        model_hub: ModelHubProtocol | None = None,
        ml_service: MlDiagnosticsProtocol | None = None,
        llm_timeout_sec: float = 30.0,
        llm_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._model_hub = model_hub
        self._ml_service = ml_service
        self._llm_timeout_sec = llm_timeout_sec
        self._llm_transport = llm_transport

    def _load_diff_indexes(
        self,
        session: Session,
    ) -> tuple[dict[str, OrderDiffRecord], dict[tuple[str, str, int], list[OrderDiffRecord]]]:
        diffs = (
            session.execute(select(OrderDiffRecord).order_by(OrderDiffRecord.created_at.desc()))
            .scalars()
            .all()
        )
        by_id: dict[str, OrderDiffRecord] = {}
        by_key: dict[tuple[str, str, int], list[OrderDiffRecord]] = {}
        for diff in diffs:
            by_id[diff.id] = diff
            key = (diff.ticker.upper(), diff.side.upper(), diff.quantity)
            by_key.setdefault(key, []).append(diff)
        return by_id, by_key

    def list_entries(self, *, limit: int = 100) -> list[JournalTradeView]:
        """Return executed paper trades enriched with journal entries and OrderDiff metrics."""
        clamped = min(max(limit, 1), 500)
        with self._session_factory() as session:
            trades = (
                session.execute(
                    select(PaperTrade)
                    .order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc())
                    .limit(clamped)
                )
                .scalars()
                .all()
            )
            if not trades:
                return []
            trade_ids = [t.id for t in trades]
            journal_rows = (
                session.execute(select(JournalEntry).where(JournalEntry.trade_id.in_(trade_ids)))
                .scalars()
                .all()
            )
            journal_by_trade = {row.trade_id: row for row in journal_rows}
            diffs_by_id, diffs_by_key = self._load_diff_indexes(session)

            views: list[JournalTradeView] = []
            for trade in trades:
                journal = journal_by_trade.get(trade.id)
                diff = _match_order_diff(trade, journal, diffs_by_id, diffs_by_key)
                views.append(_build_trade_view(trade, journal, diff))
            return views

    def get_entry(self, trade_id: int) -> JournalTradeView:
        """Return a single enriched trade journal view."""
        with self._session_factory() as session:
            trade = session.get(PaperTrade, trade_id)
            if trade is None:
                raise TradeNotFoundError(f"Сделка #{trade_id} не найдена.")
            journal = session.execute(
                select(JournalEntry).where(JournalEntry.trade_id == trade_id)
            ).scalar_one_or_none()
            diffs_by_id, diffs_by_key = self._load_diff_indexes(session)
            diff = _match_order_diff(trade, journal, diffs_by_id, diffs_by_key)
            return _build_trade_view(trade, journal, diff)

    def upsert_entry(self, trade_id: int, req: JournalEntryUpsertRequest) -> JournalTradeView:
        """Create or update tags and note for a given paper trade."""
        tags = _normalize_tags(req.tags)
        note = req.note.strip()
        with self._session_factory() as session:
            trade = session.get(PaperTrade, trade_id)
            if trade is None:
                raise TradeNotFoundError(f"Сделка #{trade_id} не найдена.")

            entry = session.execute(
                select(JournalEntry).where(JournalEntry.trade_id == trade_id)
            ).scalar_one_or_none()
            now = utc_now()
            if entry is None:
                entry = JournalEntry(
                    trade_id=trade_id,
                    order_diff_id=req.order_diff_id,
                    tags_json=json.dumps(tags, ensure_ascii=False),
                    note=note,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            else:
                entry.tags_json = json.dumps(tags, ensure_ascii=False)
                entry.note = note
                if req.order_diff_id is not None:
                    entry.order_diff_id = req.order_diff_id
                entry.updated_at = now

            session.commit()
            session.refresh(entry)
            diffs_by_id, diffs_by_key = self._load_diff_indexes(session)
            diff = _match_order_diff(trade, entry, diffs_by_id, diffs_by_key)
            return _build_trade_view(trade, entry, diff)

    async def _try_llm_review(
        self,
        trade_view: JournalTradeView,
        score: int,
        factors: list[ReviewFactor],
    ) -> tuple[str, str] | None:
        if self._model_hub is None:
            return None
        try:
            target = self._model_hub.get_inference_target()
        except Exception as exc:  # noqa: BLE001
            logger.debug("ModelHub target lookup failed: %s", exc)
            return None
        if target is None:
            return None

        base_url = str(getattr(target, "base_url", "")).rstrip("/")
        model = str(getattr(target, "model", ""))
        provider = str(getattr(target, "provider", "llm"))
        api_key = getattr(target, "api_key", None)
        if not base_url or not model:
            return None

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": _REVIEW_SYSTEM_PROMPT_RU},
                {"role": "user", "content": _build_llm_user_prompt(trade_view, score, factors)},
            ],
            "temperature": 0.2,
        }

        try:
            client_kwargs: dict[str, Any] = {"timeout": self._llm_timeout_sec}
            if self._llm_transport is not None:
                client_kwargs["transport"] = self._llm_transport
            elif base_url.startswith("https://"):
                client_kwargs["verify"] = create_ssl_context()
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
            choice = (body.get("choices") or [{}])[0]
            content = str((choice.get("message") or {}).get("content") or "").strip()
            if not content:
                return None
            return redact_secrets(content), provider
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Journal AI review LLM call failed, using deterministic fallback: %s",
                exc,
            )
            return None

    async def generate_ai_review(self, trade_id: int) -> JournalAiReviewResponse:
        """Compute discipline score and generate/persist an educational AI trade review."""
        trade_view = self.get_entry(trade_id)
        score, factors = _evaluate_discipline(trade_view, ml_service=self._ml_service)

        llm_result = await self._try_llm_review(trade_view, score, factors)
        if llm_result is not None:
            review_markdown, provider = llm_result
        else:
            review_markdown = _render_deterministic_review(trade_view, score, factors)
            provider = "deterministic"

        now = utc_now()
        with self._session_factory() as session:
            entry = session.execute(
                select(JournalEntry).where(JournalEntry.trade_id == trade_id)
            ).scalar_one_or_none()
            if entry is None:
                entry = JournalEntry(
                    trade_id=trade_id,
                    order_diff_id=trade_view.order_diff_id,
                    tags_json="[]",
                    note="",
                    ai_review_markdown=review_markdown,
                    discipline_score=score,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            else:
                if entry.order_diff_id is None and trade_view.order_diff_id is not None:
                    entry.order_diff_id = trade_view.order_diff_id
                entry.ai_review_markdown = review_markdown
                entry.discipline_score = score
                entry.updated_at = now
            session.commit()
            session.refresh(entry)
            updated_at = _ensure_utc(entry.updated_at)

        return JournalAiReviewResponse(
            trade_id=trade_id,
            discipline_score=score,
            ai_review_markdown=review_markdown,
            provider=provider,
            factors=factors,
            updated_at=updated_at,
        )

    def upsert_feedback(
        self,
        message_id: str,
        req: CopilotFeedbackRequest,
    ) -> CopilotFeedbackView:
        """Create or update rating and optional corrected answer for a Copilot message."""
        corrected = req.corrected_answer.strip() if req.corrected_answer else None
        if corrected == "":
            corrected = None
        note = req.note.strip() if req.note else None
        if note == "":
            note = None

        with self._session_factory() as session:
            msg = session.get(CopilotMessage, message_id)
            if msg is None:
                raise CopilotMessageNotFoundError(f"Сообщение Copilot {message_id!r} не найдено.")

            row = session.execute(
                select(CopilotFeedback).where(CopilotFeedback.message_id == message_id)
            ).scalar_one_or_none()
            now = utc_now()
            if row is None:
                row = CopilotFeedback(
                    message_id=message_id,
                    rating=req.rating,
                    corrected_answer=corrected,
                    note=note,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.rating = req.rating
                row.corrected_answer = corrected
                row.note = note
                row.updated_at = now
            session.commit()
            session.refresh(row)
            return _feedback_to_view(row)

    def get_feedback(self, message_id: str) -> CopilotFeedbackView | None:
        """Return stored feedback for a Copilot message, if present."""
        with self._session_factory() as session:
            row = session.execute(
                select(CopilotFeedback).where(CopilotFeedback.message_id == message_id)
            ).scalar_one_or_none()
            return _feedback_to_view(row) if row is not None else None
