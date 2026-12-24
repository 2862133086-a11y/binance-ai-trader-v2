"""币安 U 本位永续 diff depth 订单簿序列同步器。

仅维护公开市场数据，不生成交易信号或订单。发现序列缺口时立即失效，
必须重新获取 REST 深度快照后才能继续提供可信订单簿。
"""

from decimal import Decimal, InvalidOperation
import threading
import time


class FuturesOrderBookSynchronizer:
    def __init__(self, symbol, *, max_buffer=1000):
        if not isinstance(symbol, str) or not symbol.strip() or not symbol.strip().isalnum():
            raise ValueError("symbol 格式无效")
        if isinstance(max_buffer, bool) or not isinstance(max_buffer, int) or not 1 <= max_buffer <= 100_000:
            raise ValueError("max_buffer 必须是 1 到 100000 之间的整数")
        self.symbol = symbol.strip().upper()
        self._lock = threading.RLock()
        self.max_buffer = max_buffer
        self.last_update_id = None
        self.synchronized = False
        self._has_stream_event = False
        self._last_update_monotonic = None
        self._last_event_timestamp_ms = None
        self._bids = {}
        self._asks = {}
        self._buffer = []

    @staticmethod
    def _sequence(value, field):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{field} 必须是非负整数")
        return value

    @staticmethod
    def _levels(raw, side):
        if not isinstance(raw, list):
            raise ValueError(f"{side} 必须是列表")
        parsed = []
        for level in raw:
            if not isinstance(level, (list, tuple)) or len(level) != 2:
                raise ValueError(f"{side} 档位格式无效")
            price_raw, qty_raw = level
            if isinstance(price_raw, bool) or isinstance(qty_raw, bool):
                raise ValueError(f"{side} 价格或数量无效")
            try:
                price = Decimal(str(price_raw))
                qty = Decimal(str(qty_raw))
            except (InvalidOperation, TypeError, ValueError) as error:
                raise ValueError(f"{side} 价格或数量无效") from error
            if not price.is_finite() or not qty.is_finite() or price <= 0 or qty < 0:
                raise ValueError(f"{side} 价格或数量超出有效范围")
            parsed.append((str(price_raw), str(qty_raw), price, qty))
        if len({item[2] for item in parsed}) != len(parsed):
            raise ValueError(f"{side} 包含重复价格")
        return parsed

    def _parse_event(self, event):
        if not isinstance(event, dict):
            raise ValueError("深度事件必须是对象")
        if event.get("s") != self.symbol:
            raise ValueError("深度事件交易对不匹配")
        first = self._sequence(event.get("U"), "U")
        final = self._sequence(event.get("u"), "u")
        if first > final:
            raise ValueError("深度事件序列范围无效")
        previous = event.get("pu")
        if previous is not None:
            previous = self._sequence(previous, "pu")
        bids = self._levels(event.get("b"), "bids")
        asks = self._levels(event.get("a"), "asks")
        return {
            "U": first, "u": final, "pu": previous,
            "b": bids, "a": asks,
            "E": event.get("E"),
        }

    @staticmethod
    def _apply_side(book, levels):
        for raw_price, raw_qty, price, qty in levels:
            key = price
            if qty == Decimal(0):
                book.pop(key, None)
            else:
                book[key] = (raw_price, raw_qty)

    def _apply_event(self, event):
        self._apply_side(self._bids, event["b"])
        self._apply_side(self._asks, event["a"])
        self.last_update_id = event["u"]
        self._has_stream_event = True
        self._last_update_monotonic = time.monotonic()
        if event.get("E") is not None:
            self._last_event_timestamp_ms = event["E"]

    def _is_crossed(self):
        return bool(self._bids and self._asks) and max(self._bids) >= min(self._asks)

    def _invalidate(self, reason, event=None):
        self.synchronized = False
        self._has_stream_event = False
        self._last_update_monotonic = None
        self._last_event_timestamp_ms = None
        self.last_update_id = None
        self._bids.clear()
        self._asks.clear()
        self._buffer = [event] if event is not None else []
        return {"status": "gap", "message": reason, "synchronized": False}

    def invalidate(self, reason):
        with self._lock:
            return self._invalidate(str(reason))

    def add_event(self, event):
        with self._lock:
            return self._add_event_locked(event)

    def _add_event_locked(self, event):
        try:
            parsed = self._parse_event(event)
        except ValueError as error:
            return {"status": "error", "message": str(error), "synchronized": False}

        if not self.synchronized:
            self._buffer.append(parsed)
            if len(self._buffer) > self.max_buffer:
                self._buffer.clear()
                return {"status": "error", "message": "深度事件缓冲区溢出，必须重新获取快照", "synchronized": False}
            return {"status": "buffered", "synchronized": False, "buffered": len(self._buffer)}

        if parsed["u"] <= self.last_update_id:
            return {"status": "stale", "synchronized": True, "last_update_id": self.last_update_id}

        contiguous = (
            parsed["U"] <= self.last_update_id + 1 <= parsed["u"]
            if not self._has_stream_event
            else parsed["pu"] == self.last_update_id
        )
        if not contiguous:
            return self._invalidate("检测到 diff depth 序列缺口，订单簿已失效，必须重新获取 REST 快照", parsed)

        self._apply_event(parsed)
        if self._is_crossed():
            return self._invalidate("订单簿出现交叉盘口，已失效并要求重新获取 REST 快照")
        return {"status": "updated", "synchronized": True, "last_update_id": self.last_update_id}

    def load_snapshot(self, snapshot):
        with self._lock:
            return self._load_snapshot_locked(snapshot)

    def _load_snapshot_locked(self, snapshot):
        if not isinstance(snapshot, dict):
            return {"status": "error", "message": "REST 快照必须是对象", "synchronized": False}
        try:
            snapshot_id = self._sequence(snapshot.get("lastUpdateId"), "lastUpdateId")
            bids = self._levels(snapshot.get("bids"), "bids")
            asks = self._levels(snapshot.get("asks"), "asks")
        except ValueError as error:
            return {"status": "error", "message": str(error), "synchronized": False}

        self.last_update_id = snapshot_id
        self._bids = {item[2]: (item[0], item[1]) for item in bids if item[3] > Decimal(0)}
        self._asks = {item[2]: (item[0], item[1]) for item in asks if item[3] > 0}
        self.synchronized = False
        self._has_stream_event = False

        pending = self._buffer
        self._buffer = []
        for event in pending:
            if event["u"] <= self.last_update_id:
                continue
            contiguous = (
                event["U"] <= self.last_update_id + 1 <= event["u"]
                if not self._has_stream_event
                else event["pu"] == self.last_update_id
            )
            if not contiguous:
                return self._invalidate("REST 快照与缓冲 diff depth 无法连续衔接，必须重新获取快照")
            self._apply_event(event)

        if self._is_crossed():
            return self._invalidate("REST 快照同步后出现交叉盘口，订单簿已失效")
        if self._last_update_monotonic is None:
            self._last_update_monotonic = time.monotonic()
        self.synchronized = True
        return {"status": "synchronized", "synchronized": True, "last_update_id": self.last_update_id}

    def snapshot(self, *, depth=None, max_age_ms=None):
        with self._lock:
            return self._snapshot_locked(depth=depth, max_age_ms=max_age_ms)

    def _snapshot_locked(self, *, depth=None, max_age_ms=None):
        if not self.synchronized:
            return {"status": "error", "message": "订单簿尚未同步或已因序列缺口失效", "synchronized": False}
        if depth is not None and (
            isinstance(depth, bool) or not isinstance(depth, int) or depth < 1
        ):
            return {"status": "error", "message": "depth 必须是正整数", "synchronized": True}
        if max_age_ms is not None and (
            isinstance(max_age_ms, bool)
            or not isinstance(max_age_ms, int)
            or not 100 <= max_age_ms <= 60_000
        ):
            return {"status": "error", "message": "max_age_ms 必须是 100 到 60000 毫秒之间的整数", "synchronized": True}
        age_ms = max(
            0,
            int((time.monotonic() - self._last_update_monotonic) * 1000),
        )
        if max_age_ms is not None and age_ms > max_age_ms:
            self._invalidate("本地订单簿超过最大允许新鲜度，已隔离")
            return {
                "status": "stale",
                "message": "本地订单簿超过最大允许新鲜度，已隔离",
                "age_ms": age_ms,
                "synchronized": False,
            }
        bids = [list(self._bids[key]) for key in sorted(self._bids, reverse=True)]
        asks = [list(self._asks[key]) for key in sorted(self._asks)]
        if depth is not None:
            bids = bids[:depth]
            asks = asks[:depth]
        return {
            "status": "success",
            "symbol": self.symbol,
            "last_update_id": self.last_update_id,
            "timestamp": self._last_event_timestamp_ms,
            "age_ms": age_ms,
            "bids": bids,
            "asks": asks,
            "synchronized": True,
        }
