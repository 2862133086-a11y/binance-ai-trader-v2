"""Offline, exact-window comparison of V2.2 and V3 shadow observations.

The comparator never recomputes either score, interpolates observations, or
writes into production ranking/alert fields. A pair exists only when the same
symbol shares the exact close timestamp of its latest closed 5m candle.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys


def _positive_timestamp(value):
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else None
    )


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _read_jsonl(paths):
    records = []
    stats = {"files_read": 0, "records_read": 0, "invalid_records": 0}
    for raw_path in paths:
        path = Path(raw_path)
        stats["files_read"] += 1
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                stats["records_read"] += 1
                try:
                    value = json.loads(line)
                    if not isinstance(value, dict):
                        raise ValueError("record is not an object")
                    records.append(value)
                except (json.JSONDecodeError, ValueError):
                    stats["invalid_records"] += 1
    return records, stats


def load_v2_observations(paths):
    """Index V2.2 observations by (symbol, latest closed 5m candle close)."""
    records, stats = _read_jsonl(paths)
    observations = {}
    duplicates = 0
    for record in records:
        result = record.get("result")
        rows = result.get("results") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            stats["invalid_records"] += 1
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("status") != "success":
                continue
            market = row.get("market_context")
            score = row.get("anomaly_v2")
            symbol = row.get("symbol")
            if (
                not isinstance(market, dict)
                or market.get("underlying_type") != "COIN"
                or not isinstance(symbol, str)
                or not symbol.endswith("USDT")
                or not isinstance(score, dict)
                or score.get("model_version") != "2.2"
            ):
                continue
            timestamps = score.get("source_timestamps_ms")
            timestamp = _positive_timestamp(
                timestamps.get("price_volume") if isinstance(timestamps, dict) else None
            )
            if timestamp is None:
                continue
            key = (symbol, timestamp)
            if key in observations:
                duplicates += 1
                continue
            eligible = score.get("ranking_eligible") is True
            value = score.get("anomaly_score")
            observations[key] = {
                "symbol": symbol,
                "close_time_ms": timestamp,
                "status": score.get("status"),
                "score": float(value) if eligible and _finite(value) and 0 <= value <= 100 else None,
                "ranking_eligible": eligible,
                "direction": score.get("direction", "unknown"),
                "data_quality_grade": score.get("data_quality_grade"),
            }
    stats["unique_observations"] = len(observations)
    stats["duplicate_observations"] = duplicates
    return observations, stats


def load_v3_observations(paths):
    """Index V3 shadow observations by the same closed 5m candle timestamp."""
    records, stats = _read_jsonl(paths)
    observations = {}
    duplicates = 0
    for record in records:
        if record.get("market_cap_filter_status") != "passed":
            continue
        collection = record.get("collection")
        shadow = record.get("shadow_scoring")
        collection_rows = collection.get("results") if isinstance(collection, dict) else None
        shadow_rows = shadow.get("results") if isinstance(shadow, dict) else None
        if not isinstance(collection_rows, dict) or not isinstance(shadow_rows, dict):
            continue
        for symbol, collected in collection_rows.items():
            if not isinstance(symbol, str) or not isinstance(collected, dict):
                continue
            windows = collected.get("window_close_times_ms")
            timestamp = _positive_timestamp(
                windows.get("target_5m") if isinstance(windows, dict) else None
            )
            if timestamp is None:
                continue
            key = (symbol, timestamp)
            if key in observations:
                duplicates += 1
                continue
            shadow_item = shadow_rows.get(symbol)
            if not isinstance(shadow_item, dict):
                shadow_item = {"status": "blocked", "reason": "shadow_result_missing"}
            score = shadow_item.get("score")
            if not isinstance(score, dict):
                score = {}
            eligible = shadow_item.get("shadow_eligible") is True and score.get("ranking_eligible") is True
            core = score.get("core_score")
            auxiliary = score.get("auxiliary_score")
            total = score.get("total_score")
            observations[key] = {
                "symbol": symbol,
                "close_time_ms": timestamp,
                "status": shadow_item.get("status"),
                "core_score": float(core) if _finite(core) and 0 <= core <= 100 else None,
                "auxiliary_score": float(auxiliary) if _finite(auxiliary) and 0 <= auxiliary <= 20 else None,
                "total_score": float(total) if _finite(total) and 0 <= total <= 120 else None,
                "shadow_eligible": eligible,
                "blocked_reason": shadow_item.get("reason"),
                "market_cap_rank": (
                    score.get("market_cap_rank")
                    if isinstance(score.get("market_cap_rank"), int)
                    and not isinstance(score.get("market_cap_rank"), bool)
                    else shadow_item.get("market_cap_rank")
                ),
                "direction_context": (
                    shadow_item.get("direction_context")
                    if isinstance(shadow_item.get("direction_context"), dict) else {}
                ),
            }
    stats["unique_observations"] = len(observations)
    stats["duplicate_observations"] = duplicates
    return observations, stats


def build_comparison_report(v2_observations, v3_observations, *, v2_stats=None, v3_stats=None):
    """Build a side-by-side report without inventing scores for unmatched rows."""
    if not isinstance(v2_observations, dict) or not isinstance(v3_observations, dict):
        raise ValueError("observation indexes must be dictionaries")
    v2_keys, v3_keys = set(v2_observations), set(v3_observations)
    matched_keys = sorted(v2_keys & v3_keys, key=lambda item: (item[1], item[0]))
    pairs = []
    for key in matched_keys:
        v2 = v2_observations[key]
        v3 = v3_observations[key]
        pairs.append({
            "symbol": key[0],
            "shared_closed_5m_close_time_ms": key[1],
            "v2_2": v2,
            "v3_shadow": v3,
        })
    scored_both = sum(
        pair["v2_2"].get("score") is not None
        and pair["v3_shadow"].get("core_score") is not None
        for pair in pairs
    )
    return {
        "schema_version": 1,
        "mode": "offline_exact_window_shadow_comparison",
        "matching_policy": {
            "key": ["symbol", "latest_closed_5m_candle_close_time_ms"],
            "timestamp_tolerance_ms": 0,
            "interpolation": False,
            "nearest_neighbor_matching": False,
            "unmatched_observations": "reported separately and never imputed",
        },
        "summary": {
            "v2_observation_count": len(v2_keys),
            "v3_observation_count": len(v3_keys),
            "matched_pair_count": len(matched_keys),
            "v2_only_observation_count": len(v2_keys - v3_keys),
            "v3_only_observation_count": len(v3_keys - v2_keys),
            "pairs_with_both_scores": scored_both,
            "pairs_with_v2_2_eligible": sum(pair["v2_2"]["ranking_eligible"] for pair in pairs),
            "pairs_with_v3_shadow_eligible": sum(pair["v3_shadow"]["shadow_eligible"] for pair in pairs),
        },
        "source_stats": {"v2_2": v2_stats or {}, "v3": v3_stats or {}},
        "pairs": pairs,
        "research_only": True,
        "production_ranking_enabled": False,
        "alerts_enabled": False,
        "trading_enabled": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Exact closed-candle V2.2 vs V3 shadow comparison (offline only)."
    )
    parser.add_argument("--v2-history", nargs="+", required=True)
    parser.add_argument("--v3-history", nargs="+", required=True)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        v2, v2_stats = load_v2_observations(args.v2_history)
        v3, v3_stats = load_v3_observations(args.v3_history)
        report = build_comparison_report(v2, v3, v2_stats=v2_stats, v3_stats=v3_stats)
        encoded = json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2) + "\\n"
        if args.output:
            Path(args.output).write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        return 0
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
