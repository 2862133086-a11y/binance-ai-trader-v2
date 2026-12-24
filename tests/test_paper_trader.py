
import math

import pytest

from backend.trading.paper_trader import PaperTrader


def test_initial_balance():
    trader = PaperTrader(initial_balance=200)

    assert trader.balance == 200
    assert trader.position is None


def test_open_position():
    trader = PaperTrader(initial_balance=200)

    position = trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    assert position.symbol == "BTCUSDT"
    assert position.side == "long"
    assert trader.position is not None


def test_single_position_limit():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="ETHUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_altcoin_position_limit():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="DOGEUSDT",
            side="long",
            quantity=0.2,
            entry_price=100,
            stop_loss=95,
            is_altcoin=True,
        )


def test_stop_loss_trigger():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.update_price(
        symbol="BTCUSDT",
        market_price=94,
    )

    assert result is not None
    assert result["reason"] == "stop_loss"
    assert trader.position is None


def test_short_position_open():
    trader = PaperTrader(initial_balance=200)

    position = trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
    )

    assert position.side == "short"


def test_short_stop_loss_trigger():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
    )

    result = trader.update_price(
        symbol="BTCUSDT",
        market_price=106,
    )

    assert result is not None
    assert result["reason"] == "stop_loss"
    assert trader.position is None


@pytest.mark.parametrize(
    "side,stop_loss",
    [
        ("long", 100),
        ("long", 105),
        ("short", 100),
        ("short", 95),
    ],
)
def test_invalid_stop_loss_direction(side, stop_loss):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side=side,
            quantity=0.1,
            entry_price=100,
            stop_loss=stop_loss,
            short_approved=True,
        )


def test_risk_limit_rejects_oversized_risk():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.2,
            entry_price=100,
            stop_loss=90,
        )

    assert trader.position is None


def test_altcoin_risk_limit():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="DOGEUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=90,
            is_altcoin=True,
        )

    assert trader.position is None


def test_close_position_records_fees_and_pnl():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.close_position(
        exit_price=110,
        reason="manual",
    )

    assert result["entry_fee"] > 0
    assert result["exit_fee"] > 0
    assert result["fees"] > 0
    assert result["entry_slippage"] > 0
    assert result["exit_slippage"] > 0
    assert result["net_pnl"] < result["gross_pnl"]
    assert trader.position is None
    assert len(trader.history) == 1


def test_close_position_updates_balance():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.close_position(exit_price=110)

    assert math.isclose(
        trader.balance,
        result["balance"],
        rel_tol=0,
        abs_tol=1e-8,
    )


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_open_position_rejects_invalid_quantity(value):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=value,
            entry_price=100,
            stop_loss=95,
        )


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_open_position_rejects_invalid_entry_price(value):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=value,
            stop_loss=95,
        )


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_open_position_rejects_invalid_stop_loss(value):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=value,
        )


@pytest.mark.parametrize(
    "side",
    [
        "LONG",
        "SHORT",
        "buy",
        "sell",
        "",
        None,
    ],
)
def test_open_position_rejects_invalid_side(side):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side=side,
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_invalid_altcoin_flag():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
            is_altcoin=1,
        )


def test_update_price_ignores_other_symbol():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.update_price(
        symbol="ETHUSDT",
        market_price=90,
    )

    assert result is None
    assert trader.position is not None


def test_invalid_exit_price_does_not_close_position():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    with pytest.raises(ValueError):
        trader.close_position(exit_price=float("nan"))

    assert trader.position is not None


def test_close_without_position_rejected():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.close_position(exit_price=100)


def test_open_position_normalizes_symbol():
    trader = PaperTrader(initial_balance=200)

    position = trader.open_position(
        symbol=" btcusdt ",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    assert position.symbol == "BTCUSDT"

@pytest.mark.parametrize(
    "side,stop_loss,approved",
    [
        ("long", 95, False),
        ("short", 105, True),
    ],
)
def test_position_sizer_quantity_passes_paper_trader_cost_audit(
    side,
    stop_loss,
    approved,
):
    from backend.risk.position_sizer import calculate_position_size

    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    sized = calculate_position_size(
        account_balance=trader.balance,
        entry_price=100,
        stop_loss=stop_loss,
        direction=side,
        fee_rate=trader.fee_rate,
        slippage_rate=trader.slippage_rate,
    )

    position = trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=sized["quantity"],
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    assert position.quantity == sized["quantity"]
    assert trader.position is position


@pytest.mark.parametrize(
    "side,stop_loss,approved",
    [
        ("long", 95, False),
        ("short", 105, True),
    ],
)
def test_paper_trader_cost_risk_matches_position_sizer(
    side,
    stop_loss,
    approved,
):
    from backend.risk.position_sizer import calculate_position_size

    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    sized = calculate_position_size(
        account_balance=trader.balance,
        entry_price=100,
        stop_loss=stop_loss,
        direction=side,
        fee_rate=trader.fee_rate,
        slippage_rate=trader.slippage_rate,
    )
    quantity = sized["quantity"]

    entry_execution = 100 * (
        1 + trader.slippage_rate if side == "long"
        else 1 - trader.slippage_rate
    )
    stop_execution = stop_loss * (
        1 - trader.slippage_rate if side == "long"
        else 1 + trader.slippage_rate
    )
    gross_risk = abs(entry_execution - stop_execution) * quantity
    total_costs = (
        entry_execution * quantity * trader.fee_rate
        + stop_execution * quantity * trader.fee_rate
    )

    expected_total_risk = gross_risk + total_costs

    trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=quantity,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    assert expected_total_risk <= trader.initial_balance * (
        0.005 if side == "long" else 0.005
    ) + 1e-8

@pytest.mark.parametrize(
    "side,stop_loss,gap_price,approved,expected_exit",
    [
        ("long", 95, 80, False, 80 * (1 - 0.0005)),
        ("short", 105, 130, True, 130 * (1 + 0.0005)),
    ],
)
def test_gap_through_stop_closes_at_available_market_price(
    side,
    stop_loss,
    gap_price,
    approved,
    expected_exit,
):
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=0.001,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    result = trader.update_price("BTCUSDT", gap_price)

    assert result is not None
    assert result["reason"] == "stop_loss"
    assert result["exit_reference_price"] == gap_price
    assert result["exit_price"] == pytest.approx(expected_exit)
    assert result["net_pnl"] < 0
    assert trader.position is None
    assert len(trader.history) == 1


@pytest.mark.parametrize(
    "side,stop_loss,gap_price,approved",
    [
        ("long", 95, 80, False),
        ("short", 105, 130, True),
    ],
)
def test_maximum_configured_slippage_is_applied_to_gap_exit(
    side,
    stop_loss,
    gap_price,
    approved,
):
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.01,
        slippage_rate=0.02,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=0.001,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    result = trader.update_price("BTCUSDT", gap_price)

    expected_exit = (
        gap_price * 0.98 if side == "long"
        else gap_price * 1.02
    )
    assert result["exit_price"] == pytest.approx(expected_exit)
    assert result["exit_slippage"] > 0
    assert result["fees"] == pytest.approx(
        result["entry_fee"] + result["exit_fee"]
    )
    assert result["net_pnl"] == pytest.approx(
        result["gross_pnl"] - result["fees"]
    )


@pytest.mark.parametrize(
    "market_price",
    [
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
def test_invalid_market_price_preserves_open_position(market_price):
    trader = PaperTrader(initial_balance=200)
    position = trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.001,
        entry_price=100,
        stop_loss=95,
    )
    balance_before = trader.balance

    with pytest.raises(ValueError):
        trader.update_price("BTCUSDT", market_price)

    assert trader.position is position
    assert trader.balance == balance_before
    assert trader.history == []
