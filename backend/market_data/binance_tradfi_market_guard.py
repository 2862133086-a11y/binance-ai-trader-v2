"""TradFi-specific mark/index/session and market-data quality gate.

The evaluator is read-only and paper-only. It requires exchange timestamps and
source labels; it does not synthesize an index during non-trading sessions.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


US_EQUITY_SESSIONS = {
    "PRE_MARKET", "REGULAR", "AFTER_MARKET", "OVERNIGHT", "NO_TRADING",
}


def _decimal(value, field: str, *, positive: bool = True) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field} is invalid")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} is invalid") from None
    if not number.is_finite() or (number <= 0 if positive else number < 0):
        raise ValueError(f"{field} is outside the allowed range")
    return number


def _timestamp(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive millisecond timestamp")
    return value


def normalize_trading_session_ws(payload: dict) -> dict:
    """Normalize the official tradingSession WebSocket event without changing its data."""
    if not isinstance(payload, dict) or payload.get("e") != "EquityUpdate":
        raise ValueError("payload is not an official U.S. EquityUpdate event")
    event_time = _timestamp(payload.get("E"), "E")
    session_type = payload.get("S")
    if session_type not in US_EQUITY_SESSIONS:
        raise ValueError("unknown U.S. equity session")
    session_start = _timestamp(payload.get("t"), "t")
    session_end = _timestamp(payload.get("T"), "T")
    if session_end <= session_start:
        raise ValueError("trading session end must be after its start")
    return {
        "source": "binance_usdm_trading_session_ws",
        "e": "EquityUpdate",
        "E": event_time,
        "t": session_start,
        "T": session_end,
        "S": session_type,
    }


def select_trading_schedule_session(payload: dict, *, now_ms: int) -> dict:
    """Select the current U.S. equity session from the official REST schedule."""
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive millisecond timestamp")
    if not isinstance(payload, dict):
        raise ValueError("trading schedule payload must be an object")
    update_time = _timestamp(payload.get("updateTime"), "updateTime")
    markets = payload.get("marketSchedules")
    equity = markets.get("EQUITY") if isinstance(markets, dict) else None
    sessions = equity.get("sessions") if isinstance(equity, dict) else None
    if not isinstance(sessions, list):
        raise ValueError("trading schedule is missing marketSchedules.EQUITY.sessions")
    matches = []
    for item in sessions:
        if not isinstance(item, dict):
            continue
        start = item.get("startTime")
        end = item.get("endTime")
        kind = item.get("type")
        if (
            isinstance(start, bool) or not isinstance(start, int)
            or isinstance(end, bool) or not isinstance(end, int)
            or end <= start or kind not in US_EQUITY_SESSIONS
        ):
            continue
        if start <= now_ms < end:
            matches.append((start, end, kind))
    if len(matches) != 1:
        raise ValueError("trading schedule does not identify exactly one current equity session")
    start, end, kind = matches[0]
    return {
        "source": "binance_usdm_trading_schedule_rest",
        "updateTime": update_time,
        "session": kind,
        "startTime": start,
        "endTime": end,
    }


def evaluate_tradfi_market_snapshot(
    *, symbol: str, mark: dict, book: dict, session: dict, now_ms: int,
    max_mark_age_ms: int, max_book_age_ms: int, max_session_age_ms: int,
    max_mark_index_deviation_fraction: object,
    max_spread_fraction: object,
    allowed_entry_sessions=("REGULAR",),
    contract_status: str | None = None,
    index_mode: str | None = None,
    index_mode_source: str | None = None,
) -> dict:
    """Fail closed unless mark, index, book and market session are coherent."""
    if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
        return {"allowed": False, "status": "rejected", "reason": "invalid_symbol"}
    for field, value in (
        ("now_ms", now_ms), ("max_mark_age_ms", max_mark_age_ms),
        ("max_book_age_ms", max_book_age_ms), ("max_session_age_ms", max_session_age_ms),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return {"allowed": False, "status": "rejected", "reason": f"invalid_{field}"}
    try:
        max_deviation = _decimal(max_mark_index_deviation_fraction, "max_mark_index_deviation_fraction", positive=False)
        max_spread = _decimal(max_spread_fraction, "max_spread_fraction", positive=False)
        if max_deviation <= 0 or max_spread <= 0 or max_deviation > 1 or max_spread > 1:
            raise ValueError("deviation or spread threshold outside range")
        if not isinstance(allowed_entry_sessions, (tuple, list, set)) or not allowed_entry_sessions:
            raise ValueError("allowed_entry_sessions must be nonempty")
        allowed_sessions = set(allowed_entry_sessions)
        if not allowed_sessions <= US_EQUITY_SESSIONS:
            raise ValueError("allowed_entry_sessions contains an unknown session")
        if not isinstance(mark, dict) or not isinstance(book, dict) or not isinstance(session, dict):
            raise ValueError("market inputs must be objects")
        session_type = session.get("S", session.get("session"))
        if session.get("e") not in (None, "EquityUpdate"):
            raise ValueError("session event is not the U.S. equity session")
        if session_type not in US_EQUITY_SESSIONS:
            raise ValueError("unknown US equity session type")
        expected_index_mode = (
            "REGULAR_MEDIAN_MARK" if session_type == "REGULAR"
            else "OFF_HOURS_ORDERBOOK_EWMA"
        )
        if (
            index_mode != expected_index_mode
            or index_mode_source != "binance_official_tradfi_pricing_faq"
        ):
            raise ValueError("pricing mode does not match the official underlying equity session rule")
        if not isinstance(contract_status, str) or contract_status != "TRADING":
            raise ValueError("Binance perpetual contract itself is not in TRADING status")
        if mark.get("source") != "binance_usdm_premium_index":
            raise ValueError("mark source is not the official USD-M premium index")
        if book.get("source") != "binance_usdm_book_ticker":
            raise ValueError("book source is not the official USD-M book ticker")
        if mark.get("symbol") != symbol or book.get("symbol") != symbol:
            raise ValueError("market symbol mismatch")
        mark_time = _timestamp(mark.get("time"), "mark.time")
        book_time = _timestamp(book.get("time"), "book.time")
        session_source = session.get("source")
        if session_source not in {
            "binance_usdm_trading_session_ws",
            "binance_usdm_trading_schedule_rest",
        }:
            raise ValueError("session source is not the official Binance USD-M session feed")
        session_time = _timestamp(
            session.get("E", session.get("updateTime")),
            "session.event_time",
        )
        if mark_time > now_ms + 5_000 or book_time > now_ms + 5_000 or session_time > now_ms + 5_000:
            raise ValueError("market timestamp is in the future")
        mark_age, book_age, session_age = (
            now_ms - mark_time, now_ms - book_time, now_ms - session_time
        )
        if mark_age > max_mark_age_ms or book_age > max_book_age_ms or session_age > max_session_age_ms:
            raise ValueError("market data or session snapshot is stale")
        mark_price = _decimal(mark.get("markPrice"), "markPrice")
        index_price = _decimal(mark.get("indexPrice"), "indexPrice")
        bid = _decimal(book.get("bidPrice"), "bidPrice")
        ask = _decimal(book.get("askPrice"), "askPrice")
        if ask < bid:
            raise ValueError("book ask is below bid")
        if book.get("bidQty") is not None:
            _decimal(book["bidQty"], "bidQty")
        if book.get("askQty") is not None:
            _decimal(book["askQty"], "askQty")
        deviation = abs(mark_price - index_price) / index_price
        mid = (bid + ask) / Decimal("2")
        spread = (ask - bid) / mid
        if deviation > max_deviation:
            raise ValueError("mark/index deviation exceeds the configured guard")
        if spread > max_spread:
            raise ValueError("bid/ask spread exceeds the configured guard")
        entry_allowed = session_type in allowed_sessions
        return {
            "status": "success",
            "allowed": entry_allowed,
            "entry_allowed": entry_allowed,
            "valuation_allowed": True,
            "session": session_type,
            "mark_price": str(mark_price),
            "index_price": str(index_price),
            "mark_index_deviation_fraction": str(deviation),
            "spread_fraction": str(spread),
            "mark_age_ms": mark_age,
            "book_age_ms": book_age,
            "session_age_ms": session_age,
            "non_trading_session": session_type == "NO_TRADING",
            "underlying_market_closed": session_type == "NO_TRADING",
            "market_session_is_underlying_only": True,
            "perpetual_contract_trades_24x7": True,
            "contract_status": contract_status,
            "index_mode": index_mode,
            "index_mode_source": index_mode_source,
            "price_model": (
                "regular_median_mark" if session_type == "REGULAR"
                else "off_hours_orderbook_ewma"
            ),
            "additional_gap_risk_required": session_type != "REGULAR",
            "non_trading_index_rule": (
                "During regular equity hours, consume Binance markPrice/indexPrice using "
                "the official median-price model. During pre-market, after-hours, overnight "
                "or underlying NO_TRADING sessions, consume Binance indexPrice using the "
                "official Impact Mid Price + EWMA mode; never substitute stale last trades "
                "or reconstruct the index from ordinary top-of-book quotes."
            ),
            "breaches": [] if entry_allowed else ["entry_not_allowed_in_current_session"],
            "automatic_trading_allowed": False,
            "paper_only": True,
        }
    except (ValueError, ArithmeticError) as error:
        return {
            "status": "rejected", "allowed": False, "entry_allowed": False,
            "valuation_allowed": False, "reason": str(error),
            "breaches": ["tradfi_market_data_quality_failure"],
            "automatic_trading_allowed": False, "paper_only": True,
        }
