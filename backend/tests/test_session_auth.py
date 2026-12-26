import pytest

from backend.api.session_auth import SessionAuth, hash_password


def _auth(tmp_path):
    password_hash = hash_password("correct horse battery staple")
    return SessionAuth(
        str(tmp_path / "sessions.sqlite3"),
        {
            "viewer": {
                "password_hash": password_hash,
                "roles": ["reader"],
                "operator_id": "viewer-01",
            },
            "admin": {
                "password_hash": password_hash,
                "roles": ["reader", "admin", "operator", "alert_operator", "research_admin"],
                "operator_id": "admin-01",
            },
        },
    )


def test_password_hash_is_salted_and_verifies(tmp_path):
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")
    assert first != second
    auth = _auth(tmp_path)
    assert auth.authenticate("viewer", "correct horse battery staple").operator_id == "viewer-01"
    assert auth.authenticate("viewer", "wrong password") is None
    assert auth.authenticate("missing", "wrong password") is None


def test_session_is_opaque_persisted_only_as_digest_and_can_be_revoked(tmp_path):
    auth = _auth(tmp_path)
    identity = auth.authenticate("viewer", "correct horse battery staple")
    token, csrf = auth.create_session(identity, now=1000)
    assert len(token) >= 40
    assert auth.get_session(token, now=1001)[0] == identity
    assert auth.verify_csrf(auth.get_session(token, now=1001), csrf)
    assert not auth.verify_csrf(auth.get_session(token, now=1001), "wrong-csrf-token-value")
    assert auth.revoke_session(token, now=1002)
    assert auth.get_session(token, now=1003) is None


def test_session_expiry_is_enforced(tmp_path):
    auth = _auth(tmp_path)
    identity = auth.authenticate("viewer", "correct horse battery staple")
    token, _ = auth.create_session(identity, now=1000)
    assert auth.get_session(token, now=1000 + auth.session_ttl_seconds) is None


def test_roles_and_operator_identity_are_bound_to_server_configuration(tmp_path):
    auth = _auth(tmp_path)
    identity = auth.authenticate("admin", "correct horse battery staple")
    token, _ = auth.create_session(identity, now=1000)
    current = auth.get_session(token, now=1001)
    assert current[0].roles == frozenset({"reader", "admin", "operator", "alert_operator", "research_admin"})
    assert current[0].operator_id == "admin-01"


@pytest.mark.parametrize("password", ["short", "", None])
def test_password_policy_rejects_weak_or_invalid_values(password):
    with pytest.raises(ValueError):
        hash_password(password)


def test_configuration_rejects_invalid_roles_and_password_hash(tmp_path):
    with pytest.raises(ValueError):
        SessionAuth(str(tmp_path / "bad.sqlite3"), {"bad": {"password_hash": "plaintext", "roles": ["admin"]}})
    with pytest.raises(ValueError):
        SessionAuth(str(tmp_path / "bad.sqlite3"), {"bad": {"password_hash": hash_password("correct horse battery staple"), "roles": ["root"]}})
