import pytest

from backend.market_data.binance_tradfi_market_guard import (
    evaluate_tradfi_market_snapshot,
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
