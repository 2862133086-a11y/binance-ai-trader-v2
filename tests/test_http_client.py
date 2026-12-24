import json
from email.message import Message
from urllib.error import HTTPError, URLError

import pytest

from backend.market_data.http_client import request_json


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


def test_request_json_retries_rate_limit_and_returns_json(monkeypatch):
    calls = []
    sleeps = []

    def opener(url, timeout):
        calls.append((url, timeout))
        if len(calls) == 1:
            headers = Message()
            headers["Retry-After"] = "0"
            raise HTTPError(url, 429, "rate limited", headers, None)
        return FakeResponse({"ok": True})

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    result = request_json("https://example.test/data", timeout=3, opener=opener)

    assert result == {"ok": True}
    assert len(calls) == 2
    assert sleeps == []


def test_request_json_does_not_retry_http_418():
    calls = []

    def opener(url, timeout):
        calls.append(url)
        raise HTTPError(url, 418, "banned", None, None)

    with pytest.raises(HTTPError):
        request_json("https://example.test/data", timeout=3, opener=opener)
    assert len(calls) == 1


def test_request_json_retries_server_errors_with_exponential_backoff(monkeypatch):
    calls = []
    sleeps = []

    def opener(url, timeout):
        calls.append(url)
        if len(calls) < 3:
            raise HTTPError(url, 503, "unavailable", Message(), None)
        return FakeResponse([1, 2, 3])

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    assert request_json(
        "https://example.test/data",
        timeout=3,
        opener=opener,
        backoff_base_seconds=0.1,
    ) == [1, 2, 3]
    assert len(calls) == 3
    assert sleeps == [0.1, 0.2]


def test_request_json_retries_network_errors(monkeypatch):
    calls = []
    sleeps = []

    def opener(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise URLError("temporary network failure")
        return FakeResponse({"recovered": True})

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    assert request_json("https://example.test/data", timeout=3, opener=opener) == {
        "recovered": True
    }
    assert len(calls) == 2
    assert sleeps == [0.25]


def test_request_json_rejects_excessive_retry_after_without_sleep(monkeypatch):
    calls = []
    sleeps = []

    def opener(url, timeout):
        calls.append(url)
        headers = Message()
        headers["Retry-After"] = "60"
        raise HTTPError(url, 429, "rate limited", headers, None)

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    with pytest.raises(HTTPError):
        request_json("https://example.test/data", timeout=3, opener=opener)
    assert len(calls) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_retries": -1},
        {"max_retries": 6},
        {"max_retries": True},
        {"backoff_base_seconds": float("nan")},
        {"backoff_base_seconds": float("inf")},
        {"backoff_base_seconds": -0.1},
        {"backoff_base_seconds": 5.1},
    ],
)
def test_request_json_rejects_invalid_retry_configuration(kwargs):
    with pytest.raises(ValueError):
        request_json(
            "https://example.test/data",
            timeout=3,
            opener=lambda *args, **kw: FakeResponse({}),
            **kwargs,
        )


def test_request_json_fails_closed_on_malformed_retry_after(monkeypatch):
    calls = []
    sleeps = []

    def opener(url, timeout):
        calls.append(url)
        headers = Message()
        headers["Retry-After"] = "not-a-date-or-delay"
        raise HTTPError(url, 429, "rate limited", headers, None)

    monkeypatch.setattr("backend.market_data.http_client.time.sleep", sleeps.append)
    with pytest.raises(HTTPError):
        request_json("https://example.test/data", timeout=3, opener=opener)
    assert len(calls) == 1
    assert sleeps == []
