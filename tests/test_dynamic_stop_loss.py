
import math
import pytest

from backend.risk.dynamic_stop_loss import calculate_dynamic_stop


def test_long_stop_loss():
    result = calculate_dynamic_stop(
        direction="long",
        entry_price=100,
        atr=2,
        structure_price=95,
        atr_multiplier=1.5,
    )

    assert result["direction"] == "long"
    assert result["stop_loss"] == 92
    assert result["risk_distance"] == 8
    assert result["risk_ratio"] == 0.08


def test_short_stop_loss():
    result = calculate_dynamic_stop(
        direction="short",
        entry_price=100,
        atr=2,
        structure_price=105,
        atr_multiplier=1.5,
    )

    assert result["direction"] == "short"
    assert result["stop_loss"] == 108
    assert result["risk_distance"] == 8
    assert result["risk_ratio"] == 0.08


def test_long_stop_loss_uses_atr_multiplier():
    result = calculate_dynamic_stop(
        direction="long",
        entry_price=100,
        atr=2,
        structure_price=95,
        atr_multiplier=2,
    )

    assert result["stop_loss"] == 91


def test_short_stop_loss_uses_atr_multiplier():
    result = calculate_dynamic_stop(
        direction="short",
        entry_price=100,
        atr=2,
        structure_price=105,
        atr_multiplier=2,
    )

    assert result["stop_loss"] == 109


def test_invalid_long_structure():
    with pytest.raises(ValueError):
        calculate_dynamic_stop(
            direction="long",
            entry_price=100,
            atr=2,
            structure_price=105,
        )


def test_invalid_short_structure():
    with pytest.raises(ValueError):
        calculate_dynamic_stop(
            direction="short",
            entry_price=100,
            atr=2,
            structure_price=95,
        )


@pytest.mark.parametrize(
    "direction",
    [
        "LONG",
        "SHORT",
        "buy",
        "sell",
        "",
        None,
    ],
)
def test_invalid_direction(direction):
    with pytest.raises(ValueError):
        calculate_dynamic_stop(
            direction=direction,
            entry_price=100,
            atr=2,
            structure_price=95,
        )


@pytest.mark.parametrize(
    "entry,atr,structure,multiplier",
    [
        (0, 2, 95, 1.5),
        (-1, 2, 95, 1.5),
        (100, 0, 95, 1.5),
        (100, -1, 95, 1.5),
        (100, 2, 0, 1.5),
        (100, 2, -1, 1.5),
        (100, 2, 95, 0),
        (100, 2, 95, -1),
    ],
)
def test_rejects_non_positive_values(
    entry,
    atr,
    structure,
    multiplier,
):
    with pytest.raises(ValueError):
        calculate_dynamic_stop(
            direction="long",
            entry_price=entry,
            atr=atr,
            structure_price=structure,
            atr_multiplier=multiplier,
        )


@pytest.mark.parametrize(
    "entry,atr,structure,multiplier",
    [
        (True, 2, 95, 1.5),
        (100, True, 95, 1.5),
        (100, 2, True, 1.5),
        (100, 2, 95, True),
    ],
)
def test_rejects_boolean_values(
    entry,
    atr,
    structure,
    multiplier,
):
    with pytest.raises((TypeError, ValueError)):
        calculate_dynamic_stop(
            direction="long",
            entry_price=entry,
            atr=atr,
            structure_price=structure,
            atr_multiplier=multiplier,
        )


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
@pytest.mark.parametrize(
    "field",
    [
        "entry_price",
        "atr",
        "structure_price",
        "atr_multiplier",
    ],
)
def test_rejects_non_finite_values(value, field):
    kwargs = {
        "direction": "long",
        "entry_price": 100,
        "atr": 2,
        "structure_price": 95,
        "atr_multiplier": 1.5,
    }

    kwargs[field] = value

    with pytest.raises((TypeError, ValueError)):
        calculate_dynamic_stop(**kwargs)


@pytest.mark.parametrize(
    "field",
    [
        "entry_price",
        "atr",
        "structure_price",
        "atr_multiplier",
    ],
)
def test_rejects_extremely_large_integer(field):
    kwargs = {
        "direction": "long",
        "entry_price": 100,
        "atr": 2,
        "structure_price": 95,
        "atr_multiplier": 1.5,
    }

    kwargs[field] = pytest.param(
        10**10000,
        id="extremely_large_integer",
    ).values[0]

    with pytest.raises((TypeError, ValueError, OverflowError)):
        calculate_dynamic_stop(**kwargs)


def test_long_stop_loss_must_remain_positive():
    with pytest.raises(ValueError):
        calculate_dynamic_stop(
            direction="long",
            entry_price=10,
            atr=10,
            structure_price=5,
            atr_multiplier=1,
        )


def test_result_values_are_finite():
    result = calculate_dynamic_stop(
        direction="short",
        entry_price=100,
        atr=2,
        structure_price=105,
    )

    assert math.isfinite(result["stop_loss"])
    assert math.isfinite(result["risk_distance"])
    assert math.isfinite(result["risk_ratio"])


def test_result_contains_expected_fields():
    result = calculate_dynamic_stop(
        direction="long",
        entry_price=100,
        atr=2,
        structure_price=95,
    )

    assert set(result.keys()) == {
        "direction",
        "entry_price",
        "stop_loss",
        "risk_distance",
        "risk_ratio",
        "atr_multiplier",
    }
