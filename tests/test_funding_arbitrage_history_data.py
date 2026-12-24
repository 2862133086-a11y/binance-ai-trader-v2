import time
from urllib.error import URLError

import pytest

from backend.market_data import funding_arbitrage_market_data as market


def fixture_times():
    now = int(time.time() * 1000)
    funding_time = (now // 60_000 - 1) * 60_000
    return funding_time - 86_400_000, funding_time, funding_time


def funding_record(timestamp):
    return {
        "symbol": "BTCUSDT",
        "fundingTime": timestamp,
        "fundingRate": "0.0001",
        "markPrice": "100010.0",
    }


def spot_candle(timestamp, *, close_price="100005.0", open_time=None, close_time=None):
    previous_minute_open = (timestamp // 60_000 - 1) * 60_000
    previous_minute_close = previous_minute_open + 59_999
    return [
        previous_minute_open if open_time is None else open_time,
        "100000.0",
        "100010.0",
        "99990.0",
        close_price,
        "12.0",
        previous_minute_close if close_time is None else close_time,
    ]


def patch_payloads(monkeypatch, payloads):
    iterator = iter(payloads)
    monkeypatch.setattr(market, "_get_json", lambda url: next(iterator))


def test_historical_settlement_loader_pairs_funding_with_preceding_spot_candle(monkeypatch):
    start, funding_time, end = fixture_times()
    patch_payloads(monkeypatch, [
        [funding_record(funding_time)],
        [spot_candle(funding_time)],
    ])

    result = market.get_historical_funding_settlement_events(
        "btcusdt",
        start_time_ms=start,
        end_time_ms=end,
        limit=10,
    )

    assert result["status"] == "success"
    assert result["count"] == 1
    event = result["data"][0]
    assert event["timestamp_ms"] == funding_time
    assert event["funding_event_id"] == f"binance:futures:funding:BTCUSDT:{funding_time}"
    assert event["funding_rate"] == 0.0001
    assert event["mark_price"] == 100010.0
    assert event["spot_price"] == 100005.0
    assert event["spot_price_timestamp_ms"] == funding_time - 1
    assert event["spot_price_timestamp_ms"] < event["timestamp_ms"]


def test_historical_settlement_loader_rejects_missing_spot_candle(monkeypatch):
    start, funding_time, end = fixture_times()
    patch_payloads(monkeypatch, [[funding_record(funding_time)], []])

    result = market.get_historical_funding_settlement_events(
        "BTCUSDT", start_time_ms=start, end_time_ms=end
    )
    assert result["status"] == "error"
    assert result["data"] == []


def test_historical_settlement_loader_rejects_candle_after_funding_time(monkeypatch):
    start, funding_time, end = fixture_times()
    patch_payloads(monkeypatch, [
        [funding_record(funding_time)],
        [spot_candle(funding_time, close_time=funding_time)],
    ])

    result = market.get_historical_funding_settlement_events(
        "BTCUSDT", start_time_ms=start, end_time_ms=end
    )
    assert result["status"] == "error"
    assert "时间或收盘价无效" in result["message"]


def test_historical_settlement_loader_rejects_out_of_order_funding_events(monkeypatch):
    start, funding_time, end = fixture_times()
    patch_payloads(monkeypatch, [
        [funding_record(funding_time), funding_record(funding_time - 60_000)],
        [spot_candle(funding_time)],
    ])

    result = market.get_historical_funding_settlement_events(
        "BTCUSDT", start_time_ms=start, end_time_ms=end
    )
    assert result["status"] == "error"
    assert "越界或未排序" in result["message"]


def test_historical_settlement_loader_rejects_future_range_without_network(monkeypatch):
    def unexpected(url):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(market, "_get_json", unexpected)
    now = int(time.time() * 1000)
    result = market.get_historical_funding_settlement_events(
        "BTCUSDT", start_time_ms=now - 1000, end_time_ms=now + 1000
    )
    assert result["status"] == "error"
    assert "未来" in result["message"]


@pytest.mark.parametrize("limit", [0, 51, True, 1.5])
def test_historical_settlement_loader_rejects_invalid_limit_without_network(monkeypatch, limit):
    def unexpected(url):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(market, "_get_json", unexpected)
    start, _, end = fixture_times()
    result = market.get_historical_funding_settlement_events(
        "BTCUSDT", start_time_ms=start, end_time_ms=end, limit=limit
    )
    assert result["status"] == "error"
    assert "数量" in result["message"]


def test_historical_settlement_loader_handles_network_failure(monkeypatch):
    def fail(url):
        raise URLError("offline")

    monkeypatch.setattr(market, "_get_json", fail)
    start, _, end = fixture_times()
    result = market.get_historical_funding_settlement_events(
        "BTCUSDT", start_time_ms=start, end_time_ms=end
    )
    assert result["status"] == "error"
    assert "网络错误" in result["message"]

def test_historical_settlement_loader_uses_previous_closed_minute_for_unaligned_time(monkeypatch):
    start, funding_time, _ = fixture_times()
    unaligned_funding_time = funding_time + 30_000
    patch_payloads(monkeypatch, [
        [funding_record(unaligned_funding_time)],
        [spot_candle(unaligned_funding_time)],
    ])

    result = market.get_historical_funding_settlement_events(
        "BTCUSDT",
        start_time_ms=start,
        end_time_ms=unaligned_funding_time,
    )

    assert result["status"] == "success"
    event = result["data"][0]
    assert event["spot_price_timestamp_ms"] < unaligned_funding_time
    assert event["spot_price_timestamp_ms"] == (
        (unaligned_funding_time // 60_000 - 1) * 60_000 + 59_999
    )

def paginated_event(timestamp):
    return {
        "timestamp_ms": timestamp,
        "funding_rate": 0.0001,
        "mark_price": 100_010.0,
        "spot_price": 100_005.0,
        "spot_price_timestamp_ms": timestamp - 1,
        "spot_price_source": "previous_closed_1m",
    }


def test_paginated_history_loader_advances_cursor_without_duplicates(monkeypatch):
    first = [paginated_event(1_000), paginated_event(2_000)]
    second = [paginated_event(3_000)]
    calls = []

    def fake_loader(symbol, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {"status": "success", "data": first}
        return {"status": "success", "data": second}

    monkeypatch.setattr(market, "get_historical_funding_settlement_events", fake_loader)
    result = market.get_historical_funding_settlement_events_paginated(
        "btcusdt",
        start_time_ms=1_000,
        end_time_ms=5_000,
        page_size=2,
        max_events=4,
    )

    assert result["status"] == "success"
    assert result["downloaded_events"] == 3
    assert [item["timestamp_ms"] for item in result["data"]] == [1_000, 2_000, 3_000]
    assert calls[1]["start_time_ms"] == 2_001


def test_paginated_history_loader_returns_partial_cursor_at_event_limit(monkeypatch):
    batch = [paginated_event(1_000 + index * 1_000) for index in range(50)]
    monkeypatch.setattr(
        market,
        "get_historical_funding_settlement_events",
        lambda symbol, **kwargs: {"status": "success", "data": batch},
    )
    result = market.get_historical_funding_settlement_events_paginated(
        "BTCUSDT",
        start_time_ms=1_000,
        end_time_ms=100_000,
        page_size=50,
        max_events=50,
    )

    assert result["status"] == "partial"
    assert result["has_more"] is True
    assert result["next_start_time_ms"] == batch[-1]["timestamp_ms"] + 1


def test_paginated_history_loader_discards_partial_results_after_page_error(monkeypatch):
    responses = iter([
        {"status": "success", "data": [paginated_event(1_000), paginated_event(2_000)]},
        {"status": "error", "message": "network timeout"},
    ])
    monkeypatch.setattr(
        market,
        "get_historical_funding_settlement_events",
        lambda symbol, **kwargs: next(responses),
    )
    result = market.get_historical_funding_settlement_events_paginated(
        "BTCUSDT",
        start_time_ms=1_000,
        end_time_ms=5_000,
        page_size=2,
        max_events=4,
    )

    assert result["status"] == "error"
    assert result["data"] == []
    assert "network timeout" in result["message"]


def test_paginated_history_loader_rejects_duplicate_or_unsorted_page(monkeypatch):
    batch = [paginated_event(2_000), paginated_event(1_000)]
    monkeypatch.setattr(
        market,
        "get_historical_funding_settlement_events",
        lambda symbol, **kwargs: {"status": "success", "data": batch},
    )
    result = market.get_historical_funding_settlement_events_paginated(
        "BTCUSDT",
        start_time_ms=1_000,
        end_time_ms=5_000,
        page_size=2,
        max_events=4,
    )

    assert result["status"] == "error"
    assert result["data"] == []


def test_paginated_history_loader_rejects_invalid_limits():
    assert market.get_historical_funding_settlement_events_paginated(
        "BTCUSDT", start_time_ms=1_000, end_time_ms=5_000,
        page_size=51, max_events=100,
    )["status"] == "error"
    assert market.get_historical_funding_settlement_events_paginated(
        "BTCUSDT", start_time_ms=1_000, end_time_ms=5_000,
        page_size=50, max_events=201,
    )["status"] == "error"

def test_single_page_loader_can_report_empty_page_for_pagination(monkeypatch):
    start, funding_time, end = fixture_times()
    patch_payloads(monkeypatch, [[]])
    result = market.get_historical_funding_settlement_events(
        "BTCUSDT",
        start_time_ms=start,
        end_time_ms=end,
        allow_empty=True,
    )
    assert result["status"] == "empty"
    assert result["data"] == []

