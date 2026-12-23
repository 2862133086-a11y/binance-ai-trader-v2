import json
from urllib.request import urlopen
from urllib.parse import urlencode

BASE_URL = "https://api.binance.com"


def get_ticker(symbol="BTCUSDT"):
    """获取币安现货最新行情"""

    params = urlencode({"symbol": symbol})
    url = f"{BASE_URL}/api/v3/ticker/price?{params}"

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


if __name__ == "__main__":
    result = get_ticker("BTCUSDT")
    print(result)
