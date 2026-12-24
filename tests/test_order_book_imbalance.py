"""订单簿双边深度失衡分析测试。"""

import pytest

from backend.strategy.order_book_analyzer import (
    analyze_order_book,
    analyze_order_book_imbalance,
)


def test_depth_imbalance_identifies_bid_dominance():
    book = {
        "bids": [["99", "20"], ["98.8", "10"]],
        "asks": [["101", "5"], ["101.2", "5"]],
    }
    result = analyze_order_book_imbalance(book)
    assert result["status"] == "success"
    assert result["depth_bias"] == "bid_dominant"
    assert result["depth_imbalance"] == pytest.approx((2968 - 1011) / (2968 + 1011))
    assert result["interpretation"] == "snapshot_depth_only"


def test_depth_imbalance_identifies_ask_dominance():
    book = {
        "bids": [["99", "5"], ["98.8", "5"]],
        "asks": [["101", "20"], ["101.2", "10"]],
    }
    result = analyze_order_book_imbalance(book)
    assert result["depth_bias"] == "ask_dominant"
    assert result["depth_imbalance"] == pytest.approx((994 - 3034) / (994 + 3034))


def test_depth_imbalance_rejects_crossed_or_invalid_book():
    with pytest.raises(ValueError, match="交叉或锁定"):
        analyze_order_book_imbalance({
            "bids": [["101", "1"]], "asks": [["101", "1"]],
        })
    with pytest.raises(ValueError, match="depth_band_ratio"):
        analyze_order_book_imbalance({
            "bids": [["99", "1"]], "asks": [["101", "1"]],
        }, depth_band_ratio=0.1)


def test_execution_audit_includes_depth_imbalance():
    book = {
        "bids": [["99.99", "1000"], ["99.9", "1000"]],
        "asks": [["100.01", "1000"], ["100.1", "1000"]],
    }
    result = analyze_order_book(book, "long", 0.01)
    assert "depth_imbalance" in result
    assert result["depth_bias"] == "balanced"
