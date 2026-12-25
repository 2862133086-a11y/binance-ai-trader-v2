"""Read-only public Binance TradFi contract directory refresh.

This runtime uses the complete, unauthenticated USD-M exchangeInfo endpoint.
It never requests user data, signs requests or submits orders.
"""
from __future__ import annotations

import time
from urllib.request import urlopen

from backend.market_data.binance_tradfi_equity_catalog import build_catalog_snapshot
from backend.market_data.binance_tradfi_equity_catalog_store import TradFiCatalogStore
from backend.market_data.http_client import request_json


BASE_URL = "https://fapi.binance.com"
EXCHANGE_INFO_PATH = "/fapi/v1/exchangeInfo"
REQUEST_TIMEOUT_SECONDS = 10


def _validate_full_exchange_info(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise ValueError("Binance exchangeInfo payload must be an object")
    if not isinstance(payload.get("symbols"), list):
        raise ValueError("Binance exchangeInfo response is missing the full symbols array")
    server_time = payload.get("serverTime")
    if isinstance(server_time, bool) or not isinstance(server_time, int) or server_time <= 0:
        raise ValueError("Binance exchangeInfo response is missing serverTime")
    if not isinstance(payload.get("timezone"), str) or not payload["timezone"]:
        raise ValueError("Binance exchangeInfo response is missing timezone")
    for field in ("rateLimits", "exchangeFilters", "assets"):
        if not isinstance(payload.get(field), list):
            raise ValueError(f"Binance exchangeInfo response is missing {field}")


def build_sanitized_live_fixture(
    payload: dict, *, symbols: list[str], captured_at_ms: int,
) -> dict:
    """Build a deterministic, public-field-only fixture from a captured live response."""
    import hashlib
    import json

    _validate_full_exchange_info(payload)
    if (
        not isinstance(symbols, list) or not symbols
        or any(not isinstance(item, str) or not item or item != item.strip().upper() for item in symbols)
    ):
        raise ValueError("symbols must be a nonempty list of uppercase contract symbols")
    if isinstance(captured_at_ms, bool) or not isinstance(captured_at_ms, int) or captured_at_ms <= 0:
        raise ValueError("captured_at_ms is invalid")
    by_symbol = {}
    for item in payload["symbols"]:
        if isinstance(item, dict) and isinstance(item.get("symbol"), str):
            by_symbol[item["symbol"]] = item
    missing = sorted(set(symbols) - set(by_symbol))
    if missing:
        raise ValueError("captured response is missing requested symbols: " + ",".join(missing))
    public_fields = (
        "symbol", "pair", "contractType", "status", "baseAsset", "quoteAsset",
        "marginAsset", "underlyingType", "underlyingSubType", "onboardDate",
        "deliveryDate", "filters", "orderTypes", "timeInForce",
        "liquidationFee", "marketTakeBound",
    )
    selected = []
    for symbol in sorted(set(symbols)):
        raw = by_symbol[symbol]
        selected.append({
            field: raw[field] for field in public_fields if field in raw
        })
    canonical = json.dumps(selected, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return {
        "_fixture_provenance": "sanitized live public Binance USD-M exchangeInfo capture",
        "_source_endpoint": EXCHANGE_INFO_PATH,
        "_captured_at_ms": captured_at_ms,
        "_selected_symbols": sorted(set(symbols)),
        "_selected_payload_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "symbols": selected,
    }


def capture_sanitized_live_fixture(
    *, symbols: list[str], output_path: str, opener=urlopen, clock_ms=None,
) -> dict:
    """Fetch public exchangeInfo and atomically write a sanitized live fixture."""
    import json
    from pathlib import Path

    now = int(time.time() * 1000) if clock_ms is None else clock_ms()
    if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
        raise ValueError("clock_ms must return a positive integer")
    if not isinstance(output_path, str) or not output_path.strip():
        raise ValueError("output_path is required")
    payload = request_json(
        BASE_URL + EXCHANGE_INFO_PATH,
        timeout=REQUEST_TIMEOUT_SECONDS,
        opener=opener,
        budget=None,
    )
    fixture = build_sanitized_live_fixture(
        payload, symbols=symbols, captured_at_ms=now,
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return {
        "status": "fixture_written",
        "path": str(path),
        "symbol_count": len(fixture["symbols"]),
        "payload_sha256": fixture["_selected_payload_sha256"],
        "source_endpoint": EXCHANGE_INFO_PATH,
        "authenticated": False,
        "paper_only": True,
    }


def refresh_tradfi_catalog(
    store: TradFiCatalogStore, *, opener=urlopen, clock_ms=None,
) -> dict:
    if not isinstance(store, TradFiCatalogStore):
        raise ValueError("store must be TradFiCatalogStore")
    now = int(time.time() * 1000) if clock_ms is None else clock_ms()
    if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
        raise ValueError("clock_ms must return a positive integer")
    url = BASE_URL + EXCHANGE_INFO_PATH
    payload = request_json(
        url, timeout=REQUEST_TIMEOUT_SECONDS, opener=opener, budget=None,
    )
    _validate_full_exchange_info(payload)
    snapshot = build_catalog_snapshot(payload, observed_at_ms=now)
    result = store.append_snapshot(snapshot, observed_at_ms=now, complete=True)
    return {
        **result,
        "source_endpoint": EXCHANGE_INFO_PATH,
        "authenticated": False,
        "full_directory_request": True,
        "candidate_count": snapshot["count"],
        "classification_values_verified": snapshot["classification_values_verified"],
        "automatic_trading_allowed": False,
        "paper_only": True,
    }


def main(argv=None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Refresh Binance TradFi perpetual catalog (public read-only API)")
    parser.add_argument(
        "--database",
        default="/var/lib/binance-market-archive/tradfi_catalog.sqlite3",
        help="SQLite catalog snapshot database",
    )
    parser.add_argument(
        "--fixture-symbol", action="append", default=[],
        help="Optional exact symbol to include in a sanitized live fixture; repeatable",
    )
    parser.add_argument("--fixture-output", help="Write a sanitized live fixture to this path")
    args = parser.parse_args(argv)
    if args.fixture_output:
        if not args.fixture_symbol:
            parser.error("--fixture-output requires at least one --fixture-symbol")
        result = capture_sanitized_live_fixture(
            symbols=args.fixture_symbol, output_path=args.fixture_output,
        )
    else:
        if args.fixture_symbol:
            parser.error("--fixture-symbol requires --fixture-output")
        store = TradFiCatalogStore(args.database)
        result = refresh_tradfi_catalog(store)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
