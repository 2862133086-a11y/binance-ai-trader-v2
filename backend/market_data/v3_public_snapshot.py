"""Fail-closed public snapshot adapter for the isolated V3 research schema.

Only explicitly selected, normalized market metrics and score fields are exposed.
Raw adapter payloads, source attestations, and internal runtime metadata stay private.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import os
import re
from pathlib import Path
import tempfile

SCHEMA_VERSION = 3
MODEL_VERSION = "3.0"
MAX_SNAPSHOT_AGE_MS = 600_000
MAX_PUBLIC_SNAPSHOT_BYTES = 256 * 1024
CORE_COMPONENT_MAX = {
    "volume_same_utc_slot": 15.0, "volume_vs_recent_median": 10.0,
    "taker_buy_imbalance": 10.0, "taker_net_flow": 10.0,
    "taker_persistence": 5.0, "oi_growth": 10.0,
    "oi_price_alignment": 5.0, "oi_persistence": 5.0,
    "price_momentum": 8.0, "relative_strength": 6.0,
    "breakout_confirmation": 6.0, "order_book_imbalance": 4.0,
    "spread": 3.0, "market_impact": 3.0,
}
AUX_COMPONENT_MAX = {
    "ma_trend": 5.0, "volatility_health": 4.0,
    "multi_timeframe_confluence": 4.0, "funding_health": 3.0,
    "btc_environment": 4.0,
}
DIRECTION_FIELDS = {
    "btc_trend", "oi_change_1h_percent", "order_book_imbalance",
    "price_change_1h_percent", "price_change_4x15m_percent",
    "relative_strength_vs_btc_percent", "relative_strength_vs_eth_percent",
    "taker_net_flow_quote_usdt", "target_direction", "trend_15m",
    "trend_1h", "trend_5m",
}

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


def _safe_codes(values):
    if not isinstance(values, list):
        return []
    return [
        value for value in values[:20]
        if isinstance(value, str) and 0 < len(value) <= 80
        and all(char.isalnum() or char in "._:-" for char in value)
    ]


def _safe_components(raw, allowed):
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key, maximum in allowed.items():
        value = _finite_number(raw.get(key))
        if value is not None and 0 <= value <= maximum:
            result[key] = value
    return result


def _safe_direction(raw):
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key in DIRECTION_FIELDS:
        value = raw.get(key)
        if _finite_number(value):
            result[key] = value
        elif isinstance(value, str) and len(value) <= 32 and all(
            char.isalnum() or char in "_-" for char in value
        ):
            result[key] = value
    return result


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
        # A partial collection is publishable as a valid envelope: each row
        # still passes its own quality and score gates below. This does not
        # promote incomplete symbols or relax any per-symbol admission rule.
        and source.get("status") in {"success", "partial"}
        and isinstance(age_ms, (int, float))
        and -300_000 <= age_ms <= MAX_SNAPSHOT_AGE_MS
    )
    market_cap = source.get("market_cap_filter")
    collection = source.get("collection")
    shadow = source.get("shadow_scoring")
    market_cap = market_cap if isinstance(market_cap, dict) else {}
    collection = collection if isinstance(collection, dict) else {}
    shadow = shadow if isinstance(shadow, dict) else {}
    # CoinGecko Top-10 exclusion is a universe-level gate; identity mapping
    # is enforced per candidate below. One unmapped ticker must not suppress
    # otherwise verified rows, but it remains blocked from scoring/public ranking.
    universe_ok = (
        market_cap.get("status") == "success"
        and market_cap.get("market_cap_filter_status") == "passed"
        and market_cap.get("market_cap_exclusion_required_before_scoring") is False
        and isinstance(market_cap.get("candidates"), list)
        and bool(market_cap.get("candidates"))
    )
    candidates = market_cap.get("candidates")
    candidates = candidates if isinstance(candidates, list) else []
    collection_results = collection.get("results")
    collection_results = collection_results if isinstance(collection_results, dict) else {}
    shadow_results = shadow.get("results")
    shadow_results = shadow_results if isinstance(shadow_results, dict) else {}

    collection_status = collection.get("status")
    collection_ok = collection_status in {"success", "partial"}
    if collection_status == "partial":
        collection_ready = collection.get("ready_count")
        actual_ready = sum(
            isinstance(item, dict) and item.get("status") == "success"
            for item in collection_results.values()
        )
        collection_ok = (
            isinstance(collection_ready, int)
            and not isinstance(collection_ready, bool)
            and collection_ready == actual_ready
            and actual_ready < len(candidates)
        )

    rows = []
    if top_level_ok and universe_ok and collection_ok:
        for candidate in candidates[:20]:
            if not isinstance(candidate, dict):
                continue
            symbol = candidate.get("symbol")
            if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{1,26}USDT", symbol):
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
            score_fields = {}
            for key in PUBLIC_SCORE_FIELDS:
                value = score.get(key)
                if key == "component_scores":
                    value = {
                        "core": _safe_components(value.get("core"), CORE_COMPONENT_MAX),
                        "auxiliary": _safe_components(value.get("auxiliary"), AUX_COMPONENT_MAX),
                    } if isinstance(value, dict) else {"core": {}, "auxiliary": {}}
                elif key in {"missing_core_metrics", "missing_auxiliary_metrics"}:
                    value = _safe_codes(value)
                elif key in {"version", "status", "primary_interval", "grade", "core_admission"}:
                    value = value if isinstance(value, str) and len(value) <= 32 and value.isprintable() else None
                elif key == "closed_candles_only":
                    value = value is True
                elif key == "market_cap_rank":
                    value = value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 1_000_000 else None
                elif key in {"core_score", "core_max_score", "auxiliary_score", "auxiliary_max_score", "total_score", "total_max_score"}:
                    value = value if _finite_number(value) else None
                elif key in {"ranking_eligible", "data_quality_passed"}:
                    value = value is True
                if value is not None or key in score:
                    score_fields[key] = value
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
                    "mapping_status": candidate.get("market_cap_mapping_status") if candidate.get("market_cap_mapping_status") in {"verified", "unverified", "missing", "unmapped", "ambiguous"} else "unknown",
                    "rank": candidate.get("market_cap_rank") if isinstance(candidate.get("market_cap_rank"), int) and not isinstance(candidate.get("market_cap_rank"), bool) and 1 <= candidate.get("market_cap_rank") <= 1_000_000 else None,
                    "snapshot_as_of_ms": candidate.get("market_cap_snapshot_as_of_ms") if _finite_number(candidate.get("market_cap_snapshot_as_of_ms")) else None,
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
                    "status": quality.get("status") if quality.get("status") in {"passed", "failed", "incomplete"} else "missing",
                    "failures": _safe_codes(quality.get("failures")),
                    "warnings": _safe_codes(quality.get("warnings")),
                },
                "score": score_fields,
                "direction": _safe_direction(scored.get("direction_context")),
                "admission": score.get("core_admission") if score.get("core_admission") in {"priority", "ranked", "watchlist", "excluded"} else "incomplete",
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
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        # Top-level success means the public envelope and safety gates are
        # valid. Per-symbol failures remain explicit in each row's status,
        # data_quality, and ranking_eligible fields.
        "status": "success" if top_level_ok and universe_ok and collection_ok else "blocked",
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
        "production_ranking_enabled": False,
        "alerts_enabled": False,
        "results": rows,
    }
    import json
    encoded = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_PUBLIC_SNAPSHOT_BYTES:
        raise ValueError("V3 public snapshot exceeds size limit")
    return snapshot


def write_v3_public_snapshot(source: dict, output_path, *, now_ms: int) -> dict:
    """Atomically write a bounded V3 snapshot; caller must explicitly choose the destination."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("V3 public snapshot target must not be a symlink")
    snapshot = build_v3_public_snapshot(source, now_ms=now_ms)
    import json
    payload = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_PUBLIC_SNAPSHOT_BYTES:
        raise ValueError("V3 public snapshot exceeds size limit")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o644)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return snapshot
