
import pytest

from backend.risk.position_sizer import calculate_position_size


def test_normal_position_size():
    """测试普通币种仓位计算。"""

    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        direction="long",
    )

    assert result["quantity"] == 0.2
    assert result["position_value"] == 20
    assert result["risk_amount"] == 1


def test_altcoin_position_limit():
    """测试山寨币仓位限制。"""

    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=95,
        is_altcoin=True,
        direction="long",
    )

    assert result["position_value"] <= 10
    assert result["risk_amount"] <= 0.5


def test_short_position_size():
    """测试做空仓位计算。"""

    result = calculate_position_size(
        account_balance=200,
        entry_price=100,
        stop_loss=105,
        direction="short",
    )

    assert result["quantity"] == 0.2


def test_invalid_stop_loss():
    """测试错误止损方向必须被拒绝。"""

    with pytest.raises(ValueError):
        calculate_position_size(
            account_balance=200,
            entry_price=100,
            stop_loss=105,
            direction="long",
        )
