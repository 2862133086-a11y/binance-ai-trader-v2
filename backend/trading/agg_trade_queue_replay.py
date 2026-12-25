"""逐笔聚合成交数据校验与限价队列历史回放（研究/模拟专用）。

输入必须来自公开 aggTrade 事件；发现成交 ID 或事件时间缺口时失败关闭。
本模块不连接账户、不发送订单，也不声称重建交易所真实队列优先级。
"""
from decimal import Decimal, InvalidOperation


def _decimal(value, name, *, positive=True):
    if isinstance(value, bool):
        raise ValueError(f"{name}无效")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{name}无效") from None
    if not result.is_finite() or (positive and result <= 0) or (not positive and result < 0):
        raise ValueError(f"{name}必须是有限的{'正数' if positive else '非负数'}")
    return result


def normalize_agg_trade(event):
    """校验并标准化 Binance aggTrade 事件。"""
    if not isinstance(event, dict):
        raise ValueError("aggTrade事件必须是对象")
    symbol = event.get("s")
    if not isinstance(symbol, str) or not symbol.strip() or not symbol.isalnum():
        raise ValueError("交易对无效")
    trade_id = event.get("a")
    timestamp = event.get("T")
    if isinstance(trade_id, bool) or not isinstance(trade_id, int) or trade_id < 0:
        raise ValueError("聚合成交ID无效")
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
        raise ValueError("成交时间戳无效")
    maker = event.get("m")
    if not isinstance(maker, bool):
        raise ValueError("买方是否为Maker标记无效")
    return {
        "symbol": symbol.upper(),
        "trade_id": trade_id,
        "timestamp_ms": timestamp,
        "price": _decimal(event.get("p"), "成交价格"),
        "quantity": _decimal(event.get("q"), "成交数量"),
        "buyer_is_maker": maker,
        "source": "binance_public_aggTrade",
    }


def validate_agg_trade_batch(events, *, expected_symbol=None):
    """按成交ID/事件时间校验批次；完全重复事件去重，冲突或缺口拒绝整批。"""
    if not isinstance(events, (list, tuple)) or not events:
        raise ValueError("逐笔成交批次不能为空")
    normalized = []
    seen = {}
    previous_id = None
    previous_time = None
    symbol = expected_symbol.upper() if isinstance(expected_symbol, str) else None
    for raw in events:
        item = normalize_agg_trade(raw)
        if symbol is None:
            symbol = item["symbol"]
        if item["symbol"] != symbol:
            raise ValueError("逐笔成交批次包含多个交易对")
        trade_id = item["trade_id"]
        if trade_id in seen:
            if seen[trade_id] != item:
                raise ValueError("相同成交ID对应不同内容")
            if previous_id is not None and trade_id != previous_id:
                raise ValueError("相同成交ID重复出现在非相邻位置")
            continue
        if previous_id is not None and trade_id < previous_id:
            raise ValueError("聚合成交ID倒退，拒绝回放")
        if previous_time is not None and item["timestamp_ms"] < previous_time:
            raise ValueError("成交事件时间倒退，拒绝回放")
        seen[trade_id] = item
        normalized.append(item)
        previous_id = trade_id
        previous_time = item["timestamp_ms"]
    if not normalized:
        raise ValueError("去重后没有可回放成交")
    return normalized


def replay_limit_queue_from_agg_trades(
    events, *, symbol, side, limit_price, order_quantity, queue_ahead_quantity
):
    """用真实历史主动成交量消耗指定价位的假设队列，输出纸面成交估算。"""
    if side not in {"BUY", "SELL"}:
        raise ValueError("限价单方向必须为BUY或SELL")
    target_symbol = symbol.upper() if isinstance(symbol, str) else ""
    if not target_symbol or not target_symbol.isalnum():
        raise ValueError("交易对无效")
    price = _decimal(limit_price, "限价")
    quantity = _decimal(order_quantity, "委托数量")
    queue_ahead = _decimal(queue_ahead_quantity, "前置队列数量", positive=False)
    batch = validate_agg_trade_batch(events, expected_symbol=target_symbol)
    remaining_queue = queue_ahead
    remaining_order = quantity
    filled = Decimal("0")
    matched_volume = Decimal("0")
    matched_events = 0
    id_gaps = [
        [left["trade_id"], right["trade_id"]]
        for left, right in zip(batch, batch[1:])
        if right["trade_id"] > left["trade_id"] + 1
    ]
    for trade in batch:
        if trade["price"] != price:
            continue
        # m=true 表示买方为Maker，主动卖单打到买盘；反之主动买单打到卖盘。
        consumes_passive_buy = trade["buyer_is_maker"]
        consumes_order = consumes_passive_buy if side == "BUY" else not consumes_passive_buy
        if not consumes_order:
            continue
        matched_volume += trade["quantity"]
        matched_events += 1
        queue_consumed = min(remaining_queue, trade["quantity"])
        remaining_queue -= queue_consumed
        available = trade["quantity"] - queue_consumed
        fill = min(remaining_order, available)
        filled += fill
        remaining_order -= fill
        if remaining_order == 0:
            break
    return {
        "status": "filled" if remaining_order == 0 else "partial" if filled > 0 else "no_fill",
        "mode": "historical_agg_trade_queue_replay",
        "symbol": target_symbol,
        "side": side,
        "limit_price": str(price),
        "order_quantity": str(quantity),
        "initial_queue_ahead_quantity": str(queue_ahead),
        "remaining_queue_ahead_quantity": str(remaining_queue),
        "matched_aggressive_trade_volume": str(matched_volume),
        "matched_trade_events": matched_events,
        "filled_quantity": str(filled),
        "remaining_quantity": str(remaining_order),
        "fill_ratio": float(filled / quantity),
        "first_trade_id": batch[0]["trade_id"],
        "last_trade_id": batch[-1]["trade_id"],
        "first_trade_time_ms": batch[0]["timestamp_ms"],
        "last_trade_time_ms": batch[-1]["timestamp_ms"],
        "id_gap_count": len(id_gaps),
        "id_gap_ranges": id_gaps[:100],
        "id_sequence_contiguous": not id_gaps,
        "source": "binance_public_aggTrade",
        "warning": (
            "成交量来自历史公开聚合成交；前置队列数量仍是研究假设，未包含同价位排队优先级变化、"
            "隐藏流动性、RPI订单聚合和订单撤改单历史，不代表普通订单簿可见主动流量或真实可成交保证。"
            + ("；观测到聚合成交ID跳号，可能存在未覆盖事件，成交量估算需谨慎。" if id_gaps else "")
        ),
    }
