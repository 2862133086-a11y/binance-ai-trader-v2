
"""币安 USDT 永续合约 WebSocket 实时行情模块。"""

import json
import math
import threading
import time
import websocket

from .data_validator import validate_price, validate_timestamp


BASE_URL = "wss://fstream.binance.com/stream"

SYMBOLS = ["btcusdt", "ethusdt"]

MAX_RETRY_DELAY = 30


class BinanceFuturesWebSocket:

    def __init__(self, symbols=None, on_price=None):
        selected_symbols = symbols or SYMBOLS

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

        self.on_price = on_price
        self.running = False
        self.connected = False
        self.ws = None

        self.retry_delay = 1

        self.last_timestamps = {}
        self.last_prices = {}

        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    def on_open(self, ws):
        """连接成功。"""

        self.connected = True
        print("币安 WebSocket 连接成功")

    def on_message(self, ws, message):
        """接收并校验实时行情。"""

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

            if not validate_timestamp(
                timestamp,
                max_delay=30,
            ):
                return

            price = float(price)
            timestamp = int(timestamp)

            if not math.isfinite(price):
                return

            with self._lock:

                previous_timestamp = self.last_timestamps.get(symbol)

                if (
                    previous_timestamp is not None
                    and timestamp <= previous_timestamp
                ):
                    return

                self.last_timestamps[symbol] = timestamp
                self.last_prices[symbol] = price

            result = {
                "symbol": symbol.upper(),
                "price": price,
                "timestamp": timestamp,
                "status": "success",
            }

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
        """启动行情连接，断线后自动重连。"""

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

                print(
                    f"{delay} 秒后尝试重新连接..."
                )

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
        """停止行情连接。"""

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
