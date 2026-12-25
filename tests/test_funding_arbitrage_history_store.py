import pytest

from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)


def event(timestamp, **overrides):
    value = {
        "timestamp_ms": timestamp,
        "funding_rate": 0.0001,
        "mark_price": 100_010.0,
        "spot_price": 100_005.0,
        "spot_price_timestamp_ms": timestamp - 1,
        "spot_price_source": "binance_spot_1m_previous_closed_candle",
    }
    value.update(overrides)
    return value


def test_history_store_round_trips_settlement_events_and_forecasts(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        result = store.record_settlement_events(
            "btcusdt", [event(1_700_000_000_000), event(1_700_028_800_000)]
        )
        assert result == {"status": "stored", "inserted": 2, "duplicates": 0}
        loaded = store.load_settlement_events(
            "BTCUSDT",
            start_time_ms=1_700_000_000_000,
            end_time_ms=1_700_028_800_000,
        )
        assert [item["timestamp_ms"] for item in loaded] == [
            1_700_000_000_000,
            1_700_028_800_000,
        ]
        assert loaded[0]["funding_event_id"] == (
            "binance:futures:funding:BTCUSDT:1700000000000"
        )

        forecast_result = store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=1_700_000_000_000,
            target_funding_time_ms=1_700_028_800_000,
            predicted_funding_rate=0.0002,
            source="forecast-model-v1",
        )
        assert forecast_result == {"status": "stored", "inserted": 1}
        forecasts = store.load_forecast_snapshots(
            "BTCUSDT",
            start_time_ms=1_700_000_000_000,
            end_time_ms=1_700_000_000_000,
        )
        assert forecasts == [{
            "symbol": "BTCUSDT",
            "forecast_timestamp_ms": 1_700_000_000_000,
            "target_funding_time_ms": 1_700_028_800_000,
            "predicted_funding_rate": 0.0002,
            "source": "forecast-model-v1",
        }]
    finally:
        store.close()


def test_settlement_insert_is_idempotent_but_rejects_conflicts(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        original = event(1_700_000_000_000)
        first = store.record_settlement_events("BTCUSDT", [original])
        duplicate = store.record_settlement_events("BTCUSDT", [original])
        assert first["inserted"] == 1
        assert duplicate == {"status": "stored", "inserted": 0, "duplicates": 1}

        conflicting = event(1_700_000_000_000, funding_rate=0.0003)
        with pytest.raises(ValueError, match="冲突"):
            store.record_settlement_events("BTCUSDT", [conflicting])
        assert len(store.load_settlement_events(
            "BTCUSDT",
            start_time_ms=1_700_000_000_000,
            end_time_ms=1_700_000_000_000,
        )) == 1
    finally:
        store.close()


def test_settlement_store_rejects_future_spot_mark_and_invalid_values(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        with pytest.raises(ValueError, match="早于"):
            store.record_settlement_events(
                "BTCUSDT",
                [event(1_700_000_000_000, spot_price_timestamp_ms=1_700_000_000_000)],
            )
        with pytest.raises(ValueError, match="费率"):
            store.record_settlement_events(
                "BTCUSDT", [event(1_700_000_000_000, funding_rate=float("nan"))]
            )
        with pytest.raises(ValueError, match="未排序"):
            store.record_settlement_events(
                "BTCUSDT", [event(1_700_000_000_000), event(1_699_999_999_999)]
            )
    finally:
        store.close()


def test_forecast_store_rejects_lookahead_and_conflicting_snapshot(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        with pytest.raises(ValueError, match="顺序"):
            store.record_forecast_snapshot(
                symbol="BTCUSDT",
                forecast_timestamp_ms=1000,
                target_funding_time_ms=1000,
                predicted_funding_rate=0.001,
                source="model",
            )

        values = {
            "symbol": "BTCUSDT",
            "forecast_timestamp_ms": 1000,
            "target_funding_time_ms": 2000,
            "predicted_funding_rate": 0.001,
            "source": "model",
        }
        assert store.record_forecast_snapshot(**values)["inserted"] == 1
        assert store.record_forecast_snapshot(**values)["status"] == "duplicate"
        with pytest.raises(ValueError, match="冲突"):
            store.record_forecast_snapshot(
                **{**values, "predicted_funding_rate": 0.002}
            )
    finally:
        store.close()


def test_history_store_rejects_invalid_timestamp_types_and_closed_access(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    with pytest.raises(ValueError, match="时间戳"):
        store.record_settlement_events("BTCUSDT", [event(True)])
    with pytest.raises(ValueError, match="时间戳"):
        store.record_settlement_events("BTCUSDT", [event(10**1000)])
    store.close()
    with pytest.raises(RuntimeError, match="已关闭"):
        store.load_settlement_events(
            "BTCUSDT", start_time_ms=1, end_time_ms=2
        )

def test_history_store_rejects_stale_spot_mark(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        with pytest.raises(ValueError, match="不超过60秒"):
            store.record_settlement_events(
                "BTCUSDT",
                [event(
                    1_700_000_000_000,
                    spot_price_timestamp_ms=1_699_999_900_000,
                )],
            )
    finally:
        store.close()

def test_latest_forecast_as_of_entry_never_returns_future_snapshot(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        for forecast_time, rate in ((1000, 0.001), (1500, 0.002), (1700, 0.003)):
            store.record_forecast_snapshot(
                symbol="BTCUSDT",
                forecast_timestamp_ms=forecast_time,
                target_funding_time_ms=3000,
                predicted_funding_rate=rate,
                source=f"model-{forecast_time}",
            )

        at_1600 = store.latest_forecast_as_of(
            "BTCUSDT",
            target_funding_time_ms=3000,
            as_of_timestamp_ms=1600,
        )
        at_1200 = store.latest_forecast_as_of(
            "BTCUSDT",
            target_funding_time_ms=3000,
            as_of_timestamp_ms=1200,
        )
        assert at_1600["forecast_timestamp_ms"] == 1500
        assert at_1600["predicted_funding_rate"] == 0.002
        assert at_1200["forecast_timestamp_ms"] == 1000
        assert store.latest_forecast_as_of(
            "BTCUSDT",
            target_funding_time_ms=3000,
            as_of_timestamp_ms=999,
        ) is None
        with pytest.raises(ValueError, match="早于目标"):
            store.latest_forecast_as_of(
                "BTCUSDT",
                target_funding_time_ms=3000,
                as_of_timestamp_ms=3000,
            )
    finally:
        store.close()

def test_history_store_supports_in_memory_database():
    store = FundingArbitrageHistoryStore(":memory:")
    try:
        result = store.record_settlement_events("BTCUSDT", [event(1_700_000_000_000)])
        assert result["inserted"] == 1
        assert len(store.load_settlement_events(
            "BTCUSDT",
            start_time_ms=1_700_000_000_000,
            end_time_ms=1_700_000_000_000,
        )) == 1
    finally:
        store.close()

def test_forecast_snapshot_is_idempotent_across_store_instances(tmp_path):
    path = str(tmp_path / "shared.sqlite3")
    first = FundingArbitrageHistoryStore(path)
    second = FundingArbitrageHistoryStore(path)
    values = {
        "symbol": "BTCUSDT",
        "forecast_timestamp_ms": 1_000,
        "target_funding_time_ms": 2_000,
        "predicted_funding_rate": 0.001,
        "source": "forecast-v1",
    }
    try:
        assert first.record_forecast_snapshot(**values)["inserted"] == 1
        assert second.record_forecast_snapshot(**values) == {
            "status": "duplicate",
            "inserted": 0,
        }
    finally:
        first.close()
        second.close()

def test_as_of_forecast_lookup_can_reject_stale_forecasts(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=1_000,
            target_funding_time_ms=3_000,
            predicted_funding_rate=0.001,
            source="model",
        )
        assert store.latest_forecast_as_of(
            "BTCUSDT",
            target_funding_time_ms=3_000,
            as_of_timestamp_ms=2_000,
            max_age_ms=500,
        ) is None
        with pytest.raises(ValueError, match="最大数据年龄"):
            store.latest_forecast_as_of(
                "BTCUSDT",
                target_funding_time_ms=3_000,
                as_of_timestamp_ms=2_000,
                max_age_ms=True,
            )
    finally:
        store.close()

def test_load_forecasts_can_filter_by_target_settlement_window(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "history.sqlite3"))
    try:
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=1_000,
            target_funding_time_ms=2_000,
            predicted_funding_rate=0.001,
            source="model",
        )
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=1_500,
            target_funding_time_ms=3_000,
            predicted_funding_rate=0.002,
            source="model",
        )
        result = store.load_forecast_snapshots(
            "BTCUSDT",
            start_time_ms=1,
            end_time_ms=3_000,
            target_start_time_ms=2_500,
            target_end_time_ms=3_500,
        )
        assert len(result) == 1
        assert result[0]["target_funding_time_ms"] == 3_000
        assert result[0]["symbol"] == "BTCUSDT"
    finally:
        store.close()



def test_opportunity_snapshots_can_be_listed_across_symbols(tmp_path):
    store = FundingArbitrageHistoryStore(tmp_path / "funding.sqlite3")
    for symbol in ("BTCUSDT", "ETHUSDT"):
        store.record_opportunity_snapshot(
            symbol=symbol,
            evaluated_at_ms=1_800_000_000_000,
            target_funding_time_ms=1_800_028_800_000,
            payload={"decision": "HOLD", "execution_enabled": False},
        )
    rows = store.load_all_opportunity_snapshots(
        start_time_ms=1_800_000_000_000,
        end_time_ms=1_800_000_000_000,
    )
    assert {row["symbol"] for row in rows} == {"BTCUSDT", "ETHUSDT"}

def test_latest_settlement_event_returns_latest_symbol_scoped_record(tmp_path):
    store = FundingArbitrageHistoryStore(tmp_path / "latest-funding.sqlite3")
    try:
        store.record_settlement_events(
            "BTCUSDT",
            [event(1_700_000_000_000), event(1_700_028_800_000)],
        )
        store.record_settlement_events(
            "ETHUSDT", [event(1_700_014_400_000)],
        )

        latest = store.latest_settlement_event("btcusdt")

        assert latest["symbol"] == "BTCUSDT"
        assert latest["timestamp_ms"] == 1_700_028_800_000
        assert latest["funding_rate"] == 0.0001
        assert store.latest_settlement_event("BNBUSDT") is None
    finally:
        store.close()


def test_latest_settlement_event_rejects_invalid_symbol(tmp_path):
    store = FundingArbitrageHistoryStore(tmp_path / "latest-funding-invalid.sqlite3")
    try:
        with pytest.raises(ValueError, match="交易对"):
            store.latest_settlement_event("")
    finally:
        store.close()


def test_shared_group_access_grants_group_write_to_sqlite_wal_files(tmp_path):
    import os
    import stat

    path = tmp_path / "shared.sqlite3"
    store = FundingArbitrageHistoryStore(
        path,
        shared_group_access=True,
    )
    store.record_settlement_events("BTCUSDT", [{
        "timestamp_ms": 10_000,
        "funding_rate": 0.001,
        "mark_price": 100,
        "spot_price": 100,
        "spot_price_timestamp_ms": 9_000,
        "spot_price_source": "test",
    }])

    for filename in (str(path), str(path) + "-wal", str(path) + "-shm"):
        if os.path.exists(filename):
            mode = stat.S_IMODE(os.stat(filename).st_mode)
            assert mode & 0o060 == 0o060

    store.close()
