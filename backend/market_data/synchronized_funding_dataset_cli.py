"""从本地SQLite历史归档构建并保存同步资金费率数据集的CLI。"""

import argparse
import json
import sqlite3

from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
    build_synchronized_funding_dataset,
)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON存在重复键：{key}")
        result[key] = value
    return result


def _load_borrow_rates(path):
    if path is None:
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle, object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"借币利率JSON读取失败：{error}") from None
    if not isinstance(value, list):
        raise ValueError("借币利率JSON顶层必须是列表")
    return value


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(
        description="从本地SQLite归档构建同步现货/永续资金费率数据集"
    )
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True)
    parser.add_argument("--start-time-ms", type=int, required=True)
    parser.add_argument("--end-time-ms", type=int, required=True)
    parser.add_argument("--kline-db", default="data/market_history.sqlite3")
    parser.add_argument("--funding-db", default="data/funding_history.sqlite3")
    parser.add_argument("--dataset-db", default="data/funding_datasets.sqlite3")
    parser.add_argument("--borrow-rates-json")
    parser.add_argument("--max-spot-price-age-ms", type=int, default=5000)
    parser.add_argument(
        "--max-borrow-rate-age-ms", type=int, default=86_400_000,
    )
    parser.add_argument("--limit", type=int, default=100_000)
    args = parser.parse_args(argv)

    funding_store = None
    try:
        borrow_rates = _load_borrow_rates(args.borrow_rates_json)
        kline_store = KlineArchiveStore(args.kline_db)
        funding_store = FundingArbitrageHistoryStore(args.funding_db)
        dataset = build_synchronized_funding_dataset(
            kline_store,
            funding_store,
            symbol=args.symbol.strip().upper(),
            interval=args.interval,
            start_time_ms=args.start_time_ms,
            end_time_ms=args.end_time_ms,
            borrow_rate_snapshots=borrow_rates,
            max_spot_price_age_ms=args.max_spot_price_age_ms,
            max_borrow_rate_age_ms=args.max_borrow_rate_age_ms,
            limit=args.limit,
        )
        dataset_store = SynchronizedFundingDatasetStore(args.dataset_db)
        saved = dataset_store.save(dataset)
        verified = dataset_store.load(dataset["dataset_sha256"])
        if verified is None or verified["dataset_sha256"] != dataset["dataset_sha256"]:
            raise ValueError("数据集保存后回读校验失败")
        print(json.dumps({
            "status": "success",
            "symbol": args.symbol.strip().upper(),
            "interval": args.interval,
            "dataset_sha256": dataset["dataset_sha256"],
            "saved_new_version": saved["inserted"],
            "candle_count": dataset["metadata"]["candle_count"],
            "funding_event_count": dataset["metadata"]["funding_event_count"],
            "borrow_rate_coverage_percent": (
                dataset["metadata"]["borrow_rate_coverage_percent"]
            ),
            "borrow_availability_coverage_candles": (
                dataset["metadata"]["borrow_availability_coverage_candles"]
            ),
            "quality": dataset["quality"],
        }, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
        print(json.dumps({
            "status": "error",
            "message": str(error),
        }, ensure_ascii=False))
        return 1
    finally:
        if funding_store is not None:
            funding_store.close()


if __name__ == "__main__":
    raise SystemExit(main())
