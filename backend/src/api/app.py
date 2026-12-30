"""FastAPI application factory, REST endpoints, and live WebSocket `/ws/market`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from src.ai.copilot import CopilotService
from src.ai.dataset import LoRADatasetBuilder
from src.ai.llm_client import chat_once, has_inference_target
from src.ai.model_hub import ModelHub
from src.api.auth import SessionAuthMiddleware, verify_websocket_auth
from src.api.routers.ai import create_ai_router
from src.api.routers.ai_operator import create_ai_operator_router
from src.api.routers.ai_workspace import create_ai_workspace_router
from src.api.routers.alerts import create_alerts_router
from src.api.routers.backtest import create_backtest_router
from src.api.routers.bonds import create_bonds_router
from src.api.routers.bootstrap import create_bootstrap_router
from src.api.routers.bots import create_bots_router
from src.api.routers.broker import create_broker_router
from src.api.routers.calendar import create_calendar_router
from src.api.routers.chart import create_chart_router
from src.api.routers.copilot import create_copilot_router
from src.api.routers.diagnostics import create_diagnostics_router
from src.api.routers.dom import create_dom_router
from src.api.routers.intraday import create_intraday_router
from src.api.routers.journal_dataset import create_journal_dataset_router
from src.api.routers.market import create_market_router
from src.api.routers.mcp import create_mcp_router
from src.api.routers.ml import create_ml_router
from src.api.routers.models import create_models_router
from src.api.routers.modules import create_modules_router
from src.api.routers.news import create_news_router
from src.api.routers.notifications import create_notifications_router
from src.api.routers.options import create_options_router
from src.api.routers.oto import create_oto_router
from src.api.routers.plugins import create_plugins_router
from src.api.routers.pocket import create_pocket_router
from src.api.routers.proxy_settings import create_proxy_settings_router
from src.api.routers.quant import create_quant_router
from src.api.routers.quik import create_quik_router
from src.api.routers.replay import create_replay_router
from src.api.routers.risk_orders import create_risk_orders_router
from src.api.routers.transactions import create_transactions_router
from src.api.routers.xray import create_xray_router
from src.bots.runner import BotRunnerService
from src.brokers.base import BrokerAuthError, BrokerConnectionInfo, BrokerError, ReadOnlyBrokerError
from src.core.config import Settings, get_settings
from src.core.logging import configure_logging, redact_secrets
from src.core.modules import ModuleRegistry
from src.core.proxy import clear_proxy_endpoint_provider, set_proxy_endpoint_provider
from src.core.storage import StorageManager
from src.core.tls import configure_windows_truststore
from src.core.vault import KeyringVault, TokenVault, VaultError
from src.db.blackbox_store import BlackBoxStore
from src.db.bot_store import init_bot_db
from src.db.market_store import MarketStore
from src.db.quik_store import init_quik_db
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import BrokerMode, Orderbook, OrderSide, PortfolioSummary, Quote, Timeframe
from src.market_data.bonds import BondsService
from src.market_data.moex import MoexIssClient
from src.market_data.moex_wide import WideMarketFeed
from src.mcp.server import McpReadOnlyServer
from src.ml.diagnostics import MlDiagnosticsService
from src.ml.meta_model import PersonalMetaModel
from src.options.chain_service import OptionsChainService
from src.options.iv_collector import OptionsIvCollector
from src.plugins.manager import PluginManager
from src.services.ai_advisor import AiAdvisor
from src.services.ai_operator import AiOperatorService
from src.services.ai_playbooks import AiPlaybookService
from src.services.ai_widgets import AiWidgetService
from src.services.alerts import AlertService
from src.services.backtest import BacktestService
from src.services.bonds_analytics import BondsAnalyticsService
from src.services.bootstrap import BootstrapService
from src.services.calendar import CalendarService
from src.services.chart import ChartService
from src.services.conditional_orders import ConditionalOrderService
from src.services.diagnostics_bundle import DiagnosticsBundleService
from src.services.forward_telemetry import ForwardTestTelemetryService
from src.services.hardware import HardwareTelemetryService
from src.services.journal import JournalService
from src.services.journal_unified import UnifiedJournalService
from src.services.market_hub import MarketHub
from src.services.news_intelligence import NewsIntelligenceService, has_rumor_marker
from src.services.news_radar import NewsRadarService
from src.services.news_sources import NewsSourceRegistryService
from src.services.notification_center import NotificationCenterService
from src.services.notifications import NotificationService
from src.services.orders import OrderDiffService
from src.services.oto_orders import OtoOrderService
from src.services.post_trade import PostTradeService
from src.services.preferences import PreferencesService
from src.services.proxy_settings import ProxySettingsService
from src.services.quant_investigator import QuantInvestigatorService
from src.services.reconciliation import ReconciliationService
from src.services.recorder import BlackBoxRecorder
from src.services.replay import BarReplayService
from src.services.research_docs import ResearchDocsService
from src.services.screener import ScreenerService
from src.services.screener_presets import ScreenerPresetService
from src.services.soak_health import SoakHealthService
from src.services.trader_rules import AiFeedbackService, TraderRulesService
from src.services.transaction_pocket import TransactionPocketService
from src.services.transactions import TransactionLogService
from src.services.xray import XrayService

logger = logging.getLogger(__name__)

APP_VERSION = "0.1.0"
CORS_ORIGINS = [
    "http://127.0.0.1:1420",
    "http://localhost:1420",
    "tauri://localhost",
    "http://tauri.localhost",
]


class BrokerConnectRequest(BaseModel):
    token: str = Field(min_length=1)
    preferred_mode: BrokerMode | None = None


class BrokerModeRequest(BaseModel):
    mode: BrokerMode
    confirm_phrase: str | None = None


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str | None = None


async def _maybe_autoconnect_tinvest_from_env(
    cfg: Settings,
    hub: MarketHub,
    vault: TokenVault,
) -> None:
    """Auto-connect tinvest_sandbox/tinvest_readonly from env/.env when vault is empty.

    Security invariant: ``tinvest_live`` is STRICTLY FORBIDDEN from reading tokens
    out of ``.env`` or environment variables — it may only use DPAPI ``vault``.
    """
    raw_mode = (cfg.default_broker_mode or "paper").strip().lower()
    if raw_mode == BrokerMode.TINVEST_LIVE.value:
        logger.debug("[startup] Skipping .env token auto-connect for tinvest_live (DPAPI only).")
        return
    if raw_mode not in (BrokerMode.TINVEST_SANDBOX.value, BrokerMode.TINVEST_READONLY.value):
        return
    target_mode = BrokerMode(raw_mode)
    from src.core.vault import vault_key_for_mode

    vault_key = vault_key_for_mode(target_mode)
    existing = vault.get_token(vault_key)
    token = (existing or "").strip()
    if not token:
        env_token = os.environ.get("TRADECURSOR_TINVEST_TOKEN", "").strip()
        if not env_token:
            env_file = cfg.data_dir.parent / "backend" / ".env"
            if env_file.is_file():
                try:
                    for line in env_file.read_text(encoding="utf-8").splitlines():
                        stripped = line.strip()
                        if stripped.startswith("TRADECURSOR_TINVEST_TOKEN="):
                            env_token = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                            break
                except OSError:
                    env_token = ""
        token = env_token
    if not token:
        return
    try:
        info = await hub.connect_tinvest(token, preferred_mode=target_mode)
        equity_str = "—"
        account_id = info.account_id
        if target_mode == BrokerMode.TINVEST_SANDBOX:
            adapter = hub._tinvest_adapters.get(BrokerMode.TINVEST_SANDBOX)
            if adapter is not None:
                if not account_id:
                    account_id = await adapter.open_sandbox_account("TradeCursor Sandbox")
                    await adapter.sandbox_pay_in(Decimal("1000000.00"))
                portfolio = await adapter.get_portfolio()
                equity_str = f"{portfolio.total_equity_rub} RUB"
        logger.info(
            "[startup] T-Invest %s connected (account=%s, equity=%s)",
            target_mode.value,
            account_id or "none",
            equity_str,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[startup] T-Invest %s auto-connect skipped: %s",
            target_mode.value,
            redact_secrets(str(exc)),
        )


def create_app(
    settings: Settings | None = None,
    *,
    vault: TokenVault | None = None,
    market_store: MarketStore | None = None,
    moex_client: MoexIssClient | None = None,
    tinvest_transport: httpx.AsyncBaseTransport | None = None,
    allow_live_moex: bool = True,
) -> FastAPI:
    """Create and configure a TradeCursor FastAPI application instance."""
    configure_logging()
    configure_windows_truststore()
    cfg = settings or get_settings()

    engine = create_sqlite_engine(cfg.resolved_sqlite_path)
    init_sqlite_db(engine)
    init_quik_db(engine)
    init_bot_db(engine)
    session_factory = make_session_factory(engine)
    module_registry = ModuleRegistry(session_factory)
    storage_manager = StorageManager(cfg.data_dir, module_registry)

    resolved_store = market_store or MarketStore(cfg.resolved_market_dir)
    resolved_moex = moex_client or MoexIssClient(
        base_url=cfg.moex_base_url,
        timeout=4.0,
        allow_insecure_http_fallback=cfg.moex_allow_http_fallback,
    )
    resolved_vault = vault or KeyringVault(service_name="TradeCursor")
    proxy_settings_service = ProxySettingsService(
        session_factory,
        resolved_vault,
        moex_base_url=cfg.moex_base_url,
    )
    set_proxy_endpoint_provider(proxy_settings_service.get_endpoint)

    hub = MarketHub(
        settings=cfg,
        session_factory=session_factory,
        market_store=resolved_store,
        moex_client=resolved_moex,
        vault=resolved_vault,
        tinvest_transport=tinvest_transport,
        allow_live_moex=allow_live_moex,
    )
    hub.set_module_enabled_check(module_registry.is_enabled)
    ml_service = MlDiagnosticsService(
        market_store=resolved_store,
        models_dir=cfg.resolved_models_dir / "ml",
    )
    meta_model = PersonalMetaModel(models_dir=cfg.resolved_models_dir / "ml")
    xray_service = XrayService(
        session_factory=session_factory,
        market_store=resolved_store,
        market_hub=hub,
        meta_model=meta_model,
        ml_service=ml_service,
    )
    backtest_service = BacktestService(
        market_store=resolved_store,
        ml_service=ml_service,
    )
    news_llm_holder: dict[str, Any] = {}
    seen_news_shocks: set[str] = set()
    seen_news_shocks_order: deque[str] = deque(maxlen=512)

    def _on_news_item(view: Any) -> None:
        """Push critical (HIGH shock) non-rumor news into the multi-client WS ring buffer."""
        if getattr(view, "shock_level", "") != "HIGH" or view.id in seen_news_shocks:
            return
        if has_rumor_marker(str(getattr(view, "title", "")), str(getattr(view, "summary", ""))):
            return
        if len(seen_news_shocks_order) == seen_news_shocks_order.maxlen:
            evicted = seen_news_shocks_order.popleft()
            seen_news_shocks.discard(evicted)
        seen_news_shocks_order.append(view.id)
        seen_news_shocks.add(view.id)
        hub.push_news_shock_event(
            {
                "id": view.id,
                "title": view.title,
                "sentiment": view.sentiment,
                "impact_score": view.impact_score,
                "shock_level": view.shock_level,
                "category": view.category,
                "tickers": list(view.tickers),
                "primary_source": view.primary_source,
                "url": view.url,
                "classified_by": view.classified_by,
                "verification_status": "OFFICIAL",
                "ts_published_utc": view.ts_published_utc.isoformat(),
            }
        )

    notification_center_holder: dict[str, NotificationCenterService] = {}

    def _on_verified_story(story: dict[str, Any]) -> None:
        """Push verified high-impact stories strictly (never RUMOR_OR_OPINION) to WS shocks."""
        ver_status = str(story.get("verification_status") or "")
        if ver_status not in ("OFFICIAL", "CORROBORATED"):
            return
        center = notification_center_holder.get("center")
        if center is not None:
            with contextlib.suppress(Exception):
                center.publish_verified_news(story)
        sid = str(story.get("story_id") or "")
        if not sid or sid in seen_news_shocks:
            return
        try:
            imp = Decimal(str(story.get("impact_score") or "0"))
        except Exception:  # noqa: BLE001
            imp = Decimal("0")
        if imp < Decimal("65"):
            return
        if len(seen_news_shocks_order) == seen_news_shocks_order.maxlen:
            evicted = seen_news_shocks_order.popleft()
            seen_news_shocks.discard(evicted)
        seen_news_shocks_order.append(sid)
        seen_news_shocks.add(sid)
        hub.push_news_shock_event(
            {
                "id": sid,
                "title": str(story.get("canonical_title") or ""),
                "sentiment": str(story.get("sentiment") or "NEUTRAL"),
                "impact_score": str(story.get("impact_score") or "0"),
                "shock_level": "HIGH",
                "category": str(story.get("event_type") or "MARKET"),
                "tickers": list(story.get("tickers") or []),
                "primary_source": str(story.get("primary_source_name") or ""),
                "url": str(story.get("primary_url") or ""),
                "classified_by": "verified_rules",
                "verification_status": ver_status,
                "ts_published_utc": str(story.get("first_seen_utc") or ""),
            }
        )

    async def _news_llm_caller(prompt: str) -> str:
        res = await chat_once(
            news_llm_holder.get("model_hub"),
            "Ты классификатор финансовых новостей MOEX. Отвечай только JSON.",
            prompt,
            timeout=4.0,
        )
        if res is None:
            raise RuntimeError("LLM unavailable")
        return res[0]

    news_radar = NewsRadarService(
        session_factory=session_factory,
        market_store=resolved_store,
        moex_base_url=cfg.moex_base_url,
        is_enabled_check=lambda: module_registry.is_enabled("news_blackbox"),
        on_new_item=_on_news_item,
        llm_caller_provider=lambda: (
            _news_llm_caller if has_inference_target(news_llm_holder.get("model_hub")) else None
        ),
    )
    news_source_registry = NewsSourceRegistryService(
        session_factory=session_factory,
        resolve_dns=allow_live_moex,
    )

    def _get_my_tickers() -> set[str]:
        tickers: set[str] = set()
        with contextlib.suppress(Exception):
            summary = hub.paper_broker.build_portfolio_summary()
            for pos in summary.positions:
                if pos.ticker:
                    tickers.add(pos.ticker.upper())
        with contextlib.suppress(Exception):
            for t in getattr(hub, "_watched_tickers", ()):
                if t:
                    tickers.add(str(t).upper())
        return tickers

    news_intelligence = NewsIntelligenceService(
        session_factory=session_factory,
        source_registry=news_source_registry,
        market_store=resolved_store,
        my_tickers_provider=_get_my_tickers,
        on_verified_story=_on_verified_story,
    )
    blackbox_store = BlackBoxStore(cfg.resolved_blackbox_dir)
    recorder = BlackBoxRecorder(
        store=blackbox_store,
        market_store=resolved_store,
        market_hub=hub,
        news_radar=news_radar,
        is_enabled_check=lambda: module_registry.is_enabled("news_blackbox"),
    )
    order_service = OrderDiffService(
        hub,
        session_factory,
        ml_service=ml_service,
        meta_model=meta_model,
        news_radar=news_radar,
    )
    chart_service = ChartService(session_factory, resolved_store)
    bonds_service = BondsService(
        cfg.resolved_market_dir,
        moex_base_url=cfg.moex_base_url,
    )
    hub.set_paper_bond_lookup(bonds_service.get_bond)
    bonds_analytics_service = BondsAnalyticsService(
        bonds_service,
        moex_base_url=cfg.moex_base_url,
        allow_live_fetch=allow_live_moex,
    )
    unified_journal_service = UnifiedJournalService(session_factory)
    wide_feed = WideMarketFeed(
        cfg.resolved_market_dir,
        moex_base_url=cfg.moex_base_url,
        bonds_service=bonds_service,
    )
    hub.set_wide_feed(wide_feed)
    hardware_service = HardwareTelemetryService()
    notification_service = NotificationService(
        session_factory=session_factory,
        vault=resolved_vault,
        market_hub=hub,
    )
    notification_center = NotificationCenterService(
        session_factory=session_factory,
        market_hub=hub,
        legacy_notifications=notification_service,
        my_tickers_provider=_get_my_tickers,
    )
    notification_center_holder["center"] = notification_center
    notification_service._on_drift_event = lambda bot_id, prio, title, body: (
        notification_center.bridge_bot_event(
            bot_id=bot_id,
            title=title,
            body=body,
            priority="P0" if prio == "P0" else "P1",
        )
    )
    hub.set_notification_service(notification_service)

    def _on_transaction_broadcast(tx_payload: dict[str, Any]) -> None:
        hub.push_transaction_event(tx_payload)
        with contextlib.suppress(Exception):
            notification_center.bridge_transaction_event(tx_payload)

    transaction_service = TransactionLogService(
        session_factory,
        broadcast_callback=_on_transaction_broadcast,
    )
    hub.set_transaction_service(transaction_service)
    order_service.set_transaction_service(transaction_service)
    conditional_service = ConditionalOrderService(
        session_factory=session_factory,
        market_hub=hub,
        order_service=order_service,
        is_module_enabled=module_registry.is_enabled,
        notification_service=notification_service,
    )
    conditional_service.set_transaction_service(transaction_service)
    order_service.set_conditional_service(conditional_service)
    hub.set_conditional_evaluator(conditional_service.evaluate_conditional_orders)
    hub.set_conditional_cancel_all(conditional_service.cancel_all)
    oto_service = OtoOrderService(
        session_factory=session_factory,
        market_hub=hub,
        order_service=order_service,
        transaction_service=transaction_service,
        notification_service=notification_service,
    )
    order_service.set_oto_service(oto_service)
    hub.set_oto_order_callback(oto_service.on_order_update)
    hub.set_oto_disarm_all(oto_service.disarm_all)
    forward_telemetry_service = ForwardTestTelemetryService(session_factory)
    pocket_service = TransactionPocketService(
        session_factory, hub, order_service, notification_service
    )
    pocket_service.set_transaction_service(transaction_service)
    preferences_service = PreferencesService(session_factory)
    screener_presets_service = ScreenerPresetService(session_factory)

    def _options_iv_provider(symbol: str) -> Decimal | None:
        sym = symbol.upper().strip()
        try:
            radar = options_iv_collector.get_iv_radar()
            rows = radar.get("items") if isinstance(radar, dict) else []
            for row in rows or []:
                if str(row.get("underlying") or "").upper() == sym:
                    val = row.get("atm_iv_pct")
                    if val is not None:
                        dec = Decimal(str(val))
                        if dec > Decimal("0"):
                            return dec
        except Exception:  # noqa: BLE001
            return None
        return None

    def _on_alert_event(event_payload: dict[str, Any]) -> None:
        hub.push_alert_event(event_payload)
        notification_service.bridge_alert(event_payload)
        with contextlib.suppress(Exception):
            notification_center.bridge_alert_event(event_payload)

    alert_service = AlertService(
        session_factory=session_factory,
        market_hub=hub,
        market_store=resolved_store,
        event_callback=_on_alert_event,
        iv_provider=_options_iv_provider,
    )
    reconciliation_service = ReconciliationService(
        session_factory=session_factory,
        market_hub=hub,
        conditional_service=conditional_service,
        oto_service=oto_service,
    )
    hub.set_on_broker_recovered(
        lambda: reconciliation_service.reconcile(trigger="broker_recovered")
    )
    order_service.set_reconciliation_service(reconciliation_service)

    def _diagnostic_ml_score_provider(ticker: str, ctx: Any) -> Decimal | None:
        """Read-only ML probability metadata provider (never blocks bot entries)."""
        try:
            pred = meta_model.predict_trade_edge(
                {
                    "ticker": ticker.upper(),
                    "session_phase": getattr(ctx, "session", "main"),
                    "rvol_at_entry": getattr(ctx, "rvol", None),
                }
            )
            if isinstance(pred, dict) and pred.get("win_prob_pct") is not None:
                return Decimal(str(pred["win_prob_pct"])) / Decimal("100")
        except Exception:  # noqa: BLE001
            return None
        return None

    def _bot_regime_provider(ticker: str) -> dict[str, str] | None:
        """Read-only causal market regime provider for live bot signal metadata."""
        try:
            reg = ml_service.get_ticker_regime(ticker)
            if reg is None:
                return None
            return {"regime_id": str(reg.regime), "label_ru": str(reg.label_ru)}
        except Exception:  # noqa: BLE001
            return None

    async def _paper_bot_order_handler(signal_payload: dict[str, Any]) -> dict[str, Any]:
        """AI-to-Money Wall: PAPER/SANDBOX bots route strictly via Paper/Sandbox + RiskEngine."""
        if hub.is_trading_halted():
            return {"status": "PAPER_BLOCKED", "order_diff_id": None}
        active_mode = hub.active_mode
        if active_mode not in (BrokerMode.PAPER, BrokerMode.TINVEST_SANDBOX):
            status = (
                "LIVE_WALL_BLOCKED"
                if active_mode == BrokerMode.TINVEST_LIVE
                else "READONLY_BLOCKED"
            )
            return {"status": status, "order_diff_id": None}

        is_long = signal_payload.get("direction") == "LONG"
        side = OrderSide.BUY if is_long else OrderSide.SELL
        exec_mode = str(signal_payload.get("execution_mode") or "market_open")
        entry_raw = signal_payload.get("entry_price")
        sl_raw = signal_payload.get("stop_loss")
        tp_raw = signal_payload.get("take_profit")
        order_type = "LIMIT" if (exec_mode == "limit_pullback" and entry_raw) else "MARKET"

        from src.bots.runner import compute_one_r_lots
        from src.domain.instruments import get_instrument_spec

        ticker_sym = str(signal_payload["ticker"]).upper()
        spec = get_instrument_spec(ticker_sym)
        equity_rub = Decimal("1000000.00")
        with contextlib.suppress(Exception):
            port = await hub.active_broker.get_portfolio()
            eq = getattr(port, "total_equity_rub", None) or getattr(port, "equity", None)
            if eq is not None and eq > Decimal("0"):
                equity_rub = eq
        risk_pct = Decimal(str(signal_payload.get("risk_pct") or "1.00"))
        ml_mult = Decimal(str(signal_payload.get("ml_size_mult") or "1"))
        vol_scale = Decimal(str(signal_payload.get("vol_scale") or "1"))
        max_vol_scale = Decimal(str(signal_payload.get("max_vol_scale") or "2.50"))
        ref_entry = Decimal(str(entry_raw)) if entry_raw else Decimal("0")
        ref_sl = Decimal(str(sl_raw)) if sl_raw else Decimal("0")
        sized_lots = compute_one_r_lots(
            equity_rub=equity_rub,
            risk_pct=risk_pct,
            entry_price=ref_entry,
            stop_loss=ref_sl,
            spec=spec,
            ml_size_mult=ml_mult,
            vol_scale=vol_scale,
            max_vol_scale=max_vol_scale,
            min_lots=1,
        )

        draft_payload: dict[str, Any] = {
            "ticker": ticker_sym,
            "side": side.value,
            "order_type": order_type,
            "lots": sized_lots,
            "entry_price": entry_raw,
            "stop_loss": sl_raw,
            "take_profit": tp_raw,
            "source": f"bot_paper:{signal_payload['bot_id']}",
            "reason": str(signal_payload.get("reason") or "Сигнал бота (PAPER/SANDBOX)"),
        }
        if order_type == "LIMIT" and entry_raw:
            draft_payload["limit_price"] = entry_raw

        draft = await order_service.create_diff(draft_payload)
        if draft.verdict == "BLOCK":
            return {"status": "PAPER_BLOCKED", "order_diff_id": draft.id}
        executed = await order_service.approve_diff(draft.id)
        broker_order_id = executed.execution.order_id if executed.execution else None
        exec_price = executed.execution.price if executed.execution else None
        is_limit_pending = order_type == "LIMIT" and exec_price is None
        slippage_bps: str | None = None
        if exec_price is not None and entry_raw:
            try:
                ref_px = Decimal(str(entry_raw))
                if ref_px > Decimal("0"):
                    diff_px = (exec_price - ref_px) if is_long else (ref_px - exec_price)
                    slippage_bps = format(
                        ((diff_px / ref_px) * Decimal("10000")).quantize(Decimal("0.01")),
                        "f",
                    )
            except Exception:  # noqa: BLE001
                slippage_bps = None

        broker_stop_order_id: str | None = None
        execution_venue = "LOCAL_TERMINAL"
        if active_mode == BrokerMode.TINVEST_SANDBOX and sl_raw and not is_limit_pending:
            from src.brokers.base import StopOrderRequest

            broker = hub.active_broker
            post_stop = getattr(broker, "post_stop_order", None)
            if callable(post_stop):
                try:
                    stop_px = Decimal(str(sl_raw))
                    # Protective tick offset: 2 price steps worse than trigger price
                    offset = spec.price_step * Decimal("2")
                    limit_px = (
                        max(spec.price_step, stop_px - offset) if is_long else (stop_px + offset)
                    )
                    stop_res = await post_stop(
                        StopOrderRequest(
                            ticker=ticker_sym,
                            side=OrderSide.SELL if is_long else OrderSide.BUY,
                            lots=executed.lots or sized_lots,
                            stop_order_type="STOP_LIMIT",
                            stop_price=stop_px,
                            price=limit_px,
                            client_order_id=f"botstop:{signal_payload.get('id', executed.id)}",
                        )
                    )
                    broker_stop_order_id = getattr(stop_res, "stop_order_id", None)
                    execution_venue = "BROKER_SERVER"
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Failed to attach BROKER_SERVER stop in tinvest_sandbox for %s: %s",
                        signal_payload.get("ticker"),
                        redact_secrets(str(exc)),
                    )

        return {
            "status": (
                "LIMIT_PENDING"
                if is_limit_pending
                else (
                    "SANDBOX_SUBMITTED"
                    if active_mode == BrokerMode.TINVEST_SANDBOX
                    else "PAPER_SUBMITTED"
                )
            ),
            "lots": executed.lots or sized_lots,
            "order_diff_id": executed.id,
            "broker_order_id": broker_order_id,
            "broker_stop_order_id": broker_stop_order_id,
            "execution_venue": execution_venue,
            "slippage_bps": slippage_bps,
        }

    def _plugin_quote_provider(ticker: str) -> dict[str, Any] | None:
        sym = ticker.upper().strip()
        q = hub._quote_cache.get(sym)
        return q.model_dump(mode="json") if q is not None else None

    options_chain_service = OptionsChainService(allow_live_fetch=allow_live_moex)
    options_iv_collector = OptionsIvCollector(
        session_factory=session_factory,
        chain_service=options_chain_service,
    )
    calendar_service = CalendarService(
        portfolio_provider=hub.get_portfolio,
        bonds_service=bonds_service,
        wide_feed=wide_feed,
        options_service=options_chain_service,
        moex_base_url=cfg.moex_base_url,
        allow_live_fetch=allow_live_moex,
    )
    bot_runner = BotRunnerService(
        session_factory=session_factory,
        market_store=resolved_store,
        kill_switch_provider=hub.is_trading_halted,
        broker_mode_provider=lambda: hub.active_mode,
        broker_adapter_provider=lambda: hub.active_broker,
        quote_provider=_plugin_quote_provider,
        news_radar=news_radar,
        ml_score_provider=_diagnostic_ml_score_provider,
        ml_gate_blocking=False,
        regime_provider=_bot_regime_provider,
        signal_callback=hub.push_bot_signal,
        paper_order_handler=_paper_bot_order_handler,
        iv_collector=options_iv_collector,
    )
    hub.set_on_enter_live_mode(lambda: bot_runner.demote_paper_bots_for_live())

    def _plugin_candles_provider(
        ticker: str,
        timeframe: str = "15m",
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        try:
            tf = Timeframe(timeframe)
        except ValueError:
            tf = Timeframe.D1
        candles = hub.get_candles(ticker.upper().strip(), tf, limit=limit)
        return [c.model_dump(mode="json") for c in candles]

    def _plugin_bonds_provider() -> list[dict[str, Any]]:
        return [b.model_dump(mode="json") for b in bonds_service.list_bonds()]

    def _plugin_portfolio_provider() -> dict[str, Any] | None:
        try:
            return hub.paper_broker.build_portfolio_summary().model_dump(mode="json")
        except Exception:  # noqa: BLE001
            return None

    def _run_coro_from_worker(coro: Any) -> Any:
        main_loop = main_loop_holder.get("loop")
        if main_loop is not None and main_loop.is_running():
            return asyncio.run_coroutine_threadsafe(coro, main_loop).result(timeout=5.0)
        return asyncio.run(coro)

    main_loop_holder: dict[str, asyncio.AbstractEventLoop] = {}

    def _plugin_microstructure_provider(ticker: str) -> dict[str, Any] | None:
        sym = ticker.upper().strip() or "SBER"
        try:
            snap = _run_coro_from_worker(hub.get_microstructure(sym))
            data: dict[str, Any] = snap.model_dump(mode="json")
            if "imbalance" not in data and "imbalance_ratio" in data:
                data["imbalance"] = data["imbalance_ratio"]
            return data
        except Exception as exc:  # noqa: BLE001
            logger.debug("Plugin microstructure provider failed for %s: %s", sym, exc)
            return None

    def _plugin_regime_provider(ticker: str) -> dict[str, Any] | None:
        sym = ticker.upper().strip() or "SBER"
        try:
            reg = ml_service.get_ticker_regime(sym)
            if reg is None:
                return None
            return {
                "ticker": sym,
                "regime_id": str(reg.regime),
                "label_ru": str(reg.label_ru),
                "confidence_pct": format(Decimal(str(reg.confidence_pct)), "f"),
                "atr_pct": format(Decimal(str(reg.atr_pct)), "f"),
                "trend_slope_pct": format(Decimal(str(reg.trend_slope_pct)), "f"),
                "volatility_pct": format(Decimal(str(reg.volatility_pct)), "f"),
                "changed_at": str(reg.changed_at),
            }
        except Exception:  # noqa: BLE001
            return None

    def _plugin_news_shocks_provider() -> list[dict[str, Any]]:
        try:
            items = news_radar.list_news(limit=20)
            shocks: list[dict[str, Any]] = []
            for item in items:
                if getattr(item, "shock_level", "") == "HIGH":
                    shocks.append(
                        {
                            "id": item.id,
                            "title": item.title,
                            "sentiment": item.sentiment,
                            "impact_score": str(item.impact_score),
                            "shock_level": item.shock_level,
                            "category": item.category,
                            "tickers": list(item.tickers),
                            "ts_published_utc": item.ts_published_utc.isoformat(),
                        }
                    )
            return shocks
        except Exception:  # noqa: BLE001
            return []

    def _plugin_draft_proposer(proposal: dict[str, Any]) -> dict[str, Any] | None:
        plugin_id = str(proposal.get("plugin_id") or "unknown").strip() or "unknown"
        entry_price = proposal.get("entry_price")
        side_raw = str(proposal.get("side") or "BUY").strip().lower()
        order_type = "LIMIT" if entry_price is not None else "MARKET"
        payload: dict[str, Any] = {
            "ticker": str(proposal.get("ticker") or "SBER").upper().strip(),
            "side": "buy" if side_raw == "buy" else "sell",
            "order_type": order_type,
            "limit_price": str(entry_price) if entry_price is not None else None,
            "entry_price": str(entry_price) if entry_price is not None else None,
            "stop_loss": (
                str(proposal["stop_loss"]) if proposal.get("stop_loss") is not None else None
            ),
            "take_profit": (
                str(proposal["take_profit"]) if proposal.get("take_profit") is not None else None
            ),
            "lots": int(proposal.get("quantity_lots") or 1),
            "source": f"plugin:{plugin_id}",
            "reason": str(proposal.get("thesis") or f"Черновик плагина {plugin_id}"),
        }
        diff = _run_coro_from_worker(order_service.create_diff(payload))
        return {
            "order_diff_id": diff.id,
            "diff_id": diff.id,
            "verdict": diff.verdict,
            "status": "DRAFT",
            "source": diff.source,
        }

    plugin_manager = PluginManager(
        data_dir=cfg.data_dir,
        quote_provider=_plugin_quote_provider,
        candles_provider=_plugin_candles_provider,
        microstructure_provider=_plugin_microstructure_provider,
        bonds_provider=_plugin_bonds_provider,
        portfolio_provider=_plugin_portfolio_provider,
        regime_provider=_plugin_regime_provider,
        news_shocks_provider=_plugin_news_shocks_provider,
        draft_proposer=_plugin_draft_proposer,
        session_factory=session_factory,
    )
    replay_service = BarReplayService(
        market_store=resolved_store,
        risk_limits_provider=order_service.get_risk_settings,
    )
    screener_service = ScreenerService(
        market_hub=hub,
        market_store=resolved_store,
        bonds_service=bonds_service,
        wide_feed=wide_feed,
        news_radar=news_radar,
        plugin_badges_provider=lambda _tickers: plugin_manager.get_screener_badges(),
        is_module_enabled=module_registry.is_enabled,
    )
    model_hub = ModelHub(
        settings=cfg,
        session_factory=session_factory,
        vault=resolved_vault,
        hardware_provider=hardware_service.get_cached_sync,
    )
    news_llm_holder["model_hub"] = model_hub
    ai_operator = AiOperatorService(
        session_factory=session_factory,
        market_hub=hub,
        screener_presets_service=screener_presets_service,
        alert_service=alert_service,
        chart_service=chart_service,
        pocket_service=pocket_service,
        plugin_manager=plugin_manager,
        order_service=order_service,
        model_hub=model_hub,
    )
    copilot_service = CopilotService(
        session_factory=session_factory,
        market_hub=hub,
        order_service=order_service,
        model_hub=model_hub,
        ml_service=ml_service,
        backtest_service=backtest_service,
        market_store=resolved_store,
        xray_service=xray_service,
        news_radar=news_radar,
        recorder=recorder,
        module_registry=module_registry,
        screener_service=screener_service,
        bonds_service=bonds_service,
        alert_service=alert_service,
        operator_service=ai_operator,
    )
    ai_advisor = AiAdvisor(
        market_store=resolved_store,
        hub=hub,
        bot_runner=bot_runner,
        journal_service=unified_journal_service,
        options_iv_collector=options_iv_collector,
        bonds_analytics_service=bonds_analytics_service,
        alert_service=alert_service,
        hardware_service=hardware_service,
        model_hub=model_hub,
        antitilt_enabled_provider=lambda: bool(order_service.get_risk_settings().antitilt_enabled),
    )
    trader_rules_service = TraderRulesService(session_factory=session_factory)
    ai_feedback_service = AiFeedbackService(session_factory=session_factory)
    research_docs_service = ResearchDocsService(
        session_factory=session_factory,
        storage_dir=cfg.data_dir / "research_docs",
    )
    ai_widgets_service = AiWidgetService(
        session_factory=session_factory,
        ai_advisor=ai_advisor,
        screener_service=screener_service,
        unified_journal_service=unified_journal_service,
        bot_runner=bot_runner,
    )
    ai_operator._ai_widgets = ai_widgets_service
    ai_playbooks_service = AiPlaybookService(
        session_factory=session_factory,
        ai_advisor=ai_advisor,
        news_radar=news_radar,
        market_hub=hub,
        screener_service=screener_service,
        operator_service=ai_operator,
        unified_journal_service=unified_journal_service,
        bot_runner=bot_runner,
    )
    ai_advisor._trader_rules = trader_rules_service
    copilot_service._playbooks_service = ai_playbooks_service
    copilot_service._trader_rules_service = trader_rules_service
    copilot_service._research_docs_service = research_docs_service
    journal_service = JournalService(
        session_factory=session_factory,
        model_hub=model_hub,
        ml_service=ml_service,
    )
    post_trade_service = PostTradeService(
        session_factory=session_factory,
        market_store=resolved_store,
        xray_service=xray_service,
        model_hub=model_hub,
    )
    dataset_builder = LoRADatasetBuilder(session_factory=session_factory, settings=cfg)
    bootstrap_service = BootstrapService(
        settings=cfg,
        hub=hub,
        hardware_service=hardware_service,
        ml_service=ml_service,
        model_hub=model_hub,
        module_registry=module_registry,
        storage_manager=storage_manager,
        order_service=order_service,
        news_radar=news_radar,
        copilot_service=copilot_service,
        wide_feed=wide_feed,
        market_store=resolved_store,
        bonds_service=bonds_service,
        allow_live_moex=allow_live_moex,
        app_version=APP_VERSION,
    )

    def _diagnostics_module_states() -> list[dict[str, Any]]:
        status = module_registry.list_status()
        modules = status.get("modules") if isinstance(status, dict) else []
        states: list[dict[str, Any]] = []
        for item in modules or []:
            if not isinstance(item, dict):
                continue
            states.append(
                {
                    "id": item.get("id"),
                    "enabled": bool(item.get("enabled")),
                    "retention_days": item.get("retention_days"),
                }
            )
        return states

    def _diagnostics_hardware() -> dict[str, Any]:
        return hardware_service.get_cached_sync().model_dump(mode="json")

    diagnostics_bundle_service = DiagnosticsBundleService(
        engine=engine,
        preferences_service=preferences_service,
        broker_mode_provider=lambda: hub.active_mode.value,
        transport_provider=hub.get_transport_status,
        hardware_provider=_diagnostics_hardware,
        module_states_provider=_diagnostics_module_states,
        proxy_summary_provider=lambda: proxy_settings_service.get_settings().model_dump(
            mode="json"
        ),
        app_version=APP_VERSION,
        stage="22-2A",
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        main_loop_holder["loop"] = asyncio.get_running_loop()
        if not (cfg.session_token and cfg.session_token.strip()):
            logger.warning(
                "TRADECURSOR_SESSION_TOKEN is unset (dev mode): "
                "API and WebSocket are restricted to loopback hosts only."
            )
        from src.db.sqlite import prune_telemetry_tables

        with contextlib.suppress(Exception):
            await asyncio.to_thread(prune_telemetry_tables, session_factory)
        news_radar.ensure_builtin_sources()
        news_source_registry.ensure_builtin_sources()
        ai_playbooks_service.ensure_builtins()
        await _maybe_autoconnect_tinvest_from_env(cfg, hub, resolved_vault)
        await bootstrap_service.start_background_warmup()
        await conditional_service.start()
        await notification_service.start()
        await alert_service.start()
        await bot_runner.start()
        await reconciliation_service.reconcile(trigger="startup")
        if allow_live_moex:
            await news_radar.start()
            await recorder.start()
        try:
            yield
        finally:
            replay_service.close_all()
            plugin_manager.shutdown()
            await bot_runner.stop()
            await alert_service.stop()
            await notification_service.stop()
            await conditional_service.stop()
            await bootstrap_service.stop_background_warmup()
            await recorder.stop()
            await news_radar.stop()
            await hardware_service.stop()
            options_chain_service.close()
            await calendar_service.close()
            bonds_analytics_service.close()
            await hub.aclose()
            model_hub.shutdown()
            await resolved_moex.aclose()
            clear_proxy_endpoint_provider()
            engine.dispose()

    application = FastAPI(
        title="TradeCursor API",
        version=APP_VERSION,
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.hub = hub
    application.state.ml_service = ml_service
    application.state.meta_model = meta_model
    application.state.xray_service = xray_service
    application.state.backtest_service = backtest_service
    application.state.order_service = order_service
    application.state.chart_service = chart_service
    application.state.calendar_service = calendar_service
    application.state.model_hub = model_hub
    application.state.copilot_service = copilot_service
    application.state.journal_service = journal_service
    application.state.dataset_builder = dataset_builder
    application.state.news_radar = news_radar
    application.state.news_source_registry = news_source_registry
    application.state.news_intelligence = news_intelligence
    application.state.blackbox_store = blackbox_store
    application.state.recorder = recorder
    application.state.module_registry = module_registry
    application.state.storage_manager = storage_manager
    application.state.bonds_service = bonds_service
    application.state.bonds_analytics_service = bonds_analytics_service
    application.state.unified_journal_service = unified_journal_service
    application.state.screener_service = screener_service
    application.state.conditional_service = conditional_service
    application.state.alert_service = alert_service
    application.state.notification_service = notification_service
    application.state.notification_center = notification_center
    application.state.preferences_service = preferences_service
    application.state.screener_presets_service = screener_presets_service
    application.state.proxy_settings_service = proxy_settings_service
    application.state.diagnostics_bundle_service = diagnostics_bundle_service
    application.state.pocket_service = pocket_service
    application.state.transaction_service = transaction_service
    application.state.oto_service = oto_service
    application.state.forward_telemetry_service = forward_telemetry_service
    application.state.reconciliation_service = reconciliation_service
    application.state.plugin_manager = plugin_manager
    application.state.replay_service = replay_service
    application.state.wide_feed = wide_feed
    application.state.hardware_service = hardware_service
    application.state.bootstrap_service = bootstrap_service
    application.state.bot_runner = bot_runner
    application.state.post_trade_service = post_trade_service
    application.state.options_chain_service = options_chain_service
    application.state.options_iv_collector = options_iv_collector
    application.state.ai_advisor = ai_advisor
    application.state.ai_operator = ai_operator
    application.state.ai_widgets_service = ai_widgets_service
    application.state.ai_playbooks_service = ai_playbooks_service
    application.state.trader_rules_service = trader_rules_service
    application.state.ai_feedback_service = ai_feedback_service
    application.state.research_docs_service = research_docs_service
    application.state.market_store = resolved_store
    application.state.session_factory = session_factory

    quant_investigator = QuantInvestigatorService(
        session_factory=session_factory,
        market_store=resolved_store,
    )
    mcp_server = McpReadOnlyServer(application.state)
    application.state.quant_investigator = quant_investigator
    application.state.mcp_server = mcp_server

    application.include_router(
        create_bootstrap_router(bootstrap_service, hardware_service, ml_service=ml_service)
    )
    application.include_router(
        create_market_router(hub, resolved_store, wide_feed=wide_feed, chart_service=chart_service)
    )
    application.include_router(create_broker_router(hub, reconciliation_service))
    application.include_router(create_risk_orders_router(order_service))
    application.include_router(create_transactions_router(transaction_service))
    application.include_router(create_oto_router(oto_service))
    application.include_router(create_pocket_router(pocket_service))
    application.include_router(create_chart_router(chart_service))
    application.include_router(create_calendar_router(calendar_service))
    application.include_router(
        create_dom_router(
            order_service,
            hub,
            market_store=resolved_store,
            session_factory=session_factory,
            transaction_service=transaction_service,
        )
    )
    application.include_router(create_models_router(model_hub))
    application.include_router(create_copilot_router(copilot_service))
    application.include_router(create_ai_router(ai_advisor))
    application.include_router(create_ai_operator_router(ai_operator))
    application.include_router(
        create_ai_workspace_router(
            ai_widgets_service,
            ai_playbooks_service,
            trader_rules_service=trader_rules_service,
            feedback_service=ai_feedback_service,
            research_docs_service=research_docs_service,
        )
    )
    application.include_router(create_quant_router(quant_investigator))
    application.include_router(create_mcp_router(mcp_server))
    application.include_router(
        create_ml_router(
            ml_service,
            hub,
            moex_client=resolved_moex,
            market_store=resolved_store,
        )
    )
    application.include_router(create_backtest_router(backtest_service))
    application.include_router(
        create_intraday_router(
            hub,
            resolved_store,
            order_service,
            ml_service=ml_service,
            wide_feed=wide_feed,
        )
    )
    application.include_router(create_xray_router(xray_service, post_trade_service))
    application.include_router(
        create_news_router(
            news_radar,
            recorder,
            news_intelligence=news_intelligence,
            news_source_registry=news_source_registry,
        )
    )
    application.include_router(
        create_journal_dataset_router(
            journal_service,
            dataset_builder,
            unified_journal_service=unified_journal_service,
        )
    )
    application.include_router(create_modules_router(module_registry, storage_manager))
    application.include_router(create_bonds_router(bonds_analytics_service, bonds_service))
    application.include_router(
        create_quik_router(
            screener_service,
            bonds_service,
            conditional_service,
            bonds_analytics_service=bonds_analytics_service,
            screener_presets_service=screener_presets_service,
        )
    )
    application.include_router(create_proxy_settings_router(proxy_settings_service))
    application.include_router(
        create_diagnostics_router(
            diagnostics_bundle_service,
            SoakHealthService(
                hub,
                reconciliation_service,
                session_factory,
                allow_live_trading=cfg.allow_live_trading,
            ),
            auth_configured=bool(cfg.session_token and cfg.session_token.strip()),
        )
    )
    application.include_router(create_alerts_router(alert_service))
    application.include_router(
        create_notifications_router(
            notification_service,
            preferences_service,
            notification_center=notification_center,
        )
    )
    application.include_router(create_plugins_router(plugin_manager))
    application.include_router(create_replay_router(replay_service))
    application.include_router(
        create_bots_router(
            bot_runner,
            forward_telemetry_service=forward_telemetry_service,
        )
    )
    application.include_router(
        create_options_router(
            options_chain_service,
            iv_collector=options_iv_collector,
            order_service=order_service,
            market_hub=hub,
        )
    )

    application.add_middleware(
        SessionAuthMiddleware,
        session_token=cfg.session_token,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/api/v1/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app": cfg.app_name,
            "version": APP_VERSION,
            "broker_mode": hub.active_mode.value,
            "trading_halted": hub.is_trading_halted(),
            "auth_required": bool(cfg.session_token and cfg.session_token.strip()),
            "market_stats": hub.get_market_stats(),
        }

    @application.post("/api/v1/system/shutdown")
    async def system_shutdown() -> dict[str, str]:
        """Gracefully stop child llama-server, plugin worker, and signal local exit."""
        replay_service.close_all()
        plugin_manager.shutdown()
        model_hub.shutdown()
        loop = asyncio.get_running_loop()
        loop.call_later(0.15, lambda: os.kill(os.getpid(), signal.SIGTERM))
        return {"status": "shutting_down"}

    @application.get("/api/v1/broker/status")
    async def broker_status() -> dict[str, Any]:
        return hub.get_broker_status()

    @application.post("/api/v1/broker/connect", response_model=BrokerConnectionInfo)
    async def broker_connect(body: BrokerConnectRequest) -> BrokerConnectionInfo:
        try:
            return await hub.connect_tinvest(body.token, preferred_mode=body.preferred_mode)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=403, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None
        except VaultError as exc:
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @application.get("/api/v1/broker/reconcile/status")
    async def broker_reconcile_status() -> dict[str, Any]:
        return reconciliation_service.get_status()

    @application.post("/api/v1/broker/reconcile")
    async def broker_reconcile() -> dict[str, Any]:
        report = await reconciliation_service.reconcile(trigger="manual")
        if report.status in ("DRIFT", "ERROR"):
            with contextlib.suppress(Exception):
                notification_center.bridge_system_event(
                    title=f"Сверка брокера: {report.status}",
                    body=(
                        report.error_message
                        or f"Обнаружено расхождений: {report.discrepancies_count}."
                    ),
                    priority="P1",
                    source_label="Reconciliation",
                    dedup_key=f"reconcile:{report.status}",
                )
        return report.model_dump(mode="json")

    @application.post("/api/v1/broker/mode")
    async def broker_mode(body: BrokerModeRequest) -> dict[str, Any]:
        prev_mode = hub.active_mode
        reconciliation_ok: bool | None = None
        if body.mode == BrokerMode.TINVEST_LIVE:
            # Verify policy & confirm phrase before running pre-flight reconciliation.
            if not cfg.allow_live_trading:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Режим tinvest_live заблокирован политикой безопасности "
                        "(TRADECURSOR_ALLOW_LIVE_TRADING=false)."
                    ),
                )
            if (body.confirm_phrase or "").strip() != "LIVE":
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Для переключения в tinvest_live требуется точное "
                        "подтверждение confirm_phrase='LIVE'."
                    ),
                )
            rec_report = await reconciliation_service.reconcile(trigger="mode_switch_live")
            reconciliation_ok = rec_report.status != "ERROR"
        try:
            result = hub.switch_mode(
                body.mode,
                confirm_phrase=body.confirm_phrase,
                reconciliation_ok=reconciliation_ok,
            )
            if body.mode != prev_mode:
                await reconciliation_service.reconcile(trigger="mode_switch")
                result["reconciliation_status"] = reconciliation_service.get_status()
            return result
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @application.post("/api/v1/paper/reset", response_model=PortfolioSummary)
    async def paper_reset() -> PortfolioSummary:
        return await hub.reset_paper_account()

    @application.get("/api/v1/portfolio", response_model=PortfolioSummary)
    async def portfolio(fresh: bool = False) -> PortfolioSummary:
        try:
            return await hub.get_portfolio(fresh=fresh)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @application.get("/api/v1/market/tickers", response_model=list[Quote])
    async def market_tickers() -> list[Quote]:
        return await hub.get_tickers()

    @application.get("/api/v1/market/{ticker}/orderbook", response_model=Orderbook)
    async def market_orderbook(
        ticker: str,
        depth: Annotated[int, Query(ge=1, le=20)] = 10,
    ) -> Orderbook:
        return await hub.get_orderbook(ticker, depth=depth)

    @application.get("/api/v1/market/{ticker}/soak-passive-buy")
    async def soak_passive_buy(ticker: str) -> dict[str, str]:
        from src.domain.instruments import get_instrument_spec
        from src.services.soak_passive import passive_buy_prices

        mode = hub.active_mode
        if mode not in (BrokerMode.PAPER, BrokerMode.TINVEST_SANDBOX):
            raise HTTPException(status_code=403, detail="Passive QA pricing is paper/sandbox only")
        try:
            book = await hub.get_orderbook(ticker, depth=1, fresh=True)
            return passive_buy_prices(
                book,
                get_instrument_spec(ticker).price_step,
                sandbox=mode == BrokerMode.TINVEST_SANDBOX,
            )
        except BrokerError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None

    @application.get("/api/v1/risk/status")
    async def risk_status() -> dict[str, Any]:
        return hub.get_risk_status()

    @application.post("/api/v1/risk/kill-switch")
    async def risk_kill_switch(body: KillSwitchRequest) -> dict[str, Any]:
        result = await hub.set_kill_switch(body.active, reason=body.reason)
        if body.active:
            result["bots_killed"] = bot_runner.on_global_kill_switch(True, body.reason)
        with contextlib.suppress(Exception):
            notification_center.publish(
                category="execution",
                priority="P0" if body.active else "P1",
                title="Kill Switch активирован" if body.active else "Kill Switch снят",
                body=(body.reason or "Аварийная остановка торговли.")
                if body.active
                else "Ограничение Kill Switch отключено оператором.",
                source_label="RiskEngine",
                action_target={"workspace_tab": "ws_trading", "widget_type": "orders_stops"},
                dedup_key=f"kill-switch:{body.active}",
                cooldown_sec=5,
            )
        return result

    @application.websocket("/ws/market")
    async def ws_market(websocket: WebSocket) -> None:
        if not verify_websocket_auth(websocket, cfg.session_token):
            await websocket.close(code=1008)
            return

        await websocket.accept()
        active_ticker = (websocket.query_params.get("ticker") or "SBER").upper().strip() or "SBER"
        client_id = f"ws-{id(websocket)}"
        try:
            snapshot = await hub.build_ws_message(
                active_ticker, msg_type="snapshot", client_id=client_id
            )
            await websocket.send_json(snapshot)
            # Advance transaction & inbox notification cursors past pre-connect rows.
            hub._drain_transaction_events(client_id)
            hub._drain_notification_inbox_events(client_id)

            while True:
                try:
                    incoming = await asyncio.wait_for(
                        websocket.receive_json(),
                        timeout=cfg.ws_tick_interval_sec,
                    )
                    if isinstance(incoming, dict) and incoming.get("action") == "ping":
                        import time as _time
                        from datetime import UTC as _UTC
                        from datetime import datetime as _dt

                        now_utc = _dt.now(tz=_UTC)
                        await websocket.send_json(
                            {
                                "type": "pong",
                                "client_ts_ms": incoming.get("client_ts_ms"),
                                "server_ts_ms": int(_time.time() * 1000),
                                "server_ts": now_utc.isoformat(),
                            }
                        )
                    elif isinstance(incoming, dict) and incoming.get("action") == "subscribe":
                        raw_ticker = incoming.get("ticker")
                        if isinstance(raw_ticker, str) and raw_ticker.strip():
                            active_ticker = raw_ticker.upper().strip()
                            sub_snapshot = await hub.build_ws_message(
                                active_ticker,
                                msg_type="snapshot",
                                client_id=client_id,
                            )
                            await websocket.send_json(sub_snapshot)
                except TimeoutError:
                    tick = await hub.build_ws_message(
                        active_ticker, msg_type="tick", client_id=client_id
                    )
                    await websocket.send_json(tick)
                    for tx_ev in hub._drain_transaction_events(client_id):
                        await websocket.send_json({"type": "transaction_event", "data": tx_ev})
                    for inb_ev in hub._drain_notification_inbox_events(client_id):
                        await websocket.send_json({"type": "notification_event", "data": inb_ev})
        except WebSocketDisconnect:
            return
        except Exception as exc:  # noqa: BLE001
            logger.debug("WebSocket closed for %s: %s", active_ticker, redact_secrets(str(exc)))
            return
        finally:
            hub.unregister_ws_client(client_id)

    return application


app = create_app()
