"""Pure formatting, serialization, and empty-payload helpers for BotRunnerService.

Extracted from :mod:`src.bots.runner` in Stage 18A.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from src.bots.evaluator import ReplayOutcome
from src.bots.search import SearchBreakdowns, SearchFunnelSummary, SearchReport
from src.db.bot_store import (
    BotCandidateRecord,
    BotConfigRecord,
    BotDriftEventRecord,
    BotLiveSignalRecord,
    BotTradeRecord,
)
from src.domain.models import ZERO, q2


def _fmt_dec(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _pearson(x: list[Decimal], y: list[Decimal]) -> Decimal | None:
    """Pure Decimal Pearson correlation; returns ``None`` for degenerate series."""
    n = len(x)
    if n < 2 or len(y) != n:
        return None
    n_dec = Decimal(n)
    mean_x = sum(x, ZERO) / n_dec
    mean_y = sum(y, ZERO) / n_dec
    cov = sum(((a - mean_x) * (b - mean_y) for a, b in zip(x, y, strict=True)), ZERO)
    var_x = sum(((a - mean_x) * (a - mean_x) for a in x), ZERO)
    var_y = sum(((b - mean_y) * (b - mean_y) for b in y), ZERO)
    if var_x <= ZERO or var_y <= ZERO:
        return None
    return q2(cov / (var_x.sqrt() * var_y.sqrt()))


def _int_field(source: dict[str, Any], key: str, default: int = 0) -> int:
    """Read an integer counter from a JSON metric payload without raising."""
    value = source.get(key, default)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _funnel_payload(
    metrics: dict[str, Any] | None,
    *,
    strategy_id: str,
    ticker: str | None = None,
    timeframe: str | None = None,
) -> dict[str, Any]:
    """Normalize Stage 11.2 signal-funnel counters from a replay metrics payload."""
    source = metrics if isinstance(metrics, dict) else {}
    executed = _int_field(
        source,
        "executed_trades_count",
        _int_field(source, "trades_count"),
    )
    return {
        "strategy_id": strategy_id,
        "ticker": source.get("ticker", ticker),
        "timeframe": source.get("timeframe", timeframe),
        "raw_signals_count": _int_field(source, "raw_signals_count"),
        "blocked_by_session": _int_field(source, "blocked_by_session"),
        "blocked_by_spread_atr": _int_field(source, "blocked_by_spread_atr"),
        "blocked_by_news_shock": _int_field(source, "blocked_by_news_shock"),
        "blocked_by_ml_gate": _int_field(source, "blocked_by_ml_gate"),
        "blocked_by_risk_or_cooldown": _int_field(source, "blocked_by_risk_or_cooldown"),
        "executed_trades_count": executed,
    }


def _outcome_summary(outcome: ReplayOutcome) -> dict[str, Any]:
    """Serialize a replay outcome without the heavy per-trade arrays."""
    payload = outcome.model_dump(mode="json")
    for key in ("raw", "gated"):
        section = payload.get(key)
        if isinstance(section, dict):
            section.pop("trades", None)
    active = payload.get("gated") if isinstance(payload.get("gated"), dict) else payload.get("raw")
    payload["signal_funnel"] = _funnel_payload(
        active if isinstance(active, dict) else None,
        strategy_id=outcome.strategy_id,
        ticker=outcome.ticker,
        timeframe=outcome.timeframe.value,
    )
    return payload


def empty_funnel_summary() -> dict[str, Any]:
    return SearchFunnelSummary().model_dump(mode="json")


def empty_breakdowns() -> dict[str, Any]:
    return SearchBreakdowns().model_dump(mode="json")


def candidate_filter_reasons(row: BotCandidateRecord) -> list[str]:
    try:
        loaded = json.loads(row.filter_reasons_json or "[]")
    except ValueError:
        return []
    if isinstance(loaded, list):
        return [str(item) for item in loaded]
    return []


def candidate_funnels(row: BotCandidateRecord) -> dict[str, Any]:
    try:
        loaded = json.loads(row.funnel_json or "{}")
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def signal_record_to_payload(row: BotLiveSignalRecord) -> dict[str, Any]:
    return {
        "id": row.id,
        "dedup_key": row.dedup_key,
        "bot_id": row.bot_id,
        "strategy_id": row.strategy_id,
        "ticker": row.ticker,
        "timeframe": row.timeframe,
        "bar_ts": row.bar_ts,
        "direction": row.direction,
        "entry_price": _fmt_dec(row.entry_price),
        "stop_loss": _fmt_dec(row.stop_loss),
        "take_profit": _fmt_dec(row.take_profit),
        "atr": _fmt_dec(row.atr),
        "mode": row.mode,
        "reason": row.reason,
        "ml_score": _fmt_dec(row.ml_score),
        "regime_id": row.regime_id,
        "regime_label_ru": row.regime_label_ru,
        "execution_status": row.execution_status,
        "order_diff_id": row.order_diff_id,
        "broker_order_id": row.broker_order_id,
        "broker_stop_order_id": row.broker_stop_order_id,
        "execution_venue": row.execution_venue,
        "slippage_bps": _fmt_dec(row.slippage_bps),
        "created_at": row.created_at.isoformat(),
    }


def config_payload(row: BotConfigRecord | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "bot_id": row.bot_id,
        "candidate_id": row.candidate_id,
        "strategy_id": row.strategy_id,
        "ticker": row.ticker,
        "timeframe": row.timeframe,
        "tp_atr_mult": _fmt_dec(row.tp_atr_mult),
        "sl_atr_mult": _fmt_dec(row.sl_atr_mult),
        "time_exit_bars": row.time_exit_bars,
        "session_filter": row.session_filter,
        "rvol_min": _fmt_dec(row.rvol_min),
        "zscore_threshold": _fmt_dec(row.zscore_threshold),
        "commission_pct": _fmt_dec(row.commission_pct),
        "source": row.source,
        "adopted_at": row.adopted_at.isoformat(),
    }


def drift_event_payload(row: BotDriftEventRecord) -> dict[str, Any]:
    try:
        metrics = json.loads(row.metrics_json)
    except ValueError:
        metrics = {}
    return {
        "id": row.id,
        "bot_id": row.bot_id,
        "event_type": row.event_type,
        "severity": row.severity,
        "action": row.action,
        "previous_mode": row.previous_mode,
        "new_mode": row.new_mode,
        "reason_ru": row.reason_ru,
        "metrics": metrics if isinstance(metrics, dict) else {},
        "created_at": row.created_at.isoformat(),
    }


def trade_payload(row: BotTradeRecord) -> dict[str, Any]:
    total_costs = q2(row.commission_rub + row.slippage_cost_rub)
    return {
        "id": row.id,
        "run_id": row.run_id,
        "group_id": row.group_id,
        "bot_id": row.bot_id,
        "ticker": row.ticker,
        "timeframe": row.timeframe,
        "direction": row.direction,
        "is_gated": bool(row.is_gated),
        "entry_ts": row.entry_ts,
        "exit_ts": row.exit_ts,
        "entry_price": _fmt_dec(row.entry_price),
        "exit_price": _fmt_dec(row.exit_price),
        "lots": row.lots,
        "quantity": row.quantity,
        "exit_reason": row.exit_reason,
        "pnl_rub": _fmt_dec(row.pnl_rub),
        "pnl_r": _fmt_dec(row.pnl_r),
        "commission_rub": _fmt_dec(row.commission_rub),
        "slippage_cost_rub": _fmt_dec(row.slippage_cost_rub),
        "total_costs_rub": _fmt_dec(total_costs),
        "session": row.session,
        "entry_reason": row.entry_reason,
    }


def search_summary(report: SearchReport) -> dict[str, Any]:
    return {
        "run_id": report.run_id,
        "created_at": report.created_at,
        "tickers": report.tickers,
        "timeframes": report.timeframes,
        "folds_requested": report.folds_requested,
        "embargo_bars": report.embargo_bars,
        "trials_total": report.trials_total,
        "trials_evaluated": report.trials_evaluated,
        "trials_skipped": report.trials_skipped,
        "skipped_datasets": report.skipped_datasets,
        "promoted_shadow": report.promoted_shadow,
        "candidate_watch": report.candidate_watch,
        "rejected_overfit": report.rejected_overfit,
        "rejected_costs": report.rejected_costs,
        "cost_dominated_trials": report.cost_dominated_trials,
        "cost_dominated_pairs": report.cost_dominated_pairs,
        "oos_survivors": report.oos_survivors,
        "duration_ms": report.duration_ms,
        "preset": report.preset,
        "filter_config": report.filter_config.model_dump(mode="json"),
        "funnel_summary": report.funnel_summary.model_dump(mode="json"),
        "breakdowns": report.breakdowns.model_dump(mode="json"),
    }


def empty_search_run() -> dict[str, Any]:
    return {
        "has_data": False,
        "run_id": None,
        "status": None,
        "created_at": None,
        "request": None,
        "summary": None,
        "preset": None,
        "filter_config": None,
        "funnel_summary": empty_funnel_summary(),
        "breakdowns": empty_breakdowns(),
        "candidates": [],
        "trials": [],
        "total_trials": 0,
    }


def empty_analytics() -> dict[str, Any]:
    return {
        "has_data": False,
        "group_id": None,
        "ticker": None,
        "timeframe": None,
        "created_at": None,
        "initial_capital_rub": "0.00",
        "total_net_pnl_rub": "0.00",
        "total_gross_pnl_rub": "0.00",
        "total_costs_rub": "0.00",
        "total_fees_rub": "0.00",
        "total_slippage_rub": "0.00",
        "cost_share_pct": None,
        "cost_flag": "OK",
        "combined_max_dd_pct": "0.00",
        "combined_max_dd_rub": "0.00",
        "combined_end_equity_rub": "0.00",
        "combined_equity_curve": [],
        "bots": [],
        "correlation": {"bot_ids": [], "bot_names": [], "dates": [], "matrix": []},
    }
