"""联合回放公开 aggTrade 与已同步 diff-depth 快照（仅研究用途）。

该报告把逐笔主动成交路径与可验证订单簿路径对齐到同一时间窗口。
它不重建交易所完整撮合队列，不把公开成交当作自身订单回报，也不接入下单。
"""
from __future__ import annotations

import math
from statistics import fmean

from backend.backtest.agg_trade_execution_research import (
    build_agg_trade_execution_research_report,
)
from backend.trading.agg_trade_queue_replay import validate_agg_trade_batch

MAX_SAMPLES = 500
MAX_BOOK_SNAPSHOTS = 20_000
MAX_LEVELS = 100
DEFAULT_MAX_BOOK_AGE_MS = 5_000


def _positive(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a positive finite number") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return number


def _book_path(snapshots, *, symbol, start_ms, end_ms, max_book_age_ms):
    if not isinstance(snapshots, list) or not snapshots:
        raise ValueError("book_snapshots must be a non-empty list")
    if len(snapshots) > MAX_BOOK_SNAPSHOTS:
        raise ValueError("too many order-book snapshots")
    if isinstance(max_book_age_ms, bool) or not isinstance(max_book_age_ms, int) or not 100 <= max_book_age_ms <= 60_000:
        raise ValueError("max_book_age_ms must be between 100 and 60000")
    rows = []
    previous_ts = 0
    for index, snapshot in enumerate(snapshots):
        if not isinstance(snapshot, dict):
            raise ValueError(f"book snapshot {index} must be an object")
        if snapshot.get("symbol") != symbol or snapshot.get("synchronized") is not True:
            raise ValueError(f"book snapshot {index} is unsynchronized or symbol-mismatched")
        timestamp = snapshot.get("timestamp")
        age_ms = snapshot.get("age_ms", 0)
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= previous_ts:
            raise ValueError("book snapshot timestamps must be strictly chronological")
        if isinstance(age_ms, bool) or not isinstance(age_ms, int) or not 0 <= age_ms <= max_book_age_ms:
            raise ValueError(f"book snapshot {index} is stale or has invalid age")
        if timestamp < start_ms or timestamp > end_ms:
            raise ValueError("book snapshot falls outside the aggTrade replay window")
        bids, asks = snapshot.get("bids"), snapshot.get("asks")
        if not isinstance(bids, list) or not isinstance(asks, list) or not bids or not asks:
            raise ValueError(f"book snapshot {index} has no two-sided depth")
        if len(bids) > MAX_LEVELS or len(asks) > MAX_LEVELS:
            raise ValueError("book snapshot level count exceeds limit")

        def levels(raw, label):
            parsed = []
            for level in raw:
                if not isinstance(level, (list, tuple)) or len(level) != 2:
                    raise ValueError(f"{label} level is invalid")
                price, qty = _positive(level[0], f"{label} price"), _positive(level[1], f"{label} quantity")
                parsed.append((price, qty))
            return parsed

        bid_levels, ask_levels = levels(bids, "bid"), levels(asks, "ask")
        if any(bid_levels[i][0] <= bid_levels[i + 1][0] for i in range(len(bid_levels) - 1)):
            raise ValueError("bid levels must be strictly descending")
        if any(ask_levels[i][0] >= ask_levels[i + 1][0] for i in range(len(ask_levels) - 1)):
            raise ValueError("ask levels must be strictly ascending")
        best_bid, best_ask = bid_levels[0][0], ask_levels[0][0]
        if best_bid >= best_ask:
            raise ValueError("crossed or locked order book is not accepted")
        bid_qty = math.fsum(qty for _, qty in bid_levels)
        ask_qty = math.fsum(qty for _, qty in ask_levels)
        total_qty = bid_qty + ask_qty
        mid = (best_bid + best_ask) / 2
        imbalance = (bid_qty - ask_qty) / total_qty if total_qty else 0.0
        spread_bps = (best_ask - best_bid) / mid * 10_000
        microprice = (best_ask * bid_levels[0][1] + best_bid * ask_levels[0][1]) / (bid_levels[0][1] + ask_levels[0][1])
        rows.append({
            "timestamp_ms": timestamp,
            "age_ms": age_ms,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid_price": mid,
            "spread_bps": spread_bps,
            "bid_depth_quantity": bid_qty,
            "ask_depth_quantity": ask_qty,
            "top_of_book_imbalance": imbalance,
            "microprice": microprice,
        })
        previous_ts = timestamp

    spreads = [row["spread_bps"] for row in rows]
    depths = [row["bid_depth_quantity"] + row["ask_depth_quantity"] for row in rows]
    imbalances = [row["top_of_book_imbalance"] for row in rows]
    return {
        "snapshot_count": len(rows),
        "first_snapshot_ms": rows[0]["timestamp_ms"],
        "last_snapshot_ms": rows[-1]["timestamp_ms"],
        "mean_spread_bps": fmean(spreads),
        "max_spread_bps": max(spreads),
        "min_total_depth_quantity": min(depths),
        "mean_total_depth_quantity": fmean(depths),
        "mean_top_of_book_imbalance": fmean(imbalances),
        "max_abs_top_of_book_imbalance": max(abs(value) for value in imbalances),
        "snapshots": rows,
        "book_path_validated": True,
    }


def build_joint_agg_trade_orderbook_replay_report(
    samples, *, queue_ahead_multipliers=(0.0, 0.5, 1.0, 2.0),
    max_book_age_ms=DEFAULT_MAX_BOOK_AGE_MS,
):
    """按样本把公开 aggTrade 与同步订单簿路径对齐并进行队列假设敏感性分析。

    每个样本需包含 symbol/side/limit_price/order_quantity/queue_ahead_quantity、
    regime、events（Binance aggTrade）及 book_snapshots（同步器 snapshot 输出）。
    """
    if not isinstance(samples, list) or not samples or len(samples) > MAX_SAMPLES:
        raise ValueError("samples must be a non-empty bounded list")
    queue_samples = []
    output = []
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict):
            raise ValueError(f"sample {index} must be an object")
        symbol = sample.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip() or not symbol.isalnum():
            raise ValueError(f"sample {index} symbol is invalid")
        symbol = symbol.upper()
        events = validate_agg_trade_batch(sample.get("events"), expected_symbol=symbol)
        start_ms, end_ms = events[0]["timestamp_ms"], events[-1]["timestamp_ms"]
        book = _book_path(
            sample.get("book_snapshots"), symbol=symbol,
            start_ms=start_ms, end_ms=end_ms, max_book_age_ms=max_book_age_ms,
        )
        queue_sample = {
            "sample_id": str(sample.get("sample_id", index + 1)),
            "regime": sample.get("regime"),
            "symbol": symbol,
            "side": sample.get("side"),
            "limit_price": sample.get("limit_price"),
            "order_quantity": sample.get("order_quantity"),
            "queue_ahead_quantity": sample.get("queue_ahead_quantity"),
            "events": sample.get("events"),
        }
        queue_samples.append(queue_sample)
        output.append({
            "sample_id": queue_sample["sample_id"],
            "symbol": symbol,
            "regime": queue_sample["regime"],
            "agg_trade_window_ms": [start_ms, end_ms],
            "agg_trade_event_count": len(events),
            "agg_trade_id_contiguous": all(
                right["trade_id"] == left["trade_id"] + 1
                for left, right in zip(events, events[1:])
            ),
            "order_book_path": book,
        })

    queue_report = build_agg_trade_execution_research_report(
        queue_samples, queue_ahead_multipliers=queue_ahead_multipliers,
    )
    for row, queue_row in zip(output, queue_report["samples"]):
        row["queue_sensitivity"] = queue_row["scenarios"]
    return {
        "status": "success",
        "mode": "joint_public_aggtrade_synchronized_orderbook_research",
        "sample_count": len(output),
        "samples": output,
        "queue_ahead_multipliers": queue_report["queue_ahead_multipliers"],
        "execution_enabled": False,
        "automatic_strategy_selection": False,
        "trading_authorized": False,
        "warning": (
            "订单簿快照是离散采样，不包含快照之间的全部撤单/新增队列事件；公开 aggTrade "
            "不是自身订单回报，也不能单独重建队列优先级。队列成交率仅为假设敏感性估算，"
            "不得称为实测成交率或据此保证成交。必须另行用模拟委托回报、手续费、延迟和 "
            "bid/ask adverse selection 数据校准；数据缺口或样本覆盖不足时不得用于自动交易。"
        ),
    }
