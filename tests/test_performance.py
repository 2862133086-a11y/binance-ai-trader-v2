import pytest

from backend.trading.performance import calculate_performance


def test_basic_performance():
    """测试基本盈亏统计。"""

    trades = [
        {"net_pnl": 10},
        {"net_pnl": -5},
        {"net_pnl": 5},
        {"net_pnl": 0},
    ]

    result = calculate_performance(trades)

    assert result["total_trades"] == 4
    assert result["winning_trades"] == 2
    assert result["losing_trades"] == 1
    assert result["breakeven_trades"] == 1
    assert result["win_rate"] == 50
    assert result["total_profit"] == 15
    assert result["total_loss"] == 5
    assert result["net_profit"] == 10


def test_average_profit_and_loss():
    """测试平均盈利和平均亏损。"""

    trades = [
        {"net_pnl": 10},
        {"net_pnl": 20},
        {"net_pnl": -5},
        {"net_pnl": -15},
    ]

    result = calculate_performance(trades)

    assert result["average_profit"] == 15
    assert result["average_loss"] == -10


def test_profit_factor():
    """测试盈亏比。"""

    trades = [
        {"net_pnl": 20},
        {"net_pnl": 10},
        {"net_pnl": -10},
    ]

    result = calculate_performance(trades)

    assert result["profit_factor"] == 3


def test_max_drawdown():
    """测试根据账户余额计算最大回撤。"""

    trades = [
        {"net_pnl": 10, "balance": 210},
        {"net_pnl": -5, "balance": 205},
        {"net_pnl": 15, "balance": 220},
    ]

    result = calculate_performance(trades)

    assert result["max_drawdown"] == 5
    assert result["max_drawdown_percent"] == pytest.approx(
        5 / 210 * 100
    )


def test_no_balance_data():
    """没有余额数据时，不应伪造百分比回撤。"""

    trades = [
        {"net_pnl": 10},
        {"net_pnl": -5},
    ]

    result = calculate_performance(trades)

    assert result["net_profit"] == 5
    assert result["max_drawdown_percent"] is None


def test_all_profitable_trades():
    """没有亏损交易时，盈亏比应为 infinity。"""

    trades = [
        {"net_pnl": 10},
        {"net_pnl": 20},
    ]

    result = calculate_performance(trades)

    assert result["winning_trades"] == 2
    assert result["losing_trades"] == 0
    assert result["profit_factor"] == "infinity"


def test_empty_trades():
    """测试没有交易记录的情况。"""

    result = calculate_performance([])

    assert result["total_trades"] == 0
    assert result["net_profit"] == 0
    assert result["win_rate"] == 0
