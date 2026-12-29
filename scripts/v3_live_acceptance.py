"""Run two isolated V3 public-market cycles to verify live data and order-book history.

This is an ephemeral GitHub Actions research check. It uses public Binance and
CoinGecko market data only, writes all state to the runner temp directory, and
never accesses account endpoints or submits orders.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

from backend.market_data.binance_v3_research_runtime import V3ResearchRuntime


def summarize(cycle: dict) -> dict:
    collection = cycle.get("collection")
    collected = collection.get("results") if isinstance(collection, dict) else {}
    if not isinstance(collected, dict):
        collected = {}
    history_counts: dict[str, int] = {}
    quality_passed = 0
    for item in collected.values():
        if not isinstance(item, dict):
            continue
        history = item.get("order_book_history")
        status = history.get("status", "missing") if isinstance(history, dict) else "missing"
        history_counts[status] = history_counts.get(status, 0) + 1
        quality = item.get("data_quality")
        quality_passed += int(
            isinstance(quality, dict) and quality.get("data_quality_passed") is True
        )
    shadow = cycle.get("shadow_scoring")
    shadow_results = shadow.get("results") if isinstance(shadow, dict) else {}
    if not isinstance(shadow_results, dict):
        shadow_results = {}
    eligible = sum(
        isinstance(item, dict) and item.get("shadow_eligible") is True
        for item in shadow_results.values()
    )
    universe = cycle.get("universe")
    market_cap_filter = cycle.get("market_cap_filter")
    return {
        "status": cycle.get("status"),
        "reason": cycle.get("reason"),
        "universe_status": universe.get("status") if isinstance(universe, dict) else None,
        "universe_reason": universe.get("reason") if isinstance(universe, dict) else None,
        "universe_source_message": universe.get("source_message") if isinstance(universe, dict) else None,
        "market_cap_filter_reason": market_cap_filter.get("reason") if isinstance(market_cap_filter, dict) else None,
        "market_cap_filter_status": cycle.get("market_cap_filter_status"),
        "all_market_cap_mappings_verified": cycle.get("all_market_cap_mappings_verified"),
        "candidate_count": cycle.get("candidate_count", 0),
        "ready_count": cycle.get("ready_count", 0),
        "collection_status": collection.get("status") if isinstance(collection, dict) else None,
        "collected_symbol_count": len(collected),
        "data_quality_passed_count": quality_passed,
        "order_book_history_status_counts": history_counts,
        "shadow_scored_count": shadow.get("scored_count", 0) if isinstance(shadow, dict) else 0,
        "shadow_eligible_count": eligible,
        "research_only": cycle.get("research_only") is True,
        "trading_enabled": cycle.get("trading_enabled"),
        "production_ranking_enabled": cycle.get("production_ranking_enabled"),
        "shadow_scoring_invoked": cycle.get("shadow_scoring_invoked") is True,
    }



def validate_report(report: dict) -> None:
    """Enforce complete mapping, collection, quality and history gates."""
    cycles = report.get("cycles")
    if not isinstance(cycles, list) or len(cycles) != 2:
        raise RuntimeError("V3 acceptance requires exactly two research cycles")
    first, second = cycles

    for index, cycle in enumerate(cycles, start=1):
        count = cycle.get("candidate_count")
        if (
            cycle.get("market_cap_filter_status") != "passed"
            or cycle.get("all_market_cap_mappings_verified") is not True
            or isinstance(count, bool)
            or not isinstance(count, int)
            or not 1 <= count <= 20
            or cycle.get("collected_symbol_count") != count
            or cycle.get("research_only") is not True
            or cycle.get("trading_enabled") is not False
        ):
            raise RuntimeError(
                f"V3 cycle {index} failed market-cap, universe, collection-size or safety validation"
            )

    first_count = first["candidate_count"]
    if first.get("order_book_history_status_counts") != {
        "baseline_pending": first_count
    }:
        raise RuntimeError(
            "V3 cycle 1 must establish a fresh order-book history baseline for every candidate"
        )

    second_count = second["candidate_count"]
    if (
        second.get("collection_status") != "success"
        or second.get("ready_count") != second_count
        or second.get("data_quality_passed_count") != second_count
        or second.get("order_book_history_status_counts") != {"success": second_count}
        or second.get("shadow_scored_count") != second_count
        or second.get("shadow_scoring_invoked") is not True
    ):
        raise RuntimeError(
            "V3 cycle 2 failed complete collection, per-symbol data-quality, "
            "historical-order-book or shadow-scoring validation"
        )

    safety = report.get("safety")
    if not isinstance(safety, dict) or any(
        safety.get(key) is not False
        for key in (
            "account_endpoints_used",
            "private_api_credentials_used",
            "orders_submitted",
            "v2_2_production_modified",
            "v3_production_deployed",
        )
    ):
        raise RuntimeError("V3 acceptance safety attestations are missing or unsafe")

def main() -> int:
    with tempfile.TemporaryDirectory(prefix="v3-live-acceptance-") as temporary:
        root = Path(temporary)
        os.environ["V3_ORDER_BOOK_HISTORY_DB_PATH"] = str(root / "order_book_history.sqlite3")
        runtime = V3ResearchRuntime(
            output_path=root / "latest.json",
            history_output_path=root / "history.jsonl",
            interval_seconds=300,
            limit=20,
            min_quote_volume_usdt=5_000_000,
            ready_timeout_seconds=25,
        )

        first_started = time.monotonic()
        first = runtime.run_cycle()
        shutil.copyfile(root / "latest.json", root / "cycle-1.json")
        wait_seconds = max(0.0, 310.0 - (time.monotonic() - first_started))
        time.sleep(wait_seconds)

        second = runtime.run_cycle()
        shutil.copyfile(root / "latest.json", root / "cycle-2.json")

        report = {
            "mode": "ephemeral_public_market_research_only",
            "cycles": [summarize(first), summarize(second)],
            "safety": {
                "account_endpoints_used": False,
                "private_api_credentials_used": False,
                "orders_submitted": False,
                "v2_2_production_modified": False,
                "v3_production_deployed": False,
            },
        }
        (root / "v3_live_report.json").write_text(
            json.dumps(report, ensure_ascii=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(report, ensure_ascii=True, indent=2))

        # Preserve sanitized diagnostics even when live public data validation fails.
        destination = Path.cwd() / "v3-live-acceptance-artifacts"
        destination.mkdir(exist_ok=True)
        for name in (
            "cycle-1.json",
            "cycle-2.json",
            "history.jsonl",
            "order_book_history.sqlite3",
            "v3_live_report.json",
        ):
            source = root / name
            if source.exists():
                shutil.copyfile(source, destination / name)

        validate_report(report)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
