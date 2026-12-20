"""Stage 10 BotRunnerService: bot states, replay persistence, modes, and kill switch."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.bots.evaluator import (
    GateConfig,
    ReplayConfig,
    ReplayOutcome,
    StrategyReplayResult,
    evaluate_strategy_pair,
)
from src.bots.strategies import (
    BOT_STRATEGY_IDS,
    STRATEGIES,
    STRATEGIES_BY_ID,
    BarContext,
    BotStrategy,
    build_bar_contexts,
    list_bot_strategies,
)
from src.db.bot_store import BotRunRecord, BotStateRecord, BotTradeRecord
from src.db.sqlite import utc_now
from src.domain.models import ZERO, DecimalModel, Timeframe, q2
from src.domain.risk_engine import parse_strict_decimal
from src.domain.universe import DEFAULT_TICKER_META

BotMode = Literal["STOPPED", "SHADOW", "PAPER", "PAUSED", "KILLED"]
BOT_MODES: tuple[str, ...] = ("STOPPED", "SHADOW", "PAPER", "PAUSED", "KILLED")
_ACTIVE_MODES: frozenset[str] = frozenset({"SHADOW", "PAPER"})
_DEFAULT_DAILY_STOP_LIMIT_RUB = Decimal("5000.00")


class BotNotFoundError(KeyError):
    """Raised when an operation references an unknown bot id."""


class BotBlockedError(ValueError):
    """Raised when a mode transition violates the global Kill Switch invariant."""


class BotReplayRequest(DecimalModel):
    """Request payload for ``POST /api/v1/bots/replay`` (offline tournament run)."""

    ticker: str = "SBER"
    timeframe: Timeframe = Timeframe.H1
    strategies: list[str] | None = None
    bars: int = Field(default=4000, ge=60, le=20000)
    initial_capital_rub: Decimal = Decimal("1000000.00")
    risk_per_trade_pct: Decimal = Decimal("1.00")
    tp_atr_mult: Decimal = Decimal("3.0")
    sl_atr_mult: Decimal = Decimal("2.0")
    time_exit_bars: int = Field(default=16, ge=1, le=500)
    commission_pct: Decimal = Decimal("0.05")
    base_slippage_pct: Decimal = Decimal("0.02")
    use_gates: bool = True
    apply_news_gate: bool = True

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("ticker должен быть строкой.")
        normalized = value.upper().strip()
        if not normalized:
            raise ValueError("ticker не может быть пустым.")
        return normalized

    @field_validator(
        "initial_capital_rub",
        "risk_per_trade_pct",
        "tp_atr_mult",
        "sl_atr_mult",
        "commission_pct",
        "base_slippage_pct",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("strategies")
    @classmethod
    def _validate_strategies(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        clean: list[str] = []
        for raw in value:
            strategy_id = str(raw).strip()
            if strategy_id not in STRATEGIES_BY_ID:
                raise ValueError(f"Неизвестная стратегия бота: {strategy_id}")
            if strategy_id not in clean:
                clean.append(strategy_id)
        if not clean:
            raise ValueError("strategies не может быть пустым списком.")
        return clean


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


def _outcome_summary(outcome: ReplayOutcome) -> dict[str, Any]:
    """Serialize a replay outcome without the heavy per-trade arrays."""
    payload = outcome.model_dump(mode="json")
    for key in ("raw", "gated"):
        section = payload.get(key)
        if isinstance(section, dict):
            section.pop("trades", None)
    return payload


class BotRunnerService:
    """Runs the 4-strategy tournament, persists bot state, and enforces safety guards."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        market_store: Any,
        kill_switch_provider: Callable[[], bool] | None = None,
        news_radar: Any | None = None,
        gate_config: GateConfig | None = None,
        ml_score_provider: Callable[[str, BarContext], Decimal | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._kill_switch_provider = kill_switch_provider
        self._news_radar = news_radar
        self._gate_config = gate_config or GateConfig()
        self._ml_score_provider = ml_score_provider
        self._ensure_seeded()

    # ------------------------------------------------------------------ seeding

    def _ensure_seeded(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            existing = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            changed = False
            for strategy in STRATEGIES:
                if strategy.id not in existing:
                    session.add(
                        BotStateRecord(
                            id=strategy.id,
                            strategy_id=strategy.id,
                            name_ru=strategy.name_ru,
                            mode="STOPPED",
                            decision=None,
                            decision_reason_ru=None,
                            daily_stop_limit_rub=_DEFAULT_DAILY_STOP_LIMIT_RUB,
                            daily_pnl_rub=Decimal("0.00"),
                            daily_date=None,
                            last_metrics_json="{}",
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    changed = True
            if changed:
                session.commit()

    # ------------------------------------------------------------------ guards

    def _is_global_kill_active(self) -> bool:
        """Fail-closed global Kill Switch probe (unknown state blocks bots)."""
        if self._kill_switch_provider is None:
            return False
        try:
            return bool(self._kill_switch_provider())
        except Exception:  # noqa: BLE001 - fail closed when risk state is unreadable
            return True

    # ------------------------------------------------------------------ payloads

    def _bot_payload(
        self,
        strategy: BotStrategy,
        row: BotStateRecord | None,
        metrics: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "bot_id": strategy.id,
            "strategy_id": strategy.id,
            "name_ru": strategy.name_ru,
            "description_ru": strategy.description_ru,
            "mode": row.mode if row is not None else "STOPPED",
            "decision": row.decision if row is not None else None,
            "decision_reason_ru": row.decision_reason_ru if row is not None else None,
            "note": row.note if row is not None else None,
            "daily_pnl_rub": _fmt_dec(row.daily_pnl_rub) if row is not None else "0.00",
            "daily_stop_limit_rub": (
                _fmt_dec(row.daily_stop_limit_rub)
                if row is not None
                else _fmt_dec(_DEFAULT_DAILY_STOP_LIMIT_RUB)
            ),
            "daily_date": row.daily_date if row is not None else None,
            "last_ticker": row.last_ticker if row is not None else None,
            "last_timeframe": row.last_timeframe if row is not None else None,
            "last_run_at": row.updated_at.isoformat() if row is not None else None,
            "raw": metrics.get("raw"),
            "gated": metrics.get("gated"),
            "delta": metrics.get("delta"),
            "status": metrics.get("status"),
            "status_reason_ru": metrics.get("status_reason_ru"),
        }

    def _trade_payload(self, row: BotTradeRecord) -> dict[str, Any]:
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

    # ------------------------------------------------------------------ tournament

    def get_tournament(self) -> dict[str, Any]:
        """Return the 4-bot table with modes, decisions, last raw/gated metrics."""
        self._ensure_seeded()
        with self._session_factory() as session:
            states = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            latest_run = (
                session.execute(
                    select(BotRunRecord)
                    .order_by(BotRunRecord.created_at.desc(), BotRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )

        bots: list[dict[str, Any]] = []
        for strategy in STRATEGIES:
            row = states.get(strategy.id)
            metrics: dict[str, Any] = {}
            if row is not None and row.last_metrics_json:
                try:
                    loaded = json.loads(row.last_metrics_json)
                    if isinstance(loaded, dict):
                        metrics = loaded
                except ValueError:
                    metrics = {}
            bots.append(self._bot_payload(strategy, row, metrics))

        last_run: dict[str, Any] | None = None
        if latest_run is not None:
            last_run = {
                "group_id": latest_run.group_id,
                "ticker": latest_run.ticker,
                "timeframe": latest_run.timeframe,
                "bars_count": latest_run.bars_count,
                "use_gates": bool(latest_run.use_gates),
                "created_at": latest_run.created_at.isoformat(),
            }
        return {
            "bots": bots,
            "strategies": [m.model_dump(mode="json") for m in list_bot_strategies()],
            "global_kill_switch": self._is_global_kill_active(),
            "last_run": last_run,
            "total_bots": len(bots),
        }

    # ------------------------------------------------------------------ replay

    def _lot_size_for(self, ticker: str) -> int:
        meta = DEFAULT_TICKER_META.get(ticker.upper())
        return int(meta.lot_size) if meta is not None else 1

    def _build_news_resolver(self, ticker: str) -> Callable[[datetime], bool] | None:
        radar = self._news_radar
        if radar is None or not hasattr(radar, "get_active_shock"):
            return None
        cache: dict[datetime, bool] = {}
        window = self._gate_config.news_shock_window_minutes

        def _resolve(ts: datetime) -> bool:
            key = ts.replace(second=0, microsecond=0)
            cached = cache.get(key)
            if cached is not None:
                return cached
            try:
                shock = radar.get_active_shock(ticker, window_minutes=window, now_utc=key)
                hit = shock is not None
            except Exception:  # noqa: BLE001 - fail closed when news lookup breaks
                hit = True
            cache[key] = hit
            return hit

        return _resolve

    def run_replay(self, request: BotReplayRequest) -> dict[str, Any]:
        """Run the offline tournament for all requested strategies and persist results."""
        ticker = request.ticker.upper().strip()
        strategy_ids = list(request.strategies) if request.strategies else list(BOT_STRATEGY_IDS)
        config = ReplayConfig(
            ticker=ticker,
            timeframe=request.timeframe,
            initial_capital_rub=request.initial_capital_rub,
            risk_per_trade_pct=request.risk_per_trade_pct,
            tp_atr_mult=request.tp_atr_mult,
            sl_atr_mult=request.sl_atr_mult,
            time_exit_bars=request.time_exit_bars,
            commission_pct=request.commission_pct,
            base_slippage_pct=request.base_slippage_pct,
            lot_size=self._lot_size_for(ticker),
        )
        candles = self._market_store.get_candles(ticker, request.timeframe, limit=request.bars)
        if not candles:
            raise ValueError(f"Нет свечей {ticker} {request.timeframe.value} для офлайн-реплея.")

        contexts = build_bar_contexts(candles)
        resolver = (
            self._build_news_resolver(ticker)
            if request.apply_news_gate and self._news_radar is not None
            else None
        )
        provider: Callable[[BarContext], Decimal | None] | None = None
        if self._ml_score_provider is not None:
            scorer = self._ml_score_provider

            def _provider(ctx: BarContext) -> Decimal | None:
                return scorer(ticker, ctx)

            provider = _provider

        group_id = f"grp_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        outcomes: list[ReplayOutcome] = []

        with self._session_factory() as session:
            states = {
                row.id: row for row in session.execute(select(BotStateRecord)).scalars().all()
            }
            for strategy_id in strategy_ids:
                strategy = STRATEGIES_BY_ID[strategy_id]
                outcome = evaluate_strategy_pair(
                    candles,
                    strategy,
                    config,
                    gate_config=self._gate_config,
                    news_shock_resolver=resolver,
                    ml_score_provider=provider,
                    contexts=contexts,
                )
                outcomes.append(outcome)
                run_id = f"run_{uuid.uuid4().hex[:10]}"
                raw_payload = outcome.raw.model_dump(mode="json")
                gated_payload = outcome.gated.model_dump(mode="json")
                raw_payload.pop("trades", None)
                gated_payload.pop("trades", None)
                session.add(
                    BotRunRecord(
                        id=run_id,
                        group_id=group_id,
                        bot_id=strategy.id,
                        strategy_id=strategy.id,
                        ticker=ticker,
                        timeframe=request.timeframe.value,
                        mode=(states[strategy.id].mode if strategy.id in states else "STOPPED"),
                        use_gates=request.use_gates,
                        bars_count=len(contexts),
                        initial_capital_rub=q2(config.initial_capital_rub),
                        raw_json=json.dumps(raw_payload, ensure_ascii=False),
                        gated_json=json.dumps(gated_payload, ensure_ascii=False),
                        status=outcome.status,
                        status_reason_ru=outcome.status_reason_ru,
                        created_at=now,
                    )
                )
                self._persist_trades(
                    session,
                    run_id=run_id,
                    group_id=group_id,
                    strategy_id=strategy.id,
                    ticker=ticker,
                    timeframe=request.timeframe.value,
                    result=outcome.raw,
                    is_gated=False,
                    created_at=now,
                )
                self._persist_trades(
                    session,
                    run_id=run_id,
                    group_id=group_id,
                    strategy_id=strategy.id,
                    ticker=ticker,
                    timeframe=request.timeframe.value,
                    result=outcome.gated,
                    is_gated=True,
                    created_at=now,
                )

                row = states.get(strategy.id)
                if row is not None:
                    row.decision = outcome.status
                    row.decision_reason_ru = outcome.status_reason_ru
                    row.last_run_id = run_id
                    row.last_group_id = group_id
                    row.last_ticker = ticker
                    row.last_timeframe = request.timeframe.value
                    row.last_metrics_json = json.dumps(
                        {
                            "raw": raw_payload,
                            "gated": gated_payload,
                            "delta": outcome.delta.model_dump(mode="json"),
                            "status": outcome.status,
                            "status_reason_ru": outcome.status_reason_ru,
                            "run_at": now.isoformat(),
                        },
                        ensure_ascii=False,
                    )
                    self._apply_daily_stop_limit(
                        row,
                        outcome.gated if request.use_gates else outcome.raw,
                    )
                    row.updated_at = now
            session.commit()

        return {
            "group_id": group_id,
            "ticker": ticker,
            "timeframe": request.timeframe.value,
            "bars_count": len(contexts),
            "start_ts": outcomes[0].start_ts if outcomes else None,
            "end_ts": outcomes[0].end_ts if outcomes else None,
            "use_gates": request.use_gates,
            "news_gate_active": resolver is not None,
            "ml_gate_active": provider is not None,
            "created_at": now.isoformat(),
            "results": [_outcome_summary(outcome) for outcome in outcomes],
        }

    def _persist_trades(
        self,
        session: Session,
        *,
        run_id: str,
        group_id: str,
        strategy_id: str,
        ticker: str,
        timeframe: str,
        result: StrategyReplayResult,
        is_gated: bool,
        created_at: datetime,
    ) -> None:
        for trade in result.trades:
            session.add(
                BotTradeRecord(
                    run_id=run_id,
                    group_id=group_id,
                    bot_id=strategy_id,
                    ticker=ticker,
                    timeframe=timeframe,
                    direction=trade.direction,
                    is_gated=is_gated,
                    entry_ts=trade.entry_ts,
                    exit_ts=trade.exit_ts,
                    entry_price=trade.entry_price,
                    exit_price=trade.exit_price,
                    lots=trade.lots,
                    quantity=trade.quantity,
                    exit_reason=trade.exit_reason,
                    pnl_rub=trade.pnl_rub,
                    pnl_r=trade.pnl_r,
                    commission_rub=trade.commission_rub,
                    slippage_cost_rub=trade.slippage_cost_rub,
                    session=trade.session,
                    entry_reason=trade.entry_reason,
                    created_at=created_at,
                )
            )

    def _apply_daily_stop_limit(
        self,
        row: BotStateRecord,
        result: StrategyReplayResult,
    ) -> None:
        """Track per-bot daily P&L and auto-pause active bots on the daily stop-limit."""
        if not result.daily_pnl:
            return
        last_day = max(result.daily_pnl)
        day_pnl = q2(result.daily_pnl[last_day])
        row.daily_date = last_day
        row.daily_pnl_rub = day_pnl
        if row.mode in _ACTIVE_MODES and day_pnl <= -row.daily_stop_limit_rub:
            row.mode = "PAUSED"
            row.note = (
                f"Дневной стоп-лимит бота: {_fmt_dec(day_pnl)} ₽ "
                f"≤ −{_fmt_dec(row.daily_stop_limit_rub)} ₽ ({last_day})."
            )

    # ------------------------------------------------------------------ modes

    def set_mode(
        self,
        bot_id: str,
        mode: str,
        *,
        reason: str | None = None,
        daily_stop_limit_rub: Decimal | str | None = None,
    ) -> dict[str, Any]:
        """Switch one bot between STOPPED / SHADOW / PAPER / PAUSED / KILLED."""
        self._ensure_seeded()
        norm_mode = mode.strip().upper()
        if norm_mode not in BOT_MODES:
            raise ValueError(
                f"Недопустимый режим бота: {mode!r}. Разрешены: {', '.join(BOT_MODES)}."
            )
        parsed_limit: Decimal | None = None
        if daily_stop_limit_rub is not None:
            parsed_limit = parse_strict_decimal(
                daily_stop_limit_rub, field_name="daily_stop_limit_rub"
            )
            if parsed_limit is None or parsed_limit <= ZERO:
                raise ValueError("daily_stop_limit_rub должен быть больше нуля.")

        now = utc_now()
        with self._session_factory() as session:
            row = session.get(BotStateRecord, bot_id)
            if row is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")
            if norm_mode in _ACTIVE_MODES and self._is_global_kill_active():
                raise BotBlockedError(
                    "Глобальный Kill Switch активен — перевод бота в SHADOW/PAPER запрещён."
                )
            if row.mode == "KILLED" and norm_mode not in ("KILLED", "STOPPED"):
                raise BotBlockedError(
                    "Бот остановлен через Kill Switch: сначала переведите его в STOPPED."
                )
            if parsed_limit is not None:
                row.daily_stop_limit_rub = parsed_limit
            row.mode = norm_mode
            if norm_mode == "KILLED":
                row.killed_at = now
                row.note = str(reason).strip() if reason else "Kill Switch бота"
            elif norm_mode == "STOPPED":
                row.killed_at = None
                row.note = str(reason).strip() if reason else "Остановлен оператором"
            elif norm_mode == "PAUSED":
                row.note = str(reason).strip() if reason else "Пауза оператором"
            else:
                row.note = (
                    str(reason).strip() if reason else f"Режим {norm_mode} подтверждён оператором"
                )
            row.updated_at = now
            session.commit()
            strategy = STRATEGIES_BY_ID[bot_id]
            metrics: dict[str, Any] = {}
            if row.last_metrics_json:
                try:
                    loaded = json.loads(row.last_metrics_json)
                    if isinstance(loaded, dict):
                        metrics = loaded
                except ValueError:
                    metrics = {}
            return self._bot_payload(strategy, row, metrics)

    def on_global_kill_switch(self, active: bool, reason: str | None = None) -> dict[str, Any]:
        """Cascade the global RiskEngine Kill Switch to every bot."""
        self._ensure_seeded()
        if not active:
            return {"active": False, "killed_bots": 0}
        now = utc_now()
        killed = 0
        with self._session_factory() as session:
            rows = session.execute(select(BotStateRecord)).scalars().all()
            for row in rows:
                if row.mode != "KILLED":
                    row.mode = "KILLED"
                    row.killed_at = now
                    row.note = str(reason).strip() if reason else "Глобальный Kill Switch"
                    row.updated_at = now
                    killed += 1
            session.commit()
        return {"active": True, "killed_bots": killed}

    # ------------------------------------------------------------------ trades

    def list_trades(
        self,
        bot_id: str,
        *,
        limit: int = 100,
        gated: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Return trades of the latest run for one bot (gated set by default)."""
        self._ensure_seeded()
        with self._session_factory() as session:
            if session.get(BotStateRecord, bot_id) is None:
                raise BotNotFoundError(f"Бот не найден: {bot_id}")
            latest = (
                session.execute(
                    select(BotRunRecord)
                    .where(BotRunRecord.bot_id == bot_id)
                    .order_by(BotRunRecord.created_at.desc(), BotRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            if latest is None:
                return []
            want_gated = bool(latest.use_gates) if gated is None else bool(gated)
            rows = (
                session.execute(
                    select(BotTradeRecord)
                    .where(
                        BotTradeRecord.run_id == latest.id,
                        BotTradeRecord.is_gated == want_gated,
                    )
                    .order_by(BotTradeRecord.exit_ts.desc(), BotTradeRecord.id.desc())
                    .limit(max(1, min(int(limit), 500)))
                )
                .scalars()
                .all()
            )
        return [self._trade_payload(row) for row in rows]

    # ------------------------------------------------------------------ analytics

    def _empty_analytics(self) -> dict[str, Any]:
        return {
            "has_data": False,
            "group_id": None,
            "ticker": None,
            "timeframe": None,
            "created_at": None,
            "initial_capital_rub": "0.00",
            "total_net_pnl_rub": "0.00",
            "total_costs_rub": "0.00",
            "cost_share_pct": None,
            "combined_max_dd_pct": "0.00",
            "combined_equity_curve": [],
            "bots": [],
            "correlation": {"bot_ids": [], "bot_names": [], "dates": [], "matrix": []},
        }

    def get_analytics(self) -> dict[str, Any]:
        """Aggregate equity curves, drawdown, cost share, and cross-bot correlation."""
        self._ensure_seeded()
        with self._session_factory() as session:
            latest = (
                session.execute(
                    select(BotRunRecord)
                    .order_by(BotRunRecord.created_at.desc(), BotRunRecord.id.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            if latest is None:
                return self._empty_analytics()
            runs = (
                session.execute(
                    select(BotRunRecord).where(BotRunRecord.group_id == latest.group_id)
                )
                .scalars()
                .all()
            )

        runs_by_bot = {run.bot_id: run for run in runs}
        ordered_runs = [runs_by_bot[s.id] for s in STRATEGIES if s.id in runs_by_bot]
        if not ordered_runs:
            return self._empty_analytics()

        bot_ids: list[str] = []
        bot_names: list[str] = []
        daily_series: list[dict[str, Decimal]] = []
        equity_series: list[dict[str, Decimal]] = []
        initial_by_bot: list[Decimal] = []
        bots_payload: list[dict[str, Any]] = []
        total_net = ZERO
        total_costs = ZERO
        total_gross = ZERO
        all_dates: set[str] = set()

        for run in ordered_runs:
            try:
                gated = json.loads(run.gated_json)
            except ValueError:
                continue
            if not isinstance(gated, dict):
                continue
            bot_ids.append(run.bot_id)
            bot_names.append(STRATEGIES_BY_ID[run.bot_id].name_ru)
            raw_daily = gated.get("daily_pnl")
            daily_map: dict[str, Decimal] = {}
            if isinstance(raw_daily, dict):
                daily_map = {str(k): Decimal(str(v)) for k, v in raw_daily.items()}
            daily_series.append(daily_map)
            all_dates.update(daily_map.keys())
            raw_curve = gated.get("equity_curve")
            curve: list[Any] = raw_curve if isinstance(raw_curve, list) else []
            equity_map: dict[str, Decimal] = {}
            for point in curve:
                if isinstance(point, dict) and "date" in point and "equity_rub" in point:
                    equity_map[str(point["date"])] = Decimal(str(point["equity_rub"]))
            equity_series.append(equity_map)
            initial = Decimal(str(gated.get("initial_capital_rub", "0")))
            initial_by_bot.append(initial)
            net = Decimal(str(gated.get("net_pnl_rub", "0")))
            costs = Decimal(str(gated.get("total_costs_rub", "0")))
            gross = Decimal(str(gated.get("gross_pnl_rub", "0")))
            total_net += net
            total_costs += costs
            total_gross += gross
            bots_payload.append(
                {
                    "bot_id": run.bot_id,
                    "name_ru": STRATEGIES_BY_ID[run.bot_id].name_ru,
                    "ticker": run.ticker,
                    "timeframe": run.timeframe,
                    "run_id": run.id,
                    "initial_capital_rub": _fmt_dec(initial),
                    "net_pnl_rub": _fmt_dec(net),
                    "expectancy_r": gated.get("expectancy_r"),
                    "win_rate_pct": gated.get("win_rate_pct"),
                    "max_dd_pct": gated.get("max_dd_pct"),
                    "cost_share_pct": gated.get("cost_share_pct"),
                    "total_costs_rub": _fmt_dec(costs),
                    "status": gated.get("status"),
                    "daily_pnl": {day: _fmt_dec(value) for day, value in daily_map.items()},
                    "equity_curve": curve,
                }
            )

        dates = sorted(all_dates)
        vectors: list[list[Decimal]] = [
            [series.get(day, ZERO) for day in dates] for series in daily_series
        ]
        matrix: list[list[Decimal | None]] = []
        for i in range(len(vectors)):
            row_corr: list[Decimal | None] = []
            for j in range(len(vectors)):
                if i == j:
                    row_corr.append(Decimal("1.00"))
                else:
                    row_corr.append(_pearson(vectors[i], vectors[j]))
            matrix.append(row_corr)

        combined_curve: list[dict[str, Any]] = []
        initial_total = sum(initial_by_bot, ZERO)
        running_peak = initial_total
        combined_max_dd = ZERO
        last_equity = list(initial_by_bot)
        for day in dates:
            day_equity = ZERO
            for idx, equity_map in enumerate(equity_series):
                if day in equity_map:
                    last_equity[idx] = equity_map[day]
                day_equity += last_equity[idx]
            if day_equity > running_peak:
                running_peak = day_equity
            dd = (
                q2((day_equity - running_peak) / running_peak * Decimal("100"))
                if running_peak > ZERO
                else ZERO
            )
            if dd < ZERO and (-dd) > combined_max_dd:
                combined_max_dd = -dd
            combined_curve.append(
                {
                    "date": day,
                    "equity_rub": _fmt_dec(q2(day_equity)),
                    "drawdown_pct": _fmt_dec(dd),
                }
            )

        cost_share_pct: str | None = None
        if total_gross != ZERO:
            cost_share_pct = _fmt_dec(q2(total_costs / abs(total_gross) * Decimal("100")))

        return {
            "has_data": True,
            "group_id": latest.group_id,
            "ticker": latest.ticker,
            "timeframe": latest.timeframe,
            "created_at": latest.created_at.isoformat(),
            "initial_capital_rub": _fmt_dec(q2(initial_total)),
            "total_net_pnl_rub": _fmt_dec(q2(total_net)),
            "total_costs_rub": _fmt_dec(q2(total_costs)),
            "cost_share_pct": cost_share_pct,
            "combined_max_dd_pct": _fmt_dec(q2(combined_max_dd)),
            "combined_equity_curve": combined_curve,
            "bots": bots_payload,
            "correlation": {
                "bot_ids": bot_ids,
                "bot_names": bot_names,
                "dates": dates,
                "matrix": [
                    [_fmt_dec(value) if value is not None else None for value in row]
                    for row in matrix
                ],
            },
        }
