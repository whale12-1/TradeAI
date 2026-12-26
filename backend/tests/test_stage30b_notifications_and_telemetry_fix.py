"""Stage 30B tests: unified Notification Center inbox, DND, rumor guard, and forward days fix."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.bot_store import BotConfigRecord, BotStateRecord, BotTradeRecord, init_bot_db
from src.db.sqlite import (
    BrokerTransactionRecord,
    NotificationInboxRecord,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
    prune_telemetry_tables,
)
from src.services.forward_telemetry import ForwardTestTelemetryService
from src.services.notification_center import NotificationCenterService


class _FakeHub:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def push_notification_inbox_event(self, payload: dict[str, Any]) -> None:
        self.events.append(payload)


class _FakeLegacyNotifier:
    def __init__(self) -> None:
        self.emitted: list[dict[str, Any]] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        self.emitted.append(kwargs)
        return kwargs


def test_notification_center_all_categories_dedup_dnd_and_rumor_block(tmp_path: Path) -> None:
    engine = create_sqlite_engine(tmp_path / "notif30b.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)
    hub = _FakeHub()
    legacy = _FakeLegacyNotifier()
    center = NotificationCenterService(
        sf,
        market_hub=hub,
        legacy_notifications=legacy,
        my_tickers_provider=lambda: {"SBER"},
    )

    # 1) All 5 categories
    exec_n = center.publish(
        category="execution",
        priority="P0",
        title="Отказ брокера: SBER",
        body="Недостаточно средств",
        ticker="SBER",
        dedup_key="exec-1",
        cooldown_sec=60,
    )
    assert exec_n is not None
    # Dedup blocks duplicate within cooldown
    dup = center.publish(
        category="execution",
        priority="P0",
        title="Отказ брокера: SBER",
        body="Недостаточно средств",
        ticker="SBER",
        dedup_key="exec-1",
        cooldown_sec=60,
    )
    assert dup is None

    assert (
        center.publish(
            category="bots",
            priority="P1",
            title="Drift Guard: pa_core",
            body="Пауза по дневному стопу",
        )
        is not None
    )
    assert (
        center.publish(
            category="alerts",
            priority="P2",
            title="Алерт: GAZP >= 150",
            body="Цена достигла порога",
            ticker="GAZP",
        )
        is not None
    )
    assert (
        center.publish(
            category="system",
            priority="P1",
            title="Сверка брокера",
            body="Обнаружен дрифт",
        )
        is not None
    )

    # 2) Rumor news MUST be blocked; verified news passes threshold
    assert (
        center.publish_verified_news(
            {
                "story_id": "sty-rumor",
                "verification_status": "RUMOR_OR_OPINION",
                "impact_score": "95.00",
                "tickers": ["SBER"],
                "canonical_title": "Слух про SBER",
            }
        )
        is None
    )
    assert (
        center.publish_verified_news(
            {
                "story_id": "sty-official-sber",
                "verification_status": "OFFICIAL",
                "impact_score": "50.00",  # >= 45 for my ticker SBER
                "tickers": ["SBER"],
                "canonical_title": "Официально: SBER дивиденды",
                "sanitized_summary": "Рекомендация СД.",
                "primary_source_name": "MOEX ISS",
            }
        )
        is not None
    )
    assert (
        center.publish_verified_news(
            {
                "story_id": "sty-global-low",
                "verification_status": "CORROBORATED",
                "impact_score": "55.00",  # < 65 for non-my ticker
                "tickers": ["MTSS"],
                "canonical_title": "MTSS новость",
            }
        )
        is None
    )

    # Check unread summary & my-tickers filter
    inbox = center.list_inbox()
    assert inbox["unread_count"] == 5
    assert inbox["unread_by_category"] == {
        "execution": 1,
        "bots": 1,
        "alerts": 1,
        "news": 1,
        "system": 1,
    }
    my_inbox = center.list_inbox(only_my_tickers=True)
    assert my_inbox["total_count"] == 2
    assert {it["ticker"] for it in my_inbox["items"]} == {"SBER"}

    # 3) DND suppresses external delivery & toast while STILL recording in-app inbox
    ext_before = len(legacy.emitted)
    center.update_preferences(dnd_enabled=True)
    dnd_item = center.publish(
        category="execution",
        priority="P0",
        title="Kill Switch",
        body="Активирован оператором",
    )
    assert dnd_item is not None
    assert dnd_item["suppress_toast"] is True
    assert len(legacy.emitted) == ext_before

    # 4) Mark read: single, category, all
    m1 = center.mark_read(ids=[exec_n["notif_id"]])
    assert m1["updated"] == 1
    assert m1["unread_count"] == 5
    m2 = center.mark_read(category="news")
    assert m2["updated"] == 1
    assert m2["unread_by_category"]["news"] == 0
    m3 = center.mark_read(mark_all=True)
    assert m3["unread_count"] == 0

    # Retention pruning
    old_ts = datetime.now(UTC) - timedelta(days=120)
    with sf() as session:
        session.add(
            NotificationInboxRecord(
                notif_id="inb-old-prune",
                ts_utc=old_ts,
                category="system",
                priority="P2",
                title="Старое уведомление",
                body="",
                source_label="System",
                action_target_json="{}",
                is_read=True,
            )
        )
        session.commit()
    pruned = prune_telemetry_tables(sf, inbox_days=90)
    assert pruned["notification_inbox_deleted"] >= 1


def test_forward_test_days_regression_zero_when_bots_killed(tmp_path: Path) -> None:
    """Regression for Stage 30 bug: old KILLED bots + manual tx must NEVER inflate days to 54."""
    engine = create_sqlite_engine(tmp_path / "ft_bugfix.db")
    init_sqlite_db(engine)
    init_bot_db(engine)
    sf = make_session_factory(engine)

    old_dt = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    with sf() as session:
        session.add(
            BotStateRecord(
                id="pa_core_vol_squeeze_1d",
                strategy_id="volatility_squeeze",
                name_ru="PA Core",
                mode="KILLED",
                daily_date="2026-10-01",
                updated_at=old_dt,
            )
        )
        session.add(
            BotConfigRecord(
                bot_id="pa_core_vol_squeeze_1d",
                strategy_id="volatility_squeeze",
                ticker="IMOEXF",
                timeframe="1d",
                tp_atr_mult=Decimal("3.0"),
                sl_atr_mult=Decimal("1.5"),
                time_exit_bars=20,
                commission_pct=Decimal("0.01"),
                risk_pct=Decimal("0.75"),
            )
        )
        # Unrelated non-sleeve old trade + manual broker transactions spanning 54 days
        session.add(
            BotTradeRecord(
                run_id="r1",
                group_id="g1",
                bot_id="legacy_backtest_bot",
                ticker="SBER",
                timeframe="1d",
                direction="LONG",
                is_gated=True,
                entry_ts="2026-10-01T10:00:00+00:00",
                exit_ts="2026-10-02T10:00:00+00:00",
                entry_price=Decimal("250"),
                exit_price=Decimal("255"),
                lots=1,
                quantity=10,
                exit_reason="TP",
                pnl_rub=Decimal("50"),
                pnl_r=Decimal("1"),
                commission_rub=Decimal("1"),
                slippage_cost_rub=Decimal("1"),
            )
        )
        for day_offset in range(20):
            session.add(
                BrokerTransactionRecord(
                    tx_id=f"tx-manual-{day_offset}",
                    ts_utc=old_dt + timedelta(days=day_offset),
                    broker_mode="paper",
                    source="manual",
                    action="PLACE_LIMIT",
                    ticker="SBER",
                    side="buy",
                    lots=1,
                    status="ACCEPTED",
                )
            )
        session.commit()

    svc = ForwardTestTelemetryService(sf)
    report = svc.get_forward_telemetry()
    assert report["observed_forward_days"] == 0
    assert report["readiness"]["min_forward_days"] == 0
    assert report["readiness"]["min_forward_days_ok"] is False
    min_days_item = next(
        it for it in report["readiness"]["items"] if it["key"] == "min_forward_days"
    )
    assert min_days_item["ok"] is False
    assert "факт: 0" in min_days_item["label_ru"]


def test_notification_center_rest_and_kill_switch_integration(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        session_token="stage30b-tok",
        allow_live_trading=False,
    )
    app = create_app(settings=settings, vault=InMemoryVault(), allow_live_moex=False)
    headers = {"X-Session-Token": "stage30b-tok"}

    with TestClient(app) as client:
        ks = client.post(
            "/api/v1/risk/kill-switch",
            headers=headers,
            json={"active": True, "reason": "QA check"},
        )
        assert ks.status_code == 200

        inbox = client.get("/api/v1/notifications/inbox", headers=headers)
        assert inbox.status_code == 200
        body = inbox.json()
        assert body["unread_count"] >= 1
        assert any("Kill Switch" in it["title"] for it in body["items"])

        prefs = client.put(
            "/api/v1/notifications/preferences",
            headers=headers,
            json={"dnd_enabled": True},
        )
        assert prefs.status_code == 200
        assert prefs.json()["dnd_enabled"] is True

        read_all = client.post(
            "/api/v1/notifications/mark-read",
            headers=headers,
            json={"mark_all": True},
        )
        assert read_all.status_code == 200
        assert read_all.json()["unread_count"] == 0
