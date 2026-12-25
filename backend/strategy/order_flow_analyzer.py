"""Aggressor-side order-flow diagnostics from normalized public aggTrades.

This is a research descriptor, not a predictive or executable trading signal.
"""
import math
from decimal import Decimal, InvalidOperation, localcontext


def _positive_decimal(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field}无效")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field}无效") from None
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{field}必须是有限正数")
    return number


def analyze_aggressive_order_flow(events, *, symbol=None, price_change_pct=None,
                                  imbalance_threshold=0.20):
    """Compute buyer/seller aggressor notional imbalance from normalized aggTrades.

    Binance buyer_is_maker=True means the buyer was passive and the seller
    was the aggressor. The optional price change is post-hoc context only.
    """
    if not isinstance(events, list) or not 2 <= len(events) <= 10_000:
        return {"status": "error", "reason": "events必须包含2到10000条记录"}
    if symbol is not None and (not isinstance(symbol, str) or not symbol.strip().isalnum()):
        return {"status": "error", "reason": "symbol无效"}
    if (isinstance(imbalance_threshold, bool)
            or not isinstance(imbalance_threshold, (int, float))):
        return {"status": "error", "reason": "imbalance_threshold必须在0.05到0.9之间"}
    try:
        threshold_value = float(imbalance_threshold)
    except (TypeError, ValueError, OverflowError):
        return {"status": "error", "reason": "imbalance_threshold必须在0.05到0.9之间"}
    if not math.isfinite(threshold_value) or not 0.05 <= threshold_value <= 0.9:
        return {"status": "error", "reason": "imbalance_threshold必须在0.05到0.9之间"}
    if price_change_pct is not None:
        if isinstance(price_change_pct, bool) or not isinstance(price_change_pct, (int, float)):
            return {"status": "error", "reason": "price_change_pct无效"}
        try:
            price_change_value = float(price_change_pct)
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "reason": "price_change_pct无效"}
        if not math.isfinite(price_change_value) or not -100 <= price_change_value <= 100:
            return {"status": "error", "reason": "price_change_pct无效"}
        price_change_pct = price_change_value
    normalized_symbol = symbol.strip().upper() if symbol is not None else None
    previous_id = previous_timestamp = None
    observed_symbol = None
    buy_notional = Decimal("0")
    sell_notional = Decimal("0")
    try:
        with localcontext() as context:
            context.prec = 50
            for index, event in enumerate(events):
                if not isinstance(event, dict):
                    raise ValueError(f"第{index + 1}条成交记录格式无效")
                event_symbol = event.get("symbol")
                trade_id = event.get("trade_id")
                timestamp = event.get("timestamp_ms")
                buyer_is_maker = event.get("buyer_is_maker")
                if (not isinstance(event_symbol, str) or not event_symbol.strip().isalnum()
                        or (normalized_symbol is not None and event_symbol.strip().upper() != normalized_symbol)
                        or isinstance(trade_id, bool) or not isinstance(trade_id, int) or trade_id < 0
                        or isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0
                        or not isinstance(buyer_is_maker, bool)):
                    raise ValueError(f"第{index + 1}条成交记录字段无效或交易对不一致")
                current_symbol = event_symbol.strip().upper()
                if observed_symbol is None:
                    observed_symbol = current_symbol
                elif current_symbol != observed_symbol:
                    raise ValueError("订单流分析不能混合多个交易对")
                if previous_id is not None and trade_id <= previous_id:
                    raise ValueError("成交ID必须严格递增且不能重复")
                if previous_timestamp is not None and timestamp < previous_timestamp:
                    raise ValueError("成交时间不能倒退")
                price = _positive_decimal(event.get("price"), f"第{index + 1}条price")
                quantity = _positive_decimal(event.get("quantity"), f"第{index + 1}条quantity")
                notional = price * quantity
                if not notional.is_finite() or notional <= 0:
                    raise ValueError("成交名义金额无效或溢出")
                if buyer_is_maker:
                    sell_notional += notional
                else:
                    buy_notional += notional
                previous_id = trade_id
                previous_timestamp = timestamp
            total = buy_notional + sell_notional
            if not total.is_finite() or total <= 0:
                raise ValueError("总成交名义金额无效")
            imbalance = (buy_notional - sell_notional) / total
            buy_share = buy_notional / total
            sell_share = sell_notional / total
            values = tuple(float(value) for value in (
                buy_notional, sell_notional, total, imbalance, buy_share, sell_share,
            ))
            if not all(math.isfinite(value) for value in values):
                raise ValueError("成交金额超出可报告数值范围")
    except (ArithmeticError, InvalidOperation, ValueError) as error:
        return {"status": "error", "reason": str(error)}
    buy_value, sell_value, total_value, imbalance_value, buy_share_value, sell_share_value = values
    threshold = threshold_value
    if imbalance_value >= threshold:
        pressure = "aggressive_buy_pressure"
    elif imbalance_value <= -threshold:
        pressure = "aggressive_sell_pressure"
    else:
        pressure = "balanced_flow"
    absorption = "not_evaluated"
    if price_change_pct is not None and pressure == "aggressive_buy_pressure" and price_change_pct <= 0:
        absorption = "buy_pressure_absorbed_or_supply_overhang"
    elif price_change_pct is not None and pressure == "aggressive_sell_pressure" and price_change_pct >= 0:
        absorption = "sell_pressure_absorbed_or_bid_support"
    return {
        "status": "success", "symbol": normalized_symbol or observed_symbol,
        "trade_event_count": len(events), "buy_aggressor_notional": buy_value,
        "sell_aggressor_notional": sell_value, "total_notional": total_value,
        "buy_aggressor_share": buy_share_value, "sell_aggressor_share": sell_share_value,
        "signed_notional_imbalance": imbalance_value,
        "pressure": pressure, "post_hoc_absorption_context": absorption,
        "price_change_pct": price_change_pct,
        "rpi_volume_separation_available": False,
        "lookahead_safe": price_change_pct is None,
        "executable_signal": False, "deployment_authorized": False,
        "warning": ("该指标仅根据公开aggTrade中买卖主动方名义金额计算；buyer_is_maker=true表示卖方主动成交。"
            "公开aggTrade可能包含RPI成交，不能区分隐藏流动性，也不是完整订单簿或自身订单回报。"
            "若提供price_change_pct，它只用于事后吸收/供需背景标记，不得作为入场时可用特征。"),
    }
