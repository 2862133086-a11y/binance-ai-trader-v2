
"""币安 USDT 永续合约公开行情接口。"""

import json
import math
import time
from urllib.request import Request, urlopen
from backend.market_data.http_client import request_json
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
        data = request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)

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

        received_at_ms = int(time.time() * 1000)
        exchange_time = data.get("time")
        if (isinstance(exchange_time, bool) or not isinstance(exchange_time, int)
                or exchange_time <= 0 or exchange_time > received_at_ms + 60_000):
            exchange_time = received_at_ms
            timestamp_kind = "local_received"
        else:
            timestamp_kind = "exchange"
        return {
            "symbol": returned_symbol,
            "price": price,
            "timestamp": exchange_time,
            "received_at_ms": received_at_ms,
            "timestamp_kind": timestamp_kind,
            "source": "binance_usdm_rest",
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
        data = request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)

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
        data = request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)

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





def get_futures_contract_metadata(symbol=None):
    """读取公开exchangeInfo；用独立服务器时间验证新鲜度。

    exchangeInfo.serverTime 在部分响应中可能长期不更新，因此只保留为
    诊断字段。新鲜度时间戳来自紧随其后的 /fapi/v1/time，并与本机时钟交叉验证。
    """
    if symbol is not None:
        if (not isinstance(symbol, str) or not symbol.strip().isalnum()
                or len(symbol.strip()) > 30):
            return {"status": "error", "message": "交易对名称无效", "data": []}
        symbol = symbol.strip().upper()
    url = f"{BASE_URL}/fapi/v1/exchangeInfo"
    time_url = f"{BASE_URL}/fapi/v1/time"
    no_cache_headers = {"Cache-Control": "no-cache", "Pragma": "no-cache"}
    try:
        exchange_request = Request(url, headers=no_cache_headers)
        payload = request_json(exchange_request, timeout=REQUEST_TIMEOUT, opener=urlopen)
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
            raise ValueError("合约元数据返回格式无效")
        exchange_info_server_time = payload.get("serverTime")
        if (
            isinstance(exchange_info_server_time, bool)
            or not isinstance(exchange_info_server_time, int)
            or exchange_info_server_time <= 0
        ):
            raise ValueError("合约元数据serverTime无效")

        # Do not use exchangeInfo.serverTime as a freshness clock. Binance's
        # dedicated time endpoint is authoritative for current server time.
        time_request = Request(time_url, headers=no_cache_headers)
        time_payload = request_json(time_request, timeout=REQUEST_TIMEOUT, opener=urlopen)
        server_time = time_payload.get("serverTime") if isinstance(time_payload, dict) else None
        received_at_ms = int(time.time() * 1000)
        if (
            isinstance(server_time, bool)
            or not isinstance(server_time, int)
            or server_time <= 0
        ):
            raise ValueError("Binance服务器时间接口返回无效")
        if abs(received_at_ms - server_time) > 60_000:
            raise ValueError("Binance服务器时间与本机时钟偏差超过60秒")

        records = []
        seen = set()
        rejected_count = 0
        for item in payload["symbols"]:
            # 每条记录独立校验。任何字段缺失或格式异常都只隔离该记录；
            # 不提供默认 underlyingType，避免未知资产类别被误判为 COIN。
            if not isinstance(item, dict):
                rejected_count += 1
                continue
            name = item.get("symbol")
            status = item.get("status")
            contract_type = item.get("contractType")
            quote_asset = item.get("quoteAsset")
            underlying_type = item.get("underlyingType")
            onboard = item.get("onboardDate")
            delivery = item.get("deliveryDate")
            filters = item.get("filters")
            valid = (
                isinstance(name, str) and name.isalnum() and len(name) <= 30
                and name == name.upper()
                and isinstance(status, str) and bool(status)
                and isinstance(contract_type, str) and bool(contract_type)
                and isinstance(quote_asset, str) and bool(quote_asset)
                and isinstance(underlying_type, str) and bool(underlying_type)
                and not isinstance(onboard, bool) and isinstance(onboard, int) and onboard >= 0
                and not isinstance(delivery, bool) and isinstance(delivery, int) and delivery >= 0
                and isinstance(filters, list)
            )
            if not valid:
                rejected_count += 1
                continue
            # 重复 symbol 会造成元数据歧义，整个响应 fail closed。
            if name in seen:
                raise ValueError("合约元数据包含重复交易对")
            filter_map = {}
            filters_valid = True
            for filter_item in filters:
                if not isinstance(filter_item, dict):
                    filters_valid = False
                    break
                filter_type = filter_item.get("filterType")
                if (not isinstance(filter_type, str) or not filter_type
                        or filter_type in filter_map):
                    filters_valid = False
                    break
                filter_map[filter_type] = dict(filter_item)
            if not filters_valid:
                rejected_count += 1
                continue

            seen.add(name)
            listing_age_days = (
                (server_time - onboard) / 86_400_000
                if onboard > 0 and onboard <= server_time else None
            )
            perpetual_usdt = contract_type == "PERPETUAL" and quote_asset == "USDT"
            crypto_underlying = underlying_type == "COIN"
            trading = (
                status == "TRADING" and perpetual_usdt and crypto_underlying
                and (delivery == 0 or delivery > server_time)
            )
            records.append({
                "symbol": name, "status": status, "contract_type": contract_type,
                "underlying_type": underlying_type,
                "quote_asset": quote_asset, "base_asset": item.get("baseAsset"),
                "margin_asset": item.get("marginAsset"),
                "onboard_date_ms": onboard or None,
                "delivery_date_ms": delivery or None,
                "listing_age_days": listing_age_days,
                "is_perpetual_usdt": perpetual_usdt,
                "tradable": trading, "filters": filter_map,
            })

        if not records:
            raise ValueError("没有可用的有效合约元数据记录")
        if symbol is not None:
            records = [record for record in records if record["symbol"] == symbol]
            if not records:
                raise ValueError("交易对未出现在有效公开合约元数据中")
        return {
            "status": "success",
            "timestamp_ms": server_time,
            "received_at_ms": received_at_ms,
            "exchange_info_server_time_ms": exchange_info_server_time,
            "timestamp_source": "binance_fapi_time",
            "count": len(records), "data": records,
            "rejected_count": rejected_count,
            "warning": (
                "公开exchangeInfo状态不代表账户可交易性；不包含私有杠杆档位、保证金、借币额度或强平规则。"
                "字段异常的单条记录已隔离，不会进入可交易候选。"
            ),
        }
    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"
    except URLError as error:
        message = f"网络连接失败：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"合约元数据处理失败：{error}"
    except Exception as error:
        message = f"未知错误：{error}"
    return {"status": "error", "message": message, "data": []}

def get_verified_futures_contract_metadata(symbol):
    """Return validator-ready metadata from the official public exchangeInfo endpoint.

    The source marker is assigned here, next to the only network adapter that
    reads Binance exchangeInfo. Callers must not synthesize this marker from a
    symbol name or user-supplied metadata.
    """
    if (
        not isinstance(symbol, str)
        or not symbol.strip()
        or not symbol.strip().isalnum()
        or len(symbol.strip()) > 30
    ):
        return {"status": "error", "message": "交易对名称无效", "data": []}

    normalized_symbol = symbol.strip().upper()
    result = get_futures_contract_metadata(normalized_symbol)
    if not isinstance(result, dict) or result.get("status") != "success":
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "message": (
                result.get("message", "官方合约元数据获取失败")
                if isinstance(result, dict) else "官方合约元数据返回格式无效"
            ),
            "data": [],
        }

    records = result.get("data")
    timestamp_ms = result.get("timestamp_ms")
    if (
        not isinstance(records, list)
        or len(records) != 1
        or not isinstance(timestamp_ms, int)
        or isinstance(timestamp_ms, bool)
        or timestamp_ms <= 0
    ):
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "message": "官方合约元数据数量或时间戳无效",
            "data": [],
        }

    record = records[0]
    if (
        not isinstance(record, dict)
        or record.get("symbol") != normalized_symbol
        or record.get("status") != "TRADING"
        or record.get("contract_type") != "PERPETUAL"
        or not isinstance(record.get("quote_asset"), str)
        or not record.get("quote_asset")
        or not isinstance(record.get("underlying_type"), str)
        or not record.get("underlying_type")
    ):
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "message": "目标合约不是字段完整的TRADING PERPETUAL",
            "data": [],
        }

    metadata = {
        "source": "binance_live_exchange_info_verified",
        "symbol": normalized_symbol,
        "quoteAsset": record["quote_asset"],
        "status": record["status"],
        "contractType": record["contract_type"],
        "underlyingType": record["underlying_type"],
        "verified_at_ms": timestamp_ms,
    }
    return {
        "status": "success",
        "symbol": normalized_symbol,
        "timestamp_ms": timestamp_ms,
        "data": [metadata],
    }


def get_futures_open_interest_history(symbol="BTCUSDT", period="5m", limit=12):
    """获取USDT永续合约历史未平仓量统计。"""
    if (
        not isinstance(symbol, str)
        or not symbol.strip()
        or not symbol.strip().isalnum()
        or len(symbol.strip()) > 30
    ):
        return {"status": "error", "symbol": str(symbol), "data": [], "message": "交易对名称无效"}

    symbol = symbol.strip().upper()
    allowed_periods = {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
    if not isinstance(period, str) or period not in allowed_periods:
        return {"status": "error", "symbol": symbol, "data": [], "message": "未平仓量统计周期无效"}
    if isinstance(limit, bool) or not isinstance(limit, int) or not 2 <= limit <= 500:
        return {"status": "error", "symbol": symbol, "data": [], "message": "未平仓量统计数量必须在2到500之间"}

    query = urlencode({"symbol": symbol, "period": period, "limit": limit})
    url = f"{BASE_URL}/futures/data/openInterestHist?{query}"
    try:
        payload = request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)
        if not isinstance(payload, list) or len(payload) < 2:
            raise ValueError("未平仓量历史数据不足")

        records = []
        previous_timestamp = None
        for index, item in enumerate(payload):
            if not isinstance(item, dict):
                raise ValueError(f"第{index}条未平仓量记录格式无效")
            timestamp = item.get("timestamp")
            raw_interest = item.get("sumOpenInterest")
            raw_value = item.get("sumOpenInterestValue")
            if any(isinstance(value, bool) for value in (timestamp, raw_interest, raw_value)):
                raise ValueError("未平仓量记录包含布尔值")
            try:
                if isinstance(timestamp, float) and not timestamp.is_integer():
                    raise ValueError("未平仓量时间戳不是整数")
                timestamp = int(timestamp)
                interest = float(raw_interest)
                interest_value = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("未平仓量记录数值无效") from None
            if (
                timestamp <= 0
                or not math.isfinite(interest)
                or not math.isfinite(interest_value)
                or interest <= 0
                or interest_value <= 0
                or (previous_timestamp is not None and timestamp <= previous_timestamp)
            ):
                raise ValueError("未平仓量记录时间或数值无效")
            records.append({
                "timestamp": timestamp,
                "open_interest": interest,
                "open_interest_value": interest_value,
            })
            previous_timestamp = timestamp

        return {"status": "success", "symbol": symbol, "period": period, "count": len(records), "data": records}
    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"
    except URLError as error:
        message = f"网络连接失败：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"未平仓量数据处理失败：{error}"
    except Exception as error:
        message = f"未知错误：{error}"
    return {"status": "error", "symbol": symbol, "data": [], "message": message}


def get_futures_funding_rate(symbol="BTCUSDT", limit=1):
    """获取USDT永续合约最近资金费率记录。"""
    if (
        not isinstance(symbol, str)
        or not symbol.strip()
        or not symbol.strip().isalnum()
        or len(symbol.strip()) > 30
    ):
        return {"status": "error", "symbol": str(symbol), "data": [], "message": "交易对名称无效"}

    symbol = symbol.strip().upper()
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        return {"status": "error", "symbol": symbol, "data": [], "message": "资金费率记录数量必须在1到1000之间"}

    query = urlencode({"symbol": symbol, "limit": limit})
    url = f"{BASE_URL}/fapi/v1/fundingRate?{query}"
    try:
        payload = request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)
        if not isinstance(payload, list) or not payload:
            raise ValueError("资金费率历史数据为空")

        records = []
        previous_timestamp = None
        for index, item in enumerate(payload):
            if not isinstance(item, dict):
                raise ValueError(f"第{index}条资金费率记录格式无效")
            if item.get("symbol") != symbol:
                raise ValueError("资金费率返回交易对与请求不一致")
            timestamp = item.get("fundingTime")
            raw_rate = item.get("fundingRate")
            raw_mark_price = item.get("markPrice")
            if isinstance(timestamp, bool) or isinstance(raw_rate, bool):
                raise ValueError("资金费率记录包含布尔值")
            try:
                if isinstance(timestamp, float) and not timestamp.is_integer():
                    raise ValueError("资金费率时间戳不是整数")
                timestamp = int(timestamp)
                rate = float(raw_rate)
                mark_price = float(raw_mark_price) if raw_mark_price is not None else None
            except (TypeError, ValueError, OverflowError):
                raise ValueError("资金费率记录数值无效") from None
            if (
                timestamp <= 0
                or not math.isfinite(rate)
                or (mark_price is not None and (not math.isfinite(mark_price) or mark_price <= 0))
                or (previous_timestamp is not None and timestamp <= previous_timestamp)
            ):
                raise ValueError("资金费率时间或数值无效")
            records.append({
                "timestamp": timestamp,
                "funding_rate": rate,
                "mark_price": mark_price,
            })
            previous_timestamp = timestamp

        return {
            "status": "success",
            "symbol": symbol,
            "count": len(records),
            "data": records,
            "latest": records[-1],
        }
    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"
    except URLError as error:
        message = f"网络连接失败：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"资金费率数据处理失败：{error}"
    except Exception as error:
        message = f"未知错误：{error}"
    return {"status": "error", "symbol": symbol, "data": [], "message": message}


def get_futures_global_long_short_ratio(symbol="BTCUSDT", period="5m", limit=12):
    """获取公开全市场多空账户比率历史，用于拥挤度研究。"""
    if (
        not isinstance(symbol, str)
        or not symbol.strip()
        or not symbol.strip().isalnum()
        or len(symbol.strip()) > 30
    ):
        return {"status": "error", "symbol": str(symbol), "data": [], "message": "交易对名称无效"}
    symbol = symbol.strip().upper()
    allowed_periods = {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
    if not isinstance(period, str) or period not in allowed_periods:
        return {"status": "error", "symbol": symbol, "data": [], "message": "多空比统计周期无效"}
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        return {"status": "error", "symbol": symbol, "data": [], "message": "多空比记录数量必须在1到500之间"}

    query = urlencode({"symbol": symbol, "period": period, "limit": limit})
    url = f"{BASE_URL}/futures/data/globalLongShortAccountRatio?{query}"
    try:
        payload = request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)
        if not isinstance(payload, list) or not payload:
            raise ValueError("多空比历史数据为空")
        records = []
        previous_timestamp = None
        for index, item in enumerate(payload):
            if not isinstance(item, dict):
                raise ValueError(f"第{index}条多空比记录格式无效")
            timestamp = item.get("timestamp")
            raw_ratio = item.get("longShortRatio")
            raw_long = item.get("longAccount")
            raw_short = item.get("shortAccount")
            if any(isinstance(value, bool) for value in (timestamp, raw_ratio, raw_long, raw_short)):
                raise ValueError("多空比记录包含布尔值")
            try:
                if isinstance(timestamp, float) and not timestamp.is_integer():
                    raise ValueError("多空比时间戳不是整数")
                timestamp = int(timestamp)
                ratio = float(raw_ratio)
                long_account = float(raw_long)
                short_account = float(raw_short)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("多空比记录数值无效") from None
            if (
                timestamp <= 0
                or not all(math.isfinite(value) for value in (ratio, long_account, short_account))
                or ratio <= 0
                or not 0 <= long_account <= 1
                or not 0 <= short_account <= 1
                or abs(long_account + short_account - 1.0) > 0.02
                or (previous_timestamp is not None and timestamp <= previous_timestamp)
            ):
                raise ValueError("多空比时间或数值无效")
            records.append({
                "timestamp": timestamp,
                "long_short_ratio": ratio,
                "long_account": long_account,
                "short_account": short_account,
            })
            previous_timestamp = timestamp
        return {
            "status": "success",
            "symbol": symbol,
            "period": period,
            "count": len(records),
            "data": records,
            "latest": records[-1],
        }
    except HTTPError as error:
        message = f"HTTP 请求失败：{error.code}"
    except URLError as error:
        message = f"网络连接失败：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"多空比数据处理失败：{error}"
    except Exception as error:
        message = f"未知错误：{error}"
    return {"status": "error", "symbol": symbol, "data": [], "message": message}


def get_futures_leverage_context(symbol="BTCUSDT", period="5m", limit=12):
    """合并未平仓量变化与最新资金费率，提供杠杆拥挤度研究背景。"""
    open_interest = get_futures_open_interest_history(symbol=symbol, period=period, limit=limit)
    if not isinstance(open_interest, dict) or open_interest.get("status") != "success":
        return {
            "status": "error",
            "symbol": str(symbol).strip().upper(),
            "message": open_interest.get("message", "未平仓量数据不可用") if isinstance(open_interest, dict) else "未平仓量数据格式无效",
        }

    funding = get_futures_funding_rate(symbol=symbol, limit=1)
    if not isinstance(funding, dict) or funding.get("status") != "success":
        return {
            "status": "error",
            "symbol": str(symbol).strip().upper(),
            "message": funding.get("message", "资金费率数据不可用") if isinstance(funding, dict) else "资金费率数据格式无效",
        }

    try:
        records = open_interest["data"]
        first_interest = records[0]["open_interest"]
        latest_interest = records[-1]["open_interest"]
        funding_rate = funding["latest"]["funding_rate"]
        funding_timestamp = funding["latest"]["timestamp"]
        oi_change_percent = (latest_interest - first_interest) / first_interest * 100
    except (KeyError, IndexError, TypeError, ZeroDivisionError):
        return {"status": "error", "symbol": str(symbol).strip().upper(), "message": "杠杆背景数据结构无效"}

    period_seconds = {
        "5m": 300,
        "15m": 900,
        "30m": 1800,
        "1h": 3600,
        "2h": 7200,
        "4h": 14400,
        "6h": 21600,
        "12h": 43200,
        "1d": 86400,
    }.get(period)
    now_ms = time.time() * 1000
    open_interest_timestamp = records[-1].get("timestamp")
    oi_timestamps = [
        record.get("timestamp") if isinstance(record, dict) else None
        for record in records
    ]
    oi_timestamps_valid = (
        period_seconds is not None
        and len(oi_timestamps) >= 2
        and all(
            isinstance(timestamp, int)
            and not isinstance(timestamp, bool)
            and timestamp > 0
            for timestamp in oi_timestamps
        )
        and all(
            0 < current - previous <= period_seconds * 3 * 1000
            for previous, current in zip(
                oi_timestamps,
                oi_timestamps[1:],
            )
        )
    )
    if (
        not oi_timestamps_valid
        or not isinstance(open_interest_timestamp, int)
        or isinstance(open_interest_timestamp, bool)
        or open_interest_timestamp <= 0
        or now_ms - open_interest_timestamp > period_seconds * 3 * 1000
        or open_interest_timestamp - now_ms > 60_000
    ):
        return {
            "status": "error",
            "symbol": open_interest.get("symbol", str(symbol).strip().upper()),
            "message": "未平仓量最新数据已过期或时间序列存在缺口",
        }

    if (
        not isinstance(funding_timestamp, int)
        or isinstance(funding_timestamp, bool)
        or funding_timestamp <= 0
        or now_ms - funding_timestamp > 24 * 60 * 60 * 1000
        or funding_timestamp - now_ms > 60_000
        or not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            for value in (
                first_interest,
                latest_interest,
                funding_rate,
                oi_change_percent,
            )
        )
        or first_interest <= 0
        or latest_interest <= 0
    ):
        return {"status": "error", "symbol": open_interest["symbol"], "message": "杠杆背景指标计算无效"}

    # 初始研究标签，不是交易信号，也不直接决定做多或做空。
    if oi_change_percent >= 5 and funding_rate >= 0.0005:
        leverage_signal = "long_leverage_crowded"
    elif oi_change_percent >= 5 and funding_rate <= -0.0005:
        leverage_signal = "short_leverage_crowded"
    elif oi_change_percent <= -5:
        leverage_signal = "open_interest_falling"
    else:
        leverage_signal = "neutral"

    return {
        "status": "success",
        "symbol": open_interest["symbol"],
        "period": period,
        "open_interest_start": first_interest,
        "open_interest_latest": latest_interest,
        "open_interest_timestamp": open_interest_timestamp,
        "open_interest_change_percent": round(oi_change_percent, 6),
        "funding_rate": funding_rate,
        "funding_rate_percent": round(funding_rate * 100, 6),
        "funding_timestamp": funding_timestamp,
        "leverage_signal": leverage_signal,
        "warning": "资金费率和未平仓量仅作杠杆背景研究；标签阈值尚未独立校准，不能作为交易指令。",
    }


if __name__ == "__main__":
    result = get_futures_price("BTCUSDT")
    print(result)
