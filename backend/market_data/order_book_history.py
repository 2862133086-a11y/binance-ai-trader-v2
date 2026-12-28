"""Persistent public order-book snapshots for research-only liquidity metrics.

The store records bounded top-of-book depth and spread observations in SQLite.
It never connects to account endpoints and never submits orders.
"""
from __future__ import annotations

import math
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,26}USDT$")


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def summarize_order_book(order_book, depth_levels=20):
    """Validate a Binance public depth payload and summarize its top N levels."""
    if not isinstance(order_book, dict):
        raise ValueError("订单簿必须是字典")
    symbol = order_book.get("symbol")
    if not isinstance(symbol, str) or not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError("订单簿交易对无效")
    timestamp = order_book.get("timestamp")
    update_id = order_book.get("last_update_id")
    if (
        isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0
        or isinstance(update_id, bool) or not isinstance(update_id, int) or update_id < 0
    ):
        raise ValueError("订单簿时间戳或更新编号无效")
    if isinstance(depth_levels, bool) or not isinstance(depth_levels, int) or not 1 <= depth_levels <= 100:
        raise ValueError("depth_levels必须在1到100之间")

    sides = {}
    for side in ("bids", "asks"):
        raw_levels = order_book.get(side)
        if not isinstance(raw_levels, list) or not raw_levels:
            raise ValueError(f"{side}盘口为空或格式无效")
        levels = []
        for level in raw_levels[:depth_levels]:
            if not isinstance(level, (list, tuple)) or len(level) < 2:
                raise ValueError(f"{side}盘口档位格式无效")
            price, quantity = _number(level[0]), _number(level[1])
            if price is None or quantity is None or price <= 0 or quantity <= 0:
                raise ValueError(f"{side}盘口价格或数量无效")
            levels.append((price, quantity))
        if not levels:
            raise ValueError(f"{side}盘口缺少有效档位")
        sides[side] = levels

    bids, asks = sides["bids"], sides["asks"]
    if any(bids[i][0] < bids[i + 1][0] for i in range(len(bids) - 1)):
        raise ValueError("买盘价格顺序无效")
    if any(asks[i][0] > asks[i + 1][0] for i in range(len(asks) - 1)):
        raise ValueError("卖盘价格顺序无效")
    best_bid, best_ask = bids[0][0], asks[0][0]
    if best_bid >= best_ask:
        raise ValueError("订单簿交叉或价差无效")

    bid_depth = math.fsum(price * quantity for price, quantity in bids)
    ask_depth = math.fsum(price * quantity for price, quantity in asks)
    total_depth = bid_depth + ask_depth
    mid_price = (best_bid + best_ask) / 2.0
    spread_bps = ((best_ask - best_bid) / mid_price) * 10000.0
    if not all(math.isfinite(value) and value > 0 for value in (
        bid_depth, ask_depth, total_depth, mid_price, spread_bps
    )):
        raise ValueError("订单簿深度或价差计算结果无效")

    return {
        "symbol": symbol,
        "timestamp": timestamp,
        "last_update_id": update_id,
        "bid_depth_usdt": bid_depth,
        "ask_depth_usdt": ask_depth,
        "total_depth_usdt": total_depth,
        "mid_price": mid_price,
        "spread_bps": spread_bps,
        "book_imbalance": (bid_depth - ask_depth) / total_depth,
    }


class OrderBookHistoryStore:
    """SQLite-backed order-book history with a minimum baseline separation."""

    def __init__(
        self,
        database_path,
        baseline_min_age_seconds=300,
        baseline_max_age_seconds=3600,
        retention_seconds=7 * 86400,
        max_snapshot_age_seconds=90,
    ):
        self.database_path = Path(database_path)
        values = (
            baseline_min_age_seconds,
            baseline_max_age_seconds,
            retention_seconds,
            max_snapshot_age_seconds,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0
            for value in values
        ):
            raise ValueError("历史记录时间参数必须是有限正数")
        if baseline_max_age_seconds <= baseline_min_age_seconds:
            raise ValueError("baseline_max_age_seconds必须大于最小基准间隔")
        if retention_seconds < baseline_max_age_seconds:
            raise ValueError("retention_seconds不能短于基准最大间隔")
        self.baseline_min_age_seconds = float(baseline_min_age_seconds)
        self.baseline_max_age_seconds = float(baseline_max_age_seconds)
        self.retention_seconds = float(retention_seconds)
        self.max_snapshot_age_seconds = float(max_snapshot_age_seconds)
        self._initialize()

    def _connect(self):
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.database_path.is_symlink():
            raise ValueError("订单簿历史数据库不能是符号链接")
        if self.database_path.exists():
            info = self.database_path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("订单簿历史数据库必须是单链接普通文件")
        connection = sqlite3.connect(str(self.database_path), timeout=10)
        os.chmod(self.database_path, 0o600)
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize(self):
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS order_book_snapshots (
                    symbol TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    update_id INTEGER NOT NULL,
                    bid_depth_usdt REAL NOT NULL,
                    ask_depth_usdt REAL NOT NULL,
                    total_depth_usdt REAL NOT NULL,
                    mid_price REAL NOT NULL,
                    spread_bps REAL NOT NULL,
                    book_imbalance REAL NOT NULL,
                    PRIMARY KEY (symbol, timestamp_ms)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_order_book_symbol_time "
                "ON order_book_snapshots(symbol, timestamp_ms)"
            )

    def record(self, order_book, now_ms=None):
        """Persist one snapshot and compare it with a sufficiently old baseline."""
        snapshot = summarize_order_book(order_book)
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
            raise ValueError("now_ms无效")
        if snapshot["timestamp"] > now_ms + 30000:
            raise ValueError("订单簿时间戳超前")
        if now_ms - snapshot["timestamp"] > self.max_snapshot_age_seconds * 1000:
            return {"status": "stale", "symbol": snapshot["symbol"], "metrics": None}
        symbol = snapshot["symbol"]
        baseline_min_ms = snapshot["timestamp"] - int(self.baseline_min_age_seconds * 1000)
        baseline_max_ms = snapshot["timestamp"] - int(self.baseline_max_age_seconds * 1000)
        retention_cutoff = snapshot["timestamp"] - int(self.retention_seconds * 1000)

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                "SELECT timestamp_ms FROM order_book_snapshots "
                "WHERE symbol = ? ORDER BY timestamp_ms DESC LIMIT 1",
                (symbol,),
            ).fetchone()
            if latest is not None and snapshot["timestamp"] <= latest[0]:
                raise ValueError("订单簿快照时间戳重复或倒退")
            baseline = connection.execute(
                """
                SELECT total_depth_usdt, spread_bps, timestamp_ms
                FROM order_book_snapshots
                WHERE symbol = ? AND timestamp_ms <= ? AND timestamp_ms >= ?
                ORDER BY timestamp_ms DESC LIMIT 1
                """,
                (symbol, baseline_min_ms, baseline_max_ms),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO order_book_snapshots (
                    symbol, timestamp_ms, update_id, bid_depth_usdt,
                    ask_depth_usdt, total_depth_usdt, mid_price,
                    spread_bps, book_imbalance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol, snapshot["timestamp"], snapshot["last_update_id"],
                    snapshot["bid_depth_usdt"], snapshot["ask_depth_usdt"],
                    snapshot["total_depth_usdt"], snapshot["mid_price"],
                    snapshot["spread_bps"], snapshot["book_imbalance"],
                ),
            )
            connection.execute(
                "DELETE FROM order_book_snapshots WHERE timestamp_ms < ?",
                (retention_cutoff,),
            )

        if baseline is None:
            return {
                "status": "baseline_pending",
                "symbol": symbol,
                "snapshot": snapshot,
                "metrics": None,
                "message": "已记录盘口快照，等待足够时间形成历史基准",
            }
        baseline_depth, baseline_spread, baseline_timestamp = baseline
        if baseline_depth <= 0 or baseline_spread <= 0:
            return {"status": "invalid_baseline", "symbol": symbol, "metrics": None}
        depth_change = (snapshot["total_depth_usdt"] / baseline_depth - 1.0) * 100.0
        spread_change = (snapshot["spread_bps"] / baseline_spread - 1.0) * 100.0
        if not math.isfinite(depth_change) or not math.isfinite(spread_change):
            return {"status": "invalid_data", "symbol": symbol, "metrics": None}
        return {
            "status": "success",
            "symbol": symbol,
            "snapshot": snapshot,
            "baseline_timestamp": baseline_timestamp,
            "metrics": {
                "order_book_depth_change_percent": round(depth_change, 4),
                "spread_change_percent": round(spread_change, 4),
                "current_depth_usdt": round(snapshot["total_depth_usdt"], 4),
                "current_spread_bps": round(snapshot["spread_bps"], 4),
                "book_imbalance": round(snapshot["book_imbalance"], 6),
            },
            "liquidity_quality": "unrated",
            "message": "盘口历史变化已计算；流动性等级需按币种和市场状态校准",
        }
