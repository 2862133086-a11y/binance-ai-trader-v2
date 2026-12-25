"""定时公开历史K线归档运行器；默认关闭，不接触交易账户。"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.kline_provider import (
    BinanceKlineProvider,
    BinanceSpotKlineProvider,
    SUPPORTED_INTERVALS,
)


def _parse_list(value):
    return tuple(item.strip() for item in value.split(",") if item.strip())


@dataclass(frozen=True)
class KlineArchiveConfig:
    symbols: tuple[str, ...]
    markets: tuple[str, ...]
    intervals: tuple[str, ...]
    start_time_ms: int
    database_path: str = "data/market_history.sqlite3"
    poll_interval_seconds: int = 300
    page_limit: int = 1000
    max_pages_per_cycle: int = 20

    def __post_init__(self):
        if (
            not isinstance(self.symbols, tuple) or not self.symbols
            or len(self.symbols) > 20
            or len(set(self.symbols)) != len(self.symbols)
            or any(
                not isinstance(symbol, str) or not symbol
                or symbol != symbol.strip().upper()
                or not symbol.isalnum() or len(symbol) > 30
                for symbol in self.symbols
            )
        ):
            raise ValueError("symbols必须是1到20个唯一规范化交易对")
        if (
            not isinstance(self.markets, tuple) or not self.markets
            or len(set(self.markets)) != len(self.markets)
            or any(market not in {"spot", "futures"} for market in self.markets)
        ):
            raise ValueError("markets必须是spot/futures唯一非空序列")
        if (
            not isinstance(self.intervals, tuple) or not self.intervals
            or len(set(self.intervals)) != len(self.intervals)
            or any(interval not in SUPPORTED_INTERVALS for interval in self.intervals)
        ):
            raise ValueError("intervals必须是唯一且受支持的K线周期")
        if (
            isinstance(self.start_time_ms, bool)
            or not isinstance(self.start_time_ms, int)
            or self.start_time_ms < 0
        ):
            raise ValueError("start_time_ms必须是非负毫秒整数")
        if not isinstance(self.database_path, str) or not self.database_path.strip():
            raise ValueError("database_path不能为空")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, int)
            or not 30 <= self.poll_interval_seconds <= 86_400
        ):
            raise ValueError("poll_interval_seconds必须在30到86400之间")
        if (
            isinstance(self.page_limit, bool)
            or not isinstance(self.page_limit, int)
            or not 1 <= self.page_limit <= 1500
        ):
            raise ValueError("page_limit必须在1到1500之间")
        if (
            isinstance(self.max_pages_per_cycle, bool)
            or not isinstance(self.max_pages_per_cycle, int)
            or not 1 <= self.max_pages_per_cycle <= 100
        ):
            raise ValueError("max_pages_per_cycle必须在1到100之间")

    @classmethod
    def from_env(cls, environ=None):
        values = os.environ if environ is None else environ
        enabled = values.get("KLINE_ARCHIVE_ENABLED", "").strip().lower()
        if enabled not in {"1", "true", "yes", "on"}:
            raise RuntimeError("K线归档运行器默认关闭，必须显式设置KLINE_ARCHIVE_ENABLED=true")
        symbols = tuple(dict.fromkeys(
            symbol.strip().upper()
            for symbol in _parse_list(values.get("KLINE_ARCHIVE_SYMBOLS", ""))
        ))
        markets = tuple(dict.fromkeys(_parse_list(
            values.get("KLINE_ARCHIVE_MARKETS", "spot,futures")
        )))
        intervals = tuple(dict.fromkeys(_parse_list(
            values.get("KLINE_ARCHIVE_INTERVALS", "1m,5m,1h")
        )))
        raw_start = values.get("KLINE_ARCHIVE_START_TIME_MS")
        if raw_start is None:
            raise ValueError("必须显式设置KLINE_ARCHIVE_START_TIME_MS")
        try:
            start_time = int(raw_start)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("KLINE_ARCHIVE_START_TIME_MS必须是整数") from error
        return cls(
            symbols=symbols,
            markets=markets,
            intervals=intervals,
            start_time_ms=start_time,
            database_path=str(Path(
                values.get("KLINE_ARCHIVE_DB_PATH", "data/market_history.sqlite3")
            ).expanduser()),
            poll_interval_seconds=int(values.get("KLINE_ARCHIVE_POLL_SECONDS", "300")),
            page_limit=int(values.get("KLINE_ARCHIVE_PAGE_LIMIT", "1000")),
            max_pages_per_cycle=int(values.get("KLINE_ARCHIVE_MAX_PAGES", "20")),
        )


class KlineArchiveScheduler:
    """按市场/交易对/周期增量归档；单轮请求量和页数均有界。"""

    def __init__(self, config, *, store=None, providers=None, clock=None):
        if not isinstance(config, KlineArchiveConfig):
            raise ValueError("config必须是KlineArchiveConfig")
        self.config = config
        self.store = store or KlineArchiveStore(config.database_path)
        self.providers = providers or {
            "spot": BinanceSpotKlineProvider(),
            "futures": BinanceKlineProvider(),
        }
        if any(
            market not in self.providers
            or not callable(getattr(self.providers[market], "fetch_klines_range", None))
            for market in config.markets
        ):
            raise ValueError("每个归档市场都必须提供fetch_klines_range")
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.stop_event = threading.Event()

    def _run_once(self):
        now_ms = self.clock()
        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < 0:
            raise ValueError("归档运行时钟必须返回非负毫秒整数")
        reports = []
        for market in self.config.markets:
            provider = self.providers[market]
            for symbol in self.config.symbols:
                for interval in self.config.intervals:
                    try:
                        coverage = self.store.coverage(market, symbol, interval)
                        if coverage:
                            last_open = coverage[0]["last_open_time"]
                            start_time = BinanceKlineProvider._next_kline_open_time(
                                last_open, interval,
                            )
                        else:
                            start_time = self.config.start_time_ms
                    except Exception as error:
                        reports.append({
                            "status": "error", "market": market,
                            "symbol": symbol, "interval": interval,
                            "reason": f"读取归档游标失败：{error}",
                        })
                        continue
                    if start_time > now_ms:
                        reports.append({
                            "status": "up_to_date",
                            "market": market, "symbol": symbol,
                            "interval": interval,
                        })
                        continue
                    try:
                        fetched = provider.fetch_klines_range(
                            symbol, interval, start_time, now_ms,
                            limit=self.config.page_limit,
                            max_pages=self.config.max_pages_per_cycle,
                        )
                    except Exception as error:
                        reports.append({
                            "status": "error", "market": market,
                            "symbol": symbol, "interval": interval,
                            "reason": f"下载历史K线失败：{error}",
                        })
                        continue
                    if not isinstance(fetched, dict) or fetched.get("status") != "success":
                        reports.append({
                            "status": "error",
                            "market": market, "symbol": symbol,
                            "interval": interval,
                            "reason": (
                                fetched.get("message", "历史K线下载失败")
                                if isinstance(fetched, dict)
                                else "provider返回格式无效"
                            ),
                        })
                        continue
                    data = fetched.get("data")
                    if not isinstance(data, list):
                        reports.append({
                            "status": "error",
                            "market": market, "symbol": symbol,
                            "interval": interval,
                            "reason": "历史K线数据列表无效",
                        })
                        continue
                    if not data:
                        reports.append({
                            "status": "up_to_date",
                            "market": market, "symbol": symbol,
                            "interval": interval,
                            "inserted": 0,
                        })
                        continue
                    try:
                        archived = self.store.append_klines(
                            market, symbol, interval, data,
                        )
                    except Exception as error:
                        reports.append({
                            "status": "error", "market": market,
                            "symbol": symbol, "interval": interval,
                            "reason": f"写入K线归档失败：{error}",
                        })
                        continue
                    reports.append({
                        "status": "success",
                        "market": market, "symbol": symbol,
                        "interval": interval,
                        "pages": fetched.get("pages"),
                        "inserted": archived["inserted"],
                        "duplicates": archived["duplicates"],
                        "last_open_time": data[-1]["open_time"],
                    })
        return {
            "status": (
                "success" if all(item["status"] != "error" for item in reports)
                else "partial"
            ),
            "feeds": len(reports),
            "reports": reports,
            "integrity": self.store.verify_integrity(),
        }

    def run_once(self):
        try:
            with activity_lease(
                DEFAULT_ACTIVITY_LOCK_DATABASE,
                "kline-archive-cycle",
            ):
                return self._run_once()
        except RuntimeError as error:
            reason = str(error)
            if "历史数据正在清理" in reason or "另一个历史数据清理任务正在运行" in reason:
                return {
                    "status": "blocked",
                    "feeds": 0,
                    "reports": [],
                    "reason": reason,
                }
            raise

    def run_forever(self, *, max_cycles=None):
        if max_cycles is not None and (
            isinstance(max_cycles, bool) or not isinstance(max_cycles, int)
            or max_cycles <= 0
        ):
            raise ValueError("max_cycles必须是正整数或None")
        cycles = 0
        last_result = None
        while not self.stop_event.is_set():
            last_result = self.run_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self.stop_event.wait(self.config.poll_interval_seconds)
        return {
            "status": "stopped",
            "cycles": cycles,
            "last_result": last_result,
        }

    def stop(self):
        self.stop_event.set()


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    del argv
    import signal

    try:
        config = KlineArchiveConfig.from_env()
        scheduler = KlineArchiveScheduler(config)
    except Exception as error:
        print(json.dumps({"status": "error", "reason": str(error)}, ensure_ascii=False))
        return 2
    previous_handlers = {}
    def request_stop(signum, frame):
        scheduler.stop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)
    try:
        result = scheduler.run_forever()
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        close_store = getattr(scheduler.store, "close", None)
        if callable(close_store):
            close_store()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "stopped" else 1


if __name__ == "__main__":
    raise SystemExit(main())
