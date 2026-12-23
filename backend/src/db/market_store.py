"""DuckDB + Parquet storage for historical MOEX market candles."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
import weakref
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pyarrow as pa

from src.core.logging import redact_secrets
from src.domain.models import (
    Candle,
    Quote,
    TickerMeta,
    Timeframe,
    compute_change,
    compute_ema_series,
    q2,
    q4,
)
from src.domain.universe import DEFAULT_TICKER_META

_PRICE_TYPE = pa.decimal128(24, 4)
_VOLUME_TYPE = pa.decimal128(28, 4)
_TS_TYPE = pa.timestamp("us")

_CANDLE_ARROW_SCHEMA = pa.schema(
    [
        ("ticker", pa.string()),
        ("timeframe", pa.string()),
        ("ts", _TS_TYPE),
        ("open", _PRICE_TYPE),
        ("high", _PRICE_TYPE),
        ("low", _PRICE_TYPE),
        ("close", _PRICE_TYPE),
        ("volume", _VOLUME_TYPE),
    ]
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _to_naive_utc(dt: datetime) -> datetime:
    return _ensure_utc(dt).replace(tzinfo=None)


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _format_price_decimal(value: Any) -> Decimal:
    dec = q4(_to_decimal(value))
    normalized = dec.normalize()
    if normalized == 0:
        return Decimal("0.00")
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return q2(dec)
    return normalized


def _format_volume_decimal(value: Any) -> Decimal:
    dec = q4(_to_decimal(value))
    if dec == dec.to_integral_value():
        return dec.quantize(Decimal("1"))
    return dec.normalize()


def _sql_path(path: Path) -> str:
    return path.resolve().as_posix()


def _sql_literal(path: Path) -> str:
    escaped = _sql_path(path).replace("'", "''")
    return f"'{escaped}'"


_RESAMPLE_SOURCES: dict[Timeframe, tuple[Timeframe, int]] = {
    Timeframe.M5: (Timeframe.M1, 5),
    Timeframe.M15: (Timeframe.M1, 15),
    Timeframe.H4: (Timeframe.H1, 240),
    Timeframe.W1: (Timeframe.D1, 10_080),
}
_RESAMPLE_CACHE_MAX_SIZE = 128
_LAZY_LOOKBACK_DAYS: dict[Timeframe, int] = {
    Timeframe.D1: 365,
    Timeframe.H1: 45,
    Timeframe.M1: 5,
}
_LAZY_TF_VALUES: frozenset[str] = frozenset({"1d", "1h", "1m"})
logger = logging.getLogger(__name__)


class MarketStore:
    """Thread-safe DuckDB + Parquet store with bounded derived-timeframe caching."""

    def __init__(
        self,
        market_dir: Path,
        memory_limit: str = "512MB",
        max_cached_tickers: int = 60,
    ) -> None:
        self.market_dir = market_dir
        self.memory_limit = memory_limit
        self.max_cached_tickers = max(1, max_cached_tickers)
        self.lazy_cache_dir = self.market_dir / "lazy_cache"
        self._write_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._resample_cache: OrderedDict[tuple[str, str, int, str, int], list[Candle]] = (
            OrderedDict()
        )
        self._lazy_versions: dict[tuple[str, str], int] = {}
        self._avail_tickers_cache: dict[str, tuple[tuple[int, int, int], set[str]]] = {}
        self._async_locks_guard = threading.Lock()
        self._async_locks_by_loop: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]
        ] = weakref.WeakKeyDictionary()

    def parquet_path(self, timeframe: Timeframe) -> Path:
        return self.market_dir / f"candles_{timeframe.value}.parquet"

    def lazy_parquet_path(self, ticker: str, timeframe: Timeframe) -> Path:
        source_entry = _RESAMPLE_SOURCES.get(timeframe)
        base_tf = source_entry[0] if source_entry is not None else timeframe
        return self.lazy_cache_dir / f"{ticker.upper()}_{base_tf.value}.parquet"

    def _get_ticker_lock(self, norm_ticker: str, base_tf: Timeframe) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        key = (norm_ticker, base_tf.value)
        with self._async_locks_guard:
            loop_locks = self._async_locks_by_loop.get(loop)
            if loop_locks is None:
                loop_locks = {}
                self._async_locks_by_loop[loop] = loop_locks
            lock = loop_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                loop_locks[key] = lock
            return lock

    def _touch_lazy_file(self, path: Path) -> None:
        try:
            now_ns = time.time_ns()
            os.utime(path, ns=(now_ns, now_ns))
        except OSError:
            pass

    def _enforce_lazy_lru_locked(self) -> None:
        if not self.lazy_cache_dir.exists():
            return
        files_by_ticker: dict[str, list[Path]] = {}
        latest_mtime_by_ticker: dict[str, int] = {}
        for path in self.lazy_cache_dir.glob("*.parquet"):
            if path.name.startswith("."):
                continue
            stem = path.stem
            if "_" not in stem:
                continue
            ticker_part, tf_part = stem.rsplit("_", 1)
            if not ticker_part or tf_part not in _LAZY_TF_VALUES:
                continue
            norm_ticker = ticker_part.upper()
            try:
                mtime_ns = path.stat().st_mtime_ns
            except OSError:
                continue
            files_by_ticker.setdefault(norm_ticker, []).append(path)
            prev = latest_mtime_by_ticker.get(norm_ticker, -1)
            if mtime_ns > prev:
                latest_mtime_by_ticker[norm_ticker] = mtime_ns

        if len(files_by_ticker) <= self.max_cached_tickers:
            return

        ordered = sorted(
            latest_mtime_by_ticker.items(),
            key=lambda item: (item[1], item[0]),
        )
        evict_count = len(ordered) - self.max_cached_tickers
        for ticker_to_evict, _mtime in ordered[:evict_count]:
            for fpath in files_by_ticker.get(ticker_to_evict, []):
                fpath.unlink(missing_ok=True)
            with self._cache_lock:
                keys_to_drop = [k for k in self._lazy_versions if k[0] == ticker_to_evict]
                for k in keys_to_drop:
                    self._lazy_versions.pop(k, None)

    def _save_lazy_candles(
        self,
        ticker: str,
        base_tf: Timeframe,
        candles: list[Candle],
    ) -> None:
        if not candles:
            return
        norm_ticker = ticker.upper()
        deduped_map: dict[datetime, Candle] = {}
        for candle in candles:
            ts = _ensure_utc(candle.ts)
            deduped_map[ts] = candle.model_copy(
                update={
                    "ticker": norm_ticker,
                    "timeframe": base_tf,
                    "ts": ts,
                    "open": q4(candle.open),
                    "high": q4(candle.high),
                    "low": q4(candle.low),
                    "close": q4(candle.close),
                    "volume": q4(candle.volume),
                }
            )
        deduped = list(deduped_map.values())
        table = pa.table(
            {
                "ticker": pa.array([c.ticker for c in deduped], type=pa.string()),
                "timeframe": pa.array([base_tf.value for _ in deduped], type=pa.string()),
                "ts": pa.array([_to_naive_utc(c.ts) for c in deduped], type=_TS_TYPE),
                "open": pa.array([c.open for c in deduped], type=_PRICE_TYPE),
                "high": pa.array([c.high for c in deduped], type=_PRICE_TYPE),
                "low": pa.array([c.low for c in deduped], type=_PRICE_TYPE),
                "close": pa.array([c.close for c in deduped], type=_PRICE_TYPE),
                "volume": pa.array([c.volume for c in deduped], type=_VOLUME_TYPE),
            },
            schema=_CANDLE_ARROW_SCHEMA,
        )

        with self._write_lock:
            self.lazy_cache_dir.mkdir(parents=True, exist_ok=True)
            target = self.lazy_parquet_path(norm_ticker, base_tf)
            tmp_path = (
                self.lazy_cache_dir / f".{norm_ticker}_{base_tf.value}.{uuid4().hex}.tmp.parquet"
            )
            tmp_sql = _sql_path(tmp_path).replace("'", "''")
            con = self._connect()
            try:
                con.register("lazy_candles", table)
                con.execute(
                    f"""
                    COPY (
                        SELECT ticker, timeframe, ts, open, high, low, close, volume
                        FROM lazy_candles
                        ORDER BY ts ASC
                    ) TO '{tmp_sql}' (FORMAT PARQUET, COMPRESSION ZSTD)
                    """
                )
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            finally:
                con.close()

            try:
                os.replace(tmp_path, target)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise

            self._touch_lazy_file(target)
            with self._cache_lock:
                v_key = (norm_ticker, base_tf.value)
                self._lazy_versions[v_key] = self._lazy_versions.get(v_key, 0) + 1
            if base_tf in (Timeframe.M1, Timeframe.H1, Timeframe.D1):
                self._invalidate_resample_cache()
            self._enforce_lazy_lru_locked()

    async def ensure_ticker_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        *,
        moex_client: Any | None = None,
        tinvest_client: Any | None = None,
        prefer_tinvest: bool = False,
        board: str | None = None,
        engine: str | None = None,
        market: str | None = None,
        limit: int = 500,
        allow_live: bool = True,
    ) -> list[Candle]:
        """Return cached candles for any ticker, lazily fetching from MOEX/T-Invest when missing."""
        norm_ticker = ticker.upper().strip()
        if not norm_ticker or limit <= 0:
            return []

        existing = self.get_candles(norm_ticker, timeframe, limit=limit)
        if existing:
            return existing
        if not allow_live:
            return []

        source_entry = _RESAMPLE_SOURCES.get(timeframe)
        base_tf = source_entry[0] if source_entry is not None else timeframe
        lock = self._get_ticker_lock(norm_ticker, base_tf)
        async with lock:
            existing = self.get_candles(norm_ticker, timeframe, limit=limit)
            if existing:
                return existing

            meta = DEFAULT_TICKER_META.get(norm_ticker)
            eff_engine = engine or (meta.engine if meta is not None else "stock")
            eff_market = market or (meta.market if meta is not None else "shares")
            eff_board = board or (meta.board if meta is not None else "TQBR")

            lookback_days = _LAZY_LOOKBACK_DAYS.get(base_tf, 365)
            end_date = datetime.now(tz=UTC).date()
            start_date = end_date - timedelta(days=lookback_days)
            start_dt = datetime(start_date.year, start_date.month, start_date.day, tzinfo=UTC)
            end_dt = datetime.now(tz=UTC)

            async def _fetch_from_tinvest() -> list[Candle]:
                if tinvest_client is None:
                    return []
                get_candles_fn = getattr(tinvest_client, "get_candles", None)
                if not callable(get_candles_fn):
                    return []
                try:
                    return list(await get_candles_fn(norm_ticker, base_tf, start_dt, end_dt))
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Lazy T-Invest candle fetch failed for %s (%s): %s",
                        norm_ticker,
                        base_tf.value,
                        redact_secrets(str(exc)),
                    )
                    return []

            async def _fetch_from_moex() -> tuple[list[Candle], bool]:
                try:
                    if moex_client is not None:
                        fetch_board_meta = getattr(
                            moex_client, "fetch_candles_for_board_with_meta", None
                        )
                        if callable(fetch_board_meta):
                            res = await fetch_board_meta(
                                norm_ticker,
                                base_tf,
                                start_date,
                                end_date,
                                board=eff_board,
                                engine=eff_engine,
                                market=eff_market,
                            )
                            return list(res.candles), bool(res.incomplete)
                        fetch_board = getattr(moex_client, "fetch_candles_for_board", None)
                        if callable(fetch_board):
                            rows = await fetch_board(
                                norm_ticker,
                                base_tf,
                                start_date,
                                end_date,
                                board=eff_board,
                                engine=eff_engine,
                                market=eff_market,
                            )
                            return list(rows), bool(
                                getattr(moex_client, "last_fetch_incomplete", False)
                            )
                        rows = await moex_client.fetch_candles(
                            norm_ticker,
                            base_tf,
                            start_date,
                            end_date,
                        )
                        return list(rows), bool(
                            getattr(moex_client, "last_fetch_incomplete", False)
                        )

                    from src.market_data.moex import MoexIssClient

                    async with MoexIssClient(timeout=8.0) as client:
                        res = await client.fetch_candles_for_board_with_meta(
                            norm_ticker,
                            base_tf,
                            start_date,
                            end_date,
                            board=eff_board,
                            engine=eff_engine,
                            market=eff_market,
                        )
                        return list(res.candles), bool(res.incomplete)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Lazy MOEX candle fetch failed for %s (%s, %s/%s/%s): %s",
                        norm_ticker,
                        base_tf.value,
                        eff_engine,
                        eff_market,
                        eff_board,
                        redact_secrets(str(exc)),
                    )
                    return [], True

            fetched: list[Candle] = []
            if prefer_tinvest and tinvest_client is not None:
                fetched = await _fetch_from_tinvest()
                if not fetched:
                    fetched, _incomplete = await _fetch_from_moex()
            else:
                moex_rows, moex_incomplete = await _fetch_from_moex()
                fetched = moex_rows
                if (not fetched or moex_incomplete) and tinvest_client is not None:
                    ti_rows = await _fetch_from_tinvest()
                    if ti_rows and len(ti_rows) >= len(fetched):
                        fetched = ti_rows

            if not fetched:
                return []

            await asyncio.to_thread(self._save_lazy_candles, norm_ticker, base_tf, list(fetched))
            return self.get_candles(norm_ticker, timeframe, limit=limit)

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(database=":memory:")
        con.execute(f"PRAGMA memory_limit='{self.memory_limit}'")
        con.execute("SET TimeZone='UTC'")
        return con

    def upsert_candles(self, timeframe: Timeframe, candles: list[Candle]) -> int:
        """Dedupe by (ticker, ts), merge with existing Parquet, and swap atomically."""
        upserted, _new_bars = self.upsert_candles_incremental(timeframe, candles)
        return upserted

    def _invalidate_resample_cache(self) -> None:
        with self._cache_lock:
            self._resample_cache.clear()

    def upsert_candles_1m(
        self,
        candles: list[Candle],
        *,
        max_days: int | None = None,
    ) -> tuple[int, int]:
        """Dedupe 1m candles on (ticker, ts), merge into candles_1m.parquet, and prune window."""
        return self.upsert_candles_incremental(
            Timeframe.M1,
            candles,
            max_days=max_days,
        )

    def upsert_candles_incremental(
        self,
        timeframe: Timeframe,
        candles: list[Candle],
        *,
        max_days: int | None = None,
    ) -> tuple[int, int]:
        """Dedupe by (ticker, ts), merge with existing Parquet, and return (upserted, new_bars)."""
        if not candles:
            return 0, 0

        deduped_map: dict[tuple[str, datetime], Candle] = {}
        for candle in candles:
            ticker = candle.ticker.upper()
            ts = _ensure_utc(candle.ts)
            deduped_map[(ticker, ts)] = candle.model_copy(
                update={
                    "ticker": ticker,
                    "timeframe": timeframe,
                    "ts": ts,
                    "open": q4(candle.open),
                    "high": q4(candle.high),
                    "low": q4(candle.low),
                    "close": q4(candle.close),
                    "volume": q4(candle.volume),
                }
            )

        deduped = list(deduped_map.values())
        incoming_table = pa.table(
            {
                "ticker": pa.array([c.ticker for c in deduped], type=pa.string()),
                "timeframe": pa.array([timeframe.value for _ in deduped], type=pa.string()),
                # Store UTC-normalized naive TIMESTAMP so DuckDB avoids importing pytz.
                "ts": pa.array([_to_naive_utc(c.ts) for c in deduped], type=_TS_TYPE),
                "open": pa.array([c.open for c in deduped], type=_PRICE_TYPE),
                "high": pa.array([c.high for c in deduped], type=_PRICE_TYPE),
                "low": pa.array([c.low for c in deduped], type=_PRICE_TYPE),
                "close": pa.array([c.close for c in deduped], type=_PRICE_TYPE),
                "volume": pa.array([c.volume for c in deduped], type=_VOLUME_TYPE),
            },
            schema=_CANDLE_ARROW_SCHEMA,
        )

        window_filter_sql = ""
        cutoff_naive: datetime | None = None
        if max_days is not None and max_days > 0:
            max_ts = max(c.ts for c in deduped)
            cutoff_naive = _to_naive_utc(max_ts - timedelta(days=max_days))

        with self._write_lock:
            self.market_dir.mkdir(parents=True, exist_ok=True)
            target = self.parquet_path(timeframe)
            tmp_path = self.market_dir / f".candles_{timeframe.value}.{uuid4().hex}.tmp.parquet"
            tmp_sql = _sql_path(tmp_path).replace("'", "''")

            con = self._connect()
            rows_before = 0
            rows_after = len(deduped)
            try:
                con.register("incoming_candles", incoming_table)
                if target.exists():
                    existing_lit = _sql_literal(target)
                    before_row = con.execute(
                        f"SELECT COUNT(*) FROM read_parquet({existing_lit})"
                    ).fetchone()
                    rows_before = (
                        int(before_row[0]) if before_row and before_row[0] is not None else 0
                    )
                    if max_days is not None and cutoff_naive is not None:
                        existing_max_row = con.execute(
                            f"SELECT MAX(ts) FROM read_parquet({existing_lit})"
                        ).fetchone()
                        if existing_max_row and existing_max_row[0] is not None:
                            existing_max = _ensure_utc(existing_max_row[0])
                            overall_max = max(existing_max, max(c.ts for c in deduped))
                            cutoff_naive = _to_naive_utc(overall_max - timedelta(days=max_days))
                        ts_str = cutoff_naive.isoformat(sep=" ")
                        window_filter_sql = f"AND ts >= TIMESTAMP '{ts_str}'"
                    con.execute(
                        f"""
                        COPY (
                            WITH merged AS (
                                SELECT ticker, timeframe, ts, open, high, low, close, volume,
                                       0 AS priority
                                FROM read_parquet({existing_lit})
                                UNION ALL
                                SELECT ticker, timeframe, ts, open, high, low, close, volume,
                                       1 AS priority
                                FROM incoming_candles
                            ),
                            ranked AS (
                                SELECT ticker, timeframe, ts, open, high, low, close, volume,
                                       ROW_NUMBER() OVER (
                                           PARTITION BY ticker, ts
                                           ORDER BY priority DESC
                                       ) AS rn
                                FROM merged
                            )
                            SELECT ticker, timeframe, ts, open, high, low, close, volume
                            FROM ranked
                            WHERE rn = 1 {window_filter_sql}
                            ORDER BY ticker ASC, ts ASC
                        ) TO '{tmp_sql}' (FORMAT PARQUET, COMPRESSION ZSTD)
                        """
                    )
                    after_row = con.execute(
                        f"SELECT COUNT(*) FROM read_parquet({_sql_literal(tmp_path)})"
                    ).fetchone()
                    rows_after = (
                        int(after_row[0]) if after_row and after_row[0] is not None else rows_before
                    )
                else:
                    if cutoff_naive is not None:
                        window_filter_sql = (
                            f"WHERE ts >= TIMESTAMP '{cutoff_naive.isoformat(sep=' ')}'"
                        )
                    con.execute(
                        f"""
                        COPY (
                            SELECT ticker, timeframe, ts, open, high, low, close, volume
                            FROM incoming_candles
                            {window_filter_sql}
                            ORDER BY ticker ASC, ts ASC
                        ) TO '{tmp_sql}' (FORMAT PARQUET, COMPRESSION ZSTD)
                        """
                    )
                    if cutoff_naive is not None:
                        after_row = con.execute(
                            f"SELECT COUNT(*) FROM read_parquet({_sql_literal(tmp_path)})"
                        ).fetchone()
                        rows_after = (
                            int(after_row[0]) if after_row and after_row[0] is not None else 0
                        )
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            finally:
                con.close()

            try:
                os.replace(tmp_path, target)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise

        if timeframe in (Timeframe.M1, Timeframe.H1):
            self._invalidate_resample_cache()

        new_bars = max(0, rows_after - rows_before)
        return len(deduped), new_bars

    def get_available_tickers(self, timeframe: Timeframe | None = None) -> set[str]:
        """Return uppercase tickers present in core Parquet or lazy cache (mtime-cached)."""
        if timeframe is not None:
            source_entry = _RESAMPLE_SOURCES.get(timeframe)
            tfs: tuple[Timeframe, ...] = (
                (source_entry[0],) if source_entry is not None else (timeframe,)
            )
            cache_key = tfs[0].value
        else:
            tfs = (Timeframe.D1, Timeframe.H1, Timeframe.M1)
            cache_key = "all"

        sig_parts: list[int] = []
        for tf in tfs:
            p = self.parquet_path(tf)
            sig_parts.append(p.stat().st_mtime_ns if p.exists() else 0)
        lazy_sig = sum(self._lazy_versions.values())
        if self.lazy_cache_dir.exists():
            with contextlib.suppress(OSError):
                lazy_sig += self.lazy_cache_dir.stat().st_mtime_ns
        sig = (
            sig_parts[0] if sig_parts else 0,
            sig_parts[1] if len(sig_parts) > 1 else 0,
            lazy_sig + (sig_parts[2] if len(sig_parts) > 2 else 0),
        )
        with self._cache_lock:
            cached = self._avail_tickers_cache.get(cache_key)
            if cached is not None and cached[0] == sig:
                return set(cached[1])

        found: set[str] = set()
        with self._connect() as con:
            for tf in tfs:
                target = self.parquet_path(tf)
                if target.exists():
                    rows = con.execute(
                        f"SELECT DISTINCT ticker FROM read_parquet({_sql_literal(target)})"
                    ).fetchall()
                    for row in rows:
                        if row[0]:
                            found.add(str(row[0]).upper())

        if self.lazy_cache_dir.exists():
            allowed_suffixes = {f"_{tf.value}.parquet" for tf in tfs}
            for entry in self.lazy_cache_dir.iterdir():
                name = entry.name
                for suffix in allowed_suffixes:
                    if name.endswith(suffix):
                        found.add(name[: -len(suffix)].upper())
                        break

        with self._cache_lock:
            self._avail_tickers_cache[cache_key] = (sig, set(found))
        return found

    def get_last_timestamps(
        self,
        timeframe: Timeframe,
        tickers: list[str] | None = None,
    ) -> dict[str, datetime]:
        """Return latest stored UTC timestamp per ticker for ``timeframe``."""
        target = self.parquet_path(timeframe)
        if not target.exists():
            return {}

        params: list[Any] = []
        filter_sql = ""
        if tickers is not None:
            norm_tickers = [t.upper().strip() for t in tickers if t.strip()]
            if not norm_tickers:
                return {}
            placeholders = ", ".join("?" for _ in norm_tickers)
            filter_sql = f"WHERE ticker IN ({placeholders})"
            params.extend(norm_tickers)

        query = f"""
            SELECT ticker, MAX(ts)
            FROM read_parquet({_sql_literal(target)})
            {filter_sql}
            GROUP BY ticker
        """
        with self._connect() as con:
            rows = con.execute(query, params).fetchall()

        result: dict[str, datetime] = {}
        for ticker_raw, ts_raw in rows:
            if ts_raw is not None:
                result[str(ticker_raw).upper()] = _ensure_utc(ts_raw)
        return result

    def get_all_candles(
        self,
        timeframe: Timeframe,
        *,
        include_ema: bool = True,
    ) -> dict[str, list[Candle]]:
        """Read all chronological candles for all tickers in a single Parquet scan."""
        target = self.parquet_path(timeframe)
        if not target.exists():
            return {}

        query = f"""
            SELECT ticker, timeframe, ts, open, high, low, close, volume
            FROM read_parquet({_sql_literal(target)})
            ORDER BY ticker ASC, ts ASC
        """
        with self._connect() as con:
            rows = con.execute(query).fetchall()

        if not rows:
            return {}

        grouped_rows: dict[str, list[tuple[Any, ...]]] = {}
        for row in rows:
            grouped_rows.setdefault(str(row[0]).upper(), []).append(row)

        by_ticker: dict[str, list[Candle]] = {}
        for ticker_str, ticker_rows in grouped_rows.items():
            closes = [_format_price_decimal(r[6]) for r in ticker_rows]
            ema20_series = compute_ema_series(closes, 20) if include_ema else [None] * len(closes)
            ema50_series = compute_ema_series(closes, 50) if include_ema else [None] * len(closes)
            candles: list[Candle] = []
            for idx, r in enumerate(ticker_rows):
                candles.append(
                    Candle(
                        ticker=ticker_str,
                        timeframe=Timeframe(str(r[1])),
                        ts=_ensure_utc(r[2]),
                        open=_format_price_decimal(r[3]),
                        high=_format_price_decimal(r[4]),
                        low=_format_price_decimal(r[5]),
                        close=closes[idx],
                        volume=_format_volume_decimal(r[7]),
                        ema20=ema20_series[idx],
                        ema50=ema50_series[idx],
                    )
                )
            by_ticker[ticker_str] = candles
        return by_ticker

    def _query_resampled_from_path(
        self,
        source_path: Path,
        norm_ticker: str,
        timeframe: Timeframe,
        limit: int,
        start: datetime | None,
        end: datetime | None,
        *,
        is_lazy: bool,
    ) -> list[Candle]:
        source_tf, bucket_minutes = _RESAMPLE_SOURCES[timeframe]
        use_cache = start is None and end is None
        if is_lazy:
            with self._cache_lock:
                version_token = self._lazy_versions.get((norm_ticker, source_tf.value), 0)
            cache_source = f"lazy:{source_path.name}"
        else:
            version_token = source_path.stat().st_mtime_ns
            cache_source = "core"
        cache_key = (norm_ticker, timeframe.value, limit, cache_source, version_token)
        if use_cache:
            with self._cache_lock:
                cached = self._resample_cache.get(cache_key)
                if cached is not None:
                    self._resample_cache.move_to_end(cache_key)
                    if is_lazy:
                        self._touch_lazy_file(source_path)
                    return list(cached)

        params: list[Any] = [timeframe.value, norm_ticker]
        where_clauses = ["ticker = ?"]
        if end is not None:
            where_clauses.append("ts <= ?")
            params.append(_to_naive_utc(end))

        # Align derived bars in Moscow civil time, returning UTC bucket starts.
        if timeframe == Timeframe.H4:
            bucket_expr = (
                "time_bucket(INTERVAL '4 hours', ts + INTERVAL '3 hours') - INTERVAL '3 hours'"
            )
        elif timeframe == Timeframe.W1:
            bucket_expr = "date_trunc('week', ts + INTERVAL '3 hours') - INTERVAL '3 hours'"
        else:
            bucket_expr = f"time_bucket(INTERVAL '{bucket_minutes} minutes', ts)"

        query = f"""
            SELECT
                ticker,
                ? AS timeframe,
                {bucket_expr} AS bucket_ts,
                FIRST(open ORDER BY ts ASC) AS open,
                MAX(high) AS high,
                MIN(low) AS low,
                LAST(close ORDER BY ts ASC) AS close,
                SUM(volume) AS volume
            FROM read_parquet({_sql_literal(source_path)})
            WHERE {" AND ".join(where_clauses)}
            GROUP BY ticker, bucket_ts
            ORDER BY bucket_ts ASC
        """

        with self._connect() as con:
            rows = con.execute(query, params).fetchall()

        if not rows:
            return []

        if is_lazy:
            self._touch_lazy_file(source_path)

        closes = [_format_price_decimal(row[6]) for row in rows]
        ema20_series = compute_ema_series(closes, 20)
        ema50_series = compute_ema_series(closes, 50)

        candles: list[Candle] = []
        start_utc = _ensure_utc(start) if start is not None else None
        for idx, row in enumerate(rows):
            ts = _ensure_utc(row[2])
            if start_utc is not None and ts < start_utc:
                continue
            candles.append(
                Candle(
                    ticker=str(row[0]),
                    timeframe=timeframe,
                    ts=ts,
                    open=_format_price_decimal(row[3]),
                    high=_format_price_decimal(row[4]),
                    low=_format_price_decimal(row[5]),
                    close=closes[idx],
                    volume=_format_volume_decimal(row[7]),
                    ema20=ema20_series[idx],
                    ema50=ema50_series[idx],
                )
            )

        if len(candles) > limit:
            candles = candles[-limit:]

        if use_cache:
            with self._cache_lock:
                self._resample_cache[cache_key] = list(candles)
                self._resample_cache.move_to_end(cache_key)
                while len(self._resample_cache) > _RESAMPLE_CACHE_MAX_SIZE:
                    self._resample_cache.popitem(last=False)

        return candles

    def _get_resampled_candles(
        self,
        norm_ticker: str,
        timeframe: Timeframe,
        limit: int,
        start: datetime | None,
        end: datetime | None,
    ) -> list[Candle]:
        source_tf, _minutes = _RESAMPLE_SOURCES[timeframe]
        core_target = self.parquet_path(source_tf)
        if core_target.exists():
            candles = self._query_resampled_from_path(
                core_target,
                norm_ticker,
                timeframe,
                limit,
                start,
                end,
                is_lazy=False,
            )
            if candles:
                return candles

        lazy_target = self.lazy_parquet_path(norm_ticker, source_tf)
        if lazy_target.exists():
            return self._query_resampled_from_path(
                lazy_target,
                norm_ticker,
                timeframe,
                limit,
                start,
                end,
                is_lazy=True,
            )
        return []

    def _query_candles_from_path(
        self,
        source_path: Path,
        norm_ticker: str,
        limit: int,
        start: datetime | None,
        end: datetime | None,
        *,
        is_lazy: bool,
    ) -> list[Candle]:
        params: list[Any] = [norm_ticker]
        where_clauses = ["ticker = ?"]
        if end is not None:
            where_clauses.append("ts <= ?")
            params.append(_to_naive_utc(end))

        query = f"""
            SELECT ticker, timeframe, ts, open, high, low, close, volume
            FROM read_parquet({_sql_literal(source_path)})
            WHERE {" AND ".join(where_clauses)}
            ORDER BY ts ASC
        """

        with self._connect() as con:
            rows = con.execute(query, params).fetchall()

        if not rows:
            return []

        if is_lazy:
            self._touch_lazy_file(source_path)

        closes = [_format_price_decimal(row[6]) for row in rows]
        ema20_series = compute_ema_series(closes, 20)
        ema50_series = compute_ema_series(closes, 50)

        candles: list[Candle] = []
        start_utc = _ensure_utc(start) if start is not None else None
        for idx, row in enumerate(rows):
            ts = _ensure_utc(row[2])
            if start_utc is not None and ts < start_utc:
                continue
            candles.append(
                Candle(
                    ticker=str(row[0]),
                    timeframe=Timeframe(str(row[1])),
                    ts=ts,
                    open=_format_price_decimal(row[3]),
                    high=_format_price_decimal(row[4]),
                    low=_format_price_decimal(row[5]),
                    close=closes[idx],
                    volume=_format_volume_decimal(row[7]),
                    ema20=ema20_series[idx],
                    ema50=ema50_series[idx],
                )
            )

        if len(candles) > limit:
            return candles[-limit:]
        return candles

    def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        limit: int = 500,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Candle]:
        """Fetch chronological candles with Decimal EMA20/EMA50 warmed over full history."""
        if limit <= 0:
            return []
        norm_ticker = ticker.upper()
        if timeframe in _RESAMPLE_SOURCES:
            return self._get_resampled_candles(norm_ticker, timeframe, limit, start, end)

        core_target = self.parquet_path(timeframe)
        if core_target.exists():
            candles = self._query_candles_from_path(
                core_target,
                norm_ticker,
                limit,
                start,
                end,
                is_lazy=False,
            )
            if candles:
                return candles

        lazy_target = self.lazy_parquet_path(norm_ticker, timeframe)
        if lazy_target.exists():
            return self._query_candles_from_path(
                lazy_target,
                norm_ticker,
                limit,
                start,
                end,
                is_lazy=True,
            )
        return []

    def get_latest_quotes_from_store(self, tickers: list[str] | None = None) -> dict[str, Quote]:
        """Build latest quotes from the last two daily candles per ticker in one query."""
        target = self.parquet_path(Timeframe.D1)
        if not target.exists():
            return {}

        params: list[Any] = []
        filter_sql = ""
        if tickers is not None:
            norm_tickers = [t.upper() for t in tickers if t.strip()]
            if not norm_tickers:
                return {}
            placeholders = ", ".join("?" for _ in norm_tickers)
            filter_sql = f"WHERE ticker IN ({placeholders})"
            params.extend(norm_tickers)

        query = f"""
            WITH ranked AS (
                SELECT ticker, ts, close, volume,
                       ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY ts DESC) AS rn
                FROM read_parquet({_sql_literal(target)})
                {filter_sql}
            )
            SELECT ticker, ts, close, volume, rn
            FROM ranked
            WHERE rn <= 2
            ORDER BY ticker ASC, rn ASC
        """

        with self._connect() as con:
            rows = con.execute(query, params).fetchall()

        grouped: dict[str, list[tuple[datetime, Decimal, Decimal]]] = {}
        for ticker_raw, ts_raw, close_raw, volume_raw, _rn in rows:
            ticker_str = str(ticker_raw)
            grouped.setdefault(ticker_str, []).append(
                (
                    _ensure_utc(ts_raw),
                    _format_price_decimal(close_raw),
                    _format_volume_decimal(volume_raw),
                )
            )

        quotes: dict[str, Quote] = {}
        for ticker_str, entries in grouped.items():
            latest_ts, last_price, last_volume = entries[0]
            prev_close = entries[1][1] if len(entries) >= 2 else None
            change_abs, change_pct = compute_change(last_price, prev_close)
            meta = DEFAULT_TICKER_META.get(
                ticker_str,
                TickerMeta(ticker=ticker_str, name=ticker_str, sector="MOEX", lot_size=1),
            )
            quotes[ticker_str] = Quote(
                ticker=ticker_str,
                name=meta.name,
                sector=meta.sector,
                lot_size=meta.lot_size,
                last_price=last_price,
                prev_close=prev_close,
                change_abs=change_abs,
                change_pct=change_pct,
                volume=last_volume,
                updated_at=latest_ts,
                is_index=meta.is_index,
                asset_class=meta.asset_class,
                board=meta.board,
                short_allowed=meta.short_allowed,
                default_commission_pct=meta.default_commission_pct,
            )
        return quotes

    def get_candles_1m_stats(self) -> dict[str, object]:
        """Return 1-minute candle row counts per ticker, total rows, file size, and latest ts."""
        path = self.parquet_path(Timeframe.M1)
        if not path.exists():
            return {
                "rows_by_ticker": {},
                "total_rows": 0,
                "unique_tickers": 0,
                "size_bytes": 0,
                "latest_ts": None,
                "latest_by_ticker": {},
            }

        size_bytes = path.stat().st_size
        lit_path = _sql_literal(path)
        with self._connect() as con:
            rows = con.execute(
                f"""
                SELECT ticker, COUNT(*), MAX(ts)
                FROM read_parquet({lit_path})
                GROUP BY ticker
                ORDER BY ticker ASC
                """
            ).fetchall()

        rows_by_ticker: dict[str, int] = {}
        latest_by_ticker: dict[str, str] = {}
        total_rows = 0
        latest_overall: datetime | None = None
        for ticker_raw, count_raw, max_ts_raw in rows:
            ticker_str = str(ticker_raw).upper()
            count = int(count_raw) if count_raw is not None else 0
            rows_by_ticker[ticker_str] = count
            total_rows += count
            if max_ts_raw is not None:
                ts_utc = _ensure_utc(max_ts_raw)
                latest_by_ticker[ticker_str] = ts_utc.isoformat()
                if latest_overall is None or ts_utc > latest_overall:
                    latest_overall = ts_utc

        return {
            "rows_by_ticker": rows_by_ticker,
            "total_rows": total_rows,
            "unique_tickers": len(rows_by_ticker),
            "size_bytes": size_bytes,
            "latest_ts": latest_overall.isoformat() if latest_overall is not None else None,
            "latest_by_ticker": latest_by_ticker,
        }

    def get_stats(self) -> dict[str, object]:
        """Return row counts, unique ticker count, file sizes, and latest timestamps."""
        all_tickers: set[str] = set()
        latest_overall: datetime | None = None
        total_rows = 0
        total_size_bytes = 0
        rows_by_tf: dict[str, int] = {}
        size_by_tf: dict[str, int] = {}
        latest_by_tf: dict[str, str | None] = {}

        with self._connect() as con:
            for tf in (Timeframe.D1, Timeframe.H1, Timeframe.M1):
                path = self.parquet_path(tf)
                if not path.exists():
                    rows_by_tf[tf.value] = 0
                    size_by_tf[tf.value] = 0
                    latest_by_tf[tf.value] = None
                    continue

                size_bytes = path.stat().st_size
                size_by_tf[tf.value] = size_bytes
                total_size_bytes += size_bytes

                lit_path = _sql_literal(path)
                summary = con.execute(
                    f"SELECT COUNT(*), MAX(ts) FROM read_parquet({lit_path})"
                ).fetchone()
                tf_rows = int(summary[0]) if summary and summary[0] is not None else 0
                tf_latest = _ensure_utc(summary[1]) if summary and summary[1] is not None else None
                rows_by_tf[tf.value] = tf_rows
                total_rows += tf_rows
                latest_by_tf[tf.value] = tf_latest.isoformat() if tf_latest is not None else None
                if tf_latest is not None and (latest_overall is None or tf_latest > latest_overall):
                    latest_overall = tf_latest

                ticker_rows = con.execute(
                    f"SELECT DISTINCT ticker FROM read_parquet({lit_path})"
                ).fetchall()
                for trow in ticker_rows:
                    all_tickers.add(str(trow[0]))

        return {
            "market_dir": str(self.market_dir),
            "rows_1d": rows_by_tf[Timeframe.D1.value],
            "rows_1h": rows_by_tf[Timeframe.H1.value],
            "rows_1m": rows_by_tf[Timeframe.M1.value],
            "total_rows": total_rows,
            "unique_tickers": len(all_tickers),
            "size_bytes_1d": size_by_tf[Timeframe.D1.value],
            "size_bytes_1h": size_by_tf[Timeframe.H1.value],
            "size_bytes_1m": size_by_tf[Timeframe.M1.value],
            "total_size_bytes": total_size_bytes,
            "latest_ts_1d": latest_by_tf[Timeframe.D1.value],
            "latest_ts_1h": latest_by_tf[Timeframe.H1.value],
            "latest_ts_1m": latest_by_tf[Timeframe.M1.value],
            "latest_ts": latest_overall.isoformat() if latest_overall is not None else None,
        }
