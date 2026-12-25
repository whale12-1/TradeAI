"""Shared Pydantic settings, logging secret redaction, and hardware constants."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Runtime settings sourced from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="TRADECURSOR_",
        env_file=BACKEND_ENV_FILE if BACKEND_ENV_FILE.is_file() else None,
        extra="ignore",
    )

    app_name: str = "TradeCursor"
    env: str = "dev"
    host: str = "127.0.0.1"
    port: int = 8765

    # Injected by Tauri at launch to protect the local HTTP/WS port.
    session_token: str | None = None

    # Local storage roots (gitignored under data/).
    data_dir: Path = REPO_ROOT / "data"
    sqlite_path: Path | None = None
    market_dir: Path | None = None
    models_dir: Path | None = None
    bin_dir: Path | None = None
    blackbox_dir: Path | None = None

    # Broker defaults.
    default_broker_mode: str = "paper"
    allow_live_trading: bool = False
    fat_finger_max_deviation_pct: Decimal = Decimal("5.00")
    fat_finger_max_order_rub: Decimal = Decimal("2000000.00")
    live_spec_ttl_sec: float = 300.0

    # Hardware budget policy (single active LLM slot on 32 GB DDR5 laptop).
    max_active_llm_slots: int = 1
    ml_device_policy: str = "cpu"
    llama_server_path: Path | None = None
    ollama_url: str = "http://127.0.0.1:11434"

    # External endpoints.
    moex_base_url: str = "https://iss.moex.com/iss"
    moex_allow_http_fallback: bool = False
    prefer_tinvest_candles: bool = False
    tinvest_sandbox_url: str = "https://sandbox-invest-public-api.tinkoff.ru/rest"
    tinvest_prod_url: str = "https://invest-public-api.tinkoff.ru/rest"
    tinvest_market_stream_url: str = (
        "wss://invest-public-api.tinkoff.ru/ws/tinkoff.public.invest.api.contract.v1."
        "MarketDataStreamService/MarketDataStream"
    )
    tinvest_orders_stream_url: str = (
        "wss://invest-public-api.tinkoff.ru/ws/tinkoff.public.invest.api.contract.v1."
        "OrdersStreamService/OrderStateStream"
    )
    # Optional sandbox push endpoints. Empty by default so tinvest_sandbox stays on
    # adaptive REST polling unless explicitly configured with its own strict-TLS URLs.
    tinvest_sandbox_market_stream_url: str = ""
    tinvest_sandbox_orders_stream_url: str = ""

    # WebSocket tick cadence (seconds).
    ws_tick_interval_sec: float = 2.0

    @property
    def resolved_sqlite_path(self) -> Path:
        if self.sqlite_path is not None:
            return self.sqlite_path
        return self.data_dir / "tradecursor.db"

    @property
    def resolved_market_dir(self) -> Path:
        if self.market_dir is not None:
            return self.market_dir
        return self.data_dir / "market"

    @property
    def resolved_models_dir(self) -> Path:
        if self.models_dir is not None:
            return self.models_dir
        return self.data_dir / "models"

    @property
    def resolved_bin_dir(self) -> Path:
        if self.bin_dir is not None:
            return self.bin_dir
        return self.data_dir / "bin"

    @property
    def resolved_blackbox_dir(self) -> Path:
        if self.blackbox_dir is not None:
            return self.blackbox_dir
        return self.data_dir / "blackbox"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process settings."""
    return Settings()
