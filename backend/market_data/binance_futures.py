
"""币安 USDT 永续合约公开行情接口。"""

import json
import math
import time
from urllib.request import urlopen
from urllib.parse import urlencode
from urllib.error import URLError, HTTPError


BASE_URL = "https://fapi.binance.com"
REQUEST_TIMEOUT = 10


def get_futures_price(symbol="BTCUSDT"):
    """获取币安 USDT 永续合约最新价格。"""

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
    url = f"{BASE_URL}/fapi/v1/ticker/price?{params}"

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
            "timestamp": int(time.time() * 1000),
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


def get_futures_order_book(symbol="BTCUSDT", limit=100):
    """获取币安 USDT 永续合约公开订单簿深度。"""

    if not isinstance(symbol, str):
        return {
            "symbol": str(symbol),
            "status": "error",
            "message": "币种名称必须是字符串",
        }

    symbol = symbol.strip().upper()

    if not symbol or not symbol.isalnum() or len(symbol) > 30:
        return {
            "symbol": symbol,
            "status": "error",
            "message": "币种名称格式无效",
        }

    allowed_limits = {5, 10, 20, 50, 100, 500, 1000}

    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit not in allowed_limits
    ):
        return {
            "symbol": symbol,
            "status": "error",
            "message": "订单簿limit必须是币安支持的档位",
        }

    params = urlencode({
        "symbol": symbol,
        "limit": limit,
    })
    url = f"{BASE_URL}/fapi/v1/depth?{params}"

    try:
        with urlopen(url, timeout=REQUEST_TIMEOUT) as response:
            data = json.loads(
                response.read().decode("utf-8")
            )

        if not isinstance(data, dict):
            raise ValueError("订单簿接口返回的数据格式错误")

        bids = data.get("bids")
        asks = data.get("asks")
        last_update_id = data.get("lastUpdateId")

        if not isinstance(bids, list) or not isinstance(asks, list):
            raise ValueError("订单簿买卖盘格式无效")

        if (
            isinstance(last_update_id, bool)
            or not isinstance(last_update_id, int)
            or last_update_id < 0
        ):
            raise ValueError("订单簿更新编号无效")

        return {
            "symbol": symbol,
            "status": "success",
            "timestamp": int(time.time() * 1000),
            "last_update_id": last_update_id,
            "bids": bids,
            "asks": asks,
        }

    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"

    except URLError as error:
        message = f"网络连接失败：{error.reason}"

    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"订单簿数据处理失败：{error}"

    except Exception as error:
        message = f"未知错误：{error}"

    return {
        "symbol": symbol,
        "status": "error",
        "message": message,
    }


def get_futures_24h_tickers():
    """获取币安USDT永续合约24小时统计，用于观察名单候选筛选。"""
    url = f"{BASE_URL}/fapi/v1/ticker/24hr"

    try:
        with urlopen(url, timeout=REQUEST_TIMEOUT) as response:
            data = json.loads(
                response.read().decode("utf-8")
            )

        if not isinstance(data, list):
            raise ValueError("24小时行情接口返回的数据格式错误")

        tickers = []
        for index, item in enumerate(data):
            if not isinstance(item, dict):
                raise ValueError(f"第{index}条24小时行情格式无效")

            symbol = item.get("symbol")
            if not isinstance(symbol, str):
                raise ValueError(f"第{index}条24小时行情缺少交易对")

            symbol = symbol.strip().upper()
            if not symbol.endswith("USDT"):
                continue

            raw_change = item.get("priceChangePercent")
            raw_volume = item.get("quoteVolume")
            raw_price = item.get("lastPrice")
            if any(
                isinstance(value, bool)
                for value in (raw_change, raw_volume, raw_price)
            ):
                raise ValueError(f"{symbol}的24小时统计包含布尔值")

            try:
                change = float(raw_change)
                quote_volume = float(raw_volume)
                last_price = float(raw_price)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"{symbol}的24小时统计数值无效") from None

            if (
                not math.isfinite(change)
                or not math.isfinite(quote_volume)
                or not math.isfinite(last_price)
                or quote_volume < 0
                or last_price <= 0
            ):
                raise ValueError(f"{symbol}的24小时统计数值无效")

            tickers.append({
                "symbol": symbol,
                "price_change_percent": change,
                "quote_volume": quote_volume,
                "last_price": last_price,
            })

        return {
            "status": "success",
            "count": len(tickers),
            "data": tickers,
        }

    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"

    except URLError as error:
        message = f"网络连接失败：{error.reason}"

    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"24小时行情数据处理失败：{error}"

    except Exception as error:
        message = f"未知错误：{error}"

    return {
        "status": "error",
        "message": message,
        "data": [],
    }


if __name__ == "__main__":
    result = get_futures_price("BTCUSDT")
    print(result)
