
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


def run_decision(inputs):
    return make_decision(*inputs)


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
    assert any(
        "做空专项风险审核" in reason
        for reason in result["reasons"]
    )


def test_make_decision_hold_when_trend_neutral():
    inputs = make_inputs()
    inputs[0]["direction"] = "neutral"

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_structure_conflicts():
    inputs = make_inputs()
    inputs[2]["direction"] = "bearish"

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_atr_too_high():
    inputs = make_inputs()
    inputs[1]["atr_ratio"] = 0.06

    assert run_decision(inputs)["decision"] == "HOLD"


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
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_make_decision_invalid_atr(invalid_atr):
    inputs = make_inputs()
    inputs[1]["atr_ratio"] = invalid_atr

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_atr_zero():
    inputs = make_inputs()
    inputs[1]["atr_ratio"] = 0

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_volume_low():
    inputs = make_inputs()
    inputs[4]["status"] = "low"

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_volume_unknown():
    inputs = make_inputs()
    inputs[4]["status"] = "unknown"

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_liquidity_failed():
    inputs = make_inputs()
    inputs[3]["status"] = "insufficient_data"

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_price_invalid():
    inputs = make_inputs()
    inputs[3]["latest_close"] = True

    assert run_decision(inputs)["decision"] == "HOLD"


@pytest.mark.parametrize(
    "invalid_price",
    [
        None,
        0,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_price"),
    ],
)
def test_make_decision_hold_when_price_is_invalid(invalid_price):
    inputs = make_inputs()
    inputs[3]["latest_close"] = invalid_price

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_liquidity_lists_invalid():
    inputs = make_inputs()
    inputs[3]["buy_side_liquidity"] = "invalid"

    assert run_decision(inputs)["decision"] == "HOLD"


@pytest.mark.parametrize(
    "field",
    ["buy_side_liquidity", "sell_side_liquidity"],
)
def test_make_decision_hold_when_liquidity_list_empty(field):
    inputs = make_inputs()
    inputs[3][field] = []

    assert run_decision(inputs)["decision"] == "HOLD"


@pytest.mark.parametrize(
    "invalid_level",
    [
        None,
        True,
        False,
        0,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_level"),
    ],
)
def test_make_decision_hold_when_buy_liquidity_level_invalid(
    invalid_level,
):
    inputs = make_inputs()
    inputs[3]["buy_side_liquidity"] = [105, invalid_level]

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_sell_liquidity_level_invalid():
    inputs = make_inputs()
    inputs[3]["sell_side_liquidity"] = [95, True]

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_buy_liquidity_too_close():
    inputs = make_inputs()
    inputs[3]["buy_side_liquidity"] = [100.2, 105, 110]
    inputs[3]["nearest_buy_side"] = 100.2

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_sell_liquidity_too_close():
    inputs = make_inputs()
    inputs[0]["direction"] = "bearish"
    inputs[2]["direction"] = "bearish"
    inputs[3]["sell_side_liquidity"] = [99.8, 95, 90]
    inputs[3]["nearest_sell_side"] = 99.8

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_buy_liquidity_missing():
    inputs = make_inputs()
    inputs[3]["nearest_buy_side"] = None

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_sell_liquidity_missing():
    inputs = make_inputs()
    inputs[0]["direction"] = "bearish"
    inputs[2]["direction"] = "bearish"
    inputs[3]["nearest_sell_side"] = None

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_nearest_buy_not_in_list():
    inputs = make_inputs()
    inputs[3]["nearest_buy_side"] = 106

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_nearest_sell_not_in_list():
    inputs = make_inputs()
    inputs[3]["nearest_sell_side"] = 94

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_buy_level_wrong_direction():
    inputs = make_inputs()
    inputs[3]["buy_side_liquidity"] = [95, 105]

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_hold_when_sell_level_wrong_direction():
    inputs = make_inputs()
    inputs[3]["sell_side_liquidity"] = [105, 95]

    assert run_decision(inputs)["decision"] == "HOLD"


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


@pytest.mark.parametrize(
    "field",
    [
        "trend",
        "atr",
        "structure",
        "liquidity",
        "volume",
    ],
)
def test_make_decision_hold_when_any_input_is_not_dict(field):
    inputs = list(make_inputs())

    positions = {
        "trend": 0,
        "atr": 1,
        "structure": 2,
        "liquidity": 3,
        "volume": 4,
    }

    inputs[positions[field]] = None

    assert run_decision(inputs)["decision"] == "HOLD"


def test_make_decision_does_not_execute_orders():
    result = make_decision(*make_inputs())

    assert "order_id" not in result
    assert "executed" not in result


def test_make_decision_extreme_small_price_returns_hold():
    inputs = make_inputs()
    inputs[3]["latest_close"] = 5e-324
    inputs[3]["buy_side_liquidity"] = [1e-323, 2e-323]
    inputs[3]["sell_side_liquidity"] = [5e-324]

    result = run_decision(inputs)

    assert result["decision"] == "HOLD"


def test_make_decision_rejects_non_nearest_buy_target():
    inputs = make_inputs()
    inputs[3]["nearest_buy_side"] = 110

    result = run_decision(inputs)

    assert result["decision"] == "HOLD"
    assert "最近" in result["reasons"][0]


def test_make_decision_rejects_non_nearest_sell_target():
    inputs = make_inputs()
    inputs[0]["direction"] = "bearish"
    inputs[2]["direction"] = "bearish"
    inputs[3]["nearest_sell_side"] = 90

    result = run_decision(inputs)

    assert result["decision"] == "HOLD"
    assert "最近" in result["reasons"][0]


def test_chart_pattern_evidence_cannot_change_core_decision():
    inputs = make_inputs()
    baseline = make_decision(*inputs)
    advisory = make_decision(
        *inputs,
        pattern_evidence={
            "pattern": "bear_flag",
            "status": "confirmed",
            "direction": "bearish",
            "signal": "bearish_breakout",
            "reason": "deliberately conflicting pattern evidence",
            "executable_signal": True,
        },
    )
    assert advisory["decision"] == baseline["decision"] == "LONG"
    assert advisory["reasons"] == baseline["reasons"]
    assert advisory["pattern_context"]["role"] == "advisory_only"
    assert advisory["pattern_context"]["used_for_direction"] is False
    assert advisory["pattern_context"]["used_for_order_authority"] is False
    assert advisory["pattern_context"]["candidates"][0]["pattern"] == "bear_flag"
    assert "executable_signal" not in advisory["pattern_context"]["candidates"][0]


def test_chart_pattern_evidence_cannot_override_hold_or_risk_checks():
    inputs = make_inputs()
    inputs[1]["atr_ratio"] = 0.06
    result = make_decision(
        *inputs,
        pattern_evidence={
            "pattern": "bull_flag",
            "status": "confirmed",
            "direction": "bullish",
            "signal": "bullish_breakout",
        },
    )
    assert result["decision"] == "HOLD"
    assert result["reasons"] == make_decision(*inputs)["reasons"]


def test_invalid_or_excessive_pattern_evidence_is_non_blocking():
    inputs = make_inputs()
    baseline = make_decision(*inputs)
    invalid = make_decision(*inputs, pattern_evidence="not-an-evidence-object")
    excessive = make_decision(*inputs, pattern_evidence=[{}] * 9)
    assert invalid["decision"] == baseline["decision"]
    assert excessive["decision"] == baseline["decision"]
    assert invalid["pattern_context"]["candidates"] == []
    assert excessive["pattern_context"]["candidates"] == []
