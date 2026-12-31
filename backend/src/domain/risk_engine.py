"""Pure Decimal risk engine, exact lot sizing, and Order Diff pre-trade checks."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field, field_validator

from src.brokers.base import OrderResult, TimeInForce
from src.domain.models import (
    HUNDRED,
    ZERO,
    BrokerMode,
    DecimalModel,
    OrderSide,
    OrderType,
    PortfolioSummary,
    Position,
    compute_commission,
    q2,
)
from src.domain.universe import DEFAULT_TICKER_META, LIQUID_BONDS_META, NEO_PERP_META

RiskCheckSeverity = Literal["OK", "WARN", "BLOCK"]
OrderDiffStatus = Literal["DRAFT", "EXECUTING", "APPROVED_EXECUTED", "REJECTED", "EXPIRED"]
MoexSessionCode = Literal["MORNING", "MAIN", "CLOSING_AUCTION", "EVENING", "WEEKEND", "CLOSED"]

MSK_TZ = timezone(timedelta(hours=3))

DEFAULT_MAX_RISK_PER_TRADE_PCT = Decimal("1.50")
DEFAULT_MAX_POSITION_WEIGHT_PCT = Decimal("25.00")
DEFAULT_DAILY_LOSS_LIMIT_PCT = Decimal("3.00")
DEFAULT_MAX_DAILY_LOSS_RUB = Decimal("50000.00")
DEFAULT_PORTFOLIO_HEAT_WARN_PCT = Decimal("4.00")
DEFAULT_MAX_PORTFOLIO_HEAT_PCT = Decimal("6.00")
DEFAULT_COMMISSION_RATE_PCT = Decimal("0.05")
DEFAULT_WIDE_SPREAD_WARN_BPS = Decimal("15")
DEFAULT_WIDE_SPREAD_ATR_WARN_PCT = Decimal("10")
DEFAULT_CORRELATION_WARN_THRESHOLD = Decimal("0.80")
_BPS = Decimal("10000")

# Explicit macro-factor groups: members share one hidden underlying risk driver.
MACRO_GROUPS: dict[str, frozenset[str]] = {
    "FX_RUB": frozenset({"USDRUBF", "CNYRUBF", "GLDRUBF"}),
    "INDEX_BETA": frozenset({"IMOEXF", "IMOEX"}),
}
DEFAULT_STOCK_COMMISSION_PCT = Decimal("0.05")
DEFAULT_FUTURES_COMMISSION_PCT = Decimal("0.01")
DEFAULT_MAX_TRADES_PER_DAY = 8
DEFAULT_COOLDOWN_LOSSES_TRIGGER = 2
DEFAULT_COOLDOWN_MINUTES = 15
DEFAULT_SPREAD_ESTIMATE_RATE = Decimal("0.0004")
HIGH_FRICTION_WARN_PCT = Decimal("25")
_TWO = Decimal("2")
_OVERNIGHT_CASH_HINT_RU = (
    "До закрытия сессии ≤ 60 мин: свободный кэш овернайт часто размещают "
    "в фондах денежного рынка (например, TMON/LQDT). Справочно, не инвестсовет."
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class MoexSessionStatus(DecimalModel):
    """Current MOEX trading session classification in Moscow time (UTC+3)."""

    session: MoexSessionCode
    label_ru: str
    is_thin: bool
    is_open: bool
    minutes_to_close: int | None = None
    msk_time_iso: str
    overnight_cash_hint: str | None = None


def classify_moex_session(now_utc: datetime | None = None) -> MoexSessionStatus:
    """Classify the MOEX equity/derivatives session by Moscow time (UTC+3)."""
    utc_dt = _ensure_utc(now_utc) if now_utc is not None else datetime.now(tz=UTC)
    msk_dt = utc_dt.astimezone(MSK_TZ)
    mins = msk_dt.hour * 60 + msk_dt.minute
    weekday = msk_dt.weekday()  # 0=Mon .. 6=Sun

    session: MoexSessionCode
    label_ru: str
    is_thin: bool
    is_open: bool
    minutes_to_close: int | None

    if weekday < 5:
        if 6 * 60 + 50 <= mins < 9 * 60:
            session = "MORNING"
            label_ru = "Утренняя сессия (тонкий рынок)"
            is_thin = True
            is_open = True
            minutes_to_close = 9 * 60 - mins
        elif 9 * 60 <= mins < 18 * 60 + 50:
            session = "MAIN"
            label_ru = "Основная сессия MOEX"
            is_thin = False
            is_open = True
            minutes_to_close = (18 * 60 + 50) - mins
        elif 18 * 60 + 50 <= mins < 19 * 60:
            session = "CLOSING_AUCTION"
            label_ru = "Аукцион закрытия (тонкий рынок)"
            is_thin = True
            is_open = True
            minutes_to_close = 19 * 60 - mins
        elif 19 * 60 <= mins < 23 * 60 + 50:
            session = "EVENING"
            label_ru = "Вечерняя сессия (тонкий рынок)"
            is_thin = True
            is_open = True
            minutes_to_close = (23 * 60 + 50) - mins
        else:
            session = "CLOSED"
            label_ru = "Биржа закрыта"
            is_thin = False
            is_open = False
            minutes_to_close = None
    elif 9 * 60 + 50 <= mins < 19 * 60:
        session = "WEEKEND"
        label_ru = "Сессия выходного дня (тонкий рынок)"
        is_thin = True
        is_open = True
        minutes_to_close = 19 * 60 - mins
    else:
        session = "CLOSED"
        label_ru = "Биржа закрыта (выходной)"
        is_thin = False
        is_open = False
        minutes_to_close = None

    hint = (
        _OVERNIGHT_CASH_HINT_RU if minutes_to_close is not None and minutes_to_close <= 60 else None
    )
    return MoexSessionStatus(
        session=session,
        label_ru=label_ru,
        is_thin=is_thin,
        is_open=is_open,
        minutes_to_close=minutes_to_close,
        msk_time_iso=msk_dt.isoformat(),
        overnight_cash_hint=hint,
    )


def parse_strict_decimal(value: Any, *, field_name: str = "value") -> Decimal | None:
    """Parse a finite ``Decimal`` from ``Decimal``, ``int``, or ``str``, rejecting ``float``."""
    if value is None:
        return None
    if isinstance(value, bool | float):
        raise ValueError(
            f"{field_name}: float/bool не допускаются для денежных расчётов; "
            "передайте str, int или Decimal."
        )
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int | str):
        raw = str(value).strip()
        if not raw:
            raise ValueError(f"{field_name}: пустое числовое значение.")
        try:
            dec = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(f"{field_name}: некорректное десятичное значение {value!r}.") from exc
    else:
        raise ValueError(
            f"{field_name}: ожидается Decimal, int или str; получено {type(value).__name__}."
        )
    if not dec.is_finite():
        raise ValueError(f"{field_name}: требуется конечное значение Decimal; получено {dec!r}.")
    return dec


def is_forts_clearing_window(
    now_utc: datetime,
    ticker: str,
) -> tuple[bool, str | None]:
    """Check whether ``now_utc`` falls inside a FORTS clearing window (MSK) for ``ticker``."""
    from src.domain.instruments import get_instrument_spec

    spec = get_instrument_spec(ticker)
    if not spec.clearing_windows_msk:
        return False, None
    msk_dt = _ensure_utc(now_utc).astimezone(MSK_TZ)
    if msk_dt.weekday() >= 5:
        return False, None
    cur_mins = msk_dt.hour * 60 + msk_dt.minute
    for start_hm, end_hm in spec.clearing_windows_msk:
        try:
            sh, sm = (int(p) for p in start_hm.split(":"))
            eh, em = (int(p) for p in end_hm.split(":"))
        except ValueError:
            continue
        if (sh * 60 + sm) <= cur_mins < (eh * 60 + em):
            return True, f"{start_hm}–{end_hm} МСК"
    return False, None


def compute_open_positions_risk_rub(
    positions: list[Position],
    stop_prices: dict[str, Decimal],
) -> Decimal:
    """Sum exact Decimal open risk across positions that have a known protective stop price."""
    from src.domain.instruments import get_instrument_spec

    total = ZERO
    for pos in positions:
        if pos.quantity == 0:
            continue
        sym = pos.ticker.upper()
        stop_px = stop_prices.get(sym)
        if stop_px is None or stop_px <= ZERO:
            continue
        ref_px = (
            pos.last_price
            if (pos.last_price is not None and pos.last_price > ZERO)
            else pos.avg_price
        )
        if ref_px <= ZERO:
            continue
        if pos.quantity > 0 and stop_px >= ref_px:
            continue
        if pos.quantity < 0 and stop_px <= ref_px:
            continue
        spec = get_instrument_spec(sym)
        total += abs(ref_px - stop_px) * Decimal(abs(pos.quantity)) * spec.point_value
    return q2(total)


class RiskLimits(DecimalModel):
    """Active risk limits, anti-tilt guardrails, and Kill Switch state."""

    trading_halted: bool = False
    reason: str | None = None
    max_risk_per_trade_pct: Decimal = DEFAULT_MAX_RISK_PER_TRADE_PCT
    max_position_weight_pct: Decimal = DEFAULT_MAX_POSITION_WEIGHT_PCT
    max_position_pct: Decimal = DEFAULT_MAX_POSITION_WEIGHT_PCT
    daily_loss_limit_pct: Decimal = DEFAULT_DAILY_LOSS_LIMIT_PCT
    max_daily_loss_rub: Decimal = DEFAULT_MAX_DAILY_LOSS_RUB
    portfolio_heat_warn_pct: Decimal = DEFAULT_PORTFOLIO_HEAT_WARN_PCT
    max_portfolio_heat_pct: Decimal = DEFAULT_MAX_PORTFOLIO_HEAT_PCT
    wide_spread_warn_bps: Decimal = DEFAULT_WIDE_SPREAD_WARN_BPS
    wide_spread_block_bps: Decimal = ZERO
    wide_spread_atr_warn_pct: Decimal = DEFAULT_WIDE_SPREAD_ATR_WARN_PCT
    correlation_warn_threshold: Decimal = DEFAULT_CORRELATION_WARN_THRESHOLD
    correlation_block_threshold: Decimal = ZERO
    max_trades_per_day: int = Field(default=DEFAULT_MAX_TRADES_PER_DAY, ge=1, le=500)
    cooldown_losses_trigger: int = Field(default=DEFAULT_COOLDOWN_LOSSES_TRIGGER, ge=1, le=50)
    cooldown_minutes: int = Field(default=DEFAULT_COOLDOWN_MINUTES, ge=1, le=1440)
    cooldown_until_utc: datetime | None = None
    stock_commission_pct: Decimal = DEFAULT_STOCK_COMMISSION_PCT
    futures_commission_pct: Decimal = DEFAULT_FUTURES_COMMISSION_PCT
    block_overnight_warn: bool = True
    antitilt_enabled: bool = True
    updated_at: datetime | None = None

    @field_validator(
        "max_risk_per_trade_pct",
        "max_position_weight_pct",
        "max_position_pct",
        "daily_loss_limit_pct",
        "max_daily_loss_rub",
        "portfolio_heat_warn_pct",
        "max_portfolio_heat_pct",
        "wide_spread_warn_bps",
        "wide_spread_block_bps",
        "wide_spread_atr_warn_pct",
        "correlation_warn_threshold",
        "correlation_block_threshold",
        "stock_commission_pct",
        "futures_commission_pct",
        mode="before",
    )
    @classmethod
    def _validate_decimal(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class RiskCheckItem(DecimalModel):
    """Single pre-trade risk check verdict item."""

    code: str
    severity: RiskCheckSeverity
    message: str
    details: dict[str, Any] | None = None


class OrderDiffSideSnapshot(DecimalModel):
    """Portfolio exposure snapshot before or after a proposed order."""

    cash_rub: Decimal
    position_lots: int
    position_qty: int
    position_value_rub: Decimal
    ticker_weight_pct: Decimal
    sector_weight_pct: Decimal


class OrderDiffRequest(DecimalModel):
    """Draft order request evaluated by the pure RiskEngine."""

    ticker: str
    side: OrderSide
    order_type: OrderType = "MARKET"
    limit_price: Decimal | None = None
    entry_price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    risk_pct: Decimal | None = None
    risk_rub: Decimal | None = None
    notional_rub: Decimal | None = None
    lots: int | None = None
    source: str = "manual"
    reason: str | None = None
    time_in_force: TimeInForce = "DAY"

    @field_validator("time_in_force", mode="before")
    @classmethod
    def _normalize_time_in_force(cls, value: Any) -> str:
        if value is None:
            return "DAY"
        if not isinstance(value, str):
            raise ValueError("time_in_force должен быть строкой.")
        normalized = value.upper().strip()
        if normalized not in ("DAY", "IOC", "FOK", "POST_ONLY"):
            raise ValueError(f"Неподдерживаемый time_in_force={value!r}.")
        return normalized

    @field_validator("order_type", mode="before")
    @classmethod
    def _normalize_order_type(cls, value: Any) -> str:
        if value is None:
            return "MARKET"
        if not isinstance(value, str):
            raise ValueError("order_type должен быть строкой ('MARKET' или 'LIMIT').")
        normalized = value.upper().strip()
        if normalized not in ("MARKET", "LIMIT"):
            raise ValueError(f"Неподдерживаемый тип заявки order_type={value!r}.")
        return normalized

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("ticker должен быть строкой.")
        normalized = value.upper().strip()
        if not normalized:
            raise ValueError("ticker не может быть пустым.")
        return normalized

    @field_validator(
        "limit_price",
        "entry_price",
        "stop_loss",
        "take_profit",
        "risk_pct",
        "risk_rub",
        "notional_rub",
        mode="before",
    )
    @classmethod
    def _validate_decimal_fields(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class OrderDiffEvaluation(DecimalModel):
    """Pure pre-trade evaluation result before persistence."""

    ticker: str
    ticker_name: str
    sector: str
    side: OrderSide
    order_type: OrderType = "MARKET"
    limit_price: Decimal | None = None
    lots: int
    quantity: int
    lot_size: int
    entry_price: Decimal
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    stop_distance_pct: Decimal | None = None
    take_distance_pct: Decimal | None = None
    notional_rub: Decimal
    commission_rub: Decimal
    total_cash_impact_rub: Decimal
    round_trip_commission_rub: Decimal = ZERO
    estimated_spread_cost_rub: Decimal = ZERO
    total_friction_rub: Decimal = ZERO
    friction_pct_of_target: Decimal | None = None
    commission_rate_pct: Decimal = DEFAULT_COMMISSION_RATE_PCT
    is_short_entry: bool = False
    is_reducing_position: bool = False
    risk_rub: Decimal | None = None
    risk_pct: Decimal | None = None
    potential_profit_rub: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    before: OrderDiffSideSnapshot
    after: OrderDiffSideSnapshot
    checks: list[RiskCheckItem] = Field(default_factory=list)
    active_news_shock: dict[str, Any] | None = None
    pre_trade_checks: dict[str, Any] | None = None
    verdict: RiskCheckSeverity
    time_in_force: TimeInForce = "DAY"


class OrderDiffView(DecimalModel):
    """Full persisted Order Diff view exposed over REST and AI Copilot."""

    id: str
    broker_mode: BrokerMode
    source: str
    status: OrderDiffStatus
    verdict: RiskCheckSeverity
    ticker: str
    ticker_name: str
    sector: str
    side: OrderSide
    order_type: OrderType = "MARKET"
    limit_price: Decimal | None = None
    lots: int
    quantity: int
    lot_size: int
    entry_price: Decimal
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    stop_distance_pct: Decimal | None = None
    take_distance_pct: Decimal | None = None
    stop_noise_prob_pct: Decimal | None = None
    safe_stop_price: Decimal | None = None
    noise_band_low: Decimal | None = None
    noise_band_high: Decimal | None = None
    notional_rub: Decimal
    commission_rub: Decimal
    total_cash_impact_rub: Decimal
    round_trip_commission_rub: Decimal = ZERO
    estimated_spread_cost_rub: Decimal = ZERO
    total_friction_rub: Decimal = ZERO
    friction_pct_of_target: Decimal | None = None
    commission_rate_pct: Decimal = DEFAULT_COMMISSION_RATE_PCT
    is_short_entry: bool = False
    is_reducing_position: bool = False
    risk_rub: Decimal | None = None
    risk_pct: Decimal | None = None
    potential_profit_rub: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    before: OrderDiffSideSnapshot
    after: OrderDiffSideSnapshot
    checks: list[RiskCheckItem] = Field(default_factory=list)
    personal_meta: dict[str, Any] | None = None
    active_news_shock: dict[str, Any] | None = None
    pre_trade_checks: dict[str, Any] | None = None
    execution: OrderResult | None = None
    reason: str | None = None
    created_at: datetime
    updated_at: datetime
    executed_at: datetime | None = None
    time_in_force: TimeInForce = "DAY"


class TradeRecordView(DecimalModel):
    """Executed paper trade record with lot and notional metadata."""

    id: int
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


def _position_market_value(pos: Position) -> Decimal:
    if pos.market_value is not None:
        return q2(pos.market_value)
    if pos.last_price is not None and pos.last_price > ZERO:
        return q2(Decimal(pos.quantity) * pos.last_price)
    return q2(Decimal(pos.quantity) * pos.avg_price)


def _ticker_sector(ticker: str) -> str:
    symbol = ticker.upper()
    meta = DEFAULT_TICKER_META.get(symbol) or NEO_PERP_META.get(symbol)
    return meta.sector if meta is not None else "MOEX"


def _fmt_dec(value: Decimal) -> str:
    return format(q2(value), "f")


def _compute_verdict(checks: list[RiskCheckItem]) -> RiskCheckSeverity:
    if any(item.severity == "BLOCK" for item in checks):
        return "BLOCK"
    if any(item.severity == "WARN" for item in checks):
        return "WARN"
    return "OK"


class RiskSizeRequest(DecimalModel):
    """Stateless risk-first position sizing request."""

    ticker: str
    side: OrderSide
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None = None
    risk_rub: Decimal | None = None
    risk_pct: Decimal | None = None

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("ticker не может быть пустым.")
        return value.upper().strip()

    @field_validator(
        "entry_price",
        "stop_loss",
        "take_profit",
        "risk_rub",
        "risk_pct",
        mode="before",
    )
    @classmethod
    def _validate_decimals(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class RiskSizeResponse(DecimalModel):
    """Pure Decimal risk-first sizing output consumed directly by the interactive chart."""

    ticker: str
    side: OrderSide
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None = None
    lots: int
    quantity: int
    lot_size: int
    point_value: Decimal
    notional_rub: Decimal
    risk_rub: Decimal
    risk_pct: Decimal | None = None
    potential_profit_rub: Decimal | None = None
    rr_ratio: Decimal | None = None
    open_risk_rub: Decimal = ZERO
    open_risk_pct: Decimal = ZERO
    portfolio_heat_pct: Decimal = ZERO
    warnings: list[str] = Field(default_factory=list)
    checks: list[RiskCheckItem] = Field(default_factory=list)
    verdict: RiskCheckSeverity = "OK"


def macro_group_of(ticker: str) -> str | None:
    """Return explicit macro group id, or a sector group for TQBR equities."""
    sym = ticker.upper().strip()
    for group, members in MACRO_GROUPS.items():
        if sym in members:
            return group
    meta = DEFAULT_TICKER_META.get(sym)
    if meta is not None and meta.asset_class == "stock" and not meta.is_index:
        return f"SECTOR:{meta.sector}"
    return None


def compute_spread_metrics(
    spread_abs: Decimal | None,
    entry_price: Decimal,
    atr: Decimal | None = None,
) -> dict[str, Decimal | None]:
    """Exact Decimal spread in bps of price and as % of ATR."""
    if spread_abs is None or spread_abs <= ZERO or entry_price <= ZERO:
        return {"spread_abs": None, "spread_bps": None, "spread_atr_pct": None}
    bps = q2(spread_abs / entry_price * _BPS)
    atr_pct = q2(spread_abs / atr * HUNDRED) if atr is not None and atr > ZERO else None
    return {"spread_abs": spread_abs, "spread_bps": bps, "spread_atr_pct": atr_pct}


def evaluate_wide_spread(
    ticker: str,
    metrics: dict[str, Decimal | None],
    limits: RiskLimits,
) -> RiskCheckItem | None:
    """WIDE_SPREAD_VETO: WARN above warn thresholds, BLOCK above optional block bps."""
    bps = metrics.get("spread_bps")
    atr_pct = metrics.get("spread_atr_pct")
    if bps is None:
        return None
    blocked = limits.wide_spread_block_bps > ZERO and bps > limits.wide_spread_block_bps
    warn_bps = limits.wide_spread_warn_bps > ZERO and bps > limits.wide_spread_warn_bps
    warn_atr = (
        limits.wide_spread_atr_warn_pct > ZERO
        and atr_pct is not None
        and atr_pct > limits.wide_spread_atr_warn_pct
    )
    if not (blocked or warn_bps or warn_atr):
        return None
    atr_txt = f", {_fmt_dec(atr_pct)}% ATR" if atr_pct is not None else ""
    return RiskCheckItem(
        code="WIDE_SPREAD_VETO",
        severity="BLOCK" if blocked else "WARN",
        message=(
            f"Широкий спред по {ticker}: {_fmt_dec(bps)} bps{atr_txt} — "
            "высокая стоимость входа/выхода."
        ),
        details={
            "spread_bps": format(bps, "f"),
            "spread_atr_pct": format(atr_pct, "f") if atr_pct is not None else None,
        },
    )


def evaluate_correlated_exposure(
    ticker: str,
    side: OrderSide,
    positions: list[Position],
    limits: RiskLimits,
    correlations: Mapping[str, Decimal] | None = None,
) -> tuple[list[RiskCheckItem], dict[str, Any]]:
    """Detect hidden risk doubling via historical correlation or explicit macro groups."""
    sym = ticker.upper().strip()
    side_sign = 1 if side == OrderSide.BUY else -1
    own_group = macro_group_of(sym)
    corr_map = {k.upper(): v for k, v in (correlations or {}).items()}
    peers: list[dict[str, Any]] = []
    worst: Decimal = ZERO
    worst_group: str | None = None
    for pos in positions:
        peer = pos.ticker.upper()
        if peer == sym or pos.quantity == 0:
            continue
        pos_sign = 1 if pos.quantity > 0 else -1
        peer_group = macro_group_of(peer)
        same_group = own_group is not None and own_group == peer_group
        corr = corr_map.get(peer)
        effective = Decimal(side_sign * pos_sign) * (
            corr if corr is not None else (Decimal(1) if same_group else ZERO)
        )
        if same_group and effective < Decimal(1) and corr is None:
            effective = ZERO
        if effective > ZERO:
            peers.append(
                {
                    "ticker": peer,
                    "corr": format(q2(corr), "f") if corr is not None else None,
                    "group": own_group if same_group else None,
                    "effective": format(q2(effective), "f"),
                }
            )
            if effective > worst:
                worst = effective
                worst_group = own_group if same_group else None
    checks: list[RiskCheckItem] = []
    status = "OK"
    if peers:
        is_macro = worst_group is not None and not worst_group.startswith("SECTOR:")
        code = "MACRO_CONCENTRATION" if is_macro else "CORRELATED_EXPOSURE"
        block = (
            limits.correlation_block_threshold > ZERO
            and worst >= limits.correlation_block_threshold
        )
        warn = (
            limits.correlation_warn_threshold > ZERO and worst >= limits.correlation_warn_threshold
        )
        if block or warn:
            names = ", ".join(p["ticker"] for p in peers)
            status = "BLOCK" if block else "WARN"
            checks.append(
                RiskCheckItem(
                    code=code,
                    severity="BLOCK" if block else "WARN",
                    message=(
                        f"Скрытое удвоение риска: {sym} коррелирует с открытыми позициями "
                        f"({names}); эффективная корреляция {_fmt_dec(worst)}"
                        + (f", группа {worst_group}" if worst_group else "")
                        + "."
                    ),
                    details={"peers": peers, "group": worst_group},
                )
            )
    summary = {
        "status": status,
        "group": own_group,
        "max_effective_corr": format(q2(worst), "f"),
        "peers": peers,
    }
    return checks, summary


def evaluate_order_diff(
    request: OrderDiffRequest,
    portfolio: PortfolioSummary,
    limits: RiskLimits,
    *,
    resolved_entry_price: Decimal | None = None,
    commission_rate_pct: Decimal | None = None,
    now_utc: datetime | None = None,
    trades_today_count: int = 0,
    spread_abs: Decimal | None = None,
    short_allowed: bool | None = None,
    active_news_shock: dict[str, Any] | None = None,
    open_positions_risk_rub: Decimal = ZERO,
    atr: Decimal | None = None,
    correlations: Mapping[str, Decimal] | None = None,
) -> OrderDiffEvaluation:
    """Evaluate exact lot sizing, before/after portfolio exposure, friction, and risk rules."""
    from src.domain.instruments import get_instrument_spec

    checks: list[RiskCheckItem] = []
    symbol = request.ticker.upper().strip()
    meta = DEFAULT_TICKER_META.get(symbol) or NEO_PERP_META.get(symbol)
    if meta is None and portfolio.broker_mode == BrokerMode.PAPER:
        meta = LIQUID_BONDS_META.get(symbol)
    spec = get_instrument_spec(symbol)
    point_value = spec.point_value
    ticker_name = meta.name if meta is not None else symbol
    sector = meta.sector if meta is not None else "MOEX"
    lot_size = spec.lot_size
    is_tradeable = meta is not None and not meta.is_index and meta.board not in {"ROPD", "SNDX"}
    asset_class = meta.asset_class if meta is not None else "stock"
    effective_short_allowed = (
        short_allowed if short_allowed is not None else (meta.short_allowed if meta else False)
    )

    existing_pos = next(
        (p for p in portfolio.positions if p.ticker.upper() == symbol),
        None,
    )
    current_qty = existing_pos.quantity if existing_pos is not None else 0
    current_lots = existing_pos.lots if existing_pos is not None else 0
    current_avg_price = q2(existing_pos.avg_price) if existing_pos is not None else ZERO
    if meta is None and existing_pos is not None and existing_pos.lot_size > 0:
        lot_size = existing_pos.lot_size

    equity = q2(portfolio.total_equity_rub)
    cash = q2(portfolio.cash_rub)
    if commission_rate_pct is not None:
        comm_rate = commission_rate_pct
    elif spec.asset_class == "neo_perp":
        comm_rate = spec.commission_pct
    elif asset_class == "futures":
        comm_rate = limits.futures_commission_pct
    else:
        comm_rate = limits.stock_commission_pct
    if comm_rate < ZERO:
        comm_rate = DEFAULT_COMMISSION_RATE_PCT

    current_ticker_value = _position_market_value(existing_pos) if existing_pos else ZERO
    current_sector_value = sum(
        (
            _position_market_value(p)
            for p in portfolio.positions
            if _ticker_sector(p.ticker) == sector
        ),
        ZERO,
    )
    before_ticker_weight_pct = (
        q2(current_ticker_value / equity * HUNDRED) if equity > ZERO else ZERO
    )
    before_sector_weight_pct = (
        q2(current_sector_value / equity * HUNDRED) if equity > ZERO else ZERO
    )
    before = OrderDiffSideSnapshot(
        cash_rub=cash,
        position_lots=current_lots,
        position_qty=current_qty,
        position_value_rub=q2(current_ticker_value),
        ticker_weight_pct=before_ticker_weight_pct,
        sector_weight_pct=before_sector_weight_pct,
    )

    sizing_errors: list[str] = []
    if not is_tradeable:
        sizing_errors.append(
            f"Инструмент {symbol} недоступен для торговых заявок (индекс или вне вселенной MOEX)."
        )

    order_type: OrderType = request.order_type
    limit_price: Decimal | None = None
    if order_type == "LIMIT":
        if request.limit_price is None or request.limit_price <= ZERO:
            sizing_errors.append(
                "Для лимитной заявки (LIMIT) требуется положительная цена (limit_price > 0)."
            )
            raw_entry = (
                request.entry_price if request.entry_price is not None else resolved_entry_price
            )
        else:
            limit_price = q2(request.limit_price)
            raw_entry = limit_price
    else:
        raw_entry = request.entry_price if request.entry_price is not None else resolved_entry_price

    if raw_entry is None or raw_entry <= ZERO:
        entry_price = ZERO
        if order_type != "LIMIT" or limit_price is not None:
            sizing_errors.append(f"Не указана корректная цена входа для {symbol}.")
    else:
        entry_price = q2(raw_entry)

    stop_loss = q2(request.stop_loss) if request.stop_loss is not None else None
    take_profit = q2(request.take_profit) if request.take_profit is not None else None

    stop_valid = False
    if stop_loss is not None:
        if stop_loss <= ZERO:
            sizing_errors.append("Стоп-лосс должен быть положительной ценой.")
        elif entry_price > ZERO:
            if request.side == OrderSide.BUY and stop_loss >= entry_price:
                sizing_errors.append(
                    f"Для покупки стоп-лосс ({_fmt_dec(stop_loss)} ₽) должен быть ниже "
                    f"цены входа ({_fmt_dec(entry_price)} ₽)."
                )
            elif request.side == OrderSide.SELL and stop_loss <= entry_price:
                sizing_errors.append(
                    f"Для продажи стоп-лосс ({_fmt_dec(stop_loss)} ₽) должен быть выше "
                    f"цены входа ({_fmt_dec(entry_price)} ₽)."
                )
            else:
                stop_valid = True

    take_valid = False
    take_direction_warn: str | None = None
    if take_profit is not None:
        if take_profit <= ZERO:
            sizing_errors.append("Тейк-профит должен быть положительной ценой.")
        elif entry_price > ZERO:
            if request.side == OrderSide.BUY and take_profit <= entry_price:
                take_direction_warn = (
                    f"Тейк-профит ({_fmt_dec(take_profit)} ₽) для покупки не выше "
                    f"цены входа ({_fmt_dec(entry_price)} ₽)."
                )
            elif request.side == OrderSide.SELL and take_profit >= entry_price:
                take_direction_warn = (
                    f"Тейк-профит ({_fmt_dec(take_profit)} ₽) для продажи не ниже "
                    f"цены входа ({_fmt_dec(entry_price)} ₽)."
                )
            else:
                take_valid = True

    # Lot sizing with strict Decimal ROUND_FLOOR to whole lots >= 0.
    sized_lots = 0
    if request.lots is not None:
        if request.lots <= 0:
            sizing_errors.append("Количество лотов должно быть положительным целым числом.")
        else:
            sized_lots = request.lots
    elif request.risk_rub is not None or request.risk_pct is not None:
        if stop_loss is None:
            sizing_errors.append(
                "Для расчёта размера позиции по риску необходимо указать стоп-лосс."
            )
        elif not stop_valid or entry_price <= ZERO:
            # Stop direction or entry price error already added above.
            pass
        else:
            risk_budget: Decimal | None = None
            if request.risk_rub is not None:
                if request.risk_rub <= ZERO:
                    sizing_errors.append("Бюджет риска (risk_rub) должен быть больше нуля.")
                else:
                    risk_budget = request.risk_rub
            elif request.risk_pct is not None:
                if request.risk_pct <= ZERO:
                    sizing_errors.append("Риск на сделку (risk_pct) должен быть больше нуля.")
                elif equity <= ZERO:
                    sizing_errors.append(
                        "Капитал портфеля должен быть положительным для расчёта риска."
                    )
                else:
                    risk_budget = equity * request.risk_pct / HUNDRED

            if risk_budget is not None:
                per_share_risk = abs(entry_price - stop_loss)
                lot_risk = per_share_risk * Decimal(lot_size) * point_value
                if lot_risk <= ZERO:
                    sizing_errors.append("Риск на 1 лот равен нулю — проверьте стоп-лосс.")
                else:
                    computed_lots = int(
                        (risk_budget / lot_risk).to_integral_value(rounding=ROUND_FLOOR)
                    )
                    if computed_lots <= 0:
                        sizing_errors.append(
                            f"Бюджет риска ({_fmt_dec(risk_budget)} ₽) недостаточен даже "
                            f"для 1 лота (риск 1 лота: {_fmt_dec(lot_risk)} ₽)."
                        )
                    else:
                        sized_lots = computed_lots
    elif request.notional_rub is not None:
        if request.notional_rub <= ZERO:
            sizing_errors.append("Сумма заявки (notional_rub) должна быть больше нуля.")
        elif entry_price <= ZERO:
            pass
        else:
            lot_cost = entry_price * Decimal(lot_size) * point_value
            computed_lots = int(
                (request.notional_rub / lot_cost).to_integral_value(rounding=ROUND_FLOOR)
            )
            if computed_lots <= 0:
                sizing_errors.append(
                    f"Сумма заявки ({_fmt_dec(request.notional_rub)} ₽) недостаточна даже "
                    f"для 1 лота (стоимость 1 лота: {_fmt_dec(lot_cost)} ₽)."
                )
            else:
                sized_lots = computed_lots
    else:
        sizing_errors.append("Укажите количество лотов, сумму заявки либо риск со стоп-лоссом.")

    safe_lots = max(sized_lots, 0)
    quantity = safe_lots * lot_size
    notional_rub = (
        q2(entry_price * Decimal(quantity) * point_value)
        if entry_price > ZERO and quantity > 0
        else ZERO
    )
    if spec.fee_model == "fixed_rub_per_contract" and commission_rate_pct is None:
        commission_rub = spec.leg_commission_rub(notional_rub, safe_lots)
    else:
        commission_rub = compute_commission(notional_rub, comm_rate)
    round_trip_commission_rub = q2(commission_rub * _TWO)
    if quantity > 0 and notional_rub > ZERO:
        if spread_abs is not None and spread_abs > ZERO:
            estimated_spread_cost_rub = q2(spread_abs * Decimal(quantity) * point_value)
        else:
            estimated_spread_cost_rub = q2(notional_rub * DEFAULT_SPREAD_ESTIMATE_RATE)
    else:
        estimated_spread_cost_rub = ZERO
    total_friction_rub = q2(round_trip_commission_rub + estimated_spread_cost_rub)

    is_reducing_position = safe_lots > 0 and (
        (current_qty > 0 and request.side == OrderSide.SELL and quantity <= current_qty)
        or (current_qty < 0 and request.side == OrderSide.BUY and quantity <= abs(current_qty))
    )
    is_short_entry = (
        request.side == OrderSide.SELL
        and effective_short_allowed
        and quantity > max(0, current_qty)
    )
    short_open_qty = max(0, quantity - max(0, current_qty)) if is_short_entry else 0
    short_open_notional = (
        q2(Decimal(short_open_qty) * entry_price * point_value) if short_open_qty > 0 else ZERO
    )

    if quantity > 0:
        if request.side == OrderSide.BUY:
            if current_qty < 0:
                close_short_qty = min(quantity, abs(current_qty))
                open_long_qty = quantity - close_short_qty
                released_coll = q2(Decimal(close_short_qty) * current_avg_price * point_value)
                realized_short_gross = q2(
                    (current_avg_price - entry_price) * Decimal(close_short_qty) * point_value
                )
                open_long_cost = q2(Decimal(open_long_qty) * entry_price * point_value)
                total_cash_impact_rub = q2(
                    released_coll + realized_short_gross - open_long_cost - commission_rub
                )
            else:
                total_cash_impact_rub = q2(-(notional_rub + commission_rub))
        elif is_short_entry:
            close_long_qty = max(0, current_qty)
            close_long_proceeds = q2(Decimal(close_long_qty) * entry_price * point_value)
            total_cash_impact_rub = q2(close_long_proceeds - short_open_notional - commission_rub)
        else:
            total_cash_impact_rub = q2(notional_rub - commission_rub)
    else:
        total_cash_impact_rub = ZERO

    stop_distance_pct: Decimal | None = None
    risk_rub: Decimal | None = None
    risk_pct: Decimal | None = None
    if stop_loss is not None and stop_valid and entry_price > ZERO:
        per_share_risk = abs(entry_price - stop_loss)
        # Signed relative to entry: long SL below entry is negative (e.g. -11.20%).
        stop_distance_pct = q2((stop_loss - entry_price) / entry_price * HUNDRED)
        if quantity > 0:
            risk_rub = q2(per_share_risk * Decimal(quantity) * point_value)
            risk_pct = q2(risk_rub / equity * HUNDRED) if equity > ZERO else None

    take_distance_pct: Decimal | None = None
    potential_profit_rub: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    friction_pct_of_target: Decimal | None = None
    if take_profit is not None and take_valid and entry_price > ZERO:
        per_share_reward = abs(take_profit - entry_price)
        # Signed relative to entry: long TP above entry is positive (e.g. +9.12%).
        take_distance_pct = q2((take_profit - entry_price) / entry_price * HUNDRED)
        if quantity > 0:
            potential_profit_rub = q2(per_share_reward * Decimal(quantity) * point_value)
            if potential_profit_rub > ZERO:
                friction_pct_of_target = q2(total_friction_rub / potential_profit_rub * HUNDRED)
            if risk_rub is not None and risk_rub > ZERO:
                risk_reward_ratio = q2(potential_profit_rub / risk_rub)

    # After snapshot calculation.
    after_cash = q2(cash + total_cash_impact_rub)
    after_equity = q2(max(ZERO, equity - commission_rub))
    if request.side == OrderSide.BUY:
        after_qty = current_qty + quantity
        after_lots = after_qty // max(lot_size, 1)
        if current_qty < 0:
            after_pos_value = q2(Decimal(after_qty) * entry_price * point_value)
            after_sector_value = q2(
                max(ZERO, current_sector_value - abs(current_ticker_value)) + abs(after_pos_value)
            )
        else:
            after_pos_value = q2(current_ticker_value + notional_rub)
            after_sector_value = q2(current_sector_value + notional_rub)
    elif effective_short_allowed:
        after_qty = current_qty - quantity
        after_lots = after_qty // max(lot_size, 1)
        if is_short_entry:
            after_pos_value = q2(Decimal(after_qty) * entry_price * point_value)
            after_sector_value = q2(
                max(ZERO, current_sector_value - abs(current_ticker_value)) + abs(after_pos_value)
            )
        else:
            reduced_value = min(notional_rub, current_ticker_value)
            after_pos_value = q2(current_ticker_value - reduced_value)
            after_sector_value = q2(max(ZERO, current_sector_value - reduced_value))
    else:
        after_qty = max(0, current_qty - quantity)
        after_lots = max(0, current_lots - safe_lots)
        reduced_value = min(notional_rub, current_ticker_value)
        after_pos_value = q2(current_ticker_value - reduced_value)
        after_sector_value = q2(max(ZERO, current_sector_value - reduced_value))

    after_ticker_weight_pct = (
        q2(after_pos_value / after_equity * HUNDRED) if after_equity > ZERO else ZERO
    )
    after_sector_weight_pct = (
        q2(after_sector_value / after_equity * HUNDRED) if after_equity > ZERO else ZERO
    )
    after = OrderDiffSideSnapshot(
        cash_rub=after_cash,
        position_lots=after_lots,
        position_qty=after_qty,
        position_value_rub=after_pos_value,
        ticker_weight_pct=after_ticker_weight_pct,
        sector_weight_pct=after_sector_weight_pct,
    )

    # 1. Kill Switch
    if limits.trading_halted or portfolio.trading_halted:
        halted_reason = f" ({limits.reason})" if limits.reason else ""
        checks.append(
            RiskCheckItem(
                code="KILL_SWITCH",
                severity="BLOCK",
                message=f"Торги остановлены: активен Kill Switch{halted_reason}.",
            )
        )
    else:
        checks.append(
            RiskCheckItem(
                code="KILL_SWITCH",
                severity="OK",
                message="Kill Switch выключен — торговля разрешена.",
            )
        )

    # 2. Read-only broker gate
    if portfolio.broker_mode == BrokerMode.TINVEST_READONLY:
        checks.append(
            RiskCheckItem(
                code="READONLY_BROKER",
                severity="BLOCK",
                message="Режим T-Invest Read-Only: исполнение заявок физически заблокировано.",
            )
        )

    # 3. Sizing / instrument / stop direction validation
    for err_msg in sizing_errors:
        checks.append(
            RiskCheckItem(
                code="SIZING_INVALID",
                severity="BLOCK",
                message=err_msg,
            )
        )

    # 4. Daily loss limit
    daily_loss_pct_hit = (
        limits.daily_loss_limit_pct > ZERO
        and portfolio.daily_pnl_pct <= -limits.daily_loss_limit_pct
    )
    daily_loss_rub_hit = (
        limits.max_daily_loss_rub > ZERO and -portfolio.daily_pnl_rub >= limits.max_daily_loss_rub
    )
    if daily_loss_pct_hit or daily_loss_rub_hit:
        checks.append(
            RiskCheckItem(
                code="DAILY_LOSS_LIMIT",
                severity="BLOCK",
                message=(
                    f"Достигнут дневной лимит убытка: P&L {_fmt_dec(portfolio.daily_pnl_rub)} ₽ "
                    f"({_fmt_dec(portfolio.daily_pnl_pct)}%), лимит "
                    f"-{_fmt_dec(limits.daily_loss_limit_pct)}% / "
                    f"-{_fmt_dec(limits.max_daily_loss_rub)} ₽."
                ),
            )
        )
    else:
        checks.append(
            RiskCheckItem(
                code="DAILY_LOSS_LIMIT",
                severity="OK",
                message=(
                    f"Дневной P&L ({_fmt_dec(portfolio.daily_pnl_pct)}%) в пределах лимита "
                    f"-{_fmt_dec(limits.daily_loss_limit_pct)}%."
                ),
            )
        )

    # 5. Max risk per trade & missing stop warning
    if stop_loss is None:
        checks.append(
            RiskCheckItem(
                code="MISSING_STOP_LOSS",
                severity="WARN",
                message="Заявка без стоп-лосса: риск по сделке не ограничен.",
            )
        )
    elif risk_pct is not None:
        if risk_pct > limits.max_risk_per_trade_pct:
            checks.append(
                RiskCheckItem(
                    code="MAX_RISK_PER_TRADE",
                    severity="BLOCK",
                    message=(
                        f"Риск на сделку ({_fmt_dec(risk_pct)}%, {_fmt_dec(risk_rub or ZERO)} ₽) "
                        f"превышает лимит {_fmt_dec(limits.max_risk_per_trade_pct)}%."
                    ),
                )
            )
        else:
            checks.append(
                RiskCheckItem(
                    code="MAX_RISK_PER_TRADE",
                    severity="OK",
                    message=(
                        f"Риск на сделку ({_fmt_dec(risk_pct)}%) в пределах лимита "
                        f"{_fmt_dec(limits.max_risk_per_trade_pct)}%."
                    ),
                )
            )

    # 5b. Portfolio heat (open positions risk + proposed trade risk)
    effective_open_risk = max(ZERO, q2(open_positions_risk_rub))
    proposed_risk = risk_rub if (risk_rub is not None and risk_rub > ZERO) else ZERO
    if equity > ZERO and (effective_open_risk > ZERO or proposed_risk > ZERO):
        total_heat_rub = q2(effective_open_risk + proposed_risk)
        total_heat_pct = q2(total_heat_rub / equity * HUNDRED)
        if limits.max_portfolio_heat_pct > ZERO and total_heat_pct > limits.max_portfolio_heat_pct:
            checks.append(
                RiskCheckItem(
                    code="PORTFOLIO_HEAT",
                    severity="BLOCK",
                    message=(
                        f"Перегрев портфеля (portfolio heat): {_fmt_dec(total_heat_pct)}% "
                        f"({_fmt_dec(total_heat_rub)} ₽) превышает лимит "
                        f"{_fmt_dec(limits.max_portfolio_heat_pct)}%."
                    ),
                    details={
                        "open_risk_rub": format(effective_open_risk, "f"),
                        "proposed_risk_rub": format(proposed_risk, "f"),
                        "portfolio_heat_pct": format(total_heat_pct, "f"),
                    },
                )
            )
        elif (
            limits.portfolio_heat_warn_pct > ZERO
            and total_heat_pct > limits.portfolio_heat_warn_pct
        ):
            checks.append(
                RiskCheckItem(
                    code="PORTFOLIO_HEAT",
                    severity="WARN",
                    message=(
                        f"Повышенный риск портфеля (portfolio heat): {_fmt_dec(total_heat_pct)}% "
                        f"({_fmt_dec(total_heat_rub)} ₽, "
                        f"порог {_fmt_dec(limits.portfolio_heat_warn_pct)}%)."
                    ),
                    details={
                        "open_risk_rub": format(effective_open_risk, "f"),
                        "proposed_risk_rub": format(proposed_risk, "f"),
                        "portfolio_heat_pct": format(total_heat_pct, "f"),
                    },
                )
            )
        else:
            checks.append(
                RiskCheckItem(
                    code="PORTFOLIO_HEAT",
                    severity="OK",
                    message=(
                        f"Риск портфеля (portfolio heat): {_fmt_dec(total_heat_pct)}% "
                        f"(лимит {_fmt_dec(limits.max_portfolio_heat_pct)}%)."
                    ),
                    details={
                        "open_risk_rub": format(effective_open_risk, "f"),
                        "proposed_risk_rub": format(proposed_risk, "f"),
                        "portfolio_heat_pct": format(total_heat_pct, "f"),
                    },
                )
            )

    if take_direction_warn is not None:
        checks.append(
            RiskCheckItem(
                code="TAKE_PROFIT_DIRECTION",
                severity="WARN",
                message=take_direction_warn,
            )
        )

    # 6. Position weight limit (enforced for BOTH long expansion and short entry/expansion)
    after_weight_abs = abs(after.ticker_weight_pct)
    increases_exposure = (request.side == OrderSide.BUY and after_qty > 0) or is_short_entry
    if increases_exposure:
        if after_weight_abs > limits.max_position_weight_pct:
            checks.append(
                RiskCheckItem(
                    code="MAX_POSITION_WEIGHT",
                    severity="BLOCK",
                    message=(
                        f"Вес позиции {symbol} после сделки ({_fmt_dec(after_weight_abs)}%) "
                        f"превышает лимит {_fmt_dec(limits.max_position_weight_pct)}%."
                    ),
                )
            )
        else:
            checks.append(
                RiskCheckItem(
                    code="MAX_POSITION_WEIGHT",
                    severity="OK",
                    message=(
                        f"Вес позиции {symbol} ({_fmt_dec(after_weight_abs)}%) "
                        f"в пределах лимита {_fmt_dec(limits.max_position_weight_pct)}%."
                    ),
                )
            )
    else:
        checks.append(
            RiskCheckItem(
                code="MAX_POSITION_WEIGHT",
                severity="OK",
                message=(
                    f"Сделка снижает вес позиции {symbol}: "
                    f"{_fmt_dec(abs(before.ticker_weight_pct))}% → "
                    f"{_fmt_dec(after_weight_abs)}%."
                ),
            )
        )

    # 7. Cash / position sufficiency
    if request.side == OrderSide.BUY:
        if after.cash_rub < ZERO:
            checks.append(
                RiskCheckItem(
                    code="INSUFFICIENT_CASH",
                    severity="BLOCK",
                    message=(
                        f"Недостаточно средств: остаток после сделки {_fmt_dec(after.cash_rub)} ₽ "
                        f"(доступно {_fmt_dec(cash)} ₽, требуется "
                        f"{_fmt_dec(abs(total_cash_impact_rub))} ₽ с учётом комиссии)."
                    ),
                )
            )
        else:
            checks.append(
                RiskCheckItem(
                    code="CASH_CHECK",
                    severity="OK",
                    message=(
                        f"Свободных средств достаточно: остаток после сделки "
                        f"{_fmt_dec(after.cash_rub)} ₽."
                    ),
                )
            )
    else:
        if is_short_entry:
            required_margin = q2(short_open_notional + commission_rub)
            if required_margin > cash:
                checks.append(
                    RiskCheckItem(
                        code="INSUFFICIENT_CASH",
                        severity="BLOCK",
                        message=(
                            f"Недостаточно средств для обеспечения шорта {symbol}: "
                            f"требуется {_fmt_dec(required_margin)} ₽, доступно {_fmt_dec(cash)} ₽."
                        ),
                    )
                )
            else:
                checks.append(
                    RiskCheckItem(
                        code="POSITION_CHECK",
                        severity="OK",
                        message=(
                            f"Шорт разрешён ({symbol}): обеспечение "
                            f"{_fmt_dec(required_margin)} ₽ покрыто кэшем {_fmt_dec(cash)} ₽."
                        ),
                    )
                )
        elif quantity > current_qty:
            checks.append(
                RiskCheckItem(
                    code="INSUFFICIENT_POSITION",
                    severity="BLOCK",
                    message=(
                        f"Недостаточно бумаг {symbol}: к продаже {quantity} шт., "
                        f"в наличии {current_qty} шт."
                    ),
                )
            )
        else:
            checks.append(
                RiskCheckItem(
                    code="POSITION_CHECK",
                    severity="OK",
                    message=(f"Позиции достаточно: к продаже {quantity} шт. из {current_qty} шт."),
                )
            )

    # 8. Anti-tilt: averaging down warning
    if (
        request.side == OrderSide.BUY
        and current_qty > 0
        and entry_price > ZERO
        and current_avg_price > ZERO
        and entry_price < current_avg_price
    ):
        checks.append(
            RiskCheckItem(
                code="AVERAGING_DOWN",
                severity="WARN",
                message=(
                    f"Анти-тильт: усреднение вниз — цена входа ({_fmt_dec(entry_price)} ₽) "
                    f"ниже средней цены позиции ({_fmt_dec(current_avg_price)} ₽)."
                ),
            )
        )

    # 9. Round-trip friction ratio warning (> 25% of target profit)
    if friction_pct_of_target is not None and friction_pct_of_target > HIGH_FRICTION_WARN_PCT:
        checks.append(
            RiskCheckItem(
                code="HIGH_FRICTION_RATIO",
                severity="WARN",
                message=(
                    f"Высокая доля издержек (комиссия туда-обратно + спред): "
                    f"{_fmt_dec(total_friction_rub)} ₽ "
                    f"({_fmt_dec(friction_pct_of_target)}% от целевой прибыли)."
                ),
            )
        )

    # 10. Anti-tilt: daily trades limit (master `antitilt_enabled` toggle bypasses only anti-tilt)
    if (
        limits.antitilt_enabled
        and limits.max_trades_per_day > 0
        and trades_today_count >= limits.max_trades_per_day
    ):
        checks.append(
            RiskCheckItem(
                code="MAX_TRADES_PER_DAY",
                severity="BLOCK",
                message=(
                    f"Анти-тильт: достигнут лимит сделок за день "
                    f"({trades_today_count}/{limits.max_trades_per_day})."
                ),
            )
        )

    # 11. Anti-tilt: cooldown timer after consecutive losing closes
    effective_now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(tz=UTC)
    if limits.antitilt_enabled and limits.cooldown_until_utc is not None:
        cooldown_until = _ensure_utc(limits.cooldown_until_utc)
        if effective_now < cooldown_until:
            remaining_sec = int((cooldown_until - effective_now).total_seconds())
            remaining_min = max(1, (remaining_sec + 59) // 60)
            checks.append(
                RiskCheckItem(
                    code="ANTITILT_COOLDOWN",
                    severity="BLOCK",
                    message=(
                        "Анти-тильт пауза активна до "
                        f"{cooldown_until.astimezone(MSK_TZ).strftime('%H:%M')} МСК "
                        f"(осталось ~{remaining_min} мин)."
                    ),
                )
            )

    # 12. MOEX session & FORTS clearing guards (applied strictly when caller provides now_utc)
    if now_utc is not None:
        in_clearing, clearing_window = is_forts_clearing_window(effective_now, symbol)
        if in_clearing and clearing_window is not None:
            checks.append(
                RiskCheckItem(
                    code="FORTS_CLEARING_WINDOW",
                    severity="WARN",
                    message=(
                        f"Идёт клиринг FORTS ({clearing_window}) по {symbol}: "
                        "исполнение фьючерсных заявок приостановлено или расширен спред."
                    ),
                    details={"window": clearing_window, "ticker": symbol},
                )
            )
        session_status = classify_moex_session(effective_now)
        if order_type == "MARKET" and session_status.is_thin:
            checks.append(
                RiskCheckItem(
                    code="THIN_SESSION_MARKET",
                    severity="WARN",
                    message=(
                        f"Тонкая сессия ({session_status.label_ru}): "
                        "рыночная заявка (MARKET) подвержена повышенному проскальзыванию."
                    ),
                )
            )
        if (
            limits.block_overnight_warn
            and session_status.session in ("MAIN", "EVENING")
            and session_status.minutes_to_close is not None
            and session_status.minutes_to_close < 30
        ):
            checks.append(
                RiskCheckItem(
                    code="OVERNIGHT_GAP_RISK",
                    severity="WARN",
                    message=(
                        f"Риск овернайт-гэпа: до конца сессии "
                        f"{session_status.minutes_to_close} мин."
                    ),
                )
            )

    # 13. Active news shock warning (high-impact event within recent window)
    normalized_shock: dict[str, Any] | None = None
    if active_news_shock:
        mins = active_news_shock.get("minutes_ago")
        mins_display = 0 if mins is None else mins
        title = str(active_news_shock.get("title") or "").strip()
        sentiment = active_news_shock.get("sentiment")
        impact_score = active_news_shock.get("impact_score")
        category = active_news_shock.get("category")
        news_id = active_news_shock.get("id")
        normalized_shock = {
            "id": news_id,
            "title": title,
            "sentiment": sentiment,
            "impact_score": impact_score,
            "minutes_ago": mins_display,
            "category": category,
        }
        checks.append(
            RiskCheckItem(
                code="ACTIVE_NEWS_SHOCK",
                severity="WARN",
                message=(
                    f"Свежий новостной шок {mins_display} мин назад: «{title}» — "
                    "повышенный риск проскальзывания и импульса против позиции"
                ),
                details={
                    "id": news_id,
                    "sentiment": sentiment,
                    "impact_score": impact_score,
                    "minutes_ago": mins_display,
                    "category": category,
                },
            )
        )

    # 14. Pre-trade vetoes: wide spread, correlated/macro exposure, structured context.
    spread_metrics = compute_spread_metrics(spread_abs, entry_price, atr)
    spread_check = evaluate_wide_spread(symbol, spread_metrics, limits)
    if spread_check is not None:
        checks.append(spread_check)
    corr_checks, corr_summary = evaluate_correlated_exposure(
        symbol, request.side, portfolio.positions, limits, correlations
    )
    checks.extend(corr_checks)
    heat_open = max(ZERO, q2(open_positions_risk_rub))
    heat_new = risk_rub if (risk_rub is not None and risk_rub > ZERO) else ZERO
    heat_pct_ctx = q2((heat_open + heat_new) / equity * HUNDRED) if equity > ZERO else ZERO
    clearing_active, clearing_label = (
        is_forts_clearing_window(effective_now, symbol) if now_utc is not None else (False, None)
    )
    pre_trade_checks: dict[str, Any] = {
        "spread": {
            "spread_abs": (
                format(spread_metrics["spread_abs"], "f")
                if spread_metrics["spread_abs"] is not None
                else None
            ),
            "spread_bps": (
                format(spread_metrics["spread_bps"], "f")
                if spread_metrics["spread_bps"] is not None
                else None
            ),
            "spread_atr_pct": (
                format(spread_metrics["spread_atr_pct"], "f")
                if spread_metrics["spread_atr_pct"] is not None
                else None
            ),
            "status": spread_check.severity if spread_check is not None else "OK",
        },
        "correlation": corr_summary,
        "news_shock": normalized_shock,
        "portfolio_heat": {
            "open_risk_rub": format(heat_open, "f"),
            "heat_pct": format(heat_pct_ctx, "f"),
            "warn_pct": format(limits.portfolio_heat_warn_pct, "f"),
            "max_pct": format(limits.max_portfolio_heat_pct, "f"),
        },
        "clearing": {"in_window": bool(clearing_active), "window": clearing_label},
        "is_reducing_position": is_reducing_position,
    }

    # Reduce-Only priority: closing/reducing an open position must NEVER be blocked by entry guards.
    if is_reducing_position:
        reduce_only_soft_codes = frozenset(
            {
                "DAILY_LOSS_LIMIT",
                "MAX_POSITION_WEIGHT",
                "PORTFOLIO_HEAT",
                "WIDE_SPREAD_VETO",
                "CORRELATED_EXPOSURE",
                "MACRO_CONCENTRATION",
                "THIN_SESSION_MARKET",
                "ACTIVE_NEWS_SHOCK",
            }
        )
        adjusted_checks: list[RiskCheckItem] = []
        for item in checks:
            if item.code in reduce_only_soft_codes and item.severity == "BLOCK":
                adjusted_checks.append(
                    RiskCheckItem(
                        code=item.code,
                        severity="WARN",
                        message=f"{item.message} (Reduce-Only: закрытие позиции разрешено)",
                        details=item.details,
                    )
                )
            else:
                adjusted_checks.append(item)
        checks = adjusted_checks

    return OrderDiffEvaluation(
        ticker=symbol,
        ticker_name=ticker_name,
        sector=sector,
        side=request.side,
        order_type=order_type,
        limit_price=limit_price,
        lots=safe_lots,
        quantity=quantity,
        lot_size=lot_size,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        stop_distance_pct=stop_distance_pct,
        take_distance_pct=take_distance_pct,
        notional_rub=notional_rub,
        commission_rub=commission_rub,
        total_cash_impact_rub=total_cash_impact_rub,
        round_trip_commission_rub=round_trip_commission_rub,
        estimated_spread_cost_rub=estimated_spread_cost_rub,
        total_friction_rub=total_friction_rub,
        friction_pct_of_target=friction_pct_of_target,
        commission_rate_pct=comm_rate,
        is_short_entry=is_short_entry,
        is_reducing_position=is_reducing_position,
        risk_rub=risk_rub,
        risk_pct=risk_pct,
        potential_profit_rub=potential_profit_rub,
        risk_reward_ratio=risk_reward_ratio,
        before=before,
        after=after,
        checks=checks,
        active_news_shock=normalized_shock,
        pre_trade_checks=pre_trade_checks,
        verdict=_compute_verdict(checks),
    )


def calculate_risk_size(
    request: RiskSizeRequest,
    portfolio: PortfolioSummary,
    limits: RiskLimits,
    *,
    open_positions_risk_rub: Decimal = ZERO,
    now_utc: datetime | None = None,
) -> RiskSizeResponse:
    """Stateless exact Decimal Risk-First sizing honoring InstrumentSpec & portfolio heat."""
    from src.domain.instruments import get_instrument_spec

    spec = get_instrument_spec(request.ticker)
    diff_req = OrderDiffRequest(
        ticker=request.ticker,
        side=request.side,
        order_type="LIMIT",
        limit_price=request.entry_price,
        entry_price=request.entry_price,
        stop_loss=request.stop_loss,
        take_profit=request.take_profit,
        risk_rub=request.risk_rub,
        risk_pct=request.risk_pct,
        source="risk_size_preview",
    )
    evaluation = evaluate_order_diff(
        diff_req,
        portfolio,
        limits,
        resolved_entry_price=request.entry_price,
        now_utc=now_utc,
        open_positions_risk_rub=open_positions_risk_rub,
    )
    equity = q2(portfolio.total_equity_rub)
    safe_open_risk = max(ZERO, q2(open_positions_risk_rub))
    new_risk_rub = q2(evaluation.risk_rub) if evaluation.risk_rub is not None else ZERO
    open_risk_pct = q2(safe_open_risk / equity * HUNDRED) if equity > ZERO else ZERO
    heat_pct = q2((safe_open_risk + new_risk_rub) / equity * HUNDRED) if equity > ZERO else ZERO
    warnings = [item.message for item in evaluation.checks if item.severity in ("WARN", "BLOCK")]
    return RiskSizeResponse(
        ticker=evaluation.ticker,
        side=evaluation.side,
        entry_price=evaluation.entry_price,
        stop_loss=evaluation.stop_loss or q2(request.stop_loss),
        take_profit=evaluation.take_profit,
        lots=evaluation.lots,
        quantity=evaluation.quantity,
        lot_size=evaluation.lot_size,
        point_value=spec.point_value,
        notional_rub=evaluation.notional_rub,
        risk_rub=new_risk_rub,
        risk_pct=evaluation.risk_pct,
        potential_profit_rub=evaluation.potential_profit_rub,
        rr_ratio=evaluation.risk_reward_ratio,
        open_risk_rub=safe_open_risk,
        open_risk_pct=open_risk_pct,
        portfolio_heat_pct=heat_pct,
        warnings=warnings,
        checks=evaluation.checks,
        verdict=evaluation.verdict,
    )
