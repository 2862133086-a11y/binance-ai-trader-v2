"""Safe, bounded public snapshot for the read-only altcoin dashboard."""

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile


_MAX_RESULTS = 20
_MAX_SNAPSHOT_BYTES = 256 * 1024
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,26}USDT$")
_STAGE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_ALLOWED_STATUSES = {"success", "partial", "error"}


def _finite_number(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or abs(value) > 1e15
    ):
        return None
    return value


def _safe_timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat()


def _safe_liquidity_impact(raw):
    """Publish only bounded numeric impact summaries; keep grade unrated."""
    if not isinstance(raw, dict) or raw.get("status") != "success":
        return {"status": "unavailable", "quality": "unrated", "impact_by_notional": []}
    rows = raw.get("impact_by_notional")
    if not isinstance(rows, list):
        rows = []
    safe_rows = []
    for row in rows[:8]:
        if not isinstance(row, dict):
            continue
        amount = _finite_number(row.get("notional_usdt"))
        if amount is None or amount <= 0 or amount > 1_000_000:
            continue
        safe_sides = {}
        for side in ("buy", "sell"):
            value = row.get(side)
            if not isinstance(value, dict):
                value = {}
            safe_sides[side] = {
                "complete": value.get("complete") is True,
                "slippage_bps": _finite_number(value.get("slippage_bps")),
                "filled_quote_usdt": _finite_number(value.get("filled_quote_usdt")),
                "unfilled_quote_usdt": _finite_number(value.get("unfilled_quote_usdt")),
            }
        safe_rows.append({"notional_usdt": amount, **safe_sides})
    return {
        "status": "success",
        "quality": "unrated",
        "snapshot_age_ms": min(max(raw.get("snapshot_age_ms", 0), 0), 300000)
        if isinstance(raw.get("snapshot_age_ms"), int)
        and not isinstance(raw.get("snapshot_age_ms"), bool) else None,
        "impact_by_notional": safe_rows,
    }


def build_public_snapshot(record):
    """Return a strict field allowlist; never copy arbitrary source fields."""
    if not isinstance(record, dict):
        raise ValueError("扫描记录格式无效")
    scanned_at = _safe_timestamp(record.get("scanned_at"))
    result = record.get("result")
    if scanned_at is None or not isinstance(result, dict):
        raise ValueError("扫描记录缺少有效时间或结果")

    status = result.get("status")
    if not isinstance(status, str) or status not in _ALLOWED_STATUSES:
        status = "error"

    raw_results = result.get("results", [])
    if not isinstance(raw_results, list):
        raw_results = []
    public_results = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        if (
            not isinstance(symbol, str)
            or not _SYMBOL_RE.fullmatch(symbol)
            or not symbol.endswith("USDT")
        ):
            continue
        market = item.get("market_context")
        if not isinstance(market, dict) or market.get("underlying_type") != "COIN":
            # The public research feed is crypto-only. Enforce the contract
            # classification again at publication, even if an upstream caller
            # bypasses the scanner's Binance metadata filter.
            continue
        stage = item.get("stage")
        if not isinstance(stage, str) or not _STAGE_RE.fullmatch(stage):
            stage = "unknown"
        v2 = item.get("anomaly_v2")
        if not isinstance(v2, dict):
            v2 = {}
        v2_status = v2.get("status")
        if v2_status not in {"success", "incomplete", "stale_data", "invalid_data"}:
            v2_status = "incomplete"
        allowed_components = {
            "volume_anomaly",
            "price_relative_strength",
            "open_interest_change",
            "taker_flow",
            "order_book_depth_spread",
            "volatility_breakout",
            "ma_deviation",
            "three_day_quote_volume_expansion",
        }
        raw_components = v2.get("score_components")
        score_components = {
            key: _finite_number(raw_components.get(key))
            for key in allowed_components
        } if isinstance(raw_components, dict) else {}
        order_book_context = item.get("order_book_context")
        if not isinstance(order_book_context, dict):
            order_book_context = {}
        order_book_metrics = order_book_context.get("metrics")
        if not isinstance(order_book_metrics, dict):
            order_book_metrics = {}
        liquidity_quality = order_book_context.get("liquidity_quality")
        if liquidity_quality not in {"good", "fair", "poor"}:
            liquidity_quality = "unrated"

        public_item = {
            "symbol": symbol,
            "underlying_type": (
                market.get("underlying_type")
                if isinstance(market.get("underlying_type"), str)
                else None
            ),
            "status": item.get("status")
            if isinstance(item.get("status"), str)
            and item.get("status") in {"success", "error"}
            else "error",
            "stage": stage,
            "anomaly_score": _finite_number(item.get("anomaly_score")),
            "anomaly_v2": {
                "status": v2_status,
                "model_version": "2.2" if v2.get("model_version") == "2.2" else None,
                "anomaly_score": (
                    _finite_number(v2.get("anomaly_score"))
                    if v2_status == "success" and v2.get("ranking_eligible") is True else None
                ),
                "raw_score": _finite_number(v2.get("raw_score")),
                "final_score": _finite_number(v2.get("final_score")),
                "overall_grade": (
                    v2.get("overall_grade")
                    if v2.get("overall_grade") in {"S", "A", "B", "C", "D"} else None
                ),
                "data_quality_deduction": _finite_number(v2.get("data_quality_deduction")),
                "data_quality_grade": (
                    v2.get("data_quality_grade")
                    if v2.get("data_quality_grade") in {"A", "B", "C", "D"} else "D"
                ),
                "ranking_eligible": v2.get("ranking_eligible") is True,
                "data_quality_issues": [
                    issue for issue in v2.get("data_quality_issues", [])
                    if issue in {
                        "critical_source_anomaly", "critical_metric_missing",
                        "noncritical_metric_incomplete", "non_core_delay",
                        "multiple_non_core_delays", "market_anomaly",
                        "trade_kline_mismatch", "source_unverified",
                        "suspected_manipulation",
                    }
                ] if isinstance(v2.get("data_quality_issues"), list) else [],
                "direction": (
                    v2.get("direction")
                    if v2.get("direction") in {"up", "down", "neutral"}
                    else "unknown"
                ),
                "score_components": score_components,
                "factor_metrics": {
                    key: _finite_number(v2.get("factor_metrics", {}).get(key))
                    for key in {
                        "volume_ratio", "volume_change_ratio", "price_change_percent",
                        "relative_strength_percent", "open_interest_change_percent",
                        "taker_buy_ratio", "order_book_depth_change_percent",
                        "spread_change_percent", "realized_volatility_ratio",
                        "range_breakout_percent", "ma20_deviation_percent",
                        "ma50_deviation_percent", "three_day_quote_volume_ratio",
                    }
                } if isinstance(v2.get("factor_metrics"), dict) else {},
                "direction_method": (
                    v2.get("direction_method")
                    if v2.get("direction_method") == "ma20_slope_over_1h_using_closed_5m_bars"
                    else None
                ),
                "missing_metrics": [
                    key for key in v2.get("missing_metrics", [])
                    if isinstance(key, str) and key in {
                        "price_change_percent", "realized_volatility_ratio",
                        "volume_ratio", "volume_change_ratio", "relative_strength_percent",
                        "open_interest_change_percent", "taker_buy_ratio",
                        "order_book_depth_change_percent", "spread_change_percent",
                        "ma20_deviation_percent", "ma50_deviation_percent",
                        "range_breakout_percent", "three_day_quote_volume_ratio",
                        "taker_buy_base_volume", "price_volume_timestamp",
                        "nonzero_volatility_or_volume_baseline",
                    }
                ] if isinstance(v2.get("missing_metrics"), list) else [],
                "missing_timestamps": [
                    key for key in v2.get("missing_timestamps", [])
                    if key in {"price_volume", "open_interest", "order_book", "quote_volume_3d"}
                ] if isinstance(v2.get("missing_timestamps"), list) else [],
            },
            "liquidity": {
                "quality": liquidity_quality,
                "spread_bps": _finite_number(order_book_metrics.get("current_spread_bps")),
                "depth_usdt": _finite_number(order_book_metrics.get("current_depth_usdt")),
                "depth_change_percent": _finite_number(
                    order_book_metrics.get("order_book_depth_change_percent")
                ),
                "spread_change_percent": _finite_number(
                    order_book_metrics.get("spread_change_percent")
                ),
                "book_imbalance": _finite_number(order_book_metrics.get("book_imbalance")),
                "impact": _safe_liquidity_impact(item.get("liquidity_impact")),
            },
            "alert": item.get("status") == "success" and item.get("alert") is True,
            "early_move_detected": item.get("early_move_detected") is True,
            "pump_detected": item.get("pump_detected") is True,
            "exhaustion_signal": item.get("exhaustion_signal") is True,
            "reversal_confirmed": item.get("reversal_confirmed") is True,
            "market": {
                "last_price": _finite_number(market.get("last_price")),
                "price_change_percent": _finite_number(
                    market.get("price_change_percent")
                ),
                "quote_volume": _finite_number(market.get("quote_volume")),
                "volume_change_ratio": _finite_number(market.get("volume_change_ratio")),
            },
        }
        public_results.append(public_item)

    # Rank all valid public records before applying the output cap. Otherwise,
    # an early low-scoring record could crowd a later high-scoring anomaly out.
    public_results.sort(
        key=lambda item: (
            item["anomaly_score"] is None,
            -item["anomaly_score"] if item["anomaly_score"] is not None else 0,
            item["symbol"],
        )
    )
    public_results = public_results[:_MAX_RESULTS]

    def safe_count(key):
        value = result.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int):
            return 0
        return min(max(value, 0), 1000000)

    # Aggregate diagnostics are computed over the full scan result before the
    # public top-20 display cap is applied. Only fixed, non-sensitive counters
    # are published; per-symbol details remain under the existing strict allowlist.
    source_results = result.get("results") if isinstance(result.get("results"), list) else []
    v2_rows = [
        item.get("anomaly_v2") for item in source_results
        if isinstance(item, dict) and isinstance(item.get("anomaly_v2"), dict)
    ]
    status_counts = {
        key: 0 for key in ("success", "incomplete", "stale_data", "invalid_data", "other")
    }
    grade_counts = {key: 0 for key in ("S", "A", "B", "C", "D")}
    quality_counts = {key: 0 for key in ("A", "B", "C", "D")}
    quote_volume_counts = {"success": 0, "incomplete": 0, "missing": 0}
    eligible_count = 0
    scored_count = 0
    for item, v2 in zip(
        (row for row in source_results if isinstance(row, dict) and isinstance(row.get("anomaly_v2"), dict)),
        v2_rows,
    ):
        status_key = v2.get("status")
        status_counts[status_key if status_key in status_counts else "other"] += 1
        grade = v2.get("overall_grade")
        if grade in grade_counts:
            grade_counts[grade] += 1
        quality = v2.get("data_quality_grade")
        quality_counts[quality if quality in quality_counts else "D"] += 1
        eligible_count += int(v2.get("ranking_eligible") is True)
        score = _finite_number(v2.get("anomaly_score"))
        scored_count += int(score is not None)
        quote_source = item.get("three_day_quote_volume")
        quote_status = quote_source.get("status") if isinstance(quote_source, dict) else None
        quote_key = "success" if quote_status == "success" else (
            "incomplete" if quote_status in {"incomplete", "invalid_data"} else "missing"
        )
        quote_volume_counts[quote_key] += 1

    # Score diagnostics are aggregate-only and use the full scan result,
    # never the top-20 public display list. Component values are bounded by
    # the V2.2 weight table before inclusion.
    component_weights = {
        "volume_anomaly": 14.0,
        "price_relative_strength": 10.0,
        "open_interest_change": 12.0,
        "taker_flow": 13.0,
        "order_book_depth_spread": 10.0,
        "volatility_breakout": 12.0,
        "ma_deviation": 10.0,
        "three_day_quote_volume_expansion": 19.0,
    }
    raw_scores = []
    final_scores = []
    component_samples = {key: [] for key in component_weights}
    direction_counts = {"up": 0, "down": 0, "neutral": 0, "unknown": 0}
    full_scan_alert_count = 0
    for row in source_results:
        if not isinstance(row, dict):
            continue
        full_scan_alert_count += int(row.get("status") == "success" and row.get("alert") is True)
        v2 = row.get("anomaly_v2")
        if not isinstance(v2, dict):
            continue
        direction = v2.get("direction")
        direction_counts[direction if direction in {"up", "down", "neutral"} else "unknown"] += 1
        if v2.get("status") != "success":
            continue
        raw_score = _finite_number(v2.get("raw_score"))
        final_score = _finite_number(v2.get("final_score"))
        if raw_score is not None and 0 <= raw_score <= 100:
            raw_scores.append(float(raw_score))
        if final_score is not None and 0 <= final_score <= 100:
            final_scores.append(float(final_score))
        components = v2.get("score_components")
        if not isinstance(components, dict):
            continue
        for key, maximum in component_weights.items():
            value = _finite_number(components.get(key))
            if value is not None and 0 <= value <= maximum:
                component_samples[key].append(float(value))

    def score_summary(values):
        ordered = sorted(values)
        count = len(ordered)
        if not count:
            return {"count": 0, "mean": None, "median": None, "min": None, "max": None,
                    "buckets": {"0_19": 0, "20_39": 0, "40_59": 0, "60_79": 0, "80_100": 0}}
        middle = count // 2
        median = ordered[middle] if count % 2 else (ordered[middle - 1] + ordered[middle]) / 2
        buckets = {"0_19": 0, "20_39": 0, "40_59": 0, "60_79": 0, "80_100": 0}
        for value in ordered:
            bucket = "0_19" if value < 20 else "20_39" if value < 40 else (
                "40_59" if value < 60 else "60_79" if value < 80 else "80_100"
            )
            buckets[bucket] += 1
        return {
            "count": count,
            "mean": round(math.fsum(ordered) / count, 2),
            "median": round(median, 2),
            "min": round(ordered[0], 2),
            "max": round(ordered[-1], 2),
            "buckets": buckets,
        }

    component_stats = {}
    for key, maximum in component_weights.items():
        values = component_samples[key]
        count = len(values)
        component_stats[key] = {
            "weight": maximum,
            "count": count,
            "mean": round(math.fsum(values) / count, 2) if count else None,
            "mean_percent_of_weight": round(math.fsum(values) / count / maximum * 100, 2) if count else None,
            "min": round(min(values), 2) if count else None,
            "max": round(max(values), 2) if count else None,
            "zero_score_count": sum(value <= 0.005 for value in values),
            "full_score_count": sum(value >= maximum - 0.005 for value in values),
        }

    snapshot = {
        "schema_version": 2,
        "scanned_at": scanned_at,
        "published_at": datetime.now(timezone.utc).isoformat(),
        "iteration": min(max(record.get("iteration", 0), 0), 1000000000)
        if isinstance(record.get("iteration"), int)
        and not isinstance(record.get("iteration"), bool)
        else 0,
        "status": status,
        "scanned": safe_count("scanned"),
        "candidate_count": safe_count("candidate_count"),
        "error_count": safe_count("error_count"),
        "leverage_context_error_count": safe_count(
            "leverage_context_error_count"
        ),
        "alert_count": sum(item["alert"] for item in public_results),
        "diagnostics": {
            "source_result_count": len(source_results),
            "v2_result_count": len(v2_rows),
            "scored_count": scored_count,
            "ranking_eligible_count": eligible_count,
            "status_counts": status_counts,
            "overall_grade_counts": grade_counts,
            "data_quality_grade_counts": quality_counts,
            "three_day_quote_volume_status_counts": quote_volume_counts,
            "raw_score_distribution": score_summary(raw_scores),
            "final_score_distribution": score_summary(final_scores),
            "score_component_stats": component_stats,
            "direction_counts": direction_counts,
            "full_scan_alert_count": full_scan_alert_count,
        },
        "results": public_results,
        "research_only": True,
        "trading_enabled": False,
    }
    encoded = json.dumps(
        snapshot,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded) > _MAX_SNAPSHOT_BYTES:
        raise ValueError("公开研究快照超过容量限制")
    return snapshot


def write_public_snapshot(record, output_path):
    """Atomically publish a bounded JSON snapshot with public read permissions."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = build_public_snapshot(record)
    encoded = json.dumps(
        snapshot,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_path, 0o644)
        os.replace(temporary_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return snapshot
