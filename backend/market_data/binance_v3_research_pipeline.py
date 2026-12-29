"""Safe handoff from Binance candidate discovery to V3 research collection.

The CoinGecko global market-cap Top-10 gate runs before collection. After the
independent quality gate passes, V3 scores are written only to a shadow research
namespace; production scoring, ranking, alerts and trading remain disabled.
"""
from __future__ import annotations

from backend.market_data.binance_v3_universe import discover_v3_candidate_universe
from backend.strategy.altcoin_anomaly_v3_shadow import build_v3_shadow_scores
from backend.market_data.coingecko_market_cap import (
    fetch_coingecko_market_cap_snapshot,
    filter_v3_candidates_by_market_cap,
)
import time


def run_v3_research_collection_cycle(
    collector,
    *,
    limit=20,
    min_quote_volume_usdt=0.0,
    universe_discoverer=discover_v3_candidate_universe,
    market_cap_snapshot_fetcher=fetch_coingecko_market_cap_snapshot,
    clock_ms=None,
):
    """Discover a bounded Binance candidate list and collect its V3 inputs.

    The supplied collector must already have a running depth WebSocket
    subscribed to the candidate symbols. No WebSocket lifecycle or scheduler
    is started here. CoinGecko Top-10 exclusion is mandatory before collection;
    this function still does not score or rank candidates.
    """
    if not callable(getattr(collector, "collect_symbols", None)):
        raise ValueError("collector must provide collect_symbols")
    if not callable(universe_discoverer):
        raise ValueError("universe_discoverer must be callable")
    if not callable(market_cap_snapshot_fetcher):
        raise ValueError("market_cap_snapshot_fetcher must be callable")
    clock_ms = clock_ms or (lambda: int(time.time() * 1000))
    if not callable(clock_ms):
        raise ValueError("clock_ms must be callable")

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
            "reason": "Binance universe result did not preserve the pre-filter safety boundary",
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

    # The global Top-10 gate runs before any candidate data collection. A
    # missing/expired/unverifiable CoinGecko snapshot stops this cycle.
    try:
        market_cap_snapshot = market_cap_snapshot_fetcher()
        market_cap_gate = filter_v3_candidates_by_market_cap(
            candidates,
            market_cap_snapshot,
            now_ms=clock_ms(),
        )
    except Exception as error:
        return {
            "status": "error",
            "universe": universe,
            "market_cap_filter": None,
            "collection": None,
            "reason": f"CoinGecko market-cap gate failed: {error}",
            "market_cap_filter_status": "unverified",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    if (
        not isinstance(market_cap_gate, dict)
        or market_cap_gate.get("status") != "success"
        or market_cap_gate.get("market_cap_filter_status") != "passed"
        or market_cap_gate.get("scoring_allowed") is not False
        or market_cap_gate.get("trading_enabled") is not False
    ):
        return {
            "status": "error",
            "universe": universe,
            "market_cap_filter": market_cap_gate,
            "collection": None,
            "reason": "CoinGecko global market-cap Top-10 gate is unavailable or invalid",
            "market_cap_filter_status": "unverified",
            "market_cap_exclusion_required_before_scoring": True,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    candidates = market_cap_gate.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return {
            "status": "incomplete",
            "universe": universe,
            "market_cap_filter": market_cap_gate,
            "collection": None,
            "reason": "No candidates remain after global market-cap Top-10 exclusion",
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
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
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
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
                "market_cap_filter_status": "passed",
                "market_cap_exclusion_required_before_scoring": False,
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
                "market_cap_filter_status": "passed",
                "market_cap_exclusion_required_before_scoring": False,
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
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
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
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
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
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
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
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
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
            "market_cap_filter_status": "passed",
            "market_cap_exclusion_required_before_scoring": False,
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    # Shadow scoring is isolated from production scoring, ranking and alerts.
    # It consumes the exact same collected records and only scores symbols
    # whose CoinGecko mapping, assembled metrics and quality gate all passed.
    try:
        shadow_scoring = build_v3_shadow_scores(
            candidates,
            collection,
            now_ms=clock_ms(),
        )
    except (TypeError, ValueError):
        shadow_scoring = {
            "status": "invalid_data",
            "mode": "shadow_only",
            "scored_count": 0,
            "blocked_count": len(symbols),
            "shadow_eligible_count": 0,
            "results": {},
            "ranking_enabled": False,
            "alerts_enabled": False,
            "trading_enabled": False,
            "v2_2_production_untouched": True,
        }
    return {
        "status": "success" if collection.get("status") == "success" and ready == len(symbols) else "partial",
        "universe": universe,
        "market_cap_filter": market_cap_gate,
        "collection": collection,
        "shadow_scoring": shadow_scoring,
        "candidate_count": len(symbols),
        "ready_count": ready,
        "market_cap_filter_status": "passed",
        "market_cap_exclusion_required_before_scoring": False,
        "all_market_cap_mappings_verified": market_cap_gate.get("all_market_cap_mappings_verified") is True,
        "scoring_allowed": False,
        "scoring_invoked": False,
        "shadow_scoring_allowed": True,
        "shadow_scoring_invoked": True,
        "production_ranking_enabled": False,
        "ranking_enabled": False,
        "alerts_enabled": False,
        "research_only": True,
        "trading_enabled": False,
    }
