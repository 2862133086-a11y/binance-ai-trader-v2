"""资金费率套利双腿订单簿深度撮合模拟器。

只对传入的只读订单簿快照进行确定性模拟，不发送真实订单。
"""
import math


def _finite_positive(value):
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number) and number > 0


def _validate_levels(levels, *, side, max_levels):
    if not isinstance(levels, list) or not levels:
        raise ValueError("订单簿深度为空或格式无效")
    if len(levels) > 5000:
        raise ValueError("订单簿深度条目过多")
    parsed = []
    previous_price = None
    for index, level in enumerate(levels):
        if not isinstance(level, (list, tuple)) or len(level) != 2:
            raise ValueError(f"订单簿第{index}档格式无效")
        price, quantity = level
        if not _finite_positive(price) or not _finite_positive(quantity):
            raise ValueError(f"订单簿第{index}档价格或数量无效")
        price = float(price)
        quantity = float(quantity)
        if previous_price is not None:
            if side == "bid" and price >= previous_price:
                raise ValueError("买盘价格必须严格递减")
            if side == "ask" and price <= previous_price:
                raise ValueError("卖盘价格必须严格递增")
        parsed.append((price, quantity))
        previous_price = price
    return parsed[:max_levels]


def simulate_market_order(
    order_book,
    *,
    side,
    notional_usdt,
    now_ms,
    max_age_ms=1500,
    max_slippage_bps=25.0,
    max_levels=100,
    arrival_latency_ms=0,
    latency_slippage_bps_per_100ms=0.0,
    pre_arrival_depth_consumption_fraction=0.0,
):
    """按最优对手价逐档吃单，返回模拟成交比例、VWAP和剩余敞口。"""
    if side not in {"BUY", "SELL"}:
        return {"status": "rejected", "reason": "订单方向必须为BUY或SELL"}
    if not _finite_positive(notional_usdt):
        return {"status": "rejected", "reason": "目标名义金额必须为有限正数"}
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        return {"status": "rejected", "reason": "当前时间戳无效"}
    if isinstance(max_age_ms, bool) or not isinstance(max_age_ms, int) or max_age_ms < 0:
        return {"status": "rejected", "reason": "订单簿最大年龄无效"}
    if (
        isinstance(max_levels, bool)
        or not isinstance(max_levels, int)
        or not 1 <= max_levels <= 100
    ):
        return {"status": "rejected", "reason": "最大撮合档数必须在1到100之间"}
    try:
        slippage_cap = float(max_slippage_bps)
    except (TypeError, ValueError, OverflowError):
        slippage_cap = math.nan
    if (
        isinstance(max_slippage_bps, bool)
        or not isinstance(max_slippage_bps, (int, float))
        or not math.isfinite(slippage_cap)
        or not 0 <= slippage_cap <= 500
    ):
        return {"status": "rejected", "reason": "最大允许滑点必须在0到500基点之间"}
    if (
        isinstance(arrival_latency_ms, bool)
        or not isinstance(arrival_latency_ms, int)
        or not 0 <= arrival_latency_ms <= 30_000
    ):
        return {"status": "rejected", "reason": "模拟订单到达延迟必须在0到30000毫秒之间"}
    try:
        latency_rate = float(latency_slippage_bps_per_100ms)
        depth_consumption = float(pre_arrival_depth_consumption_fraction)
    except (TypeError, ValueError, OverflowError):
        return {"status": "rejected", "reason": "延迟冲击或到达前深度消耗参数无效"}
    if (
        isinstance(latency_slippage_bps_per_100ms, bool)
        or not isinstance(latency_slippage_bps_per_100ms, (int, float))
        or not math.isfinite(latency_rate)
        or not 0 <= latency_rate <= 1000
    ):
        return {"status": "rejected", "reason": "延迟滑点速率必须在0到1000基点/100毫秒之间"}
    if (
        isinstance(pre_arrival_depth_consumption_fraction, bool)
        or not isinstance(pre_arrival_depth_consumption_fraction, (int, float))
        or not math.isfinite(depth_consumption)
        or not 0 <= depth_consumption <= 0.99
    ):
        return {"status": "rejected", "reason": "到达前深度消耗比例必须在0到0.99之间"}
    if not isinstance(order_book, dict):
        return {"status": "rejected", "reason": "订单簿快照格式无效"}

    timestamp = order_book.get("timestamp_ms")
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
        return {"status": "rejected", "reason": "订单簿时间戳无效"}
    age = now_ms - timestamp
    if age < 0:
        return {"status": "rejected", "reason": "订单簿时间戳位于未来"}
    effective_age = age + arrival_latency_ms
    if effective_age > max_age_ms:
        return {"status": "rejected", "reason": "计入订单到达延迟后订单簿数据已过期"}

    try:
        bids = _validate_levels(order_book.get("bids"), side="bid", max_levels=max_levels)
        asks = _validate_levels(order_book.get("asks"), side="ask", max_levels=max_levels)
    except ValueError as exc:
        return {"status": "rejected", "reason": str(exc)}
    best_bid = bids[0][0]
    best_ask = asks[0][0]
    if best_bid >= best_ask:
        return {"status": "rejected", "reason": "订单簿交叉或锁定，无法安全模拟"}
    # 分别除2，避免两个极大但有限的报价相加时溢出。
    mid_price = best_bid / 2 + best_ask / 2
    if not math.isfinite(mid_price) or mid_price <= 0:
        return {"status": "rejected", "reason": "订单簿中间价超出可计算范围"}
    spread_bps = (best_ask - best_bid) / mid_price * 10_000
    target_quantity = float(notional_usdt) / mid_price
    if (
        not math.isfinite(spread_bps)
        or not math.isfinite(target_quantity)
        or target_quantity <= 0
    ):
        return {"status": "rejected", "reason": "目标数量或价差超出可计算范围"}
    remaining = target_quantity
    filled_quantity = 0.0
    filled_notional = 0.0
    levels_used = 0
    slippage_limit = float(max_slippage_bps) / 10_000

    executable_levels = asks if side == "BUY" else bids
    latency_impact_fraction = latency_rate * arrival_latency_ms / 1_000_000
    if latency_impact_fraction >= 1:
        return {"status": "rejected", "reason": "延迟冲击假设导致价格非正"}
    for price, displayed_quantity in executable_levels:
        # 延迟冲击只作保守压力假设，不声称预测真实到达时价格。
        effective_price = (
            price * (1 + latency_impact_fraction)
            if side == "BUY"
            else price * (1 - latency_impact_fraction)
        )
        if not math.isfinite(effective_price) or effective_price <= 0:
            return {"status": "rejected", "reason": "延迟调整后的成交价无效"}
        adverse_move = (
            (effective_price / mid_price) - 1
            if side == "BUY"
            else 1 - (effective_price / mid_price)
        )
        if not math.isfinite(adverse_move) or adverse_move > slippage_limit:
            break
        available_quantity = displayed_quantity * (1 - depth_consumption)
        take = min(remaining, available_quantity)
        if take <= 0:
            break
        level_notional = take * effective_price
        next_filled_quantity = filled_quantity + take
        next_filled_notional = filled_notional + level_notional
        if not all(math.isfinite(value) for value in (
            level_notional, next_filled_quantity, next_filled_notional
        )):
            return {"status": "rejected", "reason": "逐档成交金额超出可计算范围"}
        filled_quantity = next_filled_quantity
        filled_notional = next_filled_notional
        remaining -= take
        levels_used += 1
        if remaining <= max(1e-14, target_quantity * 1e-12):
            remaining = 0.0
            break

    average_price = (
        filled_notional / filled_quantity if filled_quantity > 0 else None
    )
    fill_ratio = min(1.0, filled_quantity / target_quantity)
    impact_bps = (
        ((average_price / mid_price) - 1) * 10_000
        if average_price is not None and side == "BUY"
        else ((mid_price - average_price) / mid_price) * 10_000
        if average_price is not None
        else None
    )
    unfilled_notional = remaining * mid_price
    if (
        (average_price is not None and not math.isfinite(average_price))
        or (impact_bps is not None and not math.isfinite(impact_bps))
        or not math.isfinite(unfilled_notional)
    ):
        return {"status": "rejected", "reason": "模拟成交结果超出可计算范围"}
    status = (
        "filled"
        if remaining == 0
        else "partial"
        if filled_quantity > 0
        else "no_fill"
    )
    return {
        "status": status,
        "mode": "order_book_paper_simulation",
        "side": side,
        "book_timestamp_ms": timestamp,
        "book_age_ms": age,
        "effective_book_age_ms": effective_age,
        "arrival_latency_ms": arrival_latency_ms,
        "latency_slippage_bps_per_100ms": latency_rate,
        "latency_adverse_move_bps": latency_impact_fraction * 10_000,
        "pre_arrival_depth_consumption_fraction": depth_consumption,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "mid_price": mid_price,
        "spread_bps": spread_bps,
        "target_notional_usdt": float(notional_usdt),
        "target_quantity": target_quantity,
        "filled_quantity": filled_quantity,
        "filled_notional_usdt": filled_notional,
        "fill_ratio": fill_ratio,
        "average_fill_price": average_price,
        "market_impact_bps": impact_bps,
        "unfilled_quantity": remaining,
        "unfilled_notional_usdt": unfilled_notional,
        "levels_used": levels_used,
        "max_slippage_bps": float(max_slippage_bps),
        "warning": "静态快照压力模拟；延迟冲击与到达前深度消耗是显式假设，不是实测队列/价格路径；不模拟撤单竞态或真实撮合回报。",
    }
