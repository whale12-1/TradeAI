"""Public SDK contract for TradeCursor user Python plugins (QLua-style sandbox API)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from src.core.logging import redact_secrets

OverlayStyle = Literal["solid", "dashed", "dotted"]
BadgeTone = Literal["neutral", "positive", "negative", "warning", "info"]
PluginRunStatus = Literal["OK", "ERROR", "TIMEOUT", "BLOCKED"]

ALLOWED_OVERLAY_STYLES: frozenset[str] = frozenset({"solid", "dashed", "dotted"})
ALLOWED_BADGE_TONES: frozenset[str] = frozenset(
    {"neutral", "positive", "negative", "warning", "info"}
)
ALLOWED_ORDER_SIDES: frozenset[str] = frozenset({"BUY", "SELL"})
EXTENSION_CONTEXT_SCHEMA_VERSION = "1.0"

QuoteProvider = Callable[[str], dict[str, Any] | None]
CandlesProvider = Callable[[str, str, int], list[dict[str, Any]]]
MicrostructureProvider = Callable[[str], dict[str, Any] | None]
BondsProvider = Callable[[], list[dict[str, Any]]]
PortfolioProvider = Callable[[], dict[str, Any] | None]
RegimeProvider = Callable[[str], dict[str, Any] | None]
NewsShocksProvider = Callable[[], list[dict[str, Any]]]
DraftProposer = Callable[[dict[str, Any]], dict[str, Any] | None]


def _normalize_ticker(ticker: str) -> str:
    clean = ticker.strip().upper().lstrip("@")
    if not clean:
        raise ValueError("Тикер не может быть пустым.")
    return clean


def _to_decimal(value: Decimal | float | int | str, *, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"Поле '{field_name}' не может быть bool.")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        dec = Decimal(str(value))
    elif isinstance(value, str):
        stripped = value.strip().replace(",", ".")
        if not stripped:
            raise ValueError(f"Поле '{field_name}' не может быть пустым.")
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise ValueError(f"Некорректное числовое значение для '{field_name}'.") from exc
    else:
        raise ValueError(f"Неподдерживаемый тип для '{field_name}': {type(value).__name__}.")
    if not dec.is_finite():
        raise ValueError(f"Поле '{field_name}' должно быть конечным числом.")
    return dec


def _format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    return format(normalized, "f")


def _safe_clone(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _safe_clone(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_safe_clone(item) for item in value]
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001
        return str(value)


def to_decimal_strings(value: Any) -> Any:
    """Recursively serialize Decimal/float/datetime values into JSON-safe decimal strings."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Неконечное значение Decimal в ExtensionDataContext.")
        return format(value, "f")
    if isinstance(value, float):
        dec = Decimal(str(value))
        if not dec.is_finite():
            raise ValueError("Неконечное число в ExtensionDataContext.")
        return format(dec, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): to_decimal_strings(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [to_decimal_strings(item) for item in value]
    return str(value)


def _normalize_microstructure_payload(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    converted = to_decimal_strings(raw)
    if not isinstance(converted, dict):
        return None
    out = dict(converted)
    if "imbalance" not in out and "imbalance_ratio" in out:
        out["imbalance"] = out["imbalance_ratio"]
    if "imbalance_ratio" not in out and "imbalance" in out:
        out["imbalance_ratio"] = out["imbalance"]
    return out


@dataclass(frozen=True)
class ExtensionDataContext:
    """Versioned read-only context snapshot passed to sandboxed extensions (v1.0)."""

    schema_version: str = EXTENSION_CONTEXT_SCHEMA_VERSION
    ticker: str = "SBER"
    captured_at: str = ""
    quote: dict[str, Any] | None = None
    candles: tuple[dict[str, Any], ...] = ()
    microstructure: dict[str, Any] | None = None
    regime: dict[str, Any] | None = None
    portfolio: dict[str, Any] | None = None
    news_shocks: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "ticker": self.ticker,
            "captured_at": self.captured_at,
            "quote": to_decimal_strings(self.quote) if self.quote is not None else None,
            "candles": [to_decimal_strings(c) for c in self.candles],
            "microstructure": _normalize_microstructure_payload(self.microstructure),
            "regime": to_decimal_strings(self.regime) if self.regime is not None else None,
            "portfolio": to_decimal_strings(self.portfolio) if self.portfolio is not None else None,
            "news_shocks": [to_decimal_strings(n) for n in self.news_shocks],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ExtensionDataContext:
        if not isinstance(data, dict):
            return cls(captured_at=datetime.now(UTC).isoformat())
        raw_candles = data.get("candles")
        candles_tuple = (
            tuple(to_decimal_strings(c) for c in raw_candles if isinstance(c, dict))
            if isinstance(raw_candles, list | tuple)
            else ()
        )
        raw_shocks = data.get("news_shocks")
        shocks_tuple = (
            tuple(to_decimal_strings(n) for n in raw_shocks if isinstance(n, dict))
            if isinstance(raw_shocks, list | tuple)
            else ()
        )
        raw_quote = data.get("quote")
        raw_regime = data.get("regime")
        raw_portfolio = data.get("portfolio")
        raw_micro = data.get("microstructure")
        return cls(
            schema_version=str(data.get("schema_version") or EXTENSION_CONTEXT_SCHEMA_VERSION),
            ticker=str(data.get("ticker") or "SBER").strip().upper().lstrip("@") or "SBER",
            captured_at=str(data.get("captured_at") or datetime.now(UTC).isoformat()),
            quote=to_decimal_strings(raw_quote) if isinstance(raw_quote, dict) else None,
            candles=candles_tuple,
            microstructure=_normalize_microstructure_payload(raw_micro)
            if isinstance(raw_micro, dict)
            else None,
            regime=to_decimal_strings(raw_regime) if isinstance(raw_regime, dict) else None,
            portfolio=to_decimal_strings(raw_portfolio)
            if isinstance(raw_portfolio, dict)
            else None,
            news_shocks=shocks_tuple,
        )


@dataclass(frozen=True)
class PluginMeta:
    """Declarative metadata exported by each plugin module as ``META``."""

    id: str
    name: str
    version: str
    author: str
    description: str
    target_assets: tuple[str, ...] = ("stock",)
    permissions: tuple[str, ...] = (
        "read_market",
        "chart_overlay",
        "screener_column",
        "propose_draft",
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "author": self.author,
            "description": self.description,
            "target_assets": list(self.target_assets),
            "permissions": list(self.permissions),
        }


@dataclass(frozen=True)
class PluginOverlay:
    """Horizontal price overlay drawn by a plugin onto the chart."""

    plugin_id: str
    ticker: str
    label: str
    price: str
    color: str = "#38bdf8"
    style: str = "dashed"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PluginBadge:
    """Custom column cell emitted by a plugin for the QUIK Market Screener."""

    plugin_id: str
    ticker: str
    column: str
    value: str
    tone: str = "neutral"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PluginRunResult:
    """Result envelope produced by running a single plugin in isolation."""

    plugin_id: str
    status: PluginRunStatus
    elapsed_ms: int
    logs: list[str] = field(default_factory=list)
    overlays: list[PluginOverlay] = field(default_factory=list)
    badges: list[PluginBadge] = field(default_factory=list)
    draft_proposals: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    ran_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "status": self.status,
            "elapsed_ms": self.elapsed_ms,
            "logs": list(self.logs),
            "overlays": [overlay.to_dict() for overlay in self.overlays],
            "badges": [badge.to_dict() for badge in self.badges],
            "draft_proposals": list(self.draft_proposals),
            "error": self.error,
            "ran_at": self.ran_at,
        }


class PluginContext:
    """Read-only market context with UI/draft-only mutation surface.

    Guarantees the Plugin-to-Money Wall: plugins can inspect quotes, candles,
    microstructure, bonds, and portfolio snapshots, draw overlays, set screener
    badges, and propose strictly ``DRAFT`` order diffs — never execute orders.
    """

    def __init__(
        self,
        plugin_id: str,
        active_ticker: str = "SBER",
        *,
        quote_provider: QuoteProvider | None = None,
        candles_provider: CandlesProvider | None = None,
        microstructure_provider: MicrostructureProvider | None = None,
        bonds_provider: BondsProvider | None = None,
        portfolio_provider: PortfolioProvider | None = None,
        regime_provider: RegimeProvider | None = None,
        news_shocks_provider: NewsShocksProvider | None = None,
        draft_proposer: DraftProposer | None = None,
        extension_context: ExtensionDataContext | None = None,
        max_logs: int = 200,
        max_overlays: int = 50,
        max_badges: int = 200,
    ) -> None:
        self._plugin_id = plugin_id
        self._active_ticker = _normalize_ticker(active_ticker)
        self._quote_provider = quote_provider
        self._candles_provider = candles_provider
        self._microstructure_provider = microstructure_provider
        self._bonds_provider = bonds_provider
        self._portfolio_provider = portfolio_provider
        self._regime_provider = regime_provider
        self._news_shocks_provider = news_shocks_provider
        self._draft_proposer = draft_proposer
        self._extension_context = extension_context or ExtensionDataContext(
            ticker=self._active_ticker,
            captured_at=datetime.now(UTC).isoformat(),
        )
        self._max_logs = max_logs
        self._max_overlays = max_overlays
        self._max_badges = max_badges

        self._logs: list[str] = []
        self._overlays: list[PluginOverlay] = []
        self._badges: list[PluginBadge] = []
        self._draft_proposals: list[dict[str, Any]] = []

    @property
    def extension_context(self) -> ExtensionDataContext:
        return self._extension_context

    def get_extension_context(self) -> dict[str, Any]:
        """Return a JSON-safe read-only dict copy of ExtensionDataContext v1."""
        return self._extension_context.to_dict()

    def get_regime(self, ticker: str | None = None) -> dict[str, Any] | None:
        """Return the causal market regime snapshot for ``ticker``."""
        clean = _normalize_ticker(ticker or self._active_ticker)
        if self._regime_provider is not None:
            raw = self._regime_provider(clean)
            if isinstance(raw, dict):
                cloned = to_decimal_strings(raw)
                return cloned if isinstance(cloned, dict) else None
        if clean == self._extension_context.ticker and self._extension_context.regime is not None:
            cloned = to_decimal_strings(self._extension_context.regime)
            return cloned if isinstance(cloned, dict) else None
        return None

    def get_news_shocks(self) -> list[dict[str, Any]]:
        """Return active high-impact news shock events as JSON-safe dicts."""
        if self._news_shocks_provider is not None:
            raw = self._news_shocks_provider()
            if isinstance(raw, list | tuple):
                return [to_decimal_strings(item) for item in raw if isinstance(item, dict)]
        return [to_decimal_strings(item) for item in self._extension_context.news_shocks]

    @property
    def plugin_id(self) -> str:
        return self._plugin_id

    @property
    def active_ticker(self) -> str:
        return self._active_ticker

    @property
    def logs(self) -> list[str]:
        return list(self._logs)

    @property
    def overlays(self) -> list[PluginOverlay]:
        return list(self._overlays)

    @property
    def badges(self) -> list[PluginBadge]:
        return list(self._badges)

    @property
    def draft_proposals(self) -> list[dict[str, Any]]:
        return list(self._draft_proposals)

    def log(self, message: str) -> None:
        """Append a redacted diagnostic line to the plugin run log."""
        if len(self._logs) >= self._max_logs:
            return
        text = redact_secrets(str(message)).strip()
        if len(text) > 1000:
            text = text[:997] + "..."
        self._logs.append(text)

    def get_quote(self, ticker: str) -> dict[str, Any] | None:
        """Return a read-only snapshot of the latest quote for ``ticker``."""
        if self._quote_provider is None:
            return None
        clean = _normalize_ticker(ticker)
        raw = self._quote_provider(clean)
        if raw is None:
            return None
        cloned = _safe_clone(raw)
        return cloned if isinstance(cloned, dict) else None

    def get_candles(
        self,
        ticker: str,
        timeframe: str = "15m",
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        """Return a read-only list of OHLCV candle dicts for ``ticker``."""
        if self._candles_provider is None:
            return []
        clean = _normalize_ticker(ticker)
        tf = timeframe.strip() or "15m"
        clamped_limit = max(1, min(int(limit), 1000))
        raw = self._candles_provider(clean, tf, clamped_limit)
        if not raw:
            return []
        result: list[dict[str, Any]] = []
        for item in raw[:clamped_limit]:
            cloned = _safe_clone(item)
            if isinstance(cloned, dict):
                result.append(cloned)
        return result

    def get_microstructure(self, ticker: str) -> dict[str, Any] | None:
        """Return a read-only orderbook/microstructure snapshot for ``ticker``."""
        if self._microstructure_provider is None:
            return None
        clean = _normalize_ticker(ticker)
        raw = self._microstructure_provider(clean)
        if raw is None:
            return None
        cloned = _safe_clone(raw)
        return cloned if isinstance(cloned, dict) else None

    def get_bonds(self) -> list[dict[str, Any]]:
        """Return a read-only list of loaded OFZ/corporate/VDO bond snapshots."""
        if self._bonds_provider is None:
            return []
        raw = self._bonds_provider()
        if not raw:
            return []
        result: list[dict[str, Any]] = []
        for item in raw:
            cloned = _safe_clone(item)
            if isinstance(cloned, dict):
                result.append(cloned)
        return result

    def get_portfolio(self) -> dict[str, Any] | None:
        """Return a read-only summary of the current portfolio."""
        if self._portfolio_provider is None:
            return None
        raw = self._portfolio_provider()
        if raw is None:
            return None
        cloned = _safe_clone(raw)
        return cloned if isinstance(cloned, dict) else None

    def add_overlay(
        self,
        label: str,
        price: Decimal | float | int | str,
        color: str = "#38bdf8",
        style: str = "dashed",
        ticker: str | None = None,
    ) -> PluginOverlay:
        """Register a horizontal price line overlay for the chart."""
        if len(self._overlays) >= self._max_overlays:
            raise ValueError(f"Превышен лимит линий графика ({self._max_overlays}).")
        clean_ticker = _normalize_ticker(ticker or self._active_ticker)
        clean_label = str(label).strip()
        if not clean_label:
            raise ValueError("Подпись линии графика не может быть пустой.")
        clean_style = style.strip().lower()
        if clean_style not in ALLOWED_OVERLAY_STYLES:
            raise ValueError(
                f"Недопустимый стиль линии '{style}'. Ожидается: solid, dashed, dotted."
            )
        clean_color = color.strip() or "#38bdf8"
        price_dec = _to_decimal(price, field_name="price")
        overlay = PluginOverlay(
            plugin_id=self._plugin_id,
            ticker=clean_ticker,
            label=clean_label[:64],
            price=_format_decimal(price_dec),
            color=clean_color[:32],
            style=clean_style,
        )
        self._overlays.append(overlay)
        return overlay

    def set_screener_badge(
        self,
        ticker: str,
        column: str,
        value: str,
        tone: str = "neutral",
    ) -> PluginBadge:
        """Set a custom badge cell in the QUIK Market Screener."""
        if len(self._badges) >= self._max_badges:
            raise ValueError(f"Превышен лимит бейджей скринера ({self._max_badges}).")
        clean_ticker = _normalize_ticker(ticker)
        clean_column = str(column).strip()
        if not clean_column:
            raise ValueError("Название колонки скринера не может быть пустым.")
        clean_tone = tone.strip().lower()
        if clean_tone not in ALLOWED_BADGE_TONES:
            raise ValueError(
                f"Недопустимый тон бейджа '{tone}'. "
                "Ожидается: neutral, positive, negative, warning, info."
            )
        badge = PluginBadge(
            plugin_id=self._plugin_id,
            ticker=clean_ticker,
            column=clean_column[:48],
            value=redact_secrets(str(value)).strip()[:64],
            tone=clean_tone,
        )
        self._badges.append(badge)
        return badge

    def propose_order_draft(
        self,
        ticker: str,
        side: str,
        quantity_lots: int,
        entry_price: Decimal | str | None = None,
        stop_loss: Decimal | str | None = None,
        take_profit: Decimal | str | None = None,
        thesis: str = "",
    ) -> dict[str, Any]:
        """Propose strictly a ``DRAFT`` order diff; never places or executes an order."""
        clean_ticker = _normalize_ticker(ticker)
        clean_side = side.strip().upper()
        if clean_side not in ALLOWED_ORDER_SIDES:
            raise ValueError("Сторона заявки должна быть 'BUY' или 'SELL'.")
        if isinstance(quantity_lots, bool) or int(quantity_lots) < 1:
            raise ValueError("Количество лотов должно быть целым числом >= 1.")

        proposal: dict[str, Any] = {
            "plugin_id": self._plugin_id,
            "source": f"plugin:{self._plugin_id}",
            "status": "DRAFT",
            "ticker": clean_ticker,
            "side": clean_side,
            "quantity_lots": int(quantity_lots),
            "entry_price": (
                _format_decimal(_to_decimal(entry_price, field_name="entry_price"))
                if entry_price is not None
                else None
            ),
            "stop_loss": (
                _format_decimal(_to_decimal(stop_loss, field_name="stop_loss"))
                if stop_loss is not None
                else None
            ),
            "take_profit": (
                _format_decimal(_to_decimal(take_profit, field_name="take_profit"))
                if take_profit is not None
                else None
            ),
            "thesis": redact_secrets(str(thesis)).strip()[:500],
            "created_at": datetime.now(UTC).isoformat(),
        }

        if self._draft_proposer is not None:
            try:
                callback_result = self._draft_proposer(copy.deepcopy(proposal))
                if isinstance(callback_result, dict):
                    cloned = _safe_clone(callback_result)
                    if isinstance(cloned, dict):
                        proposal.update(cloned)
                        # Hard Plugin-to-Money Wall invariant: plugin proposals stay DRAFT.
                        proposal["status"] = "DRAFT"
            except Exception as exc:  # noqa: BLE001
                err_text = redact_secrets(str(exc))
                proposal["draft_error"] = err_text
                self.log(f"Ошибка создания черновика заявки: {err_text}")

        self._draft_proposals.append(proposal)
        self.log(
            f"Черновик заявки (DRAFT): {clean_side} {clean_ticker} × {int(quantity_lots)} лот."
        )
        return copy.deepcopy(proposal)
