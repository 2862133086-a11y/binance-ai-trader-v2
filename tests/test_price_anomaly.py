
import pytest

from backend.market_data.price_anomaly import is_price_jump


def test_normal_price_change():
    assert is_price_jump(100, 103, 0.05) is False


def test_large_price_increase():
    assert is_price_jump(100, 110, 0.05) is True


def test_large_price_decrease():
    assert is_price_jump(100, 90, 0.05) is True


def test_change_equal_to_threshold():
    assert is_price_jump(100, 105, 0.05) is False


def test_numeric_strings_are_supported():
    assert is_price_jump("100", "110", "0.05") is True


@pytest.mark.parametrize(
    "previous_price, current_price, threshold",
    [
        (0, 100, 0.05),
        (100, 0, 0.05),
        (-100, 100, 0.05),
        (100, -100, 0.05),
        (100, 100, 0),
        (100, 100, 1),
        (100, 100, -0.05),
        ("invalid", 100, 0.05),
        (100, "invalid", 0.05),
        (100, 100, "invalid"),
        ("", 100, 0.05),
        (100, "", 0.05),
        (100, 100, ""),
        (True, 100, 0.05),
        (100, False, 0.05),
        (100, 100, True),
        (float("nan"), 100, 0.05),
        (100, float("nan"), 0.05),
        (100, 100, float("nan")),
        (float("inf"), 100, 0.05),
        (100, float("-inf"), 0.05),
        (100, 100, float("inf")),
    ],
)
def test_invalid_inputs_are_rejected(
    previous_price,
    current_price,
    threshold,
):
    with pytest.raises(ValueError):
        is_price_jump(
            previous_price,
            current_price,
            threshold,
        )


def test_unsupported_input_types_are_rejected():
    invalid_values = [
        None,
        [],
        {},
        object(),
    ]

    for value in invalid_values:
        with pytest.raises(ValueError):
            is_price_jump(value, 100, 0.05)
