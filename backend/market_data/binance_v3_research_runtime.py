"""Standalone read-only V3 research runtime.

Owns the per-cycle depth WebSocket lifecycle, delegates fail-closed universe and
CoinGecko gating to the research pipeline, collects public Binance data, runs
isolated V3 shadow scoring, and atomically publishes a private research snapshot.
It never changes V2.2 production scores, ranks candidates, emits alerts or trades.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import stat
import tempfile
import threading
import time

from backend.market_data.binance_depth_websocket import BinanceFuturesDepthWebSocket
from backend.market_data.binance_v3_collector import V3BinancePublicCollector
from backend.market_data.binance_v3_research_pipeline import run_v3_research_collection_cycle
from backend.market_data.order_book_history import OrderBookHistoryStore
from backend.market_data.v3_public_snapshot import write_v3_public_snapshot

DEFAULT_INTERVAL_SECONDS = 300
DEFAULT_OUTPUT_PATH = "/var/lib/binance-v3-research/latest.json"
DEFAULT_PUBLIC_SNAPSHOT_PATH = "/var/lib/binance-v3-publish-input/altcoin-research-v3.json"
DEFAULT_HISTORY_PATH = "/var/lib/binance-v3-research/history.jsonl"
DEFAULT_ORDER_BOOK_HISTORY_PATH = "/var/lib/binance-v3-research/order_book_history.sqlite3"
DEFAULT_HISTORY_MAX_BYTES = 50 * 1024 * 1024
DEFAULT_HISTORY_BACKUP_COUNT = 3
DEFAULT_MIN_QUOTE_VOLUME_USDT = 5_000_000.0
DEPTH_READY_TIMEOUT_SECONDS = 25.0
DEPTH_READY_POLL_SECONDS = 0.25


class _DepthManagedCollector:
    """Adapt the pipeline collector contract while owning one WS per cycle."""

    def __init__(
        self,
        *,
        depth_client_factory,
        collector_factory,
        ready_timeout_seconds,
        monotonic,
        sleep,
    ):
        self.depth_client_factory = depth_client_factory
        self.collector_factory = collector_factory
        self.ready_timeout_seconds = ready_timeout_seconds
        self.monotonic = monotonic
        self.sleep = sleep

    def collect_symbols(self, symbols):
        depth_client = self.depth_client_factory(symbols)
        if not callable(getattr(depth_client, "run_forever", None)):
            raise ValueError("depth client must expose run_forever")
        if not callable(getattr(depth_client, "get_book", None)):
            raise ValueError("depth client must expose get_book")
        if not callable(getattr(depth_client, "stop", None)):
            raise ValueError("depth client must expose stop")

        worker = threading.Thread(
            target=depth_client.run_forever,
            name="v3-depth-websocket",
            daemon=True,
        )
        worker.start()
        try:
            deadline = self.monotonic() + self.ready_timeout_seconds
            books_ready = False
            while self.monotonic() < deadline:
                books_ready = True
                for symbol in symbols:
                    book = depth_client.get_book(symbol, max_age_ms=5000)
                    if (
                        not isinstance(book, dict)
                        or book.get("status") != "success"
                        or book.get("synchronized") is not True
                    ):
                        books_ready = False
                        break
                if books_ready:
                    break
                self.sleep(DEPTH_READY_POLL_SECONDS)

            if not books_ready:
                return {
                    "status": "partial",
                    "symbol_count": len(symbols),
                    "ready_count": 0,
                    "results": {
                        symbol: {
                            "status": "incomplete",
                            "reason": "Depth WebSocket book did not synchronize before timeout",
                        }
                        for symbol in symbols
                    },
                    "research_only": True,
                    "ranking_enabled": False,
                    "trading_enabled": False,
                }

            collector = self.collector_factory(depth_client)
            if not callable(getattr(collector, "collect_symbols", None)):
                raise ValueError("V3 collector must expose collect_symbols")
            return collector.collect_symbols(symbols)
        finally:
            depth_client.stop()
            worker.join(timeout=10)


def write_research_snapshot(path, result):
    """Atomically replace a private JSON snapshot without following symlinks."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError("research output path must not be a symlink")
    payload = (
        json.dumps(result, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        + "\n"
    ).encode("utf-8")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=".v3-research-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def append_research_history(
    path,
    result,
    *,
    max_bytes=DEFAULT_HISTORY_MAX_BYTES,
    backup_count=DEFAULT_HISTORY_BACKUP_COUNT,
):
    """Append one private V3 cycle record to a bounded, rotated JSONL history."""
    target = Path(path)
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or max_bytes < 1024
    ):
        raise ValueError("history max_bytes must be at least 1024")
    if (
        isinstance(backup_count, bool)
        or not isinstance(backup_count, int)
        or not 1 <= backup_count <= 10
    ):
        raise ValueError("history backup_count must be between 1 and 10")
    if target.is_symlink():
        raise ValueError("research history path must not be a symlink")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        json.dumps(result, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False)
        + "\n"
    ).encode("utf-8")
    if len(payload) > max_bytes:
        raise ValueError("one V3 history record exceeds the configured size limit")

    current_size = target.stat().st_size if target.exists() else 0
    if current_size + len(payload) > max_bytes:
        for index in range(backup_count, 0, -1):
            source = target if index == 1 else Path(f"{target}.{index - 1}")
            destination = Path(f"{target}.{index}")
            if source.is_symlink() or destination.is_symlink():
                raise ValueError("research history rotation refuses symlinks")
            if source.exists():
                os.replace(source, destination)

    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(target, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("research history target must be a regular file")
        os.fchmod(fd, 0o600)
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write while appending V3 history")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


class V3ResearchRuntime:
    def __init__(
        self,
        *,
        output_path=DEFAULT_OUTPUT_PATH,
        history_output_path=None,
        history_max_bytes=DEFAULT_HISTORY_MAX_BYTES,
        history_backup_count=DEFAULT_HISTORY_BACKUP_COUNT,
        public_snapshot_path=None,
        interval_seconds=DEFAULT_INTERVAL_SECONDS,
        limit=20,
        min_quote_volume_usdt=DEFAULT_MIN_QUOTE_VOLUME_USDT,
        ready_timeout_seconds=DEPTH_READY_TIMEOUT_SECONDS,
        depth_client_factory=None,
        collector_factory=None,
        cycle_runner=run_v3_research_collection_cycle,
        clock_ms=None,
        monotonic=None,
        sleep=None,
        snapshot_writer=write_research_snapshot,
    ):
        if isinstance(interval_seconds, bool) or not isinstance(interval_seconds, int) or not 60 <= interval_seconds <= 3600:
            raise ValueError("interval_seconds must be between 60 and 3600")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20")
        if isinstance(ready_timeout_seconds, bool) or not isinstance(ready_timeout_seconds, (int, float)) or not 1 <= ready_timeout_seconds <= 120:
            raise ValueError("ready_timeout_seconds must be between 1 and 120")
        if isinstance(min_quote_volume_usdt, bool) or not isinstance(min_quote_volume_usdt, (int, float)) or min_quote_volume_usdt < 0:
            raise ValueError("min_quote_volume_usdt must be non-negative")
        self.output_path = output_path
        self.history_output_path = history_output_path
        self.public_snapshot_path = public_snapshot_path
        self.history_max_bytes = history_max_bytes
        self.history_backup_count = history_backup_count
        configured_paths = [Path(output_path).resolve()]
        if history_output_path is not None:
            configured_paths.append(Path(history_output_path).resolve())
        if public_snapshot_path is not None:
            configured_paths.append(Path(public_snapshot_path).resolve())
        if len(configured_paths) != len(set(configured_paths)):
            raise ValueError("private snapshot, history, and public snapshot must use different paths")
        if isinstance(history_max_bytes, bool) or not isinstance(history_max_bytes, int) or history_max_bytes < 1024:
            raise ValueError("history_max_bytes must be at least 1024")
        if isinstance(history_backup_count, bool) or not isinstance(history_backup_count, int) or not 1 <= history_backup_count <= 10:
            raise ValueError("history_backup_count must be between 1 and 10")
        self.interval_seconds = interval_seconds
        self.limit = limit
        self.min_quote_volume_usdt = float(min_quote_volume_usdt)
        self.ready_timeout_seconds = float(ready_timeout_seconds)
        self.depth_client_factory = depth_client_factory or (
            lambda symbols: BinanceFuturesDepthWebSocket(symbols)
        )
        self.collector_factory = collector_factory or (
            lambda depth: V3BinancePublicCollector(
                depth_client=depth,
                order_book_history_store=OrderBookHistoryStore(
                    os.getenv(
                        "V3_ORDER_BOOK_HISTORY_DB_PATH",
                        DEFAULT_ORDER_BOOK_HISTORY_PATH,
                    )
                ),
            )
        )
        self.cycle_runner = cycle_runner
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self.monotonic = monotonic or time.monotonic
        self.sleep = sleep or time.sleep
        self.snapshot_writer = snapshot_writer
        for name, callback in (
            ("depth_client_factory", self.depth_client_factory),
            ("collector_factory", self.collector_factory),
            ("cycle_runner", self.cycle_runner),
            ("clock_ms", self.clock_ms),
            ("monotonic", self.monotonic),
            ("sleep", self.sleep),
            ("snapshot_writer", self.snapshot_writer),
        ):
            if not callable(callback):
                raise ValueError(f"{name} must be callable")

    def run_cycle(self):
        collector = _DepthManagedCollector(
            depth_client_factory=self.depth_client_factory,
            collector_factory=self.collector_factory,
            ready_timeout_seconds=self.ready_timeout_seconds,
            monotonic=self.monotonic,
            sleep=self.sleep,
        )
        result = self.cycle_runner(
            collector,
            limit=self.limit,
            min_quote_volume_usdt=self.min_quote_volume_usdt,
            clock_ms=self.clock_ms,
        )
        if not isinstance(result, dict):
            result = {
                "status": "invalid_data",
                "reason": "V3 research pipeline returned a non-object result",
            }
        result = dict(result)
        result.update({
            "runtime": "v3_independent_research",
            "generated_at_ms": self.clock_ms(),
            "research_only": True,
            "scoring_allowed": False,
            "scoring_invoked": False,
            "ranking_enabled": False,
            "trading_enabled": False,
        })
        self.snapshot_writer(self.output_path, result)
        if self.public_snapshot_path is not None:
            write_v3_public_snapshot(result, self.public_snapshot_path, now_ms=self.clock_ms())
        if self.history_output_path is not None:
            append_research_history(
                self.history_output_path,
                result,
                max_bytes=self.history_max_bytes,
                backup_count=self.history_backup_count,
            )
        return result

    def run_forever(self, stop_event):
        if not hasattr(stop_event, "is_set") or not hasattr(stop_event, "wait"):
            raise ValueError("stop_event must expose is_set and wait")
        while not stop_event.is_set():
            started = self.monotonic()
            try:
                self.run_cycle()
            except Exception as error:
                failure = {
                    "status": "error",
                    "reason": f"V3 research cycle failed: {type(error).__name__}",
                    "runtime": "v3_independent_research",
                    "generated_at_ms": self.clock_ms(),
                    "research_only": True,
                    "scoring_allowed": False,
                    "scoring_invoked": False,
                    "ranking_enabled": False,
                    "trading_enabled": False,
                }
                self.snapshot_writer(self.output_path, failure)
            remaining = max(0.0, self.interval_seconds - (self.monotonic() - started))
            if stop_event.wait(remaining):
                break


def main(argv=None):
    parser = argparse.ArgumentParser(description="Binance V3 read-only research runtime")
    parser.add_argument("--interval-seconds", type=int, default=DEFAULT_INTERVAL_SECONDS)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--min-quote-volume", type=float, default=DEFAULT_MIN_QUOTE_VOLUME_USDT)
    parser.add_argument("--output", default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--history-output", default=DEFAULT_HISTORY_PATH)
    parser.add_argument("--public-snapshot-output", default=DEFAULT_PUBLIC_SNAPSHOT_PATH)
    args = parser.parse_args(argv)

    stop_event = threading.Event()

    def request_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    runtime = V3ResearchRuntime(
        output_path=args.output,
        history_output_path=args.history_output,
        interval_seconds=args.interval_seconds,
        limit=args.limit,
        min_quote_volume_usdt=args.min_quote_volume,
        public_snapshot_path=args.public_snapshot_output,
    )
    runtime.run_forever(stop_event)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
