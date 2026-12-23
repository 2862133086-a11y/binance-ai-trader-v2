
from backend.risk.trade_guard import check_trade_permission


def test_long_trade_allowed():
    result = check_trade_permission(
        decision="LONG",
        current_position=False,
        entry_price=100,
        stop_loss=95,
        risk_amount=1,
        account_balance=200,
    )

    assert result["allowed"] is True


def test_existing_position_rejected():
    result = check_trade_permission(
        decision="LONG",
        current_position=True,
        entry_price=100,
        stop_loss=95,
        risk_amount=1,
        account_balance=200,
    )

    assert result["allowed"] is False


def test_excessive_risk_rejected():
    result = check_trade_permission(
        decision="LONG",
        current_position=False,
        entry_price=100,
        stop_loss=95,
        risk_amount=2,
        account_balance=200,
    )

    assert result["allowed"] is False


def test_short_without_approval_rejected():
    result = check_trade_permission(
        decision="SHORT",
        current_position=False,
        entry_price=100,
        stop_loss=105,
        risk_amount=1,
        account_balance=200,
        short_approved=False,
    )

    assert result["allowed"] is False


def test_altcoin_excessive_risk_rejected():
    result = check_trade_permission(
        decision="LONG",
        current_position=False,
        entry_price=100,
        stop_loss=95,
        risk_amount=0.6,
        account_balance=200,
        is_altcoin=True,
    )

    assert result["allowed"] is False
