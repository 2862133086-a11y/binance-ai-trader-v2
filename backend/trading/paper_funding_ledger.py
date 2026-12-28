"""Pure, fail-closed replay of the ordinary PaperTrader funding ledger.

This module validates immutable account-level funding events and per-trade
funding anchors. It does not mutate account state or connect a scheduler.
"""

from decimal import Decimal, InvalidOperation


PAPER_CLOSE_FILL_TIME_BASIS = "paper_engine_event_time_seconds"
_HISTORY_ANCHOR_FIELDS = {
    "funding_ledger_version_at_close",
    "cumulative_funding_cashflow_at_close",
    "close_fill_event_id",
    "close_fill_time_basis",
}


def _decimal(value, field):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field}无效，要求对账")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field}无效，要求对账") from None
    if not number.is_finite():
        raise ValueError(f"{field}必须是有限数字，要求对账")
    return number


def _positive_int(value, field, *, allow_zero=False):
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field}必须是有效整数，要求对账")
    return value


def _matches(left, right, tolerance):
    return abs(left - right) <= tolerance


def replay_funding_ledger(
    *,
    account_key,
    initial_balance,
    funding_events,
    trade_history,
    current_balance,
    open_position_cash_adjustment=0,
):
    """Validate account ledger versions, history anchors, and current cash.

    Legacy history is rejected until a trusted database-backed migration
    establishes its baseline. Each anchored history row must reference an
    exact event-ledger prefix.
    """
    if not isinstance(account_key, str) or not account_key.strip():
        raise ValueError("account_key无效，要求对账")
    initial = _decimal(initial_balance, "initial_balance")
    actual_balance = _decimal(current_balance, "current_balance")
    open_adjustment = _decimal(
        open_position_cash_adjustment, "open_position_cash_adjustment"
    )
    if open_adjustment != 0:
        raise ValueError(
            "未平仓现金调整尚未由可信成交证据重建，要求对账"
        )
    if initial <= 0:
        raise ValueError("initial_balance必须大于零，要求对账")
    if not isinstance(funding_events, list) or not isinstance(trade_history, list):
        raise ValueError("资金费事件或交易历史结构无效，要求对账")

    tolerance = max(Decimal("0.000001"), Decimal(len(trade_history) + 1) * Decimal("0.00000001"))
    prefix = [Decimal("0")]
    seen_event_ids = set()
    previous_timestamp = 0
    for index, event in enumerate(funding_events, start=1):
        if not isinstance(event, dict):
            raise ValueError("资金费事件结构无效，要求对账")
        version = _positive_int(event.get("ledger_version"), "ledger_version")
        if version != index:
            raise ValueError("账户资金费账本版本缺失、重复或跳跃，要求对账")
        if event.get("account_key") != account_key:
            raise ValueError("资金费事件跨账户，要求对账")
        symbol = event.get("symbol")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("资金费事件symbol无效，要求对账")
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("资金费事件ID无效，要求对账")
        if event_id in seen_event_ids:
            raise ValueError("资金费事件ID重复，要求对账")
        seen_event_ids.add(event_id)
        timestamp = _positive_int(event.get("funding_timestamp_ms"), "funding_timestamp_ms")
        if timestamp < previous_timestamp:
            raise ValueError("资金费事件时间倒退，要求对账")
        previous_timestamp = timestamp
        cashflow = _decimal(event.get("cashflow"), "cashflow")
        try:
            prefix.append(prefix[-1] + cashflow)
        except (InvalidOperation, OverflowError):
            raise ValueError("资金费累计现金流溢出，要求对账") from None

    # Classify the entire history's anchor layout before validating monetary
    # fields. Otherwise an invalid balance in an anchored row can mask a
    # later legacy row and hide the more important mixed-order condition.
    anchored_history_started = False
    for index, trade in enumerate(trade_history, start=1):
        if not isinstance(trade, dict):
            raise ValueError(f"第{index}笔交易历史结构无效，要求对账")
        anchor_presence = _HISTORY_ANCHOR_FIELDS.intersection(trade)
        if anchor_presence and anchor_presence != _HISTORY_ANCHOR_FIELDS:
            raise ValueError(f"第{index}笔交易资金费锚点字段不完整，要求对账")
        if not anchor_presence:
            if anchored_history_started:
                raise ValueError("新旧交易历史顺序混杂，要求对账")
            raise ValueError(
                "旧交易历史缺少资金费锚点，必须先完成可信迁移对账"
            )
        anchored_history_started = True

    cumulative_trade_net = Decimal("0")
    legacy_count = 0
    for index, trade in enumerate(trade_history, start=1):
        gross = _decimal(trade.get("gross_pnl"), "gross_pnl")
        fees = _decimal(trade.get("fees"), "fees")
        net = _decimal(trade.get("net_pnl"), "net_pnl")
        recorded_balance = _decimal(trade.get("balance"), "trade.balance")
        if fees < 0 or not _matches(gross - fees, net, tolerance):
            raise ValueError(f"第{index}笔交易盈亏或费用不一致，要求对账")
        cumulative_trade_net += net

        version = _positive_int(
            trade.get("funding_ledger_version_at_close"),
            "funding_ledger_version_at_close",
            allow_zero=True,
        )
        if version >= len(prefix):
            raise ValueError("交易历史引用了不存在的资金费账本版本，要求对账")
        cumulative_funding = _decimal(
            trade.get("cumulative_funding_cashflow_at_close"),
            "cumulative_funding_cashflow_at_close",
        )
        if cumulative_funding != prefix[version]:
            raise ValueError("交易历史资金费累计锚点与事件账本不一致，要求对账")
        close_event_id = trade.get("close_fill_event_id")
        if not isinstance(close_event_id, str) or not close_event_id.strip():
            raise ValueError("最终平仓成交事件ID缺失，要求对账")
        if trade.get("close_fill_time_basis") != PAPER_CLOSE_FILL_TIME_BASIS:
            raise ValueError("最终平仓成交时间来源不受支持，要求对账")

        expected_trade_balance = initial + cumulative_trade_net + cumulative_funding
        if not _matches(recorded_balance, expected_trade_balance, tolerance):
            raise ValueError(f"第{index}笔交易余额锚点不匹配，要求对账")

    expected_current_balance = (
        initial + cumulative_trade_net + prefix[-1] + open_adjustment
    )
    if not _matches(actual_balance, expected_current_balance, tolerance):
        raise ValueError("当前账户余额与交易历史/资金费账本不一致，要求对账")

    return {
        "account_key": account_key,
        "funding_ledger_version": len(funding_events),
        "cumulative_funding_cashflow": str(prefix[-1]),
        "cumulative_trade_net_pnl": str(cumulative_trade_net),
        "expected_current_balance": str(expected_current_balance),
        "legacy_history_count": legacy_count,
        "anchored_history_count": len(trade_history) - legacy_count,
        "reconciliation_required": False,
    }
