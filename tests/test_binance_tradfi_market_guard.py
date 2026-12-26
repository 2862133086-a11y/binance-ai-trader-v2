import pytest

from backend.market_data.binance_tradfi_market_guard import (
    evaluate_tradfi_market_snapshot,
    normalize_trading_session_ws,
    select_trading_schedule_session,
)


def _inputs(session_type="REGULAR", **changes):
    now = 1_800_000_000_000
    mark = {
        "source": "binance_usdm_premium_index",
        "symbol": "NVDAUSDT",
        "markPrice": "100.10",
        "indexPrice": "100.00",
        "time": now - 100,
    }
    book = {
        "source": "binance_usdm_book_ticker",
        "symbol": "NVDAUSDT",
        "bidPrice": "100.00",
        "bidQty": "20",
        "askPrice": "100.10",
        "askQty": "15",
        "time": now - 100,
    }
    session = {
        "source": "binance_usdm_trading_session_ws",
        "e": "EquityUpdate",
        "E": now - 100,
        "t": now - 60_000,
        "T": now + 60_000,
        "S": session_type,
    }
    mark.update(changes.get("mark", {}))
    book.update(changes.get("book", {}))
    session.update(changes.get("session", {}))
    return now, mark, book, session


def _evaluate(now, mark, book, session):
    session_type = session.get("S", session.get("session"))
    mode = "REGULAR_MEDIAN_MARK" if session_type == "REGULAR" else "OFF_HOURS_ORDERBOOK_EWMA"
    return evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT",
        mark=mark,
        book=book,
        session=session,
        now_ms=now,
        max_mark_age_ms=5000,
        max_book_age_ms=5000,
        max_session_age_ms=5000,
        max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01",
        contract_status="TRADING",
        index_mode=mode,
        index_mode_source="binance_official_tradfi_pricing_faq",
    )


def test_accepts_official_mark_book_and_trading_session_fields():
    now, mark, book, session = _inputs()
    result = _evaluate(now, mark, book, session)
    assert result["status"] == "success"
    assert result["entry_allowed"] is True
    assert result["session"] == "REGULAR"


def test_no_trading_session_allows_fresh_valuation_but_blocks_entries():
    now, mark, book, session = _inputs("NO_TRADING")
    result = _evaluate(now, mark, book, session)
    assert result["allowed"] is False
    assert result["entry_allowed"] is False
    assert result["valuation_allowed"] is True
    assert result["non_trading_session"] is True


def test_premarket_and_overnight_require_explicit_configuration():
    now, mark, book, session = _inputs("OVERNIGHT")
    result = _evaluate(now, mark, book, session)
    assert result["entry_allowed"] is False
    result = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", allowed_entry_sessions=("REGULAR", "OVERNIGHT"),
        contract_status="TRADING", index_mode="OFF_HOURS_ORDERBOOK_EWMA",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert result["entry_allowed"] is True


@pytest.mark.parametrize("field,value", [
    ("markPrice", "0"),
    ("indexPrice", "-1"),
    ("markPrice", "NaN"),
])
def test_invalid_mark_or_index_blocks_valuation(field, value):
    now, mark, book, session = _inputs()
    mark[field] = value
    result = _evaluate(now, mark, book, session)
    assert result["allowed"] is False
    assert result["valuation_allowed"] is False


def test_stale_mark_or_session_blocks_new_entries_and_valuation():
    now, mark, book, session = _inputs()
    mark["time"] = now - 10_000
    result = _evaluate(now, mark, book, session)
    assert result["allowed"] is False
    assert result["valuation_allowed"] is False


def test_excess_mark_index_deviation_and_spread_are_blocked():
    now, mark, book, session = _inputs()
    mark["markPrice"] = "103"
    result = _evaluate(now, mark, book, session)
    assert result["allowed"] is False
    now, mark, book, session = _inputs()
    book["askPrice"] = "102"
    result = _evaluate(now, mark, book, session)
    assert result["allowed"] is False


def test_symbol_or_feed_source_mismatch_is_rejected():
    now, mark, book, session = _inputs()
    book["symbol"] = "BTCUSDT"
    assert _evaluate(now, mark, book, session)["allowed"] is False
    now, mark, book, session = _inputs()
    session["source"] = "unverified"
    assert _evaluate(now, mark, book, session)["allowed"] is False


def test_official_trading_session_websocket_payload_is_normalized():
    event = {
        "e": "EquityUpdate", "E": 1800000000000,
        "t": 1799999940000, "T": 1800000060000, "S": "REGULAR",
    }
    normalized = normalize_trading_session_ws(event)
    assert normalized["source"] == "binance_usdm_trading_session_ws"
    assert normalized["S"] == "REGULAR"


def test_official_rest_schedule_selects_exact_current_session():
    now = 1800000000000
    schedule = {
        "updateTime": now - 100,
        "marketSchedules": {
            "EQUITY": {
                "sessions": [
                    {"startTime": now - 1000, "endTime": now + 1000, "type": "REGULAR"},
                    {"startTime": now + 1000, "endTime": now + 2000, "type": "NO_TRADING"},
                ]
            }
        },
    }
    selected = select_trading_schedule_session(schedule, now_ms=now)
    assert selected["source"] == "binance_usdm_trading_schedule_rest"
    assert selected["session"] == "REGULAR"


def test_rest_schedule_gap_or_overlapping_sessions_fail_closed():
    now = 1800000000000
    schedule = {
        "updateTime": now - 100,
        "marketSchedules": {
            "EQUITY": {"sessions": [
                {"startTime": now - 1000, "endTime": now - 1, "type": "REGULAR"},
            ]}
        },
    }
    with pytest.raises(ValueError, match="exactly one"):
        select_trading_schedule_session(schedule, now_ms=now)
    schedule["marketSchedules"]["EQUITY"]["sessions"] = [
        {"startTime": now - 1000, "endTime": now + 1000, "type": "REGULAR"},
        {"startTime": now - 500, "endTime": now + 2000, "type": "NO_TRADING"},
    ]
    with pytest.raises(ValueError, match="exactly one"):
        select_trading_schedule_session(schedule, now_ms=now)


def test_no_trading_underlying_session_can_still_trade_24x7_contract_with_verified_index_mode():
    now, mark, book, session = _inputs("NO_TRADING")
    result = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", allowed_entry_sessions=("NO_TRADING",),
        contract_status="TRADING", index_mode="OFF_HOURS_ORDERBOOK_EWMA",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert result["entry_allowed"] is True
    assert result["perpetual_contract_trades_24x7"] is True
    assert result["underlying_market_closed"] is True
    assert result["additional_gap_risk_required"] is True
    assert result["automatic_trading_allowed"] is False
    assert result["paper_only"] is True


def test_nontrading_equity_session_without_verified_orderbook_ewma_is_rejected():
    now, mark, book, session = _inputs("OVERNIGHT")
    result = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", allowed_entry_sessions=("OVERNIGHT",),
        contract_status="TRADING",
    )
    assert result["allowed"] is False
    assert result["valuation_allowed"] is False


def test_paused_perpetual_contract_is_blocked_even_if_underlying_session_is_regular():
    now, mark, book, session = _inputs("REGULAR")
    result = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", contract_status="PAUSED",
        index_mode="REGULAR_MEDIAN_MARK",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert result["allowed"] is False
    assert result["valuation_allowed"] is False


def test_pricing_mode_must_match_regular_or_off_hours_session():
    now, mark, book, session = _inputs("REGULAR")
    regular_with_offhours = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", contract_status="TRADING",
        index_mode="OFF_HOURS_ORDERBOOK_EWMA",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert regular_with_offhours["allowed"] is False
    now, mark, book, session = _inputs("OVERNIGHT")
    overnight_with_regular = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", allowed_entry_sessions=("OVERNIGHT",),
        contract_status="TRADING", index_mode="REGULAR_MEDIAN_MARK",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert overnight_with_regular["allowed"] is False


def test_trading_session_websocket_rejects_empty_or_reversed_session_window():
    event = {
        "e": "EquityUpdate", "E": 1800000000000,
        "t": 1800000000000, "T": 1800000000000, "S": "REGULAR",
    }
    with pytest.raises(ValueError, match="end must be after"):
        normalize_trading_session_ws(event)
    event["T"] = event["t"] - 1
    with pytest.raises(ValueError, match="end must be after"):
        normalize_trading_session_ws(event)


def test_missing_contract_status_fails_closed():
    now, mark, book, session = _inputs()
    result = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01",
        index_mode="REGULAR_MEDIAN_MARK",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert result["allowed"] is False
    assert result["entry_allowed"] is False
    assert result["valuation_allowed"] is False


@pytest.mark.parametrize("status", [None, "", "UNKNOWN", "PAUSED", "PENDING_TRADING"])
def test_only_explicit_trading_contract_status_is_accepted(status):
    now, mark, book, session = _inputs()
    result = evaluate_tradfi_market_snapshot(
        symbol="NVDAUSDT", mark=mark, book=book, session=session,
        now_ms=now, max_mark_age_ms=5000, max_book_age_ms=5000,
        max_session_age_ms=5000, max_mark_index_deviation_fraction="0.02",
        max_spread_fraction="0.01", contract_status=status,
        index_mode="REGULAR_MEDIAN_MARK",
        index_mode_source="binance_official_tradfi_pricing_faq",
    )
    assert result["allowed"] is False
    assert result["entry_allowed"] is False
    assert result["valuation_allowed"] is False
