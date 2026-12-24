import pytest

import backend.backtest.backtest_engine as backtest_engine_module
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
    assert result["trades"][0]["entry_index"] == 1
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




def test_extreme_short_gap_records_insolvency_and_stops_new_entries():
    """极端向上跳空导致负债时保留破产结果，并禁止后续开仓。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        allow_short=True,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 102, 98, 99),
        make_candle(2000, 2100, 1990, 2050),
        make_candle(2050, 2060, 2040, 2055),
        make_candle(2055, 2065, 2045, 2060),
    ]
    strategy_calls = []

    def strategy(history):
        strategy_calls.append(len(history))
        if len(history) == 1:
            return {
                "signal": "short",
                "stop_loss": 105,
                "short_approved": True,
            }
        if len(history) == 4:
            return {
                "signal": "long",
                "stop_loss": 1000,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["reason"] == "stop_loss"
    assert result["final_balance"] < 0
    assert result["bankrupt"] is True
    assert strategy_calls == [1]


def test_backtest_marks_zero_balance_as_bankrupt_and_resets_flag():
    """账户权益恰好归零也视为资金耗尽，且下一次回测必须重置标记。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        allow_short=True,
    )
    position = {
        "side": "short",
        "entry_price": 100,
        "reference_entry_price": 100,
        "stop_loss": 110,
        "take_profit": None,
        "risk_reward_ratio": None,
        "quantity": 2,
        "entry_fee": 0,
        "risk_amount": 1,
        "is_altcoin": False,
    }

    engine._close_position(
        position=position,
        reference_exit_price=200,
        index=1,
        reason="stop_loss",
    )

    assert engine.balance == 0
    assert engine.bankrupt is True
    assert engine.trades[0]["bankrupt"] is True

    result = engine.run(
        [
            make_candle(100, 101, 99, 100),
            make_candle(100, 101, 99, 100),
        ],
        lambda history: "hold",
    )
    assert result["bankrupt"] is False
    assert result["final_balance"] == 200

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



def test_backtest_equity_curve_marks_open_position_to_market_after_costs():
    """持仓期间净值应计入未实现盈亏、开仓费和预计平仓费。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(102, 105, 101, 104),
    ]

    def strategy(history):
        if len(history) == 1:
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)
    trade = result["trades"][0]

    estimated_exit = 102 * (1 - engine.slippage_rate)
    unrealized_gross_pnl = (
        estimated_exit - trade["entry_price"]
    ) * trade["quantity"]
    estimated_exit_fee = (
        estimated_exit * trade["quantity"] * engine.fee_rate
    )
    expected_equity = (
        engine.initial_balance
        + unrealized_gross_pnl
        - trade["entry_fee"]
        - estimated_exit_fee
    )

    assert result["equity_curve"][2] == pytest.approx(
        expected_equity,
        abs=1e-8,
    )


def test_closed_trade_balance_matches_equity_curve_at_close_candle():
    """每笔平仓后的账户余额应对应平仓K线收盘后的资金曲线点。"""
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(102, 103, 94, 96),
        make_candle(96, 98, 95, 97),
        make_candle(97, 100, 96, 99),
    ]

    def strategy(history):
        if len(history) in (1, 4):
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 2
    for trade in result["trades"]:
        assert result["equity_curve"][trade["index"] + 1] == pytest.approx(
            trade["balance"],
            abs=1e-8,
        )


def test_backtest_result_is_accepted_by_performance_metrics():
    """回测引擎的完整输出应能通过绩效统计的一致性校验。"""
    from backend.backtest.backtest_metrics import (
        calculate_backtest_metrics,
    )

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(102, 105, 101, 104),
    ]

    def strategy(history):
        if len(history) == 1:
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)
    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == result["total_trades"]
    assert metrics["net_profit"] == round(
        result["final_balance"] - result["initial_balance"],
        4,
    )
    assert result["equity_curve"][0] == result["initial_balance"]
    assert result["equity_curve"][-1] == result["final_balance"]
    assert metrics["max_drawdown"] >= 0


def test_backtest_rejects_trade_when_shared_guard_denies(monkeypatch):
    """统一交易安全审核拒绝时，回测不得记录开仓。"""
    def deny_trade(**kwargs):
        return {
            "allowed": False,
            "reason": "测试：统一风控拒绝",
        }

    monkeypatch.setattr(
        backtest_engine_module,
        "check_trade_permission",
        deny_trade,
    )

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
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 0
    assert result["final_balance"] == 200


def test_backtest_shared_guard_receives_execution_prices(monkeypatch):
    """统一审核应收到滑点调整后的入场价和止损执行价。"""
    original_guard = backtest_engine_module.check_trade_permission
    calls = []

    def capture_guard(**kwargs):
        calls.append(kwargs)
        return original_guard(**kwargs)

    monkeypatch.setattr(
        backtest_engine_module,
        "check_trade_permission",
        capture_guard,
    )

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )

    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 103, 99, 102),
        make_candle(102, 105, 101, 104),
    ]

    def strategy(history):
        if len(history) == 1:
            return {"signal": "long", "stop_loss": 95}
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert len(calls) == 1
    assert calls[0]["decision"] == "LONG"
    assert calls[0]["current_position"] is False
    assert calls[0]["entry_price"] == pytest.approx(100.05)
    assert calls[0]["stop_loss"] == pytest.approx(95 * (1 - 0.0005))
    assert calls[0]["risk_amount"] > 0
    assert calls[0]["account_balance"] == 200


def test_backtest_long_take_profit_exit():
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 111, 99, 110),
        make_candle(110, 112, 109, 111),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
                "take_profit": 110,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["reason"] == "take_profit"
    assert result["trades"][0]["take_profit"] == 110
    assert result["trades"][0]["risk_reward_ratio"] == 2
    assert result["trades"][0]["reference_exit_price"] == 110


def test_backtest_short_take_profit_exit():
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        allow_short=True,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 101, 89, 90),
        make_candle(90, 91, 88, 89),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "short",
                "stop_loss": 105,
                "take_profit": 90,
                "short_approved": True,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["reason"] == "take_profit"
    assert result["trades"][0]["take_profit"] == 90
    assert result["trades"][0]["risk_reward_ratio"] == 2
    assert result["trades"][0]["reference_exit_price"] == 90


def test_backtest_stop_loss_has_priority_when_stop_and_target_hit_same_candle():
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 111, 94, 100),
        make_candle(100, 101, 99, 100),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
                "take_profit": 110,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 1
    assert result["trades"][0]["reason"] == "stop_loss"
    assert result["trades"][0]["reference_exit_price"] == 95


def test_backtest_rejects_take_profit_on_wrong_side():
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
                "take_profit": 99,
            }
        return "hold"

    result = engine.run(prices, strategy)

    assert result["total_trades"] == 0


def test_strategy_receives_only_closed_ohlcv_history_without_future_data():
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        {
            **make_candle(100, 101, 99, 100),
            "volume": 10,
            "open_time": 1000,
            "close_time": 1999,
        },
        {
            **make_candle(100, 102, 99, 101),
            "volume": 20,
            "open_time": 2000,
            "close_time": 2999,
        },
        {
            **make_candle(101, 103, 100, 102),
            "volume": 30,
            "open_time": 3000,
            "close_time": 3999,
        },
    ]
    observed = []

    def strategy(history):
        observed.append((
            list(history),
            [dict(candle) for candle in history.klines],
        ))
        return "hold"

    engine.run(prices, strategy)

    assert len(observed) == 2
    assert observed[0][0] == [100]
    assert len(observed[0][1]) == 1
    assert observed[0][1][0]["volume"] == 10
    assert observed[0][1][0]["close_time"] == 1999
    assert observed[1][0] == [100, 101]
    assert len(observed[1][1]) == 2
    assert observed[1][1][-1]["close"] == 101


def test_strategy_cannot_mutate_backtest_candles_through_history():
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    prices = [
        {
            **make_candle(100, 101, 99, 100),
            "volume": 10,
        },
        {
            **make_candle(100, 102, 99, 101),
            "volume": 20,
        },
        {
            **make_candle(101, 103, 100, 102),
            "volume": 30,
        },
    ]

    def strategy(history):
        history.klines[0]["close"] = 999
        return "hold"

    result = engine.run(prices, strategy)

    assert result["final_balance"] == 200


def test_backtest_rejects_invalid_optional_volume():
    engine = BacktestEngine()
    prices = [
        {
            **make_candle(100, 101, 99, 100),
            "volume": -1,
        },
        {
            **make_candle(100, 102, 99, 101),
            "volume": 10,
        },
    ]

    with pytest.raises(ValueError, match="volume"):
        engine.run(prices, lambda history: "hold")


@pytest.mark.parametrize(
    "candles,expected_message",
    [
        (
            [
                {
                    **make_candle(100, 101, 99, 100),
                    "open_time": 0,
                    "close_time": 999,
                },
                {
                    **make_candle(100, 102, 99, 101),
                    "open_time": 2000,
                    "close_time": 2999,
                },
            ],
            "时间不连续",
        ),
        (
            [
                {
                    **make_candle(100, 101, 99, 100),
                    "open_time": 0,
                    "close_time": 999,
                },
                {
                    **make_candle(100, 102, 99, 101),
                    "open_time": 900,
                    "close_time": 1899,
                },
            ],
            "时间不连续",
        ),
        (
            [
                {
                    **make_candle(100, 101, 99, 100),
                    "open_time": 0,
                    "close_time": 999,
                },
                {
                    **make_candle(100, 102, 99, 101),
                    "open_time": 1000,
                    "close_time": 2999,
                },
            ],
            "周期长度不一致",
        ),
        (
            [
                {
                    **make_candle(100, 101, 99, 100),
                    "open_time": 0,
                },
                make_candle(100, 102, 99, 101),
            ],
            "时间戳必须完整",
        ),
    ],
)
def test_backtest_rejects_gapped_or_inconsistent_timestamps(
    candles,
    expected_message,
):
    engine = BacktestEngine()

    with pytest.raises(ValueError, match=expected_message):
        engine.run(candles, lambda history: "hold")



def test_backtest_rechecks_minimum_reward_ratio_at_actual_gap_fill():
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        min_risk_reward_ratio=1.5,
    )
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(104, 111, 103, 110),
        make_candle(110, 112, 109, 111),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
                "take_profit": 110,
                "risk_reward_ratio": 2.0,
            }
        return "hold"

    result = engine.run(prices, strategy)

    # 信号生成时RR为2，但跳空后的实际入场价使RR低于1.5。
    assert result["total_trades"] == 0
    assert result["final_balance"] == 200


def test_backtest_applies_stricter_altcoin_reward_threshold():
    prices = [
        make_candle(100, 101, 99, 100),
        make_candle(100, 110, 99, 109),
        make_candle(109, 111, 108, 110),
    ]

    def strategy(history):
        if len(history) == 1:
            return {
                "signal": "long",
                "stop_loss": 95,
                "take_profit": 109,
                "is_altcoin": True,
            }
        return "hold"

    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    result = engine.run(prices, strategy)

    # 实际RR为1.8，普通币门槛1.5可接受，山寨币门槛2.0拒绝。
    assert result["total_trades"] == 0
    assert result["final_balance"] == 200


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_risk_reward_ratio": 0},
        {"min_risk_reward_ratio": float("nan")},
        {"min_altcoin_risk_reward_ratio": float("inf")},
        {
            "min_risk_reward_ratio": 2.0,
            "min_altcoin_risk_reward_ratio": 1.5,
        },
        {"min_risk_reward_ratio": True},
    ],
)
def test_backtest_rejects_invalid_reward_threshold_configuration(kwargs):
    with pytest.raises(ValueError, match="风险收益比"):
        BacktestEngine(**kwargs)
