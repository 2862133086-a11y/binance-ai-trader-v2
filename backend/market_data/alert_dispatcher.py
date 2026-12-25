"""只读运行告警分发器：去重、冷却和有界状态，不触发任何交易操作。"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from typing import Callable


class AlertDispatchError(RuntimeError):
    """告警配置或事件无效。"""


class MarketAlertDispatcher:
    """将告警交给注入的sink；sink失败时不吞掉事件、不标记已发送。"""

    def __init__(
        self,
        sink: Callable[[dict], object],
        *,
        cooldown_seconds: float = 300.0,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not callable(sink):
            raise AlertDispatchError("sink必须可调用")
        if (
            isinstance(cooldown_seconds, bool)
            or not isinstance(cooldown_seconds, (int, float))
            or not math.isfinite(float(cooldown_seconds))
            or not 0 <= float(cooldown_seconds) <= 86_400
        ):
            raise AlertDispatchError("cooldown_seconds必须在0到86400之间")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or not 1 <= max_entries <= 100_000:
            raise AlertDispatchError("max_entries必须在1到100000之间")
        if not callable(clock):
            raise AlertDispatchError("clock必须可调用")
        self._sink = sink
        self._cooldown = float(cooldown_seconds)
        self._max_entries = max_entries
        self._clock = clock
        self._last_sent: dict[str, float] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _normalize(event: dict) -> dict:
        if not isinstance(event, dict):
            raise AlertDispatchError("event必须是对象")
        category = event.get("category")
        severity = event.get("severity", "warning")
        symbol = event.get("symbol")
        message = event.get("message")
        if not isinstance(category, str) or not category.strip() or len(category) > 64:
            raise AlertDispatchError("category必须是1到64字符")
        if not isinstance(severity, str) or severity not in {"info", "warning", "critical"}:
            raise AlertDispatchError("severity无效")
        if symbol is not None and (
            not isinstance(symbol, str)
            or symbol != symbol.strip().upper()
            or not symbol.isalnum()
            or len(symbol) > 30
        ):
            raise AlertDispatchError("symbol必须是规范的大写交易对")
        if not isinstance(message, str) or not message.strip() or len(message) > 512:
            raise AlertDispatchError("message必须是1到512字符")
        details = event.get("details", {})
        if not isinstance(details, dict) or len(details) > 32:
            raise AlertDispatchError("details必须是最多32项的对象")
        try:
            encoded = json.dumps(details, ensure_ascii=False, allow_nan=False, sort_keys=True)
        except (TypeError, ValueError):
            raise AlertDispatchError("details必须是有限JSON数据") from None
        if len(encoded) > 4096:
            raise AlertDispatchError("details过大")
        return {
            "category": category.strip(),
            "severity": severity,
            "symbol": symbol,
            "message": message.strip(),
            "details": details,
        }

    @staticmethod
    def _fingerprint(event: dict) -> str:
        identity = {
            "category": event["category"],
            "severity": event["severity"],
            "symbol": event["symbol"],
            "message": event["message"],
        }
        raw = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def dispatch(self, event: dict) -> dict:
        normalized = self._normalize(event)
        fingerprint = self._fingerprint(normalized)
        with self._lock:
            now = float(self._clock())
            if not math.isfinite(now):
                raise AlertDispatchError("clock返回值无效")
            last = self._last_sent.get(fingerprint)
            if last is not None and now - last < self._cooldown:
                return {"status": "suppressed", "fingerprint": fingerprint}
            payload = {**normalized, "fingerprint": fingerprint}
            # 在锁内调用sink，避免同一指纹并发重复发送；sink异常时保留重试机会。
            self._sink(payload)
            self._last_sent[fingerprint] = now
            if len(self._last_sent) > self._max_entries:
                oldest = sorted(self._last_sent.items(), key=lambda item: item[1])
                for key, _ in oldest[: len(self._last_sent) - self._max_entries]:
                    self._last_sent.pop(key, None)
            return {"status": "sent", "fingerprint": fingerprint}

    def clear(self) -> None:
        """清空进程内去重状态；不影响已发送告警或外部sink。"""
        with self._lock:
            self._last_sent.clear()

    def status(self) -> dict:
        with self._lock:
            return {
                "tracked_fingerprints": len(self._last_sent),
                "cooldown_seconds": self._cooldown,
                "max_entries": self._max_entries,
            }
