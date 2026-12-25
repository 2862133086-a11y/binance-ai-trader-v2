"""定时历史K线归档调度测试。"""

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.kline_archive_runtime import (
    KlineArchiveConfig,
    KlineArchiveScheduler,
)


class FakeProvider:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def fetch_klines_range(self, symbol, interval, start, end, **kwargs):
        self.calls.append((symbol, interval, start, end, kwargs))
        return {
            "status": "success", "data": self.rows,
            "pages": 1, "count": len(self.rows),
        }


def rows():
    return [
        {
            "open_time": 0, "close_time": 299_999,
            "open": 100, "high": 101, "low": 99,
            "close": 100, "volume": 10,
        },
        {
            "open_time": 300_000, "close_time": 599_999,
            "open": 100, "high": 102, "low": 99,
            "close": 101, "volume": 12,
        },
    ]


def test_scheduler_archives_configured_feeds_and_resumes_from_last_cursor(tmp_path):
    config = KlineArchiveConfig(
        symbols=("BTCUSDT",), markets=("spot",), intervals=("5m",),
        start_time_ms=0, database_path=str(tmp_path / "archive.sqlite3"),
    )
    provider = FakeProvider(rows())
    scheduler = KlineArchiveScheduler(
        config, providers={"spot": provider}, clock=lambda: 599_999,
    )
    first = scheduler.run_once()
    assert first["status"] == "success"
    assert first["reports"][0]["inserted"] == 2
    second = scheduler.run_once()
    assert second["status"] == "success"
    assert second["reports"][0]["status"] == "up_to_date"
    assert provider.calls[0][2] == 0


def test_scheduler_requires_explicit_enable_and_start_time():
    with pytest.raises(RuntimeError, match="默认关闭"):
        KlineArchiveConfig.from_env({})
    with pytest.raises(ValueError, match="显式设置"):
        KlineArchiveConfig.from_env({
            "KLINE_ARCHIVE_ENABLED": "true",
            "KLINE_ARCHIVE_SYMBOLS": "BTCUSDT",
        })


def test_scheduler_config_rejects_invalid_symbols_and_markets():
    with pytest.raises(ValueError, match="规范化"):
        KlineArchiveConfig(
            symbols=("btcusdt",), markets=("spot",), intervals=("5m",),
            start_time_ms=0,
        )
    with pytest.raises(ValueError, match="markets"):
        KlineArchiveConfig(
            symbols=("BTCUSDT",), markets=("margin",), intervals=("5m",),
            start_time_ms=0,
        )


def test_scheduler_continues_other_feeds_after_one_provider_failure(tmp_path):
    class BrokenProvider:
        def fetch_klines_range(self, *args, **kwargs):
            raise OSError("temporary network outage")

    config = KlineArchiveConfig(
        symbols=("BTCUSDT",),
        markets=("spot", "futures"),
        intervals=("5m",),
        start_time_ms=0,
        database_path=str(tmp_path / "archive.sqlite3"),
    )
    scheduler = KlineArchiveScheduler(
        config,
        providers={
            "spot": BrokenProvider(),
            "futures": FakeProvider(rows()),
        },
        clock=lambda: 599_999,
    )
    result = scheduler.run_once()
    assert result["status"] == "partial"
    assert [item["status"] for item in result["reports"]] == [
        "error", "success",
    ]
    assert result["reports"][1]["inserted"] == 2


def test_kline_archive_cycle_holds_activity_lease(tmp_path, monkeypatch):
    import backend.market_data.kline_archive_runtime as runtime_module

    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    monkeypatch.setattr(runtime_module, "DEFAULT_ACTIVITY_LOCK_DATABASE", coordination_db)
    config = KlineArchiveConfig(
        symbols=("BTCUSDT",), markets=("spot",), intervals=("5m",),
        start_time_ms=0, database_path=str(tmp_path / "archive.sqlite3"),
    )
    scheduler = KlineArchiveScheduler(
        config,
        providers={"spot": FakeProvider([])},
        clock=lambda: 599_999,
    )
    original = scheduler.store.coverage
    observed = []

    def guarded(*args, **kwargs):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(coordination_db):
                pass
        observed.append(True)
        return original(*args, **kwargs)

    scheduler.store.coverage = guarded
    result = scheduler.run_once()
    assert result["status"] == "success"
    assert observed == [True]


def test_kline_archive_cycle_defers_cleanly_during_retention(tmp_path, monkeypatch):
    import backend.market_data.kline_archive_runtime as runtime_module

    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    monkeypatch.setattr(runtime_module, "DEFAULT_ACTIVITY_LOCK_DATABASE", coordination_db)
    config = KlineArchiveConfig(
        symbols=("BTCUSDT",), markets=("spot",), intervals=("5m",),
        start_time_ms=0, database_path=str(tmp_path / "archive.sqlite3"),
    )
    provider = FakeProvider([])
    scheduler = KlineArchiveScheduler(
        config, providers={"spot": provider}, clock=lambda: 599_999,
    )
    with retention_guard(coordination_db):
        result = scheduler.run_once()
    assert result["status"] == "blocked"
    assert provider.calls == []
