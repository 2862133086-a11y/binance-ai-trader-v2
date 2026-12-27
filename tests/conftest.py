import base64
import hashlib

import pytest
from fastapi.testclient import TestClient

from backend.api.auth import OwnerAuthManager, parse_password_hash


TEST_PASSWORD = "correct horse battery staple"


@pytest.fixture
def auth_manager():
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(
        TEST_PASSWORD.encode(), salt=salt, n=2**14, r=8, p=1, dklen=64,
    )
    def encode(value):
        return base64.urlsafe_b64encode(value).decode().rstrip("=")
    encoded = "scrypt$16384$8$1$" + encode(salt) + "$" + encode(digest)
    return OwnerAuthManager(parse_password_hash(encoded), b"test-session-secret-" * 4)


@pytest.fixture
def authenticated_client_factory(auth_manager):
    def create(app):
        client = TestClient(app, base_url="https://testserver")
        response = client.post(
            "/api/v1/auth/login",
            headers={"Origin": "https://testserver"},
            json={"password": TEST_PASSWORD},
        )
        assert response.status_code == 200, response.text
        client.headers.update({
            "Origin": "https://testserver",
            "X-CSRF-Token": response.json()["csrf_token"],
        })
        return client
    return create
