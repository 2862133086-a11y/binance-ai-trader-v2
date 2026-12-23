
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


@pytest.mark.parametrize(
    "previous_price, current_price, threshold",
    [
        (0, 100, 0.05),
        (100, 0, 0.05),
        (-100, 100, 0.05),
        (100, 100, 0),
        (100, 100, 1),
        ("invalid", 100, 0.05),
        (100, "invalid", 0.05),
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
