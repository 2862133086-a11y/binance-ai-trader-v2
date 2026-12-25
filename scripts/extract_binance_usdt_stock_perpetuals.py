"""Extract all Binance USD-M USDT-settled individual-equity perpetual candidates.

Public read-only endpoint only. No API key, account endpoint or order operation.
"""
from __future__ import annotations

import argparse
import json
import time
from urllib.request import urlopen

from backend.market_data.binance_tradfi_equity_catalog import (
    discover_usdt_individual_stock_perpetuals,
)
from backend.market_data.binance_tradfi_catalog_runtime import (
    BASE_URL,
    EXCHANGE_INFO_PATH,
    REQUEST_TIMEOUT_SECONDS,
    _validate_full_exchange_info,
)
from backend.market_data.http_client import request_json


def extract_live_stock_contracts(*, opener=urlopen, clock_ms=None) -> dict:
    started = time.monotonic()
    captured_at_ms = int(time.time() * 1000) if clock_ms is None else clock_ms()
    if isinstance(captured_at_ms, bool) or not isinstance(captured_at_ms, int) or captured_at_ms <= 0:
        raise ValueError("clock_ms must return a positive integer")
    payload = request_json(
        BASE_URL + EXCHANGE_INFO_PATH,
        timeout=REQUEST_TIMEOUT_SECONDS,
        opener=opener,
    )
    _validate_full_exchange_info(payload)
    contracts = discover_usdt_individual_stock_perpetuals(payload)
    rows = []
    for item in contracts:
        rows.append({
            "symbol": item.symbol,
            "pair": item.pair,
            "underlying_asset": item.base_asset,
            "quote_asset": item.quote_asset,
            "margin_asset": item.margin_asset,
            "settlement_asset": item.settlement_asset,
            "settlement_asset_source": item.settlement_asset_source,
            "liquidation_fee_rate": item.liquidation_fee_rate,
            "market_take_bound": item.market_take_bound,
            "status": item.status,
            "tradable": item.tradable,
            "contract_type": item.contract_type,
            "underlying_type": item.underlying_type,
            "underlying_subtype": list(item.underlying_subtype),
            "onboard_date_ms": item.onboard_date_ms,
            "filters": list(item.raw_filters),
            "classification_evidence": item.classification_evidence,
            "account_or_region_access_verified": False,
            "automatic_trading_allowed": False,
            "paper_only": True,
        })
    return {
        "status": "success",
        "source": "binance_public_usdm_exchange_info",
        "endpoint": EXCHANGE_INFO_PATH,
        "captured_at_ms": captured_at_ms,
        "exchange_server_time_ms": payload["serverTime"],
        "exchange_timezone": payload["timezone"],
        "authenticated": False,
        "read_only": True,
        "scope": {
            "contract_type": "USDⓈ-M perpetual",
            "quote_asset": "USDT",
            "margin_asset": "USDT",
            "settlement_asset": "USDT",
            "underlying": "individual equity",
            "excluded": ["USDC", "ETF", "ETN", "fund", "index", "commodity", "forex", "spot"],
        },
        "count": len(rows),
        "tradable_count": sum(row["tradable"] for row in rows),
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        "contracts": rows,
        "classification_note": (
            "Exchange metadata candidates only. Confirm subtype semantics and live "
            "contract details before enabling any contract; this output never authorizes trading."
        ),
        "automatic_trading_allowed": False,
        "paper_only": True,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Optional JSON output file")
    args = parser.parse_args(argv)
    result = extract_live_stock_contracts()
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        from pathlib import Path
        Path(args.output).write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
