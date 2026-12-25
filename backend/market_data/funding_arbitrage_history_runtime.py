"""定时归档币安公开历史资金费结算事件；默认关闭，不接触账户或订单。"""

from __future__ import annotations

import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path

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


def _valid_positive_int(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
    )


def _valid_nonnegative_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _env_int(values, name, default, minimum, maximum):
    raw = values.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{name}必须是整数") from error
    if not minimum <= value <= maximum:
        raise ValueError(f"{name}必须在{minimum}到{maximum}之间")
    return value


@dataclass(frozen=True)
class FundingHistoryArchiveConfig:
    symbols: tuple[str, ...]
    database_path: str = "data/funding_arbitrage_history.sqlite3"
    poll_interval_seconds: int = 3600
    initial_lookback_days: int = 365
    max_pages_per_cycle: int = 5

    def __post_init__(self):
        if (
            not isinstance(self.symbols, tuple)
            or not self.symbols
            or len(self.symbols) > 20
            or len(set(self.symbols)) != len(self.symbols)
            or any(
                not isinstance(symbol, str)
                or not symbol
                or symbol != symbol.strip().upper()
                or not symbol.isalnum()
                or len(symbol) > 30
                for symbol in self.symbols
            )
        ):
            raise ValueError("symbols必须是1到20个唯一规范化交易对")
        if not isinstance(self.database_path, str) or not self.database_path.strip():
            raise ValueError("database_path不能为空")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, int)
            or not 60 <= self.poll_interval_seconds <= 86_400
        ):
            raise ValueError("poll_interval_seconds必须在60到86400之间")
        if (
            isinstance(self.initial_lookback_days, bool)
            or not isinstance(self.initial_lookback_days, int)
            or not 30 <= self.initial_lookback_days <= 3650
        ):
            raise ValueError("initial_lookback_days必须在30到3650之间")
        if (
            isinstance(self.max_pages_per_cycle, bool)
            or not isinstance(self.max_pages_per_cycle, int)
            or not 1 <= self.max_pages_per_cycle <= 20
        ):
            raise ValueError("max_pages_per_cycle必须在1到20之间")

    @classmethod
    def from_env(cls, environ=None):
        values = os.environ if environ is None else environ
        enabled = values.get("FUNDING_HISTORY_ARCHIVE_ENABLED", "").strip().lower()
        if enabled not in {"1", "true", "yes", "on"}:
            raise RuntimeError(
                "资金费历史归档默认关闭，必须显式设置"
                "FUNDING_HISTORY_ARCHIVE_ENABLED=true"
            )
        symbols = tuple(
            dict.fromkeys(
                item.strip().upper()
                for item in values.get("FUNDING_HISTORY_ARCHIVE_SYMBOLS", "").split(",")
                if item.strip()
            )
        )
        database_path = str(
            Path(
                values.get(
                    "FUNDING_HISTORY_ARCHIVE_DB_PATH",
                    "data/funding_arbitrage_history.sqlite3",
                )
            ).expanduser()
        )
        return cls(
            symbols=symbols,
            database_path=database_path,
            poll_interval_seconds=_env_int(
                values, "FUNDING_HISTORY_ARCHIVE_POLL_SECONDS", 3600, 60, 86_400
            ),
            initial_lookback_days=_env_int(
                values, "FUNDING_HISTORY_ARCHIVE_LOOKBACK_DAYS", 365, 30, 3650
            ),
            max_pages_per_cycle=_env_int(
                values, "FUNDING_HISTORY_ARCHIVE_MAX_PAGES", 5, 1, 20
            ),
        )


class FundingHistoryArchiveRuntime:
    """有界、幂等、可续传的公开资金费历史归档器。"""

    def __init__(
        self,
        config: FundingHistoryArchiveConfig,
        *,
        history_store=None,
        fetcher=None,
        clock_ms=None,
        stop_event=None,
    ):
        if not isinstance(config, FundingHistoryArchiveConfig):
            raise ValueError("config必须是FundingHistoryArchiveConfig")
        self.config = config
        self.history_store = (
            history_store
            if history_store is not None
            else FundingArbitrageHistoryStore(config.database_path)
        )
        self._owns_store = history_store is None
        self.fetcher = (
            fetcher
            if fetcher is not None
            else get_historical_funding_settlement_events_paginated
        )
        if not callable(self.fetcher):
            raise ValueError("fetcher必须可调用")
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        if not callable(self.clock_ms):
            raise ValueError("clock_ms必须可调用")
        self.stop_event = stop_event or threading.Event()

    def _run_once(self):
        now_ms = self.clock_ms()
        if not _valid_positive_int(now_ms):
            return {
                "status": "error",
                "mode": "public_market_data_only",
                "symbols": [],
                "reason": "当前时间戳无效",
            }

        reports = []
        for symbol in self.config.symbols:
            if self.stop_event.is_set():
                break
            reports.append(self._archive_symbol(symbol, now_ms))

        has_error = any(item["status"] == "error" for item in reports)
        has_more = any(item["status"] == "partial" for item in reports)
        return {
            "status": "error" if has_error else "partial" if has_more else "success",
            "mode": "public_market_data_only",
            "execution_enabled": False,
            "database": self.config.database_path,
            "symbols": reports,
            "downloaded_events": sum(item["downloaded_events"] for item in reports),
            "inserted_events": sum(item["inserted_events"] for item in reports),
            "duplicate_events": sum(item["duplicate_events"] for item in reports),
        }

    def run_once(self):
        try:
            with activity_lease(
                DEFAULT_ACTIVITY_LOCK_DATABASE,
                "funding-history-archive-cycle",
            ):
                return self._run_once()
        except RuntimeError as error:
            reason = str(error)
            if "历史数据正在清理" in reason or "另一个历史数据清理任务正在运行" in reason:
                return {
                    "status": "blocked",
                    "mode": "public_market_data_only",
                    "execution_enabled": False,
                    "database": self.config.database_path,
                    "symbols": [],
                    "reason": reason,
                }
            raise

    def _archive_symbol(self, symbol, now_ms):
        try:
            latest = self.history_store.latest_settlement_event(symbol)
        except Exception as error:
            return self._symbol_report(
                symbol, "error", reason=f"读取归档游标失败：{type(error).__name__}"
            )

        if latest is None:
            cursor = max(
                1,
                now_ms - self.config.initial_lookback_days * 86_400_000,
            )
        else:
            latest_timestamp = latest.get("timestamp_ms") if isinstance(latest, dict) else None
            if not _valid_positive_int(latest_timestamp) or latest_timestamp > now_ms:
                return self._symbol_report(
                    symbol, "error", reason="最近归档事件时间戳无效或不早于当前时间"
                )
            cursor = latest_timestamp + 1

        downloaded = 0
        inserted = 0
        duplicates = 0
        pages = 0
        next_cursor = None
        while cursor < now_ms and pages < self.config.max_pages_per_cycle:
            if self.stop_event.is_set():
                break
            try:
                result = self.fetcher(
                    symbol,
                    start_time_ms=cursor,
                    end_time_ms=now_ms,
                    page_size=50,
                    max_events=200,
                )
            except Exception as error:
                return self._symbol_report(
                    symbol, "error", downloaded, inserted, duplicates,
                    reason=f"公开历史接口请求异常：{type(error).__name__}",
                    next_start_time_ms=cursor,
                )
            pages += 1
            if (
                not isinstance(result, dict)
                or result.get("status") not in {"success", "partial"}
                or not isinstance(result.get("data"), list)
            ):
                reason = (
                    result.get("message", "历史接口返回错误")
                    if isinstance(result, dict)
                    else "历史接口响应格式无效"
                )
                return self._symbol_report(
                    symbol, "error", downloaded, inserted, duplicates,
                    reason=reason, next_start_time_ms=cursor,
                )

            events = result["data"]
            if events:
                try:
                    stored = self.history_store.record_settlement_events(symbol, events)
                except Exception as error:
                    return self._symbol_report(
                        symbol, "error", downloaded, inserted, duplicates,
                        reason=f"写入结算事件失败：{type(error).__name__}",
                        next_start_time_ms=cursor,
                    )
                if (
                    not isinstance(stored, dict)
                    or stored.get("status") != "stored"
                    or not _valid_nonnegative_count(stored.get("inserted"))
                    or not _valid_nonnegative_count(stored.get("duplicates"))
                ):
                    return self._symbol_report(
                        symbol, "error", downloaded, inserted, duplicates,
                        reason="结算事件存储返回格式无效",
                        next_start_time_ms=cursor,
                    )
                downloaded += len(events)
                inserted += stored["inserted"]
                duplicates += stored["duplicates"]

            if result["status"] == "success":
                if result.get("has_more") is True:
                    return self._symbol_report(
                        symbol, "error", downloaded, inserted, duplicates,
                        reason="成功响应却声明仍有未归档数据",
                        next_start_time_ms=cursor,
                    )
                next_cursor = None
                break

            candidate_cursor = result.get("next_start_time_ms")
            if (
                not _valid_positive_int(candidate_cursor)
                or candidate_cursor <= cursor
                or candidate_cursor > now_ms
                or not events
            ):
                return self._symbol_report(
                    symbol, "error", downloaded, inserted, duplicates,
                    reason="分页续传游标无效或没有数据推进",
                    next_start_time_ms=cursor,
                )
            cursor = candidate_cursor
            next_cursor = cursor

        if next_cursor is not None and cursor < now_ms:
            return self._symbol_report(
                symbol, "partial", downloaded, inserted, duplicates,
                next_start_time_ms=cursor,
                pages=pages,
            )
        return self._symbol_report(
            symbol, "success", downloaded, inserted, duplicates, pages=pages
        )

    @staticmethod
    def _symbol_report(
        symbol,
        status,
        downloaded_events=0,
        inserted_events=0,
        duplicate_events=0,
        *,
        reason=None,
        next_start_time_ms=None,
        pages=0,
    ):
        return {
            "symbol": symbol,
            "status": status,
            "downloaded_events": downloaded_events,
            "inserted_events": inserted_events,
            "duplicate_events": duplicate_events,
            "pages": pages,
            "next_start_time_ms": next_start_time_ms,
            "reason": reason,
        }

    def run_forever(self, *, max_cycles=None):
        if max_cycles is not None and (
            isinstance(max_cycles, bool)
            or not isinstance(max_cycles, int)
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
            "mode": "public_market_data_only",
            "execution_enabled": False,
            "cycles": cycles,
            "last_result": last_result,
        }

    def stop(self):
        self.stop_event.set()

    def close(self):
        if self._owns_store:
            self.history_store.close()


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    del argv
    import json

    try:
        config = FundingHistoryArchiveConfig.from_env()
        runtime = FundingHistoryArchiveRuntime(config)
    except Exception as error:
        print(json.dumps({
            "status": "error",
            "mode": "public_market_data_only",
            "reason": str(error),
        }, ensure_ascii=False))
        return 2

    previous_handlers = {}

    def request_stop(signum, _frame):
        runtime.stop()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)
    try:
        result = runtime.run_forever()
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        runtime.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "stopped" else 1


if __name__ == "__main__":
    raise SystemExit(main())
