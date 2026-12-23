"""Deterministic T-Invest push transport tests without network or wall-clock sleeps."""

from __future__ import annotations

from decimal import Decimal

from src.brokers.tinvest_stream import TInvestPushStream


def _stream() -> TInvestPushStream:
    return TInvestPushStream(
        token="test-token",
        account_id="acc-1",
        market_url="wss://example.test/market",
        orders_url="wss://example.test/orders",
    )


def test_push_parser_uses_bounded_orderbook_and_tape_caches() -> None:
    stream = _stream()
    stream.request_ticker("SBER", "uid-sber")
    stream.stream_connected = True
    stream._apply_market_payload(
        {
            "orderbook": {
                "instrumentUid": "uid-sber",
                "bids": [{"price": {"units": "300", "nano": 0}, "quantity": "2"}],
                "asks": [{"price": {"units": "301", "nano": 0}, "quantity": "3"}],
                "orderBookTime": "2026-12-23T12:00:00Z",
            }
        }
    )
    stream._apply_market_payload(
        {
            "trade": {
                "instrumentUid": "uid-sber",
                "price": {"units": "300", "nano": 500000000},
                "quantity": "4",
                "direction": "TRADE_DIRECTION_BUY",
                "time": "2026-12-23T12:00:01Z",
            }
        }
    )

    orderbook = stream.get_orderbook("SBER")
    assert orderbook is not None
    assert orderbook.source == "tinvest_grpc_stream"
    assert orderbook.bids[0].total_rub == Decimal("600.00")
    tape = stream.get_tape("SBER", 30)
    assert tape is not None and tape[0].notional_rub == Decimal("1202.00")


def test_push_status_is_honest_about_rest_fallback() -> None:
    stream = _stream()
    assert stream.status() == {
        "transport_mode": "rest_polling",
        "stream_connected": False,
        "stream_reconnects": 0,
        "last_fallback_reason": "STREAM_NOT_STARTED",
    }
    stream.stream_connected = True
    stream.last_fallback_reason = None
    assert stream.status()["transport_mode"] == "grpc_stream"
