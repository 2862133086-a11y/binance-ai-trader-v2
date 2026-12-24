"""山寨币观察名单扫描器。

从公开历史K线读取数据并运行异常波动研究评分。
本模块只产生研究预警，不调用TradingEngine，也不执行交易。
"""

import math

from backend.market_data.kline_provider import BinanceKlineProvider
from backend.strategy.altcoin_anomaly import analyze_altcoin_anomaly


class AltcoinAnomalyScanner:
    """按用户提供的山寨币观察名单顺序扫描，避免并发压垮公开行情接口。"""

    MAX_SYMBOLS_PER_SCAN = 50

    def __init__(
        self,
        kline_provider=None,
        alert_score_threshold=60.0,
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

        self.kline_provider = kline_provider
        self.alert_score_threshold = float(alert_score_threshold)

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
