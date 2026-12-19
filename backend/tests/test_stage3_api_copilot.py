"""Stage 3 integration tests: ML/Backtest REST API, STOP_IN_NOISE, Chart↔Copilot."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from src.ai.tools import ToolExecutor
from src.api.app import create_app
from src.core.config import Settings
from src.core.vault import InMemoryVault
from src.db.market_store import MarketStore
from src.domain.models import Candle, OrderSide, Timeframe
from src.domain.risk_engine import OrderDiffRequest


def _make_daily_candles(
    ticker: str,
    count: int = 160,
    start_price: Decimal = Decimal("280.00"),
    *,
    drift: Decimal = Decimal("0.25"),
    vol_pct: Decimal = Decimal("0.015"),
) -> list[Candle]:
    base_dt = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    candles: list[Candle] = []
    price = start_price
    for i in range(count):
        ts = base_dt + timedelta(days=i)
        wave = Decimal(str(((i % 7) - 3) * 0.4))
        open_px = price
        close_px = (open_px + drift + wave).quantize(Decimal("0.01"))
        if close_px <= Decimal("1.00"):
            close_px = Decimal("1.00")
        spread = (max(open_px, close_px) * vol_pct).quantize(Decimal("0.01"))
        high_px = max(open_px, close_px) + spread
        low_px = max(Decimal("0.50"), min(open_px, close_px) - spread)
        candles.append(
            Candle(
                ticker=ticker,
                timeframe=Timeframe.D1,
                ts=ts,
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
                volume=Decimal(str(1_000_000 + (i % 5) * 200_000)),
            )
        )
        price = close_px
    return candles


def _build_test_client(tmp_path: Path) -> tuple[TestClient, MarketStore]:
    market_dir = tmp_path / "market"
    models_dir = tmp_path / "models"
    store = MarketStore(market_dir)
    all_candles: list[Candle] = []
    all_candles.extend(_make_daily_candles("SBER", 180, Decimal("280.00"), drift=Decimal("0.15")))
    all_candles.extend(_make_daily_candles("LKOH", 180, Decimal("6800.00"), drift=Decimal("2.50")))
    all_candles.extend(_make_daily_candles("YDEX", 180, Decimal("3800.00"), drift=Decimal("1.80")))
    all_candles.extend(_make_daily_candles("IMOEX", 180, Decimal("2700.00"), drift=Decimal("1.20")))
    store.upsert_candles(Timeframe.D1, all_candles)

    cfg = Settings(
        data_dir=tmp_path,
        sqlite_path=tmp_path / "test.db",
        market_dir=market_dir,
        models_dir=models_dir,
        session_token=None,
    )
    app = create_app(
        cfg,
        vault=InMemoryVault(),
        market_store=store,
        allow_live_moex=False,
    )
    return TestClient(app), store


def test_ml_and_backtest_endpoints(tmp_path: Path) -> None:
    client, _store = _build_test_client(tmp_path)
    with client:
        # Static routes must match cleanly before /{ticker}/diagnostics
        reg_resp = client.get("/api/v1/ml/regimes")
        assert reg_resp.status_code == 200
        regimes = reg_resp.json()
        assert isinstance(regimes, list)
        tickers = {r["ticker"] for r in regimes}
        assert {"SBER", "LKOH", "YDEX", "IMOEX"}.issubset(tickers)

        corr_resp = client.get("/api/v1/ml/portfolio-diagnostics")
        assert corr_resp.status_code == 200
        corr_body = corr_resp.json()
        assert "matrix" in corr_body
        assert "diversification_warning" in corr_body

        diag_resp = client.get("/api/v1/ml/SBER/diagnostics?stop_loss=298.00&side=buy")
        assert diag_resp.status_code == 200
        diag = diag_resp.json()
        assert diag["ticker"] == "SBER"
        assert diag["regime"] is not None
        assert diag["analogues"]["horizons"]
        assert diag["stop_noise"] is not None
        assert "safe_stop_price" in diag["stop_noise"]

        # Backtest strategies + run
        strat_resp = client.get("/api/v1/backtest/strategies")
        assert strat_resp.status_code == 200
        strat_ids = {s["id"] for s in strat_resp.json()}
        assert {
            "ema_cross",
            "rsi_pullback",
            "volume_breakout",
            "bollinger_mean_reversion",
            "vwap_reversion",
            "orb_breakout",
            "rvol_momentum",
        } == strat_ids

        bt_resp = client.post(
            "/api/v1/backtest/run",
            json={
                "ticker": "YDEX",
                "strategy": "rsi_pullback",
                "period_years": 1,
                "skip_high_vol_stress": True,
            },
        )
        assert bt_resp.status_code == 200
        bt = bt_resp.json()
        assert bt["ticker"] == "YDEX"
        assert bt["strategy"] == "rsi_pullback"
        assert bt["bars_count"] > 0
        assert len(bt["equity_curve"]) > 0


async def test_order_diff_stop_in_noise_warn_and_legacy_sign(tmp_path: Path) -> None:
    client, _store = _build_test_client(tmp_path)
    with client:
        order_service = client.app.state.order_service  # type: ignore[attr-defined]
        # Extremely tight stop right below entry -> high noise hit probability (> 55%)
        tight_diff = await order_service.create_diff(
            OrderDiffRequest(
                ticker="SBER",
                side=OrderSide.BUY,
                entry_price=Decimal("300.00"),
                stop_loss=Decimal("299.00"),
                take_profit=Decimal("320.00"),
                lots=1,
            )
        )
        assert tight_diff.stop_distance_pct is not None
        assert tight_diff.stop_distance_pct < Decimal("0")
        assert tight_diff.stop_noise_prob_pct is not None
        assert tight_diff.safe_stop_price is not None
        assert tight_diff.safe_stop_price < Decimal("300.00")
        check_codes = {c.code: c.severity for c in tight_diff.checks}
        assert check_codes.get("STOP_IN_NOISE") == "WARN"
        assert tight_diff.verdict in {"WARN", "BLOCK"}


def test_copilot_chart_context_annotations_and_wall(tmp_path: Path) -> None:
    client, _store = _build_test_client(tmp_path)
    with client:
        # 1. @ml analogues + regime
        r_ml = client.post(
            "/api/v1/copilot/chat",
            json={
                "message": "на что сейчас похож @SBER?",
                "active_ticker": "SBER",
                "timeframe": "1d",
            },
        )
        assert r_ml.status_code == 200
        a_ml = r_ml.json()["assistant_message"]
        assert any(t["tool"] == "analyze_position_analogues" for t in a_ml["tool_trace"])
        assert a_ml["ml_summary"] is not None

        # 2. @regimes
        r_reg = client.post(
            "/api/v1/copilot/chat",
            json={"message": "какой режим рынка?", "active_ticker": "SBER", "timeframe": "1d"},
        )
        assert r_reg.status_code == 200
        assert any(
            t["tool"] == "get_market_regime"
            for t in r_reg.json()["assistant_message"]["tool_trace"]
        )

        # 3. @selection with chart_context
        r_sel = client.post(
            "/api/v1/copilot/chat",
            json={
                "message": "разбери @selection",
                "active_ticker": "SBER",
                "timeframe": "1d",
                "chart_context": {
                    "ticker": "SBER",
                    "timeframe": "1d",
                    "selection": {
                        "from": "2025-05-01",
                        "to": "2025-05-20",
                        "bars_count": 20,
                    },
                    "user_levels": [
                        {
                            "id": "lvl-1",
                            "price": "275.00",
                            "label": "Поддержка",
                            "kind": "support",
                        }
                    ],
                },
            },
        )
        assert r_sel.status_code == 200
        a_sel = r_sel.json()["assistant_message"]
        assert any(t["tool"] == "inspect_chart_selection" for t in a_sel["tool_trace"])
        assert len(a_sel["chart_annotations"]) >= 2

        # 4. Bind stop to user support level + produce DRAFT OrderDiff + noise annotation
        r_ord = client.post(
            "/api/v1/copilot/chat",
            json={
                "message": (
                    "привяжи стоп к моему уровню поддержки и собери заявку на @SBER с риском 1%"
                ),
                "active_ticker": "SBER",
                "timeframe": "1d",
                "chart_context": {
                    "ticker": "SBER",
                    "timeframe": "1d",
                    "user_levels": [
                        {
                            "id": "lvl-sup",
                            "price": "275.00",
                            "label": "Поддержка",
                            "kind": "support",
                        }
                    ],
                },
            },
        )
        assert r_ord.status_code == 200
        a_ord = r_ord.json()["assistant_message"]
        assert a_ord["order_diff"] is not None
        assert a_ord["order_diff"]["status"] == "DRAFT"
        assert Decimal(a_ord["order_diff"]["stop_loss"]) == Decimal("275.00")
        assert Decimal(a_ord["order_diff"]["stop_distance_pct"]) < Decimal("0")
        assert any(ann["kind"] == "noise_bound" for ann in a_ord["chart_annotations"])

        # 5. Backtest via Copilot
        r_bt = client.post(
            "/api/v1/copilot/chat",
            json={
                "message": "прогони бэктест RSI на @YDEX",
                "active_ticker": "YDEX",
                "timeframe": "1d",
            },
        )
        assert r_bt.status_code == 200
        a_bt = r_bt.json()["assistant_message"]
        assert a_bt["backtest_summary"] is not None
        assert a_bt["backtest_summary"]["strategy"] == "rsi_pullback"

        # 6. History hydration preserves chart_annotations
        hist_resp = client.get("/api/v1/copilot/history")
        assert hist_resp.status_code == 200
        hist = hist_resp.json()
        assert any(m.get("chart_annotations") for m in hist if m["role"] == "assistant")

        # 7. AI-to-Money wall still blocks direct order execution
        executor = ToolExecutor(
            market_hub=client.app.state.hub,  # type: ignore[attr-defined]
            order_service=client.app.state.order_service,  # type: ignore[attr-defined]
        )
        import asyncio

        blocked = asyncio.run(executor.execute("place_order", {"ticker": "SBER", "lots": 1}))
        assert blocked.trace.status == "blocked"
