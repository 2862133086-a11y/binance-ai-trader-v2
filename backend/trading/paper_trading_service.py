"""币安公开行情到模拟账户的服务编排层。

只读取公开行情并调用 TradingEngine/PaperTrader，
不会连接真实账户或发送真实订单。
"""

from backend.market_data.binance_futures import (
    get_futures_order_book,
    get_futures_price,
)
from backend.market_data.kline_provider import BinanceKlineProvider
from backend.trading.trading_engine import TradingEngine


class PaperTradingService:
    """执行一次行情扫描、策略分析和可选模拟开仓。"""

    def __init__(
        self,
        kline_provider=None,
        trading_engine=None,
        price_source=None,
        order_book_source=None,
    ):
        self.kline_provider = (
            kline_provider
            if kline_provider is not None
            else BinanceKlineProvider()
        )
        self.trading_engine = (
            trading_engine
            if trading_engine is not None
            else TradingEngine()
        )
        self.price_source = (
            price_source
            if price_source is not None
            else get_futures_price
        )
        self.order_book_source = (
            order_book_source
            if order_book_source is not None
            else get_futures_order_book
        )

        if not isinstance(
            self.kline_provider,
            BinanceKlineProvider,
        ):
            raise ValueError(
                "kline_provider 必须是 BinanceKlineProvider 实例"
            )

        if not isinstance(self.trading_engine, TradingEngine):
            raise ValueError(
                "trading_engine 必须是 TradingEngine 实例"
            )

        if not callable(self.price_source):
            raise ValueError("price_source 必须可调用")

        if not callable(self.order_book_source):
            raise ValueError("order_book_source 必须可调用")

    def evaluate_symbol(
        self,
        symbol,
        interval="5m",
        limit=100,
        is_altcoin=False,
        execute=False,
    ):
        """获取已收盘K线并分析；execute=True时只执行模拟交易。"""

        if not isinstance(execute, bool):
            return {
                "status": "rejected",
                "reason": "execute 必须是布尔值",
            }

        if not isinstance(is_altcoin, bool):
            return {
                "status": "rejected",
                "reason": "is_altcoin 必须是布尔值",
            }

        klines_result = self.kline_provider.fetch_and_cache(
            symbol=symbol,
            interval=interval,
            limit=limit,
        )

        if klines_result.get("status") != "success":
            return {
                "status": "error",
                "reason": klines_result.get(
                    "message",
                    "历史K线获取失败",
                ),
                "stage": "klines",
            }

        analysis = self.trading_engine.analyze(
            symbol=symbol,
            klines=klines_result.get("data"),
            interval=interval,
            is_altcoin=is_altcoin,
        )

        if analysis.get("status") != "success":
            return analysis

        if not execute:
            return analysis

        quote = self.price_source(symbol)

        if not isinstance(quote, dict) or quote.get("status") != "success":
            return {
                "status": "rejected",
                "reason": (
                    quote.get("message", "最新价格获取失败")
                    if isinstance(quote, dict)
                    else "最新价格接口返回格式无效"
                ),
                "stage": "ticker",
                "analysis": analysis,
            }

        order_book = self.order_book_source(symbol)

        if (
            not isinstance(order_book, dict)
            or order_book.get("status") != "success"
        ):
            return {
                "status": "rejected",
                "reason": (
                    order_book.get("message", "订单簿获取失败")
                    if isinstance(order_book, dict)
                    else "订单簿接口返回格式无效"
                ),
                "stage": "order_book",
                "analysis": analysis,
            }

        return self.trading_engine.execute(
            analysis=analysis,
            entry_price=quote.get("price"),
            entry_timestamp=quote.get("timestamp"),
            entry_symbol=quote.get("symbol"),
            order_book=order_book,
        )

    def update_price(self, symbol, price, timestamp):
        """将新鲜的公开行情推送给模拟账户，触发止损监控。"""
        return self.trading_engine.update_price(
            symbol,
            price,
            timestamp,
        )
