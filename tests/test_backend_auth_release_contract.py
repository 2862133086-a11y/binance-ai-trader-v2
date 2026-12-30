from __future__ import annotations

import hashlib
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.backend_release_bundle import verify_bundle
from deploy.package_backend_release import build_bundle


def test_signed_backend_release_contains_auth_runtime_and_no_server_state(tmp_path: Path):
    root = tmp_path / "source"
    (root / "backend" / "api").mkdir(parents=True)
    (root / "backend" / "api" / "auth.py").write_text("AUTH = True\n", encoding="utf-8")
    (root / "backend" / "api" / "app.py").write_text("APP = True\n", encoding="utf-8")
    (root / "backend" / "api" / "server.py").write_text("SERVER = True\n", encoding="utf-8")
    (root / "backend" / "trading").mkdir()
    (root / "backend" / "trading" / "paper_runtime.py").write_text("PAPER = True\n", encoding="utf-8")
    (root / "deploy" / "systemd").mkdir(parents=True)
    (root / "deploy" / "set_paper_api_password.py").write_text("PASSWORD_TOOL = True\\n", encoding="utf-8")
    (root / "deploy" / "systemd" / "binance-paper-api.service").write_text(
        "[Service]\nUser=binance-trader\n", encoding="utf-8"
    )
    (root / "auth.env").write_text("AUTH_PASSWORD_HASH=must-not-package\n", encoding="utf-8")
    (root / "paper.sqlite3").write_bytes(b"must-not-package")

    private = Ed25519PrivateKey.from_private_bytes(b"R" * 32)
    key_path = tmp_path / "signing.pem"
    key_path.write_bytes(private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    key_path.chmod(0o600)
    output = tmp_path / "release.tar"

    build_bundle(
        root, output, "a" * 40, 991, key_path,
        ["backend", "deploy/systemd/binance-paper-api.service",
        "deploy/set_paper_api_password.py", "deploy/set_paper_api_password.py"],
    )
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    verified = verify_bundle(output.read_bytes(), public)
    names = {item.path for item in verified.files}

    assert {
        "backend/api/auth.py",
        "backend/api/app.py",
        "backend/api/server.py",
        "backend/trading/paper_runtime.py",
        "deploy/systemd/binance-paper-api.service",
        "deploy/set_paper_api_password.py",
    } <= names
    assert "auth.env" not in names
    assert "paper.sqlite3" not in names
    assert verified.manifest["commit"] == "a" * 40
    assert verified.manifest["workflow_run_id"] == 991
