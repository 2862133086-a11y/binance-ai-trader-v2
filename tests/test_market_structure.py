import pytest

from backend.strategy.market_structure import (
    find_swing_points,
    analyze_market_structure,
)


def make_klines(highs, lows):
    return [
        {
            "high": high,
            "low": low,
            "close": (high + low) / 2,
        }
        for high, low in zip(highs, lows)
    ]


def test_find_swing_points_returns_confirmed_at():
    highs = [10, 12, 15, 12, 11, 10]
    lows = [8, 9, 10, 9, 8, 7]

    result = find_swing_points(
        make_klines(highs, lows),
        left=1,
        right=1,
    )

    assert result["swing_highs"][0]["index"] == 2
    assert result["swing_highs"][0]["confirmed_at"] == 3


def test_find_swing_points_detects_swing_low():
    highs = [15, 13, 12, 13, 15]
    lows = [12, 10, 8, 10, 12]

    result = find_swing_points(
        make_klines(highs, lows),
        left=1,
        right=1,
    )

    assert result["swing_lows"][0]["index"] == 2
    assert result["swing_lows"][0]["confirmed_at"] == 3


def test_find_swing_points_invalid_klines():
    with pytest.raises(ValueError):
        find_swing_points("invalid")


@pytest.mark.parametrize(
    "left,right",
    [
        (0, 2),
        (2, 0),
        (-1, 2),
        (2, -1),
        (True, 2),
        (2, True),
        (1.5, 2),
    ],
)
def test_find_swing_points_invalid_period(left, right):
    with pytest.raises(ValueError):
        find_swing_points([], left, right)


def test_find_swing_points_invalid_candle():
    with pytest.raises(ValueError):
        find_swing_points([{"high": 10, "low": 8}, "invalid"])


@pytest.mark.parametrize(
    "invalid_price",
    [
        0,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_find_swing_points_invalid_price(invalid_price):
    klines = make_klines([10, 12, 11], [8, 9, 7])
    klines[1]["high"] = invalid_price

    with pytest.raises(ValueError):
        find_swing_points(klines, left=1, right=1)


def test_find_swing_points_rejects_boolean_price():
    klines = make_klines([10, 12, 11], [8, 9, 7])
    klines[1]["high"] = True

    with pytest.raises(ValueError):
        find_swing_points(klines, left=1, right=1)


def test_find_swing_points_high_lower_than_low():
    klines = make_klines([10, 12, 11], [8, 9, 7])
    klines[1]["low"] = 13

    with pytest.raises(ValueError):
        find_swing_points(klines, left=1, right=1)


def test_analyze_market_structure_insufficient_data():
    klines = make_klines(
        [10, 11, 10, 11],
        [8, 9, 8, 9],
    )

    result = analyze_market_structure(
        klines,
        left=1,
        right=1,
    )

    assert result["direction"] == "neutral"
    assert result["structure"] == "unknown"
    assert result["signal"] == "hold"


def test_analyze_market_structure_returns_swing_points():
    klines = make_klines(
        [10, 15, 11, 16, 12, 17, 13],
        [8, 9, 7, 10, 8, 11, 9],
    )

    result = analyze_market_structure(
        klines,
        left=1,
        right=1,
    )

    assert "swing_highs" in result
    assert "swing_lows" in result
    assert result["signal"] in ["long", "short", "hold"]


def test_analyze_market_structure_rejects_invalid_klines():
    with pytest.raises(ValueError):
        analyze_market_structure("invalid")
