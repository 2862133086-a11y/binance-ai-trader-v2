import math
import pytest

from backend.risk.position_sizer import calculate_position_size


def test_normal_position_size():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        direction="long",
    )

    assert result["quantity"] == 0.2
    assert result["position_value"] == 20
    assert result["risk_amount"] == 1
    assert result["risk_percent"] == 0.005


def test_altcoin_position_limit():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        is_altcoin=True,
        direction="long",
    )

    assert result["position_value"] <= 10
    assert result["risk_amount"] <= 0.5
    assert result["is_altcoin"] is True


def test_altcoin_risk_is_capped_at_0_25_percent():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=200,
        is_altcoin=True,
        direction="short",
    )

    assert result["risk_amount"] <= 0.5
    assert result["risk_percent"] <= 0.0025


def test_quantity_is_truncated_down_to_eight_decimal_places():
    result = calculate_position_size(
        account_balance=200,
        entry_price=1,
        stop_loss=0.333333333,
        direction="long",
    )

    assert result["quantity"] == 1.49999999
    assert result["quantity"] <= 1.5
    assert result["risk_amount"] <= 1


def test_short_position_size():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=105,
        direction="short",
    )

    assert result["quantity"] == 0.2


def test_invalid_stop_loss():
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=105,
            direction="long",
        )


def test_short_invalid_stop_loss():
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            direction="short",
        )


def test_stop_loss_equal_entry_is_rejected():
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=100,
            direction="long",
        )


def test_normal_position_limit():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=99,
        direction="long",
    )

    assert result["position_value"] <= 40


def test_altcoin_position_limit_is_stricter():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=99,
        is_altcoin=True,
        direction="long",
    )

    assert result["position_value"] <= 10


@pytest.mark.parametrize(
    "direction",
    ["LONG", "SHORT", "buy", "sell", ""],
)
def test_invalid_direction(direction):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            direction=direction,
        )


@pytest.mark.parametrize(
    "balance,entry,stop",
    [
        (0, 100, 95),
        (-1, 100, 95),
        (200, 0, 95),
        (200, -1, 95),
        (200, 100, 0),
        (200, 100, -1),
        (200, 100, 100),
    ],
)
def test_rejects_non_positive_inputs(balance, entry, stop):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=balance,
            entry_price=entry,
            stop_loss=stop,
        )


@pytest.mark.parametrize(
    "field",
    [
        "account_balance",
        "entry_price",
        "stop_loss",
        "risk_percent",
        "max_position_percent",
        "altcoin_position_limit",
    ],
)
def test_rejects_boolean_numeric_inputs(field):
    kwargs = {
        "account_balance": 200,
        "entry_price": 100,
        "stop_loss": 95,
        "risk_percent": 0.005,
        "max_position_percent": 0.20,
        "altcoin_position_limit": 0.05,
    }

    kwargs[field] = True

    with pytest.raises((TypeError, ValueError)):
        calculate_position_size(**kwargs)


@pytest.mark.parametrize(
    "field",
    [
        "account_balance",
        "entry_price",
        "stop_loss",
        "risk_percent",
        "max_position_percent",
        "altcoin_position_limit",
    ],
)
@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_rejects_non_finite_values(field, value):
    kwargs = {
        "account_balance": 200,
        "entry_price": 100,
        "stop_loss": 95,
        "risk_percent": 0.005,
        "max_position_percent": 0.20,
        "altcoin_position_limit": 0.05,
    }

    kwargs[field] = value

    with pytest.raises((TypeError, ValueError)):
        calculate_position_size(**kwargs)


@pytest.mark.parametrize(
    "field",
    [
        "account_balance",
        "entry_price",
        "stop_loss",
        "risk_percent",
        "max_position_percent",
        "altcoin_position_limit",
    ],
)
def test_rejects_extremely_large_integer(field):
    kwargs = {
        "account_balance": 200,
        "entry_price": 100,
        "stop_loss": 95,
        "risk_percent": 0.005,
        "max_position_percent": 0.20,
        "altcoin_position_limit": 0.05,
    }

    kwargs[field] = 10**10000

    with pytest.raises((TypeError, ValueError)):
        calculate_position_size(**kwargs)


@pytest.mark.parametrize(
    "risk_percent",
    [0, -0.001, 0.006],
)
def test_rejects_invalid_risk_percent(risk_percent):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            risk_percent=risk_percent,
        )


@pytest.mark.parametrize(
    "max_position_percent",
    [0, -0.1, 0.21],
)
def test_rejects_invalid_position_percent(max_position_percent):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            max_position_percent=max_position_percent,
        )


@pytest.mark.parametrize(
    "altcoin_position_limit",
    [0, -0.01, 0.06],
)
def test_rejects_invalid_altcoin_limit(altcoin_position_limit):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            is_altcoin=True,
            altcoin_position_limit=altcoin_position_limit,
        )


@pytest.mark.parametrize(
    "is_altcoin",
    [1, 0, "true", None],
)
def test_rejects_invalid_altcoin_flag(is_altcoin):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            is_altcoin=is_altcoin,
        )


def test_direction_can_be_omitted_for_compatibility():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
    )

    assert result["quantity"] > 0


def test_result_values_are_finite():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        direction="long",
    )

    for key in (
        "quantity",
        "position_value",
        "risk_amount",
        "risk_percent",
        "stop_distance",
    ):
        assert math.isfinite(result[key])


def test_result_contains_expected_fields():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
    )

    assert set(result.keys()) == {
        "quantity",
        "position_value",
        "risk_amount",
        "risk_percent",
        "stop_distance",
        "is_altcoin",
    }

@pytest.mark.parametrize("direction,stop_loss", [("long", 95), ("short", 105)])
def test_fee_and_slippage_reduce_position_size(direction, stop_loss):
    base = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=stop_loss,
        direction=direction,
    )
    with_costs = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=stop_loss,
        direction=direction,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )

    assert with_costs["quantity"] < base["quantity"]
    assert with_costs["risk_amount"] <= 1
    assert with_costs["position_value"] <= 40


def test_altcoin_cost_adjusted_risk_stays_within_quarter_percent():
    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        direction="long",
        is_altcoin=True,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )

    assert result["risk_amount"] <= 0.5
    assert result["risk_percent"] <= 0.0025
    assert result["position_value"] <= 10


def test_slippage_requires_direction():
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            slippage_rate=0.001,
        )


@pytest.mark.parametrize("fee_rate", [-0.001, 0.0101, float("nan")])
def test_rejects_invalid_fee_rate(fee_rate):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            direction="long",
            fee_rate=fee_rate,
        )


@pytest.mark.parametrize("slippage_rate", [-0.001, 0.0201, float("inf")])
def test_rejects_invalid_slippage_rate(slippage_rate):
    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=95,
            direction="long",
            slippage_rate=slippage_rate,
        )
