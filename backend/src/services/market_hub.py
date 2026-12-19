"""Application orchestration service for market data, brokers, risk, and WS ticks."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.brokers.base import (
    BrokerAdapter,
    BrokerAuthError,
    BrokerConnectionInfo,
    BrokerError,
    ReadOnlyBrokerError,
)
from src.brokers.paper import (
    DEFAULT_PAPER_ACCOUNT_ID,
    DEFAULT_PAPER_ACCOUNT_NAME,
    FALLBACK_PRICES,
    PaperBrokerAdapter,
    build_simulated_orderbook,
)
from src.brokers.tinvest import TInvestAdapter
from src.core.config import Settings
from src.core.logging import mask_token, redact_secrets
from src.core.vault import TokenVault, vault_key_for_mode
from src.db.market_store import MarketStore
from src.db.sqlite import BrokerProfile, RiskSetting, utc_now
from src.domain.models import (
    ZERO,
    BrokerMode,
    Candle,
    Orderbook,
    PortfolioSummary,
    Quote,
    Timeframe,
    compute_change,
    q2,
)
from src.domain.universe import ALL_UNIVERSE_TICKERS, DEFAULT_TICKER_META
from src.market_data.moex import MoexIssClient

logger = logging.getLogger(__name__)

_MODE_LABELS: dict[BrokerMode, str] = {
    BrokerMode.PAPER: "Paper (виртуальный счёт)",
    BrokerMode.TINVEST_SANDBOX: "T-Invest Sandbox",
    BrokerMode.TINVEST_READONLY: "T-Invest Read-Only",
}

_MICRO_TICK_OFFSETS_BPS: tuple[Decimal, ...] = (
    Decimal("0"),
    Decimal("2"),
    Decimal("-1"),
    Decimal("3"),
    Decimal("1"),
    Decimal("-2"),
    Decimal("4"),
    Decimal("0"),
    Decimal("-3"),
    Decimal("1"),
)
_TEN_THOUSAND = Decimal("10000")
_LIVE_QUOTE_TTL_SEC = 15.0


class MarketHub:
    """Central runtime coordinator for quotes, candles, broker adapters, and kill-switch."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        market_store: MarketStore,
        moex_client: MoexIssClient,
        vault: TokenVault,
        tinvest_transport: httpx.AsyncBaseTransport | None = None,
        allow_live_moex: bool = True,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._market_store = market_store
        self._moex_client = moex_client
        self._vault = vault
        self._tinvest_transport = tinvest_transport
        self._allow_live_moex = allow_live_moex

        self._paper = PaperBrokerAdapter(session_factory, market_store)
        self._tinvest_adapters: dict[BrokerMode, TInvestAdapter] = {}
        self._active_mode: BrokerMode = BrokerMode.PAPER
        self._last_cancelled_count: int = 0
        self._last_risk_notice: str | None = None

        self._quote_cache: dict[str, Quote] = {}
        self._quote_source: str = "simulated"
        self._last_live_fetch_monotonic: float = 0.0
        self._tick_seq: int = 0

        self._bootstrap_state()

    @property
    def active_mode(self) -> BrokerMode:
        return self._active_mode

    @property
    def market_store(self) -> MarketStore:
        return self._market_store

    @property
    def paper_broker(self) -> PaperBrokerAdapter:
        return self._paper

    @property
    def active_broker(self) -> BrokerAdapter:
        if self._active_mode == BrokerMode.PAPER:
            return self._paper
        adapter = self._tinvest_adapters.get(self._active_mode)
        if adapter is not None:
            return adapter
        token = self._vault.get_token(vault_key_for_mode(self._active_mode))
        if not token:
            logger.warning(
                "No token in vault for %s; falling back to paper mode.",
                self._active_mode.value,
            )
            self._active_mode = BrokerMode.PAPER
            return self._paper
        profile_acc_id, profile_label = self._get_profile_account(self._active_mode)
        adapter = TInvestAdapter(
            mode=self._active_mode,
            token=token,
            account_id=profile_acc_id,
            account_name=profile_label,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
        )
        self._tinvest_adapters[self._active_mode] = adapter
        return adapter

    def _bootstrap_state(self) -> None:
        now = utc_now()
        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            if risk is None:
                session.add(
                    RiskSetting(
                        trading_halted=False,
                        max_position_pct=Decimal("25.00"),
                        max_daily_loss_rub=Decimal("50000.00"),
                        updated_at=now,
                        reason=None,
                    )
                )

            existing_profiles = {
                p.mode: p for p in session.execute(select(BrokerProfile)).scalars().all()
            }
            for mode in BrokerMode:
                if mode.value not in existing_profiles:
                    profile = BrokerProfile(
                        mode=mode.value,
                        label=_MODE_LABELS[mode],
                        account_id=(DEFAULT_PAPER_ACCOUNT_ID if mode == BrokerMode.PAPER else None),
                        token_ref=(None if mode == BrokerMode.PAPER else vault_key_for_mode(mode)),
                        is_active=(mode == BrokerMode.PAPER),
                        verified_at=now if mode == BrokerMode.PAPER else None,
                        updated_at=now,
                    )
                    session.add(profile)
                    existing_profiles[mode.value] = profile

            active_profile = next(
                (p for p in existing_profiles.values() if p.is_active),
                existing_profiles[BrokerMode.PAPER.value],
            )
            try:
                candidate_mode = BrokerMode(active_profile.mode)
            except ValueError:
                candidate_mode = BrokerMode.PAPER

            if candidate_mode != BrokerMode.PAPER and not self._vault.has_token(
                vault_key_for_mode(candidate_mode)
            ):
                candidate_mode = BrokerMode.PAPER
                for p in existing_profiles.values():
                    p.is_active = p.mode == BrokerMode.PAPER.value
                    p.updated_at = now

            self._active_mode = candidate_mode
            session.commit()

    def _get_profile_account(self, mode: BrokerMode) -> tuple[str | None, str | None]:
        with self._session_factory() as session:
            profile = session.execute(
                select(BrokerProfile).where(BrokerProfile.mode == mode.value)
            ).scalar_one_or_none()
            if profile is None:
                return None, None
            return profile.account_id, profile.label

    def get_market_stats(self) -> dict[str, object]:
        return self._market_store.get_stats()

    def is_trading_halted(self) -> bool:
        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            return bool(risk.trading_halted) if risk is not None else False

    def _build_fallback_quotes(self) -> dict[str, Quote]:
        now = datetime.now(tz=UTC)
        quotes: dict[str, Quote] = {}
        for sym in ALL_UNIVERSE_TICKERS:
            meta = DEFAULT_TICKER_META[sym]
            price = FALLBACK_PRICES.get(sym, Decimal("100.00"))
            change_abs, change_pct = compute_change(price, price)
            quotes[sym] = Quote(
                ticker=sym,
                name=meta.name,
                sector=meta.sector,
                lot_size=meta.lot_size,
                last_price=price,
                prev_close=price,
                change_abs=change_abs,
                change_pct=change_pct,
                volume=ZERO,
                updated_at=now,
                is_index=meta.is_index,
            )
        return quotes

    async def refresh_quotes(self, *, force_live: bool = False) -> tuple[list[Quote], str]:
        """Return ordered universe quotes from MOEX live, DuckDB store, or fallback."""
        now_mono = time.monotonic()
        if not self._quote_cache:
            store_quotes = self._market_store.get_latest_quotes_from_store(
                list(ALL_UNIVERSE_TICKERS)
            )
            if store_quotes:
                merged = self._build_fallback_quotes()
                merged.update(store_quotes)
                self._quote_cache = merged
                self._quote_source = "moex_replay"
            else:
                self._quote_cache = self._build_fallback_quotes()
                self._quote_source = "simulated"

        should_fetch_live = self._allow_live_moex and (
            force_live or (now_mono - self._last_live_fetch_monotonic) >= _LIVE_QUOTE_TTL_SEC
        )
        if should_fetch_live:
            self._last_live_fetch_monotonic = now_mono
            try:
                live = await self._moex_client.fetch_live_quotes(list(ALL_UNIVERSE_TICKERS))
                has_prices = any(q.last_price is not None for q in live.values())
                if live and has_prices:
                    merged = dict(self._quote_cache)
                    for sym, quote in live.items():
                        if quote.last_price is not None:
                            merged[sym] = quote
                    self._quote_cache = merged
                    self._quote_source = "moex_live"
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "MOEX live quote fetch unavailable (%s); using %s",
                    redact_secrets(type(exc).__name__),
                    self._quote_source,
                )

        ordered = [
            self._quote_cache[sym] for sym in ALL_UNIVERSE_TICKERS if sym in self._quote_cache
        ]
        return ordered, self._quote_source

    async def get_tickers(self) -> list[Quote]:
        quotes, _ = await self.refresh_quotes()
        return quotes

    def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        limit: int = 500,
    ) -> list[Candle]:
        clamped_limit = min(max(limit, 1), 2000)
        return self._market_store.get_candles(
            ticker.upper().strip(),
            timeframe,
            limit=clamped_limit,
        )

    async def get_orderbook(self, ticker: str, depth: int = 10) -> Orderbook:
        symbol = ticker.upper().strip()
        broker = self.active_broker
        if broker.mode != BrokerMode.PAPER:
            try:
                return await broker.get_orderbook(symbol, depth=depth)
            except (BrokerError, BrokerAuthError) as exc:
                logger.warning(
                    "T-Invest orderbook unavailable for %s (%s); falling back to replay.",
                    symbol,
                    redact_secrets(str(exc)),
                )
        quotes, source = await self.refresh_quotes()
        quote_map = {q.ticker: q for q in quotes}
        quote = quote_map.get(symbol)
        mid_price = (
            quote.last_price
            if quote is not None and quote.last_price is not None and quote.last_price > ZERO
            else FALLBACK_PRICES.get(symbol, Decimal("100.00"))
        )
        meta = DEFAULT_TICKER_META.get(symbol)
        return build_simulated_orderbook(
            symbol,
            mid_price,
            depth=depth,
            lot_size=meta.lot_size if meta else 1,
            step_seed=self._tick_seq,
            source=source,
        )

    async def get_portfolio(self) -> PortfolioSummary:
        halted = self.is_trading_halted()
        broker = self.active_broker
        summary = await broker.get_portfolio()
        summary.trading_halted = halted
        return summary

    def get_broker_status(self) -> dict[str, Any]:
        with self._session_factory() as session:
            profiles = {p.mode: p for p in session.execute(select(BrokerProfile)).scalars().all()}

        connections: list[BrokerConnectionInfo] = []
        tinvest_info: BrokerConnectionInfo | None = None
        for mode in BrokerMode:
            profile = profiles.get(mode.value)
            if mode == BrokerMode.PAPER:
                connections.append(
                    BrokerConnectionInfo(
                        mode=mode,
                        connected=True,
                        account_id=(profile.account_id if profile else DEFAULT_PAPER_ACCOUNT_ID),
                        account_name=(DEFAULT_PAPER_ACCOUNT_NAME),
                        token_masked="не требуется",
                        is_sandbox=True,
                        verified_at=profile.verified_at if profile else None,
                        message="Локальный виртуальный счёт с комиссией 0,05%.",
                    )
                )
                continue

            vault_key = vault_key_for_mode(mode)
            token = self._vault.get_token(vault_key)
            connected = token is not None
            info = BrokerConnectionInfo(
                mode=mode,
                connected=connected,
                account_id=profile.account_id if profile else None,
                account_name=profile.label if profile else _MODE_LABELS[mode],
                token_masked=mask_token(token),
                is_sandbox=(mode == BrokerMode.TINVEST_SANDBOX),
                verified_at=profile.verified_at if profile and connected else None,
                message=(
                    "Токен сохранён в защищённом хранилище ОС (DPAPI)."
                    if connected
                    else "Токен не подключён."
                ),
            )
            connections.append(info)
            if connected and (mode == self._active_mode or tinvest_info is None):
                tinvest_info = info

        return {
            "mode": self._active_mode.value,
            "available_modes": [m.value for m in BrokerMode],
            "trading_halted": self.is_trading_halted(),
            "connections": [c.model_dump(mode="json") for c in connections],
            "tinvest": tinvest_info.model_dump(mode="json") if tinvest_info else None,
        }

    async def connect_tinvest(
        self,
        token: str,
        preferred_mode: BrokerMode | None = None,
    ) -> BrokerConnectionInfo:
        if preferred_mode == BrokerMode.PAPER:
            raise BrokerError("Для режима Paper токен Т-Инвестиций не требуется.")

        info = await TInvestAdapter.verify_and_detect(
            token,
            preferred_mode=preferred_mode,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
        )
        vault_key = vault_key_for_mode(info.mode)
        self._vault.set_token(vault_key, token.strip())

        now = utc_now()
        with self._session_factory() as session:
            profiles = session.execute(select(BrokerProfile)).scalars().all()
            found = False
            for profile in profiles:
                if profile.mode == info.mode.value:
                    profile.account_id = info.account_id
                    profile.label = info.account_name or _MODE_LABELS[info.mode]
                    profile.token_ref = vault_key
                    profile.verified_at = info.verified_at or now
                    profile.is_active = True
                    profile.updated_at = now
                    found = True
                else:
                    profile.is_active = False
                    profile.updated_at = now
            if not found:
                session.add(
                    BrokerProfile(
                        mode=info.mode.value,
                        label=info.account_name or _MODE_LABELS[info.mode],
                        account_id=info.account_id,
                        token_ref=vault_key,
                        is_active=True,
                        verified_at=info.verified_at or now,
                        updated_at=now,
                    )
                )
            session.commit()

        self._tinvest_adapters[info.mode] = TInvestAdapter(
            mode=info.mode,
            token=token.strip(),
            account_id=info.account_id,
            account_name=info.account_name,
            sandbox_url=self._settings.tinvest_sandbox_url,
            prod_url=self._settings.tinvest_prod_url,
            transport=self._tinvest_transport,
        )
        self._active_mode = info.mode
        logger.info("Connected T-Invest mode=%s masked=%s", info.mode.value, info.token_masked)
        return info

    def switch_mode(self, mode: BrokerMode) -> dict[str, Any]:
        if mode != BrokerMode.PAPER:
            token = self._vault.get_token(vault_key_for_mode(mode))
            if not token:
                raise BrokerAuthError(
                    "Сначала подключите токен Т-Инвестиций для выбранного режима."
                )
            profile_acc_id, profile_label = self._get_profile_account(mode)
            self._tinvest_adapters[mode] = TInvestAdapter(
                mode=mode,
                token=token,
                account_id=profile_acc_id,
                account_name=profile_label,
                sandbox_url=self._settings.tinvest_sandbox_url,
                prod_url=self._settings.tinvest_prod_url,
                transport=self._tinvest_transport,
            )

        now = utc_now()
        with self._session_factory() as session:
            for profile in session.execute(select(BrokerProfile)).scalars().all():
                profile.is_active = profile.mode == mode.value
                profile.updated_at = now
            session.commit()

        self._active_mode = mode
        return self.get_broker_status()

    def get_risk_status(self) -> dict[str, Any]:
        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            if risk is None:
                now = utc_now()
                risk = RiskSetting(
                    trading_halted=False,
                    max_position_pct=Decimal("25.00"),
                    max_daily_loss_rub=Decimal("50000.00"),
                    updated_at=now,
                    reason=None,
                )
                session.add(risk)
                session.commit()
                session.refresh(risk)
            return {
                "trading_halted": risk.trading_halted,
                "reason": risk.reason,
                "max_position_pct": format(risk.max_position_pct, "f"),
                "max_daily_loss_rub": format(risk.max_daily_loss_rub, "f"),
                "cancelled_orders_count": self._last_cancelled_count,
                "notice": self._last_risk_notice,
                "updated_at": risk.updated_at.isoformat(),
            }

    async def set_kill_switch(self, active: bool, reason: str | None = None) -> dict[str, Any]:
        cancelled = 0
        notice: str | None = None
        if active:
            try:
                cancelled = await self.active_broker.cancel_all_orders()
                notice = f"Отменено активных заявок: {cancelled}."
            except ReadOnlyBrokerError:
                cancelled = 0
                notice = (
                    "Торговля остановлена локально. "
                    "В режиме T-Invest Read-Only отмена заявок физически заблокирована."
                )
            except (BrokerError, BrokerAuthError) as exc:
                cancelled = 0
                notice = (
                    "Торговля остановлена локально, но отмена заявок у брокера "
                    f"завершилась ошибкой: {redact_secrets(str(exc))}"
                )
        else:
            notice = "Блокировка торговли снята пользователем."

        now = utc_now()
        clean_reason = reason.strip() if reason else None
        if active and not clean_reason:
            clean_reason = "Экстренная остановка (Kill Switch)"
        if not active:
            clean_reason = None

        with self._session_factory() as session:
            risk = (
                session.execute(select(RiskSetting).order_by(RiskSetting.id.asc()))
                .scalars()
                .first()
            )
            if risk is None:
                risk = RiskSetting(
                    trading_halted=active,
                    max_position_pct=Decimal("25.00"),
                    max_daily_loss_rub=Decimal("50000.00"),
                    updated_at=now,
                    reason=clean_reason,
                )
                session.add(risk)
            else:
                risk.trading_halted = active
                risk.reason = clean_reason
                risk.updated_at = now
            session.commit()

        self._last_cancelled_count = cancelled
        self._last_risk_notice = notice
        return self.get_risk_status()

    async def reset_paper_account(self) -> PortfolioSummary:
        summary = await self._paper.reset_account()
        summary.trading_halted = self.is_trading_halted()
        return summary

    def _apply_micro_ticks(self, base_quotes: list[Quote], seq: int) -> list[Quote]:
        now = datetime.now(tz=UTC)
        ticked: list[Quote] = []
        for idx, quote in enumerate(base_quotes):
            if quote.last_price is None or quote.last_price <= ZERO:
                ticked.append(quote)
                continue
            offset_bps = _MICRO_TICK_OFFSETS_BPS[(seq + idx) % len(_MICRO_TICK_OFFSETS_BPS)]
            if offset_bps == ZERO:
                ticked.append(quote.model_copy(update={"updated_at": now}))
                continue
            delta = quote.last_price * offset_bps / _TEN_THOUSAND
            new_last = q2(quote.last_price + delta)
            if new_last <= ZERO:
                new_last = quote.last_price
            chg_abs, chg_pct = compute_change(new_last, quote.prev_close)
            ticked.append(
                quote.model_copy(
                    update={
                        "last_price": new_last,
                        "change_abs": chg_abs,
                        "change_pct": chg_pct,
                        "updated_at": now,
                    }
                )
            )
        return ticked

    async def build_ws_message(self, ticker: str, *, msg_type: str = "tick") -> dict[str, Any]:
        """Build a real-time WebSocket snapshot or micro-tick payload."""
        symbol = ticker.upper().strip() or "SBER"
        if msg_type == "tick":
            self._tick_seq += 1

        base_quotes, source = await self.refresh_quotes()
        quotes = (
            self._apply_micro_ticks(base_quotes, self._tick_seq)
            if msg_type == "tick"
            else base_quotes
        )
        quote_map = {q.ticker: q for q in quotes}
        price_overrides = {
            q.ticker: q.last_price
            for q in quotes
            if q.last_price is not None and q.last_price > ZERO
        }
        prev_overrides = {
            q.ticker: q.prev_close
            for q in quotes
            if q.prev_close is not None and q.prev_close > ZERO
        }

        if self._active_mode != BrokerMode.PAPER:
            orderbook = await self.get_orderbook(symbol, depth=10)
            ob_source = orderbook.source
        else:
            active_quote = quote_map.get(symbol)
            mid_price = (
                active_quote.last_price
                if active_quote is not None
                and active_quote.last_price is not None
                and active_quote.last_price > ZERO
                else FALLBACK_PRICES.get(symbol, Decimal("100.00"))
            )
            meta = DEFAULT_TICKER_META.get(symbol)
            orderbook = build_simulated_orderbook(
                symbol,
                mid_price,
                depth=10,
                lot_size=meta.lot_size if meta else 1,
                step_seed=self._tick_seq,
                source=source,
            )
            ob_source = source

        halted = self.is_trading_halted()
        if self._active_mode == BrokerMode.PAPER:
            portfolio = self._paper.build_portfolio_summary(
                price_overrides=price_overrides,
                prev_close_overrides=prev_overrides,
                trading_halted_override=halted,
            )
        else:
            try:
                portfolio = await self.active_broker.get_portfolio()
                portfolio.trading_halted = halted
            except (BrokerError, BrokerAuthError):
                portfolio = self._paper.build_portfolio_summary(
                    price_overrides=price_overrides,
                    prev_close_overrides=prev_overrides,
                    trading_halted_override=halted,
                )

        return {
            "type": msg_type,
            "ticker": symbol,
            "ts": datetime.now(tz=UTC).isoformat(),
            "source": ob_source,
            "quotes": [q.model_dump(mode="json") for q in quotes],
            "orderbook": orderbook.model_dump(mode="json"),
            "portfolio_summary": portfolio.model_dump(mode="json"),
            "trading_halted": halted,
        }
