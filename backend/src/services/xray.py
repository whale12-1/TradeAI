"""Orchestration service for Account X-Ray, FIFO imports, causal features, and Meta-Model."""

from __future__ import annotations

import json
import logging
import random
import uuid
from bisect import bisect_right
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import delete, desc, select
from sqlalchemy.orm import Session, sessionmaker

from src.db.market_store import MarketStore
from src.db.sqlite import MetaModelRunRecord, PaperTrade, XrayTradeRecord, utc_now
from src.domain.models import HUNDRED, ZERO, Candle, Timeframe, q2, q4
from src.domain.trade_xray import (
    TILT_REENTRY_MINUTES,
    ClosedTrade,
    build_xray_report,
    classify_session_phase,
    fifo_match_executions,
)
from src.domain.universe import DEFAULT_TICKER_META
from src.ml.meta_model import MIN_TRAIN_TRADES, PersonalMetaModel
from src.ml.regimes import compute_regime_history

logger = logging.getLogger(__name__)

MSK_TZ = timezone(timedelta(hours=3))

_FALLBACK_DEMO_PRICES: dict[str, tuple[Decimal, int]] = {
    "SBER": (Decimal("305.50"), 10),
    "LKOH": (Decimal("7120.00"), 1),
    "GAZP": (Decimal("162.40"), 10),
    "T": (Decimal("3240.00"), 1),
    "YDEX": (Decimal("4180.00"), 1),
    "ROSN": (Decimal("542.00"), 1),
    "NVTK": (Decimal("1180.00"), 1),
    "GMKN": (Decimal("124.80"), 10),
    "PLZL": (Decimal("1695.00"), 1),
    "MOEX": (Decimal("212.50"), 10),
}


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _record_to_trade(rec: XrayTradeRecord) -> ClosedTrade:
    try:
        features = json.loads(rec.features_json) if rec.features_json else {}
        if not isinstance(features, dict):
            features = {}
    except ValueError:
        features = {}
    src: Literal["tinvest", "paper", "demo"] = (
        "tinvest" if rec.source == "tinvest" else ("paper" if rec.source == "paper" else "demo")
    )
    side: Literal["LONG", "SHORT"] = "SHORT" if rec.side == "SHORT" else "LONG"
    return ClosedTrade(
        ticker=rec.ticker,
        asset_class=rec.asset_class,
        side=side,
        entry_ts=_to_utc(rec.entry_ts),
        exit_ts=_to_utc(rec.exit_ts),
        entry_price=rec.entry_price,
        exit_price=rec.exit_price,
        lots=rec.lots,
        gross_pnl_rub=rec.gross_pnl_rub,
        commission_rub=rec.commission_rub,
        net_pnl_rub=rec.net_pnl_rub,
        net_pnl_pct=rec.net_pnl_pct,
        hold_minutes=rec.hold_minutes,
        source=src,
        features=features,
    )


def _trade_to_record(trade: ClosedTrade) -> XrayTradeRecord:
    return XrayTradeRecord(
        id=f"xr_{uuid.uuid4().hex}",
        source=trade.source,
        ticker=trade.ticker.upper(),
        asset_class=trade.asset_class,
        side=trade.side,
        entry_ts=_to_utc(trade.entry_ts),
        exit_ts=_to_utc(trade.exit_ts),
        entry_price=trade.entry_price,
        exit_price=trade.exit_price,
        lots=trade.lots,
        gross_pnl_rub=trade.gross_pnl_rub,
        commission_rub=trade.commission_rub,
        net_pnl_rub=trade.net_pnl_rub,
        net_pnl_pct=trade.net_pnl_pct,
        hold_minutes=trade.hold_minutes,
        features_json=json.dumps(trade.features, ensure_ascii=False, default=str),
        created_at=utc_now(),
    )


class XrayService:
    """Coordinates Account X-Ray imports, causal feature enrichment, and Meta-Model runs."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        market_store: MarketStore,
        market_hub: Any,
        meta_model: PersonalMetaModel,
        ml_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._market_store = market_store
        self._market_hub = market_hub
        self._meta_model = meta_model
        self._ml_service = ml_service

    @property
    def meta_model(self) -> PersonalMetaModel:
        return self._meta_model

    def _load_ticker_candles(self, ticker: str, tf: Timeframe, limit: int = 1200) -> list[Candle]:
        try:
            return self._market_store.get_candles(ticker, tf, limit=limit)
        except Exception:  # noqa: BLE001
            return []

    def enrich_trade_features(self, trades: list[ClosedTrade]) -> list[ClosedTrade]:
        """Enrich trades strictly causally (ts <= entry_ts) with market & behavioral features."""
        if not trades:
            return []

        ordered = sorted(trades, key=lambda t: (t.entry_ts, t.exit_ts, t.ticker))
        tickers = sorted({t.ticker.upper() for t in ordered})

        daily_cache: dict[str, tuple[list[datetime], list[Candle], list[str], list[str]]] = {}
        intraday_cache: dict[str, tuple[list[datetime], list[Candle]]] = {}

        for sym in tickers:
            d_bars = self._load_ticker_candles(sym, Timeframe.D1, limit=1500)
            if d_bars:
                d_ts = [_to_utc(c.ts) for c in d_bars]
                try:
                    reg_hist = compute_regime_history(d_bars)
                    reg_dates = [d for d, _ in reg_hist]
                    reg_vals: list[str] = [str(r) for _, r in reg_hist]
                except Exception:  # noqa: BLE001
                    reg_dates, reg_vals = [], []
                daily_cache[sym] = (d_ts, d_bars, reg_dates, reg_vals)

            intra_bars = self._load_ticker_candles(sym, Timeframe.H1, limit=2500)
            if not intra_bars:
                intra_bars = self._load_ticker_candles(sym, Timeframe.M5, limit=2500)
            if intra_bars:
                intraday_cache[sym] = ([_to_utc(c.ts) for c in intra_bars], intra_bars)

        enriched: list[ClosedTrade] = []
        # Behavioral state tracked strictly over previously closed trades.
        closed_history: list[ClosedTrade] = []

        for trade in ordered:
            sym = trade.ticker.upper()
            entry_utc = _to_utc(trade.entry_ts)
            entry_msk = entry_utc.astimezone(MSK_TZ)
            entry_day = entry_msk.date()

            feats = dict(trade.features) if isinstance(trade.features, dict) else {}
            feats["session_phase"] = classify_session_phase(entry_utc)
            feats["hour_msk"] = entry_msk.hour
            feats["weekday"] = entry_msk.weekday()
            feats["asset_class"] = trade.asset_class
            feats["side"] = trade.side

            # Causal daily EMA20 distance & market regime (ts <= entry_utc).
            if sym in daily_cache:
                d_ts, d_bars, reg_dates, reg_vals = daily_cache[sym]
                pos = bisect_right(d_ts, entry_utc) - 1
                if pos >= 0:
                    bar = d_bars[pos]
                    if "ema20_dist_pct" not in feats and bar.ema20 is not None and bar.ema20 > ZERO:
                        feats["ema20_dist_pct"] = round(
                            float((trade.entry_price - bar.ema20) / bar.ema20 * HUNDRED),
                            3,
                        )
                entry_iso = entry_day.isoformat()
                if "market_regime" not in feats and reg_dates:
                    r_pos = bisect_right(reg_dates, entry_iso) - 1
                    if r_pos >= 0:
                        feats["market_regime"] = reg_vals[r_pos]

            # Causal intraday VWAP distance & RVOL (ts <= entry_utc).
            if sym in intraday_cache:
                i_ts, i_bars = intraday_cache[sym]
                i_pos = bisect_right(i_ts, entry_utc) - 1
                if i_pos >= 0:
                    # Causal session VWAP up to entry_utc on same MSK date.
                    if "vwap_dist_pct" not in feats:
                        cum_pv = ZERO
                        cum_v = ZERO
                        for k in range(max(0, i_pos - 48), i_pos + 1):
                            cb = i_bars[k]
                            if _to_utc(cb.ts).astimezone(MSK_TZ).date() != entry_day:
                                continue
                            tp = (cb.high + cb.low + cb.close) / Decimal(3)
                            cum_pv += tp * cb.volume
                            cum_v += cb.volume
                        if cum_v > ZERO:
                            vwap = cum_pv / cum_v
                            feats["vwap_dist_pct"] = round(
                                float((trade.entry_price - vwap) / vwap * HUNDRED),
                                3,
                            )
                    if "rvol_at_entry" not in feats:
                        lookback_vols = sorted(
                            float(i_bars[k].volume)
                            for k in range(max(0, i_pos - 40), i_pos)
                            if i_bars[k].volume > ZERO
                        )
                        cur_vol = float(i_bars[i_pos].volume)
                        if lookback_vols and cur_vol > 0:
                            mid = len(lookback_vols) // 2
                            med_vol = lookback_vols[mid]
                            if med_vol > 0:
                                feats["rvol_at_entry"] = round(
                                    max(0.1, min(6.0, cur_vol / med_vol)),
                                    2,
                                )

            feats.setdefault("rvol_at_entry", 1.0)
            feats.setdefault("vwap_dist_pct", 0.0)
            feats.setdefault("ema20_dist_pct", 0.0)
            feats.setdefault("market_regime", "choppy_range")

            # Behavioral state strictly from trades closed BEFORE this entry_utc.
            prior_closed = [ct for ct in closed_history if _to_utc(ct.exit_ts) <= entry_utc]
            if prior_closed:
                last_closed = prior_closed[-1]
                mins_since = max(
                    0.0,
                    (_to_utc(entry_utc) - _to_utc(last_closed.exit_ts)).total_seconds() / 60.0,
                )
                streak = 0
                for ct in reversed(prior_closed):
                    if ct.net_pnl_rub <= ZERO:
                        streak += 1
                    else:
                        break
                trades_today = sum(
                    1
                    for ct in prior_closed
                    if _to_utc(ct.entry_ts).astimezone(MSK_TZ).date() == entry_day
                )
            else:
                mins_since = 240.0
                streak = 0
                trades_today = 0

            # Compute behavioral tilt features strictly from previously closed trades.
            feats["minutes_since_prev_trade"] = round(min(mins_since, 1440.0), 1)
            feats["prev_losses_streak"] = streak
            feats["trades_today_before"] = trades_today
            denom = max(abs(trade.gross_pnl_rub), Decimal("1"))
            feats["commission_to_gross_ratio"] = round(
                min(5.0, float(trade.commission_rub / denom)),
                3,
            )
            feats["is_tilt_reentry"] = bool(mins_since < TILT_REENTRY_MINUTES and streak >= 1)

            updated = trade.model_copy(update={"features": feats})
            enriched.append(updated)
            closed_history.append(updated)
            closed_history.sort(key=lambda t: (_to_utc(t.exit_ts), _to_utc(t.entry_ts)))

        return enriched

    def _replace_trades(self, trades: list[ClosedTrade]) -> None:
        with self._session_factory() as session:
            session.execute(delete(XrayTradeRecord))
            for trade in trades:
                session.add(_trade_to_record(trade))
            session.commit()

    def _load_all_trades(self) -> list[ClosedTrade]:
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(XrayTradeRecord).order_by(
                        XrayTradeRecord.exit_ts.asc(),
                        XrayTradeRecord.entry_ts.asc(),
                    )
                )
                .scalars()
                .all()
            )
        return [_record_to_trade(r) for r in rows]

    def _load_demo_price_anchors(
        self,
        *,
        now_utc: datetime | None = None,
    ) -> tuple[list[date], dict[str, list[tuple[date, Decimal]]]]:
        """Load real MOEX daily dates & closes from DuckDB for realistic demo trade anchoring."""
        anchors: dict[str, list[tuple[date, Decimal]]] = {}
        common_dates: set[date] | None = None

        for ticker in _FALLBACK_DEMO_PRICES:
            bars = self._load_ticker_candles(ticker, Timeframe.D1, limit=250)
            if len(bars) >= 30:
                pairs = [(_to_utc(b.ts).astimezone(MSK_TZ).date(), b.close) for b in bars]
                anchors[ticker] = pairs
                d_set = {d for d, _ in pairs}
                common_dates = d_set if common_dates is None else (common_dates & d_set)

        if anchors and common_dates and len(common_dates) >= 25:
            return sorted(common_dates)[-90:], anchors

        # Isolated test fallback when DuckDB parquet directory is empty.
        effective_now = (
            now_utc.astimezone(MSK_TZ) if now_utc is not None else datetime.now(tz=MSK_TZ)
        )
        today = effective_now.date()
        synth_dates: list[date] = []
        cursor = today - timedelta(days=1)
        while len(synth_dates) < 60:
            if cursor.weekday() < 5:
                synth_dates.append(cursor)
            cursor -= timedelta(days=1)
        synth_dates.reverse()

        rng = random.Random(20260419)
        for ticker, (base_px, _lot) in _FALLBACK_DEMO_PRICES.items():
            px = float(base_px)
            series: list[tuple[date, Decimal]] = []
            for d in synth_dates:
                px = max(10.0, px * (1.0 + rng.uniform(-0.015, 0.016)))
                series.append((d, q2(Decimal(f"{px:.2f}"))))
            anchors[ticker] = series

        return synth_dates, anchors

    def import_demo_trades(
        self,
        count: int = 180,
        *,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Generate a deterministic, realistic MOEX trade history anchored to DuckDB prices."""
        target_count = min(max(int(count), 40), 500)
        rng = random.Random(20260419)
        trading_days, anchors = self._load_demo_price_anchors(now_utc=now_utc)
        price_lookup: dict[tuple[str, date], Decimal] = {
            (ticker, d): px for ticker, series in anchors.items() for d, px in series
        }
        tickers = list(anchors.keys())
        n_days = len(trading_days)

        # Target proportions: ~30% MAIN_OPEN_90M (edge), ~22% EVENING (leak),
        # ~18% tilt re-entries <15m after loss (leak), ~30% normal midday/close.
        generated: list[ClosedTrade] = []
        last_exit_utc: datetime | None = None
        last_was_loss = False
        last_day: date | None = None

        for idx in range(target_count):
            bucket = idx % 20
            # Chronological progression through real trading days (2–3 trades per day).
            day_idx = min(n_days - 1, int(idx * n_days / target_count))
            day = trading_days[day_idx]
            if last_day != day:
                last_exit_utc = None
                last_was_loss = False
                last_day = day

            ticker = tickers[(idx * 3 + rng.randint(0, 2)) % len(tickers)]
            meta = DEFAULT_TICKER_META.get(ticker)
            lot_size = meta.lot_size if meta else _FALLBACK_DEMO_PRICES[ticker][1]
            asset_class = meta.asset_class if meta else "stock"

            ref_price = price_lookup.get((ticker, day))
            if ref_price is None or ref_price <= ZERO:
                ref_price = _FALLBACK_DEMO_PRICES[ticker][0]

            # Decide trade archetype deliberately so X-Ray & CatBoost learn real structure.
            wants_tilt = (
                last_was_loss and last_exit_utc is not None and (bucket in (3, 7, 11, 15, 19))
            )
            if wants_tilt and last_exit_utc is not None:
                archetype = "tilt"
                gap_min = rng.randint(2, 11)
                entry_utc = last_exit_utc + timedelta(minutes=gap_min)
                entry_msk = entry_utc.astimezone(MSK_TZ)
                if entry_msk.hour >= 23:
                    entry_msk = entry_msk.replace(hour=22, minute=rng.randint(5, 35))
                    entry_utc = entry_msk.astimezone(UTC)
            elif bucket in (0, 1, 4, 8, 12, 16):
                archetype = "edge_open"
                entry_msk = datetime.combine(
                    day,
                    (
                        time(10, rng.randint(2, 55))
                        if bucket % 2 == 0
                        else time(11, rng.randint(0, 25))
                    ),
                    tzinfo=MSK_TZ,
                )
                entry_utc = entry_msk.astimezone(UTC)
                if last_exit_utc is not None and entry_utc <= last_exit_utc + timedelta(minutes=20):
                    entry_utc = last_exit_utc + timedelta(minutes=rng.randint(25, 45))
            elif bucket in (2, 6, 10, 14, 18):
                archetype = "evening_leak"
                entry_msk = datetime.combine(
                    day,
                    time(rng.randint(19, 22), rng.randint(5, 50)),
                    tzinfo=MSK_TZ,
                )
                entry_utc = entry_msk.astimezone(UTC)
                if last_exit_utc is not None and entry_utc <= last_exit_utc + timedelta(minutes=20):
                    entry_utc = last_exit_utc + timedelta(minutes=rng.randint(25, 50))
            else:
                archetype = "normal_mid"
                entry_msk = datetime.combine(
                    day,
                    time(rng.randint(12, 18), rng.randint(5, 48)),
                    tzinfo=MSK_TZ,
                )
                entry_utc = entry_msk.astimezone(UTC)
                if last_exit_utc is not None and entry_utc <= last_exit_utc + timedelta(minutes=20):
                    entry_utc = last_exit_utc + timedelta(minutes=rng.randint(25, 50))

            # Ensure chronological non-overlap within a day.
            if last_exit_utc is not None and entry_utc < last_exit_utc + timedelta(minutes=2):
                entry_utc = last_exit_utc + timedelta(minutes=3)
            # Keep inside trading day before midnight MSK so next day resets cleanly.
            max_entry_msk = datetime.combine(day, time(23, 25), tzinfo=MSK_TZ)
            if entry_utc.astimezone(MSK_TZ) > max_entry_msk:
                entry_utc = max_entry_msk.astimezone(UTC)

            side: Literal["LONG", "SHORT"] = "LONG" if rng.random() < 0.72 else "SHORT"
            if archetype == "edge_open":
                is_win = rng.random() < 0.74
                ret_pct = (
                    Decimal(f"{rng.uniform(0.65, 2.20):.4f}")
                    if is_win
                    else Decimal(f"{-rng.uniform(0.35, 0.90):.4f}")
                )
                hold_min = rng.randint(18, 85)
                rvol_val = round(rng.uniform(1.6, 3.2), 2)
                vwap_dist = round(rng.uniform(-0.35, 0.45), 2)
                comm_rate = Decimal("0.0005")
            elif archetype == "tilt":
                is_win = rng.random() < 0.22
                ret_pct = (
                    Decimal(f"{rng.uniform(0.25, 0.75):.4f}")
                    if is_win
                    else Decimal(f"{-rng.uniform(0.70, 1.95):.4f}")
                )
                hold_min = rng.randint(4, 22)
                rvol_val = round(rng.uniform(0.8, 1.4), 2)
                vwap_dist = round(rng.uniform(1.1, 2.6) * (1 if rng.random() < 0.6 else -1), 2)
                comm_rate = Decimal("0.0006")
            elif archetype == "evening_leak":
                is_win = rng.random() < 0.28
                ret_pct = (
                    Decimal(f"{rng.uniform(0.20, 0.65):.4f}")
                    if is_win
                    else Decimal(f"{-rng.uniform(0.55, 1.65):.4f}")
                )
                hold_min = rng.randint(8, 35)
                rvol_val = round(rng.uniform(0.35, 0.85), 2)
                vwap_dist = round(rng.uniform(0.8, 2.1) * (1 if rng.random() < 0.5 else -1), 2)
                comm_rate = Decimal("0.0008")
            else:
                is_win = rng.random() < 0.52
                ret_pct = (
                    Decimal(f"{rng.uniform(0.40, 1.25):.4f}")
                    if is_win
                    else Decimal(f"{-rng.uniform(0.35, 1.05):.4f}")
                )
                hold_min = rng.randint(25, 120)
                rvol_val = round(rng.uniform(0.9, 1.5), 2)
                vwap_dist = round(rng.uniform(-0.6, 0.7), 2)
                comm_rate = Decimal("0.0005")

            # Position notional ~ 120 000 – 260 000 RUB.
            target_notional = Decimal(str(rng.randint(120_000, 260_000)))
            lot_value = ref_price * Decimal(max(lot_size, 1))
            lots = max(1, int(target_notional / lot_value)) if lot_value > ZERO else 1
            qty = lots * max(lot_size, 1)

            entry_price = q4(
                ref_price * (Decimal("1") + Decimal(f"{rng.uniform(-0.008, 0.008):.4f}"))
            )
            price_mult = Decimal("1") + (ret_pct / HUNDRED)
            exit_price = q4(
                entry_price * (price_mult if side == "LONG" else (Decimal("2") - price_mult))
            )
            if exit_price <= ZERO:
                exit_price = q4(entry_price * Decimal("0.98"))

            if side == "LONG":
                gross_pnl = q2((exit_price - entry_price) * Decimal(qty))
            else:
                gross_pnl = q2((entry_price - exit_price) * Decimal(qty))

            entry_notional = entry_price * Decimal(qty)
            exit_notional = exit_price * Decimal(qty)
            commission = q2((entry_notional + exit_notional) * comm_rate)
            net_pnl = q2(gross_pnl - commission)
            net_pnl_pct = q2(net_pnl / entry_notional * HUNDRED) if entry_notional > ZERO else ZERO
            exit_utc = entry_utc + timedelta(minutes=hold_min)

            generated.append(
                ClosedTrade(
                    ticker=ticker,
                    asset_class=asset_class,
                    side=side,
                    entry_ts=entry_utc,
                    exit_ts=exit_utc,
                    entry_price=entry_price,
                    exit_price=exit_price,
                    lots=lots,
                    gross_pnl_rub=gross_pnl,
                    commission_rub=commission,
                    net_pnl_rub=net_pnl,
                    net_pnl_pct=net_pnl_pct,
                    hold_minutes=hold_min,
                    source="demo",
                    features={
                        "quantity": qty,
                        "lot_size": lot_size,
                        "rvol_at_entry": rvol_val,
                        "vwap_dist_pct": vwap_dist,
                    },
                )
            )

            last_exit_utc = exit_utc
            last_was_loss = net_pnl <= ZERO

        enriched = self.enrich_trade_features(generated)
        self._replace_trades(enriched)
        return self.get_summary()

    def import_paper_trades(self) -> dict[str, Any]:
        """Import and FIFO-match closed trades from SQLite paper_trades."""
        with self._session_factory() as session:
            rows = (
                session.execute(
                    select(PaperTrade).order_by(PaperTrade.executed_at.asc(), PaperTrade.id.asc())
                )
                .scalars()
                .all()
            )

        executions = [
            {
                "ticker": r.ticker,
                "side": r.side.upper(),
                "quantity": r.quantity,
                "price": format(r.price, "f"),
                "commission_rub": format(r.commission_rub, "f"),
                "executed_at": _to_utc(r.executed_at).isoformat(),
            }
            for r in rows
        ]
        closed = fifo_match_executions(executions, source="paper")
        enriched = self.enrich_trade_features(closed)
        self._replace_trades(enriched)
        return self.get_summary()

    async def import_tinvest_trades(self, days: int = 180) -> dict[str, Any]:
        """Import real executed operations strictly read-only from connected T-Invest account."""
        broker = self._market_hub.active_broker
        get_ops = getattr(broker, "get_operations_history", None)
        if get_ops is None:
            raise ValueError(
                "Т-Инвестиции не подключены. Переключите режим на T-Invest Read-Only или Sandbox."
            )
        operations = await get_ops(days=days)
        closed = fifo_match_executions(operations, source="tinvest")
        enriched = self.enrich_trade_features(closed)
        self._replace_trades(enriched)
        return self.get_summary()

    def train_meta_model(self) -> dict[str, Any]:
        """Train personal Meta-Model on stored xray_trades and persist the run record."""
        trades = self._load_all_trades()
        result = self._meta_model.train(trades)

        if result.get("status") == "trained":
            run = MetaModelRunRecord(
                id=f"mm_{uuid.uuid4().hex}",
                engine=str(result["engine"]),
                trades_count=int(result["trades_count"]),
                train_count=int(result["train_count"]),
                val_count=int(result["val_count"]),
                train_time_ms=int(result["train_time_ms"]),
                val_auc=(
                    Decimal(str(result["val_auc"])) if result.get("val_auc") is not None else None
                ),
                val_accuracy=(
                    Decimal(str(result["val_accuracy"]))
                    if result.get("val_accuracy") is not None
                    else None
                ),
                val_precision_top_bucket=(
                    Decimal(str(result["val_precision_top_bucket"]))
                    if result.get("val_precision_top_bucket") is not None
                    else None
                ),
                val_pnl_baseline_rub=Decimal(str(result["val_pnl_baseline_rub"])),
                val_pnl_filtered_rub=Decimal(str(result["val_pnl_filtered_rub"])),
                val_pnl_saved_rub=Decimal(str(result["val_pnl_saved_rub"])),
                model_path=str(result["model_path"]),
                metadata_json=json.dumps(result, ensure_ascii=False, default=str),
                trained_at=utc_now(),
            )
            with self._session_factory() as session:
                session.add(run)
                session.commit()

        summary = self.get_summary()
        return {
            **result,
            **summary,
            "train_result": result,
            "model_status": summary["model_status"],
        }

    def clear_trades(self) -> dict[str, Any]:
        """Remove all stored xray_trades and return empty summary."""
        with self._session_factory() as session:
            session.execute(delete(XrayTradeRecord))
            session.commit()
        return self.get_summary()

    def _get_model_status(self, session: Session) -> dict[str, Any]:
        latest = session.execute(
            select(MetaModelRunRecord).order_by(desc(MetaModelRunRecord.trained_at)).limit(1)
        ).scalar_one_or_none()

        is_trained = self._meta_model.is_trained
        meta = self._meta_model.get_metadata() if is_trained else {}

        if latest is not None:
            return {
                "status": "trained" if is_trained else "not_trained",
                "is_trained": is_trained,
                "engine": latest.engine,
                "min_trades": MIN_TRAIN_TRADES,
                "trades_count": latest.trades_count,
                "train_count": latest.train_count,
                "val_count": latest.val_count,
                "train_time_ms": latest.train_time_ms,
                "val_auc": float(latest.val_auc) if latest.val_auc is not None else None,
                "val_accuracy": (
                    float(latest.val_accuracy) if latest.val_accuracy is not None else None
                ),
                "val_precision_top_bucket": (
                    float(latest.val_precision_top_bucket)
                    if latest.val_precision_top_bucket is not None
                    else None
                ),
                "val_pnl_baseline_rub": format(q2(latest.val_pnl_baseline_rub), "f"),
                "val_pnl_filtered_rub": format(q2(latest.val_pnl_filtered_rub), "f"),
                "val_pnl_saved_rub": format(q2(latest.val_pnl_saved_rub), "f"),
                "model_path": latest.model_path,
                "trained_at": _to_utc(latest.trained_at).isoformat(),
            }

        if is_trained and meta:
            return {
                "status": "trained",
                "is_trained": True,
                "engine": str(meta.get("engine") or self._meta_model.engine),
                "min_trades": MIN_TRAIN_TRADES,
                "trades_count": int(meta.get("trades_count") or 0),
                "train_count": int(meta.get("train_count") or 0),
                "val_count": int(meta.get("val_count") or 0),
                "train_time_ms": int(meta.get("train_time_ms") or 0),
                "val_auc": meta.get("val_auc"),
                "val_accuracy": meta.get("val_accuracy"),
                "val_precision_top_bucket": meta.get("val_precision_top_bucket"),
                "val_pnl_baseline_rub": str(meta.get("val_pnl_baseline_rub") or "0.00"),
                "val_pnl_filtered_rub": str(meta.get("val_pnl_filtered_rub") or "0.00"),
                "val_pnl_saved_rub": str(meta.get("val_pnl_saved_rub") or "0.00"),
                "model_path": str(meta.get("model_path") or ""),
                "trained_at": meta.get("trained_at"),
            }

        return {
            "status": "not_trained",
            "is_trained": False,
            "engine": self._meta_model.engine,
            "min_trades": MIN_TRAIN_TRADES,
            "trades_count": 0,
            "train_count": 0,
            "val_count": 0,
            "train_time_ms": None,
            "val_auc": None,
            "val_accuracy": None,
            "val_precision_top_bucket": None,
            "val_pnl_baseline_rub": "0.00",
            "val_pnl_filtered_rub": "0.00",
            "val_pnl_saved_rub": "0.00",
            "model_path": None,
            "trained_at": None,
        }

    def get_summary(self) -> dict[str, Any]:
        """Return full Account X-Ray report, source counts, and Meta-Model status."""
        trades = self._load_all_trades()
        report = build_xray_report(trades)
        source_counts = {"demo": 0, "paper": 0, "tinvest": 0}
        for t in trades:
            source_counts[t.source] = source_counts.get(t.source, 0) + 1

        with self._session_factory() as session:
            model_status = self._get_model_status(session)

        return {
            **report,
            "has_trades": len(trades) > 0,
            "source_counts": source_counts,
            "model_status": model_status,
        }
