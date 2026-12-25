import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.funding_arbitrage_history_runtime import (
    FundingHistoryArchiveConfig,
    FundingHistoryArchiveRuntime,
)
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)


def sample_event(timestamp):
    return {
        "timestamp_ms": timestamp,
        "funding_rate": 0.0001,
        "mark_price": 100_010.0,
        "spot_price": 100_005.0,
        "spot_price_timestamp_ms": timestamp - 1,
        "spot_price_source": "previous_closed_1m",
    }


def make_config(tmp_path, **overrides):
    values = {
        "symbols": ("BTCUSDT",),
        "database_path": str(tmp_path / "funding-history.sqlite3"),
        "poll_interval_seconds": 3600,
        "initial_lookback_days": 30,
        "max_pages_per_cycle": 5,
    }
    values.update(overrides)
    return FundingHistoryArchiveConfig(**values)


def test_archive_config_is_explicitly_disabled_by_default():
    with pytest.raises(RuntimeError, match="默认关闭"):
        FundingHistoryArchiveConfig.from_env({})


def test_archive_config_reads_bounded_environment_values(tmp_path):
    config = FundingHistoryArchiveConfig.from_env({
        "FUNDING_HISTORY_ARCHIVE_ENABLED": "true",
        "FUNDING_HISTORY_ARCHIVE_SYMBOLS": "btcusdt, ethusdt, BTCUSDT",
        "FUNDING_HISTORY_ARCHIVE_DB_PATH": str(tmp_path / "history.sqlite3"),
        "FUNDING_HISTORY_ARCHIVE_POLL_SECONDS": "600",
        "FUNDING_HISTORY_ARCHIVE_LOOKBACK_DAYS": "90",
        "FUNDING_HISTORY_ARCHIVE_MAX_PAGES": "3",
    })

    assert config.symbols == ("BTCUSDT", "ETHUSDT")
    assert config.poll_interval_seconds == 600
    assert config.initial_lookback_days == 90
    assert config.max_pages_per_cycle == 3


@pytest.mark.parametrize(
    "overrides",
    [
        {"symbols": ()},
        {"symbols": ("btcusdt",)},
        {"symbols": ("BTCUSDT", "BTCUSDT")},
        {"poll_interval_seconds": True},
        {"poll_interval_seconds": 30},
        {"initial_lookback_days": 1},
        {"max_pages_per_cycle": 0},
    ],
)
def test_archive_config_rejects_invalid_values(tmp_path, overrides):
    with pytest.raises(ValueError):
        make_config(tmp_path, **overrides)


def test_archive_runtime_backfills_pages_then_resumes_from_latest_event(tmp_path):
    now_ms = 1_800_000_000_000
    store = FundingArbitrageHistoryStore(tmp_path / "funding-history.sqlite3")
    calls = []

    def fetcher(symbol, **kwargs):
        calls.append((symbol, kwargs["start_time_ms"]))
        cursor = kwargs["start_time_ms"]
        if len(calls) == 1:
            return {
                "status": "partial",
                "data": [sample_event(cursor + 1_000), sample_event(cursor + 1_500)],
                "has_more": True,
                "next_start_time_ms": cursor + 1_501,
            }
        if len(calls) == 2:
            return {
                "status": "success",
                "data": [sample_event(cursor + 1_000)],
                "has_more": False,
                "next_start_time_ms": None,
            }
        return {
            "status": "success",
            "data": [],
            "has_more": False,
            "next_start_time_ms": None,
        }

    runtime = FundingHistoryArchiveRuntime(
        make_config(tmp_path, max_pages_per_cycle=5),
        history_store=store,
        fetcher=fetcher,
        clock_ms=lambda: now_ms,
    )
    try:
        first = runtime.run_once()
        assert first["status"] == "success"
        assert first["downloaded_events"] == 3
        assert first["inserted_events"] == 3
        assert first["symbols"][0]["pages"] == 2

        latest = store.latest_settlement_event("BTCUSDT")
        assert latest["timestamp_ms"] == calls[1][1] + 1_000

        second = runtime.run_once()
        assert second["status"] == "success"
        assert second["downloaded_events"] == 0
        assert calls[-1][1] == latest["timestamp_ms"] + 1
    finally:
        store.close()


def test_archive_runtime_obeys_per_cycle_page_limit_and_returns_cursor(tmp_path):
    now_ms = 1_800_000_000_000
    calls = []

    def fetcher(symbol, **kwargs):
        calls.append(kwargs["start_time_ms"])
        cursor = kwargs["start_time_ms"]
        return {
            "status": "partial",
            "data": [sample_event(cursor + 1_000)],
            "has_more": True,
            "next_start_time_ms": cursor + 1_001,
        }

    with FundingArbitrageHistoryStore(tmp_path / "bounded.sqlite3") as store:
        runtime = FundingHistoryArchiveRuntime(
            make_config(tmp_path, max_pages_per_cycle=2),
            history_store=store,
            fetcher=fetcher,
            clock_ms=lambda: now_ms,
        )
        result = runtime.run_once()

        assert result["status"] == "partial"
        assert result["symbols"][0]["pages"] == 2
        assert len(calls) == 2
        assert result["symbols"][0]["next_start_time_ms"] == calls[-1] + 1_001


def test_archive_runtime_continues_other_symbols_after_one_provider_failure(tmp_path):
    now_ms = 1_800_000_000_000
    config = make_config(tmp_path, symbols=("BTCUSDT", "ETHUSDT"))
    calls = []

    def fetcher(symbol, **kwargs):
        calls.append(symbol)
        if symbol == "BTCUSDT":
            return {"status": "error", "message": "provider unavailable", "data": []}
        return {
            "status": "success",
            "data": [],
            "has_more": False,
            "next_start_time_ms": None,
        }

    with FundingArbitrageHistoryStore(tmp_path / "isolated.sqlite3") as store:
        runtime = FundingHistoryArchiveRuntime(
            config, history_store=store, fetcher=fetcher,
            clock_ms=lambda: now_ms,
        )
        result = runtime.run_once()

    assert result["status"] == "error"
    assert calls == ["BTCUSDT", "ETHUSDT"]
    assert [item["status"] for item in result["symbols"]] == ["error", "success"]
    assert result["symbols"][0]["reason"] == "provider unavailable"


def test_archive_runtime_rejects_non_advancing_pagination_cursor(tmp_path):
    now_ms = 1_800_000_000_000

    def fetcher(symbol, **kwargs):
        cursor = kwargs["start_time_ms"]
        return {
            "status": "partial",
            "data": [sample_event(cursor + 1_000)],
            "has_more": True,
            "next_start_time_ms": cursor,
        }

    with FundingArbitrageHistoryStore(tmp_path / "bad-cursor.sqlite3") as store:
        runtime = FundingHistoryArchiveRuntime(
            make_config(tmp_path), history_store=store,
            fetcher=fetcher, clock_ms=lambda: now_ms,
        )
        result = runtime.run_once()

    assert result["status"] == "error"
    assert "游标无效" in result["symbols"][0]["reason"]
    assert result["symbols"][0]["inserted_events"] == 1


def test_archive_runtime_does_not_advance_cursor_when_store_write_fails(tmp_path):
    now_ms = 1_800_000_000_000
    starts = []

    class BrokenStore:
        def latest_settlement_event(self, symbol):
            return None

        def record_settlement_events(self, symbol, events):
            raise OSError("disk unavailable")

    def fetcher(symbol, **kwargs):
        starts.append(kwargs["start_time_ms"])
        return {
            "status": "success",
            "data": [sample_event(kwargs["start_time_ms"] + 1_000)],
        }

    runtime = FundingHistoryArchiveRuntime(
        make_config(tmp_path), history_store=BrokenStore(),
        fetcher=fetcher, clock_ms=lambda: now_ms,
    )
    first = runtime.run_once()
    second = runtime.run_once()

    assert first["status"] == "error"
    assert second["status"] == "error"
    assert starts[0] == starts[1]
    assert "写入结算事件失败" in first["symbols"][0]["reason"]


def test_archive_runtime_rejects_future_latest_event(tmp_path):
    now_ms = 1_800_000_000_000

    class FutureStore:
        def latest_settlement_event(self, symbol):
            return {"timestamp_ms": now_ms + 1}

    runtime = FundingHistoryArchiveRuntime(
        make_config(tmp_path), history_store=FutureStore(),
        fetcher=lambda *_args, **_kwargs: pytest.fail("must not fetch"),
        clock_ms=lambda: now_ms,
    )
    result = runtime.run_once()

    assert result["status"] == "error"
    assert "不早于当前时间" in result["symbols"][0]["reason"]


def test_archive_runtime_run_forever_is_bounded_for_tests(tmp_path):
    now_ms = 1_800_000_000_000
    with FundingArbitrageHistoryStore(tmp_path / "bounded-loop.sqlite3") as store:
        runtime = FundingHistoryArchiveRuntime(
            make_config(tmp_path), history_store=store,
            fetcher=lambda *_args, **_kwargs: {
                "status": "success", "data": [], "has_more": False,
                "next_start_time_ms": None,
            },
            clock_ms=lambda: now_ms,
        )
        result = runtime.run_forever(max_cycles=1)

    assert result["status"] == "stopped"
    assert result["cycles"] == 1
    assert result["execution_enabled"] is False


def test_funding_history_archive_cycle_holds_activity_lease(tmp_path, monkeypatch):
    import backend.market_data.funding_arbitrage_history_runtime as runtime_module

    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    monkeypatch.setattr(runtime_module, "DEFAULT_ACTIVITY_LOCK_DATABASE", coordination_db)
    now_ms = 1_800_000_000_000
    store = FundingArbitrageHistoryStore(tmp_path / "funding.sqlite3")
    original = store.latest_settlement_event
    observed = []

    def guarded(symbol):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(coordination_db):
                pass
        observed.append(True)
        return original(symbol)

    store.latest_settlement_event = guarded
    runtime = FundingHistoryArchiveRuntime(
        make_config(tmp_path),
        history_store=store,
        fetcher=lambda *_args, **_kwargs: {
            "status": "success", "data": [], "has_more": False,
            "next_start_time_ms": None,
        },
        clock_ms=lambda: now_ms,
    )
    try:
        result = runtime.run_once()
        assert result["status"] == "success"
        assert observed == [True]
    finally:
        store.close()


def test_funding_archive_cycle_defers_cleanly_during_retention(tmp_path, monkeypatch):
    import backend.market_data.funding_arbitrage_history_runtime as runtime_module

    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    monkeypatch.setattr(runtime_module, "DEFAULT_ACTIVITY_LOCK_DATABASE", coordination_db)
    store = FundingArbitrageHistoryStore(tmp_path / "funding.sqlite3")
    runtime = FundingHistoryArchiveRuntime(
        make_config(tmp_path),
        history_store=store,
        fetcher=lambda *_args, **_kwargs: pytest.fail("must not fetch during retention"),
        clock_ms=lambda: 1_800_000_000_000,
    )
    try:
        with retention_guard(coordination_db):
            result = runtime.run_once()
        assert result["status"] == "blocked"
        assert "历史数据正在清理" in result["reason"]
    finally:
        store.close()
