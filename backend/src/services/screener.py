"""QUIK-style unified Market Screener service across stocks, futures, and bonds."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from src.core.logging import redact_secrets
from src.domain.models import HUNDRED, ZERO, DecimalModel, Timeframe, q2
from src.domain.screener_formula import parse_screener_formula
from src.domain.screener_rules import ScreenerRuleQuery
from src.ml.regimes import RegimeId, classify_ticker_regime

logger = logging.getLogger(__name__)

ScreenerAssetClass = Literal["stock", "futures", "bond"]
_TEN_THOUSAND = Decimal("10000")
_RVOL_HIGH_THRESHOLD = Decimal("1.5")


class ScreenerRow(DecimalModel):
    """Single row in the unified QUIK Market Screener table."""

    ticker: str
    name: str
    asset_class: ScreenerAssetClass
    board: str
    last_price: Decimal | None = None
    change_pct: Decimal | None = None
    turnover_rub: Decimal | None = None
    volume: Decimal | None = None
    spread_bps: int | None = None
    rvol: Decimal | None = None
    vwap_dist_pct: Decimal | None = None
    regime: str | None = None
    orb_signal: str | None = None
    active_news_shock: dict[str, Any] | None = None
    ytm_pct: Decimal | None = None
    price_limit_up: Decimal | None = None
    price_limit_down: Decimal | None = None
    open_interest: int | None = None
    open_interest_delta: int | None = None
    trading_status: str | None = None
    is_discrete_auction: bool | None = None
    dlong: Decimal | None = None
    dshort: Decimal | None = None
    plugin_signals: dict[str, dict[str, Any]] = Field(default_factory=dict)


def _compute_rvol_and_vwap_dist(
    candles: list[Any],
    last_price: Decimal | None,
) -> tuple[Decimal | None, Decimal | None]:
    """Compute relative volume (RVOL) and distance to intraday VWAP (%) in pure Decimal."""
    if not candles:
        return None, None

    volumes = [c.volume for c in candles if getattr(c, "volume", ZERO) > ZERO]
    rvol: Decimal | None = None
    if len(volumes) >= 2:
        latest_vol = volumes[-1]
        history = volumes[-21:-1]
        if history:
            avg_vol = sum(history, ZERO) / Decimal(len(history))
            if avg_vol > ZERO:
                rvol = q2(latest_vol / avg_vol)

    vwap_dist_pct: Decimal | None = None
    if last_price is not None and last_price > ZERO:
        total_pv = ZERO
        total_v = ZERO
        for c in candles[-48:]:
            vol = getattr(c, "volume", ZERO)
            if vol <= ZERO:
                continue
            typical = (c.high + c.low + c.close) / Decimal("3")
            total_pv += typical * vol
            total_v += vol
        if total_v > ZERO:
            vwap = total_pv / total_v
            if vwap > ZERO:
                vwap_dist_pct = q2((last_price - vwap) / vwap * HUNDRED)

    return rvol, vwap_dist_pct


def _classify_regime_simple(candles: list[Any], ticker: str = "MOEX") -> RegimeId | None:
    if len(candles) < 5:
        return None
    # classify_ticker_regime deduplicates by calendar date, so only use it for daily bars.
    if getattr(candles[-1], "timeframe", None) == Timeframe.D1:
        try:
            view = classify_ticker_regime(ticker, candles)
            if view is not None:
                return view.regime
        except Exception:  # noqa: BLE001
            pass
    window = candles[-20:]
    closes = [c.close for c in window]
    first = closes[0]
    last = closes[-1]
    if first <= ZERO:
        return None
    # Pure Decimal range-based volatility check -> high_vol_stress
    bar_ranges_pct: list[Decimal] = []
    for c in window:
        if c.close > ZERO:
            bar_ranges_pct.append((c.high - c.low) / c.close * HUNDRED)
    if bar_ranges_pct:
        avg_range = sum(bar_ranges_pct, ZERO) / Decimal(len(bar_ranges_pct))
        if avg_range >= Decimal("3.5"):
            return "high_vol_stress"
    delta_pct = (last - first) / first * HUNDRED
    if delta_pct >= Decimal("2.0"):
        return "calm_trend_up"
    if delta_pct <= Decimal("-2.0"):
        return "calm_trend_down"
    return "choppy_range"


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class ScreenerService:
    """Aggregates live stocks, FORTS perpetuals, and optional bonds into a sortable table."""

    def __init__(
        self,
        market_hub: Any,
        *,
        market_store: Any | None = None,
        bonds_service: Any | None = None,
        news_radar: Any | None = None,
        plugin_badges_provider: Callable[[list[str]], Any] | None = None,
        is_module_enabled: Callable[[str], bool] | None = None,
        wide_feed: Any | None = None,
    ) -> None:
        self._market_hub = market_hub
        self._market_store = market_store
        self._bonds_service = bonds_service
        self._news_radar = news_radar
        self._plugin_badges_provider = plugin_badges_provider
        self._is_module_enabled = is_module_enabled
        self._wide_feed = wide_feed
        self._rows_cache: tuple[float, bool, list[ScreenerRow], dict[str, int]] | None = None
        self._rows_cache_ttl_sec = 15.0

    def _module_enabled(self, module_id: str) -> bool:
        if self._is_module_enabled is None:
            return True
        try:
            return bool(self._is_module_enabled(module_id))
        except Exception:  # noqa: BLE001
            return True

    def _lookup_news_shock(self, ticker: str) -> dict[str, Any] | None:
        if self._news_radar is None:
            return None
        fn = getattr(self._news_radar, "get_active_shock", None)
        if not callable(fn):
            return None
        try:
            shock = fn(ticker.upper().strip(), window_minutes=30)
        except TypeError:
            try:
                shock = fn(ticker.upper().strip())
            except Exception:  # noqa: BLE001
                return None
        except Exception:  # noqa: BLE001
            return None
        if shock is None:
            return None
        if isinstance(shock, dict):
            return dict(shock)
        if hasattr(shock, "model_dump"):
            return dict(shock.model_dump(mode="json"))
        return {
            "id": getattr(shock, "id", None),
            "title": getattr(shock, "title", None),
            "sentiment": getattr(shock, "sentiment", None),
            "impact_score": getattr(shock, "impact_score", None),
        }

    def _lookup_store_metrics(
        self,
        ticker: str,
        last_price: Decimal | None,
    ) -> tuple[Decimal | None, Decimal | None, str | None]:
        if self._market_store is None:
            return None, None, None
        get_candles = getattr(self._market_store, "get_candles", None)
        if not callable(get_candles):
            return None, None, None
        try:
            candles = list(get_candles(ticker, Timeframe.M5, limit=60))
            if not candles:
                candles = list(get_candles(ticker, Timeframe.H1, limit=60))
            if not candles:
                candles = list(get_candles(ticker, Timeframe.D1, limit=30))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Screener candles skipped for %s: %s", ticker, redact_secrets(str(exc)))
            return None, None, None
        rvol, vwap_dist = _compute_rvol_and_vwap_dist(candles, last_price)
        regime = _classify_regime_simple(candles, ticker)
        return rvol, vwap_dist, regime

    async def _lookup_spread_bps(self, ticker: str, last_price: Decimal | None) -> int | None:
        get_ob = getattr(self._market_hub, "get_orderbook", None)
        if not callable(get_ob) or last_price is None or last_price <= ZERO:
            return None
        try:
            ob = await _maybe_await(get_ob(ticker, depth=3))
        except Exception:  # noqa: BLE001
            return None
        spread_abs = getattr(ob, "spread_abs", None)
        if spread_abs is None or spread_abs < ZERO:
            return None
        bps = (Decimal(str(spread_abs)) / last_price * _TEN_THOUSAND).quantize(Decimal("1"))
        return int(bps)

    async def _fetch_plugin_badges(
        self, tickers: list[str]
    ) -> dict[str, dict[str, dict[str, Any]]]:
        if self._plugin_badges_provider is None or not tickers:
            return {}
        try:
            raw = await _maybe_await(self._plugin_badges_provider(tickers))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Screener plugin badges skipped: %s", redact_secrets(str(exc)))
            return {}
        if not isinstance(raw, dict):
            return {}
        result: dict[str, dict[str, dict[str, Any]]] = {}
        for ticker, badges in raw.items():
            if isinstance(badges, dict):
                result[str(ticker).upper()] = {
                    str(pid): (dict(val) if isinstance(val, dict) else {"value": val})
                    for pid, val in badges.items()
                }
        return result

    def _load_wide_instruments(self) -> list[Any]:
        if self._wide_feed is None:
            return []
        list_inst = getattr(self._wide_feed, "list_instruments", None)
        if not callable(list_inst):
            return []
        try:
            return list(list_inst("all"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Screener wide_feed lookup skipped: %s", redact_secrets(str(exc)))
            return []

    def _lookup_available_tickers(self) -> set[str] | None:
        if self._market_store is None:
            return None
        fn = getattr(self._market_store, "get_available_tickers", None)
        if not callable(fn):
            return None
        try:
            return set(fn())
        except Exception:  # noqa: BLE001
            return None

    def _build_wide_rows_sync(
        self,
        wide_items: list[Any],
        bonds_enabled: bool,
    ) -> tuple[list[ScreenerRow], dict[str, int]]:
        rows: list[ScreenerRow] = []
        available_tickers = self._lookup_available_tickers()
        has_wide_bonds = False
        for item in wide_items:
            item_class = str(getattr(item, "asset_class", "stock")).lower()
            if item_class not in ("stock", "futures", "bond"):
                continue
            if item_class == "bond":
                if not bonds_enabled:
                    continue
                has_wide_bonds = True
            ticker = str(item.ticker).upper()
            last_price: Decimal | None = getattr(item, "last_price", None)
            if item_class == "bond" or (
                available_tickers is not None and ticker not in available_tickers
            ):
                rvol, vwap_dist_pct, regime = None, None, None
            else:
                rvol, vwap_dist_pct, regime = self._lookup_store_metrics(ticker, last_price)
            cls_lit: ScreenerAssetClass = (
                "bond"
                if item_class == "bond"
                else ("futures" if item_class == "futures" else "stock")
            )
            rows.append(
                ScreenerRow(
                    ticker=ticker,
                    name=str(getattr(item, "short_name", None) or item.name),
                    asset_class=cls_lit,
                    board=str(getattr(item, "board", "TQBR")),
                    last_price=last_price,
                    change_pct=getattr(item, "change_pct", None),
                    turnover_rub=getattr(item, "turnover_rub", None),
                    spread_bps=getattr(item, "spread_bps", None),
                    rvol=rvol,
                    vwap_dist_pct=vwap_dist_pct,
                    regime=regime,
                    active_news_shock=self._lookup_news_shock(ticker),
                    ytm_pct=getattr(item, "ytm_pct", None),
                    price_limit_up=getattr(item, "price_limit_up", None),
                    price_limit_down=getattr(item, "price_limit_down", None),
                    open_interest=getattr(item, "open_interest", None),
                    open_interest_delta=getattr(item, "open_interest_delta", None),
                    trading_status=getattr(item, "trading_status", None),
                    is_discrete_auction=getattr(item, "is_discrete_auction", None),
                )
            )

        if not has_wide_bonds and self._bonds_service is not None and bonds_enabled:
            list_bonds = getattr(self._bonds_service, "list_bonds", None)
            if callable(list_bonds):
                try:
                    bonds = list(list_bonds(sort_by="turnover_rub", sort_dir="desc"))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Screener bonds skipped: %s", redact_secrets(str(exc)))
                    bonds = []
                for b in bonds:
                    rows.append(
                        ScreenerRow(
                            ticker=str(b.secid).upper(),
                            name=str(b.short_name or b.name),
                            asset_class="bond",
                            board=str(b.board),
                            last_price=b.dirty_price_rub,
                            change_pct=None,
                            turnover_rub=b.turnover_rub,
                            spread_bps=None,
                            rvol=None,
                            vwap_dist_pct=None,
                            regime=b.bond_type.lower(),
                            active_news_shock=self._lookup_news_shock(str(b.secid).upper()),
                            ytm_pct=b.ytm_pct,
                        )
                    )

        universe_counts = {
            "stocks": sum(1 for r in rows if r.asset_class == "stock"),
            "futures": sum(1 for r in rows if r.asset_class == "futures"),
            "bonds": sum(1 for r in rows if r.asset_class == "bond"),
        }
        return rows, universe_counts

    async def _build_rows(self) -> tuple[list[ScreenerRow], dict[str, int]]:
        bonds_enabled = self._module_enabled("bonds_yield")
        wide_items = self._load_wide_instruments()

        if wide_items:
            now_mono = time.monotonic()
            if (
                self._rows_cache is not None
                and self._rows_cache[1] == bonds_enabled
                and (now_mono - self._rows_cache[0]) < self._rows_cache_ttl_sec
            ):
                return [r.model_copy(deep=False) for r in self._rows_cache[2]], dict(
                    self._rows_cache[3]
                )
            rows, universe_counts = await asyncio.to_thread(
                self._build_wide_rows_sync, wide_items, bonds_enabled
            )
            self._rows_cache = (now_mono, bonds_enabled, rows, universe_counts)
            return [r.model_copy(deep=False) for r in rows], dict(universe_counts)

        rows = []
        get_tickers = getattr(self._market_hub, "get_tickers", None)
        quotes = list(await _maybe_await(get_tickers())) if callable(get_tickers) else []

        for q in quotes:
            q_class = str(getattr(q, "asset_class", "stock")).lower()
            if q_class not in ("stock", "futures"):
                continue
            ticker = str(q.ticker).upper()
            last_price = q.last_price
            vol: Decimal | None = getattr(q, "volume", None)
            lot_size = int(getattr(q, "lot_size", 1) or 1)
            turnover_rub: Decimal | None = None
            if last_price is not None and vol is not None and vol >= ZERO:
                turnover_rub = q2(last_price * vol * Decimal(lot_size))
            rvol, vwap_dist_pct, regime = self._lookup_store_metrics(ticker, last_price)
            spread_bps = await self._lookup_spread_bps(ticker, last_price)
            shock = self._lookup_news_shock(ticker)
            cls_lit: ScreenerAssetClass = "futures" if q_class == "futures" else "stock"

            rows.append(
                ScreenerRow(
                    ticker=ticker,
                    name=str(q.name),
                    asset_class=cls_lit,
                    board=str(getattr(q, "board", "RFUD" if cls_lit == "futures" else "TQBR")),
                    last_price=last_price,
                    change_pct=getattr(q, "change_pct", None),
                    turnover_rub=turnover_rub,
                    volume=vol,
                    spread_bps=spread_bps,
                    rvol=rvol,
                    vwap_dist_pct=vwap_dist_pct,
                    regime=regime,
                    active_news_shock=shock,
                    ytm_pct=None,
                )
            )

        if self._bonds_service is not None and bonds_enabled:
            list_bonds = getattr(self._bonds_service, "list_bonds", None)
            if callable(list_bonds):
                try:
                    bonds = list(list_bonds(sort_by="turnover_rub", sort_dir="desc"))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Screener bonds skipped: %s", redact_secrets(str(exc)))
                    bonds = []
                for b in bonds:
                    rows.append(
                        ScreenerRow(
                            ticker=str(b.secid).upper(),
                            name=str(b.short_name or b.name),
                            asset_class="bond",
                            board=str(b.board),
                            last_price=b.dirty_price_rub,
                            change_pct=None,
                            turnover_rub=b.turnover_rub,
                            spread_bps=None,
                            rvol=None,
                            vwap_dist_pct=None,
                            regime=b.bond_type.lower(),
                            active_news_shock=self._lookup_news_shock(str(b.secid).upper()),
                            ytm_pct=b.ytm_pct,
                        )
                    )

        universe_counts = {
            "stocks": sum(1 for r in rows if r.asset_class == "stock"),
            "futures": sum(1 for r in rows if r.asset_class == "futures"),
            "bonds": sum(1 for r in rows if r.asset_class == "bond"),
        }
        return rows, universe_counts

    def _lookup_orb_signal(self, ticker: str, last_price: Decimal | None) -> str | None:
        """Classify last price vs today's opening range (ORH/ORL) in pure Decimal."""
        if self._market_store is None or last_price is None or last_price <= ZERO:
            return None
        get_candles = getattr(self._market_store, "get_candles", None)
        if not callable(get_candles):
            return None
        try:
            from src.domain.intraday import compute_opening_range

            candles = list(get_candles(ticker, Timeframe.M5, limit=300))
            orh, orl = compute_opening_range(candles) if candles else (None, None)
        except Exception:  # noqa: BLE001
            return None
        if orh is None or orl is None:
            return None
        if last_price > orh:
            return "above"
        if last_price < orl:
            return "below"
        return "inside"

    async def run_rule_query(self, query: ScreenerRuleQuery) -> list[ScreenerRow]:
        """Apply a validated ``ScreenerRuleQuery`` (no eval) to live screener rows."""
        rows, _counts = await self._build_rows()
        if query.asset_class != "all":
            rows = [r for r in rows if r.asset_class == query.asset_class]

        def _spread(r: ScreenerRow) -> Decimal | None:
            return Decimal(r.spread_bps) if r.spread_bps is not None else None

        def _ge(value: Decimal | None, bound: Decimal | None) -> bool:
            return bound is None or (value is not None and value >= bound)

        def _le(value: Decimal | None, bound: Decimal | None) -> bool:
            return bound is None or (value is not None and value <= bound)

        rows = [
            r
            for r in rows
            if _ge(r.rvol, query.min_rvol)
            and _le(r.rvol, query.max_rvol)
            and _ge(_spread(r), query.min_spread_bps)
            and _le(_spread(r), query.max_spread_bps)
            and _ge(r.change_pct, query.min_change_pct)
            and _le(r.change_pct, query.max_change_pct)
            and _ge(r.turnover_rub, query.min_turnover_rub)
        ]
        if query.regimes:
            rows = [r for r in rows if r.regime in query.regimes]
        if query.vwap_position == "above":
            rows = [r for r in rows if r.vwap_dist_pct is not None and r.vwap_dist_pct > ZERO]
        elif query.vwap_position == "below":
            rows = [r for r in rows if r.vwap_dist_pct is not None and r.vwap_dist_pct < ZERO]
        if query.only_news_shock:
            rows = [r for r in rows if r.active_news_shock is not None]
        if query.search and query.search.strip():
            needle = query.search.strip().lower()
            rows = [r for r in rows if needle in r.ticker.lower() or needle in r.name.lower()]
        if query.orb_position is not None:
            kept: list[ScreenerRow] = []
            for r in rows[:300]:
                sig = self._lookup_orb_signal(r.ticker, r.last_price)
                if sig == query.orb_position:
                    r.orb_signal = sig
                    kept.append(r)
            rows = kept

        field = query.sort_by
        reverse = query.sort_dir != "asc"

        def _key(row: ScreenerRow) -> Any:
            return getattr(row, field)

        non_null = [r for r in rows if _key(r) is not None]
        non_null.sort(key=lambda row: (str(row.ticker), str(row.board)))
        non_null.sort(key=_key, reverse=reverse)
        nulls = [r for r in rows if _key(r) is None]
        return (non_null + nulls)[: query.limit]

    async def get_screener_page(
        self,
        *,
        asset_class: str = "all",
        preset: str = "all",
        sort_by: str = "turnover_rub",
        sort_dir: str = "desc",
        search: str | None = None,
        min_turnover_rub: Decimal | None = None,
        filter_expr: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[ScreenerRow], int, dict[str, int]]:
        """Build, filter, sort, and paginate screener rows returning (page, total, counts).

        ``filter_expr`` is an optional safe ``Decimal`` formula evaluated
        server-side BEFORE sorting and pagination so ``total`` stays accurate.
        """
        rows, universe_counts = await self._build_rows()

        # Filters
        norm_class = asset_class.strip().lower()
        if norm_class in ("stock", "futures", "bond"):
            rows = [r for r in rows if r.asset_class == norm_class]

        norm_preset = preset.strip().lower()
        if norm_preset == "rvol_high":
            rows = [r for r in rows if r.rvol is not None and r.rvol > _RVOL_HIGH_THRESHOLD]
        elif norm_preset == "news_shock":
            rows = [r for r in rows if r.active_news_shock is not None]
        elif norm_preset == "futures":
            rows = [r for r in rows if r.asset_class == "futures"]
        elif norm_preset == "bonds":
            rows = [r for r in rows if r.asset_class == "bond"]

        if min_turnover_rub is not None:
            rows = [
                r for r in rows if r.turnover_rub is not None and r.turnover_rub >= min_turnover_rub
            ]

        if search and search.strip():
            needle = search.strip().lower()
            rows = [r for r in rows if needle in r.ticker.lower() or needle in r.name.lower()]

        if filter_expr is not None and filter_expr.strip():
            compiled = parse_screener_formula(filter_expr)
            rows = [r for r in rows if compiled.evaluate(r)]

        # Sort with None values always at the end regardless of direction.
        reverse = sort_dir.strip().lower() != "asc"
        field = sort_by.strip().lower()
        allowed_fields = {
            "ticker",
            "name",
            "asset_class",
            "last_price",
            "change_pct",
            "turnover_rub",
            "spread_bps",
            "rvol",
            "vwap_dist_pct",
            "ytm_pct",
            "open_interest",
            "open_interest_delta",
        }
        if field not in allowed_fields:
            field = "turnover_rub"

        def _val(row: ScreenerRow) -> Any:
            v = getattr(row, field)
            return v.lower() if isinstance(v, str) else v

        non_null = [r for r in rows if _val(r) is not None]
        nulls = [r for r in rows if _val(r) is None]
        non_null.sort(key=lambda row: (str(row.ticker), str(row.board)))
        non_null.sort(key=_val, reverse=reverse)
        ordered = non_null + nulls
        total_count = len(ordered)

        eff_offset = max(0, offset)
        eff_limit = max(1, limit)
        page = ordered[eff_offset : eff_offset + eff_limit]

        badges_map = await self._fetch_plugin_badges([r.ticker for r in page])
        if badges_map:
            for row in page:
                ticker_badges = badges_map.get(row.ticker)
                if ticker_badges:
                    row.plugin_signals = ticker_badges

        return page, total_count, universe_counts

    async def get_screener(
        self,
        *,
        asset_class: str = "all",
        preset: str = "all",
        sort_by: str = "turnover_rub",
        sort_dir: str = "desc",
        search: str | None = None,
        min_turnover_rub: Decimal | None = None,
        filter_expr: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[ScreenerRow]:
        """Build, filter, enrich with plugin badges, and sort the live screener rows."""
        eff_limit = limit if limit is not None else 10_000
        page, _total, _counts = await self.get_screener_page(
            asset_class=asset_class,
            preset=preset,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            min_turnover_rub=min_turnover_rub,
            filter_expr=filter_expr,
            limit=eff_limit,
            offset=offset,
        )
        return page
