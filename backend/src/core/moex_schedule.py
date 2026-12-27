"""Deterministic weekday schedule for the QA harness, not an exchange calendar."""

from datetime import datetime, time, timedelta
from typing import TypedDict
from zoneinfo import ZoneInfo


class MoexSession(TypedDict):
    msk_time_iso: str
    phase: str
    is_trading_open: bool
    is_clearing: bool
    next_transition_msk: str


_TRANSITIONS = (
    (time(6, 50), "PRE_OPEN_MORNING"),
    (time(9, 50), "OPEN_AUCTION"),
    (time(10), "MAIN_SESSION"),
    (time(14), "CLEARING_INTRADAY"),
    (time(14, 5), "MAIN_SESSION"),
    (time(18, 40), "CLOSE_AUCTION"),
    (time(18, 50), "CLEARING_EVENING"),
    (time(19, 5), "EVENING_SESSION"),
    (time(23, 50), "CLOSED_OVERNIGHT"),
)


def moex_session(now_utc: datetime) -> MoexSession:
    """Classify an injected instant; auctions are not continuous fill windows."""
    if now_utc.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    moscow = ZoneInfo("Europe/Moscow")
    now = now_utc.astimezone(moscow)
    day = now.date()
    phase = "CLOSED_OVERNIGHT"
    if now.weekday() >= 5:
        phase = "CLOSED_WEEKEND"
        next_transition = datetime.combine(day + timedelta(days=7 - now.weekday()), time(), moscow)
    else:
        next_transition = datetime.combine(day + timedelta(days=1), time(6, 50), moscow)
        if now.weekday() == 4:
            next_transition = datetime.combine(day + timedelta(days=1), time(), moscow)
        for boundary, next_phase in _TRANSITIONS:
            if now.time() < boundary:
                next_transition = datetime.combine(day, boundary, moscow)
                break
            phase = next_phase

    return {
        "msk_time_iso": now.isoformat(),
        "phase": phase,
        "is_trading_open": phase in {"MAIN_SESSION", "EVENING_SESSION"},
        "is_clearing": phase.startswith("CLEARING_"),
        "next_transition_msk": next_transition.isoformat(),
    }
