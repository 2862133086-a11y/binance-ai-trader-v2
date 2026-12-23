import pytest

from backend.strategy.decision_engine import make_decision


def make_inputs():
    trend = {"direction": "bullish"}

    atr = {"atr_ratio": 0.01}

    structure = {"direction": "bullish"}

    liquidity = {
        "status": "success",
        "latest_close": 100,
        "buy_side_liquidity": [105, 110],
        "sell_side_liquidity": [95, 90],
        "nearest_buy_side": 105,
        "nearest_sell_side": 95,
    }

    volume = {"status": "normal"}

    return trend, atr, structure, liquidity, volume


def test_make_decision_long():
    result = make_decision(*make_inputs())

    assert result["decision"] == "LONG"
    assert result["current_price"] == 100
    assert result["liquidity_target"] == 105


def test_make_decision_short():
    trend, atr, structure, liquidity, volume = make_inputs()

    trend["direction"] = "bearish"
    structure["direction"] = "bearish"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "SHORT"
    assert result["liquidity_target"] == 95
    assert any("做空专项风险审核" in reason for reason in result["reasons"])


def test_make_decision_hold_when_trend_neutral():
    trend, atr, structure, liquidity, volume = make_inputs()

    trend["direction"] = "neutral"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_structure_conflicts():
    trend, atr, structure, liquidity, volume = make_inputs()

    structure["direction"] = "bearish"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_atr_too_high():
    trend, atr, structure, liquidity, volume = make_inputs()

    atr["atr_ratio"] = 0.06

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


@pytest.mark.parametrize(
    "invalid_atr",
    [
        None,
        True,
        False,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_make_decision_invalid_atr(invalid_atr):
    trend, atr, structure, liquidity, volume = make_inputs()

    atr["atr_ratio"] = invalid_atr

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_atr_zero():
    trend, atr, structure, liquidity, volume = make_inputs()

    atr["atr_ratio"] = 0

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_volume_low():
    trend, atr, structure, liquidity, volume = make_inputs()

    volume["status"] = "low"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_volume_unknown():
    trend, atr, structure, liquidity, volume = make_inputs()

    volume["status"] = "unknown"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_liquidity_failed():
    trend, atr, structure, liquidity, volume = make_inputs()

    liquidity["status"] = "insufficient_data"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_price_invalid():
    trend, atr, structure, liquidity, volume = make_inputs()

    liquidity["latest_close"] = True

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_liquidity_lists_invalid():
    trend, atr, structure, liquidity, volume = make_inputs()

    liquidity["buy_side_liquidity"] = "invalid"

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_liquidity_level_invalid():
    trend, atr, structure, liquidity, volume = make_inputs()

    liquidity["buy_side_liquidity"] = [105, True]

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_buy_liquidity_too_close():
    trend, atr, structure, liquidity, volume = make_inputs()

    liquidity["nearest_buy_side"] = 100.2

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_sell_liquidity_too_close():
    trend, atr, structure, liquidity, volume = make_inputs()

    trend["direction"] = "bearish"
    structure["direction"] = "bearish"
    liquidity["nearest_sell_side"] = 99.8

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_buy_liquidity_missing():
    trend, atr, structure, liquidity, volume = make_inputs()

    liquidity["nearest_buy_side"] = None

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


def test_make_decision_hold_when_sell_liquidity_missing():
    trend, atr, structure, liquidity, volume = make_inputs()

    trend["direction"] = "bearish"
    structure["direction"] = "bearish"
    liquidity["nearest_sell_side"] = None

    result = make_decision(
        trend, atr, structure, liquidity, volume
    )

    assert result["decision"] == "HOLD"


@pytest.mark.parametrize(
    "invalid_input",
    [None, [], "invalid", 123],
)
def test_make_decision_invalid_input(invalid_input):
    result = make_decision(
        invalid_input,
        *make_inputs()[1:],
    )

    assert result["decision"] == "HOLD"


def test_make_decision_does_not_execute_orders():
    result = make_decision(*make_inputs())

    assert "order_id" not in result
    assert "executed" not in result
