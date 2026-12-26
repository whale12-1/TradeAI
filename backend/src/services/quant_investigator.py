"""Stage 24C Iterative Quant Investigator Agent (read-only research loop).

Uses ``bots/search.py`` and ``bots/robustness.py`` without EVER modifying frozen
``runner.py``, ``evaluator.py``, or Portable Alpha parameters. Adopting a candidate
is strictly human-triggered and SHADOW-only via the existing guarded endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import UTC
from decimal import Decimal
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.bots.robustness import compute_deflated_sharpe_ratio
from src.bots.search import (
    BotSearchRequest,
    CandidateResult,
    SearchPreset,
    WalkForwardError,
    run_walk_forward_search,
)
from src.core.logging import redact_secrets
from src.db.bot_store import BotCandidateRecord, BotSearchRunRecord
from src.db.sqlite import QuantResearchRunRecord, utc_now
from src.domain.ai_widgets import (
    AiCitation,
    AiWidgetSpecV1,
    ComparisonTablePayload,
    DataTableColumn,
    DataTableRow,
)
from src.domain.models import ZERO, DecimalModel, Timeframe, q2
from src.domain.risk_engine import parse_strict_decimal

logger = logging.getLogger(__name__)

InvestigatorVerdict = Literal["SHADOW_CANDIDATE_FOUND", "WATCH_ONLY", "NO_ROBUST_EDGE"]


class QuantInvestigateRequest(DecimalModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1, max_length=300)
    tickers: list[str] = Field(default_factory=lambda: ["SBER", "GAZP"], min_length=1, max_length=6)
    timeframes: list[Literal["15m", "1h", "1d"]] = Field(default=["1h"], min_length=1, max_length=2)
    strategies: list[str] | None = Field(default=None, max_length=10)
    preset: SearchPreset = "conservative_shadow"
    commission_pct: Decimal = Decimal("0.05")
    max_iterations: int = Field(default=3, ge=1, le=3)
    max_trials_per_iter: int = Field(default=8, ge=2, le=24)
    min_atr_to_cost_ratio: Decimal | None = None

    @field_validator("commission_pct", "min_atr_to_cost_ratio", mode="before")
    @classmethod
    def _validate_dec(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))

    @field_validator("tickers")
    @classmethod
    def _normalize_tickers(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for t in value:
            clean = str(t).strip().upper()
            if clean and clean not in out:
                out.append(clean)
        if not out:
            raise ValueError("Требуется хотя бы один тикер.")
        return out


class QuantIterationTrace(DecimalModel):
    iteration: int
    hypothesis: str
    search_params: dict[str, Any] = Field(default_factory=dict)
    funnel_summary: dict[str, Any] = Field(default_factory=dict)
    bottleneck_code: str
    bottleneck_diagnosis: str
    best_strategy: str | None = None
    best_ticker: str | None = None
    best_timeframe: str | None = None
    oos_trades: int = 0
    oos_net_pnl_rub: Decimal | None = None
    oos_expectancy_r: Decimal | None = None
    fees_to_gross_pct: Decimal | None = None
    stress_2x_net_pnl_rub: Decimal | None = None
    daily_t_stat: Decimal | None = None
    dsr_prob: Decimal | None = None
    verdict: str = "NO_DATA"
    filter_reasons: list[str] = Field(default_factory=list)


class QuantComparisonRow(DecimalModel):
    iteration: int
    strategy: str
    ticker: str
    timeframe: str
    oos_trades: int
    oos_net_pnl_rub: Decimal
    oos_expectancy_r: Decimal
    stress_2x_net_pnl_rub: Decimal
    fees_to_gross_pct: Decimal | None = None
    max_dd_pct: Decimal
    verdict: str
    passes_filters: bool


class QuantResearchRunView(DecimalModel):
    run_id: str
    goal: str
    status: Literal["COMPLETED"] = "COMPLETED"
    verdict: InvestigatorVerdict
    iterations: list[QuantIterationTrace] = Field(default_factory=list)
    comparison_rows: list[QuantComparisonRow] = Field(default_factory=list)
    pinnable_widget: AiWidgetSpecV1
    adopt_shadow_candidate_id: str | None = None
    summary: str
    execution_blocked: Literal[True] = True
    created_at: str


def _diagnose_bottleneck(
    best: CandidateResult | None,
    funnel_summary: dict[str, Any],
) -> tuple[str, str]:
    if best is None:
        return (
            "NO_CANDIDATES",
            "Недостаточно истории или кандидатов для построения Walk-Forward фолдов.",
        )
    if best.cost_dominated or (
        best.oos_fees_to_gross_pct is not None and best.oos_fees_to_gross_pct > Decimal("80")
    ):
        return (
            "COST_DOMINATED",
            "Комиссии и проскальзывание съедают основную часть прибыли; "
            "следующая итерация повысит горизонт/таймфрейм или порог TP.",
        )
    raw_sig = int(funnel_summary.get("raw_signals_count", 0) or 0)
    exec_cnt = int(funnel_summary.get("executed_trades_count", 0) or 0)
    if raw_sig == 0 or best.oos_trades < 10:
        return (
            "LOW_OOS_SAMPLE",
            f"Малая выборка OOS ({best.oos_trades} сделок, raw={raw_sig}, exec={exec_cnt}); "
            "проверяем более широкую сессию и альтернативные стратегии.",
        )
    if best.fold_unstable:
        return (
            "FOLD_UNSTABLE",
            "Результат нестабилен между OOS-фолдами; тестируем режим main_only и фильтры.",
        )
    if not best.stress_2x_positive:
        return (
            "STRESS_2X_FAILED",
            "Стратегия не выдерживает 2× стресс-тест издержек; "
            "ищем более устойчивое соотношение R.",
        )
    if best.stat_insignificant or best.outlier_dependent:
        return (
            "STAT_INSIGNIFICANT",
            "Статистическая значимость OOS недостаточна (высокий риск переобучения).",
        )
    if best.verdict == "PROMOTED_SHADOW" and best.passes_filters:
        return (
            "ROBUST_EDGE",
            "Кандидат прошёл честные Walk-Forward, cost и Stress 2× гейты.",
        )
    return (
        "WATCH_ONLY",
        "Кандидат показывает потенциал, но не выполнил все строгие фильтры для SHADOW.",
    )


def _rank_best_candidate(candidates: list[CandidateResult]) -> CandidateResult | None:
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda c: (
            1 if c.verdict == "PROMOTED_SHADOW" and c.passes_filters else 0,
            1 if c.oos_trades > 0 else 0,
            c.composite_score,
        ),
    )


class QuantInvestigatorService:
    """Runs bounded iterative Walk-Forward research with honest bottleneck diagnosis."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        market_store: Any,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store

    def _candle_provider(self, ticker: str, tf: Timeframe, limit: int) -> list[Any]:
        try:
            return list(self._market_store.get_candles(ticker, tf, limit=limit) or [])
        except Exception as exc:  # noqa: BLE001
            logger.debug("QuantInvestigator candle read failed for %s/%s: %s", ticker, tf, exc)
            return []

    def _persist_shadow_candidate(
        self,
        run_id: str,
        req: QuantInvestigateRequest,
        candidate: CandidateResult,
    ) -> str:
        """Persist winning candidate into existing BotSearchRun/BotCandidate tables."""
        now = utc_now()
        search_run_id = f"qi-wf-{run_id}"
        with self._session_factory() as session:
            session.add(
                BotSearchRunRecord(
                    id=search_run_id,
                    status="COMPLETED",
                    request_json=req.model_dump_json(),
                    summary_json=json.dumps({"source": "quant_investigator"}, ensure_ascii=False),
                    filter_config_json="{}",
                    created_at=now,
                    completed_at=now,
                )
            )
            session.add(
                BotCandidateRecord(
                    id=candidate.candidate_id,
                    run_id=search_run_id,
                    ticker=candidate.ticker,
                    timeframe=candidate.timeframe.value,
                    strategy_id=candidate.params.strategy_id,
                    params_json=candidate.params.model_dump_json(),
                    verdict=candidate.verdict,
                    verdict_reason_ru=candidate.verdict_reason_ru,
                    composite_score=candidate.composite_score,
                    is_expectancy_r=candidate.is_expectancy_r,
                    oos_expectancy_r=candidate.oos_expectancy_r,
                    is_net_pnl_rub=candidate.is_net_pnl_rub,
                    oos_net_pnl_rub=candidate.oos_net_pnl_rub,
                    oos_fees_to_gross_pct=candidate.oos_fees_to_gross_pct,
                    oos_max_dd_pct=candidate.oos_max_dd_pct,
                    stability_pct=candidate.stability_pct,
                    cost_dominated=candidate.cost_dominated,
                    passes_filters=candidate.passes_filters,
                    filter_reasons_json=json.dumps(candidate.filter_reasons, ensure_ascii=False),
                    oos_distinct_days=candidate.oos_distinct_trading_days,
                    folds_positive_net=candidate.folds_positive_net,
                    oos_stress_2x_net_pnl_rub=candidate.stress_2x_net_pnl_rub,
                    funnel_json=candidate.oos_funnel.model_dump_json(),
                    folds_json=json.dumps(
                        [f.model_dump(mode="json") for f in candidate.folds], ensure_ascii=False
                    ),
                    adopted_bot_id=None,
                    created_at=now,
                )
            )
            session.commit()
        return candidate.candidate_id

    def _run_sync(self, req: QuantInvestigateRequest) -> QuantResearchRunView:
        now = utc_now()
        run_id = f"qrun-{uuid.uuid4().hex[:10]}"
        iterations: list[QuantIterationTrace] = []
        comparison_rows: list[QuantComparisonRow] = []

        tfs: list[Timeframe] = [Timeframe(tf) for tf in req.timeframes]
        session_filters: list[str] = ["main_only"]
        tp_options: list[Decimal] | None = None
        strategies = list(req.strategies) if req.strategies else None
        winning_candidate: CandidateResult | None = None
        any_watch = False

        for idx in range(1, req.max_iterations + 1):
            hypothesis = (
                "Базовый Walk-Forward скан по заданным инструментам и фильтрам."
                if idx == 1
                else f"Адаптация итерации {idx} по диагнозу узкого места предыдущего шага."
            )
            search_req = BotSearchRequest(
                tickers=req.tickers,
                timeframes=tfs,
                strategies=strategies,
                bars=2500,
                max_trials=req.max_trials_per_iter,
                folds=3,
                embargo_bars=20,
                min_train_bars=60,
                min_test_bars=30,
                commission_pct_options=[req.commission_pct],
                session_filters=session_filters,
                tp_atr_options=tp_options,
                preset=req.preset,
                seed=42 + idx,
            )

            best: CandidateResult | None = None
            funnel_dict: dict[str, Any] = {}
            dsr_prob: Decimal | None = None
            try:
                report = run_walk_forward_search(
                    search_req,
                    candle_provider=self._candle_provider,
                )
                funnel_dict = report.funnel_summary.model_dump(mode="json")
                best = _rank_best_candidate(report.candidates)
                for cand in report.candidates[:4]:
                    comparison_rows.append(
                        QuantComparisonRow(
                            iteration=idx,
                            strategy=cand.params.strategy_id,
                            ticker=cand.ticker,
                            timeframe=cand.timeframe.value,
                            oos_trades=cand.oos_trades,
                            oos_net_pnl_rub=q2(cand.oos_net_pnl_rub),
                            oos_expectancy_r=q2(cand.oos_expectancy_r or ZERO),
                            stress_2x_net_pnl_rub=q2(cand.stress_2x_net_pnl_rub),
                            fees_to_gross_pct=(
                                q2(cand.oos_fees_to_gross_pct)
                                if cand.oos_fees_to_gross_pct is not None
                                else None
                            ),
                            max_dd_pct=q2(cand.oos_max_dd_pct),
                            verdict=cand.verdict,
                            passes_filters=cand.passes_filters,
                        )
                    )
                if best is not None and best.folds:
                    fold_returns = [
                        (f.oos_net_pnl_rub / Decimal("1000000")) for f in best.folds if f.oos_trades
                    ]
                    if len(fold_returns) >= 2:
                        dsr_res = compute_deflated_sharpe_ratio(
                            fold_returns,
                            n_trials=max(1, report.trials_evaluated),
                        )
                        dsr_prob = dsr_res.dsr_prob
            except WalkForwardError as exc:
                logger.debug("WalkForwardError in iteration %s: %s", idx, exc)
                funnel_dict = {"error": redact_secrets(str(exc))}

            code, diagnosis = _diagnose_bottleneck(best, funnel_dict)
            iterations.append(
                QuantIterationTrace(
                    iteration=idx,
                    hypothesis=hypothesis,
                    search_params={
                        "timeframes": [t.value for t in tfs],
                        "session_filters": session_filters,
                        "max_trials": req.max_trials_per_iter,
                        "preset": req.preset,
                    },
                    funnel_summary=funnel_dict,
                    bottleneck_code=code,
                    bottleneck_diagnosis=diagnosis,
                    best_strategy=best.params.strategy_id if best else None,
                    best_ticker=best.ticker if best else None,
                    best_timeframe=best.timeframe.value if best else None,
                    oos_trades=best.oos_trades if best else 0,
                    oos_net_pnl_rub=q2(best.oos_net_pnl_rub) if best else None,
                    oos_expectancy_r=(
                        q2(best.oos_expectancy_r)
                        if best and best.oos_expectancy_r is not None
                        else None
                    ),
                    fees_to_gross_pct=(
                        q2(best.oos_fees_to_gross_pct)
                        if best and best.oos_fees_to_gross_pct is not None
                        else None
                    ),
                    stress_2x_net_pnl_rub=q2(best.stress_2x_net_pnl_rub) if best else None,
                    daily_t_stat=best.oos_t_stat if best else None,
                    dsr_prob=dsr_prob,
                    verdict=best.verdict if best else "NO_DATA",
                    filter_reasons=list(best.filter_reasons[:6]) if best else [],
                )
            )

            if best is not None:
                if (
                    best.verdict == "PROMOTED_SHADOW"
                    and best.passes_filters
                    and not best.cost_dominated
                    and best.stress_2x_positive
                ):
                    winning_candidate = best
                    break
                if best.verdict == "CANDIDATE_WATCH":
                    any_watch = True

            # Controlled adaptation for next iteration (NEVER weakens statistical OOS gates).
            if code == "COST_DOMINATED":
                tp_options = [Decimal("4.0"), Decimal("5.5")]
                if Timeframe.D1 not in tfs:
                    tfs = [Timeframe.D1]
            elif code == "LOW_OOS_SAMPLE":
                session_filters = ["all"]
            elif code == "FOLD_UNSTABLE":
                session_filters = ["main_only"]
                tp_options = [Decimal("3.0"), Decimal("4.5")]
            else:
                tp_options = [Decimal("3.5"), Decimal("5.0")]

        adopt_id: str | None = None
        if winning_candidate is not None:
            verdict: InvestigatorVerdict = "SHADOW_CANDIDATE_FOUND"
            try:
                adopt_id = self._persist_shadow_candidate(run_id, req, winning_candidate)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to persist SHADOW candidate %s: %s", run_id, exc)
                adopt_id = None
            summary = (
                f"Найден кандидат для SHADOW: {winning_candidate.params.strategy_id} "
                f"({winning_candidate.ticker} {winning_candidate.timeframe.value}). "
                "Автопродвижение отключено — требуется ручной клик «Сохранить в SHADOW»."
            )
        elif any_watch:
            verdict = "WATCH_ONLY"
            summary = (
                "Строгий SHADOW-кандидат не найден; есть варианты уровня WATCH для наблюдения."
            )
        else:
            verdict = "NO_ROBUST_EDGE"
            summary = (
                f"За {len(iterations)} итер. устойчивое статистическое преимущество "
                "под честными OOS/cost гейтами не подтверждено."
            )

        table_rows = [
            DataTableRow(
                row_id=f"r-{i}",
                cells={
                    "iteration": str(row.iteration),
                    "strategy": row.strategy,
                    "ticker": f"{row.ticker} {row.timeframe}",
                    "oos_trades": str(row.oos_trades),
                    "oos_net": str(row.oos_net_pnl_rub),
                    "stress_2x": str(row.stress_2x_net_pnl_rub),
                    "verdict": row.verdict,
                },
                tone=(
                    "positive"
                    if row.verdict == "PROMOTED_SHADOW"
                    else "warning"
                    if row.verdict == "CANDIDATE_WATCH"
                    else "neutral"
                ),
            )
            for i, row in enumerate(comparison_rows[:20])
        ]
        pinnable = AiWidgetSpecV1(
            widget_id=f"aiw-quant-{run_id}"[:64],
            title=f"Квант: {req.goal[:56]}",
            renderer="comparison_table",
            subtitle=f"Вердикт: {verdict} · {len(iterations)} итер.",
            updated_at_utc=now.isoformat(),
            source_citations=[
                AiCitation(
                    id="cit-qi-autopilot",
                    label="Автопилот · Боты",
                    widget_type="autopilot",
                    as_of_utc=now.isoformat(),
                )
            ],
            payload=ComparisonTablePayload(
                columns=[
                    DataTableColumn(key="iteration", label="Итер.", align="center", format="text"),
                    DataTableColumn(key="strategy", label="Стратегия", align="left", format="text"),
                    DataTableColumn(key="ticker", label="Инстр.", align="left", format="text"),
                    DataTableColumn(key="oos_trades", label="OOS", align="right", format="number"),
                    DataTableColumn(key="oos_net", label="Net ₽", align="right", format="rub"),
                    DataTableColumn(
                        key="stress_2x", label="Stress 2×", align="right", format="rub"
                    ),
                    DataTableColumn(key="verdict", label="Вердикт", align="center", format="text"),
                ],
                rows=table_rows,
            ).model_dump(mode="json"),
        )

        view = QuantResearchRunView(
            run_id=run_id,
            goal=req.goal,
            status="COMPLETED",
            verdict=verdict,
            iterations=iterations,
            comparison_rows=comparison_rows,
            pinnable_widget=pinnable,
            adopt_shadow_candidate_id=adopt_id,
            summary=summary,
            execution_blocked=True,
            created_at=now.astimezone(UTC).isoformat(),
        )
        with self._session_factory() as session:
            session.add(
                QuantResearchRunRecord(
                    id=run_id,
                    goal=req.goal[:300],
                    status="COMPLETED",
                    verdict=verdict,
                    iterations_count=len(iterations),
                    adopt_shadow_candidate_id=adopt_id,
                    payload_json=view.model_dump_json(),
                    created_at=now,
                )
            )
            session.commit()
        return view

    async def investigate(self, req: QuantInvestigateRequest) -> QuantResearchRunView:
        return await asyncio.to_thread(self._run_sync, req)

    def list_runs(self, *, limit: int = 30) -> list[QuantResearchRunView]:
        clamped = min(max(limit, 1), 100)
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(QuantResearchRunRecord)
                    .order_by(QuantResearchRunRecord.created_at.desc())
                    .limit(clamped)
                )
                .scalars()
                .all()
            )
            out: list[QuantResearchRunView] = []
            for row in rows:
                try:
                    out.append(QuantResearchRunView.model_validate_json(row.payload_json))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Skipping invalid quant run %s: %s", row.id, exc)
            return out

    def get_run(self, run_id: str) -> QuantResearchRunView | None:
        with self._session_factory() as session:
            row = session.get(QuantResearchRunRecord, run_id)
            if row is None:
                return None
            return QuantResearchRunView.model_validate_json(row.payload_json)
