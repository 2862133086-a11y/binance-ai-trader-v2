from __future__ import annotations

import io
import os
from pathlib import Path
import tarfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.backend_release_bundle import verify_bundle
from deploy.package_backend_release import BuildError, build_bundle


@pytest.fixture
def signing_key(tmp_path: Path) -> tuple[Path, bytes]:
    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    path = tmp_path / "release-signing.pem"
    path.write_bytes(private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    path.chmod(0o600)
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return path, public


def test_builds_bundle_accepted_by_backend_verifier(tmp_path: Path, signing_key):
    root = tmp_path / "source"
    (root / "backend" / "api").mkdir(parents=True)
    (root / "backend" / "api" / "__init__.py").write_bytes(b"")
    (root / "backend" / "api" / "app.py").write_text("APP = True\n", encoding="utf-8")
    output = tmp_path / "release.tar"
    key, public = signing_key

    build_bundle(root, output, "a" * 40, 12345, key, ["backend"])

    verified = verify_bundle(output.read_bytes(), public)
    assert verified.manifest["schema"] == "binance-backend-release-v1"
    assert verified.manifest["commit"] == "a" * 40
    assert verified.manifest["workflow_run_id"] == 12345
    assert [item.path for item in verified.files] == [
        "backend/api/__init__.py",
        "backend/api/app.py",
    ]


def test_rejects_non_ed25519_private_key(tmp_path: Path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "module.py").write_text("x = 1\n", encoding="utf-8")
    key = tmp_path / "wrong-key.pem"
    key.write_text("not a key", encoding="utf-8")
    key.chmod(0o600)
    with pytest.raises(BuildError, match="Ed25519|PEM"):
        build_bundle(root, tmp_path / "bundle.tar", "b" * 40, 7, key, ["module.py"])


def test_rejects_signing_key_with_broad_permissions(tmp_path: Path, signing_key):
    root = tmp_path / "source"
    root.mkdir()
    (root / "module.py").write_text("x = 1\n", encoding="utf-8")
    key, _ = signing_key
    key.chmod(0o644)
    with pytest.raises(BuildError, match="0600"):
        build_bundle(root, tmp_path / "bundle.tar", "b" * 40, 7, key, ["module.py"])


def test_rejects_symlink_in_release_tree(tmp_path: Path, signing_key):
    root = tmp_path / "source"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("secret = True\n", encoding="utf-8")
    (root / "linked.py").symlink_to(outside)
    key, _ = signing_key
    with pytest.raises(BuildError, match="symlink"):
        build_bundle(root, tmp_path / "bundle.tar", "c" * 40, 8, key, ["linked.py"])


@pytest.mark.parametrize("include", ["../outside.py", "/etc/passwd", "C:/outside.py", ""])
def test_rejects_unsafe_include_paths(tmp_path: Path, signing_key, include: str):
    root = tmp_path / "source"
    root.mkdir()
    (root / "module.py").write_text("x = 1\n", encoding="utf-8")
    key, _ = signing_key
    with pytest.raises(BuildError):
        build_bundle(root, tmp_path / "bundle.tar", "d" * 40, 9, key, [include])


def test_rejects_secret_like_files(tmp_path: Path, signing_key):
    root = tmp_path / "source"
    (root / "backend").mkdir(parents=True)
    (root / "backend" / ".env.production").write_text("TOKEN=not-real\n", encoding="utf-8")
    key, _ = signing_key
    with pytest.raises(BuildError, match="secret|environment"):
        build_bundle(root, tmp_path / "bundle.tar", "e" * 40, 10, key, ["backend"])


def test_refuses_to_overwrite_existing_output(tmp_path: Path, signing_key):
    root = tmp_path / "source"
    root.mkdir()
    (root / "module.py").write_text("x = 1\n", encoding="utf-8")
    output = tmp_path / "bundle.tar"
    output.write_bytes(b"preserve")
    key, _ = signing_key
    with pytest.raises(BuildError, match="already exists"):
        build_bundle(root, output, "f" * 40, 11, key, ["module.py"])
    assert output.read_bytes() == b"preserve"


def test_rejects_invalid_build_identity(tmp_path: Path, signing_key):
    root = tmp_path / "source"
    root.mkdir()
    (root / "module.py").write_text("x = 1\n", encoding="utf-8")
    key, _ = signing_key
    with pytest.raises(BuildError, match="commit"):
        build_bundle(root, tmp_path / "bundle.tar", "not-a-sha", 12, key, ["module.py"])
    with pytest.raises(BuildError, match="run ID"):
        build_bundle(root, tmp_path / "bundle.tar", "1" * 40, True, key, ["module.py"])
