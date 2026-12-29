import base64
import hashlib
import secrets
from fastapi.testclient import TestClient
from backend.api.auth import AuthManager

TEST_PASSWORD = "paper-test-only-password"


def _encode(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def make_auth_manager():
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(TEST_PASSWORD.encode(), salt=salt, n=16384, r=8, p=1, dklen=32, maxmem=64*1024*1024)
    encoded = f"scrypt$16384$8$1${_encode(salt)}${_encode(digest)}"
    return AuthManager(encoded, secrets.token_urlsafe(48))


def make_authenticated_client(app):
    client = TestClient(app, base_url="https://testserver")
    response = client.post("/api/v1/auth/login", json={"password": TEST_PASSWORD}, headers={"Origin": "https://testserver"})
    assert response.status_code == 200, response.text
    client.headers.update({"X-CSRF-Token": response.json()["csrf_token"], "Origin": "https://testserver"})
    return client
