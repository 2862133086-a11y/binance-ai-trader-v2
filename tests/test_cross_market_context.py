import math
import pytest

from backend.market_data.cross_market_context import compare_synchronized_markets


def bars(closes, start=1_800_000_000_000, interval=60_000):
    return [
        {"timestamp": start + index * interval, "close": value}
        for index, value in enumerate(closes)
    ]


def test_identical_synchronized_returns_have_correlation_one():
    crypto = bars([100, 101, 102, 103, 104, 105])
    equity = bars([50, 50.5, 51, 51.5, 52, 52.5])
    result = compare_synchronized_markets(
        crypto, equity, window=5, minimum_observations=3,
    )
    assert result["status"] == "ok"
    assert result["return_correlation"] == pytest.approx(1.0)
    assert result["research_only"] is True
    assert result["capital_flow_inference"] is False


def test_non_overlapping_sessions_are_not_forward_filled():
    crypto = bars([100, 101, 102, 103, 104, 105])
    equity = bars([50, 51, 52], start=1_800_000_000_000 + 10 * 60_000)
    result = compare_synchronized_markets(
        crypto, equity, window=5, minimum_observations=3,
    )
    assert result["status"] == "insufficient_data"
    assert result["matched_observations"] == 0


def test_rejects_out_of_order_and_nonfinite_bars():
    with pytest.raises(ValueError):
        compare_synchronized_markets(
            [{"timestamp": 2, "close": 10}, {"timestamp": 1, "close": 11}],
            bars([10, 11]),
        )
    with pytest.raises(ValueError):
        compare_synchronized_markets(
            [{"timestamp": 1, "close": math.inf}],
            bars([10, 11]),
        )


def test_constant_returns_report_insufficient_data():
    result = compare_synchronized_markets(
        bars([100, 100, 100, 100]), bars([50, 50, 50, 50]),
        window=3, minimum_observations=3,
    )
    assert result["status"] == "insufficient_data"
    assert result["regime"] == "zero_variance"
