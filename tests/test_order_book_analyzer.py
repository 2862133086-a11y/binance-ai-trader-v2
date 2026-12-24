import pytest

from backend.strategy.order_book_analyzer import analyze_order_book


def make_book(
    bids=None,
    asks=None,
):
    return {
        "bids": bids or [
            ["99.99", "100"],
            ["99.50", "100"],
        ],
        "asks": asks or [
            ["100.01", "100"],
            ["100.50", "100"],
        ],
    }


def test_order_book_allows_liquid_long_execution():
    result = analyze_order_book(
        make_book(),
        side="long",
        quantity=1,
    )

    assert result["allowed"] is True
    assert result["best_bid"] == 99.99
    assert result["best_ask"] == 100.01
    assert result["estimated_slippage_ratio"] == 0
    assert result["depth_value"] >= result["required_depth_value"]


def test_order_book_allows_liquid_short_execution():
    result = analyze_order_book(
        make_book(),
        side="short",
        quantity=1,
    )

    assert result["allowed"] is True
    assert result["estimated_fill_price"] == 99.99


def test_order_book_rejects_wide_spread():
    book = make_book(
        bids=[["99", "1000"]],
        asks=[["101", "1000"]],
    )

    result = analyze_order_book(
        book,
        side="long",
        quantity=1,
    )

    assert result["allowed"] is False
    assert any("价差" in reason for reason in result["reason"])


def test_order_book_rejects_excessive_market_slippage():
    book = make_book(
        bids=[["99.99", "1000"]],
        asks=[
            ["100.01", "0.1"],
            ["101", "1000"],
        ],
    )

    result = analyze_order_book(
        book,
        side="long",
        quantity=1,
    )

    assert result["allowed"] is False
    assert any("滑点" in reason for reason in result["reason"])


def test_order_book_rejects_insufficient_near_price_depth():
    book = make_book(
        bids=[["99.99", "0.1"]],
        asks=[["100.01", "1"]],
    )

    result = analyze_order_book(
        book,
        side="long",
        quantity=1,
    )

    assert result["allowed"] is False
    assert any("深度不足" in reason for reason in result["reason"])


def test_order_book_rejects_insufficient_quantity_to_fill():
    book = make_book(
        bids=[["99.99", "100"]],
        asks=[["100.01", "0.1"]],
    )

    result = analyze_order_book(
        book,
        side="long",
        quantity=1,
    )

    assert result["allowed"] is False
    assert "可用深度不足" in result["reason"]


def test_altcoin_uses_stricter_spread_limit():
    book = make_book(
        bids=[["99.91", "1000"]],
        asks=[["100.09", "1000"]],
    )

    normal = analyze_order_book(
        book,
        side="long",
        quantity=1,
        is_altcoin=False,
    )
    altcoin = analyze_order_book(
        book,
        side="long",
        quantity=1,
        is_altcoin=True,
    )

    assert normal["allowed"] is True
    assert altcoin["allowed"] is False


@pytest.mark.parametrize(
    "book",
    [
        None,
        {},
        {"bids": [], "asks": [["100", "1"]]},
        {"bids": [["99", "1"]], "asks": []},
        {"bids": [["101", "1"]], "asks": [["100", "1"]]},
        {"bids": [["99", "1"], ["99", "2"]], "asks": [["100", "1"]]},
        {"bids": [["99", "nan"]], "asks": [["100", "1"]]},
        {"bids": [["99", True]], "asks": [["100", "1"]]},
    ],
)
def test_invalid_order_book_is_rejected(book):
    with pytest.raises(ValueError):
        analyze_order_book(
            book,
            side="long",
            quantity=1,
        )


@pytest.mark.parametrize(
    "side,quantity,is_altcoin",
    [
        ("buy", 1, False),
        ("long", 0, False),
        ("long", True, False),
        ("long", 1, 1),
    ],
)
def test_invalid_order_book_analysis_arguments_are_rejected(
    side,
    quantity,
    is_altcoin,
):
    with pytest.raises(ValueError):
        analyze_order_book(
            make_book(),
            side=side,
            quantity=quantity,
            is_altcoin=is_altcoin,
        )
