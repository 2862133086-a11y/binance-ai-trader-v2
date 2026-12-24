"""山寨币观察名单扫描器。

从公开历史K线读取数据并运行异常波动研究评分。
本模块只产生研究预警，不调用TradingEngine，也不执行交易。
"""

import argparse
import json
import math
import sys

from backend.market_data.binance_futures import (
    get_futures_24h_tickers,
    get_futures_leverage_context,
)
from backend.market_data.kline_provider import BinanceKlineProvider
from backend.strategy.altcoin_anomaly import analyze_altcoin_anomaly


class AltcoinAnomalyScanner:
    """按用户提供的山寨币观察名单顺序扫描，避免并发压垮公开行情接口。"""

    MAX_SYMBOLS_PER_SCAN = 50
    EXCLUDED_BASE_ASSETS = {
        "BTC",
        "ETH",
        "USDT",
        "USDC",
        "FDUSD",
        "TUSD",
        "BUSD",
        "DAI",
        "USDP",
        "USDE",
        "USTC",
    }

    def __init__(
        self,
        kline_provider=None,
        alert_score_threshold=60.0,
        ticker_source=None,
        leverage_context_source=None,
    ):
        if kline_provider is None:
            kline_provider = BinanceKlineProvider()

        if not isinstance(kline_provider, BinanceKlineProvider):
            raise ValueError(
                "kline_provider必须是BinanceKlineProvider实例"
            )

        if (
            isinstance(alert_score_threshold, bool)
            or not isinstance(alert_score_threshold, (int, float))
            or not math.isfinite(alert_score_threshold)
            or not 0 <= alert_score_threshold <= 100
        ):
            raise ValueError("alert_score_threshold必须在0到100之间")

        if ticker_source is None:
            ticker_source = get_futures_24h_tickers
        if not callable(ticker_source):
            raise ValueError("ticker_source必须可调用")

        if leverage_context_source is None:
            leverage_context_source = get_futures_leverage_context
        if not callable(leverage_context_source):
            raise ValueError("leverage_context_source必须可调用")

        self.kline_provider = kline_provider
        self.alert_score_threshold = float(alert_score_threshold)
        self.ticker_source = ticker_source
        self.leverage_context_source = leverage_context_source

    @staticmethod
    def _validate_symbol(symbol):
        if not isinstance(symbol, str):
            raise ValueError("交易对必须是字符串")

        normalized = symbol.strip().upper()
        if (
            not normalized
            or not normalized.isalnum()
            or len(normalized) > 30
        ):
            raise ValueError("交易对名称无效")

        return normalized

    def scan_symbol(
        self,
        symbol,
        interval="5m",
        limit=100,
        **analyzer_options,
    ):
        """扫描单个交易对；异常、缺失或过期行情均不会生成预警。"""
        try:
            symbol = self._validate_symbol(symbol)
            result = self.kline_provider.fetch_and_cache(
                symbol=symbol,
                interval=interval,
                limit=limit,
            )
        except Exception as error:
            return {
                "status": "error",
                "symbol": str(symbol).strip().upper()
                if isinstance(symbol, str)
                else None,
                "alert": False,
                "reason": f"历史行情获取失败：{error}",
                "short_executable": False,
            }

        if (
            not isinstance(result, dict)
            or result.get("status") != "success"
            or result.get("symbol") != symbol
            or not isinstance(result.get("data"), list)
        ):
            return {
                "status": "error",
                "symbol": symbol,
                "alert": False,
                "reason": (
                    result.get("message", "历史行情返回格式无效")
                    if isinstance(result, dict)
                    else "历史行情返回格式无效"
                ),
                "short_executable": False,
            }

        try:
            analysis = analyze_altcoin_anomaly(
                result["data"],
                **analyzer_options,
            )
        except (ArithmeticError, TypeError, ValueError) as error:
            return {
                "status": "error",
                "symbol": symbol,
                "alert": False,
                "reason": f"异常波动分析失败：{error}",
                "short_executable": False,
            }

        analysis["symbol"] = symbol
        analysis["alert"] = (
            analysis.get("status") == "success"
            and (
                analysis.get("anomaly_score", 0)
                >= self.alert_score_threshold
                or analysis.get("stage") == "early_watch"
            )
        )
        analysis["short_executable"] = False
        return analysis

    def scan_market(
        self,
        interval="5m",
        limit=100,
        max_symbols=50,
        min_quote_volume=5_000_000,
        **analyzer_options,
    ):
        """从币安24小时统计筛选高流动性USDT山寨币，再顺序扫描。

        只使用公开市场统计和已收盘K线；不会连接账户或执行交易。
        默认排除BTC、ETH和常见稳定币，流动性门槛与扫描数量可配置。
        """
        if (
            isinstance(max_symbols, bool)
            or not isinstance(max_symbols, int)
            or not 1 <= max_symbols <= self.MAX_SYMBOLS_PER_SCAN
        ):
            return {
                "status": "error",
                "scanned": 0,
                "results": [],
                "alerts": [],
                "reason": (
                    f"max_symbols必须是1到{self.MAX_SYMBOLS_PER_SCAN}之间的整数"
                ),
            }

        if (
            isinstance(min_quote_volume, bool)
            or not isinstance(min_quote_volume, (int, float))
            or not math.isfinite(min_quote_volume)
            or min_quote_volume < 0
        ):
            return {
                "status": "error",
                "scanned": 0,
                "results": [],
                "alerts": [],
                "reason": "min_quote_volume必须是有限非负数字",
            }

        try:
            market_data = self.ticker_source()
        except Exception as error:
            return {
                "status": "error",
                "scanned": 0,
                "results": [],
                "alerts": [],
                "reason": f"24小时市场统计获取失败：{error}",
            }

        if (
            not isinstance(market_data, dict)
            or market_data.get("status") != "success"
            or not isinstance(market_data.get("data"), list)
        ):
            return {
                "status": "error",
                "scanned": 0,
                "results": [],
                "alerts": [],
                "reason": (
                    market_data.get("message", "24小时市场统计格式无效")
                    if isinstance(market_data, dict)
                    else "24小时市场统计格式无效"
                ),
            }

        candidates = []
        seen = set()
        for item in market_data["data"]:
            if not isinstance(item, dict):
                return {
                    "status": "error",
                    "scanned": 0,
                    "results": [],
                    "alerts": [],
                    "reason": "24小时市场统计包含无效记录",
                }

            symbol = item.get("symbol")
            if not isinstance(symbol, str):
                return {
                    "status": "error",
                    "scanned": 0,
                    "results": [],
                    "alerts": [],
                    "reason": "24小时市场统计缺少交易对",
                }

            symbol = symbol.strip().upper()
            if not symbol.endswith("USDT"):
                continue

            try:
                symbol = self._validate_symbol(symbol)
            except ValueError:
                return {
                    "status": "error",
                    "scanned": 0,
                    "results": [],
                    "alerts": [],
                    "reason": "24小时市场统计包含无效USDT交易对",
                }

            base_asset = symbol[:-4]
            if base_asset in self.EXCLUDED_BASE_ASSETS:
                continue

            quote_volume = item.get("quote_volume")
            price_change_percent = item.get("price_change_percent")
            last_price = item.get("last_price")
            if not all(
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
                for value in (
                    quote_volume,
                    price_change_percent,
                    last_price,
                )
            ) or quote_volume < 0 or last_price <= 0:
                return {
                    "status": "error",
                    "scanned": 0,
                    "results": [],
                    "alerts": [],
                    "reason": f"{symbol}的市场统计数值无效",
                }

            if (
                symbol in seen
                or quote_volume < min_quote_volume
            ):
                continue

            seen.add(symbol)
            candidates.append({
                "symbol": symbol,
                "quote_volume": float(quote_volume),
                "price_change_percent": float(
                    price_change_percent
                ),
                "last_price": float(last_price),
            })

        candidates.sort(
            key=lambda item: item["quote_volume"],
            reverse=True,
        )
        selected = candidates[:max_symbols]

        if not selected:
            return {
                "status": "success",
                "scanned": 0,
                "candidate_count": 0,
                "error_count": 0,
                "results": [],
                "alerts": [],
                "short_executable": False,
            }

        result = self.scan_symbols(
            [item["symbol"] for item in selected],
            interval=interval,
            limit=limit,
            **analyzer_options,
        )
        context_by_symbol = {
            item["symbol"]: item
            for item in selected
        }
        leverage_context_errors = 0
        leverage_period = (
            interval
            if isinstance(interval, str) and interval in {
                "5m", "15m", "30m", "1h", "2h",
                "4h", "6h", "12h", "1d",
            }
            else "5m"
        )
        for item in result["results"]:
            item["market_context"] = context_by_symbol.get(
                item.get("symbol")
            )
            if item.get("status") != "success":
                continue

            # 只对真正触发异动预警的候选币请求杠杆背景，
            # 避免每轮为所有普通币额外发起两次REST请求。
            if not item.get("alert"):
                item["leverage_context"] = {
                    "status": "not_requested",
                    "message": "该交易对未触发异动预警，跳过杠杆背景请求以控制接口调用量",
                }
                continue

            try:
                leverage_context = self.leverage_context_source(
                    item["symbol"],
                    period=leverage_period,
                    limit=12,
                )
            except Exception as error:
                leverage_context = {
                    "status": "error",
                    "message": str(error),
                }

            if (
                not isinstance(leverage_context, dict)
                or leverage_context.get("status") != "success"
                or leverage_context.get("symbol") != item["symbol"]
                or not all(
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and math.isfinite(value)
                    for value in (
                        leverage_context.get(
                            "open_interest_change_percent"
                        ),
                        leverage_context.get("funding_rate"),
                    )
                )
                or leverage_context.get("leverage_signal") not in {
                    "long_leverage_crowded",
                    "short_leverage_crowded",
                    "open_interest_falling",
                    "neutral",
                }
            ):
                leverage_context_errors += 1
                item["leverage_context"] = {
                    "status": "error",
                    "message": (
                        leverage_context.get(
                            "message",
                            "杠杆背景数据无效",
                        )
                        if isinstance(leverage_context, dict)
                        else "杠杆背景数据格式无效"
                    ),
                }
            else:
                item["leverage_context"] = leverage_context

        if (
            leverage_context_errors
            and result.get("status") == "success"
        ):
            result["status"] = "partial"

        return {
            **result,
            "candidate_count": len(candidates),
            "leverage_context_error_count": leverage_context_errors,
            "selected_symbols": [
                item["symbol"]
                for item in selected
            ],
            "short_executable": False,
        }

    def scan_symbols(
        self,
        symbols,
        interval="5m",
        limit=100,
        **analyzer_options,
    ):
        """顺序扫描最多50个观察名单交易对，按评分排序输出预警。"""
        if not isinstance(symbols, (list, tuple)) or not symbols:
            return {
                "status": "error",
                "scanned": 0,
                "results": [],
                "alerts": [],
                "reason": "symbols必须是非空列表或元组",
            }

        if len(symbols) > self.MAX_SYMBOLS_PER_SCAN:
            return {
                "status": "error",
                "scanned": 0,
                "results": [],
                "alerts": [],
                "reason": (
                    f"单次最多扫描{self.MAX_SYMBOLS_PER_SCAN}个交易对"
                ),
            }

        normalized_symbols = []
        for symbol in symbols:
            try:
                normalized = self._validate_symbol(symbol)
            except ValueError as error:
                return {
                    "status": "error",
                    "scanned": 0,
                    "results": [],
                    "alerts": [],
                    "reason": str(error),
                }
            if normalized not in normalized_symbols:
                normalized_symbols.append(normalized)

        results = [
            self.scan_symbol(
                symbol,
                interval=interval,
                limit=limit,
                **analyzer_options,
            )
            for symbol in normalized_symbols
        ]
        alerts = [
            item
            for item in results
            if item.get("alert") is True
        ]
        alerts.sort(
            key=lambda item: item.get("anomaly_score", 0),
            reverse=True,
        )
        errors = sum(
            item.get("status") != "success"
            for item in results
        )

        return {
            "status": (
                "error" if errors == len(results)
                else "partial" if errors
                else "success"
            ),
            "scanned": len(results),
            "error_count": errors,
            "results": results,
            "alerts": alerts,
            "short_executable": False,
        }



def main():
    parser = argparse.ArgumentParser(
        description="币安USDT山寨币公开行情异动扫描（只研究，不交易）"
    )
    parser.add_argument("--interval", default="5m")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--max-symbols", type=int, default=20)
    parser.add_argument(
        "--min-quote-volume",
        type=float,
        default=5_000_000,
    )
    args = parser.parse_args()

    result = AltcoinAnomalyScanner().scan_market(
        interval=args.interval,
        limit=args.limit,
        max_symbols=args.max_symbols,
        min_quote_volume=args.min_quote_volume,
    )
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        )
    )
    if result.get("status") == "error":
        sys.exit(1)


if __name__ == "__main__":
    main()
