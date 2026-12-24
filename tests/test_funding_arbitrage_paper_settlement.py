from backend.market_data.funding_arbitrage_history_store import FundingArbitrageHistoryStore
from backend.trading.funding_arbitrage_paper_settlement import (
    FundingArbitragePaperSettlementScheduler,
)


class FakePaperTrader:
    def __init__(self):
        self.position = {
            "symbol": "BTCUSDT",
            "last_accounting_timestamp_ms": 1_000,
            "spot_side": "long",
        }
        self.calls = []

    def get_state(self):
        return {
            "position": self.position,
            "has_open_position": self.position is not None,
        }

    def settle_funding(self, **kwargs):
        self.calls.append(kwargs)
        if self.position is not None:
            self.position["last_accounting_timestamp_ms"] = kwargs["timestamp_ms"]
        return {
            "status": "settled",
            "funding_event_id": kwargs["funding_event_id"],
            "idempotent_replay": False,
        }


def event(timestamp=2_000, rate=0.001):
    return {
        "timestamp_ms": timestamp,
        "funding_rate": rate,
        "mark_price": 100_010.0,
        "spot_price": 100_000.0,
        "spot_price_timestamp_ms": timestamp - 1_000,
        "spot_price_source": "test_previous_closed_candle",
    }


def make_scheduler(tmp_path, trader, events, now=3_000, limit=50):
    store = FundingArbitrageHistoryStore(str(tmp_path / "funding.sqlite3"))
    scheduler = FundingArbitragePaperSettlementScheduler(
        trader,
        store,
        event_fetcher=lambda symbol, **kwargs: {
            "status": "success" if events else "empty",
            "data": events,
        },
        clock=lambda: now,
        max_events_per_cycle=limit,
    )
    return scheduler, store


def test_settlement_scheduler_records_actual_event_once(tmp_path):
    trader = FakePaperTrader()
    scheduler, store = make_scheduler(tmp_path, trader, [event()])

    result = scheduler.run_once()

    assert result["status"] == "settled"
    assert result["count"] == 1
    assert trader.calls[0]["funding_event_id"] == "binance:futures:funding:BTCUSDT:2000"
    assert trader.calls[0]["funding_rate"] == 0.001
    assert len(store.load_settlement_events("BTCUSDT", start_time_ms=1_001, end_time_ms=3_000)) == 1
    store.close()


def test_settlement_scheduler_does_not_settle_empty_window(tmp_path):
    trader = FakePaperTrader()
    scheduler, store = make_scheduler(tmp_path, trader, [])

    result = scheduler.run_once()

    assert result["status"] == "no_new_events"
    assert trader.calls == []
    store.close()


def test_settlement_scheduler_rejects_future_or_unsorted_events(tmp_path):
    trader = FakePaperTrader()
    scheduler, store = make_scheduler(
        tmp_path, trader, [event(2_500), event(2_400)]
    )

    result = scheduler.run_once()

    assert result["status"] == "reconciliation_required"
    assert trader.calls == []
    assert store.load_settlement_events("BTCUSDT", start_time_ms=1_001, end_time_ms=3_000) == []
    store.close()


def test_settlement_scheduler_refuses_truncated_batch(tmp_path):
    trader = FakePaperTrader()
    scheduler, store = make_scheduler(
        tmp_path, trader, [event(2_000), event(2_500)], limit=2
    )

    result = scheduler.run_once()

    assert result["status"] == "reconciliation_required"
    assert "分页补齐" in result["reason"]
    assert trader.calls == []
    store.close()


def test_settlement_scheduler_stops_after_ledger_rejects_event(tmp_path):
    trader = FakePaperTrader()

    def reject_first(**kwargs):
        trader.calls.append(kwargs)
        return {"status": "rejected", "reason": "ledger conflict"}

    trader.settle_funding = reject_first
    scheduler, store = make_scheduler(tmp_path, trader, [event(), event(2_500)])

    result = scheduler.run_once()

    assert result["status"] == "reconciliation_required"
    assert len(trader.calls) == 1
    assert result["automatic_retry_allowed"] is False
    store.close()


def test_settlement_scheduler_requires_open_position_and_valid_clock(tmp_path):
    trader = FakePaperTrader()
    trader.position = None
    scheduler, store = make_scheduler(tmp_path, trader, [event()])

    assert scheduler.run_once()["status"] == "no_position"
    store.close()
