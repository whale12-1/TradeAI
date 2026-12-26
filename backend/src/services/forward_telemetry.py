"""Read-only Forward-Test vs Model Telemetry service (Stage 28B).

Reads existing SQLite tables (``bot_states``, ``bot_configs``, ``bot_trades``,
``bot_drift_events``, ``broker_transactions``, ``perpetual_basis_snapshots``)
without ever touching frozen ``bots/runner.py`` or ``bots/evaluator.py``.
All financial math is strict Python ``Decimal``; missing observations return ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.bot_store import (
    BotConfigRecord,
    BotDriftEventRecord,
    BotStateRecord,
    BotTradeRecord,
    PerpetualBasisSnapshotRecord,
)
from src.db.sqlite import BrokerTransactionRecord, utc_now
from src.domain.models import HUNDRED, ZERO, q2

_BASE_EQUITY_RUB = Decimal("1000000.00")
_DAYS_365 = Decimal("365")
_TWO = Decimal("2")
_DD_WARN_RATIO = Decimal("0.75")
_SLIP_DRIFT_RATIO = Decimal("1.50")
_MIN_CORRIDOR_TRADES = 5
_MIN_READY_DAYS = 14
_MIN_READY_TRADES = 15


@dataclass(frozen=True)
class SleeveBaseline:
    sleeve_id: str
    label_ru: str
    prefixes: tuple[str, ...]
    expected_annual_return_pct: Decimal
    corridor_30d_p5: Decimal
    corridor_30d_p50: Decimal
    corridor_30d_p95: Decimal
    corridor_90d_p5: Decimal
    corridor_90d_p50: Decimal
    corridor_90d_p95: Decimal
    max_dd_ceiling_pct: Decimal
    modeled_slippage_bps: Decimal
    modeled_long_funding_bps_day: Decimal
    target_mode: str


SLEEVE_BASELINES: tuple[SleeveBaseline, ...] = (
    SleeveBaseline(
        sleeve_id="portable_alpha",
        label_ru="Portable Alpha (Stage 17G)",
        prefixes=("pa_",),
        expected_annual_return_pct=Decimal("17.40"),
        corridor_30d_p5=Decimal("-2.80"),
        corridor_30d_p50=Decimal("1.35"),
        corridor_30d_p95=Decimal("5.60"),
        corridor_90d_p5=Decimal("-3.50"),
        corridor_90d_p50=Decimal("4.10"),
        corridor_90d_p95=Decimal("12.20"),
        max_dd_ceiling_pct=Decimal("13.92"),
        modeled_slippage_bps=Decimal("4.00"),
        modeled_long_funding_bps_day=Decimal("5.00"),
        target_mode="PAPER/SHADOW",
    ),
    SleeveBaseline(
        sleeve_id="tactical_near_term",
        label_ru="Тактика (Stage 26, анти-слив)",
        prefixes=("tact_", "tac_"),
        expected_annual_return_pct=Decimal("14.17"),
        corridor_30d_p5=Decimal("-1.80"),
        corridor_30d_p50=Decimal("1.10"),
        corridor_30d_p95=Decimal("3.90"),
        corridor_90d_p5=Decimal("-2.60"),
        corridor_90d_p50=Decimal("3.40"),
        corridor_90d_p95=Decimal("9.50"),
        max_dd_ceiling_pct=Decimal("6.06"),
        modeled_slippage_bps=Decimal("4.00"),
        modeled_long_funding_bps_day=Decimal("5.00"),
        target_mode="SHADOW",
    ),
    SleeveBaseline(
        sleeve_id="structural_alpha",
        label_ru="Структура H07 (Stage 27)",
        prefixes=("struct_",),
        expected_annual_return_pct=Decimal("16.16"),
        corridor_30d_p5=Decimal("-2.40"),
        corridor_30d_p50=Decimal("1.25"),
        corridor_30d_p95=Decimal("4.90"),
        corridor_90d_p5=Decimal("-3.20"),
        corridor_90d_p50=Decimal("3.80"),
        corridor_90d_p95=Decimal("11.40"),
        max_dd_ceiling_pct=Decimal("6.98"),
        modeled_slippage_bps=Decimal("4.00"),
        modeled_long_funding_bps_day=Decimal("5.00"),
        target_mode="SHADOW",
    ),
)


def _fmt_dec(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == ZERO:
        return "0"
    return format(value, "f")


def _decimal_median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return q2(ordered[mid])
    return q2((ordered[mid - 1] + ordered[mid]) / _TWO)


def _compute_realized_max_dd_pct(pnls: list[Decimal], base_equity: Decimal) -> Decimal | None:
    if not pnls or base_equity <= ZERO:
        return None
    equity = base_equity
    peak = base_equity
    worst_dd = ZERO
    for pnl in pnls:
        equity += pnl
        if equity > peak:
            peak = equity
        if peak > ZERO:
            dd = (peak - equity) / peak * HUNDRED
            if dd > worst_dd:
                worst_dd = dd
    return q2(worst_dd)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def classify_corridor_status(
    *,
    observed_trades_count: int,
    realized_return_pct: Decimal | None,
    realized_max_dd_pct: Decimal | None,
    observed_median_slippage_bps: Decimal | None,
    baseline: SleeveBaseline,
) -> str:
    """Classify forward-test health strictly from exact ``Decimal`` thresholds."""
    if observed_trades_count < _MIN_CORRIDOR_TRADES:
        return "INSUFFICIENT_SAMPLE"
    if realized_return_pct is not None and realized_return_pct < baseline.corridor_30d_p5:
        return "OUT_OF_CORRIDOR"
    if (
        realized_max_dd_pct is not None
        and realized_max_dd_pct >= baseline.max_dd_ceiling_pct * _DD_WARN_RATIO
    ):
        return "DD_WARNING"
    if (
        observed_median_slippage_bps is not None
        and observed_median_slippage_bps > baseline.modeled_slippage_bps * _SLIP_DRIFT_RATIO
    ):
        return "SLIPPAGE_DRIFT"
    return "ON_TRACK"


class ForwardTestTelemetryService:
    """Strictly read-only comparator of live forward-test metrics vs published model baselines."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get_forward_telemetry(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        with self._session_factory() as session:
            bot_states = list(session.execute(select(BotStateRecord)).scalars().all())
            bot_configs = {
                cfg.bot_id: cfg for cfg in session.execute(select(BotConfigRecord)).scalars().all()
            }
            trades = list(
                session.execute(
                    select(BotTradeRecord).order_by(
                        BotTradeRecord.exit_ts.asc(), BotTradeRecord.id.asc()
                    )
                )
                .scalars()
                .all()
            )
            drift_events = list(
                session.execute(
                    select(BotDriftEventRecord).where(
                        BotDriftEventRecord.severity.in_(("ERROR", "CRITICAL"))
                    )
                )
                .scalars()
                .all()
            )
            tx_rows = list(
                session.execute(
                    select(BrokerTransactionRecord).order_by(BrokerTransactionRecord.ts_utc.asc())
                )
                .scalars()
                .all()
            )
            basis_rows = list(
                session.execute(
                    select(PerpetualBasisSnapshotRecord)
                    .order_by(desc(PerpetualBasisSnapshotRecord.ts_utc))
                    .limit(100)
                )
                .scalars()
                .all()
            )

        # Shared execution quality metrics from broker_transactions
        slip_samples: list[Decimal] = [
            row.slippage_bps for row in tx_rows if row.slippage_bps is not None
        ]
        latency_samples: list[Decimal] = [
            Decimal(int(row.latency_ms)) for row in tx_rows if row.latency_ms is not None
        ]
        global_med_slip = _decimal_median(slip_samples)
        global_avg_latency = (
            q2(sum(latency_samples, ZERO) / Decimal(len(latency_samples)))
            if latency_samples
            else None
        )

        # Basis / implied daily funding from latest perpetual_basis_snapshots
        ann_basis_vals = [row.annualized_basis_pct for row in basis_rows]
        observed_perp_basis_ann: Decimal | None = (
            q2(sum(ann_basis_vals, ZERO) / Decimal(len(ann_basis_vals))) if ann_basis_vals else None
        )
        implied_daily_funding_bps: Decimal | None = (
            q2(observed_perp_basis_ann * HUNDRED / _DAYS_365)
            if observed_perp_basis_ann is not None
            else None
        )

        # Index trades by bot_id
        trades_by_bot: dict[str, list[BotTradeRecord]] = {}
        for t in trades:
            trades_by_bot.setdefault(t.bot_id, []).append(t)

        drift_error_bot_ids = {ev.bot_id for ev in drift_events}
        bot_state_map = {b.id: b for b in bot_states}
        all_bot_ids = sorted(set(bot_state_map.keys()) | set(bot_configs.keys()))

        # Stage 30B bugfix: compute active forward-test trading days strictly from REAL
        # forward-test sleeve activity (never from DB age, KILLED bots, or unrelated manual tx).
        sleeve_prefixes = tuple(p for bl in SLEEVE_BASELINES for p in bl.prefixes)
        sleeve_bot_id_set = {bid for bid in all_bot_ids if bid.startswith(sleeve_prefixes)}
        active_sleeve_bot_ids = {
            bid
            for bid in sleeve_bot_id_set
            if bid in bot_state_map and bot_state_map[bid].mode in ("SHADOW", "PAPER")
        }
        active_dates: set[str] = set()
        for t in trades:
            if t.bot_id not in sleeve_bot_id_set:
                continue
            state = bot_state_map.get(t.bot_id)
            if state is not None and state.mode == "KILLED":
                continue
            try:
                raw_ts = t.exit_ts[:-1] + "+00:00" if t.exit_ts.endswith("Z") else t.exit_ts
                active_dates.add(_ensure_utc(datetime.fromisoformat(raw_ts)).date().isoformat())
            except ValueError:
                continue
        for bid in active_sleeve_bot_ids:
            state = bot_state_map[bid]
            if state.daily_date and len(state.daily_date) >= 10:
                active_dates.add(state.daily_date[:10])
        distinct_days = len(active_dates)

        sleeves_payload: list[dict[str, Any]] = []
        total_observed_trades = 0
        any_slippage_drift = False
        any_drift_critical = len(drift_events) > 0

        for baseline in SLEEVE_BASELINES:
            sleeve_bot_ids = [bid for bid in all_bot_ids if bid.startswith(baseline.prefixes)]
            sleeve_trades = [t for bid in sleeve_bot_ids for t in trades_by_bot.get(bid, [])]
            sleeve_trades.sort(key=lambda tr: (tr.exit_ts, tr.id))
            count = len(sleeve_trades)
            total_observed_trades += count

            if count > 0:
                pnls = [t.pnl_rub for t in sleeve_trades]
                rs = [t.pnl_r for t in sleeve_trades]
                net_pnl = q2(sum(pnls, ZERO))
                ret_pct = q2(net_pnl / _BASE_EQUITY_RUB * HUNDRED)
                max_dd_pct = _compute_realized_max_dd_pct(pnls, _BASE_EQUITY_RUB)
                wins = sum(1 for p in pnls if p > ZERO)
                win_rate_pct = q2(Decimal(wins) / Decimal(count) * HUNDRED)
                avg_r = q2(sum(rs, ZERO) / Decimal(count))
            else:
                net_pnl = None
                ret_pct = None
                max_dd_pct = None
                win_rate_pct = None
                avg_r = None

            slippage_delta = (
                q2(global_med_slip - baseline.modeled_slippage_bps)
                if global_med_slip is not None
                else None
            )
            funding_delta = (
                q2(implied_daily_funding_bps - baseline.modeled_long_funding_bps_day)
                if implied_daily_funding_bps is not None
                else None
            )
            corridor_status = classify_corridor_status(
                observed_trades_count=count,
                realized_return_pct=ret_pct,
                realized_max_dd_pct=max_dd_pct,
                observed_median_slippage_bps=global_med_slip,
                baseline=baseline,
            )
            if corridor_status == "SLIPPAGE_DRIFT":
                any_slippage_drift = True

            sleeves_payload.append(
                {
                    "sleeve_id": baseline.sleeve_id,
                    "label_ru": baseline.label_ru,
                    "target_mode": baseline.target_mode,
                    "bot_ids": sleeve_bot_ids,
                    "active_bots_count": sum(
                        1
                        for bid in sleeve_bot_ids
                        if bid in bot_state_map and bot_state_map[bid].mode in ("SHADOW", "PAPER")
                    ),
                    "model": {
                        "expected_annual_return_pct": _fmt_dec(baseline.expected_annual_return_pct),
                        "corridor_30d": {
                            "p5": _fmt_dec(baseline.corridor_30d_p5),
                            "p50": _fmt_dec(baseline.corridor_30d_p50),
                            "p95": _fmt_dec(baseline.corridor_30d_p95),
                        },
                        "corridor_90d": {
                            "p5": _fmt_dec(baseline.corridor_90d_p5),
                            "p50": _fmt_dec(baseline.corridor_90d_p50),
                            "p95": _fmt_dec(baseline.corridor_90d_p95),
                        },
                        "max_dd_ceiling_pct": _fmt_dec(baseline.max_dd_ceiling_pct),
                        "modeled_slippage_bps": _fmt_dec(baseline.modeled_slippage_bps),
                        "modeled_long_funding_bps_day": _fmt_dec(
                            baseline.modeled_long_funding_bps_day
                        ),
                    },
                    "observed": {
                        "observed_trades_count": count,
                        "realized_net_pnl_rub": _fmt_dec(net_pnl),
                        "realized_return_pct": _fmt_dec(ret_pct),
                        "realized_max_dd_pct": _fmt_dec(max_dd_pct),
                        "win_rate_pct": _fmt_dec(win_rate_pct),
                        "avg_r": _fmt_dec(avg_r),
                        "observed_median_slippage_bps": _fmt_dec(global_med_slip),
                        "slippage_delta_bps": _fmt_dec(slippage_delta),
                        "observed_avg_latency_ms": _fmt_dec(global_avg_latency),
                        "observed_perp_basis_ann_pct": _fmt_dec(observed_perp_basis_ann),
                        "implied_daily_funding_bps": _fmt_dec(implied_daily_funding_bps),
                        "funding_delta_bps": _fmt_dec(funding_delta),
                    },
                    "corridor_status": corridor_status,
                }
            )

        per_bot: list[dict[str, Any]] = []
        for bid in all_bot_ids:
            state = bot_state_map.get(bid)
            cfg = bot_configs.get(bid)
            b_trades = trades_by_bot.get(bid, [])
            b_count = len(b_trades)
            b_pnl = q2(sum((t.pnl_rub for t in b_trades), ZERO)) if b_count > 0 else None
            b_avg_r = (
                q2(sum((t.pnl_r for t in b_trades), ZERO) / Decimal(b_count))
                if b_count > 0
                else None
            )
            per_bot.append(
                {
                    "bot_id": bid,
                    "strategy_id": cfg.strategy_id if cfg else (state.strategy_id if state else ""),
                    "mode": state.mode if state else "STOPPED",
                    "ticker": cfg.ticker if cfg else (state.last_ticker if state else None),
                    "observed_trades_count": b_count,
                    "realized_net_pnl_rub": _fmt_dec(b_pnl),
                    "avg_r": _fmt_dec(b_avg_r),
                    "has_drift_error": bid in drift_error_bot_ids,
                }
            )

        min_forward_days_ok = distinct_days >= _MIN_READY_DAYS
        min_trades_ok = total_observed_trades >= _MIN_READY_TRADES
        slippage_ok = (not any_slippage_drift) and (
            global_med_slip is None or global_med_slip <= Decimal("6.00")
        )
        drift_guard_clean = not any_drift_critical
        ready_for_paper_review = (
            min_forward_days_ok and min_trades_ok and slippage_ok and drift_guard_clean
        )

        checklist = {
            "min_forward_days": distinct_days,
            "target_forward_days": _MIN_READY_DAYS,
            "min_forward_days_ok": min_forward_days_ok,
            "min_trades": total_observed_trades,
            "target_trades": _MIN_READY_TRADES,
            "min_trades_ok": min_trades_ok,
            "slippage_ok": slippage_ok,
            "drift_guard_clean": drift_guard_clean,
            "ready_for_paper_review": ready_for_paper_review,
            "items": [
                {
                    "key": "min_forward_days",
                    "label_ru": f"Минимум {_MIN_READY_DAYS} торговых дней (факт: {distinct_days})",
                    "ok": min_forward_days_ok,
                },
                {
                    "key": "min_trades",
                    "label_ru": (
                        f"Минимум {_MIN_READY_TRADES} сделок форвард-теста "
                        f"(факт: {total_observed_trades})"
                    ),
                    "ok": min_trades_ok,
                },
                {
                    "key": "slippage_ok",
                    "label_ru": "Медианное проскальзывание в пределах ≤ 1,5× модели (≤ 6,00 б.п.)",
                    "ok": slippage_ok,
                },
                {
                    "key": "drift_guard_clean",
                    "label_ru": "Журнал Drift Guard без критических сбоев",
                    "ok": drift_guard_clean,
                },
            ],
        }

        return {
            "as_of_utc": now.isoformat(),
            "read_only": True,
            "observed_forward_days": distinct_days,
            "execution_quality": {
                "transactions_count": len(tx_rows),
                "observed_median_slippage_bps": _fmt_dec(global_med_slip),
                "observed_avg_latency_ms": _fmt_dec(global_avg_latency),
                "observed_perp_basis_ann_pct": _fmt_dec(observed_perp_basis_ann),
                "implied_daily_funding_bps": _fmt_dec(implied_daily_funding_bps),
                "basis_snapshots_count": len(basis_rows),
            },
            "sleeves": sleeves_payload,
            "per_bot": per_bot,
            "readiness": checklist,
        }
