import json
from urllib.request import urlopen
from urllib.parse import urlencode

BASE_URL = "https://fapi.binance.com"


def get_futures_price(symbol="BTCUSDT"):
    """获取币安USDT永续合约最新价格"""

    params = urlencode({"symbol": symbol})
    url = f"{BASE_URL}/fapi/v1/ticker/price?{params}"

    try:
        with urlopen(url, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))

        return {
            "symbol": data["symbol"],
            "price": float(data["price"]),
            "status": "success"
        }

    except Exception as error:
        return {
            "symbol": symbol,
            "status": "error",
            "message": str(error)
        }
