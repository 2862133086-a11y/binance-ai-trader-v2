"""Read-only Binance USD-M TradFi market stream adapter.

This module normalizes official public WebSocket events and keeps a fail-closed,
in-memory snapshot. It never authenticates, places orders, or grants trading
authorization. The caller must still run the independent market/risk gates.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import threading
from typing import Any

from backend.market_data.binance_tradfi_market_guard import (
    normalize_trading_session_ws,
)


BASE_WS_URL = "wss://fstream.binance.com"
MARKET_WS_PATH = "/market/stream"
PUBLIC_WS_PATH = "/public/stream"


def _timestamp(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive millisecond timestamp")
    return value


def _decimal_text(
    value: Any, field: str, *, allow_negative: bool = False,
    allow_zero: bool = False,
) -> str:
    if isinstance(value, bool):
        raise ValueError(f"{field} is invalid")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} is invalid") from None
    if (
        not number.is_finite()
        or (number < 0 and not allow_negative)
        or (number == 0 and not allow_zero)
    ):
        raise ValueError(f"{field} is outside the allowed range")
    return format(number, "f")


def _require_um(payload: dict) -> None:
    symbol_type = payload.get("st")
    if isinstance(symbol_type, bool) or symbol_type != 1:
        raise ValueError("event is not verified as a USD-M (UM) contract")


def _symbol(value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip().upper():
        raise ValueError("symbol must be a normalized uppercase string")
    if len(value) > 64 or not value.endswith("USDT"):
        raise ValueError("only explicitly allowlisted USDT-margined symbols are supported")
    return value


def build_tradfi_stream_plan(symbols: list[str]) -> dict:
    """Build separate routed subscriptions for market and high-frequency public data."""
    if not isinstance(symbols, list) or not symbols:
        raise ValueError("symbols must be a nonempty list")
    normalized = sorted({_symbol(item) for item in symbols})
    market_streams = ["tradingsession"]
    public_streams = []
    for symbol in normalized:
        lower = symbol.lower()
        market_streams.append(f"{lower}@markPrice@1s")
        public_streams.append(f"{lower}@bookTicker")
    return {
        "market": {
            "url": BASE_WS_URL + MARKET_WS_PATH,
            "streams": market_streams,
            "path": "market",
        },
        "public": {
            "url": BASE_WS_URL + PUBLIC_WS_PATH,
            "streams": public_streams,
            "path": "public",
        },
        "symbols": normalized,
        "authenticated": False,
        "paper_only": True,
        "trading_authorized": False,
    }


def normalize_mark_price_event(payload: dict, *, allowed_symbols: set[str]) -> dict:
    """Normalize official <symbol>@markPrice@1s events (UM only)."""
    if not isinstance(payload, dict) or payload.get("e") != "markPriceUpdate":
        raise ValueError("payload is not a Binance markPriceUpdate event")
    symbol = _symbol(payload.get("s"))
    if symbol not in allowed_symbols:
        raise ValueError("symbol is not in the verified subscription allowlist")
    _require_um(payload)
    return {
        "source": "binance_usdm_premium_index",
        "symbol": symbol,
        "time": _timestamp(payload.get("E"), "E"),
        "markPrice": _decimal_text(payload.get("p"), "markPrice"),
        "indexPrice": _decimal_text(payload.get("i"), "indexPrice"),
        "fundingRate": _decimal_text(payload.get("r"), "fundingRate", allow_negative=True, allow_zero=True),
        "nextFundingTime": _timestamp(payload.get("T"), "T"),
        "symbol_type": payload["st"],
    }


def normalize_book_ticker_event(payload: dict, *, allowed_symbols: set[str]) -> dict:
    """Normalize official <symbol>@bookTicker events (UM only)."""
    if not isinstance(payload, dict) or payload.get("e") != "bookTicker":
        raise ValueError("payload is not a Binance bookTicker event")
    symbol = _symbol(payload.get("s"))
    if symbol not in allowed_symbols:
        raise ValueError("symbol is not in the verified subscription allowlist")
    if payload.get("st") != 1:
        raise ValueError("event is not verified as a USD-M (UM) contract")
    update_id = payload.get("u")
    if isinstance(update_id, bool) or not isinstance(update_id, int) or update_id <= 0:
        raise ValueError("book update id is invalid")
    bid = Decimal(_decimal_text(payload.get("b"), "bidPrice"))
    ask = Decimal(_decimal_text(payload.get("a"), "askPrice"))
    if ask < bid:
        raise ValueError("book ask is below bid")
    return {
        "source": "binance_usdm_book_ticker",
        "symbol": symbol,
        "time": _timestamp(payload.get("E"), "E"),
        "transaction_time": _timestamp(payload.get("T"), "T"),
        "update_id": update_id,
        "bidPrice": format(bid, "f"),
        "bidQty": _decimal_text(payload.get("B"), "bidQty", allow_zero=True),
        "askPrice": format(ask, "f"),
        "askQty": _decimal_text(payload.get("A"), "askQty", allow_zero=True),
        "symbol_type": payload["st"],
    }


class TradFiMarketDataState:
    """Thread-safe latest-event state with stale/out-of-order protection."""

    CHANNELS = {"market", "public"}

    def __init__(self, symbols: list[str]):
        plan = build_tradfi_stream_plan(symbols)
        self.symbols = frozenset(plan["symbols"])
        self._lock = threading.RLock()
        self._connected = {"market": False, "public": False}
        self._mark: dict[str, dict] = {}
        self._book: dict[str, dict] = {}
        self._session: dict | None = None

    def set_connected(self, channel: str, connected: bool) -> None:
        if channel not in self.CHANNELS or not isinstance(connected, bool):
            raise ValueError("invalid market-data channel state")
        with self._lock:
            self._connected[channel] = connected
            if not connected:
                if channel == "market":
                    self._mark.clear()
                    self._session = None
                else:
                    self._book.clear()

    def ingest_mark_price(self, payload: dict) -> bool:
        item = normalize_mark_price_event(payload, allowed_symbols=set(self.symbols))
        with self._lock:
            previous = self._mark.get(item["symbol"])
            if previous and item["time"] <= previous["time"]:
                return False
            self._mark[item["symbol"]] = item
            return True

    def ingest_book_ticker(self, payload: dict) -> bool:
        item = normalize_book_ticker_event(payload, allowed_symbols=set(self.symbols))
        with self._lock:
            previous = self._book.get(item["symbol"])
            if previous and item["update_id"] <= previous["update_id"]:
                return False
            self._book[item["symbol"]] = item
            return True

    def ingest_trading_session(self, payload: dict) -> bool:
        item = normalize_trading_session_ws(payload)
        with self._lock:
            if self._session and item["E"] <= self._session["E"]:
                return False
            self._session = item
            return True

    def snapshot(self, symbol: str) -> dict:
        normalized = _symbol(symbol)
        if normalized not in self.symbols:
            raise ValueError("symbol is not in the verified subscription allowlist")
        with self._lock:
            mark = self._mark.get(normalized)
            book = self._book.get(normalized)
            session = self._session
            ready = (
                self._connected["market"]
                and self._connected["public"]
                and mark is not None
                and book is not None
                and session is not None
            )
            return {
                "symbol": normalized,
                "ready": ready,
                "connected": dict(self._connected),
                "mark": dict(mark) if mark else None,
                "book": dict(book) if book else None,
                "session": dict(session) if session else None,
                "automatic_trading_allowed": False,
                "paper_only": True,
            }
