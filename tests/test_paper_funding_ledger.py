import pytest

from backend.trading.paper_funding_ledger import (
    PAPER_CLOSE_FILL_TIME_BASIS,
    replay_funding_ledger,
)


def event(version, cashflow, *, event_id=None, symbol="BTCUSDT", timestamp=None):
    return {
        "ledger_version": version,
        "account_key": "paper-a",
        "symbol": symbol,
        "event_id": event_id or f"funding-{version}",
        "funding_timestamp_ms": timestamp or 1_700_000_000_000 + version * 28_800_000,
        "cashflow": str(cashflow),
    }


def trade(net, balance, *, version=None, cumulative=None, event_id="close-1"):
    item = {
        "gross_pnl": str(net),
        "fees": "0",
        "net_pnl": str(net),
        "balance": str(balance),
    }
    if version is not None:
        item.update({
            "funding_ledger_version_at_close": version,
            "cumulative_funding_cashflow_at_close": str(cumulative),
            "close_fill_event_id": event_id,
            "close_fill_time_basis": PAPER_CLOSE_FILL_TIME_BASIS,
        })
    return item


def replay(events, history, balance, **kwargs):
    return replay_funding_ledger(
        account_key="paper-a",
        initial_balance="1000",
        funding_events=events,
        trade_history=history,
        current_balance=str(balance),
        **kwargs,
    )


def test_replays_positive_and_negative_funding_between_trades():
    events = [event(1, "-2"), event(2, "3")]
    history = [
        trade("10", "1008", version=1, cumulative="-2", event_id="close-a"),
        trade("-4", "1005", version=2, cumulative="1", event_id="close-b"),
    ]
    result = replay(events, history, 1007)
    assert result["funding_ledger_version"] == 2
    assert result["cumulative_funding_cashflow"] == "1"
    assert result["expected_current_balance"] == "1007"


def test_funding_after_last_trade_is_in_current_balance():
    events = [event(1, "2")]
    history = [trade("10", "1010", version=0, cumulative="0")]
    result = replay(events, history, 1012)
    assert result["expected_current_balance"] == "1012"


def test_legacy_history_must_be_verified_and_precede_anchored_history():
    legacy = trade("5", "1005")
    anchored = trade("2", "1007", version=0, cumulative="0")
    with pytest.raises(ValueError, match="基准未经对账"):
        replay([], [legacy], 1005)
    result = replay(
        [event(1, "1")], [legacy, anchored], 1008,
        legacy_history_baseline_verified=True,
    )
    assert result["legacy_history_count"] == 1
    assert result["anchored_history_count"] == 1


def test_rejects_legacy_history_after_anchored_history():
    anchored = trade("1", "1001", version=0, cumulative="0")
    legacy = trade("1", "1002")
    with pytest.raises(ValueError, match="顺序混杂"):
        replay([], [anchored, legacy], 1002, legacy_history_baseline_verified=True)


@pytest.mark.parametrize(
    "events, history, balance, message",
    [
        ([event(2, "1")], [], 1001, "版本缺失"),
        ([event(1, "1"), event(2, "2", event_id="funding-1")], [], 1003, "重复"),
        ([event(1, "1", symbol="ETHUSDT")], [], 1001, "symbol"),
        ([event(1, "1")], [trade("1", "1001", version=1, cumulative="0")], 1001, "锚点"),
        ([event(1, "1")], [trade("1", "1001", version=2, cumulative="1")], 1002, "不存在"),
    ],
)
def test_invalid_ledger_or_anchor_fails_closed(events, history, balance, message):
    with pytest.raises(ValueError, match=message):
        replay(events, history, balance)


def test_rejects_partial_anchor_and_unsupported_close_time_basis():
    partial = trade("1", "1001")
    partial["funding_ledger_version_at_close"] = 0
    with pytest.raises(ValueError, match="字段不完整"):
        replay([], [partial], 1001)

    bad_basis = trade("1", "1001", version=0, cumulative="0")
    bad_basis["close_fill_time_basis"] = "exchange_time"
    with pytest.raises(ValueError, match="时间来源"):
        replay([], [bad_basis], 1001)


def test_rejects_balance_mismatch_and_invalid_open_position_adjustment():
    with pytest.raises(ValueError, match="当前账户余额"):
        replay([event(1, "-1")], [], 1000)
    result = replay([], [], 1005, open_position_cash_adjustment="5")
    assert result["expected_current_balance"] == "1005"


def test_rejects_cross_account_duplicate_id_and_non_monotonic_timestamps():
    cross = event(1, "1")
    cross["account_key"] = "paper-b"
    with pytest.raises(ValueError, match="跨账户"):
        replay([cross], [], 1001)
    with pytest.raises(ValueError, match="事件ID重复"):
        replay([event(1, "1", event_id="same"), event(2, "1", event_id="same")], [], 1002)
    with pytest.raises(ValueError, match="时间倒退"):
        replay([
            event(1, "1", timestamp=1_700_000_000_000),
            event(2, "1", timestamp=1_600_000_000_000),
        ], [], 1002)
