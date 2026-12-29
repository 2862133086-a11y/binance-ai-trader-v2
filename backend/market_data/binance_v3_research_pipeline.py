"""Safe handoff from Binance candidate discovery to V3 research collection.

This pipeline stops after data-quality evaluation and metric assembly. It does
not invoke the scorer because the required global market-cap exclusion has not
yet been connected and approved.
"""
from __future__ import annotations

from backend.market_data.binance_v3_universe import discover_v3_candidate_universe


def run_v3_research_collection_cycle(
    collector,
    *,
    limit=20,
    min_quote_volume_usdt=0.0,
    universe_discoverer=discover_v3_candidate_universe,
):
    """Discover a bounded Binance candidate list and collect its V3 inputs.

    The supplied collector must already have a running depth WebSocket
    subscribed to the candidate symbols. No WebSocket lifecycle or scheduler
    is started here. Market-cap filtering remains explicitly unevaluated.
    """
    if not callable(getattr(collector, "collect_symbols", None)):
        raise ValueError("collector must provide collect_symbols")
    if not callable(universe_discoverer):
        raise ValueError("universe_discoverer must be callable")

    universe = universe_discoverer(
        limit=limit,
        min_quote_volume_usdt=min_quote_volume_usdt,
    )
    if not isinstance(universe, dict) or universe.get("status") != "success":
        return {
            "status": "error",
            "universe": universe if isinstance(universe, dict) else None,
            "collection": None,
            "reason": "Candidate universe discovery failed",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    if (
        universe.get("market_cap_filter_status") != "not_evaluated"
        or universe.get("scoring_allowed") is not False
        or universe.get("market_cap_exclusion_required_before_scoring") is not True
    ):
        return {
            "status": "invalid_data",
            "universe": universe,
            "collection": None,
            "reason": "Universe result did not preserve the V3 market-cap safety boundary",
            "market_cap_filter_status": "invalid",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    candidates = universe.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return {
            "status": "incomplete",
            "universe": universe,
            "collection": None,
            "reason": "No eligible Binance candidate symbols",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    if len(candidates) > 20:
        return {
            "status": "invalid_data",
            "universe": universe,
            "collection": None,
            "reason": "Candidate universe exceeded the hard 20-symbol cap",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    symbols = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            return {
                "status": "invalid_data",
                "universe": universe,
                "collection": None,
                "reason": "Candidate record is malformed",
                "market_cap_filter_status": "not_evaluated",
                "market_cap_exclusion_required_before_scoring": True,
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        symbol = candidate.get("symbol")
        if (
            not isinstance(symbol, str)
            or symbol != symbol.strip().upper()
            or not symbol.isalnum()
            or not symbol.endswith("USDT")
        ):
            return {
                "status": "invalid_data",
                "universe": universe,
                "collection": None,
                "reason": "Candidate symbol is invalid or not normalized",
                "market_cap_filter_status": "not_evaluated",
                "market_cap_exclusion_required_before_scoring": True,
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        symbols.append(symbol)
    if len(set(symbols)) != len(symbols):
        return {
            "status": "invalid_data",
            "universe": universe,
            "collection": None,
            "reason": "Candidate universe contains duplicate symbols",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    try:
        collection = collector.collect_symbols(symbols)
    except Exception as error:
        return {
            "status": "error",
            "universe": universe,
            "collection": None,
            "reason": f"V3 public collection failed: {error}",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    if not isinstance(collection, dict):
        return {
            "status": "invalid_data",
            "universe": universe,
            "collection": None,
            "reason": "Collector returned an invalid result",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    collection_results = collection.get("results")
    if (
        collection.get("research_only") is not True
        or collection.get("ranking_enabled") is not False
        or collection.get("trading_enabled") is not False
        or collection.get("symbol_count") != len(symbols)
        or not isinstance(collection_results, dict)
        or set(collection_results) != set(symbols)
    ):
        return {
            "status": "invalid_data",
            "universe": universe,
            "collection": collection,
            "reason": "Collector result failed research-only or symbol-set validation",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    actual_ready_count = sum(
        isinstance(item, dict) and item.get("status") == "success"
        for item in collection_results.values()
    )
    ready = collection.get("ready_count", 0)
    if (
        isinstance(ready, bool)
        or not isinstance(ready, int)
        or not 0 <= ready <= len(symbols)
        or ready != actual_ready_count
    ):
        return {
            "status": "invalid_data",
            "universe": universe,
            "collection": collection,
            "reason": "Collector ready_count does not match per-symbol results",
            "market_cap_filter_status": "not_evaluated",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    return {
        "status": "success" if collection.get("status") == "success" and ready == len(symbols) else "partial",
        "universe": universe,
        "collection": collection,
        "candidate_count": len(symbols),
        "ready_count": ready,
        "market_cap_filter_status": "not_evaluated",
        "market_cap_exclusion_required_before_scoring": True,
        "scoring_allowed": False,
        "scoring_invoked": False,
        "ranking_enabled": False,
        "research_only": True,
        "trading_enabled": False,
    }
