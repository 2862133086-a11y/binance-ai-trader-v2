import pytest

from backend.market_data.binance_force_order_research import (
    ForceOrderResearchStore,
    normalize_force_order,
)


def _payload(event_time=1_000_000):
    return {
        "stream": "btcusdt@forceOrder",
        "data": {
            "e": "forceOrder",
            "E": event_time,
            "o": {
                "s": "BTCUSDT",
                "S": "SELL",
                "o": "LIMIT",
                "f": "IOC",
                "q": "0.25",
                "p": "42000",
                "ap": "41900",
                "X": "FILLED",
                "T": event_time,
            },
        },
    }


def test_force_order_normalization_and_scope():
    event = normalize_force_order(_payload(), received_at_ms=1_000_100)
    assert event["notional"] == 10_475
    assert event["coverage"] == "venue_scoped_sampled_force_order_stream"
    assert event["research_only"] is True


def test_force_order_rejects_stale_and_invalid_values():
    with pytest.raises(ValueError):
        normalize_force_order(_payload(1), received_at_ms=1_000_100)
    bad = _payload()
    bad["data"]["o"]["q"] = "nan"
    with pytest.raises(ValueError):
        normalize_force_order(bad, received_at_ms=1_000_100)


def test_force_order_store_idempotency_and_aggregation(tmp_path):
    store = ForceOrderResearchStore(tmp_path / "force.sqlite3")
    event = normalize_force_order(_payload(), received_at_ms=1_000_100)
    assert store.insert(event) is True
    assert store.insert(event) is False
    result = store.aggregate(
        "BTCUSDT", start_ms=999_000, end_ms=1_001_000
    )
    assert result["rows"][0]["sell_liquidation_notional"] == 10_475
    assert result["rows"][0]["event_count"] == 1
    assert result["execution_enabled"] is False



def test_force_order_store_prunes_only_older_than_cutoff(tmp_path):
    store = ForceOrderResearchStore(tmp_path / "force.sqlite3")
    old = normalize_force_order(_payload(1_000_000), received_at_ms=1_000_100)
    new = normalize_force_order(_payload(2_000_000), received_at_ms=2_000_100)
    assert store.insert(old) is True
    assert store.insert(new) is True
    assert store.prune_before(1_500_000) == 1
    result = store.aggregate(
        "BTCUSDT", start_ms=0, end_ms=3_000_000
    )
    assert result["rows"][0]["bucket_start_ms"] == 1_980_000
