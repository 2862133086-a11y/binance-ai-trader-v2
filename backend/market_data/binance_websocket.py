
"""币安 USDT 永续合约 WebSocket 实时行情模块。"""

import json
import math
import threading
import time

import websocket

from .data_validator import validate_price, validate_timestamp
from .market_data_monitor import MarketDataMonitor
from .market_data_cache import MarketDataCache
from .price_anomaly import is_price_jump


BASE_URL = "wss://fstream.binance.com/stream"

SYMBOLS = ["btcusdt", "ethusdt"]

MAX_RETRY_DELAY = 30

DEFAULT_ANOMALY_CANDIDATE_TIMEOUT = 10.0


class BinanceFuturesWebSocket:

    def __init__(
        self,
        symbols=None,
        on_price=None,
        anomaly_threshold_pct=None,
        market_data_cache=None,
        anomaly_candidate_timeout=DEFAULT_ANOMALY_CANDIDATE_TIMEOUT,
        on_gap=None,
        max_event_gap_ms=15_000,
        latency_metrics=None,
    ):
        selected_symbols = SYMBOLS if symbols is None else symbols

        if not isinstance(selected_symbols, (list, tuple)):
            raise ValueError("symbols 必须是列表或元组")

        self.symbols = []

        for symbol in selected_symbols:
            if not isinstance(symbol, str):
                raise ValueError("币种名称必须是字符串")

            symbol = symbol.strip().lower()

            if not symbol or not symbol.isalnum():
                raise ValueError("币种名称格式无效")

            if symbol not in self.symbols:
                self.symbols.append(symbol)

        if not self.symbols:
            raise ValueError("至少需要订阅一个币种")

        if anomaly_threshold_pct is not None:
            if (
                isinstance(anomaly_threshold_pct, bool)
                or not isinstance(anomaly_threshold_pct, (int, float))
                or not math.isfinite(anomaly_threshold_pct)
                or not 0 < anomaly_threshold_pct < 1
            ):
                raise ValueError("异常价格阈值必须是 0 和 1 之间的有限数字")

        if (
            isinstance(anomaly_candidate_timeout, bool)
            or not isinstance(anomaly_candidate_timeout, (int, float))
            or not math.isfinite(anomaly_candidate_timeout)
            or anomaly_candidate_timeout <= 0
        ):
            raise ValueError("异常候选超时时间必须是有限的正数")

        if market_data_cache is not None:
            if not isinstance(market_data_cache, MarketDataCache):
                raise ValueError("market_data_cache 必须是 MarketDataCache 实例")

        if (
            isinstance(max_event_gap_ms, bool)
            or not isinstance(max_event_gap_ms, int)
            or max_event_gap_ms < 1_000
        ):
            raise ValueError("max_event_gap_ms必须是至少1000毫秒的整数")
        if on_gap is not None and not callable(on_gap):
            raise ValueError("on_gap必须是可调用对象")

        self.on_price = on_price
        self.latency_metrics = latency_metrics
        self.on_gap = on_gap
        self.max_event_gap_ms = max_event_gap_ms
        self.anomaly_threshold_pct = anomaly_threshold_pct

        self.anomaly_candidate_timeout = float(
            anomaly_candidate_timeout
        )

        self.market_data_cache = (
            market_data_cache
            if market_data_cache is not None
            else MarketDataCache()
        )

        self.running = False
        self.connected = False
        self.ws = None

        self.retry_delay = 1

        self.last_timestamps = {}
        self.last_prices = {}
        self.gap_pending = set()
        # Per-symbol fencing token prevents callbacks queued before a gap/disconnect
        # from being delivered after the symbol has been quarantined/reconciled.
        self._symbol_generation = {symbol: 0 for symbol in self.symbols}

        self.anomaly_candidates = {}
        self.anomaly_candidate_times = {}

        self.market_monitor = MarketDataMonitor(max_delay=30)

        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    def on_open(self, ws):
        self.connected = True
        print("币安 WebSocket 连接成功")

    def on_message(self, ws, message):
        try:
            payload = json.loads(message)

            if not isinstance(payload, dict):
                return

            data = payload.get("data")

            if not isinstance(data, dict):
                return

            symbol = data.get("s")
            price = data.get("c")
            timestamp = data.get("E")

            if not isinstance(symbol, str):
                return

            symbol = symbol.strip().lower()

            if symbol not in self.symbols:
                return

            if not validate_price(price):
                return

            if self.latency_metrics is not None and isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
                try:
                    self.latency_metrics.record_market_data(symbol, timestamp)
                except ValueError:
                    pass

            if not validate_timestamp(timestamp, max_delay=30):
                return

            price = float(price)
            timestamp = int(timestamp)

            if not math.isfinite(price):
                return

            monitor_data = {
                "symbol": symbol,
                "price": price,
                "timestamp": timestamp,
            }

            with self._lock:

                # 每条行情只检查一次时间戳，不提前更新正常价格
                if not self.market_monitor.check(
                    monitor_data,
                    update_price=False,
                ):
                    return

                previous_price = self.last_prices.get(symbol)

                price_anomaly = False
                status = "success"
                should_update_price = True

                previous_timestamp = self.last_timestamps.get(symbol)
                gap_ms = (
                    timestamp - previous_timestamp
                    if previous_timestamp is not None
                    else 0
                )
                event_gap = (
                    previous_timestamp is not None
                    and gap_ms > self.max_event_gap_ms
                )
                gap_blocked = event_gap or symbol in self.gap_pending

                if event_gap:
                    self.gap_pending.add(symbol)
                    self._symbol_generation[symbol] += 1

                if gap_blocked:
                    # A ticker event gap is not proof of a specific missing trade.
                    # Do not publish this tick as trusted data until the caller
                    # has reconciled the symbol through a public REST snapshot.
                    status = "gap" if event_gap else "gap_pending"
                    should_update_price = False
                else:
                    # 未启用异常价格检测
                    if self.anomaly_threshold_pct is None:
    
                        self.last_prices[symbol] = price
                        self.anomaly_candidates.pop(symbol, None)
                        self.anomaly_candidate_times.pop(symbol, None)
    
                    # 首次收到该币种行情，建立价格基准
                    elif previous_price is None:
    
                        self.last_prices[symbol] = price
                        self.anomaly_candidates.pop(symbol, None)
                        self.anomaly_candidate_times.pop(symbol, None)
    
                    else:
    
                        current_time = time.monotonic()
    
                        candidate_price = self.anomaly_candidates.get(symbol)
                        candidate_time = self.anomaly_candidate_times.get(symbol)
    
                        # 异常候选超时，清除旧候选
                        if (
                            candidate_price is not None
                            and candidate_time is not None
                            and current_time - candidate_time
                            >= self.anomaly_candidate_timeout
                        ):
                            self.anomaly_candidates.pop(symbol, None)
                            self.anomaly_candidate_times.pop(symbol, None)
    
                            candidate_price = None
                            candidate_time = None
    
                        if candidate_price is not None:
    
                            # 新价格与候选价格接近，确认新区间
                            if not is_price_jump(
                                candidate_price,
                                price,
                                self.anomaly_threshold_pct,
                            ):
                                self.last_prices[symbol] = price
    
                                self.anomaly_candidates.pop(symbol, None)
                                self.anomaly_candidate_times.pop(symbol, None)
    
                            # 价格回到原来的正常区间
                            elif not is_price_jump(
                                previous_price,
                                price,
                                self.anomaly_threshold_pct,
                            ):
                                self.last_prices[symbol] = price
    
                                self.anomaly_candidates.pop(symbol, None)
                                self.anomaly_candidate_times.pop(symbol, None)
    
                            # 仍然无法确认价格变化
                            else:
                                price_anomaly = True
                                status = "anomaly"
                                should_update_price = False
    
                        else:
    
                            # 发现新的异常价格候选
                            if is_price_jump(
                                previous_price,
                                price,
                                self.anomaly_threshold_pct,
                            ):
                                self.anomaly_candidates[symbol] = price
                                self.anomaly_candidate_times[symbol] = current_time
    
                                price_anomaly = True
                                status = "anomaly"
                                should_update_price = False
    
                            else:
                                self.last_prices[symbol] = price
    
    
                # 只有正常价格才能更新缓存和监控器
                if should_update_price:

                    self.market_monitor.record_price(
                        symbol,
                        price,
                    )

                    self.market_data_cache.update_price(
                        symbol,
                        price,
                    )

                self.last_timestamps[symbol] = timestamp
                callback_generation = self._symbol_generation[symbol]

            result = {
                "symbol": symbol,
                "price": price,
                "timestamp": timestamp,
                "status": status,
                "price_anomaly": price_anomaly,
                "gap_ms": gap_ms,
            }

            if event_gap and self.on_gap:
                try:
                    self.on_gap({
                        "symbol": symbol,
                        "previous_timestamp": previous_timestamp,
                        "timestamp": timestamp,
                        "gap_ms": gap_ms,
                        "requires_rest_reconciliation": True,
                    })
                except Exception as error:
                    print("行情缺口回调处理失败：", error)

            if event_gap:
                print("检测到 WebSocket 行情事件缺口，当前 tick 未写入可信缓存：", result)

            if price_anomaly:
                print("检测到价格异常跳变，暂不更新缓存：", result)

            if self.on_price:
                # A disconnect or event-gap may quarantine this symbol after the
                # cache update but before callback delivery. Fence that queued tick.
                with self._lock:
                    callback_is_current = (
                        self._symbol_generation.get(symbol) == callback_generation
                    )
                if callback_is_current:
                    try:
                        self.on_price(result)
                    except Exception as error:
                        print("行情回调处理失败：", error)
            else:
                print(result)

        except (
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
        ) as error:
            print("行情解析失败：", error)


    def reconcile_symbol(self, symbol, price, timestamp):
        """使用可信公开 REST 快照恢复缺口；恢复前持续阻止该币种行情进入缓存。"""
        if not isinstance(symbol, str):
            raise ValueError("symbol必须是字符串")
        normalized_symbol = symbol.strip().lower()
        if normalized_symbol not in self.symbols:
            raise ValueError("symbol未订阅")
        if not validate_price(price):
            raise ValueError("REST快照价格无效")
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or not validate_timestamp(timestamp, max_delay=30)
        ):
            raise ValueError("REST快照时间戳无效或已过期")

        normalized_price = float(price)
        if not math.isfinite(normalized_price):
            raise ValueError("REST快照价格必须是有限数字")

        with self._lock:
            self.last_prices[normalized_symbol] = normalized_price
            self.last_timestamps[normalized_symbol] = timestamp
            self._symbol_generation[normalized_symbol] += 1
            self.anomaly_candidates.pop(normalized_symbol, None)
            self.anomaly_candidate_times.pop(normalized_symbol, None)
            self.market_monitor.record_price(normalized_symbol, normalized_price)
            self.market_data_cache.update_price(normalized_symbol, normalized_price)
            self.gap_pending.discard(normalized_symbol)
        return {
            "symbol": normalized_symbol,
            "price": normalized_price,
            "timestamp": timestamp,
            "status": "reconciled",
        }


    def reconcile_from_public_rest(self, symbol, price_fetcher=None):
        """读取币安公开永续最新价快照并恢复指定币种的行情缺口。"""
        if not isinstance(symbol, str):
            raise ValueError("symbol必须是字符串")
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol.lower() not in self.symbols:
            raise ValueError("symbol未订阅")
        if price_fetcher is None:
            from .binance_futures import get_futures_price
            price_fetcher = get_futures_price
        if not callable(price_fetcher):
            raise ValueError("price_fetcher必须是可调用对象")

        snapshot = price_fetcher(normalized_symbol)
        if not isinstance(snapshot, dict) or snapshot.get("status") != "success":
            raise RuntimeError("公开REST行情快照获取失败，继续隔离该币种")
        if snapshot.get("symbol") != normalized_symbol:
            raise RuntimeError("公开REST快照交易对不匹配，继续隔离该币种")
        return self.reconcile_symbol(
            normalized_symbol,
            snapshot.get("price"),
            snapshot.get("timestamp"),
        )

    def _quarantine_all_symbols(self, reason, status):
        """连接不可用时隔离所有订阅价格，等待逐币种 REST 对账。"""
        notifications = []
        with self._lock:
            self.connected = False
            for symbol in self.symbols:
                was_quarantined = symbol in self.gap_pending
                had_cached_price = (
                    self.market_data_cache.get_latest_price(symbol) is not None
                )
                self.gap_pending.add(symbol)
                self._symbol_generation[symbol] += 1
                self.last_prices.pop(symbol, None)
                self.anomaly_candidates.pop(symbol, None)
                self.anomaly_candidate_times.pop(symbol, None)
                self.market_data_cache.invalidate_price(symbol)
                if not was_quarantined or had_cached_price:
                    notifications.append({
                        "symbol": symbol,
                        "status": status,
                        "reason": reason,
                        "requires_rest_reconciliation": True,
                    })
        if self.on_gap:
            for payload in notifications:
                try:
                    self.on_gap(payload)
                except Exception as error:
                    print("行情隔离回调处理失败：", error)

    def on_error(self, ws, error):
        self._quarantine_all_symbols(
            f"WebSocket 发生错误：{error}", "websocket_error",
        )
        print("WebSocket 错误：", error)

    def on_close(self, ws, status_code, message):
        self._quarantine_all_symbols(
            f"WebSocket 已断开（{status_code}: {message}）", "websocket_closed",
        )
        print("WebSocket 连接已关闭")

    def start(self):
        if self.running:
            print("WebSocket 已经在运行")
            return

        self.running = True
        self.connected = False
        self.retry_delay = 1
        self._stop_event.clear()

        streams = "/".join(
            f"{symbol}@ticker"
            for symbol in self.symbols
        )

        url = f"{BASE_URL}?streams={streams}"

        while self.running and not self._stop_event.is_set():
            try:
                print("正在连接币安实时行情...")

                ws_app = websocket.WebSocketApp(
                    url,
                    on_open=self.on_open,
                    on_message=self.on_message,
                    on_error=self.on_error,
                    on_close=self.on_close,
                )
                self.ws = ws_app

                # stop()可能恰好发生在循环检查后、连接对象创建前。
                # 创建完成后再次检查停止信号，避免停止后仍启动新连接。
                if not self.running or self._stop_event.is_set():
                    ws_app.close()
                    self.ws = None
                    break

                ws_app.run_forever(
                    ping_interval=20,
                    ping_timeout=10,
                )

            except Exception as error:
                print("连接异常：", error)

            finally:
                # Some socket failures return/raise without invoking on_close.
                # Quarantine even on that path; repeated callbacks are deduplicated.
                self._quarantine_all_symbols(
                    "WebSocket连接循环结束，等待公开REST行情重新校准",
                    "websocket_loop_ended",
                )
                self.connected = False
                self.ws = None

            if self.running and not self._stop_event.is_set():
                delay = self.retry_delay
                print(f"{delay} 秒后尝试重新连接...")

                stopped = self._stop_event.wait(delay)

                if stopped:
                    break

                self.retry_delay = min(
                    delay * 2,
                    MAX_RETRY_DELAY,
                )

        self.running = False
        self.connected = False

    def stop(self):
        self.running = False
        self._stop_event.set()
        self._quarantine_all_symbols("WebSocket 已停止", "websocket_stopped")

        if self.ws:
            self.ws.close()


if __name__ == "__main__":
    client = BinanceFuturesWebSocket()

    try:
        client.start()
    except KeyboardInterrupt:
        client.stop()
        print("行情监控已停止")
