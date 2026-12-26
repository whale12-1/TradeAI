"""Stage 24B Playbooks (/skills): built-in & custom multi-tool deterministic AI workflows."""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.db.sqlite import AiPlaybookRecord, utc_now
from src.domain.ai_widgets import (
    AiCitation,
    AiWidgetSpecV1,
    AttachedWidgetContext,
    BriefCardPayload,
    ComparisonTablePayload,
    DataTableColumn,
    DataTablePayload,
    DataTableRow,
    KpiGridItem,
    KpiGridPayload,
)
from src.domain.workspace_layout import WorkspaceLayoutValidationError, reject_forbidden_keys
from src.services.ai_operator import AiActionArtifact, AiOperatorProposeRequest

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-zа-яё0-9][a-zа-яё0-9_-]{0,62}$", re.IGNORECASE)


def normalize_playbook_slug(raw: str) -> str:
    slug = raw.strip().lstrip("/").lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(
            "Slug плейбука может содержать только буквы, цифры, '-' и '_' (до 63 символов)."
        )
    return slug


class AiPlaybookUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    prompt_template: str = Field(min_length=1, max_length=2000)
    tools: list[str] = Field(default_factory=list, max_length=16)

    @field_validator("slug")
    @classmethod
    def _clean_slug(cls, value: str) -> str:
        return normalize_playbook_slug(value)


class AiPlaybookView(BaseModel):
    slug: str
    title: str
    description: str
    prompt_template: str
    tools: list[str] = Field(default_factory=list)
    is_builtin: bool = False
    created_at: str
    updated_at: str


class PlaybookRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_ticker: str = Field(default="SBER", max_length=32)
    timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1d"
    attached_widgets: list[AttachedWidgetContext] = Field(default_factory=list)


class PlaybookRunResponse(BaseModel):
    slug: str
    title: str
    markdown: str
    citations: list[AiCitation] = Field(default_factory=list)
    artifacts: list[AiActionArtifact] = Field(default_factory=list)
    pinnable_widget: AiWidgetSpecV1 | None = None
    execution_blocked: Literal[True] = True
    provider: str = "deterministic"
    as_of_utc: str


BUILTIN_PLAYBOOKS: tuple[dict[str, Any], ...] = (
    {
        "slug": "утро",
        "title": "Утренний брифинг",
        "description": "Daily Brief + News Radar + IV Radar + Basis Radar + открытые позиции",
        "prompt_template": "Собери утренний брифинг по рынку, новостям, IV/базису и портфелю.",
        "tools": ["daily_brief", "news_radar", "iv_radar", "basis_radar", "portfolio"],
    },
    {
        "slug": "разбор-дня",
        "title": "Разбор дня",
        "description": "KPI журнала сделок, сравнение manual vs autopilot и основные утечки P&L",
        "prompt_template": "Разбери сделки за сессию: KPI, manual vs autopilot, ошибки и комиссии.",
        "tools": ["journal_review", "unified_journal"],
    },
    {
        "slug": "скринер",
        "title": "Скан скринера",
        "description": "Топ ликвидных бумаг + проверенный формульный фильтр для скринера",
        "prompt_template": "Отфильтруй скринер по ликвидным бумагам с повышенным RVOL.",
        "tools": ["screener", "ai_operator"],
    },
    {
        "slug": "квант",
        "title": "Квант-сводка",
        "description": "Сводка по ботам, Drift Guard и последним кандидатам Walk-Forward",
        "prompt_template": "Покажи сводку по ботам, Drift Guard и кандидатам Walk-Forward.",
        "tools": ["bots_tournament", "walk_forward_latest"],
    },
    {
        "slug": "тактика",
        "title": "Тактика (1–3 мес · Анти-слив)",
        "description": (
            "Ближайший режим MOEX/FORTS, дисциплина E2C, LQDT-защита и тактические SHADOW-боты"
        ),
        "prompt_template": (
            "Покажи тактический режим рынка на ближайшие 1–3 месяца, E2C и статус "
            "анти-слив SHADOW-ботов."
        ),
        "tools": ["bots_tournament", "daily_brief"],
    },
    {
        "slug": "альфа",
        "title": "Структурная альфа и граница капитала",
        "description": (
            "Сравнение 4 структурных рукавов (ОФЗ/ВДО, Perp Carry, Cross-Asset, "
            "ROPD опционы) и Capital-Efficiency Frontier против 100% LQDT"
        ),
        "prompt_template": (
            "Покажи структурную альфу по рукавам ОФЗ/ВДО, перп-кэрри, FX_G10/сырьё, "
            "опционам ROPD и границу эффективности капитала."
        ),
        "tools": ["bots_tournament", "daily_brief"],
    },
)


class AiPlaybookService:
    """Manages built-in and custom AI Playbooks (`/skills`) with deterministic execution."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        ai_advisor: Any | None = None,
        news_radar: Any | None = None,
        market_hub: Any | None = None,
        screener_service: Any | None = None,
        operator_service: Any | None = None,
        unified_journal_service: Any | None = None,
        bot_runner: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._ai_advisor = ai_advisor
        self._news_radar = news_radar
        self._hub = market_hub
        self._screener = screener_service
        self._operator = operator_service
        self._journal = unified_journal_service
        self._bot_runner = bot_runner

    def ensure_builtins(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            for item in BUILTIN_PLAYBOOKS:
                if session.get(AiPlaybookRecord, item["slug"]) is None:
                    session.add(
                        AiPlaybookRecord(
                            slug=item["slug"],
                            title=item["title"],
                            description=item["description"],
                            prompt_template=item["prompt_template"],
                            tools_json=json.dumps(item["tools"], ensure_ascii=False),
                            is_builtin=True,
                            created_at=now,
                            updated_at=now,
                        )
                    )
            session.commit()

    def _to_view(self, row: AiPlaybookRecord) -> AiPlaybookView:
        tools: list[str] = []
        try:
            raw = json.loads(row.tools_json) if row.tools_json else []
            if isinstance(raw, list):
                tools = [str(x) for x in raw]
        except Exception:  # noqa: BLE001
            tools = []
        return AiPlaybookView(
            slug=row.slug,
            title=row.title,
            description=row.description,
            prompt_template=row.prompt_template,
            tools=tools,
            is_builtin=bool(row.is_builtin),
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
        )

    def list_playbooks(self) -> list[AiPlaybookView]:
        self.ensure_builtins()
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(AiPlaybookRecord).order_by(
                        AiPlaybookRecord.is_builtin.desc(), AiPlaybookRecord.slug
                    )
                )
                .scalars()
                .all()
            )
            return [self._to_view(r) for r in rows]

    def get_playbook(self, slug: str) -> AiPlaybookView | None:
        self.ensure_builtins()
        clean = normalize_playbook_slug(slug)
        with self._session_factory() as session:
            row = session.get(AiPlaybookRecord, clean)
            return self._to_view(row) if row is not None else None

    def upsert_playbook(self, payload: AiPlaybookUpsert) -> AiPlaybookView:
        try:
            reject_forbidden_keys(payload.model_dump(mode="json"), path="playbook")
        except WorkspaceLayoutValidationError as exc:
            raise ValueError(str(exc)) from exc

        now = utc_now()
        with self._session_factory() as session:
            row = session.get(AiPlaybookRecord, payload.slug)
            if row is None:
                row = AiPlaybookRecord(
                    slug=payload.slug,
                    title=payload.title,
                    description=payload.description,
                    prompt_template=payload.prompt_template,
                    tools_json=json.dumps(payload.tools, ensure_ascii=False),
                    is_builtin=False,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.title = payload.title
                row.description = payload.description
                row.prompt_template = payload.prompt_template
                row.tools_json = json.dumps(payload.tools, ensure_ascii=False)
                row.updated_at = now
            session.commit()
            return self._to_view(row)

    def delete_playbook(self, slug: str) -> bool:
        clean = normalize_playbook_slug(slug)
        with self._session_factory() as session:
            row = session.get(AiPlaybookRecord, clean)
            if row is None:
                return False
            if row.is_builtin:
                raise ValueError("Встроенный плейбук нельзя удалить.")
            session.delete(row)
            session.commit()
            return True

    def get_skills_catalog(self) -> list[dict[str, str]]:
        """Return lightweight skill catalog metadata for dynamic single-skill matching."""
        return [
            {"slug": pb.slug, "title": pb.title, "description": pb.description}
            for pb in self.list_playbooks()
        ]

    def match_skill_for_prompt(self, prompt: str) -> AiPlaybookView | None:
        """Auto-match at most ONE relevant skill when the user did not specify `/slug`."""
        text = (prompt or "").strip()
        if not text or text.startswith("/"):
            return None
        low = text.lower()
        curated_patterns: dict[str, tuple[str, ...]] = {
            "утро": (
                "утренний брифинг",
                "утреннюю сводку",
                "перед сессией",
                "план на утро",
                "что перед открытием",
                "сводка рынка",
            ),
            "разбор-дня": (
                "разбор дня",
                "итоги дня",
                "итоги сессии",
                "дисциплин",
                "ошибки сделок",
            ),
            "скринер": (
                "скан скринера",
                "топ ликвидн",
                "обзор скринера",
                "покажи лидеров оборота",
            ),
            "квант": (
                "квант-сводк",
                "сводка по ботам",
                "кандидаты walk-forward",
                "drift guard",
            ),
            "тактика": (
                "тактик",
                "режим рынка",
                "анти-слив",
                "ближайшие 1-3 месяца",
                "ближайшие 1–3 месяца",
            ),
            "альфа": (
                "структурная альфа",
                "структурн",
                "граница капитала",
                "эффективность капитала",
                "альфа",
                "вдо",
            ),
        }
        playbooks = self.list_playbooks()
        by_slug = {pb.slug: pb for pb in playbooks}
        for slug, cues in curated_patterns.items():
            if slug in by_slug and any(cue in low for cue in cues):
                return by_slug[slug]

        prompt_tokens = {tok for tok in re.findall(r"[a-zа-яё0-9]{4,}", low)}
        if not prompt_tokens:
            return None
        best_pb: AiPlaybookView | None = None
        best_score = 0
        for pb in playbooks:
            if pb.is_builtin:
                continue
            hay = f"{pb.slug} {pb.title} {pb.description}".lower()
            hay_tokens = {tok for tok in re.findall(r"[a-zа-яё0-9]{4,}", hay)}
            overlap = len(prompt_tokens & hay_tokens)
            if overlap >= 2 and overlap > best_score:
                best_score = overlap
                best_pb = pb
        return best_pb

    async def run_playbook(
        self,
        slug: str,
        *,
        active_ticker: str = "SBER",
        timeframe: Literal["1m", "5m", "15m", "1h", "1d"] = "1d",
        attached_widgets: list[AttachedWidgetContext] | None = None,
    ) -> PlaybookRunResponse:
        pb = self.get_playbook(slug)
        if pb is None:
            raise KeyError(slug)

        now = utc_now()
        as_of = now.isoformat()
        citations: list[AiCitation] = []
        artifacts: list[AiActionArtifact] = []
        pinnable: AiWidgetSpecV1 | None = None
        lines: list[str] = [f"**Плейбук `/{pb.slug}` — {pb.title}**"]

        if pb.slug == "утро":
            bullets: list[str] = []
            tags: list[str] = ["morning_brief"]
            tone: Literal["positive", "negative", "warning", "accent", "neutral"] = "neutral"
            if self._ai_advisor is not None:
                brief = await self._ai_advisor.daily_brief()
                lines.append(f"- {brief.summary}")
                for h in brief.highlights[:5]:
                    lines.append(f"- {h}")
                    bullets.append(h)
                if brief.terminal.total_equity_rub is not None:
                    lines.append(f"- Капитал: **{brief.terminal.total_equity_rub} ₽**")
                    bullets.append(f"Капитал: {brief.terminal.total_equity_rub} ₽")
                if brief.terminal.kill_switch_active:
                    tone = "warning"
                tags.append(brief.terminal.mode)
                citations.append(
                    AiCitation(
                        id="cit-morning-portfolio",
                        label="Портфель",
                        widget_type="portfolio",
                        as_of_utc=as_of,
                    )
                )
                if brief.iv_radar:
                    citations.append(
                        AiCitation(
                            id="cit-morning-options",
                            label="Options · IV Radar",
                            widget_type="options",
                            as_of_utc=as_of,
                        )
                    )
                if brief.top_ofz:
                    citations.append(
                        AiCitation(
                            id="cit-morning-bonds",
                            label="Облигации · G-Curve",
                            widget_type="bonds",
                            as_of_utc=as_of,
                        )
                    )
            if self._news_radar is not None:
                try:
                    news = self._news_radar.list_news(limit=5)
                    if news:
                        lines.append("")
                        lines.append("**News Radar (последние события):**")
                        for n in news[:4]:
                            title_txt = str(getattr(n, "title", ""))[:90]
                            lines.append(f"- {title_txt}")
                    citations.append(
                        AiCitation(
                            id="cit-morning-news",
                            label="News Radar",
                            widget_type="news",
                            as_of_utc=as_of,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Morning playbook news error: %s", exc)
            if self._hub is not None:
                citations.append(
                    AiCitation(
                        id=f"cit-morning-dom-{active_ticker}",
                        label=f"DOM Pro · {active_ticker}",
                        widget_type="dom_pro",
                        ticker=active_ticker,
                        as_of_utc=as_of,
                    )
                )
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-morning-{uuid.uuid4().hex[:8]}",
                title="Утренний брифинг",
                renderer="brief_card",
                subtitle=f"Обновлено: {as_of[:16].replace('T', ' ')} UTC",
                updated_at_utc=as_of,
                source_citations=citations[:6],
                payload=BriefCardPayload(
                    headline="Сводка терминала MOEX перед сессией",
                    bullets=bullets[:8] or ["Данные терминала проверены."],
                    tags=tags[:4],
                    status_tone=tone,
                ).model_dump(mode="json"),
                refresh_descriptor={"kind": "daily_brief"},
            )

        elif pb.slug == "разбор-дня":
            kpi_items: list[KpiGridItem] = []
            if self._journal is not None:
                journal = self._journal.list_trades(limit=100)
                s = journal.summary
                lines.extend(
                    [
                        f"- Всего сделок: **{s.total_trades}** (закрытых: {s.closed_trades})",
                        f"- Winrate: **{s.winrate_pct if s.winrate_pct is not None else '—'}%**",
                        f"- Profit Factor: "
                        f"**{s.profit_factor if s.profit_factor is not None else '—'}**",
                        f"- Реализ. P&L: **{s.realized_pnl_rub} ₽**",
                        f"- Комиссии: **{s.total_commission_rub} ₽**",
                    ]
                )
                kpi_items = [
                    KpiGridItem(label="Сделок", value=str(s.total_trades), tone="neutral"),
                    KpiGridItem(
                        label="Winrate",
                        value=str(s.winrate_pct) if s.winrate_pct is not None else None,
                        unit="%",
                        tone="neutral",
                    ),
                    KpiGridItem(
                        label="Profit Factor",
                        value=str(s.profit_factor) if s.profit_factor is not None else None,
                        tone="neutral",
                    ),
                    KpiGridItem(
                        label="Реализ. P&L",
                        value=str(s.realized_pnl_rub),
                        unit="₽",
                        tone="positive" if s.realized_pnl_rub >= 0 else "negative",
                    ),
                ]
            citations.append(
                AiCitation(
                    id="cit-journal-review",
                    label="Журнал сделок",
                    widget_type="journal",
                    as_of_utc=as_of,
                )
            )
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-journal-{uuid.uuid4().hex[:8]}",
                title="KPI журнала сделок",
                renderer="kpi_grid",
                subtitle="Manual + Autopilot (read-only)",
                updated_at_utc=as_of,
                source_citations=citations,
                payload=KpiGridPayload(items=kpi_items).model_dump(mode="json"),
                refresh_descriptor={"kind": "journal_summary"},
            )

        elif pb.slug == "скринер":
            table_rows: list[DataTableRow] = []
            if self._screener is not None:
                rows, total_count, _counts = await self._screener.get_screener_page(
                    asset_class="all",
                    preset="all",
                    sort_by="turnover_rub",
                    sort_dir="desc",
                    limit=8,
                    offset=0,
                )
                lines.append(f"- Проверено инструментов: **{total_count}**, топ по обороту:")
                for r in rows[:6]:
                    lines.append(
                        f"  - **{r.ticker}**: цена `{r.last_price or '—'}`, "
                        f"изм. `{r.change_pct or '—'}%`, RVOL `{r.rvol or '—'}`"
                    )
                    table_rows.append(
                        DataTableRow(
                            row_id=r.ticker,
                            cells={
                                "ticker": r.ticker,
                                "last_price": str(r.last_price)
                                if r.last_price is not None
                                else None,
                                "change_pct": str(r.change_pct)
                                if r.change_pct is not None
                                else None,
                                "rvol": str(r.rvol) if r.rvol is not None else None,
                            },
                        )
                    )
            if self._operator is not None:
                prop = await self._operator.propose(
                    AiOperatorProposeRequest(
                        prompt="Отфильтруй скринер по rvol >= 1.5",
                        active_ticker=active_ticker,
                        timeframe=timeframe,
                    )
                )
                artifacts.extend(prop.artifacts)
            citations.append(
                AiCitation(
                    id="cit-screener-scan",
                    label="Скринер",
                    widget_type="screener",
                    as_of_utc=as_of,
                )
            )
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-screener-{uuid.uuid4().hex[:8]}",
                title="Топ скринера по обороту",
                renderer="data_table",
                subtitle="MOEX live snapshot (read-only)",
                updated_at_utc=as_of,
                source_citations=citations,
                payload=DataTablePayload(
                    columns=[
                        DataTableColumn(key="ticker", label="Тикер", align="left", format="text"),
                        DataTableColumn(
                            key="last_price", label="Цена", align="right", format="price"
                        ),
                        DataTableColumn(
                            key="change_pct", label="Изм. %", align="right", format="percent"
                        ),
                        DataTableColumn(key="rvol", label="RVOL", align="right", format="number"),
                    ],
                    rows=table_rows,
                ).model_dump(mode="json"),
                refresh_descriptor={"kind": "screener_top"},
            )

        elif pb.slug == "квант":
            bots_count = 0
            active_count = 0
            if self._bot_runner is not None:
                tournament = self._bot_runner.get_tournament()
                bots = tournament.get("bots") or []
                bots_count = len(bots)
                active_count = sum(1 for b in bots if b.get("mode") in ("SHADOW", "PAPER"))
                lines.append(f"- Ботов в турнире: **{bots_count}**, активных: **{active_count}**")
                latest = self._bot_runner.latest_search_run()
                if latest and isinstance(latest, dict):
                    cands = latest.get("candidates") or []
                    lines.append(f"- Последний Walk-Forward запуск: кандидатов **{len(cands)}**")
            citations.append(
                AiCitation(
                    id="cit-quant-autopilot",
                    label="Автопилот · Боты",
                    widget_type="autopilot",
                    as_of_utc=as_of,
                )
            )
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-quant-{uuid.uuid4().hex[:8]}",
                title="Квант-сводка",
                renderer="kpi_grid",
                subtitle="Read-only мониторинг",
                updated_at_utc=as_of,
                source_citations=citations,
                payload=KpiGridPayload(
                    items=[
                        KpiGridItem(label="Ботов всего", value=str(bots_count), tone="neutral"),
                        KpiGridItem(label="Активных", value=str(active_count), tone="accent"),
                    ]
                ).model_dump(mode="json"),
                refresh_descriptor={"kind": "quant_summary"},
            )

        elif pb.slug == "тактика":
            tact_total = 0
            tact_shadow = 0
            shadow_all = 0
            drift_paused_or_frozen = 0
            if self._bot_runner is not None:
                try:
                    tournament = self._bot_runner.get_tournament()
                    bots = tournament.get("bots") or []
                    for b in bots:
                        bid = str(b.get("bot_id") or b.get("id") or "")
                        mode = str(b.get("mode") or "")
                        if mode == "SHADOW":
                            shadow_all += 1
                        if mode in ("PAUSED", "FROZEN"):
                            drift_paused_or_frozen += 1
                        if bid.startswith("tact_"):
                            tact_total += 1
                            if mode == "SHADOW":
                                tact_shadow += 1
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Tactical playbook tournament error: %s", exc)
            if self._ai_advisor is not None:
                try:
                    brief = await self._ai_advisor.daily_brief()
                    if brief.terminal.total_equity_rub is not None:
                        lines.append(
                            f"- Текущий капитал терминала: **{brief.terminal.total_equity_rub} ₽**"
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Tactical playbook daily brief error: %s", exc)
            lines.extend(
                [
                    f"- Тактические боты (`tact_*`): **{tact_total}** "
                    f"(в SHADOW: **{tact_shadow}**)",
                    f"- Всего ботов в SHADOW: **{shadow_all}** | "
                    f"PAUSED/FROZEN (Drift Guard): **{drift_paused_or_frozen}**",
                    "- Дисциплина `E2C`: **15m** полностью `COST_DOMINATED` (не торговать); "
                    "**1h EOD-flat** убыточен во всех 18/18 прогонах; предпочтительны **1d** "
                    "срочные фьючерсы `0 б.п./день` и строгие `E2C >= 4.0`.",
                    "- Анти-слив: риск на сделку **`<= 0.35%`**, heat **`<= 3.50%`**, "
                    "кластер **`<= 1.50%`**, дневной стоп **`1.50%`** (3 убытка -> PAUSED, "
                    "DD `>= 5.00%` -> FROZEN).",
                    "- Базовая защита капитала: **`LQDT`** (~`14.6%` годовых на 30д); "
                    "тактический рукав остаётся строго в **`SHADOW`** (`DSR(222)=0.6289`).",
                ]
            )
            citations.extend(
                [
                    AiCitation(
                        id="cit-tact-autopilot",
                        label="Автопилот · SHADOW",
                        widget_type="autopilot",
                        as_of_utc=as_of,
                    ),
                    AiCitation(
                        id="cit-tact-screener",
                        label="Скринер · E2C",
                        widget_type="screener",
                        as_of_utc=as_of,
                    ),
                    AiCitation(
                        id="cit-tact-bonds",
                        label="Облигации · LQDT/ОФЗ",
                        widget_type="bonds",
                        as_of_utc=as_of,
                    ),
                ]
            )
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-tactical-{uuid.uuid4().hex[:8]}",
                title="Тактика (1–3 мес · Анти-слив)",
                renderer="kpi_grid",
                subtitle="Read-only · SHADOW мониторинг",
                updated_at_utc=as_of,
                source_citations=citations,
                payload=KpiGridPayload(
                    items=[
                        KpiGridItem(label="tact_* ботов", value=str(tact_total), tone="accent"),
                        KpiGridItem(label="tact_* SHADOW", value=str(tact_shadow), tone="positive"),
                        KpiGridItem(
                            label="PAUSED/FROZEN",
                            value=str(drift_paused_or_frozen),
                            tone="warning" if drift_paused_or_frozen > 0 else "neutral",
                        ),
                        KpiGridItem(
                            label="Макс. риск/сделка", value="0.35", unit="%", tone="neutral"
                        ),
                        KpiGridItem(
                            label="Портф. heat cap", value="3.50", unit="%", tone="neutral"
                        ),
                        KpiGridItem(label="Кластер cap", value="1.50", unit="%", tone="neutral"),
                    ]
                ).model_dump(mode="json"),
                refresh_descriptor={"kind": "quant_summary"},
            )

        elif pb.slug == "альфа":
            struct_total = 0
            struct_shadow = 0
            tact_total = 0
            pa_total = 0
            if self._bot_runner is not None:
                try:
                    tournament = self._bot_runner.get_tournament()
                    for b in tournament.get("bots") or []:
                        bid = str(b.get("bot_id") or b.get("id") or "")
                        mode = str(b.get("mode") or "")
                        if bid.startswith("struct_"):
                            struct_total += 1
                            if mode == "SHADOW":
                                struct_shadow += 1
                        elif bid.startswith("tact_"):
                            tact_total += 1
                        elif bid.startswith("pa_"):
                            pa_total += 1
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Alpha playbook tournament error: %s", exc)
            if self._ai_advisor is not None:
                try:
                    brief = await self._ai_advisor.daily_brief()
                    if brief.terminal.total_equity_rub is not None:
                        lines.append(
                            f"- Текущий капитал терминала: **{brief.terminal.total_equity_rub} ₽**"
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Alpha playbook daily brief error: %s", exc)
            lines.extend(
                [
                    f"- Боты: `struct_*` **{struct_total}** (SHADOW: **{struct_shadow}**) | "
                    f"`tact_*`: **{tact_total}** | `pa_*`: **{pa_total}**",
                    "- **ОФЗ / ВДО (`spot_cash`, без двойного `LQDT`):** эталон `100% LQDT` = "
                    "**17.98%** (`15.96%` после НДФЛ). `H01` ОФЗ-ротация: **15.21%** "
                    "(`13.46%` post-НДФЛ, DD `4.02%`); `H04` ВДО-щит: **14.65%** "
                    "(`12.96%` post-НДФЛ, дефолт `-60%` на 8% -> **11.49%**, DD `0.66%`).",
                    "- **Perp Short-Carry (`RFUD`):** единственная выжившая новая нога "
                    "**`H07`**: `N=199`, Net `+96 761.79 ₽`, S2x `+16 118.30 ₽`, "
                    "365д S2x `+30 477.31 ₽`, фандинг **`-59%`** vs база, DD `6.98%`, "
                    "`r(PA4)=0.41` (**SHADOW**).",
                    "- **Cross-Asset / Нео / Сырьё (`H10..H13`):** все 4 честно **REJECTED** "
                    "(`COST_DOMINATED`, `STRESS2X_NEG`).",
                    "- **Опционы `ROPD` (`execution_blocked=True`, `H14..H18`):** IV-фильтр "
                    "режет Sharpe (`1.37 -> 1.13`), а все `Black-76` спреды/коллары "
                    "убыточны на `Stress 2×`.",
                    "- **Граница капитала (оптимум `MARGIN_SAFE`):** **`Buf=20%`, `VT=12%`, "
                    "`risk=0.65%`** -> Total **16.16%**, S2x **13.82%**, DD **4.72%**, "
                    "`DSR(18)=0.9068`, `HR_p99=+4.81%`. Буфер `10%` — **`MARGIN_UNSAFE`**.",
                ]
            )
            citations.extend(
                [
                    AiCitation(
                        id="cit-alpha-autopilot",
                        label="Автопилот · Структура SHADOW",
                        widget_type="autopilot",
                        as_of_utc=as_of,
                    ),
                    AiCitation(
                        id="cit-alpha-bonds",
                        label="Облигации · ОФЗ/ВДО/ZCYC",
                        widget_type="bonds",
                        as_of_utc=as_of,
                    ),
                    AiCitation(
                        id="cit-alpha-options",
                        label="Опционы · ROPD IV (RO)",
                        widget_type="options",
                        as_of_utc=as_of,
                    ),
                    AiCitation(
                        id="cit-alpha-screener",
                        label="Скринер · FORTS/Ликвидность",
                        widget_type="screener",
                        as_of_utc=as_of,
                    ),
                ]
            )
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-alpha-{uuid.uuid4().hex[:8]}",
                title="Структурная альфа и граница капитала",
                renderer="comparison_table",
                subtitle="Stage 27 · 18 гипотез · read-only",
                updated_at_utc=as_of,
                source_citations=citations,
                payload=ComparisonTablePayload(
                    highlight_key="status",
                    columns=[
                        DataTableColumn(key="sleeve", label="Рукав", align="left", format="text"),
                        DataTableColumn(
                            key="metric", label="Доходность / S2x", align="right", format="text"
                        ),
                        DataTableColumn(key="dd", label="Max DD", align="right", format="text"),
                        DataTableColumn(
                            key="status", label="Вердикт", align="center", format="text"
                        ),
                    ],
                    rows=[
                        DataTableRow(
                            row_id="ofz_h01",
                            cells={
                                "sleeve": "OFZ H01 (vs LQDT 17.98%)",
                                "metric": "15.21% / S2x 13.77%",
                                "dd": "4.02%",
                                "status": "BELOW_LQDT",
                            },
                            tone="neutral",
                        ),
                        DataTableRow(
                            row_id="vdo_h04",
                            cells={
                                "sleeve": "VDO H04 (def60=11.49%)",
                                "metric": "14.65% / S2x 12.03%",
                                "dd": "0.66%",
                                "status": "BELOW_LQDT",
                            },
                            tone="neutral",
                        ),
                        DataTableRow(
                            row_id="perp_h07",
                            cells={
                                "sleeve": "Perp Short-Carry H07",
                                "metric": "+96.8k / S2x +16.1k",
                                "dd": "6.98%",
                                "status": "SHADOW",
                            },
                            tone="positive",
                        ),
                        DataTableRow(
                            row_id="xasset",
                            cells={
                                "sleeve": "FX_G10 / Comm / Neo",
                                "metric": "S2x -28.9k..-142.9k",
                                "dd": "2.66-9.35%",
                                "status": "REJECTED",
                            },
                            tone="negative",
                        ),
                        DataTableRow(
                            row_id="options",
                            cells={
                                "sleeve": "ROPD Options (RO)",
                                "metric": "S2x all neg",
                                "dd": "1.98-70.01%",
                                "status": "BLOCKED",
                            },
                            tone="warning",
                        ),
                        DataTableRow(
                            row_id="frontier_opt",
                            cells={
                                "sleeve": "Frontier Buf20 VT12",
                                "metric": "16.16% / S2x 13.82%",
                                "dd": "4.72%",
                                "status": "MARGIN_SAFE",
                            },
                            tone="accent",
                        ),
                    ],
                ).model_dump(mode="json"),
                refresh_descriptor={"kind": "quant_summary"},
            )

        else:
            lines.append(pb.prompt_template)
            if self._operator is not None:
                intent = self._operator.detect_operator_intent(pb.prompt_template)
                if intent is not None:
                    prop = await self._operator.propose(
                        AiOperatorProposeRequest(
                            prompt=pb.prompt_template,
                            active_ticker=active_ticker,
                            timeframe=timeframe,
                        )
                    )
                    artifacts.extend(prop.artifacts)
            pinnable = AiWidgetSpecV1(
                widget_id=f"aiw-pb-{uuid.uuid4().hex[:8]}",
                title=pb.title[:80],
                renderer="brief_card",
                subtitle=f"Плейбук /{pb.slug}",
                updated_at_utc=as_of,
                source_citations=citations,
                payload=BriefCardPayload(
                    headline=pb.title[:160],
                    bullets=[pb.description[:120] or pb.prompt_template[:120]],
                    tags=[pb.slug],
                    status_tone="accent",
                ).model_dump(mode="json"),
            )

        if attached_widgets:
            for w in attached_widgets:
                citations.append(
                    AiCitation(
                        id=f"cit-att-{w.instance_id}"[:64],
                        label=w.title[:80],
                        widget_type=w.widget_type,
                        ticker=w.ticker,
                        as_of_utc=as_of,
                    )
                )

        lines.append("")
        lines.append("_AI-to-Money: плейбук работает в режиме read-only и не отправляет заявки._")
        return PlaybookRunResponse(
            slug=pb.slug,
            title=pb.title,
            markdown="\n".join(lines),
            citations=citations,
            artifacts=artifacts,
            pinnable_widget=pinnable,
            execution_blocked=True,
            provider="deterministic",
            as_of_utc=as_of,
        )
