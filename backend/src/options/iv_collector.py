"""Stage 18B causal Options IV / Skew snapshot collector backed by SQLite."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.bot_store import OptionIvSnapshotRecord
from src.db.sqlite import utc_now
from src.domain.models import HUNDRED, ZERO, q2, q4
from src.options.chain_service import OptionsChainService

logger = logging.getLogger(__name__)

IvRegime = Literal["LOW_IV", "NORMAL", "ELEVATED", "PANIC_IV"]
DEFAULT_IV_UNDERLYINGS: tuple[str, ...] = ("Si", "RI", "BR", "GD")


def classify_iv_regime(
    atm_iv_pct: Decimal | None,
    historical_ivs: Sequence[Decimal] = (),
) -> tuple[IvRegime, Decimal | None]:
    """Classify IV regime strictly causally from past snapshots (zero look-ahead)."""
    if atm_iv_pct is None or atm_iv_pct <= ZERO:
        return "NORMAL", None

    iv_percentile: Decimal | None = None
    if len(historical_ivs) >= 5:
        le_count = sum(1 for x in historical_ivs if x <= atm_iv_pct)
        iv_percentile = q2(Decimal(le_count) / Decimal(len(historical_ivs)) * HUNDRED)

    if atm_iv_pct >= Decimal("60.00") or (
        iv_percentile is not None and iv_percentile >= Decimal("92.00")
    ):
        return "PANIC_IV", iv_percentile
    if atm_iv_pct >= Decimal("40.00") or (
        iv_percentile is not None and iv_percentile >= Decimal("75.00")
    ):
        return "ELEVATED", iv_percentile
    if atm_iv_pct <= Decimal("16.00") or (
        iv_percentile is not None and iv_percentile <= Decimal("20.00")
    ):
        return "LOW_IV", iv_percentile
    return "NORMAL", iv_percentile


class OptionsIvCollector:
    """Periodic causal ATM IV / 25d Skew snapshot collector (never breaks bot loop)."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        chain_service: OptionsChainService,
        *,
        underlyings: Sequence[str] = DEFAULT_IV_UNDERLYINGS,
        interval_sec: float = 900.0,
    ) -> None:
        self._session_factory = session_factory
        self._chain_service = chain_service
        self._underlyings = tuple(u.strip() for u in underlyings if u.strip())
        self._interval_sec = max(60.0, float(interval_sec))
        self._last_collected_at: datetime | None = None

    @property
    def underlyings(self) -> tuple[str, ...]:
        return self._underlyings

    def should_collect(self, now_utc: datetime | None = None) -> bool:
        now = now_utc or utc_now()
        if self._last_collected_at is None:
            return True
        return (now - self._last_collected_at).total_seconds() >= self._interval_sec

    def collect_once(self, *, now_utc: datetime | None = None) -> list[dict[str, Any]]:
        """Pull ATM IV / Skew for monitored underlyings and persist SQLite snapshots."""
        now = now_utc or utc_now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        self._last_collected_at = now

        # Fetch live chains outside DB session so slow HTTP calls never hold a SQLite connection.
        fetched: list[tuple[str, dict[str, Any]]] = []
        for code in self._underlyings:
            try:
                chain = self._chain_service.get_chain(code)
            except Exception as exc:  # noqa: BLE001
                logger.debug("OptionsIvCollector fetch failed for %s: %s", code, exc)
                continue
            fetched.append((code, chain))

        if not fetched:
            return []

        rows: list[OptionIvSnapshotRecord] = []
        with self._session_factory() as session:
            for code, chain in fetched:
                atm_raw = chain.get("atm_iv_pct")
                u_px_raw = chain.get("underlying_price")
                exp_raw = chain.get("expiry_date")
                if not atm_raw or not u_px_raw or not exp_raw:
                    continue
                try:
                    atm_iv = q2(Decimal(str(atm_raw)))
                    u_px = q4(Decimal(str(u_px_raw)))
                except Exception:  # noqa: BLE001
                    continue
                if atm_iv <= ZERO or u_px <= ZERO:
                    continue
                skew_raw = chain.get("skew_25d_pct")
                pcr_raw = chain.get("put_call_oi_ratio")

                hist_vals = (
                    session.execute(
                        select(OptionIvSnapshotRecord.atm_iv_pct)
                        .where(
                            OptionIvSnapshotRecord.underlying == code,
                            OptionIvSnapshotRecord.ts_utc < now,
                        )
                        .order_by(desc(OptionIvSnapshotRecord.ts_utc))
                        .limit(200)
                    )
                    .scalars()
                    .all()
                )
                regime, _pct = classify_iv_regime(atm_iv, list(hist_vals))
                rows.append(
                    OptionIvSnapshotRecord(
                        ts_utc=now,
                        underlying=code,
                        expiry_date=str(exp_raw),
                        dte=int(chain.get("dte_days") or 0),
                        underlying_price=u_px,
                        atm_iv_pct=atm_iv,
                        skew_25d_pct=q2(Decimal(str(skew_raw))) if skew_raw is not None else None,
                        put_call_oi_ratio=(
                            q2(Decimal(str(pcr_raw))) if pcr_raw is not None else None
                        ),
                        iv_regime=regime,
                    )
                )

            if not rows:
                return []
            session.add_all(rows)
            session.commit()
            return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row: OptionIvSnapshotRecord) -> dict[str, Any]:
        ts = row.ts_utc if row.ts_utc.tzinfo is not None else row.ts_utc.replace(tzinfo=UTC)
        return {
            "ts_utc": ts.isoformat(),
            "underlying": row.underlying,
            "expiry_date": row.expiry_date,
            "dte": int(row.dte),
            "underlying_price": format(row.underlying_price, "f"),
            "atm_iv_pct": format(row.atm_iv_pct, "f"),
            "skew_25d_pct": format(row.skew_25d_pct, "f") if row.skew_25d_pct is not None else None,
            "put_call_oi_ratio": (
                format(row.put_call_oi_ratio, "f") if row.put_call_oi_ratio is not None else None
            ),
            "iv_regime": row.iv_regime,
        }

    def get_iv_radar(self, *, history_limit: int = 12) -> dict[str, Any]:
        """Return latest causal IV / Skew snapshot & percentile per underlying."""
        items: list[dict[str, Any]] = []
        recent: list[dict[str, Any]] = []
        with self._session_factory() as session:
            for code in self._underlyings:
                latest = (
                    session.execute(
                        select(OptionIvSnapshotRecord)
                        .where(OptionIvSnapshotRecord.underlying == code)
                        .order_by(desc(OptionIvSnapshotRecord.ts_utc))
                        .limit(1)
                    )
                    .scalars()
                    .first()
                )
                if latest is None:
                    items.append(
                        {
                            "underlying": code,
                            "latest": None,
                            "iv_percentile": None,
                            "iv_regime": "NORMAL",
                        }
                    )
                    continue
                hist_vals = (
                    session.execute(
                        select(OptionIvSnapshotRecord.atm_iv_pct)
                        .where(
                            OptionIvSnapshotRecord.underlying == code,
                            OptionIvSnapshotRecord.ts_utc < latest.ts_utc,
                        )
                        .order_by(desc(OptionIvSnapshotRecord.ts_utc))
                        .limit(200)
                    )
                    .scalars()
                    .all()
                )
                regime, pct = classify_iv_regime(latest.atm_iv_pct, list(hist_vals))
                items.append(
                    {
                        "underlying": code,
                        "latest": self._row_to_dict(latest),
                        "iv_percentile": format(pct, "f") if pct is not None else None,
                        "iv_regime": regime,
                    }
                )
            rows = (
                session.execute(
                    select(OptionIvSnapshotRecord)
                    .order_by(desc(OptionIvSnapshotRecord.ts_utc))
                    .limit(max(1, min(100, history_limit)))
                )
                .scalars()
                .all()
            )
            recent = [self._row_to_dict(r) for r in rows]

        return {
            "underlyings": items,
            "snapshots_count": len(recent),
            "recent_snapshots": recent,
            "last_collected_at": (
                self._last_collected_at.isoformat() if self._last_collected_at is not None else None
            ),
            "note_ru": (
                "Каузальные снимки ATM IV и 25Δ Skew (ROPD) без look-ahead; "
                "замороженный контур Portable Alpha не изменяется."
            ),
        }
