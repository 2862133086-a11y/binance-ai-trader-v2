"""订单簿深度、价差和预估成交滑点分析模块。"""

import math


def _number(value):
    if isinstance(value, bool):
        return None

    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None

    if not math.isfinite(result):
        return None

    return result


def _levels(raw_levels, name):
    if not isinstance(raw_levels, list) or not raw_levels:
        raise ValueError(f"{name}深度列表为空或格式无效")

    levels = []
    seen_prices = set()

    for index, level in enumerate(raw_levels):
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            raise ValueError(f"{name}第{index + 1}档格式无效")

        price = _number(level[0])
        quantity = _number(level[1])

        if price is None or quantity is None or price <= 0 or quantity <= 0:
            raise ValueError(f"{name}第{index + 1}档价格或数量无效")

        if price in seen_prices:
            raise ValueError(f"{name}订单簿存在重复价格档位")

        seen_prices.add(price)
        levels.append((price, quantity))

    return levels


def _estimate_fill(levels, quantity):
    remaining = quantity
    total_value = 0.0

    for price, available in levels:
        filled = min(remaining, available)
        total_value += price * filled
        remaining -= filled

        if remaining <= max(quantity * 1e-12, 1e-12):
            remaining = 0
            break

    if remaining > 0:
        return None

    average_price = total_value / quantity

    if not math.isfinite(average_price) or average_price <= 0:
        return None

    return average_price


def analyze_order_book_imbalance(order_book, depth_band_ratio=0.005):
    """计算中间价附近双边名义深度失衡；仅是盘口快照，不代表主动订单流。"""
    if not isinstance(order_book, dict):
        raise ValueError("订单簿必须是字典")
    band = _number(depth_band_ratio)
    if band is None or not 0 < band <= 0.05:
        raise ValueError("depth_band_ratio必须大于0且不超过5%")

    bids = _levels(order_book.get("bids"), "买盘")
    asks = _levels(order_book.get("asks"), "卖盘")
    bids.sort(key=lambda item: item[0], reverse=True)
    asks.sort(key=lambda item: item[0])
    best_bid, best_ask = bids[0][0], asks[0][0]
    if best_bid >= best_ask:
        raise ValueError("订单簿买卖价格交叉或锁定")

    mid_price = (best_bid + best_ask) / 2
    bid_value = math.fsum(
        price * quantity
        for price, quantity in bids
        if price >= mid_price * (1 - band)
    )
    ask_value = math.fsum(
        price * quantity
        for price, quantity in asks
        if price <= mid_price * (1 + band)
    )
    total = bid_value + ask_value
    if not math.isfinite(total):
        raise ValueError("双边订单簿深度无效")
    if total <= 0:
        return {
            "status": "insufficient_depth",
            "mid_price": mid_price,
            "depth_band_ratio": band,
            "bid_depth_value": 0.0,
            "ask_depth_value": 0.0,
            "depth_imbalance": None,
            "depth_bias": "insufficient_depth",
            "interpretation": "snapshot_depth_only",
        }

    imbalance = (bid_value - ask_value) / total
    if not math.isfinite(imbalance):
        raise ValueError("订单簿深度失衡计算无效")
    bias = (
        "bid_dominant" if imbalance >= 0.1
        else "ask_dominant" if imbalance <= -0.1
        else "balanced"
    )
    return {
        "status": "success",
        "mid_price": mid_price,
        "depth_band_ratio": band,
        "bid_depth_value": bid_value,
        "ask_depth_value": ask_value,
        "depth_imbalance": imbalance,
        "depth_bias": bias,
        "interpretation": "snapshot_depth_only",
    }


def analyze_order_book(
    order_book,
    side,
    quantity,
    is_altcoin=False,
    max_spread_ratio=None,
    max_slippage_ratio=None,
    min_depth_multiple=None,
):
    """评估订单簿是否足以支持指定方向和数量的模拟成交。

    比例使用小数表示，例如0.002代表0.2%。
    深度按中间价上下0.5%的价格带统计。
    """

    if not isinstance(order_book, dict):
        raise ValueError("订单簿必须是字典")

    if side not in ("long", "short"):
        raise ValueError("交易方向必须是long或short")

    if not isinstance(is_altcoin, bool):
        raise ValueError("山寨币标记必须是布尔值")

    quantity = _number(quantity)
    if quantity is None or quantity <= 0:
        raise ValueError("交易数量必须是有限正数")

    bids = _levels(order_book.get("bids"), "买盘")
    asks = _levels(order_book.get("asks"), "卖盘")

    bids.sort(key=lambda item: item[0], reverse=True)
    asks.sort(key=lambda item: item[0])

    best_bid = bids[0][0]
    best_ask = asks[0][0]

    if best_bid >= best_ask:
        raise ValueError("订单簿买卖价格交叉或锁定")

    mid_price = (best_bid + best_ask) / 2
    spread_ratio = (best_ask - best_bid) / mid_price
    imbalance = analyze_order_book_imbalance(order_book)

    if not math.isfinite(spread_ratio) or spread_ratio <= 0:
        raise ValueError("订单簿价差计算无效")

    if max_spread_ratio is None:
        max_spread_ratio = 0.0015 if is_altcoin else 0.002

    if max_slippage_ratio is None:
        max_slippage_ratio = 0.0025 if is_altcoin else 0.005

    if min_depth_multiple is None:
        min_depth_multiple = 20 if is_altcoin else 10

    thresholds = (
        max_spread_ratio,
        max_slippage_ratio,
        min_depth_multiple,
    )

    if not all(_number(value) is not None for value in thresholds):
        raise ValueError("订单簿风控阈值无效")

    max_spread_ratio = float(max_spread_ratio)
    max_slippage_ratio = float(max_slippage_ratio)
    min_depth_multiple = float(min_depth_multiple)

    if (
        max_spread_ratio <= 0
        or max_slippage_ratio <= 0
        or min_depth_multiple < 1
    ):
        raise ValueError("订单簿风控阈值必须大于零，深度倍数至少为1")

    execution_levels = asks if side == "long" else bids
    best_execution_price = best_ask if side == "long" else best_bid

    average_fill_price = _estimate_fill(
        execution_levels,
        quantity,
    )

    if average_fill_price is None:
        return {
            "allowed": False,
            "reason": "订单簿可用深度不足，无法完成预估成交",
            "side": side,
            "quantity": quantity,
            "spread_ratio": spread_ratio,
            "depth_imbalance": imbalance["depth_imbalance"],
            "depth_bias": imbalance["depth_bias"],
            "bid_depth_value": imbalance["bid_depth_value"],
            "ask_depth_value": imbalance["ask_depth_value"],
        }

    if side == "long":
        estimated_slippage_ratio = (
            average_fill_price - best_execution_price
        ) / best_execution_price
        depth_levels = [
            (price, size)
            for price, size in asks
            if price <= mid_price * 1.005
        ]
    else:
        estimated_slippage_ratio = (
            best_execution_price - average_fill_price
        ) / best_execution_price
        depth_levels = [
            (price, size)
            for price, size in bids
            if price >= mid_price * 0.995
        ]

    depth_value = math.fsum(
        price * size
        for price, size in depth_levels
    )
    required_depth_value = (
        quantity * mid_price * min_depth_multiple
    )

    if not all(
        math.isfinite(value)
        for value in (
            estimated_slippage_ratio,
            depth_value,
            required_depth_value,
        )
    ):
        raise ValueError("订单簿深度或滑点计算溢出")

    reasons = []

    if spread_ratio > max_spread_ratio:
        reasons.append("买卖价差超过允许上限")

    if estimated_slippage_ratio > max_slippage_ratio:
        reasons.append("订单簿预估滑点超过允许上限")

    if depth_value < required_depth_value:
        reasons.append("0.5%价格带内订单簿深度不足")

    return {
        "allowed": not reasons,
        "reason": reasons or ["订单簿价差、深度和预估滑点检查通过"],
        "side": side,
        "quantity": quantity,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "mid_price": mid_price,
        "spread_ratio": spread_ratio,
        "estimated_fill_price": average_fill_price,
        "estimated_slippage_ratio": estimated_slippage_ratio,
        "depth_value": depth_value,
        "required_depth_value": required_depth_value,
        "depth_imbalance": imbalance["depth_imbalance"],
        "depth_bias": imbalance["depth_bias"],
        "bid_depth_value": imbalance["bid_depth_value"],
        "ask_depth_value": imbalance["ask_depth_value"],
    }
