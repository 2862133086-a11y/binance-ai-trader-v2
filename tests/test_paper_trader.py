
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
