"""持续运行的山寨币公开行情研究监控器。

只扫描公开市场数据并将结果写入本地JSONL日志，不执行交易。
"""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import signal
import threading

from backend.market_data.binance_futures import (
    get_futures_contract_metadata,
    get_futures_global_long_short_ratio,
)
from backend.market_data.order_book_history import OrderBookHistoryStore
from backend.strategy.altcoin_scanner import AltcoinAnomalyScanner
from backend.strategy.altcoin_public_snapshot import write_public_snapshot
from backend.security.redaction import install_secret_redaction


def run_monitor(
    scanner=None,
    interval_seconds=300,
    max_symbols=20,
    min_quote_volume=5_000_000,
    interval="5m",
    limit=100,
    output_path="data/altcoin_scan_history.jsonl",
    public_output_path=None,
    max_log_bytes=50 * 1024 * 1024,
    backup_count=3,
    max_iterations=None,
    stop_event=None,
    wait_fn=None,
    progress_fn=None,
):
    """按固定间隔扫描并追加保存结果，支持停止信号和有限迭代测试。"""
    if scanner is None:
        order_book_history_store = None
        if output_path is not None:
            history_parent = Path(output_path).parent
            order_book_history_store = OrderBookHistoryStore(
                history_parent / "order_book_history.sqlite3"
            )
        scanner = AltcoinAnomalyScanner(
            contract_metadata_source=get_futures_contract_metadata,
            order_book_history_store=order_book_history_store,
            global_long_short_ratio_source=(
                get_futures_global_long_short_ratio
                if order_book_history_store is not None else None
            ),
        )
    if not isinstance(scanner, AltcoinAnomalyScanner):
        raise ValueError("scanner必须是AltcoinAnomalyScanner实例")

    if (
        isinstance(interval_seconds, bool)
        or not isinstance(interval_seconds, (int, float))
        or not math.isfinite(interval_seconds)
        or interval_seconds < 60
    ):
        raise ValueError("interval_seconds必须是至少60秒的有限数字")

    if (
        isinstance(max_symbols, bool)
        or not isinstance(max_symbols, int)
        or not 1 <= max_symbols <= scanner.MAX_SYMBOLS_PER_SCAN
    ):
        raise ValueError("max_symbols超出允许范围")

    if (
        isinstance(min_quote_volume, bool)
        or not isinstance(min_quote_volume, (int, float))
        or not math.isfinite(min_quote_volume)
        or min_quote_volume < 0
    ):
        raise ValueError("min_quote_volume必须是有限非负数字")

    if (
        isinstance(max_log_bytes, bool)
        or not isinstance(max_log_bytes, int)
        or max_log_bytes < 1024
    ):
        raise ValueError("max_log_bytes必须是至少1024字节的整数")

    if (
        isinstance(backup_count, bool)
        or not isinstance(backup_count, int)
        or not 1 <= backup_count <= 10
    ):
        raise ValueError("backup_count必须是1到10之间的整数")

    if (
        max_iterations is not None
        and (
            isinstance(max_iterations, bool)
            or not isinstance(max_iterations, int)
            or max_iterations <= 0
        )
    ):
        raise ValueError("max_iterations必须是正整数或None")

    if stop_event is None:
        stop_event = threading.Event()
    if wait_fn is None:
        wait_fn = stop_event.wait
    if not callable(wait_fn):
        raise ValueError("wait_fn必须可调用")
    if progress_fn is not None and not callable(progress_fn):
        raise ValueError("progress_fn必须可调用")

    output_file = Path(output_path) if output_path is not None else None
    public_output_file = (
        Path(public_output_path) if public_output_path is not None else None
    )
    if output_file is not None:
        output_file.parent.mkdir(parents=True, exist_ok=True)
    if (
        output_file is not None
        and public_output_file is not None
        and output_file.resolve() == public_output_file.resolve()
    ):
        raise ValueError("私有扫描日志与公开快照必须使用不同文件")

    iterations = 0
    last_result = None

    while not stop_event.is_set():
        if (
            max_iterations is not None
            and iterations >= max_iterations
        ):
            break

        try:
            result = scanner.scan_market(
                interval=interval,
                limit=limit,
                max_symbols=max_symbols,
                min_quote_volume=min_quote_volume,
            )
        except Exception as error:
            result = {
                "status": "error",
                "reason": f"扫描器异常：{error}",
                "alerts": [],
                "short_executable": False,
            }

        record = {
            "scanned_at": datetime.now(timezone.utc).isoformat(),
            "iteration": iterations + 1,
            "result": result,
        }

        if output_file is not None:
            try:
                encoded = json.dumps(
                    record,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                encoded_size = len(encoded.encode("utf-8")) + 1
                if encoded_size > max_log_bytes:
                    raise ValueError("单条扫描报告超过日志容量限制")
                if (
                    output_file.exists()
                    and output_file.stat().st_size + encoded_size
                    > max_log_bytes
                ):
                    for index in range(backup_count, 0, -1):
                        source = (
                            output_file
                            if index == 1
                            else Path(f"{output_file}.{index - 1}")
                        )
                        destination = Path(
                            f"{output_file}.{index}"
                        )
                        if source.exists():
                            os.replace(source, destination)
                with output_file.open("a", encoding="utf-8") as file:
                    file.write(encoded + "\n")
                    file.flush()
            except (OSError, TypeError, ValueError, OverflowError) as error:
                raise RuntimeError(
                    f"扫描结果持久化失败，监控器已停止：{error}"
                ) from None

        if public_output_file is not None:
            try:
                write_public_snapshot(record, public_output_file)
            except (OSError, TypeError, ValueError, OverflowError) as error:
                raise RuntimeError(
                    f"公开研究快照持久化失败，监控器已停止：{error}"
                ) from None

        iterations += 1
        last_result = result
        if progress_fn is not None:
            progress_fn(record)

        if (
            max_iterations is not None
            and iterations >= max_iterations
        ):
            break

        if wait_fn(float(interval_seconds)):
            break

    return {
        "status": "stopped",
        "iterations": iterations,
        "last_result": last_result,
        "output_path": str(output_file) if output_file else None,
        "public_output_path": (
            str(public_output_file) if public_output_file else None
        ),
        "trading_enabled": False,
    }


def main():
    parser = argparse.ArgumentParser(
        description="持续扫描币安USDT山寨币异动（仅公开行情研究，不交易）"
    )
    parser.add_argument("--interval", default="5m")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--max-symbols", type=int, default=20)
    parser.add_argument(
        "--min-quote-volume",
        type=float,
        default=5_000_000,
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=300,
        help="每轮扫描间隔，最少60秒",
    )
    parser.add_argument(
        "--output",
        default="data/altcoin_scan_history.jsonl",
    )
    parser.add_argument(
        "--public-output",
        default=None,
        help="可选：写入字段白名单过滤后的公开研究快照JSON",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="只扫描一轮后退出",
    )
    args = parser.parse_args()

    stop_event = threading.Event()

    def request_stop(signum, frame):
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)

    def print_progress(record):
        scan_result = record["result"]
        alerts = scan_result.get("alerts", [])
        print(
            f"[{record['scanned_at']}] "
            f"status={scan_result.get('status')} "
            f"scanned={scan_result.get('scanned', 0)} "
            f"alerts={len(alerts)}",
            flush=True,
        )

    result = run_monitor(
        interval_seconds=args.interval_seconds,
        max_symbols=args.max_symbols,
        min_quote_volume=args.min_quote_volume,
        interval=args.interval,
        limit=args.limit,
        output_path=args.output,
        public_output_path=args.public_output,
        max_iterations=1 if args.once else None,
        stop_event=stop_event,
        progress_fn=print_progress,
    )
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
