"""FastAPI application factory, REST endpoints, and live WebSocket `/ws/market`."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from src.ai.copilot import CopilotService
from src.ai.dataset import LoRADatasetBuilder
from src.ai.model_hub import ModelHub
from src.api.auth import SessionAuthMiddleware, verify_websocket_auth
from src.api.routers.backtest import create_backtest_router
from src.api.routers.copilot import create_copilot_router
from src.api.routers.intraday import create_intraday_router
from src.api.routers.journal_dataset import create_journal_dataset_router
from src.api.routers.ml import create_ml_router
from src.api.routers.models import create_models_router
from src.api.routers.news import create_news_router
from src.api.routers.risk_orders import create_risk_orders_router
from src.api.routers.xray import create_xray_router
from src.brokers.base import BrokerAuthError, BrokerConnectionInfo, BrokerError, ReadOnlyBrokerError
from src.core.config import Settings, get_settings
from src.core.hardware import collect_hardware_telemetry
from src.core.logging import configure_logging, redact_secrets
from src.core.tls import configure_windows_truststore
from src.core.vault import KeyringVault, TokenVault, VaultError
from src.db.blackbox_store import BlackBoxStore
from src.db.market_store import MarketStore
from src.db.sqlite import create_sqlite_engine, init_sqlite_db, make_session_factory
from src.domain.models import BrokerMode, Candle, Orderbook, PortfolioSummary, Quote, Timeframe
from src.market_data.moex import MoexIssClient
from src.ml.diagnostics import MlDiagnosticsService
from src.ml.meta_model import PersonalMetaModel
from src.services.backtest import BacktestService
from src.services.journal import JournalService
from src.services.market_hub import MarketHub
from src.services.news_radar import NewsRadarService
from src.services.orders import OrderDiffService
from src.services.recorder import BlackBoxRecorder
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


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str | None = None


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
    session_factory = make_session_factory(engine)

    resolved_store = market_store or MarketStore(cfg.resolved_market_dir)
    resolved_moex = moex_client or MoexIssClient(base_url=cfg.moex_base_url, timeout=4.0)
    resolved_vault = vault or KeyringVault(service_name="TradeCursor")

    hub = MarketHub(
        settings=cfg,
        session_factory=session_factory,
        market_store=resolved_store,
        moex_client=resolved_moex,
        vault=resolved_vault,
        tinvest_transport=tinvest_transport,
        allow_live_moex=allow_live_moex,
    )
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
    news_radar = NewsRadarService(
        session_factory=session_factory,
        market_store=resolved_store,
        moex_base_url=cfg.moex_base_url,
    )
    blackbox_store = BlackBoxStore(cfg.resolved_blackbox_dir)
    recorder = BlackBoxRecorder(
        store=blackbox_store,
        market_store=resolved_store,
        market_hub=hub,
        news_radar=news_radar,
    )
    order_service = OrderDiffService(
        hub,
        session_factory,
        ml_service=ml_service,
        meta_model=meta_model,
        news_radar=news_radar,
    )
    model_hub = ModelHub(
        settings=cfg,
        session_factory=session_factory,
        vault=resolved_vault,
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
    )
    journal_service = JournalService(
        session_factory=session_factory,
        model_hub=model_hub,
        ml_service=ml_service,
    )
    dataset_builder = LoRADatasetBuilder(session_factory=session_factory, settings=cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if not (cfg.session_token and cfg.session_token.strip()):
            logger.warning(
                "TRADECURSOR_SESSION_TOKEN is unset (dev mode): "
                "API and WebSocket are restricted to loopback hosts only."
            )
        news_radar.ensure_builtin_sources()
        if allow_live_moex:
            await news_radar.start()
            await recorder.start()
        try:
            yield
        finally:
            await recorder.stop()
            await news_radar.stop()
            model_hub.shutdown()
            await resolved_moex.aclose()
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
    application.state.model_hub = model_hub
    application.state.copilot_service = copilot_service
    application.state.journal_service = journal_service
    application.state.dataset_builder = dataset_builder
    application.state.news_radar = news_radar
    application.state.blackbox_store = blackbox_store
    application.state.recorder = recorder

    application.include_router(create_risk_orders_router(order_service))
    application.include_router(create_models_router(model_hub))
    application.include_router(create_copilot_router(copilot_service))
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
        create_intraday_router(hub, resolved_store, order_service, ml_service=ml_service)
    )
    application.include_router(create_xray_router(xray_service))
    application.include_router(create_news_router(news_radar, recorder))
    application.include_router(create_journal_dataset_router(journal_service, dataset_builder))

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

    @application.get("/api/v1/system/hardware")
    async def system_hardware() -> dict[str, Any]:
        telemetry = collect_hardware_telemetry()
        ml_status = ml_service.get_status()
        payload = telemetry.model_dump(mode="json")
        payload["ml_status"] = asdict(ml_status)
        return payload

    @application.post("/api/v1/system/shutdown")
    async def system_shutdown() -> dict[str, str]:
        """Gracefully stop child llama-server and signal the local process to exit."""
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

    @application.post("/api/v1/broker/mode")
    async def broker_mode(body: BrokerModeRequest) -> dict[str, Any]:
        try:
            return hub.switch_mode(body.mode)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @application.post("/api/v1/paper/reset", response_model=PortfolioSummary)
    async def paper_reset() -> PortfolioSummary:
        return await hub.reset_paper_account()

    @application.get("/api/v1/portfolio", response_model=PortfolioSummary)
    async def portfolio() -> PortfolioSummary:
        try:
            return await hub.get_portfolio()
        except BrokerAuthError as exc:
            raise HTTPException(status_code=401, detail=redact_secrets(str(exc))) from None
        except BrokerError as exc:
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @application.get("/api/v1/market/tickers", response_model=list[Quote])
    async def market_tickers() -> list[Quote]:
        return await hub.get_tickers()

    @application.get("/api/v1/market/{ticker}/candles", response_model=list[Candle])
    async def market_candles(
        ticker: str,
        timeframe: Annotated[Timeframe, Query()] = Timeframe.D1,
        limit: Annotated[int, Query(ge=1, le=2000)] = 500,
    ) -> list[Candle]:
        return hub.get_candles(ticker, timeframe, limit=limit)

    @application.get("/api/v1/market/{ticker}/orderbook", response_model=Orderbook)
    async def market_orderbook(
        ticker: str,
        depth: Annotated[int, Query(ge=1, le=20)] = 10,
    ) -> Orderbook:
        return await hub.get_orderbook(ticker, depth=depth)

    @application.get("/api/v1/risk/status")
    async def risk_status() -> dict[str, Any]:
        return hub.get_risk_status()

    @application.post("/api/v1/risk/kill-switch")
    async def risk_kill_switch(body: KillSwitchRequest) -> dict[str, Any]:
        return await hub.set_kill_switch(body.active, reason=body.reason)

    @application.websocket("/ws/market")
    async def ws_market(websocket: WebSocket) -> None:
        if not verify_websocket_auth(websocket, cfg.session_token):
            await websocket.close(code=1008)
            return

        await websocket.accept()
        active_ticker = (websocket.query_params.get("ticker") or "SBER").upper().strip() or "SBER"
        try:
            snapshot = await hub.build_ws_message(active_ticker, msg_type="snapshot")
            await websocket.send_json(snapshot)

            while True:
                try:
                    incoming = await asyncio.wait_for(
                        websocket.receive_json(),
                        timeout=cfg.ws_tick_interval_sec,
                    )
                    if isinstance(incoming, dict) and incoming.get("action") == "subscribe":
                        raw_ticker = incoming.get("ticker")
                        if isinstance(raw_ticker, str) and raw_ticker.strip():
                            active_ticker = raw_ticker.upper().strip()
                            sub_snapshot = await hub.build_ws_message(
                                active_ticker,
                                msg_type="snapshot",
                            )
                            await websocket.send_json(sub_snapshot)
                except TimeoutError:
                    tick = await hub.build_ws_message(active_ticker, msg_type="tick")
                    await websocket.send_json(tick)
        except WebSocketDisconnect:
            return
        except Exception as exc:  # noqa: BLE001
            logger.debug("WebSocket closed for %s: %s", active_ticker, redact_secrets(str(exc)))
            return

    return application


app = create_app()
