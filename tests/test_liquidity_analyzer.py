import pytest

from backend.strategy.liquidity_analyzer import (
    analyze_liquidity,
    _extract_levels,
    _find_equal_levels,
)


def make_klines(close=100):
    return [
        {"high": 105, "low": 95, "close": close}
    ]


def test_analyze_liquidity_success():
    result = analyze_liquidity(
        make_klines(100),
        swing_highs=[105, 110, 115],
        swing_lows=[95, 90, 85],
    )

    assert result["status"] == "success"
    assert result["latest_close"] == 100
    assert result["nearest_buy_side"] == 105
    assert result["nearest_sell_side"] == 95


def test_analyze_liquidity_empty_klines():
    result = analyze_liquidity([])

    assert result["status"] == "insufficient_data"
    assert result["buy_side_liquidity"] == []
    assert result["sell_side_liquidity"] == []


def test_analyze_liquidity_invalid_klines_type():
    with pytest.raises(ValueError):
        analyze_liquidity("invalid")


def test_analyze_liquidity_invalid_latest_candle():
    with pytest.raises(ValueError):
        analyze_liquidity(["invalid"])


def test_analyze_liquidity_missing_close():
    with pytest.raises(ValueError):
        analyze_liquidity([{"high": 105, "low": 95}])


@pytest.mark.parametrize(
    "close",
    [
        0,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_analyze_liquidity_invalid_close(close):
    with pytest.raises(ValueError):
        analyze_liquidity(make_klines(close))


def test_analyze_liquidity_rejects_boolean_close():
    with pytest.raises(ValueError):
        analyze_liquidity(make_klines(True))


@pytest.mark.parametrize(
    "tolerance",
    [
        -0.01,
        0.06,
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_analyze_liquidity_invalid_tolerance(tolerance):
    with pytest.raises(ValueError):
        analyze_liquidity(make_klines(), tolerance=tolerance)


def test_analyze_liquidity_rejects_boolean_tolerance():
    with pytest.raises(ValueError):
        analyze_liquidity(make_klines(), tolerance=True)


def test_analyze_liquidity_invalid_swing_points_type():
    with pytest.raises(ValueError):
        analyze_liquidity(
            make_klines(),
            swing_highs="invalid",
        )


def test_extract_levels():
    points = [
        105,
        110,
        {"price": 115, "confirmed_at": 0},
    ]

    result = _extract_levels(points, latest_index=5)

    assert result == [105, 110, 115]


def test_extract_levels_rejects_unconfirmed_points():
    points = [
        {"price": 105, "confirmed_at": 10},
        {"price": 110, "confirmed_at": 2},
    ]

    result = _extract_levels(points, latest_index=5)

    assert result == [110]


def test_extract_levels_removes_duplicates():
    points = [105, 105, 110, 110]

    result = _extract_levels(points, latest_index=5)

    assert result == [105, 110]


def test_extract_levels_ignores_invalid_points():
    points = [
        105,
        0,
        -1,
        float("nan"),
        float("inf"),
        "invalid",
    ]

    result = _extract_levels(points, latest_index=5)

    assert result == [105]


def test_find_equal_levels():
    levels = [100, 100.1, 110, 110.1]

    result = _find_equal_levels(levels, tolerance=0.002)

    assert len(result) == 2
    assert result[0]["count"] == 2
    assert result[1]["count"] == 2


def test_find_equal_levels_no_match():
    levels = [100, 105, 110]

    result = _find_equal_levels(levels, tolerance=0.002)

    assert result == []


def test_find_equal_levels_zero_tolerance():
    levels = [100, 100, 105]

    result = _find_equal_levels(levels, tolerance=0)

    assert result[0]["levels"] == [100, 100]


def test_nearest_liquidity_missing():
    result = analyze_liquidity(
        make_klines(100),
        swing_highs=[90, 95],
        swing_lows=[105, 110],
    )

    assert result["nearest_buy_side"] is None
    assert result["nearest_sell_side"] is None


def test_liquidity_analyzer_does_not_generate_trade_signal():
    result = analyze_liquidity(
        make_klines(),
        swing_highs=[105, 110],
        swing_lows=[90, 95],
    )

    assert "decision" not in result
    assert "signal" not in result


def test_liquidity_lists_only_contain_levels_on_correct_side_of_price():
    result = analyze_liquidity(
        make_klines(100),
        swing_highs=[90, 95, 105, 110],
        swing_lows=[90, 95, 105, 110],
    )

    assert result["buy_side_liquidity"] == [105, 110]
    assert result["sell_side_liquidity"] == [90, 95]
    assert result["nearest_buy_side"] == 105
    assert result["nearest_sell_side"] == 95
