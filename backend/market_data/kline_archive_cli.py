"""历史K线公开下载与SQLite归档CLI。"""

import argparse
import json

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.kline_provider import (
    BinanceKlineProvider,
    BinanceSpotKlineProvider,
)


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(description="归档币安现货/USDT永续历史K线")
    parser.add_argument("--market", choices=("spot", "futures"), required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True)
    parser.add_argument("--start-time-ms", type=int, required=True)
    parser.add_argument("--end-time-ms", type=int, required=True)
    parser.add_argument("--database", default="data/market_history.sqlite3")
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--max-pages", type=int, default=20)
    parser.add_argument("--activity-lock-database", default=DEFAULT_ACTIVITY_LOCK_DATABASE)
    args = parser.parse_args(argv)

    provider = (
        BinanceSpotKlineProvider()
        if args.market == "spot"
        else BinanceKlineProvider()
    )
    fetched = provider.fetch_klines_range(
        args.symbol, args.interval,
        args.start_time_ms, args.end_time_ms,
        limit=args.limit, max_pages=args.max_pages,
    )
    if fetched.get("status") != "success":
        print(json.dumps({
            "status": "error",
            "stage": "fetch",
            "message": fetched.get("message", "K线下载失败"),
        }, ensure_ascii=False))
        return 1
    if not fetched.get("data"):
        print(json.dumps({
            "status": "empty",
            "market": args.market,
            "symbol": args.symbol.strip().upper(),
            "interval": args.interval,
            "message": "指定时间范围没有可归档的已收盘K线",
        }, ensure_ascii=False))
        return 0

    try:
        with activity_lease(args.activity_lock_database, "kline-archive-cli-import"):
            store = KlineArchiveStore(args.database)
            archived = store.append_klines(
                args.market, args.symbol.strip().upper(), args.interval,
                fetched["data"],
            )
            verification = store.verify_integrity()
    except RuntimeError as error:
        print(json.dumps({
            "status": "blocked",
            "reason": str(error),
            "mode": "public_market_data_only",
        }, ensure_ascii=False))
        return 2
    result = {
        "status": "success" if verification["valid"] else "error",
        "market": args.market,
        "symbol": args.symbol.strip().upper(),
        "interval": args.interval,
        "pages": fetched.get("pages"),
        "archive": archived,
        "verification": verification,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if verification["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
