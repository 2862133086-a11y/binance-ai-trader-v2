from datetime import datetime, timedelta, timezone

import pytest

from backend.risk.account_risk import AccountRiskManager


def test_account_risk_allows_opening_initially():
    manager = AccountRiskManager()

    result = manager.can_open(200)

    assert result["allowed"] is True
    assert result["consecutive_losses"] == 0
    assert result["daily_net_pnl"] == 0


def test_daily_loss_percentage_does_not_block_paper_entries():
    manager = AccountRiskManager(
        max_daily_loss_percent=0.02,
        max_consecutive_losses=3,
    )
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)

    assert manager.can_open(200, now=now)["allowed"] is True

    manager.record_trade(-2, now=now)
    manager.record_trade(-2, now=now)

    result = manager.can_open(196, now=now)

    assert result["allowed"] is True
    assert result["daily_net_pnl"] == pytest.approx(-4)


def test_three_consecutive_losses_do_not_trigger_daily_pause():
    manager = AccountRiskManager(max_consecutive_losses=3)
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)

    manager.can_open(200, now=now)
    manager.record_trade(-0.5, now=now)
    manager.record_trade(-0.5, now=now)
    state = manager.record_trade(-0.5, now=now)

    assert state["halted"] is False
    assert state["consecutive_losses"] == 3
    assert manager.can_open(198.5, now=now)["allowed"] is True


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


def test_new_utc_day_resets_daily_pnl_tracking():
    manager = AccountRiskManager(
        max_daily_loss_percent=0.02,
        max_consecutive_losses=3,
    )
    day_one = datetime(2026, 12, 24, 23, 59, tzinfo=timezone.utc)
    day_two = day_one + timedelta(minutes=2)

    manager.can_open(200, now=day_one)
    manager.record_trade(-2.0, now=day_one)
    manager.record_trade(-2.0, now=day_one)

    assert manager.can_open(196.0, now=day_one)["allowed"] is True
    assert manager.can_open(196.0, now=day_two)["allowed"] is True
    assert manager.consecutive_losses == 0
    assert manager.daily_net_pnl == 0


def test_daily_pnl_uses_utc_date_for_rollover():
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


def test_mark_to_market_unrealized_loss_is_tracked_without_paper_halt():
    manager = AccountRiskManager(max_daily_loss_percent=0.02)
    before_midnight = datetime(2026, 12, 24, 23, 55, tzinfo=timezone.utc)

    manager.can_open(200, now=before_midnight - timedelta(minutes=1))
    manager.can_open(200, now=before_midnight)
    manager.record_equity(
        200, now=before_midnight, has_open_position=True,
        position_opened_now=True,
    )
    manager.record_equity(
        195,
        now=before_midnight + timedelta(minutes=3),
        has_open_position=True,
    )

    result = manager.can_open(
        195,
        now=before_midnight + timedelta(minutes=3),
        has_open_position=True,
    )
    assert result["allowed"] is True
    assert result["daily_net_pnl"] == pytest.approx(-5)


def test_cross_day_open_position_tracks_loss_without_paper_halt():
    manager = AccountRiskManager(max_daily_loss_percent=0.02)
    before_midnight = datetime(2026, 12, 24, 23, 59, tzinfo=timezone.utc)
    after_midnight = datetime(2026, 12, 25, 0, 2, tzinfo=timezone.utc)

    manager.can_open(200, now=before_midnight - timedelta(minutes=1))
    manager.record_equity(
        200, now=before_midnight, has_open_position=True,
        position_opened_now=True,
    )
    state = manager.record_equity(
        195, now=after_midnight, has_open_position=True,
    )

    assert state["daily_attribution_complete"] is True
    assert state["daily_net_pnl"] == pytest.approx(-5)
    assert state["halted"] is False


def test_cross_day_mark_gap_over_five_minutes_fails_closed_until_next_day():
    manager = AccountRiskManager()
    before_midnight = datetime(2026, 12, 24, 23, 50, tzinfo=timezone.utc)
    after_midnight = datetime(2026, 12, 25, 0, 1, tzinfo=timezone.utc)

    manager.can_open(200, now=before_midnight - timedelta(minutes=1))
    manager.record_equity(
        200, now=before_midnight, has_open_position=True,
        position_opened_now=True,
    )
    state = manager.record_equity(
        198, now=after_midnight, has_open_position=True,
    )
    assert state["daily_attribution_complete"] is False
    assert state["halted"] is True
    assert "跨日持仓盯市间隔" in state["reason"]
    assert manager.can_open(198, now=after_midnight)["allowed"] is False

    manager.record_equity(
        198, now=datetime(2026, 12, 25, 23, 59, tzinfo=timezone.utc),
        has_open_position=True,
    )
    next_day = manager.record_equity(
        198, now=datetime(2026, 12, 26, 0, 1, tzinfo=timezone.utc),
        has_open_position=True,
    )
    assert next_day["daily_attribution_complete"] is True
    assert next_day["halted"] is False


def test_equity_tracking_does_not_double_count_realized_trade_pnl():
    manager = AccountRiskManager()
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    manager.record_equity(200, now=now)
    manager.record_trade(-3, now=now, has_open_position=True)
    assert manager.daily_net_pnl == 0
    manager.record_equity(197, now=now + timedelta(minutes=1))
    assert manager.daily_net_pnl == pytest.approx(-3)


def test_equity_tracking_state_round_trips_and_legacy_state_is_supported():
    manager = AccountRiskManager()
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    manager.record_equity(200, now=now)
    manager.record_equity(198, now=now + timedelta(minutes=1))
    restored = AccountRiskManager()
    restored.restore(manager.snapshot())
    assert restored.snapshot() == manager.snapshot()

    legacy = AccountRiskManager()
    legacy.restore({
        "current_day": "2026-12-24",
        "day_start_balance": 200,
        "daily_net_pnl": -1,
        "consecutive_losses": 1,
        "daily_halted": False,
        "halt_reason": None,
    })
    assert legacy.equity_tracking_enabled is False


def test_restore_clears_legacy_paper_loss_threshold_halts():
    manager = AccountRiskManager()
    manager.restore({
        "current_day": "2026-12-24",
        "day_start_balance": 200,
        "daily_net_pnl": -8,
        "consecutive_losses": 3,
        "daily_halted": True,
        "halt_reason": "连续亏损达到3笔，暂停当日新开仓",
        "daily_attribution_complete": True,
    })

    assert manager.daily_halted is False
    assert manager.halt_reason is None
    assert manager.can_open(192)["allowed"] is True


def test_restore_preserves_legacy_cross_day_attribution_halt_without_flag():
    manager = AccountRiskManager()
    manager.restore({
        "current_day": "2026-12-24",
        "day_start_balance": 200,
        "daily_net_pnl": -2,
        "consecutive_losses": 0,
        "daily_halted": True,
        "halt_reason": "跨日持仓盯市间隔超过5分钟，日内盈亏归属不完整，暂停新开仓",
    })

    assert manager.daily_attribution_complete is False
    assert manager.daily_halted is True
    same_day = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    assert manager.can_open(198, now=same_day)["allowed"] is False


def test_legacy_open_position_without_equity_baseline_blocks_new_entries():
    manager = AccountRiskManager()
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    manager.can_open(200, now=now)

    state = manager.record_equity(
        190, now=now + timedelta(minutes=1), has_open_position=True,
    )
    assert state["daily_attribution_complete"] is False
    assert state["halted"] is True
    assert "暂停新开仓" in state["reason"]



def test_last_approved_trade_risk_round_trips_in_snapshot():
    manager = AccountRiskManager()
    manager.last_approved_trade_risk = 0.75
    restored = AccountRiskManager()
    restored.restore(manager.snapshot())
    assert restored.last_approved_trade_risk == pytest.approx(0.75)


def test_legacy_snapshot_without_trade_risk_restores_as_unknown():
    manager = AccountRiskManager()
    state = manager.snapshot()
    state.pop("last_approved_trade_risk")
    restored = AccountRiskManager()
    restored.restore(state)
    assert restored.last_approved_trade_risk is None


def test_invalid_last_approved_trade_risk_is_rejected():
    manager = AccountRiskManager()
    state = manager.snapshot()
    state["last_approved_trade_risk"] = -0.1
    with pytest.raises(ValueError, match="上笔已批准交易风险"):
        manager.restore(state)


def test_funding_cashflow_updates_equity_and_daily_pnl_without_trade_loss():
    manager = AccountRiskManager(max_daily_loss_percent=0.02)
    start = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
    manager.record_equity(200, now=start)
    settlement_ms = int((start + timedelta(minutes=1)).timestamp() * 1000)

    result = manager.record_cashflow(
        -3, settlement_ms, has_open_position=True
    )

    assert result["cashflow"] == -3
    assert manager.last_equity == 197
    assert manager.daily_net_pnl == -3
    assert manager.consecutive_losses == 0
    assert manager.daily_halted is False


def test_funding_cashflow_can_trigger_daily_loss_limit():
    manager = AccountRiskManager(max_daily_loss_percent=0.02)
    start = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
    manager.record_equity(200, now=start)
    settlement_ms = int((start + timedelta(minutes=1)).timestamp() * 1000)

    result = manager.record_cashflow(
        -4, settlement_ms, has_open_position=True
    )

    assert result["halted"] is True
    assert manager.daily_net_pnl == -4
    assert manager.consecutive_losses == 0
    assert "每日风险上限" in result["reason"]


def test_positive_funding_cashflow_does_not_reset_trade_loss_streak():
    manager = AccountRiskManager(max_consecutive_losses=3)
    start = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
    manager.record_equity(200, now=start)
    manager.record_trade(-0.5, now=start)
    manager.record_trade(-0.5, now=start)
    settlement_ms = int((start + timedelta(minutes=1)).timestamp() * 1000)

    manager.record_cashflow(
        1, settlement_ms, has_open_position=True
    )

    assert manager.daily_net_pnl == 1
    assert manager.consecutive_losses == 2
    assert manager.daily_halted is False


def test_funding_cashflow_rejects_missing_or_stale_risk_baseline():
    manager = AccountRiskManager()
    start = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
    timestamp_ms = int(start.timestamp() * 1000)

    with pytest.raises(RuntimeError, match="基准缺失"):
        manager.record_cashflow(1, timestamp_ms, has_open_position=False)

    manager.record_equity(200, now=start)
    before = manager.snapshot()
    with pytest.raises(RuntimeError, match="早于最近权益快照"):
        manager.record_cashflow(
            1, timestamp_ms - 1, has_open_position=False
        )
    assert manager.snapshot() == before


def test_funding_cashflow_rejects_prior_risk_day():
    manager = AccountRiskManager()
    start = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
    manager.record_equity(200, now=start)
    before = manager.snapshot()
    prior_day_ms = int(datetime(2026, 12, 27, 23, 59, tzinfo=timezone.utc).timestamp() * 1000)

    with pytest.raises(RuntimeError, match="跨越当前风险日"):
        manager.record_cashflow(
            -1, prior_day_ms, has_open_position=True
        )
    assert manager.snapshot() == before
