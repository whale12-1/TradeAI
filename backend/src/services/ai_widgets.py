"""Stage 24B persistent declarative AI widget CRUD and read-only refresh service."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.db.sqlite import AiWidgetRecord, utc_now
from src.domain.ai_widgets import (
    AiCitation,
    AiWidgetSpecV1,
    BriefCardPayload,
    DataTableColumn,
    DataTablePayload,
    DataTableRow,
    KpiGridItem,
    KpiGridPayload,
)

logger = logging.getLogger(__name__)


class AiWidgetPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=80)
    subtitle: str | None = Field(default=None, max_length=160)
    payload: dict[str, Any] | None = None
    refresh_descriptor: dict[str, str] | None = None


class AiWidgetService:
    """Stores and refreshes strictly read-only declarative AI widgets in SQLite."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        ai_advisor: Any | None = None,
        screener_service: Any | None = None,
        unified_journal_service: Any | None = None,
        bot_runner: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._ai_advisor = ai_advisor
        self._screener = screener_service
        self._journal = unified_journal_service
        self._bot_runner = bot_runner

    def _row_to_spec(self, row: AiWidgetRecord) -> AiWidgetSpecV1:
        raw = json.loads(row.spec_json)
        if not isinstance(raw, dict):
            raise ValueError(f"Corrupted ai_widget spec for {row.id}")
        raw.setdefault("widget_id", row.id)
        raw.setdefault("title", row.title)
        raw.setdefault("renderer", row.renderer)
        raw.setdefault("subtitle", row.subtitle)
        raw.setdefault("updated_at_utc", row.updated_at.isoformat())
        if row.refresh_config_json:
            try:
                rc = json.loads(row.refresh_config_json)
                if isinstance(rc, dict):
                    raw["refresh_descriptor"] = rc
            except Exception:  # noqa: BLE001
                pass
        return AiWidgetSpecV1.model_validate(raw)

    def list_widgets(self) -> list[AiWidgetSpecV1]:
        with self._session_factory() as session:
            rows = (
                session.execute(select(AiWidgetRecord).order_by(AiWidgetRecord.updated_at.desc()))
                .scalars()
                .all()
            )
            out: list[AiWidgetSpecV1] = []
            for row in rows:
                try:
                    out.append(self._row_to_spec(row))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Skipping invalid ai_widget %s: %s", row.id, exc)
            return out

    def get_widget(self, widget_id: str) -> AiWidgetSpecV1 | None:
        with self._session_factory() as session:
            row = session.get(AiWidgetRecord, widget_id)
            if row is None:
                return None
            return self._row_to_spec(row)

    def create_widget(self, spec: AiWidgetSpecV1) -> AiWidgetSpecV1:
        now = utc_now()
        clean_id = (spec.widget_id or "").strip() or f"aiw-{uuid.uuid4().hex[:10]}"
        if len(clean_id) > 64:
            clean_id = f"aiw-{uuid.uuid4().hex[:10]}"
        normalized = spec.model_copy(
            update={"widget_id": clean_id, "updated_at_utc": now.isoformat()}
        )
        # Re-validate after ID/timestamp normalization
        normalized = AiWidgetSpecV1.model_validate(normalized.model_dump(mode="json"))

        with self._session_factory() as session:
            existing = session.get(AiWidgetRecord, normalized.widget_id)
            if existing is None:
                existing = AiWidgetRecord(
                    id=normalized.widget_id,
                    title=normalized.title,
                    renderer=normalized.renderer,
                    subtitle=normalized.subtitle,
                    spec_json=normalized.model_dump_json(),
                    refresh_config_json=(
                        json.dumps(normalized.refresh_descriptor, ensure_ascii=False)
                        if normalized.refresh_descriptor is not None
                        else None
                    ),
                    created_at=now,
                    updated_at=now,
                )
                session.add(existing)
            else:
                existing.title = normalized.title
                existing.renderer = normalized.renderer
                existing.subtitle = normalized.subtitle
                existing.spec_json = normalized.model_dump_json()
                existing.refresh_config_json = (
                    json.dumps(normalized.refresh_descriptor, ensure_ascii=False)
                    if normalized.refresh_descriptor is not None
                    else None
                )
                existing.updated_at = now
            session.commit()
        return normalized

    def update_widget(self, widget_id: str, patch: AiWidgetPatchRequest) -> AiWidgetSpecV1 | None:
        with self._session_factory() as session:
            row = session.get(AiWidgetRecord, widget_id)
            if row is None:
                return None
            current = self._row_to_spec(row)
            now = utc_now()
            updates: dict[str, Any] = {"updated_at_utc": now.isoformat()}
            if patch.title is not None:
                updates["title"] = patch.title
            if patch.subtitle is not None:
                updates["subtitle"] = patch.subtitle
            if patch.payload is not None:
                updates["payload"] = patch.payload
            if patch.refresh_descriptor is not None:
                updates["refresh_descriptor"] = patch.refresh_descriptor
            updated = AiWidgetSpecV1.model_validate(
                current.model_copy(update=updates).model_dump(mode="json")
            )
            row.title = updated.title
            row.subtitle = updated.subtitle
            row.spec_json = updated.model_dump_json()
            row.refresh_config_json = (
                json.dumps(updated.refresh_descriptor, ensure_ascii=False)
                if updated.refresh_descriptor is not None
                else None
            )
            row.updated_at = now
            session.commit()
            return updated

    def delete_widget(self, widget_id: str) -> bool:
        with self._session_factory() as session:
            row = session.get(AiWidgetRecord, widget_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    async def refresh_widget(self, widget_id: str) -> AiWidgetSpecV1 | None:
        """Refresh a widget from its safe read-only refresh descriptor if configured."""
        current = self.get_widget(widget_id)
        if current is None:
            return None
        desc = current.refresh_descriptor
        if not desc:
            return current
        kind = desc.get("kind", "")
        now = utc_now()
        new_payload: dict[str, Any] | None = None
        citations = list(current.source_citations)

        if kind == "daily_brief" and self._ai_advisor is not None:
            brief = await self._ai_advisor.daily_brief()
            if current.renderer == "brief_card":
                bullets = list(brief.highlights[:8])
                if brief.terminal.total_equity_rub is not None:
                    bullets.append(f"Капитал: {brief.terminal.total_equity_rub} ₽")
                new_payload = BriefCardPayload(
                    headline=brief.summary[:160],
                    bullets=bullets,
                    tags=[brief.terminal.mode, brief.source],
                    status_tone="warning" if brief.terminal.kill_switch_active else "positive",
                ).model_dump(mode="json")
            elif current.renderer == "kpi_grid":
                new_payload = KpiGridPayload(
                    items=[
                        KpiGridItem(
                            label="Капитал",
                            value=(
                                str(brief.terminal.total_equity_rub)
                                if brief.terminal.total_equity_rub is not None
                                else None
                            ),
                            unit="₽",
                            tone="neutral",
                        ),
                        KpiGridItem(
                            label="Дневной P&L",
                            value=(
                                str(brief.terminal.daily_pnl_rub)
                                if brief.terminal.daily_pnl_rub is not None
                                else None
                            ),
                            unit="₽",
                            tone="neutral",
                        ),
                        KpiGridItem(
                            label="Kill Switch",
                            value="ВКЛ" if brief.terminal.kill_switch_active else "ВЫКЛ",
                            tone="negative" if brief.terminal.kill_switch_active else "positive",
                        ),
                    ]
                ).model_dump(mode="json")
            citations = [
                AiCitation(
                    id="cit-portfolio-brief",
                    label="Портфель",
                    widget_type="portfolio",
                    as_of_utc=now.isoformat(),
                )
            ]

        elif kind in ("screener_top", "screener_filter") and self._screener is not None:
            filter_expr = desc.get("filter_expr") or None
            rows, _total, _counts = await self._screener.get_screener_page(
                asset_class="all",
                preset="all",
                sort_by="turnover_rub",
                sort_dir="desc",
                filter_expr=filter_expr,
                limit=8,
                offset=0,
            )
            table_rows = [
                DataTableRow(
                    row_id=r.ticker,
                    cells={
                        "ticker": r.ticker,
                        "last_price": str(r.last_price) if r.last_price is not None else None,
                        "change_pct": str(r.change_pct) if r.change_pct is not None else None,
                        "rvol": str(r.rvol) if r.rvol is not None else None,
                    },
                    tone=None,
                )
                for r in rows[:8]
            ]
            new_payload = DataTablePayload(
                columns=[
                    DataTableColumn(key="ticker", label="Тикер", align="left", format="text"),
                    DataTableColumn(key="last_price", label="Цена", align="right", format="price"),
                    DataTableColumn(
                        key="change_pct", label="Изм. %", align="right", format="percent"
                    ),
                    DataTableColumn(key="rvol", label="RVOL", align="right", format="number"),
                ],
                rows=table_rows,
            ).model_dump(mode="json")

        elif kind == "journal_summary" and self._journal is not None:
            journal = self._journal.list_trades(limit=50)
            s = journal.summary
            new_payload = KpiGridPayload(
                items=[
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
            ).model_dump(mode="json")

        elif kind == "quant_summary" and self._bot_runner is not None:
            tournament = self._bot_runner.get_tournament()
            bots = tournament.get("bots") or []
            new_payload = KpiGridPayload(
                items=[
                    KpiGridItem(label="Ботов", value=str(len(bots)), tone="neutral"),
                    KpiGridItem(
                        label="Активных",
                        value=str(sum(1 for b in bots if b.get("mode") in ("SHADOW", "PAPER"))),
                        tone="accent",
                    ),
                ]
            ).model_dump(mode="json")

        if new_payload is None:
            return current

        refreshed = current.model_copy(
            update={
                "payload": new_payload,
                "source_citations": citations,
                "updated_at_utc": now.isoformat(),
            }
        )
        return self.create_widget(refreshed)
