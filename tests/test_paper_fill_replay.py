import pytest

from backend.trading.paper_fill_replay import (
    PAPER_FILL_TIME_BASIS,
    replay_paper_position_at_funding,
)


FUNDING_MS = 1_700_000_000_000
FUNDING_SECONDS = FUNDING_MS / 1000


def fill(event_id, timestamp, side, intent_type, quantity=1.0, **overrides):
    item = {
        "event_id": event_id,
        "account_key": "paper-a",
        "symbol": "BTCUSDT",
        "side": side,
        "intent_type": intent_type,
        "fill_quantity": quantity,
        "fill_timestamp": timestamp,
        "fill_time_basis": PAPER_FILL_TIME_BASIS,
    }
    item.update(overrides)
    return item


def page(items, has_more=False):
    cursor = (
        {"fill_timestamp": items[-1]["fill_timestamp"], "event_id": items[-1]["event_id"]}
        if items else None
    )
    return {"items": items, "next_cursor": cursor, "has_more": has_more}


def replay(items):
    return replay_paper_position_at_funding(
        [page(items)], FUNDING_MS,
        expected_account_key="paper-a", expected_symbol="BTCUSDT",
    )


def test_replay_long_open_add_partial_close_and_full_close():
    result = replay([
        fill("open-1", FUNDING_SECONDS - 10, "BUY", "OPEN", 2),
        fill("add-1", FUNDING_SECONDS - 8, "BUY", "OPEN", 1),
        fill("close-1", FUNDING_SECONDS - 5, "SELL", "CLOSE", 0.5),
    ])
    assert result["signed_position_quantity"] == pytest.approx(2.5)
    assert result["included_fill_count"] == 3
    assert result["is_paper_simulation"] is True

    closed = replay([
        fill("open-1", FUNDING_SECONDS - 10, "BUY", "OPEN", 2),
        fill("close-1", FUNDING_SECONDS - 5, "SELL", "CLOSE", 2),
    ])
    assert closed["signed_position_quantity"] == 0


def test_replay_short_open_and_partial_cover():
    result = replay([
        fill("short-1", FUNDING_SECONDS - 10, "SELL", "OPEN", 2),
        fill("cover-1", FUNDING_SECONDS - 5, "BUY", "CLOSE", 0.75),
    ])
    assert result["signed_position_quantity"] == pytest.approx(-1.25)


def test_fills_after_funding_are_excluded():
    result = replay([
        fill("open-before", FUNDING_SECONDS - 10, "BUY", "OPEN", 2),
        fill("open-after", FUNDING_SECONDS + 10, "BUY", "OPEN", 3),
    ])
    assert result["signed_position_quantity"] == 2
    assert result["excluded_after_settlement_count"] == 1


def test_same_second_as_funding_requires_reconciliation():
    with pytest.raises(ValueError, match="同一秒"):
        replay([fill("boundary", FUNDING_SECONDS + 0.5, "BUY", "OPEN")])


@pytest.mark.parametrize("basis", ["legacy_unclassified", "exchange_trade_time_ms", None])
def test_unsupported_or_legacy_time_basis_fails_closed(basis):
    with pytest.raises(ValueError, match="时间来源"):
        replay([fill("legacy", FUNDING_SECONDS - 10, "BUY", "OPEN",
                     fill_time_basis=basis)])


def test_duplicate_event_ids_fail_closed():
    with pytest.raises(ValueError, match="排序重复|事件ID重复"):
        replay([
            fill("same", FUNDING_SECONDS - 10, "BUY", "OPEN"),
            fill("same", FUNDING_SECONDS - 9, "BUY", "OPEN"),
        ])


def test_cross_account_or_symbol_evidence_fails_closed():
    with pytest.raises(ValueError, match="跨账户"):
        replay([
            fill("one", FUNDING_SECONDS - 10, "BUY", "OPEN"),
            fill("two", FUNDING_SECONDS - 9, "BUY", "OPEN", account_key="paper-b"),
        ])


@pytest.mark.parametrize(
    "events, message",
    [
        ([fill("close-first", FUNDING_SECONDS - 10, "SELL", "CLOSE")], "没有对应"),
        ([
            fill("open", FUNDING_SECONDS - 10, "BUY", "OPEN", 1),
            fill("over-close", FUNDING_SECONDS - 9, "SELL", "CLOSE", 2),
        ], "超过可平数量"),
        ([
            fill("open-long", FUNDING_SECONDS - 10, "BUY", "OPEN", 1),
            fill("open-short", FUNDING_SECONDS - 9, "SELL", "OPEN", 1),
        ], "方向冲突"),
    ],
)
def test_invalid_close_or_flip_fails_closed(events, message):
    with pytest.raises(ValueError, match=message):
        replay(events)


def test_malformed_numbers_and_missing_identity_fail_closed():
    bad_quantity = fill("bad-qty", FUNDING_SECONDS - 10, "BUY", "OPEN", float("nan"))
    with pytest.raises(ValueError, match="有限数字"):
        replay([bad_quantity])
    missing_id = fill("", FUNDING_SECONDS - 10, "BUY", "OPEN")
    with pytest.raises(ValueError, match="事件ID"):
        replay([missing_id])


def test_incomplete_or_inconsistent_pagination_fails_closed():
    first = fill("first", FUNDING_SECONDS - 20, "BUY", "OPEN")
    second = fill("second", FUNDING_SECONDS - 10, "BUY", "OPEN")
    with pytest.raises(ValueError, match="截断"):
        replay_paper_position_at_funding(
            [page([first], has_more=True)], FUNDING_MS,
        )
    bad_cursor = page([first])
    bad_cursor["next_cursor"] = {"fill_timestamp": first["fill_timestamp"], "event_id": "wrong"}
    with pytest.raises(ValueError, match="游标"):
        replay_paper_position_at_funding([bad_cursor], FUNDING_MS)
    with pytest.raises(ValueError, match="提前结束"):
        replay_paper_position_at_funding(
            [page([first]), page([second])], FUNDING_MS,
        )


def test_valid_multi_page_replay_requires_stable_order():
    first = fill("first", FUNDING_SECONDS - 20, "BUY", "OPEN")
    second = fill("second", FUNDING_SECONDS - 10, "BUY", "OPEN")
    result = replay_paper_position_at_funding(
        [page([first], has_more=True), page([second])],
        FUNDING_MS,
        expected_account_key="paper-a",
        expected_symbol="BTCUSDT",
    )
    assert result["signed_position_quantity"] == 2
