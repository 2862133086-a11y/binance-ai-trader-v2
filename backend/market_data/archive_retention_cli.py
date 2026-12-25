"""按UTC滚动两年策略清理过期公开市场历史数据。"""
import argparse
import json

from backend.market_data.archive_retention import two_year_cutoff_ms
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.agg_trade_archive import AggTradeArchiveStore
from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore
from backend.market_data.funding_arbitrage_history_store import FundingArbitrageHistoryStore


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(description="清理两年保留期之外的公开市场历史数据")
    parser.add_argument("--now-ms", type=int, default=None, help="仅用于测试的当前UTC毫秒时间戳")
    parser.add_argument("--only", choices=("all", "market", "public-market", "borrow", "funding"), default="all")
    parser.add_argument("--kline-database", default="data/market_history.sqlite3")
    parser.add_argument("--agg-trade-database", default="data/agg_trade_history.sqlite3")
    parser.add_argument("--funding-database", default="data/funding_arbitrage_history.sqlite3")
    parser.add_argument("--borrow-database", default="data/borrow_rate_history.sqlite3")
    args = parser.parse_args(argv)
    cutoff = two_year_cutoff_ms(args.now_ms)

    report = {
        "status": "success",
        "retention_years": 2,
        "cutoff_time_ms": cutoff,
    }
    if args.only in {"all", "market", "public-market"}:
        kline = KlineArchiveStore(args.kline_database)
        agg_trade = AggTradeArchiveStore(args.agg_trade_database)
        report.update({
            "klines": kline.prune_before(cutoff),
            "agg_trades": agg_trade.prune_before(cutoff),
        })
    if args.only in {"all", "market", "borrow"}:
        borrow = BorrowRateHistoryStore(args.borrow_database)
        report["borrow_rate_history"] = borrow.prune_before(cutoff)
    if args.only in {"all", "funding"}:
        funding = FundingArbitrageHistoryStore(args.funding_database)
        try:
            report["funding_history"] = funding.prune_before(cutoff)
        finally:
            funding.close()
    report["preserved"] = [
        "paper trading account and order ledgers",
        "risk and alert audit records",
        "strategy approvals and experiment registry",
        "immutable aggTrade source-file manifests",
    ]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
