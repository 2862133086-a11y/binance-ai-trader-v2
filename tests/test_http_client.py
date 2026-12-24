import json
from email.message import Message
from urllib.error import HTTPError, URLError

import pytest

from backend.market_data.http_client import (
    RestRequestBudget,
    estimate_binance_request_weight,
    request_json,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


def no_budget():
    return None


def test_request_json_retries_rate_limit_and_returns_json(monkeypatch):
    calls, sleeps = [], []

    def opener(url, timeout):
        calls.append((url, timeout))
        if len(calls) == 1:
            headers = Message()
            headers["Retry-After"] = "0"
            raise HTTPError(url, 429, "rate limited", headers, None)
        return FakeResponse({"ok": True})

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    result = request_json("https://example.test/data", timeout=3, opener=opener, budget=None)
    assert result == {"ok": True}
    assert len(calls) == 2
    assert sleeps == []


def test_request_json_does_not_retry_http_418():
    calls = []

    def opener(url, timeout):
        calls.append(url)
        raise HTTPError(url, 418, "banned", None, None)

    with pytest.raises(HTTPError):
        request_json("https://example.test/data", timeout=3, opener=opener, budget=None)
    assert len(calls) == 1


def test_request_json_retries_server_errors_with_exponential_backoff(monkeypatch):
    calls, sleeps = [], []

    def opener(url, timeout):
        calls.append(url)
        if len(calls) < 3:
            raise HTTPError(url, 503, "unavailable", Message(), None)
        return FakeResponse([1, 2, 3])

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    assert request_json("https://example.test/data", timeout=3, opener=opener,
                        backoff_base_seconds=0.1, budget=None) == [1, 2, 3]
    assert len(calls) == 3
    assert sleeps == [0.1, 0.2]


def test_request_json_retries_network_errors(monkeypatch):
    calls, sleeps = [], []

    def opener(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise URLError("temporary network failure")
        return FakeResponse({"recovered": True})

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    assert request_json("https://example.test/data", timeout=3, opener=opener,
                        budget=None) == {"recovered": True}
    assert len(calls) == 2
    assert sleeps == [0.25]


def test_request_json_rejects_excessive_retry_after_without_sleep(monkeypatch):
    calls, sleeps = [], []

    def opener(url, timeout):
        calls.append(url)
        headers = Message()
        headers["Retry-After"] = "60"
        raise HTTPError(url, 429, "rate limited", headers, None)

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    with pytest.raises(HTTPError):
        request_json("https://example.test/data", timeout=3, opener=opener, budget=None)
    assert len(calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("kwargs", [
    {"max_retries": -1}, {"max_retries": 6}, {"max_retries": True},
    {"backoff_base_seconds": float("nan")}, {"backoff_base_seconds": float("inf")},
    {"backoff_base_seconds": -0.1}, {"backoff_base_seconds": 5.1},
])
def test_request_json_rejects_invalid_retry_configuration(kwargs):
    with pytest.raises(ValueError):
        request_json("https://example.test/data", timeout=3,
                     opener=lambda *args, **kw: FakeResponse({}), budget=None, **kwargs)


def test_request_json_fails_closed_on_malformed_retry_after(monkeypatch):
    calls, sleeps = [], []

    def opener(url, timeout):
        calls.append(url)
        headers = Message()
        headers["Retry-After"] = "not-a-date-or-delay"
        raise HTTPError(url, 429, "rate limited", headers, None)

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    with pytest.raises(HTTPError):
        request_json("https://example.test/data", timeout=3, opener=opener, budget=None)
    assert len(calls) == 1
    assert sleeps == []


def test_weight_estimator_handles_futures_depth_tiers_and_bulk_ticker():
    assert estimate_binance_request_weight("https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=20") == 2
    assert estimate_binance_request_weight("https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=100") == 5
    assert estimate_binance_request_weight("https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=500") == 10
    assert estimate_binance_request_weight("https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=1000") == 20
    assert estimate_binance_request_weight("https://fapi.binance.com/fapi/v1/ticker/24hr") == 40


def test_budget_refills_tokens_and_enforces_weight_without_real_sleep():
    now = [0.0]
    sleeps = []

    def sleep(delay):
        sleeps.append(delay)
        now[0] += delay

    budget = RestRequestBudget(requests_per_minute=60, burst=2,
                               clock=lambda: now[0], sleeper=sleep)
    budget.acquire(2)
    budget.acquire(1)
    assert sleeps == [1.0]


def test_budget_rejects_invalid_weight_and_configuration():
    budget = RestRequestBudget()
    for weight in (0, -1, True, float("nan"), float("inf"), 61):
        with pytest.raises(ValueError):
            budget.acquire(weight)
    with pytest.raises(ValueError):
        RestRequestBudget(requests_per_minute=0)


def test_budget_opens_circuit_after_repeated_429_and_recovers():
    now = [100.0]
    budget = RestRequestBudget(clock=lambda: now[0], sleeper=lambda delay: None)
    for _ in range(3):
        budget.record_response(429)
    with pytest.raises(RuntimeError, match="熔断"):
        budget.acquire(1)
    now[0] += 31
    budget.acquire(1)


def test_budget_immediately_quarantines_http_418():
    now = [5.0]
    budget = RestRequestBudget(clock=lambda: now[0], sleeper=lambda delay: None)
    budget.record_response(418)
    with pytest.raises(RuntimeError, match="熔断"):
        budget.acquire(1)
    now[0] += 121
    budget.acquire(1)


def test_request_json_charges_weight_before_each_attempt():
    class Budget:
        def __init__(self):
            self.weights = []
            self.statuses = []

        def acquire(self, weight):
            self.weights.append(weight)

        def record_response(self, status):
            self.statuses.append(status)

    budget = Budget()
    result = request_json("https://fapi.binance.com/fapi/v1/depth?symbol=BTCUSDT&limit=1000",
                          timeout=1, opener=lambda *a, **k: FakeResponse({"ok": True}),
                          budget=budget)
    assert result == {"ok": True}
    assert budget.weights == [20]
    assert budget.statuses == [200]


def test_weight_estimator_accepts_urllib_request_object():
    from urllib.request import Request

    request = Request("https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&limit=1000")
    assert estimate_binance_request_weight(request) == 5
