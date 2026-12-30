from __future__ import annotations

import os
from pathlib import Path
import stat

import pytest

from deploy.set_paper_api_password import (
    PasswordUpdateError,
    update_auth_env,
    _validate_password_hash,
)


def _auth_file(path: Path) -> tuple[Path, bytes]:
    original = (
        "AUTH_PASSWORD_HASH=scrypt$16384$8$1$MDEyMzQ1Njc4OWFiY2RlZg$"
        "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg\n"
        "AUTH_SESSION_SECRET=" + "S" * 48 + "\n"
        "API_WRITE_ALLOWED_ORIGIN=https://paperharbor.duckdns.org\n"
    ).encode()
    path.write_bytes(original)
    path.chmod(0o640)
    return path, original


def test_password_update_hashes_secret_and_preserves_other_auth_settings(tmp_path: Path):
    path, original = _auth_file(tmp_path / "auth.env")
    backup = update_auth_env(
        path, "a-strong-owner-password-2026", "a-strong-owner-password-2026",
        expected_uid=os.getuid(),
    )
    updated = path.read_text(encoding="utf-8")
    new_hash = next(line.split("=", 1)[1] for line in updated.splitlines() if line.startswith("AUTH_PASSWORD_HASH="))
    assert new_hash != "a-strong-owner-password-2026"
    _validate_password_hash(new_hash, "S" * 48)
    assert "AUTH_SESSION_SECRET=" + "S" * 48 in updated
    assert "API_WRITE_ALLOWED_ORIGIN=https://paperharbor.duckdns.org" in updated
    assert backup.read_bytes() == original
    assert backup.name.startswith("auth.env.before-password-change-")
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert path.stat().st_uid == os.getuid()


def test_password_update_requires_matching_confirmation(tmp_path: Path):
    path, original = _auth_file(tmp_path / "auth.env")
    with pytest.raises(PasswordUpdateError, match="confirmation"):
        update_auth_env(path, "a-strong-owner-password-2026", "different-password", expected_uid=os.getuid())
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("auth.env.before-password-change-*"))


def test_password_update_rejects_short_or_whitespace_password(tmp_path: Path):
    path, original = _auth_file(tmp_path / "auth.env")
    with pytest.raises(PasswordUpdateError, match="length"):
        update_auth_env(path, "short", "short", expected_uid=os.getuid())
    with pytest.raises(PasswordUpdateError, match="whitespace"):
        update_auth_env(path, " leading-and-trailing-space ", " leading-and-trailing-space ", expected_uid=os.getuid())
    assert path.read_bytes() == original


def test_password_update_refuses_symlink_and_unsafe_permissions(tmp_path: Path):
    actual, original = _auth_file(tmp_path / "auth.env")
    alias = tmp_path / "alias.env"
    alias.symlink_to(actual)
    with pytest.raises(PasswordUpdateError, match="ownership or mode"):
        update_auth_env(alias, "a-strong-owner-password-2026", "a-strong-owner-password-2026", expected_uid=os.getuid())
    actual.chmod(0o644)
    with pytest.raises(PasswordUpdateError, match="ownership or mode"):
        update_auth_env(actual, "a-strong-owner-password-2026", "a-strong-owner-password-2026", expected_uid=os.getuid())
    assert actual.read_bytes() == original


def test_password_update_requires_single_hash_and_session_secret(tmp_path: Path):
    path, original = _auth_file(tmp_path / "auth.env")
    path.write_bytes(original + b"AUTH_PASSWORD_HASH=duplicate\n")
    with pytest.raises(PasswordUpdateError, match="one valid hash"):
        update_auth_env(path, "a-strong-owner-password-2026", "a-strong-owner-password-2026", expected_uid=os.getuid())


def test_password_hash_rejects_weak_scrypt_parameters():
    with pytest.raises(PasswordUpdateError):
        _validate_password_hash("scrypt$1024$8$1$MDEyMzQ1Njc4OWFiY2RlZg$" + "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg")
