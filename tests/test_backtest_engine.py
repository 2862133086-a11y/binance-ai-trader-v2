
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



def test_long_gap_through_stop_executes_at_gap_open():
    """持仓后向下跳空穿越止损，应按跳空开盘价成交。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(80, 82, 75, 78),
    ]

    def strategy(history):
        if len(history) == 1:
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["reason"] == "stop_loss"
    assert result["trades"][0]["reference_exit_price"] == 80
    assert result["trades"][0]["exit_price"] == 80


def test_short_gap_through_stop_executes_at_gap_open():
    """持仓后向上跳空穿越空单止损，应按跳空开盘价成交。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        allow_short=True,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 102, 98, 99),
        make_candle(120, 125, 118, 122),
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

    assert result["total_trades"] == 1
    assert result["trades"][0]["side"] == "short"
    assert result["trades"][0]["reason"] == "stop_loss"
    assert result["trades"][0]["reference_exit_price"] == 120
    assert result["trades"][0]["exit_price"] == 120


def test_short_requires_explicit_approval_even_when_enabled():
    """开启做空功能后，单笔信号仍必须明确通过做空审核。"""
    engine = BacktestEngine(
        initial_balance=200,
        allow_short=True,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 102, 98, 99),
    ]

    def strategy(history):
        if len(history) == 1:
            return {"signal": "short", "stop_loss": 105}
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 0


def test_strategy_only_receives_history_available_at_signal_time():
    """策略每次只能看到当前及之前已经收盘的价格。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(102, 105, 101, 104),
        make_candle(104, 106, 103, 105),
    ]
    observed_histories = []

    def strategy(history):
        observed_histories.append(list(history))
        return "hold"

    engine.run(prices, strategy)

    assert observed_histories == [
        [100.0],
        [100.0, 102.0],
        [100.0, 102.0, 104.0],
    ]


def test_invalid_ohlc_relationship_is_rejected():
    """最高价或最低价与开收盘价矛盾时拒绝回测。"""
    engine = BacktestEngine()
    prices = [
        make_candle(100, 99, 98, 100),
        make_candle(100, 102, 99, 101),
    ]

    try:
        engine.run(prices, lambda history: "hold")
    except ValueError as error:
        assert "最高价无效" in str(error)
    else:
        raise AssertionError("无效OHLC数据未被拒绝")


def test_backtest_altcoin_obeys_stricter_risk_and_position_limits():
    """回测中的山寨币仓位必须执行0.25%风险和5%名义仓位上限。"""
    engine = BacktestEngine(initial_balance=200)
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
                "is_altcoin": True,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    trade = result["trades"][0]
    assert trade["is_altcoin"] is True
    assert trade["quantity"] * trade["entry_price"] <= 10
    assert trade["risk_amount"] <= 0.5


def test_backtest_position_quantity_uses_shared_cost_aware_sizer():
    """回测数量应与统一仓位模块在相同输入下保持一致。"""
    from backend.risk.position_sizer import calculate_position_size

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
    ]

    def strategy(history):
        if len(history) == 1:
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)
    expected = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        risk_percent=0.005,
        max_position_percent=0.20,
        direction="long",
        fee_rate=0.001,
        slippage_rate=0.0005,
    )

    assert result["total_trades"] == 1
    assert result["trades"][0]["quantity"] == expected["quantity"]
    assert result["trades"][0]["risk_amount"] == expected["risk_amount"]
