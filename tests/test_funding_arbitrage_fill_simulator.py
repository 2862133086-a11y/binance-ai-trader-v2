import pytest

from backend.trading.funding_arbitrage_fill_simulator import simulate_market_order


def book(timestamp=10_000):
    return {
        "timestamp_ms": timestamp,
        "bids": [["99.9", "1.0"], ["99.8", "2.0"], ["99.7", "3.0"]],
        "asks": [["100.1", "1.0"], ["100.2", "2.0"], ["100.3", "3.0"]],
    }


def test_buy_consumes_ask_depth_and_returns_vwap():
    result = simulate_market_order(
        book(),
        side="BUY",
        notional_usdt=150,
        now_ms=10_100,
        max_slippage_bps=30,
    )

    assert result["status"] == "filled"
    assert result["average_fill_price"] > 100.1
    assert result["levels_used"] == 2
    assert result["fill_ratio"] == pytest.approx(1.0)
    assert result["filled_quantity"] == pytest.approx(150 / 100.0)


def test_sell_consumes_bid_depth_and_returns_vwap():
    result = simulate_market_order(
        book(),
        side="SELL",
        notional_usdt=150,
        now_ms=10_100,
        max_slippage_bps=30,
    )

    assert result["status"] == "filled"
    assert result["average_fill_price"] < 99.9
    assert result["levels_used"] == 2
    assert result["filled_notional_usdt"] > 0


def test_depth_shortage_returns_partial_fill_not_fake_full_fill():
    shallow = {
        "timestamp_ms": 10_000,
        "bids": [["99.9", "0.1"]],
        "asks": [["100.1", "0.1"]],
    }
    result = simulate_market_order(
        shallow,
        side="BUY",
        notional_usdt=100,
        now_ms=10_001,
    )

    assert result["status"] == "partial"
    assert 0 < result["fill_ratio"] < 1
    assert result["unfilled_quantity"] > 0


def test_slippage_cap_stops_consuming_deep_levels():
    snapshot = {
        "timestamp_ms": 10_000,
        "bids": [["99.9", "1"], ["99.0", "5"]],
        "asks": [["100.1", "0.01"], ["101.0", "5"]],
    }
    result = simulate_market_order(
        snapshot,
        side="BUY",
        notional_usdt=100,
        now_ms=10_001,
        max_slippage_bps=20,
    )

    assert result["status"] == "partial"
    assert result["levels_used"] == 1
    assert result["average_fill_price"] == pytest.approx(100.1)


@pytest.mark.parametrize(
    "snapshot,now,expected",
    [
        (book(timestamp=8_000), 10_000, "订单簿数据已过期"),
        (book(timestamp=10_001), 10_000, "订单簿时间戳位于未来"),
        (
            {
                "timestamp_ms": 10_000,
                "bids": [["100.2", "1"]],
                "asks": [["100.1", "1"]],
            },
            10_001,
            "订单簿交叉或锁定",
        ),
    ],
)
def test_stale_future_or_crossed_book_fails_closed(snapshot, now, expected):
    result = simulate_market_order(
        snapshot,
        side="BUY",
        notional_usdt=50,
        now_ms=now,
    )
    assert result["status"] == "rejected"
    assert expected in result["reason"]


def test_invalid_depth_order_and_numeric_values_are_rejected():
    invalid = book()
    invalid["asks"] = [["100.1", "1"], ["100.0", "2"]]
    result = simulate_market_order(
        invalid,
        side="BUY",
        notional_usdt=50,
        now_ms=10_001,
    )
    assert result["status"] == "rejected"
    assert "严格递增" in result["reason"]

    invalid = book()
    invalid["bids"][0][1] = "nan"
    result = simulate_market_order(
        invalid,
        side="SELL",
        notional_usdt=50,
        now_ms=10_001,
    )
    assert result["status"] == "rejected"
    assert "价格或数量无效" in result["reason"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"side": "BUY", "notional_usdt": True, "now_ms": 10_001},
        {"side": "buy", "notional_usdt": 50, "now_ms": 10_001},
        {"side": "BUY", "notional_usdt": 50, "now_ms": True},
        {"side": "BUY", "notional_usdt": 50, "now_ms": 10_001, "max_levels": 0},
        {"side": "BUY", "notional_usdt": 50, "now_ms": 10_001, "max_slippage_bps": float("nan")},
    ],
)
def test_invalid_simulation_parameters_are_rejected(kwargs):
    result = simulate_market_order(book(), **kwargs)
    assert result["status"] == "rejected"



def test_extreme_finite_prices_do_not_overflow_mid_price():
    snapshot = {
        "timestamp_ms": 10_000,
        "bids": [[1.0e308, 1.0]],
        "asks": [[1.1e308, 1.0]],
    }
    result = simulate_market_order(
        snapshot,
        side="BUY",
        notional_usdt=1.0e307,
        now_ms=10_001,
        max_slippage_bps=500,
    )
    assert result["status"] == "filled"
    assert result["mid_price"] == pytest.approx(1.05e308)
    assert result["average_fill_price"] == pytest.approx(1.1e308)


def test_unrepresentable_target_quantity_fails_closed():
    snapshot = {
        "timestamp_ms": 10_000,
        "bids": [[0.5e-308, 1.0]],
        "asks": [[1.0e-308, 1.0]],
    }
    result = simulate_market_order(
        snapshot,
        side="BUY",
        notional_usdt=1.0e308,
        now_ms=10_001,
        max_slippage_bps=500,
    )
    assert result["status"] == "rejected"
    assert "目标数量或价差" in result["reason"]


def test_extremely_large_integer_slippage_cap_is_rejected_without_raising():
    result = simulate_market_order(
        book(),
        side="BUY",
        notional_usdt=50,
        now_ms=10_001,
        max_slippage_bps=10**1000,
    )
    assert result["status"] == "rejected"
    assert "最大允许滑点" in result["reason"]



def test_arrival_latency_adds_adverse_price_impact_and_reports_assumptions():
    result = simulate_market_order(
        book(),
        side="BUY",
        notional_usdt=50,
        now_ms=10_100,
        arrival_latency_ms=200,
        latency_slippage_bps_per_100ms=2.0,
    )
    assert result["status"] == "filled"
    assert result["effective_book_age_ms"] == 300
    assert result["latency_adverse_move_bps"] == pytest.approx(4.0)
    assert result["average_fill_price"] > 100.1
    assert "不是实测队列" in result["warning"]


def test_arrival_latency_can_make_snapshot_stale_and_fail_closed():
    result = simulate_market_order(
        book(timestamp=10_000),
        side="BUY",
        notional_usdt=50,
        now_ms=10_000,
        max_age_ms=100,
        arrival_latency_ms=101,
    )
    assert result["status"] == "rejected"
    assert "计入订单到达延迟" in result["reason"]


def test_pre_arrival_depth_consumption_reduces_fillable_quantity():
    result = simulate_market_order(
        book(),
        side="BUY",
        notional_usdt=150,
        now_ms=10_100,
        max_slippage_bps=31,
        pre_arrival_depth_consumption_fraction=0.8,
    )
    assert result["status"] == "partial"
    assert result["filled_quantity"] == pytest.approx(1.2)
    assert result["pre_arrival_depth_consumption_fraction"] == 0.8


@pytest.mark.parametrize(
    "kwargs",
    [
        {"arrival_latency_ms": True},
        {"arrival_latency_ms": 30_001},
        {"latency_slippage_bps_per_100ms": float("inf")},
        {"latency_slippage_bps_per_100ms": -1},
        {"pre_arrival_depth_consumption_fraction": 1.0},
        {"pre_arrival_depth_consumption_fraction": float("nan")},
    ],
)
def test_invalid_latency_and_depth_assumptions_are_rejected(kwargs):
    result = simulate_market_order(
        book(), side="BUY", notional_usdt=50, now_ms=10_001, **kwargs
    )
    assert result["status"] == "rejected"



def test_limit_order_cancel_race_can_fill_order_after_cancel_request():
    from backend.trading.funding_arbitrage_fill_simulator import (
        simulate_limit_order_queue,
    )

    result = simulate_limit_order_queue(
        book(),
        side="BUY",
        limit_price=99.9,
        order_quantity=0.5,
        queue_ahead_quantity=1.0,
        aggressive_trade_quantity_before_cancel=1.2,
        cancel_latency_ms=100,
        aggressive_trade_quantity_during_cancel=0.4,
        now_ms=10_100,
    )
    assert result["status"] == "filled"
    assert result["filled_before_cancel"] == pytest.approx(0.2)
    assert result["cancel_race_fill_quantity"] == pytest.approx(0.3)
    assert result["remaining_quantity"] == 0


def test_limit_order_queue_can_cancel_without_fill_when_queue_not_consumed():
    from backend.trading.funding_arbitrage_fill_simulator import (
        simulate_limit_order_queue,
    )

    result = simulate_limit_order_queue(
        book(),
        side="SELL",
        limit_price=100.1,
        order_quantity=0.5,
        queue_ahead_quantity=1.0,
        aggressive_trade_quantity_before_cancel=0.4,
        cancel_latency_ms=100,
        aggressive_trade_quantity_during_cancel=0.3,
        now_ms=10_100,
    )
    assert result["status"] == "cancelled"
    assert result["filled_quantity"] == 0
    assert result["queue_remaining_at_cancel"] == pytest.approx(0.6)


def test_limit_order_queue_rejects_invalid_price_and_zero_latency_race():
    from backend.trading.funding_arbitrage_fill_simulator import (
        simulate_limit_order_queue,
    )

    wrong_level = simulate_limit_order_queue(
        book(),
        side="BUY",
        limit_price=100.1,
        order_quantity=0.5,
        queue_ahead_quantity=0,
        aggressive_trade_quantity_before_cancel=1,
        cancel_latency_ms=10,
        now_ms=10_100,
    )
    impossible_race = simulate_limit_order_queue(
        book(),
        side="BUY",
        limit_price=99.9,
        order_quantity=0.5,
        queue_ahead_quantity=0,
        aggressive_trade_quantity_before_cancel=0,
        cancel_latency_ms=0,
        aggressive_trade_quantity_during_cancel=0.1,
        now_ms=10_100,
    )
    assert wrong_level["status"] == "rejected"
    assert impossible_race["status"] == "rejected"



def test_cancel_acknowledgement_latency_counts_against_book_freshness():
    from backend.trading.funding_arbitrage_fill_simulator import (
        simulate_limit_order_queue,
    )

    result = simulate_limit_order_queue(
        book(timestamp=10_000),
        side="BUY",
        limit_price=99.9,
        order_quantity=0.5,
        queue_ahead_quantity=0,
        aggressive_trade_quantity_before_cancel=0,
        cancel_latency_ms=100,
        now_ms=10_000,
        max_age_ms=99,
    )
    assert result["status"] == "rejected"
    assert "撤单确认延迟" in result["reason"]



def test_limit_order_cancel_race_can_leave_a_partial_cancelled_fill():
    from backend.trading.funding_arbitrage_fill_simulator import (
        simulate_limit_order_queue,
    )

    result = simulate_limit_order_queue(
        book(),
        side="BUY",
        limit_price=99.9,
        order_quantity=0.5,
        queue_ahead_quantity=1.0,
        aggressive_trade_quantity_before_cancel=1.2,
        cancel_latency_ms=100,
        aggressive_trade_quantity_during_cancel=0.1,
        now_ms=10_100,
    )
    assert result["status"] == "partial_cancelled"
    assert result["filled_before_cancel"] == pytest.approx(0.2)
    assert result["cancel_race_fill_quantity"] == pytest.approx(0.1)
    assert result["remaining_quantity"] == pytest.approx(0.2)
