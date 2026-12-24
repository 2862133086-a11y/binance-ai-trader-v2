
import pytest

from backend.backtest.backtest_metrics import (
    calculate_max_drawdown,
    calculate_backtest_metrics,
)


def make_result(trades=None, initial_balance=200, final_balance=None):
    trades = trades or []

    if final_balance is None:
        final_balance = (
            trades[-1]["balance"]
            if trades
            else initial_balance
        )

    return {
        "initial_balance": initial_balance,
        "final_balance": final_balance,
        "trades": trades,
    }


def make_trade(pnl, balance, gross_pnl=None, fees=0):
    if gross_pnl is None:
        gross_pnl = pnl

    return {
        "net_pnl": pnl,
        "gross_pnl": gross_pnl,
        "fees": fees,
        "balance": balance,
    }


def test_empty_trades():
    result = calculate_backtest_metrics(
        make_result()
    )

    assert result["total_trades"] == 0
    assert result["net_profit"] == 0
    assert result["max_drawdown"] == 0
    assert result["total_return"] == 0
    assert result["total_fees"] == 0
    assert result["max_consecutive_losses"] == 0
    assert result["current_consecutive_losses"] == 0


def test_profit_and_loss_statistics():
    result = make_result(
        trades=[
            make_trade(10, 210),
            make_trade(-5, 205),
            make_trade(15, 220),
            make_trade(0, 220),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 4
    assert metrics["winning_trades"] == 2
    assert metrics["losing_trades"] == 1
    assert metrics["breakeven_trades"] == 1
    assert metrics["total_profit"] == 25
    assert metrics["total_loss"] == 5
    assert metrics["net_profit"] == 20
    assert metrics["profit_factor"] == 5


def test_max_drawdown():
    equity_curve = [200, 220, 180, 190, 160]

    result = calculate_max_drawdown(equity_curve)

    assert result == 27.27


def test_profit_factor_without_losses():
    result = make_result(
        trades=[
            make_trade(10, 210),
            make_trade(20, 230),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["profit_factor"] == "infinity"


def test_invalid_equity_curve():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, float("nan")])


def test_negative_equity_is_rejected():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, -10])




def test_bankrupt_backtest_metrics_preserve_negative_equity_and_over_100_drawdown():
    """显式破产回测允许理论负债，并正确报告超过100%的回撤。"""
    result = make_result(
        trades=[make_trade(-380, -180)],
        final_balance=-180,
    )
    result["bankrupt"] = True
    result["equity_curve"] = [200, -180]

    metrics = calculate_backtest_metrics(result)

    assert metrics["bankrupt"] is True
    assert metrics["net_profit"] == -380
    assert metrics["total_return"] == -190
    assert metrics["max_drawdown"] == 190


def test_negative_final_balance_requires_bankrupt_flag():
    """普通回测不能通过省略破产标记隐藏负余额。"""
    result = make_result(
        trades=[make_trade(-380, -180)],
        final_balance=-180,
    )
    result["equity_curve"] = [200, -180]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_bankrupt_flag_must_match_final_balance():
    """破产标记与最终余额必须一致。"""
    result = make_result(
        trades=[make_trade(-10, 190)],
        final_balance=190,
    )
    result["bankrupt"] = True
    result["equity_curve"] = [200, 190]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_calculate_max_drawdown_requires_explicit_negative_equity_permission():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, -10])

    assert calculate_max_drawdown(
        [200, -10],
        allow_negative=True,
    ) == 105

def test_boolean_equity_is_rejected():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, True])


def test_invalid_trade_pnl_is_rejected():
    result = make_result(
        trades=[
            make_trade(float("inf"), 200),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_inconsistent_final_balance_is_rejected():
    result = make_result(
        trades=[
            make_trade(10, 210),
        ],
        final_balance=250,
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_inconsistent_trade_balance_is_rejected():
    result = make_result(
        trades=[
            make_trade(10, 210),
            make_trade(10, 250),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_average_win_loss_ratio():
    result = make_result(
        trades=[
            make_trade(20, 220),
            make_trade(-10, 210),
            make_trade(30, 240),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_profit"] == 25
    assert metrics["average_loss"] == 10
    assert metrics["average_win_loss_ratio"] == 2.5


def test_extremely_large_integer_is_rejected():
    result = make_result(
        trades=[
            make_trade(10**10000, 200),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_total_return():
    result = make_result(
        trades=[
            make_trade(20, 220),
            make_trade(-10, 210),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["net_profit"] == 10
    assert metrics["total_return"] == 5


def test_gross_profit_and_total_fees():
    result = make_result(
        trades=[
            make_trade(8, 208, gross_pnl=10, fees=2),
            make_trade(-7, 201, gross_pnl=-5, fees=2),
            make_trade(16, 217, gross_pnl=20, fees=4),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_gross_profit"] == 30
    assert metrics["total_gross_loss"] == 5
    assert metrics["total_fees"] == 8


def test_fee_to_gross_profit_ratio():
    result = make_result(
        trades=[
            make_trade(8, 208, gross_pnl=10, fees=2),
            make_trade(16, 224, gross_pnl=20, fees=4),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["fee_to_gross_profit_ratio"] == pytest.approx(
        20.0
    )


def test_fee_ratio_without_gross_profit():
    result = make_result(
        trades=[
            make_trade(-5, 195, gross_pnl=-4, fees=1),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["fee_to_gross_profit_ratio"] == 0


def test_max_consecutive_losses():
    result = make_result(
        trades=[
            make_trade(-5, 195),
            make_trade(-3, 192),
            make_trade(10, 202),
            make_trade(-2, 200),
            make_trade(-4, 196),
            make_trade(-1, 195),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_consecutive_losses"] == 3
    assert metrics["current_consecutive_losses"] == 3


def test_breakeven_resets_consecutive_losses():
    result = make_result(
        trades=[
            make_trade(-5, 195),
            make_trade(0, 195),
            make_trade(-3, 192),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_consecutive_losses"] == 1
    assert metrics["current_consecutive_losses"] == 1


def test_current_consecutive_losses_resets_after_profit():
    result = make_result(
        trades=[
            make_trade(-5, 195),
            make_trade(-3, 192),
            make_trade(10, 202),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_consecutive_losses"] == 2
    assert metrics["current_consecutive_losses"] == 0


def test_invalid_trade_fee_is_rejected():
    result = make_result(
        trades=[
            make_trade(10, 210, gross_pnl=12, fees=float("nan")),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_negative_trade_fee_is_rejected():
    result = make_result(
        trades=[
            make_trade(10, 210, gross_pnl=12, fees=-2),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)

def test_expectancy():
    """交易期望值等于平均每笔净盈亏。"""
    result = make_result([
        make_trade(20, 220),
        make_trade(-10, 210),
        make_trade(10, 220),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["expectancy"] == pytest.approx(20 / 3)


def test_max_single_profit():
    """统计单笔最大盈利。"""
    result = make_result([
        make_trade(10, 210),
        make_trade(30, 240),
        make_trade(-5, 235),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_single_profit"] == 30


def test_max_single_loss():
    """统计单笔最大亏损，返回正数金额。"""
    result = make_result([
        make_trade(10, 210),
        make_trade(-25, 185),
        make_trade(-5, 180),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_single_loss"] == 25


def test_single_profit_and_loss_with_empty_trades():
    """没有交易时，单笔最大盈亏和期望值均为0。"""
    result = make_result([])

    metrics = calculate_backtest_metrics(result)

    assert metrics["expectancy"] == 0
    assert metrics["max_single_profit"] == 0
    assert metrics["max_single_loss"] == 0

def test_max_consecutive_wins():
    """统计最大连续盈利次数。"""
    result = make_result([
        make_trade(10, 210),
        make_trade(20, 230),
        make_trade(-5, 225),
        make_trade(15, 240),
        make_trade(12, 252),
        make_trade(8, 260),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_consecutive_wins"] == 3


def test_average_consecutive_wins():
    """统计平均连续盈利次数。"""
    result = make_result([
        make_trade(10, 210),
        make_trade(20, 230),
        make_trade(-5, 225),
        make_trade(15, 240),
        make_trade(-5, 235),
        make_trade(8, 243),
        make_trade(6, 249),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_wins"] == pytest.approx(5 / 3)


def test_breakeven_resets_consecutive_wins():
    """持平交易应中断连续盈利。"""
    result = make_result([
        make_trade(10, 210),
        make_trade(0, 210),
        make_trade(5, 215),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_consecutive_wins"] == 1


def test_empty_trades_have_zero_consecutive_wins():
    """没有交易时，连续盈利指标为0。"""
    result = make_result([])

    metrics = calculate_backtest_metrics(result)

    assert metrics["max_consecutive_wins"] == 0
    assert metrics["average_consecutive_wins"] == 0
def test_average_consecutive_losses():
    """统计平均连续亏损次数。"""
    result = make_result([
        make_trade(-5, 195),
        make_trade(-3, 192),
        make_trade(10, 202),
        make_trade(-2, 200),
        make_trade(-4, 196),
        make_trade(-1, 195),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_losses"] == pytest.approx(2.5)


def test_breakeven_resets_average_consecutive_losses():
    """持平交易应中断连续亏损。"""
    result = make_result([
        make_trade(-5, 195),
        make_trade(0, 195),
        make_trade(-3, 192),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_losses"] == pytest.approx(1)


def test_empty_trades_have_zero_average_consecutive_losses():
    """没有交易时，平均连续亏损次数为0。"""
    result = make_result([])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_losses"] == 0

def test_average_consecutive_losses_with_single_streak():
    """只有一段连续亏损时，平均值等于该段长度。"""
    result = make_result([
        make_trade(-5, 195),
        make_trade(-3, 192),
        make_trade(-2, 190),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_losses"] == 3


def test_all_winning_trades_have_zero_average_losses():
    """全部盈利时，平均连续亏损为0。"""
    result = make_result([
        make_trade(5, 205),
        make_trade(10, 215),
        make_trade(8, 223),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_losses"] == 0


def test_all_breakeven_trades_have_zero_average_losses():
    """全部持平时，平均连续亏损为0。"""
    result = make_result([
        make_trade(0, 200),
        make_trade(0, 200),
        make_trade(0, 200),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_consecutive_losses"] == 0

def test_inconsistent_equity_curve_final_balance_is_rejected():
    """资金曲线最终余额与交易记录不一致时应报错。"""
    result = make_result([
        make_trade(10, 210),
    ])

    result["equity_curve"] = [200, 220]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_equity_curve_initial_balance_mismatch_is_rejected():
    """资金曲线初始余额不一致时应报错。"""
    result = make_result([
        make_trade(10, 210),
    ])

    result["equity_curve"] = [300, 210]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)

def test_inconsistent_gross_pnl_and_fees_are_rejected():
    """毛盈亏减去手续费必须等于净盈亏。"""
    result = make_result([
        make_trade(
            10,
            210,
            gross_pnl=15,
            fees=2,
        ),
    ])

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_all_breakeven_trades_have_zero_profit_metrics():
    """全部交易持平时，盈利相关指标应正确返回0。"""
    result = make_result([
        make_trade(0, 200),
        make_trade(0, 200),
        make_trade(0, 200),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 3
    assert metrics["winning_trades"] == 0
    assert metrics["losing_trades"] == 0
    assert metrics["breakeven_trades"] == 3
    assert metrics["win_rate"] == 0
    assert metrics["net_profit"] == 0
    assert metrics["total_return"] == 0
    assert metrics["profit_factor"] == 0
    assert metrics["average_win_loss_ratio"] == 0
    assert metrics["expectancy"] == 0
def test_account_balance_reaches_zero():
    """账户余额归零时，应正确计算亏损和最大回撤。"""
    result = make_result([
        make_trade(-200, 0),
    ])

    metrics = calculate_backtest_metrics(result)
    assert metrics["net_profit"] == -200
    assert metrics["total_return"] == -100
    assert metrics["max_drawdown"] == 100
    assert metrics["total_loss"] == 200
    assert metrics["profit_factor"] == 0
def test_very_small_initial_balance():
    """初始资金很小时，收益率和回撤仍应准确。"""
    result = make_result(
        trades=[
            make_trade(0.01, 0.02),
            make_trade(-0.005, 0.015),
        ],
        initial_balance=0.01,
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 2
    assert metrics["net_profit"] == pytest.approx(0.005)
    assert metrics["total_return"] == pytest.approx(50)
    assert metrics["max_drawdown"] == 25
def test_total_return_overflow_is_rejected():
    """收益率计算发生溢出时应拒绝无效结果。"""
    result = make_result(
        trades=[
            make_trade(1e308, 1e308),
        ],
        initial_balance=1e-308,
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_total_profit_overflow_is_rejected():
    """多笔盈利累计溢出时应拒绝无效结果。"""
    result = make_result(
        trades=[
            make_trade(8e307, 1.6e308),
            make_trade(-8e307, 8e307),
            make_trade(8e307, 1.6e308),
            make_trade(-8e307, 8e307),
            make_trade(8e307, 1.6e308),
        ],
        initial_balance=8e307,
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_max_drawdown_with_extremely_large_values():
    """极大资金数值下，最大回撤仍应准确计算。"""
    equity_curve = [
        1e308,
        5e307,
        1e308,
    ]

    result = calculate_max_drawdown(equity_curve)

    assert result == 50
def test_fee_ratio_overflow_is_rejected():
    """手续费与毛盈利比例溢出时应拒绝无效结果。"""
    result = make_result(
        trades=[
            make_trade(
                -1e308,
                0,
                gross_pnl=1e-308,
                fees=1e308,
            ),
        ],
        initial_balance=1e308,
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_profit_ratios_overflow_are_rejected():
    """平均盈亏比和盈利因子溢出时应拒绝无效结果。"""
    result = make_result(
        trades=[
            make_trade(
                1e307,
                1.1e308,
                gross_pnl=1e307,
                fees=0,
            ),
            make_trade(
                -1e-308,
                1.1e308,
                gross_pnl=-1e-308,
                fees=0,
            ),
        ],
        initial_balance=1e308,
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_equity_curve_final_balance_mismatch_is_rejected():
    """没有提供最终余额时，也应检查资金曲线末尾是否一致。"""
    result = make_result(
        trades=[
            make_trade(
                10,
                210,
                gross_pnl=10,
                fees=0,
            ),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 215]
    result.pop("final_balance", None)

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_empty_equity_curve_is_rejected():
    """明确提供空资金曲线时应拒绝。"""
    result = make_result()
    result["equity_curve"] = []

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_negative_equity_curve_is_rejected():
    """资金曲线中出现负数时应拒绝。"""
    result = make_result(
        trades=[
            make_trade(-50, 150),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, -10]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_boolean_equity_curve_is_rejected():
    """资金曲线中出现布尔值时应拒绝。"""
    result = make_result()

    result["equity_curve"] = [200, True]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_infinite_equity_curve_is_rejected():
    """资金曲线中出现正无穷时应拒绝。"""
    result = make_result()

    result["equity_curve"] = [200, float("inf")]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_nan_equity_curve_is_rejected():
    """资金曲线中出现 NaN 时应拒绝。"""
    result = make_result()

    result["equity_curve"] = [200, float("nan")]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_string_equity_curve_is_rejected():
    """资金曲线中出现字符串时应拒绝。"""
    result = make_result()

    result["equity_curve"] = [200, "200"]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_negative_infinite_equity_curve_is_rejected():
    """资金曲线中出现负无穷时应拒绝。"""
    result = make_result()

    result["equity_curve"] = [200, float("-inf")]

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
def test_single_point_equity_curve():
    """资金曲线只有初始余额时，最大回撤应为0。"""
    result = make_result()
    result["equity_curve"] = [200]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 0
    assert metrics["max_drawdown"] == 0
    assert metrics["total_return"] == 0
def test_equity_curve_with_unchanged_balance():
    """资金曲线余额始终不变时，最大回撤应为0。"""
    result = make_result()
    result["equity_curve"] = [200, 200, 200, 200]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 0
    assert metrics["max_drawdown"] == 0
    assert metrics["total_return"] == 0
def test_equity_curve_recovers_and_reaches_new_high():
    """资金曲线回撤后创新高，应保留此前的最大回撤。"""
    result = make_result(
        trades=[
            make_trade(20, 220),
            make_trade(-10, 210),
            make_trade(20, 230),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 220, 210, 230]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 3
    assert metrics["max_drawdown"] == 4.55
    assert metrics["total_return"] == 15
def test_equity_curve_continuous_decline():
    """资金曲线连续下跌时，应正确计算最大回撤。"""
    result = make_result(
        trades=[
            make_trade(-10, 190),
            make_trade(-10, 180),
            make_trade(-20, 160),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 190, 180, 160]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 3
    assert metrics["net_profit"] == -40
    assert metrics["max_drawdown"] == 20
    assert metrics["total_return"] == -20
def test_equity_curve_gradually_recovers_after_drawdown():
    """资金曲线大幅下跌后逐步恢复，最大回撤应保持正确。"""
    result = make_result(
        trades=[
            make_trade(-40, 160),
            make_trade(10, 170),
            make_trade(10, 180),
            make_trade(10, 190),
            make_trade(10, 200),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 160, 170, 180, 190, 200]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 5
    assert metrics["net_profit"] == 0
    assert metrics["max_drawdown"] == 20
    assert metrics["total_return"] == 0
def test_equity_curve_partially_recovers_after_drawdown():
    """资金曲线下跌后部分恢复，最大回撤应保持不变。"""
    result = make_result(
        trades=[
            make_trade(-40, 160),
            make_trade(10, 170),
            make_trade(10, 180),
            make_trade(10, 190),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 160, 170, 180, 190]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 4
    assert metrics["net_profit"] == -10
    assert metrics["max_drawdown"] == 20
    assert metrics["total_return"] == -5
def test_equity_curve_reaches_new_high_after_drawdown():
    """资金回撤后再次突破历史最高点。"""
    result = make_result(
        trades=[
            make_trade(20, 220),
            make_trade(-30, 190),
            make_trade(20, 210),
            make_trade(20, 230),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 220, 190, 210, 230]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 4
    assert metrics["net_profit"] == 30
    assert metrics["max_drawdown"] == 13.64
    assert metrics["total_return"] == 15
def test_equity_curve_uses_largest_of_multiple_drawdowns():
    """出现多个回撤时，应取最大的一次。"""
    result = make_result(
        trades=[
            make_trade(-10, 190),
            make_trade(20, 210),
            make_trade(-30, 180),
            make_trade(10, 190),
            make_trade(20, 210),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 190, 210, 180, 190, 210]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 5
    assert metrics["net_profit"] == 10
    assert metrics["max_drawdown"] == 14.29
    assert metrics["total_return"] == 5
def test_equity_curve_drawdown_uses_latest_peak():
    """创新高后再次回撤，应以最新历史高点计算。"""
    result = make_result(
        trades=[
            make_trade(-20, 180),
            make_trade(40, 220),
            make_trade(-22, 198),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 180, 220, 198]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 3
    assert metrics["net_profit"] == -2
    assert metrics["max_drawdown"] == 10
    assert metrics["total_return"] == -1
def test_equity_curve_returns_to_initial_balance_after_new_high():
    """资金创新高后回到初始余额，应正确计算最大回撤。"""
    result = make_result(
        trades=[
            make_trade(40, 240),
            make_trade(-40, 200),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 240, 200]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 2
    assert metrics["net_profit"] == 0
    assert metrics["max_drawdown"] == 16.67
    assert metrics["total_return"] == 0
def test_equity_curve_drawdown_after_peak_with_continuous_decline():
    """创新高后连续下跌，应正确计算从历史高点开始的回撤。"""
    result = make_result(
        trades=[
            make_trade(50, 250),
            make_trade(-10, 240),
            make_trade(-20, 220),
            make_trade(-30, 190),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 250, 240, 220, 190]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 4
    assert metrics["net_profit"] == -10
    assert metrics["max_drawdown"] == 24
    assert metrics["total_return"] == -5
def test_equity_curve_updates_peak_multiple_times():
    """资金曲线多次创新高，应始终使用最新历史高点计算回撤。"""
    result = make_result(
        trades=[
            make_trade(20, 220),
            make_trade(-10, 210),
            make_trade(30, 240),
            make_trade(-20, 220),
            make_trade(30, 250),
            make_trade(-25, 225),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [
        200, 220, 210, 240, 220, 250, 225
    ]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 6
    assert metrics["net_profit"] == 25
    assert metrics["max_drawdown"] == 10
    assert metrics["total_return"] == 12.5
def test_equity_curve_drawdown_reaches_100_percent():
    """资金余额跌至零时，最大回撤应为100%。"""
    result = make_result(
        trades=[
            make_trade(-200, 0),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 0]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 1
    assert metrics["net_profit"] == -200
    assert metrics["max_drawdown"] == 100
    assert metrics["total_return"] == -100
def test_equity_curve_recovers_after_zero_balance():
    """资金归零后恢复，历史最大回撤仍应保留100%。"""
    result = make_result(
        trades=[
            make_trade(-200, 0),
            make_trade(50, 50),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 0, 50]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 2
    assert metrics["net_profit"] == -150
    assert metrics["max_drawdown"] == 100
    assert metrics["total_return"] == -75
def test_equity_curve_with_consecutive_zero_balances():
    """资金连续多个周期为零，最大回撤应保持100%。"""
    result = make_result(
        trades=[
            make_trade(-200, 0),
            make_trade(0, 0),
            make_trade(0, 0),
        ],
        initial_balance=200,
    )

    result["equity_curve"] = [200, 0, 0, 0]

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 3
    assert metrics["net_profit"] == -200
    assert metrics["max_drawdown"] == 100
    assert metrics["total_return"] == -100
def test_tuple_equity_curve_is_rejected():
    """资金曲线不是列表时，应拒绝计算。"""
    with pytest.raises(ValueError):
        calculate_max_drawdown((200, 180, 160))


def test_fee_components_must_match_total_fees():
    """开仓和平仓手续费之和必须等于总手续费。"""
    result = make_result([
        {
            **make_trade(8, 208, gross_pnl=10, fees=2),
            "entry_fee": 0.5,
            "exit_fee": 0.5,
        },
    ])

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_fee_breakdown_requires_both_components():
    """手续费明细必须同时提供开仓和平仓手续费。"""
    result = make_result([
        {
            **make_trade(9, 209, gross_pnl=10, fees=1),
            "entry_fee": 1,
        },
    ])

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_negative_fee_component_is_rejected():
    """单项手续费不能为负数。"""
    result = make_result([
        {
            **make_trade(10, 210, gross_pnl=10, fees=0),
            "entry_fee": -1,
            "exit_fee": 1,
        },
    ])

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_valid_fee_breakdown_is_accepted():
    """正确的手续费明细应正常通过统计。"""
    result = make_result([
        {
            **make_trade(8, 208, gross_pnl=10, fees=2),
            "entry_fee": 0.75,
            "exit_fee": 1.25,
        },
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_fees"] == 2
    assert metrics["net_profit"] == 8


def test_legacy_trade_without_fee_components_remains_supported():
    """旧版仅提供总手续费的交易记录保持兼容。"""
    result = make_result([
        make_trade(8, 208, gross_pnl=10, fees=2),
    ])

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_fees"] == 2
    assert metrics["net_profit"] == 8
