"""Application service for RiskSettings, Order Diff lifecycle, and trade journal."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol, cast

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import (
    BrokerError,
    MaxLotsView,
    OrderRequest,
    OrderResult,
    PositionActionLeg,
    PositionActionResult,
    ReadOnlyBrokerError,
    ReplaceOrderResult,
    StopOrderRequest,
)
from src.brokers.paper import FALLBACK_PRICES
from src.brokers.tinvest import TInvestAdapter
from src.core.logging import redact_secrets
from src.db.sqlite import OrderDiffRecord, PaperTrade, RiskAuditEvent, RiskSetting, utc_now
from src.domain.correlation import average_true_range, candle_correlation
from src.domain.exchange_spec import build_exchange_spec
from src.domain.microstructure import ClusterResponse, TapePrintAnalytics
from src.domain.models import (
    HUNDRED,
    ZERO,
    ActiveOrder,
    BrokerMode,
    Orderbook,
    OrderSide,
    OrderType,
    OrderUpdateEvent,
    PortfolioSummary,
    TapePrint,
    Timeframe,
    compute_ema_series,
    q2,
)
from src.domain.risk_engine import (
    DEFAULT_COOLDOWN_LOSSES_TRIGGER,
    DEFAULT_COOLDOWN_MINUTES,
    DEFAULT_DAILY_LOSS_LIMIT_PCT,
    DEFAULT_FUTURES_COMMISSION_PCT,
    DEFAULT_MAX_DAILY_LOSS_RUB,
    DEFAULT_MAX_POSITION_WEIGHT_PCT,
    DEFAULT_MAX_RISK_PER_TRADE_PCT,
    DEFAULT_MAX_TRADES_PER_DAY,
    DEFAULT_STOCK_COMMISSION_PCT,
    MSK_TZ,
    OrderDiffEvaluation,
    OrderDiffRequest,
    OrderDiffSideSnapshot,
    OrderDiffStatus,
    OrderDiffView,
    RiskCheckItem,
    RiskCheckSeverity,
    RiskLimits,
    RiskSizeRequest,
    RiskSizeResponse,
    TradeRecordView,
    _compute_verdict,
    calculate_risk_size,
    classify_moex_session,
    compute_open_positions_risk_rub,
    evaluate_order_diff,
)
from src.domain.universe import DEFAULT_TICKER_META
from src.services.market_hub import MarketHub
from src.services.reconciliation import ReconciliationService

logger = logging.getLogger(__name__)


class StopNoiseAnalyzerProtocol(Protocol):
    """Subset of MlDiagnosticsService consumed by OrderDiffService."""

    def analyze_stop_noise(
        self,
        ticker: str,
        stop_loss: Decimal,
        *,
        entry_price: Decimal | None = None,
        side: Literal["buy", "sell"] = "buy",
    ) -> Any: ...


class PersonalMetaModelProtocol(Protocol):
    """Subset of PersonalMetaModel consumed by OrderDiffService."""

    @property
    def is_trained(self) -> bool: ...

    def predict_trade_edge(self, features: dict[str, Any]) -> dict[str, Any] | None: ...


class OrderDiffNotFoundError(Exception):
    """Raised when an Order Diff record does not exist."""


class OrderDiffConflictError(Exception):
    """Raised when an Order Diff state transition is invalid."""


_NON_HUMAN_SOURCE_PREFIXES = ("bot_", "bot:", "ai_", "ai:", "copilot", "plugin", "auto_")


def is_human_order_source(source: str | None) -> bool:
    """Return True only when an order diff originated from an explicit human operator action."""
    norm = (source or "").strip().lower()
    if not norm:
        return True
    return not norm.startswith(_NON_HUMAN_SOURCE_PREFIXES)


class OrderDiffBlockedError(OrderDiffConflictError):
    """Raised when live re-validation blocks execution of a DRAFT Order Diff."""

    def __init__(self, message: str, diff: OrderDiffView) -> None:
        super().__init__(message)
        self.diff = diff


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _opt_dec_str(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _parse_opt_dec(raw: Any) -> Decimal | None:
    if raw is None or raw == "":
        return None
    return Decimal(str(raw))


def _serialize_before_after(
    evaluation: OrderDiffEvaluation,
    *,
    stop_noise_metrics: Mapping[str, str | None] | None = None,
    personal_meta: Mapping[str, Any] | None = None,
    active_news_shock: Mapping[str, Any] | None = None,
    pre_trade_checks: Mapping[str, Any] | None = None,
) -> str:
    metrics: dict[str, Any] = {
        "ticker_name": evaluation.ticker_name,
        "sector": evaluation.sector,
        "stop_distance_pct": _opt_dec_str(evaluation.stop_distance_pct),
        "take_distance_pct": _opt_dec_str(evaluation.take_distance_pct),
        "notional_rub": format(evaluation.notional_rub, "f"),
        "commission_rub": format(evaluation.commission_rub, "f"),
        "total_cash_impact_rub": format(evaluation.total_cash_impact_rub, "f"),
        "round_trip_commission_rub": format(evaluation.round_trip_commission_rub, "f"),
        "estimated_spread_cost_rub": format(evaluation.estimated_spread_cost_rub, "f"),
        "total_friction_rub": format(evaluation.total_friction_rub, "f"),
        "friction_pct_of_target": _opt_dec_str(evaluation.friction_pct_of_target),
        "commission_rate_pct": format(evaluation.commission_rate_pct, "f"),
        "is_short_entry": evaluation.is_short_entry,
        "is_reducing_position": evaluation.is_reducing_position,
        "time_in_force": evaluation.time_in_force,
        "potential_profit_rub": _opt_dec_str(evaluation.potential_profit_rub),
        "risk_reward_ratio": _opt_dec_str(evaluation.risk_reward_ratio),
    }
    if stop_noise_metrics:
        metrics.update(stop_noise_metrics)
    if personal_meta is not None:
        metrics["personal_meta"] = dict(personal_meta)
    effective_shock = (
        active_news_shock if active_news_shock is not None else evaluation.active_news_shock
    )
    if effective_shock is not None:
        metrics["active_news_shock"] = dict(effective_shock)
    if pre_trade_checks is not None:
        metrics["pre_trade_checks"] = dict(pre_trade_checks)
    payload: dict[str, Any] = {
        "before": evaluation.before.model_dump(mode="json"),
        "after": evaluation.after.model_dump(mode="json"),
        "metrics": metrics,
    }
    return json.dumps(payload, ensure_ascii=False)


def _serialize_checks(checks: list[RiskCheckItem]) -> str:
    return json.dumps([item.model_dump(mode="json") for item in checks], ensure_ascii=False)


def _record_to_limits(row: RiskSetting) -> RiskLimits:
    cooldown_until = (
        _ensure_utc(row.cooldown_until_utc) if row.cooldown_until_utc is not None else None
    )
    return RiskLimits(
        trading_halted=bool(row.trading_halted),
        reason=row.reason,
        max_risk_per_trade_pct=q2(row.max_risk_per_trade_pct),
        max_position_weight_pct=q2(row.max_position_weight_pct),
        max_position_pct=q2(row.max_position_pct),
        daily_loss_limit_pct=q2(row.daily_loss_limit_pct),
        max_daily_loss_rub=q2(row.max_daily_loss_rub),
        max_trades_per_day=int(row.max_trades_per_day),
        cooldown_losses_trigger=int(row.cooldown_losses_trigger),
        cooldown_minutes=int(row.cooldown_minutes),
        cooldown_until_utc=cooldown_until,
        stock_commission_pct=q2(row.stock_commission_pct),
        futures_commission_pct=q2(row.futures_commission_pct),
        block_overnight_warn=bool(row.block_overnight_warn),
        antitilt_enabled=bool(row.antitilt_enabled),
        updated_at=_ensure_utc(row.updated_at),
    )


def _record_to_view(row: OrderDiffRecord) -> OrderDiffView:
    meta = DEFAULT_TICKER_META.get(row.ticker.upper())
    payload = json.loads(row.before_after_json)
    before = OrderDiffSideSnapshot.model_validate(payload["before"])
    after = OrderDiffSideSnapshot.model_validate(payload["after"])
    metrics = payload.get("metrics", {})

    raw_checks = json.loads(row.checks_json)
    checks = [RiskCheckItem.model_validate(item) for item in raw_checks]

    execution = OrderResult.model_validate_json(row.execution_json) if row.execution_json else None
    notional_rub = _parse_opt_dec(metrics.get("notional_rub"))
    if notional_rub is None:
        notional_rub = q2(row.entry_price * Decimal(row.quantity))
    commission_rub = _parse_opt_dec(metrics.get("commission_rub")) or ZERO
    total_cash_impact = _parse_opt_dec(metrics.get("total_cash_impact_rub"))
    if total_cash_impact is None:
        total_cash_impact = (
            q2(-(notional_rub + commission_rub))
            if row.side == OrderSide.BUY.value
            else q2(notional_rub - commission_rub)
        )

    ticker_name = str(metrics.get("ticker_name") or (meta.name if meta else row.ticker))
    sector = str(metrics.get("sector") or (meta.sector if meta else "MOEX"))

    entry_price = q2(row.entry_price)
    limit_price = q2(row.limit_price) if row.limit_price is not None else None
    order_type = cast(OrderType, (row.order_type or "MARKET").upper())
    stop_loss = q2(row.stop_loss) if row.stop_loss is not None else None
    take_profit = q2(row.take_profit) if row.take_profit is not None else None
    side = OrderSide(row.side)

    stop_distance_pct = _parse_opt_dec(metrics.get("stop_distance_pct"))
    # Normalize legacy rows where a long stop below entry was stored with a positive sign.
    if (
        side == OrderSide.BUY
        and stop_loss is not None
        and entry_price > ZERO
        and stop_loss < entry_price
        and stop_distance_pct is not None
        and stop_distance_pct > ZERO
    ):
        stop_distance_pct = -stop_distance_pct

    raw_personal_meta = metrics.get("personal_meta")
    personal_meta = dict(raw_personal_meta) if isinstance(raw_personal_meta, dict) else None

    raw_news_shock = metrics.get("active_news_shock")
    active_news_shock = dict(raw_news_shock) if isinstance(raw_news_shock, dict) else None
    raw_pre_trade = metrics.get("pre_trade_checks")
    pre_trade_checks = dict(raw_pre_trade) if isinstance(raw_pre_trade, dict) else None

    return OrderDiffView(
        id=row.id,
        broker_mode=BrokerMode(row.broker_mode),
        source=row.source,
        status=cast(OrderDiffStatus, row.status),
        verdict=cast(RiskCheckSeverity, row.verdict),
        ticker=row.ticker,
        ticker_name=ticker_name,
        sector=sector,
        side=side,
        order_type=order_type,
        limit_price=limit_price,
        lots=row.lots,
        quantity=row.quantity,
        lot_size=row.lot_size,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        stop_distance_pct=stop_distance_pct,
        take_distance_pct=_parse_opt_dec(metrics.get("take_distance_pct")),
        stop_noise_prob_pct=_parse_opt_dec(metrics.get("stop_noise_prob_pct")),
        safe_stop_price=_parse_opt_dec(metrics.get("safe_stop_price")),
        noise_band_low=_parse_opt_dec(metrics.get("noise_band_low")),
        noise_band_high=_parse_opt_dec(metrics.get("noise_band_high")),
        notional_rub=notional_rub,
        commission_rub=commission_rub,
        total_cash_impact_rub=total_cash_impact,
        round_trip_commission_rub=_parse_opt_dec(metrics.get("round_trip_commission_rub")) or ZERO,
        estimated_spread_cost_rub=_parse_opt_dec(metrics.get("estimated_spread_cost_rub")) or ZERO,
        total_friction_rub=_parse_opt_dec(metrics.get("total_friction_rub")) or ZERO,
        friction_pct_of_target=_parse_opt_dec(metrics.get("friction_pct_of_target")),
        commission_rate_pct=_parse_opt_dec(metrics.get("commission_rate_pct"))
        or DEFAULT_STOCK_COMMISSION_PCT,
        is_short_entry=bool(metrics.get("is_short_entry", False)),
        is_reducing_position=bool(metrics.get("is_reducing_position", False)),
        risk_rub=q2(row.risk_rub) if row.risk_rub is not None else None,
        risk_pct=q2(row.risk_pct) if row.risk_pct is not None else None,
        potential_profit_rub=_parse_opt_dec(metrics.get("potential_profit_rub")),
        risk_reward_ratio=_parse_opt_dec(metrics.get("risk_reward_ratio")),
        before=before,
        after=after,
        checks=checks,
        personal_meta=personal_meta,
        active_news_shock=active_news_shock,
        pre_trade_checks=pre_trade_checks,
        execution=execution,
        reason=row.reason,
        created_at=_ensure_utc(row.created_at),
        updated_at=_ensure_utc(row.updated_at),
        executed_at=_ensure_utc(row.executed_at) if row.executed_at is not None else None,
        time_in_force=cast(Any, str(metrics.get("time_in_force") or "DAY")),
    )


def _validate_pct(value: Decimal, *, field_name: str) -> Decimal:
    if value <= ZERO or value > HUNDRED:
        raise ValueError(f"{field_name} должен быть в диапазоне (0; 100].")
    return q2(value)


class OrderDiffService:
    """Orchestrates risk settings, Order Diff creation/approval/rejection, and trade history."""

    def __init__(
        self,
        hub: MarketHub,
        session_factory: sessionmaker[Session],
        *,
        ml_service: StopNoiseAnalyzerProtocol | None = None,
        meta_model: PersonalMetaModelProtocol | None = None,
        news_radar: Any | None = None,
    ) -> None:
        self._hub = hub
        self._session_factory = session_factory
        self._ml_service = ml_service
        self._meta_model = meta_model
        self._news_radar = news_radar
        self._conditional_service: Any | None = None
        self._transaction_service: Any | None = None
        self._oto_service: Any | None = None
        self._operation_results: dict[str, dict[str, Any]] = {}
        self._operation_locks: dict[str, asyncio.Lock] = {}
        self._reconciliation: ReconciliationService | None = None
        self._price_bounds: dict[tuple[BrokerMode, str, str], tuple[datetime, Decimal]] = {}

    def set_reconciliation_service(self, service: ReconciliationService) -> None:
        self._reconciliation = service

    def set_conditional_service(self, service: Any) -> None:
        self._conditional_service = service

    def set_transaction_service(self, service: Any | None) -> None:
        self._transaction_service = service

    def set_oto_service(self, service: Any | None) -> None:
        self._oto_service = service

    def _log_tx(self, **kwargs: Any) -> None:
        if self._transaction_service is None:
            return
        fn = getattr(self._transaction_service, "record_transaction", None)
        if callable(fn):
            fn(**kwargs)

    def _guard_human_source(self, source: str, *, now_utc: datetime, operation: str) -> None:
        if is_human_order_source(source):
            return
        message = f"AI-to-Money: source='{source}' cannot execute {operation}."
        self._record_risk_audit(
            "ai_to_money_blocked", message, previous_value=operation, created_at=now_utc
        )
        raise OrderDiffConflictError("AI_TO_MONEY_BLOCKED")

    def _cached_operation(self, operation: str, key: str | None) -> dict[str, Any] | None:
        return self._operation_results.get(f"{operation}:{key}") if key else None

    def _cache_operation(self, operation: str, key: str, result: dict[str, Any]) -> dict[str, Any]:
        self._operation_results[f"{operation}:{key}"] = result
        return result

    def _lookup_active_news_shock(self, ticker: str) -> dict[str, Any] | None:
        if self._news_radar is None:
            return None
        get_shock = getattr(self._news_radar, "get_active_shock", None)
        if not callable(get_shock):
            return None
        try:
            shock = get_shock(ticker.upper().strip(), window_minutes=30)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Active news shock lookup skipped for %s: %s",
                ticker,
                redact_secrets(str(exc)),
            )
            return None
        if shock is None:
            return None
        if isinstance(shock, dict):
            raw = shock
        elif hasattr(shock, "model_dump"):
            raw = shock.model_dump(mode="json")
        else:
            raw = {
                "id": getattr(shock, "id", None),
                "title": getattr(shock, "title", None),
                "sentiment": getattr(shock, "sentiment", None),
                "impact_score": getattr(shock, "impact_score", None),
                "minutes_ago": getattr(shock, "minutes_ago", None),
                "category": getattr(shock, "category", None),
            }
        return {
            "id": raw.get("id"),
            "title": raw.get("title"),
            "sentiment": raw.get("sentiment"),
            "impact_score": raw.get("impact_score"),
            "minutes_ago": raw.get("minutes_ago"),
            "category": raw.get("category"),
        }

    def _pre_trade_inputs(
        self,
        ticker: str,
        portfolio: PortfolioSummary,
    ) -> tuple[Decimal | None, dict[str, Decimal]]:
        """Compute ATR and daily-return correlations vs open positions (pure Decimal)."""
        symbol = ticker.upper().strip()
        get_candles_fn = getattr(self._hub, "get_candles", None)
        if not callable(get_candles_fn):
            return None, {}
        try:
            own = list(get_candles_fn(symbol, Timeframe.D1, limit=90))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Pre-trade candles skipped for %s: %s", symbol, exc)
            return None, {}
        atr = average_true_range(own) if own else None
        corrs: dict[str, Decimal] = {}
        for pos in portfolio.positions:
            peer = pos.ticker.upper()
            if peer == symbol or pos.quantity == 0:
                continue
            try:
                peer_candles = list(get_candles_fn(peer, Timeframe.D1, limit=90))
            except Exception:  # noqa: BLE001
                continue
            corr = candle_correlation(own, peer_candles) if own and peer_candles else None
            if corr is not None:
                corrs[peer] = corr
        return atr, corrs

    def _apply_stop_noise(
        self,
        evaluation: OrderDiffEvaluation,
    ) -> tuple[list[RiskCheckItem], RiskCheckSeverity, dict[str, str | None]]:
        checks = list(evaluation.checks)
        noise_metrics: dict[str, str | None] = {}
        if (
            self._ml_service is None
            or evaluation.stop_loss is None
            or evaluation.entry_price <= ZERO
        ):
            return checks, evaluation.verdict, noise_metrics

        side_lit: Literal["buy", "sell"] = "buy" if evaluation.side == OrderSide.BUY else "sell"
        try:
            noise = self._ml_service.analyze_stop_noise(
                evaluation.ticker,
                evaluation.stop_loss,
                entry_price=evaluation.entry_price,
                side=side_lit,
            )
            prob_pct = float(noise.noise_hit_prob_pct)
            safe_stop = noise.safe_stop_price
            band_low = noise.noise_band_low
            band_high = noise.noise_band_high

            noise_metrics = {
                "stop_noise_prob_pct": _opt_dec_str(q2(Decimal(str(prob_pct)))),
                "safe_stop_price": _opt_dec_str(safe_stop),
                "noise_band_low": _opt_dec_str(band_low),
                "noise_band_high": _opt_dec_str(band_high),
            }
            if prob_pct > 55.0:
                checks.append(
                    RiskCheckItem(
                        code="STOP_IN_NOISE",
                        severity="WARN",
                        message=(
                            "Стоп внутри нормального рыночного шума "
                            f"(вероятность выбивания за 3 дн.: {prob_pct:.1f}%) — "
                            f"ориентир за шумом: {format(safe_stop, 'f')} ₽."
                        ),
                    )
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Stop noise check skipped for %s: %s",
                evaluation.ticker,
                redact_secrets(str(exc)),
            )
            return checks, evaluation.verdict, {}

        return checks, _compute_verdict(checks), noise_metrics

    def _apply_exchange_checks(
        self,
        evaluation: OrderDiffEvaluation,
        checks: list[RiskCheckItem],
        orderbook: Orderbook | None = None,
    ) -> tuple[list[RiskCheckItem], RiskCheckSeverity, dict[str, Any]]:
        wide_feed = getattr(self._hub, "_wide_feed", None)
        get_instrument = getattr(wide_feed, "get_instrument", None)
        wide = get_instrument(evaluation.ticker) if callable(get_instrument) else None
        exchange = build_exchange_spec(evaluation.ticker, wide)
        updated = list(checks)
        now = utc_now()
        session = classify_moex_session(now).session

        def fresh(stamp: datetime) -> bool:
            return (
                timedelta(0) <= now - stamp <= timedelta(minutes=2)
                and stamp.astimezone(MSK_TZ).date() == now.astimezone(MSK_TZ).date()
                and classify_moex_session(stamp).session == session
                # The broad MAIN classification includes the intraday clearing break.
                and (stamp.astimezone(MSK_TZ).hour >= 14) == (now.astimezone(MSK_TZ).hour >= 14)
                and (stamp.astimezone(MSK_TZ).strftime("%H:%M") >= "14:05")
                == (now.astimezone(MSK_TZ).strftime("%H:%M") >= "14:05")
            )

        def bounds(
            source: str, stamp: datetime | None, upper: Decimal | None, lower: Decimal | None
        ) -> tuple[Decimal | None, Decimal | None]:
            if upper is not None and (not upper.is_finite() or upper <= ZERO):
                upper = None
            if lower is not None and (not lower.is_finite() or lower <= ZERO):
                lower = None
            if upper is not None and lower is not None and lower > upper:
                upper = lower = None
            normalized = _ensure_utc(stamp) if stamp is not None else None
            result: list[Decimal | None] = []
            for side, value in (("upper", upper), ("lower", lower)):
                key = (
                    getattr(self._hub, "active_mode", BrokerMode.PAPER),
                    evaluation.ticker,
                    f"{source}:{side}",
                )
                cached = self._price_bounds.get(key)
                if cached is not None and not fresh(cached[0]):
                    self._price_bounds.pop(key)
                    cached = None
                if (
                    value is not None
                    and normalized is not None
                    and fresh(normalized)
                    and (cached is None or normalized >= cached[0])
                ):
                    if key not in self._price_bounds and len(self._price_bounds) >= 2048:
                        del self._price_bounds[next(iter(self._price_bounds))]
                    cached = self._price_bounds[key] = (normalized, value)
                result.append(cached[1] if cached is not None else None)
            return result[0], result[1]

        # ISS retains precedence. Never substitute stale prices or orderbook depth.
        iss_up, iss_down = bounds(
            "iss",
            exchange.market_data_updated_at,
            exchange.price_limit_up,
            exchange.price_limit_down,
        )
        book_up, book_down = bounds(
            "broker",
            orderbook.price_limits_as_of if orderbook is not None else None,
            orderbook.price_limit_up if orderbook is not None else None,
            orderbook.price_limit_down if orderbook is not None else None,
        )
        upper = iss_up if iss_up is not None else book_up
        lower = iss_down if iss_down is not None else book_down
        if (upper is not None and evaluation.entry_price > upper) or (
            lower is not None and evaluation.entry_price < lower
        ):
            updated.append(
                RiskCheckItem(
                    code="PRICE_LIMIT_BREACH",
                    severity="BLOCK",
                    message="Цена заявки находится за подтверждёнными планками MOEX.",
                    details={
                        "price": format(evaluation.entry_price, "f"),
                        "price_limit_up": _opt_dec_str(upper),
                        "price_limit_down": _opt_dec_str(lower),
                    },
                )
            )
        if not exchange.market_data_stale and exchange.is_discrete_auction is True:
            updated.append(
                RiskCheckItem(
                    code="DISCRETE_AUCTION",
                    severity="WARN",
                    message="MOEX подтверждает режим дискретного аукциона.",
                    details={"trading_status": exchange.trading_status},
                )
            )
        return updated, _compute_verdict(updated), exchange.model_dump(mode="json")

    def _apply_tif_checks(
        self,
        evaluation: OrderDiffEvaluation,
        checks: list[RiskCheckItem],
    ) -> tuple[list[RiskCheckItem], RiskCheckSeverity]:
        exchange = build_exchange_spec(evaluation.ticker, None)
        supported = list(exchange.supported_time_in_force)
        if self._hub.active_mode == BrokerMode.PAPER:
            supported.append("POST_ONLY")
        updated = list(checks)
        if evaluation.time_in_force not in supported or (
            evaluation.time_in_force in ("IOC", "FOK", "POST_ONLY")
            and evaluation.order_type != "LIMIT"
        ):
            updated.append(
                RiskCheckItem(
                    code="UNSUPPORTED_TIF",
                    severity="BLOCK",
                    message=(
                        f"Time-in-Force {evaluation.time_in_force} не поддерживается "
                        f"для {evaluation.order_type} активным брокером/площадкой."
                    ),
                    details={"supported_time_in_force": supported},
                )
            )
        return updated, _compute_verdict(updated)

    def _minutes_since_prev_trade(self, session: Session, now_utc: datetime) -> float | None:
        last_ts = session.execute(
            select(PaperTrade.executed_at)
            .order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if last_ts is None:
            return None
        delta_sec = (_ensure_utc(now_utc) - _ensure_utc(last_ts)).total_seconds()
        return max(0.0, round(delta_sec / 60.0, 2))

    def _extract_meta_market_features(
        self,
        ticker: str,
        entry_price: Decimal,
    ) -> tuple[float | None, float | None, float | None, str | None]:
        rvol_at_entry: float | None = None
        vwap_dist_pct: float | None = None
        ema20_dist_pct: float | None = None
        market_regime: str | None = None

        try:
            get_candles_fn = getattr(self._hub, "get_candles", None)
            if callable(get_candles_fn):
                candles = list(get_candles_fn(ticker, Timeframe.M5, limit=120))
                if not candles:
                    candles = list(get_candles_fn(ticker, Timeframe.D1, limit=60))
                if candles:
                    closes = [c.close for c in candles]
                    ema_series = compute_ema_series(closes, 20)
                    last_ema = ema_series[-1] if ema_series else None
                    if last_ema is not None and last_ema > ZERO and entry_price > ZERO:
                        ema20_dist_pct = round(
                            float((entry_price - last_ema) / last_ema * HUNDRED),
                            4,
                        )
                    try:
                        from src.domain.intraday import build_intraday_overlays

                        overlays = build_intraday_overlays(ticker, Timeframe.M5, candles)
                        raw_rvol = getattr(overlays, "rvol", None)
                        raw_vwap = getattr(overlays, "vwap", None)
                        if raw_rvol is not None:
                            rvol_at_entry = float(raw_rvol)
                        if raw_vwap is not None and raw_vwap > ZERO and entry_price > ZERO:
                            vwap_dist_pct = round(
                                float((entry_price - raw_vwap) / raw_vwap * HUNDRED),
                                4,
                            )
                    except (ImportError, Exception):  # noqa: BLE001
                        vols = [float(c.volume) for c in candles[-21:-1] if c.volume > ZERO]
                        if vols and candles[-1].volume > ZERO:
                            avg_v = sum(vols) / len(vols)
                            if avg_v > 0:
                                rvol_at_entry = round(float(candles[-1].volume) / avg_v, 3)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Meta market features skipped for %s: %s", ticker, exc)

        if self._ml_service is not None:
            try:
                get_regime_fn = getattr(self._ml_service, "get_ticker_regime", None)
                if callable(get_regime_fn):
                    reg = get_regime_fn(ticker)
                    if reg is not None:
                        raw_reg = getattr(reg, "regime", None)
                        market_regime = str(raw_reg) if raw_reg is not None else None
            except Exception as exc:  # noqa: BLE001
                logger.debug("Meta regime lookup skipped for %s: %s", ticker, exc)

        return rvol_at_entry, vwap_dist_pct, ema20_dist_pct, market_regime

    def _apply_personal_meta(
        self,
        evaluation: OrderDiffEvaluation,
        effective_now: datetime,
        trades_today: int,
        session: Session,
        *,
        checks: list[RiskCheckItem] | None = None,
    ) -> tuple[list[RiskCheckItem], RiskCheckSeverity, dict[str, Any] | None]:
        result_checks = list(checks) if checks is not None else list(evaluation.checks)
        if self._meta_model is None or not getattr(self._meta_model, "is_trained", False):
            return result_checks, _compute_verdict(result_checks), None

        utc_now_dt = _ensure_utc(effective_now)
        msk_dt = utc_now_dt.astimezone(MSK_TZ)
        session_info = classify_moex_session(utc_now_dt)
        meta = DEFAULT_TICKER_META.get(evaluation.ticker.upper())
        asset_class = meta.asset_class if meta is not None else "stock"

        rvol_at_entry, vwap_dist_pct, ema20_dist_pct, market_regime = (
            self._extract_meta_market_features(evaluation.ticker, evaluation.entry_price)
        )
        minutes_since_prev = self._minutes_since_prev_trade(session, utc_now_dt)
        prev_losses_streak = self._count_consecutive_losses(session)

        commission_to_gross_ratio: float | None = None
        if evaluation.potential_profit_rub is not None and evaluation.potential_profit_rub > ZERO:
            commission_to_gross_ratio = round(
                float(evaluation.total_friction_rub / evaluation.potential_profit_rub),
                4,
            )

        features: dict[str, Any] = {
            "session_phase": session_info.session,
            "hour_msk": msk_dt.hour,
            "weekday": msk_dt.weekday(),
            "asset_class": asset_class,
            "side": evaluation.side.value,
            "rvol_at_entry": rvol_at_entry,
            "vwap_dist_pct": vwap_dist_pct,
            "ema20_dist_pct": ema20_dist_pct,
            "market_regime": market_regime,
            "minutes_since_prev_trade": minutes_since_prev,
            "prev_losses_streak": prev_losses_streak,
            "trades_today_before": trades_today,
            "commission_to_gross_ratio": commission_to_gross_ratio,
        }

        try:
            prediction = self._meta_model.predict_trade_edge(features)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Personal meta-model check skipped for %s: %s",
                evaluation.ticker,
                redact_secrets(str(exc)),
            )
            return result_checks, _compute_verdict(result_checks), None

        if not isinstance(prediction, dict):
            return result_checks, _compute_verdict(result_checks), None

        raw_prob = prediction.get("win_prob_pct")
        if raw_prob is not None:
            try:
                prob = float(raw_prob)
                if prob < 42.0:
                    result_checks.append(
                        RiskCheckItem(
                            code="LOW_PERSONAL_EDGE",
                            severity="WARN",
                            message=(
                                "По твоей истории похожие входы часто убыточны — "
                                f"личный ML-скор {prob:.0f}%."
                            ),
                        )
                    )
            except (TypeError, ValueError):
                pass

        return result_checks, _compute_verdict(result_checks), dict(prediction)

    def _get_or_create_risk_row(self, session: Session) -> RiskSetting:
        row = session.execute(select(RiskSetting).order_by(RiskSetting.id.asc())).scalars().first()
        if row is None:
            row = RiskSetting(
                trading_halted=False,
                max_position_pct=DEFAULT_MAX_POSITION_WEIGHT_PCT,
                max_position_weight_pct=DEFAULT_MAX_POSITION_WEIGHT_PCT,
                max_risk_per_trade_pct=DEFAULT_MAX_RISK_PER_TRADE_PCT,
                daily_loss_limit_pct=DEFAULT_DAILY_LOSS_LIMIT_PCT,
                max_daily_loss_rub=DEFAULT_MAX_DAILY_LOSS_RUB,
                max_trades_per_day=DEFAULT_MAX_TRADES_PER_DAY,
                cooldown_losses_trigger=DEFAULT_COOLDOWN_LOSSES_TRIGGER,
                cooldown_minutes=DEFAULT_COOLDOWN_MINUTES,
                cooldown_until_utc=None,
                stock_commission_pct=DEFAULT_STOCK_COMMISSION_PCT,
                futures_commission_pct=DEFAULT_FUTURES_COMMISSION_PCT,
                block_overnight_warn=True,
                antitilt_enabled=True,
                updated_at=utc_now(),
                reason=None,
            )
            session.add(row)
            session.flush()
        return row

    def _count_trades_today_msk(self, session: Session, now_utc: datetime) -> int:
        today_msk = _ensure_utc(now_utc).astimezone(MSK_TZ).date()
        rows = session.execute(select(PaperTrade.executed_at)).scalars().all()
        return sum(1 for ts in rows if _ensure_utc(ts).astimezone(MSK_TZ).date() == today_msk)

    def _count_consecutive_losses(self, session: Session) -> int:
        rows = (
            session.execute(
                select(PaperTrade.realized_pnl_rub)
                .where(PaperTrade.realized_pnl_rub.is_not(None))
                .order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        streak = 0
        for pnl in rows:
            if pnl is not None and pnl < ZERO:
                streak += 1
            else:
                break
        return streak

    def _maybe_trigger_cooldown(self, session: Session, now_utc: datetime) -> bool:
        row = self._get_or_create_risk_row(session)
        if not bool(row.antitilt_enabled):
            # Master anti-tilt toggle off: never arm a new cooldown while disabled.
            return False
        effective_now = _ensure_utc(now_utc)
        if row.cooldown_until_utc is not None and effective_now < _ensure_utc(
            row.cooldown_until_utc
        ):
            return False
        losses = self._count_consecutive_losses(session)
        if losses >= int(row.cooldown_losses_trigger):
            until = effective_now + timedelta(minutes=int(row.cooldown_minutes))
            row.cooldown_until_utc = until
            row.updated_at = effective_now
            session.add(
                RiskAuditEvent(
                    event_type="cooldown_triggered",
                    reason=(
                        f"Анти-тильт: {losses} убыточных закрытий подряд "
                        f"(пауза {int(row.cooldown_minutes)} мин)."
                    ),
                    previous_value=None,
                    created_at=effective_now,
                )
            )
            return True
        return False

    def get_session_status(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Return MOEX MSK session classification with anti-tilt and trade-count state."""
        effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        status = classify_moex_session(effective_now)
        with self._session_factory() as session:
            row = self._get_or_create_risk_row(session)
            session.commit()
            session.refresh(row)
            limits = _record_to_limits(row)
            trades_today = self._count_trades_today_msk(session, effective_now)
            consecutive_losses = self._count_consecutive_losses(session)

        cooldown_until = (
            _ensure_utc(limits.cooldown_until_utc)
            if limits.cooldown_until_utc is not None
            else None
        )
        cooldown_active = (
            limits.antitilt_enabled
            and cooldown_until is not None
            and effective_now < cooldown_until
        )
        cooldown_remaining_seconds = (
            max(0, int((cooldown_until - effective_now).total_seconds()))
            if cooldown_active and cooldown_until is not None
            else 0
        )
        return {
            **status.model_dump(mode="json"),
            "trades_today": trades_today,
            "max_trades_per_day": limits.max_trades_per_day,
            "antitilt_enabled": limits.antitilt_enabled,
            "cooldown_active": cooldown_active,
            "cooldown_until_utc": cooldown_until.isoformat() if cooldown_until else None,
            "cooldown_remaining_seconds": cooldown_remaining_seconds,
            "consecutive_losses": consecutive_losses,
            "cooldown_losses_trigger": limits.cooldown_losses_trigger,
            "cooldown_minutes": limits.cooldown_minutes,
        }

    def reset_cooldown(self, reason: str, *, now_utc: datetime | None = None) -> RiskLimits:
        """Explicitly clear active anti-tilt cooldown with mandatory audit reason."""
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("Необходимо указать причину сброса анти-тильт паузы (cooldown).")
        effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        with self._session_factory() as session:
            row = self._get_or_create_risk_row(session)
            prev_val = (
                _ensure_utc(row.cooldown_until_utc).isoformat()
                if row.cooldown_until_utc is not None
                else None
            )
            row.cooldown_until_utc = None
            row.updated_at = effective_now
            session.add(
                RiskAuditEvent(
                    event_type="cooldown_reset",
                    reason=clean_reason,
                    previous_value=prev_val,
                    created_at=effective_now,
                )
            )
            session.commit()
            session.refresh(row)
            return _record_to_limits(row)

    def get_risk_settings(self) -> RiskLimits:
        """Return active risk limits and Kill Switch state from SQLite."""
        with self._session_factory() as session:
            row = self._get_or_create_risk_row(session)
            session.commit()
            session.refresh(row)
            return _record_to_limits(row)

    def update_risk_settings(
        self,
        *,
        max_risk_per_trade_pct: Decimal | None = None,
        max_position_weight_pct: Decimal | None = None,
        daily_loss_limit_pct: Decimal | None = None,
        max_daily_loss_rub: Decimal | None = None,
        max_trades_per_day: int | None = None,
        cooldown_losses_trigger: int | None = None,
        cooldown_minutes: int | None = None,
        cooldown_until_utc: datetime | None = None,
        stock_commission_pct: Decimal | None = None,
        futures_commission_pct: Decimal | None = None,
        block_overnight_warn: bool | None = None,
        antitilt_enabled: bool | None = None,
        antitilt_reason: str | None = None,
    ) -> RiskLimits:
        """Validate and persist updated risk limits, keeping ``max_position_pct`` synced.

        Toggling ``antitilt_enabled`` records an audited
        ``RiskAuditEvent(event_type="antitilt_toggled")`` with old/new values and
        the optional operator reason; no other limit is affected.
        """
        validated_risk = (
            _validate_pct(max_risk_per_trade_pct, field_name="max_risk_per_trade_pct")
            if max_risk_per_trade_pct is not None
            else None
        )
        validated_weight = (
            _validate_pct(max_position_weight_pct, field_name="max_position_weight_pct")
            if max_position_weight_pct is not None
            else None
        )
        validated_daily_pct = (
            _validate_pct(daily_loss_limit_pct, field_name="daily_loss_limit_pct")
            if daily_loss_limit_pct is not None
            else None
        )
        validated_daily_rub: Decimal | None = None
        if max_daily_loss_rub is not None:
            if max_daily_loss_rub <= ZERO:
                raise ValueError("max_daily_loss_rub должен быть больше нуля.")
            validated_daily_rub = q2(max_daily_loss_rub)

        if max_trades_per_day is not None and not (1 <= max_trades_per_day <= 500):
            raise ValueError("max_trades_per_day должен быть в диапазоне [1; 500].")
        if cooldown_losses_trigger is not None and not (1 <= cooldown_losses_trigger <= 50):
            raise ValueError("cooldown_losses_trigger должен быть в диапазоне [1; 50].")
        if cooldown_minutes is not None and not (1 <= cooldown_minutes <= 1440):
            raise ValueError("cooldown_minutes должен быть в диапазоне [1; 1440].")

        validated_stock_comm: Decimal | None = None
        if stock_commission_pct is not None:
            if stock_commission_pct < ZERO or stock_commission_pct >= HUNDRED:
                raise ValueError("stock_commission_pct должен быть в диапазоне [0; 100).")
            validated_stock_comm = q2(stock_commission_pct)

        validated_fut_comm: Decimal | None = None
        if futures_commission_pct is not None:
            if futures_commission_pct < ZERO or futures_commission_pct >= HUNDRED:
                raise ValueError("futures_commission_pct должен быть в диапазоне [0; 100).")
            validated_fut_comm = q2(futures_commission_pct)

        with self._session_factory() as session:
            row = self._get_or_create_risk_row(session)
            previous_antitilt = bool(row.antitilt_enabled)
            if validated_risk is not None:
                row.max_risk_per_trade_pct = validated_risk
            if validated_weight is not None:
                row.max_position_weight_pct = validated_weight
                row.max_position_pct = validated_weight
            if validated_daily_pct is not None:
                row.daily_loss_limit_pct = validated_daily_pct
            if validated_daily_rub is not None:
                row.max_daily_loss_rub = validated_daily_rub
            if max_trades_per_day is not None:
                row.max_trades_per_day = int(max_trades_per_day)
            if cooldown_losses_trigger is not None:
                row.cooldown_losses_trigger = int(cooldown_losses_trigger)
            if cooldown_minutes is not None:
                row.cooldown_minutes = int(cooldown_minutes)
            if cooldown_until_utc is not None:
                row.cooldown_until_utc = _ensure_utc(cooldown_until_utc)
            if validated_stock_comm is not None:
                row.stock_commission_pct = validated_stock_comm
            if validated_fut_comm is not None:
                row.futures_commission_pct = validated_fut_comm
            if block_overnight_warn is not None:
                row.block_overnight_warn = bool(block_overnight_warn)
            if antitilt_enabled is not None:
                row.antitilt_enabled = bool(antitilt_enabled)
                if row.antitilt_enabled != previous_antitilt:
                    clean_reason = (antitilt_reason or "").strip()[:500]
                    state_label = "включён" if row.antitilt_enabled else "отключён"
                    audit_reason = (
                        f"Анти-тильт {state_label}: {previous_antitilt} → {row.antitilt_enabled}."
                    )
                    if clean_reason:
                        audit_reason = f"{audit_reason} Причина: {clean_reason}"
                    session.add(
                        RiskAuditEvent(
                            event_type="antitilt_toggled",
                            reason=redact_secrets(audit_reason),
                            previous_value=str(previous_antitilt),
                            created_at=utc_now(),
                        )
                    )
            row.updated_at = utc_now()
            session.commit()
            session.refresh(row)
            return _record_to_limits(row)

    async def _resolve_risk_orderbook(self, ticker: str) -> Orderbook | None:
        try:
            return await self._hub.get_orderbook(ticker, depth=5)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Risk orderbook lookup skipped for %s: %s", ticker, redact_secrets(str(exc))
            )
        return None

    @staticmethod
    def _risk_spread_abs(orderbook: Orderbook | None) -> Decimal | None:
        if (
            orderbook is not None
            and orderbook.spread_abs is not None
            and orderbook.spread_abs > ZERO
        ):
            return q2(orderbook.spread_abs)
        return None

    async def _resolve_entry_price(
        self,
        ticker: str,
        portfolio: PortfolioSummary,
    ) -> Decimal | None:
        symbol = ticker.upper().strip()
        quotes, _ = await self._hub.refresh_quotes()
        for quote in quotes:
            if (
                quote.ticker.upper() == symbol
                and quote.last_price is not None
                and quote.last_price > ZERO
            ):
                return q2(quote.last_price)
        for pos in portfolio.positions:
            if (
                pos.ticker.upper() == symbol
                and pos.last_price is not None
                and pos.last_price > ZERO
            ):
                return q2(pos.last_price)
        fallback = FALLBACK_PRICES.get(symbol)
        return q2(fallback) if fallback is not None and fallback > ZERO else None

    def _load_open_stop_prices(self, portfolio: PortfolioSummary) -> dict[str, Decimal]:
        """Collect known protective stop prices from ACTIVE conditional orders & recent diffs."""
        stops: dict[str, Decimal] = {}
        open_syms = {p.ticker.upper(): p.quantity for p in portfolio.positions if p.quantity != 0}
        if not open_syms:
            return stops
        with self._session_factory() as session:
            # 1) Prefer ACTIVE conditional orders (STOP_LIMIT / OCO STOP_LOSS / TRAILING_STOP).
            try:
                from src.db.quik_store import ConditionalOrderRecord

                cond_rows = (
                    session.execute(
                        select(ConditionalOrderRecord).where(
                            ConditionalOrderRecord.status == "ACTIVE",
                            ConditionalOrderRecord.ticker.in_(list(open_syms.keys())),
                        )
                    )
                    .scalars()
                    .all()
                )
                for crow in cond_rows:
                    sym = crow.ticker.upper()
                    qty = open_syms.get(sym, 0)
                    is_protective = crow.oco_leg in (None, "STOP_LOSS")
                    if is_protective and (
                        (qty > 0 and crow.side == "sell") or (qty < 0 and crow.side == "buy")
                    ):
                        stops[sym] = crow.trigger_price
            except Exception as exc:  # noqa: BLE001
                logger.debug("Active conditional stop lookup skipped: %s", exc)

            # 2) Fallback to most recent APPROVED_EXECUTED diff with stop_loss for missing tickers.
            missing = [sym for sym in open_syms if sym not in stops]
            if missing:
                diff_rows = (
                    session.execute(
                        select(OrderDiffRecord)
                        .where(
                            OrderDiffRecord.status == "APPROVED_EXECUTED",
                            OrderDiffRecord.ticker.in_(missing),
                            OrderDiffRecord.stop_loss.is_not(None),
                        )
                        .order_by(
                            OrderDiffRecord.executed_at.desc(),
                            OrderDiffRecord.created_at.desc(),
                        )
                    )
                    .scalars()
                    .all()
                )
                for drow in diff_rows:
                    sym = drow.ticker.upper()
                    if sym in stops or drow.stop_loss is None or drow.stop_loss <= ZERO:
                        continue
                    qty = open_syms.get(sym, 0)
                    if (qty > 0 and drow.side == "buy") or (qty < 0 and drow.side == "sell"):
                        stops[sym] = drow.stop_loss
        return stops

    async def preview_risk_size(
        self,
        req: RiskSizeRequest | Mapping[str, Any],
        *,
        now_utc: datetime | None = None,
    ) -> RiskSizeResponse:
        """Stateless exact Decimal Risk-First sizing preview against current portfolio & limits."""
        parsed = req if isinstance(req, RiskSizeRequest) else RiskSizeRequest.model_validate(req)
        portfolio = await self._hub.get_portfolio()
        limits = self.get_risk_settings()
        portfolio.trading_halted = limits.trading_halted
        effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        stop_prices = self._load_open_stop_prices(portfolio)
        open_risk_rub = compute_open_positions_risk_rub(portfolio.positions, stop_prices)
        return calculate_risk_size(
            parsed,
            portfolio,
            limits,
            open_positions_risk_rub=open_risk_rub,
            now_utc=effective_now,
        )

    async def create_diff(
        self,
        req: OrderDiffRequest | Mapping[str, Any],
        *,
        now_utc: datetime | None = None,
    ) -> OrderDiffView:
        """Evaluate and persist a DRAFT Order Diff without executing any order."""
        parsed = req if isinstance(req, OrderDiffRequest) else OrderDiffRequest.model_validate(req)
        portfolio = await self._hub.get_portfolio()
        limits = self.get_risk_settings()
        portfolio.trading_halted = limits.trading_halted

        resolved_price: Decimal | None = None
        if parsed.entry_price is None and parsed.limit_price is None:
            resolved_price = await self._resolve_entry_price(parsed.ticker, portfolio)

        effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        orderbook = await self._resolve_risk_orderbook(parsed.ticker)
        spread_abs = self._risk_spread_abs(orderbook)
        pre_atr, pre_corrs = self._pre_trade_inputs(parsed.ticker, portfolio)
        active_news_shock = self._lookup_active_news_shock(parsed.ticker)
        meta = DEFAULT_TICKER_META.get(parsed.ticker.upper())
        with self._session_factory() as session:
            trades_today = self._count_trades_today_msk(session, effective_now)
        open_risk_rub = compute_open_positions_risk_rub(
            portfolio.positions, self._load_open_stop_prices(portfolio)
        )

        evaluation = evaluate_order_diff(
            parsed,
            portfolio,
            limits,
            resolved_entry_price=resolved_price,
            now_utc=effective_now,
            trades_today_count=trades_today,
            spread_abs=spread_abs,
            short_allowed=meta.short_allowed if meta is not None else False,
            active_news_shock=active_news_shock,
            open_positions_risk_rub=open_risk_rub,
            atr=pre_atr,
            correlations=pre_corrs,
        )
        evaluation.time_in_force = parsed.time_in_force
        checks, verdict, noise_metrics = self._apply_stop_noise(evaluation)
        checks, verdict = self._apply_tif_checks(evaluation, checks)
        checks, verdict, exchange_spec = self._apply_exchange_checks(evaluation, checks, orderbook)
        if evaluation.pre_trade_checks is None:
            evaluation.pre_trade_checks = {}
        evaluation.pre_trade_checks["exchange"] = exchange_spec
        with self._session_factory() as session:
            checks, verdict, personal_meta = self._apply_personal_meta(
                evaluation,
                effective_now,
                trades_today,
                session,
                checks=checks,
            )

        now = utc_now()
        diff_id = f"diff-{uuid.uuid4().hex[:12]}"
        record = OrderDiffRecord(
            id=diff_id,
            broker_mode=self._hub.active_mode.value,
            account_id=getattr(self._hub.active_broker, "account_id", None),
            source=(parsed.source or "manual").strip() or "manual",
            ticker=evaluation.ticker,
            side=evaluation.side.value,
            order_type=evaluation.order_type,
            limit_price=evaluation.limit_price,
            lots=evaluation.lots,
            quantity=evaluation.quantity,
            lot_size=evaluation.lot_size,
            entry_price=evaluation.entry_price,
            stop_loss=evaluation.stop_loss,
            take_profit=evaluation.take_profit,
            risk_pct=evaluation.risk_pct,
            risk_rub=evaluation.risk_rub,
            status="DRAFT",
            verdict=verdict,
            before_after_json=_serialize_before_after(
                evaluation,
                stop_noise_metrics=noise_metrics,
                personal_meta=personal_meta,
                active_news_shock=evaluation.active_news_shock,
                pre_trade_checks=evaluation.pre_trade_checks,
            ),
            checks_json=_serialize_checks(checks),
            execution_json=None,
            reason=parsed.reason,
            created_at=now,
            updated_at=now,
            executed_at=None,
        )
        with self._session_factory() as session:
            session.add(record)
            session.commit()
            session.refresh(record)
            return _record_to_view(record)

    def list_diffs(
        self,
        *,
        status: str | None = None,
        ticker: str | None = None,
        limit: int = 50,
    ) -> list[OrderDiffView]:
        """List persisted Order Diffs newest first."""
        clamped_limit = min(max(limit, 1), 200)
        stmt = select(OrderDiffRecord)
        if status and status.strip():
            stmt = stmt.where(OrderDiffRecord.status == status.upper().strip())
        if ticker and ticker.strip():
            stmt = stmt.where(OrderDiffRecord.ticker == ticker.upper().strip())
        stmt = stmt.order_by(OrderDiffRecord.created_at.desc(), OrderDiffRecord.id.desc()).limit(
            clamped_limit
        )
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
            return [_record_to_view(row) for row in rows]

    def get_diff(self, diff_id: str) -> OrderDiffView | None:
        """Fetch a single Order Diff by ID, or ``None`` if absent."""
        with self._session_factory() as session:
            row = session.get(OrderDiffRecord, diff_id)
            if row is None:
                return None
            return _record_to_view(row)

    async def approve_diff(
        self,
        diff_id: str,
        *,
        now_utc: datetime | None = None,
    ) -> OrderDiffView:
        """Re-validate a DRAFT Order Diff and execute atomically (DRAFT->EXECUTING->APPROVED)."""
        claim_now = utc_now()
        with self._session_factory() as session:
            # Atomic compare-and-swap prevents concurrent double-execution of the same DRAFT.
            claim_res = session.execute(
                update(OrderDiffRecord)
                .where(OrderDiffRecord.id == diff_id, OrderDiffRecord.status == "DRAFT")
                .values(status="EXECUTING", updated_at=claim_now)
            )
            session.commit()
            row = session.get(OrderDiffRecord, diff_id)
            if row is None:
                raise OrderDiffNotFoundError(f"Черновик заявки {diff_id} не найден.")
            if getattr(claim_res, "rowcount", 0) != 1:
                raise OrderDiffConflictError(
                    f"Черновик {diff_id} уже обработан или исполняется (статус: {row.status})."
                )
            recheck_req = OrderDiffRequest(
                ticker=row.ticker,
                side=OrderSide(row.side),
                order_type=cast(OrderType, (row.order_type or "MARKET").upper()),
                limit_price=row.limit_price,
                entry_price=row.entry_price if row.entry_price > ZERO else None,
                stop_loss=row.stop_loss,
                take_profit=row.take_profit,
                lots=row.lots,
                source=row.source,
                reason=row.reason,
                time_in_force=cast(
                    Any,
                    json.loads(row.before_after_json)
                    .get("metrics", {})
                    .get("time_in_force", "DAY"),
                ),
            )

        def _release_claim_to_draft() -> None:
            with self._session_factory() as release_session:
                release_session.execute(
                    update(OrderDiffRecord)
                    .where(OrderDiffRecord.id == diff_id, OrderDiffRecord.status == "EXECUTING")
                    .values(status="DRAFT", updated_at=utc_now())
                )
                release_session.commit()

        try:
            portfolio = (
                await self._hub.get_portfolio(fresh=True)
                if isinstance(getattr(self._hub, "active_broker", None), TInvestAdapter)
                else await self._hub.get_portfolio()
            )
            limits = self.get_risk_settings()
            portfolio.trading_halted = limits.trading_halted
            active_mode = self._hub.active_mode
            portfolio.broker_mode = active_mode

            # AI-to-Money Wall: in tinvest_live only explicit human orders are ever permitted.
            if active_mode == BrokerMode.TINVEST_LIVE and not is_human_order_source(
                recheck_req.source
            ):
                block_msg = (
                    f"AI-to-Money: в режиме tinvest_live запрещено исполнение заявок "
                    f"из источника '{recheck_req.source}'."
                )
                with self._session_factory() as block_session:
                    row_blk = block_session.get(OrderDiffRecord, diff_id)
                    if row_blk is not None:
                        row_blk.status = "DRAFT"
                        row_blk.updated_at = utc_now()
                    block_session.add(
                        RiskAuditEvent(
                            event_type="ai_to_money_blocked",
                            reason=block_msg,
                            previous_value=diff_id,
                            created_at=utc_now(),
                        )
                    )
                    block_session.commit()
                    blk_view = _record_to_view(row_blk) if row_blk is not None else None
                if blk_view is not None:
                    self._log_tx(
                        broker_mode=active_mode.value,
                        account_id=getattr(self._hub.active_broker, "account_id", None),
                        source=recheck_req.source,
                        action="RISK_BLOCK",
                        ticker=recheck_req.ticker,
                        side=recheck_req.side.value,
                        lots=recheck_req.lots,
                        requested_price=recheck_req.limit_price or recheck_req.entry_price,
                        status="BLOCKED_RISK",
                        error_code="AI_TO_MONEY_BLOCKED",
                        error_message=block_msg,
                        idempotency_key=diff_id,
                    )
                    raise OrderDiffBlockedError(block_msg, blk_view)
                raise OrderDiffConflictError(block_msg)

            resolved_price: Decimal | None = None
            if recheck_req.entry_price is None:
                resolved_price = await self._resolve_entry_price(recheck_req.ticker, portfolio)

            effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
            orderbook = await self._resolve_risk_orderbook(recheck_req.ticker)
            spread_abs = self._risk_spread_abs(orderbook)
            pre_atr, pre_corrs = self._pre_trade_inputs(recheck_req.ticker, portfolio)
            active_news_shock = self._lookup_active_news_shock(recheck_req.ticker)
            meta = DEFAULT_TICKER_META.get(recheck_req.ticker.upper())
            with self._session_factory() as session:
                trades_today = self._count_trades_today_msk(session, effective_now)
            open_risk_rub = compute_open_positions_risk_rub(
                portfolio.positions, self._load_open_stop_prices(portfolio)
            )

            evaluation = evaluate_order_diff(
                recheck_req,
                portfolio,
                limits,
                resolved_entry_price=resolved_price,
                now_utc=effective_now,
                trades_today_count=trades_today,
                spread_abs=spread_abs,
                short_allowed=meta.short_allowed if meta is not None else False,
                active_news_shock=active_news_shock,
                open_positions_risk_rub=open_risk_rub,
                atr=pre_atr,
                correlations=pre_corrs,
            )
            evaluation.time_in_force = recheck_req.time_in_force
            checks, verdict, noise_metrics = self._apply_stop_noise(evaluation)
            checks, verdict = self._apply_tif_checks(evaluation, checks)
            checks, verdict, exchange_spec = self._apply_exchange_checks(
                evaluation, checks, orderbook
            )
            if evaluation.pre_trade_checks is None:
                evaluation.pre_trade_checks = {}
            evaluation.pre_trade_checks["exchange"] = exchange_spec

            now = utc_now()
            with self._session_factory() as session:
                checks, verdict, personal_meta = self._apply_personal_meta(
                    evaluation,
                    effective_now,
                    trades_today,
                    session,
                    checks=checks,
                )
                row = session.get(OrderDiffRecord, diff_id)
                if row is None:
                    raise OrderDiffNotFoundError(f"Черновик заявки {diff_id} не найден.")
                row.broker_mode = active_mode.value
                row.verdict = verdict
                row.risk_rub = evaluation.risk_rub
                row.risk_pct = evaluation.risk_pct
                row.before_after_json = _serialize_before_after(
                    evaluation,
                    stop_noise_metrics=noise_metrics,
                    personal_meta=personal_meta,
                    active_news_shock=evaluation.active_news_shock,
                    pre_trade_checks=evaluation.pre_trade_checks,
                )
                row.checks_json = _serialize_checks(checks)
                if verdict == "BLOCK":
                    row.status = "DRAFT"
                    block_msgs = [c.message for c in checks if c.severity == "BLOCK"]
                    session.add(
                        RiskAuditEvent(
                            event_type="order_blocked",
                            reason=(
                                f"{evaluation.ticker} {evaluation.side.value.upper()} "
                                f"({evaluation.lots} л.): "
                                + "; ".join(block_msgs or ["Заявка заблокирована риск-контролем."])
                            ),
                            previous_value=diff_id,
                            created_at=now,
                        )
                    )
                elif verdict == "WARN":
                    warn_msgs = [c.message for c in checks if c.severity == "WARN"]
                    session.add(
                        RiskAuditEvent(
                            event_type="order_warn",
                            reason=(
                                f"{evaluation.ticker} {evaluation.side.value.upper()} "
                                f"({evaluation.lots} л.): " + "; ".join(warn_msgs)
                            ),
                            previous_value=diff_id,
                            created_at=now,
                        )
                    )
                row.updated_at = now
                session.commit()
                session.refresh(row)
                updated_view = _record_to_view(row)

            if verdict == "BLOCK":
                first_block = next(
                    (c.message for c in checks if c.severity == "BLOCK"),
                    "Заявка заблокирована риск-контролем.",
                )
                block_code = next(
                    (c.code for c in checks if c.severity == "BLOCK"),
                    "RISK_BLOCK",
                )
                self._log_tx(
                    broker_mode=active_mode.value,
                    account_id=getattr(self._hub.active_broker, "account_id", None),
                    source=recheck_req.source,
                    action="RISK_BLOCK",
                    ticker=evaluation.ticker,
                    side=evaluation.side.value,
                    lots=evaluation.lots,
                    requested_price=evaluation.limit_price or evaluation.entry_price,
                    reference_price=resolved_price or evaluation.entry_price,
                    status="BLOCKED_RISK",
                    error_code=block_code,
                    error_message=first_block,
                    idempotency_key=diff_id,
                )
                raise OrderDiffBlockedError(first_block, updated_view)
            if self._hub.is_trading_halted():
                self._log_tx(
                    broker_mode=active_mode.value,
                    account_id=getattr(self._hub.active_broker, "account_id", None),
                    source=recheck_req.source,
                    action="RISK_BLOCK",
                    ticker=evaluation.ticker,
                    side=evaluation.side.value,
                    lots=evaluation.lots,
                    requested_price=evaluation.limit_price or evaluation.entry_price,
                    reference_price=resolved_price or evaluation.entry_price,
                    status="BLOCKED_RISK",
                    error_code="KILL_SWITCH",
                    error_message="Kill Switch активен — отправка заявки отменена.",
                    idempotency_key=diff_id,
                )
                raise OrderDiffBlockedError(
                    "Kill Switch активен — отправка заявки отменена.", updated_view
                )

            ref_px = resolved_price or evaluation.entry_price
            req_px = (
                evaluation.limit_price
                if evaluation.order_type == "LIMIT"
                else evaluation.entry_price
            )
            tx_action = "PLACE_LIMIT" if evaluation.order_type == "LIMIT" else "PLACE_MARKET"
            started = time.perf_counter()
            try:
                order_result = await self._hub.active_broker.place_order(
                    OrderRequest(
                        ticker=evaluation.ticker,
                        side=evaluation.side,
                        lots=evaluation.lots,
                        order_type=evaluation.order_type,
                        limit_price=evaluation.limit_price,
                        price=req_px,
                        diff_id=diff_id,
                        client_order_id=diff_id,
                        reduce_only=evaluation.is_reducing_position,
                        reference_price=ref_px,
                        time_in_force=evaluation.time_in_force,
                    )
                )
            except ReadOnlyBrokerError as exc:
                latency_ms = int((time.perf_counter() - started) * 1000)
                self._log_tx(
                    broker_mode=active_mode.value,
                    account_id=getattr(self._hub.active_broker, "account_id", None),
                    source=recheck_req.source,
                    action=tx_action,
                    ticker=evaluation.ticker,
                    side=evaluation.side.value,
                    lots=evaluation.lots,
                    requested_price=req_px,
                    reference_price=ref_px,
                    latency_ms=latency_ms,
                    status="REJECTED",
                    error_code="READONLY_BROKER",
                    error_message=str(exc),
                    idempotency_key=diff_id,
                )
                raise
            except Exception as exc:
                latency_ms = int((time.perf_counter() - started) * 1000)
                self._log_tx(
                    broker_mode=active_mode.value,
                    account_id=getattr(self._hub.active_broker, "account_id", None),
                    source=recheck_req.source,
                    action=tx_action,
                    ticker=evaluation.ticker,
                    side=evaluation.side.value,
                    lots=evaluation.lots,
                    requested_price=req_px,
                    reference_price=ref_px,
                    latency_ms=latency_ms,
                    status="ERROR" if not isinstance(exc, BrokerError) else "REJECTED",
                    error_code=type(exc).__name__,
                    error_message=str(exc),
                    idempotency_key=diff_id,
                )
                raise
            latency_ms = int((time.perf_counter() - started) * 1000)
            res_status = str(order_result.status or "").upper()
            tx_status = (
                "FILLED"
                if res_status == "FILLED"
                else ("PARTIAL" if res_status == "PARTIAL" else "ACCEPTED")
            )
            self._log_tx(
                broker_mode=active_mode.value,
                account_id=getattr(self._hub.active_broker, "account_id", None),
                source=recheck_req.source,
                action=tx_action,
                ticker=evaluation.ticker,
                side=evaluation.side.value,
                lots=evaluation.lots,
                requested_price=req_px,
                reference_price=ref_px,
                filled_price=order_result.price if res_status == "FILLED" else None,
                latency_ms=latency_ms,
                status=tx_status,
                broker_order_id=order_result.order_id,
                idempotency_key=diff_id,
            )

        except OrderDiffBlockedError:
            raise
        except Exception:
            _release_claim_to_draft()
            raise
        if order_result.status == "ACTIVE":
            self._hub.push_order_update(
                OrderUpdateEvent(
                    event="PLACED",
                    order_id=order_result.order_id,
                    ticker=order_result.ticker,
                    side=order_result.side,
                    order_type=evaluation.order_type,
                    lots=order_result.lots,
                    quantity=order_result.quantity,
                    price=order_result.price,
                    status="ACTIVE",
                    ts=_ensure_utc(order_result.executed_at),
                    message=(
                        f"Выставлена лимитная заявка {order_result.side.value.upper()} "
                        f"{order_result.ticker} ({order_result.lots} лот., "
                        f"{order_result.price} ₽)."
                    ),
                )
            )

        exec_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        with self._session_factory() as session:
            row = session.get(OrderDiffRecord, diff_id)
            if row is None:
                raise OrderDiffNotFoundError(f"Черновик заявки {diff_id} не найден.")
            row.status = "APPROVED_EXECUTED"
            row.execution_json = order_result.model_dump_json()
            row.executed_at = _ensure_utc(order_result.executed_at)
            row.updated_at = exec_now
            if order_result.status == "FILLED":
                self._maybe_trigger_cooldown(session, exec_now)
            session.commit()
            session.refresh(row)
            return _record_to_view(row)

    async def get_max_lots(
        self, ticker: str, price: Decimal | None, account_id: str | None = None
    ) -> MaxLotsView:
        return await self._hub.active_broker.get_max_lots(ticker, price, account_id)

    def reject_diff(self, diff_id: str, reason: str | None = None) -> OrderDiffView:
        """Mark a DRAFT Order Diff as REJECTED without executing."""
        with self._session_factory() as session:
            row = session.get(OrderDiffRecord, diff_id)
            if row is None:
                raise OrderDiffNotFoundError(f"Черновик заявки {diff_id} не найден.")
            if row.status != "DRAFT":
                raise OrderDiffConflictError(
                    f"Черновик {diff_id} уже обработан (статус: {row.status})."
                )
            row.status = "REJECTED"
            if reason is not None and reason.strip():
                row.reason = reason.strip()
            row.updated_at = utc_now()
            session.commit()
            session.refresh(row)
            return _record_to_view(row)

    def list_trades(self, *, limit: int = 100) -> list[TradeRecordView]:
        """Return executed paper trades newest first with lot and notional calculations."""
        clamped_limit = min(max(limit, 1), 500)
        stmt = (
            select(PaperTrade)
            .order_by(PaperTrade.executed_at.desc(), PaperTrade.id.desc())
            .limit(clamped_limit)
        )
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
            trades: list[TradeRecordView] = []
            for row in rows:
                symbol = row.ticker.upper()
                meta = DEFAULT_TICKER_META.get(symbol)
                lot_size = meta.lot_size if meta is not None else 1
                lots = row.quantity // max(lot_size, 1)
                price = q2(row.price)
                notional_rub = q2(price * Decimal(row.quantity))
                trades.append(
                    TradeRecordView(
                        id=row.id,
                        account_id=row.account_id,
                        ticker=symbol,
                        ticker_name=meta.name if meta is not None else symbol,
                        side=OrderSide(row.side),
                        lots=lots,
                        quantity=row.quantity,
                        lot_size=lot_size,
                        price=price,
                        notional_rub=notional_rub,
                        commission_rub=q2(row.commission_rub),
                        executed_at=_ensure_utc(row.executed_at),
                    )
                )
            return trades

    async def get_active_orders(self) -> list[ActiveOrder]:
        """Return active resting LIMIT orders from the active broker."""
        return await self._hub.get_active_orders()

    async def cancel_order(self, order_id: str) -> ActiveOrder | None:
        """Cancel a single active LIMIT order and release reserved funds/shares."""
        started = time.perf_counter()
        mode = self._hub.active_mode
        account_id = getattr(self._hub.active_broker, "account_id", None)
        try:
            cancelled = await self._hub.cancel_order(order_id)
        except Exception as exc:
            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="manual",
                action="CANCEL_ORDER",
                ticker="—",
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="REJECTED"
                if isinstance(exc, (ReadOnlyBrokerError, BrokerError))
                else "ERROR",
                broker_order_id=order_id,
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
            raise
        if cancelled is not None:
            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="manual",
                action="CANCEL_ORDER",
                ticker=cancelled.ticker,
                side=cancelled.side.value,
                lots=cancelled.lots,
                requested_price=cancelled.limit_price,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="CANCELLED",
                broker_order_id=cancelled.id,
            )
        return cancelled

    def _record_risk_audit(
        self,
        event_type: str,
        reason: str,
        *,
        previous_value: str | None = None,
        created_at: datetime | None = None,
    ) -> None:
        with self._session_factory() as session:
            session.add(
                RiskAuditEvent(
                    event_type=event_type,
                    reason=redact_secrets(reason),
                    previous_value=previous_value,
                    created_at=created_at or utc_now(),
                )
            )
            session.commit()

    async def move_order_price(
        self,
        order_id: str,
        new_price: Decimal,
        *,
        now_utc: datetime | None = None,
    ) -> ActiveOrder | None:
        """Safely move a resting LIMIT order to ``new_price`` after RiskEngine & Kill Switch."""
        from src.brokers.base import ReadOnlyBrokerError
        from src.domain.instruments import get_instrument_spec

        effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        limits = self.get_risk_settings()
        if limits.trading_halted or self._hub.is_trading_halted():
            msg = f"Kill Switch активен — перенос заявки {order_id} заблокирован."
            self._record_risk_audit(
                "order_move_blocked",
                msg,
                previous_value=order_id,
                created_at=effective_now,
            )
            raise OrderDiffConflictError(msg)

        if self._hub.active_mode == BrokerMode.TINVEST_READONLY:
            msg = f"Режим T-Invest Read-Only — перенос заявки {order_id} запрещён."
            self._record_risk_audit(
                "order_move_blocked",
                msg,
                previous_value=order_id,
                created_at=effective_now,
            )
            raise ReadOnlyBrokerError(msg)

        if new_price <= ZERO:
            raise ValueError("Новая цена заявки должна быть больше нуля.")

        if self._hub.active_mode != BrokerMode.PAPER:
            raise OrderDiffConflictError(
                "Прямой перенос цены поддерживается для Paper-заявок; "
                "для брокерского счёта используйте отмену и новую заявку."
            )

        active = await self._hub.paper_broker.get_active_orders()
        target = next((o for o in active if o.id == order_id), None)
        if target is None:
            return None

        spec = get_instrument_spec(target.ticker)
        step = spec.price_step
        snapped = max(step, (new_price / step).quantize(Decimal("1")) * step)

        # Validate new price through RiskEngine (excluding old reserved cash for BUY delta check).
        portfolio = await self._hub.get_portfolio()
        portfolio.trading_halted = limits.trading_halted
        if target.side == OrderSide.BUY and target.reserved_cash_rub > ZERO:
            portfolio.cash_rub = q2(portfolio.cash_rub + target.reserved_cash_rub)
        with self._session_factory() as session:
            trades_today = self._count_trades_today_msk(session, effective_now)
        evaluation = evaluate_order_diff(
            OrderDiffRequest(
                ticker=target.ticker,
                side=target.side,
                order_type="LIMIT",
                limit_price=snapped,
                entry_price=snapped,
                lots=target.lots,
                source="dom_drag",
            ),
            portfolio,
            limits,
            resolved_entry_price=snapped,
            now_utc=effective_now,
            trades_today_count=trades_today,
        )
        hard_blocks = [
            c
            for c in evaluation.checks
            if c.severity == "BLOCK"
            and c.code
            in (
                "KILL_SWITCH",
                "READONLY_BROKER",
                "SIZING_INVALID",
                "INSUFFICIENT_CASH",
                "DAILY_LOSS_LIMIT",
                "ANTITILT_COOLDOWN",
            )
        ]
        if hard_blocks:
            msg = "; ".join(c.message for c in hard_blocks)
            self._record_risk_audit(
                "order_move_blocked",
                f"{target.ticker} {order_id}: {msg}",
                previous_value=format(target.limit_price, "f"),
                created_at=effective_now,
            )
            raise OrderDiffConflictError(msg)

        old_price = target.limit_price
        started = time.perf_counter()
        try:
            updated = await self._hub.paper_broker.update_order_price(order_id, snapped)
        except Exception as exc:
            self._log_tx(
                broker_mode=self._hub.active_mode.value,
                account_id=getattr(self._hub.active_broker, "account_id", None),
                source="dom_pro",
                action="REPLACE_LIMIT",
                ticker=target.ticker,
                side=target.side.value,
                lots=target.lots,
                requested_price=snapped,
                reference_price=old_price,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="ERROR",
                broker_order_id=order_id,
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
            raise
        if updated is None:
            return None
        self._log_tx(
            broker_mode=self._hub.active_mode.value,
            account_id=getattr(self._hub.active_broker, "account_id", None),
            source="dom_pro",
            action="REPLACE_LIMIT",
            ticker=updated.ticker,
            side=updated.side.value,
            lots=updated.lots,
            requested_price=updated.limit_price,
            reference_price=old_price,
            latency_ms=int((time.perf_counter() - started) * 1000),
            status="ACCEPTED",
            broker_order_id=updated.id,
        )
        self._hub.push_order_update(
            OrderUpdateEvent(
                event="PLACED",
                order_id=updated.id,
                ticker=updated.ticker,
                side=updated.side,
                order_type=updated.order_type,
                lots=updated.lots,
                quantity=updated.quantity,
                status=updated.status,
                price=updated.limit_price,
                ts=effective_now,
                message=(
                    f"Перенесена с {format(old_price, 'f')} → {format(updated.limit_price, 'f')}"
                ),
            )
        )
        return updated

    async def replace_order(
        self,
        order_id: str,
        *,
        new_price: Decimal | None,
        new_quantity: int | None,
        idempotency_key: str | None,
        confirm_live: bool,
        now_utc: datetime | None = None,
    ) -> ReplaceOrderResult | None:
        """Risk-check and atomically replace an active LIMIT order in the active account."""
        effective_now = _ensure_utc(now_utc) if now_utc is not None else utc_now()
        mode = self._hub.active_mode
        if mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает изменение заявок.")
        limits = self.get_risk_settings()
        if limits.trading_halted or self._hub.is_trading_halted():
            raise OrderDiffConflictError("Kill Switch активен — изменение заявки заблокировано.")
        if new_price is not None and new_price <= ZERO:
            raise ValueError("new_price должен быть больше нуля.")
        if new_quantity is not None and (isinstance(new_quantity, bool) or new_quantity <= 0):
            raise ValueError("new_quantity должен быть положительным целым числом.")
        if mode == BrokerMode.TINVEST_LIVE and (not confirm_live or not idempotency_key):
            self._record_risk_audit(
                "order_replace_live_blocked",
                "Live Replace требует confirm_live=true и idempotency_key.",
                previous_value=order_id,
                created_at=effective_now,
            )
            raise OrderDiffConflictError("LIVE_CONFIRMATION_REQUIRED")
        active = await self._hub.active_broker.get_active_orders()
        target = next((item for item in active if item.id == order_id), None)
        if target is None:
            return None
        if target.order_type != "LIMIT":
            raise OrderDiffConflictError("Изменять можно только активную LIMIT-заявку.")
        price = new_price if new_price is not None else target.limit_price
        quantity = new_quantity if new_quantity is not None else target.quantity
        if quantity % target.lot_size != 0:
            raise ValueError("new_quantity должен быть кратен lot_size.")
        from src.domain.instruments import get_instrument_spec

        spec = get_instrument_spec(target.ticker)
        price_steps = price / spec.price_step
        if price_steps != price_steps.to_integral_value():
            raise ValueError("new_price должен соответствовать шагу цены.")
        portfolio = await self._hub.get_portfolio()
        if target.side == OrderSide.BUY and target.reserved_cash_rub > ZERO:
            portfolio.cash_rub = q2(portfolio.cash_rub + target.reserved_cash_rub)
        with self._session_factory() as session:
            trades_today = self._count_trades_today_msk(session, effective_now)
        evaluation = evaluate_order_diff(
            OrderDiffRequest(
                ticker=target.ticker,
                side=target.side,
                order_type="LIMIT",
                limit_price=price,
                entry_price=price,
                lots=quantity // target.lot_size,
                source="manual_replace",
            ),
            portfolio,
            limits,
            resolved_entry_price=price,
            now_utc=effective_now,
            trades_today_count=trades_today,
        )
        checks, verdict, _exchange = self._apply_exchange_checks(
            evaluation, list(evaluation.checks)
        )
        if verdict == "BLOCK":
            message = "; ".join(check.message for check in checks if check.severity == "BLOCK")
            self._record_risk_audit(
                "order_replace_blocked", message, previous_value=order_id, created_at=effective_now
            )
            raise OrderDiffConflictError(message)
        key = idempotency_key or f"paper:{order_id}:{format(price, 'f')}:{quantity}"
        account_id = getattr(self._hub.active_broker, "account_id", None)
        if mode == BrokerMode.TINVEST_LIVE:
            self._record_risk_audit(
                "order_replace_live_intent",
                (
                    f"manual_replace {mode.value}/{account_id}: {order_id} -> "
                    f"{format(price, 'f')} x {quantity}"
                ),
                previous_value=key,
                created_at=effective_now,
            )
        started = time.perf_counter()
        try:
            result = await self._hub.active_broker.replace_order(
                order_id,
                new_price=price,
                new_quantity=quantity,
                idempotency_key=key,
            )
        except Exception as exc:
            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="manual",
                action="REPLACE_LIMIT",
                ticker=target.ticker,
                side=target.side.value,
                lots=quantity // target.lot_size,
                requested_price=price,
                reference_price=target.limit_price,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="REJECTED"
                if isinstance(exc, (ReadOnlyBrokerError, BrokerError))
                else "ERROR",
                broker_order_id=order_id,
                error_code=type(exc).__name__,
                error_message=str(exc),
                idempotency_key=key,
            )
            raise
        if result is not None:
            self._log_tx(
                broker_mode=mode.value,
                account_id=account_id,
                source="manual",
                action="REPLACE_LIMIT",
                ticker=result.order.ticker,
                side=result.order.side.value,
                lots=result.order.lots,
                requested_price=price,
                reference_price=target.limit_price,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="ACCEPTED",
                broker_order_id=result.order.id,
                idempotency_key=key,
            )
            self._record_risk_audit(
                "order_replaced",
                f"{mode.value}/{account_id}: {order_id} -> {result.order.id}",
                previous_value=key,
                created_at=effective_now,
            )
        return result

    def list_risk_audit(
        self,
        *,
        event_type: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Return RiskAuditEvent rows newest first."""
        clamped = min(max(int(limit), 1), 1000)
        stmt = select(RiskAuditEvent)
        if event_type and event_type.strip():
            stmt = stmt.where(RiskAuditEvent.event_type == event_type.strip())
        stmt = stmt.order_by(RiskAuditEvent.created_at.desc(), RiskAuditEvent.id.desc()).limit(
            clamped
        )
        with self._session_factory() as session:
            rows = session.execute(stmt).scalars().all()
            return [
                {
                    "id": int(r.id),
                    "event_type": r.event_type,
                    "reason": r.reason,
                    "previous_value": r.previous_value,
                    "created_at": _ensure_utc(r.created_at).isoformat(),
                }
                for r in rows
            ]

    def export_audit(
        self,
        *,
        kind: Literal["trades", "orders", "risk_audit"],
        fmt: Literal["csv", "json"] = "csv",
        limit: int = 1000,
    ) -> tuple[bytes, str, str]:
        """Export trades, order diffs, or risk audit events as UTF-8 BOM CSV or JSON."""
        import csv
        import io

        if kind == "trades":
            rows = [t.model_dump(mode="json") for t in self.list_trades(limit=limit)]
            columns = [
                "id",
                "account_id",
                "ticker",
                "side",
                "lots",
                "quantity",
                "price",
                "notional_rub",
                "commission_rub",
                "executed_at",
            ]
        elif kind == "orders":
            rows = [d.model_dump(mode="json") for d in self.list_diffs(limit=min(limit, 200))]
            columns = [
                "id",
                "ticker",
                "side",
                "order_type",
                "lots",
                "entry_price",
                "limit_price",
                "stop_loss",
                "take_profit",
                "status",
                "verdict",
                "risk_rub",
                "risk_pct",
                "created_at",
            ]
        else:
            rows = self.list_risk_audit(limit=limit)
            columns = ["id", "event_type", "reason", "previous_value", "created_at"]

        stamp = utc_now().astimezone(MSK_TZ).strftime("%Y%m%d_%H%M%S")
        if fmt == "json":
            content = json.dumps(
                {"kind": kind, "count": len(rows), "items": rows},
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            return content, "application/json; charset=utf-8", f"audit_{kind}_{stamp}.json"

        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(columns)
        for item in rows:
            writer.writerow(
                [
                    str(item.get(col) if item.get(col) is not None else "")
                    .replace("\r", " ")
                    .replace("\n", " ")
                    .replace(";", ",")
                    for col in columns
                ]
            )
        payload = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return payload, "text/csv; charset=utf-8", f"audit_{kind}_{stamp}.csv"

    async def cancel_all_orders(self) -> int:
        """Cancel all active orders on the active broker AND all active conditional orders."""
        return await self._hub.cancel_all_orders(include_conditional=True)

    async def cancel_all_orders_breakdown(self) -> dict[str, int]:
        """Cancel active limit orders, broker server stops, and local conditional orders."""
        return await self._hub.cancel_all_orders_breakdown(include_conditional=True)

    async def cancel_filtered(
        self,
        *,
        ticker: str | None,
        side: OrderSide | None,
        include_stops: bool,
        confirm: bool,
        idempotency_key: str | None,
        source: str,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        now = _ensure_utc(now_utc) if now_utc else utc_now()
        self._guard_human_source(source, now_utc=now, operation="cancel_filtered")
        if self._hub.active_mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает отмену заявок.")
        symbol = ticker.upper().strip() if ticker else None
        if not symbol and side is None and not include_stops and not confirm:
            raise ValueError("Укажите фильтр или confirm=true.")
        clean_key = idempotency_key.strip() if idempotency_key is not None else ""
        if idempotency_key is not None and not clean_key:
            raise ValueError("idempotency_key must not be blank.")
        lock = (
            self._operation_locks.setdefault(f"cancel_filtered:{clean_key}", asyncio.Lock())
            if clean_key
            else None
        )
        if lock is not None:
            await lock.acquire()
        try:
            if clean_key:
                cached = self._cached_operation("cancel_filtered", clean_key)
                if cached is not None:
                    return cached
            cancelled_orders: list[str] = []
            cancelled_stops: list[str] = []
            failed: list[dict[str, str]] = []
            broker = self._hub.active_broker
            for order in await broker.get_active_orders():
                if symbol and order.ticker.upper() != symbol:
                    continue
                if side is not None and order.side != side:
                    continue
                started = time.perf_counter()
                try:
                    if await broker.cancel_order(order.id) is None:
                        raise BrokerError("ORDER_NOT_CANCELLED")
                    cancelled_orders.append(order.id)
                    self._log_tx(
                        broker_mode=self._hub.active_mode.value,
                        account_id=getattr(broker, "account_id", None),
                        source="manual",
                        action="CANCEL_ORDER",
                        ticker=order.ticker,
                        side=order.side.value,
                        lots=order.lots,
                        requested_price=order.limit_price,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        status="CANCELLED",
                        broker_order_id=order.id,
                        idempotency_key=clean_key or None,
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log_tx(
                        broker_mode=self._hub.active_mode.value,
                        account_id=getattr(broker, "account_id", None),
                        source="manual",
                        action="CANCEL_ORDER",
                        ticker=order.ticker,
                        side=order.side.value,
                        lots=order.lots,
                        requested_price=order.limit_price,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        status="REJECTED" if isinstance(exc, BrokerError) else "ERROR",
                        broker_order_id=order.id,
                        error_code=type(exc).__name__,
                        error_message=str(exc),
                        idempotency_key=clean_key or None,
                    )
                    failed.append(
                        {"kind": "order", "id": order.id, "error": redact_secrets(str(exc))}
                    )
            if include_stops:
                get_stops = getattr(broker, "get_stop_orders", None)
                if callable(get_stops):
                    for stop in await get_stops():
                        if symbol and stop.ticker.upper() != symbol:
                            continue
                        if side is not None and stop.side != side:
                            continue
                        try:
                            if not await broker.cancel_stop_order(stop.id):
                                raise BrokerError("STOP_NOT_CANCELLED")
                            cancelled_stops.append(stop.id)
                        except Exception as exc:  # noqa: BLE001
                            failed.append(
                                {"kind": "stop", "id": stop.id, "error": redact_secrets(str(exc))}
                            )
                if self._conditional_service is not None:
                    for stop in self._conditional_service.list_orders(
                        status="ACTIVE", ticker=symbol
                    ):
                        if stop.execution_venue != "LOCAL_TERMINAL":
                            continue
                        if side is not None and stop.side != side:
                            continue
                        try:
                            self._conditional_service.cancel(stop.id)
                            cancelled_stops.append(stop.id)
                        except Exception as exc:  # noqa: BLE001
                            failed.append(
                                {
                                    "kind": "local_stop",
                                    "id": stop.id,
                                    "error": redact_secrets(str(exc)),
                                }
                            )
            result = {
                "cancelled_order_ids": cancelled_orders,
                "cancelled_stop_ids": cancelled_stops,
                "failed": failed,
            }
            self._record_risk_audit(
                "orders_cancel_filtered",
                f"orders={len(cancelled_orders)} stops={len(cancelled_stops)} failed={len(failed)}",
                previous_value=clean_key or None,
                created_at=now,
            )
            return (
                self._cache_operation("cancel_filtered", clean_key, result) if clean_key else result
            )
        finally:
            if lock is not None:
                lock.release()

    async def flatten_all(
        self,
        *,
        preview: bool,
        confirm: bool,
        confirm_phrase: str | None,
        idempotency_key: str | None,
        source: str,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        now = _ensure_utc(now_utc) if now_utc else utc_now()
        broker = self._hub.active_broker
        portfolio = await broker.get_portfolio()
        orders = await broker.get_active_orders()
        get_stops = getattr(broker, "get_stop_orders", None)
        server_stops = await get_stops() if callable(get_stops) else []
        local_stops = (
            [
                item
                for item in self._conditional_service.list_orders()
                if item.status.value in ("ACTIVE", "DRAFT")
                and item.execution_venue == "LOCAL_TERMINAL"
            ]
            if self._conditional_service is not None
            else []
        )
        summary = {
            "positions": [
                p.model_dump(mode="json") for p in portfolio.positions if p.quantity != 0
            ],
            "active_orders": [o.model_dump(mode="json") for o in orders],
            "server_stops": [s.model_dump(mode="json") for s in server_stops],
            "local_stops": [s.model_dump(mode="json") for s in local_stops],
        }
        if preview:
            return {"preview": True, "read_only": True, "summary": summary}
        self._guard_human_source(source, now_utc=now, operation="flatten_all")
        if self._hub.active_mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает Flatten All.")
        clean_key = (idempotency_key or "").strip()
        if not confirm or not clean_key:
            raise OrderDiffConflictError("CONFIRMATION_AND_IDEMPOTENCY_REQUIRED")
        if self._hub.active_mode == BrokerMode.TINVEST_LIVE and confirm_phrase != "FLATTEN":
            raise OrderDiffConflictError("FLATTEN_CONFIRM_PHRASE_REQUIRED")
        lock = self._operation_locks.setdefault(f"flatten_all:{clean_key}", asyncio.Lock())
        async with lock:
            cached = self._cached_operation("flatten_all", clean_key)
            if cached is not None:
                return cached
            report: dict[str, Any] = {
                "preview": False,
                "cancelled_order_ids": [],
                "cancelled_server_stop_ids": [],
                "cancelled_local_stop_ids": [],
                "closing_orders": [],
                "failed": [],
            }
            for order in orders:
                try:
                    if await broker.cancel_order(order.id) is None:
                        raise BrokerError("ORDER_NOT_CANCELLED")
                    report["cancelled_order_ids"].append(order.id)
                except Exception as exc:  # noqa: BLE001
                    report["failed"].append(
                        {"stage": "cancel_order", "id": order.id, "error": redact_secrets(str(exc))}
                    )
            for stop in server_stops:
                try:
                    if not await broker.cancel_stop_order(stop.id):
                        raise BrokerError("STOP_NOT_CANCELLED")
                    report["cancelled_server_stop_ids"].append(stop.id)
                except Exception as exc:  # noqa: BLE001
                    report["failed"].append(
                        {"stage": "cancel_stop", "id": stop.id, "error": redact_secrets(str(exc))}
                    )
            for stop in local_stops:
                try:
                    assert self._conditional_service is not None
                    self._conditional_service.cancel(stop.id)
                    report["cancelled_local_stop_ids"].append(stop.id)
                except Exception as exc:  # noqa: BLE001
                    report["failed"].append(
                        {
                            "stage": "cancel_local_stop",
                            "id": stop.id,
                            "error": redact_secrets(str(exc)),
                        }
                    )
            if self._oto_service is not None:
                try:
                    disarm_fn = getattr(self._oto_service, "disarm_all", None)
                    if callable(disarm_fn):
                        report["disarmed_oto_count"] = int(
                            disarm_fn(reason="flatten_all", kill_switch=False)
                        )
                except Exception as exc:  # noqa: BLE001
                    report["failed"].append(
                        {
                            "stage": "disarm_oto",
                            "id": "all",
                            "error": redact_secrets(str(exc)),
                        }
                    )
            for position in portfolio.positions:
                if position.quantity == 0:
                    continue
                lots = abs(position.quantity) // max(position.lot_size, 1)
                if lots <= 0:
                    report["failed"].append(
                        {
                            "stage": "close_position",
                            "id": position.ticker,
                            "error": "ODD_LOT_REMAINDER",
                        }
                    )
                    continue
                try:
                    started = time.perf_counter()
                    closed = await broker.place_order(
                        OrderRequest(
                            ticker=position.ticker,
                            side=OrderSide.SELL if position.quantity > 0 else OrderSide.BUY,
                            lots=lots,
                            order_type="MARKET",
                            client_order_id=f"{clean_key}:flatten:{position.ticker}",
                            reduce_only=True,
                            reference_price=position.last_price or position.avg_price,
                        )
                    )
                    self._log_tx(
                        broker_mode=self._hub.active_mode.value,
                        account_id=getattr(broker, "account_id", None),
                        source="flatten",
                        action="FLATTEN",
                        ticker=position.ticker,
                        side=(OrderSide.SELL if position.quantity > 0 else OrderSide.BUY).value,
                        lots=lots,
                        reference_price=position.last_price or position.avg_price,
                        filled_price=closed.price
                        if str(closed.status).upper() == "FILLED"
                        else None,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        status="FILLED" if str(closed.status).upper() == "FILLED" else "ACCEPTED",
                        broker_order_id=closed.order_id,
                        idempotency_key=clean_key,
                    )
                    report["closing_orders"].append(
                        {"ticker": position.ticker, "order_id": closed.order_id, "lots": lots}
                    )
                except Exception as exc:  # noqa: BLE001
                    self._log_tx(
                        broker_mode=self._hub.active_mode.value,
                        account_id=getattr(broker, "account_id", None),
                        source="flatten",
                        action="FLATTEN",
                        ticker=position.ticker,
                        side=(OrderSide.SELL if position.quantity > 0 else OrderSide.BUY).value,
                        lots=lots,
                        reference_price=position.last_price or position.avg_price,
                        status="REJECTED" if isinstance(exc, BrokerError) else "ERROR",
                        error_code=type(exc).__name__,
                        error_message=str(exc),
                        idempotency_key=clean_key,
                    )
                    report["failed"].append(
                        {
                            "stage": "close_position",
                            "id": position.ticker,
                            "error": redact_secrets(str(exc)),
                        }
                    )
            report["status"] = "COMPLETED" if not report["failed"] else "PARTIAL_FAILURE"
            self._record_risk_audit(
                "flatten_all",
                f"status={report['status']} closed={len(report['closing_orders'])}",
                previous_value=clean_key,
                created_at=now,
            )
            return self._cache_operation("flatten_all", clean_key, report)

    async def flatten_position(
        self,
        ticker: str,
        *,
        now_utc: datetime | None = None,
    ) -> OrderDiffView:
        """Close the entire open position for ``ticker`` at MARKET via RiskEngine + OrderDiff."""
        symbol = ticker.upper().strip()
        portfolio = await self._hub.get_portfolio()
        pos = next((p for p in portfolio.positions if p.ticker.upper() == symbol), None)
        if pos is None or pos.quantity == 0:
            raise OrderDiffConflictError(f"Нет открытой позиции по {symbol} для закрытия.")
        lot_size = max(pos.lot_size, 1)
        lots = abs(pos.quantity) // lot_size
        if lots <= 0:
            raise OrderDiffConflictError(
                f"Размер позиции {symbol} ({pos.quantity} шт.) меньше 1 лота."
            )
        side = OrderSide.SELL if pos.quantity > 0 else OrderSide.BUY
        draft = await self.create_diff(
            OrderDiffRequest(
                ticker=symbol,
                side=side,
                order_type="MARKET",
                lots=lots,
                source="manual_flatten",
                reason=f"Flatten: экстренное закрытие позиции {symbol}",
            ),
            now_utc=now_utc,
        )
        result = await self.approve_diff(draft.id, now_utc=now_utc)
        if (
            self._reconciliation is not None
            and portfolio.broker_mode == result.broker_mode == BrokerMode.TINVEST_SANDBOX
            and portfolio.account_id
            and portfolio.account_id == getattr(self._hub.active_broker, "account_id", None)
            and result.execution is not None
            and result.execution.status in {"FILLED", "EXECUTION_REPORT_STATUS_FILL"}
            and result.execution.quantity == abs(pos.quantity)
        ):
            self._reconciliation.confirm_sandbox_flatten(
                account_id=portfolio.account_id,
                ticker=symbol,
                lots=pos.lots,
                avg_price=pos.avg_price,
            )
        return result

    async def reverse_position(
        self,
        ticker: str,
        *,
        now_utc: datetime | None = None,
    ) -> OrderDiffView:
        """Reverse an open position for ``ticker`` (2× opposite MARKET) via RiskEngine."""
        symbol = ticker.upper().strip()
        portfolio = await self._hub.get_portfolio()
        pos = next((p for p in portfolio.positions if p.ticker.upper() == symbol), None)
        if pos is None or pos.quantity == 0:
            raise OrderDiffConflictError(f"Нет открытой позиции по {symbol} для разворота.")
        lot_size = max(pos.lot_size, 1)
        lots = (abs(pos.quantity) // lot_size) * 2
        if lots <= 0:
            raise OrderDiffConflictError(
                f"Размер позиции {symbol} ({pos.quantity} шт.) меньше 1 лота."
            )
        side = OrderSide.SELL if pos.quantity > 0 else OrderSide.BUY
        draft = await self.create_diff(
            OrderDiffRequest(
                ticker=symbol,
                side=side,
                order_type="MARKET",
                lots=lots,
                source="manual_reverse",
                reason=f"Reverse: разворот позиции {symbol}",
            ),
            now_utc=now_utc,
        )
        return await self.approve_diff(draft.id, now_utc=now_utc)

    def _guard_manual_position_action(
        self,
        *,
        confirm_live: bool,
        idempotency_key: str | None,
        now_utc: datetime,
    ) -> tuple[BrokerMode, str | None, str]:
        mode = self._hub.active_mode
        if mode == BrokerMode.TINVEST_READONLY:
            raise ReadOnlyBrokerError("Режим T-Invest Read-Only запрещает изменение позиции.")
        limits = self.get_risk_settings()
        if limits.trading_halted or self._hub.is_trading_halted():
            raise OrderDiffConflictError("Kill Switch активен или недоступен.")
        key = (idempotency_key or "").strip()
        if mode == BrokerMode.TINVEST_LIVE and (not confirm_live or not key):
            self._record_risk_audit(
                "manual_position_action_blocked",
                "source=manual_position_action LIVE_CONFIRMATION_REQUIRED",
                previous_value=key or None,
                created_at=now_utc,
            )
            raise OrderDiffConflictError("LIVE_CONFIRMATION_REQUIRED")
        account_id = getattr(self._hub.active_broker, "account_id", None)
        return mode, account_id, key or f"manual:{uuid.uuid4().hex}"

    async def close_position_action(
        self,
        ticker: str,
        *,
        lots: int | None,
        order_type: OrderType,
        limit_price: Decimal | None,
        idempotency_key: str | None,
        confirm_live: bool,
        now_utc: datetime | None = None,
    ) -> PositionActionResult:
        now = _ensure_utc(now_utc) if now_utc else utc_now()
        mode, account_id, key = self._guard_manual_position_action(
            confirm_live=confirm_live, idempotency_key=idempotency_key, now_utc=now
        )
        symbol = ticker.upper().strip()
        portfolio = await self._hub.active_broker.get_portfolio()
        position = next((p for p in portfolio.positions if p.ticker.upper() == symbol), None)
        if position is None or position.quantity == 0:
            raise OrderDiffConflictError(f"Нет открытой позиции по {symbol}.")
        available_lots = abs(position.quantity) // max(position.lot_size, 1)
        close_lots = available_lots if lots is None else lots
        if isinstance(close_lots, bool) or close_lots <= 0 or close_lots > available_lots:
            raise ValueError(f"lots должен быть в диапазоне 1..{available_lots}.")
        if order_type == "LIMIT" and (limit_price is None or limit_price <= ZERO):
            raise ValueError("Для LIMIT обязательна положительная limit_price.")
        if order_type == "MARKET" and limit_price is not None:
            raise ValueError("limit_price допустима только для LIMIT.")
        from src.domain.instruments import get_instrument_spec

        spec = get_instrument_spec(symbol)
        if (
            limit_price is not None
            and limit_price / spec.price_step != (limit_price / spec.price_step).to_integral_value()
        ):
            raise ValueError("limit_price должна соответствовать price_step.")
        side = OrderSide.SELL if position.quantity > 0 else OrderSide.BUY
        result = await self._hub.active_broker.place_order(
            OrderRequest(
                ticker=symbol,
                side=side,
                lots=close_lots,
                order_type=order_type,
                limit_price=limit_price,
                price=position.last_price or position.avg_price,
                client_order_id=f"{key}:close",
                reduce_only=True,
                reference_price=position.last_price or position.avg_price,
            )
        )
        refreshed = await self._hub.active_broker.get_portfolio()
        remaining = next((p for p in refreshed.positions if p.ticker.upper() == symbol), None)
        remaining_lots = abs(remaining.quantity) // max(remaining.lot_size, 1) if remaining else 0
        status = "CLOSED" if remaining_lots == available_lots - close_lots else "PENDING"
        self._record_risk_audit(
            "manual_position_action",
            f"source=manual_position_action close {mode.value}/{account_id} {symbol} {status}",
            previous_value=key,
            created_at=now,
        )
        return PositionActionResult(
            action_id=key,
            action="CLOSE",
            ticker=symbol,
            mode=mode,
            account_id=account_id,
            status=status,
            legs=[
                PositionActionLeg(
                    role="CLOSE",
                    order_id=result.order_id,
                    requested_lots=close_lots,
                    filled_lots=(close_lots if status == "CLOSED" else None),
                    status=result.status,
                )
            ],
            remaining_position_lots=remaining_lots,
        )

    async def reverse_position_action(
        self,
        ticker: str,
        *,
        target_lots: int | None,
        idempotency_key: str | None,
        confirm_live: bool,
        now_utc: datetime | None = None,
    ) -> PositionActionResult:
        now = _ensure_utc(now_utc) if now_utc else utc_now()
        mode, account_id, key = self._guard_manual_position_action(
            confirm_live=confirm_live, idempotency_key=idempotency_key, now_utc=now
        )
        symbol = ticker.upper().strip()
        portfolio = await self._hub.active_broker.get_portfolio()
        position = next((p for p in portfolio.positions if p.ticker.upper() == symbol), None)
        if position is None or position.quantity == 0:
            raise OrderDiffConflictError(f"Нет открытой позиции по {symbol}.")
        current_lots = abs(position.quantity) // max(position.lot_size, 1)
        open_lots = current_lots if target_lots is None else target_lots
        if isinstance(open_lots, bool) or open_lots <= 0:
            raise ValueError("target_lots должен быть положительным целым числом.")
        opening_side = OrderSide.SELL if position.quantity > 0 else OrderSide.BUY
        meta = DEFAULT_TICKER_META.get(symbol)
        if opening_side == OrderSide.SELL and not (meta and meta.short_allowed):
            raise OrderDiffConflictError("SHORT_NOT_ALLOWED")
        close = await self.close_position_action(
            symbol,
            lots=None,
            order_type="MARKET",
            limit_price=None,
            idempotency_key=f"{key}:reverse",
            confirm_live=confirm_live,
            now_utc=now,
        )
        if close.remaining_position_lots != 0:
            return close.model_copy(update={"action": "REVERSE", "status": "CLOSE_PARTIAL"})
        if self._hub.is_trading_halted():
            self._record_risk_audit(
                "manual_position_action",
                f"source=manual_position_action reverse open leg blocked by Kill Switch: {symbol}",
                previous_value=key,
                created_at=now,
            )
            return PositionActionResult(
                action_id=key,
                action="REVERSE",
                ticker=symbol,
                mode=mode,
                account_id=account_id,
                status="CLOSED_OPEN_REJECTED",
                legs=close.legs
                + [
                    PositionActionLeg(
                        role="OPEN",
                        requested_lots=open_lots,
                        status="REJECTED",
                        reason_code="KILL_SWITCH",
                    )
                ],
                remaining_position_lots=0,
                reason_code="KILL_SWITCH",
            )
        try:
            opened = await self._hub.active_broker.place_order(
                OrderRequest(
                    ticker=symbol,
                    side=opening_side,
                    lots=open_lots,
                    order_type="MARKET",
                    client_order_id=f"{key}:open",
                    reference_price=position.last_price or position.avg_price,
                )
            )
        except Exception as exc:
            self._record_risk_audit(
                "manual_position_action",
                f"source=manual_position_action reverse second leg rejected: {exc}",
                previous_value=key,
                created_at=now,
            )
            return PositionActionResult(
                action_id=key,
                action="REVERSE",
                ticker=symbol,
                mode=mode,
                account_id=account_id,
                status="CLOSED_OPEN_REJECTED",
                legs=close.legs
                + [
                    PositionActionLeg(
                        role="OPEN",
                        requested_lots=open_lots,
                        status="REJECTED",
                        reason_code="OPEN_REJECTED",
                    )
                ],
                remaining_position_lots=0,
                reason_code="OPEN_REJECTED",
            )
        return PositionActionResult(
            action_id=key,
            action="REVERSE",
            ticker=symbol,
            mode=mode,
            account_id=account_id,
            status="REVERSED" if opened.status == "FILLED" else "PENDING",
            legs=close.legs
            + [
                PositionActionLeg(
                    role="OPEN",
                    order_id=opened.order_id,
                    requested_lots=open_lots,
                    filled_lots=open_lots if opened.status == "FILLED" else None,
                    status=opened.status,
                )
            ],
            remaining_position_lots=open_lots if opened.status == "FILLED" else None,
        )

    async def bracket_position_action(
        self,
        ticker: str,
        *,
        stop_loss_price: Decimal | None,
        take_profit_price: Decimal | None,
        execution_venue: Literal["BROKER_SERVER", "LOCAL_TERMINAL"],
        idempotency_key: str | None,
        confirm_live: bool,
        now_utc: datetime | None = None,
    ) -> PositionActionResult:
        now = _ensure_utc(now_utc) if now_utc else utc_now()
        mode, account_id, key = self._guard_manual_position_action(
            confirm_live=confirm_live, idempotency_key=idempotency_key, now_utc=now
        )
        if stop_loss_price is None and take_profit_price is None:
            raise ValueError("Укажите stop_loss_price и/или take_profit_price.")
        if mode == BrokerMode.TINVEST_LIVE and execution_venue == "LOCAL_TERMINAL":
            raise OrderDiffConflictError("LOCAL_TERMINAL запрещён в tinvest_live.")
        if (
            stop_loss_price is not None
            and take_profit_price is not None
            and execution_venue == "BROKER_SERVER"
        ):
            raise OrderDiffConflictError("BROKER_SERVER_OCO_UNSUPPORTED")
        portfolio = await self._hub.active_broker.get_portfolio()
        symbol = ticker.upper().strip()
        position = next((p for p in portfolio.positions if p.ticker.upper() == symbol), None)
        if position is None or position.quantity == 0:
            raise OrderDiffConflictError(f"Нет открытой позиции по {symbol}.")
        ref = position.last_price or position.avg_price
        is_long = position.quantity > 0
        if stop_loss_price is not None and not (
            (stop_loss_price < ref) if is_long else (stop_loss_price > ref)
        ):
            raise ValueError("stop_loss_price находится с неверной стороны ref_price.")
        if take_profit_price is not None and not (
            (take_profit_price > ref) if is_long else (take_profit_price < ref)
        ):
            raise ValueError("take_profit_price находится с неверной стороны ref_price.")
        from src.domain.instruments import get_instrument_spec

        spec = get_instrument_spec(symbol)
        for price in (stop_loss_price, take_profit_price):
            if price is not None and (
                price <= ZERO
                or price / spec.price_step != (price / spec.price_step).to_integral_value()
            ):
                raise ValueError("Защитная цена должна быть положительной и кратной price_step.")
        if execution_venue != "BROKER_SERVER":
            raise OrderDiffConflictError("LOCAL_TERMINAL_BRACKET_UNSUPPORTED")
        post_stop = getattr(self._hub.active_broker, "post_stop_order", None)
        if not callable(post_stop):
            raise OrderDiffConflictError("BROKER_SERVER_UNSUPPORTED")
        price = stop_loss_price if stop_loss_price is not None else take_profit_price
        role: Literal["STOP_LOSS", "TAKE_PROFIT"] = (
            "STOP_LOSS" if stop_loss_price is not None else "TAKE_PROFIT"
        )
        lots = abs(position.quantity) // max(position.lot_size, 1)
        side = OrderSide.SELL if is_long else OrderSide.BUY
        result = await post_stop(
            StopOrderRequest(
                ticker=symbol,
                side=side,
                lots=lots,
                stop_order_type=role,
                stop_price=cast(Decimal, price),
                client_order_id=f"{key}:{role.lower()}",
            )
        )
        self._record_risk_audit(
            "manual_position_action",
            f"source=manual_position_action bracket {mode.value}/{account_id} {symbol}",
            previous_value=key,
            created_at=now,
        )
        return PositionActionResult(
            action_id=key,
            action="BRACKET",
            ticker=symbol,
            mode=mode,
            account_id=account_id,
            status="BRACKET_ACTIVE",
            legs=[
                PositionActionLeg(
                    role=role,
                    order_id=result.stop_order_id,
                    requested_lots=lots,
                    status=result.status,
                )
            ],
            remaining_position_lots=lots,
        )

    async def get_tape(self, ticker: str, *, limit: int = 30) -> list[TapePrint]:
        """Return recent anonymized trade prints (Time & Sales) for ``ticker``."""
        return await self._hub.get_tape(ticker, limit=limit)

    async def get_tape_analytics(
        self,
        ticker: str,
        *,
        limit: int,
        min_notional_rub: Decimal | None,
        min_lots: int | None,
        side: Literal["BUY", "SELL"] | None,
    ) -> list[TapePrintAnalytics]:
        return await self._hub.get_tape_analytics(
            ticker,
            limit=limit,
            min_notional_rub=min_notional_rub,
            min_lots=min_lots,
            side=side,
        )

    async def get_clusters(self, ticker: str) -> ClusterResponse:
        return await self._hub.get_clusters(ticker)
