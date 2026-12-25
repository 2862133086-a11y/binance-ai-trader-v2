"""Fail-closed local USD-M order book synchronization.

Implements Binance's documented REST snapshot + diff-depth sequence protocol.
This is read-only market data; it never creates or submits orders.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from urllib.request import urlopen
from typing import Any

from backend.market_data.http_client import request_json


BASE_URL = "https://fapi.binance.com"
DEPTH_PATH = "/fapi/v1/depth"
SNAPSHOT_LIMIT = 1000
REQUEST_TIMEOUT_SECONDS = 10


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _decimal(value: Any, field: str, *, allow_zero: bool = False) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field} is invalid")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} is invalid") from None
    if not number.is_finite() or number < 0 or (number == 0 and not allow_zero):
        raise ValueError(f"{field} is outside the allowed range")
    return number


def _symbol(value: Any) -> str:
    if not isinstance(value, str) or value != value.strip().upper():
        raise ValueError("symbol must be normalized uppercase")
    if not value.endswith("USDT") or len(value) > 64:
        raise ValueError("only USDT-margined symbols are supported")
    return value


def _normalize_levels(levels: Any, field: str) -> list[tuple[str, str]]:
    if not isinstance(levels, list):
        raise ValueError(f"{field} must be a list")
    result = []
    for level in levels:
        if not isinstance(level, (list, tuple)) or len(level) != 2:
            raise ValueError(f"{field} contains an invalid level")
        price = _decimal(level[0], f"{field}.price")
        quantity = _decimal(level[1], f"{field}.quantity", allow_zero=True)
        result.append((format(price, "f"), format(quantity, "f")))
    return result


def normalize_depth_event(payload: dict, *, expected_symbol: str) -> dict:
    """Validate one official USD-M diff-depth event."""
    symbol = _symbol(expected_symbol)
    if not isinstance(payload, dict) or payload.get("e") != "depthUpdate":
        raise ValueError("payload is not a Binance depthUpdate event")
    if payload.get("s") != symbol:
        raise ValueError("depth event symbol mismatch")
    symbol_type = payload.get("st")
    if isinstance(symbol_type, bool) or not isinstance(symbol_type, int) or symbol_type != 1:
        raise ValueError("depth event is not verified as a USD-M (UM) contract")
    first_id = _positive_int(payload.get("U"), "U")
    final_id = _positive_int(payload.get("u"), "u")
    previous_id = _positive_int(payload.get("pu"), "pu")
    if final_id < first_id:
        raise ValueError("depth update id range is invalid")
    return {
        "symbol": symbol,
        "event_time": _positive_int(payload.get("E"), "E"),
        "transaction_time": _positive_int(payload.get("T"), "T"),
        "first_update_id": first_id,
        "final_update_id": final_id,
        "previous_final_update_id": previous_id,
        "bids": _normalize_levels(payload.get("b"), "b"),
        "asks": _normalize_levels(payload.get("a"), "a"),
    }


def fetch_usdm_depth_snapshot(
    symbol: str, *, limit: int = SNAPSHOT_LIMIT, opener=urlopen,
) -> dict:
    """Fetch an unauthenticated public USD-M depth snapshot."""
    normalized = _symbol(symbol)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit not in {5, 10, 20, 50, 100, 500, 1000}:
        raise ValueError("depth snapshot limit is unsupported")
    query = urlencode({"symbol": normalized, "limit": limit})
    return request_json(
        f"{BASE_URL}{DEPTH_PATH}?{query}",
        timeout=REQUEST_TIMEOUT_SECONDS,
        opener=opener,
        budget=None,
    )


class LocalUsdMOrderBook:
    """A bounded local order book that remains unavailable until sequence-synced."""

    def __init__(
        self, symbol: str, *, max_buffer_events: int = 5000,
        max_levels_per_side: int = 1000,
    ):
        self.symbol = _symbol(symbol)
        if isinstance(max_buffer_events, bool) or not isinstance(max_buffer_events, int) or max_buffer_events < 1:
            raise ValueError("max_buffer_events must be positive")
        if isinstance(max_levels_per_side, bool) or not isinstance(max_levels_per_side, int) or max_levels_per_side < 1:
            raise ValueError("max_levels_per_side must be positive")
        self.max_buffer_events = max_buffer_events
        self.max_levels_per_side = max_levels_per_side
        self.bids: dict[str, Decimal] = {}
        self.asks: dict[str, Decimal] = {}
        self.last_update_id: int | None = None
        self.buffer: list[dict] = []
        self.synchronized = False
        self.status = "awaiting_snapshot"

    def _invalidate(self, status: str, *, keep_event: dict | None = None) -> None:
        self.bids.clear()
        self.asks.clear()
        self.last_update_id = None
        self.synchronized = False
        self.status = status
        self.buffer = [keep_event] if keep_event is not None else []

    def _apply_levels(self, event: dict) -> None:
        for price_text, quantity_text in event["bids"]:
            if Decimal(quantity_text) == 0:
                self.bids.pop(price_text, None)
            else:
                self.bids[price_text] = Decimal(quantity_text)
        for price_text, quantity_text in event["asks"]:
            if Decimal(quantity_text) == 0:
                self.asks.pop(price_text, None)
            else:
                self.asks[price_text] = Decimal(quantity_text)
        if self.bids and self.asks:
            if max(Decimal(price) for price in self.bids) >= min(Decimal(price) for price in self.asks):
                raise ValueError("local order book is crossed")
        if len(self.bids) > self.max_levels_per_side:
            keep = sorted(self.bids, key=Decimal, reverse=True)[:self.max_levels_per_side]
            self.bids = {price: self.bids[price] for price in keep}
        if len(self.asks) > self.max_levels_per_side:
            keep = sorted(self.asks, key=Decimal)[:self.max_levels_per_side]
            self.asks = {price: self.asks[price] for price in keep}

    def buffer_event(self, payload: dict) -> bool:
        event = normalize_depth_event(payload, expected_symbol=self.symbol)
        if self.synchronized:
            if event["final_update_id"] <= self.last_update_id:
                return False
            if event["previous_final_update_id"] != self.last_update_id:
                self._invalidate("sequence_gap", keep_event=event)
                return False
            try:
                self._apply_levels(event)
            except ValueError:
                self._invalidate("invalid_book_after_update", keep_event=event)
                return False
            self.last_update_id = event["final_update_id"]
            return True

        if self.buffer and event["final_update_id"] <= self.buffer[-1]["final_update_id"]:
            return False
        if self.buffer and event["previous_final_update_id"] != self.buffer[-1]["final_update_id"]:
            self._invalidate("buffer_sequence_gap", keep_event=event)
            return False
        self.buffer.append(event)
        if len(self.buffer) > self.max_buffer_events:
            self._invalidate("buffer_overflow")
            return False
        self.status = "buffering"
        return True

    def apply_snapshot(self, snapshot: dict) -> bool:
        if not isinstance(snapshot, dict):
            self._invalidate("invalid_snapshot")
            return False
        try:
            snapshot_id = _positive_int(snapshot.get("lastUpdateId"), "lastUpdateId")
            bids = {
                price: Decimal(quantity)
                for price, quantity in _normalize_levels(snapshot.get("bids"), "bids")
                if Decimal(quantity) > 0
            }
            asks = {
                price: Decimal(quantity)
                for price, quantity in _normalize_levels(snapshot.get("asks"), "asks")
                if Decimal(quantity) > 0
            }
            if not bids or not asks or max(map(Decimal, bids)) >= min(map(Decimal, asks)):
                raise ValueError("snapshot order book is empty or crossed")
        except (ValueError, TypeError):
            self._invalidate("invalid_snapshot")
            return False

        if len(bids) > self.max_levels_per_side:
            keep = sorted(bids, key=Decimal, reverse=True)[:self.max_levels_per_side]
            bids = {price: bids[price] for price in keep}
        if len(asks) > self.max_levels_per_side:
            keep = sorted(asks, key=Decimal)[:self.max_levels_per_side]
            asks = {price: asks[price] for price in keep}
        self.bids, self.asks = bids, asks
        self.last_update_id = snapshot_id
        events = [event for event in self.buffer if event["final_update_id"] >= snapshot_id]
        first_index = next(
            (
                index for index, event in enumerate(events)
                if event["first_update_id"] <= snapshot_id <= event["final_update_id"]
            ),
            None,
        )
        if first_index is None:
            self._invalidate("snapshot_not_bridged")
            return False

        previous_id = snapshot_id
        try:
            for index, event in enumerate(events[first_index:]):
                if index == 0:
                    if not event["first_update_id"] <= snapshot_id <= event["final_update_id"]:
                        raise ValueError("first depth event does not bridge snapshot")
                elif (
                    event["previous_final_update_id"] != previous_id
                    or event["final_update_id"] <= previous_id
                ):
                    raise ValueError("depth event sequence is discontinuous")
                self._apply_levels(event)
                previous_id = event["final_update_id"]
        except ValueError:
            self._invalidate("snapshot_sequence_gap")
            return False

        self.last_update_id = previous_id
        self.buffer.clear()
        self.synchronized = True
        self.status = "synchronized"
        return True

    def snapshot(self, *, limit: int = 20) -> dict:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        bids = sorted(self.bids.items(), key=lambda item: Decimal(item[0]), reverse=True)[:limit]
        asks = sorted(self.asks.items(), key=lambda item: Decimal(item[0]))[:limit]
        return {
            "symbol": self.symbol,
            "ready": self.synchronized,
            "status": self.status,
            "last_update_id": self.last_update_id,
            "bids": [[price, format(quantity, "f")] for price, quantity in bids] if self.synchronized else [],
            "asks": [[price, format(quantity, "f")] for price, quantity in asks] if self.synchronized else [],
            "source": "binance_usdm_depth_snapshot_plus_diff_stream",
            "automatic_trading_allowed": False,
            "paper_only": True,
        }
