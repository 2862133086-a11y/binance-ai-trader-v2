from urllib.parse import parse_qs, urlparse

import pytest

from backend.market_data.binance_agg_trade_history import fetch_agg_trade_history


def event(trade_id, *, symbol="BTCUSDT", timestamp=1000):
    return {
        "a": trade_id, "s": symbol, "p": "100.0", "q": "0.1",
        "T": timestamp, "m": True,
    }


def test_fetches_bounded_public_pages_and_returns_resume_cursor():
    calls = []

    def request(url, **kwargs):
        calls.append((url, kwargs))
        from_id = parse_qs(urlparse(url).query).get("fromId", [None])[0]
        if from_id is None:
            return [event(10), event(11)]
        return [event(12)]

    result = fetch_agg_trade_history(
        "btcusdt", limit=2, max_pages=2, request=request,
    )
    assert result["status"] == "success"
    assert result["count"] == 3
    assert result["next_from_id"] == 13
    assert result["complete"] is True
    assert len(calls) == 2
    assert all(call[1]["weight"] == 20 for call in calls)


def test_fetch_preserves_cross_page_trade_id_gap_as_coverage_metadata():
    def request(url, **kwargs):
        from_id = parse_qs(urlparse(url).query).get("fromId", [None])[0]
        return [event(10), event(11)] if from_id is None else [event(13)]

    result = fetch_agg_trade_history(limit=2, max_pages=2, request=request)
    assert result["count"] == 3
    assert result["id_gap_count"] == 1
    assert result["id_sequence_contiguous"] is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0}, {"limit": 1001}, {"max_pages": 0},
        {"max_pages": 21}, {"from_id": True},
    ],
)
def test_fetch_rejects_unbounded_or_invalid_parameters(kwargs):
    with pytest.raises(ValueError):
        fetch_agg_trade_history(request=lambda *a, **k: [], **kwargs)


def test_empty_history_is_explicit_not_successful_data():
    result = fetch_agg_trade_history(request=lambda *a, **k: [])
    assert result["status"] == "empty"
    assert result["events"] == []
