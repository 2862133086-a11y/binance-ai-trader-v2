import pytest

from backend.risk.market_event_filter import MarketEventRiskFilter


def make_event(
    now_ms,
    *,
    event_id="macro-cpi",
    severity="critical",
    event_type="macro",
    market_wide=True,
    symbols=(),
    start_offset_ms=-1_000,
    end_offset_ms=60_000,
):
    return {
        "event_id": event_id,
        "event_type": event_type,
        "severity": severity,
        "title": "高影响宏观数据公布",
        "start_time_ms": now_ms + start_offset_ms,
        "end_time_ms": now_ms + end_offset_ms,
        "symbols": list(symbols),
        "market_wide": market_wide,
        "source": "test-feed",
    }


def test_fresh_empty_snapshot_allows_entry():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    status = event_filter.replace_events([], updated_at_ms=now_ms)

    result = event_filter.check_entry("BTCUSDT", now_ms=now_ms)

    assert status["event_count"] == 0
    assert result["allowed"] is True
    assert result["events"] == []


def test_high_impact_market_wide_event_blocks_all_symbols():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events(
        [make_event(now_ms)],
        updated_at_ms=now_ms,
    )

    result = event_filter.check_entry("ETHUSDT", now_ms=now_ms)

    assert result["allowed"] is False
    assert "风险窗口" in result["reason"]
    assert result["events"][0]["event_id"] == "macro-cpi"
    assert result["next_allowed_at_ms"] == now_ms + 60_001


def test_symbol_scoped_event_only_blocks_matching_symbol():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events(
        [
            make_event(
                now_ms,
                event_id="coin-delisting",
                event_type="exchange_announcement",
                market_wide=False,
                symbols=("DOGEUSDT",),
            )
        ],
        updated_at_ms=now_ms,
    )

    assert event_filter.check_entry("DOGEUSDT", now_ms=now_ms)["allowed"] is False
    assert event_filter.check_entry("BTCUSDT", now_ms=now_ms)["allowed"] is True


def test_low_and_medium_severity_do_not_block_by_default():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events(
        [
            make_event(now_ms, event_id="medium-event", severity="medium"),
            make_event(now_ms, event_id="low-event", severity="low"),
        ],
        updated_at_ms=now_ms,
    )

    result = event_filter.check_entry("BTCUSDT", now_ms=now_ms)

    assert result["allowed"] is True
    assert result["events"] == []


def test_event_window_boundaries_are_inclusive():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event = make_event(
        now_ms,
        start_offset_ms=0,
        end_offset_ms=10_000,
    )
    event_filter.replace_events([event], updated_at_ms=now_ms)

    assert event_filter.check_entry("BTCUSDT", now_ms=now_ms)["allowed"] is False
    assert event_filter.check_entry("BTCUSDT", now_ms=now_ms + 10_000)["allowed"] is False
    assert event_filter.check_entry("BTCUSDT", now_ms=now_ms + 10_001)["allowed"] is True


def test_missing_or_stale_event_snapshot_fails_closed():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)

    missing = event_filter.check_entry("BTCUSDT", now_ms=now_ms)
    assert missing["allowed"] is False
    assert "缺失或过期" in missing["reason"]

    event_filter.replace_events(
        [],
        updated_at_ms=now_ms - event_filter.max_snapshot_age_ms - 1,
    )
    stale = event_filter.check_entry("BTCUSDT", now_ms=now_ms)
    assert stale["allowed"] is False
    assert "缺失或过期" in stale["reason"]


def test_clear_invalidates_snapshot_and_fails_closed():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events([], updated_at_ms=now_ms)
    event_filter.clear()

    assert event_filter.status()["updated_at_ms"] is None
    assert event_filter.check_entry("BTCUSDT", now_ms=now_ms)["allowed"] is False


def test_replace_events_is_atomic_when_one_event_is_invalid():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events([], updated_at_ms=now_ms)

    valid = make_event(now_ms, event_id="valid")
    invalid = make_event(now_ms, event_id="invalid")
    invalid["event_type"] = ["not", "hashable"]

    with pytest.raises(ValueError, match="event_type"):
        event_filter.replace_events([valid, invalid], updated_at_ms=now_ms)

    assert event_filter.status()["event_count"] == 0


def test_duplicate_event_ids_and_unknown_fields_are_rejected():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event = make_event(now_ms)

    with pytest.raises(ValueError, match="事件ID重复"):
        event_filter.replace_events(
            [event, dict(event)],
            updated_at_ms=now_ms,
        )

    event["unexpected"] = True
    with pytest.raises(ValueError, match="未知字段"):
        event_filter.replace_events([event], updated_at_ms=now_ms)


def test_invalid_time_and_event_limits_are_rejected():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(max_events=1, clock=lambda: now_ms)

    with pytest.raises(ValueError, match="时间戳"):
        event_filter.replace_events([], updated_at_ms=True)

    with pytest.raises(ValueError, match="数量"):
        event_filter.replace_events(
            [make_event(now_ms), make_event(now_ms, event_id="second")],
            updated_at_ms=now_ms,
        )

    with pytest.raises(ValueError, match="时间窗口"):
        event_filter.replace_events(
            [make_event(now_ms, start_offset_ms=10_000, end_offset_ms=0)],
            updated_at_ms=now_ms,
        )


def test_invalid_symbols_and_unknown_severity_are_rejected():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)

    invalid_symbol = make_event(
        now_ms,
        market_wide=False,
        symbols=("BTC/USDT",),
    )
    with pytest.raises(ValueError, match="交易对"):
        event_filter.replace_events([invalid_symbol], updated_at_ms=now_ms)

    invalid_severity = make_event(now_ms)
    invalid_severity["severity"] = "extreme"
    with pytest.raises(ValueError, match="severity"):
        event_filter.replace_events([invalid_severity], updated_at_ms=now_ms)


def test_future_snapshot_timestamp_and_invalid_check_time_are_rejected():
    now_ms = 1_800_000_000_000
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)

    with pytest.raises(ValueError, match="不晚于当前时间"):
        event_filter.replace_events([], updated_at_ms=now_ms + 1)

    event_filter.replace_events([], updated_at_ms=now_ms)
    assert event_filter.check_entry("BTCUSDT", now_ms=True)["allowed"] is False
