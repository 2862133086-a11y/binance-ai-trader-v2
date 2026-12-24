"""币安公开行情API连通性检查。

只访问公开市场数据端点，不读取账户信息、不使用API密钥、不下单。
可手动运行：python -m backend.market_data.public_api_smoke_test --symbol BTCUSDT
"""

import argparse
import json
import math
import sys
import time

from backend.market_data.binance_futures import (
    get_futures_24h_tickers,
    get_futures_leverage_context,
    get_futures_order_book,
    get_futures_price,
)
from backend.market_data.data_validator import (
    validate_market_data,
    validate_timestamp,
)
from backend.market_data.kline_provider import BinanceKlineProvider


def _valid_symbol(symbol):
    return (
        isinstance(symbol, str)
        and 0 < len(symbol.strip()) <= 30
        and symbol.strip().isalnum()
    )


def _valid_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _elapsed_ms(started_at):
    return round((time.perf_counter() - started_at) * 1000, 2)


def run_public_api_smoke_test(
    symbol="BTCUSDT",
    kline_provider=None,
    price_source=None,
    order_book_source=None,
    ticker_source=None,
    leverage_context_source=None,
):
    """逐项检查公开价格、盘口、24小时统计和历史K线端点。"""
    if not _valid_symbol(symbol):
        return {
            "status": "error",
            "symbol": None,
            "checks": {},
            "reason": "交易对名称无效",
            "real_trading_enabled": False,
        }

    symbol = symbol.strip().upper()
    kline_provider = (
        kline_provider
        if kline_provider is not None
        else BinanceKlineProvider()
    )
    price_source = price_source or get_futures_price
    order_book_source = order_book_source or get_futures_order_book
    ticker_source = ticker_source or get_futures_24h_tickers
    leverage_context_source = (
        leverage_context_source or get_futures_leverage_context
    )

    checks = {}

    started = time.perf_counter()
    try:
        price_result = price_source(symbol)
        valid = (
            isinstance(price_result, dict)
            and price_result.get("status") == "success"
            and price_result.get("symbol") == symbol
            and isinstance(price_result.get("price"), (int, float))
            and not isinstance(price_result.get("price"), bool)
            and math.isfinite(price_result.get("price"))
            and price_result.get("price") > 0
            and validate_market_data(
                {
                    "price": price_result.get("price"),
                    "timestamp": price_result.get("timestamp"),
                },
                max_delay=30,
            )
        )
        checks["price"] = {
            "status": "success" if valid else "error",
            "latency_ms": _elapsed_ms(started),
            "price": price_result.get("price") if valid else None,
        }
    except Exception as error:
        checks["price"] = {
            "status": "error",
            "latency_ms": _elapsed_ms(started),
            "reason": str(error),
        }

    started = time.perf_counter()
    try:
        book_result = order_book_source(symbol)
        valid = (
            isinstance(book_result, dict)
            and book_result.get("status") == "success"
            and book_result.get("symbol") == symbol
            and isinstance(book_result.get("bids"), list)
            and bool(book_result.get("bids"))
            and isinstance(book_result.get("asks"), list)
            and bool(book_result.get("asks"))
            and isinstance(book_result.get("last_update_id"), int)
            and not isinstance(book_result.get("last_update_id"), bool)
            and validate_timestamp(
                book_result.get("timestamp"),
                max_delay=30,
            )
        )
        checks["order_book"] = {
            "status": "success" if valid else "error",
            "latency_ms": _elapsed_ms(started),
            "bid_levels": len(book_result.get("bids", []))
            if isinstance(book_result, dict)
            else 0,
            "ask_levels": len(book_result.get("asks", []))
            if isinstance(book_result, dict)
            else 0,
        }
    except Exception as error:
        checks["order_book"] = {
            "status": "error",
            "latency_ms": _elapsed_ms(started),
            "reason": str(error),
        }

    started = time.perf_counter()
    try:
        ticker_result = ticker_source()
        ticker_data = (
            ticker_result.get("data")
            if isinstance(ticker_result, dict)
            else None
        )
        matching_ticker = next(
            (
                item
                for item in ticker_data
                if isinstance(item, dict)
                and item.get("symbol") == symbol
            ),
            None,
        ) if isinstance(ticker_data, list) else None
        valid = (
            isinstance(ticker_result, dict)
            and ticker_result.get("status") == "success"
            and matching_ticker is not None
            and _valid_number(
                matching_ticker.get("quote_volume")
            )
            and matching_ticker.get("quote_volume") >= 0
            and _valid_number(
                matching_ticker.get("price_change_percent")
            )
            and _valid_number(
                matching_ticker.get("last_price")
            )
            and matching_ticker.get("last_price") > 0
        )
        checks["ticker_24h"] = {
            "status": "success" if valid else "error",
            "latency_ms": _elapsed_ms(started),
            "quote_volume": (
                matching_ticker.get("quote_volume")
                if valid
                else None
            ),
            "price_change_percent": (
                matching_ticker.get("price_change_percent")
                if valid
                else None
            ),
        }
    except Exception as error:
        checks["ticker_24h"] = {
            "status": "error",
            "latency_ms": _elapsed_ms(started),
            "reason": str(error),
        }

    started = time.perf_counter()
    try:
        leverage_result = leverage_context_source(
            symbol,
            period="5m",
            limit=12,
        )
        valid = (
            isinstance(leverage_result, dict)
            and leverage_result.get("status") == "success"
            and leverage_result.get("symbol") == symbol
            and _valid_number(
                leverage_result.get("open_interest_change_percent")
            )
            and _valid_number(leverage_result.get("funding_rate"))
            and leverage_result.get("leverage_signal") in {
                "long_leverage_crowded",
                "short_leverage_crowded",
                "open_interest_falling",
                "neutral",
            }
        )
        checks["leverage_context"] = {
            "status": "success" if valid else "error",
            "latency_ms": _elapsed_ms(started),
            "open_interest_change_percent": (
                leverage_result.get("open_interest_change_percent")
                if valid
                else None
            ),
            "funding_rate": (
                leverage_result.get("funding_rate")
                if valid
                else None
            ),
        }
    except Exception as error:
        checks["leverage_context"] = {
            "status": "error",
            "latency_ms": _elapsed_ms(started),
            "reason": str(error),
        }

    started = time.perf_counter()
    try:
        kline_result = kline_provider.fetch_klines(
            symbol=symbol,
            interval="5m",
            limit=50,
        )
        kline_data = (
            kline_result.get("data")
            if isinstance(kline_result, dict)
            else None
        )
        valid = (
            isinstance(kline_result, dict)
            and kline_result.get("status") == "success"
            and kline_result.get("symbol") == symbol
            and isinstance(kline_data, list)
            and len(kline_data) >= 2
        )
        checks["klines_5m"] = {
            "status": "success" if valid else "error",
            "latency_ms": _elapsed_ms(started),
            "candles": len(kline_data) if isinstance(kline_data, list) else 0,
        }
    except Exception as error:
        checks["klines_5m"] = {
            "status": "error",
            "latency_ms": _elapsed_ms(started),
            "reason": str(error),
        }

    passed = sum(
        item["status"] == "success"
        for item in checks.values()
    )

    return {
        "status": (
            "success" if passed == len(checks)
            else "partial" if passed
            else "error"
        ),
        "symbol": symbol,
        "passed_checks": passed,
        "total_checks": len(checks),
        "checks": checks,
        "real_trading_enabled": False,
        "note": "仅验证币安公开行情端点，不连接账户、不执行订单。",
    }


def main():
    parser = argparse.ArgumentParser(
        description="币安公开行情API连通性检查"
    )
    parser.add_argument(
        "--symbol",
        default="BTCUSDT",
        help="USDT永续交易对，例如BTCUSDT",
    )
    args = parser.parse_args()
    result = run_public_api_smoke_test(args.symbol)
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        )
    )
    if result.get("status") != "success":
        sys.exit(1)


if __name__ == "__main__":
    main()
