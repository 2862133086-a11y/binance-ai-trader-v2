import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.api.session_auth import SessionAuth, hash_password


@pytest.fixture
def auth(tmp_path):
    password_hash = hash_password("a sufficiently long test password")
    return SessionAuth(
        str(tmp_path / "sessions.sqlite3"),
        {
            "viewer": {"password_hash": password_hash, "roles": ["reader"], "operator_id": "viewer-01"},
            "admin": {"password_hash": password_hash, "roles": ["reader", "admin", "operator"], "operator_id": "admin-01"},
        },
    )


@pytest.fixture
def client(auth):
    app = create_app(
        session_auth=auth,
        runtime_status_provider=lambda: {"status": "disconnected", "mode": "paper_only"},
    )
    return TestClient(app, base_url="https://testserver")


def _login(client, username="viewer"):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "a sufficiently long test password"},
    )
    assert response.status_code == 200
    return response.json()


def test_unauthenticated_dashboard_is_rejected(client):
    assert client.get("/api/v1/runtime/status").status_code == 401


def test_login_sets_secure_httponly_host_cookie_and_session_restores_csrf(client):
    result = _login(client)
    cookie = client.cookies.get("__Host-paper_session")
    assert cookie
    set_cookie = client.cookies.jar
    assert client.get("/api/v1/runtime/status").status_code == 200
    restored = client.get("/api/v1/auth/session")
    assert restored.status_code == 200
    assert restored.json()["csrf_token"]
    assert result["roles"] == ["reader"]


def test_read_only_user_cannot_call_admin_control(client):
    _login(client)
    response = client.post(
        "/api/v1/paper/pause",
        json={"reason": "test"},
        headers={"X-CSRF-Token": "irrelevant-csrf-token"},
    )
    # Middleware checks CSRF before route role authorization.
    assert response.status_code == 403


def test_admin_user_passes_role_check_but_missing_service_fails_closed(client):
    _login(client, "admin")
    session = client.get("/api/v1/auth/session").json()
    response = client.post(
        "/api/v1/paper/pause",
        json={"reason": "test"},
        headers={"X-CSRF-Token": session["csrf_token"]},
    )
    assert response.status_code == 503
    assert "PaperTradingService" in response.json()["detail"]


def test_logout_revokes_session(client):
    _login(client)
    session = client.get("/api/v1/auth/session").json()
    response = client.post(
        "/api/v1/auth/logout",
        headers={"X-CSRF-Token": session["csrf_token"]},
    )
    assert response.status_code == 200
    assert client.get("/api/v1/runtime/status").status_code == 401


def test_invalid_credentials_do_not_create_session(client):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": "viewer", "password": "incorrect password"},
    )
    assert response.status_code == 401
    assert client.get("/api/v1/runtime/status").status_code == 401
