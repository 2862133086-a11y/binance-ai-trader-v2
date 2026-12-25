"""高影响市场事件开仓过滤器。

只消费调用方显式注入的事件快照，不自行联网或连接交易所。
快照缺失、过期或格式无效时 fail closed；只阻止新开仓，不影响已有仓位的止损/平仓。
"""

import re
import threading
import time


_ALLOWED_SEVERITIES = frozenset({"low", "medium", "high", "critical"})
_ALLOWED_EVENT_TYPES = frozenset({
    "macro",
    "exchange_announcement",
    "security_incident",
    "token_unlock",
    "regulatory",
    "other",
})
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,30}$")
_MAX_EVENT_DURATION_MS = 30 * 24 * 60 * 60 * 1000


def _valid_timestamp(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, int)
        and value >= 0
    )


def _clean_text(value, name, max_length, required=True):
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串")
    normalized = value.strip()
    if required and not normalized:
        raise ValueError(f"{name} 不能为空")
    if len(normalized) > max_length:
        raise ValueError(f"{name} 长度超出限制")
    if any(ord(char) < 32 or ord(char) == 127 for char in normalized):
        raise ValueError(f"{name} 不能包含控制字符")
    return normalized


class MarketEventRiskFilter:
    """对宏观数据、交易所公告和其他重大事件实施开仓窗口过滤。"""

    def __init__(
        self,
        max_events=5000,
        blocked_severities=("high", "critical"),
        max_snapshot_age_ms=900_000,
        clock=None,
    ):
        if (
            isinstance(max_events, bool)
            or not isinstance(max_events, int)
            or not 1 <= max_events <= 100_000
        ):
            raise ValueError("max_events 必须是1到100000之间的整数")
        if (
            not isinstance(blocked_severities, (tuple, list, set, frozenset))
            or not blocked_severities
            or any(
                not isinstance(item, str) or item not in _ALLOWED_SEVERITIES
                for item in blocked_severities
            )
        ):
            raise ValueError("blocked_severities 无效")
        if (
            isinstance(max_snapshot_age_ms, bool)
            or not isinstance(max_snapshot_age_ms, int)
            or not 1_000 <= max_snapshot_age_ms <= 86_400_000
        ):
            raise ValueError("max_snapshot_age_ms 必须在1000到86400000之间")
        if clock is not None and not callable(clock):
            raise ValueError("clock 必须可调用")

        self.max_events = max_events
        self.blocked_severities = frozenset(blocked_severities)
        self.max_snapshot_age_ms = max_snapshot_age_ms
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._events = {}
        self._updated_at_ms = None
        self._lock = threading.RLock()

    def _now_ms(self):
        try:
            value = self._clock()
        except Exception:
            return None
        return value if _valid_timestamp(value) else None

    @staticmethod
    def _normalize_event(event):
        if not isinstance(event, dict):
            raise ValueError("每个市场事件都必须是对象")

        allowed_keys = {
            "event_id",
            "event_type",
            "severity",
            "title",
            "start_time_ms",
            "end_time_ms",
            "symbols",
            "market_wide",
            "source",
        }
        if set(event) - allowed_keys:
            raise ValueError("市场事件包含未知字段")

        event_id = _clean_text(event.get("event_id"), "event_id", 128)
        if not _EVENT_ID_RE.fullmatch(event_id):
            raise ValueError("event_id 格式无效")

        event_type = event.get("event_type")
        if not isinstance(event_type, str) or event_type not in _ALLOWED_EVENT_TYPES:
            raise ValueError("event_type 不受支持")

        severity = event.get("severity")
        if not isinstance(severity, str) or severity not in _ALLOWED_SEVERITIES:
            raise ValueError("severity 不受支持")

        title = _clean_text(event.get("title"), "title", 200)
        start_time_ms = event.get("start_time_ms")
        end_time_ms = event.get("end_time_ms")
        if (
            not _valid_timestamp(start_time_ms)
            or not _valid_timestamp(end_time_ms)
            or end_time_ms < start_time_ms
            or end_time_ms - start_time_ms > _MAX_EVENT_DURATION_MS
        ):
            raise ValueError("市场事件时间窗口无效")

        market_wide = event.get("market_wide", False)
        if not isinstance(market_wide, bool):
            raise ValueError("market_wide 必须是布尔值")

        symbols = event.get("symbols", [])
        if not isinstance(symbols, (tuple, list)) or len(symbols) > 100:
            raise ValueError("symbols 必须是最多100个交易对的列表")
        normalized_symbols = []
        for symbol in symbols:
            if not isinstance(symbol, str):
                raise ValueError("symbols 中包含无效交易对")
            symbol = symbol.strip().upper()
            if not _SYMBOL_RE.fullmatch(symbol):
                raise ValueError("symbols 中包含格式无效的交易对")
            if symbol in normalized_symbols:
                raise ValueError("symbols 不能重复")
            normalized_symbols.append(symbol)
        if not market_wide and not normalized_symbols:
            raise ValueError("非全市场事件必须至少指定一个交易对")

        source = _clean_text(
            event.get("source", "manual"),
            "source",
            100,
        )

        return {
            "event_id": event_id,
            "event_type": event_type,
            "severity": severity,
            "title": title,
            "start_time_ms": start_time_ms,
            "end_time_ms": end_time_ms,
            "symbols": tuple(normalized_symbols),
            "market_wide": market_wide,
            "source": source,
        }

    def replace_events(self, events, updated_at_ms=None):
        """原子替换完整事件快照；任何一条无效都不会部分写入。"""
        if not isinstance(events, (tuple, list)):
            raise ValueError("events 必须是列表")
        if len(events) > self.max_events:
            raise ValueError("事件数量超过配置上限")

        now_ms = self._now_ms()
        if now_ms is None:
            raise ValueError("当前时钟无效")
        if updated_at_ms is None:
            updated_at_ms = now_ms
        if (
            not _valid_timestamp(updated_at_ms)
            or updated_at_ms > now_ms
        ):
            raise ValueError("updated_at_ms 必须是有效且不晚于当前时间的毫秒时间戳")

        normalized = {}
        for raw_event in events:
            event = self._normalize_event(raw_event)
            event_id = event["event_id"]
            if event_id in normalized:
                raise ValueError("事件ID重复")
            normalized[event_id] = event

        with self._lock:
            self._events = normalized
            self._updated_at_ms = updated_at_ms

        return self.status()

    def clear(self):
        """清空快照；清空后因缺少新鲜事件数据而禁止新开仓。"""
        with self._lock:
            self._events = {}
            self._updated_at_ms = None

    def check_entry(self, symbol, now_ms=None):
        """检查某交易对当前是否处于高影响事件窗口。"""
        if not isinstance(symbol, str):
            return {
                "allowed": False,
                "reason": "市场事件过滤器收到无效交易对",
                "events": [],
            }
        symbol = symbol.strip().upper()
        if not _SYMBOL_RE.fullmatch(symbol):
            return {
                "allowed": False,
                "reason": "市场事件过滤器收到无效交易对",
                "events": [],
            }

        if now_ms is None:
            now_ms = self._now_ms()
        if not _valid_timestamp(now_ms):
            return {
                "allowed": False,
                "reason": "市场事件过滤器时钟无效，禁止开仓",
                "events": [],
            }

        with self._lock:
            updated_at_ms = self._updated_at_ms
            events = tuple(self._events.values())

        if (
            updated_at_ms is None
            or updated_at_ms > now_ms
            or now_ms - updated_at_ms > self.max_snapshot_age_ms
        ):
            return {
                "allowed": False,
                "reason": "市场事件数据快照缺失或过期，禁止开仓",
                "events": [],
                "snapshot_updated_at_ms": updated_at_ms,
            }

        matched = []
        next_allowed_at_ms = None
        for event in events:
            if event["severity"] not in self.blocked_severities:
                continue
            if not event["market_wide"] and symbol not in event["symbols"]:
                continue
            if not (
                event["start_time_ms"] <= now_ms <= event["end_time_ms"]
            ):
                continue

            matched.append({
                "event_id": event["event_id"],
                "event_type": event["event_type"],
                "severity": event["severity"],
                "title": event["title"],
                "start_time_ms": event["start_time_ms"],
                "end_time_ms": event["end_time_ms"],
                "source": event["source"],
            })
            candidate = event["end_time_ms"] + 1
            next_allowed_at_ms = (
                candidate
                if next_allowed_at_ms is None
                else max(next_allowed_at_ms, candidate)
            )

        if matched:
            return {
                "allowed": False,
                "reason": "当前处于高影响市场事件风险窗口，禁止新开仓",
                "events": matched,
                "next_allowed_at_ms": next_allowed_at_ms,
                "snapshot_updated_at_ms": updated_at_ms,
            }

        return {
            "allowed": True,
            "reason": "未处于已知高影响市场事件风险窗口",
            "events": [],
            "snapshot_updated_at_ms": updated_at_ms,
        }

    def status(self):
        with self._lock:
            return {
                "event_count": len(self._events),
                "updated_at_ms": self._updated_at_ms,
                "max_events": self.max_events,
                "max_snapshot_age_ms": self.max_snapshot_age_ms,
                "blocked_severities": sorted(self.blocked_severities),
            }
