import base64
import hashlib

import pytest

from backend.api.auth import (
    AuthenticationConfigurationError,
    OwnerAuthManager,
    load_auth_configuration,
    parse_password_hash,
    verify_password,
)


def encoded_hash(password="correct horse battery staple"):
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=64)
    b64 = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
    return "scrypt$16384$8$1$" + b64(salt) + "$" + b64(digest)


def test_password_hash_is_parsed_and_verified_without_exposing_material():
    parsed = parse_password_hash(encoded_hash())
    assert verify_password("correct horse battery staple", parsed)
    assert not verify_password("wrong password", parsed)


@pytest.mark.parametrize("value", ["", "sha256$bad", "scrypt$1024$8$1$YWFh$YWFh"])
def test_invalid_password_hash_fails_closed(value):
    with pytest.raises(AuthenticationConfigurationError):
        parse_password_hash(value)


def test_auth_configuration_requires_both_values():
    with pytest.raises(AuthenticationConfigurationError):
        load_auth_configuration({})
    parsed, secret = load_auth_configuration({
        "AUTH_PASSWORD_HASH": encoded_hash(),
        "AUTH_SESSION_SECRET": "s" * 64,
    })
    assert parsed.n == 16384
    assert len(secret) == 64


def test_owner_session_login_authenticate_and_logout():
    parsed = parse_password_hash(encoded_hash())
    manager = OwnerAuthManager(parsed, b"s" * 64)
    assert manager.login("incorrect", "127.0.0.1") is None
    result = manager.login("correct horse battery staple", "127.0.0.1")
    assert result is not None
    token, csrf, expires_at = result
    session = manager.authenticate(token)
    assert session is not None
    assert session.subject == "owner"
    assert session.csrf_token == csrf
    assert expires_at > 0
    manager.logout(token)
    assert manager.authenticate(token) is None


def test_login_throttling_blocks_after_five_failures():
    parsed = parse_password_hash(encoded_hash())
    manager = OwnerAuthManager(parsed, b"s" * 64)
    for _ in range(5):
        assert manager.login("wrong", "198.51.100.2") is None
    assert manager.login("correct horse battery staple", "198.51.100.2") is None


def test_session_expires():
    parsed = parse_password_hash(encoded_hash())
    now = [1000.0]
    manager = OwnerAuthManager(parsed, b"s" * 64, clock=lambda: now[0])
    token, _, _ = manager.login("correct horse battery staple", "localhost")
    assert manager.authenticate(token) is not None
    now[0] += 8 * 60 * 60 + 1
    assert manager.authenticate(token) is None