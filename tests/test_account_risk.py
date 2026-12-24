from datetime import datetime, timedelta, timezone

import pytest

from backend.risk.account_risk import AccountRiskManager


def test_account_risk_allows_opening_initially():
    manager = AccountRiskManager()

    result = manager.can_open(200)

    assert result["allowed"] is True
    assert result["consecutive_losses"] == 0
    assert result["daily_net_pnl"] == 0


def test_daily_loss_limit_blocks_new_positions():
    manager = AccountRiskManager(
        max_daily_loss_percent=0.02,
        max_consecutive_losses=10,
    )
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)

    assert manager.can_open(200, now=now)["allowed"] is True

    manager.record_trade(-2, now=now)
    manager.record_trade(-2, now=now)

    result = manager.can_open(196, now=now)

    assert result["allowed"] is False
    assert "每日风险上限" in result["reason"]


def test_consecutive_losses_trigger_daily_pause():
    manager = AccountRiskManager(max_consecutive_losses=3)
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)

    manager.can_open(200, now=now)
    manager.record_trade(-0.5, now=now)
    manager.record_trade(-0.5, now=now)
    state = manager.record_trade(-0.5, now=now)

    assert state["halted"] is True
    assert state["consecutive_losses"] == 3
    assert manager.can_open(198.5, now=now)["allowed"] is False


def test_profitable_trade_resets_consecutive_losses():
    manager = AccountRiskManager(max_consecutive_losses=3)
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)

    manager.can_open(200, now=now)
    manager.record_trade(-0.5, now=now)
    manager.record_trade(-0.5, now=now)
    state = manager.record_trade(0.2, now=now)

    assert state["consecutive_losses"] == 0
    assert state["halted"] is False
    assert manager.can_open(199.2, now=now)["allowed"] is True


def test_breakeven_trade_does_not_break_loss_streak():
    manager = AccountRiskManager(max_consecutive_losses=3)
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)

    manager.can_open(200, now=now)
    manager.record_trade(-0.5, now=now)
    state = manager.record_trade(0, now=now)

    assert state["consecutive_losses"] == 1


def test_new_utc_day_resets_daily_pause():
    manager = AccountRiskManager(
        max_daily_loss_percent=0.02,
        max_consecutive_losses=3,
    )
    day_one = datetime(2026, 12, 24, 23, 59, tzinfo=timezone.utc)
    day_two = day_one + timedelta(minutes=2)

    manager.can_open(200, now=day_one)
    manager.record_trade(-0.5, now=day_one)
    manager.record_trade(-0.5, now=day_one)
    manager.record_trade(-0.5, now=day_one)

    assert manager.can_open(198.5, now=day_one)["allowed"] is False
    assert manager.can_open(198.5, now=day_two)["allowed"] is True
    assert manager.consecutive_losses == 0
    assert manager.daily_net_pnl == 0


def test_daily_loss_uses_utc_date_for_rollover():
    manager = AccountRiskManager()
    late_utc = datetime(2026, 12, 24, 23, 30, tzinfo=timezone.utc)
    next_utc = datetime(2026, 12, 25, 0, 30, tzinfo=timezone.utc)

    manager.can_open(200, now=late_utc)
    manager.record_trade(-1, now=late_utc)
    manager.can_open(199, now=next_utc)

    assert manager.daily_net_pnl == 0
    assert manager.day_start_balance == 199


@pytest.mark.parametrize(
    "value",
    [0, -1, 0.11, True, float("nan"), float("inf")],
)
def test_invalid_daily_loss_limit_is_rejected(value):
    with pytest.raises(ValueError):
        AccountRiskManager(max_daily_loss_percent=value)


@pytest.mark.parametrize(
    "value",
    [0, -1, 1.5, True],
)
def test_invalid_consecutive_loss_limit_is_rejected(value):
    with pytest.raises(ValueError):
        AccountRiskManager(max_consecutive_losses=value)


@pytest.mark.parametrize(
    "value",
    [True, float("nan"), float("inf"), "bad"],
)
def test_invalid_trade_pnl_is_rejected(value):
    manager = AccountRiskManager()

    with pytest.raises(ValueError):
        manager.record_trade(value)


def test_naive_datetime_is_rejected():
    manager = AccountRiskManager()

    result = manager.can_open(
        200,
        now=datetime(2026, 12, 24, 10),
    )

    assert result["allowed"] is False
    assert "参数无效" in result["reason"]
