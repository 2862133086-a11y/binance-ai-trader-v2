import json

import pytest

from backend.market_data.binance_local_order_book import (
    LocalUsdMOrderBook,
    fetch_usdm_depth_snapshot,
    normalize_depth_event,
)


def depth_event(first=99, final=101, previous=98, **changes):
    payload = {
        "e": "depthUpdate",
        "E": 1800000000000,
        "T": 1800000000000,
        "s": "NVDAUSDT",
        "U": first,
        "u": final,
        "pu": previous,
        "b": [["100.00", "0"], ["99.00", "4"]],
        "a": [["101.00", "3"]],
        "st": 1,
    }
    payload.update(changes)
    return payload


def snapshot(last_update_id=100):
    return {
        "lastUpdateId": last_update_id,
        "bids": [["100.00", "2"], ["99.00", "3"]],
        "asks": [["101.00", "4"], ["102.00", "5"]],
    }


def test_normalizes_official_um_diff_depth_event():
    normalized = normalize_depth_event(
        depth_event(), expected_symbol="NVDAUSDT",
    )
    assert normalized["first_update_id"] == 99
    assert normalized["final_update_id"] == 101
    assert normalized["previous_final_update_id"] == 98
    assert normalized["bids"][0] == ("100.00", "0")


@pytest.mark.parametrize("changes", [
    {"s": "BTCUSDT"},
    {"st": 2},
    {"st": True},
    {"U": 102, "u": 101},
    {"b": [["NaN", "1"]]},
    {"a": [["101", "-1"]]},
    {"pu": 0},
])
def test_invalid_or_non_um_depth_event_is_rejected(changes):
    with pytest.raises(ValueError):
        normalize_depth_event(
            depth_event(**changes), expected_symbol="NVDAUSDT",
        )


def test_order_book_buffers_and_bridges_rest_snapshot_then_applies_diffs():
    book = LocalUsdMOrderBook("NVDAUSDT")
    assert book.buffer_event(depth_event()) is True
    assert book.buffer_event(
        depth_event(first=102, final=102, previous=101, b=[["98.00", "1"]], a=[]),
    ) is True

    assert book.apply_snapshot(snapshot()) is True
    result = book.snapshot(limit=10)
    assert result["ready"] is True
    assert result["status"] == "synchronized"
    assert result["last_update_id"] == 102
    assert result["bids"] == [["99.00", "4"], ["98.00", "1"]]
    assert result["asks"] == [["101.00", "3"], ["102.00", "5"]]
    assert result["automatic_trading_allowed"] is False


def test_order_book_drops_events_older_than_snapshot_before_bridge():
    book = LocalUsdMOrderBook("NVDAUSDT")
    assert book.buffer_event(
        depth_event(first=90, final=95, previous=89),
    ) is True
    assert book.buffer_event(
        depth_event(first=96, final=100, previous=95),
    ) is True
    assert book.buffer_event(
        depth_event(first=101, final=101, previous=100, b=[], a=[]),
    ) is True
    assert book.apply_snapshot(snapshot(100)) is True
    assert book.snapshot()["last_update_id"] == 101


def test_order_book_sequence_gap_invalidates_and_hides_depth():
    book = LocalUsdMOrderBook("NVDAUSDT")
    book.buffer_event(depth_event())
    assert book.apply_snapshot(snapshot()) is True
    assert book.buffer_event(
        depth_event(first=103, final=104, previous=102),
    ) is False
    result = book.snapshot()
    assert result["ready"] is False
    assert result["bids"] == []
    assert result["asks"] == []
    assert result["status"] == "sequence_gap"


def test_order_book_rejects_snapshot_without_overlapping_first_event():
    book = LocalUsdMOrderBook("NVDAUSDT")
    book.buffer_event(
        depth_event(first=101, final=102, previous=100),
    )
    assert book.apply_snapshot(snapshot(100)) is False
    assert book.snapshot()["ready"] is False
    assert book.snapshot()["status"] == "snapshot_not_bridged"


def test_snapshot_and_live_event_invalid_book_never_become_ready():
    book = LocalUsdMOrderBook("NVDAUSDT")
    book.buffer_event(
        depth_event(a=[["99.00", "1"]]),
    )
    assert book.apply_snapshot(snapshot()) is False
    assert book.snapshot()["ready"] is False


def test_public_depth_snapshot_fetch_is_unauthenticated_and_symbol_scoped():
    requested = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(snapshot()).encode("utf-8")

    result = fetch_usdm_depth_snapshot(
        "NVDAUSDT",
        opener=lambda url, timeout: (
            requested.append((url, timeout)) or Response()
        ),
    )
    assert result["lastUpdateId"] == 100
    assert requested == [(
        "https://fapi.binance.com/fapi/v1/depth?symbol=NVDAUSDT&limit=1000",
        10,
    )]
    with pytest.raises(ValueError):
        fetch_usdm_depth_snapshot("BTCUSD")


def test_usdc_contract_uses_the_same_fail_closed_local_depth_book():
    book = LocalUsdMOrderBook("NVDAUSDC")
    event = depth_event(s="NVDAUSDC")
    normalized = normalize_depth_event(
        event, expected_symbol="NVDAUSDC",
    )
    assert normalized["symbol"] == "NVDAUSDC"
    assert book.buffer_event(event) is True
    assert book.apply_snapshot(snapshot()) is True
    assert book.snapshot()["ready"] is True
    assert book.snapshot()["automatic_trading_allowed"] is False
