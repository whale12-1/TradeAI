"""Stage 22-3A tests: anti-tilt master toggle and complete outbound proxy coverage.

Zero live network calls: HTTP clients are replaced with in-memory spies, proxy
endpoints come from a fixed provider and time is injected.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

import src.core.proxy as proxy_module
import src.options.chain_service as chain_module
import src.services.bonds_analytics as bonds_module
import src.services.notifications as notifications_module
from src.api.routers.risk_orders import create_risk_orders_router
from src.brokers.tinvest_stream import TInvestPushStream
from src.core.config import Settings
from src.core.proxy import (
    ProxyEndpoint,
    clear_proxy_endpoint_provider,
    outbound_proxy_kwargs,
    outbound_websocket_proxy_kwargs,
    set_proxy_endpoint_provider,
    websocket_proxy_kwargs,
)
from src.core.vault import InMemoryVault, vault_key_for_notification_secret
from src.db.market_store import MarketStore
from src.db.sqlite import (
    PaperTrade,
    RiskAuditEvent,
    RiskSetting,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import (
    BrokerMode,
    Candle,
    OrderSide,
    PortfolioSummary,
    Timeframe,
)
from src.domain.risk_engine import OrderDiffRequest, RiskLimits, evaluate_order_diff
from src.market_data.moex import MoexIssClient
from src.options.chain_service import MOEX_ROPD_URL, OptionsChainService
from src.services.ai_advisor import AiAdvisor, PreTradeCoachRequest
from src.services.bonds_analytics import BondsAnalyticsService
from src.services.journal_unified import (
    UnifiedJournalResponse,
    UnifiedJournalSummary,
    UnifiedJournalTrade,
)
from src.services.market_hub import MarketHub
from src.services.notifications import NotificationService
from src.services.orders import OrderDiffService

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
T0 = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)  # Monday 11:00 MSK (MAIN session)
TEST_TOKEN = "t.SUPER_SECRET_STREAM_TOKEN_123"
TELEGRAM_TOKEN = "bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ"
WEBHOOK_SECRET = "webhook-secret-value"
PROXY_PASSWORD = "p@ss:word"


@pytest.fixture(autouse=True)
def _reset_proxy_provider() -> Generator[None, None, None]:
    clear_proxy_endpoint_provider()
    yield
    clear_proxy_endpoint_provider()


def _make_service(
    root: Path,
) -> tuple[MarketHub, OrderDiffService, sessionmaker[Session]]:
    settings = Settings(
        data_dir=root / "data",
        market_dir=root / "data" / "market",
        sqlite_path=root / "data" / "state.db",
        session_token=None,
    )
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    store = MarketStore(settings.resolved_market_dir)
    moex = MoexIssClient(base_url=settings.moex_base_url, timeout=1.0)
    hub = MarketHub(
        settings=settings,
        session_factory=session_factory,
        market_store=store,
        moex_client=moex,
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    return hub, OrderDiffService(hub=hub, session_factory=session_factory), session_factory


def _api_client(service: OrderDiffService) -> TestClient:
    app = FastAPI()
    app.include_router(create_risk_orders_router(service))
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Master anti-tilt toggle: migration, audit, bypass semantics, re-enable
# ---------------------------------------------------------------------------


def test_antitilt_enabled_migration_defaults_true(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "legacy.db")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE risk_settings ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "trading_halted INTEGER NOT NULL DEFAULT 0, "
                "max_position_pct VARCHAR(40) NOT NULL DEFAULT '25.00', "
                "max_daily_loss_rub VARCHAR(40) NOT NULL DEFAULT '50000.00', "
                "updated_at DATETIME NOT NULL, "
                "reason TEXT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO risk_settings (trading_halted, updated_at) "
                "VALUES (0, '2026-12-01T00:00:00+00:00')"
            )
        )
    init_sqlite_db(engine)
    init_sqlite_db(engine)  # second run must be idempotent
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(risk_settings)")).fetchall()}
        row = conn.execute(text("SELECT antitilt_enabled FROM risk_settings")).fetchone()
    assert "antitilt_enabled" in cols
    assert row is not None
    assert int(row[0]) == 1

    _hub, service, _sf = _make_service(tmp_path / "fresh")
    assert service.get_risk_settings().antitilt_enabled is True


def _seed_losses(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        session.add(
            PaperTrade(
                account_id="paper-default",
                ticker="SBER",
                side="sell",
                quantity=10,
                price=Decimal("280.00"),
                commission_rub=Decimal("1.40"),
                realized_pnl_rub=Decimal("-500.00"),
                executed_at=T0 - timedelta(minutes=5),
            )
        )
        session.add(
            PaperTrade(
                account_id="paper-default",
                ticker="SBER",
                side="sell",
                quantity=10,
                price=Decimal("279.00"),
                commission_rub=Decimal("1.40"),
                realized_pnl_rub=Decimal("-400.00"),
                executed_at=T0 - timedelta(minutes=2),
            )
        )
        session.commit()


@pytest.mark.asyncio
async def test_antitilt_toggle_audit_bypass_and_reenable(tmp_path: Path) -> None:
    hub, service, session_factory = _make_service(tmp_path / "svc")
    service.update_risk_settings(
        cooldown_losses_trigger=2, cooldown_minutes=15, max_trades_per_day=2
    )
    _seed_losses(session_factory)
    with session_factory() as session:
        assert service._maybe_trigger_cooldown(session, T0) is True  # noqa: SLF001
        session.commit()

    payload = {
        "ticker": "GAZP",
        "side": "buy",
        "entry_price": "138.50",
        "stop_loss": "130.00",
        "lots": 2,
    }
    blocked = await service.create_diff(payload, now_utc=T0 + timedelta(minutes=1))
    assert blocked.verdict == "BLOCK"
    blocked_codes = {c.code for c in blocked.checks}
    assert {"ANTITILT_COOLDOWN", "MAX_TRADES_PER_DAY"} <= blocked_codes

    with _api_client(service) as client:
        got = client.get("/api/v1/risk/settings")
        assert got.status_code == 200
        assert got.json()["antitilt_enabled"] is True

        off = client.put(
            "/api/v1/risk/settings",
            json={
                "antitilt_enabled": False,
                "antitilt_reason": "Ручной контроль без анти-тильта",
            },
        )
        assert off.status_code == 200
        assert off.json()["antitilt_enabled"] is False

    with session_factory() as session:
        events = (
            session.execute(select(RiskAuditEvent).order_by(RiskAuditEvent.id.asc()))
            .scalars()
            .all()
        )
    toggles = [e for e in events if e.event_type == "antitilt_toggled"]
    assert len(toggles) == 1
    assert toggles[0].previous_value == "True"
    assert "False" in toggles[0].reason
    assert "Ручной контроль без анти-тильта" in toggles[0].reason

    status = service.get_session_status(now_utc=T0 + timedelta(minutes=1))
    assert status["antitilt_enabled"] is False
    assert status["cooldown_active"] is False
    assert status["cooldown_remaining_seconds"] == 0

    free = await service.create_diff(payload, now_utc=T0 + timedelta(minutes=1))
    free_codes = {c.code: c.severity for c in free.checks}
    assert "ANTITILT_COOLDOWN" not in free_codes
    assert "MAX_TRADES_PER_DAY" not in free_codes
    assert free.verdict != "BLOCK"
    assert free_codes.get("KILL_SWITCH") == "OK"

    # Kill Switch is never weakened by the anti-tilt toggle.
    with session_factory() as session:
        row = session.execute(select(RiskSetting)).scalars().first()
        assert row is not None
        row.trading_halted = True
        session.commit()
    killed = await service.create_diff(payload, now_utc=T0 + timedelta(minutes=1))
    killed_codes = {c.code: c.severity for c in killed.checks}
    assert killed.verdict == "BLOCK"
    assert killed_codes.get("KILL_SWITCH") == "BLOCK"
    assert "ANTITILT_COOLDOWN" not in killed_codes
    assert "MAX_TRADES_PER_DAY" not in killed_codes
    with session_factory() as session:
        row = session.execute(select(RiskSetting)).scalars().first()
        assert row is not None
        row.trading_halted = False
        session.commit()

    # PRICE_LIMIT_BREACH still blocks while anti-tilt is disabled.
    class _FreshInstrument:
        board = "TQBR"
        updated_at = datetime.now(tz=UTC)
        price_limit_up = Decimal("330")
        price_limit_down = Decimal("270")
        open_interest = None
        open_interest_delta = None
        trading_status = "D"
        is_discrete_auction = False

    class _Feed:
        def get_instrument(self, ticker: str) -> Any:
            return _FreshInstrument() if ticker.upper() == "SBER" else None

    hub.set_wide_feed(_Feed())
    over_limit = await service.create_diff(
        {
            "ticker": "SBER",
            "side": "buy",
            "entry_price": "331.00",
            "stop_loss": "320.00",
            "lots": 1,
        },
        now_utc=T0 + timedelta(minutes=1),
    )
    over_codes = {c.code: c.severity for c in over_limit.checks}
    assert over_limit.verdict == "BLOCK"
    assert over_codes.get("PRICE_LIMIT_BREACH") == "BLOCK"
    assert "ANTITILT_COOLDOWN" not in over_codes
    assert "MAX_TRADES_PER_DAY" not in over_codes

    # tinvest_readonly remains a hard block in the pure engine.
    readonly_portfolio = PortfolioSummary(
        broker_mode=BrokerMode.TINVEST_READONLY,
        account_id="ro-1",
        account_name="Read Only",
        cash_rub=Decimal("1000000.00"),
        positions_value_rub=Decimal("0.00"),
        total_equity_rub=Decimal("1000000.00"),
        daily_pnl_rub=Decimal("0.00"),
        daily_pnl_pct=Decimal("0.00"),
        unrealized_pnl_rub=Decimal("0.00"),
        commission_rate_pct=Decimal("0.05"),
        trading_halted=False,
        positions=[],
        updated_at=NOW,
    )
    readonly_eval = evaluate_order_diff(
        OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("285.00"),
            stop_loss=Decimal("270.00"),
            lots=1,
        ),
        readonly_portfolio,
        RiskLimits(max_trades_per_day=1, antitilt_enabled=False, cooldown_until_utc=T0),
        trades_today_count=5,
        now_utc=T0,
    )
    readonly_codes = {c.code: c.severity for c in readonly_eval.checks}
    assert readonly_eval.verdict == "BLOCK"
    assert readonly_codes.get("READONLY_BROKER") == "BLOCK"
    assert "MAX_TRADES_PER_DAY" not in readonly_codes
    assert "ANTITILT_COOLDOWN" not in readonly_codes

    # Re-enabling restores anti-tilt immediately; unchanged values are not audited.
    with _api_client(service) as client:
        on = client.put("/api/v1/risk/settings", json={"antitilt_enabled": True})
        assert on.status_code == 200
        assert on.json()["antitilt_enabled"] is True
        same = client.put("/api/v1/risk/settings", json={"antitilt_enabled": True})
        assert same.status_code == 200
    restored = await service.create_diff(payload, now_utc=T0 + timedelta(minutes=1))
    restored_codes = {c.code for c in restored.checks}
    assert restored.verdict == "BLOCK"
    assert {"ANTITILT_COOLDOWN", "MAX_TRADES_PER_DAY"} <= restored_codes

    with session_factory() as session:
        events = (
            session.execute(select(RiskAuditEvent).order_by(RiskAuditEvent.id.asc()))
            .scalars()
            .all()
        )
    toggles = [e for e in events if e.event_type == "antitilt_toggled"]
    assert len(toggles) == 2
    assert toggles[1].previous_value == "False"
    assert "True" in toggles[1].reason


@pytest.mark.asyncio
async def test_disabled_antitilt_never_arms_new_cooldown(tmp_path: Path) -> None:
    _hub, service, session_factory = _make_service(tmp_path / "noarm")
    service.update_risk_settings(
        antitilt_enabled=False,
        cooldown_losses_trigger=2,
        cooldown_minutes=15,
        max_trades_per_day=10,
    )
    _seed_losses(session_factory)
    with session_factory() as session:
        assert service._maybe_trigger_cooldown(session, T0) is False  # noqa: SLF001
        session.commit()
    assert service.get_risk_settings().cooldown_until_utc is None

    service.update_risk_settings(antitilt_enabled=True)
    with session_factory() as session:
        assert service._maybe_trigger_cooldown(session, T0) is True  # noqa: SLF001
        session.commit()
    assert service.get_risk_settings().cooldown_until_utc is not None


# ---------------------------------------------------------------------------
# 2. Pre-Trade Coach tilt warning suppression
# ---------------------------------------------------------------------------


class _CoachStore:
    def __init__(self, candles: list[Candle]) -> None:
        self._candles = candles

    def get_candles(
        self,
        ticker: str,
        timeframe: Timeframe,
        limit: int = 500,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Candle]:
        _ = ticker, timeframe, start, end
        return list(self._candles)[-limit:]


class _CoachRunner:
    def get_autopilot_status(self) -> dict[str, Any]:
        return {"bots": []}

    def get_basis_radar(self) -> dict[str, Any]:
        return {"pairs": []}


class _CoachIv:
    def get_iv_radar(self) -> dict[str, Any]:
        return {"underlyings": []}


class _CoachJournal:
    def __init__(self, items: list[UnifiedJournalTrade]) -> None:
        self._items = items

    def list_trades(
        self,
        *,
        source: str | None = None,
        limit: int = 1000,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> UnifiedJournalResponse:
        _ = source, limit, since, until
        return UnifiedJournalResponse(
            items=list(self._items),
            summary=UnifiedJournalSummary(
                total_trades=len(self._items),
                closed_trades=len(self._items),
                realized_pnl_rub=Decimal("-300.00"),
                total_commission_rub=Decimal("3.00"),
            ),
        )


def _coach_candles() -> list[Candle]:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    candles: list[Candle] = []
    for idx in range(30):
        close = Decimal("100") + Decimal(idx)
        candles.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.D1,
                ts=start + timedelta(days=idx),
                open=close - Decimal("1"),
                high=close + Decimal("1"),
                low=close - Decimal("1"),
                close=close,
                volume=Decimal("100000"),
                ema20=close - Decimal("0.50"),
            )
        )
    return candles


def _losing_trades() -> list[UnifiedJournalTrade]:
    return [
        UnifiedJournalTrade(
            id=f"loss-{idx}",
            source="MANUAL",
            ticker="SBER",
            ticker_name="Сбербанк",
            side=OrderSide.SELL,
            lots=1,
            entry_price=Decimal("280.00"),
            exit_price=Decimal("270.00"),
            commission_rub=Decimal("1.00"),
            realized_pnl_rub=Decimal("-100.00"),
            executed_at=NOW - timedelta(minutes=10 + idx),
        )
        for idx in range(3)
    ]


def _advisor(antitilt: bool) -> AiAdvisor:
    return AiAdvisor(
        market_store=_CoachStore(_coach_candles()),
        hub=object(),
        bot_runner=_CoachRunner(),
        journal_service=_CoachJournal(_losing_trades()),
        options_iv_collector=_CoachIv(),
        bonds_analytics_service=object(),
        alert_service=object(),
        hardware_service=object(),
        model_hub=None,
        clock=lambda: NOW,
        antitilt_enabled_provider=lambda: antitilt,
    )


@pytest.mark.asyncio
async def test_pre_trade_coach_suppresses_tilt_warning_when_antitilt_disabled() -> None:
    request = PreTradeCoachRequest(
        ticker="SBER",
        side=OrderSide.BUY,
        quantity=Decimal("10"),
        entry_price=Decimal("129.00"),
        stop_price=Decimal("125.00"),
        take_profit=Decimal("140.00"),
    )
    enabled = await _advisor(True).pre_trade_coach(request)
    assert "TILT_GUARD" in {w.code for w in enabled.warnings}
    assert enabled.score >= 30
    assert enabled.execution_blocked is True

    disabled = await _advisor(False).pre_trade_coach(request)
    assert "TILT_GUARD" not in {w.code for w in disabled.warnings}
    assert disabled.execution_blocked is True


# ---------------------------------------------------------------------------
# 3. Outbound proxy coverage: options chain, bonds ZCYC, notifications, wss
# ---------------------------------------------------------------------------


class _FakeResponse:
    is_redirect = False
    status_code = 200

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _RecordingClient:
    """Offline ``httpx.Client`` spy capturing constructor kwargs."""

    instances: list[_RecordingClient] = []
    payload: dict[str, Any] = {}

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.is_closed = False
        self.closed = False
        self.urls: list[str] = []
        _RecordingClient.instances.append(self)

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        _ = kwargs
        self.urls.append(url)
        return _FakeResponse(_RecordingClient.payload)

    def close(self) -> None:
        self.closed = True
        self.is_closed = True


_ROPD_PAYLOAD: dict[str, Any] = {
    "securities": {
        "columns": [
            "SECID",
            "BOARDID",
            "SHORTNAME",
            "ASSETCODE",
            "OPTIONTYPE",
            "STRIKE",
            "CENTRALSTRIKE",
            "LASTTRADEDATE",
            "MINSTEP",
            "STEPPRICE",
            "PREVSETTLEPRICE",
            "SETTLEPRICE_CLR",
            "PREVOPENPOSITION",
            "UNDERLYINGASSET",
            "UNDERLYINGTYPE",
            "UNDERLYINGSETTLEPRICE",
            "IMNP",
            "IMBUY",
        ],
        "data": [
            [
                "SI75000BC9",
                "ROPD",
                "Si 75000 Call",
                "Si",
                "C",
                "75000",
                "75000",
                "2099-12-31",
                "1",
                "1",
                "1",
                "1",
                "10",
                "Si",
                "F",
                "76000",
                "100",
                "110",
            ]
        ],
    },
    "marketdata": {
        "columns": [
            "SECID",
            "BID",
            "OFFER",
            "LAST",
            "SETTLEPRICE",
            "VOLTODAY",
            "NUMTRADES",
            "OPENPOSITION",
            "UPDATETIME",
        ],
        "data": [["SI75000BC9", "1000", "1100", "1050", "1", "10", "5", "100", "10:00:00"]],
    },
}

_ZCYC_PAYLOAD: dict[str, Any] = {
    "yearyields": {
        "columns": ["period", "value"],
        "data": [
            [Decimal("0.5"), "14.10"],
            [Decimal("1.0"), "14.20"],
            [Decimal("3.0"), "14.40"],
            [Decimal("10.0"), "14.90"],
        ],
    }
}


def _enable_http_proxy() -> ProxyEndpoint:
    endpoint = ProxyEndpoint(
        scheme="http",
        host="proxy.internal",
        port=8080,
        username="user",
        password=PROXY_PASSWORD,
    )
    set_proxy_endpoint_provider(lambda: endpoint)
    return endpoint


def test_options_chain_service_proxy_rebuild_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _RecordingClient.instances = []
    _RecordingClient.payload = _ROPD_PAYLOAD
    monkeypatch.setattr(chain_module, "httpx", SimpleNamespace(Client=_RecordingClient))
    _enable_http_proxy()

    service = OptionsChainService(ttl_sec=60.0)
    first = service.get_chain("Si")
    assert first["source_status"] == "live"
    assert len(_RecordingClient.instances) == 1
    client1 = _RecordingClient.instances[0]
    assert client1.urls == [MOEX_ROPD_URL]
    assert client1.kwargs["proxy"] == "http://user:p%40ss%3Aword@proxy.internal:8080"
    assert client1.kwargs["verify"] is not None
    assert client1.kwargs["verify"] is not False

    # Proxy config change must not reuse the stale client transport.
    set_proxy_endpoint_provider(
        lambda: ProxyEndpoint(scheme="http", host="proxy2.internal", port=3128)
    )
    service._cached_index = None  # noqa: SLF001 - force refetch inside the 60s TTL
    service.get_chain("Si")
    assert len(_RecordingClient.instances) == 2
    client2 = _RecordingClient.instances[1]
    assert client1.closed is True
    assert client2.kwargs["proxy"] == "http://proxy2.internal:3128"

    # Disabling the proxy removes the proxy transport entirely.
    set_proxy_endpoint_provider(lambda: None)
    service._cached_index = None  # noqa: SLF001
    service.get_chain("Si")
    assert len(_RecordingClient.instances) == 3
    client3 = _RecordingClient.instances[2]
    assert client2.closed is True
    assert "proxy" not in client3.kwargs

    # SOCKS5 without optional packages fails closed: no client, no direct call.
    monkeypatch.setattr(proxy_module, "find_spec", lambda _name: None)
    set_proxy_endpoint_provider(
        lambda: ProxyEndpoint(scheme="socks5", host="socks.internal", port=1080)
    )
    service._cached_index = None  # noqa: SLF001
    degraded = service.get_chain("Si")
    assert degraded["source_status"] == "degraded"
    assert degraded["error_ru"] is not None
    assert "ProxyConfigurationError" in degraded["error_ru"]
    assert len(_RecordingClient.instances) == 3
    service.close()


def test_bonds_analytics_zcyc_uses_proxy_and_rebuilds(monkeypatch: pytest.MonkeyPatch) -> None:
    _RecordingClient.instances = []
    _RecordingClient.payload = _ZCYC_PAYLOAD
    monkeypatch.setattr(bonds_module, "httpx", SimpleNamespace(Client=_RecordingClient))
    _enable_http_proxy()

    class _EmptyBonds:
        def list_bonds(self) -> list[Any]:
            return []

    service = BondsAnalyticsService(
        _EmptyBonds(),
        moex_base_url="https://iss.moex.com/iss",
        allow_live_fetch=True,
    )
    curve = service.get_gcurve(force_refresh=True)
    assert curve.source == "moex_zcyc"
    assert len(_RecordingClient.instances) == 1
    client1 = _RecordingClient.instances[0]
    assert client1.urls == ["https://iss.moex.com/iss/engines/stock/zcyc.json"]
    assert client1.kwargs["proxy"] == "http://user:p%40ss%3Aword@proxy.internal:8080"
    assert client1.kwargs["verify"] is not None
    assert client1.kwargs["verify"] is not False

    set_proxy_endpoint_provider(
        lambda: ProxyEndpoint(scheme="http", host="proxy2.internal", port=3128)
    )
    service.get_gcurve(force_refresh=True)
    assert len(_RecordingClient.instances) == 2
    client2 = _RecordingClient.instances[1]
    assert client1.closed is True
    assert client2.kwargs["proxy"] == "http://proxy2.internal:3128"
    service.close()


class _SpyAsyncClient:
    instances: list[_SpyAsyncClient] = []
    fail_message: str | None = None

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.posts: list[dict[str, Any]] = []
        _SpyAsyncClient.instances.append(self)

    async def __aenter__(self) -> _SpyAsyncClient:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.posts.append({"url": url, **kwargs})
        if _SpyAsyncClient.fail_message is not None:
            raise RuntimeError(_SpyAsyncClient.fail_message)
        return _FakeResponse({"ok": True})


@pytest.mark.asyncio
async def test_notifications_proxy_ssrf_block_and_secret_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_sqlite_engine(tmp_path / "notif.db")
    init_sqlite_db(engine)
    session_factory = make_session_factory(engine)
    vault = InMemoryVault()
    service = NotificationService(session_factory, vault, clock=lambda: NOW)
    settings = service.get_settings().model_copy(
        update={
            "telegram_enabled": True,
            "telegram_chat_id": "12345",
            "webhook_enabled": True,
        }
    )
    service.update_settings(
        settings,
        telegram_token=TELEGRAM_TOKEN,
        webhook_url="https://hooks.example.com/notify",
        webhook_secret=WEBHOOK_SECRET,
    )
    _SpyAsyncClient.instances = []
    _SpyAsyncClient.fail_message = None
    monkeypatch.setattr(notifications_module, "httpx", SimpleNamespace(AsyncClient=_SpyAsyncClient))

    # SSRF validation runs BEFORE any proxying or client construction.
    vault.set_token(vault_key_for_notification_secret("webhook_url"), "http://127.0.0.1/hook")
    blocked = await service.test_delivery(["webhook"])
    assert blocked[0].success is False
    assert "SSRF" in blocked[0].detail
    assert _SpyAsyncClient.instances == []

    # Restore a public webhook target and stub the DNS-resolving validator offline.
    vault.set_token(
        vault_key_for_notification_secret("webhook_url"),
        "https://hooks.example.com/notify",
    )
    validated: list[str] = []

    def _fake_validate(url: str, source_type: str, *, resolve_dns: bool = True) -> str:
        validated.append(f"{source_type}:{resolve_dns}:{url}")
        return url

    monkeypatch.setattr(notifications_module, "validate_news_source_url", _fake_validate)
    _enable_http_proxy()

    telegram_result, webhook_result = await service.test_delivery(["telegram", "webhook"])
    assert telegram_result.success is True
    assert webhook_result.success is True
    assert validated == ["rss:True:https://hooks.example.com/notify"]
    assert len(_SpyAsyncClient.instances) == 2
    tg_client, wh_client = _SpyAsyncClient.instances
    expected_proxy = "http://user:p%40ss%3Aword@proxy.internal:8080"
    for client in (tg_client, wh_client):
        assert client.kwargs["proxy"] == expected_proxy
        assert client.kwargs["verify"] is not None
        assert client.kwargs["verify"] is not False
    assert TELEGRAM_TOKEN in tg_client.posts[0]["url"]
    assert TELEGRAM_TOKEN not in telegram_result.model_dump_json()
    assert TELEGRAM_TOKEN not in telegram_result.detail
    assert WEBHOOK_SECRET in wh_client.posts[0]["headers"]["Authorization"]
    assert WEBHOOK_SECRET not in webhook_result.model_dump_json()
    assert WEBHOOK_SECRET not in webhook_result.detail

    # Failure paths log only the exception type and never leak secrets.
    _SpyAsyncClient.instances = []
    _SpyAsyncClient.fail_message = f"upstream rejected {TELEGRAM_TOKEN} {WEBHOOK_SECRET}"
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="src.services.notifications"):
        failures = await service.test_delivery(["telegram", "webhook"])
    assert [item.success for item in failures] == [False, False]
    assert all(item.detail == "Delivery failed." for item in failures)
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert TELEGRAM_TOKEN not in log_text
    assert WEBHOOK_SECRET not in log_text
    assert all(PROXY_PASSWORD not in item.model_dump_json() for item in failures)
    engine.dispose()


class _FakeSocket:
    """Fake websocket that stays silent until closed (offline)."""

    def __init__(self) -> None:
        self._wake = asyncio.Event()
        self.closed = False

    def __aiter__(self) -> _FakeSocket:
        return self

    async def __anext__(self) -> str:
        while True:
            if not self.closed:
                self._wake.clear()
                await self._wake.wait()
            raise StopAsyncIteration

    async def send(self, payload: str) -> None:
        _ = payload

    async def close(self) -> None:
        self.closed = True
        self._wake.set()


class _ConnectCM:
    def __init__(self) -> None:
        self._socket = _FakeSocket()

    async def __aenter__(self) -> _FakeSocket:
        return self._socket

    async def __aexit__(self, *exc: Any) -> bool:
        await self._socket.close()
        return False


class _RecordingConnectFactory:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, **kwargs: Any) -> _ConnectCM:
        self.calls.append({"url": url, **kwargs})
        return _ConnectCM()


async def _wait_for(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.005)


def _push_stream(
    factory: _RecordingConnectFactory,
    *,
    market_url: str,
    orders_url: str,
) -> TInvestPushStream:
    async def _fast_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    return TInvestPushStream(
        token=TEST_TOKEN,
        account_id="acc-1",
        market_url=market_url,
        orders_url=orders_url,
        connect_factory=factory,
        sleep=_fast_sleep,
        clock=lambda: NOW,
        market_open=lambda: False,
        heartbeat_check_sec=0.02,
        jitter=lambda: 0.5,
        inbox_maxsize=16,
        mode=BrokerMode.TINVEST_READONLY,
    )


def test_websocket_proxy_kwargs_loopback_https_tls_and_default_direct() -> None:
    assert outbound_websocket_proxy_kwargs("wss://stream.example.test/market") == {"proxy": None}
    assert websocket_proxy_kwargs("wss://stream.example.test/market", None) == {"proxy": None}

    https_endpoint = ProxyEndpoint(scheme="https", host="proxy.internal", port=8443)
    kwargs = websocket_proxy_kwargs("wss://stream.example.test/market", https_endpoint)
    assert kwargs["proxy"] == "https://proxy.internal:8443"
    assert kwargs["proxy_ssl"] is not None
    assert kwargs["proxy_ssl"] is not False

    for loopback in (
        "wss://127.0.0.1:8765/market",
        "wss://localhost:8765/market",
        "wss://[::1]:8765/market",
    ):
        assert websocket_proxy_kwargs(loopback, https_endpoint) == {"proxy": None}
    assert outbound_proxy_kwargs("http://127.0.0.1:8765/api/v1/health") == {}


@pytest.mark.asyncio
async def test_tinvest_wss_proxy_loopback_and_socks5_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_http_proxy()
    expected_proxy = "http://user:p%40ss%3Aword@proxy.internal:8080"

    factory = _RecordingConnectFactory()
    stream = _push_stream(
        factory,
        market_url="wss://stream.example.test/market",
        orders_url="wss://stream.example.test/orders",
    )
    await stream.start()
    await _wait_for(lambda: stream.market_stream_connected and stream.orders_stream_connected)
    assert len(factory.calls) >= 2
    for call in factory.calls:
        assert call["proxy"] == expected_proxy
        assert call["ssl"] is not None
        assert call["ssl"] is not False
        assert "Authorization" in call["additional_headers"]
    telemetry = stream.telemetry()
    assert telemetry["transport_mode"] == "push"
    assert telemetry["fallback_reason"] is None
    await stream.aclose()
    assert stream.market_stream_connected is False
    assert stream.orders_stream_connected is False

    # Loopback targets bypass the external proxy even when configured.
    loop_factory = _RecordingConnectFactory()
    loop_stream = _push_stream(
        loop_factory,
        market_url="wss://127.0.0.1:8765/market",
        orders_url="wss://localhost:8765/orders",
    )
    await loop_stream.start()
    await _wait_for(
        lambda: loop_stream.market_stream_connected and loop_stream.orders_stream_connected
    )
    assert loop_factory.calls
    assert all(call["proxy"] is None for call in loop_factory.calls)
    await loop_stream.aclose()

    # No configured proxy => explicit proxy=None (never environment proxies).
    clear_proxy_endpoint_provider()
    direct_factory = _RecordingConnectFactory()
    direct_stream = _push_stream(
        direct_factory,
        market_url="wss://stream.example.test/market",
        orders_url="wss://stream.example.test/orders",
    )
    await direct_stream.start()
    await _wait_for(
        lambda: direct_stream.market_stream_connected and direct_stream.orders_stream_connected
    )
    assert all(call["proxy"] is None for call in direct_factory.calls)
    await direct_stream.aclose()

    # SOCKS5 on wss:// fails closed to proxied HTTPS/REST: zero direct connects.
    monkeypatch.setattr(proxy_module, "find_spec", lambda _name: None)
    set_proxy_endpoint_provider(
        lambda: ProxyEndpoint(scheme="socks5", host="socks.internal", port=1080)
    )
    socks_factory = _RecordingConnectFactory()
    socks_stream = _push_stream(
        socks_factory,
        market_url="wss://stream.example.test/market",
        orders_url="wss://stream.example.test/orders",
    )
    await socks_stream.start()
    await _wait_for(lambda: socks_stream.fallback_reason == "WSS_PROXY_UNSUPPORTED")
    assert socks_factory.calls == []
    assert socks_stream.market_stream_connected is False
    assert socks_stream.telemetry()["transport_mode"] == "rest"
    assert socks_stream.last_fallback_reason == "WSS_PROXY_UNSUPPORTED"
    assert TEST_TOKEN not in str(socks_stream.telemetry())
    await socks_stream.aclose()
