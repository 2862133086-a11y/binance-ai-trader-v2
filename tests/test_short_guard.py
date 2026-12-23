
import pytest

from backend.risk.short_guard import check_short_permission


def make_inputs():
    return {
        "trend_direction": "bearish",
        "structure_direction": "bearish",
        "volume_status": "normal",
        "atr_ratio": 0.02,
        "is_altcoin": False,
        "has_nearby_support": False,
    }


def run_check(**overrides):
    inputs = make_inputs()
    inputs.update(overrides)
    return check_short_permission(**inputs)


def test_short_permission_approved():
    result = run_check()

    assert result["approved"] is True
    assert isinstance(result["reason"], list)


def test_short_permission_rejects_bullish_trend():
    result = run_check(trend_direction="bullish")

    assert result["approved"] is False


def test_short_permission_rejects_neutral_trend():
    result = run_check(trend_direction="neutral")

    assert result["approved"] is False


def test_short_permission_rejects_bullish_structure():
    result = run_check(structure_direction="bullish")

    assert result["approved"] is False


def test_short_permission_rejects_range_structure():
    result = run_check(structure_direction="range")

    assert result["approved"] is False


def test_short_permission_rejects_low_volume():
    result = run_check(volume_status="low")

    assert result["approved"] is False


def test_short_permission_rejects_unknown_volume():
    result = run_check(volume_status="unknown")

    assert result["approved"] is False


@pytest.mark.parametrize(
    "invalid_atr",
    [
        None,
        True,
        False,
        0,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_short_permission_rejects_invalid_atr(invalid_atr):
    result = run_check(atr_ratio=invalid_atr)

    assert result["approved"] is False


def test_short_permission_rejects_atr_above_maximum():
    result = run_check(atr_ratio=0.051)

    assert result["approved"] is False


def test_short_permission_allows_atr_at_maximum():
    result = run_check(atr_ratio=0.05)

    assert result["approved"] is True


def test_short_permission_rejects_altcoin_atr_above_limit():
    result = run_check(
        atr_ratio=0.031,
        is_altcoin=True,
    )

    assert result["approved"] is False


def test_short_permission_allows_altcoin_atr_at_limit():
    result = run_check(
        atr_ratio=0.03,
        is_altcoin=True,
    )

    assert result["approved"] is True


def test_short_permission_rejects_altcoin_atr_above_general_limit():
    result = run_check(
        atr_ratio=0.051,
        is_altcoin=True,
    )

    assert result["approved"] is False


def test_short_permission_rejects_nearby_support():
    result = run_check(has_nearby_support=True)

    assert result["approved"] is False


@pytest.mark.parametrize(
    "invalid_value",
    [None, 0, 1, "true", []],
)
def test_short_permission_rejects_invalid_altcoin_flag(invalid_value):
    result = run_check(is_altcoin=invalid_value)

    assert result["approved"] is False


@pytest.mark.parametrize(
    "invalid_value",
    [None, 0, 1, "false", []],
)
def test_short_permission_rejects_invalid_support_flag(invalid_value):
    result = run_check(has_nearby_support=invalid_value)

    assert result["approved"] is False


@pytest.mark.parametrize(
    "invalid_direction",
    [None, "", "up", "down", 123, True],
)
def test_short_permission_rejects_invalid_trend(invalid_direction):
    result = run_check(trend_direction=invalid_direction)

    assert result["approved"] is False


@pytest.mark.parametrize(
    "invalid_structure",
    [None, "", "up", "down", 123, True],
)
def test_short_permission_rejects_invalid_structure(invalid_structure):
    result = run_check(structure_direction=invalid_structure)

    assert result["approved"] is False


@pytest.mark.parametrize(
    "invalid_volume",
    [None, "", "unknown", 123, True],
)
def test_short_permission_rejects_invalid_volume(invalid_volume):
    result = run_check(volume_status=invalid_volume)

    assert result["approved"] is False


def test_short_permission_does_not_execute_orders():
    result = run_check()

    assert "order_id" not in result
    assert "executed" not in result


def test_short_permission_returns_reasons_when_rejected():
    result = run_check(
        trend_direction="bullish",
        structure_direction="range",
        volume_status="low",
        has_nearby_support=True,
    )

    assert result["approved"] is False
    assert isinstance(result["reason"], list)
    assert len(result["reason"]) >= 2


def test_short_permission_approved_result_contains_no_order():
    result = run_check()

    assert result["approved"] is True
    assert "order_id" not in result
    assert "executed" not in result
