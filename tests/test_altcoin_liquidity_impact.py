import pytest

from backend.strategy.altcoin_liquidity_impact import evaluate_order_book_impact


def book(timestamp=100000, bid_qty="100", ask_qty="100", second_qty="50"):
    return {
        "symbol": "DOGEUSDT",
        "timestamp": timestamp,
        "last_update_id": 1,
        "bids": [["99.9", bid_qty], ["99.8", second_qty]],
        "asks": [["100.1", ask_qty], ["100.2", second_qty]],
    }


def test_impact_estimates_buy_and_sell_from_displayed_levels():
    result = evaluate_order_book_impact(
        book(), notionals=[100, 500], now_ms=100000, max_age_seconds=90,
    )
    assert result["status"] == "success"
    assert result["quality"] == "unrated"
    small = result["impact_by_notional"][0]
    assert small["buy"]["complete"] is True
    assert small["sell"]["complete"] is True
    assert small["buy"]["slippage_bps"] > 0
    assert small["sell"]["slippage_bps"] > 0
    assert result["trading_enabled"] is False


def test_notional_beyond_displayed_depth_is_not_extrapolated():
    result = evaluate_order_book_impact(
        book(bid_qty="0.01", ask_qty="0.01", second_qty="0.01"),
        notionals=[5000], now_ms=100000,
    )
    row = result["impact_by_notional"][0]
    assert row["buy"]["complete"] is False
    assert row["buy"]["slippage_bps"] is None
    assert row["buy"]["unfilled_quote_usdt"] > 0


def test_stale_book_fails_closed():
    result = evaluate_order_book_impact(
        book(timestamp=1), now_ms=100000, max_age_seconds=90,
    )
    assert result["status"] == "stale_data"
    assert result["quality"] == "unrated"
    assert result["impact_by_notional"] == []


@pytest.mark.parametrize("notionals", [[], [0], [-1], [True], [float("nan")], [1, 1], [1] * 9])
def test_invalid_notionals_rejected(notionals):
    with pytest.raises(ValueError):
        evaluate_order_book_impact(book(), notionals=notionals, now_ms=100000)


def test_crossed_or_invalid_book_rejected():
    payload = book()
    payload["asks"][0][0] = "99"
    with pytest.raises(ValueError):
        evaluate_order_book_impact(payload, now_ms=100000)
