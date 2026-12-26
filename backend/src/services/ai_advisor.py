"""Deterministic, read-only AI advisor with optional text-only LLM enrichment."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

from src.ai.llm_client import chat_once
from src.domain.instruments import get_instrument_spec
from src.domain.models import HUNDRED, ZERO, DecimalModel, OrderSide, Timeframe, q2
from src.domain.risk_engine import parse_strict_decimal
from src.services.journal_unified import UnifiedJournalResponse, UnifiedJournalTrade

AdvisorSource = Literal["deterministic", "llm"]
CoachVerdict = Literal["CLEAR", "CAUTION", "HIGH_RISK"]
JournalReviewSource = Literal["ALL", "MANUAL", "AUTOPILOT"]

_MSK = ZoneInfo("Europe/Moscow")
_NUMBER_RE = re.compile(r"(?<![\w])[-+]?\d+(?:[.,]\d+)?(?:/\d+)?%?")

logger = logging.getLogger(__name__)


class MarketStoreProtocol(Protocol):
    def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        limit: int = 500,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Any]: ...


class DataIssue(BaseModel):
    section: str
    reason: Literal["unavailable", "stale", "insufficient", "truncated"]


class PreTradeCoachRequest(DecimalModel):
    ticker: str = Field(min_length=1, max_length=32)
    side: OrderSide
    quantity: Decimal
    entry_price: Decimal | None = None
    stop_price: Decimal | None = None
    take_profit: Decimal | None = None
    workspace: str | None = Field(default=None, max_length=32)

    @field_validator("side", mode="before")
    @classmethod
    def normalize_side(cls, value: Any) -> str:
        return str(value).strip().lower()

    @field_validator("quantity", "entry_price", "stop_price", "take_profit", mode="before")
    @classmethod
    def validate_decimals(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("quantity")
    @classmethod
    def positive_quantity(cls, value: Decimal) -> Decimal:
        if value <= ZERO:
            raise ValueError("quantity must be positive")
        return value


class CoachWarning(BaseModel):
    code: Literal[
        "BOT_OVERLAP",
        "BOT_CONFLICT",
        "OVEREXTENDED_ENTRY",
        "TILT_GUARD",
        "IV_OR_BASIS_WARNING",
        "NO_STOP",
        "POOR_RR",
    ]
    message: str


class PreTradeCoachResponse(DecimalModel):
    verdict: CoachVerdict
    score: int = Field(ge=0, le=100)
    warnings: list[CoachWarning]
    summary: str
    source: AdvisorSource
    execution_blocked: Literal[True] = True
    as_of: datetime
    data_issues: list[DataIssue] = Field(default_factory=list)
    rule_checklist: list[str] = Field(default_factory=list)


class JournalReviewRequest(BaseModel):
    source: JournalReviewSource = "ALL"
    days: int = Field(default=30, ge=1, le=365)


class JournalMetrics(DecimalModel):
    closed_trades: int
    winrate: Decimal | None = None
    profit_factor: Decimal | None = None
    avg_r: Decimal | None = None
    net_pnl_rub: Decimal


class JournalTagBreakdown(DecimalModel):
    tag: str
    closed_trades: int
    net_pnl_rub: Decimal


class JournalReviewResponse(DecimalModel):
    comparison: dict[Literal["MANUAL", "AUTOPILOT"], JournalMetrics]
    tag_breakdown: list[JournalTagBreakdown]
    commission_drag_pct: Decimal | None = None
    max_loss_streak: int
    insights: list[str]
    action_items: list[str]
    summary: str
    source: AdvisorSource
    execution_blocked: Literal[True] = True
    as_of: datetime
    data_issues: list[DataIssue] = Field(default_factory=list)
    rule_checklist: list[str] = Field(default_factory=list)


class TerminalBrief(DecimalModel):
    mode: str
    account_id: str | None = None
    total_equity_rub: Decimal | None = None
    daily_pnl_rub: Decimal | None = None
    kill_switch_active: bool | None = None
    process_rss_mb: float | None = None


class AutopilotBrief(DecimalModel):
    active_bots_count: int
    allocation_mode: str
    target_annual_vol_pct: Decimal | None = None
    cash_overlay_enabled: bool


class ForwardTestBrief(DecimalModel):
    active_trading_days: int
    target_days: int = 20
    fill_rate_pct: Decimal | None = None
    avg_slippage_bps: Decimal | None = None
    e2c_filtered_count: int


class IvBrief(DecimalModel):
    underlying: str
    ts_utc: datetime | None = None
    atm_iv_pct: Decimal | None = None
    iv_regime: str


class BasisBrief(DecimalModel):
    perp_ticker: str
    spot_ticker: str
    ts_utc: datetime | None = None
    basis_pct: Decimal | None = None
    annualized_basis_pct: Decimal | None = None


class OfzBrief(BaseModel):
    secid: str
    short_name: str
    g_spread_bps: int


class ActiveAlertBrief(BaseModel):
    id: str
    ticker: str
    status: str


class TriggeredAlertBrief(DecimalModel):
    ticker: str
    triggered_at: datetime
    triggered_value: Decimal


class AlertsBrief(BaseModel):
    active: list[ActiveAlertBrief]
    triggered_24h: list[TriggeredAlertBrief]


class DailyBriefResponse(DecimalModel):
    terminal: TerminalBrief
    autopilot: AutopilotBrief | None = None
    forward_test: ForwardTestBrief | None = None
    iv_radar: list[IvBrief]
    basis_radar: list[BasisBrief]
    top_ofz: list[OfzBrief]
    gcurve_source: str | None = None
    gcurve_as_of: datetime | None = None
    alerts: AlertsBrief
    highlights: list[str]
    summary: str
    source: AdvisorSource
    execution_blocked: Literal[True] = True
    as_of: datetime
    data_issues: list[DataIssue] = Field(default_factory=list)
    rule_checklist: list[str] = Field(default_factory=list)


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None
    return result if result.is_finite() else None


def _metrics(items: list[UnifiedJournalTrade]) -> JournalMetrics:
    closed = [item for item in items if item.realized_pnl_rub is not None]
    pnls = [item.realized_pnl_rub for item in closed if item.realized_pnl_rub is not None]
    wins = [p for p in pnls if p > ZERO]
    losses = [p for p in pnls if p < ZERO]
    winrate = q2(Decimal(len(wins)) / Decimal(len(pnls)) * HUNDRED) if pnls else None
    gross_loss = abs(sum(losses, ZERO))
    gross_win = sum(wins, ZERO)
    pf = (
        q2(gross_win / gross_loss)
        if gross_loss > ZERO
        else Decimal("99.99")
        if gross_win > ZERO
        else None
    )
    r_values = [item.r_multiple for item in closed if item.r_multiple is not None]
    avg_r = q2(sum(r_values, ZERO) / Decimal(len(r_values))) if r_values else None
    return JournalMetrics(
        closed_trades=len(closed),
        winrate=winrate,
        profit_factor=pf,
        avg_r=avg_r,
        net_pnl_rub=q2(sum(pnls, ZERO)),
    )


class AiAdvisor:
    """Compute exact advisory facts without any order execution capability."""

    def __init__(
        self,
        *,
        market_store: MarketStoreProtocol,
        hub: Any,
        bot_runner: Any,
        journal_service: Any,
        options_iv_collector: Any,
        bonds_analytics_service: Any,
        alert_service: Any,
        hardware_service: Any,
        model_hub: Any | None = None,
        clock: Callable[[], datetime] | None = None,
        antitilt_enabled_provider: Callable[[], bool] | None = None,
        trader_rules_service: Any | None = None,
    ) -> None:
        self._market_store = market_store
        self._hub = hub
        self._bot_runner = bot_runner
        self._journal = journal_service
        self._iv = options_iv_collector
        self._bonds = bonds_analytics_service
        self._alerts = alert_service
        self._hardware = hardware_service
        self._model_hub = model_hub
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._antitilt_enabled_provider = antitilt_enabled_provider
        self._trader_rules = trader_rules_service

    def _antitilt_enabled(self) -> bool:
        """Resolve the master anti-tilt toggle; fail-safe to enabled on provider errors."""
        provider = self._antitilt_enabled_provider
        if provider is None:
            return True
        try:
            return bool(provider())
        except Exception as exc:  # noqa: BLE001 - advisory path must not crash
            logger.debug("Anti-tilt toggle unavailable: %s", type(exc).__name__)
            return True

    async def _enrich(self, summary: str, facts: dict[str, Any]) -> tuple[str, AdvisorSource]:
        result = await chat_once(
            self._model_hub,
            "Сделай одно короткое русское резюме только по JSON-фактам. "
            "Не добавляй метрики, числа или торговые действия.",
            json.dumps(facts, ensure_ascii=False, default=str),
            timeout=5.0,
            temperature=0.1,
        )
        if result is None:
            return summary, "deterministic"
        text = result[0].strip()
        if not text or len(text) > 500:
            return summary, "deterministic"
        allowed = set(_NUMBER_RE.findall(json.dumps(facts, ensure_ascii=False, default=str)))
        if any(token not in allowed for token in _NUMBER_RE.findall(text)):
            return summary, "deterministic"
        return text, "llm"

    async def pre_trade_coach(self, req: PreTradeCoachRequest) -> PreTradeCoachResponse:
        now = self._clock().astimezone(UTC)
        ticker = req.ticker.upper().strip()
        warnings: list[CoachWarning] = []
        issues: list[DataIssue] = []
        score = 0
        try:
            status = await asyncio.to_thread(self._bot_runner.get_autopilot_status)
            target_cluster = get_instrument_spec(ticker).risk_cluster
            overlap = False
            conflict = False
            for bot in status.get("bots", []):
                pos = bot.get("open_position")
                if bot.get("mode") not in {"PAPER", "SHADOW"} or not isinstance(pos, dict):
                    continue
                pos_ticker = str(pos.get("ticker") or (bot.get("tickers") or [""])[0]).upper()
                direction = str(pos.get("direction") or pos.get("side") or "LONG").upper()
                pos_side = "sell" if direction in {"SHORT", "SELL"} else "buy"
                if pos_ticker == ticker and pos_side != req.side.value:
                    conflict = True
                elif get_instrument_spec(pos_ticker).risk_cluster == target_cluster:
                    overlap = True
            if conflict:
                warnings.append(
                    CoachWarning(
                        code="BOT_CONFLICT",
                        message="Направление конфликтует с открытой позицией бота.",
                    )
                )
                score += 60
            elif overlap:
                warnings.append(
                    CoachWarning(
                        code="BOT_OVERLAP", message="Есть открытый риск бота в том же risk cluster."
                    )
                )
                score += 30
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="bots", reason="unavailable"))

        try:
            candles = await asyncio.to_thread(
                self._market_store.get_candles, ticker, Timeframe.D1, 40
            )
            if len(candles) < 21:
                issues.append(DataIssue(section="candles", reason="insufficient"))
            else:
                last = candles[-1]
                entry = req.entry_price or last.close
                ema20 = last.ema20
                trs: list[Decimal] = []
                for idx in range(max(1, len(candles) - 14), len(candles)):
                    bar, prev = candles[idx], candles[idx - 1]
                    trs.append(
                        max(
                            bar.high - bar.low,
                            abs(bar.high - prev.close),
                            abs(bar.low - prev.close),
                        )
                    )
                atr = sum(trs, ZERO) / Decimal(len(trs)) if trs else ZERO
                directional = (
                    entry - ema20
                    if req.side == OrderSide.BUY and ema20
                    else ema20 - entry
                    if ema20
                    else ZERO
                )
                if atr > ZERO and directional > Decimal("2.2") * atr:
                    warnings.append(
                        CoachWarning(
                            code="OVEREXTENDED_ENTRY",
                            message="Вход дальше 2,2 ATR от EMA20 по направлению сделки.",
                        )
                    )
                    score += 30
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="candles", reason="unavailable"))

        try:
            start_msk = now.astimezone(_MSK).replace(hour=0, minute=0, second=0, microsecond=0)
            journal: UnifiedJournalResponse = await asyncio.to_thread(
                self._journal.list_trades,
                source="MANUAL",
                limit=1000,
                since=start_msk.astimezone(UTC),
                until=now,
            )
            closed = [x for x in journal.items if x.realized_pnl_rub is not None]
            if (
                self._antitilt_enabled()
                and len(closed) >= 3
                and all((x.realized_pnl_rub or ZERO) < ZERO for x in closed[:3])
            ):
                warnings.append(
                    CoachWarning(
                        code="TILT_GUARD", message="Три последние ручные сделки сегодня убыточны."
                    )
                )
                score += 30
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="journal", reason="unavailable"))

        try:
            iv = await asyncio.to_thread(self._iv.get_iv_radar)
            panic = any(
                row.get("iv_regime") == "PANIC_IV"
                and str(row.get("underlying", "")).upper() in {ticker, ticker.rstrip("F")}
                for row in iv.get("underlyings", [])
            )
            basis = await asyncio.to_thread(self._bot_runner.get_basis_radar)
            contango = any(
                str(row.get("perp_ticker", "")).upper() == ticker
                and (_decimal((row.get("latest_live") or {}).get("annualized_basis_pct")) or ZERO)
                > Decimal("20")
                for row in basis.get("pairs", [])
            )
            if panic or (req.side == OrderSide.BUY and contango):
                warnings.append(
                    CoachWarning(
                        code="IV_OR_BASIS_WARNING",
                        message="Высокий IV или годовой контанго выше 20%.",
                    )
                )
                score += 30
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="iv_basis", reason="unavailable"))

        entry = req.entry_price
        stop = req.stop_price
        stop_valid = (
            entry is not None
            and stop is not None
            and (
                (req.side == OrderSide.BUY and stop < entry)
                or (req.side == OrderSide.SELL and stop > entry)
            )
        )
        if not stop_valid:
            warnings.append(
                CoachWarning(code="NO_STOP", message="Нет корректного защитного стопа.")
            )
            score += 60
        elif entry is not None and stop is not None and req.take_profit is not None:
            reward = (
                req.take_profit - entry if req.side == OrderSide.BUY else entry - req.take_profit
            )
            risk = abs(entry - stop)
            if reward <= ZERO or reward / risk < Decimal("1.5"):
                warnings.append(
                    CoachWarning(
                        code="POOR_RR",
                        message="Соотношение потенциальной прибыли к риску ниже 1,5.",
                    )
                )
                score += 30

        score = min(score, 100)
        verdict: CoachVerdict = (
            "HIGH_RISK" if score >= 60 else "CAUTION" if score >= 30 or issues else "CLEAR"
        )
        summary = (
            "Проверки пройдены без предупреждений."
            if not warnings
            else f"Обнаружено предупреждений: {len(warnings)}."
        )
        summary, source = await self._enrich(
            summary,
            {"verdict": verdict, "score": score, "warnings": [w.model_dump() for w in warnings]},
        )
        rule_checklist: list[str] = []
        if self._trader_rules is not None:
            try:
                rule_checklist = list(self._trader_rules.get_rules().checklist)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Trader rules checklist unavailable: %s", type(exc).__name__)
        return PreTradeCoachResponse(
            verdict=verdict,
            score=score,
            warnings=warnings,
            summary=summary,
            source=source,
            as_of=now,
            data_issues=issues,
            rule_checklist=rule_checklist,
        )

    async def journal_review(self, req: JournalReviewRequest) -> JournalReviewResponse:
        now = self._clock().astimezone(UTC)
        since = now - timedelta(days=req.days)
        response: UnifiedJournalResponse = await asyncio.to_thread(
            self._journal.list_trades,
            source=None if req.source == "ALL" else req.source,
            limit=1000,
            since=since,
            until=now,
        )
        all_items = response.items
        manual = [x for x in all_items if x.source == "MANUAL"]
        autopilot = [x for x in all_items if x.source == "AUTOPILOT"]
        selected = all_items
        tag_rows: list[JournalTagBreakdown] = []
        tags: dict[str, list[UnifiedJournalTrade]] = {}
        for item in selected:
            if item.realized_pnl_rub is None:
                continue
            for tag in dict.fromkeys(item.tags):
                tags.setdefault(tag, []).append(item)
        for tag, rows in tags.items():
            tag_rows.append(
                JournalTagBreakdown(
                    tag=tag,
                    closed_trades=len(rows),
                    net_pnl_rub=q2(sum((r.realized_pnl_rub or ZERO for r in rows), ZERO)),
                )
            )
        tag_rows.sort(key=lambda x: (x.net_pnl_rub, x.tag), reverse=True)
        closed = [x for x in selected if x.realized_pnl_rub is not None]
        commissions = sum((x.commission_rub for x in closed), ZERO)
        net = sum((x.realized_pnl_rub or ZERO for x in closed), ZERO)
        gross = net + commissions
        drag = q2(commissions / abs(gross) * HUNDRED) if gross != ZERO else None
        streak = current = 0
        for item in sorted(closed, key=lambda x: x.executed_at):
            current = current + 1 if (item.realized_pnl_rub or ZERO) < ZERO else 0
            streak = max(streak, current)
        comparison: dict[Literal["MANUAL", "AUTOPILOT"], JournalMetrics] = {
            "MANUAL": _metrics(manual),
            "AUTOPILOT": _metrics(autopilot),
        }
        if not closed:
            insights = ["За выбранный период нет закрытых сделок."]
            actions = ["Накопите выборку закрытых сделок перед изменением процесса."]
        else:
            leaders = sorted(comparison.items(), key=lambda row: row[1].net_pnl_rub, reverse=True)
            insights = [
                f"Лучший источник по net P&L: {leaders[0][0]}.",
                f"Максимальная серия убытков: {streak}.",
            ]
            if tag_rows:
                insights.append(f"Лучший тег: {tag_rows[0].tag}.")
            actions = [
                "Сохраняйте стоп и R для каждой сделки.",
                "Разберите убыточные теги и серии отдельно.",
            ]
        summary = (
            "Нет закрытых сделок для анализа."
            if not closed
            else f"Проанализировано закрытых сделок: {len(closed)}."
        )
        summary, source = await self._enrich(
            summary,
            {
                "comparison": {k: v.model_dump(mode="json") for k, v in comparison.items()},
                "max_loss_streak": streak,
                "tags": [x.model_dump(mode="json") for x in tag_rows[:5]],
            },
        )
        return JournalReviewResponse(
            comparison=comparison,
            tag_breakdown=tag_rows,
            commission_drag_pct=drag,
            max_loss_streak=streak,
            insights=insights[:3],
            action_items=actions[:3],
            summary=summary,
            source=source,
            as_of=now,
        )

    async def daily_brief(self) -> DailyBriefResponse:
        now = self._clock().astimezone(UTC)
        issues: list[DataIssue] = []
        terminal = TerminalBrief(
            mode=str(getattr(self._hub.active_mode, "value", self._hub.active_mode))
        )
        try:
            portfolio = await self._hub.get_portfolio()
            terminal.account_id = portfolio.account_id
            terminal.total_equity_rub = portfolio.total_equity_rub
            terminal.daily_pnl_rub = portfolio.daily_pnl_rub
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="portfolio", reason="unavailable"))
        try:
            terminal.kill_switch_active = await asyncio.to_thread(self._hub.is_trading_halted)
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="kill_switch", reason="unavailable"))
        try:
            terminal.process_rss_mb = self._hardware.get_cached_sync().process_rss_mb
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="hardware", reason="unavailable"))

        forward: ForwardTestBrief | None = None
        autopilot: AutopilotBrief | None = None
        iv_rows: list[IvBrief] = []
        basis_rows: list[BasisBrief] = []
        top_ofz: list[OfzBrief] = []
        gcurve_source: str | None = None
        gcurve_as_of: datetime | None = None
        active_alerts: list[ActiveAlertBrief] = []
        triggered: list[TriggeredAlertBrief] = []
        try:
            status = await asyncio.to_thread(self._bot_runner.get_autopilot_status)
            ft = status.get("forward_test")
            if isinstance(ft, dict):
                forward = ForwardTestBrief(
                    active_trading_days=int(ft.get("active_trading_days", 0)),
                    target_days=int(ft.get("target_days", 20)),
                    fill_rate_pct=_decimal(ft.get("fill_rate_pct")),
                    avg_slippage_bps=_decimal(ft.get("avg_slippage_bps")),
                    e2c_filtered_count=int(ft.get("e2c_filtered_count", 0)),
                )
            risk = status.get("portfolio_risk") or {}
            autopilot = AutopilotBrief(
                active_bots_count=int(status.get("active_bots_count", 0)),
                allocation_mode=str(risk.get("allocation_mode", "equal")),
                target_annual_vol_pct=_decimal(risk.get("target_annual_vol_pct")),
                cash_overlay_enabled=bool(risk.get("cash_overlay_enabled", False)),
            )
            basis = await asyncio.to_thread(self._bot_runner.get_basis_radar)
            for row in basis.get("pairs", []):
                latest = row.get("latest_live") or {}
                basis_rows.append(
                    BasisBrief(
                        perp_ticker=str(row.get("perp_ticker", "")),
                        spot_ticker=str(row.get("spot_ticker", "")),
                        ts_utc=latest.get("ts_utc"),
                        basis_pct=_decimal(latest.get("basis_pct")),
                        annualized_basis_pct=_decimal(latest.get("annualized_basis_pct")),
                    )
                )
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="autopilot", reason="unavailable"))
        try:
            iv = await asyncio.to_thread(self._iv.get_iv_radar)
            for row in iv.get("underlyings", []):
                latest = row.get("latest") or {}
                iv_rows.append(
                    IvBrief(
                        underlying=str(row.get("underlying", "")),
                        ts_utc=latest.get("ts_utc"),
                        atm_iv_pct=_decimal(latest.get("atm_iv_pct")),
                        iv_regime=str(row.get("iv_regime", "UNKNOWN")),
                    )
                )
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="iv_radar", reason="unavailable"))
        try:
            curve = await asyncio.to_thread(self._bonds.get_gcurve)
            gcurve_source, gcurve_as_of = curve.source, curve.as_of
            bonds = [b for b in curve.bonds if b.bond_type == "OFZ"]
            for bond in sorted(bonds, key=lambda b: (-b.g_spread_bps, b.secid))[:3]:
                top_ofz.append(
                    OfzBrief(
                        secid=bond.secid, short_name=bond.short_name, g_spread_bps=bond.g_spread_bps
                    )
                )
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="gcurve", reason="unavailable"))
        try:
            active = await asyncio.to_thread(self._alerts.list_alerts, status="ACTIVE")
            events = await asyncio.to_thread(
                self._alerts.list_events, limit=500, since=now - timedelta(hours=24)
            )
            active_alerts = [
                ActiveAlertBrief(id=x.id, ticker=x.ticker, status=x.status) for x in active
            ]
            triggered = [
                TriggeredAlertBrief(
                    ticker=x.ticker, triggered_at=x.triggered_at, triggered_value=x.trigger_value
                )
                for x in events
            ]
        except Exception:  # noqa: BLE001
            issues.append(DataIssue(section="alerts", reason="unavailable"))
        kill_label = (
            "ON"
            if terminal.kill_switch_active
            else "OFF"
            if terminal.kill_switch_active is False
            else "UNKNOWN"
        )
        highlights = [f"Kill Switch: {kill_label}."]
        if forward is not None:
            highlights.append(
                f"Forward test: {forward.active_trading_days}/{forward.target_days} дней."
            )
        if autopilot is not None:
            highlights.append(f"Активных ботов: {autopilot.active_bots_count}.")
        summary = "Детерминированный бриф терминала сформирован."
        summary, source = await self._enrich(
            summary,
            {
                "terminal": terminal.model_dump(mode="json"),
                "autopilot": autopilot.model_dump(mode="json") if autopilot else None,
                "forward_test": forward.model_dump(mode="json") if forward else None,
                "highlights": highlights,
            },
        )
        return DailyBriefResponse(
            terminal=terminal,
            autopilot=autopilot,
            forward_test=forward,
            iv_radar=iv_rows,
            basis_radar=basis_rows,
            top_ofz=top_ofz,
            gcurve_source=gcurve_source,
            gcurve_as_of=gcurve_as_of,
            alerts=AlertsBrief(active=active_alerts, triggered_24h=triggered),
            highlights=highlights,
            summary=summary,
            source=source,
            as_of=now,
            data_issues=issues,
        )
