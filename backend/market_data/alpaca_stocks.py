"""Alpaca US equities market-data adapter.

This module is market-data-only: it calls data.alpaca.markets and the
market-data WebSocket host. It deliberately contains no brokerage/order API.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import websocket


REST_BASE_URL = "https://data.alpaca.markets"
STREAM_BASE_URL = "wss://stream.data.alpaca.markets/v2"
_ALLOWED_FEEDS = frozenset({"iex", "sip", "delayed_sip"})
_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.-]{0,14}$")


class AlpacaMarketDataError(RuntimeError):
    """Raised when the public-equity data response is unavailable or invalid."""


def validate_stock_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise ValueError("美股代码必须是字符串")
    value = symbol.strip().upper()
    if not _SYMBOL_RE.fullmatch(value):
        raise ValueError("美股代码格式无效")
    return value


def _finite_positive(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field}无效")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field}无效") from None
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{field}无效")
    return result


def _timestamp_ms(value):
    if not isinstance(value, str) or not value:
        raise ValueError("行情时间戳缺失")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("行情时间戳必须包含时区")
        result = int(parsed.astimezone(timezone.utc).timestamp() * 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        raise ValueError("行情时间戳无效") from None
    if result <= 0:
        raise ValueError("行情时间戳无效")
    return result


class AlpacaStockDataProvider:
    """Authenticated Alpaca market-data REST client; no trading endpoints."""

    def __init__(self, api_key=None, secret_key=None, *, feed="iex", timeout=10,
                 opener=urlopen):
        self.api_key = api_key if api_key is not None else os.getenv("ALPACA_API_KEY")
        self.secret_key = secret_key if secret_key is not None else os.getenv("ALPACA_SECRET_KEY")
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ValueError("必须配置ALPACA_API_KEY")
        if not isinstance(self.secret_key, str) or not self.secret_key.strip():
            raise ValueError("必须配置ALPACA_SECRET_KEY")
        if feed not in _ALLOWED_FEEDS:
            raise ValueError("feed仅支持iex、sip或delayed_sip")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout必须是有限正数")
        self.feed = feed
        self.timeout = float(timeout)
        self._opener = opener

    def _get_json(self, path, params=None):
        query = urlencode(params or {})
        url = f"{REST_BASE_URL}{path}" + (f"?{query}" if query else "")
        request = Request(url, headers={
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.secret_key,
            "Accept": "application/json",
            "User-Agent": "binance-ai-trader-v2-equity-data/1.0",
        })
        try:
            with self._opener(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            raise AlpacaMarketDataError(f"Alpaca行情HTTP错误：{error.code}") from None
        except URLError:
            raise AlpacaMarketDataError("Alpaca行情网络连接失败") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AlpacaMarketDataError("Alpaca行情响应不是有效JSON") from None
        if not isinstance(payload, dict):
            raise AlpacaMarketDataError("Alpaca行情响应结构无效")
        if "message" in payload and "bars" not in payload:
            raise AlpacaMarketDataError("Alpaca行情接口返回错误")
        return payload

    def get_latest_trade(self, symbol):
        symbol = validate_stock_symbol(symbol)
        payload = self._get_json(f"/v2/stocks/{symbol}/trades/latest", {"feed": self.feed})
        trade = payload.get("trade")
        if payload.get("symbol") != symbol or not isinstance(trade, dict):
            raise AlpacaMarketDataError("最新成交响应与请求代码不一致")
        try:
            price = _finite_positive(trade.get("p"), "成交价")
            size = trade.get("s")
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                raise ValueError("成交量无效")
            timestamp = _timestamp_ms(trade.get("t"))
        except ValueError as error:
            raise AlpacaMarketDataError(str(error)) from None
        return {
            "symbol": symbol, "price": price, "size": size,
            "timestamp": timestamp, "timestamp_kind": "exchange",
            "received_at_ms": int(time.time() * 1000),
            "source": f"alpaca_{self.feed}", "asset_class": "us_equity",
        }

    def get_latest_quote(self, symbol):
        symbol = validate_stock_symbol(symbol)
        payload = self._get_json(f"/v2/stocks/{symbol}/quotes/latest", {"feed": self.feed})
        quote = payload.get("quote")
        if payload.get("symbol") != symbol or not isinstance(quote, dict):
            raise AlpacaMarketDataError("最新报价响应与请求代码不一致")
        try:
            bid = _finite_positive(quote.get("bp"), "买价")
            ask = _finite_positive(quote.get("ap"), "卖价")
            timestamp = _timestamp_ms(quote.get("t"))
            bid_size, ask_size = quote.get("bs"), quote.get("as")
            if (isinstance(bid_size, bool) or not isinstance(bid_size, int) or bid_size < 0
                    or isinstance(ask_size, bool) or not isinstance(ask_size, int) or ask_size < 0):
                raise ValueError("报价数量无效")
            if ask < bid:
                raise ValueError("报价交叉，拒绝使用")
        except ValueError as error:
            raise AlpacaMarketDataError(str(error)) from None
        return {
            "symbol": symbol, "bid": bid, "ask": ask,
            "bid_size": bid_size, "ask_size": ask_size,
            "price": (bid + ask) / 2,
            "timestamp": timestamp, "timestamp_kind": "exchange",
            "received_at_ms": int(time.time() * 1000),
            "source": f"alpaca_{self.feed}", "asset_class": "us_equity",
        }

    def get_latest_quotes(self, symbols):
        if not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= 30:
            raise ValueError("symbols必须包含1到30个美股代码")
        normalized = tuple(validate_stock_symbol(item) for item in symbols)
        if len(set(normalized)) != len(normalized):
            raise ValueError("symbols不能重复")
        payload = self._get_json("/v2/stocks/quotes/latest", {
            "symbols": ",".join(normalized), "feed": self.feed,
        })
        quotes = payload.get("quotes")
        if not isinstance(quotes, dict):
            raise AlpacaMarketDataError("最新报价响应缺少quotes对象")
        result = []
        received = int(time.time() * 1000)
        for symbol in normalized:
            quote = quotes.get(symbol)
            if quote is None:
                result.append({"symbol": symbol, "status": "missing", "source": f"alpaca_{self.feed}"})
                continue
            if not isinstance(quote, dict):
                raise AlpacaMarketDataError(f"{symbol}报价结构无效")
            try:
                bid = _finite_positive(quote.get("bp"), "买价")
                ask = _finite_positive(quote.get("ap"), "卖价")
                timestamp = _timestamp_ms(quote.get("t"))
                bid_size, ask_size = quote.get("bs"), quote.get("as")
                if (isinstance(bid_size, bool) or not isinstance(bid_size, int) or bid_size < 0
                        or isinstance(ask_size, bool) or not isinstance(ask_size, int) or ask_size < 0):
                    raise ValueError("报价数量无效")
                if ask < bid:
                    raise ValueError("报价交叉，拒绝使用")
            except ValueError as error:
                raise AlpacaMarketDataError(f"{symbol}报价校验失败：{error}") from None
            result.append({
                "symbol": symbol, "status": "success", "bid": bid, "ask": ask,
                "bid_size": bid_size, "ask_size": ask_size, "price": (bid + ask) / 2,
                "timestamp": timestamp, "timestamp_kind": "exchange",
                "received_at_ms": received, "source": f"alpaca_{self.feed}",
                "asset_class": "us_equity",
            })
        return {"feed": self.feed, "asset_class": "us_equity", "quotes": result,
                "received_at_ms": received}

    def get_bars(self, symbols, *, timeframe="1Min", start, end=None, limit=1000):
        if not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= 100:
            raise ValueError("symbols必须包含1到100个美股代码")
        normalized = tuple(validate_stock_symbol(item) for item in symbols)
        if len(set(normalized)) != len(normalized):
            raise ValueError("symbols不能重复")
        if timeframe not in {"1Min", "5Min", "15Min", "1Hour", "1Day"}:
            raise ValueError("timeframe不受支持")
        if not isinstance(start, str) or not start.strip():
            raise ValueError("start必须是RFC3339时间字符串")
        if end is not None and (not isinstance(end, str) or not end.strip()):
            raise ValueError("end必须是RFC3339时间字符串")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
            raise ValueError("limit必须是1到10000之间的整数")
        params = {
            "symbols": ",".join(normalized), "timeframe": timeframe,
            "start": start, "limit": limit, "feed": self.feed,
            "sort": "asc",
        }
        if end is not None:
            params["end"] = end
        payload = self._get_json("/v2/stocks/bars", params)
        raw_bars = payload.get("bars")
        if not isinstance(raw_bars, dict):
            raise AlpacaMarketDataError("K线响应缺少bars对象")
        result = {}
        for symbol in normalized:
            rows = raw_bars.get(symbol, [])
            if not isinstance(rows, list):
                raise AlpacaMarketDataError("K线列表结构无效")
            parsed, previous_ts = [], None
            for row in rows:
                if not isinstance(row, dict):
                    raise AlpacaMarketDataError("K线记录结构无效")
                try:
                    ts = _timestamp_ms(row.get("t"))
                    opening = _finite_positive(row.get("o"), "开盘价")
                    high = _finite_positive(row.get("h"), "最高价")
                    low = _finite_positive(row.get("l"), "最低价")
                    close = _finite_positive(row.get("c"), "收盘价")
                    volume = row.get("v")
                    if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isfinite(float(volume)) or volume < 0:
                        raise ValueError("成交量无效")
                    if high < max(opening, low, close) or low > min(opening, high, close):
                        raise ValueError("OHLC关系无效")
                    if previous_ts is not None and ts <= previous_ts:
                        raise ValueError("K线时间重复或倒退")
                except (ValueError, TypeError, OverflowError) as error:
                    raise AlpacaMarketDataError(f"{symbol} K线校验失败：{error}") from None
                parsed.append({
                    "symbol": symbol, "open_time": ts, "timestamp": ts,
                    "open": opening, "high": high, "low": low, "close": close,
                    "volume": float(volume), "source": f"alpaca_{self.feed}",
                    "timestamp_kind": "exchange", "asset_class": "us_equity",
                })
                previous_ts = ts
            result[symbol] = parsed
        if payload.get("next_page_token"):
            # Do not silently return an incomplete dataset. Pagination is explicit.
            raise AlpacaMarketDataError("K线结果仍有下一页；请缩小时间范围或提高limit后重试")
        return result


class AlpacaStockWebSocket:
    """Reconnectable market-data-only WebSocket for trades, quotes and minute bars."""

    def __init__(self, api_key, secret_key, symbols, *, feed="iex",
                 on_event=None, reconnect_delay=2.0, max_reconnect_delay=30.0):
        if not isinstance(api_key, str) or not api_key.strip() or not isinstance(secret_key, str) or not secret_key.strip():
            raise ValueError("必须提供Alpaca行情API凭据")
        if not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= 100:
            raise ValueError("symbols必须包含1到100个美股代码")
        self.symbols = tuple(validate_stock_symbol(item) for item in symbols)
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("symbols不能重复")
        if feed not in _ALLOWED_FEEDS:
            raise ValueError("feed仅支持iex、sip或delayed_sip")
        if on_event is not None and not callable(on_event):
            raise ValueError("on_event必须可调用")
        if not (0.1 <= reconnect_delay <= max_reconnect_delay <= 300):
            raise ValueError("重连间隔配置无效")
        self.api_key, self.secret_key = api_key, secret_key
        self.feed, self.on_event = feed, on_event
        self.reconnect_delay, self.max_reconnect_delay = reconnect_delay, max_reconnect_delay
        self.stop_event = threading.Event()
        self._app = None

    @staticmethod
    def _parse_event(message, *, feed="iex", received_at_ms=None):
        if not isinstance(message, dict):
            raise ValueError("WebSocket事件必须是对象")
        kind = message.get("T")
        symbol = validate_stock_symbol(message.get("S"))
        timestamp = _timestamp_ms(message.get("t"))
        received = received_at_ms if received_at_ms is not None else int(time.time() * 1000)
        base = {
            "symbol": symbol, "timestamp": timestamp,
            "timestamp_kind": "exchange", "received_at_ms": received,
            "source": f"alpaca_{feed}", "asset_class": "us_equity",
            "event_type": kind,
        }
        if kind == "t":
            base.update(price=_finite_positive(message.get("p"), "成交价"), size=message.get("s"))
            if isinstance(base["size"], bool) or not isinstance(base["size"], int) or base["size"] <= 0:
                raise ValueError("成交量无效")
        elif kind == "q":
            bid = _finite_positive(message.get("bp"), "买价")
            ask = _finite_positive(message.get("ap"), "卖价")
            bid_size, ask_size = message.get("bs"), message.get("as")
            if (isinstance(bid_size, bool) or not isinstance(bid_size, int) or bid_size < 0
                    or isinstance(ask_size, bool) or not isinstance(ask_size, int) or ask_size < 0):
                raise ValueError("报价数量无效")
            if ask < bid:
                raise ValueError("报价交叉，拒绝使用")
            base.update(bid=bid, ask=ask, price=(bid + ask) / 2,
                        bid_size=bid_size, ask_size=ask_size)
        elif kind in {"b", "u", "d"}:
            opening = _finite_positive(message.get("o"), "开盘价")
            high = _finite_positive(message.get("h"), "最高价")
            low = _finite_positive(message.get("l"), "最低价")
            close = _finite_positive(message.get("c"), "收盘价")
            volume = message.get("v")
            if high < max(opening, low, close) or low > min(opening, high, close):
                raise ValueError("OHLC关系无效")
            if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isfinite(float(volume)) or volume < 0:
                raise ValueError("成交量无效")
            base.update(open=opening, high=high, low=low, close=close,
                        price=close, volume=float(volume))
        else:
            raise ValueError("不支持的美股行情事件类型")
        return base

    def stop(self):
        self.stop_event.set()
        app = self._app
        if app is not None:
            app.close()

    def run_forever(self):
        delay = self.reconnect_delay
        while not self.stop_event.is_set():
            authenticated = {"value": False}
            def on_open(app):
                app.send(json.dumps({
                    "action": "auth", "key": self.api_key, "secret": self.secret_key,
                }))
            def on_message(app, raw):
                try:
                    messages = json.loads(raw)
                    if not isinstance(messages, list):
                        raise ValueError("WebSocket消息必须是数组")
                    for message in messages:
                        if not isinstance(message, dict):
                            continue
                        if message.get("T") == "success" and message.get("msg") == "authenticated":
                            authenticated["value"] = True
                            app.send(json.dumps({
                                "action": "subscribe",
                                "trades": list(self.symbols),
                                "quotes": list(self.symbols),
                                "bars": list(self.symbols),
                            }))
                        elif message.get("T") == "error":
                            app.close()
                        elif message.get("T") in {"t", "q", "b", "u", "d"}:
                            event = self._parse_event(message, feed=self.feed)
                            if event["symbol"] in self.symbols and self.on_event:
                                self.on_event(event)
                except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                    # Invalid messages are discarded; they never enter strategy/risk logic.
                    return
            self._app = websocket.WebSocketApp(
                f"{STREAM_BASE_URL}/{self.feed}",
                on_open=on_open, on_message=on_message,
            )
            self._app.run_forever(ping_interval=20, ping_timeout=10)
            self._app = None
            if self.stop_event.wait(delay):
                break
            delay = min(self.max_reconnect_delay, delay * 2)
