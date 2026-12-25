"""Schema validation for Binance TradFi perpetual WebSocket market events.

This module deliberately does not guess a TradFi WebSocket endpoint or stream
availability. A deployment must configure an endpoint verified for its region
and contract family before using this parser.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation


class TradFiWebSocketEventError(ValueError):
    """A WebSocket message cannot be safely accepted as a market event."""


SUPPORTED_EVENT_TYPES = {
    "bookTicker", "depthUpdate", "aggTrade", "markPriceUpdate",
}


def _positive_decimal(value, field):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise TradFiWebSocketEventError(f"invalid {field}") from exc
    if not number.is_finite() or number <= 0:
        raise TradFiWebSocketEventError(f"invalid {field}")
    return number


def parse_market_event(raw_message: str | bytes, *, expected_symbol: str) -> dict:
    """Parse raw or combined-stream JSON and validate event identity and fields."""
    if not isinstance(expected_symbol, str) or not expected_symbol or expected_symbol != expected_symbol.upper():
        raise ValueError("expected_symbol must be a nonempty uppercase symbol")
    try:
        payload = json.loads(raw_message)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TradFiWebSocketEventError("invalid WebSocket JSON") from exc
    if not isinstance(payload, dict):
        raise TradFiWebSocketEventError("WebSocket event must be an object")
    if isinstance(payload.get("data"), dict):
        stream = payload.get("stream")
        event = payload["data"]
        if not isinstance(stream, str) or not stream:
            raise TradFiWebSocketEventError("combined stream name is missing")
    else:
        event = payload
        stream = None

    event_type = event.get("e")
    symbol = event.get("s")
    if event_type not in SUPPORTED_EVENT_TYPES:
        raise TradFiWebSocketEventError("unsupported WebSocket event type")
    if symbol != expected_symbol:
        raise TradFiWebSocketEventError("WebSocket symbol mismatch")

    event_time = event.get("E")
    if isinstance(event_time, bool) or not isinstance(event_time, int) or event_time <= 0:
        raise TradFiWebSocketEventError("invalid WebSocket event timestamp")

    normalized = {
        "event_type": event_type,
        "symbol": symbol,
        "event_time_ms": event_time,
        "stream": stream,
    }
    if event_type == "bookTicker":
        normalized.update({
            "bid_price": format(_positive_decimal(event.get("b"), "bid price"), "f"),
            "bid_quantity": format(_positive_decimal(event.get("B"), "bid quantity"), "f"),
            "ask_price": format(_positive_decimal(event.get("a"), "ask price"), "f"),
            "ask_quantity": format(_positive_decimal(event.get("A"), "ask quantity"), "f"),
        })
        if Decimal(normalized["bid_price"]) >= Decimal(normalized["ask_price"]):
            raise TradFiWebSocketEventError("crossed or locked WebSocket bookTicker")
    elif event_type == "depthUpdate":
        first = event.get("U")
        final = event.get("u")
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in (first, final)):
            raise TradFiWebSocketEventError("invalid depth update sequence")
        if final < first:
            raise TradFiWebSocketEventError("reversed depth update sequence")
        for side in ("b", "a"):
            levels = event.get(side)
            if not isinstance(levels, list):
                raise TradFiWebSocketEventError("invalid depth update levels")
            for level in levels:
                if not isinstance(level, list) or len(level) < 2:
                    raise TradFiWebSocketEventError("malformed depth update level")
                _positive_decimal(level[0], "depth price")
                _positive_decimal(level[1], "depth quantity")
        normalized.update({"first_update_id": first, "final_update_id": final})
    elif event_type == "aggTrade":
        normalized.update({
            "price": format(_positive_decimal(event.get("p"), "trade price"), "f"),
            "quantity": format(_positive_decimal(event.get("q"), "trade quantity"), "f"),
            "trade_id": event.get("a"),
            "trade_time_ms": event.get("T"),
        })
        if isinstance(normalized["trade_id"], bool) or not isinstance(normalized["trade_id"], int) or normalized["trade_id"] < 0:
            raise TradFiWebSocketEventError("invalid aggregate trade id")
        if isinstance(normalized["trade_time_ms"], bool) or not isinstance(normalized["trade_time_ms"], int) or normalized["trade_time_ms"] <= 0:
            raise TradFiWebSocketEventError("invalid aggregate trade timestamp")
    else:
        normalized.update({
            "mark_price": format(_positive_decimal(event.get("p"), "mark price"), "f"),
            "index_price": format(_positive_decimal(event.get("i"), "index price"), "f"),
            "funding_rate": str(event.get("r")),
            "next_funding_time_ms": event.get("T"),
        })
        try:
            rate = Decimal(normalized["funding_rate"])
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise TradFiWebSocketEventError("invalid funding rate") from exc
        if not rate.is_finite():
            raise TradFiWebSocketEventError("invalid funding rate")
        if isinstance(normalized["next_funding_time_ms"], bool) or not isinstance(normalized["next_funding_time_ms"], int) or normalized["next_funding_time_ms"] <= 0:
            raise TradFiWebSocketEventError("invalid next funding timestamp")
    return normalized
