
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
