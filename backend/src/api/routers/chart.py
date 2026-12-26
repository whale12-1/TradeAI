"""REST CRUD for chart annotations and indicator presets."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import ValidationError

from src.domain.models import Timeframe
from src.services.chart import (
    ChartAnnotationInput,
    ChartAnnotationPatch,
    ChartAnnotationView,
    ChartConflictError,
    ChartNotFoundError,
    ChartService,
    CompareResponse,
    IndicatorComputeRequest,
    IndicatorComputeResponse,
    IndicatorMetadata,
    IndicatorPresetInput,
    IndicatorPresetPatch,
    IndicatorPresetView,
    VpvrResponse,
)


def create_chart_router(service: ChartService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/chart")

    @router.get("/annotations", response_model=list[ChartAnnotationView])
    async def list_annotations(
        ticker: str, timeframe: str | None = None, include_global: bool = Query(default=True)
    ) -> list[ChartAnnotationView]:
        return service.list_annotations(ticker, timeframe, include_global=include_global)

    @router.post("/annotations", response_model=ChartAnnotationView, status_code=201)
    async def create_annotation(body: ChartAnnotationInput) -> ChartAnnotationView:
        try:
            return service.create_annotation(body)
        except ChartConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except (ValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.patch("/annotations/{annotation_id}", response_model=ChartAnnotationView)
    async def update_annotation(
        annotation_id: str, body: ChartAnnotationPatch
    ) -> ChartAnnotationView:
        try:
            return service.update_annotation(annotation_id, body)
        except ChartNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except (ValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.delete("/annotations/{annotation_id}", status_code=204)
    async def delete_annotation(annotation_id: str) -> Response:
        if not service.delete_annotation(annotation_id):
            raise HTTPException(status_code=404, detail="Аннотация не найдена.")
        return Response(status_code=204)

    @router.get("/indicator-presets", response_model=list[IndicatorPresetView])
    async def list_presets() -> list[IndicatorPresetView]:
        return service.list_presets()

    @router.post("/indicator-presets", response_model=IndicatorPresetView, status_code=201)
    async def create_preset(body: IndicatorPresetInput) -> IndicatorPresetView:
        return service.create_preset(body)

    @router.patch("/indicator-presets/{preset_id}", response_model=IndicatorPresetView)
    async def update_preset(preset_id: str, body: IndicatorPresetPatch) -> IndicatorPresetView:
        try:
            return service.update_preset(preset_id, body)
        except ChartNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ChartConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @router.delete("/indicator-presets/{preset_id}", status_code=204)
    async def delete_preset(preset_id: str) -> Response:
        try:
            if not service.delete_preset(preset_id):
                raise HTTPException(status_code=404, detail="Пресет не найден.")
        except ChartConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return Response(status_code=204)

    @router.post("/indicators/compute", response_model=IndicatorComputeResponse)
    async def compute_indicators(body: IndicatorComputeRequest) -> IndicatorComputeResponse:
        try:
            return service.compute_indicators(body)
        except ChartNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.get("/indicators/metadata", response_model=list[IndicatorMetadata])
    async def indicator_metadata() -> list[IndicatorMetadata]:
        return service.indicator_metadata()

    @router.get("/vpvr", response_model=VpvrResponse)
    async def get_vpvr(
        ticker: str,
        timeframe: Timeframe,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
        bins: Annotated[int, Query(ge=12, le=48)] = 24,
    ) -> VpvrResponse:
        return service.vpvr(ticker, timeframe, from_ts, to_ts, bins)

    @router.get("/compare", response_model=CompareResponse)
    async def compare(
        ticker: str,
        benchmark: str,
        timeframe: Timeframe,
        mode: Literal["normalized_pct", "ratio"] = "normalized_pct",
    ) -> CompareResponse:
        return service.compare(ticker, benchmark, timeframe, mode)

    return router
