"""Authentication and CSRF regression tests for the Paper API."""
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from backend.api.auth import AuthManager, LoginAttemptLimiter
from backend.api.app import _login_client_key

from backend.api.app import create_app
from tests.auth_helpers import TEST_PASSWORD, make_auth_manager, make_authenticated_client
from tests.test_api import FakeService


def make_client(*, base_url="https://testserver"):
    return TestClient(
        create_app(service=FakeService(), auth_manager=make_auth_manager(), write_allowed_origin="https://testserver", authentication_required=True),
        base_url=base_url,
    )


def test_private_reads_require_authentication():
    client = make_client()
    for path in (
        "/api/v1/runtime/status",
        "/api/v1/paper/account",
        "/api/v1/paper/orders",
        "/api/v1/market-data/health",
    ):
        assert client.get(path).status_code == 401


def test_operator_writes_require_authentication():
    client = make_client()
    response = client.post("/api/v1/paper/pause", json={"reason": "unauthenticated"})
    assert response.status_code == 401


def test_login_success_and_session_restore():
    client = make_client()
    response = client.post(
        "/api/v1/auth/login",
        json={"password": TEST_PASSWORD},
        headers={"Origin": "https://testserver"},
    )
    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["csrf_token"]
    cookie = response.headers.get("set-cookie", "")
    assert "__Host-paper_session=" in cookie
    assert "httponly" in cookie.lower()
    assert "secure" in cookie.lower()
    assert "samesite=lax" in cookie.lower()
    session = client.get("/api/v1/auth/session")
    assert session.status_code == 200
    assert session.json()["authenticated"] is True
    assert session.json()["csrf_token"] == response.json()["csrf_token"]


def test_wrong_password_is_rejected():
    client = make_client()
    response = client.post(
        "/api/v1/auth/login",
        json={"password": "definitely-not-the-password"},
        headers={"Origin": "https://testserver"},
    )
    assert response.status_code == 401


def test_login_rejects_wrong_origin_and_plain_http():
    https_client = make_client()
    wrong_origin = https_client.post(
        "/api/v1/auth/login",
        json={"password": TEST_PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert wrong_origin.status_code == 403

    http_client = make_client(base_url="http://testserver")
    insecure = http_client.post(
        "/api/v1/auth/login",
        json={"password": TEST_PASSWORD},
        headers={"Origin": "http://testserver"},
    )
    assert insecure.status_code == 403


def test_write_requires_valid_csrf_token():
    client = make_authenticated_client(
        create_app(service=FakeService(), auth_manager=make_auth_manager(), write_allowed_origin="https://testserver", authentication_required=True)
    )
    del client.headers["X-CSRF-Token"]
    missing = client.post("/api/v1/paper/pause", json={"reason": "missing csrf"})
    assert missing.status_code == 403

    client.headers["X-CSRF-Token"] = "incorrect-csrf-token-value"
    invalid = client.post("/api/v1/paper/pause", json={"reason": "bad csrf"})
    assert invalid.status_code == 403


def test_logout_revokes_existing_session():
    client = make_authenticated_client(
        create_app(service=FakeService(), auth_manager=make_auth_manager(), write_allowed_origin="https://testserver", authentication_required=True)
    )
    before = client.get("/api/v1/paper/account")
    assert before.status_code == 200

    logout = client.post("/api/v1/auth/logout", json={})
    assert logout.status_code == 200
    assert logout.json()["authenticated"] is False

    assert client.get("/api/v1/auth/session").json()["authenticated"] is False
    assert client.get("/api/v1/paper/account").status_code == 401


def test_login_attempts_are_rate_limited():
    client = make_client()
    for _ in range(5):
        response = client.post(
            "/api/v1/auth/login",
            json={"password": "wrong-password"},
            headers={"Origin": "https://testserver"},
        )
        assert response.status_code == 401

    blocked = client.post(
        "/api/v1/auth/login",
        json={"password": TEST_PASSWORD},
        headers={"Origin": "https://testserver"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


def test_oversized_login_password_is_not_echoed():
    client = make_client()
    sentinel = "PASSWORD-LEAK-CHECK-DO-NOT-REVEAL-" + "X" * 1100
    response = client.post(
        "/api/v1/auth/login",
        json={"password": sentinel},
        headers={"Origin": "https://testserver"},
    )
    assert response.status_code == 422
    assert sentinel not in response.text
    assert "PASSWORD-LEAK-CHECK-DO-NOT-REVEAL-" not in response.text


def test_login_limiter_is_atomic_under_concurrency():
    limiter = LoginAttemptLimiter(max_failures=5, window_seconds=900)
    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(lambda _: limiter.allow_attempt("same-client"), range(100)))
    assert sum(1 for allowed, _ in results if allowed) == 5
    assert all(retry >= 1 for allowed, retry in results if not allowed)


def test_unknown_api_routes_are_protected_by_default():
    client = make_client()
    assert client.get("/api/v1/future/unregistered-route").status_code == 401


def test_api_responses_are_not_cached_after_authentication():
    client = make_authenticated_client(create_app(
        service=FakeService(), auth_manager=make_auth_manager(),
        write_allowed_origin="https://testserver", authentication_required=True,
    ))
    response = client.get("/api/v1/auth/session")
    assert response.headers["cache-control"].startswith("no-store")


def test_authentication_required_rejects_missing_manager():
    import pytest
    with pytest.raises(ValueError):
        create_app(authentication_required=True)


def test_oversized_login_body_is_rejected_before_password_validation():
    client = make_client()
    response = client.post(
        "/api/v1/auth/login",
        content=b"x" * 9000,
        headers={"Origin": "https://testserver", "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.headers["cache-control"].startswith("no-store")


def test_password_hash_rejects_weaker_scrypt_parameters():
    import pytest
    with pytest.raises(ValueError):
        AuthManager("scrypt$16384$1$1$MDEyMzQ1Njc4OWFiY2RlZg$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "x" * 48)


def test_chunked_login_body_is_rejected_when_stream_exceeds_limit():
    client = make_client()
    chunks = iter([b'{"password":"', b"x" * 9000, b'"}'])
    response = client.post(
        "/api/v1/auth/login",
        content=chunks,
        headers={"Origin": "https://testserver", "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_api_rate_limit_runs_before_authentication_rejection():
    app = create_app(
        service=FakeService(), auth_manager=make_auth_manager(),
        write_allowed_origin="https://testserver", authentication_required=True,
        rate_limit_requests_per_window=1,
    )
    client = TestClient(app, base_url="https://testserver")
    first = client.get("/api/v1/paper/account")
    second = client.get("/api/v1/paper/account")
    assert first.status_code == 401
    assert second.status_code == 429
    assert second.headers["cache-control"] == "no-store"


def test_login_client_ip_uses_forwarded_header_only_from_trusted_proxy():
    from types import SimpleNamespace

    trusted_request = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-for": "192.0.2.10, 198.51.100.24"},
    )
    assert _login_client_key(trusted_request, {"127.0.0.1"}) == "198.51.100.24"

    untrusted_request = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.5"),
        headers={"x-forwarded-for": "198.51.100.24"},
    )
    assert _login_client_key(untrusted_request, {"127.0.0.1"}) == "203.0.113.5"
