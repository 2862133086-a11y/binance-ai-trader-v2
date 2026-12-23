"""币安 USDT 永续合约 WebSocket 实时行情模块。"""

import json
import time
import websocket

from .data_validator import validate_price, validate_timestamp


BASE_URL = "wss://fstream.binance.com/stream"

SYMBOLS = ["btcusdt", "ethusdt"]


class BinanceFuturesWebSocket:

    def __init__(self, symbols=None, on_price=None):
        self.symbols = symbols or SYMBOLS
        self.on_price = on_price
        self.running = False
        self.ws = None

    def on_open(self, ws):
        print("币安 WebSocket 连接成功")

    def on_message(self, ws, message):
        try:
            payload = json.loads(message)
            data = payload.get("data", {})

            symbol = data.get("s")
            price = data.get("c")
            timestamp = data.get("E")

            if not symbol or not validate_price(price):
                return

            if not validate_timestamp(timestamp, max_delay=10):
                print(f"{symbol} 行情时间戳无效，已忽略")
                return

            result = {
                "symbol": symbol,
                "price": float(price),
                "timestamp": timestamp,
                "status": "success",
            }

            if self.on_price:
                self.on_price(result)
            else:
                print(result)

        except (ValueError, TypeError, KeyError) as error:
            print("行情解析失败：", error)

    def on_error(self, ws, error):
        print("WebSocket 错误：", error)

    def on_close(self, ws, status_code, message):
        print("WebSocket 连接已关闭")

    def start(self):
        self.running = True

        streams = "/".join(
            f"{symbol.lower()}@ticker"
            for symbol in self.symbols
        )

        url = f"{BASE_URL}?streams={streams}"

        retry_delay = 1

        while self.running:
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

            if self.running:
                print(f"{retry_delay} 秒后尝试重新连接...")
                time.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)

    def stop(self):
        self.running = False

        if self.ws:
            self.ws.close()


if __name__ == "__main__":
    client = BinanceFuturesWebSocket()

    try:
        client.start()
    except KeyboardInterrupt:
        client.stop()
        print("行情监控已停止")
