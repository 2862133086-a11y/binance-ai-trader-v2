"""山寨币观察名单扫描器。

从公开历史K线读取数据并运行异常波动研究评分。
本模块只产生研究预警，不调用TradingEngine，也不执行交易。
"""

import argparse
import json
import math
import statistics
import sys

from backend.market_data.binance_futures import (
    get_futures_24h_tickers,
    get_futures_leverage_context,
    get_futures_contract_metadata,
    get_futures_order_book,
    get_futures_global_long_short_ratio,
)
from backend.market_data.kline_provider import BinanceKlineProvider
from backend.strategy.altcoin_anomaly import analyze_altcoin_anomaly
from backend.strategy.altcoin_liquidity_impact import evaluate_order_book_impact
from backend.strategy.altcoin_anomaly_score_v2 import (
    derive_price_volume_metrics,
    score_altcoin_anomaly_v2,
    derive_three_day_quote_volume_ratio,
)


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
        contract_metadata_source=None,
        order_book_source=None,
        order_book_history_store=None,
        global_long_short_ratio_source=None,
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
        if contract_metadata_source is not None and not callable(contract_metadata_source):
            raise ValueError("contract_metadata_source必须可调用")
        if order_book_source is None:
            order_book_source = get_futures_order_book
        if not callable(order_book_source):
            raise ValueError("order_book_source必须可调用")
        if (
            order_book_history_store is not None
            and not callable(getattr(order_book_history_store, "record", None))
        ):
            raise ValueError("order_book_history_store必须提供record方法")
        if global_long_short_ratio_source is not None and not callable(global_long_short_ratio_source):
            raise ValueError("global_long_short_ratio_source必须可调用")

        self.kline_provider = kline_provider
        self.alert_score_threshold = float(alert_score_threshold)
        self.ticker_source = ticker_source
        self.leverage_context_source = leverage_context_source
        self.contract_metadata_source = contract_metadata_source
        self.order_book_source = order_book_source
        self.order_book_history_store = order_book_history_store
        self.global_long_short_ratio_source = global_long_short_ratio_source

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
        rolling_volume_change_ratio=None,
        **analyzer_options,
    ):
        """扫描单个交易对；异常、缺失或过期行情均不会生成预警。"""
        try:
            symbol = self._validate_symbol(symbol)
            # Binance commonly includes the currently forming candle in the
            # requested limit. The provider correctly removes that candle, so
            # requesting exactly 100 can leave only 99 closed bars. Fetch one
            # extra 5m candle for v2's 100-closed-bar feature window.
            fetch_limit = limit
            if interval == "5m" and isinstance(limit, int) and not isinstance(limit, bool) and limit >= 100:
                fetch_limit = min(max(limit + 2, 877), 1500)
            result = self.kline_provider.fetch_and_cache(
                symbol=symbol,
                interval=interval,
                limit=fetch_limit,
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
            # Preserve the legacy analyzer's requested lookback while allowing
            # the v2 feature derivation to use the extra closed candle.
            analysis_klines = (
                result["data"][-limit:]
                if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
                else result["data"]
            )
            analysis = analyze_altcoin_anomaly(
                analysis_klines,
                rolling_volume_change_ratio=rolling_volume_change_ratio,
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
        analysis["research_price_metrics"] = derive_price_volume_metrics(
            result["data"]
        )
        analysis["three_day_quote_volume"] = derive_three_day_quote_volume_ratio(
            result["data"]
        )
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

    def _rolling_volume_change_ratio(self, symbol):
        """Compare the latest 24 closed hourly volumes with the preceding 24 hours.

        The hourly buckets provide a rolling 24h comparison at one-hour resolution;
        incomplete/current candles are excluded by BinanceKlineProvider.
        """
        try:
            result = self.kline_provider.fetch_and_cache(
                symbol=symbol, interval="1h", limit=49,
            )
            if (
                not isinstance(result, dict)
                or result.get("status") != "success"
                or result.get("symbol") != symbol
                or not isinstance(result.get("data"), list)
                or len(result["data"]) < 48
            ):
                return None
            candles = result["data"][-48:]
            recent_volume = math.fsum(float(item["volume"]) for item in candles[-24:])
            previous_volume = math.fsum(float(item["volume"]) for item in candles[:24])
            if (
                not math.isfinite(recent_volume)
                or not math.isfinite(previous_volume)
                or previous_volume <= 0
            ):
                return None
            ratio = recent_volume / previous_volume
            return round(ratio, 4) if math.isfinite(ratio) else None
        except (ArithmeticError, KeyError, TypeError, ValueError, OverflowError):
            return None

    def scan_market(
        self,
        interval="5m",
        limit=100,
        max_symbols=50,
        min_quote_volume=5_000_000,
        min_listing_age_days=30,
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

        if (
            isinstance(min_listing_age_days, bool)
            or not isinstance(min_listing_age_days, (int, float))
            or not math.isfinite(float(min_listing_age_days))
            or not 0 <= float(min_listing_age_days) <= 3650
        ):
            return {
                "status": "error", "scanned": 0, "results": [], "alerts": [],
                "reason": "min_listing_age_days必须在0到3650之间",
            }

        contract_by_symbol = None
        if self.contract_metadata_source is not None:
            try:
                contract_result = self.contract_metadata_source()
            except Exception as error:
                return {
                    "status": "error", "scanned": 0, "results": [], "alerts": [],
                    "reason": f"合约元数据获取失败：{error}",
                }
            if (
                not isinstance(contract_result, dict)
                or contract_result.get("status") != "success"
                or not isinstance(contract_result.get("data"), list)
            ):
                return {
                    "status": "error", "scanned": 0, "results": [], "alerts": [],
                    "reason": (
                        contract_result.get("message", "合约元数据不可用")
                        if isinstance(contract_result, dict)
                        else "合约元数据格式无效"
                    ),
                }
            contract_by_symbol = {}
            for contract in contract_result["data"]:
                if (
                    not isinstance(contract, dict)
                    or not isinstance(contract.get("symbol"), str)
                    or contract["symbol"] != contract["symbol"].strip().upper()
                    or not contract["symbol"].isalnum()
                    or contract["symbol"] in contract_by_symbol
                    or not isinstance(contract.get("tradable"), bool)
                ):
                    return {
                        "status": "error", "scanned": 0, "results": [], "alerts": [],
                        "reason": "合约元数据包含重复或无效记录",
                    }
                listing_age = contract.get("listing_age_days")
                if listing_age is not None and (
                    isinstance(listing_age, bool)
                    or not isinstance(listing_age, (int, float))
                    or not math.isfinite(float(listing_age))
                    or listing_age < 0
                ):
                    return {
                        "status": "error", "scanned": 0, "results": [], "alerts": [],
                        "reason": f"{contract['symbol']}上市天数无效",
                    }
                contract_by_symbol[contract["symbol"]] = contract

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

            contract = None
            if contract_by_symbol is not None:
                contract = contract_by_symbol.get(symbol)
                if (contract is None or contract.get("tradable") is not True
                        or contract.get("underlying_type") != "COIN"):
                    continue
                listing_age = contract.get("listing_age_days")
                if listing_age is None or listing_age < min_listing_age_days:
                    continue

            seen.add(symbol)
            candidates.append({
                "symbol": symbol,
                "quote_volume": float(quote_volume),
                "price_change_percent": float(price_change_percent),
                "last_price": float(last_price),
                "listing_age_days": (
                    contract.get("listing_age_days") if contract is not None else None
                ),
                "contract_status": (
                    contract.get("status") if contract is not None else None
                ),
                "contract_type": (
                    contract.get("contract_type") if contract is not None else None
                ),
                "underlying_type": (
                    contract.get("underlying_type") if contract is not None else None
                ),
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

        rolling_volume_ratios = {
            item["symbol"]: self._rolling_volume_change_ratio(item["symbol"])
            for item in selected
        }
        result = self.scan_symbols(
            [item["symbol"] for item in selected],
            interval=interval,
            limit=limit,
            rolling_volume_change_ratios=rolling_volume_ratios,
            **analyzer_options,
        )
        context_by_symbol = {
            item["symbol"]: item
            for item in selected
        }
        for item in selected:
            item["volume_change_ratio"] = rolling_volume_ratios.get(item["symbol"])
        order_book_context_errors = 0
        if self.order_book_history_store is not None:
            for item in result["results"]:
                if item.get("status") != "success":
                    continue
                try:
                    order_book = self.order_book_source(
                        item["symbol"],
                        limit=20,
                    )
                    if (
                        not isinstance(order_book, dict)
                        or order_book.get("status") != "success"
                        or order_book.get("symbol") != item["symbol"]
                    ):
                        raise ValueError(
                            order_book.get("message", "订单簿公开行情不可用")
                            if isinstance(order_book, dict)
                            else "订单簿返回格式无效"
                        )
                    item["order_book_context"] = (
                        self.order_book_history_store.record(order_book)
                    )
                    item["liquidity_impact"] = evaluate_order_book_impact(
                        order_book,
                        notionals=(100, 500, 1000, 5000),
                    )
                except Exception as error:
                    order_book_context_errors += 1
                    item["order_book_context"] = {
                        "status": "error",
                        "symbol": item["symbol"],
                        "metrics": None,
                        "message": str(error)[:240],
                    }
        else:
            for item in result["results"]:
                if item.get("status") == "success":
                    item["order_book_context"] = {
                        "status": "not_configured",
                        "metrics": None,
                    }

        leverage_context_errors = 0
        crowding_context_errors = 0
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

            # 旧版扫描器仍只对预警币请求背景；启用新版研究采集后，
            # 对全部入选币采集OI/资金费率，以免普通候选币无法评分。
            if not item.get("alert") and self.order_book_history_store is None:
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
                or not isinstance(
                    leverage_context.get("open_interest_change_percent"), (int, float)
                )
                or isinstance(leverage_context.get("open_interest_change_percent"), bool)
                or not math.isfinite(leverage_context.get("open_interest_change_percent"))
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

            if self.order_book_history_store is not None:
                if self.global_long_short_ratio_source is None:
                    item["crowding_context"] = {
                        "status": "not_configured",
                        "long_short_ratio": None,
                    }
                else:
                    try:
                        crowding = self.global_long_short_ratio_source(
                            item["symbol"],
                            period=leverage_period,
                            limit=12,
                        )
                        latest = (
                            crowding.get("latest")
                            if isinstance(crowding, dict) else None
                        )
                        ratio = (
                            latest.get("long_short_ratio")
                            if isinstance(latest, dict) else None
                        )
                        timestamp = (
                            latest.get("timestamp")
                            if isinstance(latest, dict) else None
                        )
                        if (
                            not isinstance(crowding, dict)
                            or crowding.get("status") != "success"
                            or crowding.get("symbol") != item["symbol"]
                            or not isinstance(ratio, (int, float))
                            or isinstance(ratio, bool)
                            or not math.isfinite(ratio)
                            or ratio <= 0
                            or isinstance(timestamp, bool)
                            or not isinstance(timestamp, int)
                            or timestamp <= 0
                        ):
                            raise ValueError(
                                crowding.get("message", "全市场多空比数据无效")
                                if isinstance(crowding, dict)
                                else "全市场多空比返回格式无效"
                            )
                        item["crowding_context"] = {
                            "status": "success",
                            "long_short_ratio": float(ratio),
                            "long_account": latest.get("long_account"),
                            "short_account": latest.get("short_account"),
                            "timestamp": timestamp,
                        }
                    except Exception as error:
                        crowding_context_errors += 1
                        item["crowding_context"] = {
                            "status": "error",
                            "long_short_ratio": None,
                            "message": str(error)[:240],
                        }

        price_changes = [
            item.get("research_price_metrics", {}).get("metrics", {}).get("price_change_percent")
            for item in result["results"]
            if item.get("status") == "success"
            and isinstance(item.get("research_price_metrics"), dict)
            and item["research_price_metrics"].get("status") == "success"
            and isinstance(item["research_price_metrics"].get("metrics"), dict)
            and isinstance(item["research_price_metrics"]["metrics"].get("price_change_percent"), (int, float))
            and not isinstance(item["research_price_metrics"]["metrics"].get("price_change_percent"), bool)
            and math.isfinite(item["research_price_metrics"]["metrics"]["price_change_percent"])
        ]
        market_median_change = statistics.median(price_changes) if price_changes else None

        for item in result["results"]:
            if item.get("status") != "success":
                continue
            price_context = item.get("research_price_metrics")
            metrics = (
                dict(price_context.get("metrics", {}))
                if isinstance(price_context, dict) and price_context.get("status") == "success"
                else {}
            )
            timestamps = {}
            if isinstance(price_context, dict) and price_context.get("timestamp_ms"):
                timestamps["price_volume"] = price_context["timestamp_ms"]

            market_context = item.get("market_context")
            if isinstance(market_context, dict):
                metrics["volume_change_ratio"] = market_context.get("volume_change_ratio")

            if market_median_change is not None and metrics.get("price_change_percent") is not None:
                metrics["relative_strength_percent"] = (
                    metrics["price_change_percent"] - market_median_change
                )

            quote_volume_context = item.get("three_day_quote_volume")
            if isinstance(quote_volume_context, dict) and quote_volume_context.get("status") == "success":
                metrics["three_day_quote_volume_ratio"] = quote_volume_context.get("ratio")
                timestamps["quote_volume_3d"] = quote_volume_context.get("window_close_time_ms")

            leverage = item.get("leverage_context")
            if isinstance(leverage, dict) and leverage.get("status") == "success":
                metrics["open_interest_change_percent"] = leverage.get("open_interest_change_percent")
                timestamps["open_interest"] = leverage.get("open_interest_timestamp")

            order_book_context = item.get("order_book_context")
            if (
                isinstance(order_book_context, dict)
                and order_book_context.get("status") == "success"
                and isinstance(order_book_context.get("metrics"), dict)
            ):
                metrics.update({
                    key: order_book_context["metrics"].get(key)
                    for key in (
                        "order_book_depth_change_percent",
                        "spread_change_percent",
                    )
                })
                snapshot = order_book_context.get("snapshot")
                if isinstance(snapshot, dict):
                    timestamps["order_book"] = snapshot.get("timestamp")

            item["anomaly_v2"] = score_altcoin_anomaly_v2(metrics, timestamps_ms=timestamps)
            if (
                isinstance(price_context, dict)
                and price_context.get("status") == "success"
                and price_context.get("direction") in {"up", "down", "neutral"}
            ):
                item["anomaly_v2"]["direction"] = price_context["direction"]
                item["anomaly_v2"]["direction_method"] = price_context.get("direction_method")
            else:
                item["anomaly_v2"]["direction"] = "unknown"
                item["anomaly_v2"]["direction_method"] = "ma20_slope_over_1h_using_closed_5m_bars"

            # V2.2 is the sole ranking and alert score; legacy stage labels remain
            # descriptive metadata only and cannot create an alert.
            v2_score = item["anomaly_v2"].get("anomaly_score")
            item["anomaly_score"] = v2_score
            item["alert"] = (
                item["anomaly_v2"].get("status") == "success"
                and isinstance(v2_score, (int, float))
                and not isinstance(v2_score, bool)
                and v2_score >= self.alert_score_threshold
            )

        result["alerts"] = [
            item for item in result["results"] if item.get("alert") is True
        ]
        result["alerts"].sort(
            key=lambda item: item.get("anomaly_v2", {}).get("anomaly_score", 0),
            reverse=True,
        )

        if (
            (leverage_context_errors or order_book_context_errors or crowding_context_errors)
            and result.get("status") == "success"
        ):
            result["status"] = "partial"

        return {
            **result,
            "candidate_count": len(candidates),
            "leverage_context_error_count": leverage_context_errors,
            "order_book_context_error_count": order_book_context_errors,
            "crowding_context_error_count": crowding_context_errors,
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
        rolling_volume_change_ratios=None,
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
                rolling_volume_change_ratio=(
                    rolling_volume_change_ratios.get(symbol)
                    if isinstance(rolling_volume_change_ratios, dict) else None
                ),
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
    parser.add_argument("--minimum-listing-age-days", type=float, default=30)
    parser.add_argument(
        "--min-quote-volume",
        type=float,
        default=5_000_000,
    )
    args = parser.parse_args()

    result = AltcoinAnomalyScanner(
        contract_metadata_source=get_futures_contract_metadata,
    ).scan_market(
        interval=args.interval,
        limit=args.limit,
        max_symbols=args.max_symbols,
        min_quote_volume=args.min_quote_volume,
        min_listing_age_days=args.minimum_listing_age_days,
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
