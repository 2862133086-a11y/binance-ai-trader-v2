"""Fail-closed public snapshot adapter for the isolated V3 research schema.

Only explicitly selected, normalized market metrics and score fields are exposed.
Raw adapter payloads, source attestations, and internal runtime metadata stay private.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math

SCHEMA_VERSION = 3
MODEL_VERSION = "3.0"
MAX_SNAPSHOT_AGE_MS = 600_000

PUBLIC_METRICS = (
    "last_price", "price_change_1h_percent", "price_change_4x15m_percent",
    "same_utc_slot_quote_volume_ratio", "quote_volume_vs_median_ratio",
    "taker_buy_ratio", "taker_net_flow_quote_usdt", "oi_change_1h_percent",
    "oi_change_last_4_percent", "relative_strength_vs_btc_percent",
    "relative_strength_vs_eth_percent", "breakout_confirmed", "breakout_percent",
    "order_book_imbalance", "spread_bps", "max_side_impact_bps",
    "ma20_1h", "ma50_1h", "funding_rate", "mark_index_basis_percent",
    "volatility_ratio", "btc_trend", "trend_5m", "trend_15m", "trend_1h",
)

PUBLIC_SCORE_FIELDS = (
    "version", "status", "primary_interval", "closed_candles_only",
    "market_cap_rank", "core_score", "core_max_score", "auxiliary_score",
    "auxiliary_max_score", "total_score", "total_max_score", "grade",
    "core_admission", "ranking_eligible", "data_quality_passed",
    "component_scores", "missing_core_metrics", "missing_auxiliary_metrics",
)


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def build_v3_public_snapshot(source: dict, *, now_ms: int) -> dict:
    """Convert one private V3 runtime result into a small public schema.

    A bad/stale top-level cycle fails closed with no candidate rows. Individual
    candidates remain visible for diagnostics but cannot become ranking eligible
    unless mapping, collection, data-quality, and scoring gates all pass.
    """
    if not isinstance(source, dict) or not _finite_number(now_ms) or now_ms <= 0:
        raise ValueError("source and positive now_ms are required")

    generated_at_ms = source.get("generated_at_ms")
    age_ms = now_ms - generated_at_ms if _finite_number(generated_at_ms) else None
    top_level_ok = (
        source.get("research_only") is True
        and source.get("trading_enabled") is False
        and source.get("ranking_enabled") is False
        and source.get("production_ranking_enabled") is False
        and source.get("alerts_enabled") is False
        and source.get("status") == "success"
        and isinstance(age_ms, (int, float))
        and -300_000 <= age_ms <= MAX_SNAPSHOT_AGE_MS
    )
    market_cap = source.get("market_cap_filter")
    collection = source.get("collection")
    shadow = source.get("shadow_scoring")
    market_cap = market_cap if isinstance(market_cap, dict) else {}
    collection = collection if isinstance(collection, dict) else {}
    shadow = shadow if isinstance(shadow, dict) else {}
    universe_ok = (
        market_cap.get("status") == "success"
        and market_cap.get("all_market_cap_mappings_verified") is True
        and source.get("all_market_cap_mappings_verified") is True
    )
    candidates = market_cap.get("candidates")
    candidates = candidates if isinstance(candidates, list) else []
    collection_results = collection.get("results")
    collection_results = collection_results if isinstance(collection_results, dict) else {}
    shadow_results = shadow.get("results")
    shadow_results = shadow_results if isinstance(shadow_results, dict) else {}

    rows = []
    if top_level_ok and universe_ok and collection.get("status") == "success":
        for candidate in candidates[:20]:
            if not isinstance(candidate, dict):
                continue
            symbol = candidate.get("symbol")
            if not isinstance(symbol, str) or not symbol.endswith("USDT") or len(symbol) > 30:
                continue
            collected = collection_results.get(symbol)
            scored = shadow_results.get(symbol)
            if not isinstance(collected, dict):
                collected = {}
            if not isinstance(scored, dict):
                scored = {}
            assembled = collected.get("assembled")
            assembled = assembled if isinstance(assembled, dict) else {}
            metrics = assembled.get("metrics")
            metrics = metrics if isinstance(metrics, dict) else {}
            quality = collected.get("data_quality")
            quality = quality if isinstance(quality, dict) else {}
            score = scored.get("score")
            score = score if isinstance(score, dict) else {}
            mapping_ok = (
                candidate.get("market_cap_mapping_status") == "verified"
                and candidate.get("market_cap_top10_exclusion_verified") is True
                and candidate.get("market_cap_scoring_eligible") is True
            )
            quality_ok = (
                collected.get("status") == "success"
                and quality.get("status") == "passed"
                and quality.get("data_quality_passed") is True
                and quality.get("missing_data_filled") is False
                and quality.get("automatic_repair") is False
                and assembled.get("status") == "success"
            )
            score_ok = score.get("status") == "success" and score.get("version") == MODEL_VERSION
            score_fields = {key: score.get(key) for key in PUBLIC_SCORE_FIELDS if key in score}
            score_fields["ranking_eligible"] = bool(
                score.get("ranking_eligible") is True and mapping_ok and quality_ok and score_ok
            )
            score_fields["data_quality_passed"] = bool(quality_ok)
            public_metrics = {
                key: value for key, value in metrics.items()
                if key in PUBLIC_METRICS and (
                    value is None or isinstance(value, (str, bool))
                    or _finite_number(value)
                    or (isinstance(value, list) and len(value) <= 8
                        and all(_finite_number(item) for item in value))
                )
            }
            price = candidate.get("last_price")
            change = candidate.get("price_change_24h_percent")
            volume = candidate.get("quote_volume_24h_usdt")
            rows.append({
                "symbol": symbol,
                "status": "success" if score_ok and quality_ok and mapping_ok else "blocked",
                "market_cap": {
                    "mapping_status": candidate.get("market_cap_mapping_status"),
                    "rank": candidate.get("market_cap_rank"),
                    "snapshot_as_of_ms": candidate.get("market_cap_snapshot_as_of_ms"),
                    "verified_top10_exclusion": candidate.get("market_cap_top10_exclusion_verified") is True,
                },
                "market": {
                    "last_price": price if _finite_number(price) else None,
                    "price_change_24h_percent": change if _finite_number(change) else None,
                    "quote_volume_24h_usdt": volume if _finite_number(volume) else None,
                },
                "metrics": public_metrics,
                "data_quality": {
                    "passed": quality_ok,
                    "status": quality.get("status", "missing"),
                    "failures": quality.get("failures", [])[:20] if isinstance(quality.get("failures"), list) else [],
                    "warnings": quality.get("warnings", [])[:20] if isinstance(quality.get("warnings"), list) else [],
                },
                "score": score_fields,
                "direction": scored.get("direction_context") if isinstance(scored.get("direction_context"), dict) else {},
                "admission": score.get("core_admission", "incomplete"),
                "shadow_eligible": scored.get("shadow_eligible") is True,
            })

    rows.sort(key=lambda row: (
        not row["score"].get("ranking_eligible", False),
        -(row["score"].get("core_score") if _finite_number(row["score"].get("core_score")) else -1),
        row["symbol"],
    ))
    scanned_at = (
        datetime.fromtimestamp(generated_at_ms / 1000, tz=timezone.utc).isoformat()
        if _finite_number(generated_at_ms) else None
    )
    eligible_count = sum(row["score"].get("ranking_eligible") is True for row in rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "status": "success" if top_level_ok and universe_ok else "blocked",
        "scanned_at": scanned_at,
        "generated_at_ms": generated_at_ms if _finite_number(generated_at_ms) else None,
        "snapshot_age_ms": age_ms if isinstance(age_ms, (int, float)) else None,
        "candidate_count": len(candidates),
        "result_count": len(rows),
        "ranking_eligible_count": eligible_count,
        "watchlist_count": sum(row["admission"] == "watchlist" for row in rows),
        "excluded_count": sum(row["admission"] == "excluded" for row in rows),
        "research_only": True,
        "trading_enabled": False,
        "ranking_enabled": False,
        "alerts_enabled": False,
        "results": rows,
    }
