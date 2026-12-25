"""币安 USDT 永续公开 aggTrade 历史成交分页读取器。"""
from urllib.parse import urlencode
from urllib.request import urlopen

from backend.trading.agg_trade_queue_replay import validate_agg_trade_batch
from .http_client import request_json

BASE_URL = "https://fapi.binance.com"
REQUEST_TIMEOUT = 10


def fetch_agg_trade_history(
    symbol="BTCUSDT", *, from_id=None, limit=1000, max_pages=1,
    request=None,
):
    """按成交ID有界分页读取公开聚合成交；任何页缺口均拒绝返回部分成功。"""
    if not isinstance(symbol, str) or not symbol.strip().isalnum() or len(symbol.strip()) > 30:
        raise ValueError("交易对名称无效")
    symbol = symbol.strip().upper()
    if isinstance(from_id, bool) or (
        from_id is not None and (not isinstance(from_id, int) or from_id < 0)
    ):
        raise ValueError("from_id必须是非负整数或None")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("每页数量必须在1到1000之间")
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= 20:
        raise ValueError("最大分页数必须在1到20之间")
    requester = request or request_json
    all_events = []
    cursor = from_id
    pages = 0
    for _ in range(max_pages):
        params = {"symbol": symbol, "limit": limit}
        if cursor is not None:
            params["fromId"] = cursor
        url = f"{BASE_URL}/fapi/v1/aggTrades?{urlencode(params)}"
        payload = requester(
            url, timeout=REQUEST_TIMEOUT, opener=urlopen, weight=20,
        )
        if not isinstance(payload, list) or len(payload) > limit:
            raise ValueError("aggTrade接口返回批次格式或数量无效")
        if not payload:
            break
        page = validate_agg_trade_batch(payload, expected_symbol=symbol)
        if cursor is not None and page[0]["trade_id"] < cursor:
            raise ValueError("aggTrade接口返回成交ID早于分页游标")
        if all_events and page[0]["trade_id"] < all_events[-1]["trade_id"]:
            raise ValueError("aggTrade跨页成交ID倒退")
        if all_events and page[0]["trade_id"] == all_events[-1]["trade_id"]:
            if page[0] != all_events[-1]:
                raise ValueError("aggTrade跨页重复成交内容冲突")
            page = page[1:]
        all_events.extend(page)
        pages += 1
        if len(payload) < limit:
            break
        cursor = payload[-1].get("a") + 1
    if not all_events:
        return {
            "status": "empty", "symbol": symbol, "events": [],
            "pages": pages, "next_from_id": cursor,
            "source": "binance_public_aggTrade",
            "id_gap_count": 0,
            "id_sequence_contiguous": True,
            "history_lookback_limit_hours": 48,
        }
    # 跨页再次统一校验，确保没有因分页边界漏检。
    validated = validate_agg_trade_batch(
        [
            {
                "s": item["symbol"], "a": item["trade_id"],
                "T": item["timestamp_ms"], "p": str(item["price"]),
                "q": str(item["quantity"]), "m": item["buyer_is_maker"],
            }
            for item in all_events
        ],
        expected_symbol=symbol,
    )
    last_id = validated[-1]["trade_id"]
    return {
        "status": "success" if len(all_events) < limit * max_pages else "partial",
        "symbol": symbol,
        "events": validated,
        "count": len(validated),
        "pages": pages,
        "first_trade_id": validated[0]["trade_id"],
        "last_trade_id": last_id,
        "next_from_id": last_id + 1,
        "source": "binance_public_aggTrade",
        "complete": len(all_events) < limit * max_pages,
        "id_gap_count": sum(
            right["trade_id"] > left["trade_id"] + 1
            for left, right in zip(validated, validated[1:])
        ),
        "id_sequence_contiguous": all(
            right["trade_id"] == left["trade_id"] + 1
            for left, right in zip(validated, validated[1:])
        ),
        "history_lookback_limit_hours": 48,
    }
