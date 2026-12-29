"""Research-only V3 direction and market-risk interpretation.

This layer is deliberately separate from the magnitude-oriented anomaly score.
It emits diagnostics only; it does not alter ranking, alerts, orders, or V2.2.
"""
from __future__ import annotations

import math


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _sign(value, *, epsilon=1e-12):
    return 1 if value > epsilon else (-1 if value < -epsilon else 0)


def assess_v3_direction(metrics):
    """Compare signed evidence with target direction without changing anomaly score."""
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be a dict")
    target = metrics.get("target_direction")
    if target not in ("up", "down", "neutral"):
        return {"status": "incomplete", "direction": "unknown",
                "reason": "target_direction_missing_or_invalid",
                "research_only": True}
    if target == "neutral":
        return {"status": "success", "direction": "neutral",
                "alignment": "no_directional_edge", "signals": {},
                "aligned_count": 0, "opposed_count": 0,
                "research_only": True}

    required = (
        "price_change_1h_percent",
        "relative_strength_vs_btc_percent",
        "relative_strength_vs_eth_percent",
        "taker_net_flow_quote_usdt",
        "order_book_imbalance",
    )
    missing = [key for key in required if metrics.get(key) is None]
    if missing:
        return {"status": "incomplete", "direction": "unknown",
                "reason": "direction_inputs_missing", "missing": missing,
                "research_only": True}

    price = _finite(metrics["price_change_1h_percent"], "price_change_1h_percent")
    rs_btc = _finite(metrics["relative_strength_vs_btc_percent"], "relative_strength_vs_btc_percent")
    rs_eth = _finite(metrics["relative_strength_vs_eth_percent"], "relative_strength_vs_eth_percent")
    flow = _finite(metrics["taker_net_flow_quote_usdt"], "taker_net_flow_quote_usdt")
    book = _finite(metrics["order_book_imbalance"], "order_book_imbalance")
    if not -1.0 <= book <= 1.0:
        raise ValueError("order_book_imbalance must be between -1 and 1")

    signals = {
        "price": _sign(price),
        "relative_strength": _sign((rs_btc + rs_eth) / 2.0),
        "taker_net_flow": _sign(flow),
        "order_book": _sign(book),
    }
    target_sign = 1 if target == "up" else -1
    aligned = sum(1 for value in signals.values() if value == target_sign)
    opposed = sum(1 for value in signals.values() if value == -target_sign)
    neutral = len(signals) - aligned - opposed
    if aligned >= 3:
        alignment = "aligned"
    elif opposed >= 3:
        alignment = "opposed"
    else:
        alignment = "mixed"
    return {
        "status": "success",
        "direction": target,
        "alignment": alignment,
        "signals": signals,
        "aligned_count": aligned,
        "opposed_count": opposed,
        "neutral_count": neutral,
        "signal_count": len(signals),
        "research_only": True,
    }


def assess_v3_market_risk(metrics):
    """Validate funding/basis/liquidity context; report risk flags, never a trade signal.

    Funding limits and interval must come from Binance fundingInfo. No interval
    normalization or invented liquidity thresholds are applied here.
    """
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be a dict")
    required = (
        "funding_rate", "funding_interval_hours",
        "funding_rate_cap", "funding_rate_floor",
        "mark_price", "index_price", "spread_bps", "max_side_impact_bps",
    )
    missing = [key for key in required if metrics.get(key) is None]
    if missing:
        return {"status": "incomplete", "risk_status": "not_assessed",
                "reason": "risk_inputs_missing", "missing": missing,
                "participation_allowed": False, "research_only": True}

    rate = _finite(metrics["funding_rate"], "funding_rate")
    cap = _finite(metrics["funding_rate_cap"], "funding_rate_cap")
    floor = _finite(metrics["funding_rate_floor"], "funding_rate_floor")
    interval = _finite(metrics["funding_interval_hours"], "funding_interval_hours")
    mark = _finite(metrics["mark_price"], "mark_price")
    index = _finite(metrics["index_price"], "index_price")
    spread = _finite(metrics["spread_bps"], "spread_bps")
    impact = _finite(metrics["max_side_impact_bps"], "max_side_impact_bps")
    if interval <= 0 or cap <= 0 or floor >= 0 or mark <= 0 or index <= 0:
        raise ValueError("funding interval/bounds and mark/index prices are invalid")
    if spread < 0 or impact < 0:
        raise ValueError("spread and impact cannot be negative")

    flags = []
    if rate > cap or rate < floor:
        flags.append("funding_rate_outside_exchange_bounds")
    elif abs(rate) >= 0.75 * min(abs(cap), abs(floor)):
        flags.append("funding_rate_near_exchange_bound")
    basis_percent = (mark / index - 1.0) * 100.0
    return {
        "status": "success",
        "risk_status": "review_required" if flags else "observed",
        "flags": flags,
        "funding_rate": rate,
        "funding_interval_hours": interval,
        "funding_rate_cap": cap,
        "funding_rate_floor": floor,
        "mark_index_basis_percent": round(basis_percent, 6),
        "spread_bps": spread,
        "max_side_impact_bps": impact,
        "participation_allowed": False,
        "research_only": True,
    }
