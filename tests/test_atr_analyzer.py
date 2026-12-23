
import pytest

from backend.strategy.atr_analyzer import (
    calculate_atr,
    calculate_atr_ratio,
    analyze_atr,
)


def make_klines(count=20):
    """生成测试用K线。"""
    return [
        {
            "high": 102 + i,
            "low": 98 + i,
            "close": 100 + i,
        }
        for i in range(count)
    ]


def test_calculate_atr_returns_positive_number():
    result = calculate_atr(make_klines(), period=14)

    assert isinstance(result, float)
    assert result > 0


def test_calculate_atr_uses_wilder_smoothing():
    klines = [
        {"high": 12, "low": 8, "close": 10},
        {"high": 13, "low": 9, "close": 11},
        {"high": 14, "low": 10, "close": 12},
        {"high": 15, "low": 11, "close": 13},
    ]

    result = calculate_atr(klines, period=2)

    assert result == 4.0


def test_calculate_atr_insufficient_data():
    assert calculate_atr(make_klines(14), period=14) is None


def test_calculate_atr_invalid_klines_type():
    with pytest.raises(ValueError):
        calculate_atr("invalid", period=14)


@pytest.mark.parametrize("period", [0, -1, 2.5, True])
def test_calculate_atr_invalid_period(period):
    with pytest.raises(ValueError):
        calculate_atr(make_klines(), period=period)


def test_calculate_atr_invalid_candle():
    klines = make_klines()
    klines[5] = "invalid"

    with pytest.raises(ValueError):
        calculate_atr(klines, period=14)


def test_calculate_atr_missing_price():
    klines = make_klines()
    del klines[5]["high"]

    with pytest.raises(ValueError):
        calculate_atr(klines, period=14)


@pytest.mark.parametrize(
    "invalid_price",
    [0, -1, float("nan"), float("inf"), float("-inf")],
)
def test_calculate_atr_invalid_prices(invalid_price):
    klines = make_klines()
    klines[5]["high"] = invalid_price

    with pytest.raises(ValueError):
        calculate_atr(klines, period=14)


def test_calculate_atr_high_lower_than_low():
    klines = make_klines()
    klines[5]["high"] = 90
    klines[5]["low"] = 100

    with pytest.raises(ValueError):
        calculate_atr(klines, period=14)


def test_calculate_atr_ratio():
    result = calculate_atr_ratio(2, 100)

    assert result == 0.02


def test_calculate_atr_ratio_invalid_atr():
    with pytest.raises(ValueError):
        calculate_atr_ratio(-1, 100)


def test_calculate_atr_ratio_invalid_price():
    with pytest.raises(ValueError):
        calculate_atr_ratio(2, 0)


def test_calculate_atr_ratio_rejects_boolean():
    with pytest.raises(ValueError):
        calculate_atr_ratio(True, 100)


def test_analyze_atr_success():
    result = analyze_atr(make_klines(), period=14)

    assert result["status"] == "success"
    assert result["atr"] > 0
    assert result["atr_ratio"] > 0
    assert result["current_price"] > 0
    assert result["period"] == 14


def test_analyze_atr_insufficient_data():
    result = analyze_atr(make_klines(10), period=14)

    assert result["status"] == "insufficient_data"
    assert result["atr"] is None
    assert result["atr_ratio"] is None


def test_analyze_atr_invalid_period():
    with pytest.raises(ValueError):
        analyze_atr(make_klines(), period=0)
