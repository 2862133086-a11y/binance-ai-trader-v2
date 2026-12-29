"""Isolated V3 shadow scoring for research snapshots only.

This adapter never ranks candidates, emits alerts, writes trading signals or
changes the V2.2 production score. It refuses to score any symbol whose
CoinGecko mapping, assembled metrics or independent quality gate is invalid.
"""
from __future__ import annotations

from backend.strategy.altcoin_anomaly_score_v3 import score_altcoin_anomaly_v3


def _blocked(reason, *, quality=None, market_cap_rank=None):
    return {
        "status": "blocked",
        "reason": reason,
        "score": None,
        "data_quality": quality,
        "market_cap_rank": market_cap_rank,
        "shadow_eligible": False,
        "production_ranked": False,
        "alert_emitted": False,
        "trading_enabled": False,
    }


def _direction_context(metrics):
    """Keep signed market context beside magnitude-oriented component scores."""
    keys = (
        "target_direction",
        "btc_trend",
        "trend_5m",
        "trend_15m",
        "trend_1h",
        "taker_net_flow_quote_usdt",
        "oi_change_1h_percent",
        "price_change_1h_percent",
        "price_change_4x15m_percent",
        "relative_strength_vs_btc_percent",
        "relative_strength_vs_eth_percent",
        "order_book_imbalance",
    )
    return {key: metrics[key] for key in keys if key in metrics}


def build_v3_shadow_scores(candidates, collection, *, now_ms):
    """Score only fully verified V3 research records; preserve input order.

    shadow_eligible reflects V3 research eligibility, not permission to enter
    the production ranking, alert or trading path.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(candidates, list) or not isinstance(collection, dict):
        raise ValueError("candidates and collection must be valid objects")
    results = collection.get("results")
    if not isinstance(results, dict):
        raise ValueError("collection.results must be a dictionary")

    by_symbol = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError("candidate record must be a dictionary")
        symbol = candidate.get("symbol")
        if not isinstance(symbol, str) or not symbol or symbol in by_symbol:
            raise ValueError("candidate symbols must be unique non-empty strings")
        by_symbol[symbol] = candidate
    if set(results) != set(by_symbol):
        raise ValueError("candidate and collection symbol sets must match")

    scored = {}
    counts = {"scored": 0, "blocked": 0, "shadow_eligible": 0}
    for symbol, candidate in by_symbol.items():
        item = results[symbol]
        if not isinstance(item, dict) or item.get("status") != "success":
            scored[symbol] = _blocked("collection_not_successful")
            counts["blocked"] += 1
            continue

        quality = item.get("data_quality")
        assembled = item.get("assembled")
        if not isinstance(quality, dict) or quality.get("data_quality_passed") is not True:
            scored[symbol] = _blocked("data_quality_gate_not_passed", quality=quality if isinstance(quality, dict) else None, market_cap_rank=candidate.get("market_cap_rank"))
            counts["blocked"] += 1
            continue
        if not isinstance(assembled, dict) or assembled.get("status") != "success":
            scored[symbol] = _blocked("metrics_assembly_not_successful", quality=quality, market_cap_rank=candidate.get("market_cap_rank"))
            counts["blocked"] += 1
            continue
        if candidate.get("market_cap_mapping_status") != "verified" or candidate.get("market_cap_scoring_eligible") is not True:
            scored[symbol] = _blocked("coingecko_market_cap_mapping_unverified", quality=quality, market_cap_rank=candidate.get("market_cap_rank"))
            counts["blocked"] += 1
            continue

        metrics = assembled.get("metrics")
        if not isinstance(metrics, dict):
            scored[symbol] = _blocked("assembled_metrics_missing", quality=quality, market_cap_rank=candidate.get("market_cap_rank"))
            counts["blocked"] += 1
            continue

        try:
            score = score_altcoin_anomaly_v3(
                metrics,
                data_quality_passed=True,
                market_cap_rank=candidate.get("market_cap_rank"),
                market_cap_as_of_ms=(candidate.get("market_cap_data_as_of_ms") or candidate.get("market_cap_snapshot_as_of_ms")),
                now_ms=now_ms,
                market_cap_top10_exclusion_verified=candidate.get("market_cap_top10_exclusion_verified") is True,
            )
        except (TypeError, ValueError, ArithmeticError):
            scored[symbol] = _blocked("scorer_rejected_metrics", quality=quality, market_cap_rank=candidate.get("market_cap_rank"))
            counts["blocked"] += 1
            continue

        if score.get("status") != "success":
            scored[symbol] = {
                "status": "blocked",
                "reason": score.get("status") or "scorer_rejected_metrics",
                "score": score,
                "direction_context": _direction_context(metrics),
                "shadow_eligible": False,
                "production_ranked": False,
                "alert_emitted": False,
                "trading_enabled": False,
            }
            counts["blocked"] += 1
            continue

        eligible = score.get("ranking_eligible") is True
        scored[symbol] = {
            "status": score.get("status"),
            "score": score,
            "direction_context": _direction_context(metrics),
            "shadow_eligible": eligible,
            "production_ranked": False,
            "alert_emitted": False,
            "trading_enabled": False,
        }
        counts["scored"] += 1
        if eligible:
            counts["shadow_eligible"] += 1

    return {
        "status": "success" if counts["blocked"] == 0 else "partial",
        "version": "3.0",
        "mode": "shadow_only",
        "scored_count": counts["scored"],
        "blocked_count": counts["blocked"],
        "shadow_eligible_count": counts["shadow_eligible"],
        "results": scored,
        "ranking_enabled": False,
        "alerts_enabled": False,
        "trading_enabled": False,
        "v2_2_production_untouched": True,
    }
