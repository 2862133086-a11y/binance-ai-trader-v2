"""Bounded Binance public-data candidate prefilter for isolated V3 research.

This module only discovers liquid USDT perpetual candidates. It does not apply
the pending global market-cap Top-10 exclusion, score, rank, or trade assets.
"""
from __future__ import annotations

import math
import time

from backend.market_data.binance_futures import (
    get_futures_24h_tickers,
    get_futures_contract_metadata,
)

MAX_CANDIDATES = 20
MAX_METADATA_AGE_MS = 5 * 60 * 1000
FUTURE_SKEW_MS = 60 * 1000
BENCHMARK_SYMBOLS = {"BTCUSDT", "ETHUSDT"}


def discover_v3_candidate_universe(
    *,
    limit=MAX_CANDIDATES,
    min_quote_volume_usdt=0.0,
    metadata_fetcher=get_futures_contract_metadata,
    ticker_fetcher=get_futures_24h_tickers,
    clock_ms=None,
):
    """Return up to 20 Binance-listed COIN-margined-underlying USDT perpetuals.

    Candidates are sorted by public 24h quote volume. BTC and ETH are excluded
    from the altcoin candidate set because they are benchmark inputs. A
    successful result explicitly reports that market-cap exclusion was not
    evaluated; consumers must not use this output as permission to score.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CANDIDATES:
        raise ValueError(f"limit must be between 1 and {MAX_CANDIDATES}")
    if (
        isinstance(min_quote_volume_usdt, bool)
        or not isinstance(min_quote_volume_usdt, (int, float))
        or not math.isfinite(float(min_quote_volume_usdt))
        or min_quote_volume_usdt < 0
    ):
        raise ValueError("min_quote_volume_usdt must be finite and non-negative")
    if not callable(metadata_fetcher) or not callable(ticker_fetcher):
        raise ValueError("metadata_fetcher and ticker_fetcher must be callable")
    clock_ms = clock_ms or (lambda: int(time.time() * 1000))
    if not callable(clock_ms):
        raise ValueError("clock_ms must be callable")

    now_ms = clock_ms()
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("clock_ms must return a positive integer")

    metadata = metadata_fetcher()
    if not isinstance(metadata, dict) or metadata.get("status") != "success":
        raw_message = metadata.get("message") if isinstance(metadata, dict) else None
        source_message = (
            " ".join(raw_message.split())[:240]
            if isinstance(raw_message, str) and raw_message.strip()
            else None
        )
        return {
            "status": "error",
            "candidates": [],
            "reason": "Binance exchangeInfo unavailable or invalid",
            "source_message": source_message,
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    metadata_time = metadata.get("timestamp_ms")
    if (
        isinstance(metadata_time, bool)
        or not isinstance(metadata_time, int)
        or metadata_time <= 0
    ):
        return {
            "status": "invalid_data",
            "candidates": [],
            "reason": "Binance exchangeInfo timestamp missing or invalid",
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    metadata_age = now_ms - metadata_time
    if metadata_age < -FUTURE_SKEW_MS or metadata_age > MAX_METADATA_AGE_MS:
        return {
            "status": "stale",
            "candidates": [],
            "reason": "Binance exchangeInfo timestamp is stale or in the future",
            "metadata_age_ms": metadata_age,
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    records = metadata.get("data")
    if not isinstance(records, list) or not records:
        return {
            "status": "invalid_data",
            "candidates": [],
            "reason": "Binance exchangeInfo records are missing",
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    eligible = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        symbol = record.get("symbol")
        if (
            isinstance(symbol, str)
            and symbol == symbol.strip().upper()
            and symbol.isalnum()
            and symbol.endswith("USDT")
            and record.get("status") == "TRADING"
            and record.get("contract_type") == "PERPETUAL"
            and record.get("quote_asset") == "USDT"
            and record.get("underlying_type") == "COIN"
            and record.get("is_perpetual_usdt") is True
            and record.get("tradable") is True
            and isinstance(record.get("base_asset"), str)
            and record.get("base_asset") == record.get("base_asset").strip().upper()
            and record.get("base_asset").isalnum()
        ):
            if symbol in eligible:
                return {
                    "status": "invalid_data",
                    "candidates": [],
                    "reason": "Duplicate symbol in Binance exchangeInfo",
                    "market_cap_filter_status": "not_evaluated",
                    "scoring_allowed": False,
                    "research_only": True,
                    "trading_enabled": False,
                }
            eligible[symbol] = record

    tickers = ticker_fetcher()
    if not isinstance(tickers, dict) or tickers.get("status") != "success":
        return {
            "status": "error",
            "candidates": [],
            "reason": "Binance 24h ticker data unavailable or invalid",
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    ticker_records = tickers.get("data")
    if not isinstance(ticker_records, list):
        return {
            "status": "invalid_data",
            "candidates": [],
            "reason": "Binance 24h ticker records are missing",
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    seen = set()
    candidates = []
    for item in ticker_records:
        if not isinstance(item, dict):
            return {
                "status": "invalid_data",
                "candidates": [],
                "reason": "Malformed Binance 24h ticker record",
                "market_cap_filter_status": "not_evaluated",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        symbol = item.get("symbol")
        if not isinstance(symbol, str) or symbol != symbol.strip().upper():
            return {
                "status": "invalid_data",
                "candidates": [],
                "reason": "Ticker symbol missing or not normalized",
                "market_cap_filter_status": "not_evaluated",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        if symbol in seen:
            return {
                "status": "invalid_data",
                "candidates": [],
                "reason": "Duplicate Binance 24h ticker symbol",
                "market_cap_filter_status": "not_evaluated",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        seen.add(symbol)
        if symbol not in eligible or symbol in BENCHMARK_SYMBOLS:
            continue
        quote_volume = item.get("quote_volume")
        price_change = item.get("price_change_percent")
        last_price = item.get("last_price")
        values = (quote_volume, price_change, last_price)
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            for value in values
        ):
            return {
                "status": "invalid_data",
                "candidates": [],
                "reason": f"Invalid 24h ticker metrics for {symbol}",
                "market_cap_filter_status": "not_evaluated",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        if quote_volume < min_quote_volume_usdt or quote_volume < 0 or last_price <= 0:
            continue
        candidates.append({
            "symbol": symbol,
            "base_asset": eligible[symbol].get("base_asset"),
            "quote_volume_24h_usdt": float(quote_volume),
            "price_change_24h_percent": float(price_change),
            "last_price": float(last_price),
        })

    completed_at_ms = clock_ms()
    if (
        isinstance(completed_at_ms, bool)
        or not isinstance(completed_at_ms, int)
        or completed_at_ms < now_ms
        or completed_at_ms - now_ms > MAX_METADATA_AGE_MS
    ):
        return {
            "status": "stale",
            "candidates": [],
            "reason": "Universe discovery exceeded its maximum collection window",
            "market_cap_filter_status": "not_evaluated",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    candidates.sort(
        key=lambda item: (-item["quote_volume_24h_usdt"], item["symbol"])
    )
    selected = candidates[:limit]
    return {
        "status": "success",
        "as_of_ms": completed_at_ms,
        "exchange_info_timestamp_ms": metadata_time,
        "exchange_info_age_ms": metadata_age,
        "ticker_received_at_ms": completed_at_ms,
        "candidate_count": len(selected),
        "candidates": selected,
        "selection": "top_24h_quote_volume_among_verified_trading_usdt_perpetuals",
        "market_cap_filter_status": "not_evaluated",
        "market_cap_exclusion_required_before_scoring": True,
        "scoring_allowed": False,
        "research_only": True,
        "trading_enabled": False,
    }
