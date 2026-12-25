import pytest

from backend.market_data.archive_activity_guard import retention_guard
from backend.backtest.funding_arbitrage_backtest import (
    build_funding_arbitrage_backtest_signal_from_store,
    run_funding_arbitrage_backtest,
)
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)


ENTRY = 1_700_000_000_000
NEXT = ENTRY + 3_600_000
EXIT = ENTRY + 7_200_000


def make_store(*, predicted_rate=0.001, with_settlement=True):
    store = FundingArbitrageHistoryStore(":memory:")
    store.record_forecast_snapshot(
        symbol="BTCUSDT",
        forecast_timestamp_ms=ENTRY - 1_000,
        target_funding_time_ms=NEXT,
        predicted_funding_rate=predicted_rate,
        source="forecast-v1",
    )
    if with_settlement:
        store.record_settlement_events(
            "BTCUSDT",
            [{
                "timestamp_ms": NEXT,
                "funding_rate": predicted_rate,
                "mark_price": 100_010.0,
                "spot_price": 100_005.0,
                "spot_price_timestamp_ms": NEXT - 1,
                "spot_price_source": "previous_closed_1m",
            }],
        )
    return store


def build(store, **overrides):
    args = {
        "symbol": "BTCUSDT",
        "entry_timestamp_ms": ENTRY,
        "exit_timestamp_ms": EXIT,
        "next_funding_time_ms": NEXT,
        "funding_interval_hours": 8,
        "spot_entry_price": 100_000.0,
        "perpetual_entry_price": 100_010.0,
        "spot_exit_price": 100_020.0,
        "perpetual_exit_price": 100_030.0,
        "notional_usdt": 80.0,
        "basis_risk_buffer_rate": 0.00001,
        "fee_rate": 0.00002,
        "slippage_rate": 0.00001,
    }
    args.update(overrides)
    return build_funding_arbitrage_backtest_signal_from_store(store, **args)


def test_builder_uses_asof_forecast_and_stored_actual_settlement():
    store = make_store()
    try:
        # 入场之后生成的预测不得覆盖入场时可用的旧预测。
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=ENTRY + 1,
            target_funding_time_ms=NEXT,
            predicted_funding_rate=0.02,
            source="future-leak-model",
        )
        result = build(store)

        assert result["status"] == "ready"
        signal = result["signal"]
        assert signal["forecast_timestamp_ms"] == ENTRY - 1_000
        assert signal["forecast_source"] == "forecast-v1"
        assert signal["predicted_funding_rate"] == 0.001
        assert len(signal["actual_funding_events"]) == 1
        assert signal["actual_funding_events"][0]["timestamp_ms"] == NEXT
        assert signal["actual_funding_events"][0]["spot_price_source"] == "previous_closed_1m"
        assert signal["actual_funding_events"][0]["spot_price_timestamp_ms"] == NEXT - 1
    finally:
        store.close()


def test_builder_skips_when_no_asof_forecast_or_forecast_is_stale():
    empty = FundingArbitrageHistoryStore(":memory:")
    try:
        assert build(empty)["status"] == "skipped"
    finally:
        empty.close()

    store = make_store()
    try:
        result = build(store, max_forecast_age_ms=500)
        assert result["status"] == "skipped"
        assert "新鲜预测快照" in result["reason"]
    finally:
        store.close()


def test_builder_rejects_missing_actual_settlement_history():
    store = make_store(with_settlement=False)
    try:
        result = build(store)
        assert result["status"] == "error"
        assert "事件缺失" in result["reason"]
    finally:
        store.close()


def test_negative_forecast_requires_fresh_structured_borrow_confirmation():
    store = make_store(predicted_rate=-0.001)
    try:
        missing = build(store)
        assert missing["status"] == "skipped"

        confirmation = {
            "symbol": "BTCUSDT",
            "available": True,
            "rate_per_hour": 0.00001,
            "timestamp_ms": ENTRY - 500,
            "source": "borrow-provider-v1",
        }
        result = build(store, spot_borrow_confirmation=confirmation)
        assert result["status"] == "ready"
        assert result["signal"]["spot_borrow_available"] is True
        assert result["signal"]["spot_borrow_rate_per_hour"] == 0.00001

        stale = build(store, spot_borrow_confirmation={
            **confirmation,
            "timestamp_ms": ENTRY - 31_000,
        })
        assert stale["status"] == "skipped"
    finally:
        store.close()


def test_builder_rejects_invalid_borrow_confirmation_age():
    store = make_store(predicted_rate=-0.001)
    try:
        confirmation = {
            "symbol": "BTCUSDT",
            "available": True,
            "rate_per_hour": 0.00001,
            "timestamp_ms": ENTRY,
            "source": "borrow-provider-v1",
        }
        result = build(store, spot_borrow_confirmation=confirmation,
                       max_borrow_confirmation_age_ms=True)
        assert result["status"] == "error"
    finally:
        store.close()

def test_builder_skips_multi_settlement_holding_without_per_event_forecasts():
    store = make_store()
    try:
        second_settlement = NEXT + 8 * 60 * 60 * 1000
        store.record_settlement_events(
            "BTCUSDT",
            [{
                "timestamp_ms": second_settlement,
                "funding_rate": 0.001,
                "mark_price": 100_020.0,
                "spot_price": 100_015.0,
                "spot_price_timestamp_ms": second_settlement - 1,
                "spot_price_source": "previous_closed_1m",
            }],
        )
        exit_time = ENTRY + 10 * 60 * 60 * 1000
        result = build(
            store,
            exit_timestamp_ms=exit_time,
        )
        assert result["status"] == "skipped"
        assert "缺少结算时间" in result["reason"]

        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=ENTRY - 500,
            target_funding_time_ms=second_settlement,
            predicted_funding_rate=0.0008,
            source="forecast-v1",
        )
        ready = build(
            store,
            exit_timestamp_ms=exit_time,
        )
        assert ready["status"] == "ready"
        assert len(ready["signal"]["predicted_funding_events"]) == 2

        backtest = run_funding_arbitrage_backtest(
            [ready["signal"]],
            initial_balance=200,
            fee_rate=0.00002,
            slippage_rate=0.00001,
            max_notional_percent=0.5,
        )
        assert backtest["closed_trades"] == 1
        assert backtest["trades"][0]["actual_funding_events"] == 2
    finally:
        store.close()

def test_store_backed_signal_runs_end_to_end_in_historical_backtest():
    store = make_store()
    try:
        built = build(store)
        assert built["status"] == "ready"
        result = run_funding_arbitrage_backtest(
            [built["signal"]],
            initial_balance=200,
            fee_rate=0.00002,
            slippage_rate=0.00001,
            max_notional_percent=0.5,
        )
        assert result["closed_trades"] == 1
        assert result["trades"][0]["forecast_source"] == "forecast-v1"
        assert result["trades"][0]["actual_funding_events"] == 1
    finally:
        store.close()

def test_builder_and_backtest_support_per_event_forecasts_for_multiple_settlements():
    store = make_store()
    try:
        second_time = NEXT + 8 * 60 * 60 * 1000
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=ENTRY - 500,
            target_funding_time_ms=second_time,
            predicted_funding_rate=0.0005,
            source="forecast-v2",
        )
        store.record_settlement_events(
            "BTCUSDT",
            [{
                "timestamp_ms": second_time,
                "funding_rate": 0.0005,
                "mark_price": 100_020.0,
                "spot_price": 100_015.0,
                "spot_price_timestamp_ms": second_time - 1,
                "spot_price_source": "previous_closed_1m",
            }],
        )
        built = build(
            store,
            exit_timestamp_ms=ENTRY + 10 * 60 * 60 * 1000,
        )
        assert built["status"] == "ready"
        signal = built["signal"]
        assert len(signal["predicted_funding_events"]) == 2
        assert [item["source"] for item in signal["predicted_funding_events"]] == [
            "forecast-v1", "forecast-v2"
        ]

        result = run_funding_arbitrage_backtest(
            [signal],
            initial_balance=200,
            fee_rate=0.00002,
            slippage_rate=0.00001,
            max_notional_percent=0.5,
        )
        assert result["closed_trades"] == 1
        assert result["trades"][0]["actual_funding_events"] == 2
        assert len(result["trades"][0]["predicted_funding_events"]) == 2
    finally:
        store.close()




def test_builder_holds_activity_lease_while_reading_forecasts_and_settlements(tmp_path):
    store = make_store()
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    original = store.latest_forecast_as_of
    observed = []

    def guarded(*args, **kwargs):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(coordination_db):
                pass
        observed.append(True)
        return original(*args, **kwargs)

    store.latest_forecast_as_of = guarded
    try:
        result = build(
            store,
            activity_lock_database=coordination_db,
        )
        assert result["status"] == "ready"
        assert observed == [True]
    finally:
        store.close()
