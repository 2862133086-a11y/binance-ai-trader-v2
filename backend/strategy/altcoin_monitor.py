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
import tempfile
import threading

from backend.strategy.altcoin_scanner import AltcoinAnomalyScanner
from backend.strategy.altcoin_public_snapshot import write_public_snapshot
from backend.security.redaction import install_secret_redaction


def _public_snapshot(record):
    """Return a strict allowlist view; never expose raw scanner payloads."""
    result = record.get("result")
    if not isinstance(result, dict):
        result = {}
    status = result.get("status")
    if status not in {"success", "partial", "error"}:
        status = "error"

    def safe_number(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        return value

    items = []
    raw_items = result.get("results")
    if isinstance(raw_items, list):
        for item in raw_items[:50]:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            if not isinstance(symbol, str) or not symbol.isascii() or not symbol.isalnum() or not 5 <= len(symbol) <= 30:
                continue
            market = item.get("market_context")
            if not isinstance(market, dict):
                market = {}
            item_status = item.get("status")
            if item_status not in {"success", "error"}:
                item_status = "error"
            stage = item.get("stage")
            if not isinstance(stage, str) or len(stage) > 32:
                stage = "unknown"
            items.append({
                "symbol": symbol,
                "status": item_status,
                "stage": stage,
                "anomaly_score": safe_number(item.get("anomaly_score")),
                "alert": item_status == "success" and item.get("alert") is True,
                "quote_volume": safe_number(market.get("quote_volume")),
                "price_change_percent": safe_number(market.get("price_change_percent")),
                "last_price": safe_number(market.get("last_price")),
            })

    return {
        "schema_version": 1,
        "scanned_at": record.get("scanned_at"),
        "iteration": record.get("iteration"),
        "status": status,
        "scanned": safe_number(result.get("scanned")) or 0,
        "error_count": safe_number(result.get("error_count")) or 0,
        "candidate_count": safe_number(result.get("candidate_count")) or 0,
        "alert_count": sum(1 for item in items if item["alert"]),
        "results": items,
        "trading_enabled": False,
        "research_only": True,
    }


def _write_public_snapshot(path, record):
    """Atomically publish a bounded, sanitized JSON snapshot."""
    snapshot = _public_snapshot(record)
    encoded = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 64 * 1024:
        raise ValueError("公开研究快照超过64KiB限制")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=destination.parent,
            prefix=".altcoin-snapshot-", suffix=".tmp", delete=False,
        ) as file:
            temporary = Path(file.name)
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
            os.fchmod(file.fileno(), 0o640)
        os.replace(temporary, destination)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def run_monitor(
    scanner=None,
    interval_seconds=300,
    max_symbols=20,
    min_quote_volume=5_000_000,
    interval="5m",
    limit=100,
    output_path="data/altcoin_scan_history.jsonl",
    public_snapshot_path=None,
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
        scanner = AltcoinAnomalyScanner()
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

        if public_snapshot_path is not None:
            try:
                _write_public_snapshot(public_snapshot_path, record)
            except (OSError, TypeError, ValueError, OverflowError) as error:
                raise RuntimeError(
                    f"公开研究快照写入失败，监控器已停止：{error}"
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
        "--public-snapshot",
        default=None,
        help="可选：写入经过字段白名单筛选的只读公开JSON快照",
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
        public_snapshot_path=args.public_snapshot,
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
