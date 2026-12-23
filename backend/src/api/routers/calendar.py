"""Unified market and portfolio calendar API."""

from typing import Annotated

from fastapi import APIRouter, Query

from src.services.calendar import CalendarResponse, CalendarScope, CalendarService, EventType


def create_calendar_router(service: CalendarService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/calendar")

    @router.get("/events", response_model=CalendarResponse)
    async def get_events(
        days_ahead: Annotated[int, Query(ge=1, le=365)] = 30,
        scope: CalendarScope = "portfolio",
        event_types: Annotated[list[EventType] | None, Query()] = None,
    ) -> CalendarResponse:
        return await service.get_events(
            days_ahead=days_ahead,
            scope=scope,
            event_types=set(event_types) if event_types else None,
        )

    return router
