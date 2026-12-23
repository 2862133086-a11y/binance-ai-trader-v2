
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

    assert result["stop_loss"] == 92
    assert result["risk_distance"] == 8


def test_short_stop_loss():
    result = calculate_dynamic_stop(
        direction="short",
        entry_price=100,
        atr=2,
        structure_price=105,
        atr_multiplier=1.5,
    )

    assert result["stop_loss"] == 108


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
