import pytest

from backend.strategy.volume_analyzer import analyze_volume


def make_klines(volumes, closes=None):
    if closes is None:
        closes = [100] * len(volumes)

    return [
        {
            "volume": volume,
            "close": close,
        }
        for volume, close in zip(volumes, closes)
    ]


def test_analyze_volume_high():
    klines = make_klines([100] * 20 + [250])

    result = analyze_volume(klines)

    assert result["status"] == "high"
    assert result["volume_ratio"] == 2.5


def test_analyze_volume_above_average():
    klines = make_klines([100] * 20 + [150])

    result = analyze_volume(klines)

    assert result["status"] == "above_average"


def test_analyze_volume_normal():
    klines = make_klines([100] * 20 + [100])

    result = analyze_volume(klines)

    assert result["status"] == "normal"


def test_analyze_volume_low():
    klines = make_klines([100] * 20 + [40])

    result = analyze_volume(klines)

    assert result["status"] == "low"


def test_analyze_volume_insufficient_data():
    result = analyze_volume(make_klines([100] * 20))

    assert result["status"] == "insufficient_data"


def test_analyze_volume_zero_average():
    klines = make_klines([0] * 20 + [100])

    result = analyze_volume(klines)

    assert result["status"] == "unknown"
    assert result["volume_ratio"] is None


def test_analyze_volume_uses_previous_volumes_only():
    klines = make_klines([100] * 20 + [1000])

    result = analyze_volume(klines)

    assert result["average_volume"] == 100
    assert result["volume_ratio"] == 10


def test_analyze_volume_bullish_confirmation():
    closes = [100] * 20 + [110]
    volumes = [100] * 20 + [250]

    result = analyze_volume(make_klines(volumes, closes))

    assert result["price_direction"] == "up"
    assert result["volume_signal"] == "bullish_confirmation"


def test_analyze_volume_bearish_confirmation():
    closes = [100] * 20 + [90]
    volumes = [100] * 20 + [250]

    result = analyze_volume(make_klines(volumes, closes))

    assert result["price_direction"] == "down"
    assert result["volume_signal"] == "bearish_confirmation"


def test_analyze_volume_flat_price():
    result = analyze_volume(
        make_klines([100] * 20 + [250])
    )

    assert result["price_direction"] == "flat"
    assert result["volume_signal"] == "neutral"


def test_analyze_volume_weak_confirmation():
    closes = [100] * 20 + [110]
    volumes = [100] * 20 + [40]

    result = analyze_volume(make_klines(volumes, closes))

    assert result["volume_signal"] == "weak_confirmation"


def test_analyze_volume_invalid_klines():
    with pytest.raises(ValueError):
        analyze_volume("invalid")


@pytest.mark.parametrize(
    "period",
    [0, -1, 2.5, True],
)
def test_analyze_volume_invalid_period(period):
    with pytest.raises(ValueError):
        analyze_volume(make_klines([100] * 21), period=period)


def test_analyze_volume_invalid_candle():
    klines = make_klines([100] * 21)
    klines[5] = "invalid"

    with pytest.raises(ValueError):
        analyze_volume(klines)


def test_analyze_volume_missing_volume():
    klines = make_klines([100] * 21)
    del klines[5]["volume"]

    with pytest.raises(ValueError):
        analyze_volume(klines)


def test_analyze_volume_missing_close():
    klines = make_klines([100] * 21)
    del klines[5]["close"]

    with pytest.raises(ValueError):
        analyze_volume(klines)


@pytest.mark.parametrize(
    "invalid_volume",
    [-1, float("nan"), float("inf"), float("-inf")],
)
def test_analyze_volume_invalid_volume(invalid_volume):
    volumes = [100] * 21
    volumes[-1] = invalid_volume

    with pytest.raises(ValueError):
        analyze_volume(make_klines(volumes))


@pytest.mark.parametrize(
    "invalid_close",
    [0, -1, float("nan"), float("inf"), float("-inf")],
)
def test_analyze_volume_invalid_close(invalid_close):
    closes = [100] * 21
    closes[-1] = invalid_close

    with pytest.raises(ValueError):
        analyze_volume(make_klines([100] * 21, closes))


def test_analyze_volume_rejects_boolean_volume():
    volumes = [100] * 21
    volumes[-1] = True

    with pytest.raises(ValueError):
        analyze_volume(make_klines(volumes))


def test_analyze_volume_rejects_boolean_close():
    closes = [100] * 21
    closes[-1] = True

    with pytest.raises(ValueError):
        analyze_volume(make_klines([100] * 21, closes))
