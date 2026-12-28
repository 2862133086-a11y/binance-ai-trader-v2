"""Read-only live Binance USD-M TradFi catalog probe.

The report is a public-data observation, not proof that a candidate's product
classification has been independently verified. No account endpoints,
credentials, signatures, or order APIs are used.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from urllib.request import urlopen
from urllib.error import HTTPError

from backend.market_data.binance_tradfi_catalog_runtime import (
    BASE_URL,
    EXCHANGE_INFO_PATH,
    REQUEST_TIMEOUT_SECONDS,
    _validate_full_exchange_info,
)
from backend.market_data.binance_tradfi_equity_catalog import build_catalog_snapshot
from backend.market_data.http_client import request_json


def build_live_probe_report(payload: dict, *, observed_at_ms: int) -> dict:
    if isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms <= 0:
        raise ValueError("observed_at_ms must be a positive integer")
    _validate_full_exchange_info(payload)
    snapshot = build_catalog_snapshot(payload, observed_at_ms=observed_at_ms)
    candidates = [
        {
            "symbol": item["symbol"],
            "contract_type": item["contract_type"],
            "status": item["status"],
            "tradable": item["tradable"],
            "base_asset": item["base_asset"],
            "quote_asset": item["quote_asset"],
            "margin_asset": item["margin_asset"],
            "settlement_asset": item["settlement_asset"],
            "underlying_type": item["underlying_type"],
            "underlying_subtype": item["underlying_subtype"],
            "classification_evidence": item["classification_evidence"],
        }
        for item in snapshot["symbols"]
        if (
            item["classification_candidate"]
            and item["contract_type"] in {"TRADIFI_PERPETUAL", "PERPETUAL"}
            and item["settlement_asset"] in {"USDT", "USDC"}
            and item["symbol"].endswith(item["settlement_asset"])
            and item["quote_asset"] == item["settlement_asset"]
            and item["margin_asset"] == item["settlement_asset"]
        )
    ]
    canonical = json.dumps(
        candidates, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
    subtype_counts = Counter(
        subtype
        for item in candidates
        for subtype in item["underlying_subtype"]
    )
    return {
        "status": "captured",
        "source": "binance_usdm_exchange_info_live_public",
        "source_endpoint": EXCHANGE_INFO_PATH,
        "server_time_ms": payload["serverTime"],
        "observed_at_ms": observed_at_ms,
        "exchange_info_symbol_count": len(payload["symbols"]),
        "non_coin_symbol_count": snapshot["count"],
        "equity_candidate_count": len(candidates),
        "underlying_subtype_counts": dict(sorted(subtype_counts.items())),
        "settlement_asset_counts": dict(sorted(Counter(
            item["settlement_asset"] for item in candidates
        ).items())),
        "equity_candidates": candidates,
        "candidate_report_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "classification_values_verified": False,
        "automatic_trading_allowed": False,
        "authenticated": False,
        "paper_only": True,
    }


def capture_live_probe_report(*, opener=urlopen, clock_ms=None) -> dict:
    observed_at_ms = int(time.time() * 1000) if clock_ms is None else clock_ms()
    if isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms <= 0:
        raise ValueError("clock_ms must return a positive integer")
    try:
        payload = request_json(
            BASE_URL + EXCHANGE_INFO_PATH,
            timeout=REQUEST_TIMEOUT_SECONDS,
            opener=opener,
        )
    except HTTPError as error:
        if error.code != 451:
            raise
        empty_candidates = json.dumps([], separators=(",", ":"))
        return {
            "status": "blocked_by_source_region_policy",
            "source": "binance_usdm_exchange_info_live_public",
            "source_endpoint": EXCHANGE_INFO_PATH,
            "http_status": 451,
            "observed_at_ms": observed_at_ms,
            "exchange_info_symbol_count": 0,
            "non_coin_symbol_count": 0,
            "equity_candidate_count": 0,
            "underlying_subtype_counts": {},
            "settlement_asset_counts": {},
            "equity_candidates": [],
            "candidate_report_sha256": hashlib.sha256(
                empty_candidates.encode("utf-8")
            ).hexdigest(),
            "reason": (
                "The official public endpoint returned HTTP 451 from this runner. "
                "No alternate endpoint, proxy, or source-region workaround was attempted."
            ),
            "classification_values_verified": False,
            "automatic_trading_allowed": False,
            "authenticated": False,
            "paper_only": True,
        }
    return build_live_probe_report(payload, observed_at_ms=observed_at_ms)


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Capture a sanitized read-only Binance USD-M equity-perpetual candidate report",
    )
    parser.add_argument("--output", required=True, help="Output JSON report path")
    args = parser.parse_args(argv)
    report = capture_live_probe_report()
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    print(json.dumps({
        "status": report["status"],
        "output": str(path),
        "http_status": report.get("http_status"),
        "server_time_ms": report.get("server_time_ms"),
        "exchange_info_symbol_count": report["exchange_info_symbol_count"],
        "non_coin_symbol_count": report["non_coin_symbol_count"],
        "equity_candidate_count": report["equity_candidate_count"],
        "reason": report.get("reason"),
        "underlying_subtype_counts": report["underlying_subtype_counts"],
        "candidate_report_sha256": report["candidate_report_sha256"],
        "classification_values_verified": False,
        "automatic_trading_allowed": False,
        "paper_only": True,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
