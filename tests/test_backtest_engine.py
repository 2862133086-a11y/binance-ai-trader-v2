
from backend.backtest.backtest_engine import BacktestEngine


def make_candle(open_price, high, low, close):
    return {
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
    }


def test_backtest_long_trade():
    """测试做多回测和最终平仓。"""

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )

    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(102, 105, 101, 104),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["side"] == "long"
    assert result["trades"][0]["reason"] == "end_of_data"
    assert result["final_balance"] > 200


def test_backtest_stop_loss():
    """测试回测止损触发。"""

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )

    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 102, 94, 96),
        make_candle(96, 98, 95, 97),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["reason"] == "stop_loss"
    assert result["trades"][0]["exit_price"] == 95


def test_short_disabled_by_default():
    """测试系统默认禁止做空。"""

    engine = BacktestEngine(
        initial_balance=200,
    )

    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 102, 98, 99),
        make_candle(99, 101, 97, 98),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "short",
                "stop_loss": 105,
                "short_approved": True,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 0


def test_backtest_resets_before_running():
    """测试重复运行时重置账户和交易记录。"""

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )

    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
            }
        return "hold"

    first = engine.run(prices, strategy)
    second = engine.run(prices, strategy)

    assert first["total_trades"] == 1
    assert second["total_trades"] == 1
    assert second["initial_balance"] == 200
