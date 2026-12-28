"""Offline forward-outcome evaluation for altcoin anomaly v2 (research-only).

Reads private scan-history JSONL files and matches each eligible score with the
first same-symbol observation at or after each requested horizon. It never
interpolates, backfills, fetches live data, or emits trading instructions.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from datetime import datetime
import json
import math
from pathlib import Path
import statistics
import sys

HORIZONS_MINUTES = (5, 15, 60, 240)
SCORE_BANDS = (
    (0.0, 10.0, "0-10"),
    (10.0, 20.0, "10-20"),
    (20.0, 40.0, "20-40"),
    (40.0, 60.0, "40-60"),
    (60.0, 100.000001, "60-100"),
)


def _timestamp_ms(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return int(parsed.timestamp() * 1000)


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def load_observations(paths):
    """Load only COIN, successful v2 score and valid public last-price fields."""
    observations = {}
    records_read = 0
    invalid_records = 0
    for raw_path in paths:
        path = Path(raw_path)
        with path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                records_read += 1
                try:
                    record = json.loads(line)
                    timestamp = _timestamp_ms(record.get("scanned_at"))
                    result = record.get("result")
                    if timestamp is None or not isinstance(result, dict):
                        invalid_records += 1
                        continue
                    items = result.get("results")
                    if not isinstance(items, list):
                        invalid_records += 1
                        continue
                    for item in items:
                        if not isinstance(item, dict) or item.get("status") != "success":
                            continue
                        market = item.get("market_context")
                        score = item.get("anomaly_v2")
                        symbol = item.get("symbol")
                        if (
                            not isinstance(market, dict)
                            or market.get("underlying_type") != "COIN"
                            or not isinstance(symbol, str)
                            or not symbol.endswith("USDT")
                            or not isinstance(score, dict)
                            or score.get("status") != "success"
                            or score.get("model_version") != 2
                            or score.get("direction") not in {"up", "down", "neutral"}
                            or not _finite(score.get("anomaly_score"))
                            or not 0 <= float(score["anomaly_score"]) <= 100
                            or not _finite(market.get("last_price"))
                            or float(market["last_price"]) <= 0
                        ):
                            continue
                        key = (symbol, timestamp)
                        # A repeated symbol/time pair is one observation. Keep
                        # the first occurrence so file ordering cannot inflate n.
                        if key not in observations:
                            observations[key] = {
                                "symbol": symbol,
                                "timestamp_ms": timestamp,
                                "price": float(market["last_price"]),
                                "score": float(score["anomaly_score"]),
                                "direction": score["direction"],
                            }
                except (json.JSONDecodeError, TypeError, AttributeError, OverflowError):
                    invalid_records += 1
    by_symbol = {}
    for item in observations.values():
        by_symbol.setdefault(item["symbol"], []).append(item)
    for items in by_symbol.values():
        items.sort(key=lambda item: item["timestamp_ms"])
    return by_symbol, {
        "records_read": records_read,
        "invalid_records": invalid_records,
        "unique_observations": len(observations),
    }


def _summarize(samples):
    if not samples:
        return {
            "sample_count": 0,
            "mean_forward_return_percent": None,
            "median_forward_return_percent": None,
            "mean_absolute_forward_return_percent": None,
            "directional_sample_count": 0,
            "directional_accuracy_percent": None,
            "mean_direction_adjusted_return_percent": None,
        }
    returns = [sample["forward_return_percent"] for sample in samples]
    directional = [
        sample for sample in samples if sample["direction"] in {"up", "down"}
    ]
    correct = [
        sample for sample in directional
        if (
            sample["forward_return_percent"] > 0
            if sample["direction"] == "up"
            else sample["forward_return_percent"] < 0
        )
    ]
    adjusted = [
        sample["forward_return_percent"]
        * (1.0 if sample["direction"] == "up" else -1.0)
        for sample in directional
    ]
    return {
        "sample_count": len(samples),
        "mean_forward_return_percent": round(statistics.fmean(returns), 6),
        "median_forward_return_percent": round(statistics.median(returns), 6),
        "mean_absolute_forward_return_percent": round(
            statistics.fmean(abs(value) for value in returns), 6
        ),
        "directional_sample_count": len(directional),
        "directional_accuracy_percent": (
            round(len(correct) / len(directional) * 100.0, 4)
            if directional else None
        ),
        "mean_direction_adjusted_return_percent": (
            round(statistics.fmean(adjusted), 6) if adjusted else None
        ),
    }


def evaluate_observations(by_symbol, max_lateness_seconds=300):
    """Evaluate 5m/15m/1h/4h forward returns without look-ahead matching."""
    if (
        isinstance(max_lateness_seconds, bool)
        or not isinstance(max_lateness_seconds, int)
        or not 0 <= max_lateness_seconds <= 3600
    ):
        raise ValueError("max_lateness_seconds必须是0到3600之间的整数")

    timelines = {
        symbol: (
            items,
            [item["timestamp_ms"] for item in items],
        )
        for symbol, items in by_symbol.items()
    }
    entries = [
        item for items in by_symbol.values() for item in items
    ]
    entries.sort(key=lambda item: (item["timestamp_ms"], item["symbol"]))
    horizon_samples = {minutes: [] for minutes in HORIZONS_MINUTES}
    unmatched = {str(minutes): 0 for minutes in HORIZONS_MINUTES}

    for entry in entries:
        items, timestamps = timelines[entry["symbol"]]
        for minutes in HORIZONS_MINUTES:
            target = entry["timestamp_ms"] + minutes * 60_000
            index = bisect_left(timestamps, target)
            if index >= len(items):
                unmatched[str(minutes)] += 1
                continue
            future = items[index]
            if future["timestamp_ms"] - target > max_lateness_seconds * 1000:
                unmatched[str(minutes)] += 1
                continue
            change = (future["price"] / entry["price"] - 1.0) * 100.0
            horizon_samples[minutes].append({
                "symbol": entry["symbol"],
                "timestamp_ms": entry["timestamp_ms"],
                "score": entry["score"],
                "direction": entry["direction"],
                "forward_return_percent": change,
            })

    horizons = {}
    for minutes, samples in horizon_samples.items():
        bands = {}
        for lower, upper, label in SCORE_BANDS:
            band_samples = [
                sample for sample in samples
                if lower <= sample["score"] < upper
            ]
            bands[label] = _summarize(band_samples)
        horizons[f"{minutes}m"] = {
            **_summarize(samples),
            "unmatched_entries": unmatched[str(minutes)],
            "score_bands": bands,
        }

    return {
        "schema_version": 1,
        "research_only": True,
        "trading_enabled": False,
        "method": {
            "entry_time": "scan scanned_at (proxy; exact ticker quote timestamp is not stored)",
            "entry_price": "market_context.last_price",
            "future_match": "first same-symbol scan at or after the target horizon",
            "max_lateness_seconds": max_lateness_seconds,
            "interpolation": False,
            "backfill": False,
            "unmatched_samples": "excluded, never imputed",
            "directional_accuracy": "strict sign match; neutral excluded",
            "overlapping_samples": "allowed; observations are not statistically independent",
        },
        "source": {
            "symbols": len(by_symbol),
            "unique_observations": len(entries),
        },
        "horizons": horizons,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Offline research-only evaluation of altcoin anomaly v2."
    )
    parser.add_argument(
        "history_files", nargs="+",
        help="Private scan-history JSONL file(s), including rotated backups if available.",
    )
    parser.add_argument(
        "--max-lateness-seconds", type=int, default=300,
        help="Maximum allowed delay after each target horizon (default: 300).",
    )
    parser.add_argument("--output", help="Optional JSON output path; defaults to stdout.")
    args = parser.parse_args(argv)

    try:
        by_symbol, load_stats = load_observations(args.history_files)
        report = evaluate_observations(
            by_symbol, max_lateness_seconds=args.max_lateness_seconds
        )
        report["load"] = load_stats
        encoded = json.dumps(
            report, ensure_ascii=False, allow_nan=False, indent=2
        ) + "\n"
        if args.output:
            Path(args.output).write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        return 0
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
