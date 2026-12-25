import pytest

from backend.trading.agg_trade_queue_replay import (
    normalize_agg_trade,
    replay_limit_queue_from_agg_trades,
    validate_agg_trade_batch,
)


def event(trade_id, *, price="100", quantity="1", timestamp=1000, buyer_is_maker=True):
    return {
        "e": "aggTrade",
        "s": "BTCUSDT",
        "a": trade_id,
        "p": price,
        "q": quantity,
        "T": timestamp,
        "m": buyer_is_maker,
    }


def test_normalize_public_aggregate_trade_uses_decimal_values():
    item = normalize_agg_trade(event(10, price="100.10", quantity="0.25"))
    assert str(item["price"]) == "100.10"
    assert str(item["quantity"]) == "0.25"
    assert item["buyer_is_maker"] is True


def test_batch_deduplicates_identical_events_and_allows_increasing_id_gaps():
    batch = validate_agg_trade_batch([event(10), event(10), event(12)])
    assert [item["trade_id"] for item in batch] == [10, 12]
    result = replay_limit_queue_from_agg_trades(
        [event(10), event(12)], symbol="BTCUSDT", side="BUY",
        limit_price="100", order_quantity="2", queue_ahead_quantity="0",
    )
    assert result["id_gap_count"] == 1
    assert result["id_sequence_contiguous"] is False
    assert "跳号" in result["warning"]


def test_batch_rejects_conflicting_duplicate_and_time_reversal():
    with pytest.raises(ValueError, match="不同内容"):
        validate_agg_trade_batch([event(10), event(10, quantity="2")])
    with pytest.raises(ValueError, match="时间倒退"):
        validate_agg_trade_batch([
            event(10, timestamp=1001),
            event(11, timestamp=1000),
        ])


def test_buy_limit_replay_consumes_aggressive_sell_volume_after_queue_ahead():
    result = replay_limit_queue_from_agg_trades(
        [event(10, quantity="2", buyer_is_maker=True),
         event(11, quantity="3", buyer_is_maker=True)],
        symbol="BTCUSDT",
        side="BUY",
        limit_price="100",
        order_quantity="2",
        queue_ahead_quantity="2.5",
    )
    assert result["status"] == "filled"
    assert result["filled_quantity"] == "2"
    assert result["remaining_quantity"] == "0"
    assert result["matched_trade_events"] == 2


def test_sell_limit_replay_only_counts_aggressive_buy_volume():
    result = replay_limit_queue_from_agg_trades(
        [event(10, quantity="5", buyer_is_maker=True),
         event(11, quantity="1", buyer_is_maker=False)],
        symbol="BTCUSDT",
        side="SELL",
        limit_price="100",
        order_quantity="2",
        queue_ahead_quantity="0",
    )
    assert result["status"] == "partial"
    assert result["filled_quantity"] == "1"


def test_wrong_symbol_price_or_invalid_direction_is_rejected():
    with pytest.raises(ValueError, match="多个交易对"):
        validate_agg_trade_batch([event(10), {**event(11), "s": "ETHUSDT"}])
    with pytest.raises(ValueError, match="方向"):
        replay_limit_queue_from_agg_trades(
            [event(10)], symbol="BTCUSDT", side="LONG",
            limit_price="100", order_quantity="1", queue_ahead_quantity="0",
        )
    with pytest.raises(ValueError, match="正数"):
        normalize_agg_trade(event(10, quantity="0"))



def test_batch_rejects_non_adjacent_duplicate_id():
    with pytest.raises(ValueError, match="非相邻"):
        validate_agg_trade_batch([event(10), event(11), event(10)])
