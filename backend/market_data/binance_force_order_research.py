"""Public Binance USD-M force-order research feed.

Binance's forceOrder stream is venue-scoped and sampled/coalesced; it is not
an exchange-wide liquidation tape. This module validates and aggregates the
public stream for research only. It has no account or execution capability.
"""
from __future__ import annotations
import json
import math
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import quote
import websocket

BASE_URL = "wss://fstream.binance.com/stream"
MAX_SYMBOLS = 50
MAX_EVENT_AGE_MS = 120_000


def normalize_force_order(payload, *, received_at_ms=None):
    if not isinstance(payload, dict):
        raise ValueError("force-order payload must be an object")
    event = payload.get("data", payload)
    if not isinstance(event, dict) or event.get("e") != "forceOrder":
        raise ValueError("unsupported force-order event")
    order = event.get("o")
    if not isinstance(order, dict):
        raise ValueError("force-order event lacks order object")
    symbol, side = order.get("s"), order.get("S")
    if not isinstance(symbol, str) or not symbol.isalnum() or not 2 <= len(symbol) <= 30:
        raise ValueError("invalid liquidation symbol")
    if side not in {"BUY", "SELL"}:
        raise ValueError("invalid liquidation side")
    def number(key, positive=False):
        raw = order.get(key)
        if isinstance(raw, bool):
            raise ValueError(f"invalid {key}")
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"invalid {key}") from None
        if not math.isfinite(value) or value < 0 or (positive and value <= 0):
            raise ValueError(f"invalid {key}")
        return value
    event_time, trade_time = event.get("E"), order.get("T", event.get("E"))
    for value in (event_time, trade_time):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("invalid force-order timestamp")
    received_at_ms = int(time.time() * 1000) if received_at_ms is None else received_at_ms
    if isinstance(received_at_ms, bool) or not isinstance(received_at_ms, int) or received_at_ms <= 0:
        raise ValueError("invalid receive timestamp")
    if event_time > received_at_ms + 5_000 or received_at_ms - event_time > MAX_EVENT_AGE_MS:
        raise ValueError("stale or future force-order event")
    quantity, average_price = number("q", True), number("ap", True)
    return {
        "symbol": symbol.upper(), "side": side, "order_type": str(order.get("o", "")),
        "time_in_force": str(order.get("f", "")), "status": str(order.get("X", "")),
        "event_time_ms": event_time, "trade_time_ms": trade_time,
        "received_at_ms": received_at_ms, "quantity": quantity,
        "average_price": average_price, "price": number("p"),
        "notional": quantity * average_price,
        "source": "binance_usdm_forceOrder",
        "coverage": "venue_scoped_sampled_force_order_stream",
        "research_only": True,
    }


class ForceOrderResearchStore:
    def __init__(self, database_path="data/force_order_research.sqlite3"):
        self.path = str(database_path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS force_orders (
                symbol TEXT NOT NULL, event_time_ms INTEGER NOT NULL,
                trade_time_ms INTEGER NOT NULL, side TEXT NOT NULL,
                order_type TEXT NOT NULL, quantity REAL NOT NULL,
                average_price REAL NOT NULL, notional REAL NOT NULL,
                received_at_ms INTEGER NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(symbol,event_time_ms,trade_time_ms,side,quantity,average_price))""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_force_orders_time ON force_orders(event_time_ms)")
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        return db
    def insert(self, event):
        required = {"symbol","event_time_ms","trade_time_ms","side","order_type",
                    "quantity","average_price","notional","received_at_ms"}
        if not isinstance(event, dict) or not required.issubset(event):
            raise ValueError("normalized force-order event required")
        payload = json.dumps(event, sort_keys=True, separators=(",", ":"))
        with self._lock, self._connect() as db:
            cursor = db.execute("""INSERT OR IGNORE INTO force_orders
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (event["symbol"],event["event_time_ms"],event["trade_time_ms"],
                 event["side"],event["order_type"],event["quantity"],
                 event["average_price"],event["notional"],event["received_at_ms"],payload))
            return cursor.rowcount == 1
    def prune_before(self, cutoff_ms):
        """Delete research ticks older than the caller's retention cutoff."""
        if isinstance(cutoff_ms, bool) or not isinstance(cutoff_ms, int) or cutoff_ms < 0:
            raise ValueError("cutoff_ms must be a non-negative integer")
        with self._lock, self._connect() as db:
            cursor = db.execute(
                "DELETE FROM force_orders WHERE event_time_ms < ?",
                (cutoff_ms,),
            )
            return cursor.rowcount

    def aggregate(self, symbol, *, start_ms, end_ms, bucket_ms=60_000):
        if (not isinstance(symbol,str) or not symbol.strip().isalnum()
            or isinstance(start_ms,bool) or not isinstance(start_ms,int)
            or isinstance(end_ms,bool) or not isinstance(end_ms,int) or end_ms < start_ms
            or isinstance(bucket_ms,bool) or not isinstance(bucket_ms,int) or bucket_ms < 1000):
            raise ValueError("invalid liquidation aggregation range")
        with self._connect() as db:
            rows = db.execute("""SELECT event_time_ms,side,notional FROM force_orders
                WHERE symbol=? AND event_time_ms BETWEEN ? AND ? ORDER BY event_time_ms""",
                (symbol.upper(),start_ms,end_ms)).fetchall()
        buckets = {}
        for ts,side,notional in rows:
            key = ts // bucket_ms * bucket_ms
            item = buckets.setdefault(key, {"bucket_start_ms":key,
                "buy_liquidation_notional":0.0,"sell_liquidation_notional":0.0,"event_count":0})
            item["buy_liquidation_notional" if side == "BUY" else "sell_liquidation_notional"] += notional
            item["event_count"] += 1
        return {"symbol":symbol.upper(),"source":"binance_usdm_forceOrder",
            "coverage":"venue_scoped_sampled_force_order_stream",
            "rows":[buckets[k] for k in sorted(buckets)],"execution_enabled":False}


class BinanceForceOrderResearchStream:
    def __init__(
        self, symbols, *, store=None,
        database_path="data/force_order_research.sqlite3",
        on_event=None, websocket_app_factory=None, sleeper=time.sleep,
    ):
        if not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= MAX_SYMBOLS:
            raise ValueError("symbols must contain 1..50 symbols")
        normalized = []
        for symbol in symbols:
            if (
                not isinstance(symbol, str)
                or not symbol.strip().isalnum()
                or len(symbol.strip()) > 30
            ):
                raise ValueError("invalid symbol")
            value = symbol.strip().upper()
            if value not in normalized:
                normalized.append(value)
        if not callable(sleeper) or (on_event is not None and not callable(on_event)):
            raise ValueError("invalid callback")
        self.symbols = tuple(normalized)
        self.store = store or ForceOrderResearchStore(database_path)
        self.on_event = on_event
        self.factory = websocket_app_factory or websocket.WebSocketApp
        self.sleeper = sleeper
        self.stop_event = threading.Event()
        self._app = None
        self.stats = {
            "connected": False, "received": 0, "inserted": 0,
            "duplicates": 0, "invalid": 0, "callback_errors": 0,
            "connection_errors": 0, "last_event_time_ms": None,
            "last_error": None,
        }

    @property
    def url(self):
        streams = "/".join(f"{symbol.lower()}@forceOrder" for symbol in self.symbols)
        return f"{BASE_URL}?streams={quote(streams, safe='@/')}"

    def _on_message(self, ws, message):
        try:
            event = normalize_force_order(json.loads(message))
            if event["symbol"] not in self.symbols:
                raise ValueError("unsubscribed symbol")
            inserted = self.store.insert(event)
            self.stats["received"] += 1
            self.stats["inserted" if inserted else "duplicates"] += 1
            self.stats["last_event_time_ms"] = event["event_time_ms"]
        except (ValueError, TypeError, json.JSONDecodeError):
            self.stats["invalid"] += 1
            return
        if inserted and self.on_event:
            try:
                self.on_event(event)
            except Exception:
                # A research observer must never terminate the collector.
                self.stats["callback_errors"] += 1

    def run_forever(self):
        delay = 1.0
        while not self.stop_event.is_set():
            try:
                app = self.factory(
                    self.url,
                    on_open=lambda ws: self.stats.update(
                        connected=True, last_error=None
                    ),
                    on_message=self._on_message,
                    on_close=lambda ws, *args: self.stats.update(connected=False),
                    on_error=lambda ws, error: self.stats.update(
                        connected=False, last_error=str(error)[:300]
                    ),
                )
                self._app = app
                app.run_forever(ping_interval=20, ping_timeout=10)
                delay = 1.0
            except Exception as error:
                self.stats["connection_errors"] += 1
                self.stats["last_error"] = str(error)[:300]
            finally:
                self._app = None
                self.stats["connected"] = False
            if not self.stop_event.is_set():
                self.sleeper(delay)
                delay = min(delay * 2, 30.0)

    def stop(self):
        self.stop_event.set()
        app = self._app
        if app is not None:
            app.close()
