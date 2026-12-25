"""币安 USD-M aggTrade 实时 WebSocket 长期归档；断线和ID跳号显式告警。"""

from __future__ import annotations

import json
import math
import threading
import time
from urllib.parse import quote

import websocket

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.agg_trade_archive import AggTradeArchiveStore
from backend.market_data.binance_agg_trade_history import fetch_agg_trade_history

BASE_URL = "wss://fstream.binance.com/stream"


class BinanceAggTradeArchiveStream:
    """订阅公开聚合成交流并持久化；不读取账户、不发送订单。"""

    def __init__(
        self, symbols, *, store=None, database_path="data/agg_trade_history.sqlite3",
        on_gap=None, on_status=None, max_retry_delay=30,
        websocket_app_factory=None, sleeper=time.sleep,
        history_fetcher=fetch_agg_trade_history,
        activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
    ):
        if not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= 50:
            raise ValueError("symbols必须是1到50个交易对")
        normalized = []
        for symbol in symbols:
            if (
                not isinstance(symbol, str) or not symbol.strip().isalnum()
                or len(symbol.strip()) > 30
            ):
                raise ValueError("交易对名称无效")
            value = symbol.strip().upper()
            if value not in normalized:
                normalized.append(value)
        if not normalized:
            raise ValueError("至少需要一个交易对")
        if on_gap is not None and not callable(on_gap):
            raise ValueError("on_gap必须可调用")
        if on_status is not None and not callable(on_status):
            raise ValueError("on_status必须可调用")
        if (
            isinstance(max_retry_delay, bool) or not isinstance(max_retry_delay, (int, float))
            or not math.isfinite(max_retry_delay) or not 1 <= max_retry_delay <= 120
        ):
            raise ValueError("max_retry_delay必须在1到120秒之间")
        if not callable(sleeper) or not callable(history_fetcher):
            raise ValueError("sleeper和history_fetcher必须可调用")
        self.symbols = tuple(normalized)
        self.store = store or AggTradeArchiveStore(database_path)
        self.on_gap = on_gap
        self.on_status = on_status
        self.max_retry_delay = float(max_retry_delay)
        self.websocket_app_factory = websocket_app_factory or websocket.WebSocketApp
        self.sleeper = sleeper
        self.history_fetcher = history_fetcher
        self.activity_lock_database = activity_lock_database
        self.stop_event = threading.Event()
        self._lock = threading.RLock()
        self._app = None
        self._retry_delay = 1.0
        self._connected_at = None
        self._stats = {
            "connected": False, "messages": 0, "inserted": 0,
            "duplicates": 0, "gaps": 0, "errors": 0,
            "last_event_time_ms": None, "last_error": None,
        }

    @property
    def url(self):
        streams = "/".join(f"{symbol.lower()}@aggTrade" for symbol in self.symbols)
        return f"{BASE_URL}?streams={quote(streams, safe='@/')}"

    def snapshot(self):
        with self._lock:
            result = dict(self._stats)
        result["symbols"] = list(self.symbols)
        received = result.get("last_received_at_ms")
        result["silence_age_ms"] = (
            max(0, int(time.time() * 1000) - received)
            if isinstance(received, int) else None
        )
        result["latest_trade_ids"] = {
            symbol: self.store.latest_trade_id(symbol) for symbol in self.symbols
        }
        return result

    def _status(self, **values):
        with self._lock:
            self._stats.update(values)
            snapshot = dict(self._stats)
        should_notify = "connected" in values or values.get("last_error") is not None
        if should_notify and self.on_status:
            try:
                self.on_status(snapshot)
            except Exception:
                pass

    def _on_open(self, ws):
        self._connected_at = time.monotonic()
        self._status(connected=True, last_error=None)

    def _process_message(self, ws, message):
        try:
            payload = json.loads(message)
            if not isinstance(payload, dict):
                raise ValueError("WebSocket消息必须是对象")
            event = payload.get("data", payload)
            if not isinstance(event, dict):
                raise ValueError("aggTrade消息缺少data对象")
            symbol = event.get("s")
            if not isinstance(symbol, str) or symbol.upper() not in self.symbols:
                raise ValueError("WebSocket返回未订阅交易对")
            previous_id = self.store.latest_trade_id(symbol.upper())
            backfill = None
            if previous_id is not None and event.get("a", -1) > previous_id + 1:
                try:
                    backfill = self.history_fetcher(
                        symbol.upper(), from_id=previous_id + 1,
                        limit=1000, max_pages=20,
                    )
                    history_events = backfill.get("events", []) if isinstance(backfill, dict) else []
                    if history_events:
                        raw_history = [{
                            "s": item["symbol"], "a": item["trade_id"],
                            "T": item["timestamp_ms"], "p": str(item["price"]),
                            "q": str(item["quantity"]),
                            "m": item["buyer_is_maker"],
                        } for item in history_events]
                        backfill_archive = self.store.append_events(
                            raw_history, expected_symbol=symbol.upper(),
                            source="binance_public_aggTrade_rest_backfill",
                        )
                        if backfill_archive["id_gap_count"] and self.on_gap:
                            self.on_gap({
                                "symbol": symbol.upper(),
                                "source": "rest_backfill",
                                "id_gap_count": backfill_archive["id_gap_count"],
                                "id_gap_ranges": backfill_archive["id_gap_ranges"],
                                "requires_rest_reconciliation": True,
                            })
                except Exception as backfill_error:
                    backfill = {"status": "error", "reason": str(backfill_error)}
            result = self.store.append_events(
                [event], expected_symbol=symbol.upper(),
                source="binance_public_aggTrade_websocket",
            )
            with self._lock:
                self._stats["messages"] += 1
                self._stats["inserted"] += result["inserted"]
                self._stats["duplicates"] += result["duplicates"]
                self._stats["gaps"] += result["id_gap_count"]
                self._stats["last_event_time_ms"] = event.get("T")
                self._stats["last_received_at_ms"] = int(time.time() * 1000)
                self._stats["event_lag_ms"] = max(
                    0, self._stats["last_received_at_ms"] - int(event["T"]),
                )
                self._stats["event_stale"] = self._stats["event_lag_ms"] > 30_000
            if result["id_gap_count"]:
                gap = {
                    "symbol": symbol.upper(),
                    "previous_trade_id": previous_id,
                    "current_trade_id": event.get("a"),
                    "gap_count": result["id_gap_count"],
                    "requires_rest_reconciliation": True,
                    "rest_backfill_status": backfill.get("status") if isinstance(backfill, dict) else None,
                }
                if self.on_gap:
                    self.on_gap(gap)
            self._status(last_error=None)
        except Exception as error:
            with self._lock:
                self._stats["errors"] += 1
            self._status(last_error=str(error))
            # 不把无法校验或无法落盘的事件当成已采集成功。
            if ws is not None:
                ws.close()

    def _on_message(self, ws, message):
        try:
            with activity_lease(
                self.activity_lock_database,
                "agg-trade-websocket-event",
            ):
                self._process_message(ws, message)
        except Exception as error:
            with self._lock:
                self._stats["errors"] += 1
            self._status(last_error=f"归档活动租约或消息处理失败：{error}")
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    def _on_error(self, ws, error):
        self._status(connected=False, last_error=str(error))
        with self._lock:
            self._stats["errors"] += 1

    def _on_close(self, ws, status_code, message):
        self._status(connected=False)

    def run_forever(self, *, max_connections=None):
        if max_connections is not None and (
            isinstance(max_connections, bool) or not isinstance(max_connections, int)
            or max_connections < 1
        ):
            raise ValueError("max_connections必须是正整数或None")
        connections = 0
        while not self.stop_event.is_set():
            app = self.websocket_app_factory(
                self.url,
                on_open=self._on_open,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close,
            )
            with self._lock:
                self._app = app
            try:
                app.run_forever(ping_interval=20, ping_timeout=10)
            except Exception as error:
                self._on_error(app, error)
            finally:
                with self._lock:
                    self._app = None
                self._status(connected=False)
            uptime = (
                time.monotonic() - self._connected_at
                if self._connected_at is not None else 0
            )
            self._connected_at = None
            if uptime >= 60:
                self._retry_delay = 1.0
            else:
                self._retry_delay = min(self.max_retry_delay, self._retry_delay * 2)
            connections += 1
            if max_connections is not None and connections >= max_connections:
                break
            if self.stop_event.wait(self._retry_delay):
                break
        return {"status": "stopped", "connections": connections, "snapshot": self.snapshot()}

    def stop(self):
        self.stop_event.set()
        with self._lock:
            app = self._app
        if app is not None:
            try:
                app.close()
            except Exception:
                pass
