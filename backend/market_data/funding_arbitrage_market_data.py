"""资金费率套利所需的只读公开市场数据。

只读取现货ticker、永续mark/index价格和交易所资金费结算元数据。
Binance premiumIndex 的 lastFundingRate 是最近一次已结算费率，
不是下一期预测值；本模块绝不将它伪装成预测费率。
"""

from concurrent.futures import ThreadPoolExecutor
import math
import time
from urllib.parse import urlencode
from urllib.request import urlopen
from urllib.error import HTTPError, URLError

from .http_client import request_json
from .cross_source_monitor import compare_cross_source_quotes


SPOT_BASE_URL = "https://api.binance.com"
FUTURES_BASE_URL = "https://fapi.binance.com"
REQUEST_TIMEOUT = 10
DEFAULT_FUNDING_INTERVAL_HOURS = 8


def _get_json(url):
    return request_json(url, timeout=REQUEST_TIMEOUT, opener=urlopen)


def _finite_positive(value):
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number) and number > 0


def _finite_number(value):
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number)


def get_historical_funding_settlement_events(
    symbol,
    *,
    start_time_ms,
    end_time_ms,
    limit=50,
    allow_empty=False,
):
    """下载历史实际资金费事件，并匹配结算前最后一根已收盘现货1m K线。

    每个资金费事件单独请求其前一分钟现货K线，确保 spot_price 的
    close_time 严格早于资金费结算时间，不把结算后的价格泄漏进回测。
    为控制公共API请求量，单次最多下载50个结算事件。
    """
    if not isinstance(symbol, str):
        return {"status": "error", "message": "交易对必须是字符串", "data": []}
    symbol = symbol.strip().upper()
    if not symbol or not symbol.isalnum() or len(symbol) > 30:
        return {"status": "error", "symbol": symbol, "message": "交易对格式无效", "data": []}
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in (start_time_ms, end_time_ms)
    ) or start_time_ms >= end_time_ms or end_time_ms > int(time.time() * 1000):
        return {"status": "error", "symbol": symbol, "message": "历史查询时间范围无效或结束时间位于未来", "data": []}
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        return {"status": "error", "symbol": symbol, "message": "单次结算事件数量必须在1到50之间", "data": []}

    try:
        query = urlencode({
            "symbol": symbol,
            "startTime": start_time_ms,
            "endTime": end_time_ms,
            "limit": limit,
        })
        funding_payload = _get_json(
            f"{FUTURES_BASE_URL}/fapi/v1/fundingRate?{query}"
        )
        if not isinstance(funding_payload, list):
            raise ValueError("历史资金费率数据格式无效")
        if not funding_payload:
            if allow_empty:
                return {
                    "status": "empty",
                    "symbol": symbol,
                    "data": [],
                    "message": "该时间范围没有更多历史资金费事件",
                }
            raise ValueError("历史资金费率数据为空")
        if len(funding_payload) > limit:
            raise ValueError("历史资金费率返回数量超过请求上限")

        validated_funding = []
        previous_time = 0
        for index, item in enumerate(funding_payload):
            if not isinstance(item, dict) or item.get("symbol") != symbol:
                raise ValueError(f"第{index}条资金费率记录格式或交易对无效")
            timestamp = item.get("fundingTime")
            rate = item.get("fundingRate")
            mark_price = item.get("markPrice")
            if (
                isinstance(timestamp, bool)
                or not isinstance(timestamp, int)
                or timestamp <= previous_time
                or timestamp < start_time_ms
                or timestamp > end_time_ms
            ):
                raise ValueError(f"第{index}条资金费结算时间无效、越界或未排序")
            if not _finite_number(rate) or abs(float(rate)) > 0.05:
                raise ValueError(f"第{index}条实际资金费率无效")
            if not _finite_positive(mark_price):
                raise ValueError(f"第{index}条资金费标记价格无效")
            validated_funding.append(
                (timestamp, float(rate), float(mark_price))
            )
            previous_time = timestamp

        # 先验证整批资金费事件的顺序和范围，再请求现货K线，
        # 避免无效批次触发多余公共API请求。
        records = []
        for index, (timestamp, rate, mark_price) in enumerate(validated_funding):
            candle_start = (timestamp // 60_000 - 1) * 60_000
            candle_end = candle_start + 59_999
            spot_query = urlencode({
                "symbol": symbol,
                "interval": "1m",
                "startTime": candle_start,
                "endTime": candle_end,
                "limit": 1,
            })
            candles = _get_json(
                f"{SPOT_BASE_URL}/api/v3/klines?{spot_query}"
            )
            if not isinstance(candles, list) or len(candles) != 1:
                raise ValueError(f"第{index}条资金费事件缺少唯一的结算前现货1m K线")
            candle = candles[0]
            if not isinstance(candle, list) or len(candle) < 7:
                raise ValueError(f"第{index}条结算前现货K线格式无效")
            if (
                isinstance(candle[0], bool)
                or not isinstance(candle[0], int)
                or isinstance(candle[6], bool)
                or not isinstance(candle[6], int)
                or isinstance(candle[4], bool)
            ):
                raise ValueError(f"第{index}条结算前现货K线时间或收盘价类型无效")
            candle_open = candle[0]
            spot_close = float(candle[4])
            candle_close = candle[6]
            if (
                candle_open != candle_start
                or candle_close != candle_end
                or candle_close >= timestamp
                or not _finite_positive(spot_close)
            ):
                raise ValueError(f"第{index}条结算前现货K线时间或收盘价无效")

            records.append({
                "funding_event_id": f"binance:futures:funding:{symbol}:{timestamp}",
                "timestamp_ms": timestamp,
                "funding_rate": rate,
                "mark_price": mark_price,
                "spot_price": spot_close,
                "spot_price_timestamp_ms": candle_close,
                "spot_price_source": "binance_spot_1m_previous_closed_candle",
            })

        return {
            "status": "success",
            "symbol": symbol,
            "count": len(records),
            "data": records,
            "warning": (
                "现货价格使用结算前最后一根已收盘1分钟K线收盘价，"
                "是历史回测代理值，不是交易所资金费结算时的精确现货成交价。"
            ),
        }
    except HTTPError as error:
        message = f"币安公开接口HTTP错误：{error.code}"
    except URLError as error:
        message = f"币安公开接口网络错误：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"历史资金费事件数据无效：{error}"
    except Exception as error:
        message = f"历史资金费事件获取失败：{error}"

    return {"status": "error", "symbol": symbol, "message": message, "data": []}


def get_funding_arbitrage_market_snapshot(symbol):
    """获取单个交易对的现货/永续市场快照和下一次结算时间。

    返回 observed_last_funding_rate（历史已结算费率）和
    predicted_funding_rate=None。预测模型必须独立提供未来费率，
    避免把历史值当成确定的未来收益。
    """
    if not isinstance(symbol, str):
        return {"status": "error", "message": "交易对必须是字符串"}
    symbol = symbol.strip().upper()
    if not symbol or not symbol.isalnum() or len(symbol) > 30:
        return {"status": "error", "message": "交易对格式无效"}

    try:
        query = urlencode({"symbol": symbol})
        spot = _get_json(f"{SPOT_BASE_URL}/api/v3/ticker/price?{query}")
        spot_observed_at_ms = int(time.time() * 1000)
        premium = _get_json(
            f"{FUTURES_BASE_URL}/fapi/v1/premiumIndex?{query}"
        )
        perpetual_observed_at_ms = int(time.time() * 1000)
        funding_info = _get_json(
            f"{FUTURES_BASE_URL}/fapi/v1/fundingInfo"
        )

        if not isinstance(spot, dict) or not isinstance(premium, dict):
            raise ValueError("现货或永续行情响应格式无效")
        if spot.get("symbol") != symbol or premium.get("symbol") != symbol:
            raise ValueError("现货与永续返回的交易对不匹配")

        spot_price = spot.get("price")
        mark_price = premium.get("markPrice")
        index_price = premium.get("indexPrice")
        last_rate = premium.get("lastFundingRate")
        next_funding_time = premium.get("nextFundingTime")
        market_timestamp = premium.get("time")
        if (
            isinstance(market_timestamp, bool)
            or not isinstance(market_timestamp, int)
            or market_timestamp <= 0
        ):
            raise ValueError("永续市场快照时间戳无效")
        now_ms = int(time.time() * 1000)
        if market_timestamp > now_ms + 60_000 or now_ms - market_timestamp > 30_000:
            raise ValueError("永续市场快照已过期或时间戳位于未来")
        if not all(
            _finite_positive(value)
            for value in (spot_price, mark_price, index_price)
        ):
            raise ValueError("现货、标记或指数价格无效")
        cross_source = compare_cross_source_quotes(
            {
                "symbol": symbol,
                "price": float(spot_price),
                "timestamp_ms": spot_observed_at_ms,
            },
            {
                "symbol": symbol,
                "price": float(mark_price),
                "timestamp_ms": market_timestamp,
            },
            max_timestamp_skew_ms=10_000,
        )
        if cross_source["status"] != "success":
            raise ValueError("现货与永续行情跨来源时间差超限")
        if not _finite_number(last_rate) or abs(float(last_rate)) > 0.05:
            raise ValueError("最近一次已结算资金费率无效")
        if (
            isinstance(next_funding_time, bool)
            or not isinstance(next_funding_time, int)
            or next_funding_time <= 0
        ):
            raise ValueError("下一次资金费结算时间无效")
        if not isinstance(funding_info, list):
            raise ValueError("资金费率规则接口响应格式无效")

        interval_hours = DEFAULT_FUNDING_INTERVAL_HOURS
        interval_source = "binance_default_8h"
        for item in funding_info:
            if not isinstance(item, dict):
                continue
            if item.get("symbol") == symbol:
                raw_interval = item.get("fundingIntervalHours")
                if (
                    isinstance(raw_interval, bool)
                    or not isinstance(raw_interval, (int, float))
                    or not math.isfinite(float(raw_interval))
                    or not 0 < float(raw_interval) <= 24
                ):
                    raise ValueError("交易对调整后的资金费结算间隔无效")
                interval_hours = float(raw_interval)
                interval_source = "binance_funding_info"
                break

        if next_funding_time <= now_ms:
            raise ValueError("下一次资金费结算时间已过")

        spot_price = float(spot_price)
        mark_price = float(mark_price)
        index_price = float(index_price)
        basis_rate = (mark_price - spot_price) / spot_price

        return {
            "status": "success",
            "symbol": symbol,
            "timestamp_ms": market_timestamp,
            "spot_request_timestamp_ms": now_ms,
            "spot_observed_at_ms": spot_observed_at_ms,
            "perpetual_observed_at_ms": perpetual_observed_at_ms,
            "source_timestamp_skew_ms": cross_source["source_timestamp_skew_ms"],
            "basis_alerts": cross_source["alerts"],
            "spot_price": spot_price,
            "perpetual_mark_price": mark_price,
            "perpetual_index_price": index_price,
            "spot_perpetual_basis_rate": basis_rate,
            "observed_last_funding_rate": float(last_rate),
            "predicted_funding_rate": None,
            "next_funding_time_ms": next_funding_time,
            "funding_interval_hours": interval_hours,
            "funding_interval_source": interval_source,
            "forecast_required": True,
            "warning": (
                "最近一次资金费率仅是历史已结算数据，不是下一期预测；"
                "必须接入独立预测值后才能评估套利收益。"
            ),
        }
    except HTTPError as error:
        message = f"币安公开接口HTTP错误：{error.code}"
    except URLError as error:
        message = f"币安公开接口网络错误：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"资金费率套利行情数据无效：{error}"
    except Exception as error:
        message = f"资金费率套利行情获取失败：{error}"

    return {
        "status": "error",
        "symbol": symbol,
        "message": message,
    }

def get_historical_funding_settlement_events_paginated(
    symbol,
    *,
    start_time_ms,
    end_time_ms,
    page_size=50,
    max_events=100,
):
    """分页读取历史资金费结算事件；任何中途数据错误都不返回不完整成功集。"""
    if (
        isinstance(start_time_ms, bool)
        or not isinstance(start_time_ms, int)
        or start_time_ms <= 0
        or isinstance(end_time_ms, bool)
        or not isinstance(end_time_ms, int)
        or end_time_ms <= start_time_ms
    ):
        return {"status": "error", "symbol": symbol, "message": "历史资金费率分页时间范围无效"}
    if (
        isinstance(page_size, bool)
        or not isinstance(page_size, int)
        or not 1 <= page_size <= 50
    ):
        return {"status": "error", "symbol": symbol, "message": "历史资金费率分页大小必须为1至50"}
    if (
        isinstance(max_events, bool)
        or not isinstance(max_events, int)
        or not page_size <= max_events <= 200
    ):
        return {"status": "error", "symbol": symbol, "message": "历史资金费率最大事件数必须不小于分页大小且不超过200"}

    normalized_symbol = symbol.strip().upper() if isinstance(symbol, str) else symbol
    cursor = start_time_ms
    events = []
    while cursor < end_time_ms and len(events) < max_events:
        page_limit = min(page_size, max_events - len(events))
        page = get_historical_funding_settlement_events(
            normalized_symbol,
            start_time_ms=cursor,
            end_time_ms=end_time_ms,
            limit=page_limit,
            allow_empty=True,
        )
        if not isinstance(page, dict):
            return {"status": "error", "symbol": normalized_symbol, "message": "历史资金费率分页响应格式无效"}
        if page.get("status") == "empty":
            break
        if page.get("status") != "success" or not isinstance(page.get("data"), list):
            return {
                "status": "error",
                "symbol": normalized_symbol,
                "message": page.get("message", "历史资金费率分页获取失败"),
                "data": [],
            }
        batch = page["data"]
        if not batch:
            break
        if len(batch) > page_limit:
            return {
                "status": "error",
                "symbol": normalized_symbol,
                "message": "历史资金费率分页响应超过请求数量上限",
                "data": [],
            }
        previous = cursor - 1
        for index, event in enumerate(batch):
            timestamp = event.get("timestamp_ms") if isinstance(event, dict) else None
            if (
                isinstance(timestamp, bool)
                or not isinstance(timestamp, int)
                or timestamp <= previous
                or timestamp < cursor
                or timestamp > end_time_ms
            ):
                return {
                    "status": "error",
                    "symbol": normalized_symbol,
                    "message": f"第{index}条分页资金费事件时间无效、重复或越界",
                    "data": [],
                }
            previous = timestamp
        events.extend(batch)
        if len(batch) < page_limit:
            break
        next_cursor = batch[-1]["timestamp_ms"] + 1
        if next_cursor <= cursor:
            return {
                "status": "error",
                "symbol": normalized_symbol,
                "message": "历史资金费率分页游标未向前推进",
                "data": [],
            }
        cursor = next_cursor

    has_more = cursor < end_time_ms and len(events) >= max_events
    return {
        "status": "partial" if has_more else "success",
        "symbol": normalized_symbol,
        "data": events,
        "downloaded_events": len(events),
        "next_start_time_ms": cursor if has_more else None,
        "has_more": has_more,
        "warning": (
            "达到本次最大事件数上限；请从 next_start_time_ms 继续下载。"
            if has_more else None
        ),
    }


def get_funding_arbitrage_order_book(symbol, *, market_type, limit=100):
    """获取现货或U本位永续公开深度；timestamp_ms是本机接收时间。"""
    if not isinstance(symbol, str):
        return {"status": "error", "message": "交易对必须是字符串"}
    normalized_symbol = symbol.strip().upper()
    if (
        not normalized_symbol
        or not normalized_symbol.isalnum()
        or len(normalized_symbol) > 30
    ):
        return {"status": "error", "symbol": normalized_symbol, "message": "交易对格式无效"}
    if market_type not in {"spot", "perpetual"}:
        return {"status": "error", "symbol": normalized_symbol, "message": "市场类型必须为spot或perpetual"}
    if isinstance(limit, bool) or not isinstance(limit, int) or limit not in {
        5, 10, 20, 50, 100, 500, 1000
    }:
        return {"status": "error", "symbol": normalized_symbol, "message": "订单簿档位数量无效"}

    base_url = SPOT_BASE_URL if market_type == "spot" else FUTURES_BASE_URL
    endpoint = "/api/v3/depth" if market_type == "spot" else "/fapi/v1/depth"
    query = urlencode({"symbol": normalized_symbol, "limit": limit})
    try:
        payload = _get_json(f"{base_url}{endpoint}?{query}")
        if not isinstance(payload, dict):
            raise ValueError("订单簿响应格式无效")
        update_id = payload.get("lastUpdateId")
        if (
            isinstance(update_id, bool)
            or not isinstance(update_id, int)
            or update_id < 0
        ):
            raise ValueError("订单簿更新编号无效")
        parsed_sides = {}
        for side in ("bids", "asks"):
            levels = payload.get(side)
            if not isinstance(levels, list) or not levels or len(levels) > limit:
                raise ValueError(f"{side}深度为空或数量越界")
            parsed = []
            previous_price = None
            for index, level in enumerate(levels):
                if not isinstance(level, (list, tuple)) or len(level) != 2:
                    raise ValueError(f"{side}第{index}档格式无效")
                price, quantity = level
                if not _finite_positive(price) or not _finite_positive(quantity):
                    raise ValueError(f"{side}第{index}档价格或数量无效")
                price_value = float(price)
                if previous_price is not None:
                    if side == "bids" and price_value >= previous_price:
                        raise ValueError("买盘价格排序无效")
                    if side == "asks" and price_value <= previous_price:
                        raise ValueError("卖盘价格排序无效")
                parsed.append([str(price), str(quantity)])
                previous_price = price_value
            parsed_sides[side] = parsed
        if float(parsed_sides["bids"][0][0]) >= float(parsed_sides["asks"][0][0]):
            raise ValueError("订单簿交叉或锁定")
        received_at_ms = int(time.time() * 1000)
        return {
            "status": "success",
            "symbol": normalized_symbol,
            "market_type": market_type,
            "last_update_id": update_id,
            "timestamp_ms": received_at_ms,
            "timestamp_semantics": "local_receive_time_not_exchange_event_time",
            "bids": parsed_sides["bids"],
            "asks": parsed_sides["asks"],
            "source": "binance_public_order_book_depth",
        }
    except HTTPError as error:
        message = f"币安公开接口HTTP错误：{error.code}"
    except URLError as error:
        message = f"币安公开接口网络错误：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"订单簿数据处理失败：{error}"
    except Exception as error:
        message = f"订单簿公开接口未知错误：{error}"
    return {
        "status": "error",
        "symbol": normalized_symbol,
        "market_type": market_type,
        "message": message,
    }


def get_funding_arbitrage_order_books(
    symbol,
    *,
    limit=100,
    max_receive_skew_ms=1500,
):
    """并行获取现货/永续深度；任一失败或接收时间偏差过大即整体失败。"""
    if (
        isinstance(max_receive_skew_ms, bool)
        or not isinstance(max_receive_skew_ms, int)
        or not 0 <= max_receive_skew_ms <= 10_000
    ):
        return {"status": "error", "message": "双腿盘口接收时间偏差上限无效"}
    with ThreadPoolExecutor(max_workers=2) as executor:
        spot_future = executor.submit(
            get_funding_arbitrage_order_book,
            symbol,
            market_type="spot",
            limit=limit,
        )
        perpetual_future = executor.submit(
            get_funding_arbitrage_order_book,
            symbol,
            market_type="perpetual",
            limit=limit,
        )
        try:
            spot = spot_future.result(timeout=REQUEST_TIMEOUT + 2)
            perpetual = perpetual_future.result(timeout=REQUEST_TIMEOUT + 2)
        except Exception as error:
            return {
                "status": "error",
                "symbol": symbol.strip().upper() if isinstance(symbol, str) else None,
                "message": f"双腿订单簿并行获取失败：{error}",
            }
    normalized_symbol = symbol.strip().upper() if isinstance(symbol, str) else None
    if spot.get("status") != "success" or perpetual.get("status") != "success":
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "message": "现货或永续订单簿获取失败，拒绝使用不完整双腿快照",
            "spot": spot,
            "perpetual": perpetual,
        }
    if spot.get("symbol") != normalized_symbol or perpetual.get("symbol") != normalized_symbol:
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "message": "双腿订单簿交易对不一致",
            "spot": spot,
            "perpetual": perpetual,
        }
    spot_time = spot.get("timestamp_ms")
    perpetual_time = perpetual.get("timestamp_ms")
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in (spot_time, perpetual_time)
    ):
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "message": "双腿订单簿接收时间戳无效",
        }
    skew = abs(spot_time - perpetual_time)
    if skew > max_receive_skew_ms:
        return {
            "status": "error",
            "symbol": normalized_symbol,
            "receive_skew_ms": skew,
            "message": "现货与永续订单簿接收时间偏差超过上限",
            "spot": spot,
            "perpetual": perpetual,
        }
    return {
        "status": "success",
        "symbol": normalized_symbol,
        "spot": spot,
        "perpetual": perpetual,
        "receive_skew_ms": skew,
        "max_receive_skew_ms": max_receive_skew_ms,
        "warning": "时间戳为本机接收时间；两条腿并行请求仍不保证撮合时订单簿不变。",
    }


def get_funding_arbitrage_risk_market_snapshot(symbol):
    """只取风险退出所需的现货价和永续标记价，不依赖资金费规则接口。"""
    if not isinstance(symbol, str):
        return {"status": "error", "message": "交易对必须是字符串"}
    symbol = symbol.strip().upper()
    if not symbol or not symbol.isalnum() or len(symbol) > 30:
        return {"status": "error", "message": "交易对格式无效"}

    try:
        query = urlencode({"symbol": symbol})
        spot = _get_json(f"{SPOT_BASE_URL}/api/v3/ticker/price?{query}")
        spot_observed_at_ms = int(time.time() * 1000)
        premium = _get_json(
            f"{FUTURES_BASE_URL}/fapi/v1/premiumIndex?{query}"
        )
        perpetual_observed_at_ms = int(time.time() * 1000)
        if not isinstance(spot, dict) or not isinstance(premium, dict):
            raise ValueError("现货或永续风险行情响应格式无效")
        if spot.get("symbol") != symbol or premium.get("symbol") != symbol:
            raise ValueError("现货与永续风险行情交易对不匹配")
        spot_price = spot.get("price")
        mark_price = premium.get("markPrice")
        market_timestamp = premium.get("time")
        if not _finite_positive(spot_price) or not _finite_positive(mark_price):
            raise ValueError("现货或永续标记价格无效")
        if (
            isinstance(market_timestamp, bool)
            or not isinstance(market_timestamp, int)
            or market_timestamp <= 0
        ):
            raise ValueError("永续风险行情时间戳无效")
        now_ms = int(time.time() * 1000)
        if market_timestamp > now_ms + 60_000 or now_ms - market_timestamp > 30_000:
            raise ValueError("永续风险行情已过期或时间戳位于未来")
        cross_source = compare_cross_source_quotes(
            {
                "symbol": symbol,
                "price": float(spot_price),
                "timestamp_ms": spot_observed_at_ms,
            },
            {
                "symbol": symbol,
                "price": float(mark_price),
                "timestamp_ms": market_timestamp,
            },
            max_timestamp_skew_ms=10_000,
        )
        if cross_source["status"] != "success":
            raise ValueError("现货与永续风险行情跨来源时间差超限")
        return {
            "status": "success",
            "symbol": symbol,
            "timestamp_ms": market_timestamp,
            "spot_observed_at_ms": spot_observed_at_ms,
            "perpetual_observed_at_ms": perpetual_observed_at_ms,
            "spot_price": float(spot_price),
            "perpetual_mark_price": float(mark_price),
            "source_timestamp_skew_ms": cross_source["source_timestamp_skew_ms"],
            "warning": "风险快照仅依赖公开现货价和永续标记价；仍需新鲜行情，不能替代真实保证金或清算接口。",
        }
    except HTTPError as error:
        message = f"币安公开风险行情HTTP错误：{error.code}"
    except URLError as error:
        message = f"币安公开风险行情网络错误：{error.reason}"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = f"资金费率套利风险行情无效：{error}"
    except Exception as error:
        message = f"资金费率套利风险行情获取失败：{error}"
    return {
        "status": "error",
        "symbol": symbol,
        "message": message,
    }
