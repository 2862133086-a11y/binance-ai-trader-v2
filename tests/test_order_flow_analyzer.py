import pytest

from backend.strategy.order_flow_analyzer import analyze_aggressive_order_flow


def _events():
    return [
        {"symbol": "BTCUSDT", "trade_id": 1, "timestamp_ms": 1000,
         "price": "100", "quantity": "3", "buyer_is_maker": False},
        {"symbol": "BTCUSDT", "trade_id": 2, "timestamp_ms": 1001,
         "price": "100", "quantity": "1", "buyer_is_maker": True},
        {"symbol": "BTCUSDT", "trade_id": 3, "timestamp_ms": 1002,
         "price": "101", "quantity": "2", "buyer_is_maker": False},
    ]


def test_order_flow_detects_aggressive_buy_pressure():
    result = analyze_aggressive_order_flow(_events(), symbol="BTCUSDT")
    assert result["status"] == "success"
    assert result["pressure"] == "aggressive_buy_pressure"
    assert result["signed_notional_imbalance"] > 0.2
    assert result["executable_signal"] is False
    assert result["rpi_volume_separation_available"] is False


def test_order_flow_adds_only_post_hoc_absorption_context():
    result = analyze_aggressive_order_flow(
        _events(), symbol="BTCUSDT", price_change_pct=-0.2,
    )
    assert result["post_hoc_absorption_context"] == "buy_pressure_absorbed_or_supply_overhang"
    assert result["lookahead_safe"] is False


@pytest.mark.parametrize("events", [
    [], [_events()[0]],
    [_events()[0], {**_events()[1], "trade_id": 1}],
    [_events()[1], _events()[0]],
    [{**_events()[0], "buyer_is_maker": 1}, _events()[1]],
    [{**_events()[0], "price": "NaN"}, _events()[1]],
    [{**_events()[0], "symbol": "ETHUSDT"}, _events()[1]],
    [_events()[0], {**_events()[1], "symbol": "ETHUSDT"}],
])
def test_order_flow_rejects_invalid_or_nonchronological_events(events):
    assert analyze_aggressive_order_flow(events)["status"] == "error"


def test_order_flow_rejects_invalid_threshold_and_post_hoc_return():
    assert analyze_aggressive_order_flow(_events(), imbalance_threshold=float("nan"))["status"] == "error"
    assert analyze_aggressive_order_flow(_events(), price_change_pct=101)["status"] == "error"
