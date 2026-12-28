"""Validated order-book depth, spread and two-sided impact metrics for V3.

Consumes one normalized Binance USD-M depth snapshot. This module is pure:
it does not fetch data, maintain a websocket book, or submit orders.
"""
from __future__ import annotations

import math

MARKET_IMPACT_NOTIONAL_USDT = 1000.0
DEPTH_BAND_BPS = 10.0
MAX_SNAPSHOT_AGE_MS = 5000
MAX_FUTURE_SKEW_MS = 1000


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _parse_levels(levels, *, side):
    if not isinstance(levels, (list, tuple)) or not levels:
        return None, {"status": "incomplete", "metrics": None,
                      "missing": [f"{side}_order_book_levels"]}
    parsed = []
    seen_prices = set()
    for level in levels:
        if not isinstance(level, (list, tuple)) or len(level) != 2:
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": f"{side}_level_format_invalid"}
        price, quantity = level
        if not _finite_positive(price) or not _finite_positive(quantity):
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": f"{side}_price_or_quantity_invalid"}
        price = float(price)
        quantity = float(quantity)
        if price in seen_prices:
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": f"{side}_duplicate_price"}
        seen_prices.add(price)
        parsed.append((price, quantity))

    for previous, current in zip(parsed, parsed[1:]):
        if side == "bids" and current[0] >= previous[0]:
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": "bids_not_strictly_descending"}
        if side == "asks" and current[0] <= previous[0]:
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": "asks_not_strictly_ascending"}
    return parsed, None


def _buy_vwap_for_quote_budget(asks, quote_budget):
    remaining_quote = quote_budget
    acquired_base = 0.0
    spent_quote = 0.0
    for price, quantity in asks:
        level_quote = price * quantity
        take_quote = min(remaining_quote, level_quote)
        if take_quote <= 0:
            break
        take_base = take_quote / price
        acquired_base += take_base
        spent_quote += take_quote
        remaining_quote -= take_quote
        if remaining_quote <= max(1e-10, quote_budget * 1e-12):
            remaining_quote = 0.0
            break
    if remaining_quote > max(1e-10, quote_budget * 1e-12) or acquired_base <= 0:
        return None
    return spent_quote / acquired_base


def _sell_vwap_for_base_quantity(bids, base_quantity):
    remaining_base = base_quantity
    sold_base = 0.0
    received_quote = 0.0
    for price, quantity in bids:
        take_base = min(remaining_base, quantity)
        if take_base <= 0:
            break
        sold_base += take_base
        received_quote += take_base * price
        remaining_base -= take_base
        if remaining_base <= max(1e-12, base_quantity * 1e-12):
            remaining_base = 0.0
            break
    if remaining_base > max(1e-12, base_quantity * 1e-12) or sold_base <= 0:
        return None
    return received_quote / sold_base


def derive_v3_order_book_metrics(snapshot, *, now_ms):
    """Derive +/-10 bps depth imbalance, spread and $1,000 two-sided impact.

    Input schema:
      {
        "bids": [[price, quantity], ...],  # best to worst, descending
        "asks": [[price, quantity], ...],  # best to worst, ascending
        "timestamp_ms": int,              # exchange snapshot timestamp
        "received_at_ms": int,             # local receive timestamp
        "last_update_id": int,             # exchange snapshot sequence ID
      }

    Buy impact spends exactly 1,000 USDT across asks. Sell impact sells the
    equivalent base quantity (1,000 / mid) across bids. Both sides must fill
    completely; otherwise no impact metric is emitted.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(snapshot, dict):
        return {"status": "incomplete", "metrics": None,
                "missing": ["order_book_snapshot"]}

    timestamp = snapshot.get("timestamp_ms")
    received = snapshot.get("received_at_ms")
    update_id = snapshot.get("last_update_id")
    if (
        isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0
        or isinstance(received, bool) or not isinstance(received, int) or received <= 0
        or isinstance(update_id, bool) or not isinstance(update_id, int) or update_id <= 0
    ):
        return {"status": "invalid_data", "metrics": None,
                "reason": "snapshot_timestamp_or_sequence_invalid"}
    if timestamp - now_ms > MAX_FUTURE_SKEW_MS or received - now_ms > MAX_FUTURE_SKEW_MS:
        return {"status": "invalid_data", "metrics": None,
                "reason": "snapshot_timestamp_in_future"}
    if now_ms - timestamp > MAX_SNAPSHOT_AGE_MS or now_ms - received > MAX_SNAPSHOT_AGE_MS:
        return {"status": "incomplete", "metrics": None,
                "reason": "order_book_snapshot_stale"}
    if abs(timestamp - received) > MAX_SNAPSHOT_AGE_MS:
        return {"status": "invalid_data", "metrics": None,
                "reason": "exchange_and_receive_timestamps_diverge"}

    bids, error = _parse_levels(snapshot.get("bids"), side="bids")
    if error:
        return error
    asks, error = _parse_levels(snapshot.get("asks"), side="asks")
    if error:
        return error

    best_bid = bids[0][0]
    best_ask = asks[0][0]
    if best_bid >= best_ask:
        return {"status": "invalid_data", "metrics": None,
                "reason": "crossed_or_locked_order_book"}
    mid = (best_bid + best_ask) / 2.0
    if not math.isfinite(mid) or mid <= 0:
        return {"status": "invalid_data", "metrics": None,
                "reason": "order_book_mid_price_invalid"}

    lower = mid * (1.0 - DEPTH_BAND_BPS / 10000.0)
    upper = mid * (1.0 + DEPTH_BAND_BPS / 10000.0)
    bid_depth = sum(price * quantity for price, quantity in bids if price >= lower)
    ask_depth = sum(price * quantity for price, quantity in asks if price <= upper)
    total_depth = bid_depth + ask_depth
    if not math.isfinite(total_depth) or total_depth <= 0:
        return {"status": "incomplete", "metrics": None,
                "reason": "no_liquidity_inside_10bps_band"}
    imbalance = (bid_depth - ask_depth) / total_depth

    spread_bps = (best_ask - best_bid) / mid * 10000.0
    buy_vwap = _buy_vwap_for_quote_budget(asks, MARKET_IMPACT_NOTIONAL_USDT)
    sell_base_quantity = MARKET_IMPACT_NOTIONAL_USDT / mid
    sell_vwap = _sell_vwap_for_base_quantity(bids, sell_base_quantity)
    if buy_vwap is None or sell_vwap is None:
        return {"status": "incomplete", "metrics": None,
                "reason": "insufficient_depth_for_two_sided_1000_usdt_impact"}

    buy_impact_bps = max(0.0, (buy_vwap / mid - 1.0) * 10000.0)
    sell_impact_bps = max(0.0, (mid - sell_vwap) / mid * 10000.0)
    max_impact_bps = max(buy_impact_bps, sell_impact_bps)
    values = (imbalance, spread_bps, buy_impact_bps, sell_impact_bps, max_impact_bps)
    if any(not math.isfinite(value) for value in values):
        return {"status": "invalid_data", "metrics": None,
                "reason": "derived_order_book_metric_non_finite"}

    return {
        "status": "success",
        "metrics": {
            "order_book_imbalance": imbalance,
            "spread_bps": spread_bps,
            "buy_impact_bps": buy_impact_bps,
            "sell_impact_bps": sell_impact_bps,
            "max_side_impact_bps": max_impact_bps,
        },
        "mid_price": mid,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "bid_depth_within_10bps_usdt": bid_depth,
        "ask_depth_within_10bps_usdt": ask_depth,
        "market_impact_notional_usdt": MARKET_IMPACT_NOTIONAL_USDT,
        "sell_base_quantity_for_1000_usdt": sell_base_quantity,
        "snapshot_timestamp_ms": timestamp,
        "received_at_ms": received,
        "last_update_id": update_id,
        "closed_snapshot_only": True,
    }
