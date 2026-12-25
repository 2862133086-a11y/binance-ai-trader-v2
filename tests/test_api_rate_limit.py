import pytest

from backend.api.rate_limit import InMemoryTokenBucketRateLimiter


def test_token_bucket_enforces_capacity_and_refills_over_time():
    now = [0.0]
    limiter = InMemoryTokenBucketRateLimiter(
        requests_per_window=2,
        window_seconds=10,
        clock=lambda: now[0],
    )

    assert limiter.allow("127.0.0.1") == (True, 0.0)
    assert limiter.allow("127.0.0.1") == (True, 0.0)
    allowed, retry_after = limiter.allow("127.0.0.1")
    assert allowed is False
    assert retry_after == pytest.approx(5.0)

    now[0] = 5.0
    assert limiter.allow("127.0.0.1") == (True, 0.0)


def test_token_bucket_bounds_client_state_and_reclaims_expired_clients():
    now = [0.0]
    limiter = InMemoryTokenBucketRateLimiter(
        requests_per_window=1,
        window_seconds=10,
        max_clients=1,
        clock=lambda: now[0],
    )

    assert limiter.allow("client-a") == (True, 0.0)
    allowed, retry_after = limiter.allow("client-b")
    assert allowed is False
    assert retry_after == 10

    now[0] = 10.0
    assert limiter.allow("client-b") == (True, 0.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"requests_per_window": 0},
        {"requests_per_window": True},
        {"window_seconds": 0},
        {"window_seconds": float("inf")},
        {"max_clients": 0},
        {"max_clients": True},
    ],
)
def test_token_bucket_rejects_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        InMemoryTokenBucketRateLimiter(**kwargs)
