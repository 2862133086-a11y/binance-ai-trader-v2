import pytest

from backend.market_data.latency_metrics import LatencyMetrics


def test_market_data_latency_and_clock_skew_are_reported():
    metrics = LatencyMetrics(max_samples=10)
    metrics.record_market_data("btcusdt", 1000, received_time_ms=1125)
    metrics.record_market_data("BTCUSDT", 2000, received_time_ms=1990)
    result = metrics.snapshot()["market_data_event_to_receive"]["BTCUSDT"]
    assert result["count"] == 2
    assert result["p50_ms"] == 125
    assert result["clock_skew_count"] == 1


def test_ai_latency_uses_provider_model_and_status():
    metrics = LatencyMetrics()
    metrics.record_ai_request("OpenAI", 850.5, model="gpt-test", status="success")
    metrics.record_ai_request("OpenAI", 1200, model="gpt-test", status="timeout")
    result = metrics.snapshot()["ai_request_latency"]["openai:gpt-test"]
    assert result["p50_ms"] == 850.5
    assert result["p95_ms"] == 1200
    assert result["statuses"] == {"success": 1, "timeout": 1}


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "1"])
def test_invalid_latency_values_are_rejected(value):
    metrics = LatencyMetrics()
    with pytest.raises(ValueError):
        metrics.record_ai_request("openai", value)


def test_sample_limit_is_bounded():
    metrics = LatencyMetrics(max_samples=10)
    for value in range(20):
        metrics.record_ai_request("openai", value)
    assert metrics.snapshot()["ai_request_latency"]["openai:unknown"]["count"] == 10
