"""Research-only execution-impact estimates from a validated public order book.

No execution, account access, or calibrated liquidity grade is produced here.
"""
from __future__ import annotations

import math
import re
import time

from backend.market_data.order_book_history import summarize_order_book

_DEFAULT_NOTIONALS = (100.0, 500.0, 1000.0, 5000.0)
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,26}USDT$")


def _levels(raw, side):
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{side}盘口为空")
    parsed = []
    previous = None
    for level in raw[:100]:
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            raise ValueError(f"{side}盘口档位格式无效")
        price, quantity = float(level[0]), float(level[1])
        if not math.isfinite(price) or not math.isfinite(quantity) or price <= 0 or quantity <= 0:
            raise ValueError(f"{side}盘口价格或数量无效")
        if previous is not None:
            if (side == "bids" and price > previous) or (side == "asks" and price < previous):
                raise ValueError(f"{side}盘口价格顺序无效")
        previous = price
        parsed.append((price, quantity))
    return parsed


def _simulate_side(levels, notional):
    remaining = notional
    filled_quote = 0.0
    filled_base = 0.0
    for price, quantity in levels:
        available_quote = price * quantity
        take_quote = min(remaining, available_quote)
        if take_quote <= 0:
            break
        filled_quote += take_quote
        filled_base += take_quote / price
        remaining -= take_quote
        if remaining <= max(1e-9, notional * 1e-12):
            remaining = 0.0
            break
    complete = remaining == 0.0
    average_price = filled_quote / filled_base if filled_base > 0 else None
    return {
        "complete": complete,
        "filled_quote_usdt": round(filled_quote, 8),
        "unfilled_quote_usdt": round(max(0.0, remaining), 8),
        "average_price": round(average_price, 12) if average_price is not None else None,
    }


def evaluate_order_book_impact(order_book, notionals=_DEFAULT_NOTIONALS, now_ms=None, max_age_seconds=90):
    """Estimate immediate taker impact for fixed quote notionals from current depth.

    Slippage is measured against the order-book mid price, not a future fill.
    A notional that exceeds displayed depth is marked incomplete, never extrapolated.
    """
    summary = summarize_order_book(order_book)
    if not isinstance(notionals, (list, tuple)) or not notionals or len(notionals) > 8:
        raise ValueError("notionals必须是1到8个金额")
    normalized = []
    for value in notionals:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0 or value > 1_000_000:
            raise ValueError("模拟金额必须是有限正数且不超过1000000 USDT")
        normalized.append(float(value))
    if len(set(normalized)) != len(normalized):
        raise ValueError("模拟金额不能重复")
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, (int, float)) or not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
        raise ValueError("max_age_seconds无效")
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms无效")
    age_ms = now_ms - summary["timestamp"]
    if age_ms < -30000 or age_ms > max_age_seconds * 1000:
        return {
            "status": "stale_data",
            "symbol": summary["symbol"],
            "quality": "unrated",
            "snapshot_age_ms": age_ms,
            "mid_price": summary["mid_price"],
            "spread_bps": summary["spread_bps"],
            "impact_by_notional": [],
            "research_only": True,
            "trading_enabled": False,
        }

    bids = _levels(order_book.get("bids"), "bids")
    asks = _levels(order_book.get("asks"), "asks")
    mid = summary["mid_price"]
    results = []
    for amount in normalized:
        buy = _simulate_side(asks, amount)
        sell = _simulate_side(bids, amount)
        buy["slippage_bps"] = (
            round((buy["average_price"] / mid - 1.0) * 10000.0, 4)
            if buy["complete"] else None
        )
        sell["slippage_bps"] = (
            round((1.0 - sell["average_price"] / mid) * 10000.0, 4)
            if sell["complete"] else None
        )
        results.append({
            "notional_usdt": amount,
            "buy": buy,
            "sell": sell,
        })
    return {
        "status": "success",
        "symbol": summary["symbol"],
        "quality": "unrated",
        "snapshot_age_ms": age_ms,
        "mid_price": summary["mid_price"],
        "spread_bps": summary["spread_bps"],
        "bid_depth_usdt": summary["bid_depth_usdt"],
        "ask_depth_usdt": summary["ask_depth_usdt"],
        "book_imbalance": summary["book_imbalance"],
        "impact_by_notional": results,
        "method": "displayed_top_100_levels_vs_mid_price",
        "limitations": [
            "静态盘口估算，不代表实际成交",
            "未建模排队、撤单、延迟及市场冲击反馈",
            "超出展示深度的金额标记为未完整成交，不外推",
        ],
        "research_only": True,
        "trading_enabled": False,
    }
