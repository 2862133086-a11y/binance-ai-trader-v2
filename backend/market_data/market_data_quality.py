"""历史市场数据质量监控与异常报告；只读，不自动修复或填补数据。"""

import argparse
import json
import sqlite3
import time

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
)


def _positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label}必须是正整数")


def _build_market_data_quality_report(
    kline_store,
    funding_store,
    borrow_store,
    dataset_store,
    *,
    symbol,
    interval,
    start_time_ms,
    end_time_ms,
    now_ms=None,
    max_kline_age_ms=900_000,
    max_funding_event_age_ms=86_400_000,
    max_borrow_rate_age_ms=86_400_000,
    limit=100_000,
):
    """检查K线连续性、跨市场对齐、资金费/借币覆盖和数据集版本。"""
    if (
        not isinstance(symbol, str) or not symbol
        or symbol != symbol.strip().upper()
        or not symbol.isalnum() or len(symbol) > 30
    ):
        raise ValueError("symbol必须是规范化交易对")
    if not isinstance(interval, str) or not interval:
        raise ValueError("interval无效")
    _positive_int(start_time_ms, "start_time_ms")
    _positive_int(end_time_ms, "end_time_ms")
    if start_time_ms > end_time_ms:
        raise ValueError("start_time_ms不能晚于end_time_ms")
    if kline_store is None or funding_store is None:
        raise ValueError("必须提供K线归档和资金费历史存储")
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    _positive_int(now_ms, "now_ms")
    for value, name in (
        (max_kline_age_ms, "max_kline_age_ms"),
        (max_funding_event_age_ms, "max_funding_event_age_ms"),
        (max_borrow_rate_age_ms, "max_borrow_rate_age_ms"),
        (limit, "limit"),
    ):
        _positive_int(value, name)
    if limit > 100_000:
        raise ValueError("limit不能超过100000")

    alerts = []
    kline_integrity = kline_store.verify_integrity()
    if not kline_integrity.get("valid"):
        alerts.append({
            "severity": "error",
            "code": "KLINE_ARCHIVE_HASH_INVALID",
            "errors": kline_integrity.get("errors", []),
        })
    borrow_integrity = borrow_store.verify_integrity() if borrow_store else None
    if borrow_integrity is not None and not borrow_integrity.get("valid"):
        alerts.append({
            "severity": "error",
            "code": "BORROW_RATE_HASH_INVALID",
            "errors": borrow_integrity.get("errors", []),
        })
    market_rows = {}
    market_gaps = {}
    for market in ("spot", "futures"):
        coverage = kline_store.coverage(market, symbol, interval)
        if not coverage:
            alerts.append({
                "severity": "error",
                "code": "KLINE_ARCHIVE_MISSING",
                "market": market,
                "message": f"{market}没有该交易对/周期的K线归档",
            })
            market_rows[market] = []
            market_gaps[market] = []
            continue
        rows = kline_store.query_klines(
            market, symbol, interval,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            limit=limit,
        )
        rows = [
            row for row in rows
            if row.get("close_time", end_time_ms + 1) <= end_time_ms
        ]
        if len(rows) >= limit:
            alerts.append({
                "severity": "warning",
                "code": "KLINE_QUERY_LIMIT_REACHED",
                "market": market,
                "message": "K线查询达到limit上限，结果可能被截断",
            })
        gaps = [
            gap for gap in kline_store.find_gaps(
                market, symbol, interval, max_gaps=100_000,
            )
            if start_time_ms <= gap <= end_time_ms
        ]
        if gaps:
            alerts.append({
                "severity": "error",
                "code": "KLINE_GAPS",
                "market": market,
                "count": len(gaps),
                "first_missing_open_time_ms": gaps[0],
                "last_missing_open_time_ms": gaps[-1],
            })
        if not rows:
            alerts.append({
                "severity": "error",
                "code": "KLINE_RANGE_EMPTY",
                "market": market,
                "message": "查询区间没有完整已归档K线",
            })
        else:
            if rows[0]["open_time"] > start_time_ms:
                alerts.append({
                    "severity": "error",
                    "code": "KLINE_RANGE_START_UNCOVERED",
                    "market": market,
                    "first_available_open_time_ms": rows[0]["open_time"],
                    "requested_start_time_ms": start_time_ms,
                })
            if rows[-1]["close_time"] < end_time_ms:
                alerts.append({
                    "severity": "error",
                    "code": "KLINE_RANGE_END_UNCOVERED",
                    "market": market,
                    "last_available_close_time_ms": rows[-1]["close_time"],
                    "requested_end_time_ms": end_time_ms,
                })
        market_rows[market] = rows
        market_gaps[market] = gaps

    spot = market_rows["spot"]
    futures = market_rows["futures"]
    spot_times = [row.get("open_time") for row in spot]
    futures_times = [row.get("open_time") for row in futures]
    aligned = bool(spot and futures) and spot_times == futures_times
    if spot and futures and not aligned:
        alerts.append({
            "severity": "error",
            "code": "SPOT_FUTURES_MISALIGNED",
            "spot_candles": len(spot),
            "perpetual_candles": len(futures),
            "message": "现货与永续开盘时间序列不完全一致；没有进行补值",
        })
    if aligned and any(
        left.get("close_time") != right.get("close_time")
        for left, right in zip(spot, futures)
    ):
        aligned = False
        alerts.append({
            "severity": "error",
            "code": "SPOT_FUTURES_CLOSE_BOUNDARY_MISMATCH",
            "message": "现货与永续K线收盘边界不一致",
        })

    last_close_times = [
        rows[-1]["close_time"]
        for rows in (spot, futures)
        if rows
    ]
    latest_common_close = min(last_close_times) if len(last_close_times) == 2 else None
    if latest_common_close is not None and latest_common_close > now_ms:
        alerts.append({
            "severity": "error",
            "code": "KLINE_TIMESTAMP_IN_FUTURE",
            "close_time_ms": latest_common_close,
            "now_ms": now_ms,
        })
    if latest_common_close is not None and 0 <= now_ms - latest_common_close > max_kline_age_ms:
        alerts.append({
            "severity": "warning",
            "code": "KLINE_DATA_STALE",
            "age_ms": now_ms - latest_common_close,
            "threshold_ms": max_kline_age_ms,
        })

    funding_events = funding_store.load_settlement_events(
        symbol,
        start_time_ms=start_time_ms,
        end_time_ms=end_time_ms,
    )
    if not funding_events:
        alerts.append({
            "severity": "warning",
            "code": "FUNDING_EVENTS_MISSING",
            "message": "查询区间没有历史资金费结算事件",
        })
    latest_funding = funding_events[-1] if funding_events else None
    if latest_funding and latest_funding["timestamp_ms"] > now_ms:
        alerts.append({
            "severity": "error",
            "code": "FUNDING_EVENT_IN_FUTURE",
            "timestamp_ms": latest_funding["timestamp_ms"],
            "now_ms": now_ms,
        })
    if latest_funding and 0 <= now_ms - latest_funding["timestamp_ms"] > max_funding_event_age_ms:
        alerts.append({
            "severity": "warning",
            "code": "FUNDING_HISTORY_STALE",
            "age_ms": now_ms - latest_funding["timestamp_ms"],
            "threshold_ms": max_funding_event_age_ms,
        })

    borrow_coverage = borrow_store.coverage(symbol) if borrow_store else []
    latest_borrow = (
        borrow_store.latest_as_of(
            symbol,
            as_of_timestamp_ms=now_ms,
            max_age_ms=max_borrow_rate_age_ms,
        )
        if borrow_store else None
    )
    if borrow_coverage and borrow_coverage[0]["last_timestamp_ms"] > now_ms:
        alerts.append({
            "severity": "error",
            "code": "BORROW_RATE_SNAPSHOT_IN_FUTURE",
            "timestamp_ms": borrow_coverage[0]["last_timestamp_ms"],
            "now_ms": now_ms,
        })
    if not borrow_coverage:
        alerts.append({
            "severity": "warning",
            "code": "BORROW_RATE_HISTORY_MISSING",
            "message": "没有历史借币利率/可借额度快照；不得假设借币成本为零",
        })
    elif latest_borrow is None:
        alerts.append({
            "severity": "warning",
            "code": "BORROW_RATE_STALE",
            "message": "最近借币利率快照已过期",
            "threshold_ms": max_borrow_rate_age_ms,
        })

    versions = (
        dataset_store.list_versions(symbol, interval, limit=100)
        if dataset_store else []
    )
    latest_dataset = None
    if not versions:
        alerts.append({
            "severity": "warning",
            "code": "SYNCHRONIZED_DATASET_MISSING",
            "message": "没有已保存的同步资金费率数据集版本",
        })
    else:
        try:
            latest_dataset = dataset_store.load(versions[0]["dataset_sha256"])
            if latest_dataset is None:
                raise ValueError("最新数据集版本不存在")
            if latest_dataset["metadata"]["end_time_ms"] > now_ms:
                alerts.append({
                    "severity": "error",
                    "code": "DATASET_END_TIME_IN_FUTURE",
                    "end_time_ms": latest_dataset["metadata"]["end_time_ms"],
                    "now_ms": now_ms,
                })
        except (ValueError, sqlite3.Error) as error:
            alerts.append({
                "severity": "error",
                "code": "DATASET_HASH_INVALID",
                "message": str(error),
            })

    status = (
        "error" if any(item["severity"] == "error" for item in alerts)
        else "warning" if alerts else "healthy"
    )
    return {
        "status": status,
        "mode": "read_only_market_data_quality",
        "symbol": symbol,
        "interval": interval,
        "requested_range": {
            "start_time_ms": start_time_ms,
            "end_time_ms": end_time_ms,
        },
        "summary": {
            "spot_candles": len(spot),
            "perpetual_candles": len(futures),
            "exactly_aligned": aligned,
            "spot_gap_count": len(market_gaps["spot"]),
            "perpetual_gap_count": len(market_gaps["futures"]),
            "funding_event_count": len(funding_events),
            "borrow_rate_snapshot_count": (
                len(borrow_store.load_snapshots(
                    symbol,
                    start_time_ms=start_time_ms,
                    end_time_ms=end_time_ms,
                )) if borrow_store else 0
            ),
            "latest_borrow_rate_snapshot_fresh": latest_borrow is not None,
            "latest_borrow_available": (
                latest_borrow["available"] if latest_borrow else None
            ),
            "latest_borrow_available_notional_usdt": (
                latest_borrow["available_notional_usdt"] if latest_borrow else None
            ),
            "dataset_version_count": len(versions),
            "latest_dataset_sha256": (
                versions[0]["dataset_sha256"] if versions else None
            ),
            "latest_common_kline_close_time_ms": latest_common_close,
        },
        "integrity": {
            "kline_archive": kline_integrity,
            "borrow_rate_history": borrow_integrity,
            "latest_dataset_sha256_verified": latest_dataset is not None,
        },
        "alerts": alerts,
        "automatic_repair": False,
        "missing_data_filled": False,
    }



def build_market_data_quality_report(
    *args,
    activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
    **kwargs,
):
    """在检查K线/资金费/借币归档期间登记活动租约，避免与两年清理并发。"""
    with activity_lease(
        activity_lock_database,
        "market-data-quality-report",
    ):
        return _build_market_data_quality_report(*args, **kwargs)




def dispatch_market_data_quality_alerts(report, dispatcher):
    """将只读质量报告中的异常转换为统一告警；不修复数据、不触发交易。"""
    if not isinstance(report, dict):
        raise ValueError("report必须是对象")
    alerts = report.get("alerts")
    if not isinstance(alerts, list):
        raise ValueError("report.alerts必须是列表")
    dispatch = getattr(dispatcher, "dispatch", None)
    if not callable(dispatch):
        raise ValueError("dispatcher必须提供dispatch方法")

    results = []
    symbol = report.get("symbol")
    if symbol is not None and (
        not isinstance(symbol, str)
        or symbol != symbol.strip().upper()
        or not symbol.isalnum()
        or len(symbol) > 30
    ):
        raise ValueError("report.symbol无效")

    for alert in alerts:
        if not isinstance(alert, dict):
            raise ValueError("质量告警条目必须是对象")
        severity = alert.get("severity", "warning")
        if severity == "error":
            normalized_severity = "critical"
        elif severity == "warning":
            normalized_severity = "warning"
        elif severity == "info":
            normalized_severity = "info"
        else:
            raise ValueError("质量告警severity无效")
        code = alert.get("code", alert.get("type"))
        if not isinstance(code, str) or not code.strip():
            raise ValueError("质量告警缺少code/type")
        message = alert.get("message") or code
        if not isinstance(message, str) or not message.strip():
            raise ValueError("质量告警message无效")
        details = {
            key: value
            for key, value in alert.items()
            if key not in {"severity", "code", "type", "message", "symbol"}
        }
        results.append(dispatch({
            "category": code[:64],
            "severity": normalized_severity,
            "symbol": alert.get("symbol", symbol),
            "message": message[:512],
            "details": details,
        }))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="历史市场数据质量检查")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True)
    parser.add_argument("--start-time-ms", type=int, required=True)
    parser.add_argument("--end-time-ms", type=int, required=True)
    parser.add_argument("--kline-db", default="data/market_history.sqlite3")
    parser.add_argument("--funding-db", default="data/funding_arbitrage_history.sqlite3")
    parser.add_argument("--borrow-db", default="data/borrow_rate_history.sqlite3")
    parser.add_argument("--dataset-db", default="data/funding_datasets.sqlite3")
    parser.add_argument("--max-kline-age-ms", type=int, default=900_000)
    parser.add_argument("--max-funding-event-age-ms", type=int, default=86_400_000)
    parser.add_argument("--max-borrow-rate-age-ms", type=int, default=86_400_000)
    args = parser.parse_args(argv)

    funding_store = None
    try:
        kline_store = KlineArchiveStore(args.kline_db)
        funding_store = FundingArbitrageHistoryStore(args.funding_db)
        borrow_store = BorrowRateHistoryStore(args.borrow_db)
        dataset_store = SynchronizedFundingDatasetStore(args.dataset_db)
        report = build_market_data_quality_report(
            kline_store,
            funding_store,
            borrow_store,
            dataset_store,
            symbol=args.symbol.strip().upper(),
            interval=args.interval,
            start_time_ms=args.start_time_ms,
            end_time_ms=args.end_time_ms,
            max_kline_age_ms=args.max_kline_age_ms,
            max_funding_event_age_ms=args.max_funding_event_age_ms,
            max_borrow_rate_age_ms=args.max_borrow_rate_age_ms,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["status"] == "error" else 0
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
        print(json.dumps({
            "status": "error",
            "mode": "read_only_market_data_quality",
            "message": str(error),
        }, ensure_ascii=False))
        return 1
    finally:
        if funding_store is not None:
            funding_store.close()


if __name__ == "__main__":
    raise SystemExit(main())
