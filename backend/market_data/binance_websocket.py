
"""币安 USDT 永续合约 WebSocket 实时行情模块。"""

import json
import math
import threading

import websocket

from .data_validator import validate_price, validate_timestamp
from .market_data_monitor import MarketDataMonitor
from .market_data_cache import MarketDataCache
from .price_anomaly import is_price_jump


BASE_URL = "wss://fstream.binance.com/stream"

SYMBOLS = ["btcusdt", "ethusdt"]

MAX_RETRY_DELAY = 30


class BinanceFuturesWebSocket:

    def __init__(
        self,
        symbols=None,
        on_price=None,
        anomaly_threshold_pct=None,
        market_data_cache=None,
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
                raise ValueError(
                    "异常价格阈值必须是 0 和 1 之间的有限数字"
                )

        if market_data_cache is not None:
            if not isinstance(market_data_cache, MarketDataCache):
                raise ValueError(
                    "market_data_cache 必须是 MarketDataCache 实例"
                )

        self.on_price = on_price
        self.anomaly_threshold_pct = anomaly_threshold_pct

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

        # 暂存尚未确认的异常价格
        self.anomaly_candidates = {}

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

            symbol = symbol.lower()

            if symbol not in self.symbols:
                return

            if not validate_price(price):
                return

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

                # 过滤无效、重复、倒退或过期行情
                if not self.market_monitor.check(monitor_data):
                    return

                previous_price = self.last_prices.get(symbol)

                price_anomaly = False
                status = "success"
                should_update_cache = True

                # 未设置异常阈值时，保持原有行为
                if self.anomaly_threshold_pct is None:

                    self.last_prices[symbol] = price
                    self.anomaly_candidates.pop(symbol, None)

                elif previous_price is None:

                    self.last_prices[symbol] = price
                    self.anomaly_candidates.pop(symbol, None)

                else:

                    candidate_price = self.anomaly_candidates.get(symbol)

                    # 已经存在异常候选价格
                    if candidate_price is not None:

                        # 情况一：
                        # 当前价格接近异常候选价格，
                        # 确认市场已经进入新的价格区间。
                        if not is_price_jump(
                            candidate_price,
                            price,
                            self.anomaly_threshold_pct,
                        ):

                            self.last_prices[symbol] = price
                            self.anomaly_candidates.pop(symbol, None)

                        # 情况二：
                        # 当前价格回到原来的正常价格区间，
                        # 清除异常候选。
                        elif not is_price_jump(
                            previous_price,
                            price,
                            self.anomaly_threshold_pct,
                        ):

                            self.last_prices[symbol] = price
                            self.anomaly_candidates.pop(symbol, None)

                        # 情况三：
                        # 当前价格仍然远离正常价格和候选价格，
                        # 暂时不能确认，继续等待。
                        else:

                            self.anomaly_candidates[symbol] = price
                            price_anomaly = True
                            status = "anomaly"
                            should_update_cache = False

                    # 当前没有异常候选价格
                    else:

                        # 检测到首次异常跳变
                        if is_price_jump(
                            previous_price,
                            price,
                            self.anomaly_threshold_pct,
                        ):

                            self.anomaly_candidates[symbol] = price

                            price_anomaly = True
                            status = "anomaly"
                            should_update_cache = False

                        else:

                            self.last_prices[symbol] = price

                # 每条通过监控的行情都更新接收时间
                self.last_timestamps[symbol] = timestamp

                # 只有确认正常的行情才写入缓存
                if should_update_cache:
                    self.market_data_cache.update_price(
                        symbol,
                        price,
                    )

            result = {
                "symbol": symbol,
                "price": price,
                "timestamp": timestamp,
                "status": status,
                "price_anomaly": price_anomaly,
            }

            if price_anomaly:
                print("检测到价格异常跳变，暂不更新缓存：", result)

            if self.on_price:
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

    def on_error(self, ws, error):
        print("WebSocket 错误：", error)

    def on_close(self, ws, status_code, message):
        self.connected = False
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

                self.ws = websocket.WebSocketApp(
                    url,
                    on_open=self.on_open,
                    on_message=self.on_message,
                    on_error=self.on_error,
                    on_close=self.on_close,
                )

                self.ws.run_forever(
                    ping_interval=20,
                    ping_timeout=10,
                )

            except Exception as error:
                print("连接异常：", error)

            finally:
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
        self.connected = False
        self._stop_event.set()

        if self.ws:
            self.ws.close()


if __name__ == "__main__":
    client = BinanceFuturesWebSocket()

    try:
        client.start()
    except KeyboardInterrupt:
        client.stop()
        print("行情监控已停止")
