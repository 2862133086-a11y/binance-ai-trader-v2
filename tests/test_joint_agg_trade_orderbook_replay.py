import pytest

from backend.backtest.joint_agg_trade_orderbook_replay import (
    build_joint_agg_trade_orderbook_replay_report,
)


def _event(trade_id, timestamp, *, maker=True):
    return {"s": "BTCUSDT", "a": trade_id, "T": timestamp,
            "p": "100", "q": "1", "m": maker}


def _book(timestamp, *, bid="99.9", ask="100.1", bid_qty="4", ask_qty="2"):
    return {
        "symbol": "BTCUSDT", "timestamp": timestamp, "age_ms": 20,
        "synchronized": True,
        "bids": [[bid, bid_qty], ["99.8", "3"]],
        "asks": [[ask, ask_qty], ["100.2", "2"]],
    }


def _sample():
    return {
        "sample_id": "joint-1", "regime": "normal",
        "symbol": "BTCUSDT", "side": "BUY", "limit_price": "100",
        "order_quantity": "2", "queue_ahead_quantity": "1",
        "events": [_event(1, 1_700_000_000_000),
                   _event(2, 1_700_000_000_100)],
        "book_snapshots": [_book(1_700_000_000_000),
                           _book(1_700_000_000_100)],
    }


def test_joint_replay_aligns_trade_and_book_paths_and_stays_research_only():
    result = build_joint_agg_trade_orderbook_replay_report([_sample()],
                                                            queue_ahead_multipliers=[0, 1])
    row = result["samples"][0]
    assert result["status"] == "success"
    assert row["agg_trade_event_count"] == 2
    assert row["order_book_path"]["snapshot_count"] == 2
    assert row["order_book_path"]["max_spread_bps"] > 0
    assert len(row["queue_sensitivity"]) == 2
    assert result["execution_enabled"] is False
    assert result["trading_authorized"] is False


@pytest.mark.parametrize("mutate", [
    lambda sample: sample["book_snapshots"][0].update(synchronized=False),
    lambda sample: sample["book_snapshots"][0].update(age_ms=6000),
    lambda sample: sample["book_snapshots"][0].update(timestamp=1_699_999_999_999),
    lambda sample: sample["book_snapshots"][1].update(timestamp=1_700_000_000_000),
    lambda sample: sample["book_snapshots"][0].update(asks=[["99.8", "2"]]),
    lambda sample: sample["book_snapshots"][0].update(symbol="ETHUSDT"),
])
def test_joint_replay_fails_closed_on_invalid_book_path(mutate):
    sample = _sample()
    mutate(sample)
    with pytest.raises(ValueError):
        build_joint_agg_trade_orderbook_replay_report([sample])


def test_joint_replay_reports_trade_id_gaps_and_rejects_missing_snapshots():
    sample = _sample()
    sample["events"][1]["a"] = 4
    result = build_joint_agg_trade_orderbook_replay_report([sample])
    assert result["samples"][0]["agg_trade_id_contiguous"] is False
    sample = _sample()
    sample["book_snapshots"] = []
    with pytest.raises(ValueError):
        build_joint_agg_trade_orderbook_replay_report([sample])


def test_joint_replay_rejects_invalid_numeric_book_levels():
    sample = _sample()
    sample["book_snapshots"][0]["bids"][0][1] = "NaN"
    with pytest.raises(ValueError):
        build_joint_agg_trade_orderbook_replay_report([sample])
