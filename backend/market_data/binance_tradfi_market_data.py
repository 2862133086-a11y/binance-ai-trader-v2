"""Read-only Binance USD-M TradFi market stream adapter.

This module normalizes official public WebSocket events and keeps a fail-closed,
in-memory snapshot. It never authenticates, places orders, or grants trading
authorization. The caller must still run the independent market/risk gates.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import threading
import time
from typing import Any

import websocket

from backend.market_data.binance_tradfi_market_guard import (
    normalize_trading_session_ws,
)
from backend.market_data.binance_local_order_book import (
    LocalUsdMOrderBook,
    fetch_usdm_depth_snapshot,
)


BASE_WS_URL = "wss://fstream.binance.com"
MARKET_WS_PATH = "/market/stream"
PUBLIC_WS_PATH = "/public/stream"
DEPTH_SNAPSHOT_MIN_INTERVAL_SECONDS = 1.0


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
    if isinstance(symbol_type, bool) or not isinstance(symbol_type, int) or symbol_type != 1:
        raise ValueError("event is not verified as a USD-M (UM) contract")


def _symbol(value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip().upper():
        raise ValueError("symbol must be a normalized uppercase string")
    if len(value) > 64 or not value.endswith(("USDT", "USDC")):
        raise ValueError("only explicitly allowlisted USDT/USDC USD-M symbols are supported")
    return value


def build_tradfi_stream_plan(symbols: list[str]) -> dict:
    """Build separate routed subscriptions for market and high-frequency public data."""
    if not isinstance(symbols, list) or not symbols:
        raise ValueError("symbols must be a nonempty list")
    normalized = sorted({_symbol(item) for item in symbols})
    market_streams = ["tradingSession"]
    public_streams = []
    for symbol in normalized:
        lower = symbol.lower()
        market_streams.append(f"{lower}@markPrice@1s")
        public_streams.append(f"{lower}@bookTicker")
        public_streams.append(f"{lower}@depth@100ms")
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
    _require_um(payload)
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
        self._public_generation = 0
        self._mark: dict[str, dict] = {}
        self._book: dict[str, dict] = {}
        self._depth = {
            symbol: LocalUsdMOrderBook(symbol) for symbol in self.symbols
        }
        self._session: dict | None = None

    def set_connected(self, channel: str, connected: bool) -> None:
        if channel not in self.CHANNELS or not isinstance(connected, bool):
            raise ValueError("invalid market-data channel state")
        with self._lock:
            if self._connected[channel] != connected and channel == "public":
                self._public_generation += 1
            self._connected[channel] = connected
            if not connected:
                if channel == "market":
                    self._mark.clear()
                    self._session = None
                else:
                    self._book.clear()
                    self._depth = {
                        symbol: LocalUsdMOrderBook(symbol) for symbol in self.symbols
                    }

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

    def ingest_depth_event(self, payload: dict) -> bool:
        if not isinstance(payload, dict):
            raise ValueError("depth payload must be an object")
        symbol = payload.get("s")
        if symbol not in self.symbols:
            raise ValueError("depth symbol is not in the verified subscription allowlist")
        with self._lock:
            return self._depth[symbol].buffer_event(payload)

    @property
    def public_generation(self) -> int:
        with self._lock:
            return self._public_generation

    def apply_depth_snapshot(
        self, symbol: str, snapshot: dict, *, expected_generation: int | None = None,
    ) -> bool:
        normalized = _symbol(symbol)
        if normalized not in self.symbols:
            raise ValueError("depth symbol is not in the verified subscription allowlist")
        with self._lock:
            if (
                expected_generation is not None
                and expected_generation != self._public_generation
            ):
                return False
            if not self._connected["public"]:
                return False
            return self._depth[normalized].apply_snapshot(snapshot)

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
            depth = self._depth[normalized].snapshot(limit=20)
            depth_coherent = bool(
                book
                and depth["ready"]
                and depth["bids"]
                and depth["asks"]
                and Decimal(depth["bids"][0][0]) == Decimal(book["bidPrice"])
                and Decimal(depth["asks"][0][0]) == Decimal(book["askPrice"])
            )
            ready = (
                self._connected["market"]
                and self._connected["public"]
                and mark is not None
                and book is not None
                and session is not None
                and depth["ready"]
                and depth_coherent
            )
            return {
                "symbol": normalized,
                "ready": ready,
                "depth_coherent": depth_coherent,
                "connected": dict(self._connected),
                "mark": dict(mark) if mark else None,
                "book": dict(book) if book else None,
                "depth": depth,
                "session": dict(session) if session else None,
                "automatic_trading_allowed": False,
                "paper_only": True,
            }


class TradFiWebSocketRuntime:
    """Two-channel public WebSocket runtime for U.S. equity perpetual market data.

    The market and public streams use separate official routed endpoints. A
    disconnect clears that channel's snapshots, so reconnecting cannot make
    old data appear ready. This runtime is market-data-only and paper-only.
    """

    def __init__(
        self, symbols: list[str], *, on_update=None,
        websocket_app_factory=None, depth_snapshot_fetcher=None,
        latency_metrics=None, max_retry_delay: int = 30,
    ):
        self.plan = build_tradfi_stream_plan(symbols)
        self.state = TradFiMarketDataState(self.plan["symbols"])
        if on_update is not None and not callable(on_update):
            raise ValueError("on_update must be callable")
        if (
            isinstance(max_retry_delay, bool)
            or not isinstance(max_retry_delay, int)
            or max_retry_delay < 1
        ):
            raise ValueError("max_retry_delay must be a positive integer")
        if depth_snapshot_fetcher is not None and not callable(depth_snapshot_fetcher):
            raise ValueError("depth_snapshot_fetcher must be callable")
        if latency_metrics is not None and not callable(
            getattr(latency_metrics, "record_market_data", None)
        ):
            raise ValueError("latency_metrics must expose record_market_data")
        self.latency_metrics = latency_metrics
        self.on_update = on_update
        self._factory = websocket_app_factory or websocket.WebSocketApp
        self._depth_snapshot_fetcher = depth_snapshot_fetcher or fetch_usdm_depth_snapshot
        self.max_retry_delay = max_retry_delay
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self._apps = {}
        self._threads = {}
        self._depth_syncing = set()
        self._depth_threads = set()
        self._depth_rate_lock = threading.Lock()
        self._last_depth_request_monotonic = 0.0
        self._started = False

    def _url(self, channel: str) -> str:
        if channel not in {"market", "public"}:
            raise ValueError("unknown WebSocket channel")
        item = self.plan[channel]
        return item["url"] + "?streams=" + "/".join(item["streams"])

    def _dispatch_message(self, channel: str, message: str) -> bool:
        if channel not in {"market", "public"}:
            raise ValueError("unknown WebSocket channel")
        try:
            payload = json.loads(message)
        except (TypeError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            return False

        event_type = data.get("e")
        try:
            if channel == "market" and event_type == "markPriceUpdate":
                accepted = self.state.ingest_mark_price(data)
                symbols = [data.get("s")]
            elif channel == "market" and event_type == "EquityUpdate":
                accepted = self.state.ingest_trading_session(data)
                symbols = list(self.state.symbols)
            elif channel == "public" and event_type == "bookTicker":
                accepted = self.state.ingest_book_ticker(data)
                symbols = [data.get("s")]
            elif channel == "public" and event_type == "depthUpdate":
                accepted = self.state.ingest_depth_event(data)
                symbols = [data.get("s")]
                if not self.state.snapshot(data.get("s"))["depth"]["ready"]:
                    self._schedule_depth_sync(data.get("s"))
            else:
                return False
        except (TypeError, ValueError):
            return False

        if not accepted:
            return False
        if self.latency_metrics is not None:
            event_time = data.get("E")
            if isinstance(event_time, int) and not isinstance(event_time, bool):
                for symbol in symbols:
                    if symbol in self.state.symbols:
                        try:
                            self.latency_metrics.record_market_data(symbol, event_time)
                        except ValueError:
                            continue
        if self.on_update is not None:
            for symbol in symbols:
                if symbol in self.state.symbols:
                    try:
                        self.on_update(self.state.snapshot(symbol))
                    except Exception:
                        # User callbacks must not terminate the feed worker.
                        continue
        return True

    def _schedule_depth_sync(self, symbol: str) -> None:
        if symbol not in self.state.symbols or self._stop_event.is_set():
            return
        generation = self.state.public_generation
        with self._lock:
            if symbol in self._depth_syncing:
                return
            self._depth_syncing.add(symbol)

        def worker():
            try:
                for attempt in range(3):
                    if self._stop_event.is_set():
                        break
                    try:
                        with self._depth_rate_lock:
                            elapsed = time.monotonic() - self._last_depth_request_monotonic
                            wait_seconds = max(
                                0.0, DEPTH_SNAPSHOT_MIN_INTERVAL_SECONDS - elapsed,
                            )
                            if self._stop_event.wait(wait_seconds):
                                break
                            self._last_depth_request_monotonic = time.monotonic()
                        snapshot = self._depth_snapshot_fetcher(symbol)
                        if self.state.apply_depth_snapshot(
                            symbol, snapshot, expected_generation=generation,
                        ):
                            if self.on_update is not None:
                                try:
                                    self.on_update(self.state.snapshot(symbol))
                                except Exception:
                                    pass
                            break
                    except Exception:
                        # A failed public snapshot leaves depth unavailable.
                        pass
                    if self.state.public_generation != generation:
                        break
                    if self._stop_event.wait(0.25 * (attempt + 1)):
                        break
            finally:
                with self._lock:
                    self._depth_syncing.discard(symbol)
                    self._depth_threads.discard(threading.current_thread())

        thread = threading.Thread(
            target=worker,
            name=f"tradfi-depth-sync-{symbol.lower()}",
            daemon=True,
        )
        with self._lock:
            self._depth_threads.add(thread)
        thread.start()

    def _run_channel(self, channel: str) -> None:
        delay = 1
        url = self._url(channel)
        while not self._stop_event.is_set():
            app = None
            opened_at = None
            try:
                def on_open(ws):
                    nonlocal opened_at
                    if self._stop_event.is_set():
                        ws.close()
                        return
                    opened_at = time.monotonic()
                    self.state.set_connected(channel, True)

                app = self._factory(
                    url,
                    on_open=on_open,
                    on_message=lambda _ws, msg, ch=channel: self._dispatch_message(ch, msg),
                    on_error=lambda _ws, _error, ch=channel: self.state.set_connected(ch, False),
                    on_close=lambda _ws, _code, _message, ch=channel: self.state.set_connected(ch, False),
                )
                with self._lock:
                    self._apps[channel] = app
                app.run_forever(ping_interval=20, ping_timeout=10)
            except Exception:
                self.state.set_connected(channel, False)
            finally:
                if opened_at is not None and time.monotonic() - opened_at >= 30:
                    delay = 1
                self.state.set_connected(channel, False)
                with self._lock:
                    if self._apps.get(channel) is app:
                        self._apps.pop(channel, None)
            if self._stop_event.wait(delay):
                break
            delay = min(delay * 2, self.max_retry_delay)

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stop_event.clear()
            for channel in ("market", "public"):
                thread = threading.Thread(
                    target=self._run_channel,
                    args=(channel,),
                    name=f"tradfi-ws-{channel}",
                    daemon=True,
                )
                self._threads[channel] = thread
                thread.start()

    def stop(self, *, join_timeout: float = 2.0) -> None:
        if (
            isinstance(join_timeout, bool)
            or not isinstance(join_timeout, (int, float))
            or join_timeout < 0
        ):
            raise ValueError("join_timeout must be nonnegative")
        self._stop_event.set()
        with self._lock:
            apps = list(self._apps.values())
            threads = list(self._threads.values())
            depth_threads = list(self._depth_threads)
        for app in apps:
            try:
                app.close()
            except Exception:
                continue
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=join_timeout)
        for thread in depth_threads:
            if thread is not threading.current_thread():
                thread.join(timeout=join_timeout)
        with self._lock:
            self._apps.clear()
            self._threads.clear()
            self._depth_threads.clear()
            self._depth_syncing.clear()
            self._started = False
        for channel in ("market", "public"):
            self.state.set_connected(channel, False)

