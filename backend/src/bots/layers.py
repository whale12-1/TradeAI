"""Stage 17A 5-layer modular bot engine components (strict Decimal, zero look-ahead).

Provides reusable, independently toggleable layers shared by offline Walk-Forward
replays (``evaluator.py``) and live Autopilot execution (``runner.py``):

* **Layer 1 — Causal MTF Bias:** :func:`project_htf_context` projects only the last
  *completely closed* higher-timeframe candle onto each lower-timeframe bar.
* **Layer 2 — Cluster Risk & Cross-Sectional Allocation:** :class:`CrossSectionalAllocator`
  ranks simultaneous signals by causal ``signal_score`` and enforces per-cluster risk caps.
* **Layer 3 — Smart Exit Manager:** :class:`ExitPolicy` configures breakeven, partial TP,
  Chandelier ATR trailing, stagnation exit, and EOD flatting.
* **Layer 4 — Drawdown Throttle:** :class:`DrawdownThrottle` scales risk down during
  equity drawdowns with hysteresis recovery.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator

from src.domain.models import ZERO, Candle, DecimalModel, Timeframe, compute_ema_series, q4
from src.domain.risk_engine import parse_strict_decimal

MSK_TZ = timezone(timedelta(hours=3))
_ONE = Decimal("1")
_TWO = Decimal("2")
_HALF = Decimal("0.50")
_QUARTER = Decimal("0.25")
_HUNDRED = Decimal("100")

HtfRegimeId = Literal["calm_trend_up", "calm_trend_down", "choppy_range", "high_vol_stress"]

_TF_DURATION: dict[Timeframe, timedelta] = {
    Timeframe.M1: timedelta(minutes=1),
    Timeframe.M5: timedelta(minutes=5),
    Timeframe.M15: timedelta(minutes=15),
    Timeframe.H1: timedelta(hours=1),
    Timeframe.H4: timedelta(hours=4),
    Timeframe.D1: timedelta(days=1),
}


def _ensure_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def _to_msk(ts: datetime) -> datetime:
    return _ensure_utc(ts).astimezone(MSK_TZ)


def parse_hhmm_minutes(hhmm: str, *, default_minutes: int = 23 * 60 + 40) -> int:
    """Parse an ``HH:MM`` string into minutes since midnight."""
    raw = hhmm.strip()
    if ":" not in raw:
        return default_minutes
    try:
        hour_s, min_s = raw.split(":", 1)
        h = int(hour_s)
        m = int(min_s)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except ValueError:
        pass
    return default_minutes


def is_at_or_after_eod_msk(ts: datetime, eod_flat_time_msk: str) -> bool:
    """Return ``True`` when ``ts`` (converted to MSK) is at or after ``eod_flat_time_msk``."""
    msk = _to_msk(ts)
    return (msk.hour * 60 + msk.minute) >= parse_hhmm_minutes(eod_flat_time_msk)


def compute_edge_to_cost_ratio(
    *,
    atr: Decimal,
    close_price: Decimal,
    round_trip_commission_bps: Decimal,
    round_trip_slippage_bps: Decimal,
    daily_funding_bps: Decimal = ZERO,
    expected_holding_days: int = 8,
) -> Decimal | None:
    """Return strictly causal ``ATR_bps / total_round_trip_cost_bps`` (pure Decimal).

    Only positive (debit/paid) funding is included conservatively; carry credits
    never reduce estimated friction. Returns ``None`` when ATR or price is invalid.
    """
    if atr <= ZERO or close_price <= ZERO:
        return None
    ten_k = Decimal("10000")
    atr_bps = (atr / close_price) * ten_k
    expected_fund_bps = max(ZERO, daily_funding_bps) * Decimal(max(0, expected_holding_days))
    total_cost_bps = (
        max(ZERO, round_trip_commission_bps)
        + max(ZERO, round_trip_slippage_bps)
        + expected_fund_bps
    )
    if total_cost_bps <= ZERO:
        return None
    return q4(atr_bps / total_cost_bps)


# ---------------------------------------------------------------------------
# Layer 1 — Causal Higher-Timeframe (MTF) Projection
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HtfBiasSnapshot:
    """Causal higher-timeframe bias snapshot projected onto one lower-timeframe bar."""

    htf_trend_dir: int = 0
    htf_regime_id: HtfRegimeId = "choppy_range"
    htf_atr_pct_rank: Decimal | None = None


def _compute_htf_snapshots_raw(
    htf_candles: Sequence[Candle],
) -> list[tuple[datetime, HtfBiasSnapshot]]:
    """Compute strictly causal trend/regime snapshots for each bar in ``htf_candles``."""
    ordered = sorted(htf_candles, key=lambda c: _ensure_utc(c.ts))
    n = len(ordered)
    if n == 0:
        return []

    closes = [c.close for c in ordered]
    ema20 = compute_ema_series(closes, 20)
    ema50 = compute_ema_series(closes, 50)
    ema100 = compute_ema_series(closes, 100)

    # True range series (pure Decimal, causal)
    trs: list[Decimal] = []
    for i, c in enumerate(ordered):
        if i == 0:
            trs.append(max(ZERO, c.high - c.low))
        else:
            prev_close = ordered[i - 1].close
            tr = max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close))
            trs.append(max(ZERO, tr))

    atr14: list[Decimal | None] = [None] * n
    if n >= 14:
        seed = sum(trs[:14], ZERO) / Decimal(14)
        atr14[13] = q4(seed)
        prev_atr = seed
        mult = Decimal(13)
        div = Decimal(14)
        for i in range(14, n):
            prev_atr = (prev_atr * mult + trs[i]) / div
            atr14[i] = q4(prev_atr)

    out: list[tuple[datetime, HtfBiasSnapshot]] = []
    for i, c in enumerate(ordered):
        e20 = ema20[i]
        e50 = ema50[i]
        e100 = ema100[i]
        a = atr14[i]

        # ATR percentile rank over trailing 60 HTF bars (causal)
        atr_rank: Decimal | None = None
        if a is not None:
            start_w = max(0, i - 59)
            window_vals = [v for v in atr14[start_w : i + 1] if v is not None]
            if len(window_vals) >= 10:
                le_count = sum(1 for v in window_vals if v <= a)
                atr_rank = q4((Decimal(le_count) / Decimal(len(window_vals))) * _HUNDRED)

        trend_dir = 0
        if e20 is not None and e50 is not None:
            if e20 > e50 and c.close >= e50:
                trend_dir = 1
            elif e20 < e50 and c.close <= e50:
                trend_dir = -1
        elif e20 is not None:
            if c.close > e20:
                trend_dir = 1
            elif c.close < e20:
                trend_dir = -1

        is_high_vol = atr_rank is not None and atr_rank >= Decimal("85")
        if is_high_vol:
            regime: HtfRegimeId = "high_vol_stress"
        elif (
            e20 is not None
            and e50 is not None
            and e20 > e50
            and c.close >= e50
            and (e100 is None or e50 >= e100)
        ):
            regime = "calm_trend_up"
        elif (
            e20 is not None
            and e50 is not None
            and e20 < e50
            and c.close <= e50
            and (e100 is None or e50 <= e100)
        ):
            regime = "calm_trend_down"
        else:
            regime = "choppy_range"

        out.append(
            (
                _ensure_utc(c.ts),
                HtfBiasSnapshot(
                    htf_trend_dir=trend_dir,
                    htf_regime_id=regime,
                    htf_atr_pct_rank=atr_rank,
                ),
            )
        )
    return out


def project_htf_context(
    ltf_timestamps: Sequence[datetime],
    htf_candles: Sequence[Candle],
    *,
    htf_timeframe: Timeframe = Timeframe.D1,
) -> list[HtfBiasSnapshot]:
    """Project the last *completely closed* HTF candle onto each LTF timestamp.

    Guarantees strict prefix-invariance: for a ``1d`` HTF bar on date ``D``, only
    LTF bars strictly after date ``D`` (in MSK) can observe it. For intraday HTF
    bars, an HTF bar opened at ``htf_ts`` is visible only when
    ``ltf_ts >= htf_ts + duration(htf_timeframe)``.
    """
    n_ltf = len(ltf_timestamps)
    if n_ltf == 0:
        return []
    if not htf_candles:
        return [HtfBiasSnapshot() for _ in range(n_ltf)]

    htf_snaps = _compute_htf_snapshots_raw(htf_candles)
    htf_dur = _TF_DURATION.get(htf_timeframe, timedelta(days=1))
    use_calendar_day = htf_timeframe == Timeframe.D1

    result: list[HtfBiasSnapshot] = []
    h_idx = 0
    n_htf = len(htf_snaps)
    latest = HtfBiasSnapshot()

    for raw_ts in ltf_timestamps:
        ltf_utc = _ensure_utc(raw_ts)
        ltf_msk_date = ltf_utc.astimezone(MSK_TZ).date() if use_calendar_day else None
        while h_idx < n_htf:
            htf_utc, snap = htf_snaps[h_idx]
            if use_calendar_day:
                assert ltf_msk_date is not None
                if htf_utc.astimezone(MSK_TZ).date() < ltf_msk_date:
                    latest = snap
                    h_idx += 1
                    continue
                break
            if htf_utc + htf_dur <= ltf_utc:
                latest = snap
                h_idx += 1
                continue
            break
        result.append(latest)
    return result


# ---------------------------------------------------------------------------
# Layer 2 — Cluster Risk Control & Cross-Sectional Allocator
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    """One simultaneous entry signal competing for portfolio / cluster risk budget."""

    ticker: str
    risk_cluster: str
    signal_score: Decimal
    intended_risk_rub: Decimal
    risk_multiplier: Decimal = _ONE


@dataclass(frozen=True, slots=True)
class AllocationDecision:
    """Result of evaluating one candidate against concurrency and cluster risk caps."""

    ticker: str
    accepted: bool
    scale_factor: Decimal
    reject_reason: str | None = None


class CrossSectionalAllocator:
    """Deterministic causal allocator enforcing concurrency, portfolio, and cluster risk caps."""

    def __init__(
        self,
        *,
        max_concurrent_positions: int = 4,
        max_portfolio_risk_pct: Decimal = Decimal("4.00"),
        max_cluster_risk_pct: Decimal | None = None,
        min_cluster_scale_fraction: Decimal = _QUARTER,
    ) -> None:
        self.max_concurrent_positions = max(1, int(max_concurrent_positions))
        self.max_portfolio_risk_pct = max(ZERO, max_portfolio_risk_pct)
        self.max_cluster_risk_pct = max_cluster_risk_pct
        self.min_cluster_scale_fraction = min_cluster_scale_fraction

    def allocate_batch(
        self,
        candidates: Sequence[RankedCandidate],
        *,
        equity_rub: Decimal,
        open_positions_count: int,
        open_portfolio_risk_rub: Decimal,
        open_cluster_risk_rub: dict[str, Decimal],
    ) -> list[AllocationDecision]:
        """Sort candidates by ``(-signal_score, ticker)`` and allocate available risk budget."""
        if not candidates:
            return []
        ordered = sorted(
            candidates,
            key=lambda c: (-c.signal_score, c.ticker),
        )
        cur_open = open_positions_count
        cur_port_risk = open_portfolio_risk_rub
        cur_cluster_risk = dict(open_cluster_risk_rub)
        port_cap = (
            equity_rub * self.max_portfolio_risk_pct / _HUNDRED if equity_rub > ZERO else ZERO
        )
        cluster_cap = (
            equity_rub * self.max_cluster_risk_pct / _HUNDRED
            if (self.max_cluster_risk_pct is not None and equity_rub > ZERO)
            else None
        )

        decisions: list[AllocationDecision] = []
        for cand in ordered:
            if cur_open >= self.max_concurrent_positions:
                decisions.append(
                    AllocationDecision(
                        ticker=cand.ticker,
                        accepted=False,
                        scale_factor=ZERO,
                        reject_reason="MAX_CONCURRENT_POSITIONS",
                    )
                )
                continue
            effective_risk = cand.intended_risk_rub * cand.risk_multiplier
            if cur_port_risk + effective_risk > port_cap:
                decisions.append(
                    AllocationDecision(
                        ticker=cand.ticker,
                        accepted=False,
                        scale_factor=ZERO,
                        reject_reason="PORTFOLIO_RISK_CAP",
                    )
                )
                continue
            scale = _ONE
            if cluster_cap is not None:
                used = cur_cluster_risk.get(cand.risk_cluster, ZERO)
                remaining = max(ZERO, cluster_cap - used)
                if remaining <= ZERO:
                    decisions.append(
                        AllocationDecision(
                            ticker=cand.ticker,
                            accepted=False,
                            scale_factor=ZERO,
                            reject_reason="CLUSTER_RISK_CAP",
                        )
                    )
                    continue
                if effective_risk > remaining and effective_risk > ZERO:
                    candidate_scale = q4(remaining / effective_risk)
                    if candidate_scale < self.min_cluster_scale_fraction:
                        decisions.append(
                            AllocationDecision(
                                ticker=cand.ticker,
                                accepted=False,
                                scale_factor=ZERO,
                                reject_reason="CLUSTER_RISK_CAP",
                            )
                        )
                        continue
                    scale = candidate_scale
                    effective_risk = effective_risk * scale
            cur_open += 1
            cur_port_risk += effective_risk
            cur_cluster_risk[cand.risk_cluster] = (
                cur_cluster_risk.get(cand.risk_cluster, ZERO) + effective_risk
            )
            decisions.append(
                AllocationDecision(
                    ticker=cand.ticker,
                    accepted=True,
                    scale_factor=scale,
                )
            )
        return decisions


# ---------------------------------------------------------------------------
# Layer 3 — Smart Exit Manager Policy
# ---------------------------------------------------------------------------


class ExitPolicy(DecimalModel):
    """Configurable smart exit policy for Triple-Barrier replay and live bots."""

    breakeven_r: Decimal | None = None
    partial_tp_r: Decimal | None = None
    partial_tp_fraction: Decimal = _HALF
    chandelier_atr_mult: Decimal | None = None
    stagnation_bars: int | None = Field(default=None, ge=1, le=500)
    stagnation_min_r: Decimal = _QUARTER
    force_eod_flat: bool = False
    eod_flat_time_msk: str = "23:40"
    breakeven_fee_buffer_bps: Decimal = Decimal("4.00")

    @field_validator(
        "breakeven_r",
        "partial_tp_r",
        "partial_tp_fraction",
        "chandelier_atr_mult",
        "stagnation_min_r",
        "breakeven_fee_buffer_bps",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object, info: object) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(getattr(info, "field_name", "value")))

    @field_validator("partial_tp_fraction")
    @classmethod
    def _validate_fraction(cls, value: Decimal) -> Decimal:
        if value <= ZERO or value >= _ONE:
            raise ValueError("partial_tp_fraction должен быть в (0; 1).")
        return value

    def has_any_active(self) -> bool:
        """Return ``True`` when at least one smart exit rule is enabled."""
        return (
            self.breakeven_r is not None
            or self.partial_tp_r is not None
            or self.chandelier_atr_mult is not None
            or self.stagnation_bars is not None
            or self.force_eod_flat
        )

    def active_labels(self) -> list[str]:
        """Return short UI badge labels for enabled exit rules."""
        labels: list[str] = []
        if self.breakeven_r is not None:
            labels.append("BE")
        if self.partial_tp_r is not None:
            labels.append("PTP")
        if self.chandelier_atr_mult is not None:
            labels.append("Trail")
        if self.stagnation_bars is not None:
            labels.append("Stag")
        if self.force_eod_flat:
            labels.append("EOD")
        return labels


# ---------------------------------------------------------------------------
# Layer 4 — Drawdown Throttle (Self-Defense)
# ---------------------------------------------------------------------------


class DrawdownThrottle:
    """Stateful equity drawdown risk scaler with hysteresis recovery."""

    def __init__(
        self,
        *,
        dd_throttle_pct: Decimal | None = None,
        dd_throttle_mult: Decimal = _HALF,
        dd_throttle_recovery_pct: Decimal | None = None,
    ) -> None:
        self.dd_throttle_pct = dd_throttle_pct
        self.dd_throttle_mult = dd_throttle_mult if ZERO < dd_throttle_mult <= _ONE else _HALF
        if dd_throttle_recovery_pct is not None:
            self.dd_throttle_recovery_pct = max(ZERO, dd_throttle_recovery_pct)
        elif dd_throttle_pct is not None:
            self.dd_throttle_recovery_pct = q4(dd_throttle_pct / _TWO)
        else:
            self.dd_throttle_recovery_pct = ZERO
        self.active: bool = False

    def current_drawdown_pct(self, equity_rub: Decimal, peak_equity_rub: Decimal) -> Decimal:
        """Return non-negative drawdown percentage from ``peak_equity_rub``."""
        if peak_equity_rub <= ZERO or equity_rub >= peak_equity_rub:
            return ZERO
        return q4(((peak_equity_rub - equity_rub) / peak_equity_rub) * _HUNDRED)

    def update(self, equity_rub: Decimal, peak_equity_rub: Decimal) -> Decimal:
        """Update throttle state and return active risk multiplier in ``(0, 1]``."""
        if self.dd_throttle_pct is None or self.dd_throttle_pct <= ZERO:
            self.active = False
            return _ONE
        dd_pct = self.current_drawdown_pct(equity_rub, peak_equity_rub)
        if not self.active and dd_pct >= self.dd_throttle_pct:
            self.active = True
        elif self.active and dd_pct <= self.dd_throttle_recovery_pct:
            self.active = False
        return self.dd_throttle_mult if self.active else _ONE
