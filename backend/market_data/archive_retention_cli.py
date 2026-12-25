"""按UTC滚动两年策略清理过期公开市场历史数据。"""
import argparse
import json
import sqlite3

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    retention_guard,
)
from backend.market_data.archive_retention import two_year_cutoff_ms
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.agg_trade_archive import AggTradeArchiveStore
from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore
from backend.market_data.funding_arbitrage_history_store import FundingArbitrageHistoryStore
from backend.market_data.research_flow_archive import ResearchFlowArchiveStore


def _selected_stores(args):
    """先打开本次清理范围内的数据库，供统一完整性预检。"""
    stores = {}
    if args.only in {"all", "market", "public-market"}:
        stores["klines"] = KlineArchiveStore(args.kline_database)
        stores["agg_trades"] = AggTradeArchiveStore(args.agg_trade_database)
        stores["research_flows"] = ResearchFlowArchiveStore(args.research_flow_database)
    if args.only in {"all", "market", "borrow"}:
        stores["borrow_rate_history"] = BorrowRateHistoryStore(
            args.borrow_database,
            activity_lock_database=args.activity_lock_database,
        )
    if args.only in {"all", "funding"}:
        stores["funding_history"] = FundingArbitrageHistoryStore(args.funding_database)
    return stores


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(description="清理两年保留期之外的公开市场历史数据")
    parser.add_argument("--now-ms", type=int, default=None, help="仅用于测试的当前UTC毫秒时间戳")
    parser.add_argument("--only", choices=("all", "market", "public-market", "borrow", "funding"), default="all")
    parser.add_argument("--kline-database", default="data/market_history.sqlite3")
    parser.add_argument("--agg-trade-database", default="data/agg_trade_history.sqlite3")
    parser.add_argument("--research-flow-database", default="data/research_flow_archive.sqlite3")
    parser.add_argument("--funding-database", default="data/funding_arbitrage_history.sqlite3")
    parser.add_argument("--borrow-database", default="data/borrow_rate_history.sqlite3")
    parser.add_argument(
        "--activity-lock-database",
        default=DEFAULT_ACTIVITY_LOCK_DATABASE,
        help="必须与回测/研究任务共享的单机SQLite活动租约库",
    )
    args = parser.parse_args(argv)
    cutoff = two_year_cutoff_ms(args.now_ms)

    report = {
        "status": "success",
        "retention_years": 2,
        "cutoff_time_ms": cutoff,
        "integrity_preflight": {},
    }
    try:
        # 独占清理租约与活动回测/研究租约共享同一协调库。
        # 任一活动任务未退出、或已有另一个清理进程时，立即fail-closed。
        with retention_guard(
            args.activity_lock_database,
            task_id="archive-retention",
            ttl_seconds=600,
        ):
            stores = _selected_stores(args)
            try:
                # 所有目标库必须先通过完整性检查，才允许对任一库执行删除，
                # 避免某个库已损坏时其他库先被部分清理。
                for name, store in stores.items():
                    try:
                        result = (
                            store.verify_integrity(activity_guard=False)
                            if name == "borrow_rate_history"
                            else store.verify_integrity()
                        )
                    except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
                        result = {"valid": False, "reason": str(error)}
                    report["integrity_preflight"][name] = result
                    if not isinstance(result, dict) or result.get("valid") is not True:
                        report["status"] = "blocked"
                        report["reason"] = f"{name}完整性预检未通过，已阻止全部清理"
                        print(json.dumps(report, ensure_ascii=False, indent=2))
                        return 2

                if "klines" in stores:
                    report["klines"] = stores["klines"].prune_before(cutoff)
                if "agg_trades" in stores:
                    report["agg_trades"] = stores["agg_trades"].prune_before(cutoff)
                if "research_flows" in stores:
                    report["research_flows"] = stores["research_flows"].prune_before(cutoff, guard_held=True)
                if "borrow_rate_history" in stores:
                    report["borrow_rate_history"] = stores["borrow_rate_history"].prune_before(cutoff)
                if "funding_history" in stores:
                    report["funding_history"] = stores["funding_history"].prune_before(cutoff)

                report["preserved"] = [
                    "paper trading account and order ledgers",
                    "risk and alert audit records",
                    "strategy approvals and experiment registry",
                    "immutable aggTrade source-file manifests",
                ]
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0
            finally:
                funding_store = stores.get("funding_history")
                if funding_store is not None:
                    funding_store.close()
    except RuntimeError as error:
        report["status"] = "blocked"
        report["reason"] = str(error)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
