"""Black-Box Recorder service and honest causal Event-Study labeler."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from src.core.logging import redact_secrets
from src.db.blackbox_store import BlackBoxStore
from src.db.market_store import MarketStore
from src.domain.intraday import build_intraday_overlays
from src.domain.microstructure import analyze_microstructure
from src.domain.models import HUNDRED, ZERO, Candle, Timeframe, q4
from src.domain.risk_engine import classify_moex_session
from src.ml.regimes import classify_ticker_regime

logger = logging.getLogger(__name__)

DEFAULT_TRACKED_TICKERS: tuple[str, ...] = (
    "SBER",
    "T",
    "LKOH",
    "GAZP",
    "PLZL",
    "YDEX",
    "IMOEXF",
)
ML_READY_THRESHOLD = 50
_PRE_STALE_MAX = timedelta(hours=24)
_POST_FALLBACK_MAX = timedelta(minutes=60)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_dt_utc(value: Any, *, fallback: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, str):
        raw = value.strip()
        if raw:
            if raw.endswith("Z"):
                raw = f"{raw[:-1]}+00:00"
            return _ensure_utc(datetime.fromisoformat(raw))
    return _ensure_utc(fallback) if fallback is not None else datetime.now(tz=UTC)


def _extract_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_tickers(item: Any) -> list[str]:
    raw_tickers = _extract_field(item, "tickers")
    if isinstance(raw_tickers, list | tuple):
        return [str(t).upper().strip() for t in raw_tickers if str(t).strip()]
    raw_json = _extract_field(item, "tickers_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                return [str(t).upper().strip() for t in parsed if str(t).strip()]
        except json.JSONDecodeError:
            return []
    return []


def _resolve_primary_ticker(tickers: list[str]) -> str:
    """Select primary instrument ticker: first non-MACRO, else IMOEXF, else IMOEX."""
    norm = [t.upper().strip() for t in tickers if t.strip()]
    for ticker in norm:
        if ticker != "MACRO":
            return ticker
    if "IMOEXF" in norm:
        return "IMOEXF"
    if "MACRO" in norm:
        return "IMOEX"
    return norm[0] if norm else "IMOEX"


def _find_bar_at_or_after(
    candles: list[Candle],
    target_ts: datetime,
    max_delay: timedelta,
) -> Candle | None:
    upper = target_ts + max_delay
    for candle in candles:
        c_ts = _ensure_utc(candle.ts)
        if c_ts < target_ts:
            continue
        if c_ts <= upper:
            return candle
        break
    return None


def _compute_return_pct(price_t0: Decimal, target_candle: Candle | None) -> Decimal | None:
    if target_candle is None or price_t0 <= ZERO:
        return None
    return q4((target_candle.close - price_t0) / price_t0 * HUNDRED)


def _format_decimal_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(q4(value), "f")
    return format(q4(Decimal(str(value))), "f")


def _decimal_mean(values: list[Decimal]) -> str | None:
    if not values:
        return None
    total = sum(values, ZERO)
    return format(q4(total / Decimal(len(values))), "f")


class BlackBoxRecorder:
    """Background recorder persisting market snapshots and Event-Study news labels."""

    def __init__(
        self,
        store: BlackBoxStore,
        market_store: MarketStore,
        *,
        market_hub: Any | None = None,
        news_radar: Any | None = None,
        snapshot_interval_sec: float = 60.0,
        enabled: bool = True,
        tracked_tickers: tuple[str, ...] = DEFAULT_TRACKED_TICKERS,
        is_enabled_check: Any | None = None,
    ) -> None:
        self.store = store
        self.market_store = market_store
        self.market_hub = market_hub
        self.news_radar = news_radar
        self.snapshot_interval_sec = max(1.0, float(snapshot_interval_sec))
        self._enabled = bool(enabled)
        self._is_enabled_check = is_enabled_check
        self.tracked_tickers = tuple(t.upper().strip() for t in tracked_tickers if t.strip())
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable periodic black-box recording and return updated stats."""
        self._enabled = bool(enabled)
        return self.get_stats()

    async def start(self) -> None:
        """Start the background recording & labeling loop."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="blackbox-recorder")

    async def stop(self) -> None:
        """Cancel and await the background recording loop cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._task
        self._task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _run_loop(self) -> None:
        tick = 0
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                module_on = (
                    True if self._is_enabled_check is None else bool(self._is_enabled_check())
                )
                if self._enabled and module_on:
                    self.record_market_snapshot()
                    if tick % 5 == 0:
                        self.run_event_study_labeler()
                tick += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("BlackBoxRecorder loop error: %s", redact_secrets(str(exc)))
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.snapshot_interval_sec,
                )
            except TimeoutError:
                continue

    def _get_cached_hub_metrics(
        self,
        ticker: str,
    ) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None, int]:
        """Safely inspect cached quote/orderbook/tape on ``market_hub`` without network I/O."""
        last_price: Decimal | None = None
        spread_bps: Decimal | None = None
        imbalance_ratio: Decimal | None = None
        tape_buy_pressure_pct: Decimal | None = None
        walls_count = 0

        hub = self.market_hub
        if hub is None:
            return last_price, spread_bps, imbalance_ratio, tape_buy_pressure_pct, walls_count

        quote_cache = getattr(hub, "_quote_cache", None)
        if isinstance(quote_cache, dict):
            quote = quote_cache.get(ticker)
            if quote is not None:
                raw_price = _extract_field(quote, "last_price")
                if raw_price is not None:
                    last_price = q4(Decimal(str(raw_price)))

        orderbooks = getattr(hub, "_last_paper_orderbooks", None)
        tapes = getattr(hub, "_last_paper_tapes", None)
        ob = orderbooks.get(ticker) if isinstance(orderbooks, dict) else None
        tape = tapes.get(ticker, []) if isinstance(tapes, dict) else []
        if ob is not None:
            try:
                micro = analyze_microstructure(ob, list(tape))
                spread_bps = micro.spread_bps
                imbalance_ratio = micro.imbalance_ratio
                tape_buy_pressure_pct = micro.tape_buy_pressure_pct
                walls_count = len(micro.walls)
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Microstructure snapshot skipped for %s: %s",
                    ticker,
                    redact_secrets(str(exc)),
                )

        return last_price, spread_bps, imbalance_ratio, tape_buy_pressure_pct, walls_count

    def _get_active_news_shock_score(self, ticker: str, now_utc: datetime) -> int:
        radar = self.news_radar
        if radar is None:
            return 0
        getter = getattr(radar, "get_active_shock", None)
        if not callable(getter):
            return 0
        try:
            shock = getter(ticker, now_utc=now_utc)
        except TypeError:
            try:
                shock = getter(ticker)
            except Exception:  # noqa: BLE001
                return 0
        except Exception:  # noqa: BLE001
            return 0
        if shock is None:
            return 0
        raw_score = _extract_field(shock, "impact_score", 0)
        try:
            return int(raw_score or 0)
        except (TypeError, ValueError):
            return 0

    def record_market_snapshot(
        self,
        *,
        tickers: list[str] | None = None,
        force: bool = False,
        now_utc: datetime | None = None,
    ) -> int:
        """Capture a snapshot for tracked tickers. Skips closed MOEX sessions unless forced."""
        ts_utc = _ensure_utc(now_utc) if now_utc is not None else datetime.now(tz=UTC)
        if not self._enabled and not force:
            return 0

        session = classify_moex_session(ts_utc)
        if not session.is_open and not force:
            return 0

        target_tickers = [
            t.upper().strip()
            for t in (tickers if tickers is not None else list(self.tracked_tickers))
            if t.strip()
        ]
        if not target_tickers:
            return 0

        rows: list[dict[str, Any]] = []
        for ticker in target_tickers:
            (
                last_price,
                spread_bps,
                imbalance_ratio,
                tape_buy_pressure_pct,
                walls_count,
            ) = self._get_cached_hub_metrics(ticker)

            candles_5m = self.market_store.get_candles(ticker, Timeframe.M5, limit=250, end=ts_utc)
            intraday_candles = candles_5m
            intraday_tf = Timeframe.M5
            if not intraday_candles:
                intraday_candles = self.market_store.get_candles(
                    ticker, Timeframe.M1, limit=500, end=ts_utc
                )
                intraday_tf = Timeframe.M1

            d1_candles = self.market_store.get_candles(ticker, Timeframe.D1, limit=180, end=ts_utc)

            rvol: Decimal | None = None
            vwap_dist_pct: Decimal | None = None
            if intraday_candles:
                if last_price is None:
                    last_price = intraday_candles[-1].close
                overlays = build_intraday_overlays(ticker, intraday_tf, intraday_candles)
                rvol = overlays.rvol
                if last_price is not None and overlays.vwap is not None and overlays.vwap > ZERO:
                    vwap_dist_pct = q4((last_price - overlays.vwap) / overlays.vwap * HUNDRED)

            if last_price is None:
                h1_candles = self.market_store.get_candles(
                    ticker, Timeframe.H1, limit=5, end=ts_utc
                )
                if h1_candles:
                    last_price = h1_candles[-1].close
                elif d1_candles:
                    last_price = d1_candles[-1].close

            regime_name = "unknown"
            regime_candles = d1_candles if len(d1_candles) >= 2 else intraday_candles
            if len(regime_candles) >= 2:
                regime_view = classify_ticker_regime(ticker, regime_candles)
                if regime_view is not None:
                    regime_name = regime_view.regime

            shock_score = self._get_active_news_shock_score(ticker, ts_utc)
            rows.append(
                {
                    "ts_utc": ts_utc,
                    "ticker": ticker,
                    "session_phase": session.session,
                    "last_price": last_price,
                    "spread_bps": spread_bps,
                    "imbalance_ratio": imbalance_ratio,
                    "tape_buy_pressure_pct": tape_buy_pressure_pct,
                    "walls_count": walls_count,
                    "rvol": rvol,
                    "vwap_dist_pct": vwap_dist_pct,
                    "regime": regime_name,
                    "active_news_shock_score": shock_score,
                }
            )

        return self.store.append_market_snapshots(rows, now_utc=ts_utc)

    def _resolve_causal_price_t0(self, ticker: str, ts_pub_utc: datetime) -> Decimal | None:
        """Return latest candle close strictly at or before ``ts_pub_utc`` (1m -> 1h -> 1d)."""
        for tf in (Timeframe.M1, Timeframe.H1, Timeframe.D1):
            candles = self.market_store.get_candles(ticker, tf, limit=1, end=ts_pub_utc)
            if candles:
                return candles[-1].close
        return None

    def _build_news_row(
        self, item: Any, *, price_t0: Decimal | None = None
    ) -> dict[str, Any] | None:
        raw_id = _extract_field(item, "id") or _extract_field(item, "news_id")
        news_id = str(raw_id or "").strip()
        if not news_id:
            return None

        ts_pub = _parse_dt_utc(_extract_field(item, "ts_published_utc"))
        ts_recv = _parse_dt_utc(_extract_field(item, "ts_received_utc"), fallback=ts_pub)
        tickers = _extract_tickers(item)
        primary_ticker = _resolve_primary_ticker(tickers)
        resolved_price_t0 = (
            q4(price_t0)
            if price_t0 is not None
            else self._resolve_causal_price_t0(primary_ticker, ts_pub)
        )
        title = redact_secrets(str(_extract_field(item, "title", "") or "").strip())

        return {
            "news_id": news_id,
            "ts_published_utc": ts_pub,
            "ts_received_utc": ts_recv,
            "primary_source": str(_extract_field(item, "primary_source", "") or "").strip(),
            "repost_count": max(1, int(_extract_field(item, "repost_count", 1) or 1)),
            "tickers_json": json.dumps(tickers, ensure_ascii=False),
            "primary_ticker": primary_ticker,
            "category": str(_extract_field(item, "category", "other") or "other").strip(),
            "sentiment": str(_extract_field(item, "sentiment", "neutral") or "neutral").strip(),
            "impact_score": int(_extract_field(item, "impact_score", 0) or 0),
            "shock_level": str(_extract_field(item, "shock_level", "LOW") or "LOW").upper().strip(),
            "price_t0": resolved_price_t0,
            "ret_5m_pct": None,
            "ret_15m_pct": None,
            "ret_60m_pct": None,
            "vol_spike_15m": None,
            "labeled_status": "PENDING",
            "labeled_at_utc": None,
            "title": title,
        }

    def record_news_event(
        self,
        item: Any,
        *,
        price_t0: Decimal | None = None,
        now_utc: datetime | None = None,
    ) -> bool:
        """Record a single news event into ``news_events_labeled.parquet``."""
        row = self._build_news_row(item, price_t0=price_t0)
        if row is None:
            return False
        self.store.upsert_news_events([row], now_utc=now_utc)
        return True

    def record_news_events_batch(
        self,
        items: list[Any],
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """Record multiple news events in a single atomic Parquet upsert."""
        rows: list[dict[str, Any]] = []
        for item in items:
            row = self._build_news_row(item)
            if row is not None:
                rows.append(row)
        if not rows:
            return 0
        return self.store.upsert_news_events(rows, now_utc=now_utc)

    def _compute_event_study_for_row(
        self,
        row: dict[str, Any],
    ) -> tuple[
        Decimal | None,
        Decimal | None,
        Decimal | None,
        Decimal | None,
        Decimal | None,
        bool,
    ]:
        """Compute causal (price_t0, ret_5m, ret_15m, ret_60m, vol_spike_15m, is_labeled)."""
        ticker = str(row["primary_ticker"]).upper().strip()
        ts_pub = _ensure_utc(row["ts_published_utc"])

        tf_specs: tuple[tuple[Timeframe, timedelta, timedelta, int], ...] = (
            (Timeframe.M1, timedelta(hours=24), timedelta(minutes=95), 2500),
            (Timeframe.M5, timedelta(hours=24), timedelta(minutes=95), 1000),
            (Timeframe.H1, timedelta(days=7), timedelta(hours=6), 500),
        )

        for tf, lookback, lookahead, limit in tf_specs:
            candles = self.market_store.get_candles(
                ticker,
                tf,
                limit=limit,
                start=ts_pub - lookback,
                end=ts_pub + lookahead,
            )
            if not candles:
                continue

            pre_bars = [c for c in candles if _ensure_utc(c.ts) <= ts_pub]
            price_t0: Decimal | None = None
            window_start: datetime | None = None

            if pre_bars:
                anchor_bar = pre_bars[-1]
                if ts_pub - _ensure_utc(anchor_bar.ts) <= _PRE_STALE_MAX:
                    price_t0 = anchor_bar.close
                    window_start = ts_pub
            if price_t0 is None:
                fallback_bar = _find_bar_at_or_after(candles, ts_pub, _POST_FALLBACK_MAX)
                if fallback_bar is not None:
                    price_t0 = fallback_bar.close
                    window_start = _ensure_utc(fallback_bar.ts)

            if price_t0 is None or window_start is None or price_t0 <= ZERO:
                continue

            ret_5m_pct: Decimal | None = None
            ret_15m_pct: Decimal | None = None
            ret_60m_pct: Decimal | None = None
            vol_spike_15m: Decimal | None = None

            if tf == Timeframe.M1:
                bar_5m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=5), timedelta(minutes=10)
                )
                bar_15m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=15), timedelta(minutes=15)
                )
                bar_60m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=60), timedelta(minutes=30)
                )
                ret_5m_pct = _compute_return_pct(price_t0, bar_5m)
                ret_15m_pct = _compute_return_pct(price_t0, bar_15m)
                ret_60m_pct = _compute_return_pct(price_t0, bar_60m)
            elif tf == Timeframe.M5:
                bar_5m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=5), timedelta(minutes=15)
                )
                bar_15m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=15), timedelta(minutes=20)
                )
                bar_60m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=60), timedelta(minutes=30)
                )
                ret_5m_pct = _compute_return_pct(price_t0, bar_5m)
                ret_15m_pct = _compute_return_pct(price_t0, bar_15m)
                ret_60m_pct = _compute_return_pct(price_t0, bar_60m)
            else:
                bar_60m = _find_bar_at_or_after(
                    candles, window_start + timedelta(minutes=60), timedelta(minutes=90)
                )
                ret_60m_pct = _compute_return_pct(price_t0, bar_60m)

            if tf in (Timeframe.M1, Timeframe.M5):
                prior_bars = [c for c in candles if _ensure_utc(c.ts) < window_start]
                post_end = window_start + timedelta(minutes=15)
                post_bars = [c for c in candles if window_start <= _ensure_utc(c.ts) < post_end]
                if prior_bars and post_bars:
                    prior_vol = sum((c.volume for c in prior_bars), ZERO)
                    post_vol = sum((c.volume for c in post_bars), ZERO)
                    avg_prior_bar = prior_vol / Decimal(len(prior_bars))
                    avg_post_bar = post_vol / Decimal(len(post_bars))
                    if avg_prior_bar > ZERO:
                        vol_spike_15m = q4(avg_post_bar / avg_prior_bar)

            is_labeled = (ret_15m_pct is not None) or (ret_60m_pct is not None)
            if is_labeled or ret_5m_pct is not None:
                return (
                    q4(price_t0),
                    ret_5m_pct,
                    ret_15m_pct,
                    ret_60m_pct,
                    vol_spike_15m,
                    is_labeled,
                )

        existing_t0 = row.get("price_t0")
        return (existing_t0, None, None, None, None, False)

    def run_event_study_labeler(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        """Label PENDING news events with causal T+5m / T+15m / T+60m returns and volume spikes."""
        ref_now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(tz=UTC)
        pending = self.store.list_news_events(status="PENDING", limit=50_000)
        if not pending:
            return {"checked": 0, "labeled": 0, "still_pending": 0}

        updates: list[dict[str, Any]] = []
        labeled_count = 0

        for row in pending:
            (
                price_t0,
                ret_5m_pct,
                ret_15m_pct,
                ret_60m_pct,
                vol_spike_15m,
                is_labeled,
            ) = self._compute_event_study_for_row(row)

            has_change = (
                is_labeled
                or (price_t0 is not None and row.get("price_t0") is None)
                or (ret_5m_pct is not None and row.get("ret_5m_pct") is None)
                or (ret_15m_pct is not None and row.get("ret_15m_pct") is None)
                or (ret_60m_pct is not None and row.get("ret_60m_pct") is None)
                or (vol_spike_15m is not None and row.get("vol_spike_15m") is None)
            )
            if not has_change:
                continue

            updated = dict(row)
            updated["price_t0"] = price_t0 if price_t0 is not None else row.get("price_t0")
            updated["ret_5m_pct"] = ret_5m_pct
            updated["ret_15m_pct"] = ret_15m_pct
            updated["ret_60m_pct"] = ret_60m_pct
            updated["vol_spike_15m"] = vol_spike_15m
            if is_labeled:
                updated["labeled_status"] = "LABELED"
                updated["labeled_at_utc"] = ref_now
                labeled_count += 1
            else:
                updated["labeled_status"] = "PENDING"
                updated["labeled_at_utc"] = None
            updates.append(updated)

        if updates:
            self.store.upsert_news_events(updates, now_utc=ref_now)

        return {
            "checked": len(pending),
            "labeled": labeled_count,
            "still_pending": len(pending) - labeled_count,
        }

    def get_labels_map(self) -> dict[str, dict[str, Any]]:
        """Return JSON-safe Event-Study labels keyed by ``news_id``."""
        rows = self.store.list_news_events(limit=50_000)
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            result[str(row["news_id"])] = {
                "price_t0": _format_decimal_str(row.get("price_t0")),
                "ret_5m_pct": _format_decimal_str(row.get("ret_5m_pct")),
                "ret_15m_pct": _format_decimal_str(row.get("ret_15m_pct")),
                "ret_60m_pct": _format_decimal_str(row.get("ret_60m_pct")),
                "vol_spike_15m": _format_decimal_str(row.get("vol_spike_15m")),
                "labeled_status": str(row.get("labeled_status", "PENDING")),
            }
        return result

    def get_stats(self) -> dict[str, Any]:
        """Return black-box counts, disk usage, ML readiness, and per-category Event-Study stats."""
        counts = self.store.get_counts()
        disk = self.store.get_disk_usage()
        latest = self.store.get_latest_timestamps()
        all_news = self.store.list_news_events(limit=50_000)

        by_cat: dict[str, dict[str, Any]] = {}
        for row in all_news:
            cat = str(row.get("category") or "other")
            bucket = by_cat.setdefault(
                cat,
                {
                    "category": cat,
                    "count": 0,
                    "labeled_count": 0,
                    "r5": [],
                    "r15": [],
                    "r60": [],
                },
            )
            bucket["count"] += 1
            if row.get("labeled_status") == "LABELED":
                bucket["labeled_count"] += 1
            if isinstance(row.get("ret_5m_pct"), Decimal):
                bucket["r5"].append(row["ret_5m_pct"])
            if isinstance(row.get("ret_15m_pct"), Decimal):
                bucket["r15"].append(row["ret_15m_pct"])
            if isinstance(row.get("ret_60m_pct"), Decimal):
                bucket["r60"].append(row["ret_60m_pct"])

        category_summary = [
            {
                "category": b["category"],
                "count": b["count"],
                "labeled_count": b["labeled_count"],
                "avg_ret_5m_pct": _decimal_mean(b["r5"]),
                "avg_ret_15m_pct": _decimal_mean(b["r15"]),
                "avg_ret_60m_pct": _decimal_mean(b["r60"]),
            }
            for b in sorted(by_cat.values(), key=lambda x: (-x["count"], x["category"]))
        ]

        labeled_count = counts["labeled_count"]
        ml_ready = labeled_count >= ML_READY_THRESHOLD
        if ml_ready:
            readiness_note = (
                f"Накоплено {labeled_count} размеченных событий — достаточно для базового "
                "Event-Study анализа и ML-обучения."
            )
        else:
            readiness_note = (
                f"Накоплено {labeled_count} из {ML_READY_THRESHOLD} размеченных событий "
                f"(для обучения ML нужно минимум {ML_READY_THRESHOLD})."
            )

        return {
            "enabled": self._enabled,
            "market_snapshots_count": counts["market_snapshots_count"],
            "news_events_count": counts["news_events_count"],
            "labeled_count": labeled_count,
            "pending_count": counts["pending_count"],
            "disk_bytes": disk["disk_bytes"],
            "disk_kb": disk["disk_kb"],
            "disk_mb": disk["disk_mb"],
            "max_days": self.store.max_days,
            "max_mb": self.store.max_mb,
            "ml_ready": ml_ready,
            "ml_readiness_note_ru": readiness_note,
            "category_summary": category_summary,
            "last_snapshot_at": latest["last_snapshot_at"],
            "last_labeled_at": latest["last_labeled_at"],
        }

    def export_training_parquet(self, out_path: Path | None = None) -> Path:
        """Export labeled news events Parquet for offline Event-Study / ML training."""
        target = (
            out_path
            if out_path is not None
            else self.store.blackbox_dir / "exports" / "training_news_events.parquet"
        )
        return self.store.export_training_parquet(target)
