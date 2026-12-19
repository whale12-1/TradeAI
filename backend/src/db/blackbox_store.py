"""Thread-safe DuckDB + Parquet storage for the TradeCursor Black-Box Recorder."""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pyarrow as pa

from src.core.config import REPO_ROOT
from src.core.logging import redact_secrets

DEFAULT_BLACKBOX_DIR = REPO_ROOT / "data" / "blackbox"
MARKET_SNAPSHOTS_FILENAME = "market_snapshots.parquet"
NEWS_EVENTS_FILENAME = "news_events_labeled.parquet"

_DEC_TYPE = pa.decimal128(24, 4)
_TS_TYPE = pa.timestamp("us")
_FOUR_DP = Decimal("0.0001")
_BYTES_PER_KB = 1024.0
_BYTES_PER_MB = 1024.0 * 1024.0

MARKET_SNAPSHOT_SCHEMA = pa.schema(
    [
        ("ts_utc", _TS_TYPE),
        ("ticker", pa.string()),
        ("session_phase", pa.string()),
        ("last_price", _DEC_TYPE),
        ("spread_bps", _DEC_TYPE),
        ("imbalance_ratio", _DEC_TYPE),
        ("tape_buy_pressure_pct", _DEC_TYPE),
        ("walls_count", pa.int32()),
        ("rvol", _DEC_TYPE),
        ("vwap_dist_pct", _DEC_TYPE),
        ("regime", pa.string()),
        ("active_news_shock_score", pa.int32()),
    ]
)

NEWS_EVENTS_SCHEMA = pa.schema(
    [
        ("news_id", pa.string()),
        ("ts_published_utc", _TS_TYPE),
        ("ts_received_utc", _TS_TYPE),
        ("primary_source", pa.string()),
        ("repost_count", pa.int32()),
        ("tickers_json", pa.string()),
        ("primary_ticker", pa.string()),
        ("category", pa.string()),
        ("sentiment", pa.string()),
        ("impact_score", pa.int32()),
        ("shock_level", pa.string()),
        ("price_t0", _DEC_TYPE),
        ("ret_5m_pct", _DEC_TYPE),
        ("ret_15m_pct", _DEC_TYPE),
        ("ret_60m_pct", _DEC_TYPE),
        ("vol_spike_15m", _DEC_TYPE),
        ("labeled_status", pa.string()),
        ("labeled_at_utc", _TS_TYPE),
        ("title", pa.string()),
    ]
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_datetime_utc(value: Any, *, allow_none: bool = False) -> datetime | None:
    if value is None:
        if allow_none:
            return None
        return datetime.now(tz=UTC)
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            if allow_none:
                return None
            return datetime.now(tz=UTC)
        if raw.endswith("Z"):
            raw = f"{raw[:-1]}+00:00"
        return _ensure_utc(datetime.fromisoformat(raw))
    raise TypeError(f"Unsupported datetime value: {value!r}")


def _to_naive_utc(dt: datetime) -> datetime:
    return _ensure_utc(dt).replace(tzinfo=None)


def _to_decimal_q4(value: Any) -> Decimal | None:
    """Strictly convert numeric input to quantized Decimal(24, 4) or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        dec = value
    else:
        raw = str(value).strip()
        if not raw:
            return None
        try:
            dec = Decimal(raw)
        except InvalidOperation:
            return None
    if not dec.is_finite():
        return None
    return dec.quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


def _to_int32(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _sql_path(path: Path) -> str:
    return path.resolve().as_posix().replace("'", "''")


def _sql_literal(path: Path) -> str:
    return f"'{_sql_path(path)}'"


def _sanitize_title(value: Any) -> str:
    text = str(value or "").strip()
    return redact_secrets(text)


class BlackBoxStore:
    """Thread-safe DuckDB + Parquet store for market snapshots and labeled news events."""

    def __init__(
        self,
        blackbox_dir: Path | None = None,
        *,
        max_days: int = 90,
        max_mb: float = 512,
        memory_limit: str = "256MB",
    ) -> None:
        self.blackbox_dir = blackbox_dir if blackbox_dir is not None else DEFAULT_BLACKBOX_DIR
        self.max_days = max_days
        self.max_mb = max_mb
        self.memory_limit = memory_limit
        self._lock = threading.Lock()

    @property
    def market_snapshots_path(self) -> Path:
        return self.blackbox_dir / MARKET_SNAPSHOTS_FILENAME

    @property
    def news_events_path(self) -> Path:
        return self.blackbox_dir / NEWS_EVENTS_FILENAME

    @property
    def _max_bytes(self) -> int:
        if self.max_mb <= 0:
            return 0
        return int(Decimal(str(self.max_mb)) * Decimal(int(_BYTES_PER_MB)))

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(database=":memory:")
        con.execute(f"PRAGMA memory_limit='{self.memory_limit}'")
        con.execute("SET TimeZone='UTC'")
        return con

    def _atomic_copy_query(
        self,
        con: duckdb.DuckDBPyConnection,
        select_sql: str,
        target: Path,
    ) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.stem}.{uuid4().hex}.tmp.parquet"
        tmp_lit = _sql_literal(tmp_path)
        try:
            con.execute(f"COPY ({select_sql}) TO {tmp_lit} (FORMAT PARQUET, COMPRESSION ZSTD)")
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _total_parquet_bytes_unlocked(self) -> int:
        total = 0
        for path in (self.market_snapshots_path, self.news_events_path):
            if path.exists():
                total += path.stat().st_size
        return total

    def _trim_oldest_rows_unlocked(
        self,
        con: duckdb.DuckDBPyConnection,
        path: Path,
        ts_column: str,
        keep_count: int,
    ) -> int:
        """Keep the newest ``keep_count`` rows in ``path`` (unlink if 0)."""
        if not path.exists():
            return 0
        if keep_count <= 0:
            row = con.execute(f"SELECT COUNT(*) FROM read_parquet({_sql_literal(path)})").fetchone()
            removed = int(row[0]) if row and row[0] is not None else 0
            path.unlink(missing_ok=True)
            return removed

        lit = _sql_literal(path)
        before_row = con.execute(f"SELECT COUNT(*) FROM read_parquet({lit})").fetchone()
        before = int(before_row[0]) if before_row and before_row[0] is not None else 0
        if keep_count >= before:
            return 0

        self._atomic_copy_query(
            con,
            f"""
            SELECT * FROM (
                SELECT *
                FROM read_parquet({lit})
                ORDER BY {ts_column} DESC
                LIMIT {keep_count}
            )
            ORDER BY {ts_column} ASC
            """,
            path,
        )
        return before - keep_count

    def _enforce_size_quota_unlocked(self, con: duckdb.DuckDBPyConnection) -> int:
        """Drop oldest market snapshots first (then news if still over quota) until <= max_mb."""
        max_bytes = self._max_bytes
        if max_bytes <= 0:
            return 0
        if self._total_parquet_bytes_unlocked() <= max_bytes:
            return 0

        total_trimmed = 0
        for path, ts_col in (
            (self.market_snapshots_path, "ts_utc"),
            (self.news_events_path, "ts_published_utc"),
        ):
            for _ in range(32):
                if self._total_parquet_bytes_unlocked() <= max_bytes or not path.exists():
                    break
                row = con.execute(
                    f"SELECT COUNT(*) FROM read_parquet({_sql_literal(path)})"
                ).fetchone()
                current_count = int(row[0]) if row and row[0] is not None else 0
                if current_count <= 0:
                    path.unlink(missing_ok=True)
                    break

                total_bytes = self._total_parquet_bytes_unlocked()
                # Aim proportionally below quota with a guaranteed drop step.
                file_bytes = path.stat().st_size
                other_bytes = max(0, total_bytes - file_bytes)
                budget_for_file = max_bytes - other_bytes
                if budget_for_file <= 0:
                    next_keep = 0
                else:
                    ratio = min(0.75, (budget_for_file / max(file_bytes, 1)) * 0.9)
                    next_keep = int(current_count * ratio)
                    if next_keep >= current_count:
                        next_keep = current_count - 1
                    if current_count == 1:
                        next_keep = 0

                trimmed = self._trim_oldest_rows_unlocked(con, path, ts_col, next_keep)
                total_trimmed += trimmed
                if trimmed == 0:
                    break

            if self._total_parquet_bytes_unlocked() <= max_bytes:
                break

        return total_trimmed

    def _retention_cutoff_naive(self, now_utc: datetime | None) -> datetime | None:
        if self.max_days <= 0:
            return None
        ref = _ensure_utc(now_utc) if now_utc is not None else datetime.now(tz=UTC)
        return _to_naive_utc(ref - timedelta(days=self.max_days))

    def append_market_snapshots(
        self,
        rows: list[dict[str, Any]],
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """Append market snapshot rows atomically with retention enforcement."""
        if not rows:
            return 0

        ts_vals: list[datetime] = []
        tickers: list[str] = []
        session_phases: list[str] = []
        last_prices: list[Decimal | None] = []
        spread_bps_list: list[Decimal | None] = []
        imbalance_list: list[Decimal | None] = []
        tape_pressure_list: list[Decimal | None] = []
        walls_counts: list[int] = []
        rvol_list: list[Decimal | None] = []
        vwap_dist_list: list[Decimal | None] = []
        regimes: list[str] = []
        shock_scores: list[int] = []

        for row in rows:
            ts = _parse_datetime_utc(row.get("ts_utc"))
            assert ts is not None
            ts_vals.append(_to_naive_utc(ts))
            tickers.append(str(row.get("ticker", "")).upper().strip())
            session_phases.append(str(row.get("session_phase", "UNKNOWN")).strip())
            last_prices.append(_to_decimal_q4(row.get("last_price")))
            spread_bps_list.append(_to_decimal_q4(row.get("spread_bps")))
            imbalance_list.append(_to_decimal_q4(row.get("imbalance_ratio")))
            tape_pressure_list.append(_to_decimal_q4(row.get("tape_buy_pressure_pct")))
            walls_counts.append(_to_int32(row.get("walls_count"), 0))
            rvol_list.append(_to_decimal_q4(row.get("rvol")))
            vwap_dist_list.append(_to_decimal_q4(row.get("vwap_dist_pct")))
            regimes.append(str(row.get("regime", "unknown")).strip() or "unknown")
            shock_scores.append(_to_int32(row.get("active_news_shock_score"), 0))

        incoming = pa.table(
            {
                "ts_utc": pa.array(ts_vals, type=_TS_TYPE),
                "ticker": pa.array(tickers, type=pa.string()),
                "session_phase": pa.array(session_phases, type=pa.string()),
                "last_price": pa.array(last_prices, type=_DEC_TYPE),
                "spread_bps": pa.array(spread_bps_list, type=_DEC_TYPE),
                "imbalance_ratio": pa.array(imbalance_list, type=_DEC_TYPE),
                "tape_buy_pressure_pct": pa.array(tape_pressure_list, type=_DEC_TYPE),
                "walls_count": pa.array(walls_counts, type=pa.int32()),
                "rvol": pa.array(rvol_list, type=_DEC_TYPE),
                "vwap_dist_pct": pa.array(vwap_dist_list, type=_DEC_TYPE),
                "regime": pa.array(regimes, type=pa.string()),
                "active_news_shock_score": pa.array(shock_scores, type=pa.int32()),
            },
            schema=MARKET_SNAPSHOT_SCHEMA,
        )

        cutoff_naive = self._retention_cutoff_naive(now_utc)
        where_sql = (
            f"WHERE ts_utc >= TIMESTAMP '{cutoff_naive.isoformat(sep=' ')}'" if cutoff_naive else ""
        )

        with self._lock:
            self.blackbox_dir.mkdir(parents=True, exist_ok=True)
            target = self.market_snapshots_path
            with self._connect() as con:
                con.register("incoming_snapshots", incoming)
                if target.exists():
                    existing_lit = _sql_literal(target)
                    select_sql = f"""
                        WITH combined AS (
                            SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                                   imbalance_ratio, tape_buy_pressure_pct, walls_count,
                                   rvol, vwap_dist_pct, regime, active_news_shock_score,
                                   0 AS priority
                            FROM read_parquet({existing_lit})
                            UNION ALL
                            SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                                   imbalance_ratio, tape_buy_pressure_pct, walls_count,
                                   rvol, vwap_dist_pct, regime, active_news_shock_score,
                                   1 AS priority
                            FROM incoming_snapshots
                        ),
                        dedup AS (
                            SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                                   imbalance_ratio, tape_buy_pressure_pct, walls_count,
                                   rvol, vwap_dist_pct, regime, active_news_shock_score,
                                   ROW_NUMBER() OVER (
                                       PARTITION BY ticker, ts_utc
                                       ORDER BY priority DESC
                                   ) AS rn
                            FROM combined
                            {where_sql}
                        )
                        SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                               imbalance_ratio, tape_buy_pressure_pct, walls_count,
                               rvol, vwap_dist_pct, regime, active_news_shock_score
                        FROM dedup
                        WHERE rn = 1
                        ORDER BY ts_utc ASC, ticker ASC
                    """
                else:
                    select_sql = f"""
                        WITH dedup AS (
                            SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                                   imbalance_ratio, tape_buy_pressure_pct, walls_count,
                                   rvol, vwap_dist_pct, regime, active_news_shock_score,
                                   ROW_NUMBER() OVER (
                                       PARTITION BY ticker, ts_utc
                                       ORDER BY ts_utc DESC
                                   ) AS rn
                            FROM incoming_snapshots
                            {where_sql}
                        )
                        SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                               imbalance_ratio, tape_buy_pressure_pct, walls_count,
                               rvol, vwap_dist_pct, regime, active_news_shock_score
                        FROM dedup
                        WHERE rn = 1
                        ORDER BY ts_utc ASC, ticker ASC
                    """
                self._atomic_copy_query(con, select_sql, target)
                self._enforce_size_quota_unlocked(con)

        return len(rows)

    def upsert_news_events(
        self,
        rows: list[dict[str, Any]],
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """Upsert news events by ``news_id``, preserving existing LABELED rows on PENDING input."""
        if not rows:
            return 0

        dedup_incoming: dict[str, dict[str, Any]] = {}
        for row in rows:
            news_id = str(row.get("news_id", "")).strip()
            if not news_id:
                continue
            dedup_incoming[news_id] = row

        if not dedup_incoming:
            return 0

        ordered_rows = list(dedup_incoming.items())
        news_ids: list[str] = []
        ts_pub_list: list[datetime] = []
        ts_recv_list: list[datetime] = []
        primary_sources: list[str] = []
        repost_counts: list[int] = []
        tickers_json_list: list[str] = []
        primary_tickers: list[str] = []
        categories: list[str] = []
        sentiments: list[str] = []
        impact_scores: list[int] = []
        shock_levels: list[str] = []
        price_t0_list: list[Decimal | None] = []
        ret_5m_list: list[Decimal | None] = []
        ret_15m_list: list[Decimal | None] = []
        ret_60m_list: list[Decimal | None] = []
        vol_spike_list: list[Decimal | None] = []
        labeled_statuses: list[str] = []
        labeled_at_list: list[datetime | None] = []
        titles: list[str] = []

        for news_id, row in ordered_rows:
            ts_pub = _parse_datetime_utc(row.get("ts_published_utc"))
            ts_recv = _parse_datetime_utc(row.get("ts_received_utc"))
            labeled_at = _parse_datetime_utc(row.get("labeled_at_utc"), allow_none=True)
            assert ts_pub is not None and ts_recv is not None

            raw_status = str(row.get("labeled_status", "PENDING")).upper().strip()
            status = "LABELED" if raw_status == "LABELED" else "PENDING"

            news_ids.append(news_id)
            ts_pub_list.append(_to_naive_utc(ts_pub))
            ts_recv_list.append(_to_naive_utc(ts_recv))
            primary_sources.append(str(row.get("primary_source", "")).strip())
            repost_counts.append(max(1, _to_int32(row.get("repost_count"), 1)))
            tickers_json_list.append(str(row.get("tickers_json", "[]")).strip() or "[]")
            primary_tickers.append(
                str(row.get("primary_ticker", "IMOEX")).upper().strip() or "IMOEX"
            )
            categories.append(str(row.get("category", "other")).strip() or "other")
            sentiments.append(str(row.get("sentiment", "neutral")).strip() or "neutral")
            impact_scores.append(_to_int32(row.get("impact_score"), 0))
            shock_levels.append(str(row.get("shock_level", "LOW")).upper().strip() or "LOW")
            price_t0_list.append(_to_decimal_q4(row.get("price_t0")))
            ret_5m_list.append(_to_decimal_q4(row.get("ret_5m_pct")))
            ret_15m_list.append(_to_decimal_q4(row.get("ret_15m_pct")))
            ret_60m_list.append(_to_decimal_q4(row.get("ret_60m_pct")))
            vol_spike_list.append(_to_decimal_q4(row.get("vol_spike_15m")))
            labeled_statuses.append(status)
            labeled_at_list.append(_to_naive_utc(labeled_at) if labeled_at is not None else None)
            titles.append(_sanitize_title(row.get("title", "")))

        incoming = pa.table(
            {
                "news_id": pa.array(news_ids, type=pa.string()),
                "ts_published_utc": pa.array(ts_pub_list, type=_TS_TYPE),
                "ts_received_utc": pa.array(ts_recv_list, type=_TS_TYPE),
                "primary_source": pa.array(primary_sources, type=pa.string()),
                "repost_count": pa.array(repost_counts, type=pa.int32()),
                "tickers_json": pa.array(tickers_json_list, type=pa.string()),
                "primary_ticker": pa.array(primary_tickers, type=pa.string()),
                "category": pa.array(categories, type=pa.string()),
                "sentiment": pa.array(sentiments, type=pa.string()),
                "impact_score": pa.array(impact_scores, type=pa.int32()),
                "shock_level": pa.array(shock_levels, type=pa.string()),
                "price_t0": pa.array(price_t0_list, type=_DEC_TYPE),
                "ret_5m_pct": pa.array(ret_5m_list, type=_DEC_TYPE),
                "ret_15m_pct": pa.array(ret_15m_list, type=_DEC_TYPE),
                "ret_60m_pct": pa.array(ret_60m_list, type=_DEC_TYPE),
                "vol_spike_15m": pa.array(vol_spike_list, type=_DEC_TYPE),
                "labeled_status": pa.array(labeled_statuses, type=pa.string()),
                "labeled_at_utc": pa.array(labeled_at_list, type=_TS_TYPE),
                "title": pa.array(titles, type=pa.string()),
            },
            schema=NEWS_EVENTS_SCHEMA,
        )

        cutoff_naive = self._retention_cutoff_naive(now_utc)
        retention_sql = (
            f"WHERE ts_published_utc >= TIMESTAMP '{cutoff_naive.isoformat(sep=' ')}'"
            if cutoff_naive
            else ""
        )

        with self._lock:
            self.blackbox_dir.mkdir(parents=True, exist_ok=True)
            target = self.news_events_path
            with self._connect() as con:
                con.register("incoming_news", incoming)
                if target.exists():
                    existing_lit = _sql_literal(target)
                    select_sql = f"""
                        WITH merged AS (
                            SELECT
                                COALESCE(i.news_id, e.news_id) AS news_id,
                                CASE
                                    WHEN e.news_id IS NOT NULL AND i.news_id IS NOT NULL
                                        THEN LEAST(e.ts_published_utc, i.ts_published_utc)
                                    ELSE COALESCE(i.ts_published_utc, e.ts_published_utc)
                                END AS ts_published_utc,
                                CASE
                                    WHEN e.news_id IS NOT NULL AND i.news_id IS NOT NULL
                                        THEN LEAST(e.ts_received_utc, i.ts_received_utc)
                                    ELSE COALESCE(i.ts_received_utc, e.ts_received_utc)
                                END AS ts_received_utc,
                                COALESCE(i.primary_source, e.primary_source) AS primary_source,
                                CASE
                                    WHEN e.news_id IS NOT NULL AND i.news_id IS NOT NULL
                                        THEN GREATEST(e.repost_count, i.repost_count)
                                    ELSE COALESCE(i.repost_count, e.repost_count)
                                END AS repost_count,
                                COALESCE(i.tickers_json, e.tickers_json) AS tickers_json,
                                COALESCE(i.primary_ticker, e.primary_ticker) AS primary_ticker,
                                COALESCE(i.category, e.category) AS category,
                                COALESCE(i.sentiment, e.sentiment) AS sentiment,
                                COALESCE(i.impact_score, e.impact_score) AS impact_score,
                                COALESCE(i.shock_level, e.shock_level) AS shock_level,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN i.price_t0
                                    WHEN e.labeled_status = 'LABELED' THEN e.price_t0
                                    ELSE COALESCE(i.price_t0, e.price_t0)
                                END AS price_t0,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN i.ret_5m_pct
                                    WHEN e.labeled_status = 'LABELED' THEN e.ret_5m_pct
                                    ELSE COALESCE(i.ret_5m_pct, e.ret_5m_pct)
                                END AS ret_5m_pct,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN i.ret_15m_pct
                                    WHEN e.labeled_status = 'LABELED' THEN e.ret_15m_pct
                                    ELSE COALESCE(i.ret_15m_pct, e.ret_15m_pct)
                                END AS ret_15m_pct,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN i.ret_60m_pct
                                    WHEN e.labeled_status = 'LABELED' THEN e.ret_60m_pct
                                    ELSE COALESCE(i.ret_60m_pct, e.ret_60m_pct)
                                END AS ret_60m_pct,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN i.vol_spike_15m
                                    WHEN e.labeled_status = 'LABELED' THEN e.vol_spike_15m
                                    ELSE COALESCE(i.vol_spike_15m, e.vol_spike_15m)
                                END AS vol_spike_15m,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN 'LABELED'
                                    WHEN e.labeled_status = 'LABELED' THEN 'LABELED'
                                    ELSE 'PENDING'
                                END AS labeled_status,
                                CASE
                                    WHEN i.labeled_status = 'LABELED' THEN i.labeled_at_utc
                                    WHEN e.labeled_status = 'LABELED' THEN e.labeled_at_utc
                                    ELSE COALESCE(i.labeled_at_utc, e.labeled_at_utc)
                                END AS labeled_at_utc,
                                COALESCE(i.title, e.title) AS title
                            FROM read_parquet({existing_lit}) e
                            FULL OUTER JOIN incoming_news i
                                ON e.news_id = i.news_id
                        )
                        SELECT *
                        FROM merged
                        {retention_sql}
                        ORDER BY ts_published_utc ASC, news_id ASC
                    """
                else:
                    select_sql = f"""
                        SELECT *
                        FROM incoming_news
                        {retention_sql}
                        ORDER BY ts_published_utc ASC, news_id ASC
                    """
                self._atomic_copy_query(con, select_sql, target)
                self._enforce_size_quota_unlocked(con)

        return len(ordered_rows)

    def list_news_events(
        self,
        *,
        status: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Read news events from Parquet ordered by ``ts_published_utc`` descending."""
        if limit <= 0:
            return []
        target = self.news_events_path
        with self._lock:
            if not target.exists():
                return []
            params: list[Any] = []
            where_sql = ""
            if status is not None and status.strip():
                where_sql = "WHERE labeled_status = ?"
                params.append(status.upper().strip())
            params.append(limit)
            query = f"""
                SELECT news_id, ts_published_utc, ts_received_utc, primary_source,
                       repost_count, tickers_json, primary_ticker, category,
                       sentiment, impact_score, shock_level, price_t0,
                       ret_5m_pct, ret_15m_pct, ret_60m_pct, vol_spike_15m,
                       labeled_status, labeled_at_utc, title
                FROM read_parquet({_sql_literal(target)})
                {where_sql}
                ORDER BY ts_published_utc DESC, news_id ASC
                LIMIT ?
            """
            with self._connect() as con:
                rows = con.execute(query, params).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            results.append(
                {
                    "news_id": str(r[0]),
                    "ts_published_utc": _ensure_utc(r[1]),
                    "ts_received_utc": _ensure_utc(r[2]),
                    "primary_source": str(r[3]),
                    "repost_count": int(r[4]),
                    "tickers_json": str(r[5]),
                    "primary_ticker": str(r[6]),
                    "category": str(r[7]),
                    "sentiment": str(r[8]),
                    "impact_score": int(r[9]),
                    "shock_level": str(r[10]),
                    "price_t0": r[11],
                    "ret_5m_pct": r[12],
                    "ret_15m_pct": r[13],
                    "ret_60m_pct": r[14],
                    "vol_spike_15m": r[15],
                    "labeled_status": str(r[16]),
                    "labeled_at_utc": _ensure_utc(r[17]) if r[17] is not None else None,
                    "title": str(r[18]),
                }
            )
        return results

    def list_market_snapshots(
        self,
        *,
        ticker: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Read market snapshots from Parquet ordered by ``ts_utc`` descending."""
        if limit <= 0:
            return []
        target = self.market_snapshots_path
        with self._lock:
            if not target.exists():
                return []
            params: list[Any] = []
            where_sql = ""
            if ticker is not None and ticker.strip():
                where_sql = "WHERE ticker = ?"
                params.append(ticker.upper().strip())
            params.append(limit)
            query = f"""
                SELECT ts_utc, ticker, session_phase, last_price, spread_bps,
                       imbalance_ratio, tape_buy_pressure_pct, walls_count,
                       rvol, vwap_dist_pct, regime, active_news_shock_score
                FROM read_parquet({_sql_literal(target)})
                {where_sql}
                ORDER BY ts_utc DESC, ticker ASC
                LIMIT ?
            """
            with self._connect() as con:
                rows = con.execute(query, params).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            results.append(
                {
                    "ts_utc": _ensure_utc(r[0]),
                    "ticker": str(r[1]),
                    "session_phase": str(r[2]),
                    "last_price": r[3],
                    "spread_bps": r[4],
                    "imbalance_ratio": r[5],
                    "tape_buy_pressure_pct": r[6],
                    "walls_count": int(r[7]),
                    "rvol": r[8],
                    "vwap_dist_pct": r[9],
                    "regime": str(r[10]),
                    "active_news_shock_score": int(r[11]),
                }
            )
        return results

    def get_disk_usage(self) -> dict[str, Any]:
        """Return total and per-file Parquet disk usage statistics."""
        with self._lock:
            files: dict[str, int] = {}
            total_bytes = 0
            for path in (self.market_snapshots_path, self.news_events_path):
                size = path.stat().st_size if path.exists() else 0
                files[path.name] = size
                total_bytes += size
        return {
            "disk_bytes": total_bytes,
            "disk_kb": round(total_bytes / _BYTES_PER_KB, 2),
            "disk_mb": round(total_bytes / _BYTES_PER_MB, 4),
            "files": files,
        }

    def get_counts(self) -> dict[str, int]:
        """Return row counts for snapshots and labeled/pending news events."""
        snap_count = 0
        news_count = 0
        labeled_count = 0
        pending_count = 0
        with self._lock, self._connect() as con:
            if self.market_snapshots_path.exists():
                snap_lit = _sql_literal(self.market_snapshots_path)
                row = con.execute(f"SELECT COUNT(*) FROM read_parquet({snap_lit})").fetchone()
                snap_count = int(row[0]) if row and row[0] is not None else 0
            if self.news_events_path.exists():
                news_lit = _sql_literal(self.news_events_path)
                nrow = con.execute(
                    f"""
                    SELECT
                        COUNT(*),
                        SUM(CASE WHEN labeled_status = 'LABELED' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN labeled_status != 'LABELED' THEN 1 ELSE 0 END)
                    FROM read_parquet({news_lit})
                    """
                ).fetchone()
                if nrow is not None:
                    news_count = int(nrow[0]) if nrow[0] is not None else 0
                    labeled_count = int(nrow[1]) if nrow[1] is not None else 0
                    pending_count = int(nrow[2]) if nrow[2] is not None else 0
        return {
            "market_snapshots_count": snap_count,
            "news_events_count": news_count,
            "labeled_count": labeled_count,
            "pending_count": pending_count,
        }

    def get_latest_timestamps(self) -> dict[str, str | None]:
        """Return ISO UTC strings for the latest market snapshot and latest labeled news event."""
        last_snapshot_at: datetime | None = None
        last_labeled_at: datetime | None = None
        with self._lock, self._connect() as con:
            if self.market_snapshots_path.exists():
                snap_lit = _sql_literal(self.market_snapshots_path)
                row = con.execute(f"SELECT MAX(ts_utc) FROM read_parquet({snap_lit})").fetchone()
                if row and row[0] is not None:
                    last_snapshot_at = _ensure_utc(row[0])
            if self.news_events_path.exists():
                news_lit = _sql_literal(self.news_events_path)
                row = con.execute(
                    f"""
                    SELECT MAX(labeled_at_utc)
                    FROM read_parquet({news_lit})
                    WHERE labeled_status = 'LABELED'
                    """
                ).fetchone()
                if row and row[0] is not None:
                    last_labeled_at = _ensure_utc(row[0])
        return {
            "last_snapshot_at": last_snapshot_at.isoformat() if last_snapshot_at else None,
            "last_labeled_at": last_labeled_at.isoformat() if last_labeled_at else None,
        }

    def enforce_retention(self, *, now_utc: datetime | None = None) -> dict[str, int]:
        """Manually prune expired rows (> max_days) and trim oldest snapshots (> max_mb)."""
        cutoff_naive = self._retention_cutoff_naive(now_utc)
        removed_by_age = 0
        with self._lock, self._connect() as con:
            if cutoff_naive is not None:
                cutoff_lit = f"TIMESTAMP '{cutoff_naive.isoformat(sep=' ')}'"
                for path, ts_col in (
                    (self.market_snapshots_path, "ts_utc"),
                    (self.news_events_path, "ts_published_utc"),
                ):
                    if not path.exists():
                        continue
                    lit = _sql_literal(path)
                    before_row = con.execute(f"SELECT COUNT(*) FROM read_parquet({lit})").fetchone()
                    before = int(before_row[0]) if before_row and before_row[0] is not None else 0
                    keep_row = con.execute(
                        f"SELECT COUNT(*) FROM read_parquet({lit}) WHERE {ts_col} >= {cutoff_lit}"
                    ).fetchone()
                    keep = int(keep_row[0]) if keep_row and keep_row[0] is not None else 0
                    if keep < before:
                        if keep == 0:
                            path.unlink(missing_ok=True)
                        else:
                            prune_sql = (
                                f"SELECT * FROM read_parquet({lit}) "
                                f"WHERE {ts_col} >= {cutoff_lit} "
                                f"ORDER BY {ts_col} ASC"
                            )
                            self._atomic_copy_query(con, prune_sql, path)
                        removed_by_age += before - keep
            removed_by_size = self._enforce_size_quota_unlocked(con)
        return {
            "removed_by_age": removed_by_age,
            "removed_by_size": removed_by_size,
        }

    def export_training_parquet(self, out_path: Path) -> Path:
        """Write a clean training Parquet containing labeled news events ordered chronologically."""
        resolved = out_path.resolve()
        with self._lock, self._connect() as con:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            if self.news_events_path.exists():
                select_sql = f"""
                    SELECT news_id, ts_published_utc, ts_received_utc, primary_source,
                           repost_count, tickers_json, primary_ticker, category,
                           sentiment, impact_score, shock_level, price_t0,
                           ret_5m_pct, ret_15m_pct, ret_60m_pct, vol_spike_15m,
                           labeled_status, labeled_at_utc, title
                    FROM read_parquet({_sql_literal(self.news_events_path)})
                    WHERE labeled_status = 'LABELED'
                    ORDER BY ts_published_utc ASC, news_id ASC
                """
                self._atomic_copy_query(con, select_sql, resolved)
            else:
                empty_table = pa.Table.from_pylist([], schema=NEWS_EVENTS_SCHEMA)
                con.register("empty_news_export", empty_table)
                self._atomic_copy_query(con, "SELECT * FROM empty_news_export", resolved)
        return resolved
