"""Read-only Binance public-data orchestration for the isolated V3 research pipeline.

The collector deliberately does not score, rank, persist, alert, or trade. The
depth WebSocket must be started by the application and must expose a synchronized
local book before collection can pass its hard quality gate.
"""
from __future__ import annotations

import math
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from backend.market_data.binance_futures import get_futures_open_interest_history
from backend.market_data.http_client import request_json
from backend.market_data.kline_provider import BinanceKlineProvider
from backend.strategy.altcoin_anomaly_v3_assembler import assemble_v3_metrics
from backend.strategy.altcoin_anomaly_v3_btc import derive_v3_btc_environment_metrics
from backend.strategy.altcoin_anomaly_v3_data import (
    derive_same_utc_slot_quote_volume_ratio,
    derive_taker_flow_metrics,
)
from backend.strategy.altcoin_anomaly_v3_funding import derive_v3_funding_metrics
from backend.strategy.altcoin_anomaly_v3_ma import derive_v3_ma_trend_metrics
from backend.strategy.altcoin_anomaly_v3_mtf import derive_v3_multi_timeframe_metrics
from backend.strategy.altcoin_anomaly_v3_oi import derive_v3_open_interest_metrics
from backend.strategy.altcoin_anomaly_v3_orderbook import derive_v3_order_book_metrics
from backend.strategy.altcoin_anomaly_v3_price import derive_v3_price_metrics
from backend.strategy.altcoin_anomaly_v3_quality import evaluate_v3_data_quality
from backend.strategy.altcoin_anomaly_v3_volatility import derive_v3_volatility_metrics

FUTURES_BASE_URL = "https://fapi.binance.com"
MAX_BATCH_SYMBOLS = 20
INTERVAL_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}
WINDOWS = {
    "target_15m": 384,
    "target_5m": 4,
    "target_1h": 51,
    "benchmark_15m": 5,
    "btc_1h": 4,
}


def _symbol(value):
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip().upper()
        or not value.isalnum()
        or len(value) > 30
        or not value.endswith("USDT")
    ):
        raise ValueError("symbol must be a normalized USDT perpetual symbol")
    return value


def fetch_binance_premium_index(symbol, *, opener=urlopen):
    """Fetch one official USD-M premium-index snapshot, without credentials."""
    symbol = _symbol(symbol)
    query = urlencode({"symbol": symbol})
    payload = request_json(
        f"{FUTURES_BASE_URL}/fapi/v1/premiumIndex?{query}",
        timeout=10,
        opener=opener,
    )
    if not isinstance(payload, dict) or payload.get("symbol") != symbol:
        raise ValueError("Binance premium-index response symbol/shape mismatch")
    return payload


def fetch_binance_funding_info(symbol, *, opener=urlopen):
    """Fetch official public funding schedule and rate bounds for one symbol."""
    symbol = _symbol(symbol)
    payload = request_json(
        f"{FUTURES_BASE_URL}/fapi/v1/fundingInfo",
        timeout=10,
        opener=opener,
    )
    if not isinstance(payload, list):
        raise ValueError("Binance funding-info response shape mismatch")
    matches = [item for item in payload if isinstance(item, dict) and item.get("symbol") == symbol]
    if len(matches) != 1:
        raise ValueError("Binance funding-info symbol missing or duplicated")
    return matches[0]


class V3BinancePublicCollector:
    """Collect and validate all ten V3 adapter inputs using public market data.

    Args are injectable for deterministic tests. The order-book client is
    expected to be a running BinanceFuturesDepthWebSocket instance; REST depth
    snapshots alone are not treated as exchange-timestamped book observations.
    """

    def __init__(
        self,
        *,
        kline_provider=None,
        depth_client=None,
        oi_fetcher=get_futures_open_interest_history,
        premium_index_fetcher=fetch_binance_premium_index,
        funding_info_fetcher=fetch_binance_funding_info,
        order_book_history_store=None,
        clock_ms=None,
    ):
        self.kline_provider = kline_provider or BinanceKlineProvider()
        self.depth_client = depth_client
        self.oi_fetcher = oi_fetcher
        self.premium_index_fetcher = premium_index_fetcher
        self.funding_info_fetcher = funding_info_fetcher
        self.order_book_history_store = order_book_history_store
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        for name, function in (
            ("oi_fetcher", self.oi_fetcher),
            ("premium_index_fetcher", self.premium_index_fetcher),
            ("funding_info_fetcher", self.funding_info_fetcher),
            ("clock_ms", self.clock_ms),
        ):
            if not callable(function):
                raise ValueError(f"{name} must be callable")

    def _fetch_klines(self, symbol, interval, count, requested_at_ms):
        interval_ms = INTERVAL_MS[interval]
        latest_open = (requested_at_ms // interval_ms) * interval_ms - interval_ms
        start = latest_open - (count - 1) * interval_ms
        end = latest_open + interval_ms - 1
        limit = min(1000, max(10, count))
        result = self.kline_provider.fetch_klines_range(
            symbol,
            interval,
            start,
            end,
            limit=limit,
            max_pages=1,
        )
        if (
            not isinstance(result, dict)
            or result.get("status") != "success"
            or result.get("symbol") != symbol
            or result.get("interval") != interval
            or result.get("count") != count
            or not isinstance(result.get("data"), list)
            or len(result["data"]) != count
        ):
            raise ValueError(
                f"{symbol} {interval} kline response failed exact-window validation"
            )
        return result["data"]

    def _fetch_shared_benchmarks(self, requested_at_ms):
        """Fetch BTC/ETH reference windows once for a bounded collection cycle."""
        shared = {"btc_15m": None, "eth_15m": None, "btc_1h": None}
        errors = {}
        requests = (
            ("btc_15m", "BTCUSDT", "15m", 5),
            ("eth_15m", "ETHUSDT", "15m", 5),
            ("btc_1h", "BTCUSDT", "1h", 4),
        )
        for key, symbol, interval, count in requests:
            try:
                shared[key] = self._fetch_klines(
                    symbol, interval, count, requested_at_ms
                )
            except Exception as error:
                errors[key] = str(error)
        return {"klines": shared, "errors": errors}

    def collect_symbols(self, symbols):
        """Collect a bounded symbol batch, reusing BTC/ETH benchmarks once.

        Symbols are processed sequentially. This is intentionally not a
        universe-discovery service; callers must supply a prefiltered list and
        the depth client must already subscribe to those exact symbols.
        """
        if not isinstance(symbols, (list, tuple)) or not symbols:
            raise ValueError("symbols must be a non-empty list or tuple")
        if len(symbols) > MAX_BATCH_SYMBOLS:
            raise ValueError(f"symbols batch cannot exceed {MAX_BATCH_SYMBOLS}")
        normalized = [_symbol(value) for value in symbols]
        if len(set(normalized)) != len(normalized):
            raise ValueError("symbols batch must not contain duplicates")
        cycle_started_at_ms = self.clock_ms()
        if (
            isinstance(cycle_started_at_ms, bool)
            or not isinstance(cycle_started_at_ms, int)
            or cycle_started_at_ms <= 0
        ):
            raise ValueError("clock_ms must return a positive integer")
        shared = self._fetch_shared_benchmarks(cycle_started_at_ms)
        results = {
            symbol: self.collect_symbol(
                symbol,
                requested_at_ms=cycle_started_at_ms,
                shared_benchmarks=shared,
            )
            for symbol in normalized
        }
        ready_count = sum(item.get("status") == "success" for item in results.values())
        return {
            "status": "success" if ready_count == len(results) else "partial",
            "cycle_started_at_ms": cycle_started_at_ms,
            "symbol_count": len(results),
            "ready_count": ready_count,
            "results": results,
            "research_only": True,
            "ranking_enabled": False,
            "trading_enabled": False,
        }

    @staticmethod
    def _adapter_failure(reason):
        return {"status": "incomplete", "metrics": None, "reason": reason}

    @staticmethod
    def _normalize_book_levels(levels, side):
        if not isinstance(levels, list) or not levels:
            raise ValueError(f"{side} order-book levels are missing")
        normalized = []
        for level in levels:
            if not isinstance(level, (list, tuple)) or len(level) != 2:
                raise ValueError(f"{side} order-book level format is invalid")
            try:
                price = float(level[0])
                quantity = float(level[1])
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"{side} order-book price/quantity is invalid") from None
            if not math.isfinite(price) or not math.isfinite(quantity) or price <= 0 or quantity <= 0:
                raise ValueError(f"{side} order-book price/quantity is non-finite or non-positive")
            normalized.append([price, quantity])
        return normalized

    def collect_symbol(self, symbol, *, requested_at_ms=None, shared_benchmarks=None):
        symbol = _symbol(symbol)
        requested_at_ms = self.clock_ms() if requested_at_ms is None else requested_at_ms
        if (
            isinstance(requested_at_ms, bool)
            or not isinstance(requested_at_ms, int)
            or requested_at_ms <= 0
        ):
            raise ValueError("clock_ms must return a positive integer")

        source_attestations = {name: False for name in (
            "volume_slot", "taker_flow", "open_interest", "price",
            "order_book", "ma_trend", "volatility", "multi_timeframe",
            "funding", "btc_environment",
        )}
        fetch_errors = {}
        klines = {}

        requests = (
            ("target_15m", symbol, "15m", 384),
            ("target_5m", symbol, "5m", 4),
            ("target_1h", symbol, "1h", 51),
        )
        for key, requested_symbol, interval, count in requests:
            try:
                klines[key] = self._fetch_klines(
                    requested_symbol, interval, count, requested_at_ms
                )
            except Exception as error:
                klines[key] = None
                fetch_errors[key] = str(error)

        shared = (
            shared_benchmarks
            if isinstance(shared_benchmarks, dict)
            else self._fetch_shared_benchmarks(requested_at_ms)
        )
        shared_klines = shared.get("klines", {})
        shared_errors = shared.get("errors", {})
        for key in ("btc_15m", "eth_15m", "btc_1h"):
            klines[key] = shared_klines.get(key)
            if klines[key] is None and key in shared_errors:
                fetch_errors[f"shared_{key}"] = shared_errors[key]

        source_attestations["volume_slot"] = klines["target_15m"] is not None
        source_attestations["taker_flow"] = klines["target_15m"] is not None
        source_attestations["volatility"] = klines["target_15m"] is not None
        source_attestations["price"] = all(
            klines[key] is not None for key in ("target_15m", "btc_15m", "eth_15m")
        )
        source_attestations["multi_timeframe"] = all(
            klines[key] is not None for key in ("target_5m", "target_15m", "target_1h")
        )
        source_attestations["ma_trend"] = klines["target_1h"] is not None
        source_attestations["btc_environment"] = klines["btc_1h"] is not None

        try:
            oi_response = self.oi_fetcher(symbol=symbol, period="15m", limit=5)
            if (
                isinstance(oi_response, dict)
                and oi_response.get("status") == "success"
                and oi_response.get("symbol") == symbol
                and oi_response.get("period") == "15m"
                and isinstance(oi_response.get("data"), list)
            ):
                oi_records = oi_response["data"]
                source_attestations["open_interest"] = True
            else:
                oi_records = None
                fetch_errors["open_interest"] = "Binance OI response failed source/symbol validation"
        except Exception as error:
            oi_records = None
            fetch_errors["open_interest"] = str(error)

        try:
            premium = self.premium_index_fetcher(symbol)
            if not isinstance(premium, dict) or premium.get("symbol") != symbol:
                raise ValueError("Binance premium-index response failed symbol validation")
            funding_info = self.funding_info_fetcher(symbol)
            if not isinstance(funding_info, dict) or funding_info.get("symbol") != symbol:
                raise ValueError("Binance funding-info response failed symbol validation")
            premium = dict(premium)
            premium["funding_info"] = funding_info
            source_attestations["funding"] = True
        except Exception as error:
            premium = None
            fetch_errors["funding"] = str(error)

        order_book_snapshot = None
        order_book_history = {
            "status": "not_configured",
            "symbol": symbol,
            "metrics": None,
        }
        if self.depth_client is not None:
            try:
                book = self.depth_client.get_book(symbol, max_age_ms=5000)
                if (
                    isinstance(book, dict)
                    and book.get("status") == "success"
                    and book.get("synchronized") is True
                    and book.get("symbol") == symbol
                    and isinstance(book.get("timestamp"), int)
                    and not isinstance(book.get("timestamp"), bool)
                    and isinstance(book.get("last_update_id"), int)
                    and not isinstance(book.get("last_update_id"), bool)
                ):
                    received_at_ms = self.clock_ms()
                    order_book_snapshot = {
                        "symbol": symbol,
                        "bids": self._normalize_book_levels(book.get("bids"), "bids"),
                        "asks": self._normalize_book_levels(book.get("asks"), "asks"),
                        "timestamp_ms": book["timestamp"],
                        "received_at_ms": received_at_ms,
                        "last_update_id": book["last_update_id"],
                    }
                    source_attestations["order_book"] = True
                    if self.order_book_history_store is not None:
                        try:
                            order_book_history = self.order_book_history_store.record(
                                {
                                    "symbol": symbol,
                                    "timestamp": book["timestamp"],
                                    "last_update_id": book["last_update_id"],
                                    "bids": order_book_snapshot["bids"],
                                    "asks": order_book_snapshot["asks"],
                                },
                                now_ms=received_at_ms,
                            )
                        except Exception as error:
                            order_book_history = {
                                "status": "error",
                                "symbol": symbol,
                                "metrics": None,
                                "reason": type(error).__name__,
                            }
                            fetch_errors["order_book_history"] = type(error).__name__
                else:
                    fetch_errors["order_book"] = "No fresh synchronized Binance diff-depth book"
            except Exception as error:
                fetch_errors["order_book"] = str(error)
        else:
            fetch_errors["order_book"] = "Depth WebSocket client is not configured"

        now_ms = self.clock_ms()
        target_15m = klines["target_15m"] or []
        target_5m = klines["target_5m"] or []
        target_1h = klines["target_1h"] or []
        btc_15m = klines["btc_15m"] or []
        eth_15m = klines["eth_15m"] or []
        btc_1h = klines["btc_1h"] or []

        volume_slot = derive_same_utc_slot_quote_volume_ratio(target_15m, now_ms)
        taker_flow = derive_taker_flow_metrics(target_15m, now_ms)
        price = derive_v3_price_metrics(target_15m, btc_15m, eth_15m, now_ms=now_ms)
        # Incomplete price history is a normal fail-closed adapter result. Keep
        # downstream adapters running without dereferencing metrics=None.
        price_metrics = price.get("metrics") if isinstance(price, dict) else None
        if not isinstance(price_metrics, dict):
            price_metrics = {}

        oi = (
            derive_v3_open_interest_metrics(
                oi_records,
                now_ms=now_ms,
                price_change_1h_percent=(
                    price_metrics.get("price_change_1h_percent", 0.0)
                ),
            )
            if oi_records is not None
            else self._adapter_failure("Binance OI history unavailable")
        )
        order_book = (
            derive_v3_order_book_metrics(order_book_snapshot, now_ms=now_ms)
            if order_book_snapshot is not None
            else self._adapter_failure("Fresh synchronized depth book unavailable")
        )
        if self.order_book_history_store is not None:
            if (
                order_book.get("status") == "success"
                and order_book_history.get("status") == "success"
                and isinstance(order_book_history.get("metrics"), dict)
            ):
                order_book["metrics"].update(order_book_history["metrics"])
                order_book["historical_baseline_timestamp_ms"] = (
                    order_book_history.get("baseline_timestamp")
                )
                order_book["historical_status"] = "success"
            else:
                reason = (
                    "Order-book history baseline unavailable or persistence failed: "
                    + str(order_book_history.get("status", "unknown"))
                )
                order_book = self._adapter_failure(reason)
                order_book["historical_status"] = order_book_history.get("status")
        order_book["symbol"] = symbol
        ma = derive_v3_ma_trend_metrics(
            target_1h,
            now_ms=now_ms,
            target_direction=price_metrics.get("target_direction", "neutral"),
        )
        volatility = derive_v3_volatility_metrics(target_15m, now_ms=now_ms)
        mtf = derive_v3_multi_timeframe_metrics(
            {"5m": target_5m, "15m": target_15m, "1h": target_1h},
            now_ms=now_ms,
        )
        funding = (
            derive_v3_funding_metrics(premium, now_ms=now_ms, expected_symbol=symbol)
            if premium is not None
            else self._adapter_failure("Binance premium-index unavailable")
        )
        btc_environment = derive_v3_btc_environment_metrics(btc_1h, now_ms=now_ms)

        adapter_results = {
            "volume_slot": volume_slot,
            "taker_flow": taker_flow,
            "open_interest": oi,
            "price": price,
            "order_book": order_book,
            "ma_trend": ma,
            "volatility": volatility,
            "multi_timeframe": mtf,
            "funding": funding,
            "btc_environment": btc_environment,
        }
        quality = evaluate_v3_data_quality(
            adapter_results,
            now_ms=now_ms,
            expected_symbol=symbol,
            source_attestations=source_attestations,
        )
        assembled = assemble_v3_metrics(adapter_results)
        ready = quality.get("data_quality_passed") is True and assembled.get("status") == "success"
        window_close_times_ms = {}
        for window_name, candles in (
            ("target_5m", target_5m),
            ("target_15m", target_15m),
            ("target_1h", target_1h),
        ):
            close_time = candles[-1].get("close_time") if candles else None
            window_close_times_ms[window_name] = (
                close_time
                if isinstance(close_time, int) and not isinstance(close_time, bool) and close_time > 0
                else None
            )
        return {
            "status": "success" if ready else "incomplete",
            "symbol": symbol,
            "as_of_ms": now_ms,
            "window_close_times_ms": window_close_times_ms,
            "adapter_results": adapter_results,
            "order_book_history": order_book_history,
            "source_attestations": source_attestations,
            "data_quality": quality,
            "assembled": assembled,
            "fetch_errors": fetch_errors,
            "research_only": True,
            "ranking_enabled": False,
            "trading_enabled": False,
        }
