"""Regression tests for Phase 1 full-stack audit fixes."""

from __future__ import annotations

import ipaddress
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.brokers.paper import PaperBrokerAdapter
from src.brokers.tinvest_stream import TInvestPushStream, _HttpsStreamChannel, _WebSocketChannel
from src.core.logging import RingLogHandler, SecretRedactingFilter, redact_secrets
from src.core.vault import InMemoryVault
from src.db.sqlite import Base, init_sqlite_db
from src.domain.conditional_orders import ConditionalOrderType
from src.domain.models import BrokerMode, OrderSide
from src.domain.screener_formula import ScreenerFormulaError, parse_screener_formula
from src.news.sources import _is_blocked_ip
from src.services.conditional_orders import (
    ConditionalOrderBlockedError,
    ConditionalOrderService,
)
from src.services.diagnostics_bundle import DiagnosticsBundleService
from src.services.proxy_settings import ProxySettingsService, ProxySettingsUpdate
from src.services.screener_presets import ScreenerFilterPresetCreate, ScreenerFormatRuleUpsert
from src.services.transaction_pocket import PocketExecuteRequest


def test_screener_formula_rejects_unicode_digits_cleanly() -> None:
    with pytest.raises(ScreenerFormulaError):
        parse_screener_formula("change_pct > 1²")


def test_screener_presets_reject_blank_id() -> None:
    with pytest.raises(ValidationError):
        ScreenerFilterPresetCreate(id="   ", name="Test", expr="change_pct > 0")
    with pytest.raises(ValidationError):
        ScreenerFormatRuleUpsert(id="   ", name="Rule", expr="change_pct > 0")


def test_redact_secrets_masks_username_only_proxy_url_and_exc_text() -> None:
    assert "[REDACTED]@" in redact_secrets("http://alice@proxy.example:8080")
    filt = SecretRedactingFilter()
    try:
        raise RuntimeError("boom http://alice:s3cret@proxy.example:8080")
    except RuntimeError:
        import sys

        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "msg", (), sys.exc_info())
    assert filt.filter(record) is True
    assert record.exc_info is None
    assert "s3cret" not in (record.exc_text or "")
    assert "[REDACTED]@" in (record.exc_text or "")


def test_ring_log_handler_truncates_oversized_lines() -> None:
    handler = RingLogHandler(max_lines=10, max_line_chars=200)
    handler.setFormatter(logging.Formatter("%(message)s"))
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "x" * 1000, (), None)
    handler.emit(record)
    tail = handler.tail(1)
    assert len(tail) == 1
    assert tail[0].endswith("…[truncated]")
    assert len(tail[0]) < 240


def test_ssrf_blocks_cgnat_and_ipv4_mapped_cgnat() -> None:
    assert _is_blocked_ip(ipaddress.ip_address("100.64.0.1")) is True
    assert _is_blocked_ip(ipaddress.ip_address("::ffff:100.64.0.1")) is True
    assert _is_blocked_ip(ipaddress.ip_address("8.8.8.8")) is False


def test_diagnostics_bundle_keeps_newest_logs_when_truncating() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    init_sqlite_db(engine)

    class _FakePreferences:
        def export_config(self) -> Any:
            from src.services.preferences import HOTKEY_DEFAULTS, ConfigBundleV1, NotificationConfig

            return ConfigBundleV1(
                schema_version=1,
                exported_at=datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
                modules=[],
                workspaces=[],
                indicator_presets=[],
                notifications=NotificationConfig(
                    enabled=True,
                    telegram_enabled=False,
                    telegram_chat_id=None,
                    webhook_enabled=False,
                    categories_enabled=[],
                    min_severity="INFO",
                    sound_enabled=False,
                    desktop_toast_enabled=False,
                    quiet_mode=False,
                ),
                hotkeys=dict(HOTKEY_DEFAULTS),
                screener_filter_presets=[],
                screener_format_rules=[],
            )

    import hashlib

    lines = [
        f"OLD_{i:04d} " + hashlib.sha256(f"line-{i}".encode()).hexdigest() for i in range(40)
    ] + ["NEW_SENTINEL_LINE"]
    base_svc = DiagnosticsBundleService(
        engine=engine,
        preferences_service=_FakePreferences(),
        broker_mode_provider=lambda: "paper",
        transport_provider=lambda: {"transport_mode": "paper_sim"},
        hardware_provider=lambda: {},
        module_states_provider=lambda: [],
        log_tail_provider=lambda _limit: ["NEW_SENTINEL_LINE"],
    )
    base_payload, _ = base_svc.build_bundle()
    svc = DiagnosticsBundleService(
        engine=engine,
        preferences_service=_FakePreferences(),
        broker_mode_provider=lambda: "paper",
        transport_provider=lambda: {"transport_mode": "paper_sim"},
        hardware_provider=lambda: {},
        module_states_provider=lambda: [],
        log_tail_provider=lambda _limit: lines,
        max_bundle_bytes=len(base_payload) + 600,
    )
    payload, _filename = svc.build_bundle()
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(payload), "r") as zf:
        log_text = zf.read("logs_tail.txt").decode("utf-8")
    assert "NEW_SENTINEL_LINE" in log_text
    assert "OLD_0000" not in log_text


def test_proxy_settings_does_not_persist_orphan_password() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, future=True)
    vault = InMemoryVault()
    svc = ProxySettingsService(sf, vault)
    svc.update_settings(
        ProxySettingsUpdate(
            enabled=True,
            scheme="http",
            host="proxy.example.com",
            port=8080,
            password="orphan-password",
        )
    )
    assert vault.get_token("proxy:password") is None


def test_pocket_execute_rejects_blank_idempotency_key() -> None:
    with pytest.raises(ValidationError):
        PocketExecuteRequest(confirm=True, idempotency_key="   ")


def test_push_stream_flags_and_closed_guard() -> None:
    assert _WebSocketChannel.needs_initial_subscribe is True
    assert _HttpsStreamChannel.needs_initial_subscribe is False
    stream = TInvestPushStream(
        token="t.dummy_token_1234567890",
        account_id="acc-1",
        market_url="wss://example.com/market",
        orders_url="wss://example.com/orders",
    )
    stream.stream_connected = True
    stream.orders_stream_connected = False
    assert stream.get_orders() is None


@pytest.mark.asyncio
async def test_push_stream_start_noop_after_stop_now() -> None:
    stream = TInvestPushStream(
        token="t.dummy_token_1234567890",
        account_id="acc-1",
        market_url="wss://example.com/market",
        orders_url="wss://example.com/orders",
    )
    stream.stop_now()
    await stream.start()
    assert stream._tasks == []


def test_conditional_order_blocks_local_terminal_in_live_when_venue_omitted() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    init_sqlite_db(engine)
    sf = sessionmaker(bind=engine, future=True)
    broker = PaperBrokerAdapter(sf)

    class _LiveHub:
        active_mode = BrokerMode.TINVEST_LIVE
        active_broker = broker

        def is_trading_halted(self) -> bool:
            return False

    svc = ConditionalOrderService(sf, _LiveHub())
    with pytest.raises(ConditionalOrderBlockedError, match="LOCAL_TERMINAL_FORBIDDEN_IN_LIVE"):
        svc.create_draft(
            ticker="SBER",
            side=OrderSide.SELL,
            order_type=ConditionalOrderType.OCO,
            lots=1,
            take_profit_price=Decimal("320.00"),
            stop_loss_price=Decimal("280.00"),
            execution_venue=None,
        )
