"""Stage 17D live perpetual-vs-spot Basis & Carry collector (strict Decimal).

Records live snapshots of ``(perp_price, spot_price, basis_pct, annualized_basis_pct, spread_bps)``
for perpetual futures pairs (``SBERF/SBER``, ``GAZPF/GAZP``, ``IMOEXF/IMOEX``) in SQLite
without ever fabricating funding numbers or crashing the trading loop when quotes are missing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.bot_store import PerpetualBasisSnapshotRecord
from src.db.sqlite import utc_now
from src.domain.models import HUNDRED, ZERO, Timeframe, q2, q4

logger = logging.getLogger(__name__)

DEFAULT_BASIS_PAIRS: tuple[tuple[str, str], ...] = (
    ("SBERF", "SBER"),
    ("GAZPF", "GAZP"),
    ("IMOEXF", "IMOEX"),
)

_DAYS_365 = Decimal("365")
_BASIS_ANN_HORIZON_DAYS = Decimal("30")
_TEN_THOUSAND = Decimal("10000")


def _to_decimal_safe(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw > ZERO else None
    try:
        val = Decimal(str(raw).strip())
        return val if val > ZERO else None
    except Exception:  # noqa: BLE001
        return None


def _extract_quote_price_and_spread(
    quote: Mapping[str, Any] | None,
) -> tuple[Decimal | None, Decimal | None]:
    if not isinstance(quote, Mapping):
        return None, None
    last = _to_decimal_safe(quote.get("last") or quote.get("price") or quote.get("close"))
    bid = _to_decimal_safe(quote.get("bid"))
    ask = _to_decimal_safe(quote.get("ask"))
    if last is None and bid is not None and ask is not None:
        last = q4((bid + ask) / Decimal("2"))
    spread_bps: Decimal | None = None
    if bid is not None and ask is not None and ask >= bid and bid > ZERO:
        mid = (bid + ask) / Decimal("2")
        if mid > ZERO:
            spread_bps = q2((ask - bid) / mid * _TEN_THOUSAND)
    return last, spread_bps


def compute_basis_metrics(
    perp_price: Decimal,
    spot_price: Decimal,
) -> tuple[Decimal, Decimal]:
    """Return exact ``(basis_pct, annualized_basis_pct)`` in pure Decimal.

    ``annualized_basis_pct`` scales ``basis_pct`` linearly over a 30-day reference
    horizon (``basis_pct * 365 / 30``) purely as an indicative basis indicator —
    never presented as guaranteed funding yield.
    """
    if spot_price <= ZERO or perp_price <= ZERO:
        return ZERO, ZERO
    basis_pct = q4((perp_price - spot_price) / spot_price * HUNDRED)
    ann_pct = q2(basis_pct * _DAYS_365 / _BASIS_ANN_HORIZON_DAYS)
    return basis_pct, ann_pct


def compute_historical_basis_stats(
    market_store: Any | None,
    perp_ticker: str,
    spot_ticker: str,
    *,
    limit: int = 400,
) -> dict[str, Any]:
    """Compute honest historical 1D close-to-close basis stats from Parquet cache."""
    if market_store is None:
        return {
            "bars_count": 0,
            "last_date": None,
            "last_basis_pct": None,
            "avg_30d_basis_pct": None,
            "min_basis_pct": None,
            "max_basis_pct": None,
        }
    try:
        perp_cs = list(market_store.get_candles(perp_ticker, Timeframe.D1, limit=limit))
        spot_cs = list(market_store.get_candles(spot_ticker, Timeframe.D1, limit=limit))
    except Exception:  # noqa: BLE001
        return {
            "bars_count": 0,
            "last_date": None,
            "last_basis_pct": None,
            "avg_30d_basis_pct": None,
            "min_basis_pct": None,
            "max_basis_pct": None,
        }

    p_map = {c.ts.date().isoformat(): c.close for c in perp_cs if c.close > ZERO}
    s_map = {c.ts.date().isoformat(): c.close for c in spot_cs if c.close > ZERO}
    common = sorted(set(p_map) & set(s_map))
    if not common:
        return {
            "bars_count": 0,
            "last_date": None,
            "last_basis_pct": None,
            "avg_30d_basis_pct": None,
            "min_basis_pct": None,
            "max_basis_pct": None,
        }

    series: list[Decimal] = [q4((p_map[d] - s_map[d]) / s_map[d] * HUNDRED) for d in common]
    tail_30 = series[-30:]
    avg_30 = q4(sum(tail_30, ZERO) / Decimal(len(tail_30)))
    return {
        "bars_count": len(common),
        "last_date": common[-1],
        "last_basis_pct": format(series[-1], "f"),
        "avg_30d_basis_pct": format(avg_30, "f"),
        "min_basis_pct": format(min(series), "f"),
        "max_basis_pct": format(max(series), "f"),
    }


class BasisCarryCollector:
    """Periodic live perpetual-vs-spot basis snapshot collector backed by SQLite."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        market_store: Any | None = None,
        pairs: Sequence[tuple[str, str]] = DEFAULT_BASIS_PAIRS,
        interval_sec: float = 900.0,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._pairs = tuple((p.upper().strip(), s.upper().strip()) for p, s in pairs)
        self._interval_sec = max(60.0, float(interval_sec))
        self._last_collected_at: datetime | None = None

    @property
    def pairs(self) -> tuple[tuple[str, str], ...]:
        return self._pairs

    def should_collect(self, now_utc: datetime | None = None) -> bool:
        """Return ``True`` when at least ``interval_sec`` elapsed since last snapshot."""
        now = now_utc or utc_now()
        if self._last_collected_at is None:
            return True
        return (now - self._last_collected_at).total_seconds() >= self._interval_sec

    def collect_once(
        self,
        quote_provider: Callable[[str], Mapping[str, Any] | None] | None,
        *,
        now_utc: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Silently pull quotes and persist live basis snapshots (never raises)."""
        now = now_utc or utc_now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        self._last_collected_at = now
        if quote_provider is None:
            return []

        saved: list[dict[str, Any]] = []
        rows: list[PerpetualBasisSnapshotRecord] = []
        for perp_t, spot_t in self._pairs:
            try:
                p_quote = quote_provider(perp_t)
                s_quote = quote_provider(spot_t)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Basis quote fetch failed for %s/%s: %s", perp_t, spot_t, exc)
                continue
            perp_px, perp_spread = _extract_quote_price_and_spread(p_quote)
            spot_px, _spot_spread = _extract_quote_price_and_spread(s_quote)
            if perp_px is None or spot_px is None:
                continue
            basis_pct, ann_pct = compute_basis_metrics(perp_px, spot_px)
            rec = PerpetualBasisSnapshotRecord(
                ts_utc=now,
                perp_ticker=perp_t,
                spot_ticker=spot_t,
                perp_price=q4(perp_px),
                spot_price=q4(spot_px),
                basis_pct=basis_pct,
                annualized_basis_pct=ann_pct,
                spread_bps=perp_spread,
            )
            rows.append(rec)

        if not rows:
            return []

        with self._session_factory() as session:
            session.add_all(rows)
            session.commit()
            for r in rows:
                saved.append(self._row_to_payload(r))
        return saved

    @staticmethod
    def _row_to_payload(row: PerpetualBasisSnapshotRecord) -> dict[str, Any]:
        ts = row.ts_utc
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        return {
            "ts_utc": ts.isoformat(),
            "perp_ticker": row.perp_ticker,
            "spot_ticker": row.spot_ticker,
            "perp_price": format(row.perp_price, "f"),
            "spot_price": format(row.spot_price, "f"),
            "basis_pct": format(row.basis_pct, "f"),
            "annualized_basis_pct": format(row.annualized_basis_pct, "f"),
            "spread_bps": format(row.spread_bps, "f") if row.spread_bps is not None else None,
        }

    def get_basis_radar(self, *, history_limit: int = 12) -> dict[str, Any]:
        """Return latest live snapshot + historical 1D cache stats for each monitored pair."""
        pairs_payload: list[dict[str, Any]] = []
        recent_snapshots: list[dict[str, Any]] = []
        with self._session_factory() as session:
            for perp_t, spot_t in self._pairs:
                latest_row = (
                    session.execute(
                        select(PerpetualBasisSnapshotRecord)
                        .where(PerpetualBasisSnapshotRecord.perp_ticker == perp_t)
                        .order_by(desc(PerpetualBasisSnapshotRecord.ts_utc))
                        .limit(1)
                    )
                    .scalars()
                    .first()
                )
                hist = compute_historical_basis_stats(self._market_store, perp_t, spot_t)
                latest = self._row_to_payload(latest_row) if latest_row is not None else None
                pairs_payload.append(
                    {
                        "perp_ticker": perp_t,
                        "spot_ticker": spot_t,
                        "latest_live": latest,
                        "historical_1d": hist,
                    }
                )
            rows = (
                session.execute(
                    select(PerpetualBasisSnapshotRecord)
                    .order_by(desc(PerpetualBasisSnapshotRecord.ts_utc))
                    .limit(max(1, min(100, history_limit)))
                )
                .scalars()
                .all()
            )
            recent_snapshots = [self._row_to_payload(r) for r in rows]

        return {
            "pairs": pairs_payload,
            "snapshots_count": len(recent_snapshots),
            "recent_snapshots": recent_snapshots,
            "last_collected_at": (
                self._last_collected_at.isoformat() if self._last_collected_at is not None else None
            ),
            "note_ru": (
                "Показан фактический спред (вечный фьючерс − спот) и справочная аннуализация "
                "на горизонте 30 дней; ставки фандинга не подменяются оценками."
            ),
        }
