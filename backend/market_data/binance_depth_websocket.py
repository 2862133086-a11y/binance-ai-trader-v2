"""币安 U 本位永续 diff depth WebSocket 与 REST 快照协调器。

只读取公开深度数据；断档时本地订单簿立即失效并异步重新获取快照。
该模块不连接账户、不发送订单，也不把未同步订单簿暴露给策略。
"""

import json
import threading
import time

import websocket

from .order_book_sync import FuturesOrderBookSynchronizer
from .data_validator import validate_timestamp


BASE_URL = "wss://fstream.binance.com/stream"
MAX_RETRY_DELAY = 30


class BinanceFuturesDepthWebSocket:
    def __init__(
        self,
        symbols,
        *,
        snapshot_fetcher=None,
        on_book=None,
        on_gap=None,
        max_buffer=1000,
        snapshot_retries=2,
        max_book_age_ms=5000,
        websocket_app_factory=None,
        latency_metrics=None,
    ):
        if not isinstance(symbols, (list, tuple)) or not symbols:
            raise ValueError("symbols 必须是非空列表或元组")
        normalized = []
        for symbol in symbols:
            if not isinstance(symbol, str) or not symbol.strip() or not symbol.strip().isalnum():
                raise ValueError("交易对名称格式无效")
            symbol = symbol.strip().upper()
            if symbol not in normalized:
                normalized.append(symbol)
        if isinstance(snapshot_retries, bool) or not isinstance(snapshot_retries, int) or not 0 <= snapshot_retries <= 5:
            raise ValueError("snapshot_retries 必须是 0 到 5 之间的整数")
        if isinstance(max_book_age_ms, bool) or not isinstance(max_book_age_ms, int) or not 100 <= max_book_age_ms <= 60_000:
            raise ValueError("max_book_age_ms 必须是 100 到 60000 毫秒之间的整数")
        if on_book is not None and not callable(on_book):
            raise ValueError("on_book 必须是可调用对象")
        if on_gap is not None and not callable(on_gap):
            raise ValueError("on_gap 必须是可调用对象")

        self.symbols = normalized
        self.synchronizers = {
            symbol: FuturesOrderBookSynchronizer(symbol, max_buffer=max_buffer)
            for symbol in normalized
        }
        self.snapshot_fetcher = snapshot_fetcher or self._fetch_public_snapshot
        if not callable(self.snapshot_fetcher):
            raise ValueError("snapshot_fetcher 必须是可调用对象")
        self.on_book = on_book
        self.on_gap = on_gap
        self.snapshot_retries = snapshot_retries
        self.max_book_age_ms = max_book_age_ms
        self.websocket_app_factory = websocket_app_factory or websocket.WebSocketApp
        self.latency_metrics = latency_metrics

        self._lock = threading.RLock()
        self._snapshot_inflight = {}
        self._snapshot_threads = {}
        self._connection_epoch = 0
        self._stop_event = threading.Event()
        self._ws_app = None
        self.connected = False

    @staticmethod
    def _fetch_public_snapshot(symbol):
        from .binance_futures import get_futures_order_book

        result = get_futures_order_book(symbol=symbol, limit=1000)
        if not isinstance(result, dict) or result.get("status") != "success":
            raise RuntimeError("公开 REST 深度快照获取失败")
        return {
            "lastUpdateId": result.get("last_update_id"),
            "bids": result.get("bids"),
            "asks": result.get("asks"),
        }

    def _notify_gap(self, payload):
        if self.on_gap is None:
            return
        try:
            self.on_gap(payload)
        except Exception:
            # Observability callback failures must not restore trust in bad data.
            return

    def _publish_book(self, symbol, epoch=None):
        if self.on_book is None:
            return
        with self._lock:
            if (
                self._stop_event.is_set()
                or (epoch is not None and epoch != self._connection_epoch)
            ):
                return
            snapshot = self.synchronizers[symbol].snapshot()
            if snapshot.get("status") != "success":
                return
            try:
                # Hold the epoch lock through the short callback so a disconnect
                # cannot race between snapshot validation and publication.
                self.on_book(snapshot)
            except Exception:
                return

    def _schedule_snapshot(self, symbol, reason):
        with self._lock:
            if self._stop_event.is_set():
                return False
            epoch = self._connection_epoch
            if self._snapshot_inflight.get(symbol) == epoch:
                return False
            self._snapshot_inflight[symbol] = epoch
            worker = threading.Thread(
                target=self._snapshot_worker,
                args=(symbol, reason, epoch),
                name=f"depth-snapshot-{symbol.lower()}-{epoch}",
                daemon=True,
            )
            self._snapshot_threads[(symbol, epoch)] = worker
            worker.start()
            return True

    def _snapshot_worker(self, symbol, reason, epoch):
        last_error = None
        try:
            for attempt in range(self.snapshot_retries + 1):
                with self._lock:
                    if self._stop_event.is_set() or epoch != self._connection_epoch:
                        return
                try:
                    raw = self.snapshot_fetcher(symbol)
                    if not isinstance(raw, dict):
                        raise ValueError("REST 深度快照格式无效")
                    if raw.get("status") == "success":
                        raw = {
                            "lastUpdateId": raw.get("last_update_id", raw.get("lastUpdateId")),
                            "bids": raw.get("bids"),
                            "asks": raw.get("asks"),
                        }
                    # Keep the epoch check and snapshot application atomic with
                    # disconnect/reconnect transitions.
                    with self._lock:
                        if self._stop_event.is_set() or epoch != self._connection_epoch:
                            return
                        result = self.synchronizers[symbol].load_snapshot(raw)
                    if result.get("status") == "synchronized":
                        self._publish_book(symbol, epoch)
                        return
                    last_error = result.get("message", "REST 深度快照无法与事件序列衔接")
                except Exception as error:
                    # Provider exceptions may contain URLs, response bodies or secrets.
                    # Expose only a stable class code to downstream audit/status callbacks.
                    last_error = f"snapshot_fetch_error:{type(error).__name__}"
                if attempt < self.snapshot_retries:
                    self._stop_event.wait(min(0.25 * (2 ** attempt), 2.0))
            with self._lock:
                if self._stop_event.is_set() or epoch != self._connection_epoch:
                    return
            self._notify_gap({
                "symbol": symbol,
                "status": "snapshot_failed",
                "reason": reason,
                "message": last_error or "REST 深度快照恢复失败",
                "requires_new_snapshot": True,
            })
        finally:
            with self._lock:
                if self._snapshot_inflight.get(symbol) == epoch:
                    self._snapshot_inflight.pop(symbol, None)
                self._snapshot_threads.pop((symbol, epoch), None)

    def handle_message(self, message):
        try:
            payload = json.loads(message) if isinstance(message, (str, bytes, bytearray)) else message
        except (TypeError, ValueError):
            return {"status": "ignored", "message": "WebSocket 消息不是有效 JSON"}
        if not isinstance(payload, dict):
            return {"status": "ignored", "message": "WebSocket 消息格式无效"}
        event = payload.get("data", payload)
        if not isinstance(event, dict):
            return {"status": "ignored", "message": "深度事件格式无效"}
        symbol = event.get("s")
        if not isinstance(symbol, str):
            return {"status": "ignored", "message": "深度事件缺少交易对"}
        symbol = symbol.strip().upper()
        synchronizer = self.synchronizers.get(symbol)
        if synchronizer is None:
            return {"status": "ignored", "message": "未订阅该交易对"}
        event_time = event.get("E")
        if (
            self.latency_metrics is not None
            and isinstance(event_time, (int, float))
            and not isinstance(event_time, bool)
        ):
            try:
                self.latency_metrics.record_market_data(symbol, event_time)
            except ValueError:
                pass
        with self._lock:
            epoch = self._connection_epoch

        if not validate_timestamp(event.get("E"), max_delay=self.max_book_age_ms / 1000):
            result = synchronizer.invalidate("深度事件时间戳无效、位于未来或超过最大允许新鲜度")
            self._notify_gap({
                "symbol": symbol,
                "status": "stale_depth_event",
                "message": result.get("message"),
                "requires_new_snapshot": True,
            })
            self._schedule_snapshot(symbol, "stale_depth_event")
            return result

        result = synchronizer.add_event(event)
        if result.get("status") == "updated":
            self._publish_book(symbol, epoch)
        elif result.get("status") == "buffered":
            self._schedule_snapshot(symbol, "initial_snapshot")
        elif result.get("status") == "gap":
            self._notify_gap({
                "symbol": symbol,
                "status": "sequence_gap",
                "message": result.get("message"),
                "requires_new_snapshot": True,
            })
            self._schedule_snapshot(symbol, "sequence_gap")
        return result

    def get_book(self, symbol, *, max_age_ms=None):
        if not isinstance(symbol, str):
            return {"status": "error", "message": "symbol 必须是字符串"}
        normalized = symbol.strip().upper()
        synchronizer = self.synchronizers.get(normalized)
        if synchronizer is None:
            return {"status": "error", "message": "未订阅该交易对"}
        threshold = self.max_book_age_ms if max_age_ms is None else max_age_ms
        if isinstance(threshold, bool) or not isinstance(threshold, int) or not 100 <= threshold <= 60_000:
            return {"status": "error", "message": "max_age_ms 必须是 100 到 60000 毫秒之间的整数"}
        book = synchronizer.snapshot(max_age_ms=threshold)
        if book.get("status") == "stale":
            self._notify_gap({
                "symbol": normalized,
                "status": "stale_order_book",
                "age_ms": book.get("age_ms"),
                "max_age_ms": threshold,
                "requires_new_snapshot": True,
            })
            if self.connected:
                self._schedule_snapshot(normalized, "stale_order_book")
            return {
                "status": "stale",
                "message": "本地订单簿已过期并被隔离，等待 REST 快照恢复",
                "age_ms": book.get("age_ms"),
                "synchronized": False,
            }
        return book

    def on_message(self, ws, message):
        self.handle_message(message)

    def on_open(self, ws):
        with self._lock:
            self.connected = True
            self._connection_epoch += 1
        for symbol in self.symbols:
            self._schedule_snapshot(symbol, "websocket_open")

    def _invalidate_all_books(self, reason, status):
        for symbol, synchronizer in self.synchronizers.items():
            synchronizer.invalidate(reason)
            self._notify_gap({
                "symbol": symbol,
                "status": status,
                "message": reason,
                "requires_new_snapshot": True,
            })

    def on_close(self, ws, status_code, message):
        with self._lock:
            self.connected = False
            self._connection_epoch += 1
        self._invalidate_all_books(
            f"WebSocket 已断开（{status_code}: {message}），本地订单簿失效",
            "websocket_closed",
        )

    def on_error(self, ws, error):
        with self._lock:
            self.connected = False
            self._connection_epoch += 1
        self._invalidate_all_books(
            f"WebSocket 发生错误：{error}",
            "websocket_error",
        )

    def run_forever(self):
        streams = "/".join(
            f"{symbol.lower()}@depth@100ms" for symbol in self.symbols
        )
        url = f"{BASE_URL}?streams={streams}"
        retry_delay = 1
        while not self._stop_event.is_set():
            app = self.websocket_app_factory(
                url,
                on_open=self.on_open,
                on_message=self.on_message,
                on_error=self.on_error,
                on_close=self.on_close,
            )
            with self._lock:
                self._ws_app = app
            try:
                app.run_forever(ping_interval=20, ping_timeout=10)
            except Exception as error:
                self.on_error(app, error)
            finally:
                with self._lock:
                    if self._ws_app is app:
                        self._ws_app = None
                    if self.connected:
                        self.connected = False
                        self._connection_epoch += 1
            if self._stop_event.is_set():
                break
            self._stop_event.wait(retry_delay)
            retry_delay = min(retry_delay * 2, MAX_RETRY_DELAY)

    def stop(self):
        with self._lock:
            self._stop_event.set()
            self.connected = False
            self._connection_epoch += 1
            app = self._ws_app
        self._invalidate_all_books("深度 WebSocket 已停止，本地订单簿失效", "stopped")
        if app is not None:
            try:
                app.close()
            except Exception:
                pass
        return {"status": "stopping"}
