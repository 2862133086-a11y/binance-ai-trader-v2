
import pytest

from backend.strategy.trend_analyzer import analyze_trend


def test_bullish_trend():
    prices = [100 + i for i in range(50)]

    result = analyze_trend(prices)

    assert result["direction"] == "bullish"
    assert result["trend"] == "uptrend"
    assert result["signal"] == "long"


def test_bearish_trend():
    prices = [150 - i for i in range(50)]

    result = analyze_trend(prices)

    assert result["direction"] == "bearish"
    assert result["trend"] == "downtrend"
    assert result["signal"] == "short"


def test_neutral_trend():
    prices = [100] * 50

    result = analyze_trend(prices)

    assert result["direction"] == "neutral"
    assert result["trend"] == "sideways"
    assert result["signal"] == "hold"


def test_insufficient_data():
    prices = [100] * 49

    result = analyze_trend(prices)

    assert result["direction"] == "neutral"
    assert result["trend"] == "unknown"
    assert result["signal"] == "hold"


def test_prices_must_be_list():
    with pytest.raises(ValueError):
        analyze_trend((100, 101, 102))


def test_invalid_short_period():
    with pytest.raises(ValueError):
        analyze_trend([100] * 50, short_period=0)


def test_invalid_long_period():
    with pytest.raises(ValueError):
        analyze_trend([100] * 50, short_period=20, long_period=20)


def test_period_must_be_integer():
    with pytest.raises(ValueError):
        analyze_trend([100] * 50, short_period=2.5)


@pytest.mark.parametrize("invalid_price", [0, -1, float("nan"), float("inf"), float("-inf")])
def test_invalid_prices(invalid_price):
    prices = [100] * 50
    prices[-1] = invalid_price

    with pytest.raises(ValueError):
        analyze_trend(prices)


def test_boolean_price_must_be_rejected():
    prices = [100] * 50
    prices[-1] = True

    with pytest.raises(ValueError):
        analyze_trend(prices)
