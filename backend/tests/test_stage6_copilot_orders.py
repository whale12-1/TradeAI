"""Unit tests for Stage 6 OrderDiff personal ML edge, smarter @selection, and @xray audit."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from src.ai.copilot import (
    SYSTEM_PROMPT_RU,
    ChartContext,
    ChartSelection,
    CopilotChatRequest,
    CopilotService,
    UserChartLevel,
    parse_mentions,
)
from src.ai.tools import ALLOWED_TOOLS, FORBIDDEN_TOOL_NAMES, ToolExecutor
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.db.sqlite import (
    PaperAccount,
    PaperTrade,
    create_sqlite_engine,
    init_sqlite_db,
    make_session_factory,
)
from src.domain.models import Candle, OrderSide, Timeframe
from src.domain.risk_engine import OrderDiffRequest
from src.market_data.moex import MoexIssClient
from src.services.market_hub import MarketHub
from src.services.orders import OrderDiffService


class FakeMetaModel:
    """Fake PersonalMetaModel capturing incoming features for assertions."""

    def __init__(self, *, is_trained: bool = True, win_prob_pct: float = 35.0) -> None:
        self._is_trained = is_trained
        self._win_prob_pct = win_prob_pct
        self.last_features: dict[str, Any] | None = None
        self.calls: int = 0

    @property
    def is_trained(self) -> bool:
        return self._is_trained

    def predict_trade_edge(self, features: dict[str, Any]) -> dict[str, Any] | None:
        self.calls += 1
        self.last_features = dict(features)
        verdict = (
            "STRONG"
            if self._win_prob_pct >= 58.0
            else "WEAK"
            if self._win_prob_pct < 42.0
            else "NEUTRAL"
        )
        return {
            "win_prob_pct": self._win_prob_pct,
            "verdict": verdict,
            "engine": "logreg_cpu",
            "top_factors": [
                {"key": "prev_losses_streak", "label": "Серия убытков", "contribution_pp": -12.4},
                {"key": "hour_msk", "label": "Час входа (МСК)", "contribution_pp": 4.2},
            ],
        }


class FakeXrayService:
    """Fake XrayService returning deterministic KPIs, leaks, What-If, and model status."""

    def __init__(self) -> None:
        self.calls = 0

    def get_summary(self) -> dict[str, Any]:
        self.calls += 1
        return {
            "actual_net_pnl_rub": "-18450.50",
            "win_rate_pct": "38.5",
            "profit_factor": "0.74",
            "total_trades": 26,
            "total_commission_rub": "2140.00",
            "leaks": [
                {
                    "title_ru": "Тильт-входы после 2 убытков подряд",
                    "trades_count": 7,
                    "win_rate_pct": "14.3",
                    "net_pnl_rub": "-14200.00",
                },
                {
                    "title_ru": "Вечерняя сессия (тонкий стакан)",
                    "trades_count": 5,
                    "win_rate_pct": "20.0",
                    "net_pnl_rub": "-6300.00",
                },
            ],
            "what_if": {
                "actual_net_pnl_rub": "-18450.50",
                "filtered_net_pnl_rub": "2049.50",
                "saved_rub": "20500.00",
            },
            "model_status": {
                "status": "TRAINED",
                "engine": "logreg_cpu",
                "val_auc": "0.712",
                "val_pnl_saved_rub": "11800.00",
            },
        }


def _seed_store(market_dir: Path) -> MarketStore:
    store = MarketStore(market_dir)
    base_ts = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    candles: list[Candle] = []
    for idx in range(40):
        px = Decimal("280.00") + Decimal(idx) * Decimal("0.25")
        vol = Decimal("5000000") if 10 <= idx <= 14 else Decimal("1000000")
        candles.append(
            Candle(
                ticker="SBER",
                timeframe=Timeframe.D1,
                ts=base_ts + timedelta(days=idx),
                open=px - Decimal("0.50"),
                high=px + Decimal("1.50"),
                low=px - Decimal("1.20"),
                close=px,
                volume=vol,
            )
        )
    store.upsert_candles(Timeframe.D1, candles)
    return store


def _build_env(
    tmp_path: Path,
    *,
    meta_model: FakeMetaModel | None = None,
    xray_service: FakeXrayService | None = None,
) -> tuple[Any, MarketHub, OrderDiffService, Any, MarketStore]:
    settings = Settings(data_dir=tmp_path)
    engine = create_sqlite_engine(settings.resolved_sqlite_path)
    init_sqlite_db(engine)
    sf = make_session_factory(engine)
    store = _seed_store(settings.resolved_market_dir)
    hub = MarketHub(
        settings=settings,
        session_factory=sf,
        market_store=store,
        moex_client=MoexIssClient(timeout=1.0),
        vault=InMemoryVault(),
        allow_live_moex=False,
    )
    orders = OrderDiffService(hub, sf, meta_model=meta_model)
    return engine, hub, orders, sf, store


def _seed_recent_losses(sf: Any, now_utc: datetime) -> None:
    with sf() as session:
        acc = session.get(PaperAccount, "paper-main")
        if acc is None:
            acc = PaperAccount(
                id="paper-main",
                name="Paper Main",
                currency="RUB",
                cash_rub=Decimal("1000000.00"),
                initial_cash_rub=Decimal("1000000.00"),
                commission_rate_pct=Decimal("0.05"),
            )
            session.add(acc)
            session.flush()
        session.add(
            PaperTrade(
                account_id=acc.id,
                ticker="SBER",
                side="sell",
                quantity=10,
                price=Decimal("285.00"),
                commission_rub=Decimal("1.43"),
                realized_pnl_rub=Decimal("-500.00"),
                executed_at=now_utc - timedelta(minutes=30),
            )
        )
        session.add(
            PaperTrade(
                account_id=acc.id,
                ticker="LKOH",
                side="sell",
                quantity=1,
                price=Decimal("7000.00"),
                commission_rub=Decimal("3.50"),
                realized_pnl_rub=Decimal("-1200.00"),
                executed_at=now_utc - timedelta(minutes=10),
            )
        )
        session.commit()


@pytest.mark.asyncio
async def test_order_diff_personal_meta_low_edge_triggers_warn(tmp_path: Path) -> None:
    meta = FakeMetaModel(is_trained=True, win_prob_pct=35.0)
    engine, _hub, orders, sf, _store = _build_env(tmp_path, meta_model=meta)
    try:
        now_utc = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)  # 12:00 MSK (MAIN)
        _seed_recent_losses(sf, now_utc)

        req = OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("288.00"),
            stop_loss=Decimal("280.00"),
            take_profit=Decimal("305.00"),
            lots=10,
        )
        diff = await orders.create_diff(req, now_utc=now_utc)
        assert diff.personal_meta is not None
        assert diff.personal_meta["win_prob_pct"] == 35.0
        assert diff.personal_meta["verdict"] == "WEAK"

        # Persisted in before_after_json["metrics"]["personal_meta"] and hydrated back
        reloaded = orders.get_diff(diff.id)
        assert reloaded is not None
        assert reloaded.personal_meta == diff.personal_meta

        warn_codes = [c.code for c in diff.checks if c.severity == "WARN"]
        assert "LOW_PERSONAL_EDGE" in warn_codes
        low_edge_check = next(c for c in diff.checks if c.code == "LOW_PERSONAL_EDGE")
        assert "35%" in low_edge_check.message

        # Verify full feature schema forwarded to PersonalMetaModel
        assert meta.last_features is not None
        expected_keys = {
            "session_phase",
            "hour_msk",
            "weekday",
            "asset_class",
            "side",
            "rvol_at_entry",
            "vwap_dist_pct",
            "ema20_dist_pct",
            "market_regime",
            "minutes_since_prev_trade",
            "prev_losses_streak",
            "trades_today_before",
            "commission_to_gross_ratio",
        }
        assert expected_keys.issubset(meta.last_features.keys())
        assert meta.last_features["session_phase"] == "MAIN"
        assert meta.last_features["hour_msk"] == 12
        assert meta.last_features["prev_losses_streak"] == 2
        assert meta.last_features["minutes_since_prev_trade"] == pytest.approx(10.0, abs=0.1)
        assert meta.last_features["trades_today_before"] == 2

        # Approve re-runs _apply_personal_meta (reset cooldown first to allow execution)
        orders.update_risk_settings(cooldown_losses_trigger=10)
        calls_before = meta.calls
        approved = await orders.approve_diff(diff.id, now_utc=now_utc)
        assert meta.calls == calls_before + 1
        assert approved.status == "APPROVED_EXECUTED"
        assert approved.personal_meta is not None
        assert any(c.code == "LOW_PERSONAL_EDGE" for c in approved.checks)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_order_diff_personal_meta_high_edge_no_warn(tmp_path: Path) -> None:
    meta = FakeMetaModel(is_trained=True, win_prob_pct=62.5)
    engine, _hub, orders, _sf, _store = _build_env(tmp_path, meta_model=meta)
    try:
        req = OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("288.00"),
            stop_loss=Decimal("280.00"),
            take_profit=Decimal("305.00"),
            lots=10,
        )
        diff = await orders.create_diff(req, now_utc=datetime(2026, 12, 18, 9, 0, tzinfo=UTC))
        assert diff.personal_meta is not None
        assert diff.personal_meta["win_prob_pct"] == 62.5
        assert diff.personal_meta["verdict"] == "STRONG"
        assert all(c.code != "LOW_PERSONAL_EDGE" for c in diff.checks)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_order_diff_personal_meta_skips_when_untrained(tmp_path: Path) -> None:
    meta = FakeMetaModel(is_trained=False, win_prob_pct=15.0)
    engine, _hub, orders, _sf, _store = _build_env(tmp_path, meta_model=meta)
    try:
        req = OrderDiffRequest(
            ticker="SBER",
            side=OrderSide.BUY,
            entry_price=Decimal("288.00"),
            stop_loss=Decimal("280.00"),
            lots=5,
        )
        diff = await orders.create_diff(req, now_utc=datetime(2026, 12, 18, 9, 0, tzinfo=UTC))
        assert meta.calls == 0
        assert diff.personal_meta is None
        assert all(c.code != "LOW_PERSONAL_EDGE" for c in diff.checks)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_selection_fallback_4_sections_and_annotations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ensure fallback works cleanly even if zone_analyzer module isn't importable
    monkeypatch.setitem(sys.modules, "src.domain.zone_analyzer", None)
    engine, hub, orders, sf, store = _build_env(tmp_path)
    try:
        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            market_store=store,
        )
        ctx = ChartContext(
            ticker="SBER",
            timeframe="1d",
            selection=ChartSelection.model_validate(
                {"from": "2026-10-08", "to": "2026-10-20", "bars_count": 13}
            ),
            user_levels=[
                UserChartLevel(id="lvl-1", price="283.00", label="Мой уровень", kind="support")
            ],
        )
        resp = await copilot.chat(
            CopilotChatRequest(
                message="разбери @selection",
                active_ticker="SBER",
                timeframe="1d",
                chart_context=ctx,
            )
        )
        text = resp.assistant_message.content
        assert "1. Что происходит" in text
        assert "2. Где главный объём (POC) и уровни" in text
        assert "3. Два сценария: удержание / пробой" in text
        assert "4. Главные риски" in text
        assert "POC" in text
        assert "ИИР" in text

        ann_labels = [a.label for a in resp.assistant_message.chart_annotations]
        assert any("Volume POC" in lbl for lbl in ann_labels)
        assert any("Поддержка зоны" in lbl for lbl in ann_labels)
        assert any("Сопротивление зоны" in lbl for lbl in ann_labels)
        assert any("Мой уровень" in lbl for lbl in ann_labels)

        # System prompt instructs LLM on the exact 4-point format
        assert "1. Что происходит" in SYSTEM_PROMPT_RU
        assert "2. Где главный объём (POC) и уровни" in SYSTEM_PROMPT_RU
        assert "3. Два сценария: удержание / пробой" in SYSTEM_PROMPT_RU
        assert "4. Главные риски" in SYSTEM_PROMPT_RU
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_selection_uses_zone_analyzer_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @dataclass
    class FakeZoneAnalysis:
        ticker: str = "SBER"
        timeframe: str = "1d"
        from_ts: str = "2026-10-08T00:00:00+00:00"
        to_ts: str = "2026-10-20T00:00:00+00:00"
        bars_count: int = 13
        duration_label_ru: str = "13 дн."
        open: str = "282.00"
        close: str = "286.50"
        change_rub: str = "4.50"
        change_pct: str = "1.60"
        high: str = "288.00"
        low: str = "281.00"
        range_pct: str = "2.49"
        close_position_pct: str = "78.6"
        pattern_type: str = "accumulation"
        pattern_label_ru: str = "Накопление у верхней границы"
        pattern_facts: tuple[str, ...] = ("Объём вырос на 45% к базе.",)
        total_volume: str = "30000000"
        avg_volume: str = "2307692"
        baseline_volume: str = "1500000"
        vol_ratio: str = "1.54"
        volume_poc_price: str = "284.20"
        volume_trend: str = "rising"
        volume_trend_label_ru: str = "растущий объём"
        support_level: str = "281.50"
        resistance_level: str = "287.90"
        ema20: str = "283.10"
        ema50: str = "280.40"
        ema_context_ru: str = "цена выше EMA20 и EMA50"
        vwap: str = "284.50"
        vwap_dist_pct: str = "0.70"
        rsi14_start: str = "48.2"
        rsi14_end: str = "61.4"
        atr14: str = "3.10"
        move_in_atr: str = "1.45"
        chart_annotations: tuple[dict[str, str], ...] = ()
        cnn_analogues_summary: dict[str, Any] | None = None

    fake_mod = types.ModuleType("src.domain.zone_analyzer")
    fake_mod.analyze_zone = lambda *args, **kwargs: FakeZoneAnalysis()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "src.domain.zone_analyzer", fake_mod)

    engine, hub, orders, sf, store = _build_env(tmp_path)
    try:
        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            market_store=store,
        )
        ctx = ChartContext(
            ticker="SBER",
            timeframe="1d",
            selection=ChartSelection.model_validate({"from": "2026-10-08", "to": "2026-10-20"}),
        )
        resp = await copilot.chat(
            CopilotChatRequest(message="@selection", active_ticker="SBER", chart_context=ctx)
        )
        text = resp.assistant_message.content
        assert "Накопление у верхней границы" in text
        assert "284,20 ₽" in text
        assert "281,50 ₽" in text
        assert "287,90 ₽" in text
        assert "48,2" in text and "61,4" in text
        assert "284,50 ₽" in text
        assert "1,45× ATR(14)" in text
        ann_map = {
            a.label.split(" (")[0]: a.price for a in resp.assistant_message.chart_annotations
        }
        assert ann_map["Volume POC"] == "284.20"
        assert ann_map["Поддержка зоны"] == "281.50"
        assert ann_map["Сопротивление зоны"] == "287.90"
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_xray_mentions_and_queries(tmp_path: Path) -> None:
    parsed = parse_mentions("покажи @xray @аудит @утечки @audit @рентген")
    assert parsed.wants_xray is True
    assert parsed.raw == ["@xray"]

    xray = FakeXrayService()
    engine, hub, orders, sf, store = _build_env(tmp_path, xray_service=xray)
    try:
        copilot = CopilotService(
            session_factory=sf,
            market_hub=hub,
            order_service=orders,
            market_store=store,
            xray_service=xray,
        )

        # Explicit @xray mention
        r1 = await copilot.chat(CopilotChatRequest(message="@xray"))
        assert xray.calls == 1
        assert any(t.tool == "get_account_xray_audit" for t in r1.assistant_message.tool_trace)
        text = r1.assistant_message.content
        assert "-18 450,50 ₽" in text
        assert "38,5%" in text
        assert "0,74" in text
        assert "Тильт-входы после 2 убытков подряд" in text
        assert "What-If" in text
        assert "20 500,00 ₽" in text
        assert "TRAINED" in text

        # Natural Russian phrase
        r2 = await copilot.chat(CopilotChatRequest(message="где я теряю деньги?"))
        assert xray.calls == 2
        assert any(t.tool == "get_account_xray_audit" for t in r2.assistant_message.tool_trace)
        assert "Главные утечки" in r2.assistant_message.content
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_ai_to_money_wall_intact(tmp_path: Path) -> None:
    assert "get_account_xray_audit" in ALLOWED_TOOLS
    engine, hub, orders, _sf, store = _build_env(tmp_path)
    try:
        executor = ToolExecutor(
            market_hub=hub,
            order_service=orders,
            market_store=store,
            xray_service=FakeXrayService(),
        )
        for name in sorted(FORBIDDEN_TOOL_NAMES):
            res = await executor.execute(name, {"ticker": "SBER", "side": "buy", "lots": 1})
            assert res.trace.status == "blocked", f"{name} must remain blocked"
            assert res.payload.get("blocked") is True
        assert orders.list_trades() == []
    finally:
        engine.dispose()
