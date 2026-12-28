"""Read-only REST snapshots for every verified candidate Binance TradFi equity perpetual.

The collector is symbol-agnostic: callers pass the complete dynamic contract list
from exchangeInfo. It never authenticates, creates orders, or enables trading.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import urlopen
import time

from backend.market_data.binance_tradfi_catalog_runtime import BASE_URL, REQUEST_TIMEOUT_SECONDS
from backend.market_data.http_client import request_json


class TradFiMarketDataError(RuntimeError):
    """A public market-data response was unavailable or failed validation."""


def _decimal(value, field: str, *, positive: bool = True) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise TradFiMarketDataError(f"missing numeric field: {field}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise TradFiMarketDataError(f"invalid numeric field: {field}") from exc
    if not number.is_finite() or (positive and number <= 0):
        raise TradFiMarketDataError(f"non-finite or out-of-range numeric field: {field}")
    return number


def _integer(value, field: str) -> int:
    if isinstance(value, bool):
        raise TradFiMarketDataError(f"invalid integer field: {field}")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TradFiMarketDataError(f"invalid integer field: {field}") from exc
    if result <= 0:
        raise TradFiMarketDataError(f"invalid integer field: {field}")
    return result


def _get(path: str, params: dict, *, opener=urlopen):
    url = BASE_URL + path + "?" + urlencode(params)
    try:
        return request_json(url, timeout=REQUEST_TIMEOUT_SECONDS, opener=opener)
    except HTTPError as exc:
        if exc.code == 451:
            raise TradFiMarketDataError("Binance public API returned HTTP 451; regional access is unavailable") from exc
        raise TradFiMarketDataError(f"Binance public API HTTP error: {exc.code}") from exc
    except (TimeoutError, OSError, ValueError, RuntimeError) as exc:
        raise TradFiMarketDataError(f"Binance public API request failed: {type(exc).__name__}") from exc


def collect_symbol_snapshot(
    symbol: str, *, opener=urlopen, clock_ms=None, max_market_age_ms: int = 15_000,
    depth_limit: int = 20, trade_limit: int = 20, kline_interval: str = "1m",
) -> dict:
    """Collect validated REST market data for one symbol; no order side effects."""
    if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
        raise ValueError("symbol must be a nonempty uppercase contract symbol")
    if isinstance(max_market_age_ms, bool) or not isinstance(max_market_age_ms, int) or max_market_age_ms <= 0:
        raise ValueError("max_market_age_ms must be a positive integer")
    now = int(time.time() * 1000) if clock_ms is None else clock_ms()
    if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
        raise ValueError("clock_ms must return a positive integer")

    premium = _get("/fapi/v1/premiumIndex", {"symbol": symbol}, opener=opener)
    book = _get("/fapi/v1/ticker/bookTicker", {"symbol": symbol}, opener=opener)
    depth = _get("/fapi/v1/depth", {"symbol": symbol, "limit": depth_limit}, opener=opener)
    trades = _get("/fapi/v1/aggTrades", {"symbol": symbol, "limit": trade_limit}, opener=opener)
    funding = _get("/fapi/v1/fundingRate", {"symbol": symbol, "limit": 1}, opener=opener)
    klines = _get("/fapi/v1/klines", {
        "symbol": symbol, "interval": kline_interval, "limit": 2,
    }, opener=opener)

    if not isinstance(premium, dict) or premium.get("symbol") != symbol:
        raise TradFiMarketDataError("premiumIndex symbol mismatch")
    if not isinstance(book, dict) or book.get("symbol") != symbol:
        raise TradFiMarketDataError("bookTicker symbol mismatch")
    if not isinstance(depth, dict) or not isinstance(depth.get("bids"), list) or not isinstance(depth.get("asks"), list):
        raise TradFiMarketDataError("invalid depth response")
    if not isinstance(trades, list) or not trades:
        raise TradFiMarketDataError("aggTrades response is empty or invalid")
    if not isinstance(funding, list) or not funding or not isinstance(funding[-1], dict):
        raise TradFiMarketDataError("fundingRate response is empty or invalid")
    if not isinstance(klines, list) or len(klines) < 2:
        raise TradFiMarketDataError("klines response is empty or invalid")

    mark = _decimal(premium.get("markPrice"), "markPrice")
    index = _decimal(premium.get("indexPrice"), "indexPrice")
    bid = _decimal(book.get("bidPrice"), "bidPrice")
    ask = _decimal(book.get("askPrice"), "askPrice")
    bid_qty = _decimal(book.get("bidQty"), "bidQty")
    ask_qty = _decimal(book.get("askQty"), "askQty")
    if bid >= ask:
        raise TradFiMarketDataError("crossed or locked best bid/ask")
    premium_time = _integer(premium.get("time"), "premiumIndex.time")
    if now < premium_time or now - premium_time > max_market_age_ms:
        raise TradFiMarketDataError("premiumIndex market data is stale or from the future")
    depth_id = _integer(depth.get("lastUpdateId"), "depth.lastUpdateId")
    if not depth["bids"] or not depth["asks"]:
        raise TradFiMarketDataError("depth side is empty")
    # Validate every returned level before exposing the snapshot to downstream
    # research/risk code. Do not silently accept malformed or crossed depth.
    depth_bids = [
        (_decimal(level[0], "depth.bid.price"), _decimal(level[1], "depth.bid.quantity"))
        for level in depth["bids"]
        if isinstance(level, (list, tuple)) and len(level) >= 2
    ]
    depth_asks = [
        (_decimal(level[0], "depth.ask.price"), _decimal(level[1], "depth.ask.quantity"))
        for level in depth["asks"]
        if isinstance(level, (list, tuple)) and len(level) >= 2
    ]
    if len(depth_bids) != len(depth["bids"]) or len(depth_asks) != len(depth["asks"]):
        raise TradFiMarketDataError("malformed depth level")
    if max(price for price, _ in depth_bids) >= min(price for price, _ in depth_asks):
        raise TradFiMarketDataError("crossed or locked depth book")
    if depth_bids != sorted(depth_bids, key=lambda item: item[0], reverse=True):
        raise TradFiMarketDataError("depth bids are not sorted descending")
    if depth_asks != sorted(depth_asks, key=lambda item: item[0]):
        raise TradFiMarketDataError("depth asks are not sorted ascending")
    funding_row = funding[-1]
    if funding_row.get("symbol") != symbol:
        raise TradFiMarketDataError("fundingRate symbol mismatch")
    funding_time = _integer(funding_row.get("fundingTime"), "fundingRate.fundingTime")
    funding_rate = _decimal(funding_row.get("fundingRate"), "fundingRate.fundingRate", positive=False)
    last_trade = trades[-1]
    # Binance aggTrades rows omit the symbol because it is implicit in the request URL.
    if not isinstance(last_trade, dict):
        raise TradFiMarketDataError("malformed aggTrades row")
    _decimal(last_trade.get("p"), "aggTrades.price")
    _decimal(last_trade.get("q"), "aggTrades.quantity")
    _integer(last_trade.get("T"), "aggTrades.time")
    if any(not isinstance(row, list) or len(row) < 6 for row in klines):
        raise TradFiMarketDataError("malformed kline row")

    return {
        "symbol": symbol,
        "captured_at_ms": now,
        "source": "binance_public_usdm_rest",
        "authenticated": False,
        "read_only": True,
        "paper_only": True,
        "market_data_valid": True,
        "market_data_age_ms": now - premium_time,
        "mark_price": format(mark, "f"),
        "index_price": format(index, "f"),
        "last_funding_rate": format(_decimal(premium.get("lastFundingRate"), "lastFundingRate", positive=False), "f"),
        "next_funding_time_ms": _integer(premium.get("nextFundingTime"), "nextFundingTime"),
        "best_bid": format(bid, "f"),
        "best_ask": format(ask, "f"),
        "best_bid_qty": format(bid_qty, "f"),
        "best_ask_qty": format(ask_qty, "f"),
        "depth_last_update_id": depth_id,
        "depth_bid_levels": len(depth["bids"]),
        "depth_ask_levels": len(depth["asks"]),
        "last_aggregate_trade_time_ms": int(last_trade["T"]),
        "funding_history_latest_time_ms": funding_time,
        "funding_history_latest_rate": format(funding_rate, "f"),
        "kline_interval": kline_interval,
        "kline_count": len(klines),
        "automatic_trading_allowed": False,
    }


def collect_many_symbol_snapshots(symbols, *, opener=urlopen, clock_ms=None) -> dict:
    """Collect each supplied symbol independently; failures never suppress other symbols."""
    if not isinstance(symbols, (list, tuple)) or not symbols:
        raise ValueError("symbols must be a nonempty list or tuple")
    if any(not isinstance(item, str) or not item or item != item.strip().upper() for item in symbols):
        raise ValueError("every symbol must be a nonempty uppercase string")
    if len(set(symbols)) != len(symbols):
        raise ValueError("symbols must not contain duplicates")
    results, errors = [], []
    for symbol in symbols:
        try:
            results.append(collect_symbol_snapshot(symbol, opener=opener, clock_ms=clock_ms))
        except (TradFiMarketDataError, ValueError) as exc:
            errors.append({"symbol": symbol, "error": str(exc)})
    return {
        "source": "binance_public_usdm_rest",
        "requested_symbols": list(symbols),
        "success_count": len(results),
        "error_count": len(errors),
        "snapshots": results,
        "errors": errors,
        "authenticated": False,
        "read_only": True,
        "paper_only": True,
        "automatic_trading_allowed": False,
    }


def collect_all_listed_equity_perpetual_snapshots(
    *, settlement_assets=("USDT", "USDC"),
    exchange_info_opener=urlopen, market_opener=urlopen, clock_ms=None,
) -> dict:
    """Discover and snapshot supported USDT/USDC stock perps from exchangeInfo.

    This is a public market-data collector only. Settlement currencies remain
    separate metadata; no FX conversion, cash transfer, margin authorization,
    or trading permission is created by this function.
    """
    from collections import Counter
    from backend.market_data.binance_tradfi_equity_catalog import (
        discover_usdm_individual_stock_perpetuals,
    )
    from backend.market_data.binance_tradfi_catalog_runtime import (
        EXCHANGE_INFO_PATH, _validate_full_exchange_info,
    )

    now = int(time.time() * 1000) if clock_ms is None else clock_ms()
    if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
        raise ValueError("clock_ms must return a positive integer")
    payload = _get(EXCHANGE_INFO_PATH, {}, opener=exchange_info_opener)
    _validate_full_exchange_info(payload)
    contracts = discover_usdm_individual_stock_perpetuals(
        payload, settlement_assets=settlement_assets,
    )
    symbols = [item.symbol for item in contracts]
    contract_by_symbol = {item.symbol: item for item in contracts}
    settlement_counts = dict(sorted(Counter(
        item.settlement_asset for item in contracts
    ).items()))
    if not symbols:
        return {
            "source": "binance_public_usdm_rest",
            "captured_at_ms": now,
            "discovery_source": "exchangeInfo",
            "candidate_count": 0,
            "requested_symbols": [],
            "success_count": 0,
            "error_count": 0,
            "snapshots": [],
            "errors": [],
            "settlement_asset_counts": {},
            "classification_evidence": "candidate_only_live_value_unverified",
            "fx_conversion_performed": False,
            "trading_authorized": False,
            "automatic_trading_allowed": False,
            "paper_only": True,
        }
    result = collect_many_symbol_snapshots(
        symbols, opener=market_opener, clock_ms=lambda: now,
    )
    snapshots = [
        {
            **snapshot,
            "quote_asset": contract_by_symbol[snapshot["symbol"]].quote_asset,
            "margin_asset": contract_by_symbol[snapshot["symbol"]].margin_asset,
            "settlement_asset": contract_by_symbol[snapshot["symbol"]].settlement_asset,
        }
        for snapshot in result["snapshots"]
    ]
    return {
        **result,
        "snapshots": snapshots,
        "captured_at_ms": now,
        "discovery_source": "exchangeInfo",
        "candidate_count": len(contracts),
        "settlement_asset_counts": settlement_counts,
        "classification_evidence": "candidate_only_live_value_unverified",
        "fx_conversion_performed": False,
        "trading_authorized": False,
        "contract_metadata": [
            {
                "symbol": item.symbol,
                "underlying_asset": item.base_asset,
                "status": item.status,
                "tradable": item.tradable,
                "contract_type": item.contract_type,
                "underlying_type": item.underlying_type,
                "underlying_subtype": list(item.underlying_subtype),
                "quote_asset": item.quote_asset,
                "margin_asset": item.margin_asset,
                "settlement_asset": item.settlement_asset,
                "settlement_asset_source": item.settlement_asset_source,
                "onboard_date_ms": item.onboard_date_ms,
                "filters": list(item.raw_filters),
            }
            for item in contracts
        ],
    }


def collect_all_listed_usdt_equity_perpetual_snapshots(
    *, exchange_info_opener=urlopen, market_opener=urlopen, clock_ms=None,
) -> dict:
    """Backward-compatible USDT-only discovery and public market snapshot."""
    return collect_all_listed_equity_perpetual_snapshots(
        settlement_assets=("USDT",),
        exchange_info_opener=exchange_info_opener,
        market_opener=market_opener,
        clock_ms=clock_ms,
    )
