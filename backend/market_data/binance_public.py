
"""币安现货公开行情接口。"""

import json
import math
from urllib.request import urlopen
from urllib.parse import urlencode
from urllib.error import URLError, HTTPError


BASE_URL = "https://api.binance.com"
REQUEST_TIMEOUT = 10


def get_ticker(symbol="BTCUSDT"):
    """获取币安现货最新价格。"""

    if not isinstance(symbol, str):
        return {
            "symbol": str(symbol),
            "status": "error",
            "message": "币种名称必须是字符串",
        }

    symbol = symbol.strip().upper()

    if not symbol or not symbol.isalnum():
        return {
            "symbol": symbol,
            "status": "error",
            "message": "币种名称格式无效",
        }

    params = urlencode({"symbol": symbol})
    url = f"{BASE_URL}/api/v3/ticker/price?{params}"

    try:
        with urlopen(url, timeout=REQUEST_TIMEOUT) as response:
            data = json.loads(
                response.read().decode("utf-8")
            )

        if not isinstance(data, dict):
            raise ValueError("行情接口返回的数据格式错误")

        returned_symbol = data.get("symbol")
        raw_price = data.get("price")
        if isinstance(raw_price, bool):
            raise ValueError("返回的价格无效")
        price = float(raw_price)

        if returned_symbol != symbol:
            raise ValueError("返回的币种与请求币种不一致")

        if not math.isfinite(price) or price <= 0:
            raise ValueError("返回的价格无效")

        return {
            "symbol": returned_symbol,
            "price": price,
            "status": "success",
        }

    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"

    except URLError as error:
        message = f"网络连接失败：{error.reason}"

    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"行情数据处理失败：{error}"

    except Exception as error:
        message = f"未知错误：{error}"

    return {
        "symbol": symbol,
        "status": "error",
        "message": message,
    }


if __name__ == "__main__":
    result = get_ticker("BTCUSDT")
    print(result)
