"""FastAPI router for Stage 8 QUIK screener, bonds table, and conditional orders."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from src.brokers.base import ReadOnlyBrokerError
from src.core.logging import redact_secrets
from src.domain.bonds import DEFAULT_BOND_COMMISSION_PCT
from src.domain.conditional_orders import (
    DEFAULT_PROTECTIVE_SPREAD_PCT,
    ConditionalOrderType,
    ExecutionVenue,
)
from src.domain.models import OrderSide
from src.domain.risk_engine import parse_strict_decimal
from src.domain.screener_formula import ScreenerFormulaError, parse_screener_formula
from src.services.conditional_orders import (
    ConditionalOrderBlockedError,
    ConditionalOrderConflictError,
    ConditionalOrderNotFoundError,
)
from src.services.screener_presets import (
    ScreenerFilterPresetCreate,
    ScreenerFilterPresetUpdate,
    ScreenerFormatRuleUpsert,
    ScreenerPresetNotFoundError,
)


def _parse_decimal(raw: str | Decimal | None, field_name: str) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return raw
    text = raw.strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Некорректное десятичное значение для {field_name}: {redact_secrets(text)}",
        ) from exc
    if not dec.is_finite():
        raise HTTPException(
            status_code=400,
            detail=f"Недопустимое значение для {field_name}.",
        )
    return dec


def _screener_csv_cell(value: Any) -> str:
    """Format a screener field for an Excel-friendly ``;``-separated CSV cell."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, Decimal):
        return format(value, "f")
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text.replace(";", ",")


def _screener_csv_plugin_signals(raw: Any) -> str:
    if not isinstance(raw, dict) or not raw:
        return ""
    parts: list[str] = []
    for plugin_id, payload in raw.items():
        if isinstance(payload, dict):
            value = payload.get("value")
            parts.append(f"{plugin_id}={value}" if value is not None else str(plugin_id))
        else:
            parts.append(f"{plugin_id}={payload}")
    return " | ".join(parts)


_MSK_TZ = timezone(timedelta(hours=3))

SCREENER_CSV_COLUMNS: tuple[str, ...] = (
    "Тикер",
    "Название",
    "Класс",
    "Режим торгов",
    "Цена",
    "Изм %",
    "Оборот ₽",
    "Спред bps",
    "RVOL",
    "Откл. VWAP %",
    "Режим рынка",
    "Новостной шок",
    "YTM %",
    "Сигналы плагинов",
)


class BondCalculateRequest(BaseModel):
    secid: str = Field(min_length=1, max_length=64)
    lots: int = Field(ge=1)
    commission_pct: str | None = None
    price_pct: str | None = None


class ConditionalOrderDraftRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=32)
    trigger_ticker: str | None = Field(default=None, min_length=1, max_length=32)
    side: OrderSide
    order_type: ConditionalOrderType
    lots: int = Field(ge=1)
    trigger_price: str | None = None
    protective_spread_pct: str | None = None
    trail_offset_pct: str | None = None
    reference_price: str | None = None
    take_profit_price: str | None = None
    stop_loss_price: str | None = None
    execution_venue: ExecutionVenue | None = None
    trailing_indent: Decimal | None = None
    trailing_spread: Decimal | None = None
    indent_type: str | None = None

    @field_validator("trailing_indent", "trailing_spread", mode="before")
    @classmethod
    def _trailing_decimals(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


class MoveConditionalPriceRequest(BaseModel):
    trigger_price: str = Field(min_length=1, max_length=64)


class ScreenerFormulaValidateRequest(BaseModel):
    expr: str = Field(min_length=1, max_length=512)


def _preset_conflict_status(exc: ValueError) -> int:
    return 409 if "already exists" in str(exc) else 422


class StopActionRequest(BaseModel):
    confirm: bool
    idempotency_key: str = Field(min_length=1, max_length=64)
    source: str = "manual"


class StopReplaceRequest(StopActionRequest):
    target_price: Decimal | None = None
    trailing_indent: Decimal | None = None
    trailing_spread: Decimal | None = None
    indent_type: str | None = None

    @field_validator("target_price", "trailing_indent", "trailing_spread", mode="before")
    @classmethod
    def _decimals(cls, value: Any, info: Any) -> Decimal | None:
        return parse_strict_decimal(value, field_name=str(info.field_name))


def create_quik_router(
    screener_service: Any,
    bonds_service: Any,
    conditional_service: Any,
    bonds_analytics_service: Any = None,
    screener_presets_service: Any = None,
) -> APIRouter:
    """Create APIRouter under /api/v1 exposing QUIK screener, bonds, and conditional orders."""
    router = APIRouter(prefix="/api/v1")

    def _require_presets() -> Any:
        if screener_presets_service is None:
            raise HTTPException(status_code=503, detail="Пресеты скринера недоступны.")
        return screener_presets_service

    def _resolve_filter_expression(
        filter_expr: str | None, filter_preset_id: str | None
    ) -> str | None:
        if filter_expr is None and filter_preset_id is None:
            return None
        if filter_preset_id is not None and screener_presets_service is None:
            raise HTTPException(status_code=503, detail="Пресеты скринера недоступны.")
        try:
            if screener_presets_service is not None:
                return str(
                    screener_presets_service.resolve_filter_expr(
                        filter_expr=filter_expr, filter_preset_id=filter_preset_id
                    )
                )
            if filter_expr is None:
                return None
            return parse_screener_formula(filter_expr).expr
        except ScreenerPresetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ScreenerFormulaError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None

    @router.get("/quik/screener")
    async def get_screener(
        asset_class: str = Query(default="all"),
        preset: str = Query(default="all"),
        sort_by: str = Query(default="turnover_rub"),
        sort_dir: str = Query(default="desc"),
        search: str | None = Query(default=None),
        min_turnover_rub: str | None = Query(default=None),
        filter_expr: str | None = Query(default=None),
        filter_preset_id: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        if screener_service is None:
            raise HTTPException(status_code=503, detail="Модуль скринера недоступен.")
        min_turnover_dec = _parse_decimal(min_turnover_rub, "min_turnover_rub")
        resolved_filter = _resolve_filter_expression(filter_expr, filter_preset_id)
        try:
            get_page = getattr(screener_service, "get_screener_page", None)
            if callable(get_page):
                page_kwargs: dict[str, Any] = {
                    "asset_class": asset_class,
                    "preset": preset,
                    "sort_by": sort_by,
                    "sort_dir": sort_dir,
                    "search": search,
                    "min_turnover_rub": min_turnover_dec,
                    "limit": limit,
                    "offset": offset,
                }
                if resolved_filter is not None:
                    page_kwargs["filter_expr"] = resolved_filter
                rows, total_count, universe_counts = await get_page(**page_kwargs)
            else:
                all_rows = await screener_service.get_screener(
                    asset_class=asset_class,
                    preset=preset,
                    sort_by=sort_by,
                    sort_dir=sort_dir,
                    search=search,
                )
                if resolved_filter is not None:
                    compiled = parse_screener_formula(resolved_filter)
                    all_rows = [r for r in all_rows if compiled.evaluate(r)]
                universe_counts = {
                    "stocks": sum(1 for r in all_rows if r.asset_class == "stock"),
                    "futures": sum(1 for r in all_rows if r.asset_class == "futures"),
                    "bonds": sum(1 for r in all_rows if r.asset_class == "bond"),
                }
                total_count = len(all_rows)
                rows = all_rows[offset : offset + limit]
            payload_rows = [r.model_dump(mode="json") for r in rows]
            tone_maps: list[dict[str, Any]]
            if screener_presets_service is not None:
                tone_maps = list(screener_presets_service.evaluate_tones(rows))
            else:
                tone_maps = [{"row_tone": None, "cell_tones": {}} for _ in rows]
            for row_payload, tone_map in zip(payload_rows, tone_maps, strict=True):
                row_payload["row_tone"] = tone_map.get("row_tone")
                row_payload["cell_tones"] = dict(tone_map.get("cell_tones") or {})
            return {
                "rows": payload_rows,
                "count": len(payload_rows),
                "total_count": total_count,
                "limit": limit,
                "offset": offset,
                "universe_counts": universe_counts,
                "asset_class": asset_class,
                "preset": preset,
                "sort_by": sort_by,
                "sort_dir": sort_dir,
                "filter_expr": resolved_filter,
            }
        except ScreenerFormulaError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/quik/screener/export.csv")
    async def export_screener_csv(
        asset_class: str = Query(default="all"),
        preset: str = Query(default="all"),
        sort_by: str = Query(default="turnover_rub"),
        sort_dir: str = Query(default="desc"),
        search: str | None = Query(default=None),
        min_turnover_rub: str | None = Query(default=None),
    ) -> Response:
        """Export the current filtered QUIK Table of Trades as UTF-8 BOM CSV for Excel."""
        if screener_service is None:
            raise HTTPException(status_code=503, detail="Модуль скринера недоступен.")
        min_turnover_dec = _parse_decimal(min_turnover_rub, "min_turnover_rub")
        try:
            get_all = getattr(screener_service, "get_screener", None)
            if callable(get_all):
                rows = await get_all(
                    asset_class=asset_class,
                    preset=preset,
                    sort_by=sort_by,
                    sort_dir=sort_dir,
                    search=search,
                    min_turnover_rub=min_turnover_dec,
                    limit=10_000,
                )
            else:
                rows, _total, _counts = await screener_service.get_screener_page(
                    asset_class=asset_class,
                    preset=preset,
                    sort_by=sort_by,
                    sort_dir=sort_dir,
                    search=search,
                    min_turnover_rub=min_turnover_dec,
                    limit=500,
                    offset=0,
                )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
        writer.writerow(list(SCREENER_CSV_COLUMNS))
        for row in rows:
            shock = getattr(row, "active_news_shock", None)
            writer.writerow(
                [
                    _screener_csv_cell(getattr(row, "ticker", "")),
                    _screener_csv_cell(getattr(row, "name", "")),
                    _screener_csv_cell(getattr(row, "asset_class", "")),
                    _screener_csv_cell(getattr(row, "board", "")),
                    _screener_csv_cell(getattr(row, "last_price", None)),
                    _screener_csv_cell(getattr(row, "change_pct", None)),
                    _screener_csv_cell(getattr(row, "turnover_rub", None)),
                    _screener_csv_cell(getattr(row, "spread_bps", None)),
                    _screener_csv_cell(getattr(row, "rvol", None)),
                    _screener_csv_cell(getattr(row, "vwap_dist_pct", None)),
                    _screener_csv_cell(getattr(row, "regime", None)),
                    "SHOCK" if shock else "",
                    _screener_csv_cell(getattr(row, "ytm_pct", None)),
                    _screener_csv_cell(
                        _screener_csv_plugin_signals(getattr(row, "plugin_signals", None))
                    ),
                ]
            )
        payload = "\ufeff" + buffer.getvalue()
        stamp = datetime.now(tz=_MSK_TZ).strftime("%Y%m%d_%H%M%S")
        filename = f"quik_screener_{stamp}.csv"
        return Response(
            content=payload.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Export-Rows": str(len(rows)),
            },
        )

    @router.get("/quik/screener/filters")
    async def list_screener_filters() -> dict[str, Any]:
        service = _require_presets()
        presets = service.list_filter_presets()
        return {
            "filters": [preset.model_dump(mode="json") for preset in presets],
            "count": len(presets),
        }

    @router.post("/quik/screener/filters")
    async def create_screener_filter(body: ScreenerFilterPresetCreate) -> dict[str, Any]:
        service = _require_presets()
        try:
            created = service.create_filter_preset(body)
            return {"filter": created.model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(
                status_code=_preset_conflict_status(exc), detail=redact_secrets(str(exc))
            ) from None

    @router.put("/quik/screener/filters/{filter_id}")
    async def update_screener_filter(
        filter_id: str, body: ScreenerFilterPresetUpdate
    ) -> dict[str, Any]:
        service = _require_presets()
        try:
            updated = service.update_filter_preset(filter_id, body)
            return {"filter": updated.model_dump(mode="json")}
        except ScreenerPresetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(
                status_code=_preset_conflict_status(exc), detail=redact_secrets(str(exc))
            ) from None

    @router.delete("/quik/screener/filters/{filter_id}")
    async def delete_screener_filter(filter_id: str) -> dict[str, Any]:
        service = _require_presets()
        try:
            service.delete_filter_preset(filter_id)
            return {"deleted": True, "id": filter_id}
        except ScreenerPresetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.post("/quik/screener/filters/validate")
    async def validate_screener_filter(body: ScreenerFormulaValidateRequest) -> dict[str, Any]:
        try:
            compiled = parse_screener_formula(body.expr)
        except ScreenerFormulaError as exc:
            raise HTTPException(status_code=422, detail=redact_secrets(str(exc))) from None
        return {
            "valid": True,
            "expr": compiled.expr,
            "fields_used": list(compiled.fields_used),
            "node_count": compiled.node_count,
            "max_depth": compiled.max_depth,
        }

    @router.get("/quik/screener/format-rules")
    async def list_format_rules() -> dict[str, Any]:
        service = _require_presets()
        rules = service.list_format_rules()
        return {
            "rules": [rule.model_dump(mode="json") for rule in rules],
            "count": len(rules),
        }

    @router.post("/quik/screener/format-rules")
    async def create_format_rule(body: ScreenerFormatRuleUpsert) -> dict[str, Any]:
        service = _require_presets()
        try:
            created = service.create_format_rule(body)
            return {"rule": created.model_dump(mode="json")}
        except ValueError as exc:
            raise HTTPException(
                status_code=_preset_conflict_status(exc), detail=redact_secrets(str(exc))
            ) from None

    @router.put("/quik/screener/format-rules/{rule_id}")
    async def update_format_rule(rule_id: str, body: ScreenerFormatRuleUpsert) -> dict[str, Any]:
        service = _require_presets()
        try:
            updated = service.update_format_rule(rule_id, body)
            return {"rule": updated.model_dump(mode="json")}
        except ScreenerPresetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(
                status_code=_preset_conflict_status(exc), detail=redact_secrets(str(exc))
            ) from None

    @router.delete("/quik/screener/format-rules/{rule_id}")
    async def delete_format_rule(rule_id: str) -> dict[str, Any]:
        service = _require_presets()
        try:
            service.delete_format_rule(rule_id)
            return {"deleted": True, "id": rule_id}
        except ScreenerPresetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None

    @router.get("/bonds")
    async def list_bonds(
        bond_type: str | None = Query(default=None),
        min_ytm: str | None = Query(default=None),
        max_years: str | None = Query(default=None),
        search: str | None = Query(default=None),
        sort_by: str = Query(default="ytm_pct"),
        sort_dir: str = Query(default="desc"),
    ) -> dict[str, Any]:
        if bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль облигаций недоступен.")
        min_ytm_dec = _parse_decimal(min_ytm, "min_ytm")
        max_years_dec = _parse_decimal(max_years, "max_years")
        try:
            items = bonds_service.list_bonds(
                bond_type=bond_type,
                min_ytm=min_ytm_dec,
                max_years=max_years_dec,
                search=search,
                sort_by=sort_by,
                sort_dir=sort_dir,
            )
            if bonds_analytics_service is not None and callable(
                getattr(bonds_analytics_service, "enrich_bonds_with_gspread", None)
            ):
                serialized = bonds_analytics_service.enrich_bonds_with_gspread(items)
            else:
                serialized = [b.model_dump(mode="json") for b in items]
            return {
                "bonds": serialized,
                "count": len(serialized),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bonds/refresh")
    async def refresh_bonds() -> dict[str, Any]:
        if bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль облигаций недоступен.")
        try:
            items = await bonds_service.refresh_bonds()
            if bonds_analytics_service is not None and callable(
                getattr(bonds_analytics_service, "enrich_bonds_with_gspread", None)
            ):
                serialized = bonds_analytics_service.enrich_bonds_with_gspread(items)
            else:
                serialized = [b.model_dump(mode="json") for b in items]
            return {
                "bonds": serialized,
                "count": len(serialized),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/bonds/calculate")
    async def calculate_bond(body: BondCalculateRequest) -> dict[str, Any]:
        if bonds_service is None:
            raise HTTPException(status_code=503, detail="Модуль облигаций недоступен.")
        comm_pct = _parse_decimal(body.commission_pct, "commission_pct")
        price_override = _parse_decimal(body.price_pct, "price_pct")
        try:
            eff_comm = comm_pct if comm_pct is not None else DEFAULT_BOND_COMMISSION_PCT
            if bonds_analytics_service is not None and callable(
                getattr(bonds_analytics_service, "calculate_analytics", None)
            ):
                get_bond = getattr(bonds_service, "get_bond", None)
                bond_obj = get_bond(body.secid) if callable(get_bond) else None
                if bond_obj is None:
                    matches = [
                        b
                        for b in bonds_service.list_bonds()
                        if b.secid.upper() == body.secid.upper()
                    ]
                    if not matches:
                        raise KeyError(f"Облигация {body.secid} не найдена.")
                    bond_obj = matches[0]
                calc = bonds_analytics_service.calculate_analytics(
                    bond_obj,
                    body.lots,
                    commission_pct=eff_comm,
                    price_pct_override=price_override,
                )
            else:
                calc = bonds_service.calculate_purchase(
                    body.secid,
                    body.lots,
                    commission_pct=eff_comm,
                )
            return dict(calc.model_dump(mode="json"))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.get("/orders/conditional")
    async def list_conditional_orders(
        status: str | None = Query(default=None),
        ticker: str | None = Query(default=None),
    ) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            orders = conditional_service.list_orders(status=status, ticker=ticker)
            return {
                "orders": [o.model_dump(mode="json") for o in orders],
                "count": len(orders),
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/draft")
    async def create_conditional_draft(body: ConditionalOrderDraftRequest) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        trigger_dec = _parse_decimal(body.trigger_price, "trigger_price")
        spread_dec = _parse_decimal(body.protective_spread_pct, "protective_spread_pct")
        trail_dec = _parse_decimal(body.trail_offset_pct, "trail_offset_pct")
        ref_dec = _parse_decimal(body.reference_price, "reference_price")
        tp_dec = _parse_decimal(body.take_profit_price, "take_profit_price")
        sl_dec = _parse_decimal(body.stop_loss_price, "stop_loss_price")
        try:
            created = conditional_service.create_draft(
                ticker=body.ticker,
                trigger_ticker=body.trigger_ticker,
                side=body.side,
                order_type=body.order_type,
                lots=body.lots,
                trigger_price=trigger_dec,
                protective_spread_pct=(
                    spread_dec if spread_dec is not None else DEFAULT_PROTECTIVE_SPREAD_PCT
                ),
                trail_offset_pct=trail_dec,
                reference_price=ref_dec,
                take_profit_price=tp_dec,
                stop_loss_price=sl_dec,
                execution_venue=body.execution_venue,
                trailing_indent=body.trailing_indent,
                trailing_spread=body.trailing_spread,
                indent_type=body.indent_type,
            )
            serialized = [o.model_dump(mode="json") for o in created]
            return {
                "order": serialized[0],
                "orders": serialized,
                "oco_group_id": created[0].oco_group_id,
                "count": len(serialized),
            }
        except ConditionalOrderBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            status = 422 if "CROSS_TICKER_REQUIRES_LOCAL_TERMINAL" in str(exc) else 400
            raise HTTPException(status_code=status, detail=redact_secrets(str(exc))) from None
        except ReadOnlyBrokerError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/{order_id}/approve")
    async def approve_conditional_order(order_id: str) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            approve_async = getattr(conditional_service, "approve_async", None)
            if callable(approve_async):
                activated = await approve_async(order_id)
            else:
                activated = conditional_service.approve(order_id)
            serialized = [o.model_dump(mode="json") for o in activated]
            return {
                "order": serialized[0],
                "orders": serialized,
                "count": len(serialized),
            }
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except (ConditionalOrderBlockedError, ConditionalOrderConflictError) as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/{order_id}/cancel")
    async def cancel_conditional_order(order_id: str) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            cancel_async = getattr(conditional_service, "cancel_async", None)
            if callable(cancel_async):
                cancelled = await cancel_async(order_id)
            else:
                cancelled = conditional_service.cancel(order_id)
            serialized = [o.model_dump(mode="json") for o in cancelled]
            return {
                "order": serialized[0],
                "orders": serialized,
                "count": len(serialized),
            }
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ConditionalOrderConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    @router.post("/stops/{stop_id}/replace")
    async def replace_stop(stop_id: str, body: StopReplaceRequest) -> dict[str, Any]:
        try:
            result = await conditional_service.replace_stop_safely(
                stop_id,
                target_price=body.target_price,
                trailing_indent=body.trailing_indent,
                trailing_spread=body.trailing_spread,
                indent_type=body.indent_type,
                confirm=body.confirm,
                idempotency_key=body.idempotency_key,
                source=body.source,
            )
            return dict(result)
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except (ConditionalOrderConflictError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.post("/stops/{stop_id}/force-execute")
    async def force_execute_stop(stop_id: str, body: StopActionRequest) -> dict[str, Any]:
        try:
            result = await conditional_service.force_execute(
                stop_id,
                confirm=body.confirm,
                idempotency_key=body.idempotency_key,
                source=body.source,
            )
            return dict(result)
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ConditionalOrderConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=redact_secrets(str(exc))) from None

    @router.patch("/conditional-orders/{order_id}/price")
    async def move_conditional_order_price(
        order_id: str,
        body: MoveConditionalPriceRequest,
    ) -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        parsed_price = _parse_decimal(body.trigger_price, "trigger_price")
        if parsed_price is None or parsed_price <= Decimal("0"):
            raise HTTPException(
                status_code=400,
                detail="trigger_price должен быть положительным числом.",
            )
        try:
            moved = conditional_service.move_trigger_price(order_id, parsed_price)
            return {"order": moved.model_dump(mode="json")}
        except ConditionalOrderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=redact_secrets(str(exc))) from None
        except ConditionalOrderBlockedError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ConditionalOrderConflictError as exc:
            raise HTTPException(status_code=409, detail=redact_secrets(str(exc))) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from None

    @router.post("/orders/conditional/cancel-all")
    async def cancel_all_conditional_orders() -> dict[str, Any]:
        if conditional_service is None:
            raise HTTPException(status_code=503, detail="Модуль условных заявок недоступен.")
        try:
            cancelled_count = int(conditional_service.cancel_all())
            return {"cancelled_count": cancelled_count}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=redact_secrets(str(exc))) from None

    return router
