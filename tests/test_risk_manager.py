
import pytest

from backend.risk.risk_manager import (
    RiskConfig,
    calculate_position_size,
    check_trade_risk,
    check_leverage,
)


def test_default_risk_config():
    config = RiskConfig()

    assert config.max_risk_per_trade == 0.005
    assert config.max_position_ratio == 0.20
    assert config.max_leverage == 3.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_risk_per_trade": 0},
        {"max_risk_per_trade": 0.006},
        {"max_position_ratio": 0},
        {"max_position_ratio": 0.21},
        {"max_leverage": 0},
        {"max_leverage": 3.1},
    ],
)
def test_risk_config_rejects_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        RiskConfig(**kwargs)


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        None,
        "100",
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_risk_config_rejects_invalid_numbers(value):
    with pytest.raises(ValueError):
        RiskConfig(max_risk_per_trade=value)


def test_calculate_position_size_basic():
    quantity = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=95,
    )

    assert quantity == pytest.approx(0.2)


def test_calculate_position_size_respects_position_limit():
    quantity = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=99.99,
    )

    assert quantity <= 0.4


def test_calculate_position_size_respects_risk_limit():
    balance = 200
    entry = 100
    stop = 95

    quantity = calculate_position_size(
        balance=balance,
        entry_price=entry,
        stop_loss=stop,
    )

    actual_risk = quantity * abs(entry - stop)

    assert actual_risk <= balance * 0.005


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
        (True, 100, 95),
        (200, True, 95),
        (200, 100, True),
        (float("nan"), 100, 95),
        (200, float("inf"), 95),
        (200, 100, float("-inf")),
        pytest.param(
            10**10000,
            100,
            95,
            id="extremely_large_balance",
        ),
    ],
)
def test_calculate_position_size_rejects_invalid_inputs(
    balance,
    entry,
    stop,
):
    with pytest.raises(ValueError):
        calculate_position_size(
            balance=balance,
            entry_price=entry,
            stop_loss=stop,
        )


@pytest.mark.parametrize(
    "risk_ratio,max_position_ratio",
    [
        (0, 0.2),
        (0.006, 0.2),
        (0.005, 0.21),
        (True, 0.2),
        (0.005, False),
        (float("nan"), 0.2),
        (0.005, float("inf")),
    ],
)
def test_calculate_position_size_rejects_invalid_ratios(
    risk_ratio,
    max_position_ratio,
):
    with pytest.raises(ValueError):
        calculate_position_size(
            balance=200,
            entry_price=100,
            stop_loss=95,
            risk_ratio=risk_ratio,
            max_position_ratio=max_position_ratio,
        )


def test_calculate_position_size_respects_config():
    config = RiskConfig(
        max_risk_per_trade=0.002,
        max_position_ratio=0.1,
        max_leverage=2,
    )

    quantity = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=95,
        config=config,
    )

    assert quantity == pytest.approx(0.08)


def test_calculate_position_size_rejects_invalid_config():
    with pytest.raises(TypeError):
        calculate_position_size(
            balance=200,
            entry_price=100,
            stop_loss=95,
            config={},
        )


@pytest.mark.parametrize(
    "entry,stop,side,expected",
    [
        (100, 95, "long", True),
        (100, 105, "short", True),
        (100, 105, "long", False),
        (100, 95, "short", False),
        (100, 100, "long", False),
        (100, 100, "short", False),
        (100, 95, "LONG", False),
        (100, 105, "SHORT", False),
        (0, 95, "long", False),
        (-1, 95, "long", False),
        (100, 0, "long", False),
        (True, 95, "long", False),
        (100, True, "long", False),
        (float("nan"), 95, "long", False),
        (100, float("inf"), "short", False),
        pytest.param(
            10**10000,
            95,
            "long",
            False,
            id="extremely_large_entry",
        ),
    ],
)
def test_check_trade_risk(entry, stop, side, expected):
    assert check_trade_risk(entry, stop, side) is expected


@pytest.mark.parametrize(
    "leverage,max_leverage,expected",
    [
        (1, 3, True),
        (2, 3, True),
        (3, 3, True),
        (3.01, 3, False),
        (0, 3, False),
        (-1, 3, False),
        (True, 3, False),
        (1, True, False),
        (float("nan"), 3, False),
        (float("inf"), 3, False),
        (1, 4, False),
        (1, 0, False),
        pytest.param(
            10**10000,
            3,
            False,
            id="extremely_large_leverage",
        ),
    ],
)
def test_check_leverage(leverage, max_leverage, expected):
    assert check_leverage(leverage, max_leverage) is expected


def test_check_leverage_respects_config():
    config = RiskConfig(max_leverage=2)

    assert check_leverage(2, config=config) is True
    assert check_leverage(3, config=config) is False


def test_check_leverage_rejects_invalid_config():
    assert check_leverage(2, config={}) is False


def test_calculate_position_size_respects_altcoin_risk_and_position_limits():
    balance = 200
    entry = 100
    stop = 90

    quantity = calculate_position_size(
        balance=balance,
        entry_price=entry,
        stop_loss=stop,
        is_altcoin=True,
    )

    assert quantity <= 0.1
    assert quantity * abs(entry - stop) <= balance * 0.0025


def test_calculate_position_size_altcoin_limits_override_looser_config():
    config = RiskConfig(
        max_risk_per_trade=0.005,
        max_position_ratio=0.20,
    )

    quantity = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=90,
        config=config,
        is_altcoin=True,
    )

    assert quantity <= 0.1
    assert quantity * 10 <= 0.5


@pytest.mark.parametrize("direction", ["long", "short"])
def test_calculate_position_size_accepts_valid_direction(direction):
    stop = 95 if direction == "long" else 105

    quantity = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=stop,
        direction=direction,
    )

    assert quantity > 0


@pytest.mark.parametrize(
    "direction,stop",
    [
        ("long", 105),
        ("short", 95),
        ("long", 100),
        ("short", 100),
    ],
)
def test_calculate_position_size_rejects_wrong_direction(direction, stop):
    with pytest.raises(ValueError):
        calculate_position_size(
            balance=200,
            entry_price=100,
            stop_loss=stop,
            direction=direction,
        )


@pytest.mark.parametrize("direction", ["LONG", "SHORT", "hold", True, 1])
def test_calculate_position_size_rejects_invalid_direction(direction):
    with pytest.raises(ValueError):
        calculate_position_size(
            balance=200,
            entry_price=100,
            stop_loss=95,
            direction=direction,
        )


def test_calculate_position_size_rejects_non_boolean_altcoin_flag():
    with pytest.raises(ValueError):
        calculate_position_size(
            balance=200,
            entry_price=100,
            stop_loss=95,
            is_altcoin=1,
        )

def test_calculate_position_size_cost_parameters_reduce_quantity():
    base = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=95,
        direction="long",
    )
    with_costs = calculate_position_size(
        balance=200,
        entry_price=100,
        stop_loss=95,
        direction="long",
        fee_rate=0.001,
        slippage_rate=0.0005,
    )

    assert with_costs < base
    assert with_costs > 0
