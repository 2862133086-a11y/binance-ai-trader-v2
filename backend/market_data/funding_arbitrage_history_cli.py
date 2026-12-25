"""资金费率套利历史数据采集并写入SQLite的命令行入口。

示例：
python -m backend.market_data.funding_arbitrage_history_cli \
  --symbol BTCUSDT --start-time-ms 1700000000000 \
  --end-time-ms 1700100000000 --database data/funding_history.sqlite3
"""
import argparse
import json
import sqlite3
import sys

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.funding_arbitrage_market_data import (
    get_historical_funding_settlement_events_paginated,
)


def build_parser():
    parser = argparse.ArgumentParser(
        description="下载币安历史资金费结算事件并持久化到本地SQLite（只读公开数据）"
    )
    parser.add_argument("--symbol", required=True, help="币安USDT永续交易对，例如BTCUSDT")
    parser.add_argument("--start-time-ms", required=True, type=int)
    parser.add_argument("--end-time-ms", required=True, type=int)
    parser.add_argument(
        "--max-events",
        type=int,
        default=50,
        help="本次最多下载的结算事件数（50至200，可分页）",
    )
    parser.add_argument(
        "--database",
        default="data/funding_arbitrage_history.sqlite3",
        help="SQLite数据库路径",
    )
    parser.add_argument(
        "--activity-lock-database",
        default=DEFAULT_ACTIVITY_LOCK_DATABASE,
        help="与历史清理共享的SQLite活动协调数据库",
    )
    return parser


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    args = build_parser().parse_args(argv)
    if args.start_time_ms <= 0 or args.end_time_ms <= args.start_time_ms:
        print("时间范围无效：必须为正数且开始时间早于结束时间", file=sys.stderr)
        return 2
    if not isinstance(args.symbol, str) or not args.symbol.strip():
        print("交易对无效", file=sys.stderr)
        return 2

    if isinstance(args.max_events, bool) or not 50 <= args.max_events <= 200:
        print("--max-events必须在50至200之间", file=sys.stderr)
        return 2

    result = get_historical_funding_settlement_events_paginated(
        args.symbol.strip().upper(),
        start_time_ms=args.start_time_ms,
        end_time_ms=args.end_time_ms,
        page_size=50,
        max_events=args.max_events,
    )
    if not isinstance(result, dict) or result.get("status") not in {"success", "partial"}:
        message = result.get("message", "历史数据下载失败") if isinstance(result, dict) else "历史数据响应格式无效"
        print(json.dumps({"status": "error", "message": message}, ensure_ascii=False))
        return 1

    events = result.get("data")
    if not isinstance(events, list):
        print(json.dumps({"status": "error", "message": "下载结果格式无效"}, ensure_ascii=False))
        return 1

    if events:
        try:
            with FundingArbitrageHistoryStore(args.database) as store:
                with activity_lease(args.activity_lock_database, "funding-history-cli-import"):
                    stored = store.record_settlement_events(args.symbol, events)
        except RuntimeError as exc:
            if "历史数据正在清理" in str(exc):
                print(json.dumps({"status": "blocked", "message": str(exc)}, ensure_ascii=False))
                return 2
            print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
            return 1
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
            return 1
        inserted_events = stored["inserted"]
        duplicate_events = stored["duplicates"]
    else:
        # 分页游标可能正好落在最后一条记录之后；空页表示本时间范围已采集完毕。
        inserted_events = 0
        duplicate_events = 0

    output = {
        "status": "success" if result["status"] == "success" else "partial",
        "symbol": args.symbol.strip().upper(),
        "downloaded_events": len(events),
        "inserted_events": inserted_events,
        "duplicate_events": duplicate_events,
        "database": args.database,
        "warning": result.get("warning"),
        "has_more": result.get("has_more", False),
        "next_start_time_ms": result.get("next_start_time_ms"),
        "mode": "public_market_data_only",
    }
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
